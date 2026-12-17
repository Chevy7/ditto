"""Pure zero-I/O A-share T+1 dual-caliber intraday TCA and session attribution."""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, time, timedelta
from statistics import median
from typing import Final, Literal

import numpy as np

from ditto_analysis.intraday.models import IntradayBar

__all__ = [
    "A_SHARE_SESSION_BUCKETS",
    "INTRADAY_TCA_ORTHOGONALITY_NOTE",
    "MIN_SIGNIFICANT_SAMPLE_SIZE",
    "BootstrapCi95",
    "IntradayTcaTradeInput",
    "IntradayTradeMarketData",
    "PeriodIntradayTcaReport",
    "SessionBucketKey",
    "SessionTimeBucketStat",
    "TradeIntradayTcaResult",
    "aggregate_period_intraday_tca",
    "classify_a_share_session_bucket",
    "compute_trade_intraday_tca",
]

type SessionBucketKey = Literal[
    "auction_0925",
    "open_0930_1000",
    "morning_1000_1130",
    "afternoon_1300_1430",
    "close_1430_1500",
    "missing_timestamp",
]
type ValueAreaPosition = Literal["below_val", "inside_va", "above_vah", "unavailable"]
type VwapCaliberOrMissing = Literal["tick_exact", "bar_5m_typical", "unavailable"]

MIN_SIGNIFICANT_SAMPLE_SIZE: Final = 20

A_SHARE_SESSION_BUCKETS: Final[tuple[tuple[SessionBucketKey, str], ...]] = (
    ("auction_0925", "09:25 集合竞价"),
    ("open_0930_1000", "09:30-10:00 开盘冲动期"),
    ("morning_1000_1130", "10:00-11:30 上午盘"),
    ("afternoon_1300_1430", "13:00-14:30 午盘"),
    ("close_1430_1500", "14:30-15:00 尾盘确认期"),
)

INTRADAY_TCA_ORTHOGONALITY_NOTE: Final = (
    "Intraday TCA measures execution against same-day real tick VWAP & open price "
    "with A-share T+0 lock-in MAE/MFE; it is an orthogonal axis to the daily "
    "4-leg / 8-step Execution Alpha Waterfall (signal benchmark / paper open) "
    "and must not be summed directly with waterfall legs."
)

_T_0930: Final = time(9, 30, 0)
_T_1000: Final = time(10, 0, 0)
_T_1130: Final = time(11, 30, 0)
_T_1300: Final = time(13, 0, 0)
_T_1430: Final = time(14, 30, 0)
_T_1500: Final = time(15, 0, 0)
_BAR_5M_DURATION: Final = timedelta(minutes=5)
_MIN_CI_SAMPLES: Final = 2


@dataclass(frozen=True, slots=True)
class IntradayTcaTradeInput:
    """One executed Manual ledger fill submitted to A-share T+1 intraday TCA."""

    trade_id: str
    instrument_id: int
    ts_code: str
    name: str
    trade_date: date
    side: Literal["buy", "sell"]
    quantity: float
    fill_price: float
    fees: float = 0.0
    tax: float = 0.0
    executed_at: str | None = None
    risk_1r: float | None = None
    realized_r: float | None = None
    is_winner: bool | None = None


@dataclass(frozen=True, slots=True)
class IntradayTradeMarketData:
    """Same-day market reference benchmarks for one fill's intraday TCA."""

    prev_close: float | None = None
    open_price: float | None = None
    day_high: float | None = None
    day_low: float | None = None
    day_vwap: float | None = None
    vwap_caliber: VwapCaliberOrMissing = "unavailable"
    val_price: float | None = None
    vah_price: float | None = None
    bars_5m: tuple[IntradayBar, ...] = ()


@dataclass(frozen=True, slots=True)
class BootstrapCi95:
    """Deterministic non-parametric bootstrap 95% confidence interval."""

    lower: float
    upper: float
    point_estimate: float
    sample_size: int
    bootstrap_iters: int
    seed: int


