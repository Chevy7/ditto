"""Canonical JSON codec and content hash for StrategySpec."""

from __future__ import annotations

import hashlib

import orjson

from ditto_strategy.alpha._canonical_values import canonical_json_value
from ditto_strategy.alpha._parameter_paths import legacy_parameter_path
from ditto_strategy.alpha.specs import (
    ParamConstraint,
    StrategyKind,
    StrategySpec,
)
from ditto_strategy.errors import StrategySpecError

__all__ = [
    "canonical_spec_bytes",
    "canonical_spec_hash",
    "canonical_spec_payload",
]


def _codec_error(message: str, *, field_name: str, value: object) -> StrategySpecError:
    return StrategySpecError(
        message,
        details={
            "field_name": field_name,
            "reason": "non_canonical_value",
            "actual_type": type(value).__name__,
        },
    )


def _require_spec(value: object) -> StrategySpec:
    if not isinstance(value, StrategySpec):
        raise StrategySpecError(
            "canonical spec codec requires StrategySpec",
            details={
                "field_name": "spec",
                "reason": "invalid_spec",
                "actual_type": type(value).__name__,
            },
        )
    return value


def _parameter_payload(
    parameter: ParamConstraint,
    numeric_identity: tuple[float | None, float | None, float | None],
) -> dict[str, object]:
    min_value, max_value, step = numeric_identity
    canonical_name = (
        parameter.name
        if parameter.name.startswith("/")
        else legacy_parameter_path(parameter.name)
    )
    return {
        "allowed_values": list(parameter.allowed_values),
        "dtype": parameter.dtype,
        "max_value": canonical_json_value(
            max_value,
            field_name=f"parameter_schema.{canonical_name}.max_value",
        ),
        "min_value": canonical_json_value(
            min_value,
            field_name=f"parameter_schema.{canonical_name}.min_value",
        ),
        "name": canonical_name,
        "step": canonical_json_value(
            step,
            field_name=f"parameter_schema.{canonical_name}.step",
        ),
    }


def canonical_spec_payload(spec: StrategySpec) -> dict[str, object]:
    """Generate a deterministic execution-identity payload for a StrategySpec."""
    spec = _require_spec(spec)
    effective_signal_weights = spec.signal_weights or (1.0,) * len(
        spec.signal_expressions
    )
    strategy_kind = (
        StrategyKind.STOCK_SELECTION
        if spec.template in {"stock_selection", "stock_sector_rotation"}
        else StrategyKind.ETF_ROTATION
    )
    validated_parameters = [
        (parameter, parameter.validate_canonical_identity())
        for parameter in spec.param_constraints
    ]
    parameter_payloads = sorted(
        (
            _parameter_payload(parameter, numeric_identity)
            for parameter, numeric_identity in validated_parameters
        ),
        key=lambda item: str(item["name"]),
    )
    constraints_payload = [
        {
            "params": canonical_json_value(
                constraint.params,
                field_name=f"constraints[{index}].params",
            ),
            "priority": constraint.priority,
            "type": constraint.type,
        }
        for index, constraint in enumerate(spec.constraints)
    ]
    return {
        "asset_class": spec.asset_class,
        "benchmark": spec.benchmark,
        "constraints": constraints_payload,
        "execution": {
            "cost_model": {
                "commission_rate": canonical_json_value(
                    spec.execution.cost_model.commission_rate,
                    field_name="execution.cost_model.commission_rate",
                ),
                "impact_model": canonical_json_value(
                    spec.execution.cost_model.impact_model,
                    field_name="execution.cost_model.impact_model",
                ),
                "slippage_bps": canonical_json_value(
                    spec.execution.cost_model.slippage_bps,
                    field_name="execution.cost_model.slippage_bps",
                ),
            },
            "default_order_type": canonical_json_value(
                spec.execution.default_order_type,
                field_name="execution.default_order_type",
            ),
            "frequency": spec.execution.frequency,
            "method": spec.execution.method,
        },
        "parameter_schema": parameter_payloads,
        "params": canonical_json_value(spec.params, field_name="params"),
        "required_datasets": list(spec.required_datasets),
        "scorer": {
            "method": spec.scorer.method,
            "params": canonical_json_value(
                spec.scorer.params,
                field_name="scorer.params",
            ),
        },
        "selector": {
            "method": spec.selector.method,
            "params": canonical_json_value(
                spec.selector.params,
                field_name="selector.params",
            ),
        },
        "signal_expressions": list(spec.signal_expressions),
        "signal_weights": canonical_json_value(
            effective_signal_weights,
            field_name="signal_weights",
        ),
        "strategy_id": spec.strategy_id,
        "strategy_kind": strategy_kind.value,
        "template": spec.template,
        "universe": spec.universe,
    }


def canonical_spec_bytes(spec: StrategySpec) -> bytes:
    """Return recursive key-sorted canonical JSON bytes."""
    try:
        return orjson.dumps(
            canonical_spec_payload(spec),
            option=orjson.OPT_SORT_KEYS,
        )
    except (TypeError, ValueError, OverflowError) as exc:
        raise _codec_error(
            "spec has no canonical JSON identity",
            field_name="spec",
            value=spec,
        ) from exc


def canonical_spec_hash(spec: StrategySpec) -> str:
    """Return the full 64-char SHA-256 hash of a StrategySpec."""
    return hashlib.sha256(canonical_spec_bytes(spec)).hexdigest()
