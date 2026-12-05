"""Immutable source responses before business normalization, with acquisition facts."""

from __future__ import annotations

import hashlib
import os
import re
import sqlite3
import uuid
from collections.abc import Generator, Mapping
from contextlib import closing, contextmanager
from contextvars import ContextVar
from datetime import UTC, datetime
from pathlib import Path

import orjson
from ditto_platform.foundation import atomic_bytes_write

from ditto_data.catalog.exchange_fund_share import verify_exchange_share_recovery

_observations: ContextVar[list[str] | None] = ContextVar(
    "source_observations", default=None
)


@contextmanager
def source_observation_scope() -> Generator[None]:
    """Keep HTTP observation references local to one synchronous ingestion unit."""
    token = _observations.set([])
    try:
        yield
    finally:
        _observations.reset(token)


def source_observation_ids() -> tuple[str, ...]:
    """Evidence collected in this ingestion unit; older inputs have no raw claim."""
    return tuple(_observations.get() or ())


def _durable_bytes(path: Path, payload: bytes) -> None:
    if path.exists():
        if path.read_bytes() != payload:
            raise ValueError("source observation immutable content checksum mismatch")
    else:
        atomic_bytes_write(payload, path)
    # Directory entries must survive a crash before completion can reference them.
    descriptor = os.open(path.parent, os.O_RDONLY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


class SourceObservationArchive:
    """Content-addressed source responses and separate acquisition records."""

    def __init__(
        self,
        root: Path,
        *,
        source: str = "tushare",
        license_reference: str | None = None,
    ) -> None:
        if re.fullmatch(r"[a-z][a-z0-9_-]*", source) is None:
            raise ValueError("invalid source observation provider")
        self.root = root
        self._source = source
        self._license_reference = license_reference

    def retain(
        self,
        *,
        api_name: str,
        fields: str,
        parameters: Mapping[str, str | int],
        data: dict[str, object],
    ) -> str:
        """Retain original fields and values before DataFrame coercion."""
        acquired_at = datetime.now(UTC).isoformat()
        if {key.casefold() for key in parameters} & {
            "token",
            "api_key",
            "secret",
            "password",
            "authorization",
        }:
            raise ValueError("credentials must not enter source observation parameters")
        body = orjson.dumps(data, option=orjson.OPT_SORT_KEYS)
        digest = hashlib.sha256(body).hexdigest()
        for directory in (self.root, self.root / "objects", self.root / "observations"):
            directory.mkdir(parents=True, exist_ok=True)
            descriptor = os.open(directory.parent, os.O_RDONLY)
            try:
                os.fsync(descriptor)
            finally:
                os.close(descriptor)
        _durable_bytes(self.root / "objects" / f"{digest}.json", body)
        record = orjson.dumps(
            {
                "source": self._source,
                "api_name": api_name,
                "request_fields": fields,
                "request_parameters": dict(parameters),
                "source_schema": data.get("fields"),
                "acquired_at": acquired_at,
                "acquisition_nonce": uuid.uuid4().hex,
                "content_sha256": digest,
                "size_bytes": len(body),
                "source_license": self._license_reference,
                # A received page (including an empty one) proves no dataset coverage.
                "completion": "response_received",
            },
            option=orjson.OPT_SORT_KEYS,
        )
        identity = hashlib.sha256(record).hexdigest()
        _durable_bytes(self.root / "observations" / f"{identity}.json", record)
        active = _observations.get()
        if active is not None:
            active.append(identity)
        return identity

    def read(self, identity: str) -> tuple[dict[str, object], dict[str, object]]:
        """Verify the acquisition record and actual source content before reading."""
        if re.fullmatch(r"[a-f0-9]{64}", identity) is None:
            raise ValueError("invalid source observation identity")
        record_bytes = (self.root / "observations" / f"{identity}.json").read_bytes()
        if hashlib.sha256(record_bytes).hexdigest() != identity:
            raise ValueError("source observation record checksum mismatch")
        record = orjson.loads(record_bytes)
        digest = record["content_sha256"]
        if not isinstance(digest, str) or re.fullmatch(r"[a-f0-9]{64}", digest) is None:
            raise ValueError("invalid source content identity")
        body = (self.root / "objects" / f"{digest}.json").read_bytes()
        if (
            len(body) != record["size_bytes"]
            or hashlib.sha256(body).hexdigest() != digest
        ):
            raise ValueError("source observation content checksum mismatch")
        return record, orjson.loads(body)

    def verify(self, *, metadata_database: Path) -> None:
        """Check records and registered references without initializing state."""
        identities = {path.stem for path in (self.root / "observations").glob("*.json")}
        if metadata_database.exists():
            with closing(
                sqlite3.connect(
                    f"{metadata_database.resolve().as_uri()}?mode=ro", uri=True
                )
            ) as connection:
                if connection.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
                    ("provider_snapshot_raw_observations",),
                ).fetchone():
                    identities.update(
                        row[0]
                        for row in connection.execute(
                            "SELECT DISTINCT observation_id "
                            + "FROM provider_snapshot_raw_observations"
                        )
                    )
                verify_exchange_share_recovery(connection, self.read)
        for identity in identities:
            self.read(identity)
