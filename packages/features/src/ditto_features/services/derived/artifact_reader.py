"""Shared artifact reader for unified derived runtime data."""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime, time
from enum import StrEnum
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from typing import Literal, Protocol, cast, overload
from zoneinfo import ZoneInfo

import polars as pl
from ditto_platform.foundation import json_dumps_bytes
from ditto_platform.foundation.json_types import JsonDict
from ditto_platform.foundation.util.io import sha256_file

from ditto_features.errors import (
    DerivedIntegrityError,
    DerivedNotFoundError,
    DerivedVersionError,
)
from ditto_features.materialization.provenance import SourceSnapshotProvenance
from ditto_features.materialization.time_evidence import (
    available_at,
    requires_membership_evidence,
    section_availability,
    section_membership_refused,
)
from ditto_features.models.derived import (
    DerivedCheckpointRecord,
    DerivedCheckpointStatus,
    DerivedPartitionRecord,
    DerivedRunRecord,
    DerivedSpecRecord,
    DerivedStateRecord,
    DerivedVersionRecord,
)
from ditto_features.services.derived._pruning import prune_parquet_paths
from ditto_features.storage.derived_artifact_writer import run_metadata_path

__all__ = [
    "DerivedArtifactFrameRequest",
    "DerivedArtifactReader",
    "VersionResolutionStrategy",
]


class VersionResolutionStrategy(StrEnum):
    """Explicit strategy for version resolution."""

    PRIMARY_ONLINE_ONLY = "primary_online_only"
    FALLBACK_TO_ACTIVE = "fallback_to_active"
    EXPLICIT_VERSION = "explicit_version"


@dataclass(frozen=True)
class DerivedArtifactFrameRequest:
    """Request object for reading one derived artifact frame slice."""

    derived_id: str
    version: int
    instrument_ids: tuple[int, ...] | None = None
    start: str | None = None
    end: str | None = None
    as_of: str | None = None
    streaming: bool = False
    max_rows: int | None = None
    as_lazy: bool = False
    latest_section: bool = False


@dataclass(frozen=True)
class PublishedDerivedInput:
    """One successful run's verified bytes and exact publication identity."""

    derived_id: str
    version: int
    run_id: str
    manifest: JsonDict
    frame: pl.DataFrame


class _CatalogReader(Protocol):
    """Minimal catalog read interface consumed by the artifact reader."""

    def get_latest_successful_run(
        self, derived_id: str, version: int
    ) -> DerivedRunRecord | None: ...
    def get_run(
        self, derived_id: str, version: int, run_id: str
    ) -> DerivedRunRecord | None: ...
    def list_partitions(
        self, derived_id: str, version: int, run_id: str
    ) -> list[DerivedPartitionRecord]: ...
    def get_spec(self, derived_id: str, version: int) -> DerivedSpecRecord | None: ...
    def get_version(
        self, derived_id: str, version: int
    ) -> DerivedVersionRecord | None: ...
    def get_state(self, derived_id: str) -> DerivedStateRecord | None: ...
    def list_versions(self, derived_id: str) -> tuple[DerivedVersionRecord, ...]: ...
    def list_checkpoints(
        self, derived_id: str, version: int
    ) -> tuple[DerivedCheckpointRecord, ...]: ...