@dataclass(frozen=True, slots=True)
class TradeIntradayTcaResult:
    """Per-trade orthogonal intraday TCA & 3-part breakdown (price_diff - fees)."""

    trade_id: str
    instrument_id: int
    ts_code: str
    name: str
    trade_date: date
    side: Literal["buy", "sell"]
    quantity: float
    fill_price: float
    notional_cny: float
    executed_at: str | None
    has_exact_timestamp: bool
    session_bucket: SessionBucketKey
    vwap_caliber: VwapCaliberOrMissing
    prev_close: float | None
    open_price: float | None
    day_vwap: float | None
    overnight_gap_bps: float | None
    timing_vs_open_bps: float | None
    timing_vs_vwap_bps: float | None
    vwap_notional_cny: float | None
    price_diff_cny: float | None
    fees_cny: float
    net_excess_cny: float | None
    price_diff_bps: float | None
    fees_bps: float | None
    net_excess_bps: float | None
    fill_day_range_pct: float | None
    fill_va_position: ValueAreaPosition
    t0_lockin_mae_pct: float | None
    t0_lockin_mfe_pct: float | None
    t0_lockin_mae_r: float | None
    t0_lockin_mfe_r: float | None
    realized_r: float | None
    is_winner: bool | None


@dataclass(frozen=True, slots=True)
class SessionTimeBucketStat:
    """Attribution statistics for one of the 5 A-share session time buckets."""

    bucket_key: SessionBucketKey
    label: str
    trade_count: int
    win_rate: float | None
    equal_weighted_vs_vwap_bps: float | None
    value_weighted_vs_vwap_bps: float | None
    vs_vwap_ci95: BootstrapCi95 | None
    avg_t0_lockin_mae_r: float | None
    expectancy_r: float | None
    insufficient_sample_warning: bool


@dataclass(frozen=True, slots=True)
class PeriodIntradayTcaReport:
    """Period dual-caliber intraday TCA summary, 5 time buckets, and per-trade rows."""

    total_trades: int
    with_executed_at_count: int
    missing_executed_at_count: int
    executed_at_coverage_ratio: float
    vwap_sample_count: int
    insufficient_sample_warning: bool
    insufficient_sample_message: str | None
    equal_weighted_vs_vwap_bps: float | None
    equal_weighted_net_excess_bps: float | None
    equal_weighted_vs_vwap_ci95: BootstrapCi95 | None
    value_weighted_vs_vwap_bps: float | None
    value_weighted_net_excess_bps: float | None
    value_weighted_vs_vwap_ci95: BootstrapCi95 | None
    median_timing_vs_vwap_bps: float | None
    avg_overnight_gap_bps: float | None
    avg_timing_vs_open_bps: float | None
    total_price_diff_cny: float
    total_fees_cny: float
    total_net_excess_cny: float
    avg_t0_lockin_mae_pct: float | None
    avg_t0_lockin_mfe_pct: float | None
    avg_t0_lockin_mae_r: float | None
    avg_t0_lockin_mfe_r: float | None
    t0_lockin_sample_count: int
    orthogonality_note: str
    time_buckets: tuple[SessionTimeBucketStat, ...]
    trades: tuple[TradeIntradayTcaResult, ...]


def _parse_hhmmss(raw: str | None) -> time | None:
    if raw is None:
        return None
    cleaned = raw.strip()
    if not cleaned:
        return None
    try:
        return time.fromisoformat(cleaned)
    except ValueError:
        return None


def _positive_finite(value: float | None) -> float | None:
    if value is None or not math.isfinite(value) or value <= 0.0:
        return None
    return float(value)


def classify_a_share_session_bucket(executed_at: str | None) -> SessionBucketKey:
    """Classify an explicit CST ``HH:MM:SS`` fill time into one of 5 A-share buckets."""
    parsed = _parse_hhmmss(executed_at)
    if parsed is None:
        return "missing_timestamp"
    if parsed < _T_0930:
        return "auction_0925"
    if parsed < _T_1000:
        return "open_0930_1000"
    if parsed <= _T_1130 or parsed < _T_1300:
        return "morning_1000_1130"
    if parsed < _T_1430:
        return "afternoon_1300_1430"
    return "close_1430_1500"


