"""
Input data preparation for derived materialization.

Provides the ``InputContext`` parameter object, the ``DerivedInputProvider``
protocol (and two built-in implementations), and the ``prepare_input_frame``
helper that validates dependency columns against an input frame.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Protocol, cast

import polars as pl
from ditto_features.derived_types import (
    DerivedRole,
    DerivedSpec,
    MaterializationProfile,
)
from ditto_features.materialization import (
    DerivedExecutionPlan,
    DerivedMaterializationRequest,
)
from ditto_features.models.derived import DerivedSpecRecord
from ditto_kernel.market import CalendarId, GrainId, TimeSpec
from ditto_kernel.strategy import ExecutionPolicy

from ditto_application.exceptions import AppProcessError

__all__ = [
    "DerivedInput",
    "DerivedInputProvider",
    "InMemoryDerivedInputProvider",
    "InputContext",
    "MissingDependencyError",
    "UnavailableDerivedInputProvider",
    "hydrate_spec",
    "prepare_input_frame",
]


# ---------------------------------------------------------------------------
# InputContext & DerivedInputProvider
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class InputContext:
    """Encapsulates all parameters needed for input loading."""

    spec: DerivedSpec
    request: DerivedMaterializationRequest
    plan: DerivedExecutionPlan
    dependencies: tuple[str, ...]


@dataclass(frozen=True)
class DerivedInput:
    """Materialized facts and the exact identities of the bytes actually loaded."""

    frame: pl.DataFrame
    source_snapshot_id: str | None = None
    source_snapshot_ids: tuple[str, ...] = ()
    data_version_id: str | None = None
    data_limitations: tuple[str, ...] = ()
    knowledge_cutoff: str | None = None
    history_start: str | None = None
    history_end: str | None = None
    cross_section: bool = False
    membership_clock_steps: tuple[pl.Expr, ...] = ()

    def assert_covers(self, request: DerivedMaterializationRequest) -> None:
        """Expanded output coverage must fit the actually bound publication."""
        if self.data_version_id is not None and (
            self.history_start is None
            or self.history_end is None
            or request.request_start < self.history_start
            or request.request_end > self.history_end
        ):
            raise AppProcessError(
                "canonical publication cannot cover retained output coverage"
            )


class DerivedInputProvider(Protocol):
    """Input seam used by the materialization orchestrator."""

    def load_input(self, context: InputContext) -> DerivedInput:
        """Bind and materialize one exact set of derived inputs."""
        ...

    def assert_usable(self, loaded: DerivedInput) -> None:
        """Recheck the loaded input identities before publishing a result."""
        ...


class InMemoryDerivedInputProvider:
    """Test input provider backed by an in-memory frame mapping."""

    def __init__(self, frames: dict[str, pl.DataFrame]) -> None:
        self._frames = frames

    def load_input(self, context: InputContext) -> DerivedInput:
        """Load one in-memory input frame."""
        frame = self._frames.get(context.spec.id)
        if frame is None:
            raise AppProcessError(
                f"missing input frame for derived_id={context.spec.id}"
            )
        identity = context.request.source_snapshot_id
        return DerivedInput(
            frame,
            source_snapshot_id=identity,
            source_snapshot_ids=(identity,) if identity is not None else (),
        )

    def assert_usable(self, loaded: DerivedInput) -> None:
        """In-memory test inputs have no mutable publication catalog."""


class UnavailableDerivedInputProvider:
    """Runtime placeholder until real source loading is wired."""

    def load_input(self, context: InputContext) -> DerivedInput:
        """Raise until a runtime source loader is wired."""
        raise NotImplementedError(
            f"Phase 3 input backend not wired for derived_id={context.spec.id}"
        )

    def assert_usable(self, loaded: DerivedInput) -> None:
        """An unavailable backend cannot certify any loaded input."""
        raise NotImplementedError("derived input backend not wired")


# ---------------------------------------------------------------------------
# MissingDependencyError
# ---------------------------------------------------------------------------


class MissingDependencyError(AppProcessError):
    """Raised when required dependency columns are missing from input data."""

    def __init__(self, missing: list[str], available: list[str]) -> None:
        self.missing = missing
        self.available = available
        super().__init__(
            f"Missing required dependency columns: {missing}. "
            + f"Available columns: {available}"
        )


# ---------------------------------------------------------------------------
# Spec hydration
# ---------------------------------------------------------------------------


def hydrate_spec(record: DerivedSpecRecord) -> DerivedSpec:
    """Reconstruct a DerivedSpec from its persisted record."""
    payload = record.spec_json
    return DerivedSpec(
        id=str(_require_payload(payload, "id", record.derived_id)),
        version=_require_int_payload(payload, "version", record.derived_id),
        role=_derived_role(
            _require_payload(payload, "role", record.derived_id),
            record.derived_id,
        ),
        materialization_profile=_materialization_profile(
            _require_payload(payload, "materialization_profile", record.derived_id),
            record.derived_id,
        ),
        expression=str(_require_payload(payload, "expression", record.derived_id)),
        entity_keys=tuple(
            cast(list[str], payload.get("entity_keys", ["instrument_id"]))
        ),
        grain=cast(GrainId, str(payload.get("grain", "1d"))),
        time_keys=_optional_str_tuple_payload(payload, "time_keys"),
        calendar=cast(CalendarId, str(payload.get("calendar", "cn_stock"))),
        description=_optional_str_payload(payload, "description"),
        time_spec=_time_spec(payload.get("time_spec"), record.derived_id),
        operator_versions=dict(
            cast(dict[str, str], payload.get("operator_versions", {}))
        ),
        universe_id=_optional_str_payload(payload, "universe_id"),
        execution_policy=_execution_policy(payload.get("execution_policy")),
    )


def _derived_role(value: object, derived_id: str) -> DerivedRole:
    normalized = str(value)
    try:
        return DerivedRole(normalized)
    except ValueError:
        msg = (
            f"malformed derived spec payload field role has invalid value: {normalized}"
        )
        raise AppProcessError(
            msg,
            derived_id=derived_id,
            field="role",
            value=normalized,
        ) from None


def _materialization_profile(value: object, derived_id: str) -> MaterializationProfile:
    normalized = str(value)
    try:
        return MaterializationProfile(normalized)
    except ValueError:
        msg = (
            "malformed derived spec payload field materialization_profile "
            f"has invalid value: {normalized}"
        )
        raise AppProcessError(
            msg,
            derived_id=derived_id,
            field="materialization_profile",
            value=normalized,
        ) from None


def _optional_str_payload(payload: Mapping[str, object], key: str) -> str | None:
    value = payload.get(key)
    if value is None:
        return None
    return str(value)


def _optional_str_tuple_payload(
    payload: Mapping[str, object], key: str
) -> tuple[str, ...] | None:
    value = payload.get(key)
    if value is None:
        return None
    return tuple(cast(list[str], value))


def _time_spec(raw: object, derived_id: str) -> TimeSpec | None:
    if raw is None:
        return None
    if not isinstance(raw, Mapping):
        raise AppProcessError(
            "malformed derived spec payload field time_spec must be a mapping",
            derived_id=derived_id,
            field="time_spec",
        )
    time_spec = cast(Mapping[str, object], raw)
    event_time_key = time_spec.get("event_time_key")
    if event_time_key is None:
        missing_field = "time_spec.event_time_key"
        raise AppProcessError(
            f"malformed derived spec payload missing required field: {missing_field}",
            derived_id=derived_id,
            field=missing_field,
        )
    availability_time_key = time_spec.get("availability_time_key")
    return TimeSpec(
        event_time_key=str(event_time_key),
        availability_time_key=str(availability_time_key)
        if availability_time_key
        else None,
    )


def _execution_policy(raw: object) -> ExecutionPolicy:
    if raw is None:
        return ExecutionPolicy()
    d = cast(dict[str, Any], raw)
    return ExecutionPolicy(
        pit_required=bool(d.get("pit_required", True)),
        normalization_preset=str(d.get("normalization_preset", "default")),
        adj_type=str(d.get("adj_type", "none")),
    )


def _require_payload(
    payload: Mapping[str, object], key: str, derived_id: str
) -> object:
    if key not in payload:
        raise AppProcessError(
            f"malformed derived spec payload missing required field: {key}",
            derived_id=derived_id,
            field=key,
        )
    return payload[key]


def _require_int_payload(
    payload: Mapping[str, object], key: str, derived_id: str
) -> int:
    value = _require_payload(payload, key, derived_id)
    if not isinstance(value, int) or isinstance(value, bool):
        raise AppProcessError(
            f"malformed derived spec payload field {key} must be an int",
            derived_id=derived_id,
            field=key,
            value=value,
        )
    return value


# ---------------------------------------------------------------------------
# Input frame preparation
# ---------------------------------------------------------------------------


def prepare_input_frame(
    *,
    frame: pl.DataFrame,
    spec: DerivedSpec,
    dependencies: tuple[str, ...],
) -> pl.DataFrame:
    """Prepare input frame, validating dependencies and dataset namespaces."""
    sort_columns = [*spec.entity_keys, *spec.effective_time_keys]
    prepared = frame.sort(sort_columns)

    # Detect bare-column collisions across distinct datasets.
    bare_to_deps: dict[str, set[str]] = {}
    for dependency in dependencies:
        if "." in dependency:
            _, _, bare = dependency.partition(".")
            bare_to_deps.setdefault(bare, set()).add(dependency)

    missing: list[str] = []
    aliases: list[pl.Expr] = []
    for dependency in dependencies:
        if dependency in prepared.columns:
            continue
        if "." in dependency:
            _, _, bare = dependency.partition(".")
            if len(bare_to_deps.get(bare, ())) > 1:
                # Ambiguous bare collision (e.g. market vs benchmark): fail closed.
                missing.append(dependency)
                continue
            if bare in prepared.columns:
                aliases.append(pl.col(bare).alias(dependency))
                continue
        missing.append(dependency)

    if missing:
        raise MissingDependencyError(
            missing=missing,
            available=list(prepared.columns),
        )

    if aliases:
        prepared = prepared.with_columns(aliases)

    return prepared
