"""Pure-Polars A-share practical factor diagnostics, correlation, and combiner."""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal

import numpy as np
import polars as pl

from ditto_features.errors import EvaluationError
from ditto_features.evaluation.metrics._math import EvaluationColumns
from ditto_features.evaluation.metrics.fama_macbeth import fama_macbeth
from ditto_features.evaluation.metrics.orthogonalization import orthogonalize

__all__ = [
    "TRADING_DAYS_PER_YEAR",
    "AnnualICRow",
    "CombineMethod",
    "CrossSectionEntry",
    "DeviationBarItem",
    "DropOneContribution",
    "FactorCombinationResult",
    "FactorCorrelationMatrix",
    "FamaMacBethSummary",
    "HorizonDecayPoint",
    "MonthlyICPoint",
    "PracticalDiagnosticsConfig",
    "PracticalFactorDiagnostics",
    "QuantilePerformance",
    "RankAutocorrPoint",
    "RegimeICPoint",
    "RollingIRPoint",
    "RollingRidgeConfig",
    "RollingRidgeFold",
    "combine_factors_with_drop_one",
    "combine_factors_with_rolling_ridge",
    "compute_factor_correlation_matrix",
    "compute_practical_factor_diagnostics",
]

TRADING_DAYS_PER_YEAR = 244

type CombineMethod = Literal[
    "equal_weight",
    "icir_weighted",
    "sequential_orthogonalize",
    "rolling_ridge",
]

_DEFAULT_RIDGE_ALPHAS: tuple[float, ...] = (0.1, 1.0, 10.0, 100.0)
_DEFAULT_RIDGE_TRAIN_WINDOW = 60
_DEFAULT_RIDGE_REBALANCE_STEP = 20
_MIN_RIDGE_TRAIN_DATES = 15
_MIN_INNER_TRAIN_DATES = 3
_MIN_INNER_VAL_DATES = 2

_MIN_CROSS_SECTION_DEFAULT = 5
_MIN_PAIR_SAMPLES = 2
_MIN_QUANTILES = 2
_MIN_COMBINE_FACTORS = 2
_MAX_COMBINE_FACTORS = 6
_MCAP_BUCKETS = 5
_ZERO_TOL = 1e-12
_BULL_THRESHOLD = 0.05
_BEAR_THRESHOLD = -0.05
_LARGE_PANEL_ROW_THRESHOLD = 500_000


@dataclass(frozen=True, slots=True)
class PracticalDiagnosticsConfig:
    """Configuration for A-share practical factor diagnostics."""

    holding_period: int = 5
    n_quantiles: int = 5
    rolling_ir_window: int = 60
    cost_bps_one_way: float = 15.0
    decay_horizons: tuple[int, ...] = (1, 5, 10, 20)
    autocorr_lags: tuple[int, ...] = (1, 5, 10, 20)
    top_k: int = 20
    min_cross_section: int = _MIN_CROSS_SECTION_DEFAULT
    regime_dimension: str | None = None
    regime_fallback_reason: str | None = None


@dataclass(frozen=True, slots=True)
class QuantilePerformance:
    """Performance summary for one factor quantile (Q1..QN)."""

    quantile: int
    annual_return: float
    mean_period_return: float
    avg_count: float


@dataclass(frozen=True, slots=True)
class HorizonDecayPoint:
    """IC and pure long-only excess across forward holding horizons."""

    horizon: int
    mean_ic: float
    ic_ir: float
    long_only_excess_annual: float


@dataclass(frozen=True, slots=True)
class RankAutocorrPoint:
    """Cross-sectional signal rank autocorrelation at a given lag."""

    lag: int
    autocorr: float


@dataclass(frozen=True, slots=True)
class RegimeICPoint:
    """Factor IC and long-only excess segmented by market/macro regime."""

    regime: str
    mean_ic: float
    ic_ir: float
    long_only_excess_annual: float
    days: int


@dataclass(frozen=True, slots=True)
class MonthlyICPoint:
    """Calendar month average IC cell."""

    year: int
    month: int
    mean_ic: float
    days: int


@dataclass(frozen=True, slots=True)
class RollingIRPoint:
    """Single point on the daily IC / rolling IR curve."""

    trade_date: str
    ic: float | None
    rolling_ir: float | None


@dataclass(frozen=True, slots=True)
class CrossSectionEntry:
    """Single security in the latest cross-section Top-K / Bottom-K table."""

    instrument_id: int
    ts_code: str
    name: str
    industry: str
    factor_value: float
    close: float | None
    circ_mv: float | None
    pct_change: float | None


@dataclass(frozen=True, slots=True)
class DeviationBarItem:
    """Top-K weight minus universe weight deviation item."""

    label: str
    top_weight: float
    universe_weight: float
    deviation: float


@dataclass(frozen=True, slots=True)
class FamaMacBethSummary:
    """Fama-MacBeth cross-sectional regression summary with Newey-West HAC t-stat."""

    mean_slope: float
    nw_t_stat: float
    p_value: float
    periods: int
    nw_lags: int = 0
    r_squared_avg: float = 0.0


@dataclass(frozen=True, slots=True)
class AnnualICRow:
    """Year-by-year factor IC, ICIR, and hit rate stability row."""

    year: int
    mean_ic: float
    ic_ir: float
    hit_rate: float
    days: int


@dataclass(frozen=True, slots=True)
class PracticalFactorDiagnostics:
    """Complete A-share practical factor diagnostics output."""

    n_dates: int
    avg_cross_section: float
    mean_rank_ic: float
    ic_std: float
    ic_ir: float
    ic_t_stat: float
    ic_win_rate: float
    mean_pearson_ic: float
    long_only_top_annual_return: float
    long_only_excess_annual: float
    long_only_net_excess_annual: float
    long_only_excess_sharpe: float
    avg_top_turnover: float
    monotonicity: float
    quantiles: tuple[QuantilePerformance, ...]
    dates: tuple[str, ...]
    ic_series: tuple[RollingIRPoint, ...]
    monthly_ic: tuple[MonthlyICPoint, ...]
    quantile_nav: dict[int, tuple[float | None, ...]]
    long_only_excess_nav: tuple[float | None, ...]
    long_only_net_excess_nav: tuple[float | None, ...]
    horizon_decay: tuple[HorizonDecayPoint, ...]
    rank_autocorrelation: tuple[RankAutocorrPoint, ...]
    regime_ic: tuple[RegimeICPoint, ...]
    latest_date: str | None
    top_holdings: tuple[CrossSectionEntry, ...]
    bottom_holdings: tuple[CrossSectionEntry, ...]
    industry_deviations: tuple[DeviationBarItem, ...]
    mcap_deviations: tuple[DeviationBarItem, ...]
    fama_macbeth: FamaMacBethSummary | None = None
    annual_ic_matrix: tuple[AnnualICRow, ...] = ()
    regime_source: Literal["macro_quadrant", "return_20d_fallback"] = (
        "return_20d_fallback"
    )
    regime_dimension: str | None = None
    regime_fallback_reason: str | None = None


@dataclass(frozen=True, slots=True)
class FactorCorrelationMatrix:
    """Cross-sectional average Spearman correlation matrix across factors."""

    factor_names: tuple[str, ...]
    matrix: tuple[tuple[float, ...], ...]
    n_dates: int


@dataclass(frozen=True, slots=True)
class DropOneContribution:
    """Marginal contribution of a single factor via exact Drop-One ablation."""

    factor_name: str
    weight: float
    full_ic: float
    without_ic: float
    delta_ic: float
    full_ir: float
    without_ir: float
    delta_ir: float
    full_long_only_excess: float
    without_long_only_excess: float
    delta_long_only_excess: float


@dataclass(frozen=True, slots=True)
class RollingRidgeConfig:
    """Hyperparameters for walk-forward causal L2 Ridge combination."""

    train_window: int = _DEFAULT_RIDGE_TRAIN_WINDOW
    rebalance_step: int = _DEFAULT_RIDGE_REBALANCE_STEP
    alphas: tuple[float, ...] = _DEFAULT_RIDGE_ALPHAS
    purge_days: int | None = None


@dataclass(frozen=True, slots=True)
class RollingRidgeFold:
    """Single causal walk-forward Ridge fold regularization and factor weights."""

    effective_date: str
    train_start_date: str
    train_end_date: str
    alpha: float
    weights: dict[str, float]


@dataclass(frozen=True, slots=True)
class FactorCombinationResult:
    """Result of multi-factor combination with exact Drop-One attribution."""

    method: CombineMethod
    factor_names: tuple[str, ...]
    weights: dict[str, float]
    composite_ic: float
    composite_ir: float
    composite_long_only_excess: float
    n_dates: int
    drop_one: tuple[DropOneContribution, ...]
    composite_frame: pl.DataFrame
    rolling_weights: tuple[RollingRidgeFold, ...] = ()


def _safe_float(val: object, default: float = 0.0) -> float:
    if val is None or isinstance(val, bool):
        return default
    if isinstance(val, int | float):
        out = float(val)
        return out if math.isfinite(out) else default
    return default


