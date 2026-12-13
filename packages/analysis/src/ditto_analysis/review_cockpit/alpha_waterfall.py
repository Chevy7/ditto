"""Model -> Paper -> Manual 4-leg Execution Alpha Waterfall with strict closure."""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal

__all__ = [
    "ExecutionAlphaWaterfall",
    "OverrideTradeInput",
    "TimingTradeInput",
    "VetoSignalInput",
    "WaterfallLeg",
    "compute_execution_alpha_waterfall",
]

_IDENTITY_TOL = 1e-10


@dataclass(frozen=True, slots=True)
class TimingTradeInput:
    """One manual fill matched to a Paper/Model signal for PA/ICT timing spread."""

    trade_id: str
    instrument_id: int
    direction: Literal["buy", "sell"]
    paper_reference_price: float
    manual_fill_price: float
    quantity: float
    portfolio_nav_basis: float


@dataclass(frozen=True, slots=True)
class VetoSignalInput:
    """One vetoed signal with ex-post asset return vs cash return over the period."""

    veto_id: str
    signal_id: str
    instrument_id: int
    direction: Literal["buy", "sell"]
    signal_weight: float
    reference_price: float
    period_end_price: float
    cash_return: float = 0.0


@dataclass(frozen=True, slots=True)
class OverrideTradeInput:
    """One unscheduled/discretionary trade or early stop/take-profit exit."""

    trade_id: str
    kind: Literal["discretionary", "early_exit", "sizing_override"]
    estimated_return_impact: float


@dataclass(frozen=True, slots=True)
class WaterfallLeg:
    """One leg of the 4-leg Execution Alpha bridge with linked audit IDs."""

    leg_id: Literal["friction", "timing", "veto", "override_exit"]
    label: str
    delta_return: float
    linked_trade_ids: tuple[str, ...] = ()
    linked_veto_ids: tuple[str, ...] = ()
    detail_note: str = ""


@dataclass(frozen=True, slots=True)
class ExecutionAlphaWaterfall:
    """
    Exact 4-leg Model -> Paper -> Manual Execution Alpha Waterfall.

    Guarantees
    ``manual - model == friction + timing + veto + override_exit``.
    """

    model_return: float
    paper_return: float
    manual_return: float
    total_gap_return: float
    delta_friction: float
    delta_timing: float
    delta_veto: float
    delta_override_exit: float
    discretionary_return: float
    early_exit_return: float
    residual_override_return: float
    identity_error: float
    legs: tuple[WaterfallLeg, ...]


def _require_finite(value: float, name: str) -> float:
    if not math.isfinite(value):
        raise ValueError(f"{name} must be finite")
    return float(value)


