"""PIT-safe Ditto CNE6-Lite 6-style + Shenwan L1 WLS risk model."""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Final

import numpy as np
import polars as pl
from ditto_kernel.identity import InstrumentId

from ditto_features.risk_estimation.covariance import (
    ReturnMatrixRequest,
    RiskEstimationError,
    RiskEstimationEvidence,
    ShrinkageCovarianceEstimator,
)

__all__ = [
    "CNE6_STYLE_COLUMNS",
    "CNE6_STYLE_NAMES",
    "CNE6LiteConfig",
    "CNE6LiteModelResult",
    "compute_cne6_lite_exposures",
    "estimate_cne6_lite_model",
    "neutralize_factor_cne6_lite",
    "project_asset_covariance_cne6_lite",
]

CNE6_STYLE_NAMES: Final[tuple[str, ...]] = (
    "size",
    "beta",
    "momentum",
    "volatility",
    "value",
    "liquidity",
)
CNE6_STYLE_COLUMNS: Final[tuple[str, ...]] = tuple(
    f"cne6_{name}" for name in CNE6_STYLE_NAMES
)

_MAD_SCALE: Final[float] = 1.4826
_ZERO_TOL: Final[float] = 1e-12
_MIN_SPECIFIC_VARIANCE: Final[float] = 1e-12
_DEFAULT_SPECIFIC_VARIANCE: Final[float] = 0.0004  # ~2% daily idiosyncratic std
_AMIHUD_AMOUNT_SCALE: Final[float] = 1e8
_MIN_LOG_RETURN: Final[float] = -0.99
_MIN_COV_ROWS: Final[int] = 2


@dataclass(frozen=True, slots=True)
class CNE6LiteConfig:
    """Configuration for PIT-safe CNE6-Lite style construction and WLS estimation."""

    beta_window: int = 252
    min_beta_obs: int = 20
    momentum_window: int = 252
    momentum_skip: int = 21
    min_momentum_obs: int = 20
    vol_window: int = 252
    liq_short_window: int = 21
    liq_long_window: int = 63
    mad_multiplier: float = 3.0
    min_cross_section: int = 8
    covariance_lookback: int = 252
    min_covariance_obs: int = 20
    specific_halflife: float = 63.0
    bayesian_shrinkage_q: float = 1.0


@dataclass(frozen=True, slots=True)
class CNE6LiteModelResult:
    """Daily CNE6-Lite style/industry WLS returns, residuals, and PD covariance."""

    exposures: pl.DataFrame
    factor_returns: pl.DataFrame
    specific_residuals: pl.DataFrame
    factor_names: tuple[str, ...]
    industry_names: tuple[str, ...]
    style_names: tuple[str, ...]
    factor_covariance: np.ndarray | None
    specific_variance: dict[int, float]
    shrinkage: float | None
    min_eigenvalue: float | None
    n_dates: int


def _as_float(val: object, default: float = 0.0) -> float:
    if isinstance(val, int | float) and not isinstance(val, bool):
        f = float(val)
        return f if math.isfinite(f) else default
    return default


def _first_present(columns: Sequence[str], candidates: Sequence[str]) -> str | None:
    col_set = set(columns)
    for name in candidates:
        if name in col_set:
            return name
    return None


def _cs_mad_zscore(
    col_name: str,
    *,
    eligible: pl.Expr,
    mad_multiplier: float,
    out_name: str,
) -> list[pl.Expr]:
    """Return cross-sectional MAD-winsorized z-score expression sequence."""
    raw = pl.col(col_name).cast(pl.Float64, strict=False)
    clean = pl.when(eligible & raw.is_finite()).then(raw).otherwise(None)
    med = clean.median().over("trade_date")
    mad = (clean - med).abs().median().over("trade_date")
    scale = mad * _MAD_SCALE
    clipped = (
        pl.when(scale.is_not_null() & (scale > _ZERO_TOL))
        .then(
            clean.clip(
                med - mad_multiplier * scale,
                med + mad_multiplier * scale,
            )
        )
        .otherwise(clean)
    )
    mean = clipped.mean().over("trade_date")
    std = clipped.std(ddof=1).over("trade_date")
    z = (
        pl.when(clipped.is_null())
        .then(None)
        .when(std.is_null() | (std <= _ZERO_TOL))
        .then(0.0)
        .otherwise((clipped - mean) / std)
    )
    return [z.alias(out_name)]


def _extract_market_return_frame(
    working: pl.DataFrame,
    benchmark_returns: pl.DataFrame | None,
) -> pl.DataFrame:
    """Resolve strictly causal daily market returns (CSI300 or cap-weighted)."""
    if benchmark_returns is not None and not benchmark_returns.is_empty():
        if "market_return" in benchmark_returns.columns:
            return (
                benchmark_returns.select(
                    "trade_date",
                    pl.col("market_return")
                    .cast(pl.Float64, strict=False)
                    .alias("_mkt_ret"),
                )
                .unique(subset=["trade_date"], keep="last")
                .sort("trade_date")
            )
        if "benchmark_return" in benchmark_returns.columns:
            return (
                benchmark_returns.select(
                    "trade_date",
                    pl.col("benchmark_return")
                    .cast(pl.Float64, strict=False)
                    .alias("_mkt_ret"),
                )
                .unique(subset=["trade_date"], keep="last")
                .sort("trade_date")
            )
        if "close" in benchmark_returns.columns:
            ordered = (
                benchmark_returns.select(
                    "trade_date",
                    pl.col("close").cast(pl.Float64, strict=False).alias("_bc"),
                )
                .unique(subset=["trade_date"], keep="last")
                .sort("trade_date")
            )
            return ordered.select(
                "trade_date",
                pl.when(pl.col("_bc").shift(1) > _ZERO_TOL)
                .then(pl.col("_bc") / pl.col("_bc").shift(1) - 1.0)
                .otherwise(None)
                .alias("_mkt_ret"),
            )

    # Cap-weighted (fallback equal-weighted) daily universe return
    return (
        working.filter(pl.col("_eligible") & pl.col("_daily_ret").is_finite())
        .with_columns(
            pl.when(pl.col("_circ_mv").is_finite() & (pl.col("_circ_mv") > 0.0))
            .then(pl.col("_circ_mv"))
            .otherwise(1.0)
            .alias("_mw")
        )
        .group_by("trade_date")
        .agg(
            ((pl.col("_daily_ret") * pl.col("_mw")).sum() / pl.col("_mw").sum()).alias(
                "_mkt_ret"
            )
        )
        .sort("trade_date")
    )


