"""Deterministic batch signal what-if simulation & 3-mode veto preview (zero I/O)."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal
from typing import Final, Literal

__all__ = [
    "BatchHoldingInput",
    "BatchSignalItemInput",
    "BatchSimulateInput",
    "BatchSimulateResult",
    "CashBasis",
    "IndustryExposureDelta",
    "LeaveOneOutCashOption",
    "MutuallyExclusiveScenarioLeg",
    "SameOriginComparison",
    "SinglePositionRiskCheck",
    "VetoPreviewInput",
    "VetoPreviewMode",
    "VetoPreviewResult",
    "preview_signal_veto",
    "simulate_signal_batch",
]

CashBasis = Literal["pre_booking", "includes_booked"]
VetoPreviewMode = Literal["single_view", "in_batch", "not_in_batch"]
SignalSide = Literal["buy", "sell"]

_ZERO: Final = Decimal("0")
_ONE: Final = Decimal("1")
_HUNDRED: Final = Decimal("100")
_Q_MONEY: Final = Decimal("0.01")
_Q_PCT4: Final = Decimal("0.0001")
_Q_RATIO6: Final = Decimal("0.000001")


def _d(value: float | int | Decimal, field_name: str) -> Decimal:
    dec = value if isinstance(value, Decimal) else Decimal(str(value))
    if not dec.is_finite():
        raise ValueError(f"{field_name} must be finite")
    return dec


def _q_money(value: Decimal) -> float:
    return float(value.quantize(_Q_MONEY, rounding=ROUND_HALF_UP))


def _q_ratio6(value: Decimal) -> float:
    return float(value.quantize(_Q_RATIO6, rounding=ROUND_HALF_UP))


def _q_pct4(value: Decimal) -> float:
    return float(value.quantize(_Q_PCT4, rounding=ROUND_HALF_UP))


@dataclass(frozen=True, slots=True)
class BatchHoldingInput:
    """Existing portfolio holding used as pre-batch SW L1 industry exposure base."""

    instrument_id: int
    market_value: float
    industry: str = "Unclassified"
    total_shares: int | None = None
    sellable_shares: int | None = None


@dataclass(frozen=True, slots=True)
class BatchSignalItemInput:
    """One signal execution plan or draft item in a batch simulation."""

    instrument_id: int
    side: SignalSide
    planned_shares: int
    remaining_unconfirmed_shares: int
    plan_price: float
    plan_id: str | None = None
    ticker: str = ""
    name: str = ""
    booked_shares: int = 0
    confirmed_pending_shares: int = 0
    confirmed_pending_price: float | None = None
    stop_price: float | None = None
    industry: str = "Unclassified"
    draft_leg_shares: int | None = None
    draft_leg_price: float | None = None
    exclude_unconfirmed_remaining: bool = False
    stopped_shares: int = 0

    @property
    def actionable_shares(self) -> int:
        return self.remaining_unconfirmed_shares - self.stopped_shares

    @property
    def included_shares(self) -> int:
        return 0 if self.exclude_unconfirmed_remaining else self.actionable_shares


@dataclass(frozen=True, slots=True)
class BatchSimulateInput:
    """Inputs for deterministic batch cash, leave-one-out, 1R, and SW L1 simulation."""

    starting_cash: float
    total_equity: float
    holdings: tuple[BatchHoldingInput, ...]
    items: tuple[BatchSignalItemInput, ...]
    focus_plan_id: str | None = None
    focus_instrument_id: int | None = None
    single_risk_1r_budget_pct: float = 0.01
    max_industry_weight: float = 0.30
    starting_cash_includes_booked: bool | None = None


@dataclass(frozen=True, slots=True)
class LeaveOneOutCashOption:
    """Leave-one-out cash outcome removing ONLY remaining unconfirmed shares."""

    plan_id: str | None
    instrument_id: int
    ticker: str
    name: str
    side: SignalSide
    fixed_confirmed_shares: int
    fixed_cash_delta: float
    removable_shares: int
    can_remove: bool
    cash_delta_if_removed: float
    cash_after_removing: float
    is_shortfall: bool
    shortfall_amount: float


@dataclass(frozen=True, slots=True)
class SinglePositionRiskCheck:
    """4-decimal-place 1R risk check + SW L1 industry concentration check."""

    plan_id: str | None
    instrument_id: int
    ticker: str
    side: SignalSide
    shares: int
    price: float
    stop_price: float | None
    risk_1r_cny: float | None
    risk_1r_rate: float | None
    risk_1r_budget_cny: float
    risk_1r_excess_cny: float
    exceeds_1r_budget: bool
    industry: str
    industry_weight_after: float
    industry_limit_weight: float
    industry_excess_weight: float
    exceeds_industry_limit: bool


@dataclass(frozen=True, slots=True)
class IndustryExposureDelta:
    """SW L1 industry weight before batch, confirmed baseline, and post-batch."""

    industry: str
    pre_batch_value: float
    baseline_confirmed_value: float
    post_batch_value: float
    pre_batch_weight: float
    baseline_confirmed_weight: float
    post_batch_weight: float
    limit_weight: float
    excess_weight: float
    exceeds_limit: bool


@dataclass(frozen=True, slots=True)
class MutuallyExclusiveScenarioLeg:
    """One mutually exclusive scenario from the same starting cash."""

    label: str
    shares: int
    price: float
    cash_delta: float
    ending_cash: float
    industry_weight_after: float


@dataclass(frozen=True, slots=True)
class SameOriginComparison:
    """Same-starting-point mutually exclusive comparison: this leg vs whole plan."""

    plan_id: str | None
    instrument_id: int
    starting_cash: float
    cash_basis: CashBasis
    mutually_exclusive: Literal[True]
    this_leg_scenario: MutuallyExclusiveScenarioLeg
    whole_plan_scenario: MutuallyExclusiveScenarioLeg


@dataclass(frozen=True, slots=True)
class BatchSimulateResult:
    """Deterministic batch simulation result with honest uncomputed VaR/stress."""

    starting_cash: float
    cash_basis: CashBasis
    baseline_confirmed_cash: float
    buys_first_cash: float
    full_batch_cash: float
    full_batch_is_shortfall: bool
    full_batch_shortfall_amount: float
    leave_one_out_cash_options: tuple[LeaveOneOutCashOption, ...]
    single_position_risks: tuple[SinglePositionRiskCheck, ...]
    industry_exposures: tuple[IndustryExposureDelta, ...]
    conflict_count: int
    same_origin_comparison: SameOriginComparison | None
    is_valuation_complete: bool | None = None
    var_status: Literal["uncomputed"] = "uncomputed"
    stress_status: Literal["uncomputed"] = "uncomputed"
    var_value: None = None
    stress_value: None = None


@dataclass(frozen=True, slots=True)
class VetoPreviewInput:
    """Inputs for veto preview across single_view, in_batch, and not_in_batch."""

    mode: VetoPreviewMode
    target: BatchSignalItemInput
    starting_cash: float
    total_equity: float
    holdings: tuple[BatchHoldingInput, ...]
    batch_items: tuple[BatchSignalItemInput, ...] = ()
    single_risk_1r_budget_pct: float = 0.01
    max_industry_weight: float = 0.30


@dataclass(frozen=True, slots=True)
class VetoPreviewResult:
    """Veto impact preview distinguishing batch impact from standalone impact."""

    mode: VetoPreviewMode
    plan_id: str | None
    instrument_id: int
    can_veto: bool
    block_reason: str | None
    batch_cash_before: float | None
    batch_cash_after: float | None
    batch_cash_delta: float
    standalone_cash_before: float
    standalone_cash_after: float
    standalone_cash_delta: float
    industry: str
    industry_weight_before: float | None
    industry_weight_after: float | None
    industry_weight_delta: float | None
    standalone_industry_weight_delta: float | None
    conflict_count_before: int | None
    conflict_count_after: int | None
    conflict_count_delta: int | None
    var_status: Literal["uncomputed"] = "uncomputed"
    stress_status: Literal["uncomputed"] = "uncomputed"


def _signed_cash(side: SignalSide, shares: int, price: Decimal) -> Decimal:
    notional = Decimal(shares) * price
    return notional if side == "sell" else -notional


def _signed_market_value(side: SignalSide, shares: int, price: Decimal) -> Decimal:
    notional = Decimal(shares) * price
    return notional if side == "buy" else -notional


def _normalize_industry(name: str) -> str:
    cleaned = name.strip()
    return cleaned or "Unclassified"


def _validate_item_shares(item: BatchSignalItemInput) -> None:
    if item.instrument_id <= 0:
        raise ValueError("instrument_id must be positive")
    if item.side not in {"buy", "sell"}:
        raise ValueError(f"invalid side: {item.side!r}")
    if item.planned_shares <= 0:
        raise ValueError("planned_shares must be positive")
    if (
        item.booked_shares < 0
        or item.confirmed_pending_shares < 0
        or item.stopped_shares < 0
        or item.actionable_shares < 0
    ):
        raise ValueError("share counts must be non-negative")
    if (
        item.booked_shares
        + item.confirmed_pending_shares
        + item.remaining_unconfirmed_shares
        != item.planned_shares
    ):
        raise ValueError(
            "share conservation violated: booked + confirmed_pending + remaining "
            f"!= planned_shares for instrument {item.instrument_id}"
        )
    if item.draft_leg_shares is not None and (
        item.draft_leg_shares < 0 or item.draft_leg_shares > item.actionable_shares
    ):
        raise ValueError("draft_leg_shares out of bounds for remaining shares")


def _validate_item(
    item: BatchSignalItemInput,
) -> tuple[Decimal, Decimal, Decimal | None]:
    _validate_item_shares(item)
    plan_price = _d(item.plan_price, "plan_price")
    if plan_price <= _ZERO:
        raise ValueError("plan_price must be positive")
    confirmed_price = (
        _d(item.confirmed_pending_price, "confirmed_pending_price")
        if item.confirmed_pending_price is not None
        else plan_price
    )
    if confirmed_price <= _ZERO:
        raise ValueError("confirmed_pending_price must be positive")
    stop_price = (
        _d(item.stop_price, "stop_price") if item.stop_price is not None else None
    )
    if stop_price is not None and stop_price <= _ZERO:
        raise ValueError("stop_price must be positive when set")
    if (
        item.draft_leg_price is not None
        and _d(item.draft_leg_price, "draft_leg_price") <= _ZERO
    ):
        raise ValueError("draft_leg_price must be positive when set")
    return plan_price, confirmed_price, stop_price


def _resolve_cash_basis(
    items: tuple[BatchSignalItemInput, ...],
    explicit: bool | None,
) -> CashBasis:
    if explicit is True or any(item.booked_shares > 0 for item in items):
        return "includes_booked"
    return "pre_booking"


def _compute_industry_exposures(
    *,
    holdings: tuple[BatchHoldingInput, ...],
    items: tuple[BatchSignalItemInput, ...],
    item_prices: list[tuple[Decimal, Decimal, Decimal | None]],
    total_equity: Decimal,
    max_industry_weight: Decimal,
) -> tuple[tuple[IndustryExposureDelta, ...], dict[str, IndustryExposureDelta]]:
    pre_values: dict[str, Decimal] = {}
    for holding in holdings:
        mv = _d(holding.market_value, "holding.market_value")
        if mv < _ZERO:
            raise ValueError("holding market_value must be non-negative")
        ind = _normalize_industry(holding.industry)
        pre_values[ind] = pre_values.get(ind, _ZERO) + mv

    confirmed_deltas: dict[str, Decimal] = {}
    remaining_deltas: dict[str, Decimal] = {}
    for item, (plan_price, confirmed_price, _stop) in zip(
        items, item_prices, strict=True
    ):
        ind = _normalize_industry(item.industry)
        if item.confirmed_pending_shares > 0:
            confirmed_deltas[ind] = confirmed_deltas.get(
                ind, _ZERO
            ) + _signed_market_value(
                item.side, item.confirmed_pending_shares, confirmed_price
            )
        eff_remaining = item.included_shares
        if eff_remaining > 0:
            remaining_deltas[ind] = remaining_deltas.get(
                ind, _ZERO
            ) + _signed_market_value(item.side, eff_remaining, plan_price)

    all_industries = sorted(
        set(pre_values) | {_normalize_industry(item.industry) for item in items}
    )
    limit_value = total_equity * max_industry_weight
    deltas: list[IndustryExposureDelta] = []
    by_industry: dict[str, IndustryExposureDelta] = {}
    for ind in all_industries:
        pre_v = pre_values.get(ind, _ZERO)
        conf_v = max(_ZERO, pre_v + confirmed_deltas.get(ind, _ZERO))
        post_v = max(
            _ZERO,
            pre_v + confirmed_deltas.get(ind, _ZERO) + remaining_deltas.get(ind, _ZERO),
        )
        pre_w = pre_v / total_equity
        conf_w = conf_v / total_equity
        post_w = post_v / total_equity
        exceeds = post_v > limit_value
        excess_w = max(_ZERO, post_w - max_industry_weight) if exceeds else _ZERO
        entry = IndustryExposureDelta(
            industry=ind,
            pre_batch_value=_q_money(pre_v),
            baseline_confirmed_value=_q_money(conf_v),
            post_batch_value=_q_money(post_v),
            pre_batch_weight=_q_ratio6(pre_w),
            baseline_confirmed_weight=_q_ratio6(conf_w),
            post_batch_weight=_q_ratio6(post_w),
            limit_weight=_q_ratio6(max_industry_weight),
            excess_weight=_q_ratio6(excess_w),
            exceeds_limit=exceeds,
        )
        deltas.append(entry)
        by_industry[ind] = entry
    deltas.sort(key=lambda row: (-row.post_batch_weight, row.industry))
    return tuple(deltas), by_industry


def _compute_leave_one_out_options(
    *,
    items: tuple[BatchSignalItemInput, ...],
    item_prices: list[tuple[Decimal, Decimal, Decimal | None]],
    full_batch_cash: Decimal,
) -> tuple[LeaveOneOutCashOption, ...]:
    options: list[LeaveOneOutCashOption] = []
    for item, (plan_price, confirmed_price, _stop) in zip(
        items, item_prices, strict=True
    ):
        removable = item.included_shares
        can_remove = removable > 0
        if can_remove:
            rem_cash = _signed_cash(item.side, removable, plan_price)
            delta_if_removed = -rem_cash
            cash_after = full_batch_cash + delta_if_removed
        else:
            delta_if_removed = _ZERO
            cash_after = full_batch_cash
        is_shortfall = cash_after < _ZERO
        options.append(
            LeaveOneOutCashOption(
                plan_id=item.plan_id,
                instrument_id=item.instrument_id,
                ticker=item.ticker,
                name=item.name,
                side=item.side,
                fixed_confirmed_shares=item.confirmed_pending_shares,
                fixed_cash_delta=_q_money(
                    _signed_cash(
                        item.side, item.confirmed_pending_shares, confirmed_price
                    )
                ),
                removable_shares=removable,
                can_remove=can_remove,
                cash_delta_if_removed=_q_money(delta_if_removed),
                cash_after_removing=_q_money(cash_after),
                is_shortfall=is_shortfall,
                shortfall_amount=_q_money(-cash_after) if is_shortfall else 0.0,
            )
        )
    return tuple(options)


def _compute_single_position_risks(
    *,
    items: tuple[BatchSignalItemInput, ...],
    item_prices: list[tuple[Decimal, Decimal, Decimal | None]],
    exposure_by_ind: dict[str, IndustryExposureDelta],
    total_equity: Decimal,
    risk_budget_cny: Decimal,
) -> tuple[SinglePositionRiskCheck, ...]:
    risk_checks: list[SinglePositionRiskCheck] = []
    for item, (plan_price, confirmed_price, stop_price) in zip(
        items, item_prices, strict=True
    ):
        eff_remaining = item.included_shares
        unbooked = item.confirmed_pending_shares + eff_remaining
        eval_shares = unbooked
        if unbooked > 0:
            weighted_notional = (
                Decimal(item.confirmed_pending_shares) * confirmed_price
                + Decimal(eff_remaining) * plan_price
            )
            eff_price = weighted_notional / Decimal(unbooked)
        else:
            eff_price = plan_price

        ind = _normalize_industry(item.industry)
        ind_exp = exposure_by_ind[ind]

        if (
            unbooked
            and item.side == "buy"
            and stop_price is not None
            and eff_price > stop_price
        ):
            risk_1r_cny = Decimal(eval_shares) * (eff_price - stop_price)
            ratio = risk_1r_cny / total_equity
            exceeds_1r = risk_1r_cny > risk_budget_cny
            excess_cny = risk_1r_cny - risk_budget_cny if exceeds_1r else _ZERO
            risk_checks.append(
                SinglePositionRiskCheck(
                    plan_id=item.plan_id,
                    instrument_id=item.instrument_id,
                    ticker=item.ticker,
                    side=item.side,
                    shares=eval_shares,
                    price=float(eff_price),
                    stop_price=float(stop_price),
                    risk_1r_cny=_q_money(risk_1r_cny),
                    risk_1r_rate=_q_ratio6(ratio),
                    risk_1r_budget_cny=_q_money(risk_budget_cny),
                    risk_1r_excess_cny=_q_money(excess_cny),
                    exceeds_1r_budget=exceeds_1r,
                    industry=ind,
                    industry_weight_after=ind_exp.post_batch_weight,
                    industry_limit_weight=ind_exp.limit_weight,
                    industry_excess_weight=ind_exp.excess_weight,
                    exceeds_industry_limit=ind_exp.exceeds_limit,
                )
            )
        else:
            risk_checks.append(
                SinglePositionRiskCheck(
                    plan_id=item.plan_id,
                    instrument_id=item.instrument_id,
                    ticker=item.ticker,
                    side=item.side,
                    shares=eval_shares,
                    price=float(eff_price),
                    stop_price=(float(stop_price) if stop_price is not None else None),
                    risk_1r_cny=None,
                    risk_1r_rate=None,
                    risk_1r_budget_cny=_q_money(risk_budget_cny),
                    risk_1r_excess_cny=0.0,
                    exceeds_1r_budget=False,
                    industry=ind,
                    industry_weight_after=ind_exp.post_batch_weight,
                    industry_limit_weight=ind_exp.limit_weight,
                    industry_excess_weight=ind_exp.excess_weight,
                    exceeds_industry_limit=ind_exp.exceeds_limit,
                )
            )
    return tuple(risk_checks)


def _build_same_origin_comparison(
    *,
    request: BatchSimulateInput,
    starting_cash: Decimal,
    total_equity: Decimal,
    pre_industry_values: dict[str, Decimal],
) -> SameOriginComparison | None:
    focus: BatchSignalItemInput | None = None
    if request.focus_plan_id is not None:
        focus = next(
            (i for i in request.items if i.plan_id == request.focus_plan_id),
            None,
        )
    elif request.focus_instrument_id is not None:
        focus = next(
            (
                i
                for i in request.items
                if i.instrument_id == request.focus_instrument_id
            ),
            None,
        )
    if focus is None:
        return None

    plan_price, confirmed_price, _ = _validate_item(focus)
    ind = _normalize_industry(focus.industry)
    base_ind_val = pre_industry_values.get(ind, _ZERO)

    # This leg: confirmed_pending if present, else draft_leg_shares, else remaining
    if focus.confirmed_pending_shares > 0:
        leg_shares = focus.confirmed_pending_shares
        leg_price = confirmed_price
    elif focus.draft_leg_shares is not None:
        leg_shares = focus.draft_leg_shares
        leg_price = (
            _d(focus.draft_leg_price, "draft_leg_price")
            if focus.draft_leg_price is not None
            else plan_price
        )
    else:
        leg_shares = focus.included_shares
        leg_price = plan_price
    leg_label = f"本笔 {leg_shares} 股"

    leg_cash_delta = _signed_cash(focus.side, leg_shares, leg_price)
    leg_ending_cash = starting_cash + leg_cash_delta
    leg_ind_after = max(
        _ZERO, base_ind_val + _signed_market_value(focus.side, leg_shares, leg_price)
    )

    # Whole unbooked plan (confirmed_pending + remaining; never double-counts booked)
    eff_remaining = focus.included_shares
    whole_shares = focus.confirmed_pending_shares + eff_remaining
    whole_cash_delta = _signed_cash(
        focus.side, focus.confirmed_pending_shares, confirmed_price
    ) + _signed_cash(focus.side, eff_remaining, plan_price)
    whole_ending_cash = starting_cash + whole_cash_delta
    whole_mv_delta = _signed_market_value(
        focus.side, focus.confirmed_pending_shares, confirmed_price
    ) + _signed_market_value(focus.side, eff_remaining, plan_price)
    whole_ind_after = max(_ZERO, base_ind_val + whole_mv_delta)
    whole_price = (
        abs(whole_cash_delta) / Decimal(whole_shares)
        if whole_shares > 0
        else plan_price
    )
    cash_basis = _resolve_cash_basis((focus,), request.starting_cash_includes_booked)
    whole_label = (
        f"整笔余量 {whole_shares} 股 (含本笔)"
        if focus.booked_shares > 0
        else f"整笔 {whole_shares} 股 (含本笔)"
    )
    return SameOriginComparison(
        plan_id=focus.plan_id,
        instrument_id=focus.instrument_id,
        starting_cash=_q_money(starting_cash),
        cash_basis=cash_basis,
        mutually_exclusive=True,
        this_leg_scenario=MutuallyExclusiveScenarioLeg(
            label=leg_label,
            shares=leg_shares,
            price=float(leg_price),
            cash_delta=_q_money(leg_cash_delta),
            ending_cash=_q_money(leg_ending_cash),
            industry_weight_after=_q_ratio6(leg_ind_after / total_equity),
        ),
        whole_plan_scenario=MutuallyExclusiveScenarioLeg(
            label=whole_label,
            shares=whole_shares,
            price=float(whole_price),
            cash_delta=_q_money(whole_cash_delta),
            ending_cash=_q_money(whole_ending_cash),
            industry_weight_after=_q_ratio6(whole_ind_after / total_equity),
        ),
    )


def _validate_batch_bounds(
    request: BatchSimulateInput,
) -> tuple[Decimal, Decimal, Decimal, Decimal]:
    starting_cash = _d(request.starting_cash, "starting_cash")
    total_equity = _d(request.total_equity, "total_equity")
    if total_equity <= _ZERO:
        raise ValueError("total_equity must be positive")
    risk_budget_pct = _d(request.single_risk_1r_budget_pct, "single_risk_1r_budget_pct")
    if risk_budget_pct <= _ZERO or risk_budget_pct > _ONE:
        raise ValueError("single_risk_1r_budget_pct must be in (0, 1]")
    max_industry_weight = _d(request.max_industry_weight, "max_industry_weight")
    if max_industry_weight <= _ZERO or max_industry_weight > _ONE:
        raise ValueError("max_industry_weight must be in (0, 1]")
    return starting_cash, total_equity, risk_budget_pct, max_industry_weight


def simulate_signal_batch(request: BatchSimulateInput) -> BatchSimulateResult:
    """
    Compute deterministic batch cash, leave-one-out, 4dp 1R, and SW L1 concentration.

    Always fixes ``confirmed_pending`` legs in the baseline, removes ONLY
    ``remaining_unconfirmed_shares`` in leave-one-out comparisons, never double-counts
    already-booked shares, and honestly marks VaR & stress as ``uncomputed``.
    """
    starting_cash, total_equity, risk_budget_pct, max_industry_weight = (
        _validate_batch_bounds(request)
    )
    item_prices = [_validate_item(item) for item in request.items]

    # The booked proceeds are in the ledger once. Pending sales belong only to
    # the scenario. Even a confirmed sale cannot fund the buys-first test.
    baseline_confirmed_cash = starting_cash
    full_batch_cash = starting_cash
    buys_first_cash = starting_cash
    for item, (price, confirmed_price, _) in zip(
        request.items, item_prices, strict=True
    ):
        fixed = _signed_cash(item.side, item.confirmed_pending_shares, confirmed_price)
        unconfirmed = _signed_cash(item.side, item.included_shares, price)
        baseline_confirmed_cash += fixed
        full_batch_cash += fixed + unconfirmed
        if item.side == "buy":
            buys_first_cash += fixed + unconfirmed
    full_shortfall = full_batch_cash < _ZERO

    leave_one_out = _compute_leave_one_out_options(
        items=request.items,
        item_prices=item_prices,
        full_batch_cash=full_batch_cash,
    )
    industry_exposures, exposure_by_ind = _compute_industry_exposures(
        holdings=request.holdings,
        items=request.items,
        item_prices=item_prices,
        total_equity=total_equity,
        max_industry_weight=max_industry_weight,
    )
    risk_checks = _compute_single_position_risks(
        items=request.items,
        item_prices=item_prices,
        exposure_by_ind=exposure_by_ind,
        total_equity=total_equity,
        risk_budget_cny=(total_equity * risk_budget_pct).quantize(
            _Q_MONEY, rounding=ROUND_HALF_UP
        ),
    )

    conflict_count = (
        (1 if full_shortfall else 0)
        + sum(1 for ind in industry_exposures if ind.exceeds_limit)
        + sum(1 for check in risk_checks if check.exceeds_1r_budget)
    )

    pre_ind_values: dict[str, Decimal] = {}
    for holding in request.holdings:
        ind = _normalize_industry(holding.industry)
        pre_ind_values[ind] = pre_ind_values.get(ind, _ZERO) + _d(
            holding.market_value, "holding.market_value"
        )

    same_origin = _build_same_origin_comparison(
        request=request,
        starting_cash=starting_cash,
        total_equity=total_equity,
        pre_industry_values=pre_ind_values,
    )

    return BatchSimulateResult(
        starting_cash=_q_money(starting_cash),
        cash_basis=_resolve_cash_basis(
            request.items, request.starting_cash_includes_booked
        ),
        baseline_confirmed_cash=_q_money(baseline_confirmed_cash),
        buys_first_cash=_q_money(buys_first_cash),
        full_batch_cash=_q_money(full_batch_cash),
        full_batch_is_shortfall=full_shortfall,
        full_batch_shortfall_amount=(
            _q_money(-full_batch_cash) if full_shortfall else 0.0
        ),
        leave_one_out_cash_options=leave_one_out,
        single_position_risks=risk_checks,
        industry_exposures=industry_exposures,
        conflict_count=conflict_count,
        same_origin_comparison=same_origin,
        var_status="uncomputed",
        stress_status="uncomputed",
        var_value=None,
        stress_value=None,
    )


def _matches_target(item: BatchSignalItemInput, target: BatchSignalItemInput) -> bool:
    if target.plan_id is not None and item.plan_id is not None:
        return item.plan_id == target.plan_id
    return item.instrument_id == target.instrument_id and item.side == target.side


def _industry_weight(result: BatchSimulateResult, industry: str) -> float:
    for row in result.industry_exposures:
        if row.industry == industry:
            return row.post_batch_weight
    return 0.0


def preview_signal_veto(request: VetoPreviewInput) -> VetoPreviewResult:
    """Preview veto cash, SW L1 industry, and conflict deltas across 3 modes."""
    if request.mode not in {"single_view", "in_batch", "not_in_batch"}:
        raise ValueError(f"invalid veto preview mode: {request.mode!r}")

    _validate_item(request.target)
    ind = _normalize_industry(request.target.industry)

    if request.target.confirmed_pending_shares > 0:
        can_veto = False
        block_reason: str | None = "confirmed_pending_present"
    elif request.target.booked_shares > 0:
        can_veto = False
        block_reason = "booked_legs_present"
    else:
        can_veto = True
        block_reason = None

    standalone_before = simulate_signal_batch(
        BatchSimulateInput(
            starting_cash=request.starting_cash,
            total_equity=request.total_equity,
            holdings=request.holdings,
            items=(request.target,),
            single_risk_1r_budget_pct=request.single_risk_1r_budget_pct,
            max_industry_weight=request.max_industry_weight,
        )
    )
    standalone_after = simulate_signal_batch(
        BatchSimulateInput(
            starting_cash=request.starting_cash,
            total_equity=request.total_equity,
            holdings=request.holdings,
            items=(),
            single_risk_1r_budget_pct=request.single_risk_1r_budget_pct,
            max_industry_weight=request.max_industry_weight,
        )
    )
    standalone_cash_delta = _q_money(
        _d(standalone_after.full_batch_cash, "standalone_after")
        - _d(standalone_before.full_batch_cash, "standalone_before")
    )
    standalone_ind_before = _industry_weight(standalone_before, ind)
    standalone_ind_after = _industry_weight(standalone_after, ind)
    standalone_ind_delta = _q_ratio6(
        _d(standalone_ind_after, "ind_after") - _d(standalone_ind_before, "ind_before")
    )

    if request.mode == "single_view":
        return VetoPreviewResult(
            mode="single_view",
            plan_id=request.target.plan_id,
            instrument_id=request.target.instrument_id,
            can_veto=can_veto,
            block_reason=block_reason,
            batch_cash_before=None,
            batch_cash_after=None,
            batch_cash_delta=0.0,
            standalone_cash_before=standalone_before.full_batch_cash,
            standalone_cash_after=standalone_after.full_batch_cash,
            standalone_cash_delta=standalone_cash_delta,
            industry=ind,
            industry_weight_before=standalone_ind_before,
            industry_weight_after=standalone_ind_after,
            industry_weight_delta=standalone_ind_delta,
            standalone_industry_weight_delta=standalone_ind_delta,
            conflict_count_before=standalone_before.conflict_count,
            conflict_count_after=standalone_after.conflict_count,
            conflict_count_delta=(
                standalone_after.conflict_count - standalone_before.conflict_count
            ),
            var_status="uncomputed",
            stress_status="uncomputed",
        )

    if request.mode == "in_batch":
        without_target = tuple(
            item
            for item in request.batch_items
            if not _matches_target(item, request.target)
        )
        with_target = (
            request.batch_items
            if len(without_target) < len(request.batch_items)
            else (*request.batch_items, request.target)
        )
        batch_before = simulate_signal_batch(
            BatchSimulateInput(
                starting_cash=request.starting_cash,
                total_equity=request.total_equity,
                holdings=request.holdings,
                items=with_target,
                single_risk_1r_budget_pct=request.single_risk_1r_budget_pct,
                max_industry_weight=request.max_industry_weight,
            )
        )
        batch_after = simulate_signal_batch(
            BatchSimulateInput(
                starting_cash=request.starting_cash,
                total_equity=request.total_equity,
                holdings=request.holdings,
                items=without_target,
                single_risk_1r_budget_pct=request.single_risk_1r_budget_pct,
                max_industry_weight=request.max_industry_weight,
            )
        )
        ind_before = _industry_weight(batch_before, ind)
        ind_after = _industry_weight(batch_after, ind)
        return VetoPreviewResult(
            mode="in_batch",
            plan_id=request.target.plan_id,
            instrument_id=request.target.instrument_id,
            can_veto=can_veto,
            block_reason=block_reason,
            batch_cash_before=batch_before.full_batch_cash,
            batch_cash_after=batch_after.full_batch_cash,
            batch_cash_delta=_q_money(
                _d(batch_after.full_batch_cash, "batch_after")
                - _d(batch_before.full_batch_cash, "batch_before")
            ),
            standalone_cash_before=standalone_before.full_batch_cash,
            standalone_cash_after=standalone_after.full_batch_cash,
            standalone_cash_delta=standalone_cash_delta,
            industry=ind,
            industry_weight_before=ind_before,
            industry_weight_after=ind_after,
            industry_weight_delta=_q_ratio6(
                _d(ind_after, "ind_after") - _d(ind_before, "ind_before")
            ),
            standalone_industry_weight_delta=standalone_ind_delta,
            conflict_count_before=batch_before.conflict_count,
            conflict_count_after=batch_after.conflict_count,
            conflict_count_delta=(
                batch_after.conflict_count - batch_before.conflict_count
            ),
            var_status="uncomputed",
            stress_status="uncomputed",
        )

    # mode == "not_in_batch": batch delta is 0.0; standalone delta returned separately.
    batch_only_items = tuple(
        item
        for item in request.batch_items
        if not _matches_target(item, request.target)
    )
    batch_sim = simulate_signal_batch(
        BatchSimulateInput(
            starting_cash=request.starting_cash,
            total_equity=request.total_equity,
            holdings=request.holdings,
            items=batch_only_items,
            single_risk_1r_budget_pct=request.single_risk_1r_budget_pct,
            max_industry_weight=request.max_industry_weight,
        )
    )
    batch_ind = _industry_weight(batch_sim, ind)
    return VetoPreviewResult(
        mode="not_in_batch",
        plan_id=request.target.plan_id,
        instrument_id=request.target.instrument_id,
        can_veto=can_veto,
        block_reason=block_reason,
        batch_cash_before=batch_sim.full_batch_cash,
        batch_cash_after=batch_sim.full_batch_cash,
        batch_cash_delta=0.0,
        standalone_cash_before=standalone_before.full_batch_cash,
        standalone_cash_after=standalone_after.full_batch_cash,
        standalone_cash_delta=standalone_cash_delta,
        industry=ind,
        industry_weight_before=batch_ind,
        industry_weight_after=batch_ind,
        industry_weight_delta=0.0,
        standalone_industry_weight_delta=standalone_ind_delta,
        conflict_count_before=batch_sim.conflict_count,
        conflict_count_after=batch_sim.conflict_count,
        conflict_count_delta=0,
        var_status="uncomputed",
        stress_status="uncomputed",
    )
