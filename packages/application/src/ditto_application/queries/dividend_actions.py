"""
Stage S5B account trust queries for Manual and Paper ledgers.

Provides:
- Manual pending two-stage dividend & FIFO dividend tax confirmation cards
- Dual performance summary (``twr_rate`` + ``mwr_xirr_rate``) & 7-term Decimal
  equity conservation identity for Manual and Paper accounts.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import date, timedelta
from decimal import Decimal
from typing import Literal

from ditto_data.lake.dividends import (
    ImplementedDividendRecord,
    load_implemented_statutory_dividends,
)
from ditto_data.lake.query_service import LakeQueryService
from ditto_kernel.identity import InstrumentId
from ditto_kernel.query_clock import QueryClock
from ditto_kernel.reference import ReferenceReaderPort
from ditto_platform.foundation import logger
from ditto_portfolio.account_ledger import (
    AccountDefinition,
    AccountEvent,
    AccountEventJournalPort,
    AccountEventType,
    AccountKind,
    FlowPosition,
)
from ditto_portfolio.account_projection import (
    AccountLedgerRebuilder,
    is_consolidated_manual_account_id,
    resolve_effective_events,
)
from ditto_portfolio.account_returns import (
    ExternalFlow,
    ExternalFlowKind,
    SevenTermEquityConservation,
    ValuationObservation,
    compute_return_series,
    compute_seven_term_equity_conservation,
    compute_xirr_rate,
)
from ditto_portfolio.accounting.dividend_tax import (
    AssetTaxClass,
    ExDateDistributionInput,
    HoldingPeriodBucket,
    StatutoryDividendEvent,
    apply_ex_date_distribution_to_lots,
    compute_fifo_sell_dividend_tax,
)
from ditto_portfolio.accounting.lots import (
    LotLedgerEventInput,
    PositionLot,
    apply_ledger_event_to_lots,
)

from ditto_application.exceptions import AppNotFoundError, AppQueryError

__all__ = [
    "AccountPerformanceSummary",
    "AccountTrustQueryService",
    "PendingCorporateActionItem",
    "PendingCorporateActionKind",
    "to_statutory_dividend_events",
]

type PendingCorporateActionKind = Literal[
    "cash_dividend",
    "stock_distribution",
    "dividend_tax_withholding",
]

_ZERO = Decimal("0")


def to_statutory_dividend_events(
    records: Sequence[ImplementedDividendRecord],
) -> tuple[StatutoryDividendEvent, ...]:
    """Convert lake dividend records into pure Decimal domain dividend events."""
    return tuple(
        StatutoryDividendEvent(
            instrument_id=r.instrument_id,
            asset_class=r.asset_class,
            ex_date=r.ex_date,
            cash_div_per_share_pretax=Decimal(str(r.cash_div_per_share_pretax)),
            bonus_share_ratio=Decimal(str(r.bonus_share_ratio)),
            transfer_share_ratio=Decimal(str(r.transfer_share_ratio)),
        )
        for r in records
    )


@dataclass(frozen=True, slots=True)
class PendingCorporateActionItem:
    """One unbooked Manual dividend, split, or FIFO dividend tax confirmation."""

    action_id: str
    account_id: str
    account_name: str
    action_kind: PendingCorporateActionKind
    instrument_id: int
    ticker: str
    instrument_name: str
    asset_class: AssetTaxClass
    event_date: date
    suggested_event_type: Literal["dividend", "split", "tax"]
    suggested_quantity: Decimal
    suggested_gross_amount: Decimal
    tax_rate: Decimal | None
    holding_period_bucket: HoldingPeriodBucket | None
    taxable_base_cny: Decimal | None
    idempotency_key: str
    explanation: str


@dataclass(frozen=True, slots=True)
class AccountPerformanceSummary:
    """Dual return metrics (TWR + XIRR, 0..1) and exact 7-term equity conservation."""

    account_id: str
    account_kind: str
    start_date: date
    end_date: date
    twr_rate: float | None
    mwr_xirr_rate: float | None
    conservation: SevenTermEquityConservation


@dataclass(frozen=True, slots=True)
class _BookedMarkers:
    dividends: frozenset[tuple[int, str]]
    splits: frozenset[tuple[int, str]]
    taxes: frozenset[tuple[int, str]]


@dataclass(frozen=True, slots=True)
class _DualReturnInputs:
    account: AccountDefinition
    visible: tuple[AccountEvent, ...]
    effective: tuple[AccountEvent, ...]
    raw_closes: Mapping[int, Sequence[tuple[date, Decimal]]]
    start_date: date
    end_date: date
    opening_equity: Decimal
    ending_equity: Decimal


def _load_raw_closes_by_date(
    lake_query: LakeQueryService,
    *,
    instrument_ids: Sequence[int],
    start_date: date,
    end_date: date,
) -> dict[int, list[tuple[date, Decimal]]]:
    """Load PIT-visible raw unadjusted closes across stock, ETF, and CB daily bars."""
    if not instrument_ids:
        return {}
    clock = QueryClock.post_close(end_date)
    series: dict[int, dict[date, Decimal]] = {}
    for ds in ("eq_bar_daily", "etf_bar_daily", "cb_bar_daily"):
        try:
            df = lake_query.query(
                ds,
                clock=clock,
                start_date=start_date,
                end_date=end_date,
                instrument_ids=instrument_ids,
                columns=("instrument_id", "trade_date", "close"),
            )
        except Exception as exc:
            logger.debug(
                "Skipping optional raw close dataset in performance summary",
                dataset=ds,
                error=str(exc),
            )
            continue
        if df.is_empty() or "close" not in df.columns:
            continue
        for row in df.iter_rows(named=True):
            td = row.get("trade_date")
            px = row.get("close")
            iid_raw = row.get("instrument_id")
            if (
                not isinstance(td, date)
                or iid_raw is None
                or not isinstance(px, (int, float))
                or isinstance(px, bool)
                or px <= 0.0
            ):
                continue
            series.setdefault(int(iid_raw), {})[td] = Decimal(f"{px:.4f}")
    return {
        iid: sorted(day_map.items(), key=lambda pair: pair[0])
        for iid, day_map in series.items()
    }


def _latest_price_on_or_before(
    series: Sequence[tuple[date, Decimal]],
    target: date,
) -> Decimal | None:
    found: Decimal | None = None
    for d, px in series:
        if d <= target:
            found = px
        else:
            break
    return found


def _build_price_map(
    raw_closes: Mapping[int, Sequence[tuple[date, Decimal]]],
    target: date,
) -> dict[InstrumentId, Decimal]:
    return {
        InstrumentId(iid): px
        for iid, pts in raw_closes.items()
        if (px := _latest_price_on_or_before(pts, target)) is not None
    }


def _asset_tax_class(raw: str | None) -> AssetTaxClass:
    val = (raw or "stock").strip().lower()
    if val == "etf":
        return "etf"
    if val == "cb":
        return "cb"
    return "stock"


def _accrue_tax_base_without_adding_shares(
    *,
    lots: tuple[PositionLot, ...],
    div: StatutoryDividendEvent,
    asset_cls: AssetTaxClass,
) -> tuple[PositionLot, ...]:
    """Accrue ex-date taxable dividend base without modifying share counts."""
    if asset_cls != "stock":
        return lots
    per_old = div.cash_div_per_share_pretax + div.bonus_share_ratio * Decimal("1.00")
    if per_old <= _ZERO:
        return lots
    return tuple(
        replace(
            lot,
            cum_taxable_div_per_share=lot.cum_taxable_div_per_share + per_old,
        )
        if lot.instrument_id == div.instrument_id
        else lot
        for lot in lots
    )


def _index_booked_markers(
    effective: Sequence[AccountEvent],
) -> tuple[dict[str, list[AccountEvent]], _BookedMarkers]:
    booked_div: set[tuple[int, str]] = set()
    booked_split: set[tuple[int, str]] = set()
    booked_tax: set[tuple[int, str]] = set()
    by_date: dict[str, list[AccountEvent]] = {}
    for ev in effective:
        by_date.setdefault(ev.trade_date, []).append(ev)
        if ev.instrument_id is None:
            continue
        key = (int(ev.instrument_id), ev.trade_date)
        if ev.event_type is AccountEventType.DIVIDEND:
            booked_div.add(key)
        elif ev.event_type is AccountEventType.SPLIT:
            booked_split.add(key)
        elif ev.event_type is AccountEventType.TAX:
            booked_tax.add(key)
    return by_date, _BookedMarkers(
        dividends=frozenset(booked_div),
        splits=frozenset(booked_split),
        taxes=frozenset(booked_tax),
    )


def _process_day_dividends(
    *,
    acct: AccountDefinition,
    lots: tuple[PositionLot, ...],
    day_divs: Sequence[StatutoryDividendEvent],
    d_iso: str,
    markers: _BookedMarkers,
    inst_meta: Mapping[int, object],
    pending: list[PendingCorporateActionItem],
) -> tuple[PositionLot, ...]:
    updated = lots
    for div in day_divs:
        meta = inst_meta.get(div.instrument_id)
        ticker = str(getattr(meta, "ts_code", None) or div.instrument_id)
        name = str(getattr(meta, "name", None) or ticker)
        asset_cls = _asset_tax_class(
            getattr(meta, "asset_class", None) or div.asset_class
        )
        dist = apply_ex_date_distribution_to_lots(
            updated,
            ExDateDistributionInput(
                instrument_id=div.instrument_id,
                asset_class=asset_cls,
                ex_date=div.ex_date,
                cash_div_per_share_pretax=div.cash_div_per_share_pretax,
                bonus_share_ratio=div.bonus_share_ratio,
                transfer_share_ratio=div.transfer_share_ratio,
            ),
        )
        if dist.eligible_shares <= _ZERO:
            continue
        split_booked = (div.instrument_id, d_iso) in markers.splits
        updated = (
            _accrue_tax_base_without_adding_shares(
                lots=updated, div=div, asset_cls=asset_cls
            )
            if split_booked
            else dist.updated_lots
        )
        if (
            dist.pretax_cash_dividend_cny > _ZERO
            and (div.instrument_id, d_iso) not in markers.dividends
        ):
            idem = f"manual-ca:div:{acct.account_id}:{div.instrument_id}:{d_iso}"
            pending.append(
                PendingCorporateActionItem(
                    action_id=idem,
                    account_id=acct.account_id,
                    account_name=acct.name,
                    action_kind="cash_dividend",
                    instrument_id=div.instrument_id,
                    ticker=ticker,
                    instrument_name=name,
                    asset_class=asset_cls,
                    event_date=div.ex_date,
                    suggested_event_type="dividend",
                    suggested_quantity=_ZERO,
                    suggested_gross_amount=dist.pretax_cash_dividend_cny,
                    tax_rate=None,
                    holding_period_bucket=None,
                    taxable_base_cny=dist.taxable_base_accrued_cny,
                    idempotency_key=idem,
                    explanation=(
                        f"除权日 {d_iso} 100% 税前派息入账 "
                        f"({int(dist.eligible_shares)} 股 x "
                        f"{div.cash_div_per_share_pretax} 元/股)"
                    ),
                )
            )
        if dist.total_new_shares_credited > 0 and not split_booked:
            idem = f"manual-ca:split:{acct.account_id}:{div.instrument_id}:{d_iso}"
            pending.append(
                PendingCorporateActionItem(
                    action_id=idem,
                    account_id=acct.account_id,
                    account_name=acct.name,
                    action_kind="stock_distribution",
                    instrument_id=div.instrument_id,
                    ticker=ticker,
                    instrument_name=name,
                    asset_class=asset_cls,
                    event_date=div.ex_date,
                    suggested_event_type="split",
                    suggested_quantity=Decimal(dist.total_new_shares_credited),
                    suggested_gross_amount=_ZERO,
                    tax_rate=None,
                    holding_period_bucket=None,
                    taxable_base_cny=dist.taxable_base_accrued_cny,
                    idempotency_key=idem,
                    explanation=(
                        f"除权日 {d_iso} 送转新增 {dist.total_new_shares_credited} 股 "
                        f"(送股 {dist.bonus_shares_credited} 股, "
                        f"转增 {dist.transfer_shares_credited} 股)"
                    ),
                )
            )
    return updated


def _process_day_events(
    *,
    acct: AccountDefinition,
    lots: tuple[PositionLot, ...],
    day_events: Sequence[AccountEvent],
    d_iso: str,
    markers: _BookedMarkers,
    inst_meta: Mapping[int, object],
    pending: list[PendingCorporateActionItem],
) -> tuple[PositionLot, ...]:
    updated = lots
    for ev in day_events:
        if ev.instrument_id is None:
            continue
        iid = int(ev.instrument_id)
        meta = inst_meta.get(iid)
        ticker = ev.ts_code or str(getattr(meta, "ts_code", None) or iid)
        name = str(getattr(meta, "name", None) or ticker)
        asset_cls = _asset_tax_class(getattr(meta, "asset_class", None))
        if ev.event_type is AccountEventType.SELL and ev.quantity > _ZERO:
            try:
                tax_res = compute_fifo_sell_dividend_tax(
                    updated,
                    instrument_id=iid,
                    asset_class=asset_cls,
                    shares_to_sell=ev.quantity,
                    sell_date=date.fromisoformat(d_iso),
                )
            except ValueError:
                continue
            updated = tax_res.remaining_lots
            if tax_res.total_tax_cny > _ZERO and (iid, d_iso) not in markers.taxes:
                top_slice = max(tax_res.slices, key=lambda s: s.tax_cny)
                idem = f"manual-ca:divtax:{acct.account_id}:{iid}:{d_iso}:{ev.event_id}"
                pending.append(
                    PendingCorporateActionItem(
                        action_id=idem,
                        account_id=acct.account_id,
                        account_name=acct.name,
                        action_kind="dividend_tax_withholding",
                        instrument_id=iid,
                        ticker=ticker,
                        instrument_name=name,
                        asset_class=asset_cls,
                        event_date=date.fromisoformat(d_iso),
                        suggested_event_type="tax",
                        suggested_quantity=_ZERO,
                        suggested_gross_amount=tax_res.total_tax_cny,
                        tax_rate=top_slice.tax_rate,
                        holding_period_bucket=top_slice.holding_bucket,
                        taxable_base_cny=tax_res.total_taxable_dividend_base_cny,
                        idempotency_key=idem,
                        explanation=(
                            f"卖出 {int(ev.quantity)} 股触发财税[2015]101号 "
                            f"FIFO 红利税补扣 (应税基数 "
                            f"{tax_res.total_taxable_dividend_base_cny} 元)"
                        ),
                    )
                )
        else:
            updated = apply_ledger_event_to_lots(
                updated,
                LotLedgerEventInput(
                    event_id=ev.event_id,
                    event_type=ev.event_type.value,
                    instrument_id=iid,
                    ticker=ticker,
                    trade_date=date.fromisoformat(ev.trade_date),
                    quantity=ev.quantity,
                    gross_amount=ev.gross_amount,
                    fees=ev.fees,
                    tax=ev.tax,
                ),
            )
    return updated


def _build_xirr_schedule(inputs: _DualReturnInputs) -> float | None:
    prior_day = inputs.start_date - timedelta(days=1)
    s_iso = inputs.start_date.isoformat()
    e_iso = inputs.end_date.isoformat()
    flows: list[tuple[date, Decimal]] = []
    if inputs.opening_equity > _ZERO:
        flows.append((prior_day, -inputs.opening_equity))
    for ev in inputs.effective:
        if not (s_iso <= ev.trade_date <= e_iso):
            continue
        ev_d = date.fromisoformat(ev.trade_date)
        if ev.event_type in {
            AccountEventType.OPENING_CASH,
            AccountEventType.DEPOSIT,
            AccountEventType.WITHDRAWAL,
        }:
            flows.append((ev_d, -ev.net_cash))
        elif ev.event_type in {
            AccountEventType.OPENING_POSITION,
            AccountEventType.TRANSFER_IN,
        }:
            flows.append((ev_d, -ev.gross_amount))
        elif ev.event_type is AccountEventType.TRANSFER_OUT:
            flows.append((ev_d, ev.gross_amount))
    if inputs.ending_equity > _ZERO:
        flows.append((inputs.end_date, inputs.ending_equity))
    xirr_dec = compute_xirr_rate(flows)
    return float(xirr_dec) if xirr_dec is not None else None


def _extract_twr_flows(
    effective: Sequence[AccountEvent],
    *,
    s_iso: str,
    e_iso: str,
) -> tuple[tuple[ExternalFlow, ...], bool]:
    flows: list[ExternalFlow] = []
    has_transfer = False
    for ev in effective:
        if not (s_iso <= ev.trade_date <= e_iso):
            continue
        if ev.event_type in {
            AccountEventType.OPENING_CASH,
            AccountEventType.DEPOSIT,
            AccountEventType.WITHDRAWAL,
        }:
            pos = (
                ev.flow_position
                if ev.flow_position is not None
                else (
                    FlowPosition.START_OF_DAY
                    if ev.event_type is AccountEventType.OPENING_CASH
                    else FlowPosition.END_OF_DAY
                )
            )
            flows.append(
                ExternalFlow(
                    on_date=ev.trade_date,
                    amount=ev.net_cash,
                    kind=ExternalFlowKind.CASH,
                    position=pos,
                )
            )
        elif ev.event_type in {
            AccountEventType.OPENING_POSITION,
            AccountEventType.TRANSFER_IN,
            AccountEventType.TRANSFER_OUT,
        }:
            has_transfer = True
    return tuple(flows), has_transfer


class AccountTrustQueryService:
    """Read-only service for Manual pending CA/tax cards and dual-return summaries."""

    def __init__(
        self,
        *,
        journal: AccountEventJournalPort,
        lake_query: LakeQueryService,
        reference_store: ReferenceReaderPort,
        rebuilder: AccountLedgerRebuilder | None = None,
    ) -> None:
        self._journal = journal
        self._lake_query = lake_query
        self._reference_store = reference_store
        self._rebuilder = rebuilder or AccountLedgerRebuilder()

    def list_pending_corporate_actions(
        self,
        *,
        account_id: str | None,
        as_of_date: date,
    ) -> tuple[PendingCorporateActionItem, ...]:
        """
        Detect unbooked ex-date dividends/splits and sell-date FIFO dividend taxes.

        Scans one Manual account or all Manual accounts when ``account_id`` is
        ``None`` or ``ALL_MANUAL``. Strictly PIT-bound to ``POST_CLOSE(as_of_date)``.
        """
        accounts: list[AccountDefinition] = []
        if account_id is None or is_consolidated_manual_account_id(account_id):
            accounts = [
                a for a in self._journal.list_accounts() if a.kind is AccountKind.MANUAL
            ]
        else:
            acct = self._journal.get_account(account_id)
            if acct is None:
                raise AppNotFoundError(f"account not found: {account_id}")
            if acct.kind is not AccountKind.MANUAL:
                return ()
            accounts = [acct]

        if not accounts:
            return ()

        inst_meta = {
            row.instrument_id: row for row in self._reference_store.list_instruments()
        }
        items: list[PendingCorporateActionItem] = []
        for acct in accounts:
            items.extend(
                self._scan_manual_account_pending(
                    acct,
                    as_of_date=as_of_date,
                    inst_meta=inst_meta,
                )
            )
        items.sort(key=lambda item: (item.event_date, item.account_id, item.action_id))
        return tuple(items)

    def _scan_manual_account_pending(
        self,
        acct: AccountDefinition,
        *,
        as_of_date: date,
        inst_meta: Mapping[int, object],
    ) -> list[PendingCorporateActionItem]:
        raw_events = tuple(
            ev
            for ev in self._journal.list_events(acct.account_id)
            if ev.trade_date <= as_of_date.isoformat()
        )
        effective = resolve_effective_events(raw_events)
        touched_iids = sorted(
            {int(ev.instrument_id) for ev in effective if ev.instrument_id is not None}
        )
        if not touched_iids:
            return []

        div_records = load_implemented_statutory_dividends(
            self._lake_query,
            clock=QueryClock.post_close(as_of_date),
            reference_store=self._reference_store,
            instrument_ids=touched_iids,
        )
        divs_by_date: dict[str, list[StatutoryDividendEvent]] = {}
        for div in to_statutory_dividend_events(div_records):
            if div.ex_date <= as_of_date:
                divs_by_date.setdefault(div.ex_date.isoformat(), []).append(div)

        events_by_date, markers = _index_booked_markers(effective)
        lots: tuple[PositionLot, ...] = ()
        pending: list[PendingCorporateActionItem] = []
        for d_iso in sorted(set(events_by_date) | set(divs_by_date)):
            lots = _process_day_dividends(
                acct=acct,
                lots=lots,
                day_divs=divs_by_date.get(d_iso, ()),
                d_iso=d_iso,
                markers=markers,
                inst_meta=inst_meta,
                pending=pending,
            )
            lots = _process_day_events(
                acct=acct,
                lots=lots,
                day_events=events_by_date.get(d_iso, ()),
                d_iso=d_iso,
                markers=markers,
                inst_meta=inst_meta,
                pending=pending,
            )
        return pending

    def get_performance_summary(
        self,
        *,
        account_id: str,
        start_date: date | None = None,
        end_date: date,
    ) -> AccountPerformanceSummary:
        """
        Compute ``twr_rate``, ``mwr_xirr_rate`` (0..1) and exact 7-term conservation.

        Supports both ``MANUAL`` and ``PAPER`` accounts. When ``start_date`` is
        omitted, spans from the account's earliest visible event date to ``end_date``.
        """
        acct = self._journal.get_account(account_id)
        if acct is None:
            raise AppNotFoundError(f"account not found: {account_id}")

        all_events = tuple(self._journal.list_events(account_id))
        visible = tuple(
            ev for ev in all_events if ev.trade_date <= end_date.isoformat()
        )
        effective = resolve_effective_events(visible)
        if start_date is None:
            eff_start = (
                date.fromisoformat(min(ev.trade_date for ev in effective))
                if effective
                else end_date
            )
        else:
            eff_start = start_date
        if eff_start > end_date:
            raise AppQueryError(
                "start_date must be <= end_date",
                code="ACCOUNT_RANGE_INVALID",
                account_id=account_id,
            )

        prior_day = eff_start - timedelta(days=1)
        held_iids = sorted(
            {int(ev.instrument_id) for ev in effective if ev.instrument_id is not None}
        )
        raw_closes = _load_raw_closes_by_date(
            self._lake_query,
            instrument_ids=held_iids,
            start_date=prior_day - timedelta(days=15),
            end_date=end_date,
        )
        conservation = compute_seven_term_equity_conservation(
            account=acct,
            events=visible,
            opening_as_of=prior_day.isoformat(),
            ending_as_of=end_date.isoformat(),
            opening_prices=_build_price_map(raw_closes, prior_day),
            ending_prices=_build_price_map(raw_closes, end_date),
            rebuilder=self._rebuilder,
        )
        twr_rate, mwr_xirr_rate = self._compute_dual_returns(
            _DualReturnInputs(
                account=acct,
                visible=visible,
                effective=effective,
                raw_closes=raw_closes,
                start_date=eff_start,
                end_date=end_date,
                opening_equity=conservation.opening_equity,
                ending_equity=conservation.ending_equity,
            )
        )
        return AccountPerformanceSummary(
            account_id=acct.account_id,
            account_kind=acct.kind.value,
            start_date=eff_start,
            end_date=end_date,
            twr_rate=twr_rate,
            mwr_xirr_rate=mwr_xirr_rate,
            conservation=conservation,
        )

    def _compute_dual_returns(
        self,
        inputs: _DualReturnInputs,
    ) -> tuple[float | None, float | None]:
        if not inputs.effective:
            return None, None
        mwr_xirr_rate = _build_xirr_schedule(inputs)
        s_iso = inputs.start_date.isoformat()
        e_iso = inputs.end_date.isoformat()
        flows, has_transfer = _extract_twr_flows(
            inputs.effective, s_iso=s_iso, e_iso=e_iso
        )
        if has_transfer:
            return None, mwr_xirr_rate

        prior_day = inputs.start_date - timedelta(days=1)
        cal_days = self._reference_store.list_trading_days(
            inputs.start_date, inputs.end_date
        )
        ev_days = {
            date.fromisoformat(ev.trade_date)
            for ev in inputs.effective
            if s_iso <= ev.trade_date <= e_iso
        }
        obs_days = sorted({prior_day, *cal_days, *ev_days, inputs.end_date})
        valuations = tuple(
            ValuationObservation(
                on_date=d.isoformat(),
                total_value=self._rebuilder.rebuild(
                    account=inputs.account,
                    events=inputs.visible,
                    as_of=d.isoformat(),
                    valuation_prices=_build_price_map(inputs.raw_closes, d),
                ).total_value,
            )
            for d in obs_days
        )
        series = compute_return_series(observations=valuations, flows=flows)
        valid_segs = [s for s in series.segments if s.linked_return is not None]
        if len(valid_segs) == 1 and valid_segs[0].linked_return is not None:
            return float(valid_segs[0].linked_return), mwr_xirr_rate
        if inputs.opening_equity > _ZERO and not flows:
            simple = float(
                (inputs.ending_equity - inputs.opening_equity) / inputs.opening_equity
            )
            return simple, mwr_xirr_rate
        return None, mwr_xirr_rate
