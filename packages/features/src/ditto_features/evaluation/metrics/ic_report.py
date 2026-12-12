"""IC report generation and advanced analysis."""

from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np
import polars as pl

from ditto_features.errors import EvaluationError
from ditto_features.evaluation.report import (
    ICSummary,
    RegimeICResult,
)

from ._math import (
    MIN_OBS_FOR_OLS,
    MIN_TRANSITIONS_FOR_MATRIX,
    two_sided_p_value,
)
from .ic_computation import ic_summary

__all__ = [
    "RegimeICOptions",
    "ic_momentum",
    "regime_adjusted_ic",
    "sub_period_ic",
]


# ---------------------------------------------------------------------------
# Sub-period IC analysis
# ---------------------------------------------------------------------------


def sub_period_ic(
    ic_df: pl.DataFrame,
    *,
    ic_col: str = "ic",
    date_col: str = "trade_date",
    freq: str = "year",
) -> dict[str, ICSummary]:
    """
    Sub-period IC summary for stability analysis.

    Split the IC series by year or quarter, compute :func:`ic_summary` for
    each sub-period.

    Args:
        ic_df: ``pl.DataFrame[date, ic]`` sorted by date.
        ic_col: Name of the IC column.
        date_col: Name of the date column.
        freq: ``"year"`` or ``"quarter"``.

    Returns:
        ``{period_label: ICSummary}`` mapping, e.g. ``{"2024": ...}``.

    """
    df = ic_df.select(pl.col(date_col), pl.col(ic_col)).drop_nulls()

    if freq == "year":
        df = df.with_columns(period=pl.col(date_col).dt.year().cast(pl.String))
    elif freq == "quarter":
        df = df.with_columns(
            period=(
                pl.col(date_col).dt.year().cast(pl.String)
                + "Q"
                + pl.col(date_col).dt.quarter().cast(pl.String)
            ),
        )
    else:
        raise EvaluationError(
            f"Unknown frequency: {freq!r}; use 'year' or 'quarter'",
            field="freq",
            value=freq,
            supported=("year", "quarter"),
        )

    results: dict[str, ICSummary] = {}
    for key, group_df in df.group_by("period"):
        period_label = str(key[0])
        sub_df = group_df.select(
            pl.col(date_col).alias("trade_date"),
            pl.col(ic_col).alias("ic"),
        )
        results[period_label] = ic_summary(sub_df)

    return results


# ---------------------------------------------------------------------------
# Regime-adjusted IC (EVAL-EV-5)
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class RegimeICOptions:
    """Optional column names and trailing window for ``regime_adjusted_ic``."""

    date_col: str = "trade_date"
    regime_col: str = "regime"
    vol_window: int = 20
    return_horizon: int = 1

    def __post_init__(self) -> None:
        """Validate causal horizon options."""
        if self.return_horizon < 1:
            raise EvaluationError(
                f"return_horizon must be >= 1, got {self.return_horizon}",
                field="return_horizon",
                value=self.return_horizon,
            )


def _resolve_labeled_regimes(
    clean: pl.DataFrame,
    *,
    regime_df: pl.DataFrame | None,
    market_returns: pl.DataFrame | None,
    market_return_col: str,
    has_inline_regime: bool,
    options: RegimeICOptions,
) -> pl.DataFrame:
    date_col = options.date_col
    regime_col = options.regime_col
    if regime_df is not None:
        if regime_col not in regime_df.columns or date_col not in regime_df.columns:
            raise EvaluationError(
                f"regime_df must contain columns {date_col!r} and {regime_col!r}",
                field="regime_df",
            )
        return (
            clean.drop(regime_col, strict=False)
            .join(
                regime_df.select(pl.col(date_col), pl.col(regime_col).cast(pl.String)),
                on=date_col,
                how="inner",
            )
            .drop_nulls(subset=[regime_col])
            .sort(date_col)
        )
    if has_inline_regime:
        return (
            clean.with_columns(pl.col(regime_col).cast(pl.String))
            .drop_nulls(subset=[regime_col])
            .sort(date_col)
        )
    if market_returns is not None:
        return _label_by_causal_market_volatility(
            clean,
            market_returns,
            market_return_col=market_return_col,
            options=options,
        )
    msg = (
        "regime_adjusted_ic requires an external regime source "
        + "(regime_df, market_returns, or a regime column on ic_df)"
    )
    raise EvaluationError(msg, field="regime_df")


