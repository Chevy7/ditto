"""PIT-safe real 4-quadrant macro regime series builder for Factor Lab."""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import date
from typing import Final, Literal

import polars as pl
from ditto_data.lake.query_service import LakeQueryService
from ditto_kernel.query_clock import QueryClock

__all__ = [
    "MacroRegimeDimension",
    "MacroRegimeSeriesResult",
    "build_macro_regime_series",
]

type MacroRegimeDimension = Literal["erp", "net_liquidity", "breadth", "volatility"]

_CSI300_CODE: Final[str] = "000300.SH"
_TRADING_DAYS_PER_YEAR: Final[float] = 244.0
_PERCENT_FALLBACK_THRESHOLD: Final[float] = 0.25
_ERP_LOOKBACK_DAYS: Final[int] = 1200
_ERP_TRAILING_WINDOW: Final[int] = 756
_ERP_MIN_PCT_OBS: Final[int] = 20
_ERP_HIGH_PCT: Final[float] = 0.67
_ERP_LOW_PCT: Final[float] = 0.33
_ERP_HIGH_LEVEL: Final[float] = 0.05
_ERP_LOW_LEVEL: Final[float] = 0.03
_LIQ_DELTA_WINDOW: Final[int] = 20
_LIQ_MIN_DELTA_OBS: Final[int] = 5
_LIQ_EXPAND_REL: Final[float] = 0.005
_BREADTH_STRONG: Final[float] = 0.55
_BREADTH_WEAK: Final[float] = 0.45
_VOL_HIGH: Final[float] = 0.22
_VOL_LOW: Final[float] = 0.14
_MIN_VOL_ROWS: Final[int] = 6
_SPREAD_TOL: Final[float] = 1e-6


@dataclass(frozen=True, slots=True)
class MacroRegimeSeriesResult:
    """PIT-safe daily macro regime classification plus honest fallback reason."""

    dimension: MacroRegimeDimension
    frame: pl.DataFrame
    fallback_reason: str | None = None


def _empty_regime_frame() -> pl.DataFrame:
    return pl.DataFrame(schema={"trade_date": pl.Date, "regime": pl.String})


def _sub_days_clamped(day: date, days: int) -> date:
    if days <= 0:
        return day
    return date.fromordinal(max(date.min.toordinal(), day.toordinal() - days))


def _normalize_yield_decimal(value: float) -> float:
    return value / 100.0 if abs(value) >= _PERCENT_FALLBACK_THRESHOLD else value


def _normalize_fred_billions(value: float, series_id: str, unit: str | None) -> float:
    if unit is not None:
        lower = unit.strip().lower()
        if "million" in lower or "百万" in lower:
            return value / 1000.0
        if "trillion" in lower or "万亿" in lower:
            return value * 1000.0
        if "billion" in lower or "十亿" in lower:
            return value
    if series_id.upper() in {"WALCL", "WTREGEN"}:
        return value / 1000.0
    return value


def _classify_erp_point(val: float, window: list[float]) -> str:
    spread = max(window) - min(window)
    if len(window) >= _ERP_MIN_PCT_OBS and spread > _SPREAD_TOL:
        less = sum(1 for x in window if x < val)
        equal = sum(1 for x in window if x == val)
        pct = (less + 0.5 * equal) / float(len(window))
        if pct >= _ERP_HIGH_PCT:
            return "erp_high"
        if pct <= _ERP_LOW_PCT:
            return "erp_low"
        return "erp_mid"
    if val >= _ERP_HIGH_LEVEL:
        return "erp_high"
    if val <= _ERP_LOW_LEVEL:
        return "erp_low"
    return "erp_mid"


