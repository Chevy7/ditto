"""Execution domain contracts — Protocol definitions for execution consumers."""

from __future__ import annotations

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
from ditto_execution.models import BrokerEventRecord

__all__ = [
    "BrokerEventDataPort",
    "ConfirmedPendingLegRecord",
    "OrderDraftBatchRecord",
    "SignalExecutionPlanRecord",
    "SignalExecutionPlanStorePort",
    "SignalPlanFillLegRecord",
    "TradeAuditor",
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


class BrokerEventDataPort(Protocol):
    """券商事件窄 Port — 标准化 broker gateway event CRUD."""

    def save_broker_event(self, record: BrokerEventRecord) -> None:
        """保存标准化券商事件."""
        ...

    def list_broker_events(
        self,
        run_id: str,
        *,
        event_type: str | None = None,
        order_id: str | None = None,
        broker_order_id: str | None = None,
        fill_id: str | None = None,
        start_date: str | None = None,
        end_date: str | None = None,
    ) -> list[BrokerEventRecord]:
        """按运行、事件类型、关联键和日期查询标准化券商事件."""
        ...


@dataclass(frozen=True, slots=True)
class ConfirmedPendingLegRecord:
    """Persisted confirmed-but-unbooked fill leg snapshot inside a plan."""

    shares: int
    price: Decimal
    executed_at: str
    confirmed_at: datetime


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
    ) -> tuple[SignalExecutionPlanRecord, ...]:
        """List execution plans matching optional filters."""
        ...

    def save_plan(
        self,
        plan: SignalExecutionPlanRecord,
    ) -> SignalExecutionPlanRecord:
        """Atomically persist plan header & fill legs (never deletes leg rows)."""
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