def _standardize_style_column(
    frame: pl.DataFrame,
    raw_col: str,
    out_col: str,
    *,
    mad_multiplier: float,
) -> pl.DataFrame:
    """MAD-winsorize, industry/market median fill, cap-weighted mean-0 z-score."""
    eligible = pl.col("_eligible")
    raw = pl.col(raw_col).cast(pl.Float64, strict=False)
    cur = frame.with_columns(
        pl.when(eligible & raw.is_finite()).then(raw).otherwise(None).alias(out_col)
    )
    med = pl.col(out_col).median().over("trade_date")
    mad = (pl.col(out_col) - med).abs().median().over("trade_date")
    scale = mad * _MAD_SCALE
    cur = cur.with_columns(
        pl.when(scale.is_not_null() & (scale > _ZERO_TOL))
        .then(
            pl.col(out_col).clip(
                med - mad_multiplier * scale,
                med + mad_multiplier * scale,
            )
        )
        .otherwise(pl.col(out_col))
        .alias(out_col)
    )
    ind_med = pl.col(out_col).median().over(["trade_date", "_industry"])
    mkt_med = pl.col(out_col).median().over("trade_date")
    cur = cur.with_columns(
        pl.when(~eligible)
        .then(None)
        .when(pl.col(out_col).is_not_null())
        .then(pl.col(out_col))
        .when(ind_med.is_not_null())
        .then(ind_med)
        .when(mkt_med.is_not_null())
        .then(mkt_med)
        .otherwise(0.0)
        .alias(out_col)
    )
    # Barra CNE6 convention: cap-weighted mean = 0, equal-weight std = 1.
    w_cap = (
        pl.when(
            eligible
            & pl.col(out_col).is_not_null()
            & pl.col("_circ_mv").is_finite()
            & (pl.col("_circ_mv") > 0.0)
        )
        .then(pl.col("_circ_mv"))
        .when(eligible & pl.col(out_col).is_not_null())
        .then(1.0)
        .otherwise(0.0)
    )
    w_sum = w_cap.sum().over("trade_date")
    cap_mean = (
        pl.when(w_sum > _ZERO_TOL)
        .then((pl.col(out_col).fill_null(0.0) * w_cap).sum().over("trade_date") / w_sum)
        .otherwise(pl.col(out_col).mean().over("trade_date"))
    )
    std = pl.col(out_col).std(ddof=1).over("trade_date")
    return cur.with_columns(
        pl.when(~eligible)
        .then(None)
        .when(std.is_null() | (std <= _ZERO_TOL))
        .then(0.0)
        .otherwise((pl.col(out_col) - cap_mean) / std)
        .alias(out_col)
    )


def _orthogonalize_style_against(
    frame: pl.DataFrame,
    *,
    target_col: str,
    control_cols: Sequence[str],
    mad_multiplier: float,
) -> pl.DataFrame:
    """Cross-sectionally orthogonalize ``target_col`` against ``control_cols``."""
    indexed = frame.with_row_index("__ortho_idx")
    out_vals: list[float | None] = [None] * indexed.height
    for part in indexed.partition_by("trade_date", maintain_order=True):
        idxs = part["__ortho_idx"].to_list()
        el = part["_eligible"].to_list()
        y_all = part[target_col].to_list()
        ctrl_lists = [part[c].to_list() for c in control_cols]
        mv_all = part["_circ_mv"].to_list()
        valid_pos = [
            p
            for p in range(len(idxs))
            if el[p]
            and y_all[p] is not None
            and math.isfinite(float(y_all[p]))
            and all(
                ctrl_lists[j][p] is not None and math.isfinite(float(ctrl_lists[j][p]))
                for j in range(len(control_cols))
            )
        ]
        if len(valid_pos) <= len(control_cols) + 1:
            for p in valid_pos:
                out_vals[int(idxs[p])] = float(y_all[p])
            continue
        y_vec = np.asarray([float(y_all[p]) for p in valid_pos], dtype=np.float64)
        x_cols = [np.ones(len(valid_pos), dtype=np.float64)] + [
            np.asarray([float(ctrl_lists[j][p]) for p in valid_pos], dtype=np.float64)
            for j in range(len(control_cols))
        ]
        x_mat = np.column_stack(x_cols)
        raw_w = np.asarray(
            [
                float(mv_all[p])
                if mv_all[p] is not None
                and math.isfinite(float(mv_all[p]))
                and float(mv_all[p]) > 0.0
                else 1.0
                for p in valid_pos
            ],
            dtype=np.float64,
        )
        sqrt_w = np.sqrt(raw_w / float(np.sum(raw_w)))
        coeffs, *_ = np.linalg.lstsq(
            x_mat * sqrt_w[:, None], y_vec * sqrt_w, rcond=None
        )
        res = y_vec - x_mat @ coeffs
        for p, r_val in zip(valid_pos, res.tolist(), strict=True):
            out_vals[int(idxs[p])] = float(r_val)
    tmp_col = f"__ortho_tmp_{target_col}"
    updated = frame.with_columns(pl.Series(tmp_col, out_vals, dtype=pl.Float64))
    return _standardize_style_column(
        updated, tmp_col, target_col, mad_multiplier=mad_multiplier
    ).drop(tmp_col)


