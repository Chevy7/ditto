"""3-source PIT Markets Event Calendar aggregator & personal calendar CRUD."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime
from sqlite3 import DatabaseError
from typing import Literal
from uuid import uuid4

import polars as pl
from ditto_data.lake.corporate_events import (
    active_event_versions,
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
    SignalExecutionPlanStorePort,
)
from ditto_execution.errors import ExecutionError
from ditto_kernel.query_clock import QueryClock
from ditto_kernel.reference import InstrumentMasterRow, ReferenceReaderPort
from ditto_kernel.scalars import finite_float as _safe_float
from ditto_portfolio.account_ledger import (
    AccountEventJournalPort,
    AccountKind,
    AccountLedgerError,
)
from ditto_portfolio.account_projection import (
    AccountLedgerRebuilder,
    is_consolidated_manual_account_id,
)
from ditto_portfolio.signal_execution_plan import (
    SignalExecutionPlanError,
    compute_plan_progress,
)

from ditto_application.contracts.lake_generation import require_lake_generation
from ditto_application.contracts.markets_calendar import (
    CalendarGap,
    CorporateCategory,
    DisclosureStatus,
    format_unlock_ratio,
    is_large_unlock,
)
from ditto_application.exceptions import (
    AppCommandError,
    AppError,
    AppErrorCategory,
    AppNotFoundError,
    AppQueryError,
)
from ditto_application.processes.markets.calendar_disclosures import (
    UnlockBatch,
    disclosure_id,
    disclosure_status,
    monthly_notices,
    repurchase_summary,
    source_group,
    unlock_batches,
    unlock_breakdown,
)
from ditto_application.processes.portfolio.signal_plans import (
    PlanLedger,
    execution_plan_from_record,
    unambiguous_plans,
)

__all__ = [
    "CalendarDisclosureDetail",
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
_SOURCE_FAILURES = (
    OSError,
    DatabaseError,
    ExecutionError,
    AppError,
    AccountLedgerError,
    SignalExecutionPlanError,
    pl.exceptions.PolarsError,
    LookupError,
)


@dataclass(frozen=True, slots=True)
class _LakeCalendarContext:
    start_date: date
    end_date: date
    clock: QueryClock
    meta_by_id: dict[int, InstrumentMasterRow]
    shares_by_iid: dict[int, int]
    ever_held: set[int]
    plan_by_iid: dict[int, CalendarPlanProgressSummary]
    unavailable: set[CalendarGap] = field(default_factory=set)
    detail: bool = False


type CalendarHoldingAlertStatus = Literal[
    "holding", "exiting", "exited", "none", "unknown"
]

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
    holding_alert_active: bool | None = False
    current_shares: int | None = 0
    cash_div_per_share: float | None = None
    estimated_dividend_payout: float | None = None
    float_share: float | None = None
    float_ratio: float | None = None
    estimated_unlock_value_cny: float | None = None
    plan_progress: CalendarPlanProgressSummary | None = None
    notes: str = ""
    editable: bool = False
    source_group: str | None = None
    disclosure_status: DisclosureStatus = "disclosure"
    has_full_summary: bool = False
    unlock_batches: tuple[UnlockBatch, ...] = ()


@dataclass(frozen=True, slots=True)
class CalendarDisclosureDetail:
    event_id: str
    summary: str
    lake_generation_id: int
    unlock_batches: tuple[UnlockBatch, ...]


@dataclass(frozen=True, slots=True)
class MarketsCalendarView:
    """Aggregated 3-source event calendar read model."""

    start_date: date
    end_date: date
    clock: QueryClock
    events: tuple[CalendarEventItemView, ...]
    lake_generation_id: int
    active_holding_alert_count: int | None
    exited_holding_event_count: int | None
    unavailable_sources: tuple[CalendarGap, ...]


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

    def _collect_holding_and_plan_state(
        self,
        *,
        clock: QueryClock,
        account_id: str | None,
    ) -> tuple[dict[int, int], set[int], dict[int, CalendarPlanProgressSummary]]:
        shares_by_iid: dict[int, int] = {}
        ever_held: set[int] = set()
        ledgers: dict[str, PlanLedger] = {}
        consolidated_manual = is_consolidated_manual_account_id(account_id)
        selected_account = None if consolidated_manual else account_id
        as_of_iso = clock.as_of_date.isoformat()
        for acct in self._journal.list_accounts():
            if selected_account is not None:
                if acct.account_id != selected_account:
                    continue
            elif acct.kind is not AccountKind.MANUAL:
                continue
            ledger = PlanLedger.at_clock(
                tuple(self._journal.list_events(acct.account_id)), clock
            )
            ledgers[acct.account_id] = ledger
            events = ledger.events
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
        if selected_account is not None and selected_account not in ledgers:
            raise AppNotFoundError("无法核实日历所选账户")
        records = self._plans.list_plans(account_id=selected_account)
        selected = unambiguous_plans(
            (
                p
                for p in records
                if p.side == "sell"
                and p.status != "vetoed"
                and (
                    p.account_id in ledgers or (not consolidated_manual and not p.legs)
                )
            ),
            clock,
        )
        plan_by_iid: dict[int, CalendarPlanProgressSummary] = {}
        for rec in selected.values():
            # An unfilled plan may precede the first account journal entry.
            plan = execution_plan_from_record(rec)
            if plan.legs:
                plan = ledgers[rec.account_id].project(plan)
            prog = compute_plan_progress(plan)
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

    def _load_latest_closes(
        self,
        instrument_ids: Sequence[int],
        *,
        ctx: _LakeCalendarContext,
    ) -> dict[int, float]:
        if not instrument_ids:
            return {}
        try:
            df = self._lake.query(
                "eq_bar_daily",
                clock=ctx.clock,
                instrument_ids=list(dict.fromkeys(instrument_ids)),
            )
        except _SOURCE_FAILURES:
            ctx.unavailable.add("prices")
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
        raw_div_df = self._lake.query(
            "corp_dividend_events", clock=ctx.clock, require_partition=True
        )
        if not raw_div_df.is_empty():
            # Each ruling covers one (instrument, ex-date). Apply it to whole
            # groups after visibility and revisions, including prior-month notices.
            raw_div_df = active_event_versions(
                raw_div_df, as_of=ctx.clock.as_of_date
            ).filter(pl.col("ex_date").is_between(ctx.start_date, ctx.end_date))
        resolved = resolve_implemented_dividends(
            raw_div_df,
            clock=ctx.clock,
            reference_store=self._control,
        )
        if any(
            ctx.start_date <= c.ex_date <= ctx.end_date
            for c in resolved.unresolved_conflicts
        ):
            ctx.unavailable.add("dividend")
        div_df = resolved.frame
        if div_df.is_empty():
            return []
        ref_date = ctx.clock.as_of_date
        out: list[CalendarEventItemView] = []
        for row in div_df.filter(
            pl.col("ex_date").is_between(ctx.start_date, ctx.end_date)
        ).iter_rows(named=True):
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
                    event_id=disclosure_id("dividend", row),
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
        flt_df = self._lake.query(
            "corp_share_unlock_events", clock=ctx.clock, require_partition=True
        )
        if flt_df.is_empty():
            return []
        batches = unlock_batches(
            flt_df, start=ctx.start_date, end=ctx.end_date, as_of=ctx.clock.as_of_date
        )
        breakdown = unlock_breakdown(batches)
        flt_rows = aggregate_share_float_by_unlock_date(batches).to_dicts()
        if not flt_rows:
            return []
        closes = (
            {}
            if ctx.detail
            else self._load_latest_closes(
                [int(r["instrument_id"]) for r in flt_rows], ctx=ctx
            )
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
            ratio_txt = (
                f"占比 {format_unlock_ratio(flt_ratio)}"
                if flt_ratio is not None
                else "解禁合计待核 · 请核对公告批次"
                if flt_share is None
                else ""
            )
            holder = str(row.get("holder_name") or "")
            summary = (
                " · ".join(
                    p
                    for p in (ratio_txt, str(row.get("share_type") or ""), holder)
                    if p
                )
                or "限售股解禁"
            )
            is_high = alert_active or is_large_unlock(flt_ratio)
            out.append(
                CalendarEventItemView(
                    event_id=disclosure_id("share_unlock", row),
                    has_full_summary=(iid, ev_date) in breakdown,
                    unlock_batches=breakdown.get((iid, ev_date), ())
                    if ctx.detail
                    else (),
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
        earn_df = self._lake.query(
            "fin_earnings_events", clock=ctx.clock, require_partition=True
        )
        if earn_df.is_empty():
            return []
        ref_date = ctx.clock.as_of_date
        out: list[CalendarEventItemView] = []
        notices = monthly_notices(
            earn_df,
            start=ctx.start_date,
            end=ctx.end_date,
            as_of=ref_date,
            earnings=True,
        )
        for row in notices.iter_rows(named=True):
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
                    event_id=disclosure_id("earnings", row),
                    source_group=source_group("earnings", row),
                    disclosure_status=disclosure_status(row),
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
        rep_df = self._lake.query(
            "corp_repurchase_events", clock=ctx.clock, require_partition=True
        )
        if rep_df.is_empty():
            return []
        rep_df = classify_and_dedup_repurchases(rep_df)
        ref_date = ctx.clock.as_of_date
        out: list[CalendarEventItemView] = []
        notices = monthly_notices(
            rep_df,
            start=ctx.start_date,
            end=ctx.end_date,
            as_of=ref_date,
            earnings=False,
        )
        for row in notices.iter_rows(named=True):
            ev_date = _parse_date(row.get("ann_date"))
            if ev_date is None or not (ctx.start_date <= ev_date <= ctx.end_date):
                continue
            iid = int(row["instrument_id"])
            ts_code, name = self._resolve_meta(iid, row, ctx.meta_by_id)
            status, alert_active, shares, plan_prog = self._resolve_holding_status(
                instrument_id=iid,
                shares_by_iid=ctx.shares_by_iid,
                ever_held=ctx.ever_held,
                plan_by_iid=ctx.plan_by_iid,
            )
            out.append(
                CalendarEventItemView(
                    event_id=disclosure_id("repurchase", row),
                    source_group=source_group("repurchase", row),
                    disclosure_status=disclosure_status(row),
                    source="lake_corporate",
                    category="repurchase",
                    event_date=ev_date,
                    days_remaining=(ev_date - ref_date).days,
                    title=f"{name} 股份回购",
                    summary=repurchase_summary(row),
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
        ht_df = self._lake.query(
            "corp_insider_trade_events", clock=ctx.clock, require_partition=True
        )
        if ht_df.is_empty():
            return []
        # A classification group includes the disclosure day. Keep every sibling,
        # including trades whose actual interval begins in a different month.
        period = ht_df.filter(
            pl.col("ann_date").is_between(ctx.start_date, ctx.end_date)
        )
        classified = classify_holder_trade_stage(period)
        ref_date = ctx.clock.as_of_date
        out: list[CalendarEventItemView] = []
        stage_labels = {
            "plan": "计划",
            "plan_summary": "汇总",
            "actual": "实际",
        }
        for row in classified.unique(maintain_order=True).iter_rows(named=True):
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
                    event_id=disclosure_id("holder_trade", row),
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
        categories: set[str],
        unavailable: set[CalendarGap],
        start_date: date,
        end_date: date,
        clock: QueryClock,
        meta_by_id: dict[int, InstrumentMasterRow],
        shares_by_iid: dict[int, int],
        ever_held: set[int],
        plan_by_iid: dict[int, CalendarPlanProgressSummary],
    ) -> list[CalendarEventItemView]:
        ctx = _LakeCalendarContext(
            unavailable=unavailable,
            start_date=start_date,
            end_date=end_date,
            clock=clock,
            meta_by_id=meta_by_id,
            shares_by_iid=shares_by_iid,
            ever_held=ever_held,
            plan_by_iid=plan_by_iid,
        )
        events = []
        for category, load in self._lake_sources().items():
            if categories and category not in categories:
                continue
            try:
                rows = load(ctx)
            except _SOURCE_FAILURES:
                unavailable.add(category)
                continue
            # A corrupt source cannot route two incompatible rows under one identity.
            # Leave its source records intact and keep independent categories available.
            if len({item.event_id for item in rows}) != len(rows):
                unavailable.add(category)
                continue
            for item in rows:
                events.append(
                    replace(
                        item, summary=item.summary[:95] + "…", has_full_summary=True
                    )
                    if len(item.summary) > 96
                    else item
                )
        return events

    def _lake_sources(
        self,
    ) -> dict[
        CorporateCategory, Callable[[_LakeCalendarContext], list[CalendarEventItemView]]
    ]:
        return {
            "dividend": self._collect_dividend_events,
            "share_unlock": self._collect_share_unlock_events,
            "earnings": self._collect_earnings_events,
            "repurchase": self._collect_repurchase_events,
            "holder_trade": self._collect_holder_trade_events,
        }

    def get_calendar_detail(
        self,
        *,
        event_id: str,
        event_date: date,
        category: str,
        clock: QueryClock,
        lake_generation_id: int,
    ) -> CalendarDisclosureDetail:
        """Resolve only the original day, category, visible clock and lake version."""
        require_lake_generation(self._lake.latest_generation_id(), lake_generation_id)
        load = next(
            (fn for key, fn in self._lake_sources().items() if key == category), None
        )
        if load is None:
            raise AppNotFoundError("日历来源不存在")
        ctx = _LakeCalendarContext(
            event_date, event_date, clock, {}, {}, set(), {}, detail=True
        )
        try:
            selected = [e for e in load(ctx) if e.event_id == event_id]
        except _SOURCE_FAILURES as exc:
            raise AppError(
                "披露来源暂不可用",
                category=AppErrorCategory.UNAVAILABLE,
                error_code="CALENDAR_SOURCE_UNAVAILABLE",
            ) from exc
        require_lake_generation(self._lake.latest_generation_id(), lake_generation_id)
        if len(selected) != 1:
            raise AppNotFoundError("该披露已不可用。请重新选择")
        return CalendarDisclosureDetail(
            event_id,
            selected[0].summary,
            lake_generation_id,
            selected[0].unlock_batches,
        )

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
        generation = self._lake.latest_generation_id()
        ref_date = resolved_clock.as_of_date
        unavailable: set[CalendarGap] = set()
        allowed = {c.strip().lower() for c in categories or () if c.strip()}
        if "unlock" in allowed:
            allowed.add("share_unlock")
        try:
            meta_by_id = {
                row.instrument_id: row for row in self._control.list_instruments()
            }
        except _SOURCE_FAILURES:
            unavailable.add("instruments")
            meta_by_id = {}
        try:
            shares_by_iid, ever_held, plan_by_iid = (
                self._collect_holding_and_plan_state(
                    clock=resolved_clock,
                    account_id=account_id,
                )
            )
        except _SOURCE_FAILURES:
            unavailable.add("holdings")
            shares_by_iid, ever_held, plan_by_iid = {}, set(), {}

        events: list[CalendarEventItemView] = []
        # Source 1: Lake v2 corporate events (strictly PIT via resolved_clock)
        events.extend(
            self._collect_lake_events(
                categories=allowed,
                unavailable=unavailable,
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
        try:
            custom_rows = self._market_store.list_calendar_custom_events(
                start_date=start_date.isoformat(),
                end_date=end_date.isoformat(),
            )
        except _SOURCE_FAILURES:
            unavailable.add("personal")
            custom_rows = ()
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

        if allowed:
            expanded_cats = set(allowed)
            include_macro_source = "macro" in allowed
            include_custom_source = "personal" in allowed
            if include_macro_source:
                expanded_cats.update({"fomc", "lpr", "cpi_ppi", "pmi"})
            events = [
                ev
                for ev in events
                if ev.category.lower() in expanded_cats
                or (include_macro_source and ev.source == "macro_calendar")
                or (include_custom_source and ev.source == "custom")
            ]
        if "holdings" in unavailable:
            events = (
                []
                if holdings_only
                else [
                    replace(
                        e,
                        holding_alert_status="unknown",
                        holding_alert_active=None,
                        current_shares=None,
                        estimated_dividend_payout=None,
                    )
                    if e.instrument_id is not None
                    else e
                    for e in events
                ]
            )
        elif holdings_only:
            events = [ev for ev in events if ev.holding_alert_status != "none"]

        events.sort(
            key=lambda ev: (
                ev.event_date,
                _SOURCE_ORDER[ev.source],
                ev.event_id,
            )
        )
        partial = bool(unavailable - {"prices", "instruments"})
        active_alerts = sum(1 for ev in events if ev.holding_alert_active)
        exited_events = sum(1 for ev in events if ev.holding_alert_status == "exited")
        require_lake_generation(self._lake.latest_generation_id(), generation)
        return MarketsCalendarView(
            lake_generation_id=generation,
            start_date=start_date,
            end_date=end_date,
            clock=resolved_clock,
            events=tuple(events),
            active_holding_alert_count=None if partial else active_alerts,
            exited_holding_event_count=None if partial else exited_events,
            unavailable_sources=tuple(sorted(unavailable)),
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
