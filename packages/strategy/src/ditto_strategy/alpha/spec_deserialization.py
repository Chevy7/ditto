"""Stable public facade for catalog StrategySpec deserialization."""

from __future__ import annotations

import warnings
from dataclasses import replace

from ditto_strategy.alpha.parameters import EffectiveParameter, legacy_parameter_path
from ditto_strategy.alpha.spec_canonical_diff import diff_canonical_payloads
from ditto_strategy.alpha.spec_codec import (
    canonical_spec_hash,
    canonical_spec_payload,
    matches_canonical_spec_hash,
)
from ditto_strategy.alpha.spec_deserialization_components import (
    DEFAULT_MAX_WEIGHT,
    DEFAULT_TOP_K,
    DEFAULT_TRAILING_STOP_RATE,
    deserialize_constraint,
    deserialize_constraints,
    deserialize_cost_model,
    deserialize_execution,
    deserialize_param_constraint,
    deserialize_param_constraints,
    deserialize_scorer,
    deserialize_selector,
    normalize_impact_model,
)
from ditto_strategy.alpha.spec_fields import (
    as_float_tuple,
    as_object_dict,
    as_str_tuple,
    read_float,
    read_optional_str,
    read_required_str,
)
from ditto_strategy.alpha.specs import ParamConstraint, StrategySpec
from ditto_strategy.errors import StrategySpecError
from ditto_strategy.models import StrategySpecRecord

__all__ = [
    "DEFAULT_MAX_WEIGHT",
    "DEFAULT_TOP_K",
    "DEFAULT_TRAILING_STOP_RATE",
    "canonical_spec_hash_for_record",
    "canonical_spec_payload_for_record",
    "default_required_datasets_for_template",
    "deserialize_constraint",
    "deserialize_constraints",
    "deserialize_cost_model",
    "deserialize_execution",
    "deserialize_param_constraint",
    "deserialize_param_constraints",
    "deserialize_persisted_legacy_strategy_spec",
    "deserialize_scorer",
    "deserialize_selector",
    "deserialize_strategy_spec",
    "diff_canonical_payloads",
    "inject_template_constraints",
    "matches_spec_hash_for_record",
    "normalize_impact_model",
    "ordinary_rebalance_frequency",
    "resolve_rebalance_frequency",
]

_REBALANCE_FREQUENCIES = {"D": "daily", "W": "weekly", "M": "monthly"}

_ETF_ROTATION_PARAM_CONSTRAINTS: tuple[ParamConstraint, ...] = (
    ParamConstraint(name="top_k", dtype="int", min_value=1, max_value=100, step=1),
    ParamConstraint(
        name="cash_target", dtype="float", min_value=0.0, max_value=0.5, step=0.05
    ),
    ParamConstraint(
        name="allocation_method",
        dtype="str",
        allowed_values=("equal_weight", "score_weight", "mean_variance"),
    ),
)

_ETF_TREND_SWING_PARAM_CONSTRAINTS: tuple[ParamConstraint, ...] = (
    ParamConstraint(
        name="lookback_window", dtype="int", min_value=5, max_value=120, step=5
    ),
    ParamConstraint(
        name="trend_threshold",
        dtype="float",
        min_value=0.0,
        max_value=0.2,
        step=0.01,
    ),
    ParamConstraint(
        name="trailing_stop_rate",
        dtype="float",
        min_value=0.01,
        max_value=0.30,
        step=0.01,
    ),
    ParamConstraint(
        name="max_positions", dtype="int", min_value=1, max_value=50, step=1
    ),
    ParamConstraint(
        name="cash_target", dtype="float", min_value=0.0, max_value=0.5, step=0.05
    ),
    ParamConstraint(
        name="allocation_method",
        dtype="str",
        allowed_values=("equal_weight", "inverse_vol"),
    ),
)

_STOCK_SELECTION_PARAM_CONSTRAINTS: tuple[ParamConstraint, ...] = (
    ParamConstraint(name="top_k", dtype="int", min_value=1, max_value=100, step=1),
    ParamConstraint(
        name="max_weight", dtype="float", min_value=0.02, max_value=0.5, step=0.01
    ),
    ParamConstraint(
        name="cash_target", dtype="float", min_value=0.0, max_value=0.5, step=0.05
    ),
    ParamConstraint(
        name="trend_threshold",
        dtype="float",
        min_value=-0.5,
        max_value=0.5,
        step=0.01,
    ),
    ParamConstraint(
        name="allocation_method",
        dtype="str",
        allowed_values=("equal_weight", "score_weight", "inverse_vol"),
    ),
    ParamConstraint(
        name="rebalance_freq",
        dtype="str",
        allowed_values=("daily", "weekly", "monthly"),
    ),
)

