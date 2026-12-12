"""
App-side unified derived materialization orchestration.

Provides ``DerivedMaterializationOrchestrator`` for compile-execute-persist
lifecycle.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import asdict, dataclass, replace
from datetime import date, datetime
from functools import partial
from typing import NamedTuple
from uuid import uuid4

import polars as pl
from ditto_data.catalog.contracts import DataAssetRef
from ditto_data.lineage.contracts import (
    DataLineageRecorder,
    LineageEvent,
    LineageInputRef,
    LineageOutputRef,
)
from ditto_features.compile_cache import SQLiteCompileCache
from ditto_features.derived_types import DerivedSpec, MaterializationProfile
from ditto_features.errors import DerivedIntegrityError
from ditto_features.expression import CompiledDerivedExpression
from ditto_features.expression.contracts import (
    UNQUALIFIED_SECTION_CLOCK,
    evaluate_expression_steps,
)
from ditto_features.materialization import (
    DerivedExecutionPlan,
    DerivedExecutionPlanner,
    DerivedMaterializationRequest,
    DerivedMaterializationResult,
    DerivedRunMode,
    DerivedRunStatus,
    DerivedRunTrigger,
)
from ditto_features.materialization.publication import CompatibilityManifestRecord
from ditto_features.materialization.time_evidence import (
    MEMBERSHIP_EXPIRES_AT,
    REFUSED_MEMBERSHIP_INPUT,
    available_at,
    requires_membership_evidence,
    section_availability,
    section_membership_refused,
)
from ditto_features.models.derived import (
    DerivedCheckpointRecord,
    DerivedCheckpointStatus,
    DerivedDependencyRecord,
    DerivedPartitionRecord,
    DerivedRunRecord,
    DerivedSpecRecord,
    DerivedStateRecord,
    PartitionInfo,
)
from ditto_features.services import (
    ArtifactMetadataParams,
    ArtifactPersistenceService,
    DerivedArtifactReader,
    DerivedCatalogService,
    extract_partition_keys,
)
from ditto_features.services.spec_registration import (
    FactorSpecRegistration,
    register_governed_factor,
)
from ditto_platform.foundation import logger

from ditto_application.config import now_iso
from ditto_application.exceptions import AppError, AppProcessError, AppQueryError
from ditto_application.processes.materialization.dependency_refs import dependency_refs
from ditto_application.processes.materialization.factor_orthogonalization import (
    FactorOrthogonalizationService,
)
from ditto_application.processes.materialization.manifest_builder import (
    build_manifest_record,
)
from ditto_application.processes.materialization.minimal_dq import (
    build_minimal_dq_record,
)
from ditto_application.processes.materialization.runtime_input_provider import (
    LAST_SECTION_DECISION,
    RuntimeDerivedInputProvider,
)
from ditto_application.processes.materialization.types import (
    DerivedInput,
    DerivedInputProvider,
    InputContext,
    hydrate_spec,
    prepare_input_frame,
)
from ditto_application.settings import ResearchExecutionSettings

__all__ = [
    "DerivedMaterializationOrchestrator",
    "FactorOrthogonalizationService",
    "RuntimeDerivedInputProvider",
]


def _decision_close(column: str = "trade_date") -> pl.Expr:
    return (
        pl.col(column).cast(pl.Datetime).dt.replace_time_zone("Asia/Shanghai")
        + pl.duration(hours=15)
    ).dt.convert_time_zone("UTC")


def _uses_decision_membership(manifest: Mapping[str, object]) -> bool:
    try:
        return requires_membership_evidence(manifest)
    except ValueError as exc:
        raise AppQueryError(
            str(exc), details={"reason": "MEMBERSHIP_EVIDENCE_MISSING"}
        ) from exc


class _RunIdentity(NamedTuple):
    """Pairs run_id with started_at for finalize helpers."""

    run_id: str
    started_at: str


@dataclass(frozen=True, slots=True)
class CloseFactorOutput:
    """Retained target-session rows and finite values for one registered factor."""

    derived_id: str
    version: int
    run_id: str | None = None
    candidate_count: int | None = None
    valid_value_count: int = 0
    eligible_count: int | None = None
    missing_row_count: int | None = None
    minimum_coverage: float | None = None
    coverage_reason: str | None = "CLOSE_COVERAGE_NOT_VERIFIED"

    @property
    def qualified(self) -> bool:
        """The declared minimum was met on a bound, non-empty member set."""
        return self.run_id is not None and self.coverage_reason is None


@dataclass(frozen=True)
class MaterializationRuntimePorts:
    """Runtime collaborators required by the derived materialization orchestrator."""

    catalog_service: DerivedCatalogService
    compile_cache_service: SQLiteCompileCache
    artifact_writer: ArtifactPersistenceService
    input_provider: DerivedInputProvider
    artifact_reader: DerivedArtifactReader | None = None
    lineage_recorder: DataLineageRecorder | None = None
    implementation: ResearchExecutionSettings | None = None


@dataclass(frozen=True)
class MaterializationRunRecordContext:
    """Fields required to assemble one derived materialization run record."""

    run_id: str
    spec: DerivedSpec
    request: DerivedMaterializationRequest
    plan: DerivedExecutionPlan
    status: DerivedRunStatus
    created_at: str
    started_at: str
    rows_written: int = 0
    partitions_written: tuple[str, ...] = ()
    error_message: str | None = None
    finished_at: str | None = None


@dataclass(frozen=True)
class MaterializedDataPersistenceContext:
    """Fields required to persist one materialized derived output."""

    spec: DerivedSpec
    spec_record: DerivedSpecRecord
    request: DerivedMaterializationRequest
    plan: DerivedExecutionPlan
    compiled: CompiledDerivedExpression
    run: _RunIdentity
    materialized_frame: pl.DataFrame
    source_snapshot_ids: tuple[str, ...]
    loaded: DerivedInput | None = None
    manifest: CompatibilityManifestRecord | None = None
    requested_day: str | None = None


def _make_run_record(
    ctx: MaterializationRunRecordContext,
) -> DerivedRunRecord:
    """构造 DerivedRunRecord，统一共享字段映射。"""
    return DerivedRunRecord(
        run_id=ctx.run_id,
        derived_id=ctx.spec.id,
        version=ctx.spec.version,
        mode=ctx.request.mode.value,
        trigger=ctx.request.trigger.value,
        request_start=ctx.request.request_start,
        request_end=ctx.request.request_end,
        compute_start=ctx.plan.compute_start,
        compute_end=ctx.plan.compute_end,
        source_snapshot_id=ctx.request.source_snapshot_id,
        status=ctx.status.value,
        rows_written=ctx.rows_written,
        partitions_written=ctx.partitions_written,
        error_message=ctx.error_message,
        created_at=ctx.created_at,
        started_at=ctx.started_at,
        finished_at=ctx.finished_at,
    )


def _derived_output_asset(spec: DerivedSpec) -> DataAssetRef:
    return DataAssetRef(
        dataset_id=spec.id,
        namespace="derived",
        partition_keys=(f"version={spec.version}",),
    )


def _dependency_asset(kind: str, ref: str) -> DataAssetRef:
    if kind == "derived":
        return DataAssetRef(dataset_id=ref, namespace="derived")
    if "." in ref:
        namespace, dataset_id = ref.split(".", maxsplit=1)
        return DataAssetRef(dataset_id=dataset_id, namespace=namespace)
    return DataAssetRef(dataset_id=ref, namespace=kind)


def _lineage_inputs(dependencies: tuple[str, ...]) -> tuple[LineageInputRef, ...]:
    return tuple(
        LineageInputRef(asset=_dependency_asset(kind, ref), role=kind)
        for kind, ref in dependency_refs(dependencies)
    )


def _request_with_source_snapshot(
    request: DerivedMaterializationRequest,
    source_snapshot_id: str | None,
) -> DerivedMaterializationRequest:
    if request.source_snapshot_id == source_snapshot_id:
        return request
    return replace(request, source_snapshot_id=source_snapshot_id)


def _checkpoint_records(
    *,
    derived_id: str,
    version: int,
    run: _RunIdentity,
    partitions: tuple[PartitionInfo, ...],
    status: DerivedCheckpointStatus,
) -> tuple[DerivedCheckpointRecord, ...]:
    """Build post-write lifecycle stage rows (rows/checksum 来自写后事实)."""
    return _checkpoint_rows(
        derived_id=derived_id,
        version=version,
        run=run,
        status=status,
        facts=(
            (partition.partition_key, partition.row_count, partition.checksum)
            for partition in partitions
        ),
    )


def _planned_checkpoint_records(
    *,
    derived_id: str,
    version: int,
    run: _RunIdentity,
    partition_keys: tuple[str, ...],
) -> tuple[DerivedCheckpointRecord, ...]:
    """Build PLANNED intent rows（写入前，尚无行数与 checksum 事实）."""
    return _checkpoint_rows(
        derived_id=derived_id,
        version=version,
        run=run,
        status=DerivedCheckpointStatus.PLANNED,
        facts=((key, 0, None) for key in partition_keys),
    )


def _checkpoint_rows(
    *,
    derived_id: str,
    version: int,
    run: _RunIdentity,
    status: DerivedCheckpointStatus,
    facts: Iterator[tuple[str, int, str | None]],
) -> tuple[DerivedCheckpointRecord, ...]:
    completed_at = now_iso() if status is DerivedCheckpointStatus.COMPLETE else None
    return tuple(
        DerivedCheckpointRecord(
            derived_id=derived_id,
            version=version,
            partition_key=partition_key,
            status=status.value,
            rows_written=row_count,
            checksum=checksum,
            error_message=None,
            started_at=run.started_at,
            completed_at=completed_at,
        )
        for partition_key, row_count, checksum in facts
    )


# ===========================================================================
# DerivedMaterializationOrchestrator
# ===========================================================================


def _evaluate_window(
    compiled: CompiledDerivedExpression,
    frame: pl.DataFrame,
    *,
    canonical: bool,
    membership_clock_steps: tuple[pl.Expr, ...] = (),
) -> pl.DataFrame:
    if compiled.availability_steps:
        result = compiled.evaluate_with_availability(
            frame, availability_column="availability_time"
        )
        if canonical:
            result = result.with_columns(
                pl.max_horizontal(_decision_close(), "availability_time").alias(
                    "availability_time"
                )
            )
    else:
        result = compiled.evaluate(frame)
    if membership_clock_steps or REFUSED_MEMBERSHIP_INPUT in frame.columns:
        result = _exclude_unqualified_sections(
            frame, result, membership_clock_steps or compiled.availability_steps
        )
    if "__ditto_member" in result.columns:
        result = result.filter(pl.col("__ditto_member")).drop("__ditto_member")
    if REFUSED_MEMBERSHIP_INPUT in result.columns:
        result = result.with_columns(
            section_membership_refused(result.columns)
            .over("trade_date")
            .alias(REFUSED_MEMBERSHIP_INPUT)
        ).with_columns(
            pl.when(~pl.col(REFUSED_MEMBERSHIP_INPUT))
            .then(pl.col("value"))
            .alias("value")
        )
    return result


def _exclude_unqualified_sections(
    frame: pl.DataFrame, result: pl.DataFrame, steps: tuple[pl.Expr, ...]
) -> pl.DataFrame:
    if REFUSED_MEMBERSHIP_INPUT in frame.columns:
        frame = frame.with_columns(
            pl.when(pl.col(REFUSED_MEMBERSHIP_INPUT))
            .then(pl.lit(UNQUALIFIED_SECTION_CLOCK))
            .otherwise(pl.col("availability_time"))
            .alias("availability_time")
        )
    refused = (
        evaluate_expression_steps(frame, steps, output=REFUSED_MEMBERSHIP_INPUT)[
            REFUSED_MEMBERSHIP_INPUT
        ]
        == UNQUALIFIED_SECTION_CLOCK
    ).fill_null(False)
    return result.with_columns(refused).drop(LAST_SECTION_DECISION, strict=False)


def _snapshot_id_for_version(data_version_id: str) -> str:
    if data_version_id.startswith(("canonical:", "lake-v2:")):
        return data_version_id
    return f"canonical:{data_version_id}"


def _finite_value_count(frame: pl.DataFrame) -> int:
    dtype = frame.schema.get("value")
    if dtype is None or not dtype.is_numeric():
        return 0
    finite = frame.select(pl.col("value").cast(pl.Float64).is_finite().sum()).item()
    return int(finite)


def _qualify_close_coverage(
    output: CloseFactorOutput,
    eligible_count: int,
    observed: pl.DataFrame,
    visible: pl.DataFrame,
    minimum: object,
) -> CloseFactorOutput:
    valid = _finite_value_count(visible)
    declared = (
        minimum
        if isinstance(minimum, (int, float)) and not isinstance(minimum, bool)
        else None
    )
    if eligible_count == 0:
        reason = "CLOSE_MEMBERSHIP_EMPTY"
    elif declared is None or not 0 < declared <= 1:
        reason = "CLOSE_COVERAGE_THRESHOLD_MISSING"
        declared = None
    elif valid / eligible_count < declared:
        reason = "CLOSE_COVERAGE_BELOW_MINIMUM"
    else:
        reason = None
    return replace(
        output,
        valid_value_count=valid,
        eligible_count=eligible_count,
        missing_row_count=eligible_count - observed.height,
        minimum_coverage=declared,
        coverage_reason=reason,
    )


def _qualify_close_target(
    observed: CloseFactorOutput,
    target: pl.DataFrame,
    spec: DerivedSpec,
    minimum: object,
    read_members: Callable[[], tuple[pl.DataFrame, datetime]],
    *,
    cross_section: bool,
) -> CloseFactorOutput:
    if target.select(section_membership_refused(target.columns)).item():
        return replace(observed, coverage_reason="CLOSE_MEMBERSHIP_EVIDENCE_REFUSED")
    if spec.entity_keys != ("instrument_id",):
        return replace(observed, coverage_reason="CLOSE_MEMBERSHIP_KEY_UNSUPPORTED")
    try:
        members, cutoff = read_members()
    except (AppError, ValueError, OSError):
        return replace(observed, coverage_reason="CLOSE_MEMBERSHIP_UNAVAILABLE")
    eligible = (
        target.with_columns(pl.col("instrument_id").cast(pl.Int64)).join(
            members.select("instrument_id"), on="instrument_id", how="semi"
        )
        if not target.is_empty()
        else target
    )
    required = {"availability_time"}
    clock = pl.col("availability_time")
    if cross_section:
        required.add(MEMBERSHIP_EXPIRES_AT)
        clock = section_availability(clock)
    visible = (
        eligible.filter(
            available_at(clock, pl.lit(cutoff), cross_section=cross_section)
        )
        if required.issubset(eligible.columns)
        else eligible.clear()
    )
    return _qualify_close_coverage(observed, members.height, eligible, visible, minimum)


class DerivedMaterializationOrchestrator:
    """Compile, execute, and persist one unified derived run."""

    def __init__(self, ports: MaterializationRuntimePorts) -> None:
        self._catalog_service = ports.catalog_service
        self._compile_cache_service = ports.compile_cache_service
        self._artifact_writer = ports.artifact_writer
        self._input_provider = ports.input_provider
        self._artifact_reader = ports.artifact_reader
        self._lineage_recorder = ports.lineage_recorder
        settings = ports.implementation
        self._implementation = (
            settings
            if (
                settings is not None
                and settings.code_version != "unversioned"
                and "environment_lock_hash" in settings.model_fields_set
            )
            else None
        )
        self._planner = DerivedExecutionPlanner()

    def materialize_governed_factor(
        self,
        *,
        factor: str,
        version: int,
        mode: str,
        start: str,
        end: str,
        data_version_id: str | None = None,
    ) -> tuple[FactorSpecRegistration, DerivedMaterializationResult]:
        """Register a governed factor and materialize its exact requested window."""
        registration = register_governed_factor(
            self._catalog_service, factor, version=version
        )
        result = self.materialize(
            DerivedMaterializationRequest(
                derived_id=registration.derived_id,
                version=registration.version,
                mode=DerivedRunMode(mode),
                request_start=start,
                request_end=end,
                trigger=DerivedRunTrigger.MANUAL,
                source_snapshot_id=f"canonical:{data_version_id}"
                if data_version_id
                else None,
            )
        )
        return registration, result

    def materialize(
        self,
        request: DerivedMaterializationRequest,
    ) -> DerivedMaterializationResult:
        """Run a single materialization request end-to-end."""
        spec_record = self._catalog_service.get_spec(
            request.derived_id,
            request.version,
        )
        if spec_record is None:
            raise AppProcessError(
                "derived spec not found for "
                + f"derived_id={request.derived_id} version={request.version}"
            )
        version_record = self._catalog_service.get_version(
            request.derived_id,
            request.version,
        )
        if version_record is None:
            raise AppProcessError(
                "derived version not found for "
                + f"derived_id={request.derived_id} version={request.version}"
            )
        spec = hydrate_spec(spec_record)
        compiled = self._compile_cache_service.get_or_compile(
            spec,
            force_recompile=request.force_recompile,
        )
        plan = self._planner.plan(
            spec=spec,
            compiled=compiled,
            request=request,
        )
        run_id = f"drv-{uuid4().hex[:12]}"
        started_at = now_iso()
        self._catalog_service.save_run(
            _make_run_record(
                MaterializationRunRecordContext(
                    run_id=run_id,
                    spec=spec,
                    request=request,
                    plan=plan,
                    status=DerivedRunStatus.RUNNING,
                    created_at=started_at,
                    started_at=started_at,
                )
            )
        )
        effective_request = request
        try:
            input_context = InputContext(
                spec=spec,
                request=request,
                plan=plan,
                dependencies=compiled.analysis.dependencies,
            )
            loaded = self._input_provider.load_input(input_context)
            if loaded.data_version_id is not None:
                # Preserve retained output coverage when binding a corrected version.
                previous = self._catalog_service.get_state(spec.id)
                if previous is not None and previous.active_version == spec.version:
                    effective_request = replace(
                        request,
                        request_start=min(
                            request.request_start,
                            previous.coverage_start or request.request_start,
                        ),
                        request_end=max(
                            request.request_end,
                            previous.coverage_end or request.request_end,
                        ),
                        source_snapshot_id=_snapshot_id_for_version(
                            loaded.data_version_id
                        ),
                    )
                    plan = self._planner.plan(
                        spec=spec, compiled=compiled, request=effective_request
                    )
                    if plan.compute_end != input_context.plan.compute_end:
                        loaded = self._input_provider.load_input(
                            replace(input_context, request=effective_request, plan=plan)
                        )
                plan = replace(
                    plan, compute_start=loaded.history_start or plan.compute_start
                )
            loaded.assert_covers(effective_request)
            effective_request = _request_with_source_snapshot(
                effective_request, loaded.source_snapshot_id
            )
            canonical = loaded.data_version_id is not None
            has_availability = "availability_time" in loaded.frame.columns
            if has_availability or (canonical and plan.requires_full_day):
                compiled = self._compile_cache_service.get_or_compile(
                    spec,
                    membership_column="__ditto_member"
                    if canonical and plan.requires_full_day
                    else None,
                    availability_column="availability_time"
                    if has_availability
                    else None,
                    force_recompile=request.force_recompile,
                )
            prepared_frame = prepare_input_frame(
                frame=loaded.frame,
                spec=spec,
                dependencies=compiled.analysis.dependencies,
            )
            manifest = (
                build_manifest_record(
                    spec=spec,
                    compile_identity=compiled.compile_identity,
                    inputs=loaded,
                    knowledge_cutoff=loaded.knowledge_cutoff
                    or effective_request.request_end,
                    implementation=self._implementation,
                )
                if spec.materialization_profile != MaterializationProfile.DERIVE
                else None
            )
            retained = (
                self._reusable_window(spec, compiled, effective_request, manifest)
                if (
                    loaded.data_version_id is not None
                    and manifest is not None
                    and effective_request.mode == DerivedRunMode.INCREMENTAL
                    and not effective_request.force_recompile
                )
                else None
            )
            if retained is None:
                materialized_frame = _evaluate_window(
                    compiled,
                    prepared_frame,
                    canonical=canonical,
                    membership_clock_steps=loaded.membership_clock_steps,
                )
            else:
                previous, materialized_frame = retained
                covered = pl.col("trade_date").is_between(
                    date.fromisoformat(previous.request_start),
                    date.fromisoformat(previous.request_end),
                )
                requested = pl.col("trade_date").is_between(
                    date.fromisoformat(effective_request.request_start),
                    date.fromisoformat(effective_request.request_end),
                )
                remaining = prepared_frame.filter(requested & ~covered)
                if not remaining.is_empty():
                    fresh = _evaluate_window(
                        compiled,
                        remaining,
                        canonical=canonical,
                        membership_clock_steps=loaded.membership_clock_steps,
                    )
                    materialized_frame = pl.concat([materialized_frame, fresh]).sort(
                        [*spec.entity_keys, *spec.effective_time_keys]
                    )
            self._input_provider.assert_usable(loaded)
            return self._persist_materialized_data(
                MaterializedDataPersistenceContext(
                    spec=spec,
                    spec_record=spec_record,
                    request=effective_request,
                    plan=plan,
                    compiled=compiled,
                    run=_RunIdentity(run_id, started_at),
                    materialized_frame=materialized_frame,
                    source_snapshot_ids=loaded.source_snapshot_ids,
                    loaded=loaded,
                    manifest=manifest,
                    requested_day=(
                        request.request_start
                        if request.request_start == request.request_end
                        else None
                    ),
                )
            )
        except Exception as exc:
            finished_at = now_iso()
            self._catalog_service.save_run(
                _make_run_record(
                    MaterializationRunRecordContext(
                        run_id=run_id,
                        spec=spec,
                        request=effective_request,
                        plan=plan,
                        status=DerivedRunStatus.FAILED,
                        error_message=str(exc),
                        created_at=started_at,
                        started_at=started_at,
                        finished_at=finished_at,
                    )
                )
            )
            raise

    def materialize_daily(
        self,
        *,
        trade_date: str,
        mode: str = "incremental",
        derived_ids: Sequence[str] | None = None,
        data_version_id: str | None = None,
        scope_key: str | None = None,
    ) -> tuple[DerivedMaterializationResult, ...]:
        """Materialize durable profiles scheduled for one trade date."""
        specs = self._catalog_service.list_specs(
            derived_ids=derived_ids,
            durable_only=True,
        )
        run_mode = DerivedRunMode(mode)
        return tuple(
            self.materialize(
                DerivedMaterializationRequest(
                    derived_id=spec_record.derived_id,
                    version=spec_record.version,
                    mode=run_mode,
                    request_start=trade_date,
                    request_end=trade_date,
                    trigger=DerivedRunTrigger.SCHEDULED,
                    source_snapshot_id=_snapshot_id_for_version(data_version_id)
                    if data_version_id
                    else None,
                )
            )
            for spec_record in specs
            if scope_key is None or hydrate_spec(spec_record).universe_id == scope_key
        )

    def materialize_close_session(
        self, *, trade_date: str, data_version_id: str, scope_key: str
    ) -> tuple[CloseFactorOutput, ...]:
        """Qualify registered factors by verified finite target-session values."""
        outputs: list[CloseFactorOutput] = []
        for record in self._catalog_service.list_specs(durable_only=True):
            if hydrate_spec(record).universe_id != scope_key:
                continue
            try:
                output = self._close_spec_output(record, trade_date, data_version_id)
            except Exception as error:
                logger.error(
                    "Close factor unavailable",
                    event="close_factor_unavailable",
                    trade_date=trade_date,
                    derived_id=record.derived_id,
                    version=record.version,
                    error_type=type(error).__name__,
                )
                output = CloseFactorOutput(record.derived_id, record.version)
            outputs.append(output)
        return tuple(outputs)

    def _close_spec_output(
        self, record: DerivedSpecRecord, trade_date: str, data_version_id: str
    ) -> CloseFactorOutput:
        reader = self._artifact_reader
        if reader is None:
            raise AppProcessError(
                "close materialization requires retained artifact readback"
            )
        observed = self._retained_close_output(
            reader, record, trade_date, data_version_id
        )
        if observed is not None:
            return observed
        try:
            result = self.materialize(
                DerivedMaterializationRequest(
                    derived_id=record.derived_id,
                    version=record.version,
                    mode=DerivedRunMode.INCREMENTAL,
                    request_start=trade_date,
                    request_end=trade_date,
                    trigger=DerivedRunTrigger.SCHEDULED,
                    source_snapshot_id=_snapshot_id_for_version(data_version_id),
                )
            )
        except AppProcessError as exc:
            if exc.details.get("reason") != "MATERIALIZATION_DQ_FAILED":
                raise
            candidates = exc.details.get("row_count")
            finite = exc.details.get("computable_value_count")
            if not isinstance(candidates, int) or not isinstance(finite, int):
                raise
            return CloseFactorOutput(
                record.derived_id,
                record.version,
                candidate_count=candidates,
                valid_value_count=finite,
                coverage_reason="CLOSE_FACTOR_MINIMAL_DQ_FAILED",
            )
        return self._read_close_output(
            reader, record, result.run_id, trade_date, data_version_id
        ) or CloseFactorOutput(record.derived_id, record.version)

    def _retained_close_output(
        self,
        reader: DerivedArtifactReader,
        record: DerivedSpecRecord,
        trade_date: str,
        data_version_id: str,
    ) -> CloseFactorOutput | None:
        runs = self._catalog_service.list_successful_runs(
            record.derived_id, record.version
        )
        observed: CloseFactorOutput | None = None
        for run in reversed(runs):
            if not run.request_start <= trade_date <= run.request_end:
                continue
            try:
                output = self._read_close_output(
                    reader, record, run.run_id, trade_date, data_version_id
                )
            except (DerivedIntegrityError, OSError):
                continue
            if output is not None:
                if output.valid_value_count > 0:
                    return output
                observed = observed or output
        return observed

    def _read_close_output(
        self,
        reader: DerivedArtifactReader,
        record: DerivedSpecRecord,
        run_id: str,
        trade_date: str,
        data_version_id: str,
    ) -> CloseFactorOutput | None:
        try:
            manifest = reader.read_run_manifest(
                record.derived_id, record.version, run_id
            )
        except ValueError:
            return None
        if manifest is None or manifest.get("data_version_id") != data_version_id:
            return None
        cross_section = False
        if isinstance(self._input_provider, RuntimeDerivedInputProvider):
            try:
                cross_section = _uses_decision_membership(manifest)
            except AppError:
                return None
        reader.assert_manifest_usable(manifest)
        retained = reader.read_run_frame(record.derived_id, record.version, run_id)
        reader.assert_manifest_usable(manifest)
        spec = hydrate_spec(record)
        time_key = spec.effective_time_keys[0]
        target = (
            retained.filter(
                pl.col(time_key).cast(pl.String).str.slice(0, 10) == trade_date
            )
            if not retained.is_empty()
            else retained
        )
        observed = CloseFactorOutput(
            record.derived_id,
            record.version,
            run_id,
            target.height,
            _finite_value_count(target),
        )
        scope_key = spec.universe_id
        provider = self._input_provider
        if scope_key is None or not isinstance(provider, RuntimeDerivedInputProvider):
            return observed
        return _qualify_close_target(
            observed,
            target,
            spec,
            record.spec_json.get("minimum_close_coverage"),
            partial(provider.close_members, data_version_id, scope_key, trade_date),
            cross_section=cross_section,
        )

    # ------------------------------------------------------------------
    # Private helpers
    # ------------------------------------------------------------------

    def _reusable_window(
        self,
        spec: DerivedSpec,
        compiled: CompiledDerivedExpression,
        request: DerivedMaterializationRequest,
        manifest: CompatibilityManifestRecord,
    ) -> tuple[DerivedRunRecord, pl.DataFrame] | None:
        """Reuse only a verified run with identical computation and published inputs."""
        reader = self._artifact_reader
        if reader is None or self._implementation is None:
            return None
        previous = self._catalog_service.get_latest_successful_run(
            spec.id, spec.version
        )
        if (
            previous is None
            or previous.source_snapshot_id != request.source_snapshot_id
        ):
            return None
        same_window = (previous.request_start, previous.request_end) == (
            request.request_start,
            request.request_end,
        )
        if not same_window and (
            compiled.analysis.scope not in {"scalar", "cs"}
            or spec.execution_policy.adj_type == "qfq"
            or previous.request_start < request.request_start
            or previous.request_end > request.request_end
        ):
            return None
        if (
            reader.read_run_manifest_hash(spec.id, spec.version, previous.run_id)
            != manifest.manifest_hash
        ):
            return None
        frame = reader.read_run_frame(spec.id, spec.version, previous.run_id)
        if frame.height != previous.rows_written or "value" not in frame.columns:
            raise AppProcessError(
                "retained factor coverage does not match its successful run"
            )
        return previous, frame

    def _persist_materialized_data(
        self,
        ctx: MaterializedDataPersistenceContext,
    ) -> DerivedMaterializationResult:
        """
        Persist materialized data according to the spec's profile.

        Handles both DERIVE (ephemeral) and DURABLE (partitioned) paths.
        """
        spec = ctx.spec
        request = ctx.request
        plan = ctx.plan
        run = ctx.run
        materialized_frame = ctx.materialized_frame
        time_key = spec.effective_time_keys[0]
        window = pl.col(time_key).cast(pl.String).str.slice(0, 10)
        materialized_frame = materialized_frame.filter(
            window.is_between(
                pl.lit(request.request_start), pl.lit(request.request_end)
            )
        )
        if spec.materialization_profile == MaterializationProfile.DERIVE:
            self._artifact_writer.write_ephemeral_result(
                spec=ctx.spec_record,
                run_id=run.run_id,
                frame=materialized_frame,
            )
            if ctx.loaded is not None:
                self._input_provider.assert_usable(ctx.loaded)
            return self._finalize_derive_run(
                spec=spec,
                request=request,
                plan=plan,
                run=run,
                rows_written=materialized_frame.height,
                dependencies=ctx.compiled.analysis.dependencies,
                validate=lambda: self._assert_inputs_usable(ctx.loaded),
            )
        manifest_record = ctx.manifest
        if manifest_record is None:
            raise AppProcessError("durable materialization requires its input manifest")
        minimal_dq_record = build_minimal_dq_record(
            spec=spec,
            run_id=run.run_id,
            version=spec.version,
            frame=materialized_frame,
        )
        if not minimal_dq_record.passed:
            target = (
                materialized_frame.filter(window == ctx.requested_day)
                if ctx.requested_day is not None
                else materialized_frame
            )
            finite = _finite_value_count(target)
            raise AppProcessError(
                "minimal DQ failed, refusing to publish: "
                + f"derived_id={spec.id} v={spec.version} "
                + f"failed_checks={minimal_dq_record.payload.get('failed_checks')}",
                details={
                    "reason": "MATERIALIZATION_DQ_FAILED",
                    "row_count": target.height,
                    "computable_value_count": finite,
                },
            )
        self._verify_deterministic_retry(
            spec=spec,
            request=request,
            manifest_record=manifest_record,
            frame=materialized_frame,
        )
        time_key = spec.effective_time_keys[0]
        history = (
            pl.DataFrame()
            if ctx.loaded and ctx.loaded.data_version_id is not None
            else self._published_history(spec, materialized_frame, time_key)
        )
        # 三阶段 checkpoint（#418，复用 #393 语义）：写入前落 PLANNED 意图；
        # 部分失败时目录停留可发现的恢复态，读取侧拒绝非 COMPLETE 分区。
        self._catalog_service.save_checkpoints(
            _planned_checkpoint_records(
                derived_id=spec.id,
                version=spec.version,
                run=run,
                partition_keys=extract_partition_keys(materialized_frame, time_key),
            )
        )
        partitions = self._artifact_writer.write_durable_partitions(
            spec=ctx.spec_record,
            time_key=time_key,
            run_id=run.run_id,
            frame=materialized_frame,
            request_start=request.request_start,
            request_end=request.request_end,
            published_history=history,
        )
        # 分区文件已原子落盘：簿记分区行并推进 PAYLOAD_COMMITTED（可恢复态）。
        self._catalog_service.save_partitions(
            tuple(
                DerivedPartitionRecord(
                    run_id=run.run_id,
                    derived_id=spec.id,
                    version=spec.version,
                    partition_key=partition.partition_key,
                    partition_path=partition.partition_path,
                    row_count=partition.row_count,
                    checksum=partition.checksum,
                    written_at=now_iso(),
                )
                for partition in partitions
            )
        )
        self._catalog_service.save_checkpoints(
            _checkpoint_records(
                derived_id=spec.id,
                version=spec.version,
                run=run,
                partitions=partitions,
                status=DerivedCheckpointStatus.PAYLOAD_COMMITTED,
            )
        )
        self._artifact_writer.write_artifact_metadata(
            ArtifactMetadataParams(
                spec=ctx.spec_record,
                run_id=run.run_id,
                compile_identity=asdict(ctx.compiled.compile_identity),
                analysis=asdict(ctx.compiled.analysis),
                partitions=partitions,
                request_start=request.request_start,
                request_end=request.request_end,
                source_snapshot_id=request.source_snapshot_id,
                source_snapshot_ids=ctx.source_snapshot_ids,
                manifest_record=manifest_record,
                minimal_dq_record=minimal_dq_record,
            ),
        )
        if ctx.loaded is not None:
            self._input_provider.assert_usable(ctx.loaded)
        return self._finalize_durable_run(
            ctx=ctx, frame=materialized_frame, partitions=partitions
        )

    def _assert_inputs_usable(self, loaded: DerivedInput | None) -> None:
        if loaded is not None:
            self._input_provider.assert_usable(loaded)

    def _finalize_derive_run(
        self,
        *,
        spec: DerivedSpec,
        request: DerivedMaterializationRequest,
        plan: DerivedExecutionPlan,
        run: _RunIdentity,
        rows_written: int,
        dependencies: tuple[str, ...],
        validate: Callable[[], None],
    ) -> DerivedMaterializationResult:
        finished_at = now_iso()
        self._persist_dependencies(
            derived_id=spec.id,
            version=spec.version,
            dependencies=dependencies,
            created_at=finished_at,
        )
        result = DerivedMaterializationResult(
            run_id=run.run_id,
            derived_id=spec.id,
            version=spec.version,
            profile=spec.materialization_profile,
            status=DerivedRunStatus.SUCCESS,
            rows_written=rows_written,
            partitions_written=(),
            coverage_start=request.request_start,
            coverage_end=request.request_end,
        )
        self._record_materialization_lineage(
            spec=spec,
            run_id=run.run_id,
            finished_at=finished_at,
            dependencies=dependencies,
        )
        self._catalog_service.complete_run(
            run=_make_run_record(
                MaterializationRunRecordContext(
                    run_id=run.run_id,
                    spec=spec,
                    request=request,
                    plan=plan,
                    status=DerivedRunStatus.SUCCESS,
                    rows_written=rows_written,
                    created_at=run.started_at,
                    started_at=run.started_at,
                    finished_at=finished_at,
                )
            ),
            state=None,
            checkpoints=(),
            validate=validate,
        )
        return result

    def _finalize_durable_run(
        self,
        *,
        ctx: MaterializedDataPersistenceContext,
        frame: pl.DataFrame,
        partitions: tuple[PartitionInfo, ...],
    ) -> DerivedMaterializationResult:
        spec, request, plan, run = ctx.spec, ctx.request, ctx.plan, ctx.run
        dependencies = ctx.compiled.analysis.dependencies
        finished_at = now_iso()
        checkpoints = _checkpoint_records(
            derived_id=spec.id,
            version=spec.version,
            run=run,
            partitions=partitions,
            status=DerivedCheckpointStatus.COMPLETE,
        )
        previous_state = self._catalog_service.get_state(spec.id)
        starts = [request.request_start]
        ends = [request.request_end]
        if previous_state is not None and previous_state.active_version == spec.version:
            if previous_state.coverage_start:
                starts.append(previous_state.coverage_start)
            if previous_state.coverage_end:
                ends.append(previous_state.coverage_end)
        state = DerivedStateRecord(
            derived_id=spec.id,
            active_version=spec.version,
            coverage_start=min(starts),
            coverage_end=max(ends),
            watermark=max(ends),
            latest_run_id=run.run_id,
            latest_run_status=DerivedRunStatus.SUCCESS.value,
            total_rows=sum(
                item.rows_written or 0
                for item in {
                    row.partition_key: row
                    for row in (
                        *self._catalog_service.list_checkpoints(spec.id, spec.version),
                        *checkpoints,
                    )
                }.values()
            ),
            updated_at=finished_at,
        )
        self._persist_dependencies(
            derived_id=spec.id,
            version=spec.version,
            dependencies=dependencies,
            created_at=finished_at,
        )
        result = DerivedMaterializationResult(
            run_id=run.run_id,
            derived_id=spec.id,
            version=spec.version,
            profile=spec.materialization_profile,
            status=DerivedRunStatus.SUCCESS,
            rows_written=frame.height,
            partitions_written=tuple(
                partition.partition_key for partition in partitions
            ),
            coverage_start=request.request_start,
            coverage_end=request.request_end,
        )
        self._record_materialization_lineage(
            spec=spec,
            run_id=run.run_id,
            finished_at=finished_at,
            dependencies=dependencies,
        )
        self._catalog_service.complete_run(
            run=_make_run_record(
                MaterializationRunRecordContext(
                    run_id=run.run_id,
                    spec=spec,
                    request=request,
                    plan=plan,
                    status=DerivedRunStatus.SUCCESS,
                    rows_written=frame.height,
                    partitions_written=result.partitions_written,
                    created_at=run.started_at,
                    started_at=run.started_at,
                    finished_at=finished_at,
                )
            ),
            state=state,
            checkpoints=checkpoints,
            validate=lambda: self._assert_inputs_usable(ctx.loaded),
        )
        return result

    def _persist_dependencies(
        self,
        *,
        derived_id: str,
        version: int,
        dependencies: tuple[str, ...],
        created_at: str,
    ) -> None:
        records = tuple(
            DerivedDependencyRecord(
                derived_id=derived_id,
                version=version,
                dependency_kind=dependency_kind,
                dependency_ref=dependency_ref,
                created_at=created_at,
            )
            for dependency_kind, dependency_ref in dependency_refs(dependencies)
        )
        if records:
            self._catalog_service.save_dependencies(records)

    def _record_materialization_lineage(
        self,
        *,
        spec: DerivedSpec,
        run_id: str,
        finished_at: str,
        dependencies: tuple[str, ...],
    ) -> None:
        recorder = self._lineage_recorder
        if recorder is None:
            return
        recorder.record_event(
            LineageEvent(
                run_id=run_id,
                operation="materialize",
                inputs=_lineage_inputs(dependencies),
                outputs=(
                    LineageOutputRef(
                        asset=_derived_output_asset(spec),
                        role="derived",
                    ),
                ),
                timestamp=datetime.fromisoformat(finished_at),
            )
        )

    def _published_history(
        self, spec: DerivedSpec, frame: pl.DataFrame, time_key: str
    ) -> pl.DataFrame:
        """Retain only checksum-verified immutable history, including after a crash."""
        remaining = set(extract_partition_keys(frame, time_key))
        history: list[pl.DataFrame] = []
        for previous in reversed(
            self._catalog_service.list_successful_runs(spec.id, spec.version)
        ):
            keys = {
                item.partition_key
                for item in self._catalog_service.list_partitions(
                    spec.id, spec.version, previous.run_id
                )
            } & remaining
            if not keys:
                continue
            if self._artifact_reader is None:
                raise AppProcessError("published history requires an artifact reader")
            old = self._artifact_reader.read_run_frame(
                spec.id, spec.version, previous.run_id
            )
            history.append(
                old.filter(pl.col(time_key).cast(pl.String).str.slice(0, 4).is_in(keys))
            )
            remaining -= keys
            if not remaining:
                break
        return pl.concat(history, how="diagonal_relaxed") if history else pl.DataFrame()

    def _verify_deterministic_retry(
        self,
        *,
        spec: DerivedSpec,
        request: DerivedMaterializationRequest,
        manifest_record: CompatibilityManifestRecord,
        frame: pl.DataFrame,
    ) -> None:
        """
        相同输入身份的重试必须产出一致内容（#444 直线发布判定）.

        遍历成功 run 的完整窗口与 manifest 身份，读取其不可变分区副本。
        比对发生在任何写入之前，不能拿当前分区冒充旧身份。
        """
        reader = self._artifact_reader
        if reader is None:
            return
        sort_keys = [*spec.entity_keys, *spec.effective_time_keys]
        expected = frame.sort(sort_keys)
        for previous in self._catalog_service.list_successful_runs(
            spec.id, spec.version
        ):
            if (previous.request_start, previous.request_end) != (
                request.request_start,
                request.request_end,
            ):
                continue
            previous_hash = reader.read_run_manifest_hash(
                spec.id, spec.version, previous.run_id
            )
            if previous_hash is None:
                raise AppProcessError("successful run identity metadata is missing")
            if previous_hash != manifest_record.manifest_hash:
                continue
            published = reader.read_run_frame(spec.id, spec.version, previous.run_id)
            if expected.is_empty() and published.is_empty():
                continue
            time_key = (
                pl.col(spec.effective_time_keys[0]).cast(pl.String).str.slice(0, 10)
            )
            actual = published.filter(
                time_key.is_between(
                    pl.lit(request.request_start), pl.lit(request.request_end)
                )
            )
            if not expected.equals(actual.select(frame.columns).sort(sort_keys)):
                raise AppProcessError(
                    "deterministic retry mismatch: same input identity produced "
                    + f"different content for derived_id={spec.id} v={spec.version}; "
                    + "published artifacts were not modified"
                )
