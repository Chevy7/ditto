"""
Factor evaluation per-date series (IC, rolling IR, quantile, LS, monthly IC).

These derivations expose what the evaluator already computes internally
(``rank_ic`` per date, ``quantile_returns`` per date) before aggregation.
All functions are pure polars transformations over evaluation-grade frames.
"""

from __future__ import annotations

from dataclasses import dataclass

import polars as pl

from ditto_features.evaluation.input_identity import FactorEvaluationInput
from ditto_features.evaluation.sample import FactorEvaluationSample, GrossForwardReturns

__all__ = [
    "DEFAULT_ROLLING_IR_WINDOW",
    "FactorEvaluationSeries",
    "ls_nav_series",
    "monthly_ic",
    "quantile_nav_series",
    "rolling_ir_series",
]

DEFAULT_ROLLING_IR_WINDOW = 20
_MIN_ROLLING_WINDOW = 2


@dataclass(frozen=True, slots=True)
class FactorEvaluationSeries:
    """
    Per-date evaluation series sharing one trade-date axis.

    Attributes:
        period: Effective evaluation window ``(start, end)`` ISO dates.
        holding_period: Forward-return holding period (trading days).
        n_quantiles: Quantile group count.
        n_dates: Number of evaluation dates.
        ic: ``DataFrame[trade_date, ic]`` per-date Spearman rank IC.
        rolling_ir: ``DataFrame[trade_date, rolling_ir]``; null during warm-up.
        quantile_nav: ``DataFrame[trade_date, q_1..q_n]`` cumulative NAV per quantile.
        ls_nav: ``DataFrame[trade_date, ls_nav]`` cumulative long-short NAV.
        monthly_ic: ``DataFrame[year, month, mean_ic, days]``.

    """

    factor_id: str
    factor_version: int
    period: tuple[str, str]
    holding_period: int
    n_quantiles: int
    n_dates: int
    ic: pl.DataFrame
    rolling_ir: pl.DataFrame
    quantile_nav: pl.DataFrame
    ls_nav: pl.DataFrame
    monthly_ic: pl.DataFrame
    input_identity: FactorEvaluationInput | None = None
    quantile_returns: pl.DataFrame | None = None
    sample: FactorEvaluationSample | None = None
    gross_forward_returns: GrossForwardReturns | None = None


def rolling_ir_series(
    ic_df: pl.DataFrame,
    *,
    window: int = DEFAULT_ROLLING_IR_WINDOW,
) -> pl.DataFrame:
    """Rolling mean(IC) / std(IC) over ``window`` dates; warm-up rows are null."""
    if window < _MIN_ROLLING_WINDOW:
        msg = f"rolling IR window must be >= {_MIN_ROLLING_WINDOW}, got {window}"
        raise ValueError(msg)
    return (
        ic_df.sort("trade_date")
        .with_columns(
            rolling_ir=pl.col("ic").rolling_mean(window_size=window)
            / pl.col("ic").rolling_std(window_size=window),
        )
        .select("trade_date", "rolling_ir")
    )


def _wide_quantile_column(
    returns: pl.DataFrame, column: str, prefix: str
) -> pl.DataFrame:
    wide = returns.pivot(on="quantile", index="trade_date", values=column)
    return wide.rename(
        {name: f"{prefix}{name}" for name in wide.columns if name != "trade_date"}
    )


def gross_quantile_series(
    returns: pl.DataFrame, *, dates: pl.DataFrame, n_quantiles: int
) -> pl.DataFrame:
    """Align raw quantile means, member counts and QN − Q1 to every labeled session."""
    wide = _wide_quantile_column(returns, "mean_return", "q_")
    missing = [
        pl.lit(None, dtype=pl.Float64).alias(f"q_{quantile}")
        for quantile in range(1, n_quantiles + 1)
        if f"q_{quantile}" not in wide.columns
    ]
    # ``n_`` counts priced members, ``e_`` everyone assigned at the decision date.
    counts = _wide_quantile_column(returns, "count", "n_").join(
        _wide_quantile_column(returns, "expected_count", "e_"),
        on="trade_date",
        how="full",
        coalesce=True,
    )
    return (
        dates.join(
            wide.with_columns(missing),
            on="trade_date",
            how="left",
            maintain_order="left",
        )
        .join(counts, on="trade_date", how="left", maintain_order="left")
        .with_columns(
            (pl.col(f"q_{n_quantiles}") - pl.col("q_1")).alias("spread"),
            *(
                (
                    pl.col(name).fill_null(0) if name in counts.columns else pl.lit(0)
                ).alias(name)
                for name in (
                    f"{prefix}_{group}"
                    for prefix in ("n", "e")
                    for group in range(1, n_quantiles + 1)
                )
            ),
        )
    )


def quantile_nav_series(
    q_ret_df: pl.DataFrame,
    *,
    n_quantiles: int,
    holding_period: int = 1,
) -> pl.DataFrame:
    """Cumulative NAV (base 1.0) per quantile with holding-period normalization."""
    if holding_period < 1:
        msg = f"holding_period must be >= 1, got {holding_period}"
        raise ValueError(msg)
    wide = _wide_quantile_column(q_ret_df, "mean_return", "q_")
    columns = [f"q_{q}" for q in range(1, n_quantiles + 1)]
    divisor = float(holding_period)
    exprs: list[pl.Expr] = []
    for q in range(1, n_quantiles + 1):
        name = f"q_{q}"
        if name in wide.columns:
            exprs.append((1.0 + pl.col(name) / divisor).cum_prod().alias(name))
        else:
            exprs.append(pl.lit(None, dtype=pl.Float64).alias(name))
    return (
        wide.sort("trade_date")
        .with_columns(exprs)
        .with_columns(
            pl.col(column).fill_null(strategy="forward") for column in columns
        )
        .select(["trade_date", *columns])
    )


def ls_nav_series(
    q_ret_df: pl.DataFrame,
    *,
    top_quantile: int,
    bottom_quantile: int,
    holding_period: int = 1,
) -> pl.DataFrame:
    """Cumulative long-short NAV (base 1.0) from overlapping cohort daily spread."""
    if holding_period < 1:
        msg = f"holding_period must be >= 1, got {holding_period}"
        raise ValueError(msg)
    spread = (
        q_ret_df.filter(pl.col("quantile") == top_quantile)
        .select("trade_date", pl.col("mean_return").alias("top"))
        .join(
            q_ret_df.filter(pl.col("quantile") == bottom_quantile).select(
                "trade_date",
                pl.col("mean_return").alias("bottom"),
            ),
            on="trade_date",
            how="inner",
        )
        .sort("trade_date")
        .with_columns(spread=(pl.col("top") - pl.col("bottom")) / float(holding_period))
    )
    return spread.select(
        "trade_date",
        ls_nav=(1.0 + pl.col("spread")).cum_prod(),
    )


def monthly_ic(ic_df: pl.DataFrame) -> pl.DataFrame:
    """Mean IC and observation count per (year, month)."""
    return (
        ic_df.with_columns(
            year=pl.col("trade_date").cast(pl.String).str.slice(0, 4).cast(pl.Int32),
            month=pl.col("trade_date").cast(pl.String).str.slice(5, 2).cast(pl.Int32),
        )
        .group_by("year", "month")
        .agg(mean_ic=pl.col("ic").mean(), days=pl.col("ic").count())
        .sort("year", "month")
    )
