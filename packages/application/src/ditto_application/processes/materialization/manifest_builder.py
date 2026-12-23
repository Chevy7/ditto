"""Manifest building — 产物身份（兼容性 manifest）构建."""

from __future__ import annotations

import platform
from dataclasses import asdict, replace
from hashlib import sha256
from typing import cast

from ditto_features.derived_types import DerivedSpec
from ditto_features.expression.contracts import CompileIdentity
from ditto_features.materialization.publication import (
    CompatibilityManifest,
    CompatibilityManifestRecord,
)
from ditto_features.materialization.time_evidence import (
    CANONICAL_AVAILABILITY_VERSION,
    DECISION_MEMBERSHIP_VERSION,
)
from ditto_features.services.spec_registration import factor_spec_hash
from ditto_platform.foundation import json_dumps_bytes
from ditto_platform.foundation.json_types import JsonDict

from ditto_application.config import now_iso
from ditto_application.config.settings import ResearchExecutionSettings
from ditto_application.processes.materialization.types import DerivedInput

__all__ = ["build_manifest_record"]


# ---------------------------------------------------------------------------
# Manifest record
# ---------------------------------------------------------------------------


def build_manifest_record(
    *,
    spec: DerivedSpec,
    compile_identity: CompileIdentity,
    inputs: DerivedInput,
    knowledge_cutoff: str,
    implementation: ResearchExecutionSettings | None = None,
) -> CompatibilityManifestRecord:
    """Build a persisted manifest record for publication safety."""
    flags = _compile_flags_dict(compile_identity.global_compile_flags)
    manifest = CompatibilityManifest(
        runtime_code_version=implementation.code_version if implementation else None,
        environment_lock_hash=implementation.environment_lock_hash
        if implementation
        else None,
        spec_hash=factor_spec_hash(spec),
        compile_cache_key=compile_identity.cache_key,
        engine_codegen_version=compile_identity.engine_codegen_version,
        analysis_version=compile_identity.analysis_version,
        polars_version=compile_identity.polars_version,
        expr_serialization_format=compile_identity.expr_serialization_format,
        operator_fingerprint=compile_identity.operator_fingerprint,
        global_compile_flags=flags,
        calendar_id=spec.calendar,
        timezone="Asia/Shanghai",
        time_semantics_version=DECISION_MEMBERSHIP_VERSION
        if "membership_column" in flags or inputs.cross_section
        else CANONICAL_AVAILABILITY_VERSION
        if inputs.data_version_id
        else "time-v1",
        source_snapshot_id=inputs.source_snapshot_id,
        source_snapshot_ids=inputs.source_snapshot_ids,
        knowledge_cutoff=knowledge_cutoff,
        data_version_id=inputs.data_version_id,
        data_limitations=inputs.data_limitations,
        universe=spec.universe_id or "full_market",
        python_version=platform.python_version(),
        platform=platform.platform(),
        builder_version="unified-derived-v1",
    )
    manifest_hash = _manifest_hash(_manifest_payload(manifest))
    manifest = replace(manifest, manifest_hash=manifest_hash)
    payload = asdict(manifest)
    return CompatibilityManifestRecord(
        derived_id=spec.id,
        version=spec.version,
        manifest_hash=manifest_hash,
        payload=cast(JsonDict, payload),
        created_at=now_iso(),
    )


def _manifest_payload(manifest: CompatibilityManifest) -> JsonDict:
    payload = cast(JsonDict, asdict(manifest))
    payload.pop("manifest_hash", None)
    return payload


def _compile_flags_dict(flags: tuple[str, ...]) -> dict[str, str | int | float | bool]:
    parsed: dict[str, str | int | float | bool] = {}
    for flag in flags:
        if "=" not in flag:
            parsed[flag] = True
            continue
        key, value = flag.split("=", 1)
        parsed[key] = value
    return parsed


def _manifest_hash(payload: JsonDict) -> str:
    serialized = json_dumps_bytes(payload, sort_keys=True)
    return sha256(serialized).hexdigest()
