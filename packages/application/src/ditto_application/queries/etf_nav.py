"""Read ETF disclosure versions from one bound standard publication."""

from dataclasses import dataclass
from datetime import UTC, datetime
from zoneinfo import ZoneInfo

import polars as pl
from ditto_data.services.canonical_data import (
    BoundPublication,
    CanonicalDataService,
    CanonicalRead,
)

from ditto_application.exceptions import AppQueryError
from ditto_application.published_history import ETF_NAV_DATASET
from ditto_application.queries.dataset_coverage import DatasetCoverageView

_SHANGHAI = ZoneInfo("Asia/Shanghai")


@dataclass(frozen=True, slots=True)
class EtfNavDisplay:
    """A display query and coverage measured from the same publication."""

    rows: pl.DataFrame
    coverage: DatasetCoverageView
    data_version_id: str | None


def read_etf_nav_display(
    canonical: CanonicalDataService | None,
    window: CanonicalRead,
    *,
    cutoff: datetime | None = None,
) -> EtfNavDisplay:
    """Select the current standard version once for display or PIT-cutoff reads."""
    now = datetime.now(UTC)
    effective_cutoff = cutoff if cutoff is not None else now
    is_latest_display = cutoff is None
    version = canonical.current_version_id(ETF_NAV_DATASET) if canonical else None
    if canonical is None or version is None:
        return EtfNavDisplay(
            pl.DataFrame(),
            DatasetCoverageView(
                ETF_NAV_DATASET,
                "market",
                "empty",
                None,
                None,
                ("暂无已完成的 ETF 净值标准发布。",),
                None,
                effective_cutoff.astimezone(_SHANGHAI).date(),
                "observation",
            ),
            None,
        )
    publication = canonical.bind(version, scope_key=ETF_NAV_DATASET)
    inputs = publication.manifest.inputs
    start = inputs.context.get("measured_start")
    end = inputs.context.get("measured_end")
    missing_acc = inputs.context.get("missing_acc_nav")
    unknown = inputs.context.get("unknown_disclosures")
    return EtfNavDisplay(
        read_etf_nav(
            canonical,
            publication,
            window,
            cutoff=effective_cutoff,
            latest_display=is_latest_display,
        ),
        DatasetCoverageView(
            dataset=ETF_NAV_DATASET,
            domain="market",
            status="partial",
            measured_start=start if isinstance(start, str) else None,
            measured_end=end if isinstance(end, str) else None,
            gaps=(
                "覆盖期为标准发布中已观察到的单位净值范围。各标的披露时间与缺口以查询结果为准。",
                f"累计净值缺失 {missing_acc} 条。",
                f"披露日期未知 {unknown} 条在实际到件后供展示。",
            ),
            notes="图表展示最新可见单位净值。历史研究另按请求截止和披露证据核验。",
            measured_at=inputs.source_cutoff.astimezone(_SHANGHAI).date(),
            knowledge_axis="observation",
        ),
        version,
    )


def read_etf_nav(
    canonical: CanonicalDataService,
    publication: BoundPublication,
    window: CanonicalRead,
    *,
    cutoff: datetime,
    latest_display: bool = False,
) -> pl.DataFrame:
    """Resolve the latest visible disclosure for each instrument and NAV date."""
    if cutoff.utcoffset() is None:
        raise AppQueryError("ETF NAV requires an aware visibility cutoff")
    dataset = publication.manifest.datasets[ETF_NAV_DATASET]
    if not dataset.files_for_window(window.start, window.end):
        canonical.assert_usable(publication.version_id)
        return pl.DataFrame()
    local_day = cutoff.astimezone(_SHANGHAI).date()
    visible = (pl.col("available_at") <= cutoff.astimezone(UTC)) & (
        pl.col("trade_date") <= local_day
    )
    if not latest_display:
        visible &= pl.col("disclosed_on") >= pl.col("trade_date")
    return (
        canonical.read(publication, ETF_NAV_DATASET, window)
        .filter(visible)
        .sort("disclosed_on", "available_at")
        .unique(("instrument_id", "trade_date"), keep="last")
        .sort("trade_date", "instrument_id")
    )