def _prepare_exposure_panel(
    panel: pl.DataFrame,
    *,
    benchmark_returns: pl.DataFrame | None,
    mask_col: str | None,
) -> pl.DataFrame:
    price_col = _first_present(panel.columns, ("adj_close", "eq.close", "close"))
    if price_col is None:
        raise RiskEstimationError(
            "CNE6-Lite requires one of adj_close / eq.close / close"
        )
    mv_col = _first_present(
        panel.columns,
        ("float_market_cap", "eq.float_market_cap", "circ_mv", "eq.circ_mv"),
    )
    ind_col = _first_present(panel.columns, ("industry", "eq.industry"))
    pb_col = _first_present(panel.columns, ("pb", "eq.pb"))
    pe_col = _first_present(panel.columns, ("pe_ttm", "eq.pe_ttm"))
    turn_col = _first_present(
        panel.columns,
        (
            "free_float_turnover_rate",
            "eq.free_float_turnover_rate",
            "turnover_rate_f",
            "eq.turnover_rate_f",
            "turnover_rate",
            "eq.turnover_rate",
        ),
    )
    amt_col = _first_present(panel.columns, ("amount", "eq.amount"))

    eligible_expr = (
        pl.col(mask_col).cast(pl.Boolean).fill_null(False)
        if mask_col is not None and mask_col in panel.columns
        else pl.lit(True)
    )
    ordered = panel.sort(["instrument_id", "trade_date"]).with_columns(
        eligible_expr.alias("_eligible"),
        pl.col(price_col).cast(pl.Float64, strict=False).alias("_px"),
        (
            pl.col(mv_col).cast(pl.Float64, strict=False)
            if mv_col is not None
            else pl.lit(None, dtype=pl.Float64)
        ).alias("_circ_mv"),
        (
            pl.col(ind_col).cast(pl.String).fill_null("Unclassified")
            if ind_col is not None
            else pl.lit("Unclassified")
        ).alias("_industry"),
        (
            pl.col(pb_col).cast(pl.Float64, strict=False)
            if pb_col is not None
            else pl.lit(None, dtype=pl.Float64)
        ).alias("_pb"),
        (
            pl.col(pe_col).cast(pl.Float64, strict=False)
            if pe_col is not None
            else pl.lit(None, dtype=pl.Float64)
        ).alias("_pe"),
        (
            pl.col(turn_col).cast(pl.Float64, strict=False)
            if turn_col is not None
            else pl.lit(None, dtype=pl.Float64)
        ).alias("_turn"),
        (
            pl.col(amt_col).cast(pl.Float64, strict=False)
            if amt_col is not None
            else pl.lit(None, dtype=pl.Float64)
        ).alias("_amt"),
    )

    prev_px = pl.col("_px").shift(1).over("instrument_id")
    working = ordered.with_columns(
        pl.when(pl.col("_px").is_finite() & prev_px.is_finite() & (prev_px > _ZERO_TOL))
        .then(pl.col("_px") / prev_px - 1.0)
        .otherwise(None)
        .alias("_daily_ret")
    )
    mkt_df = _extract_market_return_frame(working, benchmark_returns)
    return working.join(mkt_df, on="trade_date", how="left").sort(
        ["instrument_id", "trade_date"]
    )


def _append_raw_style_columns(
    working: pl.DataFrame,
    *,
    cfg: CNE6LiteConfig,
) -> pl.DataFrame:
    raw_size = (
        pl.when(pl.col("_circ_mv").is_finite() & (pl.col("_circ_mv") > 0.0))
        .then(pl.col("_circ_mv").log())
        .otherwise(None)
    )
    pair_ok = pl.col("_daily_ret").is_finite() & pl.col("_mkt_ret").is_finite()
    ri = pl.when(pair_ok).then(pl.col("_daily_ret")).otherwise(None)
    rm = pl.when(pair_ok).then(pl.col("_mkt_ret")).otherwise(None)
    working = working.with_columns(
        ri.alias("_ri"),
        rm.alias("_rm"),
        (ri * rm).alias("_rim"),
        (rm * rm).alias("_rm2"),
        (ri * ri).alias("_ri2"),
        pl.when(
            pl.col("_daily_ret").is_finite() & (pl.col("_daily_ret") > _MIN_LOG_RETURN)
        )
        .then((1.0 + pl.col("_daily_ret")).log())
        .otherwise(None)
        .alias("_log_ret"),
        pl.when(
            pl.col("_daily_ret").is_finite()
            & pl.col("_amt").is_finite()
            & (pl.col("_amt") > _ZERO_TOL)
        )
        .then(pl.col("_daily_ret").abs() / (pl.col("_amt") / _AMIHUD_AMOUNT_SCALE))
        .otherwise(None)
        .alias("_amihud_day"),
    )

    bw = max(2, cfg.beta_window)
    vw = max(2, cfg.vol_window)
    min_b = max(2, min(cfg.min_beta_obs, bw))
    min_v = max(2, min(cfg.min_beta_obs, vw))

    mean_i_b = pl.col("_ri").rolling_mean(bw, min_samples=min_b).over("instrument_id")
    mean_m_b = pl.col("_rm").rolling_mean(bw, min_samples=min_b).over("instrument_id")
    mean_im_b = pl.col("_rim").rolling_mean(bw, min_samples=min_b).over("instrument_id")
    mean_m2_b = pl.col("_rm2").rolling_mean(bw, min_samples=min_b).over("instrument_id")
    cov_b = mean_im_b - mean_i_b * mean_m_b
    var_m_b = mean_m2_b - mean_m_b * mean_m_b
    raw_beta = pl.when(var_m_b > _ZERO_TOL).then(cov_b / var_m_b).otherwise(None)

    mean_i_v = pl.col("_ri").rolling_mean(vw, min_samples=min_v).over("instrument_id")
    mean_m_v = pl.col("_rm").rolling_mean(vw, min_samples=min_v).over("instrument_id")
    mean_im_v = pl.col("_rim").rolling_mean(vw, min_samples=min_v).over("instrument_id")
    mean_m2_v = pl.col("_rm2").rolling_mean(vw, min_samples=min_v).over("instrument_id")
    mean_i2_v = pl.col("_ri2").rolling_mean(vw, min_samples=min_v).over("instrument_id")
    cov_v = mean_im_v - mean_i_v * mean_m_v
    var_m_v = mean_m2_v - mean_m_v * mean_m_v
    var_i_v = mean_i2_v - mean_i_v * mean_i_v
    beta_v = pl.when(var_m_v > _ZERO_TOL).then(cov_v / var_m_v).otherwise(0.0)
    res_var_v = (var_i_v - beta_v * cov_v).clip(lower_bound=0.0)
    raw_vol = pl.when(var_i_v.is_not_null()).then(res_var_v.sqrt()).otherwise(None)

    mom_span = max(1, cfg.momentum_window - cfg.momentum_skip)
    min_mom = max(1, min(cfg.min_momentum_obs, mom_span))
    raw_mom = (
        pl.col("_log_ret")
        .shift(cfg.momentum_skip)
        .over("instrument_id")
        .rolling_sum(window_size=mom_span, min_samples=min_mom)
        .over("instrument_id")
        .exp()
        - 1.0
    )
    raw_bp = (
        pl.when(pl.col("_pb").is_finite() & (pl.col("_pb") > _ZERO_TOL))
        .then(1.0 / pl.col("_pb"))
        .otherwise(None)
    )
    raw_ep = (
        pl.when(pl.col("_pe").is_finite() & (pl.col("_pe").abs() > _ZERO_TOL))
        .then(1.0 / pl.col("_pe"))
        .otherwise(None)
    )
    liq_s = max(1, cfg.liq_short_window)
    liq_l = max(1, cfg.liq_long_window)
    raw_turn_s = (
        pl.col("_turn").rolling_mean(liq_s, min_samples=1).over("instrument_id")
    )
    raw_turn_l = (
        pl.col("_turn").rolling_mean(liq_l, min_samples=1).over("instrument_id")
    )
    raw_amihud_liq = -(
        pl.col("_amihud_day")
        .rolling_mean(liq_s, min_samples=1)
        .over("instrument_id")
        .clip(lower_bound=0.0)
        .log1p()
    )
    return working.with_columns(
        raw_size.alias("_raw_size"),
        raw_beta.alias("_raw_beta"),
        raw_mom.alias("_raw_momentum"),
        raw_vol.alias("_raw_volatility"),
        raw_bp.alias("_raw_bp"),
        raw_ep.alias("_raw_ep"),
        raw_turn_s.alias("_raw_turn_s"),
        raw_turn_l.alias("_raw_turn_l"),
        raw_amihud_liq.alias("_raw_amihud_liq"),
    )