def _compute_t0_lockin_excursion(
    *,
    side: Literal["buy", "sell"],
    trade_date: date,
    fill_price: float,
    quantity: float,
    risk_1r: float | None,
    parsed_time: time | None,
    bars_5m: Sequence[IntradayBar],
) -> tuple[float | None, float | None, float | None, float | None]:
    if side != "buy" or parsed_time is None or fill_price <= 0.0:
        return None, None, None, None
    # Strictly post-fill 5m bars only (bar_start >= parsed_time) so pre-fill
    # price action inside the fill's own bar never contaminates T+0 MAE/MFE.
    same_day_after = [
        b
        for b in bars_5m
        if b.trade_date == trade_date
        and (b.bar_end - _BAR_5M_DURATION).time() >= parsed_time
        and b.bar_end.time() <= _T_1500
    ]
    if not same_day_after:
        return None, None, None, None
    min_low = min(b.low for b in same_day_after)
    max_high = max(b.high for b in same_day_after)
    mae_pct = min(0.0, (min_low - fill_price) / fill_price)
    mfe_pct = max(0.0, (max_high - fill_price) / fill_price)
    resolved_1r = _positive_finite(risk_1r)
    if resolved_1r is not None and quantity > 0.0:
        mae_r = min(0.0, (min_low - fill_price) * quantity) / resolved_1r
        mfe_r = max(0.0, (max_high - fill_price) * quantity) / resolved_1r
    else:
        mae_r = None
        mfe_r = None
    return mae_pct, mfe_pct, mae_r, mfe_r


