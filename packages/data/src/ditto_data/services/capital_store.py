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
        """Query chip-distribution metrics (``eq_chip_distribution_daily``)."""
        resolved = self._resolve_clock("eq_chip_distribution_daily", clock, end)
        return self._lake.query(
            "eq_chip_distribution_daily",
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
        """Query margin-eligible pool (``ref_margin_eligibility_intervals``)."""
        _ = start
        resolved = self._resolve_clock("ref_margin_eligibility_intervals", clock, end)
        df = self._lake.query(
            "ref_margin_eligibility_intervals",
            clock=resolved,
            instrument_ids=instrument_ids,
        )
        if df.is_empty():
            return df
        flag_col = (
            "is_margin_buy_eligible"
            if "is_margin_buy_eligible" in df.columns
            else ("is_margin_eligible" if "is_margin_eligible" in df.columns else None)
        )
        if flag_col is None:
            return df.head(0)
        filtered = df.filter(pl.col(flag_col).fill_null(False))
        if filtered.is_empty():
            return filtered
        if "is_margin_eligible" not in filtered.columns:
            filtered = filtered.with_columns(
                pl.col(flag_col).cast(pl.Boolean).alias("is_margin_eligible")
            )
        sort_cols = [
            c for c in ("effective_from", "instrument_id") if c in filtered.columns
        ]
        return filtered.sort(sort_cols, descending=[True, False][: len(sort_cols)])

    def get_top_list_inst(
        self,
        *,
        clock: QueryClock | None = None,
        instrument_ids: Sequence[int] | None = None,
        start: date | str | None = None,
        end: date | str | None = None,
    ) -> pl.DataFrame:
        """Query dragon-tiger institutional seats (``eq_dragon_tiger_seat_daily``)."""
        resolved = self._resolve_clock("eq_dragon_tiger_seat_daily", clock, end)
        return self._lake.query(
            "eq_dragon_tiger_seat_daily",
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
        """Query PIT index constituent weights (``idx_constituent_weight_monthly``)."""
        resolved = self._resolve_clock("idx_constituent_weight_monthly", clock, end)
        df = self._lake.query(
            "idx_constituent_weight_monthly",
            clock=resolved,
            start_date=_parse_date_opt(start),
            end_date=_parse_date_opt(end),
        )
        if df.is_empty():
            return df
        ref = self._lake.reference_store
        if (
            "index_code" not in df.columns
            and "index_instrument_id" in df.columns
            and ref is not None
        ):
            idx_ids = [
                int(i)
                for i in df.get_column("index_instrument_id")
                .drop_nulls()
                .unique()
                .to_list()
            ]
            code_map = ref.get_ts_codes_by_ids(idx_ids)
            if code_map:
                map_df = pl.DataFrame(
                    {
                        "index_instrument_id": list(code_map.keys()),
                        "index_code": list(code_map.values()),
                    },
                    schema={"index_instrument_id": pl.Int64, "index_code": pl.String},
                )
                df = df.join(map_df, on="index_instrument_id", how="left")
        if index_code is not None:
            if "index_code" in df.columns:
                df = df.filter(pl.col("index_code") == index_code)
            elif "index_instrument_id" in df.columns and ref is not None:
                target_iid = ref.resolve_instrument_id(index_code)
                df = (
                    df.filter(pl.col("index_instrument_id") == target_iid)
                    if target_iid is not None
                    else df.head(0)
                )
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
        df = self._lake.query(
            "idx_valuation_daily",
            clock=resolved,
            start_date=_parse_date_opt(start),
            end_date=_parse_date_opt(end),
            instrument_ids=target_ids,
        )
        if (
            not df.is_empty()
            and "index_code" not in df.columns
            and "instrument_id" in df.columns
            and ref is not None
        ):
            ids = [
                int(i)
                for i in df.get_column("instrument_id").drop_nulls().unique().to_list()
            ]
            code_map = ref.get_ts_codes_by_ids(ids)
            if code_map:
                map_df = pl.DataFrame(
                    {
                        "instrument_id": list(code_map.keys()),
                        "index_code": list(code_map.values()),
                    },
                    schema={"instrument_id": pl.Int64, "index_code": pl.String},
                )
                df = df.join(map_df, on="instrument_id", how="left")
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