def compute_cne6_lite_exposures(
    panel: pl.DataFrame,
    *,
    benchmark_returns: pl.DataFrame | None = None,
    config: CNE6LiteConfig | None = None,
    mask_col: str | None = "__tradable_mask__",
) -> pl.DataFrame:
    """
    Construct strictly causal PIT-safe 6-style CNE6-Lite exposures in pure Polars.

    Styles:
      1. ``cne6_size``: ``log(circ_mv)``
      2. ``cne6_beta``: trailing 252d OLS slope vs CSI300 (or universe) daily return
      3. ``cne6_momentum``: trailing 252d ex-21d cumulative return
      4. ``cne6_volatility``: trailing 252d market-model residual volatility
      5. ``cne6_value``: equal-weight composite of standardized ``BP`` and ``EP_TTM``
      6. ``cne6_liquidity``: 21d/63d turnover and negated Amihud illiquidity composite
    """
    cfg = config if config is not None else CNE6LiteConfig()
    if panel.is_empty():
        return panel.with_columns(
            *(pl.lit(None, dtype=pl.Float64).alias(c) for c in CNE6_STYLE_COLUMNS),
            pl.lit(None, dtype=pl.Float64).alias("daily_return"),
        )

    working = _prepare_exposure_panel(
        panel, benchmark_returns=benchmark_returns, mask_col=mask_col
    )
    working = _append_raw_style_columns(working, cfg=cfg)

    # Equal-weight composite Value (BP + EP_TTM) & Liquidity (turn + -Amihud)
    working = working.with_columns(
        *_cs_mad_zscore(
            "_raw_bp",
            eligible=pl.col("_eligible"),
            mad_multiplier=cfg.mad_multiplier,
            out_name="_z_bp",
        ),
        *_cs_mad_zscore(
            "_raw_ep",
            eligible=pl.col("_eligible"),
            mad_multiplier=cfg.mad_multiplier,
            out_name="_z_ep",
        ),
        *_cs_mad_zscore(
            "_raw_turn_s",
            eligible=pl.col("_eligible"),
            mad_multiplier=cfg.mad_multiplier,
            out_name="_z_turn_s",
        ),
        *_cs_mad_zscore(
            "_raw_turn_l",
            eligible=pl.col("_eligible"),
            mad_multiplier=cfg.mad_multiplier,
            out_name="_z_turn_l",
        ),
        *_cs_mad_zscore(
            "_raw_amihud_liq",
            eligible=pl.col("_eligible"),
            mad_multiplier=cfg.mad_multiplier,
            out_name="_z_amihud",
        ),
    )

    working = working.with_columns(
        pl.mean_horizontal("_z_bp", "_z_ep").alias("_raw_value"),
        pl.mean_horizontal("_z_turn_s", "_z_turn_l", "_z_amihud").alias(
            "_raw_liquidity"
        ),
    )

    for style_name in CNE6_STYLE_NAMES:
        working = _standardize_style_column(
            working,
            f"_raw_{style_name}",
            f"cne6_{style_name}",
            mad_multiplier=cfg.mad_multiplier,
        )

    # Barra CNE6 collinearity control: orthogonalize Volatility against
    # (Beta, Size) and Liquidity against Size, then re-standardize.
    working = _orthogonalize_style_against(
        working,
        target_col="cne6_volatility",
        control_cols=("cne6_beta", "cne6_size"),
        mad_multiplier=cfg.mad_multiplier,
    )
    working = _orthogonalize_style_against(
        working,
        target_col="cne6_liquidity",
        control_cols=("cne6_size",),
        mad_multiplier=cfg.mad_multiplier,
    )

    keep_original = [
        c for c in panel.columns if c not in CNE6_STYLE_COLUMNS and c != "daily_return"
    ]
    return working.select(
        *keep_original,
        pl.col("_daily_ret").alias("daily_return"),
        *CNE6_STYLE_COLUMNS,
    )