def _spearman_corr_list(xs: Sequence[float], ys: Sequence[float]) -> float:
    if len(xs) < _MIN_PAIR_SAMPLES or len(xs) != len(ys):
        return 0.0
    a = np.asarray(xs, dtype=np.float64)
    b = np.asarray(ys, dtype=np.float64)
    ra = np.argsort(np.argsort(a)).astype(np.float64)
    rb = np.argsort(np.argsort(b)).astype(np.float64)
    ra -= ra.mean()
    rb -= rb.mean()
    denom = float(np.linalg.norm(ra) * np.linalg.norm(rb))
    if denom <= _ZERO_TOL:
        return 0.0
    return float(np.dot(ra, rb) / denom)


def _compute_daily_ic_and_top_excess(
    frame: pl.DataFrame,
    *,
    factor_col: str,
    return_col: str,
    n_quantiles: int,
    min_cross_section: int,
    holding_period: int,
    benchmark_returns: pl.DataFrame | None = None,
) -> tuple[pl.DataFrame, float, float, float]:
    """Compute daily Rank IC, ICIR, and annualized pure long-only top excess."""
    valid = (
        frame.select(
            "trade_date",
            "instrument_id",
            pl.col(factor_col).cast(pl.Float64, strict=False).alias("_f"),
            pl.col(return_col).cast(pl.Float64, strict=False).alias("_r"),
        )
        .filter(pl.col("_f").is_finite() & pl.col("_r").is_finite())
        .with_columns(pl.len().over("trade_date").alias("_cnt"))
        .filter(pl.col("_cnt") >= min_cross_section)
    )
    if valid.is_empty():
        empty = pl.DataFrame(
            schema={
                "trade_date": frame.schema.get("trade_date", pl.Date),
                "rank_ic": pl.Float64,
                "pearson_ic": pl.Float64,
                "top_ret": pl.Float64,
                "univ_ret": pl.Float64,
                "n_obs": pl.UInt32,
            }
        )
        return empty, 0.0, 0.0, 0.0

    ranked = valid.with_columns(
        pl.col("_f").rank(method="average").over("trade_date").alias("_rf"),
        pl.col("_r").rank(method="average").over("trade_date").alias("_rr"),
        (
            (
                (pl.col("_f").rank(method="average").over("trade_date") - 1.0)
                * float(n_quantiles)
                / pl.col("_cnt").cast(pl.Float64)
            )
            .floor()
            .cast(pl.Int64)
            .clip(0, n_quantiles - 1)
            + 1
        ).alias("_q"),
    )
    daily = (
        ranked.group_by("trade_date")
        .agg(
            pl.corr("_rf", "_rr").alias("rank_ic"),
            pl.corr("_f", "_r").alias("pearson_ic"),
            pl.col("_r").filter(pl.col("_q") == n_quantiles).mean().alias("top_ret"),
            pl.col("_r").mean().alias("univ_ret"),
            pl.len().alias("n_obs"),
        )
        .sort("trade_date")
    )
    if benchmark_returns is not None and not benchmark_returns.is_empty():
        bench = benchmark_returns.select(
            "trade_date",
            pl.col("benchmark_return").cast(pl.Float64, strict=False).alias("_bench"),
        )
        daily = daily.join(bench, on="trade_date", how="left").with_columns(
            pl.coalesce(pl.col("_bench"), pl.col("univ_ret")).alias("_base_ret")
        )
    else:
        daily = daily.with_columns(pl.col("univ_ret").alias("_base_ret"))

    daily = daily.with_columns(
        (pl.col("top_ret") - pl.col("_base_ret")).alias("excess_ret")
    )
    ic_vals = daily.filter(pl.col("rank_ic").is_finite())["rank_ic"]
    mean_ic = _safe_float(ic_vals.mean()) if len(ic_vals) > 0 else 0.0
    std_ic = _safe_float(ic_vals.std(ddof=1)) if len(ic_vals) > 1 else 0.0
    eff_periods = float(TRADING_DAYS_PER_YEAR) / float(max(1, holding_period))
    ic_ir = (mean_ic / std_ic) * math.sqrt(eff_periods) if std_ic > _ZERO_TOL else 0.0
    ex_vals = daily.filter(pl.col("excess_ret").is_finite())["excess_ret"]
    excess_annual = (
        _safe_float(ex_vals.mean()) * eff_periods if len(ex_vals) > 0 else 0.0
    )
    return daily, mean_ic, ic_ir, excess_annual


def _compute_top_quantile_turnover(
    ranked_top: pl.DataFrame,
    *,
    holding_period: int,
) -> pl.DataFrame:
    """Compute real one-way Top-quantile turnover across rebalance steps in Polars."""
    if ranked_top.is_empty():
        return pl.DataFrame(
            schema={
                "trade_date": ranked_top.schema.get("trade_date", pl.Date),
                "top_turnover": pl.Float64,
            }
        )
    step = max(1, holding_period)
    counts = (
        ranked_top.group_by("trade_date")
        .agg(pl.len().cast(pl.Float64).alias("_curr_cnt"))
        .sort("trade_date")
        .with_row_index("_didx")
        .with_columns(pl.col("_curr_cnt").shift(step).alias("_prev_cnt"))
    )
    indexed = ranked_top.join(
        counts.select("trade_date", "_didx"), on="trade_date", how="inner"
    ).select("_didx", "instrument_id")
    shifted = indexed.select((pl.col("_didx") + step).alias("_didx"), "instrument_id")
    overlaps = (
        indexed.join(shifted, on=["_didx", "instrument_id"], how="inner")
        .group_by("_didx")
        .agg(pl.len().cast(pl.Float64).alias("_overlap"))
    )
    joined = counts.join(overlaps, on="_didx", how="left").with_columns(
        pl.col("_overlap").fill_null(0.0)
    )
    w_curr = 1.0 / pl.col("_curr_cnt")
    w_prev = 1.0 / pl.col("_prev_cnt")
    stay_diff = pl.col("_overlap") * (w_curr - w_prev).abs()
    added = (pl.col("_curr_cnt") - pl.col("_overlap")) * w_curr
    removed = (pl.col("_prev_cnt") - pl.col("_overlap")) * w_prev
    return joined.select(
        "trade_date",
        pl.when(
            pl.col("_prev_cnt").is_not_null()
            & (pl.col("_curr_cnt") > 0)
            & (pl.col("_prev_cnt") > 0)
        )
        .then(0.5 * (stay_diff + added + removed))
        .otherwise(0.0)
        .alias("top_turnover"),
    )


def _derive_default_regimes(daily: pl.DataFrame) -> pl.DataFrame:
    """Derive causal market regimes (bull/sideways/bear) from backward 1d returns."""
    if daily.is_empty():
        return pl.DataFrame(
            schema={
                "trade_date": daily.schema.get("trade_date", pl.Date),
                "regime": pl.String,
            }
        )
    ret_col = "mkt_ret_1d" if "mkt_ret_1d" in daily.columns else "univ_ret"
    # Strictly causal trailing 20-day compounded backward market return ([T-19, T]).
    return (
        daily.select("trade_date", ret_col)
        .sort("trade_date")
        .with_columns(
            (
                (1.0 + pl.col(ret_col).fill_null(0.0).clip(-0.99, 10.0))
                .log()
                .rolling_sum(window_size=20, min_samples=1)
                .exp()
                - 1.0
            ).alias("_mkt_trend")
        )
        .with_columns(
            pl.when(pl.col("_mkt_trend") >= _BULL_THRESHOLD)
            .then(pl.lit("bull"))
            .when(pl.col("_mkt_trend") <= _BEAR_THRESHOLD)
            .then(pl.lit("bear"))
            .otherwise(pl.lit("sideways"))
            .alias("regime")
        )
        .select("trade_date", "regime")
    )


