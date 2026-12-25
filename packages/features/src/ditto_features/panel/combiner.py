"""Lightweight multi-factor combiner with Drop-One attribution and Block 2 handoff."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import date

import polars as pl
from ditto_kernel.query_clock import QueryClock

from ditto_features.derived_types import (
    DerivedRole,
    DerivedSpec,
    MaterializationProfile,
)
from ditto_features.evaluation.practical_diagnostics import (
    CombineMethod,
    DropOneContribution,
    RollingRidgeConfig,
    RollingRidgeFold,
    combine_factors_with_drop_one,
    combine_factors_with_rolling_ridge,
)
from ditto_features.expression.ast import LetBlockNode
from ditto_features.expression.compiler import ExpressionCompiler
from ditto_features.expression.diagnostics import ExpressionCompileError
from ditto_features.expression.lexer import tokenize
from ditto_features.expression.parser import ExpressionParser
from ditto_features.panel.panel_builder import (
    AssetClass,
    FactorPanelBuilder,
    PanelBuildRequest,
)
from ditto_features.panel.pipeline import (
    PreprocessConfig,
    apply_factor_preprocessing,
    validate_factor_names,
    wrap_compile_error,
)
from ditto_features.panel.tradable_mask import (
    TRADABLE_MASK_COL,
    TradableMaskConfig,
    apply_tradable_mask,
)

__all__ = [
    "FactorCombineItem",
    "FactorCombineOutput",
    "FactorCombineRequest",
    "FactorCombinerService",
    "StrategyBlock2Draft",
]


@dataclass(frozen=True, slots=True)
class FactorCombineItem:
    """One named factor expression entering the combiner."""

    name: str
    expression: str


@dataclass(frozen=True, slots=True)
class FactorCombineRequest:
    """Request to combine 2–6 factors with Drop-One marginal attribution."""

    factors: tuple[FactorCombineItem, ...]
    clock: QueryClock
    start_date: date
    end_date: date
    method: CombineMethod = "equal_weight"
    asset_class: AssetClass = "stock"
    instrument_ids: tuple[int, ...] | None = None
    mask: TradableMaskConfig = field(default_factory=TradableMaskConfig)
    preprocess: PreprocessConfig = field(default_factory=PreprocessConfig)
    holding_period: int = 5
    n_quantiles: int = 5
    ridge_train_window: int = 60
    ridge_rebalance_step: int = 20
    ridge_alphas: tuple[float, ...] = (0.1, 1.0, 10.0, 100.0)


@dataclass(frozen=True, slots=True)
class StrategyBlock2Draft:
    """Forward-compatible handoff draft for Phase 3 Strategy Studio Block 2."""

    combine_method: CombineMethod
    asset_class: AssetClass
    factors: tuple[dict[str, object], ...]
    holding_period: int
    composite_expression: str


@dataclass(frozen=True, slots=True)
class FactorCombineOutput:
    """Complete multi-factor combination & Drop-One result."""

    method: CombineMethod
    weights: dict[str, float]
    composite_ic: float
    composite_ir: float
    composite_long_only_excess: float
    n_dates: int
    drop_one: tuple[DropOneContribution, ...]
    block2_draft: StrategyBlock2Draft
    rolling_weights: tuple[RollingRidgeFold, ...] = ()


class FactorCombinerService:
    """Evaluate and combine 2–6 factors on a single PIT-safe in-memory panel."""

    def __init__(
        self,
        *,
        panel_builder: FactorPanelBuilder,
        compiler: ExpressionCompiler | None = None,
    ) -> None:
        self._panel_builder = panel_builder
        self._compiler = compiler if compiler is not None else ExpressionCompiler()

    def combine(self, request: FactorCombineRequest) -> FactorCombineOutput:
        """Combine factors, compute Drop-One contributions, and emit Block 2 draft."""
        validate_factor_names([item.name for item in request.factors])
        try:
            compiled = [
                (
                    item,
                    self._compiler.get_or_compile(
                        DerivedSpec(
                            id=f"factor.combine.{idx}",
                            version=1,
                            role=DerivedRole.FACTOR,
                            materialization_profile=MaterializationProfile.SERIES,
                            expression=item.expression,
                        ),
                        membership_column=TRADABLE_MASK_COL,
                    ),
                )
                for idx, item in enumerate(request.factors)
            ]
        except ExpressionCompileError as exc:
            raise wrap_compile_error(exc) from exc
        all_deps = tuple(
            dict.fromkeys(
                dep for _, comp in compiled for dep in comp.analysis.dependencies
            )
        )
        needs_cne6 = request.preprocess.resolved_neutralization_mode == "cne6_lite"
        max_lb = max((comp.analysis.lookback for _, comp in compiled), default=0)
        if needs_cne6:
            max_lb = max(max_lb, 260)
        panel = self._panel_builder.build_panel(
            PanelBuildRequest(
                clock=request.clock,
                start_date=request.start_date,
                end_date=request.end_date,
                asset_class=request.asset_class,
                dependencies=all_deps,
                lookback_days=max_lb,
                instrument_ids=request.instrument_ids,
                mask_config=request.mask,
            )
        )
        if panel.is_empty():
            empty_weights = {item.name: 0.0 for item in request.factors}
            return FactorCombineOutput(
                method=request.method,
                weights=empty_weights,
                composite_ic=0.0,
                composite_ir=0.0,
                composite_long_only_excess=0.0,
                n_dates=0,
                drop_one=(),
                block2_draft=self._build_draft(request, empty_weights),
            )

        market_daily_returns = (
            self._panel_builder.load_market_daily_returns(
                clock=request.clock,
                benchmark_code="000300.SH",
                start_date=date.fromordinal(
                    max(1, request.start_date.toordinal() - 400)
                ),
                end_date=request.end_date,
            )
            if needs_cne6
            else None
        )
        working, _ = apply_tradable_mask(panel, request.mask)
        col_map: list[tuple[str, str]] = []
        for idx, (item, comp) in enumerate(compiled):
            col_name = f"__comb_{idx}"
            working = comp.evaluate(working, output=col_name)
            working = apply_factor_preprocessing(
                working,
                factor_col=col_name,
                config=request.preprocess,
                benchmark_returns=market_daily_returns,
            )
            col_map.append((item.name, col_name))

        working = working.sort(["instrument_id", "trade_date"]).with_columns(
            (
                pl.col("adj_close").shift(-request.holding_period).over("instrument_id")
                / pl.col("adj_close")
                - 1.0
            ).alias("forward_return")
        )
        in_window = working.filter(
            (pl.col("trade_date") >= request.start_date)
            & (pl.col("trade_date") <= min(request.end_date, request.clock.as_of_date))
        )
        wide = in_window.select(
            "trade_date",
            "instrument_id",
            *(pl.col(col).alias(name) for name, col in col_map),
        )
        fwd = in_window.select("trade_date", "instrument_id", "forward_return")
        names = tuple(item.name for item in request.factors)
        if request.method == "rolling_ridge":
            result = combine_factors_with_rolling_ridge(
                wide,
                fwd,
                factor_names=names,
                holding_period=request.holding_period,
                n_quantiles=request.n_quantiles,
                ridge_config=RollingRidgeConfig(
                    train_window=request.ridge_train_window,
                    rebalance_step=request.ridge_rebalance_step,
                    alphas=request.ridge_alphas,
                ),
            )
        else:
            result = combine_factors_with_drop_one(
                wide,
                fwd,
                factor_names=names,
                method=request.method,
                holding_period=request.holding_period,
                n_quantiles=request.n_quantiles,
            )
        return FactorCombineOutput(
            method=result.method,
            weights=result.weights,
            composite_ic=result.composite_ic,
            composite_ir=result.composite_ir,
            composite_long_only_excess=result.composite_long_only_excess,
            n_dates=result.n_dates,
            drop_one=result.drop_one,
            block2_draft=self._build_draft(request, result.weights),
            rolling_weights=result.rolling_weights,
        )

    def _build_draft(
        self,
        request: FactorCombineRequest,
        weights: dict[str, float],
    ) -> StrategyBlock2Draft:
        lifted_bindings: list[str] = []
        terms: list[str] = []
        for idx, item in enumerate(request.factors):
            bindings, body_expr = _lift_factor_expression(idx, item.expression)
            lifted_bindings.extend(bindings)
            terms.append(
                f"({weights.get(item.name, 0.0):.4f}) * cs_zscore(({body_expr}))"
            )
        sum_expr = " + ".join(terms) if terms else "0"
        composite_expr = (
            f"{' '.join(lifted_bindings)} {sum_expr}" if lifted_bindings else sum_expr
        )
        return StrategyBlock2Draft(
            combine_method=request.method,
            asset_class=request.asset_class,
            factors=tuple(
                {
                    "name": item.name,
                    "expression": item.expression,
                    "weight": round(weights.get(item.name, 0.0), 6),
                }
                for item in request.factors
            ),
            holding_period=request.holding_period,
            composite_expression=composite_expr,
        )


def _rewrite_span(
    source: str,
    tokens: Sequence[object],
    start_offset: int,
    end_offset: int,
    rename_map: dict[str, str],
) -> str:
    """Substitute local-binding names strictly within ``[start_offset, end_offset)``."""
    out: list[str] = []
    cursor = start_offset
    for i, tok in enumerate(tokens):
        kind = getattr(tok, "kind", "")
        if kind != "IDENT":
            continue
        span = getattr(tok, "span", None)
        if span is None:
            continue
        t_start = int(span.start.offset)
        t_end = int(span.end.offset)
        if t_start < start_offset or t_end > end_offset:
            continue
        val = str(getattr(tok, "value", ""))
        if val not in rename_map:
            continue
        prev_tok = tokens[i - 1] if i > 0 else None
        next_tok = tokens[i + 1] if i + 1 < len(tokens) else None
        if prev_tok is not None and getattr(prev_tok, "value", "") == ".":
            continue
        if (
            next_tok is not None
            and getattr(next_tok, "kind", "") == "LPAREN"
            and getattr(next_tok, "value", "") == "("
        ):
            continue
        out.append(source[cursor:t_start])
        out.append(rename_map[val])
        cursor = t_end
    out.append(source[cursor:end_offset])
    return "".join(out).strip()


def _lift_factor_expression(idx: int, expression: str) -> tuple[list[str], str]:
    """Lift top-level ``LetBlockNode`` local bindings with unique prefixes."""
    tokens = tokenize(expression)
    ast = ExpressionParser(tokens, expression).parse()
    if not isinstance(ast, LetBlockNode):
        return [], expression.strip()

    rename_map = {binding.name: f"f{idx}_{binding.name}" for binding in ast.bindings}
    bindings_out: list[str] = []
    for binding in ast.bindings:
        rhs = _rewrite_span(
            expression,
            tokens,
            binding.value.span.start.offset,
            binding.value.span.end.offset,
            rename_map,
        )
        bindings_out.append(f"{rename_map[binding.name]} = {rhs};")

    body = _rewrite_span(
        expression,
        tokens,
        ast.body.span.start.offset,
        ast.body.span.end.offset,
        rename_map,
    )
    return bindings_out, body
