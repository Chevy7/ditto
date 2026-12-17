"""Portfolio analysis functions: quantile returns, long-short, turnover, net returns."""

from __future__ import annotations

import math

import polars as pl

from ditto_features.evaluation.report import LongShortResult, TailRiskMetrics

from ._math import scalar_to_float
from .tail_risk import tail_risk_metrics

__all__ = [
    "long_short_returns",
    "net_returns",
    "quantile_returns",
    "turnover",
    "turnover_adjusted_ir",
]


# ---------------------------------------------------------------------------
# Quantile portfolio returns
# ---------------------------------------------------------------------------


def quantile_returns(
    factor_df: pl.DataFrame,
    return_df: pl.DataFrame,
    *,
    n_quantiles: int = 5,
    factor_col: str = "value",
    return_col: str = "forward_return",
    date_col: str = "trade_date",
    entity_col: str = "instrument_id",
) -> pl.DataFrame:
    """
    Equal-frequency quantile portfolio returns, grouped at the decision date.

    Within each date, rank **all** factor values into *n_quantiles* groups
    using :meth:`pl.Expr.qcut <polars.Expr.qcut>` and compute the mean return
    per group. The boundaries never depend on which securities later have a
    price: forward returns are attached afterwards, so a security missing its
    future price stays in its group instead of moving another one across a
    boundary.

    Args:
        factor_df: DataFrame with factor values.
        return_df: DataFrame with forward returns.
        n_quantiles: Number of equal-frequency quantile groups.
        factor_col: Name of the factor value column.
        return_col: Name of the forward return column.
        date_col: Name of the date column.
        entity_col: Name of the entity identifier column.

    Returns:
        ``pl.DataFrame[date, quantile, mean_return, count, expected_count]``
        sorted by ``(date, quantile)``. ``expected_count`` is the members
        assigned to the group at the decision date, ``count`` those with a
        priced label, and ``mean_return`` is null when a group has none.

    """
    joined = factor_df.join(
        return_df,
        on=[date_col, entity_col],
        how="left",
    )
    result = (
        joined.with_columns(
            quantile=pl.col(factor_col)
            .qcut(
                n_quantiles,
                labels=[str(i + 1) for i in range(n_quantiles)],
                allow_duplicates=True,
            )
            .over(date_col),
        )
        .group_by(date_col, "quantile")
        .agg(
            mean_return=pl.col(return_col).mean(),
            count=pl.col(return_col).count(),
            expected_count=pl.len(),
        )
        .sort(date_col, "quantile")
        .with_columns(quantile=pl.col("quantile").cast(pl.String).cast(pl.Int64))
    )
    return result


# ---------------------------------------------------------------------------
# Long-short portfolio analysis
# ---------------------------------------------------------------------------


def long_short_returns(
    quantile_ret_df: pl.DataFrame,
    *,
    columns: tuple[str, str] = ("quantile", "mean_return"),
    top_quantile: int = 5,
    bottom_quantile: int = 1,
    risk_free_rate: float = 0.0,
    periods_per_year: int = 244,
    holding_period: int = 1,
) -> LongShortResult:
    """
    Compute long-short risk metrics with overlapping holding-period normalization.

    When ``holding_period = H > 1``, each row in ``quantile_ret_df`` represents
    an overlapping ``H``-day forward return. Effective non-overlapping periods
    per year are ``periods_per_year / H``, and the overlapping stratified
    portfolio's daily mark-to-market return is ``ls_period / H``.
    """
    if holding_period < 1:
        msg = f"holding_period must be >= 1, got {holding_period}"
        raise ValueError(msg)

    quantile_col, return_col = columns
    top_df = quantile_ret_df.filter(pl.col(quantile_col) == top_quantile).sort(
        "trade_date"
    )
    bottom_df = quantile_ret_df.filter(pl.col(quantile_col) == bottom_quantile).sort(
        "trade_date"
    )

    empty_tail = TailRiskMetrics(
        cvar_95=0.0,
        cvar_99=0.0,
        skewness=0.0,
        kurtosis=0.0,
        max_single_day_loss=0.0,
    )
    empty_result = LongShortResult(
        annual_return=0.0,
        annual_volatility=0.0,
        sharpe=0.0,
        portfolio_ir=0.0,
        sortino=0.0,
        max_drawdown=0.0,
        calmar=0.0,
        tail_risk=empty_tail,
    )

    if top_df.height == 0 or bottom_df.height == 0:
        return empty_result

    # Pair both legs by decision date: a group without a priced member leaves
    # that date out instead of shifting or broadcasting the other leg.
    paired = (
        top_df.select("trade_date", pl.col(return_col).alias("top"))
        .join(
            bottom_df.select("trade_date", pl.col(return_col).alias("bottom")),
            on="trade_date",
            how="inner",
            validate="1:1",
        )
        .sort("trade_date")
        .drop_nulls()
    )
    ls_period = paired["top"] - paired["bottom"]
    n = len(ls_period)
    if n == 0:
        return empty_result

    eff_periods = periods_per_year / float(holding_period)
    period_rf = risk_free_rate / eff_periods
    ls_adjusted = ls_period - period_rf

    mean_period = scalar_to_float(ls_adjusted.mean())
    std_period = scalar_to_float(ls_adjusted.std(ddof=1) if n > 1 else None)

    annual_return = mean_period * eff_periods
    annual_vol = std_period * math.sqrt(eff_periods)

    sharpe = annual_return / annual_vol if annual_vol > 0 else 0.0
    portfolio_ir = sharpe

    # Sortino — RMS downside deviation over all N observations: sqrt(mean(min(r, 0)^2))
    downside_sq = ls_adjusted.clip(upper_bound=0.0) ** 2
    downside_rms = math.sqrt(scalar_to_float(downside_sq.mean()))
    downside_std = downside_rms * math.sqrt(eff_periods)
    sortino = annual_return / downside_std if downside_std > 0 else 0.0

    # Overlapping H-tranche daily return for NAV / drawdown / tail risk.
    ls_cohort_daily = ls_period / float(holding_period)
    cumulative = (1.0 + ls_cohort_daily).cum_prod()
    running_max = cumulative.cum_max()
    drawdown = (cumulative - running_max) / running_max
    max_drawdown = scalar_to_float(drawdown.min())

    # Calmar ratio.
    calmar = annual_return / abs(max_drawdown) if max_drawdown != 0 else 0.0

    # Tail risk metrics on normalized daily cohort returns.
    tr = tail_risk_metrics(ls_cohort_daily)

    return LongShortResult(
        annual_return=annual_return,
        annual_volatility=annual_vol,
        sharpe=sharpe,
        portfolio_ir=portfolio_ir,
        sortino=sortino,
        max_drawdown=max_drawdown,
        calmar=calmar,
        tail_risk=tr,
    )


