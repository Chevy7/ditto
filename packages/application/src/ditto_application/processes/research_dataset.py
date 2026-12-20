"""Explicit research dataset build orchestration (Data Layer v2 + QueryClock)."""

from __future__ import annotations

from collections.abc import Generator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date
from typing import NamedTuple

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
from ditto_data.services.historical_universe import (
    project_historical_universe_from_lake,
)
from ditto_features.errors import DerivedNotFoundError
from ditto_features.materialization.time_evidence import requires_membership_evidence
from ditto_features.services import (
    DerivedArtifactReader,
    VersionResolutionStrategy,
)
from ditto_features.services.derived.artifact_reader import PublishedDerivedInput
from ditto_kernel.exceptions import DittoError
from ditto_kernel.query_clock import QueryClock

from ditto_application.config import now_iso
from ditto_application.exceptions import AppProcessError, AppQueryError
from ditto_application.lake_market import LakeMarketReader, clock_from_cutoff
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
from ditto_application.published_history import open_trading_schedule
from ditto_application.research_dataset_inputs import validate_research_input_versions

__all__ = ["ResearchDatasetBuildProcess"]

_BUILD_REPORT_FILENAME = "build_report.json"


def _uses_decision_membership(manifest: Mapping[str, object]) -> bool:
    try:
        return requires_membership_evidence(manifest)
    except ValueError as exc:
        raise AppQueryError(
            str(exc), details={"reason": "MEMBERSHIP_EVIDENCE_MISSING"}
        ) from exc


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


@dataclass(frozen=True)
class _SpineBuildParams:
    start: str
    end: str
    asset_kind: str
    index_id: str | None
    explicit_clock: QueryClock | None
    universe_version_id: str