def _compute_latest_cross_section(
    panel: pl.DataFrame,
    *,
    factor_col: str,
    top_k: int,
) -> tuple[
    str | None,
    tuple[CrossSectionEntry, ...],
    tuple[CrossSectionEntry, ...],
    tuple[DeviationBarItem, ...],
    tuple[DeviationBarItem, ...],
]:
    """Extract latest date Top-K / Bottom-K stocks and industry/mcap deviation bars."""
    if panel.is_empty() or factor_col not in panel.columns:
        return None, (), (), (), ()
    valid = panel.filter(pl.col(factor_col).cast(pl.Float64, strict=False).is_finite())
    if valid.is_empty():
        return None, (), (), (), ()

    latest_date_val = valid["trade_date"].max()
    latest = valid.filter(pl.col("trade_date") == latest_date_val).sort(
        [factor_col, "instrument_id"], descending=[True, False]
    )
    latest_date_str = str(latest_date_val)
    total_n = latest.height
    if total_n == 0:
        return latest_date_str, (), (), (), ()

    def _row_to_entry(row: dict[str, object]) -> CrossSectionEntry:
        close_val = row.get("adj_close", row.get("close"))
        circ_mv_val = row.get("circ_mv")
        pct_val = row.get("pct_change")
        raw_iid = row["instrument_id"]
        return CrossSectionEntry(
            instrument_id=int(raw_iid) if isinstance(raw_iid, int | float) else 0,
            ts_code=str(row.get("ts_code") or row["instrument_id"]),
            name=str(row.get("name") or row.get("ts_code") or row["instrument_id"]),
            industry=str(row.get("industry") or "未分类"),
            factor_value=_safe_float(row.get(factor_col)),
            close=_safe_float(close_val) if close_val is not None else None,
            circ_mv=_safe_float(circ_mv_val) if circ_mv_val is not None else None,
            pct_change=_safe_float(pct_val) if pct_val is not None else None,
        )

    top_df = latest.head(top_k)
    bottom_df = latest.tail(top_k).reverse()
    top_entries = tuple(_row_to_entry(row) for row in top_df.to_dicts())
    bottom_entries = tuple(_row_to_entry(row) for row in bottom_df.to_dicts())

    # Industry weight deviations: Top-K vs universe
    ind_deviations: list[DeviationBarItem] = []
    if "industry" in latest.columns:
        u_ind = (
            latest.with_columns(
                pl.col("industry").cast(pl.String).fill_null("未分类").alias("_ind")
            )
            .group_by("_ind")
            .len()
            .with_columns((pl.col("len") / float(total_n)).alias("u_w"))
        )
        t_ind = (
            top_df.with_columns(
                pl.col("industry").cast(pl.String).fill_null("未分类").alias("_ind")
            )
            .group_by("_ind")
            .len()
            .with_columns((pl.col("len") / float(max(1, top_df.height))).alias("t_w"))
        )
        merged_ind = (
            u_ind.join(t_ind, on="_ind", how="full", coalesce=True)
            .with_columns(
                pl.col("u_w").fill_null(0.0),
                pl.col("t_w").fill_null(0.0),
            )
            .with_columns((pl.col("t_w") - pl.col("u_w")).alias("dev"))
            .sort(pl.col("dev").abs(), descending=True)
            .head(12)
        )
        for row in merged_ind.to_dicts():
            ind_deviations.append(
                DeviationBarItem(
                    label=str(row["_ind"]),
                    top_weight=float(row["t_w"]),
                    universe_weight=float(row["u_w"]),
                    deviation=float(row["dev"]),
                )
            )

    # Market-cap quintile deviations: Top-K vs universe
    mcap_deviations: list[DeviationBarItem] = []
    if "circ_mv" in latest.columns:
        mcap_valid = latest.filter(
            pl.col("circ_mv").cast(pl.Float64, strict=False).is_finite()
            & (pl.col("circ_mv") > 0)
        )
        if mcap_valid.height >= _MCAP_BUCKETS:
            bucket_labels = ["微盘", "小盘", "中盘", "中大盘", "大盘"]
            mcap_n = mcap_valid.height
            mcap_bucketed = mcap_valid.with_columns(
                (
                    (
                        (pl.col("circ_mv").rank(method="average") - 1.0)
                        * 5.0
                        / float(mcap_n)
                    )
                    .floor()
                    .cast(pl.Int64)
                    .clip(0, 4)
                ).alias("_b")
            )
            top_ids = set(top_df["instrument_id"].to_list())
            mcap_top = mcap_bucketed.filter(
                pl.col("instrument_id").is_in(list(top_ids))
            )
            top_mcap_n = max(1, mcap_top.height)
            u_counts = dict(mcap_bucketed.group_by("_b").len().iter_rows())
            t_counts = dict(mcap_top.group_by("_b").len().iter_rows())
            for idx, label in enumerate(bucket_labels):
                uw = float(u_counts.get(idx, 0)) / float(mcap_n)
                tw = float(t_counts.get(idx, 0)) / float(top_mcap_n)
                mcap_deviations.append(
                    DeviationBarItem(
                        label=label,
                        top_weight=tw,
                        universe_weight=uw,
                        deviation=tw - uw,
                    )
                )

    return (
        latest_date_str,
        top_entries,
        bottom_entries,
        tuple(ind_deviations),
        tuple(mcap_deviations),
    )


def _empty_practical_diagnostics(
    latest_date: str | None,
    top_holdings: tuple[CrossSectionEntry, ...],
    bottom_holdings: tuple[CrossSectionEntry, ...],
    ind_devs: tuple[DeviationBarItem, ...],
    mcap_devs: tuple[DeviationBarItem, ...],
    *,
    regime_dimension: str | None = None,
    regime_fallback_reason: str | None = None,
) -> PracticalFactorDiagnostics:
    return PracticalFactorDiagnostics(
        n_dates=0,
        avg_cross_section=0.0,
        mean_rank_ic=0.0,
        ic_std=0.0,
        ic_ir=0.0,
        ic_t_stat=0.0,
        ic_win_rate=0.0,
        mean_pearson_ic=0.0,
        long_only_top_annual_return=0.0,
        long_only_excess_annual=0.0,
        long_only_net_excess_annual=0.0,
        long_only_excess_sharpe=0.0,
        avg_top_turnover=0.0,
        monotonicity=0.0,
        quantiles=(),
        dates=(),
        ic_series=(),
        monthly_ic=(),
        quantile_nav={},
        long_only_excess_nav=(),
        long_only_net_excess_nav=(),
        horizon_decay=(),
        rank_autocorrelation=(),
        regime_ic=(),
        latest_date=latest_date,
        top_holdings=top_holdings,
        bottom_holdings=bottom_holdings,
        industry_deviations=ind_devs,
        mcap_deviations=mcap_devs,
        fama_macbeth=None,
        annual_ic_matrix=(),
        regime_source="return_20d_fallback",
        regime_dimension=regime_dimension,
        regime_fallback_reason=regime_fallback_reason,
    )


def _build_ic_and_monthly(
    daily: pl.DataFrame,
    *,
    rolling_ir_window: int,
    eff_periods: float,
) -> tuple[tuple[str, ...], tuple[RollingIRPoint, ...], tuple[MonthlyICPoint, ...]]:
    roll_w = min(rolling_ir_window, max(2, daily.height))
    daily_with_roll = daily.with_columns(
        (
            pl.col("rank_ic").rolling_mean(window_size=roll_w, min_samples=2)
            / pl.col("rank_ic").rolling_std(window_size=roll_w, min_samples=2)
            * math.sqrt(eff_periods)
        ).alias("rolling_ir")
    )
    dates_tuple = tuple(str(d) for d in daily_with_roll["trade_date"].to_list())
    ic_series = tuple(
        RollingIRPoint(
            trade_date=str(row["trade_date"]),
            ic=(
                float(row["rank_ic"])
                if row["rank_ic"] is not None and math.isfinite(float(row["rank_ic"]))
                else None
            ),
            rolling_ir=(
                float(row["rolling_ir"])
                if row["rolling_ir"] is not None
                and math.isfinite(float(row["rolling_ir"]))
                else None
            ),
        )
        for row in daily_with_roll.select(
            "trade_date", "rank_ic", "rolling_ir"
        ).to_dicts()
    )
    monthly_df = (
        daily.with_columns(
            pl.col("trade_date").dt.year().alias("year"),
            pl.col("trade_date").dt.month().alias("month"),
        )
        .filter(pl.col("rank_ic").is_finite())
        .group_by(["year", "month"])
        .agg(pl.col("rank_ic").mean().alias("mean_ic"), pl.len().alias("days"))
        .sort(["year", "month"])
    )
    monthly_ic = tuple(
        MonthlyICPoint(
            year=int(r["year"]),
            month=int(r["month"]),
            mean_ic=_safe_float(r["mean_ic"]),
            days=int(r["days"]),
        )
        for r in monthly_df.to_dicts()
    )
    return dates_tuple, ic_series, monthly_ic


def _build_annual_ic_matrix(
    daily: pl.DataFrame,
    *,
    eff_periods: float,
) -> tuple[AnnualICRow, ...]:
    """Compute year-by-year Rank IC, ICIR, and hit rate stability matrix."""
    finite_daily = daily.filter(pl.col("rank_ic").is_finite()).with_columns(
        pl.col("trade_date").dt.year().alias("_year")
    )
    if finite_daily.is_empty():
        return ()
    rows: list[AnnualICRow] = []
    for part in finite_daily.sort(["_year", "trade_date"]).partition_by(
        "_year", maintain_order=True
    ):
        yr = int(part["_year"][0])
        ic_s = part["rank_ic"]
        days_n = part.height
        mean_ic = _safe_float(ic_s.mean())
        std_ic = _safe_float(ic_s.std(ddof=1)) if days_n > 1 else 0.0
        ic_ir = (
            (mean_ic / std_ic) * math.sqrt(eff_periods) if std_ic > _ZERO_TOL else 0.0
        )
        hit_rate = float((ic_s > 0).sum()) / float(days_n) if days_n > 0 else 0.0
        rows.append(
            AnnualICRow(
                year=yr,
                mean_ic=mean_ic,
                ic_ir=ic_ir,
                hit_rate=hit_rate,
                days=days_n,
            )
        )
    return tuple(rows)


