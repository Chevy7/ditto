"""Verified replay artifact bundle value types and fill-row decoder."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol, cast

from ditto_backtest.config import validate_canonical_sha256
from ditto_backtest.manifest_types import ReplayArtifactRef
from ditto_kernel.identity import InstrumentId
from ditto_kernel.order import OrderSide
from ditto_portfolio.accounting.fills import FillEvent

from ditto_application.exceptions import AppProcessError
from ditto_application.processes.execution._research_replay_codec import (
    RESEARCH_REPLAY_EVIDENCE_VERSION,
    RUN_MANIFEST_ARTIFACT_KIND,
)


@dataclass(frozen=True, slots=True)
class VerifiedReplayBundle:
    """One run bundle returned only after verifying its required artifacts."""

    run_id: str
    manifest_payload: Mapping[str, object]
    report_payload: Mapping[str, object]
    manifest_artifact: ReplayArtifactRef
    reproduction_fingerprint: str
    report_artifact_id: str
    verified_artifacts: tuple[ReplayArtifactRef, ...]
    fill_log: tuple[FillEvent, ...] | None = None
    fill_log_artifact_id: str | None = None
    schema_version: int = RESEARCH_REPLAY_EVIDENCE_VERSION

    def __post_init__(self) -> None:
        """Reject incomplete or ambiguous verified-read claims."""
        _validate_bundle_header(self)
        _validate_bundle_artifacts(self)
        _validate_bundle_fill(self)


def _validate_bundle_header(bundle: VerifiedReplayBundle) -> None:
    if type(bundle.schema_version) is not int or (
        bundle.schema_version != RESEARCH_REPLAY_EVIDENCE_VERSION
    ):
        raise AppProcessError(
            "unsupported verified replay bundle schema_version",
            reason="invalid_verified_replay_bundle",
        )
    if not bundle.run_id or bundle.run_id != bundle.run_id.strip():
        raise AppProcessError(
            "verified replay bundle run_id must be canonical",
            reason="invalid_verified_replay_bundle",
        )
    if not isinstance(cast(object, bundle.manifest_payload), Mapping) or not isinstance(
        cast(object, bundle.report_payload), Mapping
    ):
        raise AppProcessError(
            "verified replay JSON payloads must be mappings",
            reason="invalid_verified_replay_bundle",
        )
    if type(bundle.manifest_artifact) is not ReplayArtifactRef or (
        bundle.manifest_artifact.artifact_kind != RUN_MANIFEST_ARTIFACT_KIND
        or bundle.manifest_artifact.artifact_format != "json"
    ):
        raise AppProcessError(
            "manifest_artifact must be one verified run_manifest JSON artifact",
            reason="invalid_verified_replay_bundle",
        )
    validate_canonical_sha256(
        bundle.reproduction_fingerprint,
        field_name="reproduction_fingerprint",
    )
    if not bundle.report_artifact_id or (
        bundle.report_artifact_id != bundle.report_artifact_id.strip()
    ):
        raise AppProcessError(
            "report_artifact_id must be canonical",
            reason="invalid_verified_replay_bundle",
        )


def _validate_bundle_artifacts(bundle: VerifiedReplayBundle) -> None:
    if not isinstance(cast(object, bundle.verified_artifacts), tuple) or not (
        bundle.verified_artifacts
    ):
        raise AppProcessError(
            "verified_artifacts must be a non-empty tuple",
            reason="invalid_verified_replay_bundle",
        )
    if any(type(item) is not ReplayArtifactRef for item in bundle.verified_artifacts):
        raise AppProcessError(
            "verified_artifacts must contain exact ReplayArtifactRef values",
            reason="invalid_verified_replay_bundle",
        )
    verified_ids = tuple(item.artifact_id for item in bundle.verified_artifacts)
    if len(set(verified_ids)) != len(verified_ids):
        raise AppProcessError(
            "verified artifact IDs must be unique",
            reason="invalid_verified_replay_bundle",
        )
    if bundle.manifest_artifact.artifact_id in set(verified_ids):
        raise AppProcessError(
            "manifest artifact must be separate from replay result artifacts",
            reason="invalid_verified_replay_bundle",
        )


def _validate_bundle_fill(bundle: VerifiedReplayBundle) -> None:
    if bundle.fill_log is not None and not isinstance(
        cast(object, bundle.fill_log), tuple
    ):
        raise AppProcessError(
            "fill_log must be an immutable tuple when present",
            reason="invalid_verified_replay_bundle",
        )
    if (bundle.fill_log is None) != (bundle.fill_log_artifact_id is None):
        raise AppProcessError(
            "fill_log and fill_log_artifact_id must be provided together",
            reason="invalid_verified_replay_bundle",
        )


class VerifiedReplayArtifactReader(Protocol):
    """Application-owned port for a fully verified indexed run bundle."""

    def read_bundle(self, run_id: str) -> VerifiedReplayBundle:
        """Read a run only after verifying every indexed measurement."""
        ...


def fill_from_indexed_row(row: dict[str, object]) -> FillEvent:
    """Decode one persisted fill_log parquet row into a FillEvent."""
    correlation_id_raw = row.get("correlation_id")
    correlation_id = str(correlation_id_raw) if correlation_id_raw is not None else None
    return FillEvent(
        fill_id=str(row["fill_id"]),
        order_id=str(row["order_id"]),
        instrument_id=InstrumentId(int(cast(int | str, row["instrument_id"]))),
        direction=OrderSide(str(row["direction"])),
        filled_quantity=int(cast(int | str, row["filled_quantity"])),
        fill_price=float(cast(float | int | str, row["fill_price"])),
        fee=float(cast(float | int | str, row["fee"])),
        slippage=float(cast(float | int | str, row["slippage"])),
        event_time=_parse_fill_event_time(row["event_time"]),
        cumulative_quantity=int(cast(int | str, row["cumulative_quantity"])),
        leaves_quantity=int(cast(int | str, row["leaves_quantity"])),
        correlation_id=correlation_id,
    )


def _parse_fill_event_time(value: object) -> datetime:
    if isinstance(value, datetime):
        return value
    if isinstance(value, str):
        try:
            return datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError as exc:
            raise AppProcessError(
                f"Unsupported fill event_time value: {value!r}"
            ) from exc
    raise AppProcessError(f"Unsupported fill event_time value: {value!r}")