class ResearchDatasetBuildProcess:
    """Build immutable research spine and dataset snapshots over Data Layer v2."""

    def __init__(
        self,
        *,
        lake_market: LakeMarketReader,
        research_catalog_service: ResearchCatalogService,
        artifact_reader: DerivedArtifactReader,
        research_artifact_service: ResearchArtifactService,
    ) -> None:
        self._lake_market = lake_market
        self._research_catalog_service = research_catalog_service
        self._artifact_reader = artifact_reader
        self._artifact_service = research_artifact_service

    def build(
        self,
        *,
        dataset_id: str,
        start: str,
        end: str,
        version_overrides: dict[str, int] | None = None,
        explicit_cutoff: str | None = None,
        universe_sources: object | None = None,
    ) -> DatasetSnapshot:
        """Build one immutable research dataset snapshot using ``QueryClock``."""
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
        parsed_cutoff: QueryClock | None = None
        if known_at_policy == KnownAtPolicy.EXPLICIT_CUTOFF:
            if explicit_cutoff is None:
                raise AppProcessError("explicit_cutoff is required")
            try:
                parsed_cutoff = clock_from_cutoff(_parse_cutoff(explicit_cutoff))
            except AppQueryError as error:
                raise AppProcessError(str(error)) from error

        universe_id = spine_spec.universe_id
        asset_kind = "stock"
        index_id: str | None = None
        if universe_sources is not None:
            src_universe = getattr(universe_sources, "universe_id", None)
            if isinstance(src_universe, str) and src_universe != universe_id:
                raise AppProcessError("HISTORY_SCOPE_CONFLICT")
            raw_asset = getattr(universe_sources, "asset_kind", "stock")
            if raw_asset in {"stock", "etf"}:
                asset_kind = str(raw_asset)
            raw_index = getattr(universe_sources, "index_id", None)
            if isinstance(raw_index, str) and raw_index.strip():
                index_id = raw_index.strip()

        publications = self._bind_derived_inputs(
            dataset_spec.derived_ids, version_overrides or {}
        )
        calendar_frame = self._read_calendar(start, end)
        universe_dataset_key = (
            "etf_bars_nav_daily" if asset_kind == "etf" else "eq_bars_daily"
        )
        universe_version_id = self._lake_market.version_id(universe_dataset_key)
        universe_source_ids = [universe_version_id]
        if index_id is not None:
            universe_source_ids.append(
                self._lake_market.version_id("idx_constituent_weights_monthly")
            )

        spine_snapshot = self._build_spine_snapshot(
            spine_spec=spine_spec,
            calendar_frame=calendar_frame,
            params=_SpineBuildParams(
                start=start,
                end=end,
                asset_kind=asset_kind,
                index_id=index_id,
                explicit_clock=parsed_cutoff,
                universe_version_id=universe_version_id,
            ),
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
                    "universe_id": universe_id,
                    "source_snapshot_ids": sorted(set(universe_source_ids)),
                    "data_version_id": universe_version_id,
                },
            ),
            source_snapshot_ids=tuple(
                sorted(set(resolved.source_ids) | set(universe_source_ids))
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
    ) -> tuple[tuple[PublishedDerivedInput, str], ...]:
        inputs: list[tuple[PublishedDerivedInput, str]] = []
        for derived_id in derived_ids:
            version = overrides.get(derived_id)
            if version is None:
                version = self._artifact_reader.resolve_serving_version(
                    derived_id, strategy=VersionResolutionStrategy.FALLBACK_TO_ACTIVE
                )
            published = self._artifact_reader.read_publication(derived_id, version)
            _uses_decision_membership(published.manifest)
            identity = published.manifest.get("data_version_id")
            if not isinstance(identity, str) or not identity:
                raise AppProcessError("research requires Lake v2 input identity")
            inputs.append((published, identity))
        return tuple(inputs)

    def _read_calendar(self, start: str, end: str) -> pl.DataFrame:
        frame = self._lake_market.calendar(start, end)
        days = _normalize_trade_dates(open_trading_schedule(frame, start, end))
        if days.is_empty():
            raise AppProcessError("HISTORY_CALENDAR_EMPTY")
        return days

    def _resolve_derived_inputs(
        self,
        *,
        publications: tuple[tuple[PublishedDerivedInput, str], ...],
        universe_ids: tuple[int, ...],
        end: str,
        dataset_frame: pl.DataFrame,
    ) -> _ResolvedDerivedInputs:
        resolved_versions: dict[str, int] = {}
        resolved_inputs: list[dict[str, str | int | list[str]]] = []
        source_snapshot_ids: set[str] = set()
        for published, version_id in publications:
            derived_id = published.derived_id
            raw_sources = published.manifest.get("source_snapshot_ids")
            sources = (
                [str(item) for item in raw_sources if isinstance(item, str) and item]
                if isinstance(raw_sources, list) and raw_sources
                else [version_id]
            )
            raw_limitations = published.manifest.get("data_limitations")
            limitations = (
                [str(item) for item in raw_limitations]
                if isinstance(raw_limitations, list)
                else []
            )
            resolved_versions[derived_id] = published.version
            resolved_inputs.append(
                {
                    "derived_id": derived_id,
                    "version": published.version,
                    "run_id": published.run_id,
                    "manifest_hash": str(published.manifest["manifest_hash"]),
                    "data_version_id": version_id,
                    "data_limitations": limitations,
                    "source_snapshot_ids": sources,
                }
            )
            source_snapshot_ids.update(sources)
            source_frame = published.frame.filter(
                pl.col("trade_date") <= date.fromisoformat(end)
            )
            if not _uses_decision_membership(published.manifest):
                source_frame = source_frame.filter(
                    pl.col("instrument_id").is_in(universe_ids)
                )
            dataset_frame = _pit_join(
                left_frame=dataset_frame,
                source_frame=source_frame,
                derived_id=derived_id,
            )
        inputs = tuple(resolved_inputs)
        validate_research_input_versions(inputs, self._lake_market)
        return _ResolvedDerivedInputs(
            dataset_frame, resolved_versions, inputs, tuple(sorted(source_snapshot_ids))
        )

    def _build_spine_snapshot(
        self,
        *,
        spine_spec: SpineSpec,
        calendar_frame: pl.DataFrame,
        params: _SpineBuildParams,
    ) -> SpineSnapshot:
        trade_dates = _normalize_trade_dates(calendar_frame)
        daily_frames: list[pl.DataFrame] = []
        daily_evidence: list[dict[str, object]] = []
        for day in trade_dates["trade_date"].to_list():
            day_clock = QueryClock.pre_open(day)
            clock = (
                min(day_clock, params.explicit_clock)
                if params.explicit_clock is not None
                else day_clock
            )
            projected = project_historical_universe_from_lake(
                lake_query=self._lake_market.lake_query,
                reference_store=self._lake_market.reference_store,
                clock=clock,
                asset_class=params.asset_kind,
                index_id=params.index_id,
            )
            if projected.is_empty():
                raise AppProcessError("HISTORY_SCOPE_EMPTY")
            daily_frames.append(
                projected.with_columns(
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
            daily_evidence.append(
                {
                    "data_version_id": params.universe_version_id,
                    "universe_id": spine_spec.universe_id,
                    "as_of": day.isoformat(),
                    "query_clock": clock.to_cache_key(),
                    "rule_version": "lake-v2-query-clock",
                    "observation_count": projected.height,
                    "investable_count": projected.filter(pl.col("investable")).height,
                }
            )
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
            "start": params.start,
            "end": params.end,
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
            snapshot_start=params.start,
            snapshot_end=params.end,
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
            start=params.start,
            end=params.end,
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
            snapshot_contract.resolved_inputs, self._lake_market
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
            snapshot_contract.resolved_inputs, self._lake_market
        )
        with _build_stage("dataset_catalog_commit", snapshot_id):
            self._research_catalog_service.save_dataset_snapshot(
                record,
                validate=lambda: validate_research_input_versions(
                    snapshot_contract.resolved_inputs, self._lake_market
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
