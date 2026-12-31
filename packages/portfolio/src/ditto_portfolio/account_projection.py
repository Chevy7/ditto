"""Deterministic full-replay projections for PAPER and MANUAL account events."""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal
from hashlib import sha256
from typing import Final

from ditto_kernel.identity import InstrumentId

from ditto_portfolio.account_ledger import (
    LEDGER_BUSINESS_TYPES as _BUSINESS_TYPES,
)
from ditto_portfolio.account_ledger import (
    LEDGER_CASH_IN_TYPES as _CASH_IN_TYPES,
)
from ditto_portfolio.account_ledger import (
    LEDGER_CASH_OUT_TYPES as _CASH_OUT_TYPES,
)
from ditto_portfolio.account_ledger import (
    LEDGER_CORPORATE_ACTION_TYPES as _CORPORATE_ACTION_TYPES,
)
from ditto_portfolio.account_ledger import (
    LEDGER_POSITION_IN_TYPES as _POSITION_IN_TYPES,
)
from ditto_portfolio.account_ledger import (
    LEDGER_POSITION_OUT_TYPES as _POSITION_OUT_TYPES,
)
from ditto_portfolio.account_ledger import (
    LEDGER_TRADE_TYPES as _TRADE_TYPES,
)
from ditto_portfolio.account_ledger import (
    LEDGER_ZERO as _ZERO,
)
from ditto_portfolio.account_ledger import (
    AccountDefinition,
    AccountEvent,
    AccountEventType,
    AccountKind,
    AccountLedgerError,
    verify_account_event_hash,
)
from ditto_portfolio.account_ledger import (
    ledger_hash as _ledger_hash,
)
from ditto_portfolio.account_ledger import (
    ledger_money as _money,
)
from ditto_portfolio.account_ledger import (
    ledger_parse_date as _parse_date,
)
from ditto_portfolio.account_ledger import (
    ledger_price as _price,
)
from ditto_portfolio.account_ledger import (
    ledger_quantity as _quantity,
)

__all__ = [
    "CONSOLIDATED_MANUAL_ACCOUNT_ID",
    "CONSOLIDATED_MANUAL_ACCOUNT_NAME",
    "AccountLedgerRebuilder",
    "CashFlowDecomposition",
    "CashSnapshot",
    "PortfolioPositionSnapshot",
    "PortfolioSnapshot",
    "account_streams_through",
    "consolidate_cash_flow_decompositions",
    "consolidate_ledger_hash",
    "consolidate_portfolio_snapshots",
    "dated_business_events",
    "decompose_cash_flow",
    "is_consolidated_manual_account_id",
    "resolve_control_state",
    "resolve_effective_events",
]

CONSOLIDATED_MANUAL_ACCOUNT_ID: Final[str] = "ALL_MANUAL"
CONSOLIDATED_MANUAL_ACCOUNT_NAME: Final[str] = "全部实盘合并 (只读)"


def is_consolidated_manual_account_id(account_id: str | None) -> bool:
    """Return True when ``account_id`` targets the virtual ALL_MANUAL view."""
    if account_id is None:
        return False
    return account_id.strip().upper() == CONSOLIDATED_MANUAL_ACCOUNT_ID


def consolidate_ledger_hash(account_hashes: Sequence[tuple[str, str]]) -> str:
    """Build deterministic composite ledger revision hash over ordered accounts."""
    ordered = sorted(account_hashes, key=lambda item: item[0])
    payload = "\n".join(f"{acct_id}:{lhash}" for acct_id, lhash in ordered).encode(
        "utf-8"
    )
    return f"account-ledger:sha256:{sha256(payload).hexdigest()}"


@dataclass(frozen=True, kw_only=True)
class CashSnapshot:
    """Money-precise cash projection."""

    available: Decimal
    settled: Decimal
    frozen: Decimal = _ZERO

    @property
    def total(self) -> Decimal:
        """Return available plus frozen cash."""
        return _money(self.available + self.frozen)


@dataclass(frozen=True, kw_only=True)
class PortfolioPositionSnapshot:
    """Money- and quantity-precise projected holding."""

    instrument_id: InstrumentId
    quantity: Decimal
    available_quantity: Decimal
    average_cost: Decimal
    last_price: Decimal
    market_value: Decimal
    realized_pnl: Decimal
    unrealized_pnl: Decimal
    total_fees: Decimal
    quote_date: str | None = None
    valuation_status: str | None = None
    reference_price: Decimal | None = None
    reference_quote_date: str | None = None