def compute_trade_intraday_tca(
    trade: IntradayTcaTradeInput,
    market: IntradayTradeMarketData,
) -> TradeIntradayTcaResult:
    """
    Compute orthogonal intraday TCA metrics for one executed trade.

    Strictly refuses to impute missing ``executed_at``: when unset,
    ``has_exact_timestamp`` is ``False``, ``session_bucket`` is
    ``'missing_timestamp'``, and T+0 lock-in MAE/MFE remain ``None``.
    """
    sign = 1.0 if trade.side == "buy" else -1.0
    parsed_time = _parse_hhmmss(trade.executed_at)
    has_ts = parsed_time is not None
    normalized_ts = (
        parsed_time.strftime("%H:%M:%S") if parsed_time is not None else None
    )
    bucket = classify_a_share_session_bucket(normalized_ts)

    prev_close = _positive_finite(market.prev_close)
    open_px = _positive_finite(market.open_price)
    day_vwap = _positive_finite(market.day_vwap)
    notional_cny = trade.fill_price * trade.quantity
    fees_cny = max(0.0, float(trade.fees)) + max(0.0, float(trade.tax))

    # Unified positive-is-favorable execution alpha convention across all
    # TCA metrics: buy gap-down (open < prev_close) or sell gap-up
    # (open > prev_close) is positive (+); chasing an adverse gap is negative (-).
    overnight_gap_bps = (
        -sign * ((open_px - prev_close) / prev_close) * 10_000.0
        if open_px is not None and prev_close is not None
        else None
    )
    timing_vs_open_bps = (
        sign * ((open_px - trade.fill_price) / open_px) * 10_000.0
        if open_px is not None and trade.fill_price > 0.0
        else None
    )

    vwap_notional_cny: float | None = None
    timing_vs_vwap_bps: float | None = None
    price_diff_cny: float | None = None
    net_excess_cny: float | None = None
    price_diff_bps: float | None = None
    fees_bps: float | None = None
    net_excess_bps: float | None = None

    if day_vwap is not None and trade.fill_price > 0.0 and trade.quantity > 0.0:
        vwap_notional_cny = day_vwap * trade.quantity
        timing_vs_vwap_bps = (
            sign * ((day_vwap - trade.fill_price) / day_vwap) * 10_000.0
        )
        price_diff_cny = sign * (day_vwap - trade.fill_price) * trade.quantity
        net_excess_cny = price_diff_cny - fees_cny
        price_diff_bps = (price_diff_cny / vwap_notional_cny) * 10_000.0
        fees_bps = (fees_cny / vwap_notional_cny) * 10_000.0
        net_excess_bps = price_diff_bps - fees_bps

    fill_day_range_pct: float | None = None
    day_high = _positive_finite(market.day_high)
    day_low = _positive_finite(market.day_low)
    if day_high is not None and day_low is not None and day_high >= day_low:
        span = day_high - day_low
        fill_day_range_pct = (trade.fill_price - day_low) / span if span > 0.0 else 0.5

    val_p = _positive_finite(market.val_price)
    vah_p = _positive_finite(market.vah_price)
    if val_p is not None and vah_p is not None and vah_p >= val_p:
        if trade.fill_price < val_p:
            va_pos: ValueAreaPosition = "below_val"
        elif trade.fill_price > vah_p:
            va_pos = "above_vah"
        else:
            va_pos = "inside_va"
    else:
        va_pos = "unavailable"

    mae_pct, mfe_pct, mae_r, mfe_r = _compute_t0_lockin_excursion(
        side=trade.side,
        trade_date=trade.trade_date,
        fill_price=trade.fill_price,
        quantity=trade.quantity,
        risk_1r=trade.risk_1r,
        parsed_time=parsed_time,
        bars_5m=market.bars_5m,
    )

    return TradeIntradayTcaResult(
        trade_id=trade.trade_id,
        instrument_id=trade.instrument_id,
        ts_code=trade.ts_code,
        name=trade.name,
        trade_date=trade.trade_date,
        side=trade.side,
        quantity=trade.quantity,
        fill_price=trade.fill_price,
        notional_cny=notional_cny,
        executed_at=normalized_ts,
        has_exact_timestamp=has_ts,
        session_bucket=bucket,
        vwap_caliber=market.vwap_caliber if day_vwap is not None else "unavailable",
        prev_close=prev_close,
        open_price=open_px,
        day_vwap=day_vwap,
        overnight_gap_bps=overnight_gap_bps,
        timing_vs_open_bps=timing_vs_open_bps,
        timing_vs_vwap_bps=timing_vs_vwap_bps,
        vwap_notional_cny=vwap_notional_cny,
        price_diff_cny=price_diff_cny,
        fees_cny=fees_cny,
        net_excess_cny=net_excess_cny,
        price_diff_bps=price_diff_bps,
        fees_bps=fees_bps,
        net_excess_bps=net_excess_bps,
        fill_day_range_pct=fill_day_range_pct,
        fill_va_position=va_pos,
        t0_lockin_mae_pct=mae_pct,
        t0_lockin_mfe_pct=mfe_pct,
        t0_lockin_mae_r=mae_r,
        t0_lockin_mfe_r=mfe_r,
        realized_r=trade.realized_r,
        is_winner=trade.is_winner,
    )


def _bootstrap_mean_ci95(
    values: Sequence[float],
    *,
    bootstrap_iters: int,
    seed: int,
    cluster_keys: Sequence[date] | None = None,
) -> BootstrapCi95 | None:
    n = len(values)
    if n < _MIN_CI_SAMPLES:
        return None
    point = sum(values) / n
    rng = np.random.default_rng(seed)
    if cluster_keys is not None and len(cluster_keys) == n:
        by_day: dict[date, list[float]] = {}
        for day_k, val in zip(cluster_keys, values, strict=True):
            by_day.setdefault(day_k, []).append(val)
        if len(by_day) >= _MIN_CI_SAMPLES:
            ordered_days = sorted(by_day)
            day_sums = np.asarray(
                [sum(by_day[d]) for d in ordered_days], dtype=np.float64
            )
            day_cnts = np.asarray(
                [len(by_day[d]) for d in ordered_days], dtype=np.float64
            )
            c_n = len(ordered_days)
            c_idx = rng.integers(0, c_n, size=(bootstrap_iters, c_n))
            means = day_sums[c_idx].sum(axis=1) / day_cnts[c_idx].sum(axis=1)
            lo, hi = np.quantile(means, [0.025, 0.975])
            return BootstrapCi95(
                lower=float(lo),
                upper=float(hi),
                point_estimate=point,
                sample_size=n,
                bootstrap_iters=bootstrap_iters,
                seed=seed,
            )
    arr = np.asarray(values, dtype=np.float64)
    idx = rng.integers(0, n, size=(bootstrap_iters, n))
    means = arr[idx].mean(axis=1)
    lo, hi = np.quantile(means, [0.025, 0.975])
    return BootstrapCi95(
        lower=float(lo),
        upper=float(hi),
        point_estimate=point,
        sample_size=n,
        bootstrap_iters=bootstrap_iters,
        seed=seed,
    )