def _solve_wls_cross_section(
    *,
    y: np.ndarray,
    industries: Sequence[str],
    styles: np.ndarray,
    weights: np.ndarray,
) -> tuple[float, dict[str, float], np.ndarray, np.ndarray]:
    """Solve Barra WLS: y = f_country + D_ind f_ind + S f_style + u."""
    unique_inds = sorted(set(industries))
    ind_to_idx = {name: idx for idx, name in enumerate(unique_inds)}
    n_obs = len(y)
    n_ind = len(unique_inds)
    n_styles = styles.shape[1]

    w_clean = np.where(np.isfinite(weights) & (weights > 0.0), weights, 0.0)
    if float(np.sum(w_clean)) <= _ZERO_TOL:
        w_clean = np.ones(n_obs, dtype=np.float64)
    w_norm = w_clean / float(np.sum(w_clean))
    sqrt_w = np.sqrt(w_norm)

    # Industry WLS weight sums W_k = sum_{i in k} w_i
    ind_weights = np.zeros(n_ind, dtype=np.float64)
    row_ind_idx = np.empty(n_obs, dtype=np.int64)
    for row_idx, ind_name in enumerate(industries):
        k = ind_to_idx[ind_name]
        row_ind_idx[row_idx] = k
        ind_weights[k] += float(w_norm[row_idx])

    if n_ind <= 1:
        design = np.zeros((n_obs, 1 + n_styles), dtype=np.float64)
        design[:, 0] = 1.0
        design[:, 1:] = styles
        coeffs, *_ = np.linalg.lstsq(design * sqrt_w[:, None], y * sqrt_w, rcond=None)
        country_ret = float(coeffs[0])
        ind_returns = dict.fromkeys(unique_inds, 0.0)
        style_returns = coeffs[1:]
        residuals = y - (design @ coeffs)
        return country_ret, ind_returns, style_returns, residuals

    # Eliminate pivot industry p (largest weight) via f_p = -sum_{k!=p} (W_k/W_p) f_k
    pivot_idx = int(np.argmax(ind_weights))
    pivot_w = max(float(ind_weights[pivot_idx]), _ZERO_TOL)
    free_inds = [k for k in range(n_ind) if k != pivot_idx]
    free_pos = {k: pos for pos, k in enumerate(free_inds)}

    n_free = len(free_inds)
    design = np.zeros((n_obs, 1 + n_free + n_styles), dtype=np.float64)
    design[:, 0] = 1.0
    for row_idx in range(n_obs):
        k = int(row_ind_idx[row_idx])
        if k == pivot_idx:
            for pos, fk in enumerate(free_inds):
                design[row_idx, 1 + pos] = -float(ind_weights[fk]) / pivot_w
        else:
            design[row_idx, 1 + free_pos[k]] = 1.0
    design[:, 1 + n_free :] = styles

    coeffs, *_ = np.linalg.lstsq(design * sqrt_w[:, None], y * sqrt_w, rcond=None)
    fitted = design @ coeffs
    residuals = y - fitted

    country_ret = float(coeffs[0])
    ind_returns: dict[str, float] = {}
    pivot_accum = 0.0
    for pos, fk in enumerate(free_inds):
        val = float(coeffs[1 + pos])
        ind_returns[unique_inds[fk]] = val
        pivot_accum += float(ind_weights[fk]) * val
    ind_returns[unique_inds[pivot_idx]] = -pivot_accum / pivot_w
    style_returns = coeffs[1 + n_free :]
    return country_ret, ind_returns, style_returns, residuals


def _estimate_factor_covariance(
    factor_returns: pl.DataFrame,
    factor_names: tuple[str, ...],
    *,
    lookback: int,
    min_observations: int,
) -> tuple[np.ndarray | None, float | None, float | None]:
    """Estimate strictly PD factor covariance via ShrinkageCovarianceEstimator."""
    if factor_returns.is_empty() or not factor_names:
        return None, None, None
    n_rows = factor_returns.height
    eff_min = max(_MIN_COV_ROWS, min(min_observations, n_rows))
    if n_rows < eff_min:
        return None, None, None

    ordered = factor_returns.sort("trade_date").tail(lookback)
    if ordered.height < _MIN_COV_ROWS:
        return None, None, None

    dates_list = ordered["trade_date"].to_list()
    max_day = max(dates_list)
    decision_dt = datetime(
        max_day.year, max_day.month, max_day.day, 0, 0, tzinfo=UTC
    ) + timedelta(days=1)
    evidence = RiskEstimationEvidence(
        decision_time=decision_dt,
        knowledge_cutoff=decision_dt,
        publication_cutoff=decision_dt,
        source_snapshot_ids=("cne6_lite_wls",),
    )

    inst_ids = tuple(InstrumentId(idx + 1) for idx in range(len(factor_names)))
    obs_times = [
        datetime(d.year, d.month, d.day, 15, 0, tzinfo=UTC) for d in dates_list
    ]
    long_parts: list[pl.DataFrame] = []
    for idx, fname in enumerate(factor_names):
        vals = ordered[fname].cast(pl.Float64, strict=False).fill_null(0.0).to_list()
        long_parts.append(
            pl.DataFrame(
                {
                    "instrument_id": [int(inst_ids[idx])] * len(dates_list),
                    "observation_time": obs_times,
                    "knowledge_time": obs_times,
                    "publication_time": obs_times,
                    "source_snapshot_id": ["cne6_lite_wls"] * len(dates_list),
                    "return": vals,
                }
            )
        )
    long_df = pl.concat(long_parts)
    estimator = ShrinkageCovarianceEstimator()
    try:
        est = estimator.estimate(
            ReturnMatrixRequest(
                frame=long_df,
                instrument_ids=inst_ids,
                evidence=evidence,
                lookback_sessions=max(lookback, ordered.height),
                min_observations=min(eff_min, ordered.height),
            )
        )
    except RiskEstimationError:
        return None, None, None
    eigvals = np.linalg.eigvalsh(est.covariance)
    return est.covariance, est.shrinkage, float(np.min(eigvals))