def _compute_fama_macbeth_summary(
    enriched: pl.DataFrame,
    *,
    main_ret_col: str,
    holding_period: int,
    min_cross_section: int,
) -> FamaMacBethSummary | None:
    """Run cross-sectional Fama-MacBeth regression with Newey-West HAC t-stat."""
    fm_input = enriched.select(
        "trade_date",
        "instrument_id",
        pl.col("_f").cast(pl.Float64, strict=False).alias("_f"),
        pl.col(main_ret_col).cast(pl.Float64, strict=False).alias(main_ret_col),
    ).filter(pl.col("_f").is_finite() & pl.col(main_ret_col).is_finite())
    if fm_input.is_empty():
        return None

    n_dates = fm_input.select("trade_date").n_unique()
    auto_lags = int(4.0 * ((max(1, n_dates) / 100.0) ** (2.0 / 9.0)))
    nw_lags = max(1, holding_period - 1, auto_lags)
    factor_df = fm_input.select("trade_date", "instrument_id", "_f")
    return_df = fm_input.select("trade_date", "instrument_id", main_ret_col)
    res = fama_macbeth(
        factor_df,
        return_df,
        min_cross_section=min_cross_section,
        nw_lags=nw_lags,
        columns=EvaluationColumns(
            date="trade_date",
            entity="instrument_id",
            factor="_f",
            return_col=main_ret_col,
        ),
    )
    if res.n_periods == 0:
        return None
    return FamaMacBethSummary(
        mean_slope=res.factor_exposure,
        nw_t_stat=res.exposure_t_stat,
        p_value=res.exposure_p_value,
        periods=res.n_periods,
        nw_lags=min(nw_lags, max(0, res.n_periods - 1)),
        r_squared_avg=res.r_squared_avg,
    )


def _build_regime_points(
    daily: pl.DataFrame,
    regime_series: pl.DataFrame | None,
    eff_periods: float,
    *,
    fallback_reason: str | None = None,
) -> tuple[
    tuple[RegimeICPoint, ...],
    Literal["macro_quadrant", "return_20d_fallback"],
    str | None,
]:
    use_macro = regime_series is not None and not regime_series.is_empty()
    regime_joined = (
        daily.join(regime_series, on="trade_date", how="inner").filter(
            pl.col("rank_ic").is_finite()
        )
        if use_macro and regime_series is not None
        else pl.DataFrame()
    )
    if use_macro and not regime_joined.is_empty():
        source: Literal["macro_quadrant", "return_20d_fallback"] = "macro_quadrant"
        resolved_reason: str | None = None
    else:
        source = "return_20d_fallback"
        if fallback_reason is not None:
            resolved_reason = fallback_reason
        elif use_macro:
            resolved_reason = "macro_regime_no_date_overlap"
        else:
            resolved_reason = "macro_regime_series_not_supplied"
        regimes_df = _derive_default_regimes(daily)
        regime_joined = daily.join(regimes_df, on="trade_date", how="inner").filter(
            pl.col("rank_ic").is_finite()
        )
    if regime_joined.is_empty():
        return (), source, resolved_reason
    points: list[RegimeICPoint] = []
    for reg_name in (
        regime_joined.select("regime").unique(maintain_order=True)["regime"].to_list()
    ):
        sub = regime_joined.filter(pl.col("regime") == reg_name)
        r_mean = _safe_float(sub["rank_ic"].mean())
        r_std = _safe_float(sub["rank_ic"].std(ddof=1)) if sub.height > 1 else 0.0
        r_ir = (r_mean / r_std) * math.sqrt(eff_periods) if r_std > _ZERO_TOL else 0.0
        r_ex = _safe_float(sub["excess_ret"].mean()) * eff_periods
        points.append(
            RegimeICPoint(
                regime=str(reg_name),
                mean_ic=r_mean,
                ic_ir=r_ir,
                long_only_excess_annual=r_ex,
                days=sub.height,
            )
        )
    return tuple(points), source, resolved_reason


def _build_fused_enriched(
    panel: pl.DataFrame,
    *,
    factor_col: str,
    price_col: str,
    all_horizons: list[int],
    lags: tuple[int, ...],
    n_quantiles: int,
) -> pl.DataFrame:
    """Sort narrow columns if needed and compute fwd returns, single rank, & lags."""
    work_dtype = (
        pl.Float32 if panel.height >= _LARGE_PANEL_ROW_THRESHOLD else pl.Float64
    )
    select_cols: list[pl.Expr | str] = [
        "trade_date",
        "instrument_id",
        pl.col(factor_col).cast(pl.Float64, strict=False).alias("_f_raw"),
        pl.col(price_col).cast(pl.Float64, strict=False).alias("_p"),
    ]
    has_tradable_mask = "__tradable_mask__" in panel.columns
    if has_tradable_mask:
        select_cols.append(
            pl.col("__tradable_mask__")
            .cast(pl.Boolean, strict=False)
            .fill_null(False)
            .alias("_tradable")
        )
    narrow = panel.select(select_cols)
    iid = pl.col("instrument_id")
    td = pl.col("trade_date")
    is_sorted = bool(
        narrow.select(
            ((iid > iid.shift(1)) | ((iid == iid.shift(1)) & (td >= td.shift(1))))
            .fill_null(True)
            .all()
        ).item()
    )
    if not is_sorted:
        narrow = narrow.sort(["instrument_id", "trade_date"])

    pos_lags = sorted({lag for lag in lags if lag >= 1})
    factor_ok = (
        pl.col("_f_raw").is_finite() & pl.col("_tradable")
        if has_tradable_mask
        else pl.col("_f_raw").is_finite()
    )
    with_fwd = narrow.with_columns(
        pl.when(factor_ok)
        .then(pl.col("_f_raw").cast(work_dtype))
        .otherwise(None)
        .alias("_f"),
        pl.when(
            (iid == iid.shift(1))
            & pl.col("_p").is_finite()
            & pl.col("_p").shift(1).is_finite()
            & (pl.col("_p").shift(1) > 0)
        )
        .then((pl.col("_p") / pl.col("_p").shift(1) - 1.0).cast(work_dtype))
        .otherwise(None)
        .alias("_bwd_1d"),
        *[
            pl.when(
                (iid == iid.shift(-h))
                & pl.col("_p").is_finite()
                & pl.col("_p").shift(-h).is_finite()
                & (pl.col("_p") > 0)
            )
            .then((pl.col("_p").shift(-h) / pl.col("_p") - 1.0).cast(work_dtype))
            .otherwise(None)
            .alias(f"_fwd_{h}")
            for h in all_horizons
        ],
    ).drop([c for c in ("_f_raw", "_p", "_tradable") if c in narrow.columns])

    with_rank = with_fwd.with_columns(
        pl.col("_f")
        .rank(method="average")
        .over("trade_date")
        .cast(work_dtype)
        .alias("_rf"),
        pl.col("_f").count().over("trade_date").cast(work_dtype).alias("_fcnt"),
    )
    return with_rank.with_columns(
        (
            ((pl.col("_rf") - 1.0) * float(n_quantiles) / pl.col("_fcnt"))
            .floor()
            .cast(pl.Int8)
            .clip(0, n_quantiles - 1)
            + 1
        ).alias("_q"),
        *[
            pl.when(iid == iid.shift(lag))
            .then(pl.col("_rf").shift(lag))
            .otherwise(None)
            .alias(f"_lag_{lag}")
            for lag in pos_lags
        ],
    )


