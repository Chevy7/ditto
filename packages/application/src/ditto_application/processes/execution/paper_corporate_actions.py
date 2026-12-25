"""
Two-stage statutory corporate-action & FIFO dividend-tax booker for Paper.

Encapsulates:
- Stage 1 (ex-date): PIT-visible 100% pretax cash dividends + bonus/transfer share
  splits booked idempotently to the Paper account event journal;
- Stage 2 (SELL fill): A-share tiered holding-period FIFO dividend withholding tax
  (<= 30d 20%, 31d..365d 10%, > 365d 0%) and crash-safe session reconciliation.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from hashlib import sha256

from ditto_data.lake.dividends import (
    ImplementedDividendRecord,
    load_implemented_statutory_dividends,
)
from ditto_data.lake.query_service import LakeQueryService
from ditto_execution.paper.session import PaperSessionStorePort
from ditto_kernel.identity import InstrumentId
from ditto_kernel.query_clock import QueryClock
from ditto_kernel.reference import InstrumentMasterRow, ReferenceReaderPort
from ditto_platform.foundation import logger
from ditto_portfolio.account_ledger import (
    AccountDefinition,
    AccountEvent,
    AccountEventDraft,
    AccountEventJournalPort,
    AccountEventSource,
    AccountEventType,
    AccountKind,
    create_account_event,
)
from ditto_portfolio.account_projection import AccountLedgerRebuilder
from ditto_portfolio.accounting.dividend_tax import (
    AssetTaxClass,
    ExDateDistributionInput,
    StatutoryDividendEvent,
    apply_ex_date_distribution_to_lots,
    compute_fifo_sell_dividend_tax,
    replay_account_lots_with_dividends,
)

__all__ = ["PaperCorporateActionsBooker"]


class PaperCorporateActionsBooker:
    """Idempotent two-stage ex-date dividend & FIFO sell-tax booker for Paper."""

    def __init__(
        self,
        *,
        reference_store: ReferenceReaderPort,
        paper_store: PaperSessionStorePort,
        account_journal: AccountEventJournalPort,
        lake_query: LakeQueryService,
        clock_fn: Callable[[], datetime] | None = None,
    ) -> None:
        self._reference_store = reference_store
        self._paper_store = paper_store
        self._account_journal = account_journal
        self._lake_query = lake_query
        self._clock_fn = clock_fn if clock_fn is not None else lambda: datetime.now(UTC)
        self._rebuilder = AccountLedgerRebuilder()

    def sync_corporate_actions(
        self,
        *,
        account_id: str,
        trade_date: date,
    ) -> int:
        """
        Book PIT-visible ex-date dividends and bonus/transfer shares for Paper.

        Catches up any missed ex-dates chronologically up to ``trade_date`` so
        workstation sleep never causes unadjusted-close drawdown cliffs.
        """
        account = self._account_journal.get_account(account_id)
        if account is None or account.kind is not AccountKind.PAPER:
            return 0
        raw_events = tuple(self._account_journal.list_events(account_id))
        visible = tuple(
            ev for ev in raw_events if ev.trade_date <= trade_date.isoformat()
        )
        touched_iids = sorted(
            {int(ev.instrument_id) for ev in visible if ev.instrument_id is not None}
        )
        if not touched_iids:
            return 0
        min_ev_date = date.fromisoformat(min(ev.trade_date for ev in visible))
        div_records = load_implemented_statutory_dividends(
            self._lake_query,
            clock=QueryClock.post_close(trade_date),
            reference_store=self._reference_store,
            instrument_ids=touched_iids,
        )
        due_records = [
            rec for rec in div_records if min_ev_date < rec.ex_date <= trade_date
        ]
        if not due_records:
            return 0

        inst_meta = {
            row.instrument_id: row for row in self._reference_store.list_instruments()
        }
        booked_count = 0
        for rec in due_records:
            booked_count += self._book_ex_date_record_for_paper(
                account=account,
                rec=rec,
                inst_meta=inst_meta,
            )
        return booked_count

    def reconcile_session_sell_dividend_taxes(
        self,
        *,
        account: AccountDefinition,
        session_id: str,
        clock: QueryClock,
        inst_meta: Mapping[int, InstrumentMasterRow],
    ) -> None:
        """Idempotently recover missing Stage-2 FIFO tax for filled session SELLs."""
        d_iso = clock.as_of_date.isoformat()
        for rec in self._paper_store.list_executions(session_id):
            fill = rec.result.fill
            if fill is None or str(fill.direction).lower() != "sell":
                continue
            iid = int(fill.instrument_id)
            tax_idem = f"paper-ca:divtax:{session_id}:{iid}:{d_iso}"
            if (
                self._account_journal.find_by_idempotency_key(
                    account.account_id, tax_idem
                )
                is not None
            ):
                continue
            all_evs = tuple(self._account_journal.list_events(account.account_id))
            pre_sell_evs = tuple(
                ev
                for ev in all_evs
                if not (
                    (rec.ledger_event_id and ev.event_id == rec.ledger_event_id)
                    or (
                        ev.trade_date == d_iso
                        and ev.instrument_id is not None
                        and int(ev.instrument_id) == iid
                        and ev.event_type is AccountEventType.SELL
                    )
                )
            )
            if fill.quantity > 0:
                self.book_sell_dividend_tax(
                    account=account,
                    session_id=session_id,
                    instrument_id=iid,
                    sold_quantity=fill.quantity,
                    clock=clock,
                    pre_sell_events=pre_sell_evs,
                    inst_meta=inst_meta,
                )

    def book_sell_dividend_tax(
        self,
        *,
        account: AccountDefinition,
        session_id: str,
        instrument_id: int,
        sold_quantity: int,
        clock: QueryClock,
        pre_sell_events: tuple[AccountEvent, ...],
        inst_meta: Mapping[int, InstrumentMasterRow],
    ) -> Decimal:
        """Stage-2 FIFO dividend tax withholding on Paper stock SELL fills."""
        trade_date = clock.as_of_date
        meta = inst_meta.get(instrument_id)
        raw_cls = (meta.asset_class if meta is not None else "stock").lower()
        if raw_cls != "stock" or sold_quantity <= 0:
            return Decimal("0.00")
        d_iso = trade_date.isoformat()
        tax_idem = f"paper-ca:divtax:{session_id}:{instrument_id}:{d_iso}"
        if (
            self._account_journal.find_by_idempotency_key(account.account_id, tax_idem)
            is not None
        ):
            return Decimal("0.00")
        div_records = load_implemented_statutory_dividends(
            self._lake_query,
            clock=clock,
            reference_store=self._reference_store,
            instrument_ids=[instrument_id],
        )
        stat_divs = tuple(
            StatutoryDividendEvent(
                instrument_id=r.instrument_id,
                asset_class=r.asset_class,
                ex_date=r.ex_date,
                cash_div_per_share_pretax=Decimal(str(r.cash_div_per_share_pretax)),
                bonus_share_ratio=Decimal(str(r.bonus_share_ratio)),
                transfer_share_ratio=Decimal(str(r.transfer_share_ratio)),
                par_value_cny=Decimal(str(r.par_value)),
            )
            for r in div_records
        )
        lots_before_sell = replay_account_lots_with_dividends(
            pre_sell_events,
            as_of=trade_date,
            dividend_events=stat_divs,
            asset_class_by_iid={instrument_id: "stock"},
            ticker_by_iid={iid: m.vendor_code for iid, m in inst_meta.items()},
        )
        try:
            tax_res = compute_fifo_sell_dividend_tax(
                lots_before_sell,
                instrument_id=instrument_id,
                asset_class="stock",
                shares_to_sell=Decimal(sold_quantity),
                sell_date=trade_date,
            )
        except ValueError:
            return Decimal("0.00")
        if tax_res.total_tax_cny <= Decimal("0.00"):
            return Decimal("0.00")
        current_events = tuple(self._account_journal.list_events(account.account_id))
        current_snap = self._rebuilder.rebuild(
            account=account,
            events=current_events,
            as_of=d_iso,
        )
        payable_tax = min(tax_res.total_tax_cny, current_snap.cash.available)
        if payable_tax <= Decimal("0.00"):
            logger.warning(
                "Skipped Paper FIFO dividend tax due to zero available cash",
                event="paper_dividend_tax_cash_shortfall",
                account_id=account.account_id,
                instrument_id=instrument_id,
                computed_tax=str(tax_res.total_tax_cny),
                available_cash=str(current_snap.cash.available),
            )
            return Decimal("0.00")
        if payable_tax < tax_res.total_tax_cny:
            logger.warning(
                "Capped Paper FIFO dividend tax to available cash",
                event="paper_dividend_tax_capped_to_cash",
                account_id=account.account_id,
                instrument_id=instrument_id,
                computed_tax=str(tax_res.total_tax_cny),
                booked_tax=str(payable_tax),
            )
        ticker = meta.vendor_code if meta is not None else str(instrument_id)
        ev = create_account_event(
            account=account,
            draft=AccountEventDraft(
                event_type=AccountEventType.TAX,
                event_id=f"ca-tax:{sha256(tax_idem.encode()).hexdigest()[:16]}",
                trade_date=d_iso,
                settlement_date=d_iso,
                recorded_at=self._clock_fn(),
                idempotency_key=tax_idem,
                actor="paper_auto_follow",
                source=AccountEventSource.PAPER_ENGINE,
                instrument_id=InstrumentId(instrument_id),
                ticker=ticker,
                gross_amount=payable_tax,
                note=(
                    f"FIFO dividend withholding tax on {sold_quantity} sh sell "
                    f"(base={tax_res.total_taxable_dividend_base_cny})"
                ),
            ),
        )
        self._account_journal.append(ev)
        return payable_tax

    def _append_paper_ca_if_absent(
        self,
        *,
        account: AccountDefinition,
        draft: AccountEventDraft,
    ) -> int:
        if (
            self._account_journal.find_by_idempotency_key(
                account.account_id, draft.idempotency_key
            )
            is not None
        ):
            return 0
        self._account_journal.append(create_account_event(account=account, draft=draft))
        return 1

    def _book_ex_date_record_for_paper(
        self,
        *,
        account: AccountDefinition,
        rec: ImplementedDividendRecord,
        inst_meta: Mapping[int, InstrumentMasterRow],
    ) -> int:
        rec_iid = rec.instrument_id
        ex_date = rec.ex_date
        cash_div = rec.cash_div_per_share_pretax
        bonus_ratio = rec.bonus_share_ratio
        transfer_ratio = rec.transfer_share_ratio
        raw_events = tuple(self._account_journal.list_events(account.account_id))
        prior_day = ex_date - timedelta(days=1)
        prior_events = tuple(
            ev for ev in raw_events if ev.trade_date <= prior_day.isoformat()
        )
        if not prior_events:
            return 0
        prior_lots = replay_account_lots_with_dividends(
            prior_events,
            as_of=prior_day,
            ticker_by_iid={iid: m.vendor_code for iid, m in inst_meta.items()},
        )
        meta = inst_meta.get(rec_iid)
        raw_cls = (meta.asset_class if meta is not None else rec.asset_class).lower()
        asset_cls: AssetTaxClass = (
            "etf" if raw_cls == "etf" else "cb" if raw_cls == "cb" else "stock"
        )
        dist = apply_ex_date_distribution_to_lots(
            prior_lots,
            ExDateDistributionInput(
                instrument_id=rec_iid,
                asset_class=asset_cls,
                ex_date=ex_date,
                cash_div_per_share_pretax=Decimal(str(cash_div)),
                bonus_share_ratio=Decimal(str(bonus_ratio)),
                transfer_share_ratio=Decimal(str(transfer_ratio)),
                par_value_cny=Decimal(
                    str(meta.par_value if meta is not None else rec.par_value)
                ),
            ),
        )
        if dist.eligible_shares <= Decimal("0"):
            return 0
        now = self._clock_fn()
        d_iso = ex_date.isoformat()
        ticker = meta.vendor_code if meta is not None else str(rec_iid)
        booked = 0
        if dist.pretax_cash_dividend_cny > Decimal("0.00"):
            div_idem = f"paper-ca:div:{account.account_id}:{rec_iid}:{d_iso}"
            div_note = (
                f"Ex-date 100% pretax dividend ({int(dist.eligible_shares)} "
                f"sh x {cash_div})"
            )
            booked += self._append_paper_ca_if_absent(
                account=account,
                draft=AccountEventDraft(
                    event_type=AccountEventType.DIVIDEND,
                    event_id=f"ca-div:{sha256(div_idem.encode()).hexdigest()[:16]}",
                    trade_date=d_iso,
                    settlement_date=d_iso,
                    recorded_at=now,
                    idempotency_key=div_idem,
                    actor="paper_auto_follow",
                    source=AccountEventSource.PAPER_ENGINE,
                    instrument_id=InstrumentId(rec_iid),
                    ticker=ticker,
                    gross_amount=dist.pretax_cash_dividend_cny,
                    note=div_note,
                ),
            )
        if dist.total_new_shares_credited > 0:
            split_idem = f"paper-ca:split:{account.account_id}:{rec_iid}:{d_iso}"
            split_note = (
                f"Ex-date shares +{dist.total_new_shares_credited} "
                f"(bonus={dist.bonus_shares_credited}, "
                f"transfer={dist.transfer_shares_credited})"
            )
            booked += self._append_paper_ca_if_absent(
                account=account,
                draft=AccountEventDraft(
                    event_type=AccountEventType.SPLIT,
                    event_id=f"ca-spl:{sha256(split_idem.encode()).hexdigest()[:16]}",
                    trade_date=d_iso,
                    settlement_date=d_iso,
                    recorded_at=now,
                    idempotency_key=split_idem,
                    actor="paper_auto_follow",
                    source=AccountEventSource.PAPER_ENGINE,
                    instrument_id=InstrumentId(rec_iid),
                    ticker=ticker,
                    quantity=Decimal(dist.total_new_shares_credited),
                    note=split_note,
                ),
            )
        return booked