def _build_erp_regimes(
    lake_query: LakeQueryService,
    *,
    clock: QueryClock,
    start_date: date,
    end_date: date,
) -> MacroRegimeSeriesResult:
    padded_start = _sub_days_clamped(start_date, _ERP_LOOKBACK_DAYS)
    val_df = lake_query.query(
        "idx_valuation_daily",
        clock=clock,
        start_date=padded_start,
        end_date=end_date,
    )
    cn_df = lake_query.query(
        "macro_cn_indicators_pit",
        clock=clock,
        start_date=padded_start,
        end_date=end_date,
    )
    if val_df.is_empty() or cn_df.is_empty():
        return MacroRegimeSeriesResult(
            dimension="erp",
            frame=_empty_regime_frame(),
            fallback_reason="macro_erp_data_unavailable",
        )

    csi = (
        val_df.filter(
            (pl.col("index_code") == _CSI300_CODE)
            & pl.col("pe_ttm").is_not_null()
            & (pl.col("pe_ttm") > 0.0)
        )
        .select(
            "trade_date",
            (1.0 / pl.col("pe_ttm").cast(pl.Float64, strict=False)).alias("_ey"),
        )
        .unique(subset=["trade_date"], keep="last")
        .sort("trade_date")
    )
    cn_10y = (
        cn_df.filter(
            pl.col("indicator_code")
            .cast(pl.String)
            .str.to_lowercase()
            .is_in(["cn_bond_yield_10y", "cn_10y", "cn_bond_10y", "cgb_10y"])
            & pl.col("value").is_not_null()
        )
        .with_columns(
            pl.coalesce(pl.col("available_date"), pl.col("obs_date")).alias(
                "_avail_date"
            ),
            pl.col("value").cast(pl.Float64, strict=False).alias("_raw_y"),
        )
        .drop_nulls(["_avail_date", "_raw_y"])
        .sort(["_avail_date", "obs_date"])
        .unique(subset=["_avail_date"], keep="last")
        .select(
            "_avail_date",
            pl.when(pl.col("_raw_y").abs() >= _PERCENT_FALLBACK_THRESHOLD)
            .then(pl.col("_raw_y") / 100.0)
            .otherwise(pl.col("_raw_y"))
            .alias("_cn_10y"),
        )
        .sort("_avail_date")
    )
    if csi.is_empty() or cn_10y.is_empty():
        return MacroRegimeSeriesResult(
            dimension="erp",
            frame=_empty_regime_frame(),
            fallback_reason="macro_erp_data_unavailable",
        )

    grid = _load_trading_date_grid(
        lake_query, clock=clock, start_date=padded_start, end_date=end_date
    )
    if grid.is_empty():
        grid = (
            pl.concat(
                [
                    csi.select("trade_date"),
                    cn_10y.select(pl.col("_avail_date").alias("trade_date")),
                ],
                how="vertical",
            )
            .unique()
            .sort("trade_date")
        )
    csi_for_join = csi.rename({"trade_date": "_val_date"})
    joined = (
        grid.join_asof(
            csi_for_join,
            left_on="trade_date",
            right_on="_val_date",
            strategy="backward",
            allow_exact_matches=False,
        )
        .join_asof(
            cn_10y,
            left_on="trade_date",
            right_on="_avail_date",
            strategy="backward",
        )
        .filter(pl.col("_cn_10y").is_finite() & pl.col("_ey").is_finite())
        .with_columns((pl.col("_ey") - pl.col("_cn_10y")).alias("_erp"))
        .sort("trade_date")
    )
    if joined.is_empty():
        return MacroRegimeSeriesResult(
            dimension="erp",
            frame=_empty_regime_frame(),
            fallback_reason="macro_erp_data_unavailable",
        )

    dates_list = joined["trade_date"].to_list()
    erp_vals = joined["_erp"].to_list()
    out_dates: list[date] = []
    out_regimes: list[str] = []
    for idx, (td, val) in enumerate(zip(dates_list, erp_vals, strict=True)):
        if td < start_date or td > end_date:
            continue
        win_start = max(0, idx - _ERP_TRAILING_WINDOW + 1)
        out_dates.append(td)
        out_regimes.append(_classify_erp_point(val, erp_vals[win_start : idx + 1]))

    if not out_dates:
        return MacroRegimeSeriesResult(
            dimension="erp",
            frame=_empty_regime_frame(),
            fallback_reason="macro_erp_data_unavailable",
        )
    return MacroRegimeSeriesResult(
        dimension="erp",
        frame=pl.DataFrame(
            {"trade_date": out_dates, "regime": out_regimes},
            schema={"trade_date": pl.Date, "regime": pl.String},
        ),
        fallback_reason=None,
    )