def _aggregate_fused_daily(
    enriched: pl.DataFrame,
    *,
    main_h: int,
    decay_horizons: tuple[int, ...],
    lags: tuple[int, ...],
    n_quantiles: int,
    min_cross_section: int,
    benchmark_returns: pl.DataFrame | None,
) -> tuple[pl.DataFrame, pl.DataFrame]:
    """Compute main IC, quantiles, horizon decay, & autocorr on date-sorted data."""
    by_date = enriched.sort("trade_date")
    main_col = f"_fwd_{main_h}"
    extra_horizons = [h for h in decay_horizons if h != main_h]
    pos_lags = sorted({lag for lag in lags if lag >= 1})

    valid_main_pair = pl.col("_f").is_not_null() & pl.col(main_col).is_finite()
    aggs: list[pl.Expr] = [
        # Rank factor and forward returns strictly over the exact valid intersection
        # so missing-return or masked null-factor rows never skew Spearman Rank IC.
        pl.corr(
            pl.when(valid_main_pair)
            .then(pl.col("_f"))
            .otherwise(None)
            .rank(method="average"),
            pl.when(valid_main_pair)
            .then(pl.col(main_col))
            .otherwise(None)
            .rank(method="average"),
        ).alias("rank_ic"),
        pl.corr(
            pl.when(valid_main_pair).then(pl.col("_f")).otherwise(None),
            pl.when(valid_main_pair).then(pl.col(main_col)).otherwise(None),
        ).alias("pearson_ic"),
        valid_main_pair.sum().alias("n_obs"),
        pl.col("_bwd_1d").mean().alias("mkt_ret_1d"),
    ]
    for h in extra_horizons:
        h_col = f"_fwd_{h}"
        h_valid = pl.col("_f").is_not_null() & pl.col(h_col).is_finite()
        aggs.append(
            pl.corr(
                pl.when(h_valid)
                .then(pl.col("_f"))
                .otherwise(None)
                .rank(method="average"),
                pl.when(h_valid)
                .then(pl.col(h_col))
                .otherwise(None)
                .rank(method="average"),
            ).alias(f"ic_{h}")
        )
        aggs.append(h_valid.sum().alias(f"n_{h}"))
    for lag in pos_lags:
        l_col = f"_lag_{lag}"
        l_valid = pl.col("_rf").is_not_null() & pl.col(l_col).is_not_null()
        aggs.append(pl.corr("_rf", l_col).alias(f"ac_{lag}"))
        aggs.append(l_valid.sum().alias(f"ac_n_{lag}"))

    daily_corr = by_date.group_by("trade_date", maintain_order=True).agg(aggs)

    q_aggs: list[pl.Expr] = [
        pl.col(main_col).mean().alias("mean_ret"),
        pl.col(main_col).count().alias("cnt"),
    ]
    for h in extra_horizons:
        q_aggs.append(pl.col(f"_fwd_{h}").mean().alias(f"mean_{h}"))
        q_aggs.append(pl.col(f"_fwd_{h}").count().alias(f"cnt_{h}"))
    q_daily = (
        by_date.filter(pl.col("_q").is_not_null())
        .group_by(["trade_date", "_q"])
        .agg(q_aggs)
    )

    top_univ_aggs: list[pl.Expr] = [
        pl.col("mean_ret").filter(pl.col("_q") == n_quantiles).first().alias("top_ret"),
        (
            (pl.col("mean_ret") * pl.col("cnt")).sum()
            / pl.col("cnt").sum().cast(pl.Float64)
        ).alias("univ_ret"),
    ]
    for h in extra_horizons:
        top_univ_aggs.append(
            pl.col(f"mean_{h}")
            .filter(pl.col("_q") == n_quantiles)
            .first()
            .alias(f"top_{h}")
        )
        top_univ_aggs.append(
            (
                (pl.col(f"mean_{h}") * pl.col(f"cnt_{h}")).sum()
                / pl.col(f"cnt_{h}").sum().cast(pl.Float64)
            ).alias(f"univ_{h}")
        )
    top_univ = q_daily.group_by("trade_date").agg(top_univ_aggs)
    daily_all = daily_corr.join(top_univ, on="trade_date", how="left").sort(
        "trade_date"
    )

    if benchmark_returns is not None and not benchmark_returns.is_empty():
        bench_select: list[pl.Expr | str] = [
            "trade_date",
            pl.col("benchmark_return").cast(pl.Float64, strict=False).alias("_bench"),
        ]
        for h in extra_horizons:
            h_bench = f"bench_{h}"
            if h_bench in benchmark_returns.columns:
                bench_select.append(
                    pl.col(h_bench).cast(pl.Float64, strict=False).alias(f"_bench_{h}")
                )
        bench = benchmark_returns.select(bench_select)
        daily_all = daily_all.join(bench, on="trade_date", how="left").with_columns(
            pl.coalesce(pl.col("_bench"), pl.col("univ_ret")).alias("_base_ret")
        )
    else:
        daily_all = daily_all.with_columns(pl.col("univ_ret").alias("_base_ret"))

    daily_all = daily_all.with_columns(
        (pl.col("top_ret") - pl.col("_base_ret")).alias("excess_ret"),
        (pl.col("n_obs") >= min_cross_section).alias("_main_ok"),
    )
    return daily_all, q_daily


def _extract_decay_and_autocorr(
    daily_all: pl.DataFrame,
    cfg: PracticalDiagnosticsConfig,
    *,
    main_stats: tuple[float, float, float],
    has_bench: bool,
) -> tuple[tuple[HorizonDecayPoint, ...], tuple[RankAutocorrPoint, ...]]:
    main_ic, main_ir, main_ex = main_stats
    decay_pts: list[HorizonDecayPoint] = []
    for h in cfg.decay_horizons:
        if h == cfg.holding_period:
            decay_pts.append(
                HorizonDecayPoint(
                    horizon=h,
                    mean_ic=main_ic,
                    ic_ir=main_ir,
                    long_only_excess_annual=main_ex,
                )
            )
            continue
        sub = daily_all.filter(pl.col(f"n_{h}") >= cfg.min_cross_section)
        ic_vals = sub.filter(pl.col(f"ic_{h}").is_finite())[f"ic_{h}"]
        h_ic = _safe_float(ic_vals.mean()) if len(ic_vals) > 0 else 0.0
        h_std = _safe_float(ic_vals.std(ddof=1)) if len(ic_vals) > 1 else 0.0
        h_eff = float(TRADING_DAYS_PER_YEAR) / float(max(1, h))
        h_ir = (h_ic / h_std) * math.sqrt(h_eff) if h_std > _ZERO_TOL else 0.0
        h_bench_col = f"_bench_{h}"
        base_col = (
            h_bench_col
            if has_bench and h_bench_col in daily_all.columns
            else f"univ_{h}"
        )
        ex_s = sub.select(
            (
                pl.col(f"top_{h}") - pl.coalesce(pl.col(base_col), pl.col(f"univ_{h}"))
            ).alias("_ex")
        ).filter(pl.col("_ex").is_finite())["_ex"]
        h_ex = _safe_float(ex_s.mean()) * h_eff if len(ex_s) > 0 else 0.0
        decay_pts.append(
            HorizonDecayPoint(
                horizon=h,
                mean_ic=h_ic,
                ic_ir=h_ir,
                long_only_excess_annual=h_ex,
            )
        )

    ac_pts: list[RankAutocorrPoint] = []
    for lag in cfg.autocorr_lags:
        if lag < 1:
            ac_pts.append(RankAutocorrPoint(lag=lag, autocorr=1.0))
            continue
        ac_s = daily_all.filter(
            (pl.col(f"ac_n_{lag}") >= cfg.min_cross_section)
            & pl.col(f"ac_{lag}").is_finite()
        )[f"ac_{lag}"]
        ac_pts.append(
            RankAutocorrPoint(
                lag=lag,
                autocorr=_safe_float(ac_s.mean()) if len(ac_s) > 0 else 0.0,
            )
        )
    return tuple(decay_pts), tuple(ac_pts)


def _build_quantiles_and_nav(
    daily: pl.DataFrame,
    q_daily: pl.DataFrame,
    cfg: PracticalDiagnosticsConfig,
    eff_periods: float,
) -> tuple[
    tuple[QuantilePerformance, ...],
    dict[int, tuple[float | None, ...]],
    float,
]:
    base_dates = daily.select("trade_date")
    q_in_window = q_daily.join(base_dates, on="trade_date", how="semi")
    q_summary = (
        q_in_window.group_by("_q")
        .agg(
            pl.col("mean_ret").mean().alias("mean_period_ret"),
            pl.col("cnt").mean().alias("avg_count"),
        )
        .sort("_q")
    )
    quantiles = tuple(
        QuantilePerformance(
            quantile=int(row["_q"]),
            annual_return=_safe_float(row["mean_period_ret"]) * eff_periods,
            mean_period_return=_safe_float(row["mean_period_ret"]),
            avg_count=_safe_float(row["avg_count"]),
        )
        for row in q_summary.to_dicts()
    )
    quantile_nav: dict[int, tuple[float | None, ...]] = {}
    for q_idx in range(1, cfg.n_quantiles + 1):
        q_part = (
            base_dates.join(
                q_in_window.filter(pl.col("_q") == q_idx).select(
                    "trade_date", "mean_ret"
                ),
                on="trade_date",
                how="left",
            )
            .sort("trade_date")
            .with_columns(
                (1.0 + pl.col("mean_ret").fill_null(0.0) / float(cfg.holding_period))
                .cum_prod()
                .alias("nav")
            )
        )
        quantile_nav[q_idx] = tuple(
            float(v) if v is not None and math.isfinite(float(v)) else None
            for v in q_part["nav"].to_list()
        )
    monotonicity = _spearman_corr_list(
        [float(q.quantile) for q in quantiles],
        [q.annual_return for q in quantiles],
    )
    return quantiles, quantile_nav, monotonicity


