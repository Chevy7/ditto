"""Immutable post-period account reviews bound to evidence identities."""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from datetime import UTC, date, datetime
from typing import Protocol, cast

__all__ = ["AccountPeriodReview", "AccountPeriodReviewStorePort"]

_SCHEMA_VERSION = 1

_ACCOUNT_KINDS = frozenset({"manual", "paper", "model"})

_SHA256_HEX = re.compile(r"[0-9a-f]{64}")

# 已知证据身份族（票 local-010）：保存与重开都按族做格式校验，伪造/截断/
# 未知前缀的身份 fail-closed。逐族边界：research-judgment 有持久存储，存在性
# 由保存路径额外校验；manual/paper/model-history 是确定性重放身份、无持久行
# 可查；selection-run/research-run 的存储读取口未接入复盘链。后五族按「引用
# 方负责真实性」保留格式校验边界（不可存在性校验）。
# shortcut: 复盘功能 2026-11-13 落 main、次日本校验收敛；升级时点真实库
# account_period_review 零行（已核），族外「历史合法」存量行不存在。若未来
# 放开族清单或长时间窗口后再收紧，须先做存量迁移而非靠 decode 拒收。
_EVIDENCE_SHA256_PREFIXES = (
    "research-judgment:sha256:",
    "manual-history:sha256:",
    "paper-history:sha256:",
    "model-history:sha256:",
    "selection-run:sha256:",
)
_EVIDENCE_BARE_HEX_PREFIX = "research-run-"


def _text(value: object, *, field_name: str) -> str:
    if not isinstance(value, str) or not value or value != value.strip():
        raise ValueError(f"{field_name} must be a non-empty unpadded string")
    return value


def _utc(value: object, *, field_name: str) -> datetime:
    if not isinstance(value, datetime) or value.tzinfo is None:
        raise ValueError(f"{field_name} must be a timezone-aware datetime")
    return value.astimezone(UTC)


def _plain_date(value: object, *, field_name: str) -> date:
    if not isinstance(value, date) or isinstance(value, datetime):
        raise ValueError(f"{field_name} must be a plain calendar date")
    return value


def _account_kind(value: object) -> str:
    if not isinstance(value, str) or value not in _ACCOUNT_KINDS:
        raise ValueError("account_kind must be one of manual, paper, model")
    return value


def _session_id(value: object) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str) or not value or value != value.strip():
        raise ValueError("session_id must be a non-empty unpadded string")
    return value


def _evidence_identity(value: str) -> str:
    """Validate one evidence identity against its known family format."""
    for prefix in (*_EVIDENCE_SHA256_PREFIXES, _EVIDENCE_BARE_HEX_PREFIX):
        if value.startswith(prefix):
            digest = value[len(prefix) :]
            if _SHA256_HEX.fullmatch(digest) is None:
                raise ValueError(
                    "evidence identity"
                    + f" {prefix}… requires a full sha256 digest: {value}"
                )
            return value
    families = ", ".join(
        f"{prefix}<64hex>"
        for prefix in (*_EVIDENCE_SHA256_PREFIXES, _EVIDENCE_BARE_HEX_PREFIX)
    )
    raise ValueError(
        f"evidence identity must match a known family ({families}): {value}"
    )


def _evidence_ids(values: object) -> tuple[str, ...]:
    if not isinstance(values, tuple) or not values:
        raise ValueError("evidence_ids must be a non-empty tuple")
    raw_values = cast("tuple[object, ...]", values)
    ids = tuple(
        _evidence_identity(_text(item, field_name="evidence identity"))
        for item in raw_values
    )
    if len(set(ids)) != len(ids):
        raise ValueError("evidence_ids must reference unique evidence")
    return ids


@dataclass(frozen=True, slots=True)
class AccountPeriodReview:
    """
    One saved post-period review of an account window.

    The review pins the exact account window (kind, identity, optional paper
    session, start/end dates) and cites evidence by its existing identity
    strings (history result ids, run ids, judgment ids, ...). Evidence content
    is never copied: reopening reads each identity live, so the saved texts
    stay bound to the period while the cited sources keep their own records.
    """

    account_kind: str
    account_id: str
    start_date: date
    end_date: date
    judgment: str
    deviation: str
    improvement: str
    created_at: datetime
    evidence_ids: tuple[str, ...]
    session_id: str | None = None
    schema_version: int = _SCHEMA_VERSION

    def __post_init__(self) -> None:
        """Fail closed on erased windows, evidence, or review texts."""
        if (
            type(self.schema_version) is not int
            or self.schema_version != _SCHEMA_VERSION
        ):
            raise ValueError("unsupported Account Period Review schema_version")
        object.__setattr__(self, "account_kind", _account_kind(self.account_kind))
        object.__setattr__(
            self, "account_id", _text(self.account_id, field_name="account_id")
        )
        object.__setattr__(
            self,
            "start_date",
            _plain_date(self.start_date, field_name="start_date"),
        )
        object.__setattr__(
            self, "end_date", _plain_date(self.end_date, field_name="end_date")
        )
        if self.start_date > self.end_date:
            raise ValueError("start_date must not be after end_date")
        object.__setattr__(self, "session_id", _session_id(self.session_id))
        if self.session_id is not None and self.account_kind != "paper":
            raise ValueError("session_id is only valid for paper account reviews")
        object.__setattr__(self, "evidence_ids", _evidence_ids(self.evidence_ids))
        object.__setattr__(
            self, "judgment", _text(self.judgment, field_name="judgment")
        )
        object.__setattr__(
            self, "deviation", _text(self.deviation, field_name="deviation")
        )
        object.__setattr__(
            self,
            "improvement",
            _text(self.improvement, field_name="improvement"),
        )
        object.__setattr__(
            self, "created_at", _utc(self.created_at, field_name="created_at")
        )

    @property
    def canonical_payload(self) -> dict[str, object]:
        """
        Return the complete deterministic record preimage.

        created_at stays out of the preimage: one exact user record keeps one
        identity regardless of when the retry landed, while an edited review is
        new content and therefore a new entry. The optional paper session rides
        in the preimage only when present, mirroring NextDayPlan.source_judgment_id.
        """
        payload: dict[str, object] = {
            "schema_version": self.schema_version,
            "account_kind": self.account_kind,
            "account_id": self.account_id,
            "start_date": self.start_date.isoformat(),
            "end_date": self.end_date.isoformat(),
            # 证据顺序是记录者组织的举证顺序，按输入原序冻结。
            "evidence_ids": list(self.evidence_ids),
            "judgment": self.judgment,
            "deviation": self.deviation,
            "improvement": self.improvement,
        }
        if self.session_id is not None:
            payload["session_id"] = self.session_id
        return payload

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
    def review_id(self) -> str:
        """Return the stable content-addressed Account Period Review identity."""
        return f"account-review:sha256:{self.content_hash}"


class AccountPeriodReviewStorePort(Protocol):
    """Port for reading and persisting content-addressed account period reviews."""

    def save(self, value: AccountPeriodReview, /) -> AccountPeriodReview:
        """Persist a content-addressed account period review."""
        ...

    def get(self, review_id: str) -> AccountPeriodReview | None:
        """Return an account period review by its content-addressed ID, or None."""
        ...

    def list_recent(self, *, limit: int = 20) -> tuple[AccountPeriodReview, ...]:
        """List the most recently created account period reviews."""
        ...