def _bootstrap_weighted_ratio_bps_ci95(
    pairs: Sequence[tuple[float, float]],
    *,
    bootstrap_iters: int,
    seed: int,
    cluster_keys: Sequence[date] | None = None,
) -> BootstrapCi95 | None:
    """Bootstrap 95% CI for value-weighted excess bps = sum(num)/sum(den)*1e4."""
    valid_items = [
        (num, den, cluster_keys[i] if cluster_keys is not None else None)
        for i, (num, den) in enumerate(pairs)
        if den > 0.0
    ]
    n = len(valid_items)
    if n < _MIN_CI_SAMPLES:
        return None
    point = (
        sum(num for num, _, _ in valid_items) / sum(den for _, den, _ in valid_items)
    ) * 10_000.0
    rng = np.random.default_rng(seed)
    if cluster_keys is not None:
        by_day: dict[date, list[tuple[float, float]]] = {}
        for num, den, day_k in valid_items:
            if day_k is not None:
                by_day.setdefault(day_k, []).append((num, den))
        if len(by_day) >= _MIN_CI_SAMPLES:
            ordered_days = sorted(by_day)
            day_nums = np.asarray(
                [sum(num for num, _ in by_day[d]) for d in ordered_days],
                dtype=np.float64,
            )
            day_dens = np.asarray(
                [sum(den for _, den in by_day[d]) for d in ordered_days],
                dtype=np.float64,
            )
            c_n = len(ordered_days)
            c_idx = rng.integers(0, c_n, size=(bootstrap_iters, c_n))
            num_sums = day_nums[c_idx].sum(axis=1)
            den_sums = day_dens[c_idx].sum(axis=1)
            valid_mask = den_sums > 0.0
            if not np.any(valid_mask):
                return None
            ratios = (num_sums[valid_mask] / den_sums[valid_mask]) * 10_000.0
            lo, hi = np.quantile(ratios, [0.025, 0.975])
            return BootstrapCi95(
                lower=float(lo),
                upper=float(hi),
                point_estimate=point,
                sample_size=n,
                bootstrap_iters=bootstrap_iters,
                seed=seed,
            )
    nums = np.asarray([num for num, _, _ in valid_items], dtype=np.float64)
    dens = np.asarray([den for _, den, _ in valid_items], dtype=np.float64)
    idx = rng.integers(0, n, size=(bootstrap_iters, n))
    num_sums = nums[idx].sum(axis=1)
    den_sums = dens[idx].sum(axis=1)
    valid_mask = den_sums > 0.0
    if not np.any(valid_mask):
        return None
    ratios = (num_sums[valid_mask] / den_sums[valid_mask]) * 10_000.0
    lo, hi = np.quantile(ratios, [0.025, 0.975])
    return BootstrapCi95(
        lower=float(lo),
        upper=float(hi),
        point_estimate=point,
        sample_size=n,
        bootstrap_iters=bootstrap_iters,
        seed=seed,
    )


def _mean_opt(values: Sequence[float]) -> float | None:
    return (sum(values) / len(values)) if values else None