def compute_practical_factor_diagnostics(
    panel: pl.DataFrame,
    *,
    factor_col: str = "factor_value",
    price_col: str = "adj_close",
    config: PracticalDiagnosticsConfig | None = None,
    benchmark_returns: pl.DataFrame | None = None,
    regime_series: pl.DataFrame | None = None,
) -> PracticalFactorDiagnostics:
    """Compute full A-share practical factor diagnostics in pure Polars."""
    cfg = config if config is not None else PracticalDiagnosticsConfig()
    if cfg.holding_period < 1:
        raise EvaluationError(
            f"holding_period must be >= 1, got {cfg.holding_period}",
            field="holding_period",
        )
    if cfg.n_quantiles < _MIN_QUANTILES:
        raise EvaluationError(
            f"n_quantiles must be >= 2, got {cfg.n_quantiles}",
            field="n_quantiles",
        )

    latest_date, top_holdings, bottom_holdings, ind_devs, mcap_devs = (
        _compute_latest_cross_section(panel, factor_col=factor_col, top_k=cfg.top_k)
    )
    if panel.is_empty() or price_col not in panel.columns:
        return _empty_practical_diagnostics(
            latest_date,
            top_holdings,
            bottom_holdings,
            ind_devs,
            mcap_devs,
            regime_dimension=cfg.regime_dimension,
            regime_fallback_reason=cfg.regime_fallback_reason,
        )

    all_horizons = sorted({cfg.holding_period, *cfg.decay_horizons})
    enriched = _build_fused_enriched(
        panel,
        factor_col=factor_col,
        price_col=price_col,
        all_horizons=all_horizons,
        lags=cfg.autocorr_lags,
        n_quantiles=cfg.n_quantiles,
    )
    daily_all, q_daily = _aggregate_fused_daily(
        enriched,
        main_h=cfg.holding_period,
        decay_horizons=cfg.decay_horizons,
        lags=cfg.autocorr_lags,
        n_quantiles=cfg.n_quantiles,
        min_cross_section=cfg.min_cross_section,
        benchmark_returns=benchmark_returns,
    )
    daily = daily_all.filter(pl.col("_main_ok"))
    if daily.is_empty():
        return _empty_practical_diagnostics(
            latest_date,
            top_holdings,
            bottom_holdings,
            ind_devs,
            mcap_devs,
            regime_dimension=cfg.regime_dimension,
            regime_fallback_reason=cfg.regime_fallback_reason,
        )

    eff_periods = float(TRADING_DAYS_PER_YEAR) / float(cfg.holding_period)
    ic_finite = daily.filter(pl.col("rank_ic").is_finite())["rank_ic"]
    n_ic = len(ic_finite)
    mean_rank_ic = _safe_float(ic_finite.mean()) if n_ic > 0 else 0.0
    ic_std = _safe_float(ic_finite.std(ddof=1)) if n_ic > 1 else 0.0
    ic_ir = (
        (mean_rank_ic / ic_std) * math.sqrt(eff_periods) if ic_std > _ZERO_TOL else 0.0
    )
    ic_t_stat = (
        mean_rank_ic / (ic_std / math.sqrt(float(n_ic) / float(cfg.holding_period)))
        if ic_std > _ZERO_TOL and n_ic > 1
        else 0.0
    )
    ic_win_rate = float((ic_finite > 0).sum()) / float(n_ic) if n_ic > 0 else 0.0
    pearson_finite = daily.filter(pl.col("pearson_ic").is_finite())["pearson_ic"]
    mean_pearson_ic = (
        _safe_float(pearson_finite.mean()) if len(pearson_finite) > 0 else 0.0
    )
    ex_vals = daily.filter(pl.col("excess_ret").is_finite())["excess_ret"]
    excess_annual = (
        _safe_float(ex_vals.mean()) * eff_periods if len(ex_vals) > 0 else 0.0
    )

    dates_tuple, ic_series, monthly_ic = _build_ic_and_monthly(
        daily, rolling_ir_window=cfg.rolling_ir_window, eff_periods=eff_periods
    )
    quantiles, quantile_nav, monotonicity = _build_quantiles_and_nav(
        daily, q_daily, cfg, eff_periods
    )

    main_ret_col = f"_fwd_{cfg.holding_period}"
    top_members = enriched.filter(
        (pl.col("_q") == cfg.n_quantiles)
        & pl.col("_f").is_not_null()
        & pl.col(main_ret_col).is_finite()
    ).select("trade_date", "instrument_id")
    turnover_df = _compute_top_quantile_turnover(
        top_members, holding_period=cfg.holding_period
    )
    cost_rate_roundtrip = 2.0 * cfg.cost_bps_one_way / 10_000.0
    excess_with_cost = (
        daily.join(turnover_df, on="trade_date", how="left")
        .with_columns(pl.col("top_turnover").fill_null(0.0))
        .with_columns(
            (pl.col("excess_ret") - pl.col("top_turnover") * cost_rate_roundtrip).alias(
                "net_excess_ret"
            )
        )
        .with_columns(
            (1.0 + pl.col("excess_ret").fill_null(0.0) / float(cfg.holding_period))
            .cum_prod()
            .alias("excess_nav"),
            (1.0 + pl.col("net_excess_ret").fill_null(0.0) / float(cfg.holding_period))
            .cum_prod()
            .alias("net_excess_nav"),
        )
    )
    avg_top_turnover = _safe_float(excess_with_cost["top_turnover"].mean())
    top_annual = _safe_float(daily["top_ret"].mean()) * eff_periods
    net_ex_vals = excess_with_cost.filter(pl.col("net_excess_ret").is_finite())[
        "net_excess_ret"
    ]
    net_excess_annual = (
        _safe_float(net_ex_vals.mean()) * eff_periods if len(net_ex_vals) > 0 else 0.0
    )
    ex_std = _safe_float(daily["excess_ret"].std(ddof=1)) if daily.height > 1 else 0.0
    excess_sharpe = (
        (excess_annual / (ex_std * math.sqrt(eff_periods)))
        if ex_std > _ZERO_TOL
        else 0.0
    )

    has_bench = benchmark_returns is not None and not benchmark_returns.is_empty()
    decay_points, autocorr_points = _extract_decay_and_autocorr(
        daily_all,
        cfg,
        main_stats=(mean_rank_ic, ic_ir, excess_annual),
        has_bench=has_bench,
    )

    regime_points, regime_source, resolved_fallback_reason = _build_regime_points(
        daily,
        regime_series,
        eff_periods,
        fallback_reason=cfg.regime_fallback_reason,
    )
    annual_ic_matrix = _build_annual_ic_matrix(daily, eff_periods=eff_periods)
    fm_summary = _compute_fama_macbeth_summary(
        enriched,
        main_ret_col=main_ret_col,
        holding_period=cfg.holding_period,
        min_cross_section=cfg.min_cross_section,
    )

    return PracticalFactorDiagnostics(
        n_dates=daily.height,
        avg_cross_section=_safe_float(daily["n_obs"].mean()),
        mean_rank_ic=mean_rank_ic,
        ic_std=ic_std,
        ic_ir=ic_ir,
        ic_t_stat=ic_t_stat,
        ic_win_rate=ic_win_rate,
        mean_pearson_ic=mean_pearson_ic,
        long_only_top_annual_return=top_annual,
        long_only_excess_annual=excess_annual,
        long_only_net_excess_annual=net_excess_annual,
        long_only_excess_sharpe=excess_sharpe,
        avg_top_turnover=avg_top_turnover,
        monotonicity=monotonicity,
        quantiles=quantiles,
        dates=dates_tuple,
        ic_series=ic_series,
        monthly_ic=monthly_ic,
        quantile_nav=quantile_nav,
        long_only_excess_nav=tuple(
            float(v) if v is not None and math.isfinite(float(v)) else None
            for v in excess_with_cost["excess_nav"].to_list()
        ),
        long_only_net_excess_nav=tuple(
            float(v) if v is not None and math.isfinite(float(v)) else None
            for v in excess_with_cost["net_excess_nav"].to_list()
        ),
        horizon_decay=decay_points,
        rank_autocorrelation=autocorr_points,
        regime_ic=regime_points,
        latest_date=latest_date,
        top_holdings=top_holdings,
        bottom_holdings=bottom_holdings,
        industry_deviations=ind_devs,
        mcap_deviations=mcap_devs,
        fama_macbeth=fm_summary,
        annual_ic_matrix=annual_ic_matrix,
        regime_source=regime_source,
        regime_dimension=cfg.regime_dimension,
        regime_fallback_reason=resolved_fallback_reason,
    )


def compute_factor_correlation_matrix(
    wide_factors: pl.DataFrame,
    factor_names: Sequence[str],
    *,
    date_col: str = "trade_date",
    min_cross_section: int = _MIN_CROSS_SECTION_DEFAULT,
) -> FactorCorrelationMatrix:
    """Compute average daily cross-sectional Spearman correlation matrix."""
    names = tuple(factor_names)
    k = len(names)
    if k == 0 or wide_factors.is_empty():
        return FactorCorrelationMatrix(factor_names=names, matrix=(), n_dates=0)

    rank_exprs = [
        pl.when(pl.col(name).cast(pl.Float64, strict=False).is_finite())
        .then(pl.col(name).cast(pl.Float64, strict=False))
        .otherwise(None)
        .rank(method="average")
        .over(date_col)
        .alias(f"__rk_{i}")
        for i, name in enumerate(names)
    ]
    ranked = wide_factors.select(date_col, *rank_exprs)

    pair_exprs: list[pl.Expr] = []
    for i in range(k):
        for j in range(i + 1, k):
            pair_exprs.append(pl.corr(f"__rk_{i}", f"__rk_{j}").alias(f"__c_{i}_{j}"))

    grouped = (
        ranked.with_columns(pl.len().over(date_col).alias("__n"))
        .filter(pl.col("__n") >= min_cross_section)
        .group_by(date_col)
        .agg(*pair_exprs)
    )
    n_dates = grouped.height
    mat = [[1.0 if i == j else 0.0 for j in range(k)] for i in range(k)]
    if n_dates > 0:
        for i in range(k):
            for j in range(i + 1, k):
                col = grouped.filter(pl.col(f"__c_{i}_{j}").is_finite())[f"__c_{i}_{j}"]
                val = _safe_float(col.mean()) if len(col) > 0 else 0.0
                mat[i][j] = val
                mat[j][i] = val
    return FactorCorrelationMatrix(
        factor_names=names,
        matrix=tuple(tuple(row) for row in mat),
        n_dates=n_dates,
    )


def _standardize_columns(
    frame: pl.DataFrame,
    columns: Sequence[str],
    *,
    date_col: str = "trade_date",
) -> pl.DataFrame:
    exprs: list[pl.Expr] = []
    for col in columns:
        finite = (
            pl.when(pl.col(col).cast(pl.Float64, strict=False).is_finite())
            .then(pl.col(col).cast(pl.Float64, strict=False))
            .otherwise(None)
        )
        mean = finite.mean().over(date_col)
        std = finite.std().over(date_col)
        exprs.append(
            pl.when(finite.is_null())
            .then(None)
            .when(std.is_null() | (std <= _ZERO_TOL))
            .then(0.0)
            .otherwise((finite - mean) / std)
            .alias(col)
        )
    return frame.with_columns(*exprs)


