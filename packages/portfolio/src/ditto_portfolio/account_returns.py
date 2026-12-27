"""
Pure money-precise time-weighted return linking over valuations and flows.

This module owns the numeric contract only: it receives already-built daily
total-value observations and classified external flows, splits sub-periods at
declared flow boundaries, links growth factors within continuous runs, and
breaks segments at valuation gaps, zero assets, and re-deposits.  Loading
prices, replaying ledgers, or deciding PIT visibility belongs to callers.

V1 rules (spec #249, first precise mode):

* Positive amounts are external inflows, negative are outflows.  Trades,
  dividends, interest, and fees are account-internal and must never appear
  here.
* A ``start_of_day`` flow joins the denominator of its day's leg
  (:math:`V_{close}/(V_{prev}+C)-1`); an ``end_of_day`` flow is removed from
  the leg's end value (:math:`(V_{close}-C)/V_{prev}-1`).  An ``intraday``
  flow lacks boundary valuations and fails that leg closed.  Legacy flows
  without a declared position fail with ``timing_unknown`` instead of
  guessing close-of-day.
* A loss to zero records a final ``-100%`` leg; a full redemption closes the
  segment with its pre-flow leg and never ``-100%``; re-deposits start a new
  segment instead of chaining across zero assets.
* Valuation gaps break linking: the next observation opens a fresh segment.
  Flows dated between observations (strictly inside the window) are a caller
  bug and fail closed; flows outside the window are ignored.
* No Modified Dietz or other approximation is ever produced.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from enum import StrEnum
from math import isfinite
from typing import Literal

from ditto_kernel.identity import InstrumentId
from scipy.optimize import brentq

from ditto_portfolio.account_ledger import (
    AccountDefinition,
    AccountEvent,
    AccountEventType,
    FlowPosition,
)
from ditto_portfolio.account_projection import (
    AccountLedgerRebuilder,
    resolve_effective_events,
)
from ditto_portfolio.errors import PortfolioError

__all__ = [
    "RETURN_METHOD_VERSION",
    "CapitalChange",
    "ExternalFlow",
    "ExternalFlowKind",
    "ReturnPoint",
    "ReturnReason",
    "ReturnReasonCode",
    "ReturnSegment",
    "ReturnSeries",
    "SegmentClosedReason",
    "SevenTermEquityConservation",
    "ValuationObservation",
    "compute_return_series",
    "compute_seven_term_equity_conservation",
    "compute_xirr_rate",
    "ledger_capital_changes",
]

RETURN_METHOD_VERSION = "twr-linked-v1"

_ONE = Decimal("1")
_ZERO = Decimal("0")
_MONEY_QUANTUM = Decimal("0.01")
_RATE_QUANTUM = Decimal("0.000001")


class ExternalFlowKind(StrEnum):
    """Whether a flow moved cash or non-cash assets across the boundary."""

    CASH = "cash"
    SECURITY_TRANSFER = "security_transfer"


class ReturnReasonCode(StrEnum):
    """Why a return value or segment link is absent."""

    TIMING_UNKNOWN = "timing_unknown"
    CASH_FLOW_VALUATION_MISSING = "cash_flow_valuation_missing"
    SECURITY_TRANSFER_UNSUPPORTED = "security_transfer_unsupported"
    NEGATIVE_EQUITY_UNSUPPORTED = "negative_equity_unsupported"
    VALUATION_GAP = "valuation_gap"
    FULL_WITHDRAWAL_SEGMENT_END = "full_withdrawal_segment_end"
    LOSS_TO_ZERO_SEGMENT_END = "loss_to_zero_segment_end"
    SINGLE_POINT_SEGMENT = "single_point_segment"
    NON_POSITIVE_BASE = "non_positive_base"


type SegmentClosedReason = Literal[
    "range_end",
    "loss_to_zero",
    "full_withdrawal",
    "valuation_gap",
    "negative_equity",
]


@dataclass(frozen=True, kw_only=True)
class ExternalFlow:
    """
    One signed external flow on a business date.

    ``amount`` is positive for inflows and negative for outflows; security
    transfers carry ``0`` and only mark their leg unsupported.
    """

    on_date: str
    amount: Decimal
    position: FlowPosition | None
    kind: ExternalFlowKind = ExternalFlowKind.CASH


_CASH_CAPITAL = frozenset(
    {
        AccountEventType.DEPOSIT,
        AccountEventType.WITHDRAWAL,
        AccountEventType.OPENING_CASH,
    }
)
_TRANSFER_CAPITAL = frozenset(
    {
        AccountEventType.TRANSFER_IN,
        AccountEventType.TRANSFER_OUT,
        AccountEventType.OPENING_POSITION,
    }
)


@dataclass(frozen=True, kw_only=True)
class CapitalChange:
    """One change to contributed capital between consecutive ledger closes."""

    flow: ExternalFlow
    signed_value: Decimal
    opening: bool


def _capital_change(
    event: AccountEvent, day: str, *, removed: bool, cash_only: bool
) -> CapitalChange | None:
    kind = event.replacement_event_type or event.event_type
    if kind in _TRANSFER_CAPITAL:
        value = (
            -event.gross_amount
            if kind is AccountEventType.TRANSFER_OUT
            else event.gross_amount
        )
        return CapitalChange(
            flow=ExternalFlow(
                on_date=day,
                amount=_ZERO,
                position=None,
                kind=ExternalFlowKind.SECURITY_TRANSFER,
            ),
            signed_value=-value if removed else value,
            opening=False,
        )
    if kind not in _CASH_CAPITAL:
        return None
    amount = -event.net_cash if removed else event.net_cash
    opening = (
        kind is AccountEventType.OPENING_CASH
        and not removed
        and day == event.trade_date
    )
    position = FlowPosition.START_OF_DAY if opening else event.flow_position
    if removed or day != event.trade_date:
        # A reversal is a change in booked capital, not a new timed deposit.
        # With pure cash both timing conventions give zero P&L. Otherwise
        # the control supplies no flow time and we must break the return leg.
        position = FlowPosition.END_OF_DAY if cash_only else None
    return CapitalChange(
        flow=ExternalFlow(on_date=day, amount=amount, position=position),
        signed_value=amount,
        opening=opening,
    )


def _account_streams(
    events: Iterable[AccountEvent], end: str
) -> dict[str, list[AccountEvent]]:
    accounts: dict[str, list[AccountEvent]] = {}
    for event in events:
        if event.trade_date <= end:
            accounts.setdefault(event.account_id, []).append(event)
    return accounts


def ledger_capital_changes(
    events: Iterable[AccountEvent], *, start: str, end: str
) -> tuple[CapitalChange, ...]:
    """
    Match daily funding to the same visible stream as each closing valuation.

    Non-control days need only their new entries. On control dates compare
    effective events before and after that date, preserving journal order
    and resolving IDs separately per account, including reversals of reversals.
    """
    accounts = _account_streams(events, end)
    # A later trade or fee must not change an earlier leg's timing status.
    first_non_cash = min(
        (
            event.trade_date
            for stream in accounts.values()
            for event in stream
            if (event.replacement_event_type or event.event_type) not in _CASH_CAPITAL
            and event.event_type is not AccountEventType.REVERSAL
        ),
        default=None,
    )
    changes: list[CapitalChange] = []
    for stream in accounts.values():
        control_days = {
            event.trade_date
            for event in stream
            if event.trade_date >= start
            and event.event_type
            in (AccountEventType.REVERSAL, AccountEventType.CORRECTION)
        }
        for event in stream:
            if event.trade_date < start or event.trade_date in control_days:
                continue
            if change := _capital_change(
                event,
                event.trade_date,
                removed=False,
                cash_only=first_non_cash is None or event.trade_date < first_non_cash,
            ):
                changes.append(change)
        for day in sorted(control_days):
            cash_only = first_non_cash is None or day < first_non_cash
            before = {
                e.event_id: e
                for e in resolve_effective_events(
                    e for e in stream if e.trade_date < day
                )
            }
            after = {
                e.event_id: e
                for e in resolve_effective_events(
                    e for e in stream if e.trade_date <= day
                )
            }
            for source, other, removed in (
                (before, after, True),
                (after, before, False),
            ):
                for key, event in source.items():
                    if key not in other and (
                        change := _capital_change(
                            event, day, removed=removed, cash_only=cash_only
                        )
                    ):
                        changes.append(change)
    return tuple(sorted(changes, key=lambda change: change.flow.on_date))


@dataclass(frozen=True, kw_only=True)
class ValuationObservation:
    """One dated total-value point (assets plus cash, raw prices)."""

    on_date: str
    total_value: Decimal
    gap_before: bool = False


@dataclass(frozen=True, kw_only=True)
class ReturnReason:
    """One machine-readable absence cause."""

    code: ReturnReasonCode
    detail: str = ""


@dataclass(frozen=True, kw_only=True)
class ReturnPoint:
    """Per-observation value, flows, and nullable returns."""

    on_date: str
    total_value: Decimal
    external_flow: Decimal
    period_return: Decimal | None
    cumulative_return: Decimal | None
    segment_id: int | None
    reasons: tuple[ReturnReason, ...] = ()


@dataclass(frozen=True, kw_only=True)
class ReturnSegment:
    """One continuous positive-capital run with its own linked TWR."""

    segment_id: int
    start_date: str
    end_date: str
    start_value: Decimal
    end_value: Decimal
    linked_return: Decimal | None
    closed_reason: SegmentClosedReason
    reasons: tuple[ReturnReason, ...] = ()


@dataclass(frozen=True, kw_only=True)
class ReturnSeries:
    """Complete linked-result view for one account and range."""

    method: str
    points: tuple[ReturnPoint, ...]
    segments: tuple[ReturnSegment, ...]


@dataclass
class _SegmentState:
    segment_id: int
    start_date: str
    start_value: Decimal
    end_date: str
    end_value: Decimal
    factor: Decimal = _ONE
    known: bool = True
    point_count: int = 0
    closed_reason: SegmentClosedReason = "range_end"
    reasons: list[ReturnReason] = field(default_factory=list)

    def close(self, closed_reason: SegmentClosedReason) -> None:
        self.closed_reason = closed_reason

    def to_segment(self) -> ReturnSegment:
        return ReturnSegment(
            segment_id=self.segment_id,
            start_date=self.start_date,
            end_date=self.end_date,
            start_value=self.start_value,
            end_value=self.end_value,
            linked_return=self.factor - _ONE if self.known else None,
            closed_reason=self.closed_reason,
            reasons=tuple(self.reasons),
        )


def _net_cash_flow(flows: Sequence[ExternalFlow]) -> Decimal:
    return sum(
        (flow.amount for flow in flows if flow.kind is ExternalFlowKind.CASH),
        _ZERO,
    )


def _position_net(
    flows: Sequence[ExternalFlow],
    position: FlowPosition,
) -> Decimal:
    return sum(
        (
            flow.amount
            for flow in flows
            if flow.kind is ExternalFlowKind.CASH and flow.position is position
        ),
        _ZERO,
    )


def _leg_reasons(flows: Sequence[ExternalFlow]) -> list[ReturnReason]:
    reasons: list[ReturnReason] = []
    for flow in flows:
        if flow.kind is ExternalFlowKind.SECURITY_TRANSFER:
            reasons.append(
                ReturnReason(
                    code=ReturnReasonCode.SECURITY_TRANSFER_UNSUPPORTED,
                    detail=flow.on_date,
                )
            )
        elif flow.position is None:
            reasons.append(
                ReturnReason(code=ReturnReasonCode.TIMING_UNKNOWN, detail="")
            )
        elif flow.position is FlowPosition.INTRADAY:
            reasons.append(
                ReturnReason(
                    code=ReturnReasonCode.CASH_FLOW_VALUATION_MISSING,
                    detail="",
                )
            )
    return reasons


def _flows_by_date(
    flows: Iterable[ExternalFlow],
) -> dict[str, tuple[ExternalFlow, ...]]:
    grouped: dict[str, list[ExternalFlow]] = {}
    for flow in flows:
        grouped.setdefault(flow.on_date, []).append(flow)
    return {key: tuple(value) for key, value in grouped.items()}


def _validate_inputs(
    observations: tuple[ValuationObservation, ...],
    grouped_flows: dict[str, tuple[ExternalFlow, ...]],
) -> None:
    previous: str | None = None
    for observation in observations:
        if previous is not None and observation.on_date <= previous:
            raise PortfolioError(
                "return observations must be strictly increasing by date"
            )
        previous = observation.on_date
    if not observations or not grouped_flows:
        return
    dates = {observation.on_date for observation in observations}
    for on_date in grouped_flows:
        if on_date in dates or on_date < min(dates) or on_date > max(dates):
            continue
        raise PortfolioError(
            f"external flow date is not a valuation observation: {on_date}"
        )


def _try_open_segment(
    observation: ValuationObservation,
    today: Sequence[ExternalFlow],
    segment_id: int,
) -> _SegmentState | None:
    if observation.total_value <= _ZERO:
        return None
    base = observation.total_value - _position_net(today, FlowPosition.END_OF_DAY)
    if base <= _ZERO:
        return None
    return _SegmentState(
        segment_id=segment_id,
        start_date=observation.on_date,
        start_value=base,
        end_date=observation.on_date,
        end_value=observation.total_value,
    )


class _SeriesRunner:
    """Single-pass linking state machine over sorted observations."""

    def __init__(self) -> None:
        self.states: list[_SegmentState] = []
        self.points: list[ReturnPoint] = []
        self.open_segment: _SegmentState | None = None
        self.previous: ValuationObservation | None = None

    def step(
        self,
        observation: ValuationObservation,
        today: Sequence[ExternalFlow],
    ) -> None:
        """Process one observation as either a fresh run base or a linked leg."""
        starts_new_run = (
            self.previous is None
            or self.previous.total_value <= _ZERO
            or observation.gap_before
            or self.open_segment is None
        )
        if starts_new_run:
            self._start_run(observation, today)
        else:
            self._link_leg(observation, today)

    def finish(self) -> None:
        """Close any segment that survives to the range end."""
        if self.open_segment is not None:
            self.open_segment.close("range_end")

    def _start_run(
        self,
        observation: ValuationObservation,
        today: Sequence[ExternalFlow],
    ) -> None:
        if self.open_segment is not None:
            gap_reason = ReturnReason(
                code=ReturnReasonCode.VALUATION_GAP,
                detail=observation.on_date,
            )
            self.open_segment.close("valuation_gap")
            self.open_segment.reasons.append(gap_reason)
            self.open_segment = None
        segment = _try_open_segment(observation, today, len(self.states))
        if segment is None:
            self.points.append(_unbased_point(observation, today))
        else:
            self.states.append(segment)
            self.open_segment = segment
            segment.point_count += 1
            self.points.append(
                ReturnPoint(
                    on_date=observation.on_date,
                    total_value=observation.total_value,
                    external_flow=_net_cash_flow(today),
                    period_return=None,
                    cumulative_return=_ZERO,
                    segment_id=segment.segment_id,
                    reasons=(),
                )
            )
        self.previous = observation

    def _link_leg(
        self,
        observation: ValuationObservation,
        today: Sequence[ExternalFlow],
    ) -> None:
        segment = self.open_segment
        previous = self.previous
        if segment is None or previous is None:
            raise PortfolioError(
                "return linking requires an open segment and a prior observation"
            )
        segment.point_count += 1
        leg_reasons = _leg_reasons(today)
        base = previous.total_value + _position_net(today, FlowPosition.START_OF_DAY)
        end = observation.total_value - _position_net(today, FlowPosition.END_OF_DAY)
        period_return = self._apply_leg(segment, base, end, leg_reasons, observation)
        self._close_on_zero(segment, observation, end, base, leg_reasons)
        self.points.append(
            ReturnPoint(
                on_date=observation.on_date,
                total_value=observation.total_value,
                external_flow=_net_cash_flow(today),
                period_return=period_return,
                cumulative_return=segment.factor - _ONE if segment.known else None,
                segment_id=segment.segment_id,
                reasons=tuple(leg_reasons),
            )
        )
        if segment.closed_reason != "range_end":
            self.open_segment = None
        self.previous = observation

    def _apply_leg(
        self,
        segment: _SegmentState,
        base: Decimal,
        end: Decimal,
        leg_reasons: list[ReturnReason],
        observation: ValuationObservation,
    ) -> Decimal | None:
        if base == _ZERO:
            withdrawal_reason = ReturnReason(
                code=ReturnReasonCode.FULL_WITHDRAWAL_SEGMENT_END,
                detail=observation.on_date,
            )
            segment.known = False
            segment.reasons.append(withdrawal_reason)
            leg_reasons.append(withdrawal_reason)
            segment.close("full_withdrawal")
            return None
        if base < _ZERO or end < _ZERO:
            negative_reason = ReturnReason(
                code=ReturnReasonCode.NEGATIVE_EQUITY_UNSUPPORTED,
                detail=observation.on_date,
            )
            segment.known = False
            segment.reasons.append(negative_reason)
            leg_reasons.append(negative_reason)
            segment.close("negative_equity")
            return None
        if leg_reasons:
            segment.known = False
            return None
        period_return = end / base - _ONE
        segment.factor = segment.factor * (_ONE + period_return)
        return period_return

    def _close_on_zero(
        self,
        segment: _SegmentState,
        observation: ValuationObservation,
        end: Decimal,
        base: Decimal,
        leg_reasons: list[ReturnReason],
    ) -> None:
        segment.end_date = observation.on_date
        segment.end_value = observation.total_value
        if observation.total_value > _ZERO or segment.closed_reason != "range_end":
            return
        if end == _ZERO:
            closure_reason = ReturnReason(
                code=ReturnReasonCode.LOSS_TO_ZERO_SEGMENT_END,
                detail=observation.on_date,
            )
            segment.close("loss_to_zero")
        else:
            closure_reason = ReturnReason(
                code=ReturnReasonCode.FULL_WITHDRAWAL_SEGMENT_END,
                detail=observation.on_date,
            )
            segment.close("full_withdrawal")
        segment.reasons.append(closure_reason)
        leg_reasons.append(closure_reason)


def _unbased_point(
    observation: ValuationObservation,
    today: Sequence[ExternalFlow],
) -> ReturnPoint:
    if observation.total_value <= _ZERO:
        code = (
            ReturnReasonCode.NON_POSITIVE_BASE
            if observation.total_value < _ZERO
            else ReturnReasonCode.FULL_WITHDRAWAL_SEGMENT_END
        )
    else:
        code = ReturnReasonCode.FULL_WITHDRAWAL_SEGMENT_END
    return ReturnPoint(
        on_date=observation.on_date,
        total_value=observation.total_value,
        external_flow=_net_cash_flow(today),
        period_return=None,
        cumulative_return=None,
        segment_id=None,
        reasons=(ReturnReason(code=code, detail=observation.on_date),),
    )


def _freeze_segments(states: list[_SegmentState]) -> tuple[ReturnSegment, ...]:
    frozen: list[ReturnSegment] = []
    for state in states:
        if state.point_count == 1:
            state.reasons.append(
                ReturnReason(code=ReturnReasonCode.SINGLE_POINT_SEGMENT, detail="")
            )
            state.known = False
        frozen.append(state.to_segment())
    return tuple(frozen)


def compute_return_series(
    *,
    observations: tuple[ValuationObservation, ...],
    flows: tuple[ExternalFlow, ...],
) -> ReturnSeries:
    """Link sub-period growth factors into per-day and per-segment TWR."""
    grouped_flows = _flows_by_date(flows)
    _validate_inputs(observations, grouped_flows)
    runner = _SeriesRunner()
    for observation in observations:
        runner.step(observation, grouped_flows.get(observation.on_date, ()))
    runner.finish()
    return ReturnSeries(
        method=RETURN_METHOD_VERSION,
        points=tuple(runner.points),
        segments=_freeze_segments(runner.states),
    )


def _money(value: Decimal) -> Decimal:
    return value.quantize(_MONEY_QUANTUM, rounding=ROUND_HALF_UP)


_XIRR_SCAN_GRID: tuple[float, ...] = (
    -0.9999,
    -0.99,
    -0.95,
    -0.9,
    -0.8,
    -0.6,
    -0.4,
    -0.2,
    -0.1,
    -0.05,
    0.0,
    0.05,
    0.1,
    0.2,
    0.5,
    1.0,
    2.0,
    5.0,
    10.0,
    50.0,
    200.0,
    1000.0,
)


_MIN_XIRR_FLOWS = 2
_XIRR_ZERO_TOL = 1e-12


def _eval_xirr_npv(
    dated_terms: Sequence[tuple[float, float]],
    rate: float,
) -> float:
    base = 1.0 + rate
    if base <= 0.0:
        return float("nan")
    total = 0.0
    for years, amt in dated_terms:
        try:
            total += amt / (base**years)
        except OverflowError:
            return float("inf") if amt > 0.0 else float("-inf")
    return total


def _scan_xirr_brackets(
    dated_terms: Sequence[tuple[float, float]],
) -> tuple[Decimal | None, list[tuple[float, float]]]:
    brackets: list[tuple[float, float]] = []
    prev_r: float | None = None
    prev_v: float | None = None
    for r in _XIRR_SCAN_GRID:
        v = _eval_xirr_npv(dated_terms, r)
        if not isfinite(v):
            prev_r, prev_v = None, None
            continue
        if abs(v) <= _XIRR_ZERO_TOL:
            exact = Decimal(str(round(r, 6))).quantize(
                _RATE_QUANTUM, rounding=ROUND_HALF_UP
            )
            return exact, brackets
        if prev_r is not None and prev_v is not None and (prev_v * v < 0.0):
            brackets.append((prev_r, r))
        prev_r, prev_v = r, v
    return None, brackets


def compute_xirr_rate(
    cash_flows: Sequence[tuple[date, Decimal]],
) -> Decimal | None:
    """
    Compute annualized money-weighted return (XIRR) as an AIP-140 ``0..1`` decimal.

    Sign convention (standard investor perspective):
    - Negative amount: cash moving INTO the portfolio (opening equity, deposits).
    - Positive amount: cash moving OUT OF the portfolio (withdrawals, ending equity).

    Uses ``scipy.optimize.brentq`` over a dense sign-change scan grid so large
    deposits/withdrawals and deep negative returns never diverge. Returns ``None``
    when flows are single-sided, span zero days, or admit no finite root.
    """
    non_zero = [(d, float(amt)) for d, amt in cash_flows if amt != _ZERO]
    has_both_signs = any(amt > 0.0 for _, amt in non_zero) and any(
        amt < 0.0 for _, amt in non_zero
    )
    if len(non_zero) < _MIN_XIRR_FLOWS or not has_both_signs:
        return None
    d0 = min(d for d, _ in non_zero)
    if (max(d for d, _ in non_zero) - d0).days <= 0:
        return None

    dated_terms = [((d - d0).days / 365.0, amt) for d, amt in non_zero]
    exact, brackets = _scan_xirr_brackets(dated_terms)
    if exact is not None:
        return exact
    brackets.sort(key=lambda pair: abs(0.5 * (pair[0] + pair[1])))
    for lo, hi in brackets:
        try:
            root = float(
                brentq(
                    lambda r: _eval_xirr_npv(dated_terms, r),
                    lo,
                    hi,
                    xtol=1e-10,
                    rtol=1e-10,
                    maxiter=200,
                )
            )
        except ValueError:
            continue
        if isfinite(root):
            return Decimal(f"{root:.6f}").quantize(
                _RATE_QUANTUM, rounding=ROUND_HALF_UP
            )
    return None


@dataclass(frozen=True, kw_only=True)
class SevenTermEquityConservation:
    """
    Exact 7-term ``Decimal`` equity conservation identity over a date interval.

    Invariant:
        ``ending_equity == opening_equity + net_external_inflow + realized_price_pnl
        + unrealized_pnl_delta + pretax_cash_dividends
        - dividend_and_withholding_taxes - trading_fees_and_charges``
        with ``residual == Decimal("0.00")``.
    """

    opening_as_of: str
    ending_as_of: str
    opening_equity: Decimal
    net_external_inflow: Decimal
    realized_price_pnl: Decimal
    unrealized_pnl_delta: Decimal
    pretax_cash_dividends: Decimal
    dividend_and_withholding_taxes: Decimal
    trading_fees_and_charges: Decimal
    ending_equity: Decimal
    expected_ending_equity: Decimal
    residual: Decimal
    is_reconciled: bool
    discrepancy_sources: tuple[str, ...] = ()


class _CumulativeConservationState:
    """Cumulative ex-fee cost pools and 7-term buckets for one as-of replay."""

    def __init__(self) -> None:
        self.qty_by_key: dict[tuple[str, InstrumentId], Decimal] = {}
        self.pure_cost_by_key: dict[tuple[str, InstrumentId], Decimal] = {}
        self.net_external_inflow = _ZERO
        self.realized_price_pnl = _ZERO
        self.pretax_cash_dividends = _ZERO
        self.dividend_and_withholding_taxes = _ZERO
        self.trading_fees_and_charges = _ZERO

    @property
    def total_pure_cost(self) -> Decimal:
        return _money(sum(self.pure_cost_by_key.values(), _ZERO))

    def _consume_pure_cost(
        self,
        key: tuple[str, InstrumentId],
        quantity: Decimal,
    ) -> Decimal:
        cur_qty = self.qty_by_key.get(key, _ZERO)
        cur_cost = self.pure_cost_by_key.get(key, _ZERO)
        if cur_qty <= _ZERO:
            return _ZERO
        if quantity >= cur_qty:
            self.qty_by_key.pop(key, None)
            self.pure_cost_by_key.pop(key, None)
            return cur_cost
        consumed = _money((cur_cost * quantity) / cur_qty)
        self.qty_by_key[key] = cur_qty - quantity
        self.pure_cost_by_key[key] = _money(cur_cost - consumed)
        return consumed

    def _add_position_cost(
        self,
        key: tuple[str, InstrumentId],
        quantity: Decimal,
        gross_amount: Decimal,
    ) -> None:
        self.qty_by_key[key] = self.qty_by_key.get(key, _ZERO) + quantity
        self.pure_cost_by_key[key] = _money(
            self.pure_cost_by_key.get(key, _ZERO) + gross_amount
        )

    def _apply_trade(
        self,
        ev: AccountEvent,
        *,
        eff_type: AccountEventType,
        key: tuple[str, InstrumentId],
    ) -> None:
        if eff_type is AccountEventType.BUY:
            self._add_position_cost(key, ev.quantity, ev.gross_amount)
            self.trading_fees_and_charges += (-ev.net_cash) - ev.gross_amount
            return
        sold_cost = self._consume_pure_cost(key, ev.quantity)
        self.realized_price_pnl += ev.gross_amount - sold_cost
        self.trading_fees_and_charges += ev.gross_amount - ev.net_cash

    def _apply_position(
        self,
        ev: AccountEvent,
        *,
        eff_type: AccountEventType,
    ) -> None:
        if ev.instrument_id is None:
            return
        key = (ev.account_id, ev.instrument_id)
        if eff_type in {AccountEventType.BUY, AccountEventType.SELL}:
            self._apply_trade(ev, eff_type=eff_type, key=key)
        elif eff_type in {
            AccountEventType.OPENING_POSITION,
            AccountEventType.TRANSFER_IN,
        }:
            self._add_position_cost(key, ev.quantity, ev.gross_amount)
            self.net_external_inflow += ev.gross_amount
        elif eff_type is AccountEventType.TRANSFER_OUT:
            self.net_external_inflow -= self._consume_pure_cost(key, ev.quantity)
        elif eff_type in {AccountEventType.SPLIT, AccountEventType.MERGE}:
            direction = Decimal("-1") if eff_type is AccountEventType.MERGE else _ONE
            self.qty_by_key[key] = (
                self.qty_by_key.get(key, _ZERO) + direction * ev.quantity
            )

    def apply(self, ev: AccountEvent) -> None:
        eff_type = ev.replacement_event_type or ev.event_type
        if eff_type in {
            AccountEventType.OPENING_CASH,
            AccountEventType.DEPOSIT,
            AccountEventType.WITHDRAWAL,
        }:
            self.net_external_inflow += ev.net_cash
        elif eff_type in {AccountEventType.DIVIDEND, AccountEventType.INTEREST}:
            self.pretax_cash_dividends += ev.net_cash
        elif eff_type is AccountEventType.TAX:
            self.dividend_and_withholding_taxes += -ev.net_cash
        elif eff_type is AccountEventType.FEE:
            self.trading_fees_and_charges += -ev.net_cash
        else:
            self._apply_position(ev, eff_type=eff_type)


def _replay_cumulative_conservation(
    events: Sequence[AccountEvent],
    *,
    as_of: str,
) -> _CumulativeConservationState:
    state = _CumulativeConservationState()
    for stream in _account_streams(events, as_of).values():
        for ev in resolve_effective_events(stream):
            state.apply(ev)
    return state


def compute_seven_term_equity_conservation(
    *,
    account: AccountDefinition,
    events: Sequence[AccountEvent],
    opening_as_of: str,
    ending_as_of: str,
    opening_prices: Mapping[InstrumentId, Decimal] | None = None,
    ending_prices: Mapping[InstrumentId, Decimal] | None = None,
    rebuilder: AccountLedgerRebuilder | None = None,
) -> SevenTermEquityConservation:
    """
    Compute the exact 7-term ``Decimal`` equity conservation identity.

    Differencing independent cumulative replays at ``opening_as_of`` and
    ``ending_as_of`` guarantees ``residual == Decimal("0.00")`` even across
    post-opening reversals/corrections of pre-opening events, out-of-order
    backdated appends, splits/merges, and multi-account consolidated ledgers.
    """
    if ending_as_of < opening_as_of:
        raise PortfolioError(
            f"ending_as_of ({ending_as_of}) must be >= opening_as_of ({opening_as_of})"
        )
    engine = rebuilder or AccountLedgerRebuilder()
    open_snap = engine.rebuild(
        account=account,
        events=events,
        as_of=opening_as_of,
        valuation_prices=opening_prices,
    )
    end_snap = engine.rebuild(
        account=account,
        events=events,
        as_of=ending_as_of,
        valuation_prices=ending_prices,
    )

    open_state = _replay_cumulative_conservation(events, as_of=opening_as_of)
    end_state = _replay_cumulative_conservation(events, as_of=ending_as_of)

    opening_mv = _money(sum((p.market_value for p in open_snap.positions), _ZERO))
    ending_mv = _money(sum((p.market_value for p in end_snap.positions), _ZERO))
    unrealized_pnl_delta = _money(
        (ending_mv - end_state.total_pure_cost)
        - (opening_mv - open_state.total_pure_cost)
    )

    opening_equity = _money(open_snap.total_value)
    ending_equity = _money(end_snap.total_value)
    net_external_inflow = _money(
        end_state.net_external_inflow - open_state.net_external_inflow
    )
    realized_price_pnl = _money(
        end_state.realized_price_pnl - open_state.realized_price_pnl
    )
    pretax_cash_dividends = _money(
        end_state.pretax_cash_dividends - open_state.pretax_cash_dividends
    )
    dividend_and_withholding_taxes = _money(
        end_state.dividend_and_withholding_taxes
        - open_state.dividend_and_withholding_taxes
    )
    trading_fees_and_charges = _money(
        end_state.trading_fees_and_charges - open_state.trading_fees_and_charges
    )

    expected_ending = _money(
        opening_equity
        + net_external_inflow
        + realized_price_pnl
        + unrealized_pnl_delta
        + pretax_cash_dividends
        - dividend_and_withholding_taxes
        - trading_fees_and_charges
    )
    residual = _money(ending_equity - expected_ending)
    discrepancy_sources: list[str] = []
    if residual != Decimal("0.00"):
        direction = "实际期末偏高" if residual > Decimal("0.00") else "实际期末偏低"
        discrepancy_sources.append(
            f"七项守恒残差 {residual:+.2f} CNY ({direction}, 零容差严禁抹平)"
        )
        if not open_snap.valuation_complete or not end_snap.valuation_complete:
            discrepancy_sources.append("存在缺失行情估值快照, 可能影响期初或期末权益")
        else:
            discrepancy_sources.append(
                "请核查未登记的交易手续费、红利税扣减、公司行为或期初现金差额"
            )

    return SevenTermEquityConservation(
        opening_as_of=opening_as_of,
        ending_as_of=ending_as_of,
        opening_equity=opening_equity,
        net_external_inflow=net_external_inflow,
        realized_price_pnl=realized_price_pnl,
        unrealized_pnl_delta=unrealized_pnl_delta,
        pretax_cash_dividends=pretax_cash_dividends,
        dividend_and_withholding_taxes=dividend_and_withholding_taxes,
        trading_fees_and_charges=trading_fees_and_charges,
        ending_equity=ending_equity,
        expected_ending_equity=expected_ending,
        residual=residual,
        is_reconciled=(residual == Decimal("0.00")),
        discrepancy_sources=tuple(discrepancy_sources),
    )
