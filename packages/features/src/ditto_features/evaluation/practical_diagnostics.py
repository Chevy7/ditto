"""Pure-Polars A-share practical factor diagnostics, correlation, and combiner."""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal

import numpy as np
import polars as pl

from ditto_features.errors import EvaluationError
from ditto_features.evaluation.metrics.orthogonalization import orthogonalize

__all__ = [
    "TRADING_DAYS_PER_YEAR",
    "CombineMethod",
    "CrossSectionEntry",
    "DeviationBarItem",
    "DropOneContribution",
    "FactorCombinationResult",
    "FactorCorrelationMatrix",
    "HorizonDecayPoint",
    "MonthlyICPoint",
    "PracticalDiagnosticsConfig",
    "PracticalFactorDiagnostics",
    "QuantilePerformance",
    "RankAutocorrPoint",
    "RegimeICPoint",
    "RollingIRPoint",
    "combine_factors_with_drop_one",
    "compute_factor_correlation_matrix",
    "compute_practical_factor_diagnostics",
]

TRADING_DAYS_PER_YEAR = 244

type CombineMethod = Literal[
    "equal_weight", "icir_weighted", "sequential_orthogonalize"
]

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


def _build_regime_points(
    daily: pl.DataFrame,
    regime_series: pl.DataFrame | None,
    eff_periods: float,
) -> tuple[RegimeICPoint, ...]:
    regimes_df = (
        regime_series
        if regime_series is not None and not regime_series.is_empty()
        else _derive_default_regimes(daily)
    )
    regime_joined = daily.join(regimes_df, on="trade_date", how="inner").filter(
        pl.col("rank_ic").is_finite()
    )
    if regime_joined.is_empty():
        return ()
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
    return tuple(points)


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
            latest_date, top_holdings, bottom_holdings, ind_devs, mcap_devs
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
            latest_date, top_holdings, bottom_holdings, ind_devs, mcap_devs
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
        regime_ic=_build_regime_points(daily, regime_series, eff_periods),
        latest_date=latest_date,
        top_holdings=top_holdings,
        bottom_holdings=bottom_holdings,
        industry_deviations=ind_devs,
        mcap_deviations=mcap_devs,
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


def _build_composite(
    standardized: pl.DataFrame,
    subset: Sequence[str],
    *,
    method: CombineMethod,
    holding_period: int,
    n_quantiles: int,
    min_cross_section: int,
    return_col: str,
) -> tuple[pl.DataFrame, dict[str, float]]:
    """Combine a subset of standardized factors into a composite series."""
    k = len(subset)
    if k == 0:
        return standardized.with_columns(
            pl.lit(None, dtype=pl.Float64).alias("composite")
        ), {}

    if k == 1:
        only = subset[0]
        return (
            standardized.with_columns(pl.col(only).alias("composite")),
            {only: 1.0},
        )

    if method == "equal_weight":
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
        return out, weights

    if method == "icir_weighted":
        raw_icirs: dict[str, float] = {}
        for name in subset:
            _, _, ir, _ = _compute_daily_ic_and_top_excess(
                standardized,
                factor_col=name,
                return_col=return_col,
                n_quantiles=n_quantiles,
                min_cross_section=min_cross_section,
                holding_period=holding_period,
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
        return out, weights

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
            min_cross_section=min_cross_section,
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
    return out, weights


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
    return_col = "forward_return"
    names = tuple(factor_names)
    if len(names) < _MIN_COMBINE_FACTORS or len(names) > _MAX_COMBINE_FACTORS:
        raise EvaluationError(
            f"Factor combiner requires between 2 and 6 factors, got {len(names)}",
            field="factor_names",
        )
    if method not in ("equal_weight", "icir_weighted", "sequential_orthogonalize"):
        raise EvaluationError(
            f"Unsupported combine method: {method!r}",
            field="method",
        )

    joined = wide_factors.select("trade_date", "instrument_id", *names).join(
        forward_returns.select("trade_date", "instrument_id", return_col),
        on=["trade_date", "instrument_id"],
        how="inner",
    )
    standardized = _standardize_columns(joined, names)

    full_df, weights = _build_composite(
        standardized,
        names,
        method=method,
        holding_period=holding_period,
        n_quantiles=n_quantiles,
        min_cross_section=min_cross_section,
        return_col=return_col,
    )
    full_daily, full_ic, full_ir, full_ex = _compute_daily_ic_and_top_excess(
        full_df,
        factor_col="composite",
        return_col=return_col,
        n_quantiles=n_quantiles,
        min_cross_section=min_cross_section,
        holding_period=holding_period,
    )

    drop_one_list: list[DropOneContribution] = []
    for dropped in names:
        remaining = tuple(name for name in names if name != dropped)
        sub_df, _ = _build_composite(
            standardized,
            remaining,
            method=method,
            holding_period=holding_period,
            n_quantiles=n_quantiles,
            min_cross_section=min_cross_section,
            return_col=return_col,
        )
        _, sub_ic, sub_ir, sub_ex = _compute_daily_ic_and_top_excess(
            sub_df,
            factor_col="composite",
            return_col=return_col,
            n_quantiles=n_quantiles,
            min_cross_section=min_cross_section,
            holding_period=holding_period,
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
        method=method,
        factor_names=names,
        weights=weights,
        composite_ic=full_ic,
        composite_ir=full_ir,
        composite_long_only_excess=full_ex,
        n_dates=full_daily.height,
        drop_one=tuple(drop_one_list),
        composite_frame=full_df.select("trade_date", "instrument_id", "composite"),
    )