class DerivedArtifactReader:
    """Resolve versions and read materialized artifact frames."""

    def __init__(
        self,
        *,
        catalog_service: _CatalogReader,
        artifact_root: Path,
        check_input_version: Callable[[str], object] | None = None,
    ) -> None:
        self._catalog_service = catalog_service
        self._artifact_root = Path(artifact_root)
        self._check_input_version = check_input_version

    def read_publication(self, derived_id: str, version: int) -> PublishedDerivedInput:
        """Pin one successful run before loading its immutable manifest and files."""
        self._require_published_version(derived_id, version)
        run = self._catalog_service.get_latest_successful_run(derived_id, version)
        if run is None:
            raise DerivedNotFoundError(derived_id=derived_id, version=version)
        manifest = self.read_run_manifest(derived_id, version, run.run_id)
        if manifest is None:
            raise ValueError("derived publication manifest missing")
        self.assert_manifest_usable(manifest)
        frame = self.read_run_frame(derived_id, version, run.run_id)
        self.assert_manifest_usable(manifest)
        return PublishedDerivedInput(derived_id, version, run.run_id, manifest, frame)

    def assert_manifest_usable(self, manifest: JsonDict) -> None:
        """Recheck source revocation at the consuming application boundary."""
        identity = manifest.get("data_version_id")
        if not isinstance(identity, str) or self._check_input_version is None:
            raise ValueError("canonical derived input requires a version verifier")
        self._check_input_version(identity)

    def assert_frame_usable(self, frame: pl.DataFrame) -> pl.DataFrame:
        """Validate a composite or deferred result after its last input read."""
        if self._check_input_version is not None:
            if frame.is_empty():
                return frame
            if "data_version_id" not in frame.columns:
                raise ValueError("derived result lacks canonical data identity")
            for identity in frame["data_version_id"].unique().to_list():
                if not isinstance(identity, str):
                    raise ValueError("derived result lacks canonical data identity")
                self._check_input_version(identity)
        return frame

    def resolve_offline_version(
        self,
        derived_id: str,
        requested_version: int | None = None,
    ) -> int:
        """Resolve an offline artifact version."""
        version = requested_version or self._resolve_active_version(derived_id)
        self._require_catalog_entry(derived_id, version)
        return version

    def resolve_serving_version(
        self,
        derived_id: str,
        *,
        strategy: VersionResolutionStrategy = (
            VersionResolutionStrategy.PRIMARY_ONLINE_ONLY
        ),
        explicit_version: int | None = None,
    ) -> int:
        """
        Resolve the currently serving artifact version.

        Args:
            derived_id: The derived artifact identifier.
            strategy: How to resolve the version.
                Defaults to PRIMARY_ONLINE_ONLY.
            explicit_version: Required when strategy is EXPLICIT_VERSION.

        Returns:
            The resolved version number.

        Raises:
            DerivedVersionError: When resolution fails under the requested strategy.
            DerivedNotFoundError: When the resolved version lacks catalog entries.

        """
        if strategy is VersionResolutionStrategy.EXPLICIT_VERSION:
            if explicit_version is None:
                raise DerivedVersionError(
                    derived_id=derived_id,
                    reason=(
                        "explicit_version is required for "
                        + "EXPLICIT_VERSION strategy"
                    ),
                )
            version = explicit_version
        elif strategy is VersionResolutionStrategy.FALLBACK_TO_ACTIVE:
            version = self._resolve_primary_online(derived_id)
            if version is None:
                version = self._resolve_active_version(derived_id)
        else:
            # PRIMARY_ONLINE_ONLY
            version = self._resolve_primary_online(derived_id)
            if version is None:
                raise DerivedVersionError(
                    derived_id=derived_id,
                    reason="no primary online version found",
                )
        self._require_catalog_entry(derived_id, version)
        return version

    def read_run_manifest_hash(
        self,
        derived_id: str,
        version: int,
        run_id: str,
    ) -> str | None:
        """
        Read the publication manifest hash recorded by one run.

        Returns ``None`` when the run metadata file or its publication block
        does not exist (e.g. runs predating the straight-line publication).
        """
        manifest = self.read_run_manifest(derived_id, version, run_id)
        return str(manifest["manifest_hash"]) if manifest is not None else None

    def read_run_manifest(
        self, derived_id: str, version: int, run_id: str
    ) -> JsonDict | None:
        """Verify the complete input identity in the immutable run metadata."""
        spec = self._require_catalog_entry(derived_id, version)
        path = run_metadata_path(
            self._artifact_root,
            profile=spec.materialization_profile,
            derived_id=derived_id,
            version=version,
            run_id=run_id,
        )
        if not path.exists():
            return None
        payload = json.loads(path.read_bytes())
        run = self._catalog_service.get_run(derived_id, version, run_id)
        verified_run = _verify_run_payload_identity(
            run,
            payload,
            derived_id=derived_id,
            version=version,
            run_id=run_id,
        )
        manifest = _extract_verified_manifest(payload.get("publication", {}))
        _verify_manifest_source_identity(
            manifest,
            payload,
            source_snapshot_id=verified_run.source_snapshot_id,
        )
        return manifest

    def read_run_frame(
        self, derived_id: str, version: int, run_id: str
    ) -> pl.DataFrame:
        """Read the exact published run; never substitute current partitions."""
        run = self._catalog_service.get_run(derived_id, version, run_id)
        if run is None or run.status != "SUCCESS":
            raise DerivedVersionError(
                derived_id=derived_id, reason="run is not successful"
            )
        partitions = self._catalog_service.list_partitions(derived_id, version, run_id)
        frames: list[pl.DataFrame] = []
        for partition in partitions:
            path = self._artifact_root / partition.partition_path
            payload = path.read_bytes() if path.is_file() else None
            if payload is None or sha256(payload).hexdigest() != partition.checksum:
                raise DerivedIntegrityError(
                    derived_id=derived_id,
                    version=version,
                    partition_key=partition.partition_key,
                    reason="retained run partition missing or checksum drift",
                )
            frames.append(pl.read_parquet(BytesIO(payload)))
        return pl.concat(frames, how="diagonal_relaxed") if frames else pl.DataFrame()

    # ------------------------------------------------------------------
    # read_frame overloads
    # ------------------------------------------------------------------

    @overload
    def read_frame(
        self,
        request: DerivedArtifactFrameRequest,
        /,
    ) -> pl.DataFrame | pl.LazyFrame: ...

    @overload
    def read_frame(
        self,
        request: None = None,
        /,
        *,
        derived_id: str,
        version: int,
        instrument_ids: tuple[int, ...] | None = None,
        start: str | None = None,
        end: str | None = None,
        as_of: str | None = None,
        streaming: bool = False,
        max_rows: int | None = None,
        as_lazy: Literal[False] = False,
        latest_section: bool = False,
    ) -> pl.DataFrame: ...

    @overload
    def read_frame(
        self,
        request: None = None,
        /,
        *,
        derived_id: str,
        version: int,
        instrument_ids: tuple[int, ...] | None = None,
        start: str | None = None,
        end: str | None = None,
        as_of: str | None = None,
        streaming: bool = False,
        max_rows: int | None = None,
        as_lazy: Literal[True],
        latest_section: bool = False,
    ) -> pl.DataFrame | pl.LazyFrame: ...

    def read_frame(
        self,
        request: DerivedArtifactFrameRequest | None = None,
        /,
        **params: object,
    ) -> pl.DataFrame | pl.LazyFrame:
        """
        Read one artifact slice from parquet partitions.

        Args:
            request: Preferred typed request object.
            params: Legacy keyword parameters used to build the request object.

        Returns:
            A ``pl.DataFrame`` by default, or a ``pl.LazyFrame`` when
            ``as_lazy=True``.

        """
        frame_request = _normalize_frame_request(request, params)
        frame = self._build_filtered_lazy_frame(frame_request)

        if frame is None:
            return pl.DataFrame()

        if self._check_input_version is not None:
            frame = frame.map_batches(
                self.assert_frame_usable,
                projection_pushdown=False,
                predicate_pushdown=False,
            )
        if frame_request.as_lazy:
            return frame

        if frame_request.max_rows is not None:
            frame = frame.head(frame_request.max_rows)

        time_key = self._time_key(frame_request.derived_id, frame_request.version)

        if frame_request.streaming:
            collected = frame.collect(engine="streaming").sort(
                ["instrument_id", time_key]
            )
        else:
            collected = frame.collect().sort(["instrument_id", time_key])

        if (
            "availability_time" not in collected.columns
            and time_key in collected.columns
        ):
            collected = collected.with_columns(
                pl.col(time_key).alias("availability_time")
            )
        return collected

    def _build_filtered_lazy_frame(
        self, request: DerivedArtifactFrameRequest
    ) -> pl.LazyFrame | None:
        """
        Build a filtered LazyFrame for the given artifact version.

        Reads fail closed unless the version is published and every parquet
        partition being read carries a COMPLETE checkpoint whose checksum
        matches the file content（#418 完成才可读＋身份漂移拒绝）.

        Returns ``None`` when no parquet files exist for the requested
        date range (convenient for the ``as_lazy=False`` early-return).
        """
        derived_id, version = request.derived_id, request.version
        spec_record = self._require_catalog_entry(derived_id, version)
        time_key = _effective_time_key(spec_record)
        if self._check_input_version is not None:
            publication = self.read_publication(derived_id, version)
            cross_section = requires_membership_evidence(publication.manifest)
            cutoff = request.as_of
            if cross_section and request.latest_section and cutoff is None:
                knowledge_cutoff = publication.manifest.get("knowledge_cutoff")
                if not isinstance(knowledge_cutoff, str):
                    raise ValueError("cross-sectional factor has no bound cutoff")
                cutoff = knowledge_cutoff
            frame = publication.frame.with_columns(
                pl.lit(publication.manifest["data_version_id"]).alias(
                    "data_version_id"
                ),
                pl.lit(publication.run_id).alias("input_run_id"),
                pl.lit(
                    publication.manifest.get("data_limitations", []),
                    dtype=pl.List(pl.String),
                ).alias("data_limitations"),
            ).lazy()
        else:
            cross_section, cutoff = False, request.as_of
            frame = self._read_catalog_partitions(
                derived_id, version, request.start, request.end
            )
            if frame is None:
                return None
        return _filter_slice(
            frame, time_key, request, cutoff, cross_section=cross_section
        )

    def _read_catalog_partitions(
        self, derived_id: str, version: int, start: str | None, end: str | None
    ) -> pl.LazyFrame | None:
        """Read feature-owned partitions for unqualified component consumers."""
        self._require_published_version(derived_id, version)
        spec_record = self._require_catalog_entry(derived_id, version)
        version_root = (
            self._artifact_root
            / "derived"
            / "artifacts"
            / spec_record.materialization_profile.lower()
            / derived_id
            / f"v{version}"
        )
        parquet_paths = prune_parquet_paths(version_root, start=start, end=end)
        if not parquet_paths:
            return None
        self._verify_partition_integrity(derived_id, version, parquet_paths)

        return _scan_with_schema_evolution(parquet_paths)

    def _time_key(self, derived_id: str, version: int) -> str:
        """Resolve the effective time key for a given derived artifact."""
        spec_record = self._require_catalog_entry(derived_id, version)
        return _effective_time_key(spec_record)

    def _resolve_active_version(self, derived_id: str) -> int:
        state = self._catalog_service.get_state(derived_id)
        if state is None or state.active_version is None:
            raise DerivedNotFoundError(derived_id=derived_id)
        return state.active_version

    def _resolve_primary_online(self, derived_id: str) -> int | None:
        """Return the primary online PUBLISHED version, or ``None``."""
        return next(
            (
                record.version
                for record in self._catalog_service.list_versions(derived_id)
                if record.is_primary
                and record.is_online
                and record.status == "published"
            ),
            None,
        )

    def _require_catalog_entry(
        self,
        derived_id: str,
        version: int,
    ) -> DerivedSpecRecord:
        spec_record = self._catalog_service.get_spec(derived_id, version)
        if spec_record is None:
            raise DerivedNotFoundError(derived_id=derived_id, version=version)
        version_record = self._catalog_service.get_version(derived_id, version)
        if version_record is None:
            raise DerivedNotFoundError(derived_id=derived_id, version=version)
        return spec_record

    def _require_published_version(self, derived_id: str, version: int) -> None:
        """Refuse reads of versions not yet published（完成才可读）."""
        self._require_catalog_entry(derived_id, version)
        version_record = self._catalog_service.get_version(derived_id, version)
        if version_record is None or version_record.status != "published":
            raise DerivedVersionError(
                derived_id=derived_id,
                reason=(
                    "artifact version not published "
                    f"(status={version_record.status if version_record else 'missing'})"
                ),
            )

    def _verify_partition_integrity(
        self,
        derived_id: str,
        version: int,
        parquet_paths: list[Path],
    ) -> None:
        """
        Fail closed on partitions lacking COMPLETE or matching checksums.

        每个被读分区必须有 COMPLETE checkpoint 且文件内容 sha256 与目录记录
        一致；不一致即身份漂移或部分写入，拒绝读取。
        """
        checkpoints = {
            record.partition_key: record
            for record in self._catalog_service.list_checkpoints(derived_id, version)
        }
        for path in parquet_paths:
            partition_key = path.name.removesuffix(".parquet")
            record = checkpoints.get(partition_key)
            if record is None or record.status != DerivedCheckpointStatus.COMPLETE:
                status = record.status if record is not None else "missing"
                raise DerivedIntegrityError(
                    derived_id=derived_id,
                    version=version,
                    partition_key=partition_key,
                    reason=f"partition checkpoint not COMPLETE (status={status})",
                )
            if record.checksum is None:
                raise DerivedIntegrityError(
                    derived_id=derived_id,
                    version=version,
                    partition_key=partition_key,
                    reason="complete partition has no recorded checksum",
                )
            actual = sha256_file(path)
            if actual != record.checksum:
                raise DerivedIntegrityError(
                    derived_id=derived_id,
                    version=version,
                    partition_key=partition_key,
                    reason="partition checksum drift (identity mismatch)",
                    expected_checksum=record.checksum,
                    actual_checksum=actual,
                )


