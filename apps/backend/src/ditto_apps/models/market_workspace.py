"""Strict HTTP DTOs for Watchlist CRUD, Legacy Import, Observations & Dual-Context."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from ditto_apps.models._rate_helpers import map_domain_payload
from ditto_apps.models.system_ops import QueryClockBoundaryResponse

__all__ = [
    "BatchUpsertWatchlistRequest",
    "CreateObservationRequest",
    "DeleteObservationResponse",
    "DeleteWatchlistItemResponse",
    "DualContextCandidateResponse",
    "DualContextPlanProgressResponse",
    "DualContextTemporalTriadResponse",
    "DualContextTodayPlanResponse",
    "ImportLegacyWatchlistItemRequest",
    "ImportLegacyWatchlistRequest",
    "ImportLegacyWatchlistResponse",
    "InstrumentDualContextResponse",
    "InstrumentObservationListResponse",
    "InstrumentObservationResponse",
    "UpsertWatchlistItemRequest",
    "WatchlistItemListResponse",
    "WatchlistItemResponse",
]

_REQUEST_CONFIG = ConfigDict(strict=True, extra="forbid", allow_inf_nan=False)
_RESPONSE_CONFIG = ConfigDict(strict=True, frozen=True, from_attributes=True)


class DualContextPlanProgressResponse(BaseModel):
    """Live multi-fill plan progress summary shared with Watchlist & Chart."""

    model_config = _RESPONSE_CONFIG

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


class WatchlistItemResponse(BaseModel):
    """Persisted watchlist item enriched with metadata & live plan progress."""

    model_config = _RESPONSE_CONFIG

    instrument_id: int
    ticker: str
    name: str
    asset_class: str
    sort_order: int
    planned_entry: float | None
    planned_stop: float | None
    planned_target: float | None
    thesis: str
    invalidation_condition: str
    created_at: datetime = Field(strict=False)
    updated_at: datetime = Field(strict=False)
    today_plan_progress: DualContextPlanProgressResponse | None = None

    @model_validator(mode="before")
    @classmethod
    def _from_domain(cls, data: object) -> object:
        return map_domain_payload(data, renames={"ts_code": "ticker"})


class WatchlistItemListResponse(BaseModel):
    """List of persisted SQLite watchlist items."""

    model_config = _RESPONSE_CONFIG

    items: tuple[WatchlistItemResponse, ...]


class UpsertWatchlistItemRequest(BaseModel):
    """Upsert one watchlist item's price ruler, thesis & invalidation condition."""

    model_config = _REQUEST_CONFIG

    sort_order: int = Field(default=0, ge=0)
    planned_entry: float | None = Field(default=None, gt=0.0, strict=False)
    planned_stop: float | None = Field(default=None, gt=0.0, strict=False)
    planned_target: float | None = Field(default=None, gt=0.0, strict=False)
    thesis: str = Field(default="", max_length=2000)
    invalidation_condition: str = Field(default="", max_length=2000)


class ImportLegacyWatchlistItemRequest(BaseModel):
    """One browser ``localStorage`` watchlist item for idempotent migration."""

    model_config = _REQUEST_CONFIG

    instrument_id: int = Field(gt=0)
    sort_order: int = Field(default=0, ge=0)
    planned_entry: float | None = Field(default=None, gt=0.0, strict=False)
    planned_stop: float | None = Field(default=None, gt=0.0, strict=False)
    planned_target: float | None = Field(default=None, gt=0.0, strict=False)
    thesis: str = Field(default="", max_length=2000)
    invalidation_condition: str = Field(default="", max_length=2000)


class BatchUpsertWatchlistRequest(BaseModel):
    """Batch upsert / sort-order update for watchlist items."""

    model_config = _REQUEST_CONFIG

    items: list[ImportLegacyWatchlistItemRequest] = Field(min_length=1, max_length=500)


class ImportLegacyWatchlistRequest(BaseModel):
    """Payload for idempotent browser ``localStorage`` -> SQLite migration."""

    model_config = _REQUEST_CONFIG

    items: list[ImportLegacyWatchlistItemRequest] = Field(
        default_factory=list, max_length=500
    )


class ImportLegacyWatchlistResponse(BaseModel):
    """Receipt of idempotent legacy watchlist import."""

    model_config = _RESPONSE_CONFIG

    imported_count: int
    skipped_count: int
    items: tuple[WatchlistItemResponse, ...]


class DeleteWatchlistItemResponse(BaseModel):
    """Confirmation payload after deleting a watchlist item."""

    model_config = _RESPONSE_CONFIG

    instrument_id: int
    deleted: bool


class CreateObservationRequest(BaseModel):
    """Create an independent dual-temporal instrument observation."""

    model_config = _REQUEST_CONFIG

    observation_id: str | None = Field(default=None, min_length=1, max_length=128)
    instrument_id: int = Field(gt=0)
    basis_close_date: str = Field(min_length=10, max_length=10)
    earliest_executable_date: str = Field(min_length=10, max_length=10)
    source_view: str = Field(default="chart", min_length=1, max_length=64)
    thesis: str = Field(default="", max_length=2000)
    invalidation_condition: str = Field(default="", max_length=2000)


class InstrumentObservationResponse(BaseModel):
    """Persisted independent instrument observation."""

    model_config = _RESPONSE_CONFIG

    observation_id: str
    instrument_id: int
    observation_ts: datetime = Field(strict=False)
    basis_close_date: str
    earliest_executable_date: str
    source_view: str
    thesis: str
    invalidation_condition: str


class InstrumentObservationListResponse(BaseModel):
    """List of persisted instrument observations."""

    model_config = _RESPONSE_CONFIG

    observations: tuple[InstrumentObservationResponse, ...]


class DeleteObservationResponse(BaseModel):
    """Confirmation payload after deleting an observation."""

    model_config = _RESPONSE_CONFIG

    observation_id: str
    deleted: bool


class DualContextTemporalTriadResponse(BaseModel):
    """Observation / basis-close / earliest-executable triad."""

    model_config = _RESPONSE_CONFIG

    observation_date: str
    basis_close_date: str
    earliest_executable_date: str


class DualContextCandidateResponse(BaseModel):
    """Tomorrow/observation candidate object on Chart dual-context."""

    model_config = _RESPONSE_CONFIG

    source: Literal["screener", "observation", "watchlist"]
    temporal_context: DualContextTemporalTriadResponse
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


class DualContextTodayPlanResponse(BaseModel):
    """Existing today plan/signal object on Chart dual-context."""

    model_config = _RESPONSE_CONFIG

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
    progress: DualContextPlanProgressResponse | None = None


class InstrumentDualContextResponse(BaseModel):
    """Dual-temporal Chart context separating candidate & today-plan objects."""

    model_config = _RESPONSE_CONFIG

    instrument_id: int
    ticker: str
    name: str
    asset_class: str
    is_suspended: bool
    clock: QueryClockBoundaryResponse
    has_both_objects: bool
    candidate_object: DualContextCandidateResponse | None
    today_plan_object: DualContextTodayPlanResponse | None
