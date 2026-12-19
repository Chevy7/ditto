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

from ditto_data.lake.holder_trade import classify_holder_trade_stage
from ditto_data.lake.query_service import LakeQueryService
from ditto_data.state.control_store import StateControlStore

__all__ = [
    "CapitalStore",
    "aggregate_share_float_by_unlock_date",
    "classify_and_dedup_repurchases",
]

_REPURCHASE_PLAN_STAGES: frozenset[str] = frozenset(
    {"预案", "董事会预案", "股东大会通过"}
)
_REPURCHASE_ACTUAL_STAGES: frozenset[str] = frozenset({"实施", "完成", "实施中"})


def aggregate_share_float_by_unlock_date(frame: pl.DataFrame) -> pl.DataFrame:
    """
    Aggregate ``smart_share_float`` rows per ``(instrument_id, float_date)``.

    Per ``local-214`` D3: consumers aggregate total unlock shares & ratio across
    all holders/share types unlocking on the same ``float_date`` without
    duplicating split rows.
    """
    if frame.is_empty():
        return frame
    group_cols = ["instrument_id", "float_date"]
    agg_exprs: list[pl.Expr] = [
        pl.col("ts_code").first().alias("ts_code"),
        pl.col("ann_date").max().alias("ann_date"),
        pl.when(pl.col("float_share").is_not_null().any())
        .then(pl.col("float_share").sum())
        .otherwise(None)
        .cast(pl.Float64)
        .alias("float_share"),
        pl.when(pl.col("float_ratio").is_not_null().any())
        .then(pl.col("float_ratio").sum())
        .otherwise(None)
        .cast(pl.Float64)
        .alias("float_ratio"),
        pl.col("holder_name")
        .cast(pl.String)
        .drop_nulls()
        .unique(maintain_order=True)
        .str.join("、")
        .alias("holder_name"),
        pl.col("share_type")
        .cast(pl.String)
        .drop_nulls()
        .unique(maintain_order=True)
        .str.join("、")
        .alias("share_type"),
    ]
    return (
        frame.sort(["instrument_id", "float_date", "ann_date"])
        .group_by(group_cols, maintain_order=True)
        .agg(agg_exprs)
        .select(
            "instrument_id",
            "ts_code",
            "ann_date",
            "float_date",
            "float_share",
            "float_ratio",
            "holder_name",
            "share_type",
        )
    )


