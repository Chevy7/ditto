"""Bind qualified close releases and retained observations for workstation use."""

from dataclasses import dataclass
from datetime import UTC, date, datetime, time
from math import isfinite
from zoneinfo import ZoneInfo

import polars as pl
from ditto_data.catalog.exchange_fund_share import EXCHANGE_FUND_SHARE_SOURCE
from ditto_data.catalog.snapshot_completion import (
    attests_empty_provider_response,
    completed_snapshots,
    is_completed_checkpoint,
)
from ditto_data.catalog.snapshot_reader import SnapshotReadService
from ditto_data.catalog.source_snapshot import ProviderSnapshot, ProviderSnapshotReader
from ditto_data.catalog.workstation_baseline import (
    BaselineObservation,
    WorkstationBaseline,
)
from ditto_data.ingestion.partition_state import PartitionLifecycleReader
from ditto_data.services.canonical_data import CanonicalDataService, CanonicalRead

from ditto_application.fund_share_coverage import FundShareCoverage
from ditto_application.processes.ingestion.advance_history import CLOSE_ETF_HISTORY
from ditto_application.processes.ingestion.historical_members import (
    FULL_A_SHARE_HISTORY,
)
from ditto_application.published_history import PublishedHistoryScope

_SHANGHAI = ZoneInfo("Asia/Shanghai")
_OBSERVATION_DATASETS = (
    "income_statement",
    "balance_sheet",
    "cash_flow",
    "earnings_forecast",
    "earnings_express",
    "global_index_daily",
)


@dataclass(frozen=True, slots=True)
class ListedShareObservation:
    """A usable size, its actual date and an optional adjacent-session change."""

    snapshot_id: str
    trade_date: date
    source: str
    shares_10k: float
    change_10k: float | None


