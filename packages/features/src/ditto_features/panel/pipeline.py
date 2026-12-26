"""In-memory Factor Lab pipeline: compile -> mask -> preprocess -> diagnose."""

from __future__ import annotations

import time
from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from datetime import date
from pathlib import Path
from typing import Literal

import polars as pl
from ditto_kernel.query_clock import QueryClock

from ditto_features.custom_factors import (
    CustomFactorInput,
    CustomFactorRow,
    CustomFactorStorePort,
    ExternalAlphaSignalRow,
    ExternalAlphaSignalStorePort,
)
from ditto_features.derived_types import (
    DerivedRole,
    DerivedSpec,
    MaterializationProfile,
)
from ditto_features.errors import FactorValidationError
from ditto_features.evaluation.practical_diagnostics import (
    FactorCorrelationMatrix,
    PracticalDiagnosticsConfig,
    PracticalFactorDiagnostics,
    compute_factor_correlation_matrix,
    compute_practical_factor_diagnostics,
    effective_holding_horizons,
    uses_open_entry,
)
from ditto_features.expression.compiler import ExpressionCompiler
from ditto_features.expression.diagnostics import ExpressionCompileError
from ditto_features.panel.external_signals import (
    ExternalSignalRegistryService,
)
from ditto_features.panel.macro_regime import MacroRegimeDimension
from ditto_features.panel.panel_builder import (
    AssetClass,
    FactorPanelBuilder,
    PanelBuildRequest,
)
from ditto_features.panel.ports import FieldDimensionLookup
from ditto_features.panel.schema_dictionary import (
    FactorLabPreset,
    OperatorDoc,
    SchemaFieldDoc,
    build_factor_lab_presets,
    build_operator_dictionary,
    build_schema_dictionary,
)
from ditto_features.panel.tradable_mask import (
    TRADABLE_MASK_COL,
    TradableMaskConfig,
    TradableMaskSummary,
    apply_tradable_mask,
    summarize_tradable_mask,
)
from ditto_features.risk_estimation.cne6_lite import neutralize_factor_cne6_lite

__all__ = [
    "CustomFactorUpsertCommand",
    "FactorEvaluationOutput",
    "FactorEvaluationRequest",
    "FactorLabService",
    "NeutralizationMode",
    "PreprocessConfig",
    "apply_factor_preprocessing",
    "validate_factor_names",
    "wrap_compile_error",
]


@dataclass(frozen=True, slots=True)
class CustomFactorUpsertCommand:
    """Application command for creating or updating a persisted custom factor."""

    name: str
    expression: str
    asset_class: AssetClass = "stock"
    category: str = "custom"
    description: str = ""
    tags: tuple[str, ...] = ()
    last_ic: float | None = None
    last_icir: float | None = None
    factor_id: str | None = None


type NeutralizationMode = Literal["none", "industry_size", "cne6_lite"]
_CNE6_MIN_LOOKBACK_DAYS = 260
_CNE6_CALENDAR_PAD_DAYS = 400

_MAD_SCALE = 1.4826
_ZERO_TOL = 1e-12
_RESERVED_FACTOR_NAMES = frozenset(
    {
        "trade_date",
        "instrument_id",
        "composite",
        "factor_value",
        "forward_return",
        "adj_close",
        "adj_open",
        "adj_vwap",
        "industry",
        "float_market_cap",
        "circ_mv",
        TRADABLE_MASK_COL,
    }
)


def wrap_compile_error(exc: ExpressionCompileError) -> FactorValidationError:
    """Wrap ``ExpressionCompileError`` with structured line/column Span metadata."""
    diag = exc.diagnostic
    return FactorValidationError(
        str(exc),
        error_code="FACTOR_EXPRESSION_COMPILE_ERROR",
        details={
            "code": diag.error_code,
            "message": diag.message,
            "line": diag.span.start.line,
            "column": diag.span.start.column,
            "end_line": diag.span.end.line,
            "end_column": diag.span.end.column,
            "source_line": diag.source_line,
            "suggestions": list(diag.suggestions),
        },
    )