_STOCK_SECTOR_ROTATION_PARAM_CONSTRAINTS: tuple[ParamConstraint, ...] = (
    ParamConstraint(name="top_sectors", dtype="int", min_value=1, max_value=20, step=1),
    ParamConstraint(
        name="stocks_per_sector", dtype="int", min_value=1, max_value=20, step=1
    ),
    ParamConstraint(
        name="max_weight", dtype="float", min_value=0.02, max_value=0.5, step=0.01
    ),
    ParamConstraint(
        name="cash_target", dtype="float", min_value=0.0, max_value=0.5, step=0.05
    ),
)


def resolve_rebalance_frequency(frequency: str) -> str:
    """Map persisted execution frequency to the effective rebalance cadence."""
    return _REBALANCE_FREQUENCIES.get(frequency, "daily")


def ordinary_rebalance_frequency(
    record: StrategySpecRecord,
    spec: StrategySpec,
    effective_parameters: tuple[EffectiveParameter, ...],
) -> str:
    """Resolve an ordinary run from the exact version and its bound overrides."""
    path = legacy_parameter_path("rebalance_freq")
    for parameter in effective_parameters:
        if parameter.path == path:
            value = parameter.value
            break
    else:
        value = spec.params.get("rebalance_freq")
    if value is None:
        value = _REBALANCE_FREQUENCIES.get(spec.execution.frequency)
    execution = as_object_dict(
        record.spec_json.get("execution"), field_name="execution"
    )
    params = as_object_dict(record.spec_json.get("params"), field_name="params")
    if (
        execution.get("frequency") not in tuple(_REBALANCE_FREQUENCIES)
        and params.get("rebalance_freq") not in _REBALANCE_FREQUENCIES.values()
    ):
        raise StrategySpecError(
            "ordinary backtest requires a supported declared rebalance frequency"
        )
    if value not in _REBALANCE_FREQUENCIES.values():
        raise StrategySpecError(f"unsupported ordinary rebalance frequency: {value!r}")
    return str(value)


def _template_parameter_constraints(
    template: str,
    declared: tuple[ParamConstraint, ...],
) -> tuple[ParamConstraint, ...]:
    if declared:
        return declared
    if template == "etf_rotation":
        return _ETF_ROTATION_PARAM_CONSTRAINTS
    if template == "etf_trend_swing":
        return _ETF_TREND_SWING_PARAM_CONSTRAINTS
    if template == "stock_selection":
        return _STOCK_SELECTION_PARAM_CONSTRAINTS
    if template == "stock_sector_rotation":
        return _STOCK_SECTOR_ROTATION_PARAM_CONSTRAINTS
    return ()


def _normalize_parameter_numbers(
    params: dict[str, object],
    *,
    template: str,
    constraints: tuple[ParamConstraint, ...],
) -> dict[str, object]:
    """Restore declared float values after a JavaScript JSON round trip."""
    normalized = dict(params)
    for constraint in _template_parameter_constraints(template, constraints):
        value = normalized.get(constraint.name)
        if constraint.dtype == "float" and type(value) is int:
            normalized[constraint.name] = read_float(
                value,
                field_name=f"params.{constraint.name}",
            )
    return normalized


def _normalize_legacy_trailing_stop_param(
    params: dict[str, object],
    *,
    template: str,
) -> dict[str, object]:
    if template != "etf_trend_swing" or "trailing_stop_pct" not in params:
        return params
    normalized = dict(params)
    legacy_val = normalized.pop("trailing_stop_pct")
    if (
        "trailing_stop_rate" in normalized
        and normalized["trailing_stop_rate"] != legacy_val
    ):
        raise StrategySpecError(
            "conflicting params.trailing_stop_rate and legacy params.trailing_stop_pct"
        )
    normalized.setdefault("trailing_stop_rate", legacy_val)
    return normalized


def _normalize_legacy_param_constraints(
    constraints: tuple[ParamConstraint, ...],
    *,
    template: str,
) -> tuple[ParamConstraint, ...]:
    if template != "etf_trend_swing" or not constraints:
        return constraints
    legacy_path = legacy_parameter_path("trailing_stop_pct")
    rate_path = legacy_parameter_path("trailing_stop_rate")
    return tuple(
        replace(c, name="trailing_stop_rate")
        if c.name == "trailing_stop_pct"
        else (replace(c, name=rate_path) if c.name == legacy_path else c)
        for c in constraints
    )