def _verify_run_payload_identity(
    run: DerivedRunRecord | None,
    payload: JsonDict,
    *,
    derived_id: str,
    version: int,
    run_id: str,
) -> DerivedRunRecord:
    if (
        run is None
        or run.derived_id != derived_id
        or run.version != version
        or run.run_id != run_id
        or payload.get("run_id") != run_id
        or payload.get("derived_id") != derived_id
        or payload.get("version") != version
        or payload.get("coverage")
        != {"start": run.request_start, "end": run.request_end}
    ):
        raise ValueError("derived run metadata identity mismatch")
    return run


def _extract_verified_manifest(publication: object) -> JsonDict:
    if not isinstance(publication, dict):
        raise ValueError("derived run compatibility manifest is missing")
    pub_map = cast(dict[str, object], publication)
    manifest = pub_map.get("compatibility_manifest")
    if not isinstance(manifest, dict):
        raise ValueError("derived run compatibility manifest is missing")
    typed_manifest = cast(JsonDict, manifest)
    claimed = typed_manifest.get("manifest_hash")
    unsigned = {
        key: value for key, value in typed_manifest.items() if key != "manifest_hash"
    }
    actual = sha256(json_dumps_bytes(unsigned, sort_keys=True)).hexdigest()
    if claimed != actual or pub_map.get("manifest_hash") != actual:
        raise ValueError("derived run manifest integrity mismatch")
    return typed_manifest