@dataclass(frozen=True, kw_only=True)
class PortfolioSnapshot:
    """One account projection reconstructed from its complete event stream."""

    account_id: str
    account_kind: AccountKind
    as_of: str
    currency: str
    cash: CashSnapshot
    positions: tuple[PortfolioPositionSnapshot, ...]
    total_value: Decimal
    realized_pnl: Decimal
    unrealized_pnl: Decimal
    total_fees: Decimal
    event_count: int
    ledger_hash: str
    valuation_complete: bool
    valuation_date: str | None = None
    missing_price_instruments: tuple[InstrumentId, ...] = ()

    def position(self, instrument_id: InstrumentId) -> PortfolioPositionSnapshot:
        """Return one projected holding or fail closed."""
        for position in self.positions:
            if position.instrument_id == instrument_id:
                return position
        raise AccountLedgerError(f"position not found: {instrument_id}")


@dataclass(frozen=True, kw_only=True)
class CashFlowDecomposition:
    """
    Cash-source decomposition of one ledger replay, tied to its snapshot.

    External funding (deposits/withdrawals), standalone fee/tax events,
    interest/dividend income, and trade net cash are summed per bucket so a
    surface can explain where the ending cash came from.  Security transfers
    and corporate actions move no cash and book no trading P&L, so they
    surface as counts only.  Investment P&L is deliberately NOT part of this
    decomposition: it stays on the snapshot (票 771 — deposits and dividends
    must never be double-counted as investment returns).
    """

    opening_cash: Decimal
    external_inflows: Decimal
    external_outflows: Decimal
    fees: Decimal
    taxes: Decimal
    interest: Decimal
    dividends: Decimal
    trade_net_cash: Decimal
    security_transfer_count: int
    corporate_action_count: int
    derived_cash_total: Decimal
    snapshot_cash_total: Decimal
    reconciles: bool


@dataclass
class _PositionState:
    quantity: Decimal = _ZERO
    available_quantity: Decimal = _ZERO
    average_cost: Decimal = _ZERO
    realized_pnl: Decimal = _ZERO
    total_fees: Decimal = _ZERO


@dataclass
class _ProjectionState:
    available_cash: Decimal
    settled_cash: Decimal
    positions: dict[InstrumentId, _PositionState]
    realized_pnl: Decimal = _ZERO
    total_fees: Decimal = _ZERO