class WorkstationBaselineService:
    """Use existing canonical and snapshot readers for one fixed workstation input."""

    def __init__(
        self,
        canonical: CanonicalDataService,
        snapshots: ProviderSnapshotReader,
        lifecycle: PartitionLifecycleReader,
        reads: SnapshotReadService,
        shares: FundShareCoverage,
    ) -> None:
        self._canonical = canonical
        self._snapshots = snapshots
        self._lifecycle = lifecycle
        self._reads = reads
        self._shares = shares

    def baseline(self, baseline_id: str | None = None) -> WorkstationBaseline | None:
        """Resolve the current or explicitly named baseline once for an operation."""
        return self._canonical.workstation_baseline(baseline_id)

    def stage(self, versions: dict[str, str]) -> WorkstationBaseline:
        """Freeze the two qualified scopes and their independently available inputs."""
        stock = self._canonical.bind(
            versions[FULL_A_SHARE_HISTORY], scope_key=FULL_A_SHARE_HISTORY
        )
        stock_day = PublishedHistoryScope.model_validate(
            stock.manifest.inputs.context
        ).end
        observations = tuple(
            self._binding(snapshot)
            for dataset in _OBSERVATION_DATASETS
            if (snapshot := self._latest_market_observation(dataset, stock_day))
            is not None
        )
        shares = self._share_bindings(versions[CLOSE_ETF_HISTORY], datetime.now(UTC))
        return self._canonical.stage_workstation_baseline(
            versions, (*observations, *shares)
        )

    def advance(self, qualified: dict[str, str]) -> None:
        """Advance after close readback while keeping the first activation explicit."""
        active = self.baseline()
        if active is None or not qualified:
            return
        current = self._canonical.current_version_ids()
        versions = {item.scope_key: item.version_id for item in active.publications}
        versions.update(
            (scope, version)
            for scope, version in qualified.items()
            if scope in versions and current.get(scope) == version
        )
        candidate = self.stage(versions)
        if candidate != active:
            self._canonical.activate_workstation_baseline(
                candidate.baseline_id, previous=active.baseline_id
            )

    def read_observation(self, binding: BaselineObservation) -> pl.DataFrame:
        """Read exact retained bytes under their completion and acquisition cutoff."""
        snapshot = self._snapshots.get_snapshot(binding.snapshot_id)
        if (
            snapshot is None
            or snapshot.research_withdrawn
            or (snapshot.dataset_id, snapshot.source, snapshot.checksum)
            != (binding.dataset, binding.source, binding.checksum)
        ):
            raise ValueError("workstation observation is unavailable")
        if not snapshot.payload_retained:
            if self._is_verified_empty(snapshot) and self._binding(snapshot) == binding:
                return pl.DataFrame()
            raise ValueError("workstation observation payload is unavailable")
        frame = self._reads.read(
            binding.snapshot_id, completed_before=binding.knowledge_cutoff
        ).frame
        if "knowledge_date" in frame.columns:
            cutoff = binding.knowledge_cutoff.astimezone(_SHANGHAI).date()
            frame = frame.filter(pl.col("knowledge_date").cast(pl.Date) <= cutoff)
        if "available_at" in frame.columns:
            frame = frame.filter(pl.col("available_at") <= binding.knowledge_cutoff)
        if "trade_date" in frame.columns:
            frame = frame.filter(
                pl.col("trade_date").is_between(binding.first, binding.through)
            )
        return frame

    def listed_share(
        self, baseline: WorkstationBaseline, instrument_id: int, through: date
    ) -> ListedShareObservation | None:
        """Return the latest bound listed share value through the requested session."""
        etf_version = baseline.select((CLOSE_ETF_HISTORY,))[CLOSE_ETF_HISTORY]
        sessions = self._etf_sessions(etf_version)
        bindings = sorted(
            (item for item in baseline.observations if item.dataset == "fund_share"),
            key=lambda item: item.through,
            reverse=True,
        )
        values = [
            (item, value)
            for item in bindings
            if item.through <= through
            and (value := self._share_value(item, instrument_id)) is not None
        ]
        if not values:
            return None
        latest, shares = values[0]
        change = None
        if len(values) > 1:
            previous, prior_shares = values[1]
            day_index = sessions.index(latest.through)
            if (
                day_index > 0
                and sessions[day_index - 1] == previous.through
                and previous.source == latest.source
            ):
                change = shares - prior_shares
        return ListedShareObservation(
            latest.snapshot_id, latest.through, latest.source, shares, change
        )

    def _share_value(
        self, item: BaselineObservation, instrument_id: int
    ) -> float | None:
        frame = self.read_observation(item).filter(
            pl.col("instrument_id") == instrument_id,
            pl.col("trade_date") == item.through,
        )
        value = frame.item(0, "fd_share") if frame.height == 1 else None
        return (
            float(value)
            if isinstance(value, (int, float)) and isfinite(value) and value > 0
            else None
        )

    def _etf_sessions(self, version: str) -> list[date]:
        bound = self._canonical.bind(version, scope_key=CLOSE_ETF_HISTORY)
        scope = PublishedHistoryScope.model_validate(bound.manifest.inputs.context)
        days = self._canonical.read(
            bound,
            "calendar",
            CanonicalRead(
                start=scope.execution_start,
                end=scope.end,
                columns=("trade_date", "is_open"),
            ),
        )
        return sorted(days.filter(pl.col("is_open"))["trade_date"].unique().to_list())

    def _share_bindings(
        self, version: str, checked_at: datetime
    ) -> tuple[BaselineObservation, ...]:
        # Seek the latest qualified date, then try its immediate predecessor.
        latest: BaselineObservation | None = None
        for day in reversed(self._etf_sessions(version)):
            for source in (EXCHANGE_FUND_SHARE_SOURCE, "tushare"):
                snapshot = self._shares.market_receipt(source, day.isoformat())
                if snapshot is None or not self._shares.qualifies(
                    snapshot, day.isoformat()
                ):
                    continue
                binding = self._binding(snapshot, session=day)
                retained = self._reads.read(
                    snapshot.snapshot_id, completed_before=binding.knowledge_cutoff
                ).frame.filter(pl.col("trade_date") == day)
                known = retained["knowledge_date"]
                last = known.max()
                if known.null_count() or not isinstance(last, date):
                    continue
                cutoff = max(
                    binding.knowledge_cutoff,
                    datetime.combine(last, time.min, _SHANGHAI),
                )
                if cutoff > checked_at:
                    continue
                binding = binding.model_copy(update={"knowledge_cutoff": cutoff})
                if latest is not None:
                    return (latest, binding)
                latest = binding
                break
            else:
                if latest is not None:
                    return (latest,)
        return (latest,) if latest is not None else ()

    def _latest_market_observation(
        self, dataset: str, through: date
    ) -> ProviderSnapshot | None:
        eligible = (
            item
            for item in self._snapshots.list_snapshots(
                dataset_id=dataset, source="tushare"
            )
            if item.request_end <= through.isoformat()
            and item.market_wide
            and not item.known_report_period_gaps
            and not item.research_withdrawn
            and (item.payload_retained or self._is_verified_empty(item))
        )
        return max(
            completed_snapshots(eligible, self._lifecycle),
            key=lambda item: (item.request_end, item.created_at, item.snapshot_id),
            default=None,
        )

    @staticmethod
    def _is_verified_empty(snapshot: ProviderSnapshot) -> bool:
        return snapshot.dataset_id in {
            "earnings_forecast",
            "earnings_express",
        } and attests_empty_provider_response(snapshot)

    def _binding(
        self, snapshot: ProviderSnapshot, *, session: date | None = None
    ) -> BaselineObservation:
        completed = min(
            (
                item.updated_at
                for item in self._lifecycle.list_complete(
                    dataset_id=snapshot.dataset_id,
                    source=snapshot.source,
                    complete_evidence_id=snapshot.snapshot_id,
                )
                if is_completed_checkpoint(item, snapshot, None)
            ),
            default=None,
        )
        if completed is None:
            raise ValueError("workstation observation has no exact completion")
        return BaselineObservation(
            dataset=snapshot.dataset_id,
            source=snapshot.source,
            snapshot_id=snapshot.snapshot_id,
            checksum=snapshot.checksum,
            first=session or date.fromisoformat(snapshot.request_start),
            through=session or date.fromisoformat(snapshot.request_end),
            knowledge_cutoff=max(completed, snapshot.created_at),
        )
