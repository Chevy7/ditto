"""
Single-writer, immutable canonical Parquet publications and verified reads.

This catalog proves file identity and structural quality. Domain coverage and PIT
eligibility remain the responsibility of the publishing and consuming use cases.
"""

from __future__ import annotations

import fcntl
import hashlib
import os
import re
import shutil
import sqlite3
import stat
from collections import OrderedDict
from collections.abc import Callable, Generator, Iterator, Mapping
from contextlib import closing, contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory, TemporaryFile
from threading import Lock
from time import perf_counter
from typing import Annotated, Literal, cast

import orjson
import polars as pl
from ditto_platform.foundation import logger
from pydantic import BaseModel, ConfigDict, Field, JsonValue, field_validator

from ditto_data.catalog.issuer_notice import (
    SUSPENSION_NOTICE_DATASETS,
    issuer_notice_ids,
    require_suspension_end_notices,
    verify_publication_notices,
)
from ditto_data.catalog.provider_payload import (
    FilesystemProviderPayloadStore,
    schema_fingerprint,
)
from ditto_data.catalog.source_snapshot_store import verify_recovery_payloads
from ditto_data.catalog.workstation_baseline import (
    BaselineObservation,
    BaselinePublication,
    WorkstationBaseline,
    WorkstationBaselineChanged,
)
from ditto_data.services.issuer_suspensions import verify_issuer_status_rows
from ditto_data.services.paid_rights import RETAINED_FUYAO_PREFIX

_Digest = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
RESTRICTED_VALUATION_PREFIX = "restricted-valuation."
_DEFAULT_CACHE_BYTES = 256 * 1024 * 1024


class CanonicalPublicationBusy(ValueError):
    """A publisher or maintenance process temporarily owns the writer lock."""


class PublicationInputs(BaseModel):
    """Fixed source, interpretation and implementation identities for a build."""

    model_config = ConfigDict(frozen=True, extra="forbid")
    source_observations: tuple[str, ...] = Field(min_length=1)
    source_cutoff: datetime
    mapping_hash: _Digest
    rules_hash: _Digest
    code_hash: _Digest
    environment_hash: _Digest
    limitations: tuple[str, ...]
    scope_key: str = Field(default="market", pattern=r"^[a-zA-Z0-9_.-]+$")
    context: dict[str, JsonValue] = Field(default_factory=dict)
    preparation_hash: _Digest | None = None

    @field_validator("source_cutoff")
    @classmethod
    def aware_cutoff(cls, value: datetime) -> datetime:
        """Never interpret an ambiguous local receipt time as a cutoff."""
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("publication requires an aware source cutoff")
        return value


@dataclass(frozen=True)
class CanonicalDataset:
    """One normalized dataset, with its actual temporal and uniqueness axes."""

    frame: pl.DataFrame | pl.LazyFrame
    date_column: str
    key_columns: tuple[str, ...]
    time_semantics: Literal["publication", "execution", "calendar"] = "publication"
    source_publication_id: str | None = None


class PublishedFile(BaseModel):
    """A year partition whose actual bytes and physical schema are fixed."""

    model_config = ConfigDict(frozen=True, extra="forbid")
    sha256: _Digest
    normalized_sha256: _Digest | None = None
    size: int = Field(gt=0)
    rows: int = Field(gt=0)
    start: date
    end: date


class PublishedDataset(BaseModel):
    """Structural QC for the exact published files, not a coverage certificate."""

    model_config = ConfigDict(frozen=True, extra="forbid")
    date_column: str
    key_columns: tuple[str, ...]
    time_semantics: Literal["publication", "execution", "calendar"]
    schema_fingerprint: str
    files: tuple[PublishedFile, ...] = Field(min_length=1)

    def files_for_window(
        self, start: date | None, end: date | None
    ) -> tuple[PublishedFile, ...]:
        """Return physical partitions intersecting an inclusive date window."""
        return tuple(
            part
            for part in self.files
            if (start is None or part.end >= start)
            and (end is None or part.start <= end)
        )


class PublicationManifest(BaseModel):
    """The one complete dataset combination selected by a request."""

    model_config = ConfigDict(frozen=True, extra="forbid")
    format_version: Literal[1] = 1
    build_fingerprint: _Digest
    inputs: PublicationInputs
    datasets: dict[str, PublishedDataset]


@dataclass(frozen=True)
class BoundPublication:
    """An exact completed version; latest is never re-resolved during its use."""

    version_id: str
    manifest: PublicationManifest


@dataclass(frozen=True, slots=True)
class PublicationRegistration:
    """A fixed scope in a committed business-date release batch."""

    version_id: str
    registered_at: datetime | None

    def __post_init__(self) -> None:
        """Reject a receipt without an absolute observed timestamp."""
        if self.registered_at is not None and self.registered_at.utcoffset() is None:
            raise ValueError("canonical release registration timestamp must be aware")


@dataclass(frozen=True)
class CanonicalRead:
    """Projection and temporal/member pruning over one fixed dataset."""

    start: date | None = None
    end: date | None = None
    instrument_ids: tuple[int, ...] | None = None
    columns: tuple[str, ...] | None = None


def _verify_issuer_status_inputs(
    dataset: str, frame: pl.DataFrame | pl.LazyFrame, inputs: PublicationInputs
) -> None:
    if dataset != "stock_execution":
        return
    pairs = verify_issuer_status_rows(frame, inputs.source_cutoff)
    if not pairs:
        return
    registered = set(inputs.source_observations)
    boundaries = inputs.context.get("issuer_suspension_end_notices")
    for opening, ending in pairs:
        endings = boundaries.get(opening) if isinstance(boundaries, dict) else None
        if (
            not {opening, ending} <= registered
            or not isinstance(endings, list)
            or ending not in endings
        ):
            raise ValueError("unbound issuer status or suspension boundary evidence")


def _digest(payload: bytes) -> str:
    return hashlib.sha256(payload).hexdigest()


def _recovery_provider_sources(
    inputs: PublicationInputs,
    verify_retained_adjustments: Callable[[str, datetime], None] | None,
) -> tuple[str, ...]:
    """Verify separately retained Fuyao dumps, then return catalog references."""
    provider_sources: list[str] = []
    for source in inputs.source_observations:
        if source.startswith(RETAINED_FUYAO_PREFIX):
            if verify_retained_adjustments is None:
                raise ValueError("missing Fuyao recovery verification")
            verify_retained_adjustments(
                source.removeprefix(RETAINED_FUYAO_PREFIX), inputs.source_cutoff
            )
        else:
            provider_sources.append(source)
    return tuple(provider_sources)