def regime_adjusted_ic(
    ic_df: pl.DataFrame,
    *,
    regime_df: pl.DataFrame | None = None,
    market_returns: pl.DataFrame | None = None,
    market_return_col: str = "market_return",
    ic_col: str = "ic",
    n_regimes: int = 2,
    options: RegimeICOptions | None = None,
) -> RegimeICResult:
    """
    Compute regime-switching IC analysis using exogenous market/macro regimes.

    Splits IC observations strictly by an external regime classification:
    1. Explicit ``regime_df`` (``[date_col, regime_col]``) or an existing
       ``regime_col`` column on ``ic_df``; OR
    2. Exogenous ``market_returns`` (``[date_col, market_return_col]``) using
       causal trailing realized market volatility (``low_vol`` vs ``high_vol``
       against causal expanding median — never splitting on ``|IC|`` itself).
       When ``market_return_col`` resolves to ``"forward_return"``, returns
       are shifted by ``options.return_horizon`` sessions so only returns whose
       exit date is ``<= t`` enter date ``t``'s volatility window.

    Fails closed with :class:`EvaluationError` when non-empty ``ic_df`` is
    supplied without an external regime source.
    """
    _ = n_regimes
    opts = options or RegimeICOptions()
    date_col = opts.date_col
    regime_col = opts.regime_col
    select_cols = [pl.col(date_col), pl.col(ic_col)]
    has_inline_regime = regime_col in ic_df.columns
    if has_inline_regime:
        select_cols.append(pl.col(regime_col))

    clean = (
        ic_df.select(select_cols)
        .drop_nulls(subset=[ic_col])
        .filter(pl.col(ic_col).is_not_nan())
        .sort(date_col)
    )

    if clean.height == 0:
        return RegimeICResult(
            regimes={},
            regime_labels=[],
            transition_matrix={},
            ic_trend=0.0,
            ic_trend_p_value=1.0,
        )

    labeled = _resolve_labeled_regimes(
        clean,
        regime_df=regime_df,
        market_returns=market_returns,
        market_return_col=market_return_col,
        has_inline_regime=has_inline_regime,
        options=opts,
    )

    if labeled.height == 0:
        return RegimeICResult(
            regimes={},
            regime_labels=[],
            transition_matrix={},
            ic_trend=0.0,
            ic_trend_p_value=1.0,
        )

    regime_labels: list[tuple[str, str]] = [
        (str(row[date_col]), str(row[regime_col]))
        for row in labeled.iter_rows(named=True)
    ]

    regimes: dict[str, ICSummary] = {}
    unique_regimes = sorted({label for _, label in regime_labels})
    for regime_name in unique_regimes:
        subset = labeled.filter(pl.col(regime_col) == regime_name)
        if subset.height > 0:
            regimes[regime_name] = ic_summary(subset, ic_col=ic_col, date_col=date_col)

    transition_matrix = _build_transition_matrix(regime_labels)
    ic_trend, ic_trend_p_value = ic_momentum(clean, ic_col=ic_col, date_col=date_col)

    return RegimeICResult(
        regimes=regimes,
        regime_labels=regime_labels,
        transition_matrix=transition_matrix,
        ic_trend=ic_trend,
        ic_trend_p_value=ic_trend_p_value,
    )


def _label_by_causal_market_volatility(
    clean: pl.DataFrame,
    market_returns: pl.DataFrame,
    *,
    market_return_col: str,
    options: RegimeICOptions,
) -> pl.DataFrame:
    """Assign causal trailing realized market volatility regimes (no look-ahead)."""
    date_col = options.date_col
    regime_col = options.regime_col
    vol_window = options.vol_window
    return_horizon = options.return_horizon
    ret_col = market_return_col
    if ret_col not in market_returns.columns:
        if "forward_return" in market_returns.columns:
            ret_col = "forward_return"
        elif "return" in market_returns.columns:
            ret_col = "return"
        else:
            raise EvaluationError(
                f"market_returns missing column {market_return_col!r}",
                field="market_returns",
            )

    mkt = (
        market_returns.select(pl.col(date_col), pl.col(ret_col).cast(pl.Float64))
        .drop_nulls()
        .filter(pl.col(ret_col).is_finite())
        .group_by(date_col)
        .agg(pl.col(ret_col).mean().alias("_mkt_ret"))
        .sort(date_col)
    )
    if ret_col == "forward_return":
        # Forward returns indexed at date s realize on s + return_horizon.
        # Shift along the sorted date spine so date t only consumes returns
        # whose exit date is <= t (zero look-ahead into prices > t).
        date_spine = (
            pl.concat(
                [
                    clean.select(pl.col(date_col)),
                    market_returns.select(pl.col(date_col)),
                ]
            )
            .drop_nulls()
            .unique()
            .sort(date_col)
        )
        mkt = (
            date_spine.join(mkt, on=date_col, how="left")
            .sort(date_col)
            .with_columns(pl.col("_mkt_ret").shift(return_horizon))
            .drop_nulls("_mkt_ret")
        )
    if mkt.is_empty():
        return clean.head(0).with_columns(pl.lit("", dtype=pl.String).alias(regime_col))

    # Do not cap window_size by mkt.height: doing so would couple earlier rows
    # to the total length of future observations.
    window = max(2, vol_window)
    vols = (
        mkt.with_columns(
            pl.col("_mkt_ret")
            .rolling_std(window_size=window, min_samples=2)
            .fill_null(pl.col("_mkt_ret").abs())
            .alias("_mkt_vol")
        )
        .select(date_col, "_mkt_vol")
        .to_dicts()
    )

    # Strictly causal expanding median threshold so future volatility never leaks.
    seen_vols: list[float] = []
    regime_rows: list[tuple[object, str]] = []
    for row in vols:
        v = float(row["_mkt_vol"]) if row["_mkt_vol"] is not None else 0.0
        seen_vols.append(v)
        median_so_far = float(np.median(seen_vols))
        label = "low_vol" if v <= median_so_far else "high_vol"
        regime_rows.append((row[date_col], label))

    reg_df = pl.DataFrame(
        {
            date_col: [r[0] for r in regime_rows],
            regime_col: [r[1] for r in regime_rows],
        },
        schema={date_col: mkt.schema[date_col], regime_col: pl.String},
    )
    return (
        clean.drop(regime_col, strict=False)
        .join(reg_df, on=date_col, how="inner")
        .sort(date_col)
    )