def _extract_fred_billions_frame(
    fred_df: pl.DataFrame,
    *,
    series_id: str,
    col_name: str,
) -> pl.DataFrame:
    if fred_df.is_empty():
        return pl.DataFrame(schema={"_vis_date": pl.Date, col_name: pl.Float64})
    sid_upper = series_id.upper()
    sub = fred_df.filter(
        (pl.col("series_id").cast(pl.String).str.to_uppercase() == sid_upper)
        & pl.col("value").is_not_null()
        & pl.col("obs_date").is_not_null()
    )
    if sub.is_empty():
        return pl.DataFrame(schema={"_vis_date": pl.Date, col_name: pl.Float64})
    vis_expr = (
        pl.when(pl.col("realtime_start").is_not_null())
        .then(
            pl.max_horizontal(
                pl.col("obs_date").cast(pl.Date),
                pl.col("realtime_start").cast(pl.Date),
            )
        )
        .otherwise(pl.col("obs_date").cast(pl.Date))
        .alias("_vis_date")
    )
    rows_out: list[tuple[date, float]] = []
    ordered = sub.with_columns(vis_expr).sort(["_vis_date", "obs_date"])
    for row in ordered.select("_vis_date", "value", "unit").iter_rows(named=True):
        vd = row["_vis_date"]
        raw_v = row["value"]
        if not isinstance(vd, date) or raw_v is None:
            continue
        val = float(raw_v)
        if not math.isfinite(val):
            continue
        unit = str(row["unit"]) if row["unit"] is not None else None
        rows_out.append((vd, _normalize_fred_billions(val, sid_upper, unit)))
    if not rows_out:
        return pl.DataFrame(schema={"_vis_date": pl.Date, col_name: pl.Float64})
    return (
        pl.DataFrame(
            {
                "_vis_date": [r[0] for r in rows_out],
                col_name: [r[1] for r in rows_out],
            },
            schema={"_vis_date": pl.Date, col_name: pl.Float64},
        )
        .unique(subset=["_vis_date"], keep="last")
        .sort("_vis_date")
    )


def _load_trading_date_grid(
    lake_query: LakeQueryService,
    *,
    clock: QueryClock,
    start_date: date,
    end_date: date,
) -> pl.DataFrame:
    for dataset in ("idx_bars_daily", "eq_bars_daily"):
        df = lake_query.query(
            dataset, clock=clock, start_date=start_date, end_date=end_date
        )
        if not df.is_empty() and "trade_date" in df.columns:
            return df.select("trade_date").unique().sort("trade_date")
    return pl.DataFrame(schema={"trade_date": pl.Date})


def _asof_join_fred_col(
    grid: pl.DataFrame,
    series_df: pl.DataFrame,
    *,
    col_name: str,
    default_if_empty: float | None,
) -> pl.DataFrame:
    if series_df.is_empty():
        if default_if_empty is None:
            return grid.with_columns(pl.lit(None, dtype=pl.Float64).alias(col_name))
        return grid.with_columns(pl.lit(default_if_empty).alias(col_name))
    return grid.join_asof(
        series_df,
        left_on="trade_date",
        right_on="_vis_date",
        strategy="backward",
        allow_exact_matches=False,
    ).drop("_vis_date")


def _classify_net_liquidity_point(
    idx: int,
    curr: float,
    liq_vals: list[float],
) -> str:
    lag = min(_LIQ_DELTA_WINDOW, idx)
    if lag < _LIQ_MIN_DELTA_OBS:
        return "liquidity_neutral"
    prev = liq_vals[idx - lag]
    rel_chg = (curr - prev) / max(abs(prev), 1.0)
    if rel_chg > _LIQ_EXPAND_REL:
        return "liquidity_expanding"
    if rel_chg < -_LIQ_EXPAND_REL:
        return "liquidity_contracting"
    return "liquidity_neutral"