def _verify_manifest_source_identity(
    manifest: JsonDict,
    payload: JsonDict,
    *,
    source_snapshot_id: str | None,
) -> None:
    if manifest.get("source_snapshot_id") != source_snapshot_id:
        raise ValueError("derived run source identity mismatch")
    sources = manifest.get("source_snapshot_ids")
    if not isinstance(sources, list) or any(
        not isinstance(item, str) for item in sources
    ):
        raise ValueError("derived run source collection identity mismatch")
    source_ids = cast(list[str], sources)
    provenance = SourceSnapshotProvenance.from_ids(source_ids)
    if (
        payload.get("input_snapshots") != sources
        or tuple(source_ids) != provenance.source_snapshot_ids
        or source_snapshot_id != provenance.source_snapshot_id
    ):
        raise ValueError("derived run source collection identity mismatch")
    canonical_ids = {item for item in source_ids if item.startswith("canonical:")}
    lake_ids = {item for item in source_ids if item.startswith("lake-v2:")}
    identity = manifest.get("data_version_id")
    if canonical_ids:
        if not isinstance(identity, str) or canonical_ids != {f"canonical:{identity}"}:
            raise ValueError("derived run canonical identity mismatch")
    elif lake_ids:
        if not isinstance(identity, str) or identity not in lake_ids:
            raise ValueError("derived run canonical identity mismatch")
    elif identity is not None:
        raise ValueError("derived run canonical identity mismatch")


