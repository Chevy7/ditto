"""
MarketService - Data Layer v2 unified PIT market query facade.

Reads strictly from Tier 1 Parquet Lake via :class:`LakeQueryService` under an
explicit :class:`ditto_kernel.query_clock.QueryClock` (fail-closed; never
substitutes ``date.today()``). Retired datasets (non-CFFEX ``futures_*``,
``etf_limit``) and legacy ``ditto_data.storage.*`` classes are removed.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date

import polars as pl
from ditto_kernel.query_clock import QueryClock
from ditto_kernel.reference import ReferenceReaderPort

from ditto_data.catalog.lake_catalog_store import LakeCatalogStore
from ditto_data.lake.query_service import LakeQueryService
from ditto_data.services.market_adjustment import apply_lake_adjustment
from ditto_data.services.market_types import AdjType

__all__ = ["MarketService"]


def _parse_date_opt(value: date | str | None) -> date | None:
    if value is None:
        return None
    if isinstance(value, date):
        return value
    return date.fromisoformat(str(value)[:10])


class MarketService:
    """Tier 1 Parquet Lake market query facade enforcing ``QueryClock``."""

    def __init__(
        self,
        *,
        lake_query: LakeQueryService,
        catalog_store: LakeCatalogStore,
    ) -> None:
        self._lake = lake_query
        self._store = catalog_store

    @property
    def reference_store(self) -> ReferenceReaderPort | None:
        """Return underlying read-only reference master port."""
        return self._lake.reference_store

    def _resolve_clock(
        self,
        dataset_key: str,
        clock: QueryClock | None,
        asof: date | str | None = None,
    ) -> QueryClock:
        if clock is not None:
            return clock
        asof_d = _parse_date_opt(asof)
        if asof_d is not None:
            return QueryClock.post_close(asof_d)
        wm = self._store.get_watermark(dataset_key)
        if wm is not None and wm.latest_business_date is not None:
            return QueryClock.post_close(wm.latest_business_date)
        msg = (
            f"Cannot resolve QueryClock for {dataset_key!r}: provide an explicit "
            + "QueryClock(as_of_date, phase) or ingest dataset watermarks first"
        )
        raise ValueError(msg)

    def get_stock_bars(
        self,
        *,
        clock: QueryClock | None = None,
        instrument_ids: Sequence[int] | None = None,
        start: date | str | None = None,
        end: date | str | None = None,
        adj: AdjType | str = AdjType.NONE,
        include_quarantined: bool = False,
    ) -> pl.DataFrame:
        """Query A-share daily bars with optional QFQ/HFQ adjustment."""
        resolved_clock = self._resolve_clock("eq_bar_daily", clock, end)
        bars = self._lake.query(
            "eq_bar_daily",
            clock=resolved_clock,
            start_date=_parse_date_opt(start),
            end_date=_parse_date_opt(end),
            instrument_ids=instrument_ids,
            include_quarantined=include_quarantined,
        )
        adj_type = AdjType(adj) if isinstance(adj, str) else adj
        return apply_lake_adjustment(bars, adj=adj_type, asof=resolved_clock.as_of_date)

    def get_etf_bars(
        self,
        *,
        clock: QueryClock | None = None,
        instrument_ids: Sequence[int] | None = None,
        start: date | str | None = None,
        end: date | str | None = None,
        adj: AdjType | str = AdjType.NONE,
        include_quarantined: bool = False,
    ) -> pl.DataFrame:
        """Query ETF daily bars (``etf_bar_daily``)."""
        resolved_clock = self._resolve_clock("etf_bar_daily", clock, end)
        bars = self._lake.query(
            "etf_bar_daily",
            clock=resolved_clock,
            start_date=_parse_date_opt(start),
            end_date=_parse_date_opt(end),
            instrument_ids=instrument_ids,
            include_quarantined=include_quarantined,
        )
        adj_type = AdjType(adj) if isinstance(adj, str) else adj
        return apply_lake_adjustment(bars, adj=adj_type, asof=resolved_clock.as_of_date)

    def _attach_vendor_code(self, frame: pl.DataFrame, *, alias: str) -> pl.DataFrame:
        ref = self._lake.reference_store
        if (
            frame.is_empty()
            or alias in frame.columns
            or "instrument_id" not in frame.columns
            or ref is None
        ):
            return frame
        ids = [
            int(i)
            for i in frame.get_column("instrument_id").drop_nulls().unique().to_list()
        ]
        id_map = ref.get_ts_codes_by_ids(ids)
        if not id_map:
            return frame
        map_df = pl.DataFrame(
            {
                "instrument_id": list(id_map.keys()),
                alias: list(id_map.values()),
            },
            schema={"instrument_id": pl.Int64, alias: pl.String},
        )
        return frame.join(map_df, on="instrument_id", how="left")

    def get_index_bars(
        self,
        *,
        clock: QueryClock | None = None,
        index_codes: Sequence[str] | None = None,
        start: date | str | None = None,
        end: date | str | None = None,
    ) -> pl.DataFrame:
        """Query CN (``idx_bar_daily``) & global (``idx_global_bar_daily``) bars."""
        resolved_clock = self._resolve_clock("idx_bar_daily", clock, end)
        ref = self._lake.reference_store
        target_ids: list[int] | None = None
        if index_codes is not None and ref is not None:
            target_ids = [
                iid
                for c in index_codes
                if (iid := ref.resolve_instrument_id(c)) is not None
            ]
            if not target_ids:
                return pl.DataFrame()
        start_d = _parse_date_opt(start)
        end_d = _parse_date_opt(end)
        parts: list[pl.DataFrame] = []
        for ds in ("idx_bar_daily", "idx_global_bar_daily"):
            part = self._lake.query(
                ds,
                clock=resolved_clock,
                start_date=start_d,
                end_date=end_d,
                instrument_ids=target_ids,
            )
            if not part.is_empty():
                parts.append(part)
        if not parts:
            return pl.DataFrame()
        df = parts[0] if len(parts) == 1 else pl.concat(parts, how="diagonal_relaxed")
        df = self._attach_vendor_code(df, alias="index_code")
        if not df.is_empty() and index_codes is not None and "index_code" in df.columns:
            df = df.filter(pl.col("index_code").is_in(list(index_codes)))
        return df

    def get_index_futures_basis(
        self,
        *,
        clock: QueryClock | None = None,
        symbols: Sequence[str] | None = None,
        start: date | str | None = None,
        end: date | str | None = None,
    ) -> pl.DataFrame:
        """Query CFFEX IF/IC/IM/IH annualized basis (``fut_index_basis_daily``)."""
        resolved_clock = self._resolve_clock("fut_index_basis_daily", clock, end)
        ref = self._lake.reference_store
        target_ids: list[int] | None = None
        if symbols is not None and ref is not None:
            target_ids = [
                iid
                for s in symbols
                if (iid := ref.resolve_instrument_id(s)) is not None
            ]
            if not target_ids:
                return pl.DataFrame()
        df = self._lake.query(
            "fut_index_basis_daily",
            clock=resolved_clock,
            start_date=_parse_date_opt(start),
            end_date=_parse_date_opt(end),
            instrument_ids=target_ids,
        )
        df = self._attach_vendor_code(df, alias="symbol")
        if not df.is_empty() and symbols is not None and "symbol" in df.columns:
            df = df.filter(pl.col("symbol").is_in(list(symbols)))
        return df

    def get_fx_commodity_bars(
        self,
        *,
        clock: QueryClock | None = None,
        symbols: Sequence[str] | None = None,
        start: date | str | None = None,
        end: date | str | None = None,
    ) -> pl.DataFrame:
        """Query FX (``fx_bar_daily``) & commodity spot bars."""
        resolved_clock = self._resolve_clock("fx_bar_daily", clock, end)
        ref = self._lake.reference_store
        target_ids: list[int] | None = None
        if symbols is not None and ref is not None:
            target_ids = [
                iid
                for s in symbols
                if (iid := ref.resolve_instrument_id(s)) is not None
            ]
            if not target_ids:
                return pl.DataFrame()
        start_d = _parse_date_opt(start)
        end_d = _parse_date_opt(end)
        parts: list[pl.DataFrame] = []
        for ds, cat in (
            ("fx_bar_daily", "fx"),
            ("commodity_spot_bar_daily", "commodity"),
        ):
            part = self._lake.query(
                ds,
                clock=resolved_clock,
                start_date=start_d,
                end_date=end_d,
                instrument_ids=target_ids,
            )
            if not part.is_empty():
                parts.append(
                    part.with_columns(pl.lit(cat, dtype=pl.String).alias("category"))
                )
        if not parts:
            return pl.DataFrame()
        df = parts[0] if len(parts) == 1 else pl.concat(parts, how="diagonal_relaxed")
        df = self._attach_vendor_code(df, alias="symbol")
        if not df.is_empty() and symbols is not None and "symbol" in df.columns:
            df = df.filter(pl.col("symbol").is_in(list(symbols)))
        return df

    def get_limit_list(
        self,
        *,
        clock: QueryClock | None = None,
        instrument_ids: Sequence[int] | None = None,
        start: date | str | None = None,
        end: date | str | None = None,
    ) -> pl.DataFrame:
        """Query A-share limit-up / limit-down pool from Tier 1 lake."""
        resolved_clock = self._resolve_clock("eq_limit_hit_daily", clock, end)
        return self._lake.query(
            "eq_limit_hit_daily",
            clock=resolved_clock,
            start_date=_parse_date_opt(start),
            end_date=_parse_date_opt(end),
            instrument_ids=instrument_ids,
        )

    def get_etf_nav(
        self,
        *,
        clock: QueryClock | None = None,
        instrument_ids: Sequence[int] | None = None,
        start: date | str | None = None,
        end: date | str | None = None,
    ) -> pl.DataFrame:
        """Query PIT-safe ETF NAV columns from ``etf_nav_daily``."""
        resolved_clock = self._resolve_clock("etf_nav_daily", clock, end)
        df = self._lake.query(
            "etf_nav_daily",
            clock=resolved_clock,
            start_date=_parse_date_opt(start),
            end_date=_parse_date_opt(end),
            instrument_ids=instrument_ids,
        )
        if df.is_empty():
            return df
        return df.filter(pl.col("unit_nav").is_not_null())

    def get_fund_share(
        self,
        *,
        clock: QueryClock | None = None,
        instrument_ids: Sequence[int] | None = None,
        start: date | str | None = None,
        end: date | str | None = None,
    ) -> pl.DataFrame:
        """Query PIT-safe ETF share columns from ``etf_nav_daily``."""
        resolved_clock = self._resolve_clock("etf_nav_daily", clock, end)
        df = self._lake.query(
            "etf_nav_daily",
            clock=resolved_clock,
            start_date=_parse_date_opt(start),
            end_date=_parse_date_opt(end),
            instrument_ids=instrument_ids,
        )
        if df.is_empty() or "fund_shares" not in df.columns:
            return df.head(0)
        return df.filter(pl.col("fund_shares").is_not_null())