def _estimate_ewma_bayesian_specific_variance(
    residuals_df: pl.DataFrame,
    *,
    lookback: int,
    halflife: float,
    shrinkage_q: float,
) -> dict[int, float]:
    """Estimate EWMA specific variance with empirical-Bayes shrinkage."""
    if residuals_df.is_empty():
        return {}
    recent_dates = (
        residuals_df.select("trade_date")
        .unique()
        .sort("trade_date")
        .tail(lookback)["trade_date"]
        .to_list()
    )
    if not recent_dates:
        return {}
    n_dates = len(recent_dates)
    decay = 0.5 ** (1.0 / max(1.0, float(halflife)))
    date_weight = {
        td: float(decay ** (n_dates - 1 - idx)) for idx, td in enumerate(recent_dates)
    }
    windowed = residuals_df.filter(pl.col("trade_date").is_in(recent_dates)).sort(
        ["instrument_id", "trade_date"]
    )
    raw_var_by_iid: dict[int, tuple[float, int]] = {}
    for part in windowed.partition_by("instrument_id", maintain_order=True):
        iid = int(part["instrument_id"][0])
        u = part["specific_return"].to_numpy().astype(np.float64)
        w = np.asarray(
            [date_weight.get(td, 0.0) for td in part["trade_date"].to_list()],
            dtype=np.float64,
        )
        valid = np.isfinite(u) & (w > 0.0)
        u_v = u[valid]
        w_v = w[valid]
        cnt = int(u_v.size)
        if cnt < _MIN_COV_ROWS:
            raw_var_by_iid[iid] = (_DEFAULT_SPECIFIC_VARIANCE, cnt)
            continue
        w_sum = float(np.sum(w_v))
        if w_sum <= _ZERO_TOL:
            raw_var_by_iid[iid] = (_DEFAULT_SPECIFIC_VARIANCE, cnt)
            continue
        wn = w_v / w_sum
        mu = float(np.sum(wn * u_v))
        denom = max(1.0 - float(np.sum(wn**2)), 1e-6)
        ew_var = float(np.sum(wn * ((u_v - mu) ** 2))) / denom
        if math.isfinite(ew_var) and ew_var > 0.0:
            raw_var_by_iid[iid] = (max(ew_var, _MIN_SPECIFIC_VARIANCE), cnt)
        else:
            raw_var_by_iid[iid] = (_DEFAULT_SPECIFIC_VARIANCE, cnt)

    # Empirical-Bayes shrinkage of raw specific std toward cross-sectional median
    valid_stds = [
        math.sqrt(v) for v, c in raw_var_by_iid.values() if c >= _MIN_COV_ROWS
    ]
    prior_std = (
        float(np.median(valid_stds))
        if valid_stds
        else math.sqrt(_DEFAULT_SPECIFIC_VARIANCE)
    )
    cross_std = (
        math.sqrt(max(float(np.var(valid_stds)), 0.0))
        if len(valid_stds) >= _MIN_COV_ROWS
        else 0.0
    )
    q_val = max(0.0, float(shrinkage_q))
    shrunk: dict[int, float] = {}
    for iid, (raw_v, cnt) in raw_var_by_iid.items():
        if cnt < _MIN_COV_ROWS:
            shrunk[iid] = max(prior_std**2, _MIN_SPECIFIC_VARIANCE)
            continue
        s_i = math.sqrt(raw_v)
        abs_diff = abs(s_i - prior_std)
        if q_val > 0.0 and (cross_std > _ZERO_TOL or abs_diff > _ZERO_TOL):
            # Barra CNE6/USE4 empirical-Bayes shrinkage: extreme noisy outliers
            # (larger |s_i - prior_std|) shrink MORE strongly toward prior_std.
            sample_scale = math.sqrt(max(1.0, float(lookback)) / float(max(cnt, 1)))
            numer = q_val * abs_diff * sample_scale
            nu = numer / (numer + cross_std + _ZERO_TOL)
            nu = max(0.0, min(0.5, nu))
            s_post = (1.0 - nu) * s_i + nu * prior_std
        else:
            s_post = s_i
        shrunk[iid] = max(s_post**2, _MIN_SPECIFIC_VARIANCE)
    return shrunk


def _empty_cne6_model_result(exposures: pl.DataFrame) -> CNE6LiteModelResult:
    return CNE6LiteModelResult(
        exposures=exposures,
        factor_returns=pl.DataFrame(schema={"trade_date": pl.Date}),
        specific_residuals=pl.DataFrame(
            schema={
                "trade_date": pl.Date,
                "instrument_id": pl.Int64,
                "specific_return": pl.Float64,
            }
        ),
        factor_names=(),
        industry_names=(),
        style_names=CNE6_STYLE_NAMES,
        factor_covariance=None,
        specific_variance={},
        shrinkage=None,
        min_eigenvalue=None,
        n_dates=0,
    )


def _run_daily_wls_regressions(
    valid_df: pl.DataFrame,
    *,
    prev_style_cols: Sequence[str],
    min_cross_section: int,
) -> tuple[set[str], list[dict[str, object]], list[dict[str, object]]]:
    all_inds: set[str] = set()
    daily_factor_rows: list[dict[str, object]] = []
    residual_rows: list[dict[str, object]] = []

    for part in valid_df.partition_by("trade_date", maintain_order=True):
        if part.height < min_cross_section:
            continue
        td = part["trade_date"][0]
        y = part["daily_return"].to_numpy().astype(np.float64)
        inds = [str(v or "Unclassified") for v in part["_prev_ind"].to_list()]
        styles_mat = np.column_stack(
            [part[pcol].to_numpy().astype(np.float64) for pcol in prev_style_cols]
        )
        raw_mv = part["_prev_mv"].fill_null(0.0).to_numpy().astype(np.float64)
        weights = np.sqrt(np.maximum(raw_mv, 0.0))

        country_ret, ind_ret_map, style_rets, res = _solve_wls_cross_section(
            y=y,
            industries=inds,
            styles=styles_mat,
            weights=weights,
        )
        all_inds.update(ind_ret_map)
        row_dict: dict[str, object] = {"trade_date": td, "country": country_ret}
        for ind_name, val in ind_ret_map.items():
            row_dict[f"ind:{ind_name}"] = val
        for idx, s_name in enumerate(CNE6_STYLE_NAMES):
            row_dict[f"style:{s_name}"] = float(style_rets[idx])
        daily_factor_rows.append(row_dict)

        iids = part["instrument_id"].to_list()
        for iid, u_val in zip(iids, res.tolist(), strict=True):
            residual_rows.append(
                {
                    "trade_date": td,
                    "instrument_id": int(iid),
                    "specific_return": float(u_val),
                }
            )
    return all_inds, daily_factor_rows, residual_rows