def _filter_slice(
    frame: pl.LazyFrame,
    time_key: str,
    request: DerivedArtifactFrameRequest,
    as_of: str | None,
    *,
    cross_section: bool,
) -> pl.LazyFrame:
    schema = frame.collect_schema()

    def bound(value: str) -> pl.Expr:
        return pl.lit(
            value[:10] if schema.get(time_key) == pl.String else _coerce_date(value)
        )

    if request.start is not None:
        frame = frame.filter(pl.col(time_key) >= bound(request.start))
    if request.end is not None:
        frame = frame.filter(pl.col(time_key) <= bound(request.end))
    if as_of is not None:
        cutoff = _knowledge_cutoff(as_of)
        clock = _pit_availability(schema).dt.convert_time_zone("UTC")
        if cross_section:
            clock = section_availability(clock).over(time_key)
        frame = frame.filter(
            (
                pl.col(time_key)
                <= bound(
                    cutoff.astimezone(ZoneInfo("Asia/Shanghai")).date().isoformat()
                )
            )
            & available_at(
                clock, pl.lit(cutoff.astimezone(UTC)), cross_section=cross_section
            )
        )
    if cross_section and request.latest_section:
        frame = frame.filter(pl.col(time_key) == pl.col(time_key).max())
    if cross_section:
        frame = frame.filter(~section_membership_refused(schema.names()).over(time_key))
    if request.instrument_ids:
        frame = frame.filter(pl.col("instrument_id").is_in(request.instrument_ids))
    return frame


def _effective_time_key(spec_record: DerivedSpecRecord) -> str:
    payload = spec_record.spec_json
    time_keys = payload.get("time_keys")
    if isinstance(time_keys, list) and time_keys:
        first = time_keys[0]
        if isinstance(first, str):
            return first
    return "trade_date"


