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
    "BlindReplaySessionRecord",
    "BrokerEventDataPort",
    "CalendarCustomEventRecord",
    "ConfirmedPendingLegRecord",
    "FalsifiedHypothesisRecord",
    "InstrumentObservationRecord",
    "MarketWorkspaceStorePort",
    "OrderDraftBatchRecord",
    "PrivateResearchNoteRecord",
    "ResearchStudyDraftRecord",
    "ResearchWorkspaceStorePort",
    "SavedComparisonEvidenceRecord",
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
    ticker: str = ""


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
        *,
        expected_version: int | None = None,
    ) -> SignalExecutionPlanRecord:
        """Atomically persist plan header & fill legs with optional version CAS."""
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

    def import_legacy_watchlist_items(
        self,
        items: tuple[WatchlistItemRecord, ...],
    ) -> tuple[int, int, tuple[WatchlistItemRecord, ...]]:
        """Idempotently import legacy watchlist items without overwriting."""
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


type StudyQuestionType = Literal[
    "crash_breadth",
    "holding_inversion",
    "concentration",
    "custom",
]
type StudyValidationScope = Literal[
    "all_crash_3of3",
    "failed_only_2of3",
    "inversion_pair",
    "full",
]
type BlindReplayCaliber = Literal[
    "first_observation",
    "rewind_review",
    "retry_practice",
]


@dataclass(frozen=True, slots=True)
class ResearchStudyDraftRecord:
    """Persisted factor study draft in ``research_study_drafts``."""

    study_id: str
    preset_key: str
    formula: str
    universe_scope: str
    date_start: str
    date_end: str
    cost_bps: float
    question_type: StudyQuestionType
    regime_highlight: str | None
    validation_scope: StudyValidationScope
    ablated_months_json: str
    observation_months_json: str
    active_month: str | None
    trial_max_weight: float | None
    checked_at: str | None
    origin_snapshot_json: str
    updated_at: datetime


@dataclass(frozen=True, slots=True)
class FalsifiedHypothesisRecord:
    """Persisted archived falsified factor hypothesis in ``falsified_hypotheses``."""

    hypothesis_id: str
    formula: str
    universe_scope: str
    evidence_summary: str
    archived_date: str
    created_at: datetime


@dataclass(frozen=True, slots=True)
class SavedComparisonEvidenceRecord:
    """Persisted multi-run comparison evidence in ``saved_comparison_evidence``."""

    evidence_id: str
    baseline_run_id: str
    variant_run_id: str
    active_tab: str
    cursor_date: str | None
    zoom_start: str | None
    zoom_end: str | None
    snapshot_readings_json: str
    user_judgment: str
    created_at: datetime


@dataclass(frozen=True, slots=True)
class PrivateResearchNoteRecord:
    """Persisted snapshot-bound private research note in ``private_research_notes``."""

    note_id: str
    snapshot_as_of_date: str
    subject_type: str
    subject_id: str
    content: str
    updated_at: datetime


@dataclass(frozen=True, slots=True)
class BlindReplaySessionRecord:
    """Persisted anti-peeking blind replay session in ``blind_replay_sessions``."""

    session_id: str
    account_id: str
    trade_ref: str
    instrument_id: int
    entry_bar_index: int
    replay_seen_watermark: int
    step_drafts_json: str
    locked_decision_json: str | None
    judgment_caliber: BlindReplayCaliber | None
    revealed_outcome_json: str | None
    bars_snapshot_json: str
    attempt_number: int
    created_at: datetime
    updated_at: datetime
    ticker: str = ""


class ResearchWorkspaceStorePort(Protocol):
    """Persistence port for research drafts, hypotheses, evidence, notes, & replay."""

    def list_study_drafts(
        self,
        *,
        preset_key: str | None = None,
    ) -> tuple[ResearchStudyDraftRecord, ...]:
        """List study drafts ordered by ``updated_at DESC, study_id ASC``."""
        ...

    def get_study_draft(self, study_id: str) -> ResearchStudyDraftRecord | None:
        """Return one study draft by ``study_id``."""
        ...

    def upsert_study_draft(
        self, record: ResearchStudyDraftRecord
    ) -> ResearchStudyDraftRecord:
        """Insert or update one study draft."""
        ...

    def delete_study_draft(self, study_id: str) -> bool:
        """Delete one study draft; return True if a row was removed."""
        ...

    def list_falsified_hypotheses(self) -> tuple[FalsifiedHypothesisRecord, ...]:
        """List falsified hypotheses ordered newest archived first."""
        ...

    def get_falsified_hypothesis(
        self, hypothesis_id: str
    ) -> FalsifiedHypothesisRecord | None:
        """Return one falsified hypothesis by ``hypothesis_id``."""
        ...

    def save_falsified_hypothesis(
        self, record: FalsifiedHypothesisRecord
    ) -> FalsifiedHypothesisRecord:
        """Insert or update one falsified hypothesis."""
        ...

    def delete_falsified_hypothesis(self, hypothesis_id: str) -> bool:
        """Delete one falsified hypothesis; return True if a row was removed."""
        ...

    def list_comparison_evidences(
        self,
        *,
        baseline_run_id: str | None = None,
        variant_run_id: str | None = None,
    ) -> tuple[SavedComparisonEvidenceRecord, ...]:
        """List saved comparison evidences newest first."""
        ...

    def get_comparison_evidence(
        self, evidence_id: str
    ) -> SavedComparisonEvidenceRecord | None:
        """Return one saved comparison evidence by ``evidence_id``."""
        ...

    def save_comparison_evidence(
        self, record: SavedComparisonEvidenceRecord
    ) -> SavedComparisonEvidenceRecord:
        """Insert or update one saved comparison evidence."""
        ...

    def delete_comparison_evidence(self, evidence_id: str) -> bool:
        """Delete one saved comparison evidence; return True if a row was removed."""
        ...

    def list_private_notes(
        self,
        *,
        snapshot_as_of_date: str | None = None,
        subject_type: str | None = None,
        subject_id: str | None = None,
    ) -> tuple[PrivateResearchNoteRecord, ...]:
        """List private research notes matching optional snapshot/subject filters."""
        ...

    def get_private_note(self, note_id: str) -> PrivateResearchNoteRecord | None:
        """Return one private research note by ``note_id``."""
        ...

    def upsert_private_note(
        self, record: PrivateResearchNoteRecord
    ) -> PrivateResearchNoteRecord:
        """Insert or update one private research note."""
        ...

    def delete_private_note(self, note_id: str) -> bool:
        """Delete one private research note; return True if a row was removed."""
        ...

    def list_blind_replay_sessions(
        self,
        *,
        account_id: str | None = None,
        instrument_id: int | None = None,
    ) -> tuple[BlindReplaySessionRecord, ...]:
        """List blind replay sessions newest updated first."""
        ...

    def get_blind_replay_session(
        self, session_id: str
    ) -> BlindReplaySessionRecord | None:
        """Return one blind replay session by ``session_id``."""
        ...

    def upsert_blind_replay_session(
        self, record: BlindReplaySessionRecord
    ) -> BlindReplaySessionRecord:
        """Insert or update one blind replay session."""
        ...
