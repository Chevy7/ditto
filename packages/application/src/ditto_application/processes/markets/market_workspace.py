"""Watchlist CRUD, legacy migration, observations & Chart dual-temporal context."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Literal
from uuid import uuid4

from dishka import Provider, Scope, provide
from ditto_data.lake.query_service import LakeQueryService
from ditto_data.state.control_store import StateControlStore
from ditto_execution.contracts import (
    InstrumentObservationRecord,
    MarketWorkspaceStorePort,
    SignalExecutionPlanRecord,
    SignalExecutionPlanStorePort,
    WatchlistItemRecord,
)
from ditto_kernel.query_clock import QueryClock
from ditto_portfolio.account_ledger import AccountEventJournalPort
from ditto_portfolio.signal_execution_plan import (
    ConfirmedPendingLeg,
    SignalExecutionPlan,
    SignalPlanFillLeg,
    SignalPlanProgress,
    compute_plan_progress,
)
from ditto_strategy.spec_v3.store import (
    EodSignalV3StorePort,
    ScreenerV2StorePort,
    SQLiteEodSignalV3Store,
    SQLiteScreenerV2Store,
)

from ditto_application.exceptions import AppCommandError, AppNotFoundError
from ditto_application.processes.markets.calendar_workspace import (
    MarketsCalendarService,
)

__all__ = [
    "CreateObservationCommand",
    "DualContextCandidateView",
    "DualContextPlanProgressView",
    "DualContextTemporalTriad",
    "DualContextTodayPlanView",
    "ImportLegacyWatchlistResult",
    "InstrumentDualContextView",
    "LegacyWatchlistItemInput",
    "MarketWorkspaceProcessProvider",
    "MarketWorkspaceService",
    "UpsertWatchlistItemCommand",
    "WatchlistItemView",
]

_WEEKEND_START = 5


@dataclass(frozen=True, slots=True)
class DualContextTemporalTriad:
    """Observation / basis-close / earliest-executable date triad."""

    observation_date: str
    basis_close_date: str
    earliest_executable_date: str


@dataclass(frozen=True, slots=True)
class DualContextPlanProgressView:
    """Live multi-fill execution progress summary shared with Watchlist & Chart."""

    plan_id: str
    account_id: str
    side: Literal["buy", "sell"]
    planned_shares: int
    booked_shares: int
    confirmed_pending_shares: int
    remaining_shares: int
    active_leg_count: int
    status: str
    progress_label: str
    has_confirmed_pending: bool


@dataclass(frozen=True, slots=True)
class WatchlistItemView:
    """Persisted watchlist row enriched with metadata & today plan progress."""

    instrument_id: int
    ts_code: str
    name: str
    asset_class: str
    sort_order: int
    planned_entry: float | None
    planned_stop: float | None
    planned_target: float | None
    thesis: str
    invalidation_condition: str
    created_at: datetime
    updated_at: datetime
    today_plan_progress: DualContextPlanProgressView | None = None


@dataclass(frozen=True, slots=True)
class UpsertWatchlistItemCommand:
    """Create or update one watchlist item in ``trading.sqlite``."""

    instrument_id: int
    sort_order: int = 0
    planned_entry: float | None = None
    planned_stop: float | None = None
    planned_target: float | None = None
    thesis: str = ""
    invalidation_condition: str = ""


@dataclass(frozen=True, slots=True)
class LegacyWatchlistItemInput:
    """One browser ``localStorage`` watchlist item to import idempotently."""

    instrument_id: int
    sort_order: int = 0
    planned_entry: float | None = None
    planned_stop: float | None = None
    planned_target: float | None = None
    thesis: str = ""
    invalidation_condition: str = ""


@dataclass(frozen=True, slots=True)
class ImportLegacyWatchlistResult:
    """Outcome of idempotent browser ``localStorage`` -> SQLite migration."""

    imported_count: int
    skipped_count: int
    items: tuple[WatchlistItemView, ...]


@dataclass(frozen=True, slots=True)
class CreateObservationCommand:
    """Create an independent dual-temporal instrument observation."""

    instrument_id: int
    basis_close_date: str
    earliest_executable_date: str
    source_view: str = "chart"
    thesis: str = ""
    invalidation_condition: str = ""
    observation_id: str | None = None


@dataclass(frozen=True, slots=True)
class DualContextCandidateView:
    """Tomorrow/observation candidate object on Chart dual-context."""

    source: Literal["screener", "observation", "watchlist"]
    temporal_context: DualContextTemporalTriad
    screener_id: str | None = None
    screener_name: str | None = None
    rank: int | None = None
    prev_rank: int | None = None
    stay_days: int | None = None
    entry_rank_threshold: int | None = None
    exit_rank_threshold: int | None = None
    score: float | None = None
    planned_entry: float | None = None
    planned_stop: float | None = None
    planned_target: float | None = None
    thesis: str = ""
    invalidation_condition: str = ""
    latest_observation_id: str | None = None


@dataclass(frozen=True, slots=True)
class DualContextTodayPlanView:
    """Existing today execution plan / signal object on Chart dual-context."""

    source: Literal["signal_execution_plan", "eod_signal"]
    plan_id: str
    account_id: str | None
    signal_date: str
    basis_close_date: str
    earliest_executable_date: str
    side: Literal["buy", "sell"]
    planned_shares: int | None
    plan_price: Decimal
    stop_price: Decimal | None
    target_price: Decimal | None
    risk_1r: Decimal | None
    status: str
    progress: DualContextPlanProgressView | None = None


@dataclass(frozen=True, slots=True)
class InstrumentDualContextView:
    """Dual-temporal Chart context separating candidate & today-plan objects."""

    instrument_id: int
    ts_code: str
    name: str
    asset_class: str
    is_suspended: bool
    clock: QueryClock
    has_both_objects: bool
    candidate_object: DualContextCandidateView | None
    today_plan_object: DualContextTodayPlanView | None


def _plan_progress_from_record(
    record: SignalExecutionPlanRecord,
) -> DualContextPlanProgressView:
    domain = SignalExecutionPlan(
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
    prog: SignalPlanProgress = compute_plan_progress(domain)
    return DualContextPlanProgressView(
        plan_id=record.plan_id,
        account_id=record.account_id,
        side=record.side,
        planned_shares=prog.planned_shares,
        booked_shares=prog.booked_shares,
        confirmed_pending_shares=prog.confirmed_pending_shares,
        remaining_shares=prog.remaining_shares,
        active_leg_count=prog.active_leg_count,
        status=prog.status,
        progress_label=prog.progress_label,
        has_confirmed_pending=prog.confirmed_pending_shares > 0,
    )


def _validate_iso_date(raw: str, name: str) -> str:
    try:
        return date.fromisoformat(raw.strip()).isoformat()
    except ValueError as exc:
        raise AppCommandError(
            f"{name} must be YYYY-MM-DD, got {raw!r}",
            code="MARKET_WORKSPACE_INVALID",
        ) from exc


class MarketWorkspaceService:
    """SQLite-backed Watchlist, Observations, Legacy Import, & Chart Dual-Context."""

    def __init__(
        self,
        *,
        market_store: MarketWorkspaceStorePort,
        plan_store: SignalExecutionPlanStorePort,
        screener_store: ScreenerV2StorePort,
        signal_store: EodSignalV3StorePort,
        control_store: StateControlStore,
        lake_query: LakeQueryService,
        clock_fn: Callable[[], datetime] | None = None,
    ) -> None:
        self._market_store = market_store
        self._plans = plan_store
        self._screeners = screener_store
        self._signals = signal_store
        self._control = control_store
        self._lake = lake_query
        self._clock_fn = clock_fn if clock_fn is not None else lambda: datetime.now(UTC)

    def _next_trading_day(self, day: date) -> date:
        try:
            return self._control.next_trading_day(day)
        except LookupError:
            cur = day + timedelta(days=1)
            while cur.weekday() >= _WEEKEND_START:
                cur += timedelta(days=1)
            return cur

    def _prev_trading_day(self, day: date) -> date:
        try:
            return self._control.prev_trading_day(day)
        except LookupError:
            cur = day - timedelta(days=1)
            while cur.weekday() >= _WEEKEND_START:
                cur -= timedelta(days=1)
            return cur

    def _resolve_clock(self, clock: QueryClock | None) -> QueryClock:
        if clock is not None:
            return clock
        for key in ("equity_daily", "etf_daily"):
            wm = self._control.get_watermark(key)
            if wm is not None and wm.latest_business_date is not None:
                return QueryClock.post_close(wm.latest_business_date)
        return QueryClock.post_close(self._clock_fn().date())

    def _hydrate_watchlist(
        self,
        records: Sequence[WatchlistItemRecord],
        *,
        account_id: str | None = None,
    ) -> tuple[WatchlistItemView, ...]:
        if not records:
            return ()
        meta_by_id = {
            row.instrument_id: row
            for row in self._control.list_instruments(
                instrument_ids=[r.instrument_id for r in records]
            )
        }
        plan_by_iid: dict[int, DualContextPlanProgressView] = {}
        for plan in self._plans.list_plans(account_id=account_id):
            if plan.instrument_id not in plan_by_iid:
                plan_by_iid[plan.instrument_id] = _plan_progress_from_record(plan)

        out: list[WatchlistItemView] = []
        for rec in records:
            meta = meta_by_id.get(rec.instrument_id)
            ts_code = meta.ts_code if meta is not None else f"{rec.instrument_id:06d}"
            name = meta.name if meta is not None else ts_code
            asset_class = meta.asset_class if meta is not None else "stock"
            out.append(
                WatchlistItemView(
                    instrument_id=rec.instrument_id,
                    ts_code=ts_code,
                    name=name,
                    asset_class=asset_class,
                    sort_order=rec.sort_order,
                    planned_entry=rec.planned_entry,
                    planned_stop=rec.planned_stop,
                    planned_target=rec.planned_target,
                    thesis=rec.thesis,
                    invalidation_condition=rec.invalidation_condition,
                    created_at=rec.created_at,
                    updated_at=rec.updated_at,
                    today_plan_progress=plan_by_iid.get(rec.instrument_id),
                )
            )
        return tuple(out)

    def list_watchlist_items(
        self,
        *,
        account_id: str | None = None,
    ) -> tuple[WatchlistItemView, ...]:
        """Return persisted watchlist items with metadata & live plan progress."""
        rows = self._market_store.list_watchlist_items()
        return self._hydrate_watchlist(rows, account_id=account_id)

    def upsert_watchlist_item(
        self, command: UpsertWatchlistItemCommand
    ) -> WatchlistItemView:
        """Insert or update one watchlist item in ``trading.sqlite``."""
        if command.instrument_id <= 0:
            raise AppCommandError(
                "instrument_id must be positive", code="WATCHLIST_INVALID"
            )
        now = self._clock_fn()
        saved = self._market_store.upsert_watchlist_item(
            WatchlistItemRecord(
                instrument_id=command.instrument_id,
                sort_order=command.sort_order,
                planned_entry=command.planned_entry,
                planned_stop=command.planned_stop,
                planned_target=command.planned_target,
                thesis=command.thesis.strip(),
                invalidation_condition=command.invalidation_condition.strip(),
                created_at=now,
                updated_at=now,
            )
        )
        return self._hydrate_watchlist((saved,))[0]

    def batch_upsert_watchlist_items(
        self, commands: Sequence[UpsertWatchlistItemCommand]
    ) -> tuple[WatchlistItemView, ...]:
        """Validate all items and atomically upsert them in one transaction."""
        now = self._clock_fn()
        records: list[WatchlistItemRecord] = []
        for cmd in commands:
            if cmd.instrument_id <= 0:
                raise AppCommandError(
                    "instrument_id must be positive", code="WATCHLIST_INVALID"
                )
            records.append(
                WatchlistItemRecord(
                    instrument_id=cmd.instrument_id,
                    sort_order=cmd.sort_order,
                    planned_entry=cmd.planned_entry,
                    planned_stop=cmd.planned_stop,
                    planned_target=cmd.planned_target,
                    thesis=cmd.thesis.strip(),
                    invalidation_condition=cmd.invalidation_condition.strip(),
                    created_at=now,
                    updated_at=now,
                )
            )
        all_rows = self._market_store.batch_upsert_watchlist_items(tuple(records))
        return self._hydrate_watchlist(all_rows)

    def delete_watchlist_item(self, instrument_id: int) -> bool:
        """Delete one watchlist item; raise AppNotFoundError if absent."""
        deleted = self._market_store.delete_watchlist_item(instrument_id)
        if not deleted:
            raise AppNotFoundError(f"watchlist item not found: {instrument_id}")
        return True

    def import_legacy_watchlist(
        self, items: Sequence[LegacyWatchlistItemInput]
    ) -> ImportLegacyWatchlistResult:
        """Idempotently migrate browser ``localStorage`` watchlist into SQLite."""
        now = self._clock_fn()
        records: list[WatchlistItemRecord] = []
        for idx, item in enumerate(items):
            if item.instrument_id <= 0:
                raise AppCommandError(
                    "instrument_id must be positive", code="WATCHLIST_INVALID"
                )
            records.append(
                WatchlistItemRecord(
                    instrument_id=item.instrument_id,
                    sort_order=item.sort_order if item.sort_order >= 0 else idx,
                    planned_entry=item.planned_entry,
                    planned_stop=item.planned_stop,
                    planned_target=item.planned_target,
                    thesis=item.thesis.strip(),
                    invalidation_condition=item.invalidation_condition.strip(),
                    created_at=now,
                    updated_at=now,
                )
            )
        imported, skipped, all_rows = self._market_store.import_legacy_watchlist_items(
            tuple(records)
        )
        return ImportLegacyWatchlistResult(
            imported_count=imported,
            skipped_count=skipped,
            items=self._hydrate_watchlist(all_rows),
        )

    def list_observations(
        self,
        *,
        instrument_id: int | None = None,
        limit: int = 100,
    ) -> tuple[InstrumentObservationRecord, ...]:
        """List saved independent instrument observations newest first."""
        return self._market_store.list_observations(
            instrument_id=instrument_id,
            limit=limit,
        )

    def create_observation(
        self, command: CreateObservationCommand
    ) -> InstrumentObservationRecord:
        """Persist an independent instrument observation with temporal dates."""
        if command.instrument_id <= 0:
            raise AppCommandError(
                "instrument_id must be positive", code="OBSERVATION_INVALID"
            )
        basis = _validate_iso_date(command.basis_close_date, "basis_close_date")
        earliest = _validate_iso_date(
            command.earliest_executable_date, "earliest_executable_date"
        )
        obs_id = (command.observation_id or f"obs:{uuid4().hex[:16]}").strip()
        record = InstrumentObservationRecord(
            observation_id=obs_id,
            instrument_id=command.instrument_id,
            observation_ts=self._clock_fn(),
            basis_close_date=basis,
            earliest_executable_date=earliest,
            source_view=command.source_view.strip() or "chart",
            thesis=command.thesis.strip(),
            invalidation_condition=command.invalidation_condition.strip(),
        )
        return self._market_store.save_observation(record)

    def delete_observation(self, observation_id: str) -> bool:
        """Delete one observation; raise AppNotFoundError if absent."""
        deleted = self._market_store.delete_observation(observation_id)
        if not deleted:
            raise AppNotFoundError(f"observation not found: {observation_id}")
        return True

    def _is_instrument_suspended(
        self, instrument_id: int, *, clock: QueryClock
    ) -> bool:
        try:
            df = self._lake.query(
                "equity_daily",
                clock=clock,
                instrument_ids=[instrument_id],
            )
        except (FileNotFoundError, LookupError, OSError):
            return False
        if df.is_empty() or "is_suspended" not in df.columns:
            return False
        latest = df.sort("trade_date").tail(1).to_dicts()[0]
        return bool(latest.get("is_suspended"))

    def _resolve_candidate_object(
        self,
        instrument_id: int,
        *,
        clock: QueryClock,
    ) -> DualContextCandidateView | None:
        as_of = clock.as_of_date
        wl_item = self._market_store.get_watchlist_item(instrument_id)
        latest_obs_list = self._market_store.list_observations(
            instrument_id=instrument_id, limit=1
        )
        latest_obs = latest_obs_list[0] if latest_obs_list else None

        screener_hit = None
        screener_snap = None
        # Strict PIT visibility: PRE_OPEN(D) sees PRE_OPEN(<=D) and POST_CLOSE(<D);
        # POST_CLOSE(D) sees both PRE_OPEN(<=D) and POST_CLOSE(<=D).
        post_close_cutoff = (
            as_of - timedelta(days=1) if clock.phase == "PRE_OPEN" else as_of
        )
        visible_runs = list(
            self._screeners.list_runs_on_or_before(
                post_close_cutoff, as_of_phase="POST_CLOSE", limit=20
            )
        ) + list(
            self._screeners.list_runs_on_or_before(
                as_of, as_of_phase="PRE_OPEN", limit=20
            )
        )
        visible_runs.sort(
            key=lambda snap: (
                snap.trade_date,
                1 if snap.as_of_phase == "POST_CLOSE" else 0,
                snap.created_at,
            ),
            reverse=True,
        )
        for snap in visible_runs:
            match = next(
                (c for c in snap.candidates if c.instrument_id == instrument_id),
                None,
            )
            if match is not None:
                screener_hit = match
                screener_snap = snap
                break

        if screener_hit is not None and screener_snap is not None:
            ctx = screener_snap.temporal_context
            triad = (
                DualContextTemporalTriad(
                    observation_date=ctx.observation_date.isoformat(),
                    basis_close_date=ctx.basis_close_date.isoformat(),
                    earliest_executable_date=ctx.earliest_executable_date.isoformat(),
                )
                if ctx is not None
                else DualContextTemporalTriad(
                    observation_date=screener_snap.trade_date.isoformat(),
                    basis_close_date=screener_snap.trade_date.isoformat(),
                    earliest_executable_date=self._next_trading_day(
                        screener_snap.trade_date
                    ).isoformat(),
                )
            )
            return DualContextCandidateView(
                source="screener",
                temporal_context=triad,
                screener_id=screener_snap.screener_id,
                screener_name=screener_snap.screener_name,
                rank=screener_hit.rank,
                prev_rank=screener_hit.prev_rank,
                stay_days=screener_hit.stay_days,
                entry_rank_threshold=(
                    screener_hit.entry_rank_threshold
                    if screener_hit.entry_rank_threshold is not None
                    else screener_snap.entry_rank_threshold
                ),
                exit_rank_threshold=(
                    screener_hit.exit_rank_threshold
                    if screener_hit.exit_rank_threshold is not None
                    else screener_snap.exit_rank_threshold
                ),
                score=screener_hit.score,
                planned_entry=wl_item.planned_entry if wl_item is not None else None,
                planned_stop=wl_item.planned_stop if wl_item is not None else None,
                planned_target=wl_item.planned_target if wl_item is not None else None,
                thesis=(
                    latest_obs.thesis
                    if latest_obs is not None and latest_obs.thesis
                    else (wl_item.thesis if wl_item is not None else "")
                ),
                invalidation_condition=(
                    latest_obs.invalidation_condition
                    if latest_obs is not None and latest_obs.invalidation_condition
                    else (wl_item.invalidation_condition if wl_item is not None else "")
                ),
                latest_observation_id=(
                    latest_obs.observation_id if latest_obs is not None else None
                ),
            )
        if latest_obs is not None:
            return DualContextCandidateView(
                source="observation",
                temporal_context=DualContextTemporalTriad(
                    observation_date=latest_obs.observation_ts.date().isoformat(),
                    basis_close_date=latest_obs.basis_close_date,
                    earliest_executable_date=latest_obs.earliest_executable_date,
                ),
                planned_entry=wl_item.planned_entry if wl_item is not None else None,
                planned_stop=wl_item.planned_stop if wl_item is not None else None,
                planned_target=wl_item.planned_target if wl_item is not None else None,
                thesis=latest_obs.thesis,
                invalidation_condition=latest_obs.invalidation_condition,
                latest_observation_id=latest_obs.observation_id,
            )
        if wl_item is not None:
            as_of_iso = as_of.isoformat()
            return DualContextCandidateView(
                source="watchlist",
                temporal_context=DualContextTemporalTriad(
                    observation_date=as_of_iso,
                    basis_close_date=as_of_iso,
                    earliest_executable_date=self._next_trading_day(as_of).isoformat(),
                ),
                planned_entry=wl_item.planned_entry,
                planned_stop=wl_item.planned_stop,
                planned_target=wl_item.planned_target,
                thesis=wl_item.thesis,
                invalidation_condition=wl_item.invalidation_condition,
            )
        return None

    def _resolve_today_plan_object(
        self,
        instrument_id: int,
        *,
        clock: QueryClock,
        account_id: str | None,
    ) -> DualContextTodayPlanView | None:
        as_of = clock.as_of_date
        as_of_iso = as_of.isoformat()
        is_pre_open = clock.phase == "PRE_OPEN"
        plans = [
            p
            for p in self._plans.list_plans(
                account_id=account_id,
                instrument_id=instrument_id,
            )
            if (
                p.signal_date < as_of_iso if is_pre_open else p.signal_date <= as_of_iso
            )
        ]
        if plans:
            chosen = next(
                (p for p in plans if p.earliest_executable_date == as_of_iso),
                plans[0],
            )
            progress = _plan_progress_from_record(chosen)
            return DualContextTodayPlanView(
                source="signal_execution_plan",
                plan_id=chosen.plan_id,
                account_id=chosen.account_id,
                signal_date=chosen.signal_date,
                basis_close_date=chosen.basis_close_date,
                earliest_executable_date=chosen.earliest_executable_date,
                side=chosen.side,
                planned_shares=chosen.planned_shares,
                plan_price=chosen.plan_price,
                stop_price=chosen.stop_price,
                target_price=chosen.target_price,
                risk_1r=chosen.risk_1r,
                status=chosen.status,
                progress=progress,
            )
        prev_day = self._prev_trading_day(as_of)
        # PRE_OPEN(D) must never read date-D POST_CLOSE Wave 2 signals!
        sig_days = (prev_day,) if is_pre_open else (as_of, prev_day)
        for sig_day in sig_days:
            for pkg in self._signals.list_by_date(sig_day):
                sig_item = next(
                    (
                        i
                        for i in pkg.items
                        if i.instrument_id == instrument_id
                        and i.direction in ("buy", "sell")
                    ),
                    None,
                )
                if sig_item is not None:
                    side: Literal["buy", "sell"] = (
                        "buy" if sig_item.direction == "buy" else "sell"
                    )
                    return DualContextTodayPlanView(
                        source="eod_signal",
                        plan_id=sig_item.signal_id,
                        account_id=account_id,
                        signal_date=pkg.signal_date.isoformat(),
                        basis_close_date=pkg.signal_date.isoformat(),
                        earliest_executable_date=pkg.intended_trade_date.isoformat(),
                        side=side,
                        planned_shares=None,
                        plan_price=Decimal(str(sig_item.reference_price)),
                        stop_price=None,
                        target_price=None,
                        risk_1r=None,
                        status="pending",
                        progress=None,
                    )
        return None

    def get_instrument_dual_context(
        self,
        instrument_id: int,
        *,
        clock: QueryClock | None = None,
        account_id: str | None = None,
    ) -> InstrumentDualContextView:
        """Return candidate_object and today_plan_object (optional) for Chart."""
        if instrument_id <= 0:
            raise AppCommandError(
                "instrument_id must be positive", code="DUAL_CONTEXT_INVALID"
            )
        resolved_clock = self._resolve_clock(clock)

        meta = self._control.get_instrument(instrument_id)
        ts_code = meta.ts_code if meta is not None else f"{instrument_id:06d}"
        name = meta.name if meta is not None else ts_code
        asset_class = meta.asset_class if meta is not None else "stock"
        is_suspended = self._is_instrument_suspended(
            instrument_id, clock=resolved_clock
        )

        candidate_obj = self._resolve_candidate_object(
            instrument_id, clock=resolved_clock
        )
        today_plan_obj = self._resolve_today_plan_object(
            instrument_id, clock=resolved_clock, account_id=account_id
        )
        return InstrumentDualContextView(
            instrument_id=instrument_id,
            ts_code=ts_code,
            name=name,
            asset_class=asset_class,
            is_suspended=is_suspended,
            clock=resolved_clock,
            has_both_objects=(candidate_obj is not None and today_plan_obj is not None),
            candidate_object=candidate_obj,
            today_plan_object=today_plan_obj,
        )


class MarketWorkspaceProcessProvider(Provider):
    """Dishka provider binding N3B Calendar & Market Workspace services."""

    scope = Scope.APP

    @provide
    def markets_calendar_service(
        self,
        lake_query: LakeQueryService,
        control_store: StateControlStore,
        account_journal: AccountEventJournalPort,
        plan_store: SignalExecutionPlanStorePort,
        market_store: MarketWorkspaceStorePort,
    ) -> MarketsCalendarService:
        """Provide 3-source PIT Markets Event Calendar & personal events service."""
        return MarketsCalendarService(
            lake_query=lake_query,
            control_store=control_store,
            account_journal=account_journal,
            plan_store=plan_store,
            market_store=market_store,
            clock_fn=lambda: datetime.now(UTC),
        )

    @provide
    def market_workspace_service(
        self,
        market_store: MarketWorkspaceStorePort,
        plan_store: SignalExecutionPlanStorePort,
        screener_store: SQLiteScreenerV2Store,
        signal_store: SQLiteEodSignalV3Store,
        control_store: StateControlStore,
        lake_query: LakeQueryService,
    ) -> MarketWorkspaceService:
        """Provide Watchlist CRUD, legacy import, observations & Chart dual-context."""
        return MarketWorkspaceService(
            market_store=market_store,
            plan_store=plan_store,
            screener_store=screener_store,
            signal_store=signal_store,
            control_store=control_store,
            lake_query=lake_query,
            clock_fn=lambda: datetime.now(UTC),
        )
