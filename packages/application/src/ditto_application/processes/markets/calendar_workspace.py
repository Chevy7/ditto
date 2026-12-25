"""3-source PIT Markets Event Calendar aggregator & personal calendar CRUD."""

from __future__ import annotations

import math
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime
from typing import Literal
from uuid import uuid4

import polars as pl
from ditto_data.lake.corporate_events import (
    aggregate_share_float_by_unlock_date,
    classify_and_dedup_repurchases,
)
from ditto_data.lake.dividends import resolve_implemented_dividends
from ditto_data.lake.holder_trade import classify_holder_trade_stage
from ditto_data.lake.query_service import LakeQueryService
from ditto_data.reference.macro_calendar import list_macro_calendar_events
from ditto_data.services.lake_market import clock_from_cutoff
from ditto_execution.contracts import (
    CalendarCustomEventRecord,
    MarketWorkspaceStorePort,
    SignalExecutionPlanRecord,
    SignalExecutionPlanStorePort,
)
from ditto_kernel.query_clock import QueryClock
from ditto_kernel.reference import InstrumentMasterRow, ReferenceReaderPort
from ditto_portfolio.account_ledger import AccountEventJournalPort, AccountKind
from ditto_portfolio.account_projection import (
    AccountLedgerRebuilder,
    is_consolidated_manual_account_id,
)
from ditto_portfolio.signal_execution_plan import (
    ConfirmedPendingLeg,
    SignalExecutionPlan,
    SignalPlanFillLeg,
    SignalPlanProgress,
    compute_plan_progress,
)

from ditto_application.exceptions import (
    AppCommandError,
    AppNotFoundError,
    AppQueryError,
)

__all__ = [
    "CalendarEventItemView",
    "CalendarEventSource",
    "CalendarHoldingAlertStatus",
    "CalendarPlanProgressSummary",
    "CreateCalendarCustomEventCommand",
    "MarketsCalendarService",
    "MarketsCalendarView",
    "UpdateCalendarCustomEventCommand",
]

type CalendarEventSource = Literal["lake_corporate", "macro_calendar", "custom"]
_LARGE_UNLOCK_RATIO = 0.05


@dataclass(frozen=True, slots=True)
class _LakeCalendarContext:
    start_date: date
    end_date: date
    clock: QueryClock
    meta_by_id: dict[int, InstrumentMasterRow]
    shares_by_iid: dict[int, int]
    ever_held: set[int]
    plan_by_iid: dict[int, CalendarPlanProgressSummary]


type CalendarHoldingAlertStatus = Literal["holding", "exiting", "exited", "none"]

_SOURCE_ORDER: dict[CalendarEventSource, int] = {
    "lake_corporate": 0,
    "custom": 1,
    "macro_calendar": 2,
}


@dataclass(frozen=True, slots=True)
class CalendarPlanProgressSummary:
    """Compact live multi-fill exit progress attached to calendar holding events."""

    plan_id: str
    side: Literal["buy", "sell"]
    planned_shares: int
    booked_shares: int
    confirmed_pending_shares: int
    remaining_shares: int
    status: str
    progress_label: str


@dataclass(frozen=True, slots=True)
class CalendarEventItemView:
    """Unified event row emitted by ``GET /api/v1/markets/calendar``."""

    event_id: str
    source: CalendarEventSource
    category: str
    event_date: date
    days_remaining: int
    title: str
    summary: str
    country: str | None = None
    importance: Literal["high", "medium", "low"] = "medium"
    instrument_id: int | None = None
    ticker: str | None = None
    instrument_name: str | None = None
    ann_date: date | None = None
    holding_alert_status: CalendarHoldingAlertStatus = "none"
    holding_alert_active: bool = False
    current_shares: int = 0
    cash_div_per_share: float | None = None
    estimated_dividend_payout: float | None = None
    float_share: float | None = None
    float_ratio: float | None = None
    estimated_unlock_value_cny: float | None = None
    plan_progress: CalendarPlanProgressSummary | None = None
    notes: str = ""
    editable: bool = False


@dataclass(frozen=True, slots=True)
class MarketsCalendarView:
    """Aggregated 3-source event calendar read model."""

    start_date: date
    end_date: date
    clock: QueryClock
    events: tuple[CalendarEventItemView, ...]
    active_holding_alert_count: int
    exited_holding_event_count: int


