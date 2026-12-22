"""Read PIT-visible ETF NAV disclosures from Tier 1 Lake under QueryClock."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date

import polars as pl
from ditto_data.coverage import COVERAGE_MEASURED_AT
from ditto_data.services.lake_market import LakeMarketReader
from ditto_kernel.query_clock import QueryClock

from ditto_application.queries.dataset_coverage import DatasetCoverageView

__all__ = [
    "EtfNavDisplay",
    "read_etf_nav",
    "read_etf_nav_display",
]

_NAV_COLUMNS: tuple[str, ...] = (
    "instrument_id",
    "trade_date",
    "ticker",
    "etf_category",
    "unit_nav",
    "nav_as_of_date",
    "nav_available_date",
    "nav_premium_rate",
    "lagged_premium_rate",
)


@dataclass(frozen=True, slots=True)
class EtfNavDisplay:
    """ETF NAV query result and Lake v2 coverage measured at the same QueryClock."""

    rows: pl.DataFrame
    coverage: DatasetCoverageView
    data_version_id: str | None


def read_etf_nav(
    lake_market: LakeMarketReader,
    *,
    clock: QueryClock,
    instrument_ids: Sequence[int] | None = None,
    start: date | None = None,
    end: date | None = None,
) -> pl.DataFrame:
    """
    Read PIT-visible ETF NAV rows from ``etf_nav_daily`` joined with ``etf_bar_daily``.

    ``LakeQueryService`` enforces domestic D+1 vs QDII D+lag+1 ``available_date``.
    """
    nav_frame = lake_market.query_dataset(
        "etf_nav_daily",
        clock=clock,
        start=start,
        end=end,
        instrument_ids=instrument_ids,
    )
    if nav_frame.is_empty():
        return nav_frame
    nav_frame = nav_frame.filter(pl.col("unit_nav").is_not_null())
    if nav_frame.is_empty():
        return nav_frame

    bar_frame = lake_market.query_dataset(
        "etf_bar_daily",
        clock=clock,
        start=start,
        end=end,
        instrument_ids=instrument_ids,
    )
    if not bar_frame.is_empty() and "close" in bar_frame.columns:
        nav_frame = nav_frame.join(
            bar_frame.select(
                "instrument_id",
                "trade_date",
                pl.col("close").cast(pl.Float64, strict=False).alias("_bar_close"),
            ),
            on=["instrument_id", "trade_date"],
            how="left",
        )
    else:
        nav_frame = nav_frame.with_columns(
            pl.lit(None, dtype=pl.Float64).alias("_bar_close")
        )

    iids = nav_frame.get_column("instrument_id").unique().to_list()
    summaries = lake_market.reference_store.get_instrument_summaries(iids)
    profiles = lake_market.reference_store.list_etf_profiles()
    meta_rows = [
        {
            "instrument_id": int(iid),
            "ticker": summaries[int(iid)].vendor_code if int(iid) in summaries else "",
            "etf_category": (
                profiles[int(iid)].etf_category if int(iid) in profiles else "equity"
            ),
            "_nav_lag_days": (
                profiles[int(iid)].nav_lag_days if int(iid) in profiles else 0
            ),
        }
        for iid in iids
    ]
    meta_df = pl.DataFrame(
        meta_rows,
        schema={
            "instrument_id": pl.Int64,
            "ticker": pl.String,
            "etf_category": pl.String,
            "_nav_lag_days": pl.Int64,
        },
    )
    nav_col = pl.col("unit_nav").cast(pl.Float64, strict=False)
    close_col = pl.col("_bar_close")
    raw_prem = (
        pl.when(nav_col.is_not_null() & (nav_col > 0.0) & close_col.is_not_null())
        .then((close_col - nav_col) / nav_col)
        .otherwise(None)
    )
    enriched = nav_frame.join(meta_df, on="instrument_id", how="left").with_columns(
        pl.col("trade_date").alias("nav_as_of_date"),
        pl.col("available_date").alias("nav_available_date"),
        pl.when(pl.col("_nav_lag_days").fill_null(0) == 0)
        .then(raw_prem)
        .otherwise(None)
        .cast(pl.Float64)
        .alias("nav_premium_rate"),
        pl.when(pl.col("_nav_lag_days").fill_null(0) > 0)
        .then(raw_prem)
        .otherwise(None)
        .cast(pl.Float64)
        .alias("lagged_premium_rate"),
    )
    cols = [c for c in _NAV_COLUMNS if c in enriched.columns]
    return enriched.select(cols).sort(["trade_date", "instrument_id"])


def read_etf_nav_display(
    lake_market: LakeMarketReader | None,
    *,
    clock: QueryClock | None = None,
    instrument_ids: Sequence[int] | None = None,
    start: date | None = None,
    end: date | None = None,
) -> EtfNavDisplay:
    """Read ETF NAV rows and coverage bounded by explicit clock or latest watermark."""
    if lake_market is None:
        return _empty_etf_nav_display(COVERAGE_MEASURED_AT)
    effective_clock = lake_market.resolve_clock(
        "etf_nav_daily",
        clock=clock,
        as_of_date=end,
    ) or lake_market.resolve_clock(
        "etf_bar_daily",
        clock=clock,
        as_of_date=end,
    )
    if effective_clock is None:
        return _empty_etf_nav_display(COVERAGE_MEASURED_AT)

    rows = read_etf_nav(
        lake_market,
        clock=effective_clock,
        instrument_ids=instrument_ids,
        start=start,
        end=end,
    )
    version_id = lake_market.version_id("etf_nav_daily")
    if not rows.is_empty():
        min_d = rows["trade_date"].min()
        max_d = rows["trade_date"].max()
        measured_start = min_d.isoformat() if isinstance(min_d, date) else None
        measured_end = max_d.isoformat() if isinstance(max_d, date) else None
    else:
        wm_day = lake_market.latest_business_date("etf_nav_daily")
        measured_start = None
        measured_end = wm_day.isoformat() if wm_day is not None else None

    gaps: tuple[str, ...] = (
        "覆盖期为当前 QueryClock 可见的单位净值范围。QDII 跨境 ETF 保持滞后遮罩。",
    )
    return EtfNavDisplay(
        rows=rows,
        coverage=DatasetCoverageView(
            dataset="etf_daily",
            domain="market",
            status="ready" if not rows.is_empty() else "empty",
            measured_start=measured_start,
            measured_end=measured_end,
            gaps=gaps,
            notes="图表展示按 QueryClock 可见的 ETF 单位净值。含跨境 QDII 延迟遮罩。",
            measured_at=effective_clock.as_of_date,
            knowledge_axis="observation",
        ),
        data_version_id=version_id,
    )


def _empty_etf_nav_display(measured_at: date) -> EtfNavDisplay:
    return EtfNavDisplay(
        rows=pl.DataFrame(),
        coverage=DatasetCoverageView(
            dataset="etf_daily",
            domain="market",
            status="empty",
            measured_start=None,
            measured_end=None,
            gaps=("暂无已提交的 ETF 净值 Lake v2 数据。",),
            notes=None,
            measured_at=measured_at,
            knowledge_axis="observation",
        ),
        data_version_id=None,
    )