def validate_factor_names(names: Sequence[str]) -> None:
    """Reject empty, duplicate, or reserved factor column names with 422."""
    seen: set[str] = set()
    for raw in names:
        name = raw.strip()
        if not name:
            raise FactorValidationError(
                "factor name must be non-empty",
                error_code="FACTOR_VALIDATION_ERROR",
            )
        if name in _RESERVED_FACTOR_NAMES or name.startswith("__"):
            raise FactorValidationError(
                f"factor name '{name}' is reserved",
                error_code="FACTOR_VALIDATION_ERROR",
            )
        if name in seen:
            raise FactorValidationError(
                f"duplicate factor name '{name}'",
                error_code="FACTOR_VALIDATION_ERROR",
            )
        seen.add(name)


@dataclass(frozen=True, slots=True)
class PreprocessConfig:
    """Factor preprocessing pipeline toggles (applied in fixed canonical order)."""

    winsorize_mad: bool = True
    mad_multiplier: float = 3.0
    fill_industry_median: bool = True
    neutralize_industry_size: bool = False
    neutralization_mode: NeutralizationMode = "none"
    standardize: bool = True

    @property
    def resolved_neutralization_mode(self) -> NeutralizationMode:
        """Resolve effective mode while remaining backward-compatible with bool."""
        if self.neutralization_mode != "none":
            return self.neutralization_mode
        if self.neutralize_industry_size:
            return "industry_size"
        return "none"


@dataclass(frozen=True, slots=True)
class FactorEvaluationRequest:
    """Request to evaluate a DSL factor expression strictly in-memory."""

    expression: str
    clock: QueryClock
    start_date: date
    end_date: date
    asset_class: AssetClass = "stock"
    instrument_ids: tuple[int, ...] | None = None
    benchmark_code: str | None = None
    mask: TradableMaskConfig = field(default_factory=TradableMaskConfig)
    preprocess: PreprocessConfig = field(default_factory=PreprocessConfig)
    holding_period: int = 5
    n_quantiles: int = 5
    rolling_ir_window: int = 60
    cost_bps_one_way: float = 15.0
    top_k: int = 20
    regime_dimension: MacroRegimeDimension = "erp"


@dataclass(frozen=True, slots=True)
class FactorCorrelationOptions:
    """Optional universe/mask/preprocessing overrides for correlation queries."""

    instrument_ids: tuple[int, ...] | None = None
    mask: TradableMaskConfig = field(default_factory=TradableMaskConfig)
    preprocess: PreprocessConfig = field(default_factory=PreprocessConfig)


@dataclass(frozen=True, slots=True)
class FactorEvaluationOutput:
    """Complete output of an in-memory Factor Lab evaluation."""

    expression: str
    dependencies: tuple[str, ...]
    lookback: int
    elapsed_ms: float
    mask_summary: TradableMaskSummary
    diagnostics: PracticalFactorDiagnostics