def classify_and_dedup_repurchases(frame: pl.DataFrame) -> pl.DataFrame:
    """
    Distinguish buyback plans from actual execution & deduplicate cumulative rows.

    Per ``local-214`` D3:
    - Tags ``repurchase_stage`` as ``"plan"`` (``预案/董事会预案/股东大会通过``),
      ``"actual"`` (``实施/完成/实施中``), or ``"other"``.
    - For ``"actual"`` rows (which Tushare reports as cumulative monthly progress
      within the same buyback round), keeps only the latest ``(end_date, ann_date)``
      row per ``(instrument_id, exp_date)`` so cumulative amounts are never
      double-counted across months.
    """
    if frame.is_empty():
        return frame.with_columns(
            pl.lit(None, dtype=pl.String).alias("repurchase_stage")
        )
    proc_clean = pl.col("proc").cast(pl.String).fill_null("").str.strip_chars()
    tagged = frame.with_columns(
        pl.when(proc_clean.is_in(list(_REPURCHASE_PLAN_STAGES)))
        .then(pl.lit("plan"))
        .when(proc_clean.is_in(list(_REPURCHASE_ACTUAL_STAGES)))
        .then(pl.lit("actual"))
        .otherwise(pl.lit("other"))
        .alias("repurchase_stage")
    )
    actual_rows = tagged.filter(pl.col("repurchase_stage") == "actual")
    non_actual_rows = tagged.filter(pl.col("repurchase_stage") != "actual")
    if actual_rows.is_empty():
        return non_actual_rows
    deduped_actual = (
        actual_rows.with_columns(
            pl.coalesce("end_date", "ann_date").alias("_progress_date")
        )
        .sort(
            ["instrument_id", "exp_date", "_progress_date", "ann_date"],
            descending=[False, False, True, True],
            nulls_last=True,
        )
        .unique(
            subset=["instrument_id", "exp_date"],
            keep="first",
            maintain_order=True,
        )
        .drop("_progress_date")
    )
    if non_actual_rows.is_empty():
        return deduped_actual
    return pl.concat([non_actual_rows, deduped_actual], how="vertical").sort(
        ["ann_date", "instrument_id"], descending=[True, False]
    )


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
        control_store: StateControlStore,
    ) -> None:
        self._lake = lake_query
        self._store = control_store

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
        """Query daily basic valuation metrics (``equity_daily_basic``)."""
        resolved = self._resolve_clock("equity_daily_basic", clock, end)
        return self._lake.query(
            "equity_daily_basic",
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
        """Query individual stock capital flow (``equity_moneyflow``)."""
        resolved = self._resolve_clock("equity_moneyflow", clock, end)
        return self._lake.query(
            "equity_moneyflow",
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
        """Query chip-distribution metrics (``equity_cyq_perf``)."""
        resolved = self._resolve_clock("equity_cyq_perf", clock, end)
        return self._lake.query(
            "equity_cyq_perf",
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
        """Query margin-trading records (D+1 PRE_OPEN visibility enforced)."""
        resolved = self._resolve_clock("smart_pledge_margin", clock, end)
        df = self._lake.query(
            "smart_pledge_margin",
            clock=resolved,
            start_date=_parse_date_opt(start),
            end_date=_parse_date_opt(end),
            instrument_ids=instrument_ids,
        )
        if df.is_empty():
            return df
        filtered = df.filter(pl.col("record_type") == "margin")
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
        """Query share-pledge ratio records."""
        resolved = self._resolve_clock("smart_pledge_margin", clock, end)
        df = self._lake.query(
            "smart_pledge_margin",
            clock=resolved,
            start_date=_parse_date_opt(start),
            end_date=_parse_date_opt(end),
            instrument_ids=instrument_ids,
        )
        if df.is_empty():
            return df
        filtered = df.filter(pl.col("record_type") == "pledge")
        if filtered.is_empty():
            return filtered
        return filtered.sort(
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
        """Query pre-open margin-eligible pool records (``margin_secs``)."""
        resolved = self._resolve_clock("smart_pledge_margin", clock, end)
        df = self._lake.query(
            "smart_pledge_margin",
            clock=resolved,
            start_date=_parse_date_opt(start),
            end_date=_parse_date_opt(end),
            instrument_ids=instrument_ids,
        )
        if df.is_empty():
            return df
        filtered = df.filter(pl.col("record_type") == "margin_eligible")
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
        """Query dragon-tiger institutional seats (``smart_top_list_inst``)."""
        resolved = self._resolve_clock("smart_top_list_inst", clock, end)
        return self._lake.query(
            "smart_top_list_inst",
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
        """Query PIT index constituent weights (``index_weights``)."""
        resolved = self._resolve_clock("index_weights", clock, end)
        df = self._lake.query(
            "index_weights",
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
        """Query index valuation history (``index_valuation``)."""
        resolved = self._resolve_clock("index_valuation", clock, end)
        df = self._lake.query(
            "index_valuation",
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
        """Query structured numeric lock-up expiry events (``smart_share_float``)."""
        resolved = self._resolve_clock("smart_share_float", clock, end)
        return self._lake.query(
            "smart_share_float",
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
        """Query structured numeric share-repurchase events (``smart_repurchase``)."""
        resolved = self._resolve_clock("smart_repurchase", clock, end)
        return self._lake.query(
            "smart_repurchase",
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
        """Query shareholder count disclosures (``smart_holder_number``)."""
        resolved = self._resolve_clock("smart_holder_number", clock)
        return self._lake.query(
            "smart_holder_number",
            clock=resolved,
            instrument_ids=instrument_ids,
        )

    def get_holder_trade(
        self,
        *,
        clock: QueryClock | None = None,
        instrument_ids: Sequence[int] | None = None,
    ) -> pl.DataFrame:
        """Query insider / major-shareholder trades (``smart_holder_trade``)."""
        resolved = self._resolve_clock("smart_holder_trade", clock)
        frame = self._lake.query(
            "smart_holder_trade",
            clock=resolved,
            instrument_ids=instrument_ids,
        )
        return classify_holder_trade_stage(frame)