def compute_execution_alpha_waterfall(
    *,
    model_return: float,
    paper_return: float,
    manual_return: float,
    timing_trades: Sequence[TimingTradeInput] = (),
    vetoed_signals: Sequence[VetoSignalInput] = (),
    override_trades: Sequence[OverrideTradeInput] = (),
) -> ExecutionAlphaWaterfall:
    """Compute exact 4-leg Model -> Paper -> Manual Execution Alpha Waterfall."""
    r_model = _require_finite(model_return, "model_return")
    r_paper = _require_finite(paper_return, "paper_return")
    r_manual = _require_finite(manual_return, "manual_return")
    total_gap = r_manual - r_model

    # Leg 1: Execution friction = Paper - Model
    delta_friction = r_paper - r_model

    # Leg 2: PA/ICT/Wyckoff Timing Alpha on matched signals
    delta_timing = 0.0
    timing_ids: list[str] = []
    for t in timing_trades:
        if t.portfolio_nav_basis <= 0.0 or t.quantity <= 0.0:
            raise ValueError(f"invalid nav/quantity on timing trade {t.trade_id}")
        _require_finite(t.paper_reference_price, "paper_reference_price")
        _require_finite(t.manual_fill_price, "manual_fill_price")
        # BUY: filling lower than Paper reference saves cost (+alpha).
        # SELL: filling higher than Paper reference captures extra proceeds (+alpha).
        price_edge = (
            (t.paper_reference_price - t.manual_fill_price)
            if t.direction == "buy"
            else (t.manual_fill_price - t.paper_reference_price)
        )
        delta_timing += (price_edge * t.quantity) / t.portfolio_nav_basis
        timing_ids.append(t.trade_id)

    # Leg 3: Veto Alpha = ex-post performance of vetoed signals relative to cash
    delta_veto = 0.0
    veto_ids: list[str] = []
    for v in vetoed_signals:
        if v.reference_price <= 0.0 or v.period_end_price <= 0.0:
            raise ValueError(f"invalid prices on veto signal {v.veto_id}")
        _require_finite(v.signal_weight, "signal_weight")
        _require_finite(v.cash_return, "cash_return")
        asset_ret = (v.period_end_price - v.reference_price) / v.reference_price
        # Vetoing a BUY means holding cash instead of asset => w * (cash - asset).
        # Vetoing a SELL means keeping asset instead of cash => w * (asset - cash).
        contrib = (
            v.signal_weight * (v.cash_return - asset_ret)
            if v.direction == "buy"
            else v.signal_weight * (asset_ret - v.cash_return)
        )
        delta_veto += contrib
        veto_ids.append(v.veto_id)

        # Leg 4: Override & Exit closes identity (discretionary + early exits).
    delta_override_exit = total_gap - delta_friction - delta_timing - delta_veto
    discretionary_ret = sum(
        _require_finite(o.estimated_return_impact, "override_impact")
        for o in override_trades
        if o.kind == "discretionary"
    )
    early_exit_ret = sum(
        _require_finite(o.estimated_return_impact, "override_impact")
        for o in override_trades
        if o.kind == "early_exit"
    )
    residual_override = delta_override_exit - discretionary_ret - early_exit_ret
    override_ids = tuple(dict.fromkeys(o.trade_id for o in override_trades))

    reconstructed = delta_friction + delta_timing + delta_veto + delta_override_exit
    identity_error = abs(reconstructed - total_gap)
    if identity_error > _IDENTITY_TOL:
        raise AssertionError(
            f"Execution Alpha Waterfall identity violated: err={identity_error:.3e}"
        )

    legs = (
        WaterfallLeg(
            leg_id="friction",
            label="执行摩擦 (Paper - Model)",
            delta_return=delta_friction,
            detail_note="滑点、冲击成本、一字板/停牌与佣金印花税拖累",
        ),
        WaterfallLeg(
            leg_id="timing",
            label="择时价差 (PA/ICT/威科夫)",
            delta_return=delta_timing,
            linked_trade_ids=tuple(dict.fromkeys(timing_ids)),
            detail_note="匹配信号的实盘成交价相对 Paper 机械价的价差收益",
        ),
        WaterfallLeg(
            leg_id="veto",
            label="否决信号 Alpha (Veto)",
            delta_return=delta_veto,
            linked_veto_ids=tuple(dict.fromkeys(veto_ids)),
            detail_note="被主动放弃信号事后相对现金的超额/避坑收益",
        ),
        WaterfallLeg(
            leg_id="override_exit",
            label="主观覆盖与止盈止损",
            delta_return=delta_override_exit,
            linked_trade_ids=override_ids,
            detail_note="计划外主观交易、仓位偏离与提前止盈止损余项闭合",
        ),
    )
    return ExecutionAlphaWaterfall(
        model_return=r_model,
        paper_return=r_paper,
        manual_return=r_manual,
        total_gap_return=total_gap,
        delta_friction=delta_friction,
        delta_timing=delta_timing,
        delta_veto=delta_veto,
        delta_override_exit=delta_override_exit,
        discretionary_return=discretionary_ret,
        early_exit_return=early_exit_ret,
        residual_override_return=residual_override,
        identity_error=identity_error,
        legs=legs,
    )