def _solve_ridge_weights(
    xtx: np.ndarray,
    xty: np.ndarray,
    n_obs: int,
    alpha: float,
) -> np.ndarray:
    """Solve (X^T X + alpha * n * I) w = X^T y deterministically in pure NumPy."""
    k = xtx.shape[0]
    reg = xtx + (alpha * float(max(1, n_obs))) * np.eye(k, dtype=np.float64)
    try:
        w = np.linalg.solve(reg, xty)
    except np.linalg.LinAlgError:
        w, *_ = np.linalg.lstsq(reg, xty, rcond=None)
    return w


def _normalize_l1_weights(raw: np.ndarray) -> np.ndarray:
    norm = float(np.sum(np.abs(raw)))
    if not math.isfinite(norm) or norm <= _ZERO_TOL:
        return np.full(raw.shape[0], 1.0 / float(raw.shape[0]), dtype=np.float64)
    return raw / norm


@dataclass(frozen=True, slots=True)
class _CompositeSpec:
    method: CombineMethod
    holding_period: int
    n_quantiles: int
    min_cross_section: int
    return_col: str
    ridge_config: RollingRidgeConfig = RollingRidgeConfig()


type _DateRidgeStats = dict[
    int, tuple[np.ndarray, np.ndarray, int, np.ndarray, np.ndarray]
]


def _accumulate_ridge_stats(
    indices: Sequence[int],
    date_stats: _DateRidgeStats,
    k: int,
) -> tuple[np.ndarray, np.ndarray, int]:
    xtx = np.zeros((k, k), dtype=np.float64)
    xty = np.zeros(k, dtype=np.float64)
    n_obs = 0
    for d_idx in indices:
        st = date_stats.get(d_idx)
        if st is None:
            continue
        xtx += st[0]
        xty += st[1]
        n_obs += st[2]
    return xtx, xty, n_obs


def _score_ridge_weights(
    w_norm: np.ndarray,
    val_indices: Sequence[int],
    date_stats: _DateRidgeStats,
) -> float:
    corrs: list[float] = []
    for d_idx in val_indices:
        st = date_stats.get(d_idx)
        if st is None:
            continue
        x_d, y_d = st[3], st[4]
        pred = x_d @ w_norm
        p_c = pred - float(np.mean(pred))
        denom = float(np.linalg.norm(p_c) * np.linalg.norm(y_d))
        if denom > _ZERO_TOL:
            corrs.append(float(np.dot(p_c, y_d) / denom))
    return float(np.mean(corrs)) if corrs else -math.inf