def _build_net_liquidity_regimes(
    lake_query: LakeQueryService,
    *,
    clock: QueryClock,
    start_date: date,
    end_date: date,
) -> MacroRegimeSeriesResult:
    padded_start = _sub_days_clamped(start_date, 120)
    fred_df = lake_query.query(
        "macro_us_indicators_pit",
        clock=clock,
        start_date=padded_start,
        end_date=end_date,
    )
    walcl = _extract_fred_billions_frame(fred_df, series_id="WALCL", col_name="_walcl")
    grid = _load_trading_date_grid(
        lake_query, clock=clock, start_date=padded_start, end_date=end_date
    )
    if walcl.is_empty() or grid.is_empty():
        return MacroRegimeSeriesResult(
            dimension="net_liquidity",
            frame=_empty_regime_frame(),
            fallback_reason="macro_net_liquidity_data_unavailable",
        )
    wtregen = _extract_fred_billions_frame(
        fred_df, series_id="WTREGEN", col_name="_wtregen"
    )
    rrp = _extract_fred_billions_frame(fred_df, series_id="RRPONTSYD", col_name="_rrp")

    # Strict PIT visibility: US FRED series visible on first CN trading day > obs_date
    aligned = _asof_join_fred_col(grid, walcl, col_name="_walcl", default_if_empty=None)
    aligned = _asof_join_fred_col(
        aligned, wtregen, col_name="_wtregen", default_if_empty=0.0
    )
    aligned = _asof_join_fred_col(aligned, rrp, col_name="_rrp", default_if_empty=0.0)

    valid = (
        aligned.filter(pl.col("_walcl").is_finite())
        .with_columns(
            (
                pl.col("_walcl")
                - pl.col("_wtregen").fill_null(0.0)
                - pl.col("_rrp").fill_null(0.0)
            ).alias("_net_liq")
        )
        .sort("trade_date")
    )
    if valid.is_empty():
        return MacroRegimeSeriesResult(
            dimension="net_liquidity",
            frame=_empty_regime_frame(),
            fallback_reason="macro_net_liquidity_data_unavailable",
        )

    dates_list = valid["trade_date"].to_list()
    liq_vals = valid["_net_liq"].to_list()
    out_dates: list[date] = []
    out_regimes: list[str] = []
    for idx, (td, curr) in enumerate(zip(dates_list, liq_vals, strict=True)):
        if td < start_date or td > end_date:
            continue
        out_dates.append(td)
        out_regimes.append(_classify_net_liquidity_point(idx, curr, liq_vals))

    if not out_dates:
        return MacroRegimeSeriesResult(
            dimension="net_liquidity",
            frame=_empty_regime_frame(),
            fallback_reason="macro_net_liquidity_data_unavailable",
        )
    return MacroRegimeSeriesResult(
        dimension="net_liquidity",
        frame=pl.DataFrame(
            {"trade_date": out_dates, "regime": out_regimes},
            schema={"trade_date": pl.Date, "regime": pl.String},
        ),
        fallback_reason=None,
    )


def _build_breadth_regimes(
    lake_query: LakeQueryService,
    *,
    clock: QueryClock,
    start_date: date,
    end_date: date,
) -> MacroRegimeSeriesResult:
    padded_start = _sub_days_clamped(start_date, 30)
    eq_df = lake_query.query(
        "eq_bars_daily",
        clock=clock,
        start_date=padded_start,
        end_date=end_date,
    )
    if eq_df.is_empty() or not {"trade_date", "close", "pre_close"}.issubset(
        eq_df.columns
    ):
        return MacroRegimeSeriesResult(
            dimension="breadth",
            frame=_empty_regime_frame(),
            fallback_reason="macro_breadth_data_unavailable",
        )
    daily_breadth = (
        eq_df.filter(
            pl.col("close").is_finite()
            & pl.col("pre_close").is_finite()
            & (pl.col("pre_close") > 0.0)
        )
        .group_by("trade_date")
        .agg(
            (
                (pl.col("close") > pl.col("pre_close")).sum().cast(pl.Float64)
                / pl.len().cast(pl.Float64)
            ).alias("_adv_ratio")
        )
        .sort("trade_date")
        .with_columns(
            pl.col("_adv_ratio")
            .rolling_mean(window_size=5, min_samples=1)
            .alias("_smooth_adv")
        )
        .filter(
            (pl.col("trade_date") >= start_date) & (pl.col("trade_date") <= end_date)
        )
        .select(
            "trade_date",
            pl.when(pl.col("_smooth_adv") >= _BREADTH_STRONG)
            .then(pl.lit("breadth_strong"))
            .when(pl.col("_smooth_adv") <= _BREADTH_WEAK)
            .then(pl.lit("breadth_weak"))
            .otherwise(pl.lit("breadth_neutral"))
            .alias("regime"),
        )
    )
    if daily_breadth.is_empty():
        return MacroRegimeSeriesResult(
            dimension="breadth",
            frame=_empty_regime_frame(),
            fallback_reason="macro_breadth_data_unavailable",
        )
    return MacroRegimeSeriesResult(
        dimension="breadth",
        frame=daily_breadth,
        fallback_reason=None,
    )