def estimate_cne6_lite_model(
    panel: pl.DataFrame,
    *,
    benchmark_returns: pl.DataFrame | None = None,
    config: CNE6LiteConfig | None = None,
    mask_col: str | None = "__tradable_mask__",
    as_of_date: date | None = None,
) -> CNE6LiteModelResult:
    """
    Estimate daily CNE6-Lite WLS style/industry returns, residuals & PD covariance.

    Strictly causal: exposures from ``t-1`` (known at ``POST_CLOSE(t-1)``) explain
    returns realized on ``t``. When ``as_of_date`` is supplied, all rows with
    ``trade_date > as_of_date`` are truncated before computation.
    """
    cfg = config if config is not None else CNE6LiteConfig()
    scoped_panel = (
        panel.filter(pl.col("trade_date") <= as_of_date)
        if as_of_date is not None and not panel.is_empty()
        else panel
    )
    scoped_bench = (
        benchmark_returns.filter(pl.col("trade_date") <= as_of_date)
        if as_of_date is not None
        and benchmark_returns is not None
        and not benchmark_returns.is_empty()
        else benchmark_returns
    )

    exposures = compute_cne6_lite_exposures(
        scoped_panel,
        benchmark_returns=scoped_bench,
        config=cfg,
        mask_col=mask_col,
    )
    if exposures.is_empty():
        return _empty_cne6_model_result(exposures)

    mv_col = _first_present(
        exposures.columns,
        ("float_market_cap", "eq.float_market_cap", "circ_mv", "eq.circ_mv"),
    )
    ind_col = _first_present(exposures.columns, ("industry", "eq.industry"))
    eligible_expr = (
        pl.col(mask_col).cast(pl.Boolean).fill_null(False)
        if mask_col is not None and mask_col in exposures.columns
        else pl.lit(True)
    )

    # Materialize eligibility/industry/mcap columns BEFORE .shift(1) so scalar
    # pl.lit(...) defaults never collapse to a length-1 null shift in Polars!
    prepared = exposures.sort(["instrument_id", "trade_date"]).with_columns(
        eligible_expr.alias("_cur_el"),
        (
            pl.col(ind_col).cast(pl.String).fill_null("Unclassified")
            if ind_col is not None
            else pl.lit("Unclassified")
        ).alias("_cur_ind"),
        (
            pl.col(mv_col).cast(pl.Float64, strict=False)
            if mv_col is not None
            else pl.lit(1.0, dtype=pl.Float64)
        ).alias("_cur_mv"),
    )

    # Shift exposures, industry, circ_mv, and eligibility strictly by 1 session
    # per instrument so day-t WLS uses ONLY information known at POST_CLOSE(t-1).
    reg_df = prepared.with_columns(
        pl.col("_cur_el")
        .shift(1)
        .over("instrument_id")
        .fill_null(False)
        .alias("_prev_el"),
        pl.col("_cur_ind").shift(1).over("instrument_id").alias("_prev_ind"),
        pl.col("_cur_mv").shift(1).over("instrument_id").alias("_prev_mv"),
        *(
            pl.col(col).shift(1).over("instrument_id").alias(f"_prev_{col}")
            for col in CNE6_STYLE_COLUMNS
        ),
    )

    prev_style_cols = [f"_prev_{c}" for c in CNE6_STYLE_COLUMNS]
    valid_mask = pl.col("_prev_el") & pl.col("daily_return").is_finite()
    for pcol in prev_style_cols:
        valid_mask = valid_mask & pl.col(pcol).is_finite()
    valid_df = reg_df.filter(valid_mask).sort(["trade_date", "instrument_id"])
    if valid_df.is_empty():
        return _empty_cne6_model_result(exposures)

    all_inds, daily_factor_rows, residual_rows = _run_daily_wls_regressions(
        valid_df,
        prev_style_cols=prev_style_cols,
        min_cross_section=cfg.min_cross_section,
    )
    if not daily_factor_rows:
        return _empty_cne6_model_result(exposures)

    industry_names = tuple(sorted(all_inds))
    factor_names = (
        "country",
        *(f"ind:{ind}" for ind in industry_names),
        *(f"style:{s}" for s in CNE6_STYLE_NAMES),
    )
    normalized_rows = [
        {
            "trade_date": r["trade_date"],
            **{fn: _as_float(r.get(fn)) for fn in factor_names},
        }
        for r in daily_factor_rows
    ]
    factor_returns_df = pl.DataFrame(
        normalized_rows,
        schema={"trade_date": pl.Date, **dict.fromkeys(factor_names, pl.Float64)},
    ).sort("trade_date")
    residuals_df = pl.DataFrame(
        residual_rows,
        schema={
            "trade_date": pl.Date,
            "instrument_id": pl.Int64,
            "specific_return": pl.Float64,
        },
    ).sort(["trade_date", "instrument_id"])

    factor_cov, shrinkage, min_eig = _estimate_factor_covariance(
        factor_returns_df,
        factor_names,
        lookback=cfg.covariance_lookback,
        min_observations=cfg.min_covariance_obs,
    )

    specific_variance = _estimate_ewma_bayesian_specific_variance(
        residuals_df,
        lookback=cfg.covariance_lookback,
        halflife=cfg.specific_halflife,
        shrinkage_q=cfg.bayesian_shrinkage_q,
    )

    return CNE6LiteModelResult(
        exposures=exposures,
        factor_returns=factor_returns_df,
        specific_residuals=residuals_df,
        factor_names=factor_names,
        industry_names=industry_names,
        style_names=CNE6_STYLE_NAMES,
        factor_covariance=factor_cov,
        specific_variance=specific_variance,
        shrinkage=shrinkage,
        min_eigenvalue=min_eig,
        n_dates=factor_returns_df.height,
    )


