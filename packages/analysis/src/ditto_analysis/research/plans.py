"""Immutable post-market candidate reasons and next-day plans."""

from __future__ import annotations

import hashlib
import json
import math
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Literal, Protocol, cast

from ditto_kernel.identity import InstrumentId

__all__ = [
    "NextDayPlan",
    "NextDayPlanStorePort",
    "PlanCandidateNote",
    "PlanScreenerSource",
]

_SCHEMA_VERSION = 1

_JUDGMENT_ID_PREFIX = "research-judgment:sha256:"
_REVIEW_ID_PREFIX = "account-review:sha256:"


def _text(value: object, *, field_name: str) -> str:
    if not isinstance(value, str) or not value or value != value.strip():
        raise ValueError(f"{field_name} must be a non-empty unpadded string")
    return value


def _utc(value: object, *, field_name: str) -> datetime:
    if not isinstance(value, datetime) or value.tzinfo is None:
        raise ValueError(f"{field_name} must be a timezone-aware datetime")
    return value.astimezone(UTC)


def _observation_date(value: object) -> date:
    if not isinstance(value, date) or isinstance(value, datetime):
        raise ValueError("observation_date must be a plain calendar date")
    return value


def _source_judgment_id(value: object) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str) or not value.startswith(_JUDGMENT_ID_PREFIX):
        raise ValueError(
            "source_judgment_id must follow research-judgment:sha256:{hash}"
        )
    return _text(value, field_name="source_judgment_id")


def _source_review_id(value: object) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str) or not value.startswith(_REVIEW_ID_PREFIX):
        raise ValueError("source_review_id must follow account-review:sha256:{hash}")
    return _text(value, field_name="source_review_id")


def _candidate_notes(values: object) -> tuple[PlanCandidateNote, ...]:
    if not isinstance(values, tuple) or not values:
        raise ValueError("candidate_notes must be a non-empty tuple")
    raw_values = cast("tuple[object, ...]", values)
    notes = tuple(
        _candidate_note(item, index=index) for index, item in enumerate(raw_values)
    )
    ids = [int(note.instrument_id) for note in notes]
    if len(set(ids)) != len(ids) or any(value <= 0 for value in ids):
        raise ValueError("candidate_notes must reference unique positive identities")
    return notes


def _candidate_note(value: object, *, index: int) -> PlanCandidateNote:
    if not isinstance(value, PlanCandidateNote):
        raise ValueError(f"candidate_notes[{index}] must be a PlanCandidateNote")
    return value


@dataclass(frozen=True, slots=True)
class PlanScreenerSource:
    """One screener change source cited when authoring a NextDayPlan."""

    screener_id: str
    screener_name: str
    observation_date: date
    comparison_date: date | None = None
    change_kind: Literal["added", "exited", "matched"] = "matched"
    hit_value: float | None = None
    threshold: float | None = None

    def __post_init__(self) -> None:
        """Validate screener source fields."""
        object.__setattr__(
            self, "screener_id", _text(self.screener_id, field_name="screener_id")
        )
        object.__setattr__(
            self, "screener_name", _text(self.screener_name, field_name="screener_name")
        )
        object.__setattr__(
            self, "observation_date", _observation_date(self.observation_date)
        )
        if self.comparison_date is not None:
            object.__setattr__(
                self, "comparison_date", _observation_date(self.comparison_date)
            )
        if self.change_kind not in ("added", "exited", "matched"):
            raise ValueError(f"unsupported change_kind: {self.change_kind!r}")
        if self.hit_value is not None and not math.isfinite(self.hit_value):
            raise ValueError("hit_value must be finite")
        if self.threshold is not None and not math.isfinite(self.threshold):
            raise ValueError("threshold must be finite")

    def to_canonical_dict(self) -> dict[str, object]:
        """Serialize deterministically for canonical_payload."""
        out: dict[str, object] = {
            "screener_id": self.screener_id,
            "screener_name": self.screener_name,
            "observation_date": self.observation_date.isoformat(),
            "change_kind": self.change_kind,
        }
        if self.comparison_date is not None:
            out["comparison_date"] = self.comparison_date.isoformat()
        if self.hit_value is not None:
            out["hit_value"] = float(self.hit_value)
        if self.threshold is not None:
            out["threshold"] = float(self.threshold)
        return out


@dataclass(frozen=True, slots=True)
class PlanCandidateNote:
    """One candidate's identity with the reason it stayed on tomorrow's list."""

    instrument_id: InstrumentId
    reason: str

    def __post_init__(self) -> None:
        """Wrap a positive integer identity and reject padded empty reasons."""
        # 与 ResearchCase._candidate_ids 同语义：接受正整数并包装为域身份。
        if type(self.instrument_id) is not int or self.instrument_id <= 0:
            raise ValueError("instrument_id must be a positive integer")
        object.__setattr__(self, "instrument_id", InstrumentId(self.instrument_id))
        object.__setattr__(
            self,
            "reason",
            _text(self.reason, field_name="candidate reason"),
        )


