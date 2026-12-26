"""Pure PIT monthly benchmark regime classifier (D1 v1.0: ``regime_rule_v1``)."""

from __future__ import annotations

import math
from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from typing import Final, Literal

__all__ = [
    "CRASH_DRAWDOWN_THRESHOLD",
    "CRASH_RETURN_THRESHOLD",
    "MIN_VALID_TRADING_DAYS",
    "RECOVERY_RETURN_THRESHOLD",
    "REGIME_RULE_VERSION",
    "UPTREND_DRAWDOWN_THRESHOLD",
    "UPTREND_RETURN_THRESHOLD",
    "BenchmarkRegimeLabel",
    "MonthlyBenchmarkRegime",
    "classify_monthly_benchmark_regimes",
    "normalize_regime_label",
]

REGIME_RULE_VERSION: Final[str] = "regime_rule_v1"
MIN_VALID_TRADING_DAYS: Final[int] = 10
CRASH_RETURN_THRESHOLD: Final[float] = -0.06
CRASH_DRAWDOWN_THRESHOLD: Final[float] = -0.08
RECOVERY_RETURN_THRESHOLD: Final[float] = 0.02
UPTREND_RETURN_THRESHOLD: Final[float] = 0.04
UPTREND_DRAWDOWN_THRESHOLD: Final[float] = -0.05

type BenchmarkRegimeLabel = Literal[
    "crash",
    "recovery",
    "uptrend",
    "oscillation",
    "undetermined",
]

_REGIME_ALIASES: Final[Mapping[str, BenchmarkRegimeLabel]] = {
    "crash": "crash",
    "急跌": "crash",
    "recovery": "recovery",
    "修复": "recovery",
    "uptrend": "uptrend",
    "上行": "uptrend",
    "oscillation": "oscillation",
    "震荡": "oscillation",
    "undetermined": "undetermined",
    "未判定": "undetermined",
    "环境未判定": "undetermined",
}


def normalize_regime_label(
    raw: str | None, *, exact: bool = False
) -> BenchmarkRegimeLabel:
    """Normalize canonical or Chinese regime labels; unknown values fail closed."""
    if raw is None:
        return "undetermined"
    cleaned = raw.strip()
    if not cleaned:
        return "undetermined"
    direct = _REGIME_ALIASES.get(cleaned.lower())
    if direct is not None:
        return direct
    if exact:
        return "undetermined"
    for token, canonical in (
        ("急跌", "crash"),
        ("修复", "recovery"),
        ("上行", "uptrend"),
        ("震荡", "oscillation"),
    ):
        if token in cleaned:
            return canonical
    return "undetermined"


@dataclass(frozen=True, slots=True)
class MonthlyBenchmarkRegime:
    """Independent monthly benchmark regime classification under ``regime_rule_v1``."""

    month: str
    benchmark_code: str
    rule_version: str
    regime: BenchmarkRegimeLabel
    regime_reason: str
    trading_days: int
    benchmark_return: float | None
    benchmark_max_drawdown: float | None
    prev_end_close: float | None
    end_close: float | None


def _month_key(d: date) -> tuple[int, int]:
    return (d.year, d.month)


def _prev_month_key(ym: tuple[int, int]) -> tuple[int, int]:
    year, month = ym
    return (year - 1, 12) if month == 1 else (year, month - 1)


def _format_ym(ym: tuple[int, int]) -> str:
    return f"{ym[0]:04d}-{ym[1]:02d}"


def _intra_month_max_drawdown(prev_end: float, closes: Sequence[float]) -> float:
    peak = prev_end
    worst_dd = 0.0
    for price in closes:
        peak = max(peak, price)
        dd = price / peak - 1.0
        worst_dd = min(worst_dd, dd)
    return worst_dd


def _classify_valid_month(
    *,
    month_return: float,
    max_drawdown: float,
    prev_determined_was_crash: bool,
) -> tuple[BenchmarkRegimeLabel, str, bool]:
    if (
        month_return <= CRASH_RETURN_THRESHOLD
        or max_drawdown <= CRASH_DRAWDOWN_THRESHOLD
    ):
        reason_parts: list[str] = []
        if month_return <= CRASH_RETURN_THRESHOLD:
            reason_parts.append(f"月收益 {month_return * 100:.2f}% ≤ -6.00%")
        if max_drawdown <= CRASH_DRAWDOWN_THRESHOLD:
            reason_parts.append(f"月内最大回撤 {max_drawdown * 100:.2f}% ≤ -8.00%")
        return "crash", "; ".join(reason_parts), True

    if prev_determined_was_crash and month_return >= RECOVERY_RETURN_THRESHOLD:
        return (
            "recovery",
            f"前一已判定月急跌且本月收益 {month_return * 100:+.2f}% ≥ +2.00%",
            False,
        )

    if (
        month_return >= UPTREND_RETURN_THRESHOLD
        and max_drawdown > UPTREND_DRAWDOWN_THRESHOLD
    ):
        return (
            "uptrend",
            (
                f"月收益 {month_return * 100:+.2f}% ≥ +4.00% 且回撤 "
                f"{max_drawdown * 100:.2f}% > -5.00%"
            ),
            False,
        )

    return (
        "oscillation",
        (
            f"月收益 {month_return * 100:+.2f}%、回撤 {max_drawdown * 100:.2f}% "
            "(未触发急跌/修复/上行阈值)"
        ),
        False,
    )


