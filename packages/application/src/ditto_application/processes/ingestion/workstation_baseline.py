"""Bind qualified close releases and retained observations for workstation use."""

from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, time
from hashlib import sha256
from itertools import islice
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
    BaselinePublication,
    WorkstationBaseline,
    WorkstationBaselineChanged,
)
from ditto_data.ingestion.partition_state import PartitionLifecycleReader
from ditto_data.services.canonical_data import (
    BoundPublication,
    CanonicalDataService,
    CanonicalDataset,
    CanonicalPublicationBusy,
    CanonicalRead,
    PublicationInputs,
)
from ditto_data.services.financial_statement_evidence import consolidated_statement_rows
from ditto_platform.foundation import logger

from ditto_application.exceptions import AppQueryError
from ditto_application.fund_share_coverage import FundShareCoverage
from ditto_application.processes.ingestion.advance_history import CLOSE_ETF_HISTORY
from ditto_application.processes.ingestion.historical_members import (
    FULL_A_SHARE_HISTORY,
)
from ditto_application.published_history import ETF_CHART_SCOPE, PublishedHistoryScope
from ditto_application.settings import ResearchExecutionSettings

_SHANGHAI = ZoneInfo("Asia/Shanghai")
_STATEMENTS = ("income_statement", "balance_sheet", "cash_flow")
_OBSERVATION_DATASETS = (
    *_STATEMENTS,
    "earnings_forecast",
    "earnings_express",
    "global_index_daily",
)
_OBSERVATION_RULES = sha256(b"workstation-observation-v1").hexdigest()
FUND_SHARE_HISTORY_SCOPE = "fund_share_history"
_SHARE_HISTORY_RULES = sha256(b"workstation-listed-share-history-v1").hexdigest()
_SHARE_OBSERVATIONS_FOR_CHANGE = 2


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
    data_version_id: str
    previous_data_version_id: str | None


@dataclass(frozen=True, slots=True)
class WorkstationInput:
    """A fixed data projection with the exact input identity and selected date."""

    identity: str
    through: date
    cutoff: datetime
    frame: pl.DataFrame
    empty_reason: str | None = None


