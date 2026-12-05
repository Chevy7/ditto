"""Explicit research dataset build orchestration."""

from __future__ import annotations

from collections.abc import Generator
from contextlib import contextmanager
from datetime import date, datetime, time
from typing import NamedTuple
from zoneinfo import ZoneInfo

import polars as pl
from ditto_analysis.research.artifact_service import ResearchArtifactService
from ditto_analysis.research.catalog_service import ResearchCatalogService
from ditto_analysis.research.records import (
    ResearchDatasetSnapshotRecord,
    ResearchDatasetSpecRecord,
    ResearchSpineSnapshotRecord,
    ResearchSpineSpecRecord,
)
from ditto_analysis.research.specs import (
    DatasetSnapshot,
    KnownAtPolicy,
    SpineSnapshot,
    SpineSpec,
)
from ditto_data.services.canonical_data import (
    BoundPublication,
    CanonicalDataService,
    CanonicalRead,
)
from ditto_features.errors import DerivedNotFoundError
from ditto_features.services import (
    DerivedArtifactReader,
    VersionResolutionStrategy,
)
from ditto_features.services.derived.artifact_reader import PublishedDerivedInput
from ditto_kernel.exceptions import DittoError

from ditto_application.config import now_iso
from ditto_application.exceptions import AppProcessError, AppQueryError
from ditto_application.processes.ingestion.prepare_historical_universe import (
    PrepareHistoricalUniverse,
)
from ditto_application.processes.research_dataset_helpers import (
    _attach_known_at,
    _build_dataset_report,
    _DatasetSnapshotContract,
    _hydrate_dataset_spec,
    _hydrate_spine_spec,
    _normalize_trade_dates,
    _parse_cutoff,
    _pit_join,
)
from ditto_application.published_history import (
    PublishedHistoryScope,
    open_trading_schedule,
)
from ditto_application.published_membership import uses_decision_membership
from ditto_application.queries.historical_universe import (
    HistoricalUniverseQuery,
    HistoricalUniverseSources,
    PinnedHistoricalUniverse,
)
from ditto_application.research_dataset_inputs import validate_research_input_versions

__all__ = ["ResearchDatasetBuildProcess"]

_BUILD_REPORT_FILENAME = "build_report.json"


class _ResolvedDerivedInputs(NamedTuple):
    """derived inputs 解析结果 — 提供精确类型以通过 pyright strict 检查."""

    frame: pl.DataFrame
    versions: dict[str, int]
    inputs: tuple[dict[str, str | int | list[str]], ...]
    source_ids: tuple[str, ...]


@contextmanager
def _build_stage(stage: str, identity: str) -> Generator[None]:
    """Keep domain errors intact and identify the failed recovery boundary."""
    try:
        yield
    except DittoError as error:
        error.details.update(stage=stage, identity=identity)
        raise
    except OSError as error:
        raise AppProcessError(
            f"Research dataset {stage} failed: {error}",
            stage=stage,
            identity=identity,
            recoverable=True,
        ) from error


