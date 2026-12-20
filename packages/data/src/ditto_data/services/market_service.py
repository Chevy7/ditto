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
        resolved_clock = self._resolve_clock("eq_bars_daily", clock, end)
        bars = self._lake.query(
            "eq_bars_daily",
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
        """Query ETF daily bars (with PIT share D+1 & QDII NAV lag masking)."""
        resolved_clock = self._resolve_clock("etf_bars_nav_daily", clock, end)
        bars = self._lake.query(
            "etf_bars_nav_daily",
            clock=resolved_clock,
            start_date=_parse_date_opt(start),
            end_date=_parse_date_opt(end),
            instrument_ids=instrument_ids,
            include_quarantined=include_quarantined,
        )
        adj_type = AdjType(adj) if isinstance(adj, str) else adj
        return apply_lake_adjustment(bars, adj=adj_type, asof=resolved_clock.as_of_date)

    def get_index_bars(
        self,
        *,
        clock: QueryClock | None = None,
        index_codes: Sequence[str] | None = None,
        start: date | str | None = None,
        end: date | str | None = None,
    ) -> pl.DataFrame:
        """Query CN & global index daily bars (cross-day global cutoff enforced)."""
        resolved_clock = self._resolve_clock("idx_bars_daily", clock, end)
        df = self._lake.query(
            "idx_bars_daily",
            clock=resolved_clock,
            start_date=_parse_date_opt(start),
            end_date=_parse_date_opt(end),
        )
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
        """Query CFFEX IF/IC/IM/IH annualized basis (only retained futures dataset)."""
        resolved_clock = self._resolve_clock("fut_index_basis_daily", clock, end)
        df = self._lake.query(
            "fut_index_basis_daily",
            clock=resolved_clock,
            start_date=_parse_date_opt(start),
            end_date=_parse_date_opt(end),
        )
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
        """Query FX & macro commodity reference series from Tier 1 lake."""
        resolved_clock = self._resolve_clock("mkt_fx_commodity_bars_daily", clock, end)
        df = self._lake.query(
            "mkt_fx_commodity_bars_daily",
            clock=resolved_clock,
            start_date=_parse_date_opt(start),
            end_date=_parse_date_opt(end),
        )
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
        """Query PIT-safe ETF NAV columns from ``etf_daily``."""
        df = self.get_etf_bars(
            clock=clock,
            instrument_ids=instrument_ids,
            start=start,
            end=end,
            adj=AdjType.NONE,
        )
        if df.is_empty():
            return df
        nav_cols = [
            c
            for c in (
                "instrument_id",
                "trade_date",
                "unit_nav",
                "accum_nav",
                "nav_as_of_date",
                "nav_available_date",
                "nav_premium_rate",
                "lagged_premium_rate",
            )
            if c in df.columns
        ]
        return df.select(nav_cols).filter(pl.col("unit_nav").is_not_null())

    def get_fund_share(
        self,
        *,
        clock: QueryClock | None = None,
        instrument_ids: Sequence[int] | None = None,
        start: date | str | None = None,
        end: date | str | None = None,
    ) -> pl.DataFrame:
        """Query PIT-safe ETF share columns (D+1 PRE_OPEN cutoff enforced)."""
        df = self.get_etf_bars(
            clock=clock,
            instrument_ids=instrument_ids,
            start=start,
            end=end,
            adj=AdjType.NONE,
        )
        if df.is_empty():
            return df
        cols = [
            c
            for c in (
                "instrument_id",
                "trade_date",
                "fund_shares",
                "share_as_of_date",
                "share_change_1d",
                "est_net_flow_cny",
            )
            if c in df.columns
        ]
        return df.select(cols).filter(pl.col("fund_shares").is_not_null())
