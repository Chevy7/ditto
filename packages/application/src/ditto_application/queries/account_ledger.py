"""Exact as-of account ledger query facade."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Literal

from ditto_data.lake.query_service import LakeQueryService
from ditto_kernel.identity import InstrumentId
from ditto_kernel.query_clock import QueryClock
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
    CONSOLIDATED_MANUAL_ACCOUNT_ID,
    CONSOLIDATED_MANUAL_ACCOUNT_NAME,
    AccountLedgerRebuilder,
    CashFlowDecomposition,
    PortfolioSnapshot,
    consolidate_cash_flow_decompositions,
    consolidate_ledger_hash,
    consolidate_portfolio_snapshots,
    decompose_cash_flow,
    is_consolidated_manual_account_id,
    resolve_control_state,
)

from ditto_application.contracts.lake_generation import require_lake_generation
from ditto_application.exceptions import (
    AppConflictError,
    AppNotFoundError,
    AppQueryError,
)
from ditto_application.queries.published_valuation import (
    ValuationResolution,
    resolve_calendar_valuation_date,
    resolve_instrument_valuations,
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
    ledger_hash: str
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
        lake_query: LakeQueryService | None = None,
    ) -> None:
        self._journal = journal
        self._lake_query = lake_query
        self._rebuilder = rebuilder or AccountLedgerRebuilder()

    def get(
        self,
        *,
        account_id: str,
        as_of: str,
        valuation_prices: Mapping[InstrumentId, Decimal] | None = None,
        recorded_through: datetime | None = None,
        historical_at: datetime | None = None,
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
        # Only a historical display can project a partial stream. Financial
        # checks that supply recorded_through still reject hidden events.
        if historical_at is not None and (
            recorded_through is not None or historical_at.tzinfo is None
        ):
            raise AppQueryError(
                "ambiguous account history cutoff",
                code="ACCOUNT_RECORDED_THROUGH_INVALID",
                account_id=account_id,
            )
        if is_consolidated_manual_account_id(account_id):
            return self._get_consolidated_manual(
                as_of=as_of,
                valuation_prices=valuation_prices,
                recorded_through=recorded_through,
                historical_at=historical_at,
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
        cutoff = historical_at or recorded_through
        events = tuple(
            event
            for event in full_stream
            if event.trade_date <= as_of
            and (cutoff is None or event.recorded_at <= cutoff)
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

    def _get_consolidated_manual(
        self,
        *,
        as_of: str,
        valuation_prices: Mapping[InstrumentId, Decimal] | None,
        recorded_through: datetime | None,
        historical_at: datetime | None,
    ) -> AccountLedgerReadModel:
        manual_accounts = sorted(
            (
                acct
                for acct in self._journal.list_accounts()
                if acct.kind is AccountKind.MANUAL
            ),
            key=lambda a: a.account_id,
        )
        snapshots: list[PortfolioSnapshot] = []
        cash_flows: list[CashFlowDecomposition] = []
        all_visible_events: list[AccountEvent] = []
        full_hashes: list[tuple[str, str]] = []
        total_full_events = 0

        cutoff = historical_at or recorded_through
        for acct in manual_accounts:
            full_stream = tuple(self._journal.list_events(acct.account_id))
            if recorded_through is not None and any(
                ev.recorded_at > recorded_through and ev.trade_date <= as_of
                for ev in full_stream
            ):
                raise AppQueryError(
                    "account ledger hides events recorded after the cutoff",
                    code="ACCOUNT_LEDGER_CUTOFF_HIDDEN",
                    account_id=acct.account_id,
                    as_of=as_of,
                )
            visible = tuple(
                ev
                for ev in full_stream
                if ev.trade_date <= as_of
                and (cutoff is None or ev.recorded_at <= cutoff)
            )
            try:
                snap = self._rebuilder.rebuild(
                    account=acct,
                    events=visible,
                    as_of=as_of,
                    valuation_prices=valuation_prices,
                )
            except AccountLedgerError as exc:
                raise AppQueryError(
                    "account ledger rebuild failed",
                    code="ACCOUNT_LEDGER_INVALID",
                    account_id=acct.account_id,
                    as_of=as_of,
                    reason=str(exc),
                ) from exc
            snapshots.append(snap)
            cash_flows.append(decompose_cash_flow(visible, snap))
            all_visible_events.extend(visible)
            full_hashes.append((acct.account_id, ledger_hash(full_stream)))
            total_full_events += len(full_stream)

        merged_snap = consolidate_portfolio_snapshots(snapshots, as_of=as_of)
        merged_cf = consolidate_cash_flow_decompositions(cash_flows, merged_snap)
        opened_at = (
            min(acct.opened_at for acct in manual_accounts)
            if manual_accounts
            else datetime(1970, 1, 1, tzinfo=UTC)
        )
        virtual_acct = AccountDefinition(
            account_id=CONSOLIDATED_MANUAL_ACCOUNT_ID,
            kind=AccountKind.MANUAL,
            name=CONSOLIDATED_MANUAL_ACCOUNT_NAME,
            opened_at=opened_at,
            currency="CNY",
        )
        all_visible_events.sort(
            key=lambda ev: (ev.trade_date, ev.recorded_at, ev.account_id, ev.event_id)
        )
        return AccountLedgerReadModel(
            account=virtual_acct,
            events=tuple(all_visible_events),
            snapshot=merged_snap,
            ledger_revision=LedgerRevision(
                event_count=total_full_events,
                ledger_hash=consolidate_ledger_hash(full_hashes),
            ),
            cash_flow=merged_cf,
        )

    def _annotate_snapshot_valuation(
        self,
        model: AccountLedgerReadModel,
        resolution: ValuationResolution | None,
        *,
        fallback_status: str = "calendar_unknown",
        valuation_date: date | None = None,
    ) -> AccountLedgerReadModel:
        snap = model.snapshot
        eff_date_iso = (
            resolution.effective_quote_date.isoformat()
            if (resolution is not None and resolution.effective_quote_date is not None)
            else (valuation_date.isoformat() if valuation_date is not None else None)
        )
        annotated_positions = []
        for pos in snap.positions:
            mark = (
                resolution.marks.get(int(pos.instrument_id))
                if resolution is not None
                else None
            )
            if mark is not None:
                annotated_positions.append(
                    replace(
                        pos,
                        quote_date=(
                            mark.quote_date.isoformat()
                            if mark.quote_date is not None
                            else None
                        ),
                        valuation_status=mark.valuation_status,
                        reference_price=mark.reference_price,
                        reference_quote_date=(
                            mark.reference_quote_date.isoformat()
                            if mark.reference_quote_date is not None
                            else None
                        ),
                    )
                )
            else:
                annotated_positions.append(
                    replace(pos, valuation_status=fallback_status)
                )
        annotated_snap = replace(
            snap,
            positions=tuple(annotated_positions),
            valuation_date=eff_date_iso,
        )
        return replace(model, snapshot=annotated_snap)

    def get_for_display(
        self,
        *,
        kind: Literal["manual", "paper"],
        account_id: str,
        as_of: str,
        recorded_through: datetime | None,
        valuation_clock: QueryClock | None,
        historical_at: datetime | None = None,
    ) -> AccountLedgerReadModel:
        """Use calendar-aware PIT marks only when valuation is requested."""
        prices: Mapping[InstrumentId, Decimal] | None = None
        resolution: ValuationResolution | None = None
        val_date: date | None = None
        if valuation_clock is not None:
            if self._lake_query is None:
                raise AppQueryError(
                    "ledger valuation source unavailable", code="VALUATION_UNAVAILABLE"
                )
            generation = self._lake_query.latest_generation_id()
            base_model = (
                self.get_manual(
                    account_id=account_id,
                    as_of=as_of,
                    recorded_through=recorded_through,
                    historical_at=historical_at,
                )
                if kind == "manual"
                else self.get_paper(
                    account_id=account_id,
                    as_of=as_of,
                    recorded_through=recorded_through,
                )
            )
            held_iids = sorted(
                {int(pos.instrument_id) for pos in base_model.snapshot.positions}
            )
            ref_store = self._lake_query.reference_store
            if ref_store is None:
                raise AppQueryError(
                    "ledger valuation calendar unavailable",
                    code="VALUATION_UNAVAILABLE",
                )
            val_date = resolve_calendar_valuation_date(ref_store, valuation_clock)
            if val_date is None:
                require_lake_generation(
                    self._lake_query.latest_generation_id(), generation
                )
                prices = {}
            else:
                resolution = resolve_instrument_valuations(
                    self._lake_query,
                    ref_store,
                    clock=valuation_clock,
                    target_date=val_date,
                    instrument_ids=held_iids,
                    include_reference=True,
                )
                require_lake_generation(
                    self._lake_query.latest_generation_id(), generation
                )
                prices = resolution.priced_map
        model = (
            self.get_manual(
                account_id=account_id,
                as_of=as_of,
                recorded_through=recorded_through,
                valuation_prices=prices,
                historical_at=historical_at,
            )
            if kind == "manual"
            else self.get_paper(
                account_id=account_id,
                as_of=as_of,
                recorded_through=recorded_through,
                valuation_prices=prices,
            )
        )
        if valuation_clock is not None:
            return self._annotate_snapshot_valuation(
                model,
                resolution,
                fallback_status="calendar_unknown",
                valuation_date=val_date,
            )
        return model

    def get_manual(
        self,
        *,
        account_id: str,
        as_of: str,
        valuation_prices: Mapping[InstrumentId, Decimal] | None = None,
        recorded_through: datetime | None = None,
        historical_at: datetime | None = None,
    ) -> AccountLedgerReadModel:
        """Read an exact MANUAL ledger without exposing portfolio types to hosts."""
        result = self.get(
            account_id=account_id,
            as_of=as_of,
            valuation_prices=valuation_prices,
            recorded_through=recorded_through,
            historical_at=historical_at,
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
        historical_at: datetime | None = None,
    ) -> ReversalPreviewResult:
        """Read-only dry-run of reversing an event, returning cash & holding diff."""
        if is_consolidated_manual_account_id(account_id):
            raise AppQueryError(
                "ALL_MANUAL is a virtual consolidated read-only view and "
                "cannot reverse events",
                code="CONSOLIDATED_ACCOUNT_READ_ONLY",
                account_id=account_id,
            )
        account = self._journal.get_account(account_id)
        if account is None:
            raise AppNotFoundError(f"account not found: {account_id}")
        if account.kind is not AccountKind.MANUAL:
            raise AppConflictError(f"account is not a MANUAL account: {account_id}")
        target = self._journal.get_event(account_id, reverses_event_id)
        if target is None:
            raise AppNotFoundError(f"event not found: {reverses_event_id}")
        stream = self._journal.list_events(account_id)
        revision = ledger_hash(stream)
        as_of = trade_date
        existing_events = tuple(
            event
            for event in stream
            if event.trade_date <= as_of
            and (historical_at is None or event.recorded_at <= historical_at)
        )
        before_snap = self._rebuilder.rebuild(
            account=account, events=existing_events, as_of=as_of
        )
        if target not in existing_events:
            return ReversalPreviewResult(
                account_id=account_id,
                reverses_event_id=reverses_event_id,
                as_of=as_of,
                ledger_hash=revision,
                can_reverse=False,
                reason=(
                    "target is unavailable at this cutoff"
                    if historical_at is not None
                    else f"reversal trade_date {trade_date} cannot precede "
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
                ledger_hash=revision,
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
            # In working mode a backfill must also leave later entries replayable.
            prefix = tuple(stream) if historical_at is None else existing_events
            after_snap = self._rebuilder.validate_append(
                account, prefix, (preview_event,)
            )
            if len(prefix) != len(existing_events):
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
                ledger_hash=revision,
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
            ledger_hash=revision,
            can_reverse=True,
            reason=None,
            before_cash_available=before_snap.cash.available,
            after_cash_available=after_snap.cash.available,
            cash_delta=after_snap.cash.available - before_snap.cash.available,
            position_deltas=tuple(deltas),
        )
