"""Helper functions for factor evaluation."""

from __future__ import annotations

from datetime import UTC, datetime

import polars as pl
import polars.exceptions as pl_exc
from ditto_platform.foundation import logger

from ditto_features.evaluation.metrics import ic_decay, turnover
from ditto_features.evaluation.report import (
    FactorEvaluationReport,
    ICSummary,
    LongShortResult,
    TailRiskMetrics,
)

_MIN_DATES_FOR_TURNOVER = 2
_MIN_QUANTILES_FOR_LONG_SHORT = 2


def resolve_period(
    factor_df: pl.DataFrame,
    start: str | None,
    end: str | None,
) -> tuple[str, str]:
    """Resolve evaluation period from explicit bounds or data range."""
    if "trade_date" in factor_df.columns:
        dates = factor_df.select(
            pl.col("trade_date").min().alias("min"),
            pl.col("trade_date").max().alias("max"),
        )
        effective_start = start or str(dates["min"][0])
        effective_end = end or str(dates["max"][0])
    else:
        effective_start = start or "1970-01-01"
        effective_end = end or "2099-12-31"
    return effective_start, effective_end


def prepare_data(
    factor_df: pl.DataFrame,
    return_df: pl.DataFrame,
    *,
    start: str | None = None,
    end: str | None = None,
) -> tuple[pl.DataFrame, pl.DataFrame]:
    """Filter date range and drop null values."""
    date_col = "trade_date"

    # 物化 artifact 的 trade_date 是 date dtype，ForwardReturnService 输出
    # 契约为 ISO 字符串；评估器内部（帧 join 与月度 dt 分组）统一在 date
    # dtype 上工作，两侧在此归一（#418 真实链修复）。
    def _to_date(frame: pl.DataFrame) -> pl.DataFrame:
        if date_col in frame.columns and frame.schema[date_col] == pl.Utf8:
            return frame.with_columns(pl.col(date_col).str.to_date())
        return frame

    factor_df = _to_date(factor_df)
    return_df = _to_date(return_df)

    # Bounds must match each frame's trade_date dtype: Date columns compare
    # against Date literals, Utf8 (ISO string) columns against string literals
    # (lexicographic ISO order == chronological order).
    def _bound(frame: pl.DataFrame, value: str) -> pl.Expr:
        if frame.schema[date_col] == pl.Utf8:
            return pl.lit(value)
        return pl.lit(value).cast(pl.Date)

    if start is not None and date_col in factor_df.columns:
        factor_df = factor_df.filter(pl.col(date_col) >= _bound(factor_df, start))
    if end is not None and date_col in factor_df.columns:
        factor_df = factor_df.filter(pl.col(date_col) <= _bound(factor_df, end))
    if start is not None and date_col in return_df.columns:
        return_df = return_df.filter(pl.col(date_col) >= _bound(return_df, start))
    if end is not None and date_col in return_df.columns:
        return_df = return_df.filter(pl.col(date_col) <= _bound(return_df, end))

    factor_df = factor_df.filter(
        pl.col("value").cast(pl.Float64).is_finite()
    ).drop_nulls(date_col)
    return_df = return_df.filter(
        pl.col("forward_return").cast(pl.Float64).is_finite()
    ).drop_nulls(date_col)

    return factor_df, return_df


def compute_ic_decay_safe(
    factor_df: pl.DataFrame,
    lags: list[int],
    *,
    close_df: pl.DataFrame | None = None,
) -> tuple[list[tuple[int, float]], float | None]:
    """Compute label IC decay only when actual close prices are provided."""
    if close_df is None:
        return [], None
    try:
        return ic_decay(factor_df, close_df, lags=lags, factor_col="value")
    except (pl_exc.ColumnNotFoundError, pl_exc.ComputeError, ValueError):
        logger.opt(exception=True).debug("IC decay 计算失败, 返回空结果")
        return [], None


def compute_quantile_annual_returns(
    q_ret_df: pl.DataFrame,
    *,
    periods_per_year: int = 244,
    holding_period: int = 1,
) -> dict[int, float]:
    """Compute annualized return per quantile group normalized by ``holding_period``."""
    if holding_period < 1:
        msg = f"holding_period must be >= 1, got {holding_period}"
        raise ValueError(msg)
    if q_ret_df.height == 0:
        return {}
    eff_periods = periods_per_year / float(holding_period)
    result: dict[int, float] = {}
    for q in q_ret_df.select(pl.col("quantile").unique()).to_series().sort():
        group = q_ret_df.filter(pl.col("quantile") == q)
        mean_ret = group.select(pl.col("mean_return").mean()).item()
        if mean_ret is None:
            continue
        annual = float(mean_ret) * eff_periods
        result[int(q)] = round(annual, 6)
    return result