class WorkstationBaselineService:
    """Publish or read the exact standard inputs in one workstation baseline."""

    def __init__(
        self,
        canonical: CanonicalDataService,
        snapshots: ProviderSnapshotReader,
        lifecycle: PartitionLifecycleReader,
        reads: SnapshotReadService,
        shares: FundShareCoverage,
        implementation: ResearchExecutionSettings,
    ) -> None:
        self._canonical = canonical
        self._snapshots = snapshots
        self._lifecycle = lifecycle
        self._reads = reads
        self._shares = shares
        self._implementation = implementation

    def baseline(self, baseline_id: str | None = None) -> WorkstationBaseline | None:
        """Resolve the current or explicitly named baseline once for an operation."""
        return self._canonical.workstation_baseline(baseline_id)

    def joint_versions(
        self, baseline: WorkstationBaseline, day: date | None = None
    ) -> dict[str, str]:
        """Qualify both current business dates together for joint consumption."""
        versions = baseline.select((FULL_A_SHARE_HISTORY, CLOSE_ETF_HISTORY))
        market = [item for item in baseline.publications if item.scope_key in versions]
        day = day or market[0].through
        if any(not item.first <= day <= item.through for item in market):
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
        self,
        versions: dict[str, str],
        *,
        observation_through: date | None = None,
        previous: WorkstationBaseline | None = None,
    ) -> WorkstationBaseline:
        """Freeze qualified scopes and their independently available inputs."""
        day = max(
            PublishedHistoryScope.model_validate(
                self._canonical.bind(version, scope_key=scope).manifest.inputs.context
            ).end
            for scope, version in versions.items()
            if scope not in {FUND_SHARE_HISTORY_SCOPE, ETF_CHART_SCOPE}
        )
        if observation_through is not None:
            day = max(day, observation_through)
        observations: list[BaselineObservation] = []
        for dataset in _OBSERVATION_DATASETS:
            if snapshot := self._latest_market_observation(dataset, day):
                try:
                    binding = self._publish_observation(self._binding(snapshot))
                except CanonicalPublicationBusy:
                    raise
                except (AppQueryError, OSError, ValueError) as error:
                    logger.warning(
                        "Workstation observation unavailable",
                        dataset=dataset,
                        reason=str(error),
                    )
                else:
                    observations.append(binding)
        if etf_version := versions.get(CLOSE_ETF_HISTORY):
            observations.extend(
                self._share_bindings_for_baseline(versions, etf_version, previous)
            )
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
            try:
                candidate = self.stage(
                    versions, observation_through=observation_through, previous=active
                )
                if candidate == active:
                    return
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
            current_shares = {
                item.snapshot_id: item
                for item in active.observations
                if item.dataset == "fund_share"
            }
            other_observations = tuple(
                item for item in active.observations if item.dataset != "fund_share"
            )
            try:
                shares = self._share_bindings_for_baseline(
                    versions, etf_version, active
                )
                if {item.snapshot_id: item for item in shares} == current_shares:
                    return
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

    def prepare_bound_observations(
        self, baseline: WorkstationBaseline
    ) -> tuple[BaselineObservation, ...]:
        """Publish the exact supplementary inputs of a registered baseline."""
        return tuple(self._publish_observation(item) for item in baseline.observations)

    def _observation_snapshot(self, binding: BaselineObservation) -> ProviderSnapshot:
        snapshot = self._snapshots.get_snapshot(binding.snapshot_id)
        if (
            snapshot is None
            or snapshot.research_withdrawn
            or (snapshot.dataset_id, snapshot.source, snapshot.checksum)
            != (binding.dataset, binding.source, binding.checksum)
        ):
            raise AppQueryError("workstation observation is unavailable")
        return snapshot

    def _publish_observation(
        self, binding: BaselineObservation, *, retained: pl.DataFrame | None = None
    ) -> BaselineObservation:
        snapshot = self._observation_snapshot(binding)
        if self._is_verified_empty(snapshot) and self._binding(snapshot) == binding:
            return binding
        if not snapshot.payload_retained:
            raise AppQueryError("workstation observation payload is unavailable")
        if binding.version_id is not None:
            self._bind_observation(binding)
            return binding
        version = self._canonical.publish_from(
            lambda: self._prepare_observation(binding, retained)
        )
        return binding.model_copy(update={"version_id": version})

    def _prepare_observation(
        self, binding: BaselineObservation, retained: pl.DataFrame | None
    ) -> tuple[dict[str, CanonicalDataset], PublicationInputs] | BoundPublication:
        current = self._canonical.current_for_preparation(binding.scope_key)
        if current is not None:
            self._check_observation_publication(binding, current)
            return current
        source = (
            retained
            if retained is not None
            else self._reads.read(
                binding.snapshot_id, completed_before=binding.knowledge_cutoff
            ).frame
        )
        frame = self._visible_observation_rows(binding, source)
        if binding.dataset in _STATEMENTS:
            frame = consolidated_statement_rows(frame)
        if binding.dataset == "fund_share":
            frame = self._shares.resolve_share_rows(
                frame,
                binding.through.isoformat(),
                binding.source,
                cutoff=binding.knowledge_cutoff,
            ).drop_nulls("instrument_id")
        if frame.is_empty():
            raise AppQueryError("workstation observation has no qualified rows")
        if "knowledge_date" not in frame.columns:
            frame = frame.with_columns(
                pl.lit(binding.knowledge_cutoff.astimezone(_SHANGHAI).date()).alias(
                    "knowledge_date"
                )
            )
        frame = frame.with_columns(
            pl.lit(binding.through).alias("_workstation_date"),
            pl.lit(binding.snapshot_id).alias("source_snapshot_id"),
        ).with_row_index("_workstation_row")
        return {
            binding.dataset: CanonicalDataset(
                frame, "_workstation_date", ("_workstation_row",)
            )
        }, PublicationInputs(
            scope_key=binding.scope_key,
            source_observations=(binding.snapshot_id,),
            source_cutoff=binding.knowledge_cutoff,
            mapping_hash=_OBSERVATION_RULES,
            rules_hash=_OBSERVATION_RULES,
            code_hash=sha256(self._implementation.code_version.encode()).hexdigest(),
            environment_hash=self._implementation.environment_lock_hash,
            limitations=(
                "Workstation observations use their recorded receipt cutoff.",
            ),
        )

    @staticmethod
    def _check_observation_publication(
        binding: BaselineObservation, bound: BoundPublication
    ) -> None:
        inputs = bound.manifest.inputs
        if (
            inputs.source_observations != (binding.snapshot_id,)
            or inputs.source_cutoff != binding.knowledge_cutoff
            or set(bound.manifest.datasets) != {binding.dataset}
        ):
            raise AppQueryError(
                "workstation observation publication does not match its receipt"
            )

    def _bind_observation(self, binding: BaselineObservation) -> BoundPublication:
        bound = self._canonical.bind(binding.version_id, scope_key=binding.scope_key)
        self._check_observation_publication(binding, bound)
        return bound

    def read_observation(
        self, binding: BaselineObservation, *, instrument_id: int | None = None
    ) -> WorkstationInput:
        """Read the standardized projection and preserve the selected cutoff."""
        snapshot = self._observation_snapshot(binding)
        if not snapshot.payload_retained:
            if self._is_verified_empty(snapshot) and self._binding(snapshot) == binding:
                return WorkstationInput(
                    binding.snapshot_id,
                    binding.through,
                    binding.knowledge_cutoff,
                    pl.DataFrame(),
                    "VERIFIED_EMPTY_OBSERVATION",
                )
            raise AppQueryError("workstation observation payload is unavailable")
        bound = self._bind_observation(binding)
        frame = self._canonical.read(
            bound,
            binding.dataset,
            CanonicalRead(
                instrument_ids=(instrument_id,) if instrument_id is not None else None
            ),
        ).drop("_workstation_date", "_workstation_row")
        return WorkstationInput(
            bound.version_id, binding.through, binding.knowledge_cutoff, frame
        )

    @staticmethod
    def _visible_observation_rows(
        binding: BaselineObservation, frame: pl.DataFrame
    ) -> pl.DataFrame:
        """Filter business dates and publication clocks at an exact receipt cutoff."""
        if "knowledge_date" in frame.columns:
            cutoff = binding.knowledge_cutoff.astimezone(_SHANGHAI).date()
            frame = frame.with_columns(pl.col("knowledge_date").cast(pl.Date)).filter(
                pl.col("knowledge_date") <= cutoff
            )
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
        if dataset == "etf_limit" and scope is None:
            scope = ETF_CHART_SCOPE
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
        result = self.read_observation(observation)
        frame = result.frame
        if not frame.is_empty():
            if "source_ticker" not in frame.columns:
                raise AppQueryError("workstation observation has no source ticker")
            identity = pl.col("source_ticker") == source_ticker
            if same_session and "trade_date" in frame.columns:
                identity &= pl.col("trade_date") == (day or observation.through)
            frame = frame.filter(identity)
        return replace(
            result,
            frame=frame,
            empty_reason=(
                result.empty_reason or "REQUESTED_IDENTITY_NOT_IN_OBSERVATION"
            )
            if frame.is_empty()
            else None,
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
        definition = bound.manifest.datasets.get(dataset)
        empty_reason = {
            (FUND_SHARE_HISTORY_SCOPE, "fund_share"): "LISTED_SHARE_TARGET_PENDING",
            (ETF_CHART_SCOPE, "etf_limit"): "ETF_NATIVE_LIMIT_UNAVAILABLE",
        }.get((scope, dataset))
        if definition is None and empty_reason is None:
            raise AppQueryError(f"{dataset} is not in the requested publication")
        if empty_reason is not None and (
            definition is None or not definition.files_for_window(target, target)
        ):
            return WorkstationInput(
                version, target, publication.source_cutoff, pl.DataFrame(), empty_reason
            )
        frame = self._canonical.read(
            bound,
            dataset,
            CanonicalRead(start=target, end=target, instrument_ids=(instrument_id,)),
        )
        if scope == ETF_CHART_SCOPE and dataset == "etf_limit":
            availability = frame.schema.get("available_at")
            if (
                not isinstance(availability, pl.Datetime)
                or availability.time_zone != "UTC"
            ):
                raise AppQueryError(
                    "ETF limit publication lacks UTC receipt availability"
                )
            frame = frame.filter(pl.col("available_at") <= publication.source_cutoff)
        return WorkstationInput(
            version,
            target,
            publication.source_cutoff,
            frame,
            empty_reason if frame.is_empty() else None,
        )

    def listed_share(
        self, baseline: WorkstationBaseline, instrument_id: int, through: date
    ) -> ListedShareObservation | None:
        """Return the latest bound listed share value through the requested session."""
        etf_version = baseline.select((CLOSE_ETF_HISTORY,))[CLOSE_ETF_HISTORY]
        bindings = sorted(
            (
                item
                for item in baseline.observations
                if item.dataset == "fund_share" and item.through <= through
            ),
            key=lambda item: item.through,
            reverse=True,
        )
        values = list(
            islice(
                (
                    ListedShareObservation(
                        item.snapshot_id,
                        item.through,
                        item.source,
                        value[0],
                        None,
                        item.knowledge_cutoff,
                        None,
                        value[1],
                        None,
                    )
                    for item in bindings
                    if (value := self._share_value(item, instrument_id)) is not None
                ),
                _SHARE_OBSERVATIONS_FOR_CHANGE,
            )
        )
        history = next(
            (
                item
                for item in baseline.publications
                if item.scope_key == FUND_SHARE_HISTORY_SCOPE and item.first <= through
            ),
            None,
        )
        if history is not None and (
            len(values) < _SHARE_OBSERVATIONS_FOR_CHANGE
            or values[-1].trade_date <= history.through
        ):
            by_day = {
                row.trade_date: row
                for row in self._historical_share_values(
                    history, instrument_id, through
                )
            }
            by_day.update({row.trade_date: row for row in values})
            days = sorted(by_day, reverse=True)[:_SHARE_OBSERVATIONS_FOR_CHANGE]
            values = [by_day[day] for day in days]
        if not values:
            return None
        latest = values[0]
        if (
            latest.trade_date != through
            or len(values) == 1
            or latest.source != values[1].source
        ):
            return latest
        previous = values[1]
        if history is not None and latest.trade_date <= history.through:
            bound = self._canonical.bind(
                history.version_id, scope_key=history.scope_key
            )
            calendar = self._canonical.read(
                bound,
                "calendar",
                CanonicalRead(start=previous.trade_date, end=latest.trade_date),
            )
            sessions = calendar.filter(pl.col("is_open"))["trade_date"].to_list()
        else:
            sessions = self._etf_sessions(etf_version)
        covered = {
            day for day in sessions if previous.trade_date <= day <= latest.trade_date
        }
        if covered != {previous.trade_date, latest.trade_date}:
            return latest
        return replace(
            latest,
            change_10k=latest.shares_10k - previous.shares_10k,
            knowledge_cutoff=max(latest.knowledge_cutoff, previous.knowledge_cutoff),
            previous_snapshot_id=previous.snapshot_id,
            previous_data_version_id=previous.data_version_id,
        )

    def _historical_share_values(
        self, history: BaselinePublication, instrument_id: int, through: date
    ) -> list[ListedShareObservation]:
        bound = self._canonical.bind(history.version_id, scope_key=history.scope_key)
        if not any(
            part.start <= through
            for part in bound.manifest.datasets["fund_share"].files
        ):
            return []
        archived = (
            self._canonical.read(
                bound,
                "fund_share",
                CanonicalRead(end=through, instrument_ids=(instrument_id,)),
            )
            .sort("trade_date", descending=True)
            .head(_SHARE_OBSERVATIONS_FOR_CHANGE)
        )
        return [
            ListedShareObservation(
                row["source_snapshot_id"],
                row["trade_date"],
                row["source"],
                row["fd_share"],
                None,
                row["available_at"],
                None,
                history.version_id,
                None,
            )
            for row in archived.iter_rows(named=True)
        ]

    def _share_value(
        self, item: BaselineObservation, instrument_id: int
    ) -> tuple[float, str] | None:
        result = self.read_observation(item, instrument_id=instrument_id)
        frame = result.frame
        value = frame.item(0, "fd_share") if frame.height == 1 else None
        return (
            (float(value), result.identity)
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

    def _share_bindings_for_baseline(
        self,
        versions: dict[str, str],
        etf_version: str,
        previous: WorkstationBaseline | None,
    ) -> tuple[BaselineObservation, ...]:
        recent = self._share_bindings(etf_version, datetime.now(UTC))
        if (
            previous is None
            or (version := versions.get(FUND_SHARE_HISTORY_SCOPE)) is None
        ):
            return recent
        history = self._canonical.bind(version, scope_key=FUND_SHARE_HISTORY_SCOPE)
        through = date.fromisoformat(str(history.manifest.inputs.context["end"]))
        bindings = {
            item.through: item
            for item in previous.observations
            if item.dataset == "fund_share" and item.through > through
        }
        bindings.update({item.through: item for item in recent})
        return tuple(bindings[day] for day in sorted(bindings))

    def _share_bindings(
        self, version: str, checked_at: datetime
    ) -> tuple[BaselineObservation, ...]:
        # Seek the latest qualified date, then try its immediate predecessor.
        latest: BaselineObservation | None = None
        for day in reversed(self._etf_sessions(version)):
            if candidate := self._qualified_share_observation(day, checked_at):
                binding, retained = candidate
                binding = self._publish_observation(binding, retained=retained)
                if latest is not None:
                    return (latest, binding)
                latest = binding
            elif latest is not None:
                return (latest,)
        return (latest,) if latest is not None else ()

    def _qualified_share_observation(
        self, day: date, checked_at: datetime
    ) -> tuple[BaselineObservation, pl.DataFrame] | None:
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
            if cutoff <= checked_at:
                return binding.model_copy(update={"knowledge_cutoff": cutoff}), retained
        return None

    def prepare_listed_share_history(
        self, chart_version: str, *, checked_at: datetime
    ) -> tuple[dict[str, CanonicalDataset], PublicationInputs]:
        """Prepare the complete market receipts in the verified ETF chart calendar."""
        if checked_at.utcoffset() is None:
            raise AppQueryError("listed share history requires an aware cutoff")
        chart = self._canonical.bind(chart_version, scope_key=ETF_CHART_SCOPE)
        context = chart.manifest.inputs.context
        first = date.fromisoformat(str(context["execution_start"]))
        through = date.fromisoformat(str(context["end"]))
        if chart.manifest.inputs.source_cutoff > checked_at:
            raise AppQueryError("ETF calendar publication is beyond the share cutoff")
        calendar = self._canonical.read(
            chart, "calendar", CanonicalRead(start=first, end=through)
        )
        calendar_keys = calendar.select("trade_date", "is_open").unique()
        if (
            calendar_keys.height != (through - first).days + 1
            or calendar_keys["trade_date"].n_unique() != calendar_keys.height
            or calendar_keys["is_open"].null_count()
            or calendar["source_snapshot_id"].null_count()
        ):
            raise AppQueryError("listed share history requires a complete ETF calendar")
        sessions = sorted(calendar_keys.filter(pl.col("is_open"))["trade_date"])
        published_calendar = (
            calendar.select("trade_date", "is_open", "source_snapshot_id")
            .sort("trade_date", "source_snapshot_id")
            .unique("trade_date", keep="first", maintain_order=True)
        )
        frames: list[pl.DataFrame] = []
        observations = set(calendar["source_snapshot_id"].to_list())
        source_cutoff = chart.manifest.inputs.source_cutoff
        for day in sessions:
            if (
                candidate := self._qualified_share_observation(day, checked_at)
            ) is None:
                continue
            binding, retained = candidate
            rows = self._shares.resolve_share_rows(
                self._visible_observation_rows(binding, retained),
                day.isoformat(),
                binding.source,
                cutoff=binding.knowledge_cutoff,
            ).drop_nulls("instrument_id")
            if rows.is_empty():
                raise AppQueryError(
                    f"qualified listed share receipt has no rows on {day}"
                )
            frames.append(
                rows.select(
                    "trade_date", "instrument_id", "fd_share", "knowledge_date"
                ).with_columns(
                    pl.lit(binding.source).alias("source"),
                    pl.lit(binding.snapshot_id).alias("source_snapshot_id"),
                    pl.lit(binding.knowledge_cutoff.astimezone(UTC)).alias(
                        "available_at"
                    ),
                )
            )
            observations.add(binding.snapshot_id)
            source_cutoff = max(source_cutoff, binding.knowledge_cutoff)
        if not frames:
            raise AppQueryError("listed share history has no qualified receipts")
        return {
            "fund_share": CanonicalDataset(
                pl.concat(frames), "trade_date", ("instrument_id", "trade_date")
            ),
            "calendar": CanonicalDataset(
                published_calendar,
                "trade_date",
                ("trade_date",),
                time_semantics="calendar",
            ),
        }, PublicationInputs(
            scope_key=FUND_SHARE_HISTORY_SCOPE,
            source_observations=tuple(sorted(observations)),
            source_cutoff=source_cutoff,
            mapping_hash=_SHARE_HISTORY_RULES,
            rules_hash=_SHARE_HISTORY_RULES,
            code_hash=sha256(self._implementation.code_version.encode()).hexdigest(),
            environment_hash=self._implementation.environment_lock_hash,
            context={
                "execution_start": first.isoformat(),
                "end": str(frames[-1]["trade_date"].item(0)),
                "scanned_through": through.isoformat(),
                "calendar_publication": chart_version,
                "qualified_days": len(frames),
                "market_sessions": len(sessions),
            },
            limitations=(
                "Market receipts only. Rows retain their actual receipt cutoffs.",
            ),
        )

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
            knowledge_cutoff=max(
                completed,
                snapshot.created_at,
                self._snapshots.get_observed_at(snapshot.snapshot_id)
                or snapshot.created_at,
            ),
        )
