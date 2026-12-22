"""PIT-safe real 4-quadrant macro regime series builder for Factor Lab."""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Final, Literal

import polars as pl
from ditto_kernel.lake_alignment import EvaluationSpine
from ditto_kernel.query_clock import ClockPhase, QueryClock
from ditto_kernel.reference import ReferenceReaderPort

from ditto_features.panel.ports import FactorLakePort

__all__ = [
    "MacroRegimeDimension",
    "MacroRegimeSeriesResult",
    "build_macro_regime_series",
]

type MacroRegimeDimension = Literal["erp", "net_liquidity", "breadth", "volatility"]

_CSI300_CODE: Final[str] = "000300.SH"
_CN_10Y_RATE_CODES: Final[tuple[str, ...]] = (
    "CN10Y",
    "CN_BOND_YIELD_10Y",
    "cn_10y",
    "cn_bond_10y",
    "cn_bond_yield_10y",
    "cgb_10y",
)
_TRADING_DAYS_PER_YEAR: Final[float] = 244.0
_PERCENT_FALLBACK_THRESHOLD: Final[float] = 0.25
_ERP_LOOKBACK_DAYS: Final[int] = 1200
_ERP_TRAILING_WINDOW: Final[int] = 756
_ERP_MIN_PCT_OBS: Final[int] = 20
_ERP_HIGH_PCT: Final[float] = 0.67
_ERP_LOW_PCT: Final[float] = 0.33
_ERP_HIGH_LEVEL: Final[float] = 0.05
_ERP_LOW_LEVEL: Final[float] = 0.03
_ERP_SPARSE_FFILL_LIMIT: Final[int] = 5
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


def _weekday_grid(start_date: date, end_date: date, clock: QueryClock) -> list[date]:
    days: list[date] = []
    cur = start_date
    limit = min(end_date, clock.as_of_date)
    saturday_weekday = 5
    while cur <= limit:
        if cur.weekday() < saturday_weekday and QueryClock.post_close(cur) <= clock:
            days.append(cur)
        cur += timedelta(days=1)
    return days


def _resolve_ref_store(
    lake_query: FactorLakePort,
    reference_store: ReferenceReaderPort | None,
) -> ReferenceReaderPort | None:
    if reference_store is not None:
        return reference_store
    candidate = getattr(lake_query, "reference_store", None)
    return candidate if isinstance(candidate, ReferenceReaderPort) else None


def _resolve_instrument_id(
    ref_store: ReferenceReaderPort | None,
    codes: tuple[str, ...],
) -> int | None:
    if ref_store is None:
        return None
    for code in codes:
        iid = ref_store.resolve_instrument_id(code)
        if iid is not None:
            return int(iid)
    return None


def _load_trading_date_grid(
    lake_query: FactorLakePort,
    *,
    clock: QueryClock,
    start_date: date,
    end_date: date,
) -> pl.DataFrame:
    df = lake_query.query_bar_spine(
        "eq_bar_daily",
        clock=clock,
        start_date=start_date,
        end_date=end_date,
        columns=("trade_date",),
    )
    if not df.is_empty() and "trade_date" in df.columns:
        bar_dates = df.select("trade_date").unique().sort("trade_date")
        first_bar = bar_dates.get_column("trade_date").min()
        if isinstance(first_bar, date) and first_bar > start_date + timedelta(days=14):
            warmup = _weekday_grid(start_date, first_bar - timedelta(days=1), clock)
            if warmup:
                warm_df = pl.DataFrame(
                    {"trade_date": warmup}, schema={"trade_date": pl.Date}
                )
                return (
                    pl.concat([warm_df, bar_dates], how="vertical")
                    .unique()
                    .sort("trade_date")
                )
        return bar_dates
    return pl.DataFrame(
        {"trade_date": _weekday_grid(start_date, end_date, clock)},
        schema={"trade_date": pl.Date},
    )