def deserialize_persisted_legacy_strategy_spec(
    record: StrategySpecRecord,
) -> StrategySpec:
    """Decode a persisted StrategySpecRecord without injecting template defaults."""
    payload = as_object_dict(record.spec_json, field_name="spec_json")
    template = read_required_str(payload, "template")
    param_constraints = _normalize_legacy_param_constraints(
        deserialize_param_constraints(payload),
        template=template,
    )
    raw_params = _normalize_legacy_trailing_stop_param(
        as_object_dict(payload.get("params"), field_name="params"),
        template=template,
    )
    params = _normalize_parameter_numbers(
        raw_params,
        template=template,
        constraints=param_constraints,
    )
    required_datasets = as_str_tuple(
        payload.get("required_datasets"),
        field_name="required_datasets",
    )
    if not required_datasets:
        message = f"Strategy {record.strategy_id} missing required_datasets"
        message += "; using template migration default"
        warnings.warn(message, stacklevel=2)
        required_datasets = default_required_datasets_for_template(template)
    return StrategySpec(
        strategy_id=read_optional_str(payload.get("strategy_id")) or record.strategy_id,
        name=read_optional_str(payload.get("name")) or record.name,
        template=template,
        universe=read_required_str(payload, "universe"),
        asset_class=read_required_str(payload, "asset_class"),
        scorer=deserialize_scorer(payload.get("scorer")),
        selector=deserialize_selector(payload.get("selector")),
        execution=deserialize_execution(payload.get("execution")),
        constraints=deserialize_constraints(payload),
        benchmark=read_optional_str(payload.get("benchmark")),
        params=params,
        param_constraints=param_constraints,
        tags=as_str_tuple(payload.get("tags"), field_name="tags") or record.tags,
        signal_expressions=as_str_tuple(
            payload.get("signal_expressions"),
            field_name="signal_expressions",
        ),
        signal_weights=as_float_tuple(
            payload.get("signal_weights"),
            field_name="signal_weights",
        ),
        required_datasets=required_datasets,
    )


def deserialize_strategy_spec(record: StrategySpecRecord) -> StrategySpec:
    """Restore ``StrategySpec`` from a catalog ``StrategySpecRecord``."""
    return inject_template_constraints(
        deserialize_persisted_legacy_strategy_spec(record)
    )


def canonical_spec_payload_for_record(record: StrategySpecRecord) -> dict[str, object]:
    """Return the canonical execution payload for a persisted catalog record."""
    return canonical_spec_payload(deserialize_strategy_spec(record))


def canonical_spec_hash_for_record(record: StrategySpecRecord) -> str:
    """Return the canonical SHA-256 hash for a persisted catalog record."""
    return canonical_spec_hash(deserialize_strategy_spec(record))


def matches_spec_hash_for_record(
    record: StrategySpecRecord,
    stored_hash: str,
) -> bool:
    """Return True if ``stored_hash`` matches current or pre-3C canonical digest."""
    return matches_canonical_spec_hash(deserialize_strategy_spec(record), stored_hash)


def default_required_datasets_for_template(template: str) -> tuple[str, ...]:
    """Compatibility dataset defaults for records omitting required_datasets."""
    if template in {"etf_rotation", "etf_trend_swing"}:
        return ("etf_daily",)
    if template == "stock_selection":
        return (
            "stock_daily",
            "adj_factor",
            "balance_sheet",
            "income_statement",
        )
    if template == "stock_sector_rotation":
        return ("stock_daily", "adj_factor")
    return ()


def inject_template_constraints(spec: StrategySpec) -> StrategySpec:
    """Fill missing default parameter constraints and baseline params for templates."""
    if spec.param_constraints:
        return spec
    if spec.template == "etf_rotation":
        selector_k = spec.selector.params.get("k")
        return replace(
            spec,
            params={
                "allocation_method": "equal_weight",
                "cash_target": 0.0,
                "top_k": DEFAULT_TOP_K if selector_k is None else selector_k,
                **spec.params,
            },
            param_constraints=_ETF_ROTATION_PARAM_CONSTRAINTS,
        )
    if spec.template == "etf_trend_swing":
        selector_k = spec.selector.params.get("k")
        normalized_params = _normalize_legacy_trailing_stop_param(
            dict(spec.params),
            template="etf_trend_swing",
        )
        return replace(
            spec,
            params={
                "allocation_method": "equal_weight",
                "cash_target": 0.0,
                "lookback_window": 20,
                "max_positions": DEFAULT_TOP_K if selector_k is None else selector_k,
                "trailing_stop_rate": DEFAULT_TRAILING_STOP_RATE,
                "trend_threshold": 0.0,
                **normalized_params,
            },
            param_constraints=_ETF_TREND_SWING_PARAM_CONSTRAINTS,
        )
    if spec.template == "stock_selection":
        selector_k = spec.selector.params.get("k")
        return replace(
            spec,
            params={
                "allocation_method": "equal_weight",
                "cash_target": 0.0,
                "max_weight": DEFAULT_MAX_WEIGHT,
                "rebalance_freq": resolve_rebalance_frequency(
                    spec.execution.frequency,
                ),
                "top_k": DEFAULT_TOP_K if selector_k is None else selector_k,
                "trend_threshold": 0.0,
                **spec.params,
            },
            param_constraints=_STOCK_SELECTION_PARAM_CONSTRAINTS,
        )
    if spec.template == "stock_sector_rotation":
        return replace(
            spec,
            params={
                "top_sectors": 3,
                "stocks_per_sector": 3,
                "max_weight": DEFAULT_MAX_WEIGHT,
                "cash_target": 0.0,
                **spec.params,
            },
            param_constraints=_STOCK_SECTOR_ROTATION_PARAM_CONSTRAINTS,
        )
    return spec