@dataclass(frozen=True, slots=True)
class NextDayPlan:
    """
    One post-market record: candidate reasons and the plan for next session.

    The plan keeps its own observation date, so reopening never rewrites the
    record under a later global date; revisions are separate entries.
    """

    observation_date: date
    candidate_notes: tuple[PlanCandidateNote, ...]
    next_day_plan: str
    created_at: datetime
    schema_version: int = _SCHEMA_VERSION
    source_judgment_id: str | None = None
    source_review_id: str | None = None
    # Account ownership defaults to None (pure observation plan); never
    # implicitly inherits a default or Paper account (local-058 / §1.4).
    account_id: str | None = None
    screener_sources: tuple[PlanScreenerSource, ...] = ()
    structured_condition: str | None = None
    planned_entry: Decimal | None = None
    planned_stop: Decimal | None = None
    planned_target: Decimal | None = None
    risk_1r: Decimal | None = None
    tags: tuple[str, ...] = ()
    signal_id: str | None = None

    def __post_init__(self) -> None:
        """Fail closed on erased dates, candidates, reasons, or plan text."""
        if (
            type(self.schema_version) is not int
            or self.schema_version != _SCHEMA_VERSION
        ):
            raise ValueError("unsupported Next Day Plan schema_version")
        object.__setattr__(
            self, "observation_date", _observation_date(self.observation_date)
        )
        object.__setattr__(
            self, "candidate_notes", _candidate_notes(self.candidate_notes)
        )
        object.__setattr__(
            self,
            "next_day_plan",
            _text(self.next_day_plan, field_name="next_day_plan"),
        )
        object.__setattr__(
            self, "created_at", _utc(self.created_at, field_name="created_at")
        )
        object.__setattr__(
            self,
            "source_judgment_id",
            _source_judgment_id(self.source_judgment_id),
        )
        object.__setattr__(
            self, "source_review_id", _source_review_id(self.source_review_id)
        )
        if self.account_id is not None:
            object.__setattr__(
                self, "account_id", _text(self.account_id, field_name="account_id")
            )
        if self.structured_condition is not None:
            object.__setattr__(
                self,
                "structured_condition",
                _text(self.structured_condition, field_name="structured_condition"),
            )
        for field_name in (
            "planned_entry",
            "planned_stop",
            "planned_target",
            "risk_1r",
        ):
            raw = getattr(self, field_name)
            if raw is not None and (
                not isinstance(raw, Decimal)
                or not raw.is_finite()
                or raw <= Decimal("0")
            ):
                raise ValueError(f"{field_name} must be a positive finite Decimal")
        if self.tags:
            cleaned_tags = tuple(
                dict.fromkeys(_text(tag, field_name="tag") for tag in self.tags)
            )
            object.__setattr__(self, "tags", cleaned_tags)
        if self.signal_id is not None:
            object.__setattr__(
                self, "signal_id", _text(self.signal_id, field_name="signal_id")
            )

    @property
    def canonical_payload(self) -> dict[str, object]:
        """
        Return the complete deterministic record preimage.

        created_at stays out of the preimage: one exact user record keeps one
        identity regardless of when the retry landed, while an edited plan is
        new content and therefore a new entry.
        """
        payload: dict[str, object] = {
            "schema_version": self.schema_version,
            "observation_date": self.observation_date.isoformat(),
            # 候选顺序是记录者组织的阅读顺序，按输入原序冻结。
            "candidate_notes": [
                {
                    "instrument_id": int(note.instrument_id),
                    "reason": note.reason,
                }
                for note in self.candidate_notes
            ],
            "next_day_plan": self.next_day_plan,
        }
        # 来源键只在携带时进入 preimage：存量记录的字节级身份不变。
        if self.source_judgment_id is not None:
            payload["source_judgment_id"] = self.source_judgment_id
        # 复盘来源同策略（票 local-009）：缺省不含键，旧对象身份逐字节不变。
        if self.source_review_id is not None:
            payload["source_review_id"] = self.source_review_id
        # Phase 3 扩展字段同样遵循缺省不含键策略，保持全部存量 plan_id 逐字节不变。
        self._attach_optional_phase3_payload(payload)
        return payload

    def _attach_optional_phase3_payload(self, payload: dict[str, object]) -> None:
        for key, val in (
            ("account_id", self.account_id),
            ("structured_condition", self.structured_condition),
            ("signal_id", self.signal_id),
        ):
            if val is not None:
                payload[key] = val
        if self.screener_sources:
            payload["screener_sources"] = [
                src.to_canonical_dict() for src in self.screener_sources
            ]
        for key, dec_val in (
            ("planned_entry", self.planned_entry),
            ("planned_stop", self.planned_stop),
            ("planned_target", self.planned_target),
            ("risk_1r", self.risk_1r),
        ):
            if dec_val is not None:
                payload[key] = format(dec_val, "f")
        if self.tags:
            payload["tags"] = list(self.tags)

    @property
    def content_hash(self) -> str:
        """Return the full SHA-256 hash of the canonical record payload."""
        encoded = json.dumps(
            self.canonical_payload,
            ensure_ascii=False,
            separators=(",", ":"),
            sort_keys=True,
        ).encode("utf-8")
        return hashlib.sha256(encoded).hexdigest()

    @property
    def plan_id(self) -> str:
        """Return the stable content-addressed Next Day Plan identity."""
        return f"next-day-plan:sha256:{self.content_hash}"


class NextDayPlanStorePort(Protocol):
    """Port for reading and persisting content-addressed next-day trading plans."""

    def save(self, value: NextDayPlan, /) -> NextDayPlan:
        """Persist a content-addressed next-day trading plan."""
        ...

    def get(self, plan_id: str) -> NextDayPlan | None:
        """Return a next-day trading plan by its content-addressed ID, or None."""
        ...

    def list_recent(self, *, limit: int = 20) -> tuple[NextDayPlan, ...]:
        """List the most recently created next-day trading plans."""
        ...

    def list_by_observation(
        self, observation_date: str, *, limit: int = 20
    ) -> tuple[NextDayPlan, ...]:
        """List next-day trading plans recorded for a specific observation date."""
        ...