def apply_factor_preprocessing(
    panel: pl.DataFrame,
    *,
    factor_col: str = "factor_value",
    config: PreprocessConfig | None = None,
    mask_col: str = TRADABLE_MASK_COL,
    benchmark_returns: pl.DataFrame | None = None,
) -> pl.DataFrame:
    """Run MAD -> industry median -> neutralize (industry+size/CNE6) -> zscore."""
    cfg = config if config is not None else PreprocessConfig()
    if panel.is_empty():
        return panel

    eligible = (
        pl.col(mask_col).cast(pl.Boolean).fill_null(False)
        if mask_col in panel.columns
        else pl.lit(True)
    )
    raw = pl.col(factor_col).cast(pl.Float64, strict=False)
    cur = panel.with_columns(
        pl.when(eligible & raw.is_finite()).then(raw).otherwise(None).alias(factor_col)
    )

    if cfg.winsorize_mad:
        med = pl.col(factor_col).median().over("trade_date")
        mad = (pl.col(factor_col) - med).abs().median().over("trade_date")
        scale = mad * _MAD_SCALE
        cur = cur.with_columns(
            pl.when(scale.is_not_null() & (scale > _ZERO_TOL))
            .then(
                pl.col(factor_col).clip(
                    med - cfg.mad_multiplier * scale,
                    med + cfg.mad_multiplier * scale,
                )
            )
            .otherwise(pl.col(factor_col))
            .alias(factor_col)
        )

    if cfg.fill_industry_median and "industry" in cur.columns:
        ind_med = pl.col(factor_col).median().over(["trade_date", "industry"])
        mkt_med = pl.col(factor_col).median().over("trade_date")
        cur = cur.with_columns(
            pl.when(~eligible)
            .then(None)
            .when(pl.col(factor_col).is_not_null())
            .then(pl.col(factor_col))
            .when(ind_med.is_not_null())
            .then(ind_med)
            .otherwise(mkt_med)
            .alias(factor_col)
        )

    mode = cfg.resolved_neutralization_mode
    if mode == "cne6_lite":
        cur = neutralize_factor_cne6_lite(
            cur,
            factor_col=factor_col,
            benchmark_returns=benchmark_returns,
            mask_col=mask_col,
        )
    elif mode == "industry_size" and "industry" in cur.columns:
        ind = pl.col("industry").cast(pl.String).fill_null("未分类")
        log_mv_col = (
            "eq.log_float_market_cap"
            if "eq.log_float_market_cap" in cur.columns
            else ("eq.log_circ_mv" if "eq.log_circ_mv" in cur.columns else None)
        )
        if log_mv_col is not None:
            z = pl.col(log_mv_col).cast(pl.Float64, strict=False)
            valid = pl.col(factor_col).is_not_null() & z.is_finite()
            y_v = pl.when(valid).then(pl.col(factor_col)).otherwise(None)
            z_v = pl.when(valid).then(z).otherwise(None)
            y_t = y_v - y_v.mean().over(["trade_date", ind])
            z_t = z_v - z_v.mean().over(["trade_date", ind])
            num = (y_t * z_t).sum().over("trade_date")
            den = (z_t * z_t).sum().over("trade_date")
            beta = (
                pl.when(den.is_not_null() & (den > _ZERO_TOL))
                .then(num / den)
                .otherwise(0.0)
            )
            cur = cur.with_columns(
                pl.when(valid).then(y_t - beta * z_t).otherwise(None).alias(factor_col)
            )
        else:
            cur = cur.with_columns(
                (
                    pl.col(factor_col)
                    - pl.col(factor_col).mean().over(["trade_date", ind])
                ).alias(factor_col)
            )

    if cfg.standardize:
        mean = pl.col(factor_col).mean().over("trade_date")
        std = pl.col(factor_col).std().over("trade_date")
        cur = cur.with_columns(
            pl.when(pl.col(factor_col).is_null())
            .then(None)
            .when(std.is_null() | (std <= _ZERO_TOL))
            .then(0.0)
            .otherwise((pl.col(factor_col) - mean) / std)
            .alias(factor_col)
        )

    return cur


