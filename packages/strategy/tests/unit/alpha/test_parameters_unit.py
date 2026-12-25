"""Typed candidate/effective parameter identity and hash tests."""

from __future__ import annotations

import math

import pytest
from ditto_strategy.alpha.parameters import (
    CandidateParameter,
    EffectiveParameter,
    ParameterValue,
    canonical_parameter_hash,
    legacy_parameter_path,
)
from ditto_strategy.errors import StrategySpecError


def _sign_bit(value: ParameterValue) -> float:
    assert not isinstance(value, str)
    return math.copysign(1.0, value)


def _assert_spec_invalid(
    exc_info: pytest.ExceptionInfo[StrategySpecError],
    *,
    reason: str,
) -> None:
    assert exc_info.value.details["code"] == "SPEC_INVALID"
    assert exc_info.value.details["reason"] == reason


def test_candidate_parameter_canonicalizes_negative_zero_float() -> None:
    param = CandidateParameter(path=legacy_parameter_path("threshold"), value=-0.0)
    assert isinstance(param.value, float)
    assert _sign_bit(param.value) == 1.0


def test_candidate_parameter_rejects_non_finite_and_invalid_paths() -> None:
    with pytest.raises(StrategySpecError) as exc:
        CandidateParameter(path="", value=1)
    _assert_spec_invalid(exc, reason="invalid_parameter_path")

    with pytest.raises(StrategySpecError) as exc:
        CandidateParameter(path=legacy_parameter_path("threshold"), value=float("nan"))
    _assert_spec_invalid(exc, reason="invalid_parameter_value")


def test_canonical_parameter_hash_is_order_independent_and_rejects_duplicates() -> None:
    a = EffectiveParameter(path=legacy_parameter_path("a"), value=1)
    b = EffectiveParameter(path=legacy_parameter_path("b"), value="x")
    assert canonical_parameter_hash((a, b)) == canonical_parameter_hash((b, a))

    with pytest.raises(StrategySpecError) as exc:
        canonical_parameter_hash((a, EffectiveParameter(path=a.path, value=2)))
    _assert_spec_invalid(exc, reason="duplicate_effective_parameter")
