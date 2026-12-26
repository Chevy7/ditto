"""Thin application-layer facade for Factor Lab HTTP endpoints."""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Literal, Protocol

from ditto_analysis.research.benchmark_regime import (
    REGIME_RULE_VERSION,
    MonthlyBenchmarkRegime,
    classify_monthly_benchmark_regimes,
)
from ditto_data.lake.query_service import LakeQueryService
from ditto_data.reference.store import ReferenceStore
from ditto_features.custom_factors import CustomFactorRow, ExternalAlphaSignalRow
from ditto_features.errors import FactorValidationError
from ditto_features.evaluation.practical_diagnostics import (
    CombineMethod,
    FactorCorrelationMatrix,
)
from ditto_features.panel.combiner import (
    FactorCombineItem,
    FactorCombineOutput,
    FactorCombineRequest,
    FactorCombinerService,
)
from ditto_features.panel.macro_regime import MacroRegimeDimension
from ditto_features.panel.panel_builder import AssetClass
from ditto_features.panel.pipeline import (
    CustomFactorUpsertCommand,
    FactorCorrelationOptions,
    FactorEvaluationOutput,
    FactorEvaluationRequest,
    FactorLabService,
    PreprocessConfig,
)
from ditto_features.panel.schema_dictionary import (
    FactorLabPreset,
    OperatorDoc,
    SchemaFieldDoc,
)
from ditto_features.panel.tradable_mask import TradableMaskConfig
from ditto_kernel.query_clock import QueryClock

from ditto_application.exceptions import AppValidationError

__all__ = [
    "FactorCombineItemInput",
    "FactorCombineUseCaseInput",
    "FactorCorrelationUseCaseInput",
    "FactorCustomUpsertInput",
    "FactorEvaluateUseCaseInput",
    "FactorLabApplicationService",
    "FactorMaskInputLike",
    "FactorPreprocessInputLike",
    "MonthlyTopQuantileReturns",
    "build_preprocess_config",
    "build_tradable_mask_config",
    "compute_monthly_top_quantile_returns",
]


@dataclass(frozen=True, slots=True)
class MonthlyTopQuantileReturns:
    """Single-source monthly returns for top two quantiles from initial base 1.0."""

    second_top_quantile: int
    top_quantile: int
    second_top_by_month: dict[str, float]
    top_by_month: dict[str, float]


def _is_next_month(prev_ym: str, curr_ym: str) -> bool:
    py, pm = int(prev_ym[:4]), int(prev_ym[5:7])
    cy, cm = int(curr_ym[:4]), int(curr_ym[5:7])
    expected_y, expected_m = (py + 1, 1) if pm == 12 else (py, pm + 1)
    return cy == expected_y and cm == expected_m


def _series_to_monthly_returns(
    dates: Sequence[str],
    nav_series: Sequence[float | None] | None,
) -> dict[str, float]:
    if not dates or not nav_series or len(nav_series) != len(dates):
        return {}
    last_by_ym: dict[str, float] = {}
    for d_iso, nav_v in zip(dates, nav_series, strict=True):
        if nav_v is None:
            continue
        parsed = float(nav_v)
        if math.isfinite(parsed):
            last_by_ym[d_iso[:7]] = parsed
    monthly: dict[str, float] = {}
    prev_ym: str | None = None
    prev_nav: float | None = None
    for ym in sorted(last_by_ym):
        cur_nav = last_by_ym[ym]
        if prev_ym is None:
            monthly[ym] = round(cur_nav - 1.0, 8)
        elif prev_nav is not None and prev_nav > 0.0 and _is_next_month(prev_ym, ym):
            monthly[ym] = round((cur_nav / prev_nav) - 1.0, 8)
        prev_ym = ym
        prev_nav = cur_nav
    return monthly


def compute_monthly_top_quantile_returns(
    dates: Sequence[str],
    quantile_nav: Mapping[int, Sequence[float | None]],
    *,
    n_quantiles: int | None = None,
) -> MonthlyTopQuantileReturns:
    """Derive monthly returns for quantiles ``(N-1, N)`` from base NAV ``1.0``."""
    resolved_n = (
        n_quantiles if n_quantiles is not None else max(quantile_nav.keys(), default=5)
    )
    second_q = resolved_n - 1
    top_q = resolved_n
    return MonthlyTopQuantileReturns(
        second_top_quantile=second_q,
        top_quantile=top_q,
        second_top_by_month=_series_to_monthly_returns(
            dates, quantile_nav.get(second_q)
        ),
        top_by_month=_series_to_monthly_returns(dates, quantile_nav.get(top_q)),
    )


