"""Exact as-of account ledger query facade."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal

from ditto_kernel.identity import InstrumentId
from ditto_portfolio.account_ledger import (
    AccountDefinition,
    AccountEvent,
    AccountEventDraft,
    AccountEventJournalPort,
    AccountEventSource,
    AccountEventType,
    AccountKind,
    AccountLedgerError,
    create_account_event,
    ledger_hash,
)
from ditto_portfolio.account_projection import (
    AccountLedgerRebuilder,
    CashFlowDecomposition,
    PortfolioSnapshot,
    decompose_cash_flow,
    resolve_control_state,
)

from ditto_application.exceptions import (
    AppConflictError,
    AppNotFoundError,
    AppQueryError,
)

__all__ = [
    "AccountLedgerQuery",
    "AccountLedgerReadModel",
    "LedgerRevision",
    "ReversalPositionDelta",
    "ReversalPreviewResult",
]


@dataclass(frozen=True, slots=True)
class ReversalPositionDelta:
    """Per-instrument holding comparison before vs after reversing an event."""

    instrument_id: int
    before_quantity: Decimal
    after_quantity: Decimal
    delta_quantity: Decimal


@dataclass(frozen=True, slots=True)
class ReversalPreviewResult:
    """Read-only dry-run cash and position impact preview for reversing an event."""

    account_id: str
    reverses_event_id: str
    as_of: str
    can_reverse: bool
    reason: str | None
    before_cash_available: Decimal
    after_cash_available: Decimal
    cash_delta: Decimal
    position_deltas: tuple[ReversalPositionDelta, ...]


@dataclass(frozen=True, kw_only=True)
class LedgerRevision:
    """Append-order prefix identity of one complete ledger stream."""

    event_count: int
    ledger_hash: str


@dataclass(frozen=True, kw_only=True)
class AccountLedgerReadModel:
    """Account identity, visible immutable events, and rebuilt projection."""

    account: AccountDefinition
    events: tuple[AccountEvent, ...]
    snapshot: PortfolioSnapshot
    ledger_revision: LedgerRevision
    # Cash-source decomposition over the same visible events, so surfaces can
    # explain external funding vs fees vs investment P&L without recomputing
    # financial rules in the UI (票 771).
    cash_flow: CashFlowDecomposition


class AccountLedgerQuery:
    """Read one exact account at an explicit calendar date."""

    def __init__(
        self,
        *,
        journal: AccountEventJournalPort,
        rebuilder: AccountLedgerRebuilder | None = None,
    ) -> None:
        self._journal = journal
        self._rebuilder = rebuilder or AccountLedgerRebuilder()

    def get(
        self,
        *,
        account_id: str,
        as_of: str,
        valuation_prices: Mapping[InstrumentId, Decimal] | None = None,
        recorded_through: datetime | None = None,
    ) -> AccountLedgerReadModel:
        """
        Return the exact as-of ledger; never fall back to wall-clock latest.

        ``recorded_through`` additionally hides events whose ``recorded_at`` is
        after that instant, so backfills recorded after a PIT cutoff cannot
        leak into a cutoff-bound read.
        """
        try:
            date.fromisoformat(as_of)
        except ValueError as exc:
            raise AppQueryError(
                "account as_of must be YYYY-MM-DD",
                code="ACCOUNT_AS_OF_INVALID",
                account_id=account_id,
                as_of=as_of,
            ) from exc
        if recorded_through is not None and recorded_through.tzinfo is None:
            raise AppQueryError(
                "account recorded_through needs a timezone",
                code="ACCOUNT_RECORDED_THROUGH_INVALID",
                account_id=account_id,
                as_of=as_of,
            )
        account = self._journal.get_account(account_id)
        if account is None:
            raise AppQueryError(
                "account not found",
                code="ACCOUNT_NOT_FOUND",
                account_id=account_id,
            )
        full_stream = tuple(self._journal.list_events(account_id))
        if recorded_through is not None and any(
            event.recorded_at > recorded_through and event.trade_date <= as_of
            for event in full_stream
        ):
            # A cutoff-bound reader must not size money against a basis that
            # already has later-recorded same-day corrections: the guarded
            # append compares the unfiltered stream, so hiding them would
            # split the balance basis from the revision basis.
            raise AppQueryError(
                "account ledger hides events recorded after the cutoff",
                code="ACCOUNT_LEDGER_CUTOFF_HIDDEN",
                account_id=account_id,
                as_of=as_of,
            )
        events = tuple(
            event
            for event in full_stream
            if event.trade_date <= as_of
            and (recorded_through is None or event.recorded_at <= recorded_through)
        )
        try:
            snapshot = self._rebuilder.rebuild(
                account=account,
                events=events,
                as_of=as_of,
                valuation_prices=valuation_prices,
            )
        except AccountLedgerError as exc:
            raise AppQueryError(
                "account ledger rebuild failed",
                code="ACCOUNT_LEDGER_INVALID",
                account_id=account_id,
                as_of=as_of,
                reason=str(exc),
            ) from exc
        return AccountLedgerReadModel(
            account=account,
            events=events,
            snapshot=snapshot,
            ledger_revision=LedgerRevision(
                event_count=len(full_stream),
                ledger_hash=ledger_hash(full_stream),
            ),
            cash_flow=decompose_cash_flow(events, snapshot),
        )

    def get_manual(
        self,
        *,
        account_id: str,
        as_of: str,
        valuation_prices: Mapping[InstrumentId, Decimal] | None = None,
        recorded_through: datetime | None = None,
    ) -> AccountLedgerReadModel:
        """Read an exact MANUAL ledger without exposing portfolio types to hosts."""
        result = self.get(
            account_id=account_id,
            as_of=as_of,
            valuation_prices=valuation_prices,
            recorded_through=recorded_through,
        )
        if result.account.kind.value != "manual":
            raise AppQueryError(
                "account is not a MANUAL account",
                code="ACCOUNT_KIND_MISMATCH",
                account_id=account_id,
            )
        return result

    def get_paper(
        self,
        *,
        account_id: str,
        as_of: str,
        valuation_prices: Mapping[InstrumentId, Decimal] | None = None,
        recorded_through: datetime | None = None,
    ) -> AccountLedgerReadModel:
        """Read an exact PAPER ledger without exposing portfolio types to hosts."""
        result = self.get(
            account_id=account_id,
            as_of=as_of,
            valuation_prices=valuation_prices,
            recorded_through=recorded_through,
        )
        if result.account.kind.value != "paper":
            raise AppQueryError(
                "account is not a PAPER account",
                code="ACCOUNT_KIND_MISMATCH",
                account_id=account_id,
            )
        return result

    def preview_reversal(
        self,
        *,
        account_id: str,
        reverses_event_id: str,
        trade_date: str,
        settlement_date: str,
        actor: str = "preview",
    ) -> ReversalPreviewResult:
        """Read-only dry-run of reversing an event, returning cash & holding diff."""
        account = self._journal.get_account(account_id)
        if account is None:
            raise AppNotFoundError(f"account not found: {account_id}")
        if account.kind is not AccountKind.MANUAL:
            raise AppConflictError(f"account is not a MANUAL account: {account_id}")
        target = self._journal.get_event(account_id, reverses_event_id)
        if target is None:
            raise AppNotFoundError(f"event not found: {reverses_event_id}")
        existing_events = tuple(self._journal.list_events(account_id))
        as_of = max([trade_date, *(e.trade_date for e in existing_events)])
        before_snap = self._rebuilder.rebuild(
            account=account, events=existing_events, as_of=as_of
        )
        if trade_date < target.trade_date:
            return ReversalPreviewResult(
                account_id=account_id,
                reverses_event_id=reverses_event_id,
                as_of=as_of,
                can_reverse=False,
                reason=(
                    f"reversal trade_date {trade_date} cannot precede "
                    f"target trade_date {target.trade_date}"
                ),
                before_cash_available=before_snap.cash.available,
                after_cash_available=before_snap.cash.available,
                cash_delta=Decimal("0.00"),
                position_deltas=(),
            )
        suppressed, replaced = resolve_control_state(existing_events)
        if target.event_id in suppressed and target.event_id not in replaced:
            return ReversalPreviewResult(
                account_id=account_id,
                reverses_event_id=reverses_event_id,
                as_of=as_of,
                can_reverse=False,
                reason=f"reversal target is already reversed: {target.event_id}",
                before_cash_available=before_snap.cash.available,
                after_cash_available=before_snap.cash.available,
                cash_delta=Decimal("0.00"),
                position_deltas=(),
            )
        preview_event = create_account_event(
            account=account,
            draft=AccountEventDraft(
                event_type=AccountEventType.REVERSAL,
                event_id=f"preview-rev-{reverses_event_id}",
                trade_date=trade_date,
                settlement_date=settlement_date,
                recorded_at=datetime.now(UTC),
                idempotency_key=f"preview-rev:{reverses_event_id}",
                actor=actor,
                source=AccountEventSource.MANUAL_ENTRY,
                reverses_event_id=reverses_event_id,
            ),
        )
        try:
            after_snap = self._rebuilder.rebuild(
                account=account,
                events=(*existing_events, preview_event),
                as_of=as_of,
            )
        except AccountLedgerError as exc:
            return ReversalPreviewResult(
                account_id=account_id,
                reverses_event_id=reverses_event_id,
                as_of=as_of,
                can_reverse=False,
                reason=str(exc),
                before_cash_available=before_snap.cash.available,
                after_cash_available=before_snap.cash.available,
                cash_delta=Decimal("0.00"),
                position_deltas=(),
            )
        before_pos = {int(p.instrument_id): p.quantity for p in before_snap.positions}
        after_pos = {int(p.instrument_id): p.quantity for p in after_snap.positions}
        deltas: list[ReversalPositionDelta] = []
        for iid in sorted(set(before_pos) | set(after_pos)):
            b_qty = before_pos.get(iid, Decimal("0"))
            a_qty = after_pos.get(iid, Decimal("0"))
            if b_qty != a_qty:
                deltas.append(
                    ReversalPositionDelta(
                        instrument_id=iid,
                        before_quantity=b_qty,
                        after_quantity=a_qty,
                        delta_quantity=a_qty - b_qty,
                    )
                )
        return ReversalPreviewResult(
            account_id=account_id,
            reverses_event_id=reverses_event_id,
            as_of=as_of,
            can_reverse=True,
            reason=None,
            before_cash_available=before_snap.cash.available,
            after_cash_available=after_snap.cash.available,
            cash_delta=after_snap.cash.available - before_snap.cash.available,
            position_deltas=tuple(deltas),
        )
