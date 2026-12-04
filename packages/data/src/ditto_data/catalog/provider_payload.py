"""Content-addressed immutable provider payload artifacts."""

from __future__ import annotations

import os
import re
import stat
from collections.abc import Callable
from dataclasses import dataclass, replace
from functools import lru_cache
from pathlib import Path, PurePosixPath
from typing import Protocol, runtime_checkable
from uuid import uuid4

import orjson
import polars as pl
from ditto_platform.foundation import ChecksumCompute, logger

from ditto_data.config.dataset_checksum import dataset_sort_keys

__all__ = [
    "FilesystemProviderPayloadStore",
    "ProviderPayloadArtifact",
    "ProviderPayloadReader",
    "ProviderPayloadWriter",
    "schema_fingerprint",
]

_IDENTITY_PATTERN = re.compile(r"[a-z0-9][a-z0-9_-]*")
_CHECKSUM_PATTERN = re.compile(r"[0-9a-f]{32}")
_PAYLOAD_ROOT = PurePosixPath("provider_payloads")
_MAX_CACHED_CLOSE_ROWS = 20_000
# #646 added checksum sort keys for these datasets after artifacts were retained.
_LEGACY_UNSORTED_DATASETS = frozenset({"commodity_daily", "fx_daily"})
_SCHEMA_COLLISION_MESSAGE = "provider payload checksum collides across schemas: {uri}"


def _validate_identity(field: str, value: str) -> None:
    if _IDENTITY_PATTERN.fullmatch(value) is None:
        raise ValueError(f"invalid provider payload {field}: {value!r}")


def schema_fingerprint(frame: pl.DataFrame) -> str:
    """Value checksums are dtype-blind; this pins column order and dtypes."""
    return orjson.dumps(
        [[name, str(dtype)] for name, dtype in frame.schema.items()]
    ).decode()


def _schema_fingerprint(frame: pl.DataFrame) -> bytes:
    return schema_fingerprint(frame).encode()


@dataclass(frozen=True, slots=True)
class ProviderPayloadArtifact:
    """Identity and location of one immutable normalized provider response."""

    dataset_id: str
    source: str
    checksum: str
    row_count: int
    uri: str
    schema_fingerprint: str | None = None

    def __post_init__(self) -> None:
        """Reject identities that could alias or escape the content path."""
        _validate_identity("dataset_id", self.dataset_id)
        _validate_identity("source", self.source)
        if _CHECKSUM_PATTERN.fullmatch(self.checksum) is None:
            raise ValueError(f"invalid provider payload checksum: {self.checksum!r}")
        if self.row_count < 0:
            raise ValueError("provider payload row_count must be non-negative")
        expected_uri = (
            _PAYLOAD_ROOT / self.source / self.dataset_id / f"{self.checksum}.parquet"
        ).as_posix()
        if self.uri != expected_uri:
            raise ValueError("provider payload uri does not match its identity")


@runtime_checkable
class ProviderPayloadWriter(Protocol):
    """Retain normalized provider responses under immutable identities."""

    def retain_payload(
        self,
        *,
        dataset_id: str,
        source: str,
        payload: pl.DataFrame,
    ) -> ProviderPayloadArtifact:
        """Persist payload once and return its content-addressed identity."""
        ...


@runtime_checkable
class ProviderPayloadReader(Protocol):
    """Read and verify one exact provider payload artifact."""

    def read_payload(self, artifact: ProviderPayloadArtifact) -> pl.DataFrame:
        """Return the exact artifact or fail closed on absence or drift."""
        ...