def _encode(manifest: PublicationManifest) -> bytes:
    # The potentially large context already consists of JSON values. Keep
    # Pydantic's date and optional-field encoding for the rest of the manifest.
    payload = manifest.model_dump(
        mode="json", exclude_none=True, exclude={"inputs": {"context"}}
    )
    payload["inputs"]["context"] = manifest.inputs.context
    return orjson.dumps(
        payload,
        option=(
            orjson.OPT_SORT_KEYS
            | orjson.OPT_PASSTHROUGH_DATACLASS
            | orjson.OPT_PASSTHROUGH_DATETIME
            | orjson.OPT_PASSTHROUGH_SUBCLASS
        ),
    )


def _project(scan: pl.LazyFrame, axis: str, query: CanonicalRead) -> pl.LazyFrame:
    if query.start is not None:
        scan = scan.filter(pl.col(axis) >= query.start)
    if query.end is not None:
        scan = scan.filter(pl.col(axis) <= query.end)
    if query.instrument_ids is not None:
        scan = scan.filter(pl.col("instrument_id").is_in(query.instrument_ids))
    if query.columns is not None:
        scan = scan.select(query.columns)
    return scan


def _sync_directory(directory: Path) -> None:
    descriptor = os.open(directory, os.O_RDONLY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _install(staging: Path, destination: Path, payload: bytes) -> None:
    """Durably link a new content object, never overwrite an existing identity."""
    if destination.exists():
        if destination.read_bytes() != payload:
            raise ValueError(f"canonical integrity mismatch: {destination.name}")
        return
    temporary = staging / destination.name
    with temporary.open("xb") as stream:
        stream.write(payload)
        stream.flush()
        os.fsync(stream.fileno())
    os.link(temporary, destination)
    _sync_directory(destination.parent)


class CanonicalDataService:
    """Publish once, bind once, read exactly the verified bytes into owned frames."""

    def __init__(
        self,
        root: Path,
        *,
        cache_max_bytes: int = _DEFAULT_CACHE_BYTES,
        scan_directory: Path | None = None,
    ) -> None:
        if cache_max_bytes < 0:
            raise ValueError("canonical cache budget cannot be negative")
        self.root = root.resolve()
        self._scan_directory = scan_directory
        self._cache_max_bytes = cache_max_bytes
        self._cache_bytes = 0
        self._cache: OrderedDict[tuple[str, str, CanonicalRead], pl.DataFrame] = (
            OrderedDict()
        )
        self._cache_lock = Lock()
        self._uncommitted: ContextVar[sqlite3.Connection | None] = ContextVar(
            "canonical_publication_batch", default=None
        )

    @contextmanager
    def _reader(self) -> Generator[sqlite3.Connection]:
        if (connection := self._uncommitted.get()) is not None:
            yield connection
            return
        try:
            connection = sqlite3.connect(
                f"{(self.root / 'catalog.sqlite').as_uri()}?mode=ro", uri=True
            )
        except sqlite3.OperationalError as exc:
            raise ValueError("no completed canonical data; prepare data first") from exc
        try:
            yield connection
        finally:
            connection.close()

    @contextmanager
    def maintenance(self) -> Generator[None]:
        """Exclude publication during backup or orphan maintenance."""
        self.root.mkdir(parents=True, exist_ok=True)
        with (self.root / "publisher.lock").open("a+b") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise CanonicalPublicationBusy(
                    "canonical publication already in progress"
                ) from exc
            yield

    @contextmanager
    def publication_batch(self, *, retain_current: bool = False) -> Generator[None]:
        """Commit qualified versions, retaining active pointers for archive repairs."""
        if self._uncommitted.get() is not None:
            raise ValueError("canonical publication batch cannot be nested")
        acquiring = perf_counter()
        with self.maintenance():
            file_lock_seconds = perf_counter() - acquiring
            self._initialize_catalog()
            with closing(sqlite3.connect(self.root / "catalog.sqlite")) as connection:
                token = self._uncommitted.set(connection)
                try:
                    acquiring = perf_counter()
                    with connection:
                        connection.execute("BEGIN IMMEDIATE")
                        transaction_wait_seconds = perf_counter() - acquiring
                        previous = (
                            self.current_version_ids() if retain_current else None
                        )
                        yield
                        if previous is not None:
                            connection.execute("DELETE FROM current")
                            connection.executemany(
                                "INSERT INTO current VALUES (?, ?)", previous.items()
                            )
                        committing = perf_counter()
                    commit_seconds = perf_counter() - committing
                finally:
                    self._uncommitted.reset(token)
            _sync_directory(self.root)
            logger.info(
                "Canonical publication batch committed",
                event="canonical_publication_batch_committed",
                file_lock_seconds=file_lock_seconds,
                transaction_wait_seconds=transaction_wait_seconds,
                commit_seconds=commit_seconds,
            )

    def publish(
        self, datasets: Mapping[str, CanonicalDataset], inputs: PublicationInputs
    ) -> str:
        """Install complete files before atomically switching the completed pointer."""
        # Direct materialized writes do not prove a source preparation recipe.
        return self.publish_from(
            lambda: (datasets, inputs.model_copy(update={"preparation_hash": None}))
        )

    def publish_from(
        self,
        build: Callable[
            [],
            tuple[Mapping[str, CanonicalDataset], PublicationInputs] | BoundPublication,
        ],
        *,
        on_publish: Callable[[datetime], None] | None = None,
    ) -> str:
        """Publish under one lock and report the registration time of a new version."""
        with self._publication_lock(requests_timestamp=on_publish is not None):
            prepared = build()
            if isinstance(prepared, BoundPublication):
                bound = self.bind(prepared.version_id, historical_valuation=True)
                if bound != prepared:
                    raise ValueError("canonical preparation manifest mismatch")
                verify_publication_notices(
                    set(bound.manifest.inputs.source_observations)
                )
                for name, definition in bound.manifest.datasets.items():
                    for part in definition.files:
                        scan = self._read_file(definition, part)
                        _verify_issuer_status_inputs(name, scan, bound.manifest.inputs)
                        if scan.select(pl.len()).collect().item() != part.rows:
                            raise ValueError("canonical prepared row count mismatch")
                self.assert_usable(bound.version_id)
                return bound.version_id
            datasets, inputs = prepared
            source_versions = {
                d.source_publication_id
                for d in datasets.values()
                if d.source_publication_id is not None
            }
            if not datasets:
                raise ValueError("publication requires datasets")
            inputs = PublicationInputs.model_validate_json(inputs.model_dump_json())
            for name in ("objects", "versions", "staging"):
                (self.root / name).mkdir(exist_ok=True)
            _sync_directory(self.root)
            previous = self.current_for_preparation(inputs.scope_key)
            reusable = (
                previous.manifest.datasets
                if previous is not None
                and previous.manifest.inputs.code_hash == inputs.code_hash
                and previous.manifest.inputs.environment_hash == inputs.environment_hash
                else {}
            )
            with TemporaryDirectory(dir=self.root / "staging") as directory:
                staging = Path(directory)
                published = {
                    name: self._write_dataset(
                        staging, name, datasets[name], inputs, reusable.get(name)
                    )
                    for name in sorted(datasets)
                }
                fingerprint = _digest(
                    orjson.dumps(
                        {
                            "inputs": inputs.model_dump(
                                mode="json", exclude={"source_cutoff"}
                            ),
                            "datasets": {
                                name: dataset.model_dump(mode="json")
                                for name, dataset in published.items()
                            },
                        },
                        option=orjson.OPT_SORT_KEYS,
                    )
                )
                with self._reader() as connection:
                    existing = connection.execute(
                        "SELECT id FROM versions WHERE build_fingerprint=?",
                        (fingerprint,),
                    ).fetchone()
                if existing is not None:
                    bound = self.bind(
                        str(existing[0]),
                        scope_key=inputs.scope_key,
                        historical_valuation=True,
                    )
                    self._register(
                        bound.version_id,
                        fingerprint,
                        inputs.scope_key,
                        source_versions,
                    )
                    return bound.version_id
                manifest = PublicationManifest(
                    build_fingerprint=fingerprint,
                    inputs=inputs,
                    datasets=published,
                )
                payload = _encode(manifest)
                version_id = _digest(payload)
                _install(
                    staging, self.root / "versions" / f"{version_id}.json", payload
                )
                logger.info(
                    "Canonical publication staging complete",
                    event="canonical_publication_staging_complete",
                    scope_key=inputs.scope_key,
                    staged_file_bytes=sum(
                        path.stat().st_size for path in staging.iterdir()
                    ),
                )
                registered = self._register(
                    version_id, fingerprint, inputs.scope_key, source_versions
                )
                if registered and on_publish is not None:
                    on_publish(datetime.now(UTC))
                return version_id

    @contextmanager
    def _publication_lock(self, *, requests_timestamp: bool) -> Generator[None]:
        if self._uncommitted.get() is not None:
            if requests_timestamp:
                raise ValueError("publication time is only recorded after batch commit")
            yield
        else:
            with self.maintenance():
                self._initialize_catalog()
                yield

    def _write_dataset(
        self,
        staging: Path,
        name: str,
        dataset: CanonicalDataset,
        inputs: PublicationInputs,
        previous: PublishedDataset | None,
    ) -> PublishedDataset:
        if re.fullmatch(r"[a-z][a-z0-9_]*", name) is None:
            raise ValueError(f"invalid canonical dataset: {name}")
        view = dataset.frame.lazy()
        schema = view.collect_schema()
        axis, keys = dataset.date_column, dataset.key_columns
        required, years = self._publication_years(name, dataset, view, schema)
        fingerprint = schema_fingerprint(pl.DataFrame(schema=schema))
        prior_files = (
            {part.start.year: part for part in previous.files}
            if previous is not None
            and previous.schema_fingerprint == fingerprint
            and previous.date_column == axis
            and previous.key_columns == keys
            and previous.time_semantics == dataset.time_semantics
            else {}
        )
        sources = set(inputs.source_observations)
        files: list[PublishedFile] = []
        for year in years:
            part = view.filter(
                pl.col(axis).is_between(date(year, 1, 1), date(year, 12, 31))
            ).collect()
            if part.select(
                pl.any_horizontal(pl.col(sorted(required)).is_null()).any()
            ).item():
                raise ValueError(f"canonical {name} has null identity or time")
            if axis in keys and part.select(keys).is_duplicated().any():
                raise ValueError(f"canonical {name} has duplicate keys")
            _verify_issuer_status_inputs(name, part, inputs)
            if not set(part["source_snapshot_id"].unique()).issubset(sources):
                raise ValueError(
                    f"canonical {name} contains an unbound source snapshot"
                )
            files.append(
                self._write_year(
                    staging,
                    part.sort(keys).rechunk(),
                    axis,
                    previous,
                    prior_files.get(year),
                )
            )
            del part
        return PublishedDataset(
            date_column=axis,
            key_columns=keys,
            time_semantics=dataset.time_semantics,
            schema_fingerprint=fingerprint,
            files=tuple(files),
        )

    @staticmethod
    def _publication_years(
        name: str, dataset: CanonicalDataset, view: pl.LazyFrame, schema: pl.Schema
    ) -> tuple[set[str], list[int]]:
        axis, keys = dataset.date_column, dataset.key_columns
        required = {*keys, axis, "source_snapshot_id"}
        if dataset.time_semantics == "publication":
            required.add("knowledge_date")
        if not keys or not required.issubset(schema):
            raise ValueError(f"canonical {name} missing rows, identity or time columns")
        if schema[axis] != pl.Date:
            raise ValueError(f"canonical {name} partition axis must be Date")
        if "knowledge_date" in schema and schema["knowledge_date"] != pl.Date:
            raise ValueError(f"canonical {name} knowledge axis must be Date")
        years = view.select(pl.col(axis).dt.year().unique()).collect().to_series()
        if years.is_empty():
            raise ValueError(f"canonical {name} missing rows, identity or time columns")
        if years.null_count():
            raise ValueError(f"canonical {name} has null identity or time")
        if axis not in keys and view.select(keys).collect().is_duplicated().any():
            raise ValueError(f"canonical {name} has duplicate keys")
        return required, sorted(years.to_list())

    def _write_year(
        self,
        staging: Path,
        part: pl.DataFrame,
        axis: str,
        previous: PublishedDataset | None,
        prior: PublishedFile | None,
    ) -> PublishedFile:
        # Plain Parquet normalizes Arrow slices, string buffers and null padding.
        plain = BytesIO()
        part.write_parquet(plain, compression="uncompressed", statistics=False)
        normalized = _digest(plain.getvalue())
        plain.close()
        if (
            previous is not None
            and prior is not None
            and normalized == prior.normalized_sha256
        ):
            self._read_file(previous, prior)
            return prior
        buffer = BytesIO()
        part.write_parquet(buffer, compression="zstd", statistics=True)
        payload = buffer.getvalue()
        digest = _digest(payload)
        _install(staging, self.root / "objects" / f"{digest}.parquet", payload)
        bounds = part[axis]
        return PublishedFile(
            sha256=digest,
            normalized_sha256=normalized,
            size=len(payload),
            rows=len(part),
            start=cast(date, bounds.min()),
            end=cast(date, bounds.max()),
        )

    def _initialize_catalog(self) -> None:
        """Recover an interrupted first registration while holding the writer lock."""
        connection = sqlite3.connect(self.root / "catalog.sqlite")
        try:
            with connection:
                connection.execute(
                    "CREATE TABLE IF NOT EXISTS versions "
                    + "(id TEXT PRIMARY KEY, build_fingerprint TEXT NOT NULL UNIQUE, "
                    + "revoked TEXT)"
                )
                connection.execute(
                    "CREATE TABLE IF NOT EXISTS current "
                    + "(scope_key TEXT PRIMARY KEY, "
                    + "version_id TEXT NOT NULL REFERENCES versions(id))"
                )
                connection.execute(
                    """CREATE TABLE IF NOT EXISTS release_registrations (
                        business_date TEXT NOT NULL,
                        batch_id INTEGER NOT NULL,
                        scope_key TEXT NOT NULL,
                        version_id TEXT NOT NULL REFERENCES versions(id),
                        registered_at TEXT,
                        PRIMARY KEY (business_date, batch_id, scope_key)
                    )"""
                )
        finally:
            connection.close()
        _sync_directory(self.root)

    def _register(
        self,
        version_id: str,
        fingerprint: str,
        scope_key: str,
        source_versions: set[str],
    ) -> bool:
        with self._registration_writer() as connection:
            registered = (
                connection.execute(
                    "INSERT OR IGNORE INTO versions(id, build_fingerprint) "
                    + "VALUES (?, ?)",
                    (version_id, fingerprint),
                ).rowcount
                == 1
            )
            self._assert_versions(connection, {version_id, *source_versions})
            connection.execute(
                "INSERT OR REPLACE INTO current VALUES (?, ?)",
                (scope_key, version_id),
            )
        return registered

    @contextmanager
    def _registration_writer(self) -> Generator[sqlite3.Connection]:
        if (connection := self._uncommitted.get()) is not None:
            yield connection
            return
        with closing(sqlite3.connect(self.root / "catalog.sqlite")) as connection:
            with connection:
                yield connection
        _sync_directory(self.root)

    def register_release(
        self,
        day: date,
        versions: Mapping[str, str],
        predecessors: Mapping[str, str],
        *,
        retain_unchanged: bool = False,
    ) -> dict[str, PublicationRegistration]:
        """Record an exact qualified batch in the transaction changing its pointers."""
        connection = self._uncommitted.get()
        if connection is None or not versions:
            raise ValueError("release registration requires a publication batch")
        current = self.current_version_ids()
        for scope, version in versions.items():
            if current.get(scope) == version:
                continue
            if not retain_unchanged or predecessors.get(scope) != version:
                raise ValueError(
                    "release registration differs from the pending pointers"
                )
            manifest = self.bind(version, scope_key=scope).manifest
            if manifest.inputs.context.get("end") != day.isoformat():
                raise ValueError("retained release belongs to a different session")
        prior_batch, prior = self._release_registration(connection, day)
        changed = {
            scope
            for scope, version in versions.items()
            if predecessors.get(scope) != version
        }
        if not changed and all(
            scope in prior and prior[scope].version_id == version
            for scope, version in versions.items()
        ):
            return {scope: prior[scope] for scope in versions}

        registered_at = datetime.now(UTC)
        registrations = prior.copy()
        for scope, version in versions.items():
            previous = prior.get(scope)
            when = (
                previous.registered_at
                if previous and previous.version_id == version
                else registered_at
                if scope in changed
                else None
            )
            registrations[scope] = PublicationRegistration(version, when)
        connection.executemany(
            """INSERT INTO release_registrations
               (business_date, batch_id, scope_key, version_id, registered_at)
               VALUES (?, ?, ?, ?, ?)""",
            (
                (
                    day.isoformat(),
                    prior_batch + 1,
                    scope,
                    registration.version_id,
                    registration.registered_at.isoformat()
                    if registration.registered_at
                    else None,
                )
                for scope, registration in registrations.items()
            ),
        )
        return {scope: registrations[scope] for scope in versions}

    @staticmethod
    def _has_release_registrations(connection: sqlite3.Connection) -> bool:
        return (
            connection.execute(
                """SELECT 1 FROM sqlite_schema
                   WHERE type='table' AND name='release_registrations'"""
            ).fetchone()
            is not None
        )

    @staticmethod
    def _release_registration(
        connection: sqlite3.Connection,
        day: date,
    ) -> tuple[int, dict[str, PublicationRegistration]]:
        target = day.isoformat()
        rows = cast(
            list[tuple[int, str, str, str | None]],
            connection.execute(
                """SELECT batch_id, scope_key, version_id, registered_at
                   FROM release_registrations
                   WHERE business_date = ? AND batch_id = (
                       SELECT max(batch_id) FROM release_registrations
                       WHERE business_date = ?
                   )""",
                (target, target),
            ).fetchall(),
        )
        return (
            rows[0][0] if rows else 0,
            {
                scope: PublicationRegistration(
                    version, datetime.fromisoformat(at) if at else None
                )
                for _, scope, version, at in rows
            },
        )

    def release_registrations(self, day: date) -> dict[str, PublicationRegistration]:
        """Reopen the latest exact batch for a day with original time evidence."""
        if not (self.root / "catalog.sqlite").is_file():
            return {}
        with self._reader() as connection:
            if not self._has_release_registrations(connection):
                return {}
            return self._release_registration(connection, day)[1]

    def registered_release_days(self, through: date) -> tuple[date, ...]:
        """Find registered targets even when a workflow receipt was never written."""
        if not (self.root / "catalog.sqlite").is_file():
            return ()
        with self._reader() as connection:
            if not self._has_release_registrations(connection):
                return ()
            rows = cast(
                list[tuple[str]],
                connection.execute(
                    """SELECT DISTINCT business_date FROM release_registrations
                       WHERE business_date <= ? ORDER BY business_date""",
                    (through.isoformat(),),
                ).fetchall(),
            )
            return tuple(date.fromisoformat(day) for (day,) in rows)

    def assert_usable(self, version_id: str, *other_versions: str) -> None:
        """Qualify related results together against a single SQLite read snapshot."""
        with self._reader() as connection:
            self._assert_versions(connection, {version_id, *other_versions})

    def unusable_versions(self, version_ids: set[str]) -> dict[str, str]:
        """Identify each unavailable version in one catalog read snapshot."""
        if not version_ids:
            return {}
        with self._reader() as connection:
            return self._version_issues(connection, version_ids)

    def current_version_ids(self) -> dict[str, str]:
        """Read the registered current identities without opening their manifests."""
        with self._reader() as connection:
            return dict(connection.execute("SELECT scope_key, version_id FROM current"))

    def current_version_id(self, scope_key: str) -> str | None:
        """Look up one published scope, including on an uninitialized workstation."""
        try:
            (self.root / "catalog.sqlite").stat()
        except FileNotFoundError:
            return None
        with self._reader() as connection:
            row = connection.execute(
                "SELECT version_id FROM current WHERE scope_key=?", (scope_key,)
            ).fetchone()
        return str(row[0]) if row is not None else None

    def stage_workstation_baseline(
        self,
        versions: Mapping[str, str],
        observations: tuple[BaselineObservation, ...] = (),
    ) -> WorkstationBaseline:
        """Register a recoverable combination before changing the default."""
        publications: list[BaselinePublication] = []
        for scope, version in sorted(versions.items()):
            inputs = self.bind(version, scope_key=scope).manifest.inputs
            first = date.fromisoformat(str(inputs.context.get("execution_start")))
            through = date.fromisoformat(str(inputs.context.get("end")))
            if first > through:
                raise ValueError("workstation baseline publication window is reversed")
            publications.append(
                BaselinePublication(
                    scope_key=scope,
                    version_id=version,
                    first=first,
                    through=through,
                    source_cutoff=inputs.source_cutoff,
                )
            )
        baseline = WorkstationBaseline(
            publications=tuple(publications),
            observations=tuple(
                sorted(observations, key=lambda item: (item.dataset, item.snapshot_id))
            ),
        )
        for item in baseline.observations:
            if item.version_id is not None:
                inputs = self.bind(
                    item.version_id, scope_key=item.scope_key
                ).manifest.inputs
                if (
                    inputs.source_observations != (item.snapshot_id,)
                    or inputs.source_cutoff != item.knowledge_cutoff
                ):
                    raise ValueError(
                        "workstation publication does not match its observation"
                    )
        with self._registration_writer() as connection:
            connection.execute("""CREATE TABLE IF NOT EXISTS workstation_baselines (
                id TEXT PRIMARY KEY, manifest BLOB NOT NULL,
                active INTEGER NOT NULL DEFAULT 0 CHECK (active IN (0, 1))
            )""")
            connection.execute("""CREATE UNIQUE INDEX IF NOT EXISTS workstation_active
                ON workstation_baselines(active) WHERE active = 1""")
            self._assert_versions(connection, baseline.version_ids)
            connection.execute(
                """INSERT OR IGNORE INTO workstation_baselines (id, manifest)
                   VALUES (?, ?)""",
                (baseline.baseline_id, baseline.content()),
            )
            self._baseline_from(connection, baseline.baseline_id)
        return baseline

    @staticmethod
    def _baseline_from(
        connection: sqlite3.Connection, baseline_id: str | None
    ) -> WorkstationBaseline | None:
        exists = connection.execute(
            "SELECT 1 FROM sqlite_schema WHERE name = 'workstation_baselines'"
        ).fetchone()
        row = (
            connection.execute(
                "SELECT id, manifest FROM workstation_baselines WHERE active = 1"
                if baseline_id is None
                else "SELECT id, manifest FROM workstation_baselines WHERE id = ?",
                () if baseline_id is None else (baseline_id,),
            ).fetchone()
            if exists
            else None
        )
        if row is None:
            if baseline_id is not None:
                raise ValueError("workstation baseline is not registered")
            return None
        baseline = WorkstationBaseline.model_validate_json(row[1])
        if baseline.baseline_id != row[0]:
            raise ValueError("workstation baseline manifest integrity failed")
        return baseline

    def workstation_baseline(
        self, baseline_id: str | None = None
    ) -> WorkstationBaseline | None:
        """Reopen the default or exact recorded combination without changing it."""
        if baseline_id is None and not (self.root / "catalog.sqlite").is_file():
            return None
        with self._reader() as connection:
            return self._baseline_from(connection, baseline_id)

    def bind_workstation(self, *, scope_key: str) -> BoundPublication:
        """Use the active baseline version for a default workstation input."""
        baseline = self.workstation_baseline()
        version = (
            baseline.select((scope_key,))[scope_key] if baseline is not None else None
        )
        return self.bind(version, scope_key=scope_key)

    def activate_workstation_baseline(
        self,
        baseline_id: str,
        *,
        previous: str | None,
        expected_versions: Mapping[str, str] | None = None,
    ) -> None:
        """Atomically replace the default only if the expected baseline still wins."""
        with (
            self._publication_lock(requests_timestamp=False),
            self._registration_writer() as connection,
        ):
            if not connection.in_transaction:
                connection.execute("BEGIN IMMEDIATE")
            active = self._baseline_from(connection, None)
            if (active.baseline_id if active else None) != previous:
                raise WorkstationBaselineChanged("active workstation baseline changed")
            current = dict(
                connection.execute("SELECT scope_key, version_id FROM current")
            )
            if expected_versions and any(
                current.get(scope) != version
                for scope, version in expected_versions.items()
            ):
                raise WorkstationBaselineChanged(
                    "qualified canonical publication changed"
                )
            baseline = self._baseline_from(connection, baseline_id)
            if baseline is None:
                raise ValueError("workstation baseline is not registered")
            self._assert_versions(connection, baseline.version_ids)
            connection.execute(
                "UPDATE workstation_baselines SET active = 0 WHERE active = 1"
            )
            connection.execute(
                "UPDATE workstation_baselines SET active = 1 WHERE id = ?",
                (baseline_id,),
            )

    def verify_baseline_observations(
        self, evidence_root: Path, baseline: WorkstationBaseline
    ) -> None:
        """Prove that the bound canonical identities and supplementary bytes survive."""
        for item in baseline.publications:
            self.bind(item.version_id, scope_key=item.scope_key)
        payloads = FilesystemProviderPayloadStore(evidence_root)
        for binding in baseline.observations:
            if binding.version_id is not None:
                self.verify_objects(
                    self.bind(binding.version_id, scope_key=binding.scope_key)
                )
            verify_recovery_payloads(
                evidence_root / "metadata/metadata.sqlite",
                payloads,
                (binding.snapshot_id,),
                binding.knowledge_cutoff,
                binding=binding,
            )

    @classmethod
    def _assert_versions(cls, connection: sqlite3.Connection, ids: set[str]) -> None:
        issues = cls._version_issues(connection, ids)
        if issues:
            raise ValueError(next(iter(issues.values())))

    @staticmethod
    def _version_issues(
        connection: sqlite3.Connection, ids: set[str]
    ) -> dict[str, str]:
        rows = dict(
            connection.execute(
                """SELECT id, revoked FROM versions
                   WHERE id IN (SELECT value FROM json_each(?))""",
                (orjson.dumps(sorted(ids)).decode(),),
            )
        )
        return {
            **dict.fromkeys(
                ids - rows.keys(),
                "canonical version is not completed; prepare data first",
            ),
            **{
                identity: f"canonical version revoked: {reason}"
                for identity, reason in rows.items()
                if reason is not None
            },
        }

    def current_for_preparation(self, scope_key: str) -> BoundPublication | None:
        """Select an eligible current publication while holding the preparation lock."""
        with self._reader() as connection:
            row = connection.execute(
                """SELECT v.id FROM current c JOIN versions v ON v.id=c.version_id
                   WHERE c.scope_key=? AND v.revoked IS NULL""",
                (scope_key,),
            ).fetchone()
        return (
            self.bind(str(row[0]), scope_key=scope_key, historical_valuation=True)
            if row
            else None
        )

    def iter_usable_publications(
        self,
        scope_key: str,
        *,
        historical_valuation: bool,
        exclude: str | None = None,
    ) -> Iterator[BoundPublication]:
        """Yield verified retained publications newest first in the requested scope."""
        with self._reader() as connection:
            rows = connection.execute(
                "SELECT id FROM versions WHERE revoked IS NULL ORDER BY rowid DESC"
            ).fetchall()
        for (version_id,) in rows:
            if version_id == exclude:
                continue
            try:
                bound = self.bind(
                    version_id,
                    scope_key=scope_key,
                    historical_valuation=historical_valuation,
                )
            except ValueError:
                continue
            yield bound

    def find_prepared(
        self, scope_key: str, preparation_hash: str
    ) -> BoundPublication | None:
        """Find a matching recipe; publication verifies its bytes before reuse."""
        with self._reader() as connection:
            row = connection.execute(
                "SELECT version_id FROM current WHERE scope_key=?", (scope_key,)
            ).fetchone()
        if row is None:
            return None
        version_id = str(row[0])
        if self._manifest(version_id).inputs.preparation_hash != preparation_hash:
            return None
        return self.bind(version_id, scope_key=scope_key, historical_valuation=True)

    def bind(
        self,
        version_id: str | None = None,
        *,
        scope_key: str | None = None,
        historical_valuation: bool = False,
    ) -> BoundPublication:
        """Bind a complete combination; explicit IDs obey the same revocation gate."""
        explicit_version = version_id is not None
        if version_id is None:
            scope_key = scope_key or "market"
            with self._reader() as connection:
                row = connection.execute(
                    "SELECT version_id FROM current WHERE scope_key=?", (scope_key,)
                ).fetchone()
            if row is None:
                raise ValueError("no completed canonical data; prepare data first")
            version_id = str(row[0])
        if re.fullmatch(r"[0-9a-f]{64}", version_id) is None:
            raise ValueError("invalid canonical version identity")
        self.assert_usable(version_id)
        manifest = self._manifest(version_id)
        actual_scope = manifest.inputs.scope_key
        if actual_scope.startswith(RESTRICTED_VALUATION_PREFIX):
            if not historical_valuation or not explicit_version:
                raise ValueError(
                    "restricted historical valuation requires an explicit replay"
                )
            if scope_key is not None and not scope_key.startswith(
                RESTRICTED_VALUATION_PREFIX
            ):
                actual_scope = actual_scope.removeprefix(RESTRICTED_VALUATION_PREFIX)
        if scope_key is not None and actual_scope != scope_key:
            raise ValueError("canonical publication belongs to a different scope")
        return BoundPublication(version_id, manifest)

    def _manifest(self, version_id: str) -> PublicationManifest:
        if re.fullmatch(r"[0-9a-f]{64}", version_id) is None:
            raise ValueError("invalid canonical version identity")
        try:
            payload = (self.root / "versions" / f"{version_id}.json").read_bytes()
        except OSError as exc:
            raise ValueError("canonical manifest missing or unreadable") from exc
        if _digest(payload) != version_id:
            raise ValueError("canonical manifest integrity mismatch")
        return PublicationManifest.model_validate_json(payload)

    def prune_orphans(self, *, apply: bool = False) -> tuple[str, ...]:
        """Preview or remove unregistered publication debris under the writer lock."""
        if not self.root.exists():
            return ()
        with self.maintenance():
            if any(
                (self.root / name).is_symlink()
                for name in ("objects", "versions", "staging")
            ):
                raise ValueError("canonical layout cannot contain symbolic links")
            self.inspect_current()
            with self._reader() as connection:
                versions = {
                    str(row[0]) for row in connection.execute("SELECT id FROM versions")
                }
            objects = {
                part.sha256
                for identity in versions
                for dataset in self._manifest(identity).datasets.values()
                for part in dataset.files
            }
            candidates = [
                path
                for directory, pattern, retained in (
                    ("objects", r"[0-9a-f]{64}\.parquet", objects),
                    ("versions", r"[0-9a-f]{64}\.json", versions),
                    ("staging", r"tmp[a-z0-9_]{8}", set[str]()),
                )
                for path in (self.root / directory).glob("*")
                if re.fullmatch(pattern, path.name) and path.stem not in retained
            ]
            if any(path.is_symlink() for path in candidates):
                raise ValueError("canonical orphan path cannot be a symlink")
            names = tuple(
                sorted(path.relative_to(self.root).as_posix() for path in candidates)
            )
            if apply:
                for path in candidates:
                    if path.is_dir():
                        shutil.rmtree(path)
                    else:
                        path.unlink()
                    _sync_directory(path.parent)
            return names

    def recovery_manifests(
        self, version_ids: set[str]
    ) -> dict[str, PublicationManifest]:
        """Read exact registered manifests for an offline recovery inspection."""
        if not version_ids:
            return {}
        if not (self.root / "catalog.sqlite").is_file():
            raise ValueError(f"canonical version {min(version_ids)} is not registered")
        with self._reader() as connection:
            registered = {
                row[0] for row in connection.execute("SELECT id FROM versions")
            }
        if missing := version_ids - registered:
            raise ValueError(f"canonical version {min(missing)} is not registered")
        return {identity: self._manifest(identity) for identity in sorted(version_ids)}

    def inspect_current(
        self,
        *,
        evidence_root: Path | None = None,
        verify_retained_adjustments: Callable[[str, datetime], None] | None = None,
    ) -> dict[str, str]:
        """Verify registered inputs, including versions bound by active runs."""
        with self._reader() as connection:
            rows = connection.execute(
                "SELECT scope_key, version_id FROM current ORDER BY scope_key"
            ).fetchall()
            registered = {
                row[0] for row in connection.execute("SELECT id FROM versions")
            }
            releases = (
                cast(
                    list[tuple[str, str, str, str | None]],
                    connection.execute(
                        """SELECT business_date, scope_key, version_id, registered_at
                           FROM release_registrations"""
                    ).fetchall(),
                )
                if self._has_release_registrations(connection)
                else []
            )
        current = dict(rows)
        if set(current.values()) - registered:
            raise ValueError("canonical current version is not registered")
        manifests = {identity: self._manifest(identity) for identity in registered}
        if {manifest.inputs.scope_key for manifest in manifests.values()} != set(
            current
        ):
            raise ValueError("canonical registered scope lacks its current pointer")
        if any(
            manifests[identity].inputs.scope_key != scope
            for scope, identity in current.items()
        ):
            raise ValueError("canonical current scope mismatch")
        for day, scope, identity, registered_at in releases:
            manifest = manifests.get(identity)
            if (
                manifest is None
                or manifest.inputs.scope_key != scope
                or manifest.inputs.context.get("end") != day
                or (
                    registered_at is not None
                    and datetime.fromisoformat(registered_at).utcoffset() is None
                )
            ):
                raise ValueError("canonical release registration identity mismatch")
        notices = self._verify_registered_files(
            manifests, set(current.values()) if evidence_root is not None else set()
        )
        if evidence_root is not None:
            store = FilesystemProviderPayloadStore(evidence_root)
            for identity in current.values():
                inputs = manifests[identity].inputs
                require_suspension_end_notices(
                    inputs.context,
                    inputs.source_observations,
                    {
                        sid
                        for dataset, ids in notices[identity].items()
                        if dataset in SUSPENSION_NOTICE_DATASETS
                        for sid in ids
                    },
                )
                verify_publication_notices(
                    set(inputs.source_observations).union(*notices[identity].values())
                )
                verify_recovery_payloads(
                    evidence_root / "metadata/metadata.sqlite",
                    store,
                    _recovery_provider_sources(inputs, verify_retained_adjustments),
                    inputs.source_cutoff,
                )
            if baseline := self.workstation_baseline():
                self.verify_baseline_observations(evidence_root, baseline)
        return current

    def _verify_registered_files(
        self, manifests: dict[str, PublicationManifest], current: set[str]
    ) -> dict[str, dict[str, set[str]]]:
        verified: dict[tuple[str, str, int, int], set[str]] = {}
        notices: dict[str, dict[str, set[str]]] = {}
        for identity, manifest in manifests.items():
            notices[identity] = {}
            for name, definition in manifest.datasets.items():
                notices[identity][name] = set()
                for part in definition.files:
                    key = (
                        part.sha256,
                        definition.schema_fingerprint,
                        part.rows,
                        part.size,
                    )
                    check_status = identity in current and name == "stock_execution"
                    if key not in verified or check_status:
                        frame = self._read_file(definition, part).collect()
                        if check_status:
                            _verify_issuer_status_inputs(name, frame, manifest.inputs)
                        if frame.height != part.rows:
                            raise ValueError("canonical restored row count mismatch")
                        verified[key] = issuer_notice_ids(frame.lazy())
                    notices[identity][name].update(verified[key])
        return notices

    def _read_definition(
        self,
        bound: BoundPublication,
        dataset: str,
        query: CanonicalRead,
    ) -> PublishedDataset:
        self.assert_usable(bound.version_id)
        if _digest(_encode(bound.manifest)) != bound.version_id:
            raise ValueError("canonical bound manifest integrity mismatch")
        definition = bound.manifest.datasets.get(dataset)
        if definition is None:
            raise ValueError(
                f"canonical dataset missing: {dataset}; prepare data first"
            )
        if (
            query.start is not None
            and query.end is not None
            and query.start > query.end
        ):
            raise ValueError("canonical request start exceeds end")
        return definition

    def _verified_partitions(
        self,
        inputs: PublicationInputs,
        dataset: str,
        definition: PublishedDataset,
        query: CanonicalRead,
        *,
        scan_directory: Path | None = None,
    ) -> Iterator[pl.LazyFrame]:
        parts = definition.files_for_window(query.start, query.end)
        if not parts:
            raise ValueError(
                f"canonical {dataset} has no partition for requested window"
            )
        for part in parts:
            scan = self._read_file(definition, part, scan_directory)
            if dataset == "stock_execution":
                selected = _project(
                    scan, definition.date_column, replace(query, columns=None)
                )
                _verify_issuer_status_inputs(dataset, selected, inputs)
            yield _project(scan, definition.date_column, query)

    def verify_objects(self, bound: BoundPublication) -> dict[str, int]:
        """Check all retained bytes when reporting availability without opening rows."""
        started = perf_counter()
        self.assert_usable(bound.version_id)
        if _digest(_encode(bound.manifest)) != bound.version_id:
            raise ValueError("canonical bound manifest integrity mismatch")
        objects = {
            (part.sha256, part.size)
            for dataset in bound.manifest.datasets.values()
            for part in dataset.files
        }
        for digest, size in sorted(objects):
            source = self.root / "objects" / f"{digest}.parquet"
            try:
                with source.open("rb") as stream:
                    if (
                        os.fstat(stream.fileno()).st_size != size
                        or hashlib.file_digest(stream, "sha256").hexdigest() != digest
                    ):
                        raise ValueError("canonical file integrity mismatch")
            except OSError as exc:
                raise ValueError(
                    "canonical file integrity: unable to read partition"
                ) from exc
        self.assert_usable(bound.version_id)
        logger.info(
            "Canonical object verification complete",
            event="canonical_objects_verified",
            scope_key=bound.manifest.inputs.scope_key,
            object_count=len(objects),
            verified_file_bytes=sum(size for _, size in objects),
            duration_seconds=perf_counter() - started,
        )
        return dict(sorted(objects))

    def assert_archive_present(
        self, version_id: str, objects: Mapping[str, int]
    ) -> None:
        """Check live presence and registration of a previously verified archive."""
        if re.fullmatch(r"[0-9a-f]{64}", version_id) is None or not objects:
            raise ValueError("invalid canonical archive identity")
        for digest, size in objects.items():
            if re.fullmatch(r"[0-9a-f]{64}", digest) is None or size <= 0:
                raise ValueError("invalid canonical archive object")
        missing = {f"{digest}.parquet" for digest in objects}
        try:
            manifest = (self.root / "versions" / f"{version_id}.json").stat()
            if not stat.S_ISREG(manifest.st_mode) or not manifest.st_size:
                raise ValueError("canonical archive manifest is missing or empty")
            # The receipt records byte verification. Enumerate physical names for
            # live absence, without restating or reopening every immutable object.
            with os.scandir(self.root / "objects") as entries:
                for entry in entries:
                    if entry.name in missing and entry.is_file(follow_symlinks=False):
                        missing.remove(entry.name)
                        if not missing:
                            break
        except OSError as exc:
            raise ValueError("canonical archive member missing or unreadable") from exc
        if missing:
            raise ValueError("canonical archive member missing")
        self.assert_usable(version_id)

    def verify_readable(
        self,
        bound: BoundPublication,
        dataset: str,
        query: CanonicalRead = CanonicalRead(),
    ) -> pl.Schema:
        """Verify persisted partitions and return their schema without loading rows."""
        definition = self._read_definition(bound, dataset, query)
        partitions = self._verified_partitions(
            bound.manifest.inputs, dataset, definition, query
        )
        schema = next(partitions).collect_schema()
        for _ in partitions:
            pass
        self.assert_usable(bound.version_id)
        return schema

    def scan_verified(
        self, bound: BoundPublication, dataset: str, query: CanonicalRead
    ) -> pl.LazyFrame:
        """Pin each verified partition independently of the canonical source path."""
        definition = self._read_definition(bound, dataset, query)
        if self._scan_directory is not None:
            try:
                self._scan_directory.mkdir(parents=True, exist_ok=True)
            except OSError as exc:
                raise ValueError("unable to create canonical scan directory") from exc
        scan = pl.concat(
            self._verified_partitions(
                bound.manifest.inputs,
                dataset,
                definition,
                query,
                scan_directory=self._scan_directory,
            ),
            parallel=False,
        )
        self.assert_usable(bound.version_id)
        return scan

    def read(
        self,
        bound: BoundPublication,
        dataset: str,
        query: CanonicalRead = CanonicalRead(),
    ) -> pl.DataFrame:
        """Reuse verified owned frames, with exact request keys and isolated returns."""
        definition = self._read_definition(bound, dataset, query)
        key = (bound.version_id, dataset, query)
        with self._cache_lock:
            cached = self._cache.get(key)
            if cached is not None:
                self._cache.move_to_end(key)
                return cached.clone()
        result = pl.concat(
            scan.collect()
            for scan in self._verified_partitions(
                bound.manifest.inputs, dataset, definition, query
            )
        )
        self.assert_usable(bound.version_id)
        self._remember(key, result)
        return result

    def _remember(
        self, key: tuple[str, str, CanonicalRead], result: pl.DataFrame
    ) -> None:
        """Bound retained materializations by estimated Polars buffer bytes."""
        size = result.estimated_size()
        if 0 < size <= self._cache_max_bytes:
            with self._cache_lock:
                previous = self._cache.pop(key, None)
                if previous is not None:
                    self._cache_bytes -= previous.estimated_size()
                while self._cache_bytes + size > self._cache_max_bytes:
                    _, evicted = self._cache.popitem(last=False)
                    self._cache_bytes -= evicted.estimated_size()
                self._cache[key] = result.clone()
                self._cache_bytes += size

    def _read_file(
        self,
        definition: PublishedDataset,
        part: PublishedFile,
        scan_directory: Path | None = None,
    ) -> pl.LazyFrame:
        """Verify the exact owned source which Polars will scan."""
        source = self.root / "objects" / f"{part.sha256}.parquet"
        try:
            with source.open("rb") as stream:
                if os.fstat(stream.fileno()).st_size != part.size:
                    raise ValueError("canonical file integrity mismatch")
                if scan_directory is None:
                    payload = stream.read(part.size + 1)
                    if len(payload) != part.size or _digest(payload) != part.sha256:
                        raise ValueError("canonical file integrity mismatch")
                    scan = pl.scan_parquet(payload)
                else:
                    # Polars retains this anonymous file descriptor on POSIX.
                    with TemporaryFile(dir=scan_directory) as owned:
                        remaining = part.size
                        while remaining:
                            chunk = stream.read(min(remaining, 1024 * 1024))
                            if not chunk:
                                raise ValueError("canonical file integrity mismatch")
                            owned.write(chunk)
                            remaining -= len(chunk)
                        owned.seek(0)
                        if (
                            stream.read(1)
                            or hashlib.file_digest(owned, "sha256").hexdigest()
                            != part.sha256
                        ):
                            raise ValueError("canonical file integrity mismatch")
                        owned.seek(0)
                        scan = pl.scan_parquet(owned)
        except OSError as exc:
            raise ValueError(
                "canonical file integrity: unable to read or pin partition"
            ) from exc
        schema = scan.collect_schema()
        if (
            schema_fingerprint(pl.DataFrame(schema=schema))
            != definition.schema_fingerprint
        ):
            raise ValueError("canonical physical schema mismatch")
        return scan

    def revoke(self, version_id: str, reason: str) -> None:
        """Restrict both latest and explicit use without changing historical files."""
        if not reason.strip():
            raise ValueError("revocation requires a reason")
        self.assert_usable(version_id)
        connection = sqlite3.connect(self.root / "catalog.sqlite")
        try:
            with connection:
                connection.execute(
                    "UPDATE versions SET revoked=? WHERE id=?", (reason, version_id)
                )
        finally:
            connection.close()
