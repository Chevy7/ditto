"""Execution domain contracts — Protocol definitions for execution consumers."""

from __future__ import annotations

from contextlib import AbstractContextManager
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Literal, Protocol, runtime_checkable

from ditto_execution.audit.models import (
    PreTradeDecisionPayload,
    RepairExecutionPayload,
    RiskDecisionPayload,
    RiskScanPayload,
    TradeFillPayload,
)

__all__ = [
    "CalendarCustomEventRecord",
    "ConfirmedPendingLegRecord",
    "InstrumentObservationRecord",
    "MarketWorkspaceStorePort",
    "OrderDraftBatchRecord",
    "SignalExecutionPlanRecord",
    "SignalExecutionPlanStorePort",
    "SignalPlanFillLegRecord",
    "TradeAuditor",
    "WatchlistItemRecord",
]


@runtime_checkable
class TradeAuditor(Protocol):
    """交易审计接口 — 记录执行审计日志."""

    def save_risk_log(self, run_id: str, records: tuple[RiskScanPayload, ...]) -> int:
        """保存风控扫描审计日志."""
        ...

    def save_pre_trade_log(
        self,
        run_id: str,
        records: tuple[PreTradeDecisionPayload, ...],
    ) -> int:
        """保存盘前决策审计日志."""
        ...

    def save_trade_fill_log(
        self,
        run_id: str,
        records: tuple[TradeFillPayload, ...],
    ) -> int:
        """保存成交审计日志."""
        ...

    def save_risk_decision(
        self,
        run_id: str,
        records: tuple[RiskDecisionPayload, ...],
    ) -> int:
        """保存风控决策审计记录（accept/reject/modify）."""
        ...

    def save_repair_execution_log(
        self,
        run_id: str,
        records: tuple[RepairExecutionPayload, ...],
    ) -> int:
        """保存对账修复执行审计记录."""
        ...


@dataclass(frozen=True, slots=True)
class ConfirmedPendingLegRecord:
    """Persisted confirmed-but-unbooked fill leg snapshot inside a plan."""

    shares: int
    price: Decimal
    executed_at: str
    confirmed_at: datetime


@dataclass(frozen=True, slots=True)
class SignalPlanMetadataRecord:
    """Backward-compatible plan metadata persisted in ``confirmed_pending_json``."""

    signal_id: str | None = None
    strategy_id: str | None = None
    stopped_remaining_shares: int = 0
    stopped_remaining_reason: str | None = None
    stopped_at: datetime | None = None


@dataclass(frozen=True, slots=True)
class SignalPlanFillLegRecord:
    """Persisted fill leg row in ``signal_plan_fill_legs`` (append + status only)."""

    leg_id: str
    plan_id: str
    leg_seq: int
    manual_entry_id: str
    shares: int
    price: Decimal
    executed_at: str
    status: Literal["active", "reversed"]
    reversal_entry_id: str | None
    created_at: datetime


@dataclass(frozen=True, slots=True)
class SignalExecutionPlanRecord:
    """Persisted execution plan aggregate from ``signal_execution_plans`` & legs."""

    plan_id: str
    account_id: str
    signal_date: str
    basis_close_date: str
    earliest_executable_date: str
    instrument_id: int
    side: Literal["buy", "sell"]
    planned_shares: int
    plan_price: Decimal
    stop_price: Decimal | None
    target_price: Decimal | None
    risk_1r: Decimal | None
    plan_version: int
    status: Literal["pending", "partially_booked", "fully_booked", "vetoed", "blocked"]
    confirmed_pending: ConfirmedPendingLegRecord | None
    legs: tuple[SignalPlanFillLegRecord, ...]
    created_at: datetime
    updated_at: datetime
    ticker: str = ""
    signal_id: str | None = None
    strategy_id: str | None = None
    stopped_remaining_shares: int = 0
    stopped_remaining_reason: str | None = None
    stopped_at: datetime | None = None


@dataclass(frozen=True, slots=True)
class OrderDraftBatchRecord:
    """Persisted non-ledger batch draft receipt in ``order_draft_batches``."""

    batch_id: str
    account_id: str
    signal_date: str
    items: tuple[dict[str, object], ...]
    cash_summary: dict[str, object]
    created_at: datetime
    updated_at: datetime