class FactorLabService:
    """Unified in-memory Polars Factor Lab orchestration service."""

    def __init__(
        self,
        *,
        panel_builder: FactorPanelBuilder,
        compiler: ExpressionCompiler | None = None,
        custom_factor_store: CustomFactorStorePort | None = None,
        external_signal_store: ExternalAlphaSignalStorePort | None = None,
        field_dimension_lookup: FieldDimensionLookup | None = None,
        external_signal_allowed_dirs: Sequence[Path | str] | None = None,
    ) -> None:
        self._panel_builder = panel_builder
        self._compiler = compiler if compiler is not None else ExpressionCompiler()
        self._custom_factor_store = custom_factor_store
        self._external_signal_store: ExternalAlphaSignalStorePort | None = (
            external_signal_store
            if external_signal_store is not None
            else panel_builder.external_signal_store
        )
        self._field_dimension_lookup = field_dimension_lookup
        self._external_signal_allowed_dirs = (
            tuple(external_signal_allowed_dirs)
            if external_signal_allowed_dirs is not None
            else None
        )

    def get_schema_dictionary(
        self,
    ) -> tuple[tuple[SchemaFieldDoc, ...], tuple[OperatorDoc, ...]]:
        """Return field dictionary (including registered ext.* signals) and ops."""
        base_fields = list(
            build_schema_dictionary(field_dimension_lookup=self._field_dimension_lookup)
        )
        external_signals = (
            self._external_signal_store.list_external_signals()
            if self._external_signal_store is not None
            else []
        )
        for sig in external_signals:
            base_fields.append(
                SchemaFieldDoc(
                    name=f"ext.{sig.signal_name}",
                    namespace="ext",
                    label=sig.description or f"外部 Alpha ({sig.signal_name})",
                    unit="score",
                    dataset="external_alpha_signals",
                    wave="External",
                    pit_rule=(
                        "available_at<=D" if sig.has_available_at else "POST_CLOSE(D)"
                    ),
                )
            )
        return tuple(base_fields), build_operator_dictionary()

    def get_presets(self) -> tuple[FactorLabPreset, ...]:
        """Return built-in cold-start Factor Lab presets."""
        return build_factor_lab_presets()

    # ── Persistent Custom Factor Library (workstation.sqlite v5) ─────

    def list_custom_factors(
        self,
        *,
        asset_class: AssetClass | None = None,
    ) -> tuple[CustomFactorRow, ...]:
        """List persisted custom factors from workstation.sqlite."""
        if self._custom_factor_store is None:
            return ()
        return tuple(
            self._custom_factor_store.list_custom_factors(asset_class=asset_class)
        )

    def upsert_custom_factor(
        self,
        entry: CustomFactorUpsertCommand | CustomFactorInput,
    ) -> CustomFactorRow:
        """Validate expression syntax and persist a factor to workstation.sqlite."""
        spec = DerivedSpec(
            id="factor.custom.validate",
            version=1,
            role=DerivedRole.FACTOR,
            materialization_profile=MaterializationProfile.SERIES,
            expression=entry.expression,
        )
        try:
            self._compiler.get_or_compile(spec, membership_column=TRADABLE_MASK_COL)
        except ExpressionCompileError as exc:
            raise wrap_compile_error(exc) from exc
        data_input = (
            entry
            if isinstance(entry, CustomFactorInput)
            else CustomFactorInput(
                name=entry.name,
                expression=entry.expression,
                asset_class=entry.asset_class,
                category=entry.category,
                description=entry.description,
                tags=entry.tags,
                last_ic=entry.last_ic,
                last_icir=entry.last_icir,
                factor_id=entry.factor_id,
            )
        )
        if self._custom_factor_store is None:
            raise FactorValidationError("custom_factor_store is not configured")
        return self._custom_factor_store.upsert_custom_factor(data_input)

    def delete_custom_factor(self, factor_id: str) -> bool:
        """Delete a persisted custom factor from workstation.sqlite."""
        if self._custom_factor_store is None:
            return False
        return self._custom_factor_store.delete_custom_factor(factor_id)

    # ── External Alpha Signal Table Registry (workstation.sqlite v5) ─

    def list_external_signals(self) -> tuple[ExternalAlphaSignalRow, ...]:
        """List registered PIT-validated external alpha signals."""
        if self._external_signal_store is None:
            return ()
        return tuple(
            ExternalSignalRegistryService(self._external_signal_store).list_signals()
        )

    def register_external_signal_file(
        self,
        *,
        signal_name: str,
        file_path: str,
        asset_class: AssetClass = "stock",
        description: str = "",
    ) -> ExternalAlphaSignalRow:
        """Validate and register an external Parquet/CSV alpha signal file."""
        if self._external_signal_store is None:
            raise FactorValidationError("external_signal_store is not configured")
        return ExternalSignalRegistryService(
            self._external_signal_store,
            allowed_dirs=self._external_signal_allowed_dirs,
        ).register_file(
            signal_name=signal_name,
            file_path=file_path,
            asset_class=asset_class,
            description=description,
        )

    def delete_external_signal(self, signal_name: str) -> bool:
        """Unregister an external alpha signal without deleting disk files."""
        if self._external_signal_store is None:
            return False
        return ExternalSignalRegistryService(self._external_signal_store).delete_signal(
            signal_name
        )

    def evaluate(self, request: FactorEvaluationRequest) -> FactorEvaluationOutput:
        """Compile, mask, preprocess, and evaluate one factor expression in memory."""
        t0 = time.perf_counter()
        spec = DerivedSpec(
            id="factor.lab.adhoc",
            version=1,
            role=DerivedRole.FACTOR,
            materialization_profile=MaterializationProfile.SERIES,
            expression=request.expression,
        )
        try:
            compiled = self._compiler.get_or_compile(
                spec,
                membership_column=TRADABLE_MASK_COL,
            )
        except ExpressionCompileError as exc:
            raise wrap_compile_error(exc) from exc
        needs_cne6 = request.preprocess.resolved_neutralization_mode == "cne6_lite"
        lookback_days = (
            max(compiled.analysis.lookback, _CNE6_MIN_LOOKBACK_DAYS)
            if needs_cne6
            else compiled.analysis.lookback
        )
        panel = self._panel_builder.build_panel(
            PanelBuildRequest(
                clock=request.clock,
                start_date=request.start_date,
                end_date=request.end_date,
                asset_class=request.asset_class,
                dependencies=compiled.analysis.dependencies,
                lookback_days=lookback_days,
                instrument_ids=request.instrument_ids,
                mask_config=request.mask,
            )
        )
        diag_cfg = PracticalDiagnosticsConfig(
            holding_period=request.holding_period,
            n_quantiles=request.n_quantiles,
            rolling_ir_window=request.rolling_ir_window,
            cost_bps_one_way=request.cost_bps_one_way,
            top_k=request.top_k,
            regime_dimension=request.regime_dimension,
        )
        if panel.is_empty():
            empty_mask = TradableMaskSummary(0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0)
            diag = compute_practical_factor_diagnostics(panel, config=diag_cfg)
            return FactorEvaluationOutput(
                expression=request.expression,
                dependencies=compiled.analysis.dependencies,
                lookback=compiled.analysis.lookback,
                elapsed_ms=(time.perf_counter() - t0) * 1000.0,
                mask_summary=empty_mask,
                diagnostics=diag,
            )

        # Attach tradable mask BEFORE DSL evaluation so cross-sectional operators
        # (cs_zscore/cs_rank/cs_neutralize) exclude ST/suspended outliers.
        masked, _ = apply_tradable_mask(panel, request.mask)
        evaluated = compiled.evaluate(masked, output="factor_value")
        market_daily_returns: pl.DataFrame | None = None
        if needs_cne6:
            market_daily_returns = self._panel_builder.load_market_daily_returns(
                clock=request.clock,
                benchmark_code=request.benchmark_code or "000300.SH",
                start_date=date.fromordinal(
                    max(1, request.start_date.toordinal() - _CNE6_CALENDAR_PAD_DAYS)
                ),
                end_date=request.end_date,
            )
        preprocessed = apply_factor_preprocessing(
            evaluated,
            factor_col="factor_value",
            config=request.preprocess,
            benchmark_returns=market_daily_returns,
        )
        in_window = preprocessed.filter(
            (pl.col("trade_date") >= request.start_date)
            & (pl.col("trade_date") <= min(request.end_date, request.clock.as_of_date))
        )
        mask_summary = summarize_tradable_mask(in_window, request.mask)

        macro_regimes = self._panel_builder.load_macro_regime_series(
            clock=request.clock,
            start_date=request.start_date,
            end_date=request.end_date,
            dimension=request.regime_dimension,
        )
        diag_cfg = replace(
            diag_cfg, regime_fallback_reason=macro_regimes.fallback_reason
        )
        # The benchmark must span the sessions of the factor's own forward returns, so
        # the entry mode and the T+1-clamped horizons are resolved before it is loaded.
        has_open_col = "adj_open" in in_window.columns or "open" in in_window.columns
        entry_at_open = uses_open_entry(diag_cfg, has_open_col=has_open_col)
        holding_period, decay_horizons = effective_holding_horizons(
            diag_cfg, has_open_col=has_open_col
        )
        diag_cfg = replace(
            diag_cfg, holding_period=holding_period, decay_horizons=decay_horizons
        )
        benchmark_df: pl.DataFrame | None = None
        if request.benchmark_code:
            benchmark_df = self._panel_builder.load_benchmark_returns(
                clock=request.clock,
                benchmark_code=request.benchmark_code,
                start_date=request.start_date,
                end_date=request.end_date,
                holding_period=holding_period,
                horizons=decay_horizons,
                entry_at_next_open=entry_at_open,
            )

        diagnostics = compute_practical_factor_diagnostics(
            in_window,
            factor_col="factor_value",
            price_col="adj_close",
            config=diag_cfg,
            benchmark_returns=benchmark_df,
            regime_series=(
                macro_regimes.frame if not macro_regimes.frame.is_empty() else None
            ),
        )
        return FactorEvaluationOutput(
            expression=request.expression,
            dependencies=compiled.analysis.dependencies,
            lookback=compiled.analysis.lookback,
            elapsed_ms=(time.perf_counter() - t0) * 1000.0,
            mask_summary=mask_summary,
            diagnostics=diagnostics,
        )

    def compute_correlation_matrix(
        self,
        *,
        named_expressions: Sequence[tuple[str, str]],
        clock: QueryClock,
        start_date: date,
        end_date: date,
        asset_class: AssetClass = "stock",
        options: FactorCorrelationOptions | None = None,
    ) -> FactorCorrelationMatrix:
        """Evaluate multiple factors on one panel and compute Spearman correlations."""
        validate_factor_names([name for name, _ in named_expressions])
        opts = options if options is not None else FactorCorrelationOptions()
        instrument_ids = opts.instrument_ids
        mask = opts.mask
        preprocess = opts.preprocess
        try:
            compiled_list = [
                (
                    name,
                    self._compiler.get_or_compile(
                        DerivedSpec(
                            id=f"factor.corr.{idx}",
                            version=1,
                            role=DerivedRole.FACTOR,
                            materialization_profile=MaterializationProfile.SERIES,
                            expression=expr,
                        ),
                        membership_column=TRADABLE_MASK_COL,
                    ),
                )
                for idx, (name, expr) in enumerate(named_expressions)
            ]
        except ExpressionCompileError as exc:
            raise wrap_compile_error(exc) from exc
        all_deps = tuple(
            dict.fromkeys(
                dep for _, comp in compiled_list for dep in comp.analysis.dependencies
            )
        )
        needs_cne6 = preprocess.resolved_neutralization_mode == "cne6_lite"
        max_lb = max((comp.analysis.lookback for _, comp in compiled_list), default=0)
        if needs_cne6:
            max_lb = max(max_lb, _CNE6_MIN_LOOKBACK_DAYS)
        panel = self._panel_builder.build_panel(
            PanelBuildRequest(
                clock=clock,
                start_date=start_date,
                end_date=end_date,
                asset_class=asset_class,
                dependencies=all_deps,
                lookback_days=max_lb,
                instrument_ids=instrument_ids,
                mask_config=mask,
            )
        )
        if panel.is_empty():
            return FactorCorrelationMatrix(
                factor_names=tuple(name for name, _ in compiled_list),
                matrix=(),
                n_dates=0,
            )

        market_daily_returns = (
            self._panel_builder.load_market_daily_returns(
                clock=clock,
                benchmark_code="000300.SH",
                start_date=date.fromordinal(
                    max(1, start_date.toordinal() - _CNE6_CALENDAR_PAD_DAYS)
                ),
                end_date=end_date,
            )
            if needs_cne6
            else None
        )
        working, _ = apply_tradable_mask(panel, mask)
        factor_names: list[str] = []
        for name, comp in compiled_list:
            col_name = f"__factor_{name}"
            working = comp.evaluate(working, output=col_name)
            working = apply_factor_preprocessing(
                working,
                factor_col=col_name,
                config=preprocess,
                benchmark_returns=market_daily_returns,
            )
            factor_names.append(col_name)

        in_window = working.filter(
            (pl.col("trade_date") >= start_date)
            & (pl.col("trade_date") <= min(end_date, clock.as_of_date))
        )
        result = compute_factor_correlation_matrix(in_window, factor_names)
        return FactorCorrelationMatrix(
            factor_names=tuple(name for name, _ in compiled_list),
            matrix=result.matrix,
            n_dates=result.n_dates,
        )
