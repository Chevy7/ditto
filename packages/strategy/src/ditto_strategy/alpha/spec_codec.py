"""Canonical JSON codec and content hash for StrategySpec."""

from __future__ import annotations

import hashlib
import json
from dataclasses import replace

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
    "legacy_v2_spec_hash",
    "matches_canonical_spec_hash",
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
        return json.dumps(
            canonical_spec_payload(spec),
            ensure_ascii=False,
            separators=(",", ":"),
            sort_keys=True,
        ).encode("utf-8")
    except (TypeError, ValueError, OverflowError) as exc:
        raise _codec_error(
            "spec has no canonical JSON identity",
            field_name="spec",
            value=spec,
        ) from exc


def canonical_spec_hash(spec: StrategySpec) -> str:
    """Return the full 64-char SHA-256 hash of a StrategySpec."""
    return hashlib.sha256(canonical_spec_bytes(spec)).hexdigest()


def legacy_v2_spec_hash(spec: StrategySpec) -> str:
    """Compute the historical pre-3C V2-envelope SHA-256 digest for lineage reads."""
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
    raw_nodes = (
        (
            "legacy_universe",
            "legacy.universe",
            "universe",
            {
                "asset_class": spec.asset_class,
                "benchmark": spec.benchmark,
                "universe": spec.universe,
            },
        ),
        (
            "legacy_factor_set",
            "legacy.factor_set",
            "factor_set",
            {
                "params": spec.params,
                "required_datasets": spec.required_datasets,
                "signal_expressions": spec.signal_expressions,
                "signal_weights": effective_signal_weights,
                "template": spec.template,
            },
        ),
        (
            "legacy_scorer",
            "legacy.scorer",
            "scorer",
            {"method": spec.scorer.method, "params": spec.scorer.params},
        ),
        (
            "legacy_selector",
            "legacy.selector",
            "selector",
            {"method": spec.selector.method, "params": spec.selector.params},
        ),
        (
            "legacy_allocator",
            "legacy.allocator",
            "allocator",
            {
                "constraints": tuple(
                    {
                        "params": constraint.params,
                        "priority": constraint.priority,
                        "type": constraint.type,
                    }
                    for constraint in spec.constraints
                ),
            },
        ),
        (
            "legacy_execution",
            "legacy.execution_assumption",
            "execution_assumption",
            {
                "cost_model": {
                    "commission_rate": spec.execution.cost_model.commission_rate,
                    "impact_model": spec.execution.cost_model.impact_model,
                    "slippage_bps": spec.execution.cost_model.slippage_bps,
                },
                "default_order_type": spec.execution.default_order_type,
                "frequency": spec.execution.frequency,
                "method": spec.execution.method,
            },
        ),
        (
            "legacy_validation",
            "legacy.validation",
            "validation",
            {"legacy_contract": "strategy_spec_v1"},
        ),
    )
    node_payloads = [
        {
            "category": category,
            "config": canonical_json_value(
                config,
                field_name=f"pipeline.nodes.{node_id}.config",
            ),
            "enabled": True,
            "node_id": node_id,
            "node_type": node_type,
            "node_version": "1",
        }
        for node_id, node_type, category, config in raw_nodes
    ]
    payload: dict[str, object] = {
        "parameter_schema": parameter_payloads,
        "pipeline": {
            "nodes": node_payloads,
            "sequence": [node_id for node_id, _, _, _ in raw_nodes],
        },
        "schema_version": 2,
        "strategy_family_id": spec.strategy_id,
        "strategy_kind": strategy_kind.value,
    }
    encoded = json.dumps(
        payload, ensure_ascii=False, separators=(",", ":"), sort_keys=True
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _to_legacy_trailing_stop_pct_spec(spec: StrategySpec) -> StrategySpec | None:
    if spec.template != "etf_trend_swing":
        return None
    rate_path = legacy_parameter_path("trailing_stop_rate")
    pct_path = legacy_parameter_path("trailing_stop_pct")
    has_rate_param = "trailing_stop_rate" in spec.params
    has_rate_constraint = any(
        c.name in {"trailing_stop_rate", rate_path} for c in spec.param_constraints
    )
    if not has_rate_param and not has_rate_constraint:
        return None
    legacy_params = dict(spec.params)
    if has_rate_param and "trailing_stop_pct" not in legacy_params:
        legacy_params["trailing_stop_pct"] = legacy_params.pop("trailing_stop_rate")
    legacy_constraints = tuple(
        replace(c, name="trailing_stop_pct")
        if c.name == "trailing_stop_rate"
        else (replace(c, name=pct_path) if c.name == rate_path else c)
        for c in spec.param_constraints
    )
    return replace(
        spec,
        params=legacy_params,
        param_constraints=legacy_constraints,
    )


def matches_canonical_spec_hash(spec: StrategySpec, stored_hash: str) -> bool:
    """Return True if ``stored_hash`` matches current or pre-3C canonical digest."""
    if not stored_hash:
        return False
    if stored_hash in (canonical_spec_hash(spec), legacy_v2_spec_hash(spec)):
        return True
    legacy_pct_spec = _to_legacy_trailing_stop_pct_spec(spec)
    if legacy_pct_spec is None:
        return False
    return stored_hash in (
        canonical_spec_hash(legacy_pct_spec),
        legacy_v2_spec_hash(legacy_pct_spec),
    )