class AccountLedgerRebuilder:
    """Pure, deterministic full replay for PAPER or MANUAL account events."""

    def rebuild(
        self,
        *,
        account: AccountDefinition,
        events: Iterable[AccountEvent],
        as_of: str,
        valuation_prices: Mapping[InstrumentId, Decimal] | None = None,
    ) -> PortfolioSnapshot:
        """Replay all visible events into one immutable snapshot."""
        _parse_date(as_of, "as_of")
        retained = tuple(event for event in events if event.trade_date <= as_of)
        self._validate_stream(account, retained)
        projection = self._project(retained, as_of)
        prices = valuation_prices or {}
        missing_price_instruments = tuple(
            sorted(
                (iid for iid in projection.positions if iid not in prices),
                key=int,
            )
        )
        valuation_complete = len(missing_price_instruments) == 0
        projected_positions: list[PortfolioPositionSnapshot] = []
        for instrument_id, state in sorted(
            projection.positions.items(),
            key=lambda item: int(item[0]),
        ):
            has_mark = instrument_id in prices
            last_price = _price(prices.get(instrument_id, state.average_cost))
            market_value = _money(last_price * state.quantity)
            unrealized = _money((last_price - state.average_cost) * state.quantity)
            projected_positions.append(
                PortfolioPositionSnapshot(
                    instrument_id=instrument_id,
                    quantity=_quantity(state.quantity),
                    available_quantity=_quantity(state.available_quantity),
                    average_cost=_price(state.average_cost),
                    last_price=last_price,
                    market_value=market_value,
                    realized_pnl=_money(state.realized_pnl),
                    unrealized_pnl=unrealized,
                    total_fees=_money(state.total_fees),
                    valuation_status=(
                        "missing_quote"
                        if valuation_prices is not None and not has_mark
                        else None
                    ),
                )
            )
        positions_tuple = tuple(projected_positions)
        total_value = _money(
            projection.available_cash
            + sum((position.market_value for position in positions_tuple), _ZERO)
        )
        return PortfolioSnapshot(
            account_id=account.account_id,
            account_kind=account.kind,
            as_of=as_of,
            currency=account.currency,
            cash=CashSnapshot(
                available=_money(projection.available_cash),
                settled=_money(projection.settled_cash),
                frozen=_ZERO,
            ),
            positions=positions_tuple,
            total_value=total_value,
            realized_pnl=_money(projection.realized_pnl),
            unrealized_pnl=_money(
                sum((position.unrealized_pnl for position in positions_tuple), _ZERO)
            ),
            total_fees=_money(projection.total_fees),
            event_count=len(retained),
            ledger_hash=_ledger_hash(retained),
            valuation_complete=valuation_complete,
            missing_price_instruments=missing_price_instruments,
        )

    def validate_append(
        self,
        account: AccountDefinition,
        prefix: tuple[AccountEvent, ...],
        additions: tuple[AccountEvent, ...],
    ) -> PortfolioSnapshot:
        """
        Check cash, inventory and control targets at each affected boundary.

        The committed prefix is replayable. Hashes, ownership and uniqueness
        are independent of the cutoff. Validate them once on the complete stream.
        """
        events = prefix + additions
        latest = max(e.trade_date for e in events)
        snapshot = self.rebuild(account=account, events=events, as_of=latest)
        first = min(e.trade_date for e in additions)
        # Additional cash never invalidates a previously valid position or flow.
        if all(
            e.event_type in _CASH_IN_TYPES and e.net_cash >= _ZERO for e in additions
        ):
            return snapshot
        if snapshot.cash.settled < _ZERO:
            raise AccountLedgerError(f"insufficient settled cash on {latest}")
        cutoffs = {e.trade_date for e in prefix if e.trade_date > first}
        if cutoffs:
            cutoffs.update(e.trade_date for e in additions)
        else:
            cutoffs.update(
                e.trade_date
                for e in additions
                if (e.replacement_event_type or e.event_type)
                in _POSITION_OUT_TYPES
                | _CORPORATE_ACTION_TYPES
                | {
                    AccountEventType.SELL,
                    AccountEventType.REVERSAL,
                    AccountEventType.CORRECTION,
                }
            )
        # Debits can settle before their funding. Check the day's net
        # settlement, so two legs that clear together remain valid.
        cutoffs.update(
            e.settlement_date
            for e in events
            if e.net_cash < _ZERO and e.settlement_date >= first
        )
        # A pending merge is the only settlement that can decrease inventory.
        cutoffs.update(
            e.settlement_date
            for e in events
            if (e.replacement_event_type or e.event_type) is AccountEventType.MERGE
            and e.settlement_date > e.trade_date
            and e.settlement_date >= first
        )
        for day in sorted(cutoffs - {latest}):
            retained = tuple(e for e in events if e.trade_date <= day)
            # Reversals can target other reversals. A later control may
            # revive a target that was already suppressed at this cutoff.
            if day < latest and any(
                e.event_type is AccountEventType.REVERSAL for e in additions
            ):
                self._validate_stream(account, retained)
            if self._project(retained, day).settled_cash < _ZERO:
                raise AccountLedgerError(f"insufficient settled cash on {day}")
        return snapshot

    def _project(
        self, retained: tuple[AccountEvent, ...], as_of: str
    ) -> _ProjectionState:
        active, replacements = _resolve_controls(retained)
        projection = _ProjectionState(
            available_cash=_ZERO,
            settled_cash=_ZERO,
            positions={},
        )
        for event in retained:
            if event.event_type in {
                AccountEventType.CORRECTION,
                AccountEventType.REVERSAL,
            }:
                continue
            replacement = replacements.get(event.event_id)
            if replacement is not None:
                self._apply(
                    replacement,
                    replacement.replacement_event_type,
                    projection,
                    as_of,
                )
            elif event.event_id in active:
                self._apply(event, event.event_type, projection, as_of)

        return projection

    @staticmethod
    def _validate_control_target(
        event: AccountEvent,
        prior: dict[str, AccountEvent],
        prefix: list[AccountEvent],
    ) -> None:
        target_id = event.reverses_event_id or event.corrects_event_id
        if target_id is None:
            return
        target = prior.get(target_id)
        if target is None:
            raise AccountLedgerError(
                f"event references unknown prior event: {target_id}"
            )
        if event.trade_date < target.trade_date:
            raise AccountLedgerError(
                f"control event trade_date {event.trade_date} cannot precede "
                + f"target trade_date {target.trade_date}"
            )
        if event.event_type is AccountEventType.CORRECTION and target.event_type in {
            AccountEventType.CORRECTION,
            AccountEventType.REVERSAL,
        }:
            raise AccountLedgerError("correction target must be a prior business event")
        if event.event_type is AccountEventType.REVERSAL:
            active_before, replacements_before = _resolve_controls(tuple(prefix))
            if target_id not in active_before and target_id not in replacements_before:
                raise AccountLedgerError(f"event is already reversed: {target_id}")

    @staticmethod
    def _validate_stream(
        account: AccountDefinition,
        events: tuple[AccountEvent, ...],
    ) -> None:
        event_ids: set[str] = set()
        idempotency_keys: set[str] = set()
        prior: dict[str, AccountEvent] = {}
        prefix: list[AccountEvent] = []
        for event in events:
            account.assert_accepts(event)
            if event.event_id in event_ids:
                raise AccountLedgerError(f"duplicate event_id: {event.event_id}")
            if event.idempotency_key in idempotency_keys:
                raise AccountLedgerError(
                    f"duplicate idempotency_key: {event.idempotency_key}"
                )
            if not verify_account_event_hash(event):
                raise AccountLedgerError(f"event hash mismatch: {event.event_id}")
            AccountLedgerRebuilder._validate_control_target(event, prior, prefix)
            event_ids.add(event.event_id)
            idempotency_keys.add(event.idempotency_key)
            prior[event.event_id] = event
            prefix.append(event)

    @staticmethod
    def _apply(
        event: AccountEvent,
        effective_type: AccountEventType | None,
        state: _ProjectionState,
        as_of: str,
    ) -> None:
        if effective_type is None or effective_type not in _BUSINESS_TYPES:
            raise AccountLedgerError("event has no applicable business type")
        if effective_type in _CASH_IN_TYPES | _CASH_OUT_TYPES | _TRADE_TYPES:
            next_cash = _money(state.available_cash + event.net_cash)
            if next_cash < _ZERO:
                raise AccountLedgerError(
                    f"insufficient available cash for {effective_type.value}: "
                    + f"available={state.available_cash}, net_cash={event.net_cash}"
                )
            state.available_cash = next_cash
            if event.settlement_date <= as_of:
                state.settled_cash = _money(state.settled_cash + event.net_cash)
        if effective_type in _TRADE_TYPES:
            state.total_fees = _money(state.total_fees + event.fees + event.tax)
        elif effective_type in {AccountEventType.FEE, AccountEventType.TAX}:
            state.total_fees = _money(
                state.total_fees + event.gross_amount + event.fees + event.tax
            )
        if effective_type in _TRADE_TYPES | _POSITION_IN_TYPES | _POSITION_OUT_TYPES:
            state.realized_pnl = _money(
                state.realized_pnl
                + _apply_position_event(
                    event,
                    effective_type,
                    state.positions,
                    as_of,
                )
            )
        elif effective_type in _CORPORATE_ACTION_TYPES:
            _apply_corporate_action(event, effective_type, state.positions, as_of)


