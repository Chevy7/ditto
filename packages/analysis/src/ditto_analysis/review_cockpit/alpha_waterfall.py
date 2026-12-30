"""Model -> Paper -> Manual 8-step closed Execution Alpha Waterfall."""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from typing import Literal

__all__ = [
    "DataRevisionLogInput",
    "DriftBlockedOrder",
    "DriftCause",
    "DriftDailyNavInput",
    "DriftDailyPoint",
    "DriftTradeFill",
    "DriftTradeMismatch",
    "ExecutionAlphaWaterfall",
    "LiveBacktestDriftInput",
    "LiveBacktestDriftReport",
    "OverrideTradeInput",
    "TimingTradeInput",
    "VetoPriceEvidence",
    "VetoSignalInput",
    "WaterfallLeg",
    "WaterfallLegId",
    "WaterfallStep",
    "WaterfallStepId",
    "WaterfallStepKind",
    "compute_execution_alpha_waterfall",
    "compute_live_backtest_drift",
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
class VetoPriceEvidence:
    """Actual observation days and unadjusted close for the simulated exit."""

    ticker: str
    signal_date: date
    exit_date: date
    exit_close: float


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
    evidence: VetoPriceEvidence | None = None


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


def _veto_evidence(v: VetoSignalInput, contribution: float) -> str:
    evidence = v.evidence
    if evidence is None:
        return f"{v.veto_id} · 原行情日待核"
    direction = "否决买入 · 持有现金" if v.direction == "buy" else "否决卖出 · 保留持仓"
    points = contribution * 100
    delta = f"{points:+.4f}" if abs(points) >= 0.0001 else f"{points:+.8g}"
    return (
        f"{evidence.ticker} · {v.veto_id} · 信号 {v.signal_id} · {direction} · "
        f"权重 {v.signal_weight * 100:.12g}% · {delta} 个百分点\n"
        f"{evidence.signal_date} 参考价 {v.reference_price:.12g} → "
        f"{evidence.exit_date} 收盘 {evidence.exit_close:.12g} · "
        f"按两日复权比折算退出价 {v.period_end_price:.12g}\n"
        f"模拟滑点 {v.slippage_bps:g} bp · 佣金 {v.commission_rate * 100:g}% · "
        f"卖出印花税 {v.stamp_duty_rate * 100:g}% · "
        f"过户费 {v.transfer_fee_rate * 100:g}% · "
        f"现金收益 {v.cash_return * 100:g}%"
    )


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
    veto_details: list[str] = []
    for v in vetoed_signals:
        contribution = _veto_counterfactual_contrib(v)
        delta_veto += contribution
        veto_ids.append(v.veto_id)
        veto_details.append(_veto_evidence(v, contribution))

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
            detail_note="模拟收益减模型收益。缺少逐笔映射。无法拆分滑点、费用或未成交影响。",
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
            label="主动否决",
            delta_return=delta_veto,
            linked_veto_ids=tuple(dict.fromkeys(veto_ids)),
            detail_note="\n\n".join(veto_details)
            or "本期无可核算的否决个案。未能解释的差额保留在残差。",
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


# ---------------------------------------------------------------------------
# Stage N4C · Live/Paper vs Backtest Daily Drift Reconciliation
# ---------------------------------------------------------------------------

type DriftCause = Literal[
    "aligned",
    "data_revision",
    "fill_price_spread",
    "missed_fill_halt_limit",
    "unexplained_residual",
]
type TradeMismatchCause = Literal[
    "fill_price_spread",
    "missed_fill_halt_limit",
    "unmatched_fill",
]

_DRIFT_EPS = 1e-12
_ALIGNED_TOL = 1e-6
_COST_DIFF_TOL = 1e-4


@dataclass(frozen=True, slots=True)
class DriftDailyNavInput:
    """One aligned trading day observation comparing Paper vs Backtest."""

    trade_date: date
    paper_nav: float
    backtest_nav: float
    paper_daily_return: float
    backtest_daily_return: float


@dataclass(frozen=True, slots=True)
class DriftTradeFill:
    """One executed fill on either Paper or Backtest side."""

    trade_date: date
    instrument_id: int
    ticker: str
    side: Literal["buy", "sell"]
    quantity: float
    price: float
    fees: float = 0.0
    tax: float = 0.0


@dataclass(frozen=True, slots=True)
class DriftBlockedOrder:
    """One blocked/deferred order (typically suspension or limit-up/down)."""

    trade_date: date
    instrument_id: int
    ticker: str
    side: Literal["buy", "sell"]
    target_quantity: float
    reason: str
    is_halt_or_limit: bool = True


@dataclass(frozen=True, slots=True)
class DataRevisionLogInput:
    """Lake historical_drift_log entry overlapping the reconciliation window."""

    drift_id: int
    dataset_key: str
    partition_key: str
    business_date_min: date | None
    business_date_max: date | None
    rows_added: int
    rows_removed: int
    rows_modified: int
    sample_keys: tuple[str, ...]
    recorded_at: str


@dataclass(frozen=True, slots=True)
class DriftDailyPoint:
    """One reconciled day with 3-cause drift attribution + exact residual closure."""

    trade_date: date
    paper_nav: float
    backtest_nav: float
    paper_daily_return: float
    backtest_daily_return: float
    daily_drift: float
    paper_cumulative_return: float
    backtest_cumulative_return: float
    cumulative_drift: float
    data_revision_drift: float
    fill_price_spread_drift: float
    missed_fill_drift: float
    unexplained_residual: float
    has_data_revision: bool
    has_fill_spread: bool
    has_missed_fill: bool


@dataclass(frozen=True, slots=True)
class DriftTradeMismatch:
    """Trade-level attribution item for fill spread or halt/limit missed fill."""

    trade_date: date
    instrument_id: int
    ticker: str
    side: Literal["buy", "sell"]
    cause: TradeMismatchCause
    paper_quantity: float
    backtest_quantity: float
    paper_price: float | None
    backtest_price: float | None
    spread_bps: float | None
    estimated_drift_impact: float
    detail_note: str


@dataclass(frozen=True, slots=True)
class LiveBacktestDriftInput:
    """Bundled inputs for 3-cause Live/Paper vs Backtest drift decomposition."""

    daily_navs: Sequence[DriftDailyNavInput]
    paper_fills: Sequence[DriftTradeFill] = ()
    backtest_fills: Sequence[DriftTradeFill] = ()
    blocked_orders: Sequence[DriftBlockedOrder] = ()
    halt_or_limit_days: frozenset[tuple[date, int]] = frozenset()
    close_prices: Mapping[tuple[date, int], float] | None = None
    revision_events: Sequence[DataRevisionLogInput] = ()
    initial_nav: float | None = None


@dataclass(frozen=True, slots=True)
class LiveBacktestDriftReport:
    """Complete Carino-closed Live/Paper vs Backtest daily & cumulative drift report."""

    aligned_days: int
    paper_cumulative_return: float
    backtest_cumulative_return: float
    total_cumulative_drift: float
    data_revision_drift: float
    fill_price_spread_drift: float
    missed_fill_drift: float
    unexplained_residual: float
    identity_error: float
    dominant_cause: DriftCause
    daily_points: tuple[DriftDailyPoint, ...]
    trade_mismatches: tuple[DriftTradeMismatch, ...]
    revision_events: tuple[DataRevisionLogInput, ...]


@dataclass(slots=True)
class _AggFill:
    ticker: str
    quantity: float = 0.0
    notional: float = 0.0
    total_cost: float = 0.0

    @property
    def vwap(self) -> float:
        return self.notional / self.quantity if self.quantity > _DRIFT_EPS else 0.0


def _aggregate_fills(
    fills: Sequence[DriftTradeFill],
) -> dict[tuple[date, int, Literal["buy", "sell"]], _AggFill]:
    agg: dict[tuple[date, int, Literal["buy", "sell"]], _AggFill] = {}
    for f in fills:
        if f.quantity <= _DRIFT_EPS or f.price <= _DRIFT_EPS:
            continue
        key = (f.trade_date, f.instrument_id, f.side)
        bucket = agg.get(key)
        if bucket is None:
            bucket = _AggFill(ticker=f.ticker)
            agg[key] = bucket
        bucket.quantity += float(f.quantity)
        bucket.notional += float(f.quantity) * float(f.price)
        bucket.total_cost += max(0.0, float(f.fees)) + max(0.0, float(f.tax))
    return agg


def _carino_factor(r_p: float, r_b: float) -> float:
    if r_p <= -1.0 + 1e-9 or r_b <= -1.0 + 1e-9:
        return 1.0
    diff = r_p - r_b
    if abs(diff) <= _DRIFT_EPS:
        return 1.0 / (1.0 + r_b)
    return (math.log1p(r_p) - math.log1p(r_b)) / diff


def _carino_weights(
    paper_rets: Sequence[float],
    bt_rets: Sequence[float],
    cum_p: float,
    cum_b: float,
) -> tuple[float, ...]:
    n = len(paper_rets)
    if n == 0:
        return ()
    if cum_p <= -1.0 + 1e-9 or cum_b <= -1.0 + 1e-9:
        return tuple(1.0 for _ in range(n))
    k_total = _carino_factor(cum_p, cum_b)
    if abs(k_total) <= _DRIFT_EPS:
        return tuple(1.0 for _ in range(n))
    return tuple(
        _carino_factor(rp, rb) / k_total
        for rp, rb in zip(paper_rets, bt_rets, strict=True)
    )


def _date_has_revision(d: date, revisions: Sequence[DataRevisionLogInput]) -> bool:
    for rev in revisions:
        if (rev.rows_added + rev.rows_removed + rev.rows_modified) <= 0:
            continue
        lo_ok = rev.business_date_min is None or rev.business_date_min <= d
        hi_ok = rev.business_date_max is None or d <= rev.business_date_max
        if lo_ok and hi_ok:
            return True
    return False


def _select_dominant_cause(
    *,
    total_drift: float,
    data_rev: float,
    fill_spread: float,
    missed_fill: float,
    residual: float,
) -> DriftCause:
    if (
        abs(total_drift) <= _ALIGNED_TOL
        and max(abs(data_rev), abs(fill_spread), abs(missed_fill), abs(residual))
        <= _ALIGNED_TOL
    ):
        return "aligned"
    candidates: tuple[tuple[DriftCause, float], ...] = (
        ("data_revision", abs(data_rev)),
        ("fill_price_spread", abs(fill_spread)),
        ("missed_fill_halt_limit", abs(missed_fill)),
        ("unexplained_residual", abs(residual)),
    )
    return max(candidates, key=lambda item: item[1])[0]


@dataclass(slots=True)
class _DriftDayContext:
    p_agg: dict[tuple[date, int, Literal["buy", "sell"]], _AggFill]
    b_agg: dict[tuple[date, int, Literal["buy", "sell"]], _AggFill]
    blocked_by_key: dict[
        tuple[date, int, Literal["buy", "sell"]], list[DriftBlockedOrder]
    ]
    halt_keys: set[tuple[date, int]]
    prices: Mapping[tuple[date, int], float]
    missed_qty: dict[int, float]
    last_known_price: dict[int, float]
    mismatches: list[DriftTradeMismatch]


def _empty_drift_report(
    revision_events: Sequence[DataRevisionLogInput],
) -> LiveBacktestDriftReport:
    return LiveBacktestDriftReport(
        aligned_days=0,
        paper_cumulative_return=0.0,
        backtest_cumulative_return=0.0,
        total_cumulative_drift=0.0,
        data_revision_drift=0.0,
        fill_price_spread_drift=0.0,
        missed_fill_drift=0.0,
        unexplained_residual=0.0,
        identity_error=0.0,
        dominant_cause="aligned",
        daily_points=(),
        trade_mismatches=(),
        revision_events=tuple(revision_events),
    )


def _infer_starting_nav(
    nav: float, daily_ret: float, initial_nav: float | None
) -> float:
    if initial_nav is not None and initial_nav > _DRIFT_EPS:
        return float(initial_nav)
    denom = 1.0 + daily_ret
    base = nav / denom if abs(denom) > _DRIFT_EPS else nav
    return max(base, _DRIFT_EPS)


def _resolve_ts_code(
    iid: int,
    p_item: _AggFill | None,
    b_item: _AggFill | None,
    blks: Sequence[DriftBlockedOrder],
) -> str:
    if p_item is not None:
        return p_item.ticker
    if b_item is not None:
        return b_item.ticker
    if blks:
        return blks[0].ticker
    return f"{iid:06d}"


def _record_fill_spread(
    ctx: _DriftDayContext,
    *,
    td: date,
    iid: int,
    side: Literal["buy", "sell"],
    ticker: str,
    nav_basis: float,
) -> tuple[float, bool]:
    p_item = ctx.p_agg.get((td, iid, side))
    b_item = ctx.b_agg.get((td, iid, side))
    if p_item is None or b_item is None:
        return 0.0, False
    q_match = min(p_item.quantity, b_item.quantity)
    if q_match <= _DRIFT_EPS:
        return 0.0, False
    p_px = p_item.vwap
    b_px = b_item.vwap
    price_diff = (b_px - p_px) * q_match if side == "buy" else (p_px - b_px) * q_match
    p_cost_match = p_item.total_cost * (q_match / p_item.quantity)
    b_cost_match = b_item.total_cost * (q_match / b_item.quantity)
    fee_tax_diff = b_cost_match - p_cost_match
    pnl_diff = price_diff + fee_tax_diff
    impact = pnl_diff / nav_basis
    spread_bps = (
        ((b_px - p_px) / b_px) * _BPS_DIVISOR
        if side == "buy"
        else ((p_px - b_px) / b_px) * _BPS_DIVISOR
    )
    if abs(spread_bps) <= _ALIGNED_TOL and abs(fee_tax_diff) <= _COST_DIFF_TOL:
        return impact, False
    cost_note = (
        f"; 费税差 {fee_tax_diff:+.2f}元" if abs(fee_tax_diff) > _COST_DIFF_TOL else ""
    )
    ctx.mismatches.append(
        DriftTradeMismatch(
            trade_date=td,
            instrument_id=iid,
            ticker=ticker,
            side=side,
            cause="fill_price_spread",
            paper_quantity=round(p_item.quantity, 4),
            backtest_quantity=round(b_item.quantity, 4),
            paper_price=round(p_px, 4),
            backtest_price=round(b_px, 4),
            spread_bps=round(spread_bps, 2),
            estimated_drift_impact=round(impact, 6),
            detail_note=(
                f"Paper成交均价 {p_px:.4f} vs 回测建模价 {b_px:.4f} "
                f"({spread_bps:+.1f} bps{cost_note})"
            ),
        )
    )
    return impact, True


def _record_unmatched_fill(
    ctx: _DriftDayContext,
    *,
    td: date,
    iid: int,
    side: Literal["buy", "sell"],
    ticker: str,
    nav_basis: float,
) -> tuple[float, bool]:
    p_item = ctx.p_agg.get((td, iid, side))
    b_item = ctx.b_agg.get((td, iid, side))
    blks = ctx.blocked_by_key.get((td, iid, side), [])
    q_p = p_item.quantity if p_item is not None else 0.0
    q_b = b_item.quantity if b_item is not None else 0.0
    signed_dq = (q_p - q_b) if side == "buy" else (q_b - q_p)
    if abs(signed_dq) <= _DRIFT_EPS:
        return 0.0, False

    p_px = p_item.vwap if p_item is not None else None
    b_px = b_item.vwap if b_item is not None else None
    is_halt_limit = (td, iid) in ctx.halt_keys or any(b.is_halt_or_limit for b in blks)
    prev_missed = ctx.missed_qty.get(iid, 0.0)
    is_catchup = abs(prev_missed) > _DRIFT_EPS and prev_missed * signed_dq < 0.0

    if not (is_halt_limit or is_catchup):
        ctx.mismatches.append(
            DriftTradeMismatch(
                trade_date=td,
                instrument_id=iid,
                ticker=ticker,
                side=side,
                cause="unmatched_fill",
                paper_quantity=round(q_p, 4),
                backtest_quantity=round(q_b, 4),
                paper_price=round(p_px, 4) if p_px is not None else None,
                backtest_price=round(b_px, 4) if b_px is not None else None,
                spread_bps=None,
                estimated_drift_impact=0.0,
                detail_note="非停牌/涨跌停导致的成交数量差异",
            )
        )
        return 0.0, False

    ref_px = b_px if b_px is not None else (p_px or ctx.prices.get((td, iid)))
    cur_close = ctx.prices.get((td, iid))
    same_day_impact = (
        (signed_dq * (cur_close - ref_px)) / nav_basis
        if ref_px is not None and cur_close is not None
        else 0.0
    )
    updated_missed = prev_missed + signed_dq
    if abs(updated_missed) <= _DRIFT_EPS:
        ctx.missed_qty.pop(iid, None)
    else:
        ctx.missed_qty[iid] = updated_missed
    if is_halt_limit:
        blk_reason = (
            "; ".join(b.reason for b in blks) if blks else "suspension_or_limit"
        )
        ctx.mismatches.append(
            DriftTradeMismatch(
                trade_date=td,
                instrument_id=iid,
                ticker=ticker,
                side=side,
                cause="missed_fill_halt_limit",
                paper_quantity=round(q_p, 4),
                backtest_quantity=round(q_b, 4),
                paper_price=round(p_px, 4) if p_px is not None else None,
                backtest_price=round(b_px, 4) if b_px is not None else None,
                spread_bps=None,
                estimated_drift_impact=round(same_day_impact, 6),
                detail_note=f"停牌/涨跌停导致漏单或延迟成交 ({blk_reason})",
            )
        )
    return same_day_impact, True


def _reconcile_day_execution(
    ctx: _DriftDayContext,
    *,
    td: date,
    nav_basis: float,
    day_keys: Sequence[tuple[int, Literal["buy", "sell"]]],
) -> tuple[float, float, bool, bool]:
    # 1. Ongoing holding-diff impact from prior halt/limit missed fills
    missed_drift = 0.0
    for iid, mq in ctx.missed_qty.items():
        if abs(mq) <= _DRIFT_EPS:
            continue
        cur_px = ctx.prices.get((td, iid))
        prev_px = ctx.last_known_price.get(iid)
        if cur_px is not None and prev_px is not None and prev_px > _DRIFT_EPS:
            missed_drift += (mq * (cur_px - prev_px)) / nav_basis

    spread_drift = 0.0
    has_spread = False
    has_missed = abs(missed_drift) > _DRIFT_EPS
    for iid, side in day_keys:
        p_item = ctx.p_agg.get((td, iid, side))
        b_item = ctx.b_agg.get((td, iid, side))
        blks = ctx.blocked_by_key.get((td, iid, side), [])
        ts_code = _resolve_ts_code(iid, p_item, b_item, blks)
        s_imp, s_flag = _record_fill_spread(
            ctx,
            td=td,
            iid=iid,
            side=side,
            ticker=ts_code,
            nav_basis=nav_basis,
        )
        spread_drift += s_imp
        has_spread = has_spread or s_flag

        m_imp, m_flag = _record_unmatched_fill(
            ctx,
            td=td,
            iid=iid,
            side=side,
            ticker=ts_code,
            nav_basis=nav_basis,
        )
        missed_drift += m_imp
        has_missed = has_missed or m_flag

        ref_mem = (
            ctx.prices.get((td, iid))
            or (b_item.vwap if b_item is not None else None)
            or (p_item.vwap if p_item is not None else None)
        )
        if ref_mem is not None and ref_mem > _DRIFT_EPS:
            ctx.last_known_price[iid] = ref_mem

    for iid in list(ctx.missed_qty):
        px_today = ctx.prices.get((td, iid))
        if px_today is not None and px_today > _DRIFT_EPS:
            ctx.last_known_price[iid] = px_today
    return spread_drift, missed_drift, has_spread, has_missed


def _build_drift_context(
    inputs: LiveBacktestDriftInput,
) -> tuple[_DriftDayContext, dict[date, list[tuple[int, Literal["buy", "sell"]]]]]:
    p_agg = _aggregate_fills(inputs.paper_fills)
    b_agg = _aggregate_fills(inputs.backtest_fills)
    blocked_by_key: dict[
        tuple[date, int, Literal["buy", "sell"]], list[DriftBlockedOrder]
    ] = {}
    halt_keys: set[tuple[date, int]] = set(inputs.halt_or_limit_days)
    for blk in inputs.blocked_orders:
        blocked_by_key.setdefault(
            (blk.trade_date, blk.instrument_id, blk.side), []
        ).append(blk)
        if blk.is_halt_or_limit:
            halt_keys.add((blk.trade_date, blk.instrument_id))

    keys_by_date: dict[date, set[tuple[int, Literal["buy", "sell"]]]] = {}
    for td, iid, side in set(p_agg) | set(b_agg) | set(blocked_by_key):
        keys_by_date.setdefault(td, set()).add((iid, side))
    sorted_keys = {td: sorted(items) for td, items in keys_by_date.items()}
    ctx = _DriftDayContext(
        p_agg=p_agg,
        b_agg=b_agg,
        blocked_by_key=blocked_by_key,
        halt_keys=halt_keys,
        prices=inputs.close_prices or {},
        missed_qty={},
        last_known_price={},
        mismatches=[],
    )
    return ctx, sorted_keys


def compute_live_backtest_drift(
    inputs: LiveBacktestDriftInput,
) -> LiveBacktestDriftReport:
    """Decompose daily & cumulative Live/Paper vs Backtest drift into 3 causes."""
    ordered = sorted(inputs.daily_navs, key=lambda item: item.trade_date)
    if not ordered:
        return _empty_drift_report(inputs.revision_events)

    ctx, keys_by_date = _build_drift_context(inputs)
    prev_p_nav = _infer_starting_nav(
        ordered[0].paper_nav, ordered[0].paper_daily_return, inputs.initial_nav
    )
    prev_b_nav = _infer_starting_nav(
        ordered[0].backtest_nav, ordered[0].backtest_daily_return, inputs.initial_nav
    )

    p_cum_factor = 1.0
    b_cum_factor = 1.0
    daily_points: list[DriftDailyPoint] = []
    p_rets: list[float] = []
    b_rets: list[float] = []

    for row in ordered:
        td = row.trade_date
        rp = float(row.paper_daily_return)
        rb = float(row.backtest_daily_return)
        daily_drift = rp - rb
        nav_basis = max(prev_b_nav, prev_p_nav, _DRIFT_EPS)

        spread_drift, missed_drift, has_spread, has_missed = _reconcile_day_execution(
            ctx,
            td=td,
            nav_basis=nav_basis,
            day_keys=keys_by_date.get(td, ()),
        )
        has_rev = _date_has_revision(td, inputs.revision_events)
        # D4 honesty invariant: historical_drift_log records that an upstream
        # revision overlapped day `td`, NOT the unmeasured old-vs-new price
        # delta. Never swallow 100% of unexplained daily drift into
        # data_revision_drift; surface the overlap via `has_data_revision` and
        # preserve unmeasured differences honestly in `unexplained_residual`.
        data_rev_drift = 0.0
        residual = daily_drift - (data_rev_drift + spread_drift + missed_drift)

        p_cum_factor *= 1.0 + rp
        b_cum_factor *= 1.0 + rb
        p_cum = p_cum_factor - 1.0
        b_cum = b_cum_factor - 1.0
        daily_points.append(
            DriftDailyPoint(
                trade_date=td,
                paper_nav=float(row.paper_nav),
                backtest_nav=float(row.backtest_nav),
                paper_daily_return=rp,
                backtest_daily_return=rb,
                daily_drift=daily_drift,
                paper_cumulative_return=p_cum,
                backtest_cumulative_return=b_cum,
                cumulative_drift=p_cum - b_cum,
                data_revision_drift=data_rev_drift,
                fill_price_spread_drift=spread_drift,
                missed_fill_drift=missed_drift,
                unexplained_residual=residual,
                has_data_revision=has_rev,
                has_fill_spread=has_spread,
                has_missed_fill=has_missed,
            )
        )
        p_rets.append(rp)
        b_rets.append(rb)
        prev_p_nav = max(float(row.paper_nav), _DRIFT_EPS)
        prev_b_nav = max(float(row.backtest_nav), _DRIFT_EPS)

    cum_p = p_cum_factor - 1.0
    cum_b = b_cum_factor - 1.0
    total_cum_drift = cum_p - cum_b
    weights = _carino_weights(p_rets, b_rets, cum_p, cum_b)
    cum_data_rev = sum(
        w * pt.data_revision_drift for w, pt in zip(weights, daily_points, strict=True)
    )
    cum_fill_spread = sum(
        w * pt.fill_price_spread_drift
        for w, pt in zip(weights, daily_points, strict=True)
    )
    cum_missed = sum(
        w * pt.missed_fill_drift for w, pt in zip(weights, daily_points, strict=True)
    )
    cum_residual = total_cum_drift - (cum_data_rev + cum_fill_spread + cum_missed)
    identity_error = abs(
        (cum_data_rev + cum_fill_spread + cum_missed + cum_residual) - total_cum_drift
    )
    dominant = _select_dominant_cause(
        total_drift=total_cum_drift,
        data_rev=cum_data_rev,
        fill_spread=cum_fill_spread,
        missed_fill=cum_missed,
        residual=cum_residual,
    )
    return LiveBacktestDriftReport(
        aligned_days=len(daily_points),
        paper_cumulative_return=cum_p,
        backtest_cumulative_return=cum_b,
        total_cumulative_drift=total_cum_drift,
        data_revision_drift=cum_data_rev,
        fill_price_spread_drift=cum_fill_spread,
        missed_fill_drift=cum_missed,
        unexplained_residual=cum_residual,
        identity_error=identity_error,
        dominant_cause=dominant,
        daily_points=tuple(daily_points),
        trade_mismatches=tuple(ctx.mismatches),
        revision_events=tuple(inputs.revision_events),
    )
