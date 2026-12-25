"""Backtest multi-run first-divergence-day comparison query service."""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date
from typing import Final, cast

from ditto_analysis.research.backtest_divergence import (
    BacktestCostBreakdown,
    BacktestCostComparison,
    BacktestDivergenceAnalysis,
    DailyHoldingImpactInput,
    NavPointInput,
    TradeCostInput,
    analyze_backtest_divergence,
)
from ditto_data.lake.query_service import LakeQueryService
from ditto_kernel.query_clock import QueryClock
from ditto_kernel.reference import InstrumentMasterRow, ReferenceReaderPort
from ditto_platform.foundation import logger

from ditto_application.exceptions import AppNotFoundError, AppQueryError
from ditto_application.queries.backtest import BacktestQueryFacade

__all__ = [
    "BacktestDivergenceComparisonView",
    "BacktestDivergenceQueryService",
]

_ZERO_EPS: Final[float] = 1e-9
_MIN_COMMON_DATES: Final[int] = 2


@dataclass(frozen=True, slots=True)
class BacktestDivergenceComparisonView:
    """Two-run backtest divergence comparison response model."""

    baseline_run_id: str
    variant_run_id: str
    baseline_strategy_id: str
    variant_strategy_id: str
    analysis: BacktestDivergenceAnalysis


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


def _extract_nav_points(rows: list[dict[str, object]]) -> tuple[NavPointInput, ...]:
    out: list[NavPointInput] = []
    for row in rows:
        dt = row.get("trade_date")
        nav = row.get("nav")
        if (
            isinstance(dt, str)
            and isinstance(nav, (int, float))
            and not isinstance(nav, bool)
        ):
            out.append(NavPointInput(trade_date=dt, nav=float(nav)))
    return tuple(out)