def _apply_position_event(
    event: AccountEvent,
    effective_type: AccountEventType,
    positions: dict[InstrumentId, _PositionState],
    as_of: str,
) -> Decimal:
    instrument_id = event.instrument_id
    if instrument_id is None:
        raise AccountLedgerError("position event requires instrument_id")
    state = positions.get(instrument_id, _PositionState())
    inflow_types = {
        AccountEventType.BUY,
        AccountEventType.OPENING_POSITION,
        AccountEventType.TRANSFER_IN,
    }
    if effective_type in inflow_types:
        _apply_position_inflow(
            event,
            effective_type,
            instrument_id,
            state,
            positions,
            as_of,
        )
        return _ZERO
    if event.quantity > state.available_quantity:
        message = f"insufficient available position for {effective_type.value}:" + (
            f" {instrument_id}"
        )
        raise AccountLedgerError(message)
    remaining = _quantity(state.quantity - event.quantity)
    remaining_available = _quantity(state.available_quantity - event.quantity)
    realized = state.realized_pnl
    realized_delta = _ZERO
    if effective_type is AccountEventType.SELL:
        realized_delta = _money(
            event.gross_amount
            - event.fees
            - event.tax
            - state.average_cost * event.quantity
        )
        realized = _money(realized + realized_delta)
    if remaining == _ZERO:
        positions.pop(instrument_id, None)
        return realized_delta
    positions[instrument_id] = _PositionState(
        quantity=remaining,
        available_quantity=remaining_available,
        average_cost=state.average_cost,
        realized_pnl=realized,
        total_fees=_money(state.total_fees + event.fees + event.tax),
    )
    return realized_delta


