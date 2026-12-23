"""Research artifact file I/O service."""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
from collections.abc import Callable, Mapping
from contextlib import suppress
from dataclasses import asdict
from io import BytesIO
from pathlib import Path, PurePosixPath
from typing import Literal, NamedTuple, cast

import polars as pl

from ditto_analysis.errors import (
    ExperimentConflictError,
    ExperimentIntegrityError,
    ExperimentSpecError,
    ResearchDatasetError,
)
from ditto_analysis.research._artifact_file_primitives import (
    fsync_entry as _fsync_entry,
)
from ditto_analysis.research._artifact_file_primitives import (
    open_directory as _open_directory,
)
from ditto_analysis.research.specs import DatasetSnapshot

__all__ = ["ResearchArtifactService", "validate_artifact_relative_path"]

_DRIVE_PREFIX_LENGTH = 2

ExportFormat = Literal["parquet", "csv", "feather", "sqlite"]
_EXPORT_WRITERS: dict[ExportFormat, str] = {
    "parquet": "write_parquet",
    "csv": "write_csv",
    "feather": "write_ipc",
}


def validate_artifact_relative_path(relative_path: str) -> PurePosixPath:
    """Validate a canonical relative POSIX path under the artifact root."""
    raw_path = cast("object", relative_path)
    if (
        not isinstance(raw_path, str)
        or not relative_path
        or relative_path != relative_path.strip()
        or relative_path.startswith("/")
        or "\\" in relative_path
        or "\x00" in relative_path
        or "//" in relative_path
        or (
            len(relative_path) >= _DRIVE_PREFIX_LENGTH
            and relative_path[0].isalpha()
            and relative_path[1] == ":"
        )
    ):
        raise ExperimentSpecError(
            "artifact path must be a canonical relative POSIX path",
            details={
                "reason_code": "invalid_artifact_relative_path",
                "relative_path": relative_path,
            },
        )
    path = PurePosixPath(relative_path)
    if any(part in ("", ".", "..") for part in relative_path.split("/")):
        raise ExperimentSpecError(
            "artifact path cannot contain dot or empty segments",
            details={
                "reason_code": "invalid_artifact_relative_path",
                "relative_path": relative_path,
            },
        )
    return path


class PublishedResearchSnapshot(NamedTuple):
    """Identity of a complete immutable dataset or spine artifact set."""

    snapshot_id: str
    data_path: str
    manifest_hash: str
    created_at: str


