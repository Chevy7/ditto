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
    WorkstationBaselineChanged,
)
from ditto_data.ingestion.partition_state import PartitionLifecycleReader
from ditto_data.services.canonical_data import (
    CanonicalDataService,
    CanonicalPublicationBusy,
    CanonicalRead,
)
from ditto_platform.foundation import logger

from ditto_application.exceptions import AppQueryError
from ditto_application.fund_share_coverage import FundShareCoverage
from ditto_application.processes.ingestion.advance_history import CLOSE_ETF_HISTORY
from ditto_application.processes.ingestion.historical_members import (
    FULL_A_SHARE_HISTORY,
)
from ditto_application.published_history import PublishedHistoryScope
from ditto_application.queries.provider_snapshot import (
    ProviderSnapshotQuery,
    SnapshotReplayRequest,
)
from ditto_application.queries.snapshot_readiness import FieldRequirement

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
    knowledge_cutoff: datetime
    previous_snapshot_id: str | None


@dataclass(frozen=True, slots=True)
class WorkstationInput:
    """A fixed data projection with the exact input identity and selected date."""

    identity: str
    through: date
    cutoff: datetime
    frame: pl.DataFrame
    empty_reason: str | None = None


class WorkstationBaselineService:
    """Use existing canonical and snapshot readers for one fixed workstation input."""

    def __init__(
        self,
        canonical: CanonicalDataService,
        snapshots: ProviderSnapshotReader,
        lifecycle: PartitionLifecycleReader,
        reads: SnapshotReadService,
        shares: FundShareCoverage,
        replay: ProviderSnapshotQuery,
    ) -> None:
        self._canonical = canonical
        self._snapshots = snapshots
        self._lifecycle = lifecycle
        self._reads = reads
        self._shares = shares
        self._replay = replay

    def baseline(self, baseline_id: str | None = None) -> WorkstationBaseline | None:
        """Resolve the current or explicitly named baseline once for an operation."""
        return self._canonical.workstation_baseline(baseline_id)

    def joint_versions(
        self, baseline: WorkstationBaseline, day: date | None = None
    ) -> dict[str, str]:
        """Qualify both current business dates together for joint consumption."""
        versions = baseline.select((FULL_A_SHARE_HISTORY, CLOSE_ETF_HISTORY))
        day = day or baseline.publications[0].through
        if any(not item.first <= day <= item.through for item in baseline.publications):
            raise AppQueryError(f"both scopes must cover the same business date {day}")
        for scope, version in versions.items():
            if not self._publication_present(version, scope):
                raise AppQueryError(
                    f"{scope} is unavailable for the same business date {day}"
                )
            bound = self._canonical.bind(version, scope_key=scope)
            days = self._canonical.read(
                bound,
                "calendar",
                CanonicalRead(start=day, end=day, columns=("is_open",)),
            )
            if (
                days.is_empty()
                or days["is_open"].null_count()
                or not days["is_open"].all()
            ):
                raise AppQueryError(
                    f"{scope} must be open on the same business date {day}"
                )
        self._canonical.assert_usable(
            versions[FULL_A_SHARE_HISTORY], versions[CLOSE_ETF_HISTORY]
        )
        return versions

    def stage(
        self, versions: dict[str, str], *, observation_through: date | None = None
    ) -> WorkstationBaseline:
        """Freeze qualified scopes and their independently available inputs."""
        day = max(
            PublishedHistoryScope.model_validate(
                self._canonical.bind(version, scope_key=scope).manifest.inputs.context
            ).end
            for scope, version in versions.items()
        )
        if observation_through is not None:
            day = max(day, observation_through)
        observations: list[BaselineObservation] = []
        for dataset in _OBSERVATION_DATASETS:
            if snapshot := self._latest_market_observation(dataset, day):
                try:
                    binding = self._binding(snapshot)
                    self.read_observation(binding)
                except (AppQueryError, OSError, ValueError) as error:
                    logger.warning(
                        "Workstation observation unavailable",
                        dataset=dataset,
                        reason=str(error),
                    )
                else:
                    observations.append(binding)
        if etf_version := versions.get(CLOSE_ETF_HISTORY):
            observations.extend(self._share_bindings(etf_version, datetime.now(UTC)))
        return self._canonical.stage_workstation_baseline(versions, tuple(observations))

    def advance(
        self,
        qualified: dict[str, str],
        *,
        day: date,
        invalidated: frozenset[str] = frozenset(),
    ) -> None:
        """Advance after close readback while keeping the first activation explicit."""
        for attempt in range(2):
            active = self.baseline()
            if active is None:
                return
            current = self._canonical.current_version_ids()
            expected = {
                scope: version
                for scope, version in qualified.items()
                if current.get(scope) == version
            }
            versions = {
                item.scope_key: item.version_id
                for item in active.publications
                if item.scope_key not in expected
                and item.version_id not in invalidated
                and self._publication_present(item.version_id, item.scope_key)
            } | expected
            if not versions:
                return
            observation_through = max(
                day, max((item.through for item in active.observations), default=day)
            )
            candidate = self.stage(versions, observation_through=observation_through)
            if candidate == active:
                return
            try:
                self._canonical.activate_workstation_baseline(
                    candidate.baseline_id,
                    previous=active.baseline_id,
                    expected_versions=expected,
                )
            except (CanonicalPublicationBusy, WorkstationBaselineChanged):
                if attempt:
                    raise
            else:
                return

    def refresh_listed_share(self) -> None:
        """Bind newly qualified shares to the active workstation combination."""
        for attempt in range(2):
            active = self.baseline()
            if active is None:
                return
            versions = {item.scope_key: item.version_id for item in active.publications}
            if (etf_version := versions.get(CLOSE_ETF_HISTORY)) is None:
                return
            shares = self._share_bindings(etf_version, datetime.now(UTC))
            current_shares = {
                item.snapshot_id: item
                for item in active.observations
                if item.dataset == "fund_share"
            }
            if {item.snapshot_id: item for item in shares} == current_shares:
                return
            other_observations = tuple(
                item for item in active.observations if item.dataset != "fund_share"
            )
            try:
                candidate = self._canonical.stage_workstation_baseline(
                    versions, other_observations + shares
                )
                self._canonical.activate_workstation_baseline(
                    candidate.baseline_id, previous=active.baseline_id
                )
            except (CanonicalPublicationBusy, WorkstationBaselineChanged):
                if attempt:
                    raise
            else:
                return

    def _publication_present(self, version: str, scope: str) -> bool:
        try:
            manifest = self._canonical.bind(version, scope_key=scope).manifest
            self._canonical.assert_archive_present(
                version,
                {
                    part.sha256: part.size
                    for dataset in manifest.datasets.values()
                    for part in dataset.files
                },
            )
        except (OSError, ValueError):
            return False
        return True

    def read_observation(self, binding: BaselineObservation) -> pl.DataFrame:
        """Read exact retained bytes under their completion and acquisition cutoff."""
        snapshot = self._snapshots.get_snapshot(binding.snapshot_id)
        if (
            snapshot is None
            or snapshot.research_withdrawn
            or (snapshot.dataset_id, snapshot.source, snapshot.checksum)
            != (binding.dataset, binding.source, binding.checksum)
        ):
            raise AppQueryError("workstation observation is unavailable")
        if not snapshot.payload_retained:
            if self._is_verified_empty(snapshot) and self._binding(snapshot) == binding:
                return pl.DataFrame()
            raise AppQueryError("workstation observation payload is unavailable")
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

    def read_input(
        self,
        baseline: WorkstationBaseline,
        dataset: str,
        *,
        scope: str | None,
        day: date | None,
        instrument_id: int | None,
        source_ticker: str | None,
        same_session: bool = False,
    ) -> WorkstationInput:
        """Read a canonical session or the latest bound source observation by date."""
        if scope is not None:
            if instrument_id is None:
                raise AppQueryError(
                    "a canonical workstation read requires an instrument ID"
                )
            return self._read_canonical_input(
                baseline, dataset, scope, day, instrument_id
            )
        if source_ticker is None:
            raise AppQueryError("a workstation source read requires a source ticker")
        observation = max(
            (
                item
                for item in baseline.observations
                if item.dataset == dataset and (day is None or item.through <= day)
            ),
            key=lambda item: item.through,
            default=None,
        )
        if observation is None:
            raise AppQueryError(f"no bound {dataset} by the requested date")
        frame = self.read_observation(observation)
        snapshot = self._snapshots.get_snapshot(observation.snapshot_id)
        if not frame.is_empty():
            if "source_ticker" not in frame.columns:
                raise AppQueryError("workstation observation has no source ticker")
            identity = pl.col("source_ticker") == source_ticker
            if same_session and "trade_date" in frame.columns:
                identity &= pl.col("trade_date") == (day or observation.through)
            frame = frame.filter(identity)
        reason = None
        if frame.is_empty():
            reason = (
                "VERIFIED_EMPTY_OBSERVATION"
                if snapshot is not None and self._is_verified_empty(snapshot)
                else "REQUESTED_IDENTITY_NOT_IN_OBSERVATION"
            )
        return WorkstationInput(
            observation.snapshot_id,
            observation.through,
            observation.knowledge_cutoff,
            frame,
            reason,
        )

    def _read_canonical_input(
        self,
        baseline: WorkstationBaseline,
        dataset: str,
        scope: str,
        day: date | None,
        instrument_id: int,
    ) -> WorkstationInput:
        version = baseline.select((scope,))[scope]
        publication = next(
            item for item in baseline.publications if item.scope_key == scope
        )
        target = day or publication.through
        if not publication.first <= target <= publication.through:
            raise AppQueryError(
                f"available from {publication.first} through {publication.through}"
            )
        bound = self._canonical.bind(version, scope_key=scope)
        if dataset not in bound.manifest.datasets:
            raise AppQueryError(f"{dataset} is not in the requested publication")
        return WorkstationInput(
            version,
            target,
            publication.source_cutoff,
            self._canonical.read(
                bound,
                dataset,
                CanonicalRead(
                    start=target, end=target, instrument_ids=(instrument_id,)
                ),
            ),
        )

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
        cutoff = latest.knowledge_cutoff
        previous_snapshot_id = None
        if len(values) > 1:
            previous, prior_shares = values[1]
            day_index = sessions.index(latest.through)
            if (
                day_index > 0
                and sessions[day_index - 1] == previous.through
                and previous.source == latest.source
            ):
                change = shares - prior_shares
                cutoff = max(cutoff, previous.knowledge_cutoff)
                previous_snapshot_id = previous.snapshot_id
        return ListedShareObservation(
            latest.snapshot_id,
            latest.through,
            latest.source,
            shares,
            change,
            cutoff,
            previous_snapshot_id,
        )

    def _share_value(
        self, item: BaselineObservation, instrument_id: int
    ) -> float | None:
        try:
            frame = self._replay.replay(
                SnapshotReplayRequest(
                    (FieldRequirement("fund_share", "fd_share", item.snapshot_id),),
                    (instrument_id,),
                    item.through,
                    item.through,
                    item.knowledge_cutoff,
                )
            ).frames[item.snapshot_id]
        except AppQueryError as error:
            if error.details.get("code") == "SNAPSHOT_INSTRUMENT_UNAVAILABLE":
                return None
            raise
        value = frame.item(0, "fd_share") if frame.height == 1 else None
        return (
            float(value)
            if isinstance(value, (int, float)) and isfinite(value) and value >= 0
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
            raise AppQueryError("workstation observation has no exact completion")
        return BaselineObservation(
            dataset=snapshot.dataset_id,
            source=snapshot.source,
            snapshot_id=snapshot.snapshot_id,
            checksum=snapshot.checksum,
            first=session or date.fromisoformat(snapshot.request_start),
            through=session or date.fromisoformat(snapshot.request_end),
            knowledge_cutoff=max(completed, snapshot.created_at),
        )