def _apply_position_inflow(
    event: AccountEvent,
    effective_type: AccountEventType,
    instrument_id: InstrumentId,
    state: _PositionState,
    positions: dict[InstrumentId, _PositionState],
    as_of: str,
) -> None:
    total_quantity = _quantity(state.quantity + event.quantity)
    acquisition_cost = event.position_inflow_cost
    total_cost = state.average_cost * state.quantity + acquisition_cost
    positions[instrument_id] = _PositionState(
        quantity=total_quantity,
        available_quantity=_quantity(
            state.available_quantity
            + (event.quantity if event.settlement_date <= as_of else _ZERO)
        ),
        average_cost=_price(total_cost / total_quantity),
        realized_pnl=state.realized_pnl,
        total_fees=_money(state.total_fees + event.fees + event.tax),
    )


def _apply_corporate_action(
    event: AccountEvent,
    effective_type: AccountEventType,
    positions: dict[InstrumentId, _PositionState],
    as_of: str,
) -> None:
    instrument_id = event.instrument_id
    if instrument_id is None:
        raise AccountLedgerError("corporate action requires instrument_id")
    state = positions.get(instrument_id)
    if state is None:
        raise AccountLedgerError(
            f"corporate action position not found: {instrument_id}"
        )
    direction = (
        Decimal("-1") if effective_type is AccountEventType.MERGE else Decimal("1")
    )
    new_quantity = _quantity(state.quantity + direction * event.quantity)
    available_change = (
        direction * event.quantity if event.settlement_date <= as_of else _ZERO
    )
    # A pending merge cannot leave the sold quantity available for a second sale.
    new_available_quantity = min(
        new_quantity, _quantity(state.available_quantity + available_change)
    )
    if new_quantity <= _ZERO:
        raise AccountLedgerError("corporate action must leave positive quantity")
    if new_available_quantity < _ZERO:
        raise AccountLedgerError("corporate action exceeds available quantity")
    total_cost = state.average_cost * state.quantity
    positions[instrument_id] = _PositionState(
        quantity=new_quantity,
        available_quantity=new_available_quantity,
        average_cost=_price(total_cost / new_quantity),
        realized_pnl=state.realized_pnl,
        total_fees=state.total_fees,
    )


def _resolve_controls(
    events: tuple[AccountEvent, ...],
) -> tuple[set[str], dict[str, AccountEvent]]:
    suppressed: set[str] = set()
    replacements: dict[str, AccountEvent] = {}
    for event in reversed(events):
        if event.event_id in suppressed:
            continue
        if event.event_type is AccountEventType.REVERSAL:
            if event.reverses_event_id is not None:
                suppressed.add(event.reverses_event_id)
                # A reversal kills the target's whole correction chain, so a
                # replacement registered for it must not survive.
                replacements.pop(event.reverses_event_id, None)
        elif (
            event.event_type is AccountEventType.CORRECTION
            and event.corrects_event_id is not None
        ):
            if event.corrects_event_id in suppressed:
                # The target is already dead (reversed or re-corrected); a
                # correction of it must stay inert instead of resurrecting it.
                continue
            suppressed.add(event.corrects_event_id)
            replacements[event.corrects_event_id] = event
    active = {event.event_id for event in events if event.event_id not in suppressed}
    return active, replacements


