"""Direct builtin DecisionStage assembly from StrategySpec."""

from __future__ import annotations

from dataclasses import replace

from ditto_strategy.alpha.builtins.filtering import (
    RiskLockFilter,
    TrendFilterStage,
)
from ditto_strategy.alpha.builtins.scoring import (
    FactorScoreColumnBinding,
    ScoringMethod,
    ScoringStage,
)
from ditto_strategy.alpha.builtins.selection import SelectionStage
from ditto_strategy.alpha.builtins.signal import SignalStage
from ditto_strategy.alpha.protocols import DecisionStage
from ditto_strategy.alpha.selection_evidence import SelectionEvidenceSink
from ditto_strategy.alpha.specs import StrategySpec

from ditto_application.builders._portfolio_stage_builder import build_portfolio_stages
from ditto_application.builders._spec_deserializer import (
    read_bool,
    read_float,
    read_int,
    read_optional_str,
    read_str_value,
)
from ditto_application.builders.deserialization import _DEFAULT_TOP_K
from ditto_application.exceptions import AppBuilderError
from ditto_application.strategy_spec_deserialization import resolve_rebalance_frequency

__all__ = [
    "build_alpha_stages",
    "build_portfolio_stages",
    "resolve_rebalance_frequency",
    "resolve_scoring_method",
    "resolve_top_k",
]

_LEGACY_RANK_THEN_COMBINE = "rank_then_combine"


def resolve_top_k(spec: StrategySpec, *, default: int) -> int:
    """Prefer ``params.top_k``, falling back to ``selector.params.k``."""
    params = spec.params
    if "top_k" in params:
        return read_int(params["top_k"], field_name="params.top_k")
    selector_k = spec.selector.params.get("k")
    if selector_k is None:
        return default
    return read_int(selector_k, field_name="selector.params.k")


def resolve_scoring_method(
    spec: StrategySpec,
    *,
    default: str,
) -> ScoringMethod:
    """Resolve and validate the scoring method for one StrategySpec."""
    raw_method = spec.params.get("scoring_method")
    field_name = "params.scoring_method"
    if raw_method is None:
        raw_method = (
            default
            if spec.scorer.method in {"", "equal_weight"}
            else spec.scorer.method
        )
        field_name = "scorer.method"
    method = read_str_value(raw_method, field_name=field_name)
    if method == _LEGACY_RANK_THEN_COMBINE:
        return ScoringMethod.RAW
    try:
        return ScoringMethod(method)
    except ValueError as exc:
        msg = f"不支持的 scoring_method: {method}"
        raise AppBuilderError(
            msg,
            details={
                "reason": "invalid_scoring_method",
                "field_name": field_name,
                "actual_value": method,
            },
        ) from exc


def _normalize_runtime_spec(spec: StrategySpec) -> StrategySpec:
    """Map legacy ``rank_then_combine`` scorer hints onto ``raw``."""
    scorer = spec.scorer
    params = spec.params
    changed = False
    if scorer.method == _LEGACY_RANK_THEN_COMBINE:
        scorer = replace(scorer, method=ScoringMethod.RAW.value)
        changed = True
    if params.get("scoring_method") == _LEGACY_RANK_THEN_COMBINE:
        params = {**params, "scoring_method": ScoringMethod.RAW.value}
        changed = True
    if not changed:
        return spec
    return replace(spec, scorer=scorer, params=params)


def _assemble_alpha_stages(
    *,
    signal_column: str,
    scoring_method: ScoringMethod,
    scoring_ascending: bool,
    top_k: int,
    factor_bindings: tuple[FactorScoreColumnBinding, ...],
    evidence_sink: SelectionEvidenceSink | None,
    trend_threshold: float | None = None,
) -> list[DecisionStage]:
    stages: list[DecisionStage] = [SignalStage(source_column=signal_column)]
    if trend_threshold is not None:
        stages.append(
            TrendFilterStage(
                threshold=trend_threshold,
                direction="long",
                signal_column=signal_column,
                evidence_sink=evidence_sink,
            )
        )
    stages.extend(
        (
            ScoringStage(
                method=scoring_method,
                ascending=scoring_ascending,
                factor_bindings=factor_bindings,
                evidence_sink=evidence_sink,
            ),
            RiskLockFilter(evidence_sink=evidence_sink),
            SelectionStage(top_k=top_k, evidence_sink=evidence_sink),
        )
    )
    return stages


def build_alpha_stages(
    spec: StrategySpec,
    *,
    factor_bindings: tuple[FactorScoreColumnBinding, ...] = (),
    evidence_sink: SelectionEvidenceSink | None = None,
) -> list[DecisionStage]:
    """Assemble builtin alpha stages directly from ``StrategySpec``."""
    runtime_spec = _normalize_runtime_spec(spec)
    params = runtime_spec.params
    signal_column = read_optional_str(params.get("signal_column")) or "signal_value"

    if runtime_spec.template == "etf_rotation":
        return _assemble_alpha_stages(
            signal_column=signal_column,
            scoring_method=resolve_scoring_method(runtime_spec, default="rank"),
            scoring_ascending=read_bool(
                params.get("scoring_ascending", True),
                field_name="params.scoring_ascending",
            ),
            top_k=resolve_top_k(runtime_spec, default=_DEFAULT_TOP_K),
            factor_bindings=factor_bindings,
            evidence_sink=evidence_sink,
        )

    if runtime_spec.template == "etf_trend_swing":
        return _assemble_alpha_stages(
            signal_column=signal_column,
            scoring_method=resolve_scoring_method(runtime_spec, default="rank"),
            scoring_ascending=read_bool(
                params.get("scoring_ascending", True),
                field_name="params.scoring_ascending",
            ),
            top_k=read_int(
                params.get(
                    "max_positions",
                    resolve_top_k(runtime_spec, default=_DEFAULT_TOP_K),
                ),
                field_name="params.max_positions",
            ),
            factor_bindings=factor_bindings,
            evidence_sink=evidence_sink,
            trend_threshold=read_float(
                params.get("trend_threshold", 0.0),
                field_name="params.trend_threshold",
            ),
        )

    if runtime_spec.template == "stock_selection":
        return _assemble_alpha_stages(
            signal_column="signal_value",
            scoring_method=resolve_scoring_method(runtime_spec, default="rank"),
            scoring_ascending=False,
            top_k=resolve_top_k(runtime_spec, default=_DEFAULT_TOP_K),
            factor_bindings=factor_bindings,
            evidence_sink=evidence_sink,
            trend_threshold=read_float(
                params.get("trend_threshold", 0.0),
                field_name="params.trend_threshold",
            ),
        )

    if runtime_spec.template == "stock_sector_rotation":
        return _assemble_alpha_stages(
            signal_column=signal_column,
            scoring_method=resolve_scoring_method(runtime_spec, default="rank"),
            scoring_ascending=False,
            top_k=resolve_top_k(runtime_spec, default=_DEFAULT_TOP_K),
            factor_bindings=factor_bindings,
            evidence_sink=evidence_sink,
        )

    msg = f"不支持的策略模板: {runtime_spec.template}"
    raise AppBuilderError(msg)