# ---------------------------------------------------------------------------
# Turnover-adjusted IR
# ---------------------------------------------------------------------------


def turnover_adjusted_ir(
    mean_ic: float,
    ic_autocorr_lag1: float,
    rebalance_freq: int = 5,
    total_periods: int = 244,
) -> float:
    """
    Turnover-adjusted IR correcting the Fundamental Law for AR(1) IC autocorrelation.

    Uses the exact AR(1) long-run-variance effective breadth over rebalance intervals:

    ``IR_adj = IC * sqrt(BR_effective)``

    where ``BR = total_periods / rebalance_freq``, ``rho_T = rho ** rebalance_freq``,
    and ``BR_effective = BR * (1 - rho_T) / (1 + rho_T)`` (bounded cleanly on
    extreme negative serial correlation to prevent artificial breadth explosion).

    Args:
        mean_ic: Mean IC (IC1).
        ic_autocorr_lag1: IC autocorrelation at lag 1.
        rebalance_freq: Rebalancing frequency in days.
        total_periods: Total number of periods per year.

    Returns:
        Turnover-adjusted information ratio.

    """
    if rebalance_freq <= 0 or total_periods <= 0:
        return 0.0
    br = total_periods / float(rebalance_freq)
    rho = max(-0.99, min(0.99, float(ic_autocorr_lag1)))
    # AR(1) serial-correlation effective breadth over rebalance intervals:
    # positive autocorrelation strictly reduces independent breadth.
    rho_step = rho**rebalance_freq
    eff_mult = min(2.0, (1.0 - rho_step) / (1.0 + rho_step))
    br_effective = br * eff_mult
    if br_effective <= 0:
        return 0.0
    return mean_ic * math.sqrt(br_effective)


# ---------------------------------------------------------------------------
# Turnover
# ---------------------------------------------------------------------------


def turnover(
    current_weights: pl.DataFrame,
    previous_weights: pl.DataFrame,
    *,
    entity_col: str = "instrument_id",
    weight_col: str = "weight",
    date_col: str = "trade_date",
) -> pl.DataFrame:
    """
    Compute one-way and two-way portfolio turnover.

    Two-way turnover = ``0.5 * sum(|w_t - w_{t-1}|)``.
    One-way turnover = ``min(buys, sells)`` where buys and sells are the
    positive and negative parts of ``w_t - w_{t-1}``.

    Args:
        current_weights: ``pl.DataFrame[date, entity, weight]`` for period *t*.
        previous_weights: ``pl.DataFrame[date, entity, weight]`` for period
            *t-1*.
        entity_col: Name of the entity column.
        weight_col: Name of the weight column.
        date_col: Name of the date column.

    Returns:
        ``pl.DataFrame[date, turnover_two_way, turnover_one_way]``.

    """
    joined = current_weights.join(
        previous_weights,
        on=[date_col, entity_col],
        how="full",
        coalesce=True,
        suffix="_prev",
    ).with_columns(
        pl.col(weight_col).fill_null(0.0),
        pl.col(f"{weight_col}_prev").fill_null(0.0),
    )
    diff_col = pl.col(weight_col) - pl.col(f"{weight_col}_prev")
    result = (
        joined.with_columns(diff=diff_col)
        .group_by(date_col)
        .agg(
            turnover_two_way=0.5 * pl.col("diff").abs().sum(),
            buys=pl.col("diff").filter(pl.col("diff") > 0).sum(),
            sells=pl.col("diff").filter(pl.col("diff") < 0).abs().sum(),
        )
        .with_columns(
            turnover_one_way=pl.min_horizontal("buys", "sells"),
        )
        .drop("buys", "sells")
        .sort(date_col)
    )
    return result


# ---------------------------------------------------------------------------
# Net returns
# ---------------------------------------------------------------------------


def net_returns(
    gross_return: float,
    avg_turnover: float,
    cost_bps: float = 20.0,
) -> float:
    """
    Net return after transaction costs.

    ``net = gross - avg_turnover * cost_bps / 10000``

    Args:
        gross_return: Annualised gross return.
        avg_turnover: Average two-way turnover.
        cost_bps: Transaction cost in basis points.

    Returns:
        Net return after costs.

    """
    return gross_return - avg_turnover * cost_bps / 10000.0