@dataclass(frozen=True, slots=True)
class CreateCalendarCustomEventCommand:
    """Create a user-authored personal calendar event."""

    event_date: str
    title: str
    category: str = "personal"
    instrument_id: int | None = None
    notes: str = ""
    event_id: str | None = None


@dataclass(frozen=True, slots=True)
class UpdateCalendarCustomEventCommand:
    """Update an existing personal calendar event."""

    event_date: str | None = None
    title: str | None = None
    category: str | None = None
    instrument_id: int | None = None
    clear_instrument_id: bool = False
    notes: str | None = None


def _safe_float(value: object) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        f = float(value)
        return f if math.isfinite(f) else None
    return None


def _parse_date(raw: object) -> date | None:
    if isinstance(raw, date):
        return raw
    if isinstance(raw, str) and raw.strip():
        try:
            return date.fromisoformat(raw.strip()[:10])
        except ValueError:
            return None
    return None


def _validate_iso_date(raw: str, field_name: str) -> str:
    try:
        return date.fromisoformat(raw.strip()).isoformat()
    except ValueError as exc:
        raise AppCommandError(
            f"{field_name} must be YYYY-MM-DD, got {raw!r}",
            code="CALENDAR_EVENT_INVALID",
        ) from exc


def _record_to_progress(record: SignalExecutionPlanRecord) -> SignalPlanProgress:
    domain_plan = SignalExecutionPlan(
        plan_id=record.plan_id,
        account_id=record.account_id,
        signal_date=record.signal_date,
        basis_close_date=record.basis_close_date,
        earliest_executable_date=record.earliest_executable_date,
        instrument_id=record.instrument_id,
        side=record.side,
        planned_shares=record.planned_shares,
        plan_price=record.plan_price,
        stop_price=record.stop_price,
        target_price=record.target_price,
        risk_1r=record.risk_1r,
        plan_version=record.plan_version,
        status=record.status,
        confirmed_pending=(
            ConfirmedPendingLeg(
                shares=record.confirmed_pending.shares,
                price=record.confirmed_pending.price,
                executed_at=record.confirmed_pending.executed_at,
                confirmed_at=record.confirmed_pending.confirmed_at,
            )
            if record.confirmed_pending is not None
            else None
        ),
        legs=tuple(
            SignalPlanFillLeg(
                leg_id=leg.leg_id,
                plan_id=leg.plan_id,
                leg_seq=leg.leg_seq,
                manual_entry_id=leg.manual_entry_id,
                shares=leg.shares,
                price=leg.price,
                executed_at=leg.executed_at,
                status=leg.status,
                reversal_entry_id=leg.reversal_entry_id,
                created_at=leg.created_at,
            )
            for leg in record.legs
        ),
        created_at=record.created_at,
        updated_at=record.updated_at,
    )
    return compute_plan_progress(domain_plan)