def resolve_control_state(
    events: Iterable[AccountEvent],
) -> tuple[set[str], set[str]]:
    """Return (suppressed event ids, ids whose correction replacement is live)."""
    retained = tuple(events)
    active, replacements = _resolve_controls(retained)
    suppressed = {event.event_id for event in retained} - active
    return suppressed, set(replacements)


def account_streams_through(
    events: Iterable[AccountEvent], end: str
) -> dict[str, list[AccountEvent]]:
    """Keep journal order and account-local control identities through end."""
    accounts: dict[str, list[AccountEvent]] = {}
    for event in events:
        if event.trade_date <= end:
            accounts.setdefault(event.account_id, []).append(event)
    return accounts


def dated_business_events(
    events: Iterable[AccountEvent], *, through: str
) -> tuple[tuple[str, AccountEvent], ...]:
    """
    Trade analytics ordered by the original slot of each visible fill.

    A correction changes values when visible, without changing the journal
    identity or moving a lot past its subsequent disposal. Sort after resolving
    each account's control stream. Equal-day fills retain their journal order.
    """
    dated: list[tuple[str, AccountEvent]] = []
    for stream in account_streams_through(events, through).values():
        days = {event.event_id: event.trade_date for event in stream}
        for event in resolve_effective_events(stream):
            day = (
                days[event.corrects_event_id]
                if event.corrects_event_id
                else event.trade_date
            )
            dated.append((day, event))
    return tuple(sorted(dated, key=lambda pair: pair[0]))


def resolve_effective_events(
    events: Iterable[AccountEvent],
) -> tuple[AccountEvent, ...]:
    """
    Return business events after reversal/correction resolution.

    Corrected events are replaced by their correction payload applied with
    the declared replacement type; reversed events disappear.  The returned
    order matches the original application order.  Stream validation itself
    belongs to :meth:`AccountLedgerRebuilder.rebuild`.
    """
    retained = tuple(events)
    active, replacements = _resolve_controls(retained)
    effective: list[AccountEvent] = []
    for event in retained:
        if event.event_type in {
            AccountEventType.CORRECTION,
            AccountEventType.REVERSAL,
        }:
            continue
        replacement = replacements.get(event.event_id)
        if replacement is not None:
            effective.append(replacement)
        elif event.event_id in active:
            effective.append(event)
    return tuple(effective)


# Effective event type -> cash-source bucket in the decomposition.  Types
# absent here move no cash: security legs and corporate actions surface as
# counts, mirroring the replay's cash semantics exactly (票 771).
_CASH_FLOW_BUCKETS: Mapping[AccountEventType, str] = {
    AccountEventType.OPENING_CASH: "opening_cash",
    AccountEventType.DEPOSIT: "external_inflows",
    AccountEventType.WITHDRAWAL: "external_outflows",
    AccountEventType.FEE: "fees",
    AccountEventType.TAX: "taxes",
    AccountEventType.INTEREST: "interest",
    AccountEventType.DIVIDEND: "dividends",
    AccountEventType.BUY: "trade_net_cash",
    AccountEventType.SELL: "trade_net_cash",
}


def decompose_cash_flow(
    events: Iterable[AccountEvent],
    snapshot: PortfolioSnapshot,
) -> CashFlowDecomposition:
    """
    Decompose one exact ledger replay into cash sources and tie it out.

    ``events`` must be the same trade-date-filtered stream that produced
    ``snapshot``.  Corrections apply their replacement payload and reversals
    disappear — exactly like :meth:`AccountLedgerRebuilder.rebuild` — so the
    derived cash total must equal the replayed snapshot cash.  ``reconciles``
    guards that identity: a False flag means the decomposition and the replay
    disagree and the numbers must not be presented as tied out.
    """
    buckets = dict.fromkeys(_CASH_FLOW_BUCKETS.values(), _ZERO)
    security_transfers = 0
    corporate_actions = 0
    for event in resolve_effective_events(events):
        effective_type = event.replacement_event_type or event.event_type
        bucket = _CASH_FLOW_BUCKETS.get(effective_type)
        if bucket is not None:
            buckets[bucket] = _money(buckets[bucket] + event.net_cash)
        elif effective_type in _POSITION_IN_TYPES | _POSITION_OUT_TYPES:
            # Opening positions and security transfers move shares, not cash;
            # the replay ignores any net_cash field on them, and so does this.
            security_transfers += 1
        elif effective_type in _CORPORATE_ACTION_TYPES:
            corporate_actions += 1
    derived_cash_total = _money(sum(buckets.values(), _ZERO))
    snapshot_cash_total = snapshot.cash.total
    return CashFlowDecomposition(
        opening_cash=buckets["opening_cash"],
        external_inflows=buckets["external_inflows"],
        external_outflows=buckets["external_outflows"],
        fees=buckets["fees"],
        taxes=buckets["taxes"],
        interest=buckets["interest"],
        dividends=buckets["dividends"],
        trade_net_cash=buckets["trade_net_cash"],
        security_transfer_count=security_transfers,
        corporate_action_count=corporate_actions,
        derived_cash_total=derived_cash_total,
        snapshot_cash_total=snapshot_cash_total,
        reconciles=derived_cash_total == snapshot_cash_total,
    )


