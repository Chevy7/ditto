"""
Dataset-level catalog freshness and provider-snapshot completion policies.

#394 之后精确来源覆盖不再住在 catalog 分区行里:一个 (dataset, source, date)
是否已被摄取完成,由「存在覆盖该日期的 completed provider snapshot」判定;
catalog 只保留数据集级描述行。本模块是这两类事实的应用层策略家。
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, timedelta
from hashlib import sha256
from typing import Literal, Protocol
from zoneinfo import ZoneInfo

import orjson
from ditto_data.catalog import (
    DataCatalogEntry,
    DataCatalogReader,
    default_dataset_metadata,
)
from ditto_data.catalog.dataset_spec import (
    ETF_DAILY_MARKET_CLASSIFIED_DATES,
    ETF_TRADE_IDENTITY_REQUIRED_DATASETS,
    HK_HOLD_QUARTERLY_REGIME_START,
    MARKET_ONLY_INGESTION_LOG_DATASETS,
    expects_rows_for_market_request,
    pledge_report_date,
)
from ditto_data.catalog.snapshot_completion import (
    SNAPSHOT_WRITE_QUALITY_LEVELS,
    attests_equivalent_quality,
    canonical_write_identity,
    completed_snapshots,
    margin_market_covers_date,
    snapshot_completion_times,
)
from ditto_data.catalog.source_health_evidence import SourceHealthEvidenceReader
from ditto_data.catalog.source_snapshot import (
    EQUIVALENT_QUALITY_BASIS,
    ProviderSnapshot,
    ProviderSnapshotReader,
    report_period_gaps_for_snapshot,
    research_withdrawn_for_snapshot,
)
from ditto_data.ingestion.partition_state import (
    PartitionCheckpoint,
    PartitionLifecycleReader,
    PartitionLifecycleStatus,
)
from ditto_data.models.ingestion import IngestionLog, IngestionStatus
from ditto_data.quality.quality_types import WriteQualityLevel

from ditto_application.exceptions import AppQueryError

type CatalogFreshnessStatus = Literal[
    "fresh",
    "stale",
    "missing",
    "not_applicable",
]
type ObservationExemption = Literal["cycle_not_applicable", "regime_not_applicable"]

__all__ = [
    "CatalogAsOfSnapshot",
    "CatalogFreshnessAssessment",
    "CatalogFreshnessStatus",
    "PersistedIngestionEvidenceVerifier",
    "SourceCoverageEvidence",
    "aggregate_source_snapshot_ids",
    "assess_catalog_freshness",
    "completed_covering_snapshot",
    "covering_snapshots",
    "dataset_namespace",
    "has_pending_date",
    "latest_catalog_entry_for_dataset",
    "market_context_snapshot_ids",
    "observed_at",
    "observed_snapshot_ids",
    "pledge_report_pending",
    "select_ingestion_source",
    "select_source_from_coverage",
    "snapshot_asof_evidence",
    "snapshot_repair_priority",
    "source_coverage_evidence",
    "source_coverage_for_scope",
    "visible_completed_snapshots",
]


class _IngestionLogReader(Protocol):
    def get_log(
        self,
        dataset: str,
        source: str,
        trade_date: str,
    ) -> IngestionLog | None: ...

    def list_ingested_dates(
        self,
        dataset: str,
        source: str,
        status: IngestionStatus | None = None,
    ) -> list[str]: ...


@dataclass(frozen=True, slots=True)
class CatalogFreshnessAssessment:
    """Freshness assessment for one dataset-level catalog entry."""

    status: CatalogFreshnessStatus
    sla_hours: int | None
    entry: DataCatalogEntry | None = None


@dataclass(frozen=True, slots=True)
class CatalogAsOfSnapshot:
    """Cumulative provider-snapshot provenance selected under a signal-date cutoff."""

    effective_partition_date: str
    source_snapshot_id: str
    source_snapshot_ids: tuple[str, ...]
    row_count: int
    freshness_sla_hours: int


@dataclass(frozen=True, slots=True)
class SourceCoverageEvidence:
    """Completion-fact evidence for one (dataset, source, trade_date)."""

    source: str
    status: CatalogFreshnessStatus
    sla_hours: int | None
    snapshot: ProviderSnapshot | None = None
    completed_at: datetime | None = None
    latest_observation: ProviderSnapshot | None = None
    latest_log: IngestionLog | None = None
    write_pending: bool = False
    exact_observation: bool = False

    @property
    def observed(self) -> bool:
        """Whether there is direct evidence that this business key was attempted."""
        return (
            self.latest_log is not None
            or self.latest_observation is not None
            or self.write_pending
        )

    @property
    def attempted_on_request_date(self) -> bool:
        """Whether an attempt is tied to the specific business date."""
        return self.latest_log is not None or self.exact_observation


def observation_exemption(
    dataset: str, trade_date: str, trading_days: Callable[[str, str], list[str]] | None
) -> ObservationExemption | None:
    """Identify documented days without a required daily observation."""
    day = date.fromisoformat(trade_date)
    if dataset in {"futures_basic", "industry_classification"}:
        return "cycle_not_applicable"
    tomorrow = day + timedelta(days=1)
    if (
        dataset == "hk_hold"
        and day >= HK_HOLD_QUARTERLY_REGIME_START
        and (tomorrow.month == day.month or day.month not in (3, 6, 9, 12))
    ):
        return "regime_not_applicable"
    if dataset == "index_weight" and trading_days is not None:
        next_days = trading_days(
            tomorrow.isoformat(), (day + timedelta(days=14)).isoformat()
        )
        if next_days and next_days[0][:7] == day.isoformat()[:7]:
            return "cycle_not_applicable"
    return None


def pledge_report_pending(trade_date: str, today: date) -> bool:
    """Keep the Friday report pending through the following publication week."""
    period = pledge_report_date(date.fromisoformat(trade_date))
    return period <= today < period + timedelta(days=10)


def assess_catalog_freshness(
    *,
    dataset: str,
    catalog_entry: DataCatalogEntry | None,
    now: Callable[[], datetime] | None = None,
) -> CatalogFreshnessAssessment:
    """Assess a dataset-level catalog entry against the dataset freshness SLA."""
    metadata = default_dataset_metadata().get(dataset)
    freshness_sla_hours = metadata.freshness_sla_hours if metadata is not None else None
    if freshness_sla_hours is None:
        return CatalogFreshnessAssessment(
            status="not_applicable",
            sla_hours=None,
            entry=catalog_entry,
        )
    if catalog_entry is None:
        return CatalogFreshnessAssessment(
            status="missing",
            sla_hours=freshness_sla_hours,
        )

    freshness_age = _ensure_aware_utc((now or _utcnow)()) - _ensure_aware_utc(
        catalog_entry.freshness_at
    )
    status: CatalogFreshnessStatus = (
        "fresh" if freshness_age <= timedelta(hours=freshness_sla_hours) else "stale"
    )
    return CatalogFreshnessAssessment(
        status=status,
        sla_hours=freshness_sla_hours,
        entry=catalog_entry,
    )


def latest_catalog_entry_for_dataset(
    reader: DataCatalogReader,
    dataset: str,
) -> DataCatalogEntry | None:
    """Return the freshest dataset-level catalog row for a dataset."""
    entries = (
        entry
        for entry in reader.list_assets()
        if entry.asset.dataset_id == dataset and not entry.asset.partition_keys
    )
    return max(entries, key=_catalog_entry_freshness_sort_key, default=None)


def observed_at(snapshot: ProviderSnapshot) -> datetime:
    """Latest observation event time, falling back to content visibility."""
    if snapshot.observations:
        return snapshot.observations[-1]
    return snapshot.created_at


_INSTRUMENT_DATE_PARTS = 3  # source ticker, start, end for direct repairs


def _instrument_partition(chunk_id: str, source: str, dataset: str) -> bool:
    original = chunk_id.split(":revision:", 1)[0]
    return ":instrument:" in original or (
        original.startswith(f"partition:{source}:{dataset}:")
        and len(original.removeprefix(f"partition:{source}:{dataset}:").split(":"))
        == _INSTRUMENT_DATE_PARTS
    )


def has_pending_date(
    lifecycle: PartitionLifecycleReader,
    *,
    dataset: str,
    source: str,
    trade_date: str,
    snapshots: ProviderSnapshotReader | None = None,
) -> bool:
    """Fence unresolved writes until a newer market receipt attests this day."""
    as_of = _utcnow()
    pending = tuple(
        item
        for item in lifecycle.list_incomplete(dataset_id=dataset, source=source)
        if _pending_for_date(item, trade_date)
    )
    if not pending:
        return False
    if snapshots is None or any(item.is_active_write_intent(as_of) for item in pending):
        return True
    covering = covering_snapshots(
        snapshots, dataset=dataset, source=source, trade_date=trade_date
    )
    completed = snapshot_completion_times(
        covering, lifecycle.list_complete(dataset_id=dataset, source=source)
    )
    return _pending_after_repair(
        pending, covering, completed, dataset, trade_date, as_of
    )


def _pending_for_date(item: PartitionCheckpoint, trade_date: str) -> bool:
    if item.chunk_id.startswith("margin-requalification:"):
        return False
    if item.status is PartitionLifecycleStatus.PLANNED:
        if item.error_code in {"DQ_BLOCKED", "WRITE_REJECTED"}:
            return False
        if item.payload_id is None and item.error_code in {
            "RATE_LIMIT",
            "NETWORK_ERROR",
            "FETCH_ERROR",
            "FUND_DISCLOSURE_TAIL_UNVERIFIED",
        }:
            return False  # The fetch failed before a payload write was planned.
    if (
        item.dataset_id == "margin_trading"
        and item.status is PartitionLifecycleStatus.PAYLOAD_COMMITTED
        and item.error_code in {"MARGIN_COVERAGE_PENDING", "CHUNK_DAY_FETCH_FAILED"}
    ):
        return False  # The rejected margin batch retains raw evidence only.
    return item.request_start <= trade_date <= item.request_end and (
        item.dataset_id not in MARKET_ONLY_INGESTION_LOG_DATASETS
        or not _instrument_partition(item.chunk_id, item.source, item.dataset_id)
    )


def _pending_after_repair(
    pending: tuple[PartitionCheckpoint, ...],
    observed: tuple[ProviderSnapshot, ...],
    completed: Mapping[str, datetime],
    dataset: str,
    trade_date: str,
    as_of: datetime,
) -> bool:
    if not pending:
        return False
    covering = _market_snapshots(observed, dataset=dataset, trade_date=trade_date)
    latest_repair = max(
        (
            completed[item.snapshot_id]
            for item in covering
            if item.snapshot_id in completed
            and not _is_margin_requalification(item)
            and _market_scope_qualified(item, trade_date)
        ),
        default=datetime.min.replace(tzinfo=UTC),
    )
    return any(
        item.is_active_write_intent(as_of) or item.updated_at >= latest_repair
        for item in pending
    )


def covering_snapshots(
    snapshots: ProviderSnapshotReader,
    *,
    dataset: str,
    source: str,
    trade_date: str,
) -> tuple[ProviderSnapshot, ...]:
    """Snapshots proving market-wide coverage, never a restricted request."""
    target = _parse_iso_date(trade_date)
    if target is None:
        return ()
    return _market_snapshots(
        snapshots.list_snapshots(
            dataset_id=dataset, source=source, covering_date=target
        ),
        dataset=dataset,
        trade_date=trade_date,
    )


def _market_snapshots(
    candidates: tuple[ProviderSnapshot, ...], *, dataset: str, trade_date: str
) -> tuple[ProviderSnapshot, ...]:
    target = _parse_iso_date(trade_date)
    if target is None:
        return ()
    requires_rows = expects_rows_for_market_request(dataset, trade_date)
    covering: list[ProviderSnapshot] = []
    for snapshot in candidates:
        start = _parse_iso_date(snapshot.request_start)
        end = _parse_iso_date(snapshot.request_end)
        if start is None or end is None or not start <= target <= end:
            continue
        written = canonical_write_identity(snapshot)
        if (
            snapshot.ambiguous_dividend_day
            or snapshot.known_report_period_gaps
            or not snapshot.market_wide
            or (
                requires_rows
                and snapshot.row_count == 0
                and dataset != "margin_trading"
            )
            or (
                dataset == "fund_share"
                and (written is None or written[1] != snapshot.row_count)
            )
            or (
                dataset in ETF_TRADE_IDENTITY_REQUIRED_DATASETS
                and written is not None
                and written[1] != snapshot.row_count
            )
        ):
            continue
        covering.append(snapshot)
    return tuple(covering)


def _market_scope_qualified(snapshot: ProviderSnapshot, trade_date: str) -> bool:
    """Require date-level proof where a broad market receipt can hide a gap."""
    if snapshot.dataset_id == "margin_trading":
        return margin_market_covers_date(snapshot, trade_date)
    return (
        snapshot.dataset_id != "etf_daily"
        or snapshot.source != "tushare"
        or trade_date
        in dict(snapshot.response_metadata)
        .get(ETF_DAILY_MARKET_CLASSIFIED_DATES, "")
        .split(",")
    )


def snapshot_write_quality_levels(
    snapshot: ProviderSnapshot | None,
) -> tuple[WriteQualityLevel, ...]:
    """Read the write-time levels actually recorded with a snapshot."""
    if snapshot is None:
        return ()
    levels: dict[str, tuple[WriteQualityLevel, ...]] = {
        "l1": ("l1",),
        "l2": ("l2",),
        "l1,l2": ("l1", "l2"),
    }
    return levels.get(
        dict(snapshot.response_metadata).get(SNAPSHOT_WRITE_QUALITY_LEVELS, ""), ()
    )


def completed_covering_snapshot(
    snapshots: ProviderSnapshotReader,
    lifecycle: PartitionLifecycleReader,
    *,
    dataset: str,
    source: str,
    trade_date: str,
) -> ProviderSnapshot | None:
    """Latest observed completed snapshot covering one date, if any."""
    if has_pending_date(
        lifecycle,
        dataset=dataset,
        source=source,
        trade_date=trade_date,
        snapshots=snapshots,
    ):
        return None
    completed = completed_snapshots(
        covering_snapshots(
            snapshots,
            dataset=dataset,
            source=source,
            trade_date=trade_date,
        ),
        lifecycle,
    )
    return max(
        (item for item in completed if _market_scope_qualified(item, trade_date)),
        key=_market_receipt_order,
        default=None,
    )


def source_coverage_evidence(
    snapshots: ProviderSnapshotReader,
    lifecycle: PartitionLifecycleReader,
    *,
    dataset: str,
    source: str,
    trade_date: str,
) -> SourceCoverageEvidence:
    """
    Completion-fact status for one source at one date.

    fresh — a completed snapshot covers the date (已覆盖,可跳过重复摄取);
    stale — snapshots were requested for the date but none completed (需重试);
    missing — no snapshot ever covered the date (可摄取);
    not_applicable — the dataset has no registered freshness/coverage contract.
    """
    metadata = default_dataset_metadata().get(dataset)
    sla_hours = metadata.freshness_sla_hours if metadata is not None else None
    if sla_hours is None:
        return SourceCoverageEvidence(
            source=source,
            status="not_applicable",
            sla_hours=None,
        )
    target = _parse_iso_date(trade_date)
    candidates = (
        snapshots.list_snapshots(
            dataset_id=dataset, source=source, covering_date=target
        )
        if target is not None
        else ()
    )
    completed = snapshot_completion_times(
        candidates, lifecycle.list_complete(dataset_id=dataset) if candidates else ()
    )
    return _assess_source_coverage(
        dataset,
        source,
        trade_date,
        sla_hours,
        candidates,
        completed,
        pending=has_pending_date(
            lifecycle,
            dataset=dataset,
            source=source,
            trade_date=trade_date,
            snapshots=snapshots,
        ),
    )


def _assess_source_coverage(
    dataset: str,
    source: str,
    trade_date: str,
    sla_hours: int,
    observed: tuple[ProviderSnapshot, ...],
    completed: Mapping[str, datetime],
    *,
    pending: bool,
) -> SourceCoverageEvidence:
    target = _parse_iso_date(trade_date)
    market = tuple(
        item
        for item in observed
        if item.market_wide
        and target is not None
        and (start := _parse_iso_date(item.request_start)) is not None
        and (end := _parse_iso_date(item.request_end)) is not None
        and start <= target <= end
    )
    actual = tuple(item for item in market if not _is_margin_requalification(item))
    latest = max(actual, key=_source_observation_order, default=None)
    exact = any(item.request_end == trade_date for item in actual)
    if pending:
        return SourceCoverageEvidence(
            source,
            "stale",
            sla_hours,
            latest_observation=latest,
            write_pending=True,
            exact_observation=exact,
        )
    covering = _market_snapshots(market, dataset=dataset, trade_date=trade_date)
    if not covering:
        return SourceCoverageEvidence(
            source,
            "missing",
            sla_hours,
            latest_observation=latest,
            exact_observation=exact,
        )
    snapshot = max(
        (
            item
            for item in covering
            if item.snapshot_id in completed
            and _market_scope_qualified(item, trade_date)
        ),
        key=_market_receipt_order,
        default=None,
    )
    if snapshot is None:
        return SourceCoverageEvidence(
            source,
            "stale",
            sla_hours,
            latest_observation=latest,
            exact_observation=exact,
        )
    return SourceCoverageEvidence(
        source,
        "fresh",
        sla_hours,
        snapshot,
        completed[snapshot.snapshot_id],
        latest,
        exact_observation=exact,
    )


def _source_observation_order(snapshot: ProviderSnapshot) -> tuple[datetime, str]:
    return observed_at(snapshot), snapshot.snapshot_id


def _is_margin_requalification(snapshot: ProviderSnapshot) -> bool:
    return (
        snapshot.dataset_id == "margin_trading"
        and snapshot.margin_requalified_from is not None
    )


def _market_receipt_order(snapshot: ProviderSnapshot) -> tuple[bool, datetime, str]:
    """Prefer a direct supplier receipt to a later qualification of older bytes."""
    return not _is_margin_requalification(snapshot), *_source_observation_order(
        snapshot
    )


def source_coverage_for_scope(
    reader: SourceHealthEvidenceReader,
    keys: tuple[tuple[str, str], ...],
    trade_dates: tuple[str, ...],
) -> dict[tuple[str, str, str], SourceCoverageEvidence]:
    """Assess all request keys from one set of scoped storage facts."""
    as_of = _utcnow()
    facts = reader(keys, trade_dates)
    pending: dict[tuple[str, str], list[PartitionCheckpoint]] = defaultdict(list)
    snapshots: dict[tuple[str, str], list[ProviderSnapshot]] = defaultdict(list)
    for item in facts.pending:
        pending[item.dataset_id, item.source].append(item)
    for item in facts.snapshots:
        snapshots[item.dataset_id, item.source].append(item)
    completed = snapshot_completion_times(facts.snapshots, facts.completions)
    logs = {(log.dataset, log.source, log.trade_date): log for log in facts.logs}
    assessments: dict[tuple[str, str, str], SourceCoverageEvidence] = {}
    for dataset, source in keys:
        metadata = default_dataset_metadata().get(dataset)
        sla_hours = metadata.freshness_sla_hours if metadata is not None else None
        observed = tuple(snapshots[dataset, source])
        for day in trade_dates:
            if sla_hours is None:
                evidence = SourceCoverageEvidence(source, "not_applicable", None)
            else:
                evidence = _assess_source_coverage(
                    dataset,
                    source,
                    day,
                    sla_hours,
                    observed,
                    completed,
                    pending=_pending_after_repair(
                        tuple(
                            item
                            for item in pending[dataset, source]
                            if _pending_for_date(item, day)
                        ),
                        observed,
                        completed,
                        dataset,
                        day,
                        as_of,
                    ),
                )
            assessments[dataset, source, day] = replace(
                evidence, latest_log=logs.get((dataset, source, day))
            )
    return assessments


def snapshot_request_scope(snapshot: ProviderSnapshot) -> tuple[str, str, str]:
    """Identity shared by successive responses to the same provider request."""
    return (
        snapshot.request_start,
        snapshot.request_end,
        snapshot.request_parameters_hash,
    )


def visible_completed_snapshots(
    snapshots: ProviderSnapshotReader,
    lifecycle: PartitionLifecycleReader,
    *,
    dataset: str,
    source: str,
    cutoff: date,
) -> tuple[ProviderSnapshot, ...]:
    """
    Completed snapshots with request_end ≤ cutoff that carry observations.

    可见性锚定 #393 观察账本:快照必须已被本地观察(事件存在)才可参与
    聚合;行级内容可知性由 sparse PIT cutoff 校验保证,历史回补的快照
    不会因观察时间晚于信号日而被排除(与旧分区日期语义一致)。
    """
    visible: list[ProviderSnapshot] = []
    for snapshot in completed_snapshots(
        snapshots.list_snapshots(dataset_id=dataset, source=source), lifecycle
    ):
        request_end = _parse_iso_date(snapshot.request_end)
        if request_end is None or request_end > cutoff:
            continue
        if (
            snapshot.ambiguous_dividend_day
            or snapshot.known_report_period_gaps
            or snapshot.research_withdrawn
            or not snapshot.observations
        ):
            continue
        visible.append(snapshot)
    active: dict[tuple[str, str, str], ProviderSnapshot] = {}
    for snapshot in visible:
        scope = snapshot_request_scope(snapshot)
        previous = active.get(scope)
        if previous is None or observed_at(snapshot) > observed_at(previous):
            active[scope] = snapshot
        elif (
            observed_at(snapshot) == observed_at(previous)
            and snapshot.snapshot_id != previous.snapshot_id
        ):
            # Conflicting observations cannot establish an authoritative revision.
            return ()
    return tuple(active.values())


def snapshot_asof_evidence(
    *,
    snapshots: ProviderSnapshotReader,
    lifecycle: PartitionLifecycleReader,
    dataset: str,
    source: str,
    signal_date: str,
) -> CatalogAsOfSnapshot | None:
    """Aggregate all visible completed deltas at D under the dataset PIT SLA."""
    cutoff = _parse_iso_date(signal_date)
    if cutoff is None:
        return None
    metadata = default_dataset_metadata().get(dataset)
    sla_hours = metadata.freshness_sla_hours if metadata is not None else None
    if sla_hours is None:
        return None
    components = visible_completed_snapshots(
        snapshots,
        lifecycle,
        dataset=dataset,
        source=source,
        cutoff=cutoff,
    )
    if not components:
        return None
    effective_date = max(
        date.fromisoformat(snapshot.request_end) for snapshot in components
    )
    if (cutoff - effective_date).days * 24 > sla_hours:
        return None
    snapshot_ids = tuple(sorted({item.snapshot_id for item in components}))
    aggregate_id = aggregate_source_snapshot_ids(snapshot_ids)
    if aggregate_id is None:
        return None
    return CatalogAsOfSnapshot(
        effective_partition_date=effective_date.isoformat(),
        source_snapshot_id=aggregate_id,
        source_snapshot_ids=snapshot_ids,
        row_count=sum(item.row_count for item in components),
        freshness_sla_hours=sla_hours,
    )


def observed_snapshot_ids(
    snapshots: ProviderSnapshotReader,
    lifecycle: PartitionLifecycleReader,
    *,
    dataset_ids: tuple[str, ...],
    knowledge_cutoff: datetime,
    request_windows: Mapping[str, tuple[date, date]] | None = None,
) -> tuple[str, ...]:
    """Snapshot identities completed and already observed by the cutoff."""
    identities: set[str] = set()
    for dataset_id in dataset_ids:
        window = request_windows.get(dataset_id) if request_windows else None
        candidates = (
            snapshot
            for snapshot in snapshots.list_snapshots(dataset_id=dataset_id)
            if snapshot.created_at <= knowledge_cutoff
            and not _is_margin_requalification(snapshot)
            and (
                not snapshot.observations
                or any(
                    observed <= knowledge_cutoff for observed in snapshot.observations
                )
            )
            and snapshot.payload_retained
            and not report_period_gaps_for_snapshot(snapshot.snapshot_id)
            and not research_withdrawn_for_snapshot(snapshot.snapshot_id)
            and _overlaps_request_window(snapshot, window)
        )
        identities.update(
            snapshot.snapshot_id
            for snapshot in completed_snapshots(
                candidates,
                lifecycle,
                completed_before=knowledge_cutoff,
            )
        )
    return tuple(sorted(identities))


def market_context_snapshot_ids(
    snapshots: ProviderSnapshotReader,
    lifecycle: PartitionLifecycleReader,
    *,
    as_of: datetime,
    knowledge_cutoff: datetime,
) -> tuple[str, ...]:
    """Resolve the ordinary market-context view's recent daily evidence."""
    if as_of.utcoffset() is None or knowledge_cutoff.utcoffset() is None:
        raise AppQueryError("market context requires timezone-aware cutoffs")
    through = as_of.astimezone(ZoneInfo("Asia/Shanghai")).date()
    return observed_snapshot_ids(
        snapshots,
        lifecycle,
        dataset_ids=(
            "stock_daily",
            "index_daily",
            "macro_indicators",
            "global_index_daily",
        ),
        knowledge_cutoff=knowledge_cutoff,
        request_windows={
            "stock_daily": (through - timedelta(days=14), through),
            "index_daily": (through - timedelta(days=60), through),
        },
    )


