"""
Pure zero-I/O account-NAV lot-size discretization diagnostics (Stage S5C D4).

Reuses canonical ``ditto_kernel.microstructure`` lot-stepping rules:
- Main / ChiNext / ETF: ``100 + 100``
- STAR (688xxx): ``200 + 1``
- BSE: ``100 + 1``
- Convertible Bond (CB): ``10 + 10``
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Final

from ditto_kernel.microstructure import (
    InstrumentMicrostructure,
    resolve_instrument_microstructure,
    round_order_quantity,
)
from ditto_kernel.order import OrderSide

__all__ = [
    "L1_TRUNCATION_WARN_THRESHOLD",
    "LotDiscretizationDiagnosticResult",
    "LotDiscretizationItemDiagnostic",
    "LotDiscretizationTarget",
    "compute_lot_size_discretization_diagnostics",
]

L1_TRUNCATION_WARN_THRESHOLD: Final = 0.15
_DEFAULT_BROAD_ETF_SUGGESTIONS: Final[tuple[str, ...]] = (
    "510300.SH",
    "510500.SH",
    "159915.SZ",
)
_STAR_ETF_SUGGESTIONS: Final[tuple[str, ...]] = (
    "588000.SH",
    "510300.SH",
    "510500.SH",
)


@dataclass(frozen=True, slots=True)
class LotDiscretizationTarget:
    """One target position evaluated under real account NAV and board lot rules."""

    instrument_id: int
    ticker: str
    name: str
    asset_class: str
    exchange: str
    board: str | None
    target_weight: float
    price: float
    microstructure: InstrumentMicrostructure | None = None


@dataclass(frozen=True, slots=True)
class LotDiscretizationItemDiagnostic:
    """Per-instrument lot discretization outcome for one target weight."""

    instrument_id: int
    ticker: str
    name: str
    asset_class: str
    board: str
    min_buy_qty: int
    buy_step_qty: int
    price: float
    min_lot_notional_cny: float
    target_weight: float
    realized_weight: float
    weight_abs_diff: float
    realized_qty: int
    is_excluded_over_cap: bool
    is_truncated_to_zero: bool


@dataclass(frozen=True, slots=True)
class LotDiscretizationDiagnosticResult:
    """Account-NAV lot-size discretization summary (AIP-140 ``0..1`` rates)."""

    account_nav_cny: float
    max_single_weight: float
    target_count: int
    realized_count: int
    excluded_over_cap_count: int
    truncated_to_zero_count: int
    target_weight_sum: float
    realized_weight_sum: float
    l1_truncation_error_rate: float
    idle_cash_drag_rate: float
    is_adjustment_recommended: bool
    recommended_max_positions: int | None
    recommended_etf_tickers: tuple[str, ...]
    advice_summary: str | None
    items: tuple[LotDiscretizationItemDiagnostic, ...]


def _resolve_micro(target: LotDiscretizationTarget) -> InstrumentMicrostructure:
    if target.microstructure is not None:
        return target.microstructure
    return resolve_instrument_microstructure(
        asset_class=target.asset_class,
        exchange=target.exchange,
        board=target.board,
        ticker=target.ticker,
    )


def _recommend_position_count(
    *,
    account_nav_cny: float,
    items: Sequence[LotDiscretizationItemDiagnostic],
) -> int | None:
    """Find largest position count K whose median min-lot fits cleanly under cap."""
    if not items or account_nav_cny <= 0.0:
        return None
    lot_costs = sorted(
        it.min_lot_notional_cny for it in items if it.min_lot_notional_cny > 0.0
    )
    if not lot_costs:
        return None
    median_lot = lot_costs[len(lot_costs) // 2]
    if median_lot <= 0.0:
        return None
    # Require target slot notional >= 2.0 * median_lot to keep L1 rounding <= ~0.12
    affordable_k = int(account_nav_cny // (median_lot * 2.0))
    if affordable_k < 1:
        return 1
    return max(min(affordable_k, len(items) - 1), 1)


def compute_lot_size_discretization_diagnostics(
    *,
    account_nav_cny: float,
    targets: Sequence[LotDiscretizationTarget],
    max_single_weight: float = 0.25,
) -> LotDiscretizationDiagnosticResult:
    """
    Evaluate real-account lot-size discretization error under A-share board rules.

    Metric definitions (AIP-140 ``0..1`` decimal rates):
    - ``excluded_over_cap_count``: count of targets with positive weight where
      ``min_buy_qty * price > max_single_weight * account_nav_cny``.
    - ``l1_truncation_error_rate``: ``0.5 * sum(|w_target_i - w_realized_i|)``.
    - ``idle_cash_drag_rate``: ``max(0.0, sum(w_target_i) - sum(w_realized_i))``.
    When ``l1_truncation_error_rate > 0.15``, emits structured position-count
    reduction and/or broad/STAR ETF substitution advice.
    """
    if not math.isfinite(account_nav_cny) or account_nav_cny <= 0.0:
        raise ValueError("account_nav_cny must be a positive finite number")
    eff_cap = (
        float(max_single_weight)
        if math.isfinite(max_single_weight) and 0.0 < max_single_weight <= 1.0
        else 1.0
    )
    cap_notional = eff_cap * account_nav_cny

    rows: list[LotDiscretizationItemDiagnostic] = []
    excluded_over_cap = 0
    truncated_zero = 0
    l1_sum = 0.0
    target_w_sum = 0.0
    realized_w_sum = 0.0
    has_star_excluded = False

    for target in targets:
        w_tgt = (
            max(0.0, float(target.target_weight))
            if math.isfinite(target.target_weight)
            else 0.0
        )
        px = float(target.price) if math.isfinite(target.price) else 0.0
        micro = _resolve_micro(target)
        min_lot_notional = micro.min_buy_qty * px if px > 0.0 else 0.0
        over_cap = w_tgt > 0.0 and px > 0.0 and min_lot_notional > cap_notional

        if over_cap or w_tgt <= 0.0 or px <= 0.0:
            realized_qty = 0
        else:
            capped_notional = min(w_tgt * account_nav_cny, cap_notional)
            desired_qty = math.floor(capped_notional / px + 1e-12)
            realized_qty = round_order_quantity(OrderSide.BUY, desired_qty, 0, micro)

        realized_w = (realized_qty * px) / account_nav_cny if px > 0.0 else 0.0
        abs_diff = abs(w_tgt - realized_w)
        is_zero = w_tgt > 0.0 and realized_qty == 0

        if over_cap:
            excluded_over_cap += 1
            if micro.board == "star":
                has_star_excluded = True
        if is_zero:
            truncated_zero += 1

        target_w_sum += w_tgt
        realized_w_sum += realized_w
        l1_sum += abs_diff
        rows.append(
            LotDiscretizationItemDiagnostic(
                instrument_id=target.instrument_id,
                ticker=target.ticker,
                name=target.name,
                asset_class=target.asset_class,
                board=micro.board,
                min_buy_qty=micro.min_buy_qty,
                buy_step_qty=micro.buy_step_qty,
                price=px,
                min_lot_notional_cny=round(min_lot_notional, 2),
                target_weight=w_tgt,
                realized_weight=realized_w,
                weight_abs_diff=abs_diff,
                realized_qty=realized_qty,
                is_excluded_over_cap=over_cap,
                is_truncated_to_zero=is_zero,
            )
        )

    l1_error = min(1.0, 0.5 * l1_sum)
    idle_cash_drag = min(1.0, max(0.0, target_w_sum - realized_w_sum))
    realized_count = sum(1 for r in rows if r.realized_qty > 0)
    is_all_excluded = len(rows) > 0 and realized_count == 0
    is_adjustment_recommended = (
        l1_error > L1_TRUNCATION_WARN_THRESHOLD
        or excluded_over_cap > 0
        or is_all_excluded
    )

    rec_k: int | None = None
    rec_etfs: tuple[str, ...] = ()
    advice: str | None = None
    if is_adjustment_recommended:
        rec_k = _recommend_position_count(
            account_nav_cny=account_nav_cny,
            items=rows,
        )
        rec_etfs = (
            _STAR_ETF_SUGGESTIONS
            if has_star_excluded
            else _DEFAULT_BROAD_ETF_SUGGESTIONS
        )
        k_hint = (
            f"建议将目标持仓只数缩减至 ≤ {rec_k} 只"
            if rec_k is not None
            else "建议缩减目标持仓只数"
        )
        if excluded_over_cap > 0 or is_all_excluded:
            advice = (
                f"当前账户净值 ¥{account_nav_cny:,.0f} 下有 "
                f"{excluded_over_cap}/{len(rows)} 只标的"
                f"单手超上限排除 (可成交 {realized_count}/{len(rows)} 只), "
                f"整手截断 L1 误差 {l1_error * 100:.1f}%、闲置现金拖累 "
                f"{idle_cash_drag * 100:.1f}%; "
                f"{k_hint}, 或切换宽基/行业 ETF ({', '.join(rec_etfs)}) 替代高价个股。"
            )
        else:
            advice = (
                f"当前账户净值 ¥{account_nav_cny:,.0f} 下整手截断 L1 误差 "
                f"{l1_error * 100:.1f}% (> 15%), "
                f"单手超上限排除 {excluded_over_cap} 只、闲置现金拖累 "
                f"{idle_cash_drag * 100:.1f}%; "
                f"{k_hint}, 或切换宽基/行业 ETF ({', '.join(rec_etfs)}) 替代高价个股。"
            )

    return LotDiscretizationDiagnosticResult(
        account_nav_cny=round(account_nav_cny, 2),
        max_single_weight=eff_cap,
        target_count=len(rows),
        realized_count=realized_count,
        excluded_over_cap_count=excluded_over_cap,
        truncated_to_zero_count=truncated_zero,
        target_weight_sum=target_w_sum,
        realized_weight_sum=realized_w_sum,
        l1_truncation_error_rate=l1_error,
        idle_cash_drag_rate=idle_cash_drag,
        is_adjustment_recommended=is_adjustment_recommended,
        recommended_max_positions=rec_k,
        recommended_etf_tickers=rec_etfs,
        advice_summary=advice,
        items=tuple(rows),
    )
