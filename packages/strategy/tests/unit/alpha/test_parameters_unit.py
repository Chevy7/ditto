"""Typed StrategySpec candidate parameter schema and binding tests."""

from __future__ import annotations

import math
from dataclasses import replace

import pytest
from ditto_strategy.alpha.parameters import (
    CandidateParameter,
    EffectiveParameter,
    ParameterBinder,
    ParameterSchema,
    ParameterValue,
    canonical_parameter_hash,
    legacy_parameter_path,
)
from ditto_strategy.alpha.specs import ParamConstraint, StrategySpec
from ditto_strategy.errors import StrategySpecError


def _sign_bit(value: ParameterValue) -> float:
    assert not isinstance(value, str)
    return math.copysign(1.0, value)


def _spec() -> StrategySpec:
    return StrategySpec(
        strategy_id="typed-parameter-spec",
        name="Typed parameter spec",
        template="etf_rotation",
        universe="csi_etf_broad",
        asset_class="etf",
        params={
            "allocation_method": "equal_weight",
            "enabled": True,
            "label": "baseline",
            "lookback": 20,
            "threshold": 0.10,
            "top_k": 5,
        },
        param_constraints=(
            ParamConstraint(
                name="allocation_method",
                dtype="str",
                allowed_values=("equal_weight", "score_weight"),
            ),
            ParamConstraint(name="enabled", dtype="bool"),
            ParamConstraint(name="label", dtype="str"),
            ParamConstraint(
                name="lookback",
                dtype="int",
                min_value=5,
                max_value=120,
                step=5,
            ),
            ParamConstraint(
                name="threshold",
                dtype="float",
                min_value=0.0,
                max_value=0.5,
                step=0.05,
            ),
            ParamConstraint(
                name="top_k",
                dtype="int",
                min_value=1,
                max_value=10,
                step=1,
            ),
        ),
    )


def _assert_spec_invalid(
    exc_info: pytest.ExceptionInfo[StrategySpecError],
    *,
    reason: str,
) -> None:
    assert exc_info.value.details["code"] == "SPEC_INVALID"
    assert exc_info.value.details["reason"] == reason


def test_bind_applies_valid_overrides_without_mutating_base_spec() -> None:
    base = _spec()
    binder = ParameterBinder()
    result = binder.bind(
        base,
        candidate_parameters=(
            CandidateParameter(path=legacy_parameter_path("top_k"), value=8),
            CandidateParameter(path=legacy_parameter_path("threshold"), value=0.25),
            CandidateParameter(
                path=legacy_parameter_path("allocation_method"), value="score_weight"
            ),
        ),
    )

    assert base.params["top_k"] == 5
    assert result.resolved_spec.params["top_k"] == 8
    assert result.resolved_spec.params["threshold"] == 0.25
    assert result.resolved_spec.params["allocation_method"] == "score_weight"
    assert result.base_spec_hash != result.resolved_spec_hash
    assert len(result.parameter_hash) == 64
    effective_by_path = {item.path: item.value for item in result.effective_parameters}
    assert effective_by_path[legacy_parameter_path("top_k")] == 8
    assert effective_by_path[legacy_parameter_path("lookback")] == 20


def test_bind_canonicalizes_negative_zero_float() -> None:
    base = _spec()
    result = ParameterBinder().bind(
        base,
        candidate_parameters=(
            CandidateParameter(path=legacy_parameter_path("threshold"), value=-0.0),
        ),
    )
    value = result.resolved_spec.params["threshold"]
    assert isinstance(value, float)
    assert _sign_bit(value) == 1.0