class ResearchArtifactService:
    """Encapsulates analysis-owned research artifact file I/O."""

    def __init__(
        self,
        *,
        artifact_root: Path,
        sqlite_export: Callable[[pl.DataFrame, str], bytes] | None = None,
    ) -> None:
        self._root = Path(artifact_root).resolve()
        self._sqlite_export = sqlite_export

    @property
    def artifact_root(self) -> Path:
        """Return the research artifact root directory."""
        return self._root

    def _path(self, relative_path: str) -> Path:
        canonical = validate_artifact_relative_path(relative_path)
        path = (self._root / Path(*canonical.parts)).resolve()
        if not path.is_relative_to(self._root):
            raise ExperimentSpecError(
                "artifact path escapes its resolved canonical root",
                details={"reason_code": "invalid_artifact_relative_path"},
            )
        return path

    def _atomic_write(
        self,
        relative_path: str,
        write: Callable[[Path], object],
    ) -> None:
        target = self._path(relative_path)
        target.parent.mkdir(parents=True, exist_ok=True)
        descriptor, temporary_name = tempfile.mkstemp(
            prefix=f".{target.name}.",
            suffix=".tmp",
            dir=target.parent,
        )
        os.close(descriptor)
        temporary = Path(temporary_name)
        try:
            write(temporary)
            with temporary.open("r+b") as stream:
                os.fsync(stream.fileno())
            temporary.replace(target)
        finally:
            with suppress(FileNotFoundError):
                temporary.unlink()

    def publish_immutable_artifact(
        self,
        relative_path: str,
        payload: bytes,
    ) -> str:
        """
        Publish final evidence bytes once, returning their SHA-256 digest.

        Unlike the generic ``write_*`` methods, this operation never replaces an
        existing target. Replaying identical bytes is a no-op; any other replay is
        a typed persistence conflict.
        """
        target = self._path(relative_path)
        incoming_sha256 = hashlib.sha256(payload).hexdigest()
        try:
            existing = target.read_bytes()
        except FileNotFoundError:
            pass
        else:
            digest = self._validate_immutable_replay(
                relative_path=relative_path,
                existing=existing,
                incoming=payload,
                incoming_sha256=incoming_sha256,
            )
            self._fsync_parent_directory(target)
            return digest

        target.parent.mkdir(parents=True, exist_ok=True)
        descriptor, temporary_name = tempfile.mkstemp(
            prefix=f".{target.name}.",
            suffix=".tmp",
            dir=target.parent,
        )
        temporary = Path(temporary_name)
        try:
            with os.fdopen(descriptor, "wb") as stream:
                descriptor = -1
                stream.write(payload)
                stream.flush()
                os.fsync(stream.fileno())
            try:
                os.link(temporary, target)
            except FileExistsError:
                existing = target.read_bytes()
                digest = self._validate_immutable_replay(
                    relative_path=relative_path,
                    existing=existing,
                    incoming=payload,
                    incoming_sha256=incoming_sha256,
                )
                self._fsync_parent_directory(target)
                return digest
            self._fsync_parent_directory(target)
            return incoming_sha256
        finally:
            if descriptor >= 0:
                with suppress(OSError):
                    os.close(descriptor)
            with suppress(FileNotFoundError):
                temporary.unlink()

    def publish_research_snapshot(
        self,
        *,
        namespace: str,
        prefix: str,
        identity_field: str,
        frame: pl.DataFrame,
        metadata: Mapping[str, object],
        created_at: str,
        extra_json_files: Mapping[str, Mapping[str, object]] | None = None,
    ) -> PublishedResearchSnapshot:
        """
        Publish all files before the caller commits a catalog record.

        Content and logical inputs determine identity; retrying a partial publish
        fills missing files and refuses conflicting bytes. The first published
        metadata fixes creation time even after a failed catalog commit.
        """
        buffer = BytesIO()
        frame.write_parquet(buffer)
        payload = buffer.getvalue()
        extras = dict(extra_json_files or {})
        content = {**metadata, "data_sha256": hashlib.sha256(payload).hexdigest()}
        identity = hashlib.sha256(
            json.dumps(
                {"metadata": content, "files": extras},
                ensure_ascii=False,
                separators=(",", ":"),
                sort_keys=True,
            ).encode("utf-8")
        ).hexdigest()
        snapshot_id = f"{prefix}-{identity}"
        directory = f"{namespace}/snapshots/{snapshot_id}"
        data_path = f"{directory}/data.parquet"
        fixed = {**content, identity_field: snapshot_id, "data_path": data_path}
        self.publish_immutable_artifact(data_path, payload)
        for name, data in extras.items():
            self.publish_immutable_artifact(
                f"{directory}/{name}",
                json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True).encode(
                    "utf-8"
                ),
            )
        manifest_path = f"{directory}/metadata.json"
        try:
            stored = self.read_json(manifest_path)
        except FileNotFoundError:
            candidate = {**fixed, "created_at": created_at}
            manifest_hash = hashlib.sha256(
                json.dumps(
                    candidate, ensure_ascii=False, separators=(",", ":"), sort_keys=True
                ).encode("utf-8")
            ).hexdigest()
            try:
                self.publish_immutable_artifact(
                    manifest_path,
                    json.dumps(
                        {**candidate, "manifest_hash": manifest_hash},
                        ensure_ascii=False,
                        indent=2,
                        sort_keys=True,
                    ).encode("utf-8"),
                )
            except ExperimentConflictError:
                pass
            stored = self.read_json(manifest_path)
        actual = dict(stored)
        actual_hash = actual.pop("manifest_hash", None)
        expected_hash = hashlib.sha256(
            json.dumps(
                actual, ensure_ascii=False, separators=(",", ":"), sort_keys=True
            ).encode("utf-8")
        ).hexdigest()
        stored_created_at = actual.pop("created_at", None)
        if (
            actual != fixed
            or actual_hash != expected_hash
            or not isinstance(stored_created_at, str)
        ):
            raise ExperimentIntegrityError(
                "research snapshot metadata conflicts with its content identity",
                details={
                    "reason_code": "research_snapshot_integrity",
                    "snapshot_id": snapshot_id,
                },
            )
        return PublishedResearchSnapshot(
            snapshot_id, data_path, expected_hash, stored_created_at
        )

    @staticmethod
    def _fsync_parent_directory(target: Path) -> None:
        directory_descriptor = _open_directory(target.parent, durable=True)
        try:
            _fsync_entry(directory_descriptor)
        finally:
            os.close(directory_descriptor)

    @staticmethod
    def _validate_immutable_replay(
        *,
        relative_path: str,
        existing: bytes,
        incoming: bytes,
        incoming_sha256: str,
    ) -> str:
        existing_sha256 = hashlib.sha256(existing).hexdigest()
        if existing_sha256 == incoming_sha256 and existing == incoming:
            return incoming_sha256
        raise ExperimentConflictError(
            "immutable artifact already exists with different content",
            details={
                "reason_code": "immutable_artifact_conflict",
                "relative_path": relative_path,
                "existing_sha256": existing_sha256,
                "incoming_sha256": incoming_sha256,
            },
        )

    def read_parquet(self, relative_path: str) -> pl.DataFrame:
        """Read a parquet file by its relative path from artifact_root."""
        path = self._path(relative_path)
        if not path.exists():
            raise FileNotFoundError(f"research parquet not found: {relative_path}")
        return pl.read_parquet(path)

    def write_parquet(
        self,
        relative_path: str,
        frame: pl.DataFrame,
    ) -> None:
        """Write a parquet file, creating parent directories as needed."""
        self._atomic_write(relative_path, frame.write_parquet)

    def read_verified_snapshot(self, snapshot: DatasetSnapshot) -> pl.DataFrame:
        """Read the exact frame covered by the saved snapshot identity."""
        return self._read_verified_snapshot(snapshot)[0]

    def read_verified_report(self, snapshot: DatasetSnapshot) -> dict[str, object]:
        """Read the report included in the same complete snapshot identity."""
        return self._read_verified_snapshot(snapshot)[1]

    def _read_verified_snapshot(
        self, snapshot: DatasetSnapshot
    ) -> tuple[pl.DataFrame, dict[str, object]]:
        """Verify the saved manifest, report and exact owned data bytes together."""
        metadata = self.read_json(
            f"{snapshot.data_path.rsplit('/', 1)[0]}/metadata.json"
        )
        manifest_hash = metadata.pop("manifest_hash", None)
        actual_hash = hashlib.sha256(
            json.dumps(
                metadata, ensure_ascii=False, separators=(",", ":"), sort_keys=True
            ).encode("utf-8")
        ).hexdigest()
        identity_content = {
            key: value
            for key, value in metadata.items()
            if key not in {"snapshot_id", "data_path", "created_at"}
        }
        data_hash = metadata.pop("data_sha256", None)
        expected = asdict(snapshot)
        expected.pop("manifest_hash")
        if (
            manifest_hash != snapshot.manifest_hash
            or actual_hash != snapshot.manifest_hash
            or json.dumps(
                metadata, ensure_ascii=False, separators=(",", ":"), sort_keys=True
            ).encode("utf-8")
            != json.dumps(
                expected, ensure_ascii=False, separators=(",", ":"), sort_keys=True
            ).encode("utf-8")
        ):
            raise ExperimentIntegrityError("research export snapshot manifest mismatch")
        report = self.read_json(
            f"{snapshot.data_path.rsplit('/', 1)[0]}/build_report.json"
        )
        identity = hashlib.sha256(
            json.dumps(
                {"metadata": identity_content, "files": {"build_report.json": report}},
                ensure_ascii=False,
                separators=(",", ":"),
                sort_keys=True,
            ).encode("utf-8")
        ).hexdigest()
        if snapshot.snapshot_id != f"rds-{identity}":
            raise ExperimentIntegrityError("research snapshot report identity mismatch")
        payload = self._path(snapshot.data_path).read_bytes()
        if hashlib.sha256(payload).hexdigest() != data_hash:
            raise ExperimentIntegrityError("research export snapshot checksum mismatch")
        frame = pl.read_parquet(BytesIO(payload))
        if frame.height != snapshot.row_count:
            raise ExperimentIntegrityError(
                "research export snapshot row count mismatch"
            )
        return frame, report

    def export_dataset(
        self,
        relative_path: str,
        frame: pl.DataFrame,
        *,
        fmt: ExportFormat = "parquet",
        provenance: Mapping[str, object] | None = None,
        table_name: str = "dataset",
        validate: Callable[[], None] | None = None,
    ) -> dict[str, object]:
        """Export data with immutable publication and a checksum sidecar."""
        self._path(relative_path)
        writer_name = _EXPORT_WRITERS.get(fmt)
        if writer_name is None and fmt != "sqlite":
            supported = (*_EXPORT_WRITERS, "sqlite")
            raise ResearchDatasetError(
                f"unsupported format: {fmt!r}",
                relative_path=relative_path,
                format=fmt,
                supported=supported,
                supported_formats=supported,
            )
        if fmt == "sqlite":
            if self._sqlite_export is None:
                raise ResearchDatasetError("SQLite export adapter is not configured")
            payload = self._sqlite_export(frame, table_name)
        else:
            buffer = BytesIO()
            writer = cast(
                "Callable[[BytesIO], object]", getattr(frame, str(writer_name))
            )
            writer(buffer)
            payload = buffer.getvalue()
        digest = hashlib.sha256(payload).hexdigest()
        receipt: dict[str, object] = {
            "path": relative_path,
            "format": fmt,
            "row_count": frame.height,
            "schema": [
                {"name": name, "dtype": str(dtype)}
                for name, dtype in frame.schema.items()
            ],
            "sha256": digest,
            "source": dict(provenance or {}),
        }
        if fmt == "sqlite":
            receipt["table_name"] = table_name
        manifest_path = f"{relative_path}.manifest.json"
        receipt_bytes = json.dumps(
            receipt, ensure_ascii=False, indent=2, sort_keys=True
        ).encode("utf-8")
        for existing_path, incoming in (
            (relative_path, payload),
            (manifest_path, receipt_bytes),
        ):
            existing = self._path(existing_path)
            if existing.exists():
                self._validate_immutable_replay(
                    relative_path=existing_path,
                    existing=existing.read_bytes(),
                    incoming=incoming,
                    incoming_sha256=hashlib.sha256(incoming).hexdigest(),
                )
        if validate is not None:
            validate()
        self.publish_immutable_artifact(relative_path, payload)
        if validate is not None:
            validate()
        self.publish_immutable_artifact(manifest_path, receipt_bytes)
        return receipt

    def read_json(self, relative_path: str) -> dict[str, object]:
        """Read a JSON file by its relative path from artifact_root."""
        path = self._path(relative_path)
        if not path.exists():
            raise FileNotFoundError(f"research JSON not found: {relative_path}")
        payload = json.loads(path.read_bytes())
        if not isinstance(payload, dict):
            raise ResearchDatasetError(
                f"expected JSON object at {relative_path}",
                relative_path=relative_path,
                expected="object",
                actual=type(payload).__name__,
            )
        return cast(dict[str, object], payload)

    def write_json(
        self,
        relative_path: str,
        data: Mapping[str, object],
    ) -> None:
        """Write a JSON file with sorted keys, creating parent directories."""
        payload = json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True).encode(
            "utf-8"
        )
        self._atomic_write(relative_path, lambda path: path.write_bytes(payload))
