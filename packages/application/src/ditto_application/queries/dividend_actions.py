"""
Stage S5B account trust queries for Manual and Paper ledgers.

Provides:
- Manual pending two-stage dividend & FIFO dividend tax confirmation cards
- Dual performance summary (``twr_rate`` + ``mwr_xirr_rate``) & 7-term Decimal
  equity conservation identity for Manual, Paper, and ``ALL_MANUAL`` accounts.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Literal

from ditto_data.lake.dividends import (
    ImplementedDividendRecord,
    load_implemented_statutory_dividends,
)
from ditto_data.lake.query_service import LakeQueryService
from ditto_kernel.identity import InstrumentId
from ditto_kernel.query_clock import QueryClock
from ditto_kernel.reference import InstrumentMasterRow, ReferenceReaderPort
from ditto_platform.foundation import logger
from ditto_portfolio.account_ledger import (
    DIVIDEND_TAX_IDEMPOTENCY_PREFIX,
    AccountDefinition,
    AccountEvent,
    AccountEventJournalPort,
    AccountEventType,
    AccountKind,
    FlowPosition,
    ledger_hash,
)
from ditto_portfolio.account_projection import (
    CONSOLIDATED_MANUAL_ACCOUNT_ID,
    CONSOLIDATED_MANUAL_ACCOUNT_NAME,
    AccountLedgerRebuilder,
    PortfolioSnapshot,
    consolidate_ledger_hash,
    consolidate_portfolio_snapshots,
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
    FifoSellDividendTaxResult,
    HoldingPeriodBucket,
    StatutoryDividendEvent,
    apply_ex_date_distribution_to_lots,
    compute_fifo_sell_dividend_tax,
    holding_period_bucket,
)
from ditto_portfolio.accounting.lots import (
    LotLedgerEventInput,
    PositionLot,
    apply_ledger_event_to_lots,
)

from ditto_application.contracts.lake_generation import require_lake_generation
from ditto_application.exceptions import AppNotFoundError, AppQueryError

__all__ = [
    "AccountPerformanceSummary",
    "AccountTrustQueryService",
    "PendingCorporateActionItem",
    "PendingCorporateActionKind",
    "compute_period_xirr_rate",
    "to_statutory_dividend_events",
]

type PendingCorporateActionKind = Literal[
    "cash_dividend",
    "stock_distribution",
    "dividend_tax_withholding",
    "dividend_tax_manual_verify",
]

_ZERO = Decimal("0")


def _effective_type(ev: AccountEvent) -> AccountEventType:
    return ev.replacement_event_type or ev.event_type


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
            par_value_cny=Decimal(str(r.par_value)),
        )
        for r in records
    )


def compute_period_xirr_rate(
    *,
    effective_events: Sequence[AccountEvent],
    start_date: date,
    end_date: date,
    opening_equity: Decimal,
    ending_equity: Decimal,
) -> float | None:
    """Compute annualized MWR/XIRR (0..1) over ``[start_date, end_date]``."""
    prior_day = start_date - timedelta(days=1)
    s_iso = start_date.isoformat()
    e_iso = end_date.isoformat()
    flows: list[tuple[date, Decimal]] = []
    if opening_equity > _ZERO:
        flows.append((prior_day, -opening_equity))
    for ev in effective_events:
        if not (s_iso <= ev.trade_date <= e_iso):
            continue
        ev_d = date.fromisoformat(ev.trade_date)
        et = _effective_type(ev)
        if et in {
            AccountEventType.OPENING_CASH,
            AccountEventType.DEPOSIT,
            AccountEventType.WITHDRAWAL,
        }:
            flows.append((ev_d, -ev.net_cash))
        elif et in {AccountEventType.OPENING_POSITION, AccountEventType.TRANSFER_IN}:
            flows.append((ev_d, -ev.gross_amount))
        elif et is AccountEventType.TRANSFER_OUT:
            flows.append((ev_d, ev.gross_amount))
    if ending_equity > _ZERO:
        flows.append((end_date, ending_equity))
    xirr_dec = compute_xirr_rate(flows)
    return float(xirr_dec) if xirr_dec is not None else None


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
    ledger_hash: str | None = None


@dataclass(frozen=True, slots=True)
class AccountPerformanceSummary:
    """Dual return metrics (TWR + XIRR, 0..1) and exact 7-term equity conservation."""

    account_id: str
    account_kind: str
    start_date: date
    end_date: date
    valuation_end_date: date
    data_generation: int
    ledger_hash: str
    twr_rate: float | None
    mwr_xirr_rate: float | None
    conservation: SevenTermEquityConservation


@dataclass(slots=True)
class _BookedMarkers:
    dividends: frozenset[tuple[int, str]]
    splits: frozenset[tuple[int, str]]
    tax_idems: frozenset[str]
    unlinked_tax_counts: Counter[tuple[int, str]]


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
    rebuilder: AccountLedgerRebuilder


class _ConsolidatedManualRebuilder(AccountLedgerRebuilder):
    """Replay events across multiple Manual accounts and consolidate snapshots."""

    def __init__(
        self,
        *,
        inner: AccountLedgerRebuilder,
        accounts: Mapping[str, AccountDefinition],
    ) -> None:
        super().__init__()
        self._inner = inner
        self._accounts = accounts

    def rebuild(
        self,
        *,
        account: AccountDefinition,
        events: Iterable[AccountEvent],
        as_of: str,
        valuation_prices: Mapping[InstrumentId, Decimal] | None = None,
    ) -> PortfolioSnapshot:
        del account
        by_acct: dict[str, list[AccountEvent]] = {
            acct_id: [] for acct_id in self._accounts
        }
        for ev in events:
            if ev.account_id in by_acct:
                by_acct[ev.account_id].append(ev)
        snaps = [
            self._inner.rebuild(
                account=acct,
                events=by_acct[acct_id],
                as_of=as_of,
                valuation_prices=valuation_prices,
            )
            for acct_id, acct in sorted(self._accounts.items())
        ]
        return consolidate_portfolio_snapshots(snaps, as_of=as_of)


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
        except FileNotFoundError as exc:
            logger.debug(
                "Skipping uninitialized raw close dataset in performance summary",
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
    per_old = div.cash_div_per_share_pretax + div.bonus_share_ratio * div.par_value_cny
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


def _booking_keys(
    stream: Sequence[AccountEvent],
) -> tuple[dict[str, str], dict[str, str]]:
    """
    Map rebookings to their action, and pending actions to their next unused key.

    Old receipts must remain replayable after reversal. Follow the append order
    so a second reversal of the same action gets another bounded, stable key.
    """
    originals: dict[str, str] = {}
    next_key: dict[str, str] = {}
    for event in stream:
        key = event.idempotency_key
        if not key.startswith("manual-ca:"):
            continue
        action = originals.get(key, key)
        successor = f"manual-ca:rebook:{event.event_hash}"
        originals[successor] = action
        next_key[action] = successor
    return originals, next_key


def _index_booked_markers(
    effective: Sequence[AccountEvent],
    originals: Mapping[str, str],
) -> tuple[dict[str, list[AccountEvent]], _BookedMarkers]:
    booked_div: set[tuple[int, str]] = set()
    booked_split: set[tuple[int, str]] = set()
    tax_idems: set[str] = set()
    unlinked_tax_counts: Counter[tuple[int, str]] = Counter()
    by_date: dict[str, list[AccountEvent]] = {}
    for ev in effective:
        by_date.setdefault(ev.trade_date, []).append(ev)
        if ev.instrument_id is None:
            continue
        key = (int(ev.instrument_id), ev.trade_date)
        et = _effective_type(ev)
        if et is AccountEventType.DIVIDEND:
            booked_div.add(key)
        elif et is AccountEventType.SPLIT:
            booked_split.add(key)
        elif et is AccountEventType.TAX:
            action = originals.get(ev.idempotency_key, ev.idempotency_key)
            if action.startswith(DIVIDEND_TAX_IDEMPOTENCY_PREFIX):
                tax_idems.add(action)
            else:
                unlinked_tax_counts[key] += 1
    return by_date, _BookedMarkers(
        dividends=frozenset(booked_div),
        splits=frozenset(booked_split),
        tax_idems=frozenset(tax_idems),
        unlinked_tax_counts=unlinked_tax_counts,
    )


def _day_event_sort_key(ev: AccountEvent) -> int:
    """Apply ex-date open SPLIT/MERGE before same-day BUY/SELL."""
    et = _effective_type(ev)
    if et in {AccountEventType.SPLIT, AccountEventType.MERGE}:
        return 0
    if et in {
        AccountEventType.OPENING_POSITION,
        AccountEventType.TRANSFER_IN,
        AccountEventType.BUY,
    }:
        return 1
    return 2


def _process_day_dividends(
    *,
    acct: AccountDefinition,
    lots: tuple[PositionLot, ...],
    day_divs: Sequence[StatutoryDividendEvent],
    d_iso: str,
    markers: _BookedMarkers,
    inst_meta: Mapping[int, InstrumentMasterRow],
    pending: list[PendingCorporateActionItem],
) -> tuple[PositionLot, ...]:
    updated = lots
    for div in day_divs:
        meta = inst_meta.get(div.instrument_id)
        ticker = meta.vendor_code if meta is not None else str(div.instrument_id)
        name = meta.name if meta is not None else ticker
        asset_cls = _asset_tax_class(
            meta.asset_class if meta is not None else div.asset_class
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
                par_value_cny=(
                    Decimal(str(meta.par_value))
                    if meta is not None
                    else div.par_value_cny
                ),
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


def _is_sell_tax_already_booked(
    *,
    idem: str,
    iid: int,
    d_iso: str,
    markers: _BookedMarkers,
) -> bool:
    if idem in markers.tax_idems:
        return True
    key = (iid, d_iso)
    if markers.unlinked_tax_counts.get(key, 0) > 0:
        markers.unlinked_tax_counts[key] -= 1
        return True
    return False


def _unverified_lot_has_dividend_exposure(
    *,
    lot: PositionLot,
    sell_dt: date,
    iid_divs: Sequence[StatutoryDividendEvent],
) -> bool:
    if not lot.acquired_date_exact:
        if lot.holding_period_tier == "gt_1y":
            return False
    elif holding_period_bucket(lot.acquired_date, sell_dt) == "gt_1y":
        return False
    if lot.cum_taxable_div_per_share > _ZERO:
        return True
    for div in iid_divs:
        taxable_per_share = (
            div.cash_div_per_share_pretax + div.bonus_share_ratio * div.par_value_cny
        )
        if taxable_per_share <= _ZERO or div.ex_date > sell_dt:
            continue
        if lot.acquired_date_exact:
            if div.ex_date >= lot.acquired_date:
                return True
        elif holding_period_bucket(div.ex_date, sell_dt) != "gt_1y":
            return True
    return False


def _build_unverified_tax_manual_verify_item(
    *,
    acct: AccountDefinition,
    ev: AccountEvent,
    iid: int,
    ticker: str,
    name: str,
    sell_dt: date,
    idem: str,
    tax_res: FifoSellDividendTaxResult,
    iid_divs: Sequence[StatutoryDividendEvent],
) -> PendingCorporateActionItem | None:
    exposed_indices = [
        idx
        for idx, lot in enumerate(tax_res.consumed_lots)
        if (not lot.acquired_date_exact or lot.dividend_basis_status != "verified")
        and _unverified_lot_has_dividend_exposure(
            lot=lot, sell_dt=sell_dt, iid_divs=iid_divs
        )
    ]
    if not exposed_indices:
        return None
    buckets = {tax_res.slices[idx].holding_bucket for idx in exposed_indices}
    bucket: HoldingPeriodBucket | None = (
        next(iter(buckets)) if len(buckets) == 1 else None
    )
    explanation = (
        "红利税基未核实 · 请按券商交割单实际代扣税额人工核对登记 "
        f"(系统不自动猜算 0 元; 卖出 {int(ev.quantity)} 股含未核实税基批次)"
    )
    suggested_amount = tax_res.total_tax_cny if tax_res.total_tax_cny > _ZERO else _ZERO
    if suggested_amount > _ZERO:
        explanation += f"; 已核实批次保底应补税额 {suggested_amount} 元"
    return PendingCorporateActionItem(
        action_id=idem,
        account_id=acct.account_id,
        account_name=acct.name,
        action_kind="dividend_tax_manual_verify",
        instrument_id=iid,
        ticker=ticker,
        instrument_name=name,
        asset_class="stock",
        event_date=sell_dt,
        suggested_event_type="tax",
        suggested_quantity=_ZERO,
        suggested_gross_amount=suggested_amount,
        tax_rate=None,
        holding_period_bucket=bucket,
        taxable_base_cny=None,
        idempotency_key=idem,
        explanation=explanation,
    )


def _process_day_events(
    *,
    acct: AccountDefinition,
    lots: tuple[PositionLot, ...],
    day_events: Sequence[AccountEvent],
    d_iso: str,
    markers: _BookedMarkers,
    inst_meta: Mapping[int, InstrumentMasterRow],
    pending: list[PendingCorporateActionItem],
    divs_by_iid: Mapping[int, Sequence[StatutoryDividendEvent]] | None = None,
) -> tuple[PositionLot, ...]:
    div_lookup = divs_by_iid if divs_by_iid is not None else {}
    updated = lots
    ordered_events = sorted(day_events, key=_day_event_sort_key)
    for ev in ordered_events:
        if ev.instrument_id is None:
            continue
        iid = int(ev.instrument_id)
        meta = inst_meta.get(iid)
        ticker = ev.ticker or (meta.vendor_code if meta is not None else str(iid))
        name = meta.name if meta is not None else ticker
        asset_cls = _asset_tax_class(meta.asset_class if meta is not None else None)
        et = _effective_type(ev)
        if et is AccountEventType.SELL and ev.quantity > _ZERO:
            sell_dt = date.fromisoformat(d_iso)
            try:
                tax_res = compute_fifo_sell_dividend_tax(
                    updated,
                    instrument_id=iid,
                    asset_class=asset_cls,
                    shares_to_sell=ev.quantity,
                    sell_date=sell_dt,
                )
            except ValueError:
                continue
            updated = tax_res.remaining_lots
            idem = (
                f"{DIVIDEND_TAX_IDEMPOTENCY_PREFIX}"
                f"{acct.account_id}:{iid}:{d_iso}:{ev.event_id}"
            )
            if _is_sell_tax_already_booked(
                idem=idem, iid=iid, d_iso=d_iso, markers=markers
            ):
                continue
            mv_item: PendingCorporateActionItem | None = None
            if tax_res.has_unverified_tax_basis and asset_cls == "stock":
                mv_item = _build_unverified_tax_manual_verify_item(
                    acct=acct,
                    ev=ev,
                    iid=iid,
                    ticker=ticker,
                    name=name,
                    sell_dt=sell_dt,
                    idem=idem,
                    tax_res=tax_res,
                    iid_divs=div_lookup.get(iid, ()),
                )
            if mv_item is not None:
                pending.append(mv_item)
            elif tax_res.total_tax_cny > _ZERO:
                top_slice = max(tax_res.slices, key=lambda s: s.tax_cny)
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
                        event_date=sell_dt,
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
                    event_type=et.value,
                    instrument_id=iid,
                    ticker=ticker,
                    trade_date=date.fromisoformat(ev.trade_date),
                    quantity=ev.quantity,
                    gross_amount=ev.gross_amount,
                    fees=ev.fees,
                    tax=ev.tax,
                    acquired_date=(
                        date.fromisoformat(ev.acquired_date)
                        if ev.acquired_date is not None
                        else None
                    ),
                    cum_taxable_div_per_share=ev.cum_taxable_div_per_share,
                    holding_period_tier=ev.holding_period_tier,
                    dividend_basis_status=ev.dividend_basis_status,
                ),
            )
    return updated


def _extract_twr_flows(
    effective: Sequence[AccountEvent],
    *,
    s_iso: str,
    e_iso: str,
    opening_cash_seeded_on_first_day: bool,
) -> tuple[tuple[ExternalFlow, ...], bool]:
    flows: list[ExternalFlow] = []
    has_transfer = False
    for ev in effective:
        if not (s_iso <= ev.trade_date <= e_iso):
            continue
        et = _effective_type(ev)
        if et is AccountEventType.OPENING_CASH:
            if opening_cash_seeded_on_first_day and ev.trade_date == s_iso:
                continue
            flows.append(
                ExternalFlow(
                    on_date=ev.trade_date,
                    amount=ev.net_cash,
                    kind=ExternalFlowKind.CASH,
                    position=FlowPosition.START_OF_DAY,
                )
            )
        elif et in {AccountEventType.DEPOSIT, AccountEventType.WITHDRAWAL}:
            # Preserve declared flow_position (None fails closed as TIMING_UNKNOWN).
            flows.append(
                ExternalFlow(
                    on_date=ev.trade_date,
                    amount=ev.net_cash,
                    kind=ExternalFlowKind.CASH,
                    position=ev.flow_position,
                )
            )
        elif et in {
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
        ledger_date: date | None = None,
        historical_at: datetime | None = None,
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

        generation = self._lake_query.latest_generation_id()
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
                    ledger_date=ledger_date or as_of_date,
                    historical_at=historical_at,
                )
            )
        require_lake_generation(self._lake_query.latest_generation_id(), generation)
        items.sort(key=lambda item: (item.event_date, item.account_id, item.action_id))
        return tuple(items)

    def _scan_manual_account_pending(
        self,
        acct: AccountDefinition,
        *,
        as_of_date: date,
        ledger_date: date,
        historical_at: datetime | None,
        inst_meta: Mapping[int, InstrumentMasterRow],
    ) -> list[PendingCorporateActionItem]:
        stream = self._journal.list_events(acct.account_id)
        raw_events = tuple(
            ev
            for ev in stream
            if ev.trade_date <= ledger_date.isoformat()
            and (historical_at is None or ev.recorded_at <= historical_at)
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
        divs_by_iid: dict[int, list[StatutoryDividendEvent]] = {}
        for div in to_statutory_dividend_events(div_records):
            if div.ex_date <= as_of_date:
                divs_by_date.setdefault(div.ex_date.isoformat(), []).append(div)
                divs_by_iid.setdefault(div.instrument_id, []).append(div)

        originals, next_key = _booking_keys(stream)
        events_by_date, markers = _index_booked_markers(effective, originals)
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
                divs_by_iid=divs_by_iid,
            )
        revision = ledger_hash(stream)
        return [
            replace(
                item,
                ledger_hash=revision,
                idempotency_key=next_key.get(item.action_id, item.idempotency_key),
            )
            for item in pending
        ]

    def _resolve_account_and_events(
        self,
        account_id: str,
        *,
        end_date: date,
        historical_at: datetime | None,
    ) -> tuple[
        AccountDefinition,
        tuple[AccountEvent, ...],
        tuple[AccountEvent, ...],
        AccountLedgerRebuilder,
        str,
    ]:
        e_iso = end_date.isoformat()
        if is_consolidated_manual_account_id(account_id):
            manual_accts = {
                a.account_id: a
                for a in self._journal.list_accounts()
                if a.kind is AccountKind.MANUAL
            }
            if not manual_accts:
                raise AppNotFoundError("no manual accounts found for ALL_MANUAL")
            opened_at = min(a.opened_at for a in manual_accts.values())
            synth = AccountDefinition(
                account_id=CONSOLIDATED_MANUAL_ACCOUNT_ID,
                kind=AccountKind.MANUAL,
                name=CONSOLIDATED_MANUAL_ACCOUNT_NAME,
                opened_at=opened_at if opened_at.tzinfo else datetime.now(UTC),
            )
            visible_list: list[AccountEvent] = []
            effective_list: list[AccountEvent] = []
            hashes: list[tuple[str, str]] = []
            for aid in sorted(manual_accts):
                stream = self._journal.list_events(aid)
                hashes.append((aid, ledger_hash(stream)))
                vis = tuple(
                    ev
                    for ev in stream
                    if ev.trade_date <= e_iso
                    and (historical_at is None or ev.recorded_at <= historical_at)
                )
                visible_list.extend(vis)
                effective_list.extend(resolve_effective_events(vis))
            return (
                synth,
                tuple(visible_list),
                tuple(effective_list),
                _ConsolidatedManualRebuilder(
                    inner=self._rebuilder, accounts=manual_accts
                ),
                consolidate_ledger_hash(hashes),
            )

        acct = self._journal.get_account(account_id)
        if acct is None:
            raise AppNotFoundError(f"account not found: {account_id}")
        stream = self._journal.list_events(account_id)
        visible = tuple(
            ev
            for ev in stream
            if ev.trade_date <= e_iso
            and (historical_at is None or ev.recorded_at <= historical_at)
        )
        return (
            acct,
            visible,
            resolve_effective_events(visible),
            self._rebuilder,
            ledger_hash(stream),
        )

    def get_performance_summary(
        self,
        *,
        account_id: str,
        start_date: date | None = None,
        end_date: date,
        valuation_end_date: date | None = None,
        historical_at: datetime | None = None,
    ) -> AccountPerformanceSummary:
        """
        Compute ``twr_rate``, ``mwr_xirr_rate`` (0..1) and exact 7-term conservation.

        Supports ``MANUAL``, ``PAPER``, and consolidated ``ALL_MANUAL`` accounts.
        """
        acct, visible, effective, rebuilder, revision = (
            self._resolve_account_and_events(
                account_id, end_date=end_date, historical_at=historical_at
            )
        )
        if start_date is None:
            opening_dates = [
                ev.trade_date
                for ev in effective
                if ev.event_type
                in {AccountEventType.OPENING_CASH, AccountEventType.OPENING_POSITION}
            ]
            has_opening_pos = any(
                ev.event_type is AccountEventType.OPENING_POSITION for ev in effective
            )
            if has_opening_pos and opening_dates:
                max_opening = date.fromisoformat(max(opening_dates))
                eff_start = (
                    max_opening + timedelta(days=1)
                    if max_opening < end_date
                    else max_opening
                )
            else:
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
        generation = self._lake_query.latest_generation_id()
        valuation_end = valuation_end_date or end_date
        raw_closes = _load_raw_closes_by_date(
            self._lake_query,
            instrument_ids=held_iids,
            start_date=prior_day - timedelta(days=15),
            end_date=valuation_end,
        )
        conservation = compute_seven_term_equity_conservation(
            account=acct,
            events=visible,
            opening_as_of=prior_day.isoformat(),
            ending_as_of=end_date.isoformat(),
            opening_prices=_build_price_map(raw_closes, prior_day),
            ending_prices=_build_price_map(raw_closes, end_date),
            rebuilder=rebuilder,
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
                rebuilder=rebuilder,
            )
        )
        require_lake_generation(self._lake_query.latest_generation_id(), generation)
        return AccountPerformanceSummary(
            valuation_end_date=valuation_end,
            ledger_hash=revision,
            data_generation=generation,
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
        mwr_xirr_rate = compute_period_xirr_rate(
            effective_events=inputs.effective,
            start_date=inputs.start_date,
            end_date=inputs.end_date,
            opening_equity=inputs.opening_equity,
            ending_equity=inputs.ending_equity,
        )
        s_iso = inputs.start_date.isoformat()
        e_iso = inputs.end_date.isoformat()
        prior_day = inputs.start_date - timedelta(days=1)

        # When opening_equity == 0 on prior_day and OPENING_CASH occurs on start_date,
        # seed prior_day's base observation with that OPENING_CASH so Day-1 trading
        # P&L is linked into TWR rather than silently dropped.
        day1_opening_cash = sum(
            (
                ev.net_cash
                for ev in inputs.effective
                if ev.trade_date == s_iso
                and _effective_type(ev) is AccountEventType.OPENING_CASH
            ),
            _ZERO,
        )
        seed_day1 = inputs.opening_equity == _ZERO and day1_opening_cash > _ZERO

        flows, has_transfer = _extract_twr_flows(
            inputs.effective,
            s_iso=s_iso,
            e_iso=e_iso,
            opening_cash_seeded_on_first_day=seed_day1,
        )
        if has_transfer:
            return None, mwr_xirr_rate

        cal_days = self._reference_store.list_trading_days(
            inputs.start_date, inputs.end_date
        )
        ev_days = {
            date.fromisoformat(ev.trade_date)
            for ev in inputs.effective
            if s_iso <= ev.trade_date <= e_iso
        }
        obs_days = sorted({prior_day, *cal_days, *ev_days, inputs.end_date})
        valuations: list[ValuationObservation] = []
        for d in obs_days:
            if d == prior_day and seed_day1:
                val = day1_opening_cash
            else:
                val = inputs.rebuilder.rebuild(
                    account=inputs.account,
                    events=inputs.visible,
                    as_of=d.isoformat(),
                    valuation_prices=_build_price_map(inputs.raw_closes, d),
                ).total_value
            valuations.append(
                ValuationObservation(on_date=d.isoformat(), total_value=val)
            )

        series = compute_return_series(
            observations=tuple(valuations),
            flows=flows,
        )
        # Fail closed: only return linked TWR when the entire range is one
        # unbroken known segment (never mask a failed segment with another).
        if len(series.segments) == 1 and series.segments[0].linked_return is not None:
            return float(series.segments[0].linked_return), mwr_xirr_rate
        return None, mwr_xirr_rate