def _normalize_frame_request(
    request: DerivedArtifactFrameRequest | None,
    params: dict[str, object],
) -> DerivedArtifactFrameRequest:
    """Normalize request-object and legacy keyword read inputs."""
    if request is not None:
        if params:
            msg = "DerivedArtifactFrameRequest cannot be combined with keyword params"
            raise ValueError(msg)
        return request

    return DerivedArtifactFrameRequest(
        derived_id=_required_str(params, "derived_id"),
        version=_required_int(params, "version"),
        instrument_ids=_instrument_ids_param(params.get("instrument_ids")),
        start=_optional_str(params.get("start")),
        end=_optional_str(params.get("end")),
        as_of=_optional_str(params.get("as_of")),
        streaming=_bool_param(params.get("streaming")),
        max_rows=_optional_int(params.get("max_rows")),
        as_lazy=_bool_param(params.get("as_lazy")),
        latest_section=_bool_param(params.get("latest_section")),
    )


def _required_str(params: dict[str, object], key: str) -> str:
    """Read a required string parameter."""
    value = params[key]
    if value is None:
        msg = f"Missing required artifact frame parameter: {key}"
        raise ValueError(msg)
    return str(value)


def _required_int(params: dict[str, object], key: str) -> int:
    """Read a required integer parameter."""
    return _coerce_int(params[key])


def _instrument_ids_param(raw: object) -> tuple[int, ...] | None:
    """Read optional instrument ID filters."""
    if raw is None:
        return None
    if isinstance(raw, list):
        values = cast(list[object], raw)
        return tuple(_coerce_int(value) for value in values)
    if isinstance(raw, tuple):
        values = cast(tuple[object, ...], raw)
        return tuple(_coerce_int(value) for value in values)
    return (_coerce_int(raw),)


def _optional_str(raw: object) -> str | None:
    """Read an optional string parameter."""
    if raw is None:
        return None
    return str(raw)


def _optional_int(raw: object) -> int | None:
    """Read an optional integer parameter."""
    if raw is None:
        return None
    return _coerce_int(raw)


def _bool_param(raw: object) -> bool:
    """Read an optional boolean parameter."""
    if isinstance(raw, bool):
        return raw
    if isinstance(raw, str):
        return raw.lower() in {"1", "true", "yes", "y"}
    return False


def _coerce_int(raw: object) -> int:
    """Coerce integer-compatible values."""
    if isinstance(raw, bool):
        return int(raw)
    if isinstance(raw, int):
        return raw
    if isinstance(raw, float):
        return int(raw)
    if isinstance(raw, str):
        return int(raw)
    msg = f"Expected integer-compatible value, got {type(raw).__name__}"
    raise TypeError(msg)


def _coerce_date(value: str) -> date:
    return date.fromisoformat(value[:10])


def _scan_with_schema_evolution(parquet_paths: list[Path]) -> pl.LazyFrame:
    """
    Scan parquet files with schema evolution support.

    When multiple files have diverging schemas (new columns or widened
    types), ``pl.concat(how='diagonal_relaxed')`` unions the column sets
    and coerces mismatched types to their common supertype.
    """
    if len(parquet_paths) == 1:
        return pl.scan_parquet(str(parquet_paths[0]))
    lfs = [pl.scan_parquet(str(p)) for p in parquet_paths]
    return pl.concat(lfs, how="diagonal_relaxed")


def _knowledge_cutoff(value: str) -> datetime:
    """A date denotes local end of day; an instant must carry its timezone."""
    if "T" not in value and " " not in value:
        return datetime.combine(
            date.fromisoformat(value), time.max, tzinfo=ZoneInfo("Asia/Shanghai")
        )
    instant = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if instant.utcoffset() is None:
        raise ValueError("derived as_of requires an aware timestamp")
    return instant


def _pit_availability(schema: pl.Schema) -> pl.Expr:
    """Require an explicit knowledge clock on every point-in-time read."""
    if "availability_time" not in schema:
        raise ValueError("derived PIT read requires availability_time")
    availability = pl.col("availability_time")
    dtype = schema["availability_time"]
    if dtype == pl.Date:
        return availability.cast(pl.Datetime).dt.replace_time_zone("Asia/Shanghai")
    if not isinstance(dtype, pl.Datetime) or dtype.time_zone is None:
        raise ValueError("derived availability_time requires an aware timestamp")
    return availability