def _build_volatility_regimes(
    lake_query: LakeQueryService,
    *,
    clock: QueryClock,
    start_date: date,
    end_date: date,
) -> MacroRegimeSeriesResult:
    padded_start = _sub_days_clamped(start_date, 90)
    idx_df = lake_query.query(
        "idx_bars_daily",
        clock=clock,
        start_date=padded_start,
        end_date=end_date,
    )
    if idx_df.is_empty() or not {"index_code", "trade_date", "close"}.issubset(
        idx_df.columns
    ):
        return MacroRegimeSeriesResult(
            dimension="volatility",
            frame=_empty_regime_frame(),
            fallback_reason="macro_volatility_data_unavailable",
        )
    csi = (
        idx_df.filter(
            (pl.col("index_code") == _CSI300_CODE)
            & pl.col("close").is_finite()
            & (pl.col("close") > 0.0)
        )
        .unique(subset=["trade_date"], keep="last")
        .sort("trade_date")
    )
    if csi.height < _MIN_VOL_ROWS:
        return MacroRegimeSeriesResult(
            dimension="volatility",
            frame=_empty_regime_frame(),
            fallback_reason="macro_volatility_data_unavailable",
        )
    ann_scale = math.sqrt(_TRADING_DAYS_PER_YEAR)
    vol_df = (
        csi.with_columns(
            (pl.col("close") / pl.col("close").shift(1) - 1.0).alias("_ret")
        )
        .with_columns(
            (
                pl.col("_ret").rolling_std(window_size=20, min_samples=5) * ann_scale
            ).alias("_ann_vol")
        )
        .filter(
            (pl.col("trade_date") >= start_date)
            & (pl.col("trade_date") <= end_date)
            & pl.col("_ann_vol").is_finite()
        )
        .select(
            "trade_date",
            pl.when(pl.col("_ann_vol") >= _VOL_HIGH)
            .then(pl.lit("vol_high"))
            .when(pl.col("_ann_vol") <= _VOL_LOW)
            .then(pl.lit("vol_low"))
            .otherwise(pl.lit("vol_normal"))
            .alias("regime"),
        )
    )
    if vol_df.is_empty():
        return MacroRegimeSeriesResult(
            dimension="volatility",
            frame=_empty_regime_frame(),
            fallback_reason="macro_volatility_data_unavailable",
        )
    return MacroRegimeSeriesResult(
        dimension="volatility",
        frame=vol_df,
        fallback_reason=None,
    )


def build_macro_regime_series(
    lake_query: LakeQueryService,
    *,
    clock: QueryClock,
    start_date: date,
    end_date: date,
    dimension: MacroRegimeDimension = "erp",
) -> MacroRegimeSeriesResult:
    """Build strictly causal PIT daily 4-quadrant macro regime labels from Lake v2."""
    effective_end = min(end_date, clock.as_of_date)
    if start_date > effective_end:
        return MacroRegimeSeriesResult(
            dimension=dimension,
            frame=_empty_regime_frame(),
            fallback_reason=f"macro_{dimension}_invalid_window",
        )
    # Keep clock upper bound synchronized with effective_end for strict PIT safety
    scoped_clock = (
        clock
        if effective_end == clock.as_of_date
        else QueryClock(as_of_date=effective_end, phase=clock.phase)
    )
    if dimension == "erp":
        return _build_erp_regimes(
            lake_query,
            clock=scoped_clock,
            start_date=start_date,
            end_date=effective_end,
        )
    if dimension == "net_liquidity":
        return _build_net_liquidity_regimes(
            lake_query,
            clock=scoped_clock,
            start_date=start_date,
            end_date=effective_end,
        )
    if dimension == "breadth":
        return _build_breadth_regimes(
            lake_query,
            clock=scoped_clock,
            start_date=start_date,
            end_date=effective_end,
        )
    return _build_volatility_regimes(
        lake_query, clock=scoped_clock, start_date=start_date, end_date=effective_end
    )