@dataclass
class _MergedPositionAcc:
    quantity: Decimal = _ZERO
    available_quantity: Decimal = _ZERO
    cost_total: Decimal = _ZERO
    market_value: Decimal = _ZERO
    realized_pnl: Decimal = _ZERO
    unrealized_pnl: Decimal = _ZERO
    total_fees: Decimal = _ZERO
    last_price: Decimal = _ZERO
    quote_date: str | None = None
    valuation_status: str | None = None
    reference_price: Decimal | None = None
    reference_quote_date: str | None = None


def _accumulate_position(
    by_instrument: dict[InstrumentId, _MergedPositionAcc],
    pos: PortfolioPositionSnapshot,
) -> None:
    acc = by_instrument.get(pos.instrument_id)
    if acc is None:
        acc = _MergedPositionAcc()
        by_instrument[pos.instrument_id] = acc
    acc.quantity = _quantity(acc.quantity + pos.quantity)
    acc.available_quantity = _quantity(acc.available_quantity + pos.available_quantity)
    acc.cost_total += pos.average_cost * pos.quantity
    acc.market_value = _money(acc.market_value + pos.market_value)
    acc.realized_pnl = _money(acc.realized_pnl + pos.realized_pnl)
    acc.unrealized_pnl = _money(acc.unrealized_pnl + pos.unrealized_pnl)
    acc.total_fees = _money(acc.total_fees + pos.total_fees)
    acc.last_price = pos.last_price
    if pos.quote_date is not None:
        acc.quote_date = pos.quote_date
    if pos.valuation_status is not None:
        acc.valuation_status = pos.valuation_status
    if pos.reference_price is not None:
        acc.reference_price = pos.reference_price
    if pos.reference_quote_date is not None:
        acc.reference_quote_date = pos.reference_quote_date


