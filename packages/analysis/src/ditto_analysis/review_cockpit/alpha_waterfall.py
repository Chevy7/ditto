"""Model -> Paper -> Manual 8-step closed Execution Alpha Waterfall."""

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
    "WaterfallLegId",
    "WaterfallStep",
    "WaterfallStepId",
    "WaterfallStepKind",
    "compute_execution_alpha_waterfall",
]

type WaterfallLegId = Literal[
    "friction",
    "timing",
    "veto",
    "override_exit",
    "unexplained_residual",
]
type WaterfallStepId = Literal[
    "model",
    "friction",
    "paper",
    "timing",
    "veto",
    "override_exit",
    "unexplained_residual",
    "manual",
]
type WaterfallStepKind = Literal["anchor", "delta"]

_IDENTITY_TOL = 1e-10
_BPS_DIVISOR = 10_000.0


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
    """One vetoed signal with ex-post asset return vs cash return over horizon."""

    veto_id: str
    signal_id: str
    instrument_id: int
    direction: Literal["buy", "sell"]
    signal_weight: float
    reference_price: float
    period_end_price: float
    cash_return: float = 0.0
    slippage_bps: float = 0.0
    commission_rate: float = 0.0
    stamp_duty_rate: float = 0.0
    transfer_fee_rate: float = 0.0


@dataclass(frozen=True, slots=True)
class OverrideTradeInput:
    """One unscheduled/discretionary trade or early stop/take-profit exit."""

    trade_id: str
    kind: Literal["discretionary", "early_exit", "sizing_override"]
    estimated_return_impact: float


@dataclass(frozen=True, slots=True)
class WaterfallLeg:
    """One delta leg of the closed Execution Alpha bridge with linked audit IDs."""

    leg_id: WaterfallLegId
    label: str
    delta_return: float
    linked_trade_ids: tuple[str, ...] = ()
    linked_veto_ids: tuple[str, ...] = ()
    detail_note: str = ""


@dataclass(frozen=True, slots=True)
class WaterfallStep:
    """One step in the 8-step closed Execution Alpha Waterfall sequence."""

    step_index: int
    step_id: WaterfallStepId
    step_kind: WaterfallStepKind
    label: str
    start_value: float
    end_value: float
    delta_return: float
    linked_trade_ids: tuple[str, ...] = ()
    linked_veto_ids: tuple[str, ...] = ()
    detail_note: str = ""