def _select_ridge_alpha(
    *,
    train_indices: list[int],
    date_stats: _DateRidgeStats,
    purge: int,
    alphas: tuple[float, ...],
) -> float:
    """Pick L2 penalty alpha via strictly chronological inner train/val split."""
    if len(alphas) == 1:
        return float(alphas[0])
    split_pos = int(len(train_indices) * 0.7)
    inner_val = train_indices[split_pos:]
    inner_train = train_indices[: max(0, split_pos - purge)]
    if (
        len(inner_train) < _MIN_INNER_TRAIN_DATES
        or len(inner_val) < _MIN_INNER_VAL_DATES
    ):
        return float(alphas[len(alphas) // 2])

    k = next(iter(date_stats.values()))[0].shape[0]
    xtx_in, xty_in, n_in = _accumulate_ridge_stats(inner_train, date_stats, k)
    if n_in == 0:
        return float(alphas[len(alphas) // 2])

    best_alpha = float(alphas[0])
    best_score = -math.inf
    for alpha in alphas:
        w_norm = _normalize_l1_weights(
            _solve_ridge_weights(xtx_in, xty_in, n_in, float(alpha))
        )
        score = _score_ridge_weights(w_norm, inner_val, date_stats)
        if score > best_score + _ZERO_TOL:
            best_score = score
            best_alpha = float(alpha)
    return best_alpha


def _compute_date_ridge_stats(
    ordered: pl.DataFrame,
    subset: Sequence[str],
    *,
    return_col: str,
    min_cross_section: int,
    date_to_idx: dict[object, int],
) -> _DateRidgeStats:
    date_stats: _DateRidgeStats = {}
    for part in ordered.partition_by("trade_date", maintain_order=True):
        d_idx = date_to_idx[part["trade_date"][0]]
        y_raw = part[return_col].cast(pl.Float64, strict=False).to_numpy()
        x_mat = np.column_stack(
            [part[name].cast(pl.Float64, strict=False).to_numpy() for name in subset]
        )
        valid_mask = np.isfinite(y_raw) & np.all(np.isfinite(x_mat), axis=1)
        n_valid = int(np.sum(valid_mask))
        if n_valid < min_cross_section:
            continue
        xv = x_mat[valid_mask]
        yv = y_raw[valid_mask]
        yv_c = yv - float(np.mean(yv))
        date_stats[d_idx] = (xv.T @ xv, xv.T @ yv_c, n_valid, xv, yv_c)
    return date_stats


def _apply_rolling_ridge_weights(
    ordered: pl.DataFrame,
    subset: Sequence[str],
    weights_by_date: dict[object, np.ndarray],
) -> pl.DataFrame:
    k = len(subset)
    weight_rows = [
        {
            "trade_date": td,
            **{f"__rw_{idx}": float(w_vec[idx]) for idx in range(k)},
        }
        for td, w_vec in weights_by_date.items()
    ]
    joined = ordered.join(pl.DataFrame(weight_rows), on="trade_date", how="left")
    has_fold = pl.col("__rw_0").is_not_null()
    valid_any = pl.any_horizontal([pl.col(name).is_not_null() for name in subset])
    weighted_expr = sum(
        (
            pl.col(name).fill_null(0.0) * pl.col(f"__rw_{idx}")
            for idx, name in enumerate(subset)
        ),
        pl.lit(0.0),
    )
    return joined.with_columns(
        pl.when(has_fold & valid_any)
        .then(weighted_expr)
        .otherwise(None)
        .alias("composite")
    ).drop([f"__rw_{idx}" for idx in range(k)])


def _build_rolling_ridge_composite(
    standardized: pl.DataFrame,
    subset: Sequence[str],
    *,
    spec: _CompositeSpec,
) -> tuple[pl.DataFrame, dict[str, float], tuple[RollingRidgeFold, ...]]:
    """Build strictly causal walk-forward Ridge composite in pure NumPy/Polars."""
    k = len(subset)
    rcfg = spec.ridge_config
    purge = max(
        1,
        spec.holding_period,
        rcfg.purge_days if rcfg.purge_days is not None else spec.holding_period,
    )
    step = max(1, rcfg.rebalance_step)
    window = max(5, rcfg.train_window)
    min_train = min(window, _MIN_RIDGE_TRAIN_DATES)
    alpha_grid = (
        tuple(float(a) for a in rcfg.alphas if math.isfinite(a) and a > 0.0)
        or _DEFAULT_RIDGE_ALPHAS
    )

    ordered = standardized.sort(["trade_date", "instrument_id"])
    dates = (
        ordered.select("trade_date").unique().sort("trade_date")["trade_date"].to_list()
    )
    if not dates:
        return (
            ordered.with_columns(pl.lit(None, dtype=pl.Float64).alias("composite")),
            dict.fromkeys(subset, 1.0 / float(k)),
            (),
        )

    date_to_idx = {d: i for i, d in enumerate(dates)}
    date_stats = _compute_date_ridge_stats(
        ordered,
        subset,
        return_col=spec.return_col,
        min_cross_section=spec.min_cross_section,
        date_to_idx=date_to_idx,
    )

    first_refit = (min_train - 1) + purge
    folds: list[RollingRidgeFold] = []
    weights_by_date: dict[object, np.ndarray] = {}
    current_w: np.ndarray | None = None

    for pred_idx in range(first_refit, len(dates)):
        if (pred_idx - first_refit) % step == 0:
            train_end_idx = pred_idx - purge
            train_start_idx = max(0, train_end_idx - window + 1)
            train_indices = list(range(train_start_idx, train_end_idx + 1))
            xtx, xty, n_obs = _accumulate_ridge_stats(train_indices, date_stats, k)
            if n_obs > 0:
                chosen_alpha = _select_ridge_alpha(
                    train_indices=train_indices,
                    date_stats=date_stats,
                    purge=purge,
                    alphas=alpha_grid,
                )
                current_w = _normalize_l1_weights(
                    _solve_ridge_weights(xtx, xty, n_obs, chosen_alpha)
                )
                folds.append(
                    RollingRidgeFold(
                        effective_date=str(dates[pred_idx]),
                        train_start_date=str(dates[train_start_idx]),
                        train_end_date=str(dates[train_end_idx]),
                        alpha=chosen_alpha,
                        weights={
                            name: float(current_w[idx])
                            for idx, name in enumerate(subset)
                        },
                    )
                )
        if current_w is not None:
            weights_by_date[dates[pred_idx]] = current_w

    if not folds:
        eq_w = 1.0 / float(k)
        weighted_expr = sum(
            (pl.col(name).fill_null(0.0) * eq_w for name in subset),
            pl.lit(0.0),
        )
        valid_any = pl.any_horizontal([pl.col(name).is_not_null() for name in subset])
        out = ordered.with_columns(
            pl.when(valid_any).then(weighted_expr).otherwise(None).alias("composite")
        )
        return out, dict.fromkeys(subset, eq_w), ()

    out = _apply_rolling_ridge_weights(ordered, subset, weights_by_date)
    return out, dict(folds[-1].weights), tuple(folds)


def _build_composite(
    standardized: pl.DataFrame,
    subset: Sequence[str],
    *,
    spec: _CompositeSpec,
) -> tuple[pl.DataFrame, dict[str, float], tuple[RollingRidgeFold, ...]]:
    """Combine a subset of standardized factors into a composite series."""
    k = len(subset)
    if k == 0:
        return (
            standardized.with_columns(
                pl.lit(None, dtype=pl.Float64).alias("composite")
            ),
            {},
            (),
        )

    if k == 1:
        only = subset[0]
        return (
            standardized.with_columns(pl.col(only).alias("composite")),
            {only: 1.0},
            (),
        )

    if spec.method == "rolling_ridge":
        return _build_rolling_ridge_composite(standardized, subset, spec=spec)

    if spec.method == "equal_weight":
        w = 1.0 / float(k)
        weights = dict.fromkeys(subset, w)
        weighted_expr = sum(
            (pl.col(name).fill_null(0.0) * w for name in subset),
            pl.lit(0.0),
        )
        valid_any = pl.any_horizontal([pl.col(name).is_not_null() for name in subset])
        out = standardized.with_columns(
            pl.when(valid_any).then(weighted_expr).otherwise(None).alias("composite")
        )
        return out, weights, ()

    if spec.method == "icir_weighted":
        raw_icirs: dict[str, float] = {}
        for name in subset:
            _, _, ir, _ = _compute_daily_ic_and_top_excess(
                standardized,
                factor_col=name,
                return_col=spec.return_col,
                n_quantiles=spec.n_quantiles,
                min_cross_section=spec.min_cross_section,
                holding_period=spec.holding_period,
            )
            raw_icirs[name] = ir
        total_abs = sum(abs(v) for v in raw_icirs.values())
        if total_abs <= _ZERO_TOL:
            weights = dict.fromkeys(subset, 1.0 / float(k))
        else:
            weights = {name: val / total_abs for name, val in raw_icirs.items()}
        weighted_expr = sum(
            (pl.col(name).fill_null(0.0) * weights[name] for name in subset),
            pl.lit(0.0),
        )
        valid_any = pl.any_horizontal([pl.col(name).is_not_null() for name in subset])
        out = standardized.with_columns(
            pl.when(valid_any).then(weighted_expr).otherwise(None).alias("composite")
        )
        return out, weights, ()

    # sequential_orthogonalize: Gram-Schmidt orthogonalize factor i against 0..i-1
    working = standardized
    ortho_cols: list[str] = [subset[0]]
    for idx in range(1, k):
        target_name = subset[idx]
        target_df = working.select(
            "trade_date",
            "instrument_id",
            pl.col(target_name).alias("value"),
        )
        control_frames = [
            working.select(
                "trade_date",
                "instrument_id",
                pl.col(ctrl).alias("value"),
                pl.lit(ctrl).alias("factor_name"),
            )
            for ctrl in ortho_cols
        ]
        controls_long = pl.concat(control_frames)
        ortho_df = orthogonalize(
            target_df,
            controls_long,
            method="sequential",
            min_cross_section=spec.min_cross_section,
        )
        ortho_col = f"__ortho_{idx}_{target_name}"
        working = working.join(
            ortho_df.rename({"orthogonalized_value": ortho_col}),
            on=["trade_date", "instrument_id"],
            how="left",
        )
        working = _standardize_columns(working, (ortho_col,))
        ortho_cols.append(ortho_col)

    w = 1.0 / float(k)
    weights = dict.fromkeys(subset, w)
    weighted_expr = sum(
        (pl.col(col).fill_null(0.0) * w for col in ortho_cols),
        pl.lit(0.0),
    )
    valid_any = pl.any_horizontal([pl.col(col).is_not_null() for col in ortho_cols])
    out = working.with_columns(
        pl.when(valid_any).then(weighted_expr).otherwise(None).alias("composite")
    )
    return out, weights, ()


def _combine_factors_core(
    wide_factors: pl.DataFrame,
    forward_returns: pl.DataFrame,
    *,
    factor_names: Sequence[str],
    spec: _CompositeSpec,
) -> FactorCombinationResult:
    names = tuple(factor_names)
    if len(names) < _MIN_COMBINE_FACTORS or len(names) > _MAX_COMBINE_FACTORS:
        raise EvaluationError(
            f"Factor combiner requires between 2 and 6 factors, got {len(names)}",
            field="factor_names",
        )
    if spec.method not in (
        "equal_weight",
        "icir_weighted",
        "sequential_orthogonalize",
        "rolling_ridge",
    ):
        raise EvaluationError(
            f"Unsupported combine method: {spec.method!r}",
            field="method",
        )

    joined = wide_factors.select("trade_date", "instrument_id", *names).join(
        forward_returns.select("trade_date", "instrument_id", spec.return_col),
        on=["trade_date", "instrument_id"],
        how="inner",
    )
    standardized = _standardize_columns(joined, names)

    full_df, weights, rolling_weights = _build_composite(standardized, names, spec=spec)
    full_daily, full_ic, full_ir, full_ex = _compute_daily_ic_and_top_excess(
        full_df,
        factor_col="composite",
        return_col=spec.return_col,
        n_quantiles=spec.n_quantiles,
        min_cross_section=spec.min_cross_section,
        holding_period=spec.holding_period,
    )

    oos_dates = (
        full_df.filter(pl.col("composite").is_not_null()).select("trade_date").unique()
        if spec.method == "rolling_ridge"
        else None
    )

    drop_one_list: list[DropOneContribution] = []
    for dropped in names:
        remaining = tuple(name for name in names if name != dropped)
        sub_df, _, _ = _build_composite(standardized, remaining, spec=spec)
        if oos_dates is not None:
            sub_df = sub_df.join(oos_dates, on="trade_date", how="semi")
        _, sub_ic, sub_ir, sub_ex = _compute_daily_ic_and_top_excess(
            sub_df,
            factor_col="composite",
            return_col=spec.return_col,
            n_quantiles=spec.n_quantiles,
            min_cross_section=spec.min_cross_section,
            holding_period=spec.holding_period,
        )
        drop_one_list.append(
            DropOneContribution(
                factor_name=dropped,
                weight=weights.get(dropped, 0.0),
                full_ic=full_ic,
                without_ic=sub_ic,
                delta_ic=full_ic - sub_ic,
                full_ir=full_ir,
                without_ir=sub_ir,
                delta_ir=full_ir - sub_ir,
                full_long_only_excess=full_ex,
                without_long_only_excess=sub_ex,
                delta_long_only_excess=full_ex - sub_ex,
            )
        )

    return FactorCombinationResult(
        method=spec.method,
        factor_names=names,
        weights=weights,
        composite_ic=full_ic,
        composite_ir=full_ir,
        composite_long_only_excess=full_ex,
        n_dates=full_daily.height,
        drop_one=tuple(drop_one_list),
        composite_frame=full_df.select("trade_date", "instrument_id", "composite"),
        rolling_weights=rolling_weights,
    )


def combine_factors_with_drop_one(
    wide_factors: pl.DataFrame,
    forward_returns: pl.DataFrame,
    *,
    factor_names: Sequence[str],
    method: CombineMethod = "equal_weight",
    holding_period: int = 5,
    n_quantiles: int = 5,
    min_cross_section: int = _MIN_CROSS_SECTION_DEFAULT,
) -> FactorCombinationResult:
    """Combine 2-6 factors and compute exact Drop-One marginal contribution."""
    return _combine_factors_core(
        wide_factors,
        forward_returns,
        factor_names=factor_names,
        spec=_CompositeSpec(
            method=method,
            holding_period=holding_period,
            n_quantiles=n_quantiles,
            min_cross_section=min_cross_section,
            return_col="forward_return",
        ),
    )


def combine_factors_with_rolling_ridge(
    wide_factors: pl.DataFrame,
    forward_returns: pl.DataFrame,
    *,
    factor_names: Sequence[str],
    holding_period: int = 5,
    n_quantiles: int = 5,
    min_cross_section: int = _MIN_CROSS_SECTION_DEFAULT,
    ridge_config: RollingRidgeConfig | None = None,
) -> FactorCombinationResult:
    """Combine 2-6 factors via strictly causal walk-forward Ridge + Drop-One."""
    return _combine_factors_core(
        wide_factors,
        forward_returns,
        factor_names=factor_names,
        spec=_CompositeSpec(
            method="rolling_ridge",
            holding_period=holding_period,
            n_quantiles=n_quantiles,
            min_cross_section=min_cross_section,
            return_col="forward_return",
            ridge_config=(
                ridge_config if ridge_config is not None else RollingRidgeConfig()
            ),
        ),
    )