def _extract_trade_costs(
    facade: BacktestQueryFacade,
    run_id: str,
) -> tuple[TradeCostInput, ...]:
    report = facade.get_report(run_id)
    if isinstance(report, Mapping):
        fee_stmt = report.get("fee_statement")
        if isinstance(fee_stmt, Mapping):
            raw_fills = fee_stmt.get("fills")
            if isinstance(raw_fills, list) and raw_fills:
                fills: list[TradeCostInput] = []
                for item in cast(list[object], raw_fills):
                    if not isinstance(item, Mapping):
                        continue
                    rec = cast(Mapping[str, object], item)
                    raw_sym = rec.get("symbol")
                    fills.append(
                        TradeCostInput(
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
        TradeCostInput(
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


def _apply_trades_to_qty(
    qty: dict[int, float],
    day_trades: list[TradeCostInput],
) -> None:
    for tr in day_trades:
        direction = tr.direction.strip().lower()
        delta = (
            float(tr.quantity) if direction in {"buy", "long"} else -float(tr.quantity)
        )
        new_q = qty.get(tr.instrument_id, 0.0) + delta
        if new_q <= _ZERO_EPS:
            qty.pop(tr.instrument_id, None)
        else:
            qty[tr.instrument_id] = new_q


def _reconstruct_holdings_by_date(
    dates: list[str],
    trades: tuple[TradeCostInput, ...],
) -> tuple[dict[str, dict[int, float]], dict[int, str | None]]:
    """Replay fill quantities chronologically to estimate start-of-day holdings."""
    trades_by_date: dict[str, list[TradeCostInput]] = {}
    symbols: dict[int, str | None] = {}
    for t in trades:
        if t.instrument_id <= 0 or t.quantity <= 0:
            continue
        trades_by_date.setdefault(t.trade_date, []).append(t)
        if t.symbol:
            symbols.setdefault(t.instrument_id, t.symbol)
    qty: dict[int, float] = {}
    start_of_day: dict[str, dict[int, float]] = {}
    all_trade_dates = sorted(trades_by_date)
    t_idx = 0
    for dt in dates:
        while t_idx < len(all_trade_dates) and all_trade_dates[t_idx] < dt:
            _apply_trades_to_qty(qty, trades_by_date[all_trade_dates[t_idx]])
            t_idx += 1
        start_of_day[dt] = dict(qty)
        if t_idx < len(all_trade_dates) and all_trade_dates[t_idx] == dt:
            _apply_trades_to_qty(qty, trades_by_date[dt])
            t_idx += 1
    return start_of_day, symbols


def _load_daily_close_map(
    lake_query: LakeQueryService,
    *,
    instrument_ids: list[int],
    start_date: date,
    end_date: date,
) -> dict[tuple[int, str], float]:
    """Load PIT closes from eq_bar_daily + etf_bar_daily for drift checks."""
    closes: dict[tuple[int, str], float] = {}
    if not instrument_ids:
        return closes
    clock = QueryClock.post_close(end_date)
    for ds in ("eq_bar_daily", "etf_bar_daily"):
        try:
            frame = lake_query.query(
                ds,
                clock=clock,
                start_date=start_date,
                end_date=end_date,
                instrument_ids=instrument_ids,
            )
        except Exception as exc:
            logger.debug(
                "Skipping daily close lookup for backtest divergence",
                event="backtest_divergence_close_lookup_skipped",
                dataset=ds,
                error=str(exc),
            )
            continue
        if frame.is_empty() or "close" not in frame.columns:
            continue
        for row in frame.select("instrument_id", "trade_date", "close").iter_rows(
            named=True
        ):
            iid = int(row["instrument_id"])
            td_raw = row["trade_date"]
            td_s = td_raw.isoformat() if isinstance(td_raw, date) else str(td_raw)
            close_v = row.get("close")
            if (
                isinstance(close_v, (int, float))
                and not isinstance(close_v, bool)
                and close_v > 0
            ):
                closes[(iid, td_s)] = float(close_v)
    return closes


class BacktestDivergenceQueryService:
    """Compare two backtest runs for first divergence, post-5d & 4-item costs."""

    def __init__(
        self,
        *,
        backtest_query: BacktestQueryFacade,
        lake_query: LakeQueryService | None = None,
        reference_store: ReferenceReaderPort | None = None,
    ) -> None:
        self._backtest_query = backtest_query
        self._lake_query = lake_query
        self._reference_store = reference_store

    def _compute_holding_impacts(
        self,
        *,
        baseline_nav: tuple[NavPointInput, ...],
        variant_nav: tuple[NavPointInput, ...],
        baseline_trades: tuple[TradeCostInput, ...],
        variant_trades: tuple[TradeCostInput, ...],
    ) -> tuple[DailyHoldingImpactInput, ...]:
        if self._lake_query is None or (not baseline_trades and not variant_trades):
            return ()
        base_nav_map = {p.trade_date: p.nav for p in baseline_nav if p.nav > 0}
        var_nav_map = {p.trade_date: p.nav for p in variant_nav if p.nav > 0}
        common_dates = sorted(set(base_nav_map) & set(var_nav_map))
        if len(common_dates) < _MIN_COMMON_DATES:
            return ()
        base_hold, base_syms = _reconstruct_holdings_by_date(
            common_dates, baseline_trades
        )
        var_hold, var_syms = _reconstruct_holdings_by_date(common_dates, variant_trades)
        all_iids = sorted(
            {
                iid
                for day_map in (*base_hold.values(), *var_hold.values())
                for iid in day_map
            }
        )
        if not all_iids:
            return ()
        closes = _load_daily_close_map(
            self._lake_query,
            instrument_ids=all_iids,
            start_date=date.fromisoformat(common_dates[0]),
            end_date=date.fromisoformat(common_dates[-1]),
        )
        if not closes:
            return ()
        inst_meta: dict[int, InstrumentMasterRow] = (
            {r.instrument_id: r for r in self._reference_store.list_instruments()}
            if self._reference_store is not None
            else {}
        )
        impacts: list[DailyHoldingImpactInput] = []
        for idx in range(1, len(common_dates)):
            prev_dt = common_dates[idx - 1]
            cur_dt = common_dates[idx]
            b_nav = base_nav_map[prev_dt]
            v_nav = var_nav_map[prev_dt]
            if b_nav <= 0.0 or v_nav <= 0.0:
                continue
            b_pos = base_hold.get(cur_dt, {})
            v_pos = var_hold.get(cur_dt, {})
            day_iids = sorted(set(b_pos) | set(v_pos))
            for iid in day_iids:
                c_prev = closes.get((iid, prev_dt))
                c_cur = closes.get((iid, cur_dt))
                if c_prev is None or c_cur is None or c_prev <= 0.0:
                    continue
                ret = (c_cur - c_prev) / c_prev
                w_base = (b_pos.get(iid, 0.0) * c_prev) / b_nav
                w_var = (v_pos.get(iid, 0.0) * c_prev) / v_nav
                w_diff = w_var - w_base
                if abs(w_diff) <= _ZERO_EPS:
                    continue
                meta = inst_meta.get(iid)
                sym = (
                    meta.vendor_code
                    if meta is not None
                    else (var_syms.get(iid) or base_syms.get(iid))
                )
                impacts.append(
                    DailyHoldingImpactInput(
                        trade_date=cur_dt,
                        instrument_id=iid,
                        symbol=sym,
                        name=meta.name if meta is not None else None,
                        return_impact_pp=w_diff * ret * 100.0,
                        weight_diff=w_diff,
                    )
                )
        return tuple(impacts)

    @staticmethod
    def _empty_incomparable(message: str) -> BacktestDivergenceAnalysis:
        zero_cost = BacktestCostBreakdown(
            commission=0.0,
            stamp_duty=0.0,
            transfer_fee=0.0,
            slippage=0.0,
            total_cost=0.0,
        )
        return BacktestDivergenceAnalysis(
            is_coincident=False,
            summary_sentence=message,
            first_divergence_date=None,
            same_day_return_diff_pp=None,
            post_5d_window_dates=(),
            post_5d_cumulative_diff_pp=None,
            post_5d_impact_contributors=(),
            cost_breakdown=BacktestCostComparison(
                baseline=zero_cost, variant=zero_cost, delta=zero_cost
            ),
            aligned_series=(),
            comparison_status="incomparable_no_overlap",
            common_date_count=0,
            post_window_observed_days=0,
            missing_trading_days=(),
        )

    @staticmethod
    def _check_caliber_compatibility(
        baseline_cfg_raw: str, variant_cfg_raw: str
    ) -> str | None:
        def _parse(raw: str) -> dict[str, object]:
            if not raw:
                return {}
            try:
                data = json.loads(raw)
                return cast("dict[str, object]", data) if isinstance(data, dict) else {}
            except json.JSONDecodeError:
                return {}

        b_cfg = _parse(baseline_cfg_raw)
        v_cfg = _parse(variant_cfg_raw)
        for key, label in (("currency", "币种"), ("price_mode", "成交价口径")):
            b_val = b_cfg.get(key)
            v_val = v_cfg.get(key)
            if b_val and v_val and b_val != v_val:
                return (
                    f"两版回测{label}不一致 ({b_val} vs {v_val}), "
                    "口径不相容暂不可比较。"
                )
        return None

    def _load_optional_nav(
        self, run_id: str
    ) -> tuple[tuple[NavPointInput, ...], str | None]:
        try:
            pts = _extract_nav_points(self._backtest_query.get_nav_series(run_id))
            return pts, None
        except AppNotFoundError:
            return (), "缺少净值序列"
        except AppQueryError:
            return (), "净值产物损坏或读取失败"

    def _resolve_expected_trading_days(
        self,
        baseline_nav: tuple[NavPointInput, ...],
        variant_nav: tuple[NavPointInput, ...],
    ) -> tuple[str, ...] | None:
        if self._reference_store is None:
            return None
        list_days = getattr(self._reference_store, "list_trading_days", None)
        if not callable(list_days):
            return None
        common_dates = sorted(
            {p.trade_date for p in baseline_nav if p.nav > 0}
            & {p.trade_date for p in variant_nav if p.nav > 0}
        )
        if len(common_dates) < _MIN_COMMON_DATES:
            return None
        raw_days = list_days(
            start_date=date.fromisoformat(common_dates[0]),
            end_date=date.fromisoformat(common_dates[-1]),
        )
        return tuple(d.isoformat() if isinstance(d, date) else str(d) for d in raw_days)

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

        caliber_err = self._check_caliber_compatibility(
            baseline.config_json, variant.config_json
        )
        if caliber_err is not None:
            return BacktestDivergenceComparisonView(
                baseline_run_id=baseline_run_id,
                variant_run_id=variant_run_id,
                baseline_strategy_id=baseline.strategy_id,
                variant_strategy_id=variant.strategy_id,
                analysis=self._empty_incomparable(caliber_err),
            )

        baseline_nav, baseline_err = self._load_optional_nav(baseline_run_id)
        variant_nav, variant_err = self._load_optional_nav(variant_run_id)
        missing_nav_runs = [
            f"{label}: {reason or '缺少净值序列'}"
            for label, nav, reason in (
                (f"基线 {baseline_run_id}", baseline_nav, baseline_err),
                (f"变体 {variant_run_id}", variant_nav, variant_err),
            )
            if not nav
        ]
        if missing_nav_runs:
            return BacktestDivergenceComparisonView(
                baseline_run_id=baseline_run_id,
                variant_run_id=variant_run_id,
                baseline_strategy_id=baseline.strategy_id,
                variant_strategy_id=variant.strategy_id,
                analysis=self._empty_incomparable(
                    f"无法计算收益分歧 ({'; '.join(missing_nav_runs)})。"
                ),
            )

        baseline_trades = _extract_trade_costs(self._backtest_query, baseline_run_id)
        variant_trades = _extract_trade_costs(self._backtest_query, variant_run_id)
        holding_impacts = self._compute_holding_impacts(
            baseline_nav=baseline_nav,
            variant_nav=variant_nav,
            baseline_trades=baseline_trades,
            variant_trades=variant_trades,
        )
        expected_days = self._resolve_expected_trading_days(baseline_nav, variant_nav)

        try:
            analysis = analyze_backtest_divergence(
                baseline_nav=baseline_nav,
                variant_nav=variant_nav,
                baseline_trades=baseline_trades,
                variant_trades=variant_trades,
                holding_impacts=holding_impacts,
                significance_threshold_pp=significance_threshold_pp,
                post_window_days=post_window_days,
                expected_trading_days=expected_days,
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
