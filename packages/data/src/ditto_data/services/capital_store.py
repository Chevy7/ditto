"""
CapitalStore - Data Layer v2 PIT capital, valuation & smart-money query facade.

Reads strictly from Tier 1 Parquet Lake via :class:`LakeQueryService` under
:class:`ditto_kernel.query_clock.QueryClock`. Retired datasets
(``top10_holders``, ``top10_floatholders``, ``hk_hold``, ``hsgt_top10``)
are permanently removed.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date

import polars as pl
from ditto_kernel.query_clock import QueryClock

from ditto_data.catalog.lake_catalog_store import LakeCatalogStore
from ditto_data.lake.holder_trade import classify_holder_trade_stage
from ditto_data.lake.query_service import LakeQueryService

__all__ = ["CapitalStore"]


def _parse_date_opt(value: date | str | None) -> date | None:
    if value is None:
        return None
    if isinstance(value, date):
        return value
    return date.fromisoformat(str(value)[:10])


class CapitalStore:
    """Tier 1 Parquet Lake capital & smart-money query facade."""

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
        msg = f"Cannot resolve QueryClock for {dataset_key!r}"
        raise ValueError(msg)

    def get_valuation_metrics(
        self,
        *,
        clock: QueryClock | None = None,
        instrument_ids: Sequence[int] | None = None,
        start: date | str | None = None,
        end: date | str | None = None,
    ) -> pl.DataFrame:
        """Query daily basic valuation metrics (``eq_valuation_daily``)."""
        resolved = self._resolve_clock("eq_valuation_daily", clock, end)
        return self._lake.query(
            "eq_valuation_daily",
            clock=resolved,
            start_date=_parse_date_opt(start),
            end_date=_parse_date_opt(end),
            instrument_ids=instrument_ids,
        )

    def get_moneyflow(
        self,
        *,
        clock: QueryClock | None = None,
        instrument_ids: Sequence[int] | None = None,
        start: date | str | None = None,
        end: date | str | None = None,
    ) -> pl.DataFrame:
        """Query individual stock capital flow (``eq_moneyflow_daily``)."""
        resolved = self._resolve_clock("eq_moneyflow_daily", clock, end)
        return self._lake.query(
            "eq_moneyflow_daily",
            clock=resolved,
            start_date=_parse_date_opt(start),
            end_date=_parse_date_opt(end),
            instrument_ids=instrument_ids,
        )

    def get_cyq_perf(
        self,
        *,
        clock: QueryClock | None = None,
        instrument_ids: Sequence[int] | None = None,
        start: date | str | None = None,
        end: date | str | None = None,
    ) -> pl.DataFrame:
        """Query chip-distribution metrics (``eq_chip_dist_daily``)."""
        resolved = self._resolve_clock("eq_chip_dist_daily", clock, end)
        return self._lake.query(
            "eq_chip_dist_daily",
            clock=resolved,
            start_date=_parse_date_opt(start),
            end_date=_parse_date_opt(end),
            instrument_ids=instrument_ids,
        )

    def get_margin_trading(
        self,
        *,
        clock: QueryClock | None = None,
        instrument_ids: Sequence[int] | None = None,
        start: date | str | None = None,
        end: date | str | None = None,
    ) -> pl.DataFrame:
        """Query margin records (``eq_margin_daily``, D+1 PRE_OPEN visibility)."""
        resolved = self._resolve_clock("eq_margin_daily", clock, end)
        df = self._lake.query(
            "eq_margin_daily",
            clock=resolved,
            start_date=_parse_date_opt(start),
            end_date=_parse_date_opt(end),
            instrument_ids=instrument_ids,
        )
        if df.is_empty():
            return df
        filtered = df.filter(
            pl.col("margin_buy_balance").is_not_null()
            | pl.col("short_sell_balance").is_not_null()
            | pl.col("total_margin_short_balance").is_not_null()
        )
        if filtered.is_empty():
            return filtered
        return filtered.sort(
            ["trade_date", "instrument_id"],
            descending=[True, False],
            nulls_last=True,
        )

    def get_pledge_ratio(
        self,
        *,
        clock: QueryClock | None = None,
        instrument_ids: Sequence[int] | None = None,
        start: date | str | None = None,
        end: date | str | None = None,
    ) -> pl.DataFrame:
        """Query weekly share-pledge ratio records (``corp_equity_pledge_weekly``)."""
        resolved = self._resolve_clock("corp_equity_pledge_weekly", clock, end)
        df = self._lake.query(
            "corp_equity_pledge_weekly",
            clock=resolved,
            start_date=_parse_date_opt(start),
            end_date=_parse_date_opt(end),
            instrument_ids=instrument_ids,
        )
        if df.is_empty():
            return df
        return df.sort(
            ["trade_date", "instrument_id"],
            descending=[True, False],
            nulls_last=True,
        )

    def get_margin_eligible(
        self,
        *,
        clock: QueryClock | None = None,
        instrument_ids: Sequence[int] | None = None,
        start: date | str | None = None,
        end: date | str | None = None,
    ) -> pl.DataFrame:
        """Query margin-eligible pool (``eq_margin_daily.is_margin_eligible``)."""
        resolved = self._resolve_clock("eq_margin_daily", clock, end)
        df = self._lake.query(
            "eq_margin_daily",
            clock=resolved,
            start_date=_parse_date_opt(start),
            end_date=_parse_date_opt(end),
            instrument_ids=instrument_ids,
        )
        if df.is_empty() or "is_margin_eligible" not in df.columns:
            return df.head(0)
        filtered = df.filter(pl.col("is_margin_eligible").fill_null(False))
        if filtered.is_empty():
            return filtered
        return filtered.sort(
            ["trade_date", "instrument_id"],
            descending=[True, False],
            nulls_last=True,
        )

    def get_top_list_inst(
        self,
        *,
        clock: QueryClock | None = None,
        instrument_ids: Sequence[int] | None = None,
        start: date | str | None = None,
        end: date | str | None = None,
    ) -> pl.DataFrame:
        """Query dragon-tiger institutional seats (``eq_dragon_tiger_inst_daily``)."""
        resolved = self._resolve_clock("eq_dragon_tiger_inst_daily", clock, end)
        return self._lake.query(
            "eq_dragon_tiger_inst_daily",
            clock=resolved,
            start_date=_parse_date_opt(start),
            end_date=_parse_date_opt(end),
            instrument_ids=instrument_ids,
        )

    def get_index_weights(
        self,
        *,
        clock: QueryClock | None = None,
        index_code: str | None = None,
        start: date | str | None = None,
        end: date | str | None = None,
    ) -> pl.DataFrame:
        """Query PIT index constituent weights (``idx_constituent_weights_monthly``)."""
        resolved = self._resolve_clock("idx_constituent_weights_monthly", clock, end)
        df = self._lake.query(
            "idx_constituent_weights_monthly",
            clock=resolved,
            start_date=_parse_date_opt(start),
            end_date=_parse_date_opt(end),
        )
        if not df.is_empty() and index_code is not None and "index_code" in df.columns:
            df = df.filter(pl.col("index_code") == index_code)
        return df

    def get_index_valuation(
        self,
        *,
        clock: QueryClock | None = None,
        index_codes: Sequence[str] | None = None,
        start: date | str | None = None,
        end: date | str | None = None,
    ) -> pl.DataFrame:
        """Query index valuation history (``idx_valuation_daily``)."""
        resolved = self._resolve_clock("idx_valuation_daily", clock, end)
        df = self._lake.query(
            "idx_valuation_daily",
            clock=resolved,
            start_date=_parse_date_opt(start),
            end_date=_parse_date_opt(end),
        )
        if not df.is_empty() and index_codes is not None and "index_code" in df.columns:
            df = df.filter(pl.col("index_code").is_in(list(index_codes)))
        return df

    def get_share_float(
        self,
        *,
        clock: QueryClock | None = None,
        instrument_ids: Sequence[int] | None = None,
        start: date | str | None = None,
        end: date | str | None = None,
    ) -> pl.DataFrame:
        """Query structured lock-up expiry events (``corp_share_unlock_events``)."""
        resolved = self._resolve_clock("corp_share_unlock_events", clock, end)
        return self._lake.query(
            "corp_share_unlock_events",
            clock=resolved,
            start_date=_parse_date_opt(start),
            end_date=_parse_date_opt(end),
            instrument_ids=instrument_ids,
        )

    def get_repurchase(
        self,
        *,
        clock: QueryClock | None = None,
        instrument_ids: Sequence[int] | None = None,
        start: date | str | None = None,
        end: date | str | None = None,
    ) -> pl.DataFrame:
        """Query structured share-repurchase events (``corp_repurchase_events``)."""
        resolved = self._resolve_clock("corp_repurchase_events", clock, end)
        return self._lake.query(
            "corp_repurchase_events",
            clock=resolved,
            start_date=_parse_date_opt(start),
            end_date=_parse_date_opt(end),
            instrument_ids=instrument_ids,
        )

    def get_holder_number(
        self,
        *,
        clock: QueryClock | None = None,
        instrument_ids: Sequence[int] | None = None,
    ) -> pl.DataFrame:
        """Query shareholder count disclosures (``corp_holder_count_events``)."""
        resolved = self._resolve_clock("corp_holder_count_events", clock)
        return self._lake.query(
            "corp_holder_count_events",
            clock=resolved,
            instrument_ids=instrument_ids,
        )

    def get_holder_trade(
        self,
        *,
        clock: QueryClock | None = None,
        instrument_ids: Sequence[int] | None = None,
    ) -> pl.DataFrame:
        """Query insider / major-shareholder trades (``corp_insider_trade_events``)."""
        resolved = self._resolve_clock("corp_insider_trade_events", clock)
        frame = self._lake.query(
            "corp_insider_trade_events",
            clock=resolved,
            instrument_ids=instrument_ids,
        )
        return classify_holder_trade_stage(frame)
