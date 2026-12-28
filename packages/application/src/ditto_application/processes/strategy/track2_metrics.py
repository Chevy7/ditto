"""Project Track 2 execution events and NAV into the strategy comparison metrics."""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Literal

from ditto_backtest.statistics import BacktestReport
from ditto_backtest.vectorized.models import VectorizedBacktestResult

from ditto_application.processes.strategy.inputs import RuleTriggerSummary


@dataclass(slots=True)
class StrategyRuleCounters:
    breadth_de_risk_days: int = 0
    macro_de_risk_days: int = 0
    benchmark_ma_de_risk_days: int = 0
    april_empty_days: int = 0
    trailing_stop_exits: int = 0
    vol_target_de_risk_days: int = 0
    single_weight_cap_clips: int = 0
    min_weight_drops: int = 0


def _classify_block_reason(
    reason: str | None,
    *,
    is_one_word_bar: bool,
) -> Literal["susp", "one_word", "limit", "adv", "none"]:
    if not reason:
        return "none"
    if reason in {"suspended", "zero_volume"}:
        return "susp"
    if reason in {"one_word_limit_up_no_buy", "one_word_limit_down_no_sell"}:
        return "one_word"
    if reason in {"limit_up_no_buy", "limit_down_no_sell"}:
        return "one_word" if is_one_word_bar else "limit"
    if reason == "adv_participation_cap":
        return "adv"
    return "none"


def _aggregate_rule_triggers(
    *,
    report: BacktestReport,
    counters: StrategyRuleCounters,
    one_word_bars: frozenset[tuple[str, int]],
) -> RuleTriggerSummary:
    counts = {"susp": 0, "one_word": 0, "limit": 0, "adv": 0}
    for rec in report.pre_trade_log:
        if rec.decision != "rejected":
            continue
        kind = _classify_block_reason(
            rec.reason,
            is_one_word_bar=(rec.trade_date, int(rec.instrument_id)) in one_word_bars,
        )
        if kind != "none":
            counts[kind] += 1

    for gap in report.order_execution_gaps or ():
        kind = _classify_block_reason(
            gap.reason,
            is_one_word_bar=(gap.trade_date, int(gap.instrument_id)) in one_word_bars,
        )
        if kind != "none":
            counts[kind] += 1

    return RuleTriggerSummary(
        breadth_de_risk_days=counters.breadth_de_risk_days,
        macro_de_risk_days=counters.macro_de_risk_days,
        benchmark_ma_de_risk_days=counters.benchmark_ma_de_risk_days,
        april_empty_days=counters.april_empty_days,
        trailing_stop_exits=counters.trailing_stop_exits,
        vol_target_de_risk_days=counters.vol_target_de_risk_days,
        single_weight_cap_clips=counters.single_weight_cap_clips,
        min_weight_drops=counters.min_weight_drops,
        suspension_deferrals=counts["susp"],
        one_word_limit_blocks=counts["one_word"],
        limit_blocks=counts["limit"],
        adv_capped_orders=counts["adv"],
    )


def summarize_track2_report(
    *,
    report: BacktestReport,
    initial_cash: float,
    counters: StrategyRuleCounters,
    one_word_bars: frozenset[tuple[str, int]],
    elapsed_ms: float,
    zero_tol: float,
) -> tuple[RuleTriggerSummary, VectorizedBacktestResult]:
    triggers = _aggregate_rule_triggers(
        report=report, counters=counters, one_word_bars=one_word_bars
    )
    dates = tuple(day for day, _ in report.nav_series)
    navs = tuple(float(v) for _, v in report.nav_series)
    daily_rets: list[float] = []
    prev = initial_cash
    for nav_val in navs:
        ret = (nav_val - prev) / prev if prev > zero_tol else 0.0
        daily_rets.append(float(ret) if math.isfinite(ret) else 0.0)
        prev = nav_val

    alpha = report.alpha_stats
    total_return = (
        (report.final_nav / initial_cash - 1.0) if initial_cash > zero_tol else 0.0
    )
    blocked_total = (
        triggers.suspension_deferrals
        + triggers.one_word_limit_blocks
        + triggers.limit_blocks
    )
    return triggers, VectorizedBacktestResult(
        dates=dates,
        nav=navs,
        daily_returns=tuple(daily_rets),
        total_return=total_return,
        annual_return=alpha.annualized_return / 100.0,
        annual_volatility=alpha.annualized_volatility / 100.0,
        sharpe=alpha.sharpe_ratio,
        max_drawdown=alpha.max_drawdown / 100.0,
        calmar=alpha.calmar_ratio,
        total_turnover=alpha.total_turnover,
        total_fees=alpha.total_fees,
        total_slippage=alpha.total_slippage,
        cost_drag_rate=alpha.cost_drag / 100.0,
        blocked_buys=blocked_total,
        blocked_sells=0,
        adv_capped_orders=triggers.adv_capped_orders,
        elapsed_ms=elapsed_ms,
        single_weight_cap_clips=triggers.single_weight_cap_clips,
        min_weight_drops=triggers.min_weight_drops,
        breadth_de_risk_days=triggers.breadth_de_risk_days,
        april_empty_days=triggers.april_empty_days,
        benchmark_ma_off_days=triggers.benchmark_ma_de_risk_days,
        macro_defensive_days=triggers.macro_de_risk_days,
        trailing_stop_exits=triggers.trailing_stop_exits,
        vol_target_de_risk_days=triggers.vol_target_de_risk_days,
    )