def aggregate_period_intraday_tca(
    trade_results: Sequence[TradeIntradayTcaResult],
    *,
    bootstrap_iters: int = 1000,
    seed: int = 42,
) -> PeriodIntradayTcaReport:
    """Aggregate dual-caliber (EW + VW) intraday TCA, Bootstrap CI & 5 buckets."""
    if bootstrap_iters < 1:
        raise ValueError("bootstrap_iters must be >= 1")

    trades = tuple(trade_results)
    total_trades = len(trades)
    with_ts = sum(1 for t in trades if t.has_exact_timestamp)
    missing_ts = total_trades - with_ts
    coverage_ratio = (with_ts / total_trades) if total_trades > 0 else 0.0

    vwap_trades = [
        t
        for t in trades
        if t.timing_vs_vwap_bps is not None
        and t.price_diff_cny is not None
        and t.vwap_notional_cny is not None
        and t.vwap_notional_cny > 0.0
        and t.net_excess_cny is not None
        and t.net_excess_bps is not None
    ]
    vwap_sample_count = len(vwap_trades)
    insufficient = vwap_sample_count < MIN_SIGNIFICANT_SAMPLE_SIZE
    insufficient_msg = (
        f"Insufficient sample (N={vwap_sample_count} < {MIN_SIGNIFICANT_SAMPLE_SIZE}): "
        "case review only, not statistically significant."
        if insufficient
        else None
    )

    ew_bps_vals = [
        t.timing_vs_vwap_bps for t in vwap_trades if t.timing_vs_vwap_bps is not None
    ]
    ew_net_vals = [
        t.net_excess_bps for t in vwap_trades if t.net_excess_bps is not None
    ]
    vw_pairs = [
        (t.price_diff_cny, t.vwap_notional_cny)
        for t in vwap_trades
        if t.price_diff_cny is not None and t.vwap_notional_cny is not None
    ]
    total_vwap_notional = sum(den for _, den in vw_pairs)
    total_price_diff = sum(num for num, _ in vw_pairs)
    total_fees_vwap = sum(t.fees_cny for t in vwap_trades)
    total_net_excess_vwap = total_price_diff - total_fees_vwap

    ew_vs_vwap = _mean_opt(ew_bps_vals)
    ew_net_excess = _mean_opt(ew_net_vals)
    vw_vs_vwap = (
        (total_price_diff / total_vwap_notional) * 10_000.0
        if total_vwap_notional > 0.0
        else None
    )
    vw_net_excess = (
        (total_net_excess_vwap / total_vwap_notional) * 10_000.0
        if total_vwap_notional > 0.0
        else None
    )

    ew_dates = [t.trade_date for t in vwap_trades if t.timing_vs_vwap_bps is not None]
    vw_dates = [
        t.trade_date
        for t in vwap_trades
        if t.price_diff_cny is not None and t.vwap_notional_cny is not None
    ]
    ew_ci95 = _bootstrap_mean_ci95(
        ew_bps_vals,
        bootstrap_iters=bootstrap_iters,
        seed=seed,
        cluster_keys=ew_dates,
    )
    vw_ci95 = _bootstrap_weighted_ratio_bps_ci95(
        vw_pairs,
        bootstrap_iters=bootstrap_iters,
        seed=seed,
        cluster_keys=vw_dates,
    )
    med_vs_vwap = float(median(ew_bps_vals)) if ew_bps_vals else None

    gap_vals = [t.overnight_gap_bps for t in trades if t.overnight_gap_bps is not None]
    open_vals = [
        t.timing_vs_open_bps for t in trades if t.timing_vs_open_bps is not None
    ]
    mae_pcts = [t.t0_lockin_mae_pct for t in trades if t.t0_lockin_mae_pct is not None]
    mfe_pcts = [t.t0_lockin_mfe_pct for t in trades if t.t0_lockin_mfe_pct is not None]
    mae_rs = [t.t0_lockin_mae_r for t in trades if t.t0_lockin_mae_r is not None]
    mfe_rs = [t.t0_lockin_mfe_r for t in trades if t.t0_lockin_mfe_r is not None]

    # 5 A-share session time buckets (strictly excluding missing_timestamp fills!)
    buckets: list[SessionTimeBucketStat] = []
    for idx, (bucket_key, label) in enumerate(A_SHARE_SESSION_BUCKETS):
        b_trades = [
            t
            for t in trades
            if t.has_exact_timestamp and t.session_bucket == bucket_key
        ]
        b_vwap = [
            t
            for t in b_trades
            if t.timing_vs_vwap_bps is not None
            and t.price_diff_cny is not None
            and t.vwap_notional_cny is not None
            and t.vwap_notional_cny > 0.0
        ]
        b_ew_vals = [
            t.timing_vs_vwap_bps for t in b_vwap if t.timing_vs_vwap_bps is not None
        ]
        b_num = sum(t.price_diff_cny for t in b_vwap if t.price_diff_cny is not None)
        b_den = sum(
            t.vwap_notional_cny for t in b_vwap if t.vwap_notional_cny is not None
        )
        b_winners = [t.is_winner for t in b_trades if t.is_winner is not None]
        b_mae_r = [t.t0_lockin_mae_r for t in b_trades if t.t0_lockin_mae_r is not None]
        b_real_r = [t.realized_r for t in b_trades if t.realized_r is not None]
        buckets.append(
            SessionTimeBucketStat(
                bucket_key=bucket_key,
                label=label,
                trade_count=len(b_trades),
                win_rate=(
                    (sum(1 for w in b_winners if w) / len(b_winners))
                    if b_winners
                    else None
                ),
                equal_weighted_vs_vwap_bps=_mean_opt(b_ew_vals),
                value_weighted_vs_vwap_bps=(
                    (b_num / b_den) * 10_000.0 if b_den > 0.0 else None
                ),
                vs_vwap_ci95=_bootstrap_mean_ci95(
                    b_ew_vals,
                    bootstrap_iters=bootstrap_iters,
                    seed=seed + idx + 1,
                    cluster_keys=[
                        t.trade_date for t in b_vwap if t.timing_vs_vwap_bps is not None
                    ],
                ),
                avg_t0_lockin_mae_r=_mean_opt(b_mae_r),
                expectancy_r=_mean_opt(b_real_r),
                insufficient_sample_warning=(
                    len(b_trades) < MIN_SIGNIFICANT_SAMPLE_SIZE
                ),
            )
        )

    return PeriodIntradayTcaReport(
        total_trades=total_trades,
        with_executed_at_count=with_ts,
        missing_executed_at_count=missing_ts,
        executed_at_coverage_ratio=coverage_ratio,
        vwap_sample_count=vwap_sample_count,
        insufficient_sample_warning=insufficient,
        insufficient_sample_message=insufficient_msg,
        equal_weighted_vs_vwap_bps=ew_vs_vwap,
        equal_weighted_net_excess_bps=ew_net_excess,
        equal_weighted_vs_vwap_ci95=ew_ci95,
        value_weighted_vs_vwap_bps=vw_vs_vwap,
        value_weighted_net_excess_bps=vw_net_excess,
        value_weighted_vs_vwap_ci95=vw_ci95,
        median_timing_vs_vwap_bps=med_vs_vwap,
        avg_overnight_gap_bps=_mean_opt(gap_vals),
        avg_timing_vs_open_bps=_mean_opt(open_vals),
        total_price_diff_cny=total_price_diff,
        total_fees_cny=total_fees_vwap,
        total_net_excess_cny=total_net_excess_vwap,
        avg_t0_lockin_mae_pct=_mean_opt(mae_pcts),
        avg_t0_lockin_mfe_pct=_mean_opt(mfe_pcts),
        avg_t0_lockin_mae_r=_mean_opt(mae_rs),
        avg_t0_lockin_mfe_r=_mean_opt(mfe_rs),
        t0_lockin_sample_count=len(mae_pcts),
        orthogonality_note=INTRADAY_TCA_ORTHOGONALITY_NOTE,
        time_buckets=tuple(buckets),
        trades=trades,
    )