class MarketsCalendarService:
    """Aggregates PIT Lake v2 corporate events, deterministic macro, & custom events."""

    def __init__(
        self,
        *,
        lake_query: LakeQueryService,
        reference_store: ReferenceReaderPort,
        account_journal: AccountEventJournalPort,
        plan_store: SignalExecutionPlanStorePort,
        market_store: MarketWorkspaceStorePort,
        clock_fn: Callable[[], datetime] | None = None,
    ) -> None:
        self._lake = lake_query
        self._control = reference_store
        self._journal = account_journal
        self._plans = plan_store
        self._market_store = market_store
        self._rebuilder = AccountLedgerRebuilder()
        self._clock_fn = clock_fn if clock_fn is not None else lambda: datetime.now(UTC)

    def _resolve_clock(self, *, clock: QueryClock | None) -> QueryClock:
        """
        The clock one calendar request runs under.

        An explicit clock always wins. Without one the calendar is anchored at
        the live business clock (``clock_fn`` in Shanghai, the clock every live
        read uses): a countdown is relative to today, never to the latest data
        watermark or to the first day of the requested window. That live anchor
        is the sanctioned default of the calendar workspace (local-201 S1C-2);
        the reads it bounds are live reads whose knowledge date is now.
        """
        if clock is not None:
            return clock
        return clock_from_cutoff(self._clock_fn())

    def _collect_holding_positions(
        self,
        *,
        as_of_iso: str,
        account_id: str | None,
    ) -> tuple[dict[int, int], set[int]]:
        shares_by_iid: dict[int, int] = {}
        ever_held: set[int] = set()
        consolidated_manual = is_consolidated_manual_account_id(account_id)
        for acct in self._journal.list_accounts():
            if account_id is not None and not consolidated_manual:
                if acct.account_id != account_id:
                    continue
            elif acct.kind is not AccountKind.MANUAL:
                continue
            events = self._journal.list_events(acct.account_id)
            if not events:
                continue
            for ev in events:
                if ev.instrument_id is not None and ev.trade_date <= as_of_iso:
                    ever_held.add(int(ev.instrument_id))
            snap = self._rebuilder.rebuild(
                account=acct,
                events=events,
                as_of=as_of_iso,
            )
            for pos in snap.positions:
                iid = int(pos.instrument_id)
                qty = int(pos.quantity)
                if qty > 0:
                    shares_by_iid[iid] = shares_by_iid.get(iid, 0) + qty
        return shares_by_iid, ever_held

    def _collect_sell_plan_summaries(
        self,
        *,
        as_of_iso: str,
        account_id: str | None,
    ) -> dict[int, CalendarPlanProgressSummary]:
        plan_by_iid: dict[int, CalendarPlanProgressSummary] = {}
        consolidated_manual = is_consolidated_manual_account_id(account_id)
        manual_ids: set[str] | None = None
        if consolidated_manual:
            manual_ids = {
                acct.account_id
                for acct in self._journal.list_accounts()
                if acct.kind is AccountKind.MANUAL
            }
            records = self._plans.list_plans(account_id=None)
        else:
            records = self._plans.list_plans(account_id=account_id)
        for rec in records:
            if manual_ids is not None and rec.account_id not in manual_ids:
                continue
            if (
                rec.side != "sell"
                or rec.status == "vetoed"
                or rec.signal_date > as_of_iso
            ):
                continue
            if rec.instrument_id in plan_by_iid:
                continue
            prog = _record_to_progress(rec)
            plan_by_iid[rec.instrument_id] = CalendarPlanProgressSummary(
                plan_id=rec.plan_id,
                side=rec.side,
                planned_shares=prog.planned_shares,
                booked_shares=prog.booked_shares,
                confirmed_pending_shares=prog.confirmed_pending_shares,
                remaining_shares=prog.remaining_shares,
                status=prog.status,
                progress_label=prog.progress_label,
            )
        return plan_by_iid

    def _collect_holding_and_plan_state(
        self,
        *,
        as_of_date: date,
        account_id: str | None,
    ) -> tuple[
        dict[int, int],
        set[int],
        dict[int, CalendarPlanProgressSummary],
    ]:
        as_of_iso = as_of_date.isoformat()
        shares_by_iid, ever_held = self._collect_holding_positions(
            as_of_iso=as_of_iso,
            account_id=account_id,
        )
        plan_by_iid = self._collect_sell_plan_summaries(
            as_of_iso=as_of_iso,
            account_id=account_id,
        )
        return shares_by_iid, ever_held, plan_by_iid

    @staticmethod
    def _resolve_holding_status(
        *,
        instrument_id: int | None,
        shares_by_iid: dict[int, int],
        ever_held: set[int],
        plan_by_iid: dict[int, CalendarPlanProgressSummary],
    ) -> tuple[
        CalendarHoldingAlertStatus,
        bool,
        int,
        CalendarPlanProgressSummary | None,
    ]:
        if instrument_id is None:
            return "none", False, 0, None
        shares = shares_by_iid.get(instrument_id, 0)
        plan_prog = plan_by_iid.get(instrument_id)
        if shares > 0:
            if plan_prog is not None and plan_prog.status in {
                "pending",
                "partially_booked",
            }:
                return "exiting", True, shares, plan_prog
            return "holding", True, shares, plan_prog
        if instrument_id in ever_held or plan_prog is not None:
            return "exited", False, 0, plan_prog
        return "none", False, 0, None

    def _safe_query_lake(self, dataset_key: str, *, clock: QueryClock) -> pl.DataFrame:
        try:
            return self._lake.query(dataset_key, clock=clock)
        except (FileNotFoundError, LookupError, OSError):
            return pl.DataFrame()

    def _load_latest_closes(
        self,
        instrument_ids: Sequence[int],
        *,
        clock: QueryClock,
    ) -> dict[int, float]:
        if not instrument_ids:
            return {}
        try:
            df = self._lake.query(
                "eq_bar_daily",
                clock=clock,
                instrument_ids=list(dict.fromkeys(instrument_ids)),
            )
        except (FileNotFoundError, LookupError, OSError):
            return {}
        if df.is_empty() or "close" not in df.columns:
            return {}
        latest = df.sort("trade_date").group_by("instrument_id").last()
        closes: dict[int, float] = {}
        for row in latest.select("instrument_id", "close").iter_rows():
            val = _safe_float(row[1])
            if val is not None:
                closes[int(row[0])] = val
        return closes

    def _resolve_meta(
        self,
        iid: int,
        row: dict[str, object],
        meta_by_id: dict[int, InstrumentMasterRow],
    ) -> tuple[str, str]:
        meta = meta_by_id.get(iid)
        ts_code = (
            meta.vendor_code if meta is not None else str(row.get("ticker") or iid)
        )
        name = meta.name if meta is not None else ts_code
        return ts_code, name

    def _collect_dividend_events(
        self, ctx: _LakeCalendarContext
    ) -> list[CalendarEventItemView]:
        raw_div_df = self._safe_query_lake("corp_dividend_events", clock=ctx.clock)
        div_df = resolve_implemented_dividends(
            raw_div_df,
            clock=ctx.clock,
            reference_store=self._control,
        ).frame
        if div_df.is_empty():
            return []
        ref_date = ctx.clock.as_of_date
        out: list[CalendarEventItemView] = []
        for row in div_df.to_dicts():
            ev_date = _parse_date(row.get("ex_date"))
            if ev_date is None or not (ctx.start_date <= ev_date <= ctx.end_date):
                continue
            iid = int(row["instrument_id"])
            ts_code, name = self._resolve_meta(iid, row, ctx.meta_by_id)
            cash_div = _safe_float(row.get("cash_div_per_share_pretax"))
            status, alert_active, shares, plan_prog = self._resolve_holding_status(
                instrument_id=iid,
                shares_by_iid=ctx.shares_by_iid,
                ever_held=ctx.ever_held,
                plan_by_iid=ctx.plan_by_iid,
            )
            est_payout: float | None = None
            if cash_div is not None and (shares > 0 or status == "exited"):
                est_payout = round(float(shares) * cash_div, 2)
            payout_txt = (
                f" · 预计派息 ¥{est_payout:,.2f}" if est_payout is not None else ""
            )
            summary = (
                f"每股派息 ¥{cash_div:.4f}{payout_txt}"
                if cash_div is not None
                else str(row.get("stage") or "分红除权除息")
            )
            out.append(
                CalendarEventItemView(
                    event_id=f"lake:dividend:{iid}:{ev_date.isoformat()}",
                    source="lake_corporate",
                    category="dividend",
                    event_date=ev_date,
                    days_remaining=(ev_date - ref_date).days,
                    title=f"{name} 分红除权",
                    summary=summary,
                    country="CN",
                    importance="high" if alert_active else "medium",
                    instrument_id=iid,
                    ticker=ts_code,
                    instrument_name=name,
                    ann_date=_parse_date(row.get("imp_ann_date"))
                    or _parse_date(row.get("ann_date")),
                    holding_alert_status=status,
                    holding_alert_active=alert_active,
                    current_shares=shares,
                    cash_div_per_share=cash_div,
                    estimated_dividend_payout=est_payout,
                    plan_progress=plan_prog,
                )
            )
        return out

    def _collect_share_unlock_events(
        self, ctx: _LakeCalendarContext
    ) -> list[CalendarEventItemView]:
        flt_df = self._safe_query_lake("corp_share_unlock_events", clock=ctx.clock)
        if flt_df.is_empty():
            return []
        flt_df = aggregate_share_float_by_unlock_date(flt_df)
        flt_rows = [
            r
            for r in flt_df.to_dicts()
            if (fd := _parse_date(r.get("unlock_date"))) is not None
            and ctx.start_date <= fd <= ctx.end_date
        ]
        if not flt_rows:
            return []
        closes = self._load_latest_closes(
            [int(r["instrument_id"]) for r in flt_rows], clock=ctx.clock
        )
        ref_date = ctx.clock.as_of_date
        out: list[CalendarEventItemView] = []
        for row in flt_rows:
            ev_date = _parse_date(row.get("unlock_date"))
            if ev_date is None:
                continue
            iid = int(row["instrument_id"])
            ts_code, name = self._resolve_meta(iid, row, ctx.meta_by_id)
            flt_share = _safe_float(row.get("unlock_shares"))
            flt_ratio = _safe_float(row.get("unlock_share_ratio"))
            close_px = closes.get(iid)
            est_val = (
                round(flt_share * close_px, 2)
                if flt_share is not None and close_px is not None
                else None
            )
            status, alert_active, shares, plan_prog = self._resolve_holding_status(
                instrument_id=iid,
                shares_by_iid=ctx.shares_by_iid,
                ever_held=ctx.ever_held,
                plan_by_iid=ctx.plan_by_iid,
            )
            ratio_txt = f"占比 {flt_ratio * 100:.2f}%" if flt_ratio is not None else ""
            holder = str(row.get("holder_name") or "")
            summary = (
                " · ".join(
                    p
                    for p in (ratio_txt, str(row.get("share_type") or ""), holder)
                    if p
                )
                or "限售股解禁"
            )
            is_high = alert_active or (flt_ratio or 0.0) >= _LARGE_UNLOCK_RATIO
            out.append(
                CalendarEventItemView(
                    event_id=f"lake:share_unlock:{iid}:{ev_date.isoformat()}:{holder}",
                    source="lake_corporate",
                    category="share_unlock",
                    event_date=ev_date,
                    days_remaining=(ev_date - ref_date).days,
                    title=f"{name} 限售股解禁",
                    summary=summary,
                    country="CN",
                    importance="high" if is_high else "medium",
                    instrument_id=iid,
                    ticker=ts_code,
                    instrument_name=name,
                    ann_date=_parse_date(row.get("ann_date")),
                    holding_alert_status=status,
                    holding_alert_active=alert_active,
                    current_shares=shares,
                    float_share=flt_share,
                    float_ratio=flt_ratio,
                    estimated_unlock_value_cny=est_val,
                    plan_progress=plan_prog,
                )
            )
        return out

    def _collect_earnings_events(
        self, ctx: _LakeCalendarContext
    ) -> list[CalendarEventItemView]:
        earn_df = self._safe_query_lake("fin_earnings_events", clock=ctx.clock)
        if earn_df.is_empty():
            return []
        ref_date = ctx.clock.as_of_date
        out: list[CalendarEventItemView] = []
        for row in earn_df.to_dicts():
            ev_date = _parse_date(row.get("ann_date"))
            if ev_date is None or not (ctx.start_date <= ev_date <= ctx.end_date):
                continue
            iid = int(row["instrument_id"])
            ts_code, name = self._resolve_meta(iid, row, ctx.meta_by_id)
            ev_type = str(row.get("event_type") or "earnings")
            status, alert_active, shares, plan_prog = self._resolve_holding_status(
                instrument_id=iid,
                shares_by_iid=ctx.shares_by_iid,
                ever_held=ctx.ever_held,
                plan_by_iid=ctx.plan_by_iid,
            )
            out.append(
                CalendarEventItemView(
                    event_id=f"lake:earnings:{iid}:{ev_type}:{ev_date.isoformat()}",
                    source="lake_corporate",
                    category="earnings",
                    event_date=ev_date,
                    days_remaining=(ev_date - ref_date).days,
                    title=f"{name} 业绩公告 ({ev_type})",
                    summary=str(row.get("summary") or f"业绩披露 ({ev_type})"),
                    country="CN",
                    importance="high" if alert_active else "medium",
                    instrument_id=iid,
                    ticker=ts_code,
                    instrument_name=name,
                    ann_date=ev_date,
                    holding_alert_status=status,
                    holding_alert_active=alert_active,
                    current_shares=shares,
                    plan_progress=plan_prog,
                )
            )
        return out

    def _collect_repurchase_events(
        self, ctx: _LakeCalendarContext
    ) -> list[CalendarEventItemView]:
        rep_df = self._safe_query_lake("corp_repurchase_events", clock=ctx.clock)
        if rep_df.is_empty():
            return []
        rep_df = classify_and_dedup_repurchases(rep_df)
        ref_date = ctx.clock.as_of_date
        out: list[CalendarEventItemView] = []
        for row in rep_df.to_dicts():
            ev_date = _parse_date(row.get("ann_date"))
            if ev_date is None or not (ctx.start_date <= ev_date <= ctx.end_date):
                continue
            iid = int(row["instrument_id"])
            ts_code, name = self._resolve_meta(iid, row, ctx.meta_by_id)
            proc = str(row.get("stage") or "")
            status, alert_active, shares, plan_prog = self._resolve_holding_status(
                instrument_id=iid,
                shares_by_iid=ctx.shares_by_iid,
                ever_held=ctx.ever_held,
                plan_by_iid=ctx.plan_by_iid,
            )
            out.append(
                CalendarEventItemView(
                    event_id=f"lake:repurchase:{iid}:{ev_date.isoformat()}:{proc}",
                    source="lake_corporate",
                    category="repurchase",
                    event_date=ev_date,
                    days_remaining=(ev_date - ref_date).days,
                    title=f"{name} 股份回购",
                    summary=proc or "股份回购公告",
                    country="CN",
                    importance="medium",
                    instrument_id=iid,
                    ticker=ts_code,
                    instrument_name=name,
                    ann_date=ev_date,
                    holding_alert_status=status,
                    holding_alert_active=alert_active,
                    current_shares=shares,
                    plan_progress=plan_prog,
                )
            )
        return out

    def _collect_holder_trade_events(
        self, ctx: _LakeCalendarContext
    ) -> list[CalendarEventItemView]:
        ht_df = self._safe_query_lake("corp_insider_trade_events", clock=ctx.clock)
        if ht_df.is_empty():
            return []
        classified = classify_holder_trade_stage(ht_df)
        ref_date = ctx.clock.as_of_date
        out: list[CalendarEventItemView] = []
        stage_labels = {
            "plan": "计划",
            "plan_summary": "汇总",
            "actual": "实际",
        }
        for row in classified.to_dicts():
            ev_date = _parse_date(row.get("ann_date"))
            if ev_date is None or not (ctx.start_date <= ev_date <= ctx.end_date):
                continue
            iid = int(row["instrument_id"])
            ts_code, name = self._resolve_meta(iid, row, ctx.meta_by_id)
            in_de = str(row.get("trade_direction") or "")
            holder = str(row.get("holder_name") or "")
            begin_d = _parse_date(row.get("begin_date"))
            close_d = _parse_date(row.get("close_date"))
            stage = str(row.get("trade_stage") or "actual")
            stage_label = stage_labels.get(stage, "实际")
            status, alert_active, shares, plan_prog = self._resolve_holding_status(
                instrument_id=iid,
                shares_by_iid=ctx.shares_by_iid,
                ever_held=ctx.ever_held,
                plan_by_iid=ctx.plan_by_iid,
            )
            begin_key = begin_d.isoformat() if begin_d is not None else "na"
            close_key = close_d.isoformat() if close_d is not None else "na"
            ev_id = (
                f"holder_trade:{ts_code}:{ev_date.isoformat()}:{holder}:"
                f"{in_de}:{begin_key}:{close_key}"
            )
            interval_part = (
                f"{begin_d.isoformat()}~{close_d.isoformat()}"
                if begin_d is not None and close_d is not None
                else f"截至 {close_d.isoformat()}"
                if close_d is not None
                else ""
            )
            summary_parts = [
                p for p in (holder, in_de, f"[{stage_label}]", interval_part) if p
            ]
            out.append(
                CalendarEventItemView(
                    event_id=ev_id,
                    source="lake_corporate",
                    category="holder_trade",
                    event_date=ev_date,
                    days_remaining=(ev_date - ref_date).days,
                    title=f"{name} 股东增减持 ({in_de} · {stage_label})",
                    summary=" ".join(summary_parts) or "股东增减持公告",
                    country="CN",
                    importance="high" if alert_active else "medium",
                    instrument_id=iid,
                    ticker=ts_code,
                    instrument_name=name,
                    ann_date=ev_date,
                    holding_alert_status=status,
                    holding_alert_active=alert_active,
                    current_shares=shares,
                    plan_progress=plan_prog,
                )
            )
        return out

    def _collect_lake_events(
        self,
        *,
        start_date: date,
        end_date: date,
        clock: QueryClock,
        meta_by_id: dict[int, InstrumentMasterRow],
        shares_by_iid: dict[int, int],
        ever_held: set[int],
        plan_by_iid: dict[int, CalendarPlanProgressSummary],
    ) -> list[CalendarEventItemView]:
        ctx = _LakeCalendarContext(
            start_date=start_date,
            end_date=end_date,
            clock=clock,
            meta_by_id=meta_by_id,
            shares_by_iid=shares_by_iid,
            ever_held=ever_held,
            plan_by_iid=plan_by_iid,
        )
        return [
            *self._collect_dividend_events(ctx),
            *self._collect_share_unlock_events(ctx),
            *self._collect_earnings_events(ctx),
            *self._collect_repurchase_events(ctx),
            *self._collect_holder_trade_events(ctx),
        ]

    def get_calendar(
        self,
        *,
        start_date: date,
        end_date: date,
        clock: QueryClock | None = None,
        account_id: str | None = None,
        categories: Sequence[str] | None = None,
        holdings_only: bool = False,
    ) -> MarketsCalendarView:
        """Aggregate Lake v2 corporate, deterministic macro & custom calendar events."""
        if end_date < start_date:
            raise AppQueryError(
                "end_date must be >= start_date",
                code="CALENDAR_RANGE_INVALID",
            )
        resolved_clock = self._resolve_clock(clock=clock)
        ref_date = resolved_clock.as_of_date
        meta_by_id = {
            row.instrument_id: row for row in self._control.list_instruments()
        }
        shares_by_iid, ever_held, plan_by_iid = self._collect_holding_and_plan_state(
            as_of_date=ref_date,
            account_id=account_id,
        )

        events: list[CalendarEventItemView] = []
        # Source 1: Lake v2 corporate events (strictly PIT via resolved_clock)
        events.extend(
            self._collect_lake_events(
                start_date=start_date,
                end_date=end_date,
                clock=resolved_clock,
                meta_by_id=meta_by_id,
                shares_by_iid=shares_by_iid,
                ever_held=ever_held,
                plan_by_iid=plan_by_iid,
            )
        )
        # Source 2: Deterministic annual macro schedule
        for macro_ev in list_macro_calendar_events(start_date, end_date):
            events.append(
                CalendarEventItemView(
                    event_id=macro_ev.event_id,
                    source="macro_calendar",
                    category=macro_ev.category,
                    event_date=macro_ev.event_date,
                    days_remaining=(macro_ev.event_date - ref_date).days,
                    title=macro_ev.title,
                    summary=macro_ev.summary,
                    country=macro_ev.country,
                    importance=macro_ev.importance,
                )
            )
        # Source 3: Persisted user custom calendar events
        custom_rows = self._market_store.list_calendar_custom_events(
            start_date=start_date.isoformat(),
            end_date=end_date.isoformat(),
        )
        for row in custom_rows:
            ev_date = date.fromisoformat(row.event_date)
            meta = (
                meta_by_id.get(row.instrument_id)
                if row.instrument_id is not None
                else None
            )
            status, alert_active, shares, plan_prog = self._resolve_holding_status(
                instrument_id=row.instrument_id,
                shares_by_iid=shares_by_iid,
                ever_held=ever_held,
                plan_by_iid=plan_by_iid,
            )
            events.append(
                CalendarEventItemView(
                    event_id=row.event_id,
                    source="custom",
                    category=row.category,
                    event_date=ev_date,
                    days_remaining=(ev_date - ref_date).days,
                    title=row.title,
                    summary=row.notes or row.title,
                    importance="high" if alert_active else "medium",
                    instrument_id=row.instrument_id,
                    ticker=meta.vendor_code if meta is not None else None,
                    instrument_name=meta.name if meta is not None else None,
                    holding_alert_status=status,
                    holding_alert_active=alert_active,
                    current_shares=shares,
                    plan_progress=plan_prog,
                    notes=row.notes,
                    editable=True,
                )
            )

        if categories:
            allowed = {c.strip().lower() for c in categories if c.strip()}
            expanded_cats = set(allowed)
            include_macro_source = "macro" in allowed
            include_custom_source = "personal" in allowed
            if include_macro_source:
                expanded_cats.update({"fomc", "lpr", "cpi_ppi", "pmi"})
            if "unlock" in allowed:
                expanded_cats.add("share_unlock")
            events = [
                ev
                for ev in events
                if ev.category.lower() in expanded_cats
                or (include_macro_source and ev.source == "macro")
                or (include_custom_source and ev.source == "custom")
            ]
        if holdings_only:
            events = [ev for ev in events if ev.holding_alert_status != "none"]

        events.sort(
            key=lambda ev: (
                ev.event_date,
                _SOURCE_ORDER[ev.source],
                ev.event_id,
            )
        )
        active_alerts = sum(1 for ev in events if ev.holding_alert_active)
        exited_events = sum(1 for ev in events if ev.holding_alert_status == "exited")
        return MarketsCalendarView(
            start_date=start_date,
            end_date=end_date,
            clock=resolved_clock,
            events=tuple(events),
            active_holding_alert_count=active_alerts,
            exited_holding_event_count=exited_events,
        )

    def create_custom_event(
        self, command: CreateCalendarCustomEventCommand
    ) -> CalendarCustomEventRecord:
        """Create and persist a personal calendar event in ``trading.sqlite``."""
        title = command.title.strip()
        if not title:
            raise AppCommandError(
                "title must be non-empty", code="CALENDAR_EVENT_INVALID"
            )
        category = command.category.strip() or "personal"
        event_date = _validate_iso_date(command.event_date, "event_date")
        now = self._clock_fn()
        event_id = (command.event_id or f"cal-custom:{uuid4().hex[:16]}").strip()
        ticker = None
        if command.instrument_id is not None:
            meta = self._control.get_instrument(command.instrument_id)
            ticker = meta.vendor_code if meta is not None else None
        record = CalendarCustomEventRecord(
            event_id=event_id,
            event_date=event_date,
            title=title,
            category=category,
            instrument_id=command.instrument_id,
            ticker=ticker,
            notes=command.notes.strip(),
            created_at=now,
            updated_at=now,
        )
        return self._market_store.upsert_calendar_custom_event(record)

    def update_custom_event(
        self,
        event_id: str,
        command: UpdateCalendarCustomEventCommand,
    ) -> CalendarCustomEventRecord:
        """Update an existing personal calendar event."""
        existing = self._market_store.get_calendar_custom_event(event_id)
        if existing is None:
            raise AppNotFoundError(f"calendar custom event not found: {event_id}")
        event_date = (
            _validate_iso_date(command.event_date, "event_date")
            if command.event_date is not None
            else existing.event_date
        )
        title = command.title.strip() if command.title is not None else existing.title
        if not title:
            raise AppCommandError(
                "title must be non-empty", code="CALENDAR_EVENT_INVALID"
            )
        category = (
            command.category.strip()
            if command.category is not None
            else existing.category
        ) or existing.category
        instrument_id = (
            None
            if command.clear_instrument_id
            else (
                command.instrument_id
                if command.instrument_id is not None
                else existing.instrument_id
            )
        )
        ticker: str | None = None
        if instrument_id is not None:
            meta = self._control.get_instrument(instrument_id)
            ticker = meta.vendor_code if meta is not None else existing.ticker
        notes = command.notes.strip() if command.notes is not None else existing.notes
        updated = CalendarCustomEventRecord(
            event_id=existing.event_id,
            event_date=event_date,
            title=title,
            category=category,
            instrument_id=instrument_id,
            ticker=ticker,
            notes=notes,
            created_at=existing.created_at,
            updated_at=self._clock_fn(),
        )
        return self._market_store.upsert_calendar_custom_event(updated)

    def delete_custom_event(self, event_id: str) -> bool:
        """Delete a personal calendar event; raise AppNotFoundError if absent."""
        deleted = self._market_store.delete_calendar_custom_event(event_id)
        if not deleted:
            raise AppNotFoundError(f"calendar custom event not found: {event_id}")
        return True