def consolidate_portfolio_snapshots(
    snapshots: Sequence[PortfolioSnapshot],
    *,
    as_of: str,
    currency: str = "CNY",
    account_id: str = CONSOLIDATED_MANUAL_ACCOUNT_ID,
) -> PortfolioSnapshot:
    """Merge multiple MANUAL account snapshots under one PIT valuation snapshot."""
    _parse_date(as_of, "as_of")
    ordered = sorted(snapshots, key=lambda snap: snap.account_id)
    for snap in ordered:
        if snap.account_kind is not AccountKind.MANUAL:
            raise AccountLedgerError(
                f"consolidated manual view requires MANUAL accounts: {snap.account_id}"
            )
        if snap.currency != currency:
            raise AccountLedgerError(
                f"consolidated manual view currency mismatch: "
                f"{snap.currency} != {currency}"
            )

    avail_cash = _ZERO
    settled_cash = _ZERO
    frozen_cash = _ZERO
    realized_total = _ZERO
    total_fees = _ZERO
    event_count = 0
    valuation_complete = True
    missing_price_set: set[InstrumentId] = set()
    val_dates: set[str] = set()
    by_instrument: dict[InstrumentId, _MergedPositionAcc] = {}

    for snap in ordered:
        avail_cash = _money(avail_cash + snap.cash.available)
        settled_cash = _money(settled_cash + snap.cash.settled)
        frozen_cash = _money(frozen_cash + snap.cash.frozen)
        realized_total = _money(realized_total + snap.realized_pnl)
        total_fees = _money(total_fees + snap.total_fees)
        event_count += snap.event_count
        valuation_complete = valuation_complete and snap.valuation_complete
        missing_price_set.update(snap.missing_price_instruments)
        if snap.valuation_date is not None:
            val_dates.add(snap.valuation_date)
        for pos in snap.positions:
            _accumulate_position(by_instrument, pos)

    merged_positions: list[PortfolioPositionSnapshot] = []
    for iid, acc in sorted(by_instrument.items(), key=lambda item: int(item[0])):
        if acc.quantity <= _ZERO:
            continue
        avg_cost = _price(acc.cost_total / acc.quantity)
        last_price = (
            _price(acc.market_value / acc.quantity)
            if acc.market_value > _ZERO
            else _price(acc.last_price)
        )
        merged_positions.append(
            PortfolioPositionSnapshot(
                instrument_id=iid,
                quantity=acc.quantity,
                available_quantity=acc.available_quantity,
                average_cost=avg_cost,
                last_price=last_price,
                market_value=acc.market_value,
                realized_pnl=acc.realized_pnl,
                unrealized_pnl=acc.unrealized_pnl,
                total_fees=acc.total_fees,
                quote_date=acc.quote_date,
                valuation_status=acc.valuation_status,
                reference_price=acc.reference_price,
                reference_quote_date=acc.reference_quote_date,
            )
        )

    positions_tuple = tuple(merged_positions)
    cash_snap = CashSnapshot(
        available=avail_cash,
        settled=settled_cash,
        frozen=frozen_cash,
    )
    total_unrealized = _money(
        sum((pos.unrealized_pnl for pos in positions_tuple), _ZERO)
    )
    total_value = _money(
        cash_snap.total + sum((pos.market_value for pos in positions_tuple), _ZERO)
    )
    composite_hash = consolidate_ledger_hash(
        [(snap.account_id, snap.ledger_hash) for snap in ordered]
    )
    return PortfolioSnapshot(
        account_id=account_id,
        account_kind=AccountKind.MANUAL,
        as_of=as_of,
        currency=currency,
        cash=cash_snap,
        positions=positions_tuple,
        total_value=total_value,
        realized_pnl=realized_total,
        unrealized_pnl=total_unrealized,
        total_fees=total_fees,
        event_count=event_count,
        ledger_hash=composite_hash,
        valuation_complete=valuation_complete,
        valuation_date=(next(iter(val_dates)) if len(val_dates) == 1 else None),
        missing_price_instruments=tuple(sorted(missing_price_set, key=int)),
    )


def consolidate_cash_flow_decompositions(
    decompositions: Sequence[CashFlowDecomposition],
    consolidated_snapshot: PortfolioSnapshot,
) -> CashFlowDecomposition:
    """Sum per-account cash-flow decompositions and tie out against merged cash."""
    opening_cash = _money(sum((d.opening_cash for d in decompositions), _ZERO))
    external_inflows = _money(sum((d.external_inflows for d in decompositions), _ZERO))
    external_outflows = _money(
        sum((d.external_outflows for d in decompositions), _ZERO)
    )
    fees = _money(sum((d.fees for d in decompositions), _ZERO))
    taxes = _money(sum((d.taxes for d in decompositions), _ZERO))
    interest = _money(sum((d.interest for d in decompositions), _ZERO))
    dividends = _money(sum((d.dividends for d in decompositions), _ZERO))
    trade_net_cash = _money(sum((d.trade_net_cash for d in decompositions), _ZERO))
    security_transfers = sum(d.security_transfer_count for d in decompositions)
    corporate_actions = sum(d.corporate_action_count for d in decompositions)
    derived_cash_total = _money(
        opening_cash
        + external_inflows
        + external_outflows
        + fees
        + taxes
        + interest
        + dividends
        + trade_net_cash
    )
    snapshot_cash_total = consolidated_snapshot.cash.total
    return CashFlowDecomposition(
        opening_cash=opening_cash,
        external_inflows=external_inflows,
        external_outflows=external_outflows,
        fees=fees,
        taxes=taxes,
        interest=interest,
        dividends=dividends,
        trade_net_cash=trade_net_cash,
        security_transfer_count=security_transfers,
        corporate_action_count=corporate_actions,
        derived_cash_total=derived_cash_total,
        snapshot_cash_total=snapshot_cash_total,
        reconciles=(
            derived_cash_total == snapshot_cash_total
            and all(d.reconciles for d in decompositions)
        ),
    )