def _build_transition_matrix(
    labels: list[tuple[str, str]],
) -> dict[str, dict[str, float]]:
    """
    Build Markov transition matrix from consecutive regime labels.

    Args:
        labels: ``[(date_str, regime_name), ...]`` ordered by date.

    Returns:
        ``{from_regime: {to_regime: probability}}``.

    """
    if len(labels) < MIN_TRANSITIONS_FOR_MATRIX:
        return {}

    transitions: dict[tuple[str, str], int] = {}
    for i in range(1, len(labels)):
        from_r = labels[i - 1][1]
        to_r = labels[i][1]
        key = (from_r, to_r)
        transitions[key] = transitions.get(key, 0) + 1

    # Count outgoing transitions per regime
    from_counts: dict[str, int] = {}
    for (from_r, _to_r), count in transitions.items():
        from_counts[from_r] = from_counts.get(from_r, 0) + count

    # Build probability matrix
    result: dict[str, dict[str, float]] = {}
    all_regimes = sorted({r for _, r in labels})
    for from_r in all_regimes:
        result[from_r] = {}
        total = from_counts.get(from_r, 0)
        for to_r in all_regimes:
            count = transitions.get((from_r, to_r), 0)
            result[from_r][to_r] = count / total if total > 0 else 0.0

    return result


# ---------------------------------------------------------------------------
# IC momentum / trend (EVAL-EV-10)
# ---------------------------------------------------------------------------


def ic_momentum(
    ic_df: pl.DataFrame,
    *,
    window: int = 60,
    ic_col: str = "ic",
    date_col: str = "trade_date",
) -> tuple[float, float]:
    """
    Estimate IC trend via simple OLS on the last *window* IC values.

    Fits ``ic_t = alpha + beta * t`` and returns ``(beta, p_value)`` where
    *p_value* tests ``beta != 0``.

    For small samples (n <= 30), returns ``(0.0, 1.0)`` to avoid unreliable
    estimates.

    Args:
        ic_df: ``pl.DataFrame[date, ic]``.
        window: Number of trailing IC values to use.
        ic_col: Name of the IC column.
        date_col: Name of the date column.

    Returns:
        ``(trend_slope, p_value)``.

    """
    clean = (
        ic_df.select(pl.col(date_col), pl.col(ic_col))
        .drop_nulls(subset=[ic_col])
        .filter(pl.col(ic_col).is_not_nan())
        .sort(date_col)
        .tail(window)
    )

    n = clean.height
    if n <= MIN_OBS_FOR_OLS:
        return 0.0, 1.0

    ic_vals = clean.select(pl.col(ic_col)).to_series().to_numpy()
    t_vals = np.arange(n, dtype=np.float64)

    # OLS: beta = cov(t, ic) / var(t)
    t_mean = t_vals.mean()
    ic_mean = ic_vals.mean()
    cov_ti = np.sum((t_vals - t_mean) * (ic_vals - ic_mean)) / n
    var_t = np.sum((t_vals - t_mean) ** 2) / n

    if var_t == 0.0:
        return 0.0, 1.0

    beta = cov_ti / var_t
    residuals = ic_vals - (ic_mean + beta * (t_vals - t_mean))
    _ols_params = 2  # intercept + slope
    residual_var = np.sum(residuals**2) / (n - _ols_params) if n > _ols_params else 1.0

    # Standard error of beta
    se_beta = math.sqrt(residual_var / (n * var_t)) if residual_var > 0 else 0.0

    if se_beta == 0.0:
        return float(beta), 0.0 if beta != 0.0 else 1.0

    t_stat = beta / se_beta
    p_value = two_sided_p_value(t_stat, n - 2)

    return float(beta), float(p_value)
