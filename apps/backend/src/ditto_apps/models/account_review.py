"""Account period review transport models for saved post-period conclusions."""

from __future__ import annotations

from datetime import date, datetime

from pydantic import BaseModel, ConfigDict, Field

_REVIEW_ID_PATTERN = r"^account-review:sha256:[0-9a-f]{64}$"


class AccountReviewResponse(BaseModel):
    """One saved post-period review bound to an exact account window."""

    model_config = ConfigDict(extra="forbid", from_attributes=True)

    review_id: str = Field(min_length=1, pattern=_REVIEW_ID_PATTERN)
    account_kind: str = Field(pattern="^(manual|paper|model)$")
    account_id: str = Field(min_length=1)
    start_date: date
    end_date: date
    created_at: datetime
    session_id: str | None = Field(default=None, min_length=1)
    evidence_ids: tuple[str, ...] = Field(min_length=1)
    judgment: str = Field(min_length=1)
    deviation: str = Field(min_length=1)
    improvement: str = Field(min_length=1)
    schema_version: int


class AccountReviewSummaryResponse(BaseModel):
    """Compact review summary for the reopen list."""

    model_config = ConfigDict(extra="forbid", from_attributes=True)

    review_id: str = Field(min_length=1, pattern=_REVIEW_ID_PATTERN)
    account_kind: str = Field(pattern="^(manual|paper|model)$")
    account_id: str = Field(min_length=1)
    start_date: date
    end_date: date
    created_at: datetime
    session_id: str | None = Field(default=None, min_length=1)
    evidence_count: int = Field(ge=1)
    judgment: str = Field(min_length=1)


class CreateAccountReviewRequest(BaseModel):
    """User record of one account window review with cited evidence."""

    model_config = ConfigDict(extra="forbid")

    account_kind: str = Field(pattern="^(manual|paper|model)$")
    account_id: str = Field(min_length=1)
    start_date: date
    end_date: date
    judgment: str = Field(min_length=1)
    deviation: str = Field(min_length=1)
    improvement: str = Field(min_length=1)
    evidence_ids: tuple[str, ...] = Field(min_length=1)
    session_id: str | None = Field(default=None, min_length=1)


__all__ = [
    "AccountReviewResponse",
    "AccountReviewSummaryResponse",
    "CreateAccountReviewRequest",
]