class FactorMaskInputLike(Protocol):
    """Structural contract for mask config request DTOs."""

    exclude_st: bool
    exclude_suspended: bool
    min_listing_days: int
    exclude_one_word_limit: bool
    allowed_boards: tuple[str, ...]
    min_adv_20d: float
    exclude_recent_unlock_30d: bool
    exclude_recent_holder_reduce_30d: bool
    exclude_recent_earnings_loss_30d: bool


class FactorPreprocessInputLike(Protocol):
    """Structural contract for preprocessing config request DTOs."""

    winsorize_mad: bool
    mad_multiplier: float
    fill_industry_median: bool
    neutralize_industry_size: bool
    neutralization_mode: Literal["none", "industry_size", "cne6_lite"]
    standardize: bool


def build_tradable_mask_config(req: FactorMaskInputLike) -> TradableMaskConfig:
    """Build a ``TradableMaskConfig`` from an HTTP/CLI mask DTO."""
    return TradableMaskConfig(
        exclude_st=req.exclude_st,
        exclude_suspended=req.exclude_suspended,
        min_listing_days=req.min_listing_days,
        exclude_one_word_limit=req.exclude_one_word_limit,
        allowed_boards=req.allowed_boards,
        min_adv_20d=req.min_adv_20d,
        exclude_recent_unlock_30d=req.exclude_recent_unlock_30d,
        exclude_recent_holder_reduce_30d=req.exclude_recent_holder_reduce_30d,
        exclude_recent_earnings_loss_30d=req.exclude_recent_earnings_loss_30d,
    )


def build_preprocess_config(req: FactorPreprocessInputLike) -> PreprocessConfig:
    """Build a ``PreprocessConfig`` from an HTTP/CLI preprocessing DTO."""
    return PreprocessConfig(
        winsorize_mad=req.winsorize_mad,
        mad_multiplier=req.mad_multiplier,
        fill_industry_median=req.fill_industry_median,
        neutralize_industry_size=req.neutralize_industry_size,
        neutralization_mode=req.neutralization_mode,
        standardize=req.standardize,
    )


def _to_app_validation_error(exc: FactorValidationError) -> AppValidationError:
    return AppValidationError(
        str(exc),
        error_code=exc.error_code,
        details=dict(exc.details) if exc.details else None,
    )


@dataclass(frozen=True, slots=True)
class FactorEvaluateUseCaseInput:
    """Application-boundary request for in-memory factor evaluation."""

    expression: str
    clock: QueryClock
    start_date: date
    end_date: date
    asset_class: AssetClass = "stock"
    instrument_ids: tuple[int, ...] | None = None
    benchmark_code: str | None = None
    mask: TradableMaskConfig | None = None
    preprocess: PreprocessConfig | None = None
    holding_period: int = 5
    n_quantiles: int = 5
    rolling_ir_window: int = 60
    cost_bps_one_way: float = 15.0
    top_k: int = 10
    regime_dimension: MacroRegimeDimension = "erp"


@dataclass(frozen=True, slots=True)
class FactorCorrelationUseCaseInput:
    """Application-boundary request for cross-sectional correlation matrix."""

    named_expressions: Sequence[tuple[str, str]]
    clock: QueryClock
    start_date: date
    end_date: date
    asset_class: AssetClass = "stock"
    instrument_ids: tuple[int, ...] | None = None
    mask: TradableMaskConfig | None = None
    preprocess: PreprocessConfig | None = None


@dataclass(frozen=True, slots=True)
class FactorCombineItemInput:
    """Single named expression item for multi-factor combination."""

    name: str
    expression: str


@dataclass(frozen=True, slots=True)
class FactorCombineUseCaseInput:
    """Application-boundary request for multi-factor combination."""

    factors: tuple[FactorCombineItemInput, ...]
    clock: QueryClock
    start_date: date
    end_date: date
    method: CombineMethod = "equal_weight"
    asset_class: AssetClass = "stock"
    instrument_ids: tuple[int, ...] | None = None
    mask: TradableMaskConfig | None = None
    preprocess: PreprocessConfig | None = None
    holding_period: int = 5
    n_quantiles: int = 5
    ridge_train_window: int = 60
    ridge_rebalance_step: int = 20
    ridge_alphas: tuple[float, ...] = (0.1, 1.0, 10.0, 100.0)


@dataclass(frozen=True, slots=True)
class FactorCustomUpsertInput:
    """Application-boundary request for custom factor library upsert."""

    name: str
    expression: str
    asset_class: AssetClass = "stock"
    category: str = "custom"
    description: str = ""
    tags: tuple[str, ...] = ()
    last_ic: float | None = None
    last_icir: float | None = None
    factor_id: str | None = None