def _overlaps_request_window(
    snapshot: ProviderSnapshot, window: tuple[date, date] | None
) -> bool:
    if window is None:
        return True
    start = _parse_iso_date(snapshot.request_start)
    end = _parse_iso_date(snapshot.request_end)
    # Unknown bounds cannot safely exclude a snapshot from the default search.
    return start is None or end is None or (start <= window[1] and end >= window[0])


def aggregate_source_snapshot_ids(snapshot_ids: tuple[str, ...]) -> str | None:
    """Build the stable aggregate ID shared by PIT ingestion evidence."""
    normalized = tuple(sorted(set(snapshot_ids)))
    if not normalized:
        return None
    if len(normalized) == 1:
        return normalized[0]
    digest = sha256(orjson.dumps(normalized)).hexdigest()
    return f"snapshot-set:sha256:{digest}"


@dataclass(frozen=True, slots=True)
class PersistedIngestionEvidenceVerifier:
    """
    Bind serialized ingestion evidence to durable snapshot and log facts.

    三方交叉验证:success log × snapshot 的 canonical write binding ×
    snapshot_completed。原始 payload 与 canonical 输出分别保留自己的
    checksum/row_count；日志必须匹配同一次完成写入绑定的 canonical 身份。
    """

    snapshots: ProviderSnapshotReader
    lifecycle: PartitionLifecycleReader
    ingestion_logs: _IngestionLogReader

    def verify_exact_date(
        self,
        *,
        dataset: str,
        source: str,
        trade_date: str,
        checksum: str,
        row_count: int,
        expected_quality: tuple[str, ...]
        | Literal["equivalent_constraints"]
        | None = None,
    ) -> bool:
        """Verify one non-sparse result against its completed snapshot facts."""
        snapshot = self.matching_snapshot(
            dataset=dataset,
            source=source,
            trade_date=trade_date,
            checksum=checksum,
            row_count=row_count,
        )
        if snapshot is None:
            return False
        if expected_quality == EQUIVALENT_QUALITY_BASIS:
            return attests_equivalent_quality(snapshot)
        return (
            expected_quality is None
            or snapshot_write_quality_levels(snapshot) == expected_quality
        )

    def matching_snapshot(
        self,
        *,
        dataset: str,
        source: str,
        trade_date: str,
        checksum: str,
        row_count: int,
    ) -> ProviderSnapshot | None:
        """Return the exact completed snapshot attested by the date log."""
        if has_pending_date(
            self.lifecycle,
            dataset=dataset,
            source=source,
            trade_date=trade_date,
            snapshots=self.snapshots,
        ):
            return None
        if type(checksum) is not str or not checksum:
            return None
        if type(row_count) is not int:
            return None
        log = self.ingestion_logs.get_log(
            dataset=dataset,
            source=source,
            trade_date=trade_date,
        )
        if (
            log is None
            or log.status is not IngestionStatus.SUCCESS
            or log.checksum != checksum
            or log.rows != row_count
        ):
            return None
        return max(
            (
                snapshot
                for snapshot in completed_snapshots(
                    covering_snapshots(
                        self.snapshots,
                        dataset=dataset,
                        source=source,
                        trade_date=trade_date,
                    ),
                    self.lifecycle,
                )
                if _market_scope_qualified(snapshot, trade_date)
                and canonical_write_identity(snapshot) == (checksum, row_count)
            ),
            key=lambda item: (observed_at(item), item.snapshot_id),
            default=None,
        )

    def verify_asof_snapshot(
        self,
        *,
        dataset: str,
        source: str,
        signal_date: str,
        expected_snapshot_ids: tuple[str, ...],
        expected_row_count: int,
    ) -> bool:
        """Verify every component of one cumulative sparse PIT snapshot."""
        if type(expected_row_count) is not int:
            return False
        cutoff = _parse_iso_date(signal_date)
        if cutoff is None:
            return False
        components = visible_completed_snapshots(
            self.snapshots,
            self.lifecycle,
            dataset=dataset,
            source=source,
            cutoff=cutoff,
        )
        if tuple(sorted({item.snapshot_id for item in components})) != tuple(
            sorted(set(expected_snapshot_ids))
        ):
            return False
        attested_payloads = self._success_payloads(dataset=dataset, source=source)
        return sum(item.row_count for item in components) == expected_row_count and all(
            canonical_write_identity(item) in attested_payloads for item in components
        )

    def _success_payloads(
        self,
        *,
        dataset: str,
        source: str,
    ) -> set[tuple[str, int]]:
        """Content identities proven by durable success logs."""
        payloads: set[tuple[str, int]] = set()
        for trade_date in self.ingestion_logs.list_ingested_dates(
            dataset,
            source,
            IngestionStatus.SUCCESS,
        ):
            log = self.ingestion_logs.get_log(dataset, source, trade_date)
            if (
                log is not None
                and log.status is IngestionStatus.SUCCESS
                and isinstance(log.checksum, str)
                and log.checksum
                and isinstance(log.rows, int)
                and not isinstance(log.rows, bool)
                and log.rows >= 0
            ):
                payloads.add((log.checksum, log.rows))
        return payloads