class SignalExecutionPlanStorePort(Protocol):
    """Persistence port for signal execution plans, fill legs, and draft batches."""

    def atomic(self) -> AbstractContextManager[None]:
        """Keep plan guard checks and associated writes in one transaction."""
        ...

    def get_plan(self, plan_id: str) -> SignalExecutionPlanRecord | None:
        """Return one execution plan with all fill legs ordered by ``leg_seq``."""
        ...

    def list_plans(
        self,
        *,
        account_id: str | None = None,
        signal_date: str | None = None,
        instrument_id: int | None = None,
        status: str | None = None,
        include_pending_through: str | None = None,
    ) -> tuple[SignalExecutionPlanRecord, ...]:
        """Also include open confirmations through the cutoff across signal dates."""
        ...

    def save_plan(
        self,
        plan: SignalExecutionPlanRecord,
        *,
        expected_version: int | None = None,
    ) -> SignalExecutionPlanRecord:
        """Atomically persist plan header & fill legs with optional version CAS."""
        ...

    def delete_plan(self, plan_id: str) -> bool:
        """Delete an unbooked plan or raise SignalPlanConflictError for booked legs."""
        ...

    def get_draft_batch(self, batch_id: str) -> OrderDraftBatchRecord | None:
        """Return one saved order draft batch by ``batch_id``."""
        ...

    def save_draft_batch(
        self,
        batch: OrderDraftBatchRecord,
    ) -> OrderDraftBatchRecord:
        """Upsert one non-ledger order draft batch."""
        ...

    def list_draft_batches(
        self,
        *,
        account_id: str | None = None,
        signal_date: str | None = None,
        limit: int = 50,
    ) -> tuple[OrderDraftBatchRecord, ...]:
        """List saved non-ledger order draft batches newest first."""
        ...


@dataclass(frozen=True, slots=True)
class WatchlistItemRecord:
    """Persisted user-authored watchlist item row in ``watchlist_items``."""

    instrument_id: int
    sort_order: int
    planned_entry: float | None
    planned_stop: float | None
    planned_target: float | None
    thesis: str
    invalidation_condition: str
    created_at: datetime
    updated_at: datetime
    ticker: str = ""


@dataclass(frozen=True, slots=True)
class InstrumentObservationRecord:
    """Persisted independent instrument observation in ``instrument_observations``."""

    observation_id: str
    instrument_id: int
    observation_ts: datetime
    basis_close_date: str
    earliest_executable_date: str
    source_view: str
    thesis: str
    invalidation_condition: str
    ticker: str = ""


@dataclass(frozen=True, slots=True)
class CalendarCustomEventRecord:
    """Persisted user-authored personal calendar event in ``calendar_custom_events``."""

    event_id: str
    event_date: str
    title: str
    category: str
    instrument_id: int | None
    notes: str
    created_at: datetime
    updated_at: datetime
    ticker: str | None = None


class MarketWorkspaceStorePort(Protocol):
    """Persistence port for watchlist, observations, and personal calendar events."""

    def list_watchlist_items(self) -> tuple[WatchlistItemRecord, ...]:
        """List all watchlist items ordered by ``sort_order ASC, instrument_id ASC``."""
        ...

    def get_watchlist_item(self, instrument_id: int) -> WatchlistItemRecord | None:
        """Return one watchlist item by ``instrument_id``."""
        ...

    def upsert_watchlist_item(self, item: WatchlistItemRecord) -> WatchlistItemRecord:
        """Insert or update one watchlist item."""
        ...

    def batch_upsert_watchlist_items(
        self,
        items: tuple[WatchlistItemRecord, ...],
    ) -> tuple[WatchlistItemRecord, ...]:
        """Atomically insert or update multiple watchlist items in one transaction."""
        ...

    def delete_watchlist_item(self, instrument_id: int) -> bool:
        """Delete one watchlist item; return True if a row was removed."""
        ...

    def list_observations(
        self,
        *,
        instrument_id: int | None = None,
        limit: int = 100,
    ) -> tuple[InstrumentObservationRecord, ...]:
        """List saved instrument observations newest first."""
        ...

    def get_observation(
        self, observation_id: str
    ) -> InstrumentObservationRecord | None:
        """Return one observation by ``observation_id``."""
        ...

    def save_observation(
        self, record: InstrumentObservationRecord
    ) -> InstrumentObservationRecord:
        """Persist one instrument observation."""
        ...

    def delete_observation(self, observation_id: str) -> bool:
        """Delete one observation; return True if a row was removed."""
        ...

    def list_calendar_custom_events(
        self,
        *,
        start_date: str | None = None,
        end_date: str | None = None,
        instrument_id: int | None = None,
    ) -> tuple[CalendarCustomEventRecord, ...]:
        """List custom calendar events ordered by ``event_date ASC, event_id ASC``."""
        ...

    def get_calendar_custom_event(
        self, event_id: str
    ) -> CalendarCustomEventRecord | None:
        """Return one custom calendar event by ``event_id``."""
        ...

    def upsert_calendar_custom_event(
        self, record: CalendarCustomEventRecord
    ) -> CalendarCustomEventRecord:
        """Insert or update one custom calendar event."""
        ...

    def delete_calendar_custom_event(self, event_id: str) -> bool:
        """Delete one custom calendar event; return True if a row was removed."""
        ...