@dataclass(frozen=True, slots=True)
class ExecutionAlphaWaterfall:
    """
    Exact 8-step closed Model -> Paper -> Manual Execution Alpha Waterfall.

    Guarantees both:
    - ``model_return + delta_friction == paper_return``
    - ``paper_return + delta_timing + delta_veto + delta_override_exit
      + delta_unexplained_residual == manual_return``
    where ``delta_override_exit == discretionary_return + early_exit_return`` only.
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
    delta_unexplained_residual: float
    identity_error: float
    legs: tuple[WaterfallLeg, ...]
    steps: tuple[WaterfallStep, ...]


def _require_finite(value: float, name: str) -> float:
    if not math.isfinite(value):
        raise ValueError(f"{name} must be finite")
    return float(value)


def _require_non_negative_rate(value: float, name: str) -> float:
    val = _require_finite(value, name)
    if val < 0.0:
        raise ValueError(f"{name} must be non-negative")
    return val


def _veto_counterfactual_contrib(v: VetoSignalInput) -> float:
    if v.reference_price <= 0.0 or v.period_end_price <= 0.0:
        raise ValueError(f"invalid prices on veto signal {v.veto_id}")
    w = _require_finite(v.signal_weight, "signal_weight")
    r_cash = _require_finite(v.cash_return, "cash_return")
    slip = _require_non_negative_rate(v.slippage_bps, "slippage_bps") / _BPS_DIVISOR
    comm = _require_non_negative_rate(v.commission_rate, "commission_rate")
    stamp = _require_non_negative_rate(v.stamp_duty_rate, "stamp_duty_rate")
    transfer = _require_non_negative_rate(v.transfer_fee_rate, "transfer_fee_rate")

    buy_fee = comm + transfer
    sell_fee = comm + stamp + transfer
    entry_factor = (1.0 + slip) * (1.0 + buy_fee)
    exit_factor = (1.0 - slip) * (1.0 - sell_fee)
    if entry_factor <= 0.0 or exit_factor < 0.0:
        raise ValueError(f"invalid cost assumptions on veto signal {v.veto_id}")

    price_ratio = v.period_end_price / v.reference_price
    if v.direction == "buy":
        # Paper would buy at reference_price*(1+slip)*(1+buy_fee) and exit at
        # period_end_price*(1-slip)*(1-sell_fee); vetoing holds cash instead.
        net_asset_ret = (price_ratio * exit_factor / entry_factor) - 1.0
        return w * (r_cash - net_asset_ret)

    # Vetoing a SELL keeps the asset to period_end_price instead of selling at
    # reference_price*(1-slip)*(1-sell_fee) into cash earning cash_return.
    paper_cash_return = (exit_factor * (1.0 + r_cash)) - 1.0
    kept_asset_return = price_ratio - 1.0
    return w * (kept_asset_return - paper_cash_return)


def _build_steps(
    *,
    r_model: float,
    r_paper: float,
    r_manual: float,
    legs: tuple[WaterfallLeg, ...],
) -> tuple[WaterfallStep, ...]:
    leg_by_id = {leg.leg_id: leg for leg in legs}
    fric = leg_by_id["friction"]
    timing = leg_by_id["timing"]
    veto = leg_by_id["veto"]
    override = leg_by_id["override_exit"]
    residual = leg_by_id["unexplained_residual"]

    c_timing = r_paper + timing.delta_return
    c_veto = c_timing + veto.delta_return
    c_override = c_veto + override.delta_return
    c_residual = c_override + residual.delta_return

    return (
        WaterfallStep(
            step_index=0,
            step_id="model",
            step_kind="anchor",
            label="Model 理论收益",
            start_value=0.0,
            end_value=r_model,
            delta_return=r_model,
            detail_note="期间各调仓信号包逐段连乘得到的无摩擦理论收益",
        ),
        WaterfallStep(
            step_index=1,
            step_id="friction",
            step_kind="delta",
            label=fric.label,
            start_value=r_model,
            end_value=r_model + fric.delta_return,
            delta_return=fric.delta_return,
            linked_trade_ids=fric.linked_trade_ids,
            linked_veto_ids=fric.linked_veto_ids,
            detail_note=fric.detail_note,
        ),
        WaterfallStep(
            step_index=2,
            step_id="paper",
            step_kind="anchor",
            label="Paper 机械模拟收益",
            start_value=0.0,
            end_value=r_paper,
            delta_return=r_paper,
            detail_note="独立模拟账户按机械规则撮合的实测期间收益",
        ),
        WaterfallStep(
            step_index=3,
            step_id="timing",
            step_kind="delta",
            label=timing.label,
            start_value=r_paper,
            end_value=c_timing,
            delta_return=timing.delta_return,
            linked_trade_ids=timing.linked_trade_ids,
            linked_veto_ids=timing.linked_veto_ids,
            detail_note=timing.detail_note,
        ),
        WaterfallStep(
            step_index=4,
            step_id="veto",
            step_kind="delta",
            label=veto.label,
            start_value=c_timing,
            end_value=c_veto,
            delta_return=veto.delta_return,
            linked_trade_ids=veto.linked_trade_ids,
            linked_veto_ids=veto.linked_veto_ids,
            detail_note=veto.detail_note,
        ),
        WaterfallStep(
            step_index=5,
            step_id="override_exit",
            step_kind="delta",
            label=override.label,
            start_value=c_veto,
            end_value=c_override,
            delta_return=override.delta_return,
            linked_trade_ids=override.linked_trade_ids,
            linked_veto_ids=override.linked_veto_ids,
            detail_note=override.detail_note,
        ),
        WaterfallStep(
            step_index=6,
            step_id="unexplained_residual",
            step_kind="delta",
            label=residual.label,
            start_value=c_override,
            end_value=c_residual,
            delta_return=residual.delta_return,
            linked_trade_ids=residual.linked_trade_ids,
            linked_veto_ids=residual.linked_veto_ids,
            detail_note=residual.detail_note,
        ),
        WaterfallStep(
            step_index=7,
            step_id="manual",
            step_kind="anchor",
            label="Manual 实盘收益",
            start_value=0.0,
            end_value=r_manual,
            delta_return=r_manual,
            detail_note="手工实盘账户期间扣费后净收益",
        ),
    )


def compute_execution_alpha_waterfall(
    *,
    model_return: float,
    paper_return: float,
    manual_return: float,
    timing_trades: Sequence[TimingTradeInput] = (),
    vetoed_signals: Sequence[VetoSignalInput] = (),
    override_trades: Sequence[OverrideTradeInput] = (),
) -> ExecutionAlphaWaterfall:
    """Compute exact 8-step closed Execution Alpha Waterfall."""
    r_model = _require_finite(model_return, "model_return")
    r_paper = _require_finite(paper_return, "paper_return")
    r_manual = _require_finite(manual_return, "manual_return")
    total_gap = r_manual - r_model

    # Leg 1: Execution friction = Paper - Model (closes Model -> Paper)
    delta_friction = r_paper - r_model

    # Leg 2: PA/ICT/Wyckoff Timing Alpha on matched signals
    delta_timing = 0.0
    timing_ids: list[str] = []
    for t in timing_trades:
        if t.portfolio_nav_basis <= 0.0 or t.quantity <= 0.0:
            raise ValueError(f"invalid nav/quantity on timing trade {t.trade_id}")
        _require_finite(t.paper_reference_price, "paper_reference_price")
        _require_finite(t.manual_fill_price, "manual_fill_price")
        price_edge = (
            (t.paper_reference_price - t.manual_fill_price)
            if t.direction == "buy"
            else (t.manual_fill_price - t.paper_reference_price)
        )
        delta_timing += (price_edge * t.quantity) / t.portfolio_nav_basis
        timing_ids.append(t.trade_id)

    # Leg 3: Veto Alpha = ex-post Paper-parity counterfactual performance vs cash
    delta_veto = 0.0
    veto_ids: list[str] = []
    for v in vetoed_signals:
        delta_veto += _veto_counterfactual_contrib(v)
        veto_ids.append(v.veto_id)

    # Leg 4: Override & Exit = discretionary + early_exit ONLY (never absorbs residual)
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
    delta_override_exit = discretionary_ret + early_exit_ret
    override_ids = tuple(
        dict.fromkeys(
            o.trade_id
            for o in override_trades
            if o.kind in {"discretionary", "early_exit"}
        )
    )

    # Leg 5: Independent Unexplained Residual strictly closes Paper -> Manual
    delta_unexplained_residual = (
        (r_manual - r_paper) - delta_timing - delta_veto - delta_override_exit
    )

    model_to_paper_err = abs((r_model + delta_friction) - r_paper)
    paper_to_manual_err = abs(
        (
            r_paper
            + delta_timing
            + delta_veto
            + delta_override_exit
            + delta_unexplained_residual
        )
        - r_manual
    )
    total_gap_err = abs(
        (
            delta_friction
            + delta_timing
            + delta_veto
            + delta_override_exit
            + delta_unexplained_residual
        )
        - total_gap
    )
    identity_error = max(model_to_paper_err, paper_to_manual_err, total_gap_err)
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
            detail_note="被主动放弃信号按固定退出窗口与 Paper 费滑测算的反事实超额",
        ),
        WaterfallLeg(
            leg_id="override_exit",
            label="主观覆盖与止盈止损",
            delta_return=delta_override_exit,
            linked_trade_ids=override_ids,
            detail_note="计划外主观交易与提前止盈止损净贡献 (不含未解释残差)",
        ),
        WaterfallLeg(
            leg_id="unexplained_residual",
            label="未解释残差",
            delta_return=delta_unexplained_residual,
            detail_note="仓位偏离、跨日复利交互或未记录成本导致的独立闭合残差",
        ),
    )
    steps = _build_steps(
        r_model=r_model,
        r_paper=r_paper,
        r_manual=r_manual,
        legs=legs,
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
        residual_override_return=delta_unexplained_residual,
        delta_unexplained_residual=delta_unexplained_residual,
        identity_error=identity_error,
        legs=legs,
        steps=steps,
    )