def _align_cn_10y_on_spine(
    lake_query: FactorLakePort,
    *,
    spine: EvaluationSpine[pl.DataFrame],
    clock: QueryClock,
    ref_store: ReferenceReaderPort | None,
) -> pl.Series | None:
    rate_iid = _resolve_instrument_id(ref_store, _CN_10Y_RATE_CODES)
    if rate_iid is not None:
        aligned = lake_query.query_aligned(
            "rate_cn_yield_daily",
            spine=spine,
            clock=clock,
            columns=("yield_rate",),
            partition_filter={"instrument_id": str(rate_iid)},
        )
        if (
            "yield_rate" in aligned.columns
            and aligned.get_column("yield_rate").null_count() < aligned.height
        ):
            raw = pl.col("yield_rate").cast(pl.Float64, strict=False)
            norm = aligned.select(
                pl.when(raw.abs() >= _PERCENT_FALLBACK_THRESHOLD)
                .then(raw / 100.0)
                .otherwise(raw)
                .alias("_cn_10y")
            )
            return norm.get_column("_cn_10y")
    return None


def _build_erp_regimes(
    lake_query: FactorLakePort,
    *,
    clock: QueryClock,
    start_date: date,
    end_date: date,
    ref_store: ReferenceReaderPort | None,
) -> MacroRegimeSeriesResult:
    padded_start = _sub_days_clamped(start_date, _ERP_LOOKBACK_DAYS)
    grid = _load_trading_date_grid(
        lake_query, clock=clock, start_date=padded_start, end_date=end_date
    )
    if grid.is_empty():
        return MacroRegimeSeriesResult(
            dimension="erp",
            frame=_empty_regime_frame(),
            fallback_reason="macro_erp_data_unavailable",
        )
    csi_iid = _resolve_instrument_id(ref_store, (_CSI300_CODE,))
    if csi_iid is None:
        return MacroRegimeSeriesResult(
            dimension="erp",
            frame=_empty_regime_frame(),
            fallback_reason="macro_erp_data_unavailable",
        )
    spine = EvaluationSpine(frame=grid, decision_phase=ClockPhase.POST_CLOSE)
    val_aligned = lake_query.query_aligned(
        "idx_valuation_daily",
        spine=spine,
        clock=clock,
        columns=("pe_ttm",),
        partition_filter={"instrument_id": str(csi_iid)},
    )
    cn_10y = _align_cn_10y_on_spine(
        lake_query, spine=spine, clock=clock, ref_store=ref_store
    )
    if (
        cn_10y is None
        or "pe_ttm" not in val_aligned.columns
        or val_aligned.get_column("pe_ttm").null_count() == val_aligned.height
    ):
        return MacroRegimeSeriesResult(
            dimension="erp",
            frame=_empty_regime_frame(),
            fallback_reason="macro_erp_data_unavailable",
        )

    pe_col = pl.col("pe_ttm").cast(pl.Float64, strict=False)
    ey_expr = (
        pl.when(pe_col.is_not_null() & (pe_col > 0.0))
        .then(1.0 / pe_col)
        .otherwise(None)
        .forward_fill(limit=_ERP_SPARSE_FFILL_LIMIT)
    )
    joined = (
        val_aligned.with_columns(
            ey_expr.alias("_ey"),
            cn_10y.alias("_cn_10y"),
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


def _align_fred_billions_series(
    lake_query: FactorLakePort,
    *,
    spine: EvaluationSpine[pl.DataFrame],
    clock: QueryClock,
    series_id: str,
    col_name: str,
    default_if_missing: float | None,
) -> pl.Series:
    aligned = lake_query.query_aligned(
        "macro_us_indicator_vintages",
        spine=spine,
        clock=clock,
        columns=("value", "unit"),
        partition_filter={"series_id": series_id},
    )
    vals = aligned.get_column("value").to_list() if "value" in aligned.columns else []
    units = (
        aligned.get_column("unit").to_list()
        if "unit" in aligned.columns
        else [None] * len(vals)
    )
    sid_upper = series_id.upper()
    out: list[float | None] = []
    for raw_v, raw_u in zip(vals, units, strict=True):
        if raw_v is None:
            out.append(default_if_missing)
            continue
        num = float(raw_v)
        if not math.isfinite(num):
            out.append(default_if_missing)
            continue
        unit_str = str(raw_u) if raw_u is not None else None
        out.append(_normalize_fred_billions(num, sid_upper, unit_str))
    return pl.Series(col_name, out, dtype=pl.Float64)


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
    lake_query: FactorLakePort,
    *,
    clock: QueryClock,
    start_date: date,
    end_date: date,
) -> MacroRegimeSeriesResult:
    padded_start = _sub_days_clamped(start_date, 120)
    grid = _load_trading_date_grid(
        lake_query, clock=clock, start_date=padded_start, end_date=end_date
    )
    if grid.is_empty():
        return MacroRegimeSeriesResult(
            dimension="net_liquidity",
            frame=_empty_regime_frame(),
            fallback_reason="macro_net_liquidity_data_unavailable",
        )
    spine = EvaluationSpine(frame=grid, decision_phase=ClockPhase.POST_CLOSE)
    walcl = _align_fred_billions_series(
        lake_query,
        spine=spine,
        clock=clock,
        series_id="WALCL",
        col_name="_walcl",
        default_if_missing=None,
    )
    if walcl.null_count() == walcl.len():
        return MacroRegimeSeriesResult(
            dimension="net_liquidity",
            frame=_empty_regime_frame(),
            fallback_reason="macro_net_liquidity_data_unavailable",
        )
    wtregen = _align_fred_billions_series(
        lake_query,
        spine=spine,
        clock=clock,
        series_id="WTREGEN",
        col_name="_wtregen",
        default_if_missing=0.0,
    )
    rrp = _align_fred_billions_series(
        lake_query,
        spine=spine,
        clock=clock,
        series_id="RRPONTSYD",
        col_name="_rrp",
        default_if_missing=0.0,
    )

    valid = (
        grid.with_columns(walcl, wtregen, rrp)
        .filter(pl.col("_walcl").is_finite())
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
    lake_query: FactorLakePort,
    *,
    clock: QueryClock,
    start_date: date,
    end_date: date,
) -> MacroRegimeSeriesResult:
    padded_start = _sub_days_clamped(start_date, 30)
    eq_df = lake_query.query_bar_spine(
        "eq_bar_daily",
        clock=clock,
        start_date=padded_start,
        end_date=end_date,
        columns=("trade_date", "close", "pre_close"),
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
    lake_query: FactorLakePort,
    *,
    clock: QueryClock,
    start_date: date,
    end_date: date,
    ref_store: ReferenceReaderPort | None,
) -> MacroRegimeSeriesResult:
    padded_start = _sub_days_clamped(start_date, 90)
    grid = _load_trading_date_grid(
        lake_query, clock=clock, start_date=padded_start, end_date=end_date
    )
    if grid.is_empty():
        return MacroRegimeSeriesResult(
            dimension="volatility",
            frame=_empty_regime_frame(),
            fallback_reason="macro_volatility_data_unavailable",
        )
    csi_iid = _resolve_instrument_id(ref_store, (_CSI300_CODE,))
    if csi_iid is None:
        return MacroRegimeSeriesResult(
            dimension="volatility",
            frame=_empty_regime_frame(),
            fallback_reason="macro_volatility_data_unavailable",
        )
    spine = EvaluationSpine(frame=grid, decision_phase=ClockPhase.POST_CLOSE)
    idx_df = lake_query.query_aligned(
        "idx_bar_daily",
        spine=spine,
        clock=clock,
        columns=("close",),
        partition_filter={"instrument_id": str(csi_iid)},
    )
    if idx_df.is_empty() or "close" not in idx_df.columns:
        return MacroRegimeSeriesResult(
            dimension="volatility",
            frame=_empty_regime_frame(),
            fallback_reason="macro_volatility_data_unavailable",
        )
    csi = (
        idx_df.filter(pl.col("close").is_finite() & (pl.col("close") > 0.0))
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
    lake_query: FactorLakePort,
    *,
    clock: QueryClock,
    start_date: date,
    end_date: date,
    dimension: MacroRegimeDimension = "erp",
    reference_store: ReferenceReaderPort | None = None,
) -> MacroRegimeSeriesResult:
    """Build strictly causal PIT daily 4-quadrant macro regime labels from Lake v2."""
    effective_end = min(end_date, clock.as_of_date)
    if start_date > effective_end:
        return MacroRegimeSeriesResult(
            dimension=dimension,
            frame=_empty_regime_frame(),
            fallback_reason=f"macro_{dimension}_invalid_window",
        )
    ref_store = _resolve_ref_store(lake_query, reference_store)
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
            ref_store=ref_store,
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
        lake_query,
        clock=scoped_clock,
        start_date=start_date,
        end_date=effective_end,
        ref_store=ref_store,
    )