def _filter_pit_bars(
    bars: Sequence[tuple[date, float]],
    *,
    as_of_date: date | None,
    phase: Literal["PRE_OPEN", "POST_CLOSE"],
) -> dict[date, float]:
    deduped: dict[date, float] = {}
    for trade_date, close in bars:
        if as_of_date is not None and (
            (phase == "PRE_OPEN" and trade_date >= as_of_date)
            or (phase == "POST_CLOSE" and trade_date > as_of_date)
        ):
            continue
        if math.isfinite(close) and close > 0.0:
            if trade_date in deduped:
                raise ValueError(
                    f"duplicate benchmark trade_date rejected: {trade_date.isoformat()}"
                )
            deduped[trade_date] = float(close)
    return deduped


def _is_month_unclosed(
    *,
    ym: tuple[int, int],
    ym_str: str,
    valid_days: int,
    as_of_date: date | None,
    phase: Literal["PRE_OPEN", "POST_CLOSE"],
    expected_trading_days_by_month: Mapping[str, int] | None,
    closed_months: frozenset[str] | None,
) -> bool:
    if closed_months is not None:
        return ym_str not in closed_months
    if as_of_date is None or _month_key(as_of_date) != ym:
        return False
    expected_days = (
        expected_trading_days_by_month.get(ym_str)
        if expected_trading_days_by_month is not None
        else None
    )
    if expected_days is not None:
        return valid_days < expected_days
    next_ym = (ym[0] + 1, 1) if ym[1] == 12 else (ym[0], ym[1] + 1)
    month_last_day = date(next_ym[0], next_ym[1], 1).toordinal() - 1
    return not (phase == "POST_CLOSE" and as_of_date.toordinal() >= month_last_day)


def classify_monthly_benchmark_regimes(
    bars: Sequence[tuple[date, float]],
    *,
    benchmark_code: str = "000300.SH",
    as_of_date: date | None = None,
    phase: Literal["PRE_OPEN", "POST_CLOSE"] = "POST_CLOSE",
    expected_trading_days_by_month: Mapping[str, int] | None = None,
    closed_months: frozenset[str] | None = None,
) -> tuple[MonthlyBenchmarkRegime, ...]:
    """
    Classify natural calendar months solely from PIT-truncated benchmark closes.

    Invariants (D1 v1.0 / ``regime_rule_v1``):
    - Strictly ignores bars after ``QueryClock(as_of_date, phase)``.
    - Independent of factor expression, direction, IC values, or row order.
    - Months with missing previous-month closing anchor, fewer than 10 valid
      trading days, missing data, or still unclosed relative to ``as_of_date``
      are marked ``undetermined`` with an explicit reason.
    - ``prev_determined_was_crash`` carries forward across ``undetermined`` months.
    """
    deduped = _filter_pit_bars(bars, as_of_date=as_of_date, phase=phase)
    if not deduped:
        return ()

    grouped: dict[tuple[int, int], list[tuple[date, float]]] = defaultdict(list)
    for trade_date in sorted(deduped):
        grouped[_month_key(trade_date)].append((trade_date, deduped[trade_date]))

    sorted_months = sorted(grouped)
    end_close_by_ym = {ym: grouped[ym][-1][1] for ym in sorted_months}

    results: list[MonthlyBenchmarkRegime] = []
    prev_determined_was_crash = False

    for ym in sorted_months:
        ym_str = _format_ym(ym)
        closes = [price for _, price in grouped[ym]]
        valid_days = len(closes)
        end_close = closes[-1]
        prev_end = end_close_by_ym.get(_prev_month_key(ym))

        month_return: float | None = None
        max_drawdown: float | None = None
        if prev_end is not None and prev_end > 0.0:
            month_return = round(end_close / prev_end - 1.0, 8)
            max_drawdown = round(_intra_month_max_drawdown(prev_end, closes), 8)

        is_unclosed = _is_month_unclosed(
            ym=ym,
            ym_str=ym_str,
            valid_days=valid_days,
            as_of_date=as_of_date,
            phase=phase,
            expected_trading_days_by_month=expected_trading_days_by_month,
            closed_months=closed_months,
        )

        if is_unclosed:
            regime: BenchmarkRegimeLabel = "undetermined"
            reason = "当月未完结"
        elif month_return is None or max_drawdown is None:
            regime = "undetermined"
            reason = "缺上月末基准锚点"
        elif valid_days < MIN_VALID_TRADING_DAYS:
            regime = "undetermined"
            reason = f"有效交易日不足 {MIN_VALID_TRADING_DAYS} 日(实得 {valid_days} 日)"
        else:
            regime, reason, prev_determined_was_crash = _classify_valid_month(
                month_return=month_return,
                max_drawdown=max_drawdown,
                prev_determined_was_crash=prev_determined_was_crash,
            )

        results.append(
            MonthlyBenchmarkRegime(
                month=ym_str,
                benchmark_code=benchmark_code,
                rule_version=REGIME_RULE_VERSION,
                regime=regime,
                regime_reason=reason,
                trading_days=valid_days,
                benchmark_return=month_return,
                benchmark_max_drawdown=max_drawdown,
                prev_end_close=prev_end,
                end_close=end_close,
            )
        )

    return tuple(results)