def snapshot_repair_priority(
    *,
    logs: _IngestionLogReader,
    dataset: str,
    source: str,
    trade_date: str,
) -> tuple[int, str, str]:
    """
    Sort failed dates for repair: never-attempted first, then fewest attempts.

    #394 之后精确日期条目不再存在,排序锚定 success log 的尝试簿记。
    """
    log = logs.get_log(dataset, source, trade_date)
    if log is None:
        return (0, "", trade_date)
    return (log.attempts, log.last_attempt_at or "", trade_date)


def select_ingestion_source(
    *,
    dataset: str,
    trade_date: str,
    available_sources: tuple[str, ...],
    snapshots: ProviderSnapshotReader | None = None,
    lifecycle: PartitionLifecycleReader | None = None,
    source_health_reader: SourceHealthEvidenceReader | None = None,
) -> str:
    """Select the runtime source that should drive this ingestion request."""
    normalized_sources = tuple(
        dict.fromkeys(source.lower() for source in available_sources)
    )
    if not normalized_sources:
        msg = "available_sources must not be empty"
        raise ValueError(msg)

    metadata = default_dataset_metadata().get(dataset)
    supported_sources = (
        metadata.supported_sources if metadata is not None else normalized_sources
    )
    candidates = tuple(
        source for source in supported_sources if source in normalized_sources
    )
    if not candidates:
        return normalized_sources[0]

    default_source = (
        metadata.default_source
        if metadata is not None and metadata.default_source in candidates
        else candidates[0]
    )
    if source_health_reader is not None:
        keys = tuple((dataset, source) for source in candidates)
        evidence = source_coverage_for_scope(source_health_reader, keys, (trade_date,))
        assessments = tuple(
            evidence[dataset, source, trade_date] for source in candidates
        )
    elif snapshots is not None and lifecycle is not None:
        assessments = tuple(
            source_coverage_evidence(
                snapshots,
                lifecycle,
                dataset=dataset,
                source=source,
                trade_date=trade_date,
            )
            for source in candidates
        )
    else:
        return default_source

    return select_source_from_coverage(assessments, default_source)


def select_source_from_coverage(
    assessments: tuple[SourceCoverageEvidence, ...], default_source: str
) -> str:
    """Prefer completed sources, then sources eligible for a new ingestion."""
    for status in ("fresh", "missing", "stale", "not_applicable"):
        for assessment in assessments:
            if assessment.status == status:
                return assessment.source
    return default_source


def dataset_namespace(dataset: str) -> str:
    """Return the catalog namespace for a known dataset."""
    metadata = default_dataset_metadata().get(dataset)
    if metadata is None:
        return "data"
    return metadata.domain


def _catalog_entry_freshness_sort_key(
    entry: DataCatalogEntry,
) -> tuple[datetime, str, str, tuple[str, ...]]:
    return (
        _ensure_aware_utc(entry.freshness_at),
        entry.storage_uri,
        entry.asset.namespace,
        entry.asset.partition_keys,
    )


def _parse_iso_date(value: str) -> date | None:
    try:
        return date.fromisoformat(value)
    except ValueError:
        return None


def _utcnow() -> datetime:
    return datetime.now(UTC)


def _ensure_aware_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)