def neutralize_factor_cne6_lite(
    panel: pl.DataFrame,
    *,
    factor_col: str = "factor_value",
    benchmark_returns: pl.DataFrame | None = None,
    config: CNE6LiteConfig | None = None,
    mask_col: str | None = "__tradable_mask__",
) -> pl.DataFrame:
    """
    Neutralize ``factor_col`` via daily sqrt(circ_mv) WLS on SW L1 + 6 CNE6-Lite styles.

    Strictly causal: only contemporaneous exposures built from data ``<= trade_date``
    are used on each date.
    """
    if panel.is_empty() or factor_col not in panel.columns:
        return panel

    has_all_styles = all(col in panel.columns for col in CNE6_STYLE_COLUMNS)
    working = (
        panel
        if has_all_styles
        else compute_cne6_lite_exposures(
            panel,
            benchmark_returns=benchmark_returns,
            config=config,
            mask_col=mask_col,
        )
    )
    mv_col = _first_present(
        working.columns,
        ("float_market_cap", "eq.float_market_cap", "circ_mv", "eq.circ_mv"),
    )
    ind_col = _first_present(working.columns, ("industry", "eq.industry"))
    eligible_expr = (
        pl.col(mask_col).cast(pl.Boolean).fill_null(False)
        if mask_col is not None and mask_col in working.columns
        else pl.lit(True)
    )

    indexed = working.with_row_index("__cne6_row_idx").with_columns(
        eligible_expr.alias("__cne6_el"),
        (
            pl.col(ind_col).cast(pl.String).fill_null("Unclassified")
            if ind_col is not None
            else pl.lit("Unclassified")
        ).alias("__cne6_ind"),
        (
            pl.col(mv_col).cast(pl.Float64, strict=False)
            if mv_col is not None
            else pl.lit(1.0, dtype=pl.Float64)
        ).alias("__cne6_mv"),
    )

    residual_values: list[float | None] = [None] * indexed.height
    for part in indexed.partition_by("trade_date", maintain_order=True):
        row_indices = part["__cne6_row_idx"].to_list()
        f_vals = part[factor_col].cast(pl.Float64, strict=False).to_list()
        el_vals = part["__cne6_el"].to_list()
        inds_all = part["__cne6_ind"].to_list()
        mv_all = part["__cne6_mv"].to_list()
        style_cols = [
            part[col].cast(pl.Float64, strict=False).to_list()
            for col in CNE6_STYLE_COLUMNS
        ]

        valid_positions: list[int] = []
        for pos in range(len(row_indices)):
            fv = f_vals[pos]
            if not el_vals[pos] or fv is None or not math.isfinite(float(fv)):
                continue
            if all(
                style_cols[s_idx][pos] is not None
                and math.isfinite(float(style_cols[s_idx][pos]))
                for s_idx in range(len(CNE6_STYLE_COLUMNS))
            ):
                valid_positions.append(pos)

        if not valid_positions:
            continue

        y = np.array([float(f_vals[p]) for p in valid_positions], dtype=np.float64)
        inds = [str(inds_all[p] or "Unclassified") for p in valid_positions]
        styles_mat = np.array(
            [
                [
                    float(style_cols[s_idx][p])
                    for s_idx in range(len(CNE6_STYLE_COLUMNS))
                ]
                for p in valid_positions
            ],
            dtype=np.float64,
        )
        raw_mv = np.array(
            [
                float(mv_all[p])
                if mv_all[p] is not None and math.isfinite(float(mv_all[p]))
                else 0.0
                for p in valid_positions
            ],
            dtype=np.float64,
        )
        weights = np.sqrt(np.maximum(raw_mv, 0.0))
        _, _, _, res = _solve_wls_cross_section(
            y=y,
            industries=inds,
            styles=styles_mat,
            weights=weights,
        )
        for pos, r_val in zip(valid_positions, res.tolist(), strict=True):
            residual_values[int(row_indices[pos])] = float(r_val)

    out_cols = list(panel.columns)
    updated = working.with_columns(
        pl.Series(factor_col, residual_values, dtype=pl.Float64)
    )
    return updated.select(out_cols)


def project_asset_covariance_cne6_lite(
    model: CNE6LiteModelResult,
    instrument_ids: Sequence[int],
    *,
    as_of_date: date | None = None,
) -> np.ndarray | None:
    """
    Project CNE6-Lite factor covariance onto assets: ``Sigma = B Sigma_F B^T + Delta``.

    Returns a symmetric strictly positive-definite ``(N, N)`` daily covariance matrix,
    or ``None`` if ``model.factor_covariance`` is unavailable or no exposures exist.
    """
    if (
        model.factor_covariance is None
        or not instrument_ids
        or model.exposures.is_empty()
        or not model.factor_names
    ):
        return None

    exp = model.exposures
    if as_of_date is not None:
        exp = exp.filter(pl.col("trade_date") <= as_of_date)
    if exp.is_empty():
        return None

    ind_col = _first_present(exp.columns, ("industry", "eq.industry"))
    latest_by_iid = (
        exp.filter(pl.col("instrument_id").is_in(list(instrument_ids)))
        .sort(["instrument_id", "trade_date"])
        .group_by("instrument_id", maintain_order=True)
        .tail(1)
    )
    row_by_iid = {int(r["instrument_id"]): r for r in latest_by_iid.to_dicts()}

    factor_idx = {name: i for i, name in enumerate(model.factor_names)}
    n_assets = len(instrument_ids)
    n_factors = len(model.factor_names)
    b_mat = np.zeros((n_assets, n_factors), dtype=np.float64)
    delta = np.zeros(n_assets, dtype=np.float64)
    median_spec = (
        float(np.median(list(model.specific_variance.values())))
        if model.specific_variance
        else _DEFAULT_SPECIFIC_VARIANCE
    )

    for a_idx, iid in enumerate(instrument_ids):
        row = row_by_iid.get(int(iid))
        if row is not None:
            if "country" in factor_idx:
                b_mat[a_idx, factor_idx["country"]] = 1.0
            ind_val = (
                str(row.get(ind_col) or "Unclassified") if ind_col else "Unclassified"
            )
            ind_key = f"ind:{ind_val}"
            if ind_key in factor_idx:
                b_mat[a_idx, factor_idx[ind_key]] = 1.0
            for s_name in CNE6_STYLE_NAMES:
                val = row.get(f"cne6_{s_name}")
                s_key = f"style:{s_name}"
                if (
                    val is not None
                    and math.isfinite(float(val))
                    and s_key in factor_idx
                ):
                    b_mat[a_idx, factor_idx[s_key]] = float(val)
        delta[a_idx] = max(
            model.specific_variance.get(int(iid), median_spec),
            _MIN_SPECIFIC_VARIANCE,
        )

    cov = b_mat @ model.factor_covariance @ b_mat.T + np.diag(delta)
    cov = (cov + cov.T) / 2.0
    eigvals, eigvecs = np.linalg.eigh(cov)
    eigvals = np.maximum(eigvals, _MIN_SPECIFIC_VARIANCE)
    repaired = (eigvecs * eigvals) @ eigvecs.T
    return (repaired + repaired.T) / 2.0