class FilesystemProviderPayloadStore:
    """Parquet-backed provider payload store that never mutates an identity."""

    def __init__(self, data_root: Path) -> None:
        self._data_root = data_root.expanduser().resolve(strict=False)
        self._close_payload = lru_cache(maxsize=24)(self._read_close_payload)
        self._verified_projection = lru_cache(maxsize=512)(self._verify_projection)

    def close_health_reader(self) -> ProviderPayloadReader:
        """Reuse only small verified payloads for the close health projection."""
        return _CloseHealthPayloadReader(self._close_health_frame)

    def retain_payload(
        self,
        *,
        dataset_id: str,
        source: str,
        payload: pl.DataFrame,
    ) -> ProviderPayloadArtifact:
        """Persist a normalized response by deterministic dataframe checksum."""
        _validate_identity("dataset_id", dataset_id)
        _validate_identity("source", source)
        checksum = ChecksumCompute.from_dataframe(
            payload,
            dataset_sort_keys(dataset_id),
        )
        artifact = ProviderPayloadArtifact(
            dataset_id=dataset_id,
            source=source,
            checksum=checksum,
            row_count=len(payload),
            uri=(
                _PAYLOAD_ROOT / source / dataset_id / f"{checksum}.parquet"
            ).as_posix(),
        )
        path = self._resolve_uri(artifact.uri)
        if path.exists():
            retained = self._read_parquet(path)
            self._verify_artifact(artifact, retained)
            # ponytail: value checksums are dtype-blind, so equal values with
            # different physical schemas must fail closed instead of aliasing
            # one artifact to two schema versions. 唯一例外=双零行退化
            # （见 _tolerate_empty_schema_drift，票 local-021）。
            if retained.schema != payload.schema:
                if not self._tolerate_empty_schema_drift(artifact, retained, payload):
                    raise ValueError(_SCHEMA_COLLISION_MESSAGE.format(uri=artifact.uri))
                return self._tolerated_artifact(artifact, path, retained)
            self._publish_fingerprint(path, payload)
            return artifact

        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_name(f".{path.name}.{uuid4().hex}.tmp")
        try:
            payload.write_parquet(temporary)
            self._verify_artifact(artifact, self._read_parquet(temporary))
            try:
                # A hard link publishes atomically: exactly one physical schema
                # can win a checksum path, and racing losers verify the winner.
                os.link(temporary, path)
            except FileExistsError:
                pass
            retained = self._read_parquet(path)
            self._verify_artifact(artifact, retained)
            if retained.schema != payload.schema:
                if not self._tolerate_empty_schema_drift(artifact, retained, payload):
                    raise ValueError(_SCHEMA_COLLISION_MESSAGE.format(uri=artifact.uri))
                return self._tolerated_artifact(artifact, path, retained)
        finally:
            temporary.unlink(missing_ok=True)
        self._publish_fingerprint(path, payload)
        return artifact

    def read_payload(self, artifact: ProviderPayloadArtifact) -> pl.DataFrame:
        """Read an immutable response and verify checksum, rows and schema."""
        path = self._resolve_uri(artifact.uri)
        frame = self._read_parquet(path)
        self._verify_artifact(artifact, frame, allow_legacy_order=True)
        fingerprint = path.with_name(f"{path.name}.schema")
        if not fingerprint.exists():
            raise ValueError(
                f"provider payload schema fingerprint is missing: {artifact.uri}"
            )
        retained = fingerprint.read_bytes()
        if retained != _schema_fingerprint(frame) or (
            artifact.schema_fingerprint is not None
            and retained.decode() != artifact.schema_fingerprint
        ):
            raise ValueError(
                f"provider payload schema fingerprint mismatch: {artifact.uri}"
            )
        return frame

    def read_filtered_payload(
        self, artifact: ProviderPayloadArtifact, predicate: pl.Expr
    ) -> pl.DataFrame:
        """Filter a verified file without holding its full decoded frame."""
        path = self._resolve_uri(artifact.uri)
        fingerprint = path.with_name(f"{path.name}.schema")
        identity = (*_file_identity(path), *_file_identity(fingerprint))
        self._verified_projection(artifact, identity)
        selected = pl.scan_parquet(path).filter(predicate).collect(engine="streaming")
        if identity != (*_file_identity(path), *_file_identity(fingerprint)):
            raise ValueError(
                "immutable provider payload changed during a filtered read"
            )
        return selected

    def _verify_projection(
        self, artifact: ProviderPayloadArtifact, _identity: tuple[int, ...]
    ) -> None:
        self.read_payload(artifact)

    def _close_health_frame(self, artifact: ProviderPayloadArtifact) -> pl.DataFrame:
        if artifact.row_count > _MAX_CACHED_CLOSE_ROWS:
            return self.read_payload(artifact)
        path = self._resolve_uri(artifact.uri)
        identity = (
            *_file_identity(path),
            *_file_identity(path.with_name(f"{path.name}.schema")),
        )
        # The caller can update its frame without mutating the cached table.
        return self._close_payload(artifact, identity).clone()

    def _read_close_payload(
        self, artifact: ProviderPayloadArtifact, _identity: tuple[int, ...]
    ) -> pl.DataFrame:
        return self.read_payload(artifact)

    @staticmethod
    def _tolerate_empty_schema_drift(
        artifact: ProviderPayloadArtifact,
        retained: pl.DataFrame,
        payload: pl.DataFrame,
    ) -> bool:
        """
        零行 artifact 的 schema 分歧容忍（票 local-021，裁决 b）.

        空帧校验和退化为常量（``ChecksumCompute`` 对空帧恒同摘要），零行
        工件共享一个身份是校验和退化的假象而非内容撞车——mapping/schema
        演进后同数据集零行载荷必然相撞（local-013 修复 dividend_yield 列
        类型后的 #767 零分红成员即此形态）。保留首见 schema 工件不动、
        告警留痕；非空帧值校验和随内容分化，不存在此退化，仍 fail-closed。
        """
        if retained.height or payload.height:
            return False
        logger.warning(
            "zero-row payload artifact schema drift tolerated",
            event="provider_payload_empty_schema_drift",
            dataset=artifact.dataset_id,
            source=artifact.source,
            checksum=artifact.checksum,
            retained_schema=schema_fingerprint(retained),
            payload_schema=schema_fingerprint(payload),
        )
        return True

    def _tolerated_artifact(
        self,
        artifact: ProviderPayloadArtifact,
        path: Path,
        retained: pl.DataFrame,
    ) -> ProviderPayloadArtifact:
        """
        零行容忍返回值按物理留存 schema 标注（对抗轴 F1/F2，票 local-021）.

        快照侧会把返回的 fingerprint 当作该观察的 schema 钉在证据行上；
        若透传调用方帧的新 schema，物理旧工件与新钉指纹必然在
        read_payload 上撕裂。此处补发/自愈物理 schema 的 sidecar 并把
        其指纹标注在返回身份上，证据链读回与留存字节恒一致。
        """
        self._publish_fingerprint(path, retained)
        return replace(artifact, schema_fingerprint=schema_fingerprint(retained))

    @staticmethod
    def _publish_fingerprint(path: Path, frame: pl.DataFrame) -> None:
        """Persist the physical schema beside the artifact it describes."""
        fingerprint = path.with_name(f"{path.name}.schema")
        expected = _schema_fingerprint(frame)
        if fingerprint.exists():
            if fingerprint.read_bytes() != expected:
                raise ValueError(
                    f"provider payload schema fingerprint conflicts: {path.name}"
                )
            return
        temporary = path.with_name(f".{fingerprint.name}.{uuid4().hex}.tmp")
        temporary.write_bytes(expected)
        try:
            os.link(temporary, fingerprint)
        except FileExistsError:
            pass
        finally:
            temporary.unlink(missing_ok=True)

    def _resolve_uri(self, uri: str) -> Path:
        relative = PurePosixPath(uri)
        if relative.is_absolute() or ".." in relative.parts:
            raise ValueError("provider payload uri escapes data_root")
        path = (self._data_root / Path(*relative.parts)).resolve(strict=False)
        try:
            path.relative_to(self._data_root)
        except ValueError as error:
            raise ValueError("provider payload uri escapes data_root") from error
        return path

    @staticmethod
    def _read_parquet(path: Path) -> pl.DataFrame:
        try:
            return pl.read_parquet(path)
        except (OSError, pl.exceptions.PolarsError) as error:
            raise ValueError(
                "immutable provider payload is missing or unreadable"
            ) from error

    @staticmethod
    def _verify_artifact(
        artifact: ProviderPayloadArtifact,
        payload: pl.DataFrame,
        *,
        allow_legacy_order: bool = False,
    ) -> None:
        checksum = ChecksumCompute.from_dataframe(
            payload,
            dataset_sort_keys(artifact.dataset_id),
        )
        if (
            checksum != artifact.checksum
            and allow_legacy_order
            and artifact.dataset_id in _LEGACY_UNSORTED_DATASETS
        ):
            checksum = ChecksumCompute.from_dataframe(payload)
        if checksum != artifact.checksum or len(payload) != artifact.row_count:
            raise ValueError("immutable provider payload checksum or row count drifted")


class _CloseHealthPayloadReader:
    def __init__(self, read: Callable[[ProviderPayloadArtifact], pl.DataFrame]) -> None:
        self._read = read

    def read_payload(self, artifact: ProviderPayloadArtifact) -> pl.DataFrame:
        return self._read(artifact)


def _file_identity(path: Path) -> tuple[int, ...]:
    info = path.stat()
    if not stat.S_ISREG(info.st_mode) or not info.st_size:
        raise ValueError("provider payload member missing or unreadable")
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns
