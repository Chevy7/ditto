"""Read PIT-visible ETF NAV disclosures from Tier 1 Lake under QueryClock."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date

import polars as pl
from ditto_data.coverage import COVERAGE_MEASURED_AT
from ditto_kernel.query_clock import QueryClock

from ditto_application.lake_market import LakeMarketReader
from ditto_application.queries.dataset_coverage import DatasetCoverageView

__all__ = [
    "EtfNavDisplay",
    "read_etf_nav",
    "read_etf_nav_display",
]

_NAV_COLUMNS: tuple[str, ...] = (
    "instrument_id",
    "trade_date",
    "ts_code",
    "etf_category",
    "unit_nav",
    "accum_nav",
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
    Read PIT-visible ETF NAV rows from ``etf_daily`` at ``clock``.

    ``LakeQueryService`` already enforces domestic D+0 vs QDII D+lag NAV masking.
    """
    frame = lake_market.query_dataset(
        "etf_daily",
        clock=clock,
        start=start,
        end=end,
        instrument_ids=instrument_ids,
    )
    if frame.is_empty():
        return frame
    cols = [c for c in _NAV_COLUMNS if c in frame.columns]
    return (
        frame.select(cols)
        .filter(pl.col("unit_nav").is_not_null())
        .sort(["trade_date", "instrument_id"])
    )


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
        "etf_daily",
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
    version_id = lake_market.version_id("etf_daily")
    measured_start: str | None = None
    measured_end: str | None = None
    missing_acc = 0
    if not rows.is_empty():
        min_d = rows["trade_date"].min()
        max_d = rows["trade_date"].max()
        measured_start = min_d.isoformat() if isinstance(min_d, date) else None
        measured_end = max_d.isoformat() if isinstance(max_d, date) else None
        if "accum_nav" in rows.columns:
            missing_acc = int(rows["accum_nav"].null_count())
    else:
        wm_day = lake_market.latest_business_date("etf_daily")
        measured_end = wm_day.isoformat() if wm_day is not None else None

    gaps: tuple[str, ...] = (
        "覆盖期为当前 QueryClock 可见的单位净值范围。QDII 跨境 ETF 保持滞后遮罩。",
    ) + ((f"累计净值缺失 {missing_acc} 条。",) if missing_acc > 0 else ())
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
