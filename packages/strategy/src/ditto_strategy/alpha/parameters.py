"""Canonical StrategySpec parameter values and SHA-256 identity hashing."""

from __future__ import annotations

import hashlib
import json
import math
from collections.abc import Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import NoReturn, cast

from ditto_strategy.alpha._canonical_values import canonicalize_float_identity
from ditto_strategy.alpha._parameter_paths import (
    escape_parameter_path_segment,
    legacy_parameter_path,
)
from ditto_strategy.errors import StrategySpecError

__all__ = [
    "CandidateParameter",
    "EffectiveParameter",
    "ParameterValue",
    "ParameterValueType",
    "canonical_parameter_hash",
    "escape_parameter_path_segment",
    "legacy_parameter_path",
]

type ParameterValue = bool | int | float | str


class ParameterValueType(StrEnum):
    """Exact canonical scalar types accepted by parameter values."""

    BOOLEAN = "bool"
    INTEGER = "int"
    FLOAT = "float"
    STRING = "string"
    ENUM = "enum"


def _spec_invalid(
    message: str,
    *,
    reason: str,
    **details: object,
) -> NoReturn:
    payload: dict[str, object] = {
        "code": "SPEC_INVALID",
        "reason": reason,
    }
    payload.update(details)
    raise StrategySpecError(message, details=payload)


def _canonical_scalar(value: object, *, path: str) -> ParameterValue:
    if type(value) not in {bool, int, float, str}:
        _spec_invalid(
            "candidate parameter value must be a canonical scalar",
            reason="invalid_parameter_value",
            path=path,
            actual_type=type(value).__name__,
        )
    if isinstance(value, float):
        if not math.isfinite(value):
            _spec_invalid(
                "candidate parameter float must be finite",
                reason="invalid_parameter_value",
                path=path,
                actual_value=value,
            )
        return canonicalize_float_identity(value)
    if isinstance(value, int) and not isinstance(value, bool):
        try:
            json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        except (TypeError, ValueError, OverflowError):
            _spec_invalid(
                "candidate parameter integer has no canonical JSON identity",
                reason="invalid_parameter_value",
                path=path,
                actual_type="int",
            )
    if isinstance(value, str):
        try:
            value.encode("utf-8")
        except UnicodeEncodeError:
            _spec_invalid(
                "candidate parameter string has no canonical UTF-8 identity",
                reason="invalid_parameter_value",
                path=path,
                actual_type="str",
            )
    return cast(ParameterValue, value)


def _require_nonempty_path(
    value: object,
    *,
    message: str,
    location: str = "parameter.path",
) -> str:
    if not isinstance(value, str) or not value:
        _spec_invalid(
            message,
            reason="invalid_parameter_path",
            path=location,
            actual_type=type(value).__name__,
        )
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        _spec_invalid(
            "parameter path has no canonical UTF-8 identity",
            reason="invalid_parameter_path",
            path=location,
            actual_type="str",
        )
    return value


@dataclass(frozen=True)
class CandidateParameter:
    """One typed candidate override received after transport parsing."""

    path: str
    value: ParameterValue

    def __post_init__(self) -> None:
        """Validate the canonical scalar at this transport boundary."""
        _require_nonempty_path(
            self.path,
            message="candidate parameter path must be non-empty",
            location="candidate_parameter.path",
        )
        object.__setattr__(
            self,
            "value",
            _canonical_scalar(self.value, path=self.path),
        )


@dataclass(frozen=True)
class EffectiveParameter:
    """One canonical path/value pair after baseline expansion and binding."""

    path: str
    value: ParameterValue

    def __post_init__(self) -> None:
        """Validate the expanded canonical path/value identity."""
        _require_nonempty_path(
            self.path,
            message="effective parameter path must be non-empty",
            location="effective_parameter.path",
        )
        object.__setattr__(
            self,
            "value",
            _canonical_scalar(self.value, path=self.path),
        )


def canonical_parameter_hash(values: Sequence[EffectiveParameter]) -> str:
    """Return the canonical SHA-256 identity of complete effective values."""
    runtime_values = cast(object, values)
    if not isinstance(runtime_values, Sequence) or isinstance(
        runtime_values,
        (str, bytes, bytearray),
    ):
        _spec_invalid(
            "effective parameters must be a canonical sequence",
            reason="invalid_effective_parameters",
            path="effective_parameters",
            actual_type=type(runtime_values).__name__,
        )
    canonical_values: list[tuple[str, ParameterValue]] = []
    for index, item in enumerate(cast(Sequence[object], runtime_values)):
        if not isinstance(item, EffectiveParameter):
            _spec_invalid(
                "effective parameters must contain only EffectiveParameter values",
                reason="invalid_effective_parameters",
                path=f"effective_parameters[{index}]",
                actual_type=type(item).__name__,
            )
        path = _require_nonempty_path(
            item.path,
            message="effective parameter path must be non-empty",
            location=f"effective_parameters[{index}].path",
        )
        canonical_values.append(
            (path, _canonical_scalar(item.value, path=path)),
        )
    paths = [path for path, _ in canonical_values]
    if len(paths) != len(set(paths)):
        _spec_invalid(
            "effective parameter paths must be unique",
            reason="duplicate_effective_parameter",
            path="effective_parameters",
        )
    payload = [
        {"path": path, "value": value}
        for path, value in sorted(canonical_values, key=lambda item: item[0])
    ]
    try:
        encoded = json.dumps(
            payload, ensure_ascii=False, separators=(",", ":"), sort_keys=True
        ).encode("utf-8")
    except (TypeError, ValueError, OverflowError) as exc:
        _spec_invalid(
            "effective parameters have no canonical JSON identity",
            reason="invalid_effective_parameters",
            path="effective_parameters",
            codec_error=type(exc).__name__,
        )
    return hashlib.sha256(encoded).hexdigest()
