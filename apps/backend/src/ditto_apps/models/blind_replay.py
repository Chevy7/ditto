"""Strict HTTP DTOs for Anti-Peeking Blind Replay Training Camp."""

from __future__ import annotations

from datetime import date, datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from ditto_apps.models.unit_normalization import map_domain_payload

__all__ = [
    "BlindReplayBarRequest",
    "BlindReplayBarResponse",
    "BlindReplayLockedDecisionResponse",
    "BlindReplayOutcomeResponse",
    "BlindReplaySessionDetailResponse",
    "BlindReplaySessionListResponse",
    "BlindReplaySessionSummaryResponse",
    "BlindReplayStepViewResponse",
    "CreateBlindReplaySessionRequest",
    "LockBlindReplayRequest",
    "StepBlindReplayRequest",
]

_REQUEST_CONFIG = ConfigDict(strict=True, extra="forbid", allow_inf_nan=False)
_RESPONSE_CONFIG = ConfigDict(strict=True, frozen=True, from_attributes=True)

type BlindReplayActionLiteral = Literal["hold", "trim_half", "exit_all"]
type BlindReplayCaliberLiteral = Literal[
    "first_observation",
    "rewind_review",
    "retry_practice",
]


class BlindReplayBarRequest(BaseModel):
    """Single OHLCV bar inside a blind replay deck."""

    model_config = _REQUEST_CONFIG

    bar_index: int = Field(ge=0)
    timestamp: str = Field(min_length=1, max_length=64)
    open: float = Field(strict=False)
    high: float = Field(strict=False)
    low: float = Field(strict=False)
    close: float = Field(strict=False)
    volume: float = Field(default=0.0, ge=0.0, strict=False)


class BlindReplayBarResponse(BaseModel):
    """Visible OHLCV bar strictly satisfying ``bar_index <= current_step``."""

    model_config = _RESPONSE_CONFIG

    bar_index: int
    timestamp: str
    open: float
    high: float
    low: float
    close: float
    volume: float


class BlindReplayLockedDecisionResponse(BaseModel):
    """Immutable trader decision locked at ``decision_step``."""

    model_config = _RESPONSE_CONFIG

    decision_step: int
    action: BlindReplayActionLiteral
    rationale: str
    locked_at: str


class BlindReplayOutcomeResponse(BaseModel):
    """Post-decision outcome revealed STRICTLY AFTER lock."""

    model_config = _RESPONSE_CONFIG

    decision_step: int
    decision_price: float
    final_price: float
    max_favorable_price: float
    max_adverse_price: float
    subsequent_return_rate: float
    action_return_rate: float
    future_bars: tuple[BlindReplayBarResponse, ...]

    @model_validator(mode="before")
    @classmethod
    def _from_domain(cls, data: object) -> object:
        return map_domain_payload(
            data,
            pct_to_rate_fields={
                "subsequent_return_pct": "subsequent_return_rate",
                "action_return_pct": "action_return_rate",
            },
        )


class BlindReplayStepViewResponse(BaseModel):
    """Anti-peeking step view hiding bars > current_step & outcome before lock."""

    model_config = _RESPONSE_CONFIG

    current_step: int
    total_bars: int
    replay_seen_watermark: int
    attempt_number: int
    preview_caliber: BlindReplayCaliberLiteral
    visible_bars: tuple[BlindReplayBarResponse, ...]
    is_locked: bool
    locked_decision: BlindReplayLockedDecisionResponse | None
    revealed_outcome: BlindReplayOutcomeResponse | None


class BlindReplaySessionSummaryResponse(BaseModel):
    """Leak-free blind replay session summary."""

    model_config = _RESPONSE_CONFIG

    session_id: str
    account_id: str
    trade_ref: str
    instrument_id: int
    entry_bar_index: int
    replay_seen_watermark: int
    attempt_number: int
    is_locked: bool
    judgment_caliber: BlindReplayCaliberLiteral | None
    created_at: datetime = Field(strict=False)
    updated_at: datetime = Field(strict=False)


class BlindReplaySessionListResponse(BaseModel):
    """List of blind replay session summaries."""

    model_config = _RESPONSE_CONFIG

    sessions: tuple[BlindReplaySessionSummaryResponse, ...]


class BlindReplaySessionDetailResponse(BaseModel):
    """Blind replay session detail strictly sliced to ``bar_index <= current_step``."""

    model_config = _RESPONSE_CONFIG

    session_id: str
    account_id: str
    trade_ref: str
    instrument_id: int
    entry_bar_index: int
    step_drafts: dict[str, dict[str, object]]
    judgment_caliber: BlindReplayCaliberLiteral | None
    step_view: BlindReplayStepViewResponse
    created_at: datetime = Field(strict=False)
    updated_at: datetime = Field(strict=False)


class CreateBlindReplaySessionRequest(BaseModel):
    """Create a new anti-peeking blind replay training session."""

    model_config = _REQUEST_CONFIG

    session_id: str | None = Field(default=None, min_length=1, max_length=128)
    account_id: str = Field(min_length=1, max_length=128)
    trade_ref: str = Field(min_length=1, max_length=128)
    instrument_id: int = Field(gt=0)
    entry_bar_index: int = Field(default=0, ge=0)
    bars: list[BlindReplayBarRequest] | None = Field(default=None, max_length=500)
    start_date: date | None = Field(default=None, strict=False)
    end_date: date | None = Field(default=None, strict=False)
    as_of_date: date | None = Field(default=None, strict=False)


class StepBlindReplayRequest(BaseModel):
    """Advance or rewind blind replay cursor, optionally saving per-step draft."""

    model_config = _REQUEST_CONFIG

    requested_step: int = Field(ge=0)
    draft_action: BlindReplayActionLiteral | None = None
    draft_note: str | None = Field(default=None, max_length=2000)
    draft_step_index: int | None = Field(default=None, ge=0)


class LockBlindReplayRequest(BaseModel):
    """Lock final blind replay decision at ``decision_step`` and reveal outcome."""

    model_config = _REQUEST_CONFIG

    decision_step: int = Field(ge=0)
    action: BlindReplayActionLiteral
    rationale: str = Field(default="", max_length=2000)