class ResearchDatasetBuildProcess:
    """Build immutable research spine and dataset snapshots."""

    def __init__(
        self,
        *,
        canonical: CanonicalDataService,
        research_catalog_service: ResearchCatalogService,
        artifact_reader: DerivedArtifactReader,
        research_artifact_service: ResearchArtifactService,
        historical_universe: HistoricalUniverseQuery,
        prepare_universe: PrepareHistoricalUniverse | None = None,
    ) -> None:
        self._canonical = canonical
        self._research_catalog_service = research_catalog_service
        self._artifact_reader = artifact_reader
        self._artifact_service = research_artifact_service
        self._historical_universe = historical_universe
        self._prepare_universe = prepare_universe

    def build(
        self,
        *,
        dataset_id: str,
        start: str,
        end: str,
        version_overrides: dict[str, int] | None = None,
        explicit_cutoff: str | None = None,
        universe_sources: HistoricalUniverseSources | None = None,
    ) -> DatasetSnapshot:
        """Build one immutable research dataset snapshot."""
        dataset_spec = _hydrate_dataset_spec(
            self._require_dataset_spec_record(dataset_id),
        )
        dataset_spec.validate_spec()
        spine_spec = _hydrate_spine_spec(
            self._require_spine_spec_record(dataset_spec.spine_id),
        )
        spine_spec.validate_spec()
        known_at_policy = (
            KnownAtPolicy.EXPLICIT_CUTOFF
            if explicit_cutoff is not None
            else dataset_spec.known_at_policy
        )
        if date.fromisoformat(start) > date.fromisoformat(end):
            raise AppProcessError("research dataset start must not be after end")
        if known_at_policy == KnownAtPolicy.EXPLICIT_CUTOFF:
            if explicit_cutoff is None:
                raise AppProcessError("explicit_cutoff is required")
            try:
                _parse_cutoff(explicit_cutoff)
            except AppQueryError as error:
                raise AppProcessError(str(error)) from error
        if universe_sources is None:
            raise AppProcessError(
                "HISTORY_SNAPSHOT_MISSING: research requires pinned universe sources"
            )
        if universe_sources.universe_id != spine_spec.universe_id:
            raise AppProcessError("HISTORY_SCOPE_CONFLICT")
        publications = self._bind_derived_inputs(
            dataset_spec.derived_ids, version_overrides or {}
        )
        calendar_frame = self._read_calendar(publications, start, end)
        universe_version = None
        if self._prepare_universe is not None:
            with _build_stage("universe_publication", universe_sources.universe_id):
                universe_version = self._prepare_universe.run(universe_sources)
        pinned_universe = self._historical_universe.pin(
            universe_sources, data_version_id=universe_version
        )
        spine_snapshot = self._build_spine_snapshot(
            spine_spec=spine_spec,
            calendar_frame=calendar_frame,
            start=start,
            end=end,
            pinned_sources=pinned_universe,
            explicit_cutoff=explicit_cutoff,
        )
        spine_frame = self._artifact_service.read_parquet(spine_snapshot.data_path)
        dataset_frame = _attach_known_at(
            frame=spine_frame,
            known_at_policy=known_at_policy,
            explicit_cutoff=explicit_cutoff,
        ).with_row_index("sample_row_id")
        universe_ids = tuple(
            int(i) for i in dataset_frame["instrument_id"].unique().to_list()
        )
        resolved = self._resolve_derived_inputs(
            publications=publications,
            universe_ids=universe_ids,
            end=end,
            dataset_frame=dataset_frame,
        )
        dataset_frame = resolved.frame.drop("sample_row_id").sort(
            ["instrument_id", "trade_date"]
        )
        snapshot_contract = _DatasetSnapshotContract(
            known_at_policy=known_at_policy,
            effective_cutoff=explicit_cutoff,
            resolved_versions=resolved.versions,
            resolved_inputs=(
                *resolved.inputs,
                {
                    "input_kind": "universe",
                    "universe_id": universe_sources.universe_id,
                    "source_snapshot_ids": list(universe_sources.snapshot_ids),
                    **(
                        {"data_version_id": pinned_universe.publication_version_id}
                        if pinned_universe.publication_version_id is not None
                        else {}
                    ),
                },
            ),
            source_snapshot_ids=tuple(
                sorted(set(resolved.source_ids) | set(universe_sources.snapshot_ids))
            ),
        )
        build_report = _build_dataset_report(
            dataset_frame=dataset_frame,
            derived_ids=dataset_spec.derived_ids,
            spine_row_count=spine_snapshot.row_count,
            snapshot_contract=snapshot_contract,
        )
        return self._write_dataset_snapshot(
            dataset_id=dataset_id,
            spine_snapshot=spine_snapshot,
            dataset_spec_version=dataset_spec.version,
            spine_spec_version=spine_spec.version,
            dataset_frame=dataset_frame,
            snapshot_contract=snapshot_contract,
            build_report=build_report,
        )

    def _bind_derived_inputs(
        self, derived_ids: tuple[str, ...], overrides: dict[str, int]
    ) -> tuple[tuple[PublishedDerivedInput, BoundPublication], ...]:
        inputs: list[tuple[PublishedDerivedInput, BoundPublication]] = []
        for derived_id in derived_ids:
            version = overrides.get(derived_id)
            if version is None:
                version = self._artifact_reader.resolve_serving_version(
                    derived_id, strategy=VersionResolutionStrategy.FALLBACK_TO_ACTIVE
                )
            published = self._artifact_reader.read_publication(derived_id, version)
            uses_decision_membership(published.manifest)
            identity = published.manifest.get("data_version_id")
            if not isinstance(identity, str):
                raise AppProcessError("research requires canonical input identity")
            inputs.append((published, self._canonical.bind(identity)))
        return tuple(inputs)

    def _read_calendar(
        self,
        publications: tuple[tuple[PublishedDerivedInput, BoundPublication], ...],
        start: str,
        end: str,
    ) -> pl.DataFrame:
        selected: pl.DataFrame | None = None
        for _published, bound in publications:
            scope = PublishedHistoryScope.model_validate(bound.manifest.inputs.context)
            if (
                date.fromisoformat(start) < scope.start
                or date.fromisoformat(end) > scope.end
            ):
                raise AppProcessError(
                    "research window exceeds published history coverage"
                )
            frame = self._canonical.read(
                bound,
                "calendar",
                CanonicalRead(
                    start=date.fromisoformat(start), end=date.fromisoformat(end)
                ),
            )
            days = _normalize_trade_dates(open_trading_schedule(frame, start, end))
            if selected is not None and not selected.equals(days):
                raise AppProcessError(
                    "research inputs have incompatible published calendars"
                )
            selected = days
        if selected is None or selected.is_empty():
            raise AppProcessError("HISTORY_CALENDAR_EMPTY")
        return selected

    def _resolve_derived_inputs(
        self,
        *,
        publications: tuple[tuple[PublishedDerivedInput, BoundPublication], ...],
        universe_ids: tuple[int, ...],
        end: str,
        dataset_frame: pl.DataFrame,
    ) -> _ResolvedDerivedInputs:
        resolved_versions: dict[str, int] = {}
        resolved_inputs: list[dict[str, str | int | list[str]]] = []
        source_snapshot_ids: set[str] = set()
        for published, bound in publications:
            derived_id = published.derived_id
            sources = bound.manifest.inputs.source_observations
            resolved_versions[derived_id] = published.version
            resolved_inputs.append(
                {
                    "derived_id": derived_id,
                    "version": published.version,
                    "run_id": published.run_id,
                    "manifest_hash": str(published.manifest["manifest_hash"]),
                    "data_version_id": bound.version_id,
                    "data_limitations": list(bound.manifest.inputs.limitations),
                    "source_snapshot_ids": list(sources),
                }
            )
            source_snapshot_ids.update(sources)
            source_frame = published.frame.filter(
                pl.col("trade_date") <= date.fromisoformat(end)
            )
            if not uses_decision_membership(published.manifest):
                source_frame = source_frame.filter(
                    pl.col("instrument_id").is_in(universe_ids)
                )
            dataset_frame = _pit_join(
                left_frame=dataset_frame,
                source_frame=source_frame,
                derived_id=derived_id,
            )
        inputs = tuple(resolved_inputs)
        validate_research_input_versions(inputs, self._canonical)
        return _ResolvedDerivedInputs(
            dataset_frame, resolved_versions, inputs, tuple(sorted(source_snapshot_ids))
        )

    def _build_spine_snapshot(
        self,
        *,
        spine_spec: SpineSpec,
        calendar_frame: pl.DataFrame,
        start: str,
        end: str,
        pinned_sources: PinnedHistoricalUniverse,
        explicit_cutoff: str | None,
    ) -> SpineSnapshot:
        trade_dates = _normalize_trade_dates(calendar_frame)
        daily_frames: list[pl.DataFrame] = []
        daily_evidence: list[dict[str, object]] = []
        for day in trade_dates["trade_date"].to_list():
            cutoff = (
                _parse_cutoff(explicit_cutoff)
                if explicit_cutoff is not None
                else datetime.combine(day, time.min, ZoneInfo("Asia/Shanghai"))
            )
            result = pinned_sources.resolve(
                as_of=day,
                knowledge_cutoff=cutoff,
                publication_cutoff=cutoff,
            )
            daily_frames.append(
                result.frame.with_columns(
                    pl.lit(day).alias("trade_date"),
                    pl.col("exclusion_reasons")
                    .list.join("|")
                    .alias("universe_exclusion_reasons"),
                ).select(
                    "instrument_id",
                    "trade_date",
                    "investable",
                    "universe_exclusion_reasons",
                )
            )
            daily_evidence.append(result.evidence)
        if not daily_frames:
            raise AppProcessError("HISTORY_CALENDAR_EMPTY")
        spine_frame = pl.concat(daily_frames).sort(["instrument_id", "trade_date"])

        metadata: dict[str, object] = {
            "spine_id": spine_spec.spine_id,
            "universe_id": spine_spec.universe_id,
            "universe_history": daily_evidence,
            "calendar": spine_spec.calendar,
            "grain": spine_spec.grain,
            "entity_key": spine_spec.entity_key,
            "version": spine_spec.version,
            "start": start,
            "end": end,
            "row_count": spine_frame.height,
        }
        with _build_stage("spine_publication", spine_spec.spine_id):
            published = self._artifact_service.publish_research_snapshot(
                namespace=f"derived/research/spines/{spine_spec.spine_id}",
                prefix="rsp",
                identity_field="spine_snapshot_id",
                frame=spine_frame,
                metadata=metadata,
                created_at=now_iso(),
            )
        snapshot_id, relative_path, manifest_hash, created_at = published
        record = ResearchSpineSnapshotRecord(
            spine_snapshot_id=snapshot_id,
            spine_id=spine_spec.spine_id,
            snapshot_start=start,
            snapshot_end=end,
            row_count=spine_frame.height,
            data_path=relative_path,
            manifest_hash=manifest_hash,
            created_at=created_at,
            version=spine_spec.version,
        )
        with _build_stage("spine_catalog_commit", snapshot_id):
            self._research_catalog_service.save_spine_snapshot(record)
        return SpineSnapshot(
            spine_snapshot_id=snapshot_id,
            spine_id=spine_spec.spine_id,
            start=start,
            end=end,
            row_count=spine_frame.height,
            data_path=relative_path,
            manifest_hash=manifest_hash,
            created_at=created_at,
            version=spine_spec.version,
        )

    def _write_dataset_snapshot(
        self,
        *,
        dataset_id: str,
        spine_snapshot: SpineSnapshot,
        dataset_spec_version: int,
        spine_spec_version: int,
        dataset_frame: pl.DataFrame,
        snapshot_contract: _DatasetSnapshotContract,
        build_report: dict[str, object],
    ) -> DatasetSnapshot:
        metadata: dict[str, object] = {
            "dataset_id": dataset_id,
            "dataset_spec_version": dataset_spec_version,
            "spine_spec_version": spine_spec_version,
            "spine_snapshot_id": spine_snapshot.spine_snapshot_id,
            "start": spine_snapshot.start,
            "end": spine_snapshot.end,
            "row_count": dataset_frame.height,
            "known_at_policy": snapshot_contract.known_at_policy.value,
            "effective_cutoff": snapshot_contract.effective_cutoff,
            "resolved_versions": snapshot_contract.resolved_versions,
            "resolved_inputs": list(snapshot_contract.resolved_inputs),
            "source_snapshot_ids": list(snapshot_contract.source_snapshot_ids),
            "builder_version": snapshot_contract.builder_version,
        }
        validate_research_input_versions(
            snapshot_contract.resolved_inputs, self._canonical
        )
        with _build_stage("dataset_publication", dataset_id):
            published = self._artifact_service.publish_research_snapshot(
                namespace=f"derived/research/datasets/{dataset_id}",
                prefix="rds",
                identity_field="snapshot_id",
                frame=dataset_frame,
                metadata=metadata,
                created_at=now_iso(),
                extra_json_files={_BUILD_REPORT_FILENAME: build_report},
            )
        snapshot_id, relative_path, manifest_hash, created_at = published
        record = ResearchDatasetSnapshotRecord(
            snapshot_id=snapshot_id,
            dataset_id=dataset_id,
            dataset_spec_version=dataset_spec_version,
            spine_snapshot_id=spine_snapshot.spine_snapshot_id,
            snapshot_start=spine_snapshot.start,
            snapshot_end=spine_snapshot.end,
            row_count=dataset_frame.height,
            data_path=relative_path,
            manifest_hash=manifest_hash,
            known_at_policy=snapshot_contract.known_at_policy.value,
            effective_cutoff=snapshot_contract.effective_cutoff,
            spine_spec_version=spine_spec_version,
            resolved_versions=snapshot_contract.resolved_versions,
            resolved_inputs=snapshot_contract.resolved_inputs,
            source_snapshot_ids=snapshot_contract.source_snapshot_ids,
            builder_version=snapshot_contract.builder_version,
            created_at=created_at,
        )
        validate_research_input_versions(
            snapshot_contract.resolved_inputs, self._canonical
        )
        with _build_stage("dataset_catalog_commit", snapshot_id):
            self._research_catalog_service.save_dataset_snapshot(
                record,
                validate=lambda: validate_research_input_versions(
                    snapshot_contract.resolved_inputs, self._canonical
                ),
            )
        return DatasetSnapshot(
            snapshot_id=snapshot_id,
            dataset_id=dataset_id,
            dataset_spec_version=dataset_spec_version,
            spine_snapshot_id=spine_snapshot.spine_snapshot_id,
            start=spine_snapshot.start,
            end=spine_snapshot.end,
            row_count=dataset_frame.height,
            data_path=relative_path,
            manifest_hash=manifest_hash,
            known_at_policy=snapshot_contract.known_at_policy,
            effective_cutoff=snapshot_contract.effective_cutoff,
            spine_spec_version=spine_spec_version,
            resolved_versions=snapshot_contract.resolved_versions,
            resolved_inputs=snapshot_contract.resolved_inputs,
            source_snapshot_ids=snapshot_contract.source_snapshot_ids,
            builder_version=snapshot_contract.builder_version,
            created_at=created_at,
        )

    def _require_dataset_spec_record(
        self,
        dataset_id: str,
    ) -> ResearchDatasetSpecRecord:
        record = self._research_catalog_service.get_dataset_spec(dataset_id)
        if record is None:
            raise DerivedNotFoundError(derived_id=dataset_id)
        return record

    def _require_spine_spec_record(self, spine_id: str) -> ResearchSpineSpecRecord:
        record = self._research_catalog_service.get_spine_spec(spine_id)
        if record is None:
            raise DerivedNotFoundError(derived_id=spine_id)
        return record