def test_bind_rejects_type_range_step_enum_unknown_and_duplicate_errors() -> None:
    base = _spec()
    binder = ParameterBinder()

    with pytest.raises(StrategySpecError) as exc:
        binder.bind(
            base,
            candidate_parameters=(
                CandidateParameter(path=legacy_parameter_path("top_k"), value=True),
            ),
        )
    _assert_spec_invalid(exc, reason="parameter_type_mismatch")

    with pytest.raises(StrategySpecError) as exc:
        binder.bind(
            base,
            candidate_parameters=(
                CandidateParameter(path=legacy_parameter_path("top_k"), value=0),
            ),
        )
    _assert_spec_invalid(exc, reason="parameter_below_min")

    with pytest.raises(StrategySpecError) as exc:
        binder.bind(
            base,
            candidate_parameters=(
                CandidateParameter(path=legacy_parameter_path("top_k"), value=99),
            ),
        )
    _assert_spec_invalid(exc, reason="parameter_above_max")

    with pytest.raises(StrategySpecError) as exc:
        binder.bind(
            base,
            candidate_parameters=(
                CandidateParameter(path=legacy_parameter_path("lookback"), value=7),
            ),
        )
    _assert_spec_invalid(exc, reason="parameter_step_mismatch")

    with pytest.raises(StrategySpecError) as exc:
        binder.bind(
            base,
            candidate_parameters=(
                CandidateParameter(path=legacy_parameter_path("threshold"), value=0.07),
            ),
        )
    _assert_spec_invalid(exc, reason="parameter_step_mismatch")

    with pytest.raises(StrategySpecError) as exc:
        binder.bind(
            base,
            candidate_parameters=(
                CandidateParameter(
                    path=legacy_parameter_path("allocation_method"), value="unknown"
                ),
            ),
        )
    _assert_spec_invalid(exc, reason="parameter_enum_mismatch")

    with pytest.raises(StrategySpecError) as exc:
        binder.bind(
            base,
            candidate_parameters=(
                CandidateParameter(path=legacy_parameter_path("missing"), value=1),
            ),
        )
    _assert_spec_invalid(exc, reason="unknown_parameter_path")

    with pytest.raises(StrategySpecError) as exc:
        binder.bind(
            base,
            candidate_parameters=(
                CandidateParameter(path=legacy_parameter_path("top_k"), value=3),
                CandidateParameter(path=legacy_parameter_path("top_k"), value=4),
            ),
        )
    _assert_spec_invalid(exc, reason="duplicate_parameter_binding")


def test_candidate_parameter_rejects_non_finite_and_invalid_paths() -> None:
    with pytest.raises(StrategySpecError) as exc:
        CandidateParameter(path="", value=1)
    _assert_spec_invalid(exc, reason="invalid_parameter_path")

    with pytest.raises(StrategySpecError) as exc:
        CandidateParameter(path=legacy_parameter_path("threshold"), value=float("nan"))
    _assert_spec_invalid(exc, reason="invalid_parameter_value")


def test_schema_rejects_missing_target_and_duplicate_paths() -> None:
    missing_target = replace(_spec(), params={"top_k": 5})
    with pytest.raises(StrategySpecError) as exc:
        ParameterSchema.from_spec(missing_target)
    _assert_spec_invalid(exc, reason="parameter_target_missing")

    duplicate_constraints = replace(
        _spec(),
        params={"top_k": 5},
        param_constraints=(
            ParamConstraint(name="top_k", dtype="int", min_value=1, max_value=10),
            ParamConstraint(
                name=legacy_parameter_path("top_k"),
                dtype="int",
                min_value=1,
                max_value=10,
            ),
        ),
    )
    with pytest.raises(StrategySpecError) as exc:
        ParameterSchema.from_spec(duplicate_constraints)
    _assert_spec_invalid(exc, reason="duplicate_parameter_path")


def test_canonical_parameter_hash_is_order_independent_and_rejects_duplicates() -> None:
    a = EffectiveParameter(path=legacy_parameter_path("a"), value=1)
    b = EffectiveParameter(path=legacy_parameter_path("b"), value="x")
    assert canonical_parameter_hash((a, b)) == canonical_parameter_hash((b, a))

    with pytest.raises(StrategySpecError) as exc:
        canonical_parameter_hash((a, EffectiveParameter(path=a.path, value=2)))
    _assert_spec_invalid(exc, reason="duplicate_effective_parameter")
