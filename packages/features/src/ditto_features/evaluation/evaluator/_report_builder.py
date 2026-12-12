"""Report assembly for factor evaluation."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime

import polars as pl

from ditto_features.evaluation.metrics import (
    factor_exposure,
    fama_macbeth,
    performance_attribution,
    regime_adjusted_ic,
)
from ditto_features.evaluation.metrics.ic_report import RegimeICOptions
from ditto_features.evaluation.report import (
    FactorEvaluationReport,
    FactorExposureResult,
    FamaMacBethResult,
    ICSummary,
    LongShortResult,
    PerformanceAttributionResult,
    RegimeICResult,
)

__all__ = [
    "EvaluationConfig",
    "ICMetricsData",
    "OptionalAnalysisData",
    "QuantileMetricsData",
    "assemble_report",
    "compute_optional_analysis",
]


@dataclass(frozen=True)
class EvaluationConfig:
    """Configuration parameters for factor evaluation."""

    asset_class: str = "stock"
    adj: str = "none"
    holding_period: int = 5
    n_quantiles: int = 5
    ic_lags: list[int] | None = field(default=None)
    ic_autocorr_max_lag: int = 10
    risk_free_rate: float = 0.0
    cost_bps: float = 20.0
    rebalance_freq: int = 5
    periods_per_year: int = 244
    run_fama_macbeth: bool = False
    run_exposure_analysis: bool = False
    run_regime_ic: bool = False
    run_performance_attribution: bool = False


@dataclass(frozen=True)
class ICMetricsData:
    """IC 分析中间结果。"""

    rank_ic_df: pl.DataFrame
    rank_ic_summary: ICSummary
    pearson_ic_summary: ICSummary
    ic_decay: list[tuple[int, float]]
    ic_half_life: float | None
    ic_autocorrelation: list[tuple[int, float]]
    turnover_adjusted_ir: float
    grinold_kahn_ir: float
    sub_period_ic: dict[str, ICSummary]


@dataclass(frozen=True)
class QuantileMetricsData:
    """分位收益中间结果。"""

    q_ret_df: pl.DataFrame
    long_short: LongShortResult
    quantile_annual_returns: dict[int, float]
    avg_turnover: float
    net_return_after_cost: float


@dataclass(frozen=True)
class OptionalAnalysisData:
    """可选分析中间结果。"""

    fama_macbeth: FamaMacBethResult | None
    factor_exposure: FactorExposureResult | None
    regime_ic: RegimeICResult | None
    performance_attribution: PerformanceAttributionResult | None


def _realized_market_returns_from_close(
    close_df: pl.DataFrame | None,
    *,
    date_dtype: pl.DataType,
) -> pl.DataFrame | None:
    """Compute strictly causal 1-day realized returns from prices <= t."""
    if close_df is None or close_df.is_empty():
        return None
    if not {"trade_date", "instrument_id", "close"}.issubset(close_df.columns):
        return None

    frame = close_df.select("trade_date", "instrument_id", "close")
    src_dtype = frame.schema["trade_date"]
    if src_dtype != date_dtype:
        if src_dtype == pl.String and date_dtype == pl.Date:
            frame = frame.with_columns(pl.col("trade_date").str.to_date())
        elif src_dtype == pl.Date and date_dtype == pl.String:
            frame = frame.with_columns(pl.col("trade_date").dt.to_string("%Y-%m-%d"))

    close_f = pl.col("close").cast(pl.Float64)
    prev_close = close_f.shift(1).over("instrument_id")
    realized = (
        frame.sort(["instrument_id", "trade_date"])
        .with_columns(
            pl.when(prev_close.is_finite() & (prev_close > 0.0) & close_f.is_finite())
            .then(close_f / prev_close - 1.0)
            .otherwise(None)
            .alias("realized_return")
        )
        .select("trade_date", "realized_return")
        .drop_nulls()
        .filter(pl.col("realized_return").is_finite())
    )
    return None if realized.is_empty() else realized


def compute_optional_analysis(
    *,
    factor_df: pl.DataFrame,
    return_df: pl.DataFrame,
    rank_ic_df: pl.DataFrame,
    q_ret_df: pl.DataFrame,
    config: EvaluationConfig,
    risk_dfs: dict[str, pl.DataFrame],
    close_df: pl.DataFrame | None = None,
) -> OptionalAnalysisData:
    """计算可选分析: Fama-MacBeth / 因子暴露 / 情景 IC / 绩效归因."""
    # Fama-MacBeth 回归和因子暴露分析
    fm_result: FamaMacBethResult | None = None
    fe_result: FactorExposureResult | None = None
    if risk_dfs:
        if config.run_fama_macbeth:
            fm_result = fama_macbeth(
                factor_df,
                return_df,
                risk_factors=risk_dfs,
            )
        if config.run_exposure_analysis:
            fe_result = factor_exposure(
                factor_df,
                risk_dfs,
                return_df=return_df,
            )

    # 情景调整 IC（使用严格因果的已实现市场收益率波动率 Regime，绝不按 |IC| 切分）
    regime_ic_result: RegimeICResult | None = None
    if config.run_regime_ic:
        date_dtype = (
            rank_ic_df.schema["trade_date"]
            if "trade_date" in rank_ic_df.columns
            else pl.Date()
        )
        realized_mkt = _realized_market_returns_from_close(
            close_df,
            date_dtype=date_dtype,
        )
        if realized_mkt is not None:
            regime_ic_result = regime_adjusted_ic(
                rank_ic_df,
                market_returns=realized_mkt,
                market_return_col="realized_return",
            )
        else:
            regime_ic_result = regime_adjusted_ic(
                rank_ic_df,
                market_returns=return_df,
                market_return_col="forward_return",
                options=RegimeICOptions(
                    return_horizon=max(config.holding_period, 1),
                ),
            )

    # 绩效归因
    pa_result: PerformanceAttributionResult | None = None
    if config.run_performance_attribution:
        pa_result = performance_attribution(
            q_ret_df,
            periods_per_year=config.periods_per_year,
        )

    return OptionalAnalysisData(
        fama_macbeth=fm_result,
        factor_exposure=fe_result,
        regime_ic=regime_ic_result,
        performance_attribution=pa_result,
    )


def assemble_report(
    *,
    config: EvaluationConfig,
    period: tuple[str, str],
    n_dates: int,
    n_observations: int,
    ic_data: ICMetricsData,
    q_data: QuantileMetricsData,
    opt_data: OptionalAnalysisData,
) -> FactorEvaluationReport:
    """组装 FactorEvaluationReport。"""
    return FactorEvaluationReport(
        factor_id="unknown",
        factor_version=1,
        evaluation_period=period,
        holding_period=config.holding_period,
        n_quantiles=config.n_quantiles,
        rank_ic_summary=ic_data.rank_ic_summary,
        pearson_ic_summary=ic_data.pearson_ic_summary,
        ic_decay=ic_data.ic_decay,
        ic_half_life=ic_data.ic_half_life,
        ic_autocorrelation=ic_data.ic_autocorrelation,
        quantile_annual_returns=q_data.quantile_annual_returns,
        long_short=q_data.long_short,
        avg_turnover=q_data.avg_turnover,
        net_return_after_cost=q_data.net_return_after_cost,
        turnover_adjusted_ir=ic_data.turnover_adjusted_ir,
        grinold_kahn_ir=ic_data.grinold_kahn_ir,
        sub_period_ic=ic_data.sub_period_ic,
        fama_macbeth=opt_data.fama_macbeth,
        factor_exposure=opt_data.factor_exposure,
        regime_ic=opt_data.regime_ic,
        performance_attribution=opt_data.performance_attribution,
        n_observations=n_observations,
        n_dates=n_dates,
        computed_at=datetime.now(UTC).isoformat(),
    )