class FactorLabApplicationService:
    """
    Application service for PIT-safe factor evaluation, custom factors, and combination.

    All cross-sectional factor computations enforce explicit ``QueryClock``
    visibility bounds and return dimensionless factor scores, IC metrics, and
    orthogonalized composite weights.
    """

    regime_rule_version = REGIME_RULE_VERSION

    def __init__(
        self,
        *,
        factor_lab: FactorLabService,
        factor_combiner: FactorCombinerService,
        lake_query: LakeQueryService | None = None,
        reference_store: ReferenceStore | None = None,
    ) -> None:
        self._lab = factor_lab
        self._combiner = factor_combiner
        self._lake_query = lake_query
        self._reference_store = reference_store

    def compute_monthly_regimes(
        self,
        *,
        clock: QueryClock,
        start_date: date,
        end_date: date,
        benchmark_code: str = "000300.SH",
    ) -> dict[str, MonthlyBenchmarkRegime]:
        """Compute PIT monthly benchmark regimes under ``regime_rule_v1``."""
        if self._lake_query is None or self._reference_store is None:
            return {}
        code = benchmark_code.strip() or "000300.SH"
        bench_iid = self._reference_store.resolve_instrument_id(code)
        if bench_iid is None:
            return {}
        # Fetch 45 days before start_date so first evaluation month has prior anchor.
        fetch_start = start_date - timedelta(days=45)
        frame = self._lake_query.query(
            "idx_bar_daily",
            clock=clock,
            start_date=fetch_start,
            end_date=min(end_date, clock.as_of_date),
            instrument_ids=[bench_iid],
        )
        if frame.is_empty():
            return {}
        bars: list[tuple[date, float]] = []
        for td, close_val in frame.select(["trade_date", "close"]).iter_rows():
            if isinstance(td, date) and close_val is not None:
                bars.append((td, float(close_val)))
        # Derive closed natural months from SSE trading calendar when available.
        closed_months: frozenset[str] | None = None
        list_days = getattr(self._reference_store, "list_trading_days", None)
        if callable(list_days):
            end_cal = min(end_date, clock.as_of_date)
            # Peek past end_cal to next month start so month-end holidays stay closed.
            next_y, next_m = (
                (end_cal.year + 1, 1)
                if end_cal.month == 12
                else (end_cal.year, end_cal.month + 1)
            )
            peek_end = date(next_y, next_m, 1) + timedelta(days=10)
            open_days = list_days(fetch_start, peek_end)
            last_open_by_ym: dict[str, date] = {}
            for od in open_days:
                if isinstance(od, date):
                    ym_key = f"{od.year:04d}-{od.month:02d}"
                    prev_od = last_open_by_ym.get(ym_key)
                    if prev_od is None or od > prev_od:
                        last_open_by_ym[ym_key] = od
            closed_months = frozenset(
                ym_key
                for ym_key, last_od in last_open_by_ym.items()
                if (
                    last_od < clock.as_of_date
                    if clock.phase == "PRE_OPEN"
                    else last_od <= clock.as_of_date
                )
            )
        regimes = classify_monthly_benchmark_regimes(
            bars,
            benchmark_code=code,
            as_of_date=clock.as_of_date,
            phase=clock.phase,
            closed_months=closed_months,
        )
        return {item.month: item for item in regimes}

    def get_schema_dictionary(
        self,
    ) -> tuple[tuple[SchemaFieldDoc, ...], tuple[OperatorDoc, ...]]:
        """Return Lake field dictionary and DSL operator metadata."""
        return self._lab.get_schema_dictionary()

    def get_presets(self) -> tuple[FactorLabPreset, ...]:
        """Return built-in cold-start Factor Lab expression presets."""
        return self._lab.get_presets()

    def evaluate(self, request: FactorEvaluateUseCaseInput) -> FactorEvaluationOutput:
        """Evaluate a factor expression and translate validation errors."""
        try:
            return self._lab.evaluate(
                FactorEvaluationRequest(
                    expression=request.expression,
                    clock=request.clock,
                    start_date=request.start_date,
                    end_date=request.end_date,
                    asset_class=request.asset_class,
                    instrument_ids=request.instrument_ids,
                    benchmark_code=request.benchmark_code,
                    mask=request.mask or TradableMaskConfig(),
                    preprocess=request.preprocess or PreprocessConfig(),
                    holding_period=request.holding_period,
                    n_quantiles=request.n_quantiles,
                    rolling_ir_window=request.rolling_ir_window,
                    cost_bps_one_way=request.cost_bps_one_way,
                    top_k=request.top_k,
                    regime_dimension=request.regime_dimension,
                )
            )
        except FactorValidationError as exc:
            raise _to_app_validation_error(exc) from exc
        except ValueError as exc:
            raise AppValidationError(
                str(exc), error_code="FACTOR_VALIDATION_ERROR"
            ) from exc

    def compute_correlation_matrix(
        self,
        request: FactorCorrelationUseCaseInput,
    ) -> FactorCorrelationMatrix:
        """Compute cross-sectional factor correlation matrix."""
        opts = FactorCorrelationOptions(
            instrument_ids=request.instrument_ids,
            mask=request.mask or TradableMaskConfig(),
            preprocess=request.preprocess or PreprocessConfig(),
        )
        try:
            return self._lab.compute_correlation_matrix(
                named_expressions=request.named_expressions,
                clock=request.clock,
                start_date=request.start_date,
                end_date=request.end_date,
                asset_class=request.asset_class,
                options=opts,
            )
        except FactorValidationError as exc:
            raise _to_app_validation_error(exc) from exc
        except ValueError as exc:
            raise AppValidationError(
                str(exc), error_code="FACTOR_VALIDATION_ERROR"
            ) from exc

    def combine(self, request: FactorCombineUseCaseInput) -> FactorCombineOutput:
        """Combine multiple factors with Drop-One attribution and Block 2 handoff."""
        try:
            return self._combiner.combine(
                FactorCombineRequest(
                    factors=tuple(
                        FactorCombineItem(name=item.name, expression=item.expression)
                        for item in request.factors
                    ),
                    clock=request.clock,
                    start_date=request.start_date,
                    end_date=request.end_date,
                    method=request.method,
                    asset_class=request.asset_class,
                    instrument_ids=request.instrument_ids,
                    mask=request.mask or TradableMaskConfig(),
                    preprocess=request.preprocess or PreprocessConfig(),
                    holding_period=request.holding_period,
                    n_quantiles=request.n_quantiles,
                    ridge_train_window=request.ridge_train_window,
                    ridge_rebalance_step=request.ridge_rebalance_step,
                    ridge_alphas=request.ridge_alphas,
                )
            )
        except FactorValidationError as exc:
            raise _to_app_validation_error(exc) from exc
        except ValueError as exc:
            raise AppValidationError(
                str(exc), error_code="FACTOR_VALIDATION_ERROR"
            ) from exc

    def list_custom_factors(
        self, *, asset_class: AssetClass | None = None
    ) -> tuple[CustomFactorRow, ...]:
        """List persistent custom factors from workstation.sqlite."""
        return self._lab.list_custom_factors(asset_class=asset_class)

    def upsert_custom_factor(self, command: FactorCustomUpsertInput) -> CustomFactorRow:
        """Validate and persist a custom factor expression."""
        try:
            return self._lab.upsert_custom_factor(
                CustomFactorUpsertCommand(
                    name=command.name,
                    expression=command.expression,
                    asset_class=command.asset_class,
                    category=command.category,
                    description=command.description,
                    tags=command.tags,
                    last_ic=command.last_ic,
                    last_icir=command.last_icir,
                    factor_id=command.factor_id,
                )
            )
        except FactorValidationError as exc:
            raise _to_app_validation_error(exc) from exc
        except ValueError as exc:
            raise AppValidationError(
                str(exc), error_code="FACTOR_VALIDATION_ERROR"
            ) from exc

    def delete_custom_factor(self, factor_id: str) -> bool:
        """Delete one custom factor by id."""
        return self._lab.delete_custom_factor(factor_id)

    def list_external_signals(self) -> tuple[ExternalAlphaSignalRow, ...]:
        """List registered external alpha signals."""
        return self._lab.list_external_signals()

    def register_external_signal_file(
        self,
        *,
        signal_name: str,
        file_path: str,
        asset_class: AssetClass = "stock",
        description: str = "",
    ) -> ExternalAlphaSignalRow:
        """Validate and register an external Parquet/CSV alpha signal file."""
        try:
            return self._lab.register_external_signal_file(
                signal_name=signal_name,
                file_path=file_path,
                asset_class=asset_class,
                description=description,
            )
        except FactorValidationError as exc:
            raise _to_app_validation_error(exc) from exc
        except ValueError as exc:
            raise AppValidationError(
                str(exc), error_code="FACTOR_VALIDATION_ERROR"
            ) from exc

    def delete_external_signal(self, signal_name: str) -> bool:
        """Unregister an external alpha signal by name."""
        return self._lab.delete_external_signal(signal_name)