def _leg_mean_turnover(
    weighted: pl.DataFrame,
    quantile: int,
    next_date_map: pl.DataFrame,
    *,
    date_col: str,
    entity_col: str,
) -> float | None:
    """Compute mean two-way turnover for a single quantile leg."""
    curr = weighted.filter(pl.col("quantile") == quantile).select(
        date_col, entity_col, "weight"
    )
    if curr.is_empty():
        return None
    prev = (
        curr.join(next_date_map, on=date_col, how="inner")
        .drop(date_col)
        .rename({"_next_date": date_col})
    )
    if prev.is_empty():
        return None
    # Restrict curr to dates with a prior date so day 0 is not counted as 100% entry.
    curr_valid = curr.join(
        next_date_map.select(pl.col("_next_date").alias(date_col)),
        on=date_col,
        how="semi",
    )
    if curr_valid.is_empty():
        return None
    tv_df = turnover(
        curr_valid,
        prev,
        entity_col=entity_col,
        weight_col="weight",
        date_col=date_col,
    )
    if tv_df.is_empty():
        return None
    mean_tv = tv_df.select(pl.col("turnover_two_way").mean()).item()
    return float(mean_tv) if mean_tv is not None else None


def estimate_avg_turnover(
    factor_df: pl.DataFrame,
    *,
    n_quantiles: int = 5,
    rebalance_freq: int = 1,
    factor_col: str = "value",
    date_col: str = "trade_date",
    entity_col: str = "instrument_id",
) -> float:
    """Compute average per-rebalance quantile portfolio weight turnover (two-way)."""
    if rebalance_freq < 1:
        msg = f"rebalance_freq must be >= 1, got {rebalance_freq}"
        raise ValueError(msg)
    required = {date_col, entity_col, factor_col}
    if factor_df.is_empty() or not required.issubset(factor_df.columns):
        return 0.0

    dates = factor_df.select(pl.col(date_col)).unique().sort(date_col)
    if dates.height < max(_MIN_DATES_FOR_TURNOVER, rebalance_freq + 1):
        return 0.0

    # Map each trade_date t to t + rebalance_freq so holdings are compared at
    # the rebalance cadence (rebalances_per_year = periods_per_year / freq).
    next_date_map = dates.with_columns(
        pl.col(date_col).shift(-rebalance_freq).alias("_next_date")
    ).drop_nulls("_next_date")

    try:
        assigned = (
            factor_df.select(date_col, entity_col, factor_col)
            .drop_nulls(subset=[factor_col])
            .with_columns(
                quantile=pl.col(factor_col)
                .qcut(
                    n_quantiles,
                    labels=[str(i + 1) for i in range(n_quantiles)],
                    allow_duplicates=True,
                )
                .over(date_col)
                .cast(pl.String)
                .cast(pl.Int64)
            )
        )
        if assigned.is_empty():
            return 0.0

        # Equal weight per member inside each (date, quantile) bucket.
        weighted = assigned.with_columns(
            weight=1.0 / pl.len().over([date_col, "quantile"]).cast(pl.Float64)
        )

        # Evaluate long-short legs (top & bottom quantiles, or Q1 if single quantile).
        target_quantiles = (
            [1, n_quantiles] if n_quantiles >= _MIN_QUANTILES_FOR_LONG_SHORT else [1]
        )
        leg_turnovers = [
            leg_tv
            for q in target_quantiles
            if (
                leg_tv := _leg_mean_turnover(
                    weighted,
                    q,
                    next_date_map,
                    date_col=date_col,
                    entity_col=entity_col,
                )
            )
            is not None
        ]
        if not leg_turnovers:
            return 0.0
        return sum(leg_turnovers) / len(leg_turnovers)
    except (pl_exc.ComputeError, TypeError, IndexError):
        logger.opt(exception=True).debug("换手率计算失败, 返回默认值")
        return 0.0


def empty_report(
    *,
    factor_id: str,
    factor_version: int,
    period: tuple[str, str],
    holding_period: int,
    n_quantiles: int,
) -> FactorEvaluationReport:
    """Create an empty report for degenerate cases."""
    empty_ic = ICSummary(
        mean=0.0,
        std=0.0,
        icir=0.0,
        t_stat=0.0,
        p_value=1.0,
        win_rate=0.0,
    )
    empty_tail = TailRiskMetrics(
        cvar_95=0.0,
        cvar_99=0.0,
        skewness=0.0,
        kurtosis=0.0,
        max_single_day_loss=0.0,
    )
    empty_ls = LongShortResult(
        annual_return=0.0,
        annual_volatility=0.0,
        sharpe=0.0,
        portfolio_ir=0.0,
        sortino=0.0,
        max_drawdown=0.0,
        calmar=0.0,
        tail_risk=empty_tail,
    )
    return FactorEvaluationReport(
        factor_id=factor_id,
        factor_version=factor_version,
        evaluation_period=period,
        holding_period=holding_period,
        n_quantiles=n_quantiles,
        rank_ic_summary=empty_ic,
        pearson_ic_summary=empty_ic,
        ic_decay=[],
        ic_half_life=None,
        ic_autocorrelation=[],
        quantile_annual_returns={},
        long_short=empty_ls,
        avg_turnover=0.0,
        net_return_after_cost=0.0,
        turnover_adjusted_ir=0.0,
        grinold_kahn_ir=0.0,
        sub_period_ic={},
        n_observations=0,
        n_dates=0,
        computed_at=datetime.now(UTC).isoformat(),
        regime_ic=None,
        performance_attribution=None,
    )
