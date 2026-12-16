"""Backtest multi-run first-divergence-day comparison query service."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import cast

from ditto_application.exceptions import AppNotFoundError, AppQueryError
from ditto_application.queries.backtest import BacktestQueryFacade
from ditto_application.research_workspace_contracts import (
    AppBacktestDivergenceAnalysis,
    AppNavPointInput,
    AppTradeCostInput,
    ResearchMathPort,
)

__all__ = [
    "BacktestDivergenceComparisonView",
    "BacktestDivergenceQueryService",
]


@dataclass(frozen=True, slots=True)
class BacktestDivergenceComparisonView:
    """Two-run backtest divergence comparison response model."""

    baseline_run_id: str
    variant_run_id: str
    baseline_strategy_id: str
    variant_strategy_id: str
    analysis: AppBacktestDivergenceAnalysis


def _safe_float(value: object) -> float:
    if isinstance(value, bool) or value is None:
        return 0.0
    if isinstance(value, (int, float)):
        return float(value)
    return 0.0


def _safe_int(value: object) -> int:
    if isinstance(value, bool) or value is None:
        return 0
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value)
    return 0


def _extract_nav_points(rows: list[dict[str, object]]) -> tuple[AppNavPointInput, ...]:
    out: list[AppNavPointInput] = []
    for row in rows:
        dt = row.get("trade_date")
        nav = row.get("nav")
        if (
            isinstance(dt, str)
            and isinstance(nav, (int, float))
            and not isinstance(nav, bool)
        ):
            out.append(AppNavPointInput(trade_date=dt, nav=float(nav)))
    return tuple(out)


def _extract_trade_costs(
    facade: BacktestQueryFacade,
    run_id: str,
) -> tuple[AppTradeCostInput, ...]:
    report = facade.get_report(run_id)
    if isinstance(report, Mapping):
        fee_stmt = report.get("fee_statement")
        if isinstance(fee_stmt, Mapping):
            raw_fills = fee_stmt.get("fills")
            if isinstance(raw_fills, list) and raw_fills:
                fills: list[AppTradeCostInput] = []
                for item in cast(list[object], raw_fills):
                    if not isinstance(item, Mapping):
                        continue
                    rec = cast(Mapping[str, object], item)
                    raw_sym = rec.get("symbol")
                    fills.append(
                        AppTradeCostInput(
                            trade_date=str(rec.get("trade_date", "")),
                            instrument_id=_safe_int(rec.get("instrument_id")),
                            symbol=str(raw_sym) if raw_sym else None,
                            direction=str(rec.get("direction", "")),
                            quantity=_safe_int(rec.get("quantity")),
                            price=_safe_float(rec.get("price")),
                            pnl=_safe_float(rec.get("pnl")),
                            commission=_safe_float(rec.get("commission")),
                            stamp_duty=_safe_float(rec.get("stamp_duty")),
                            transfer_fee=_safe_float(rec.get("transfer_fee")),
                            slippage=_safe_float(rec.get("slippage")),
                        )
                    )
                if fills:
                    return tuple(fills)

    trades = facade.get_trades(run_id=run_id)
    return tuple(
        AppTradeCostInput(
            trade_date=t.trade_date,
            instrument_id=t.instrument_id,
            symbol=t.symbol,
            direction=t.direction,
            quantity=t.quantity,
            price=t.exit_price,
            pnl=t.pnl,
            commission=t.commission or 0.0,
            stamp_duty=t.stamp_duty or 0.0,
            transfer_fee=t.transfer_fee or 0.0,
            slippage=t.slippage or 0.0,
        )
        for t in trades
    )


class BacktestDivergenceQueryService:
    """Compare two backtest runs for first divergence, post-5d & 4-item costs."""

    def __init__(
        self,
        *,
        backtest_query: BacktestQueryFacade,
        math_port: ResearchMathPort,
    ) -> None:
        self._backtest_query = backtest_query
        self._math = math_port

    def compare_runs(
        self,
        *,
        baseline_run_id: str,
        variant_run_id: str,
        significance_threshold_pp: float = 0.15,
        post_window_days: int = 5,
    ) -> BacktestDivergenceComparisonView:
        """Load two persisted runs and compute first-divergence-day analysis."""
        baseline = self._backtest_query.get_run(baseline_run_id)
        if baseline is None:
            raise AppNotFoundError(
                f"baseline backtest run not found: {baseline_run_id}"
            )
        variant = self._backtest_query.get_run(variant_run_id)
        if variant is None:
            raise AppNotFoundError(f"variant backtest run not found: {variant_run_id}")

        baseline_nav = _extract_nav_points(
            self._backtest_query.get_nav_series(baseline_run_id)
        )
        variant_nav = _extract_nav_points(
            self._backtest_query.get_nav_series(variant_run_id)
        )
        baseline_trades = _extract_trade_costs(self._backtest_query, baseline_run_id)
        variant_trades = _extract_trade_costs(self._backtest_query, variant_run_id)

        try:
            analysis = self._math.analyze_backtest_divergence(
                baseline_nav=baseline_nav,
                variant_nav=variant_nav,
                baseline_trades=baseline_trades,
                variant_trades=variant_trades,
                significance_threshold_pp=significance_threshold_pp,
                post_window_days=post_window_days,
            )
        except ValueError as exc:
            raise AppQueryError(str(exc), code="BACKTEST_DIVERGENCE_INVALID") from exc

        return BacktestDivergenceComparisonView(
            baseline_run_id=baseline_run_id,
            variant_run_id=variant_run_id,
            baseline_strategy_id=baseline.strategy_id,
            variant_strategy_id=variant.strategy_id,
            analysis=analysis,
        )
