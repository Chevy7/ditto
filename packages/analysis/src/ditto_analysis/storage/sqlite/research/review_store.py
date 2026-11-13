"""SQLite append-only persistence for immutable account period reviews."""

from __future__ import annotations

from datetime import date, datetime

import orjson
from ditto_platform.foundation import SQLiteClient

from ditto_analysis.errors import AccountPeriodReviewIntegrityError
from ditto_analysis.research.reviews import AccountPeriodReview

__all__ = ["SQLiteAccountPeriodReviewStore"]

_CREATE_TABLE = """
CREATE TABLE IF NOT EXISTS account_period_review (
    review_id    TEXT PRIMARY KEY,
    created_at   TEXT NOT NULL,
    payload_json TEXT NOT NULL
);
"""

_CREATE_RECENT_INDEX = (
    "CREATE INDEX IF NOT EXISTS idx_account_period_review_recent "
    "ON account_period_review(created_at DESC, review_id DESC);"
)

_INSERT = """
INSERT INTO account_period_review (review_id, created_at, payload_json)
VALUES (?, ?, ?)
ON CONFLICT(review_id) DO NOTHING
"""

_GET_PAYLOAD = "SELECT payload_json FROM account_period_review WHERE review_id = ?"

_LIST_RECENT = """
SELECT review_id, payload_json
FROM account_period_review
ORDER BY created_at DESC, review_id DESC
LIMIT ?
"""


def _encode(review: AccountPeriodReview) -> str:
    """Serialize the canonical record plus the first-recorded timestamp."""
    # created_at rides along for display but stays outside content addressing,
    # so one exact user record keeps one identity across retries.
    return orjson.dumps(
        {**review.canonical_payload, "created_at": _timestamp(review.created_at)}
    ).decode()


def _timestamp(value: datetime) -> str:
    return value.isoformat().replace("+00:00", "Z")


def _decode(payload: str, *, expected_review_id: str) -> AccountPeriodReview:
    """Rebuild one review and refuse payloads that break content addressing."""
    data = orjson.loads(payload)
    try:
        review = AccountPeriodReview(
            account_kind=str(data["account_kind"]),
            account_id=str(data["account_id"]),
            start_date=date.fromisoformat(str(data["start_date"])),
            end_date=date.fromisoformat(str(data["end_date"])),
            judgment=str(data["judgment"]),
            deviation=str(data["deviation"]),
            improvement=str(data["improvement"]),
            created_at=datetime.fromisoformat(str(data["created_at"])),
            evidence_ids=tuple(str(item) for item in data["evidence_ids"]),
            session_id=(str(data["session_id"]) if "session_id" in data else None),
            schema_version=int(data["schema_version"]),
        )
    except (KeyError, TypeError, ValueError) as exc:
        raise AccountPeriodReviewIntegrityError(
            "persisted account period review payload is not decodable",
            details={"review_id": expected_review_id},
        ) from exc
    if review.review_id != expected_review_id:
        raise AccountPeriodReviewIntegrityError(
            "persisted account period review payload does not rebuild its identity",
            details={"review_id": expected_review_id},
        )
    return review


class SQLiteAccountPeriodReviewStore:
    """Content-addressed append-only store for saved account period reviews."""

    def __init__(self, sqlite_client: SQLiteClient) -> None:
        self._sqlite_client = sqlite_client

    def init_schema(self) -> None:
        """Create the immutable account_period_review table and query index."""
        self._sqlite_client.executescript(_CREATE_TABLE + _CREATE_RECENT_INDEX)
        self._sqlite_client.commit()

    def save(self, value: AccountPeriodReview) -> AccountPeriodReview:
        """Insert one review; a canonical replay returns the stored entry."""
        encoded = _encode(value)
        existing = self.get(value.review_id)
        if existing is not None:
            # created_at stays outside content addressing: a retry that lands
            # later keeps the first-recorded timestamp instead of conflicting.
            if existing.canonical_payload == value.canonical_payload:
                return existing
            raise AccountPeriodReviewIntegrityError(
                "account period review identity already owns different content",
                details={"review_id": value.review_id},
            )
        self._sqlite_client.execute(
            _INSERT,
            (
                value.review_id,
                value.created_at.isoformat(),
                encoded,
            ),
        )
        row = self._sqlite_client.fetchone(_GET_PAYLOAD, (value.review_id,))
        if row is None:
            self._sqlite_client.rollback()
            raise AccountPeriodReviewIntegrityError(
                "account period review row vanished before verification",
                details={"review_id": value.review_id},
            )
        # A concurrent writer with the same canonical record may have committed
        # between our miss and the INSERT (ON CONFLICT DO NOTHING). Compare the
        # canonical content of the stored row — not its embedded created_at —
        # so an exact replay converges on the first-recorded entry instead of
        # being rejected as a content conflict; a truly different payload or a
        # tampered row still fails closed here.
        try:
            stored = _decode(
                str(row["payload_json"]), expected_review_id=value.review_id
            )
        except AccountPeriodReviewIntegrityError:
            self._sqlite_client.rollback()
            raise
        if stored.canonical_payload != value.canonical_payload:
            self._sqlite_client.rollback()
            raise AccountPeriodReviewIntegrityError(
                "account period review identity already owns different content",
                details={"review_id": value.review_id},
            )
        self._sqlite_client.commit()
        return stored

    def get(self, review_id: str) -> AccountPeriodReview | None:
        """Read and authenticate one exact review."""
        row = self._sqlite_client.fetchone(_GET_PAYLOAD, (review_id,))
        if row is None:
            return None
        return _decode(str(row["payload_json"]), expected_review_id=review_id)

    def list_recent(self, *, limit: int = 20) -> tuple[AccountPeriodReview, ...]:
        """List the newest saved reviews without reading cited evidence."""
        rows = self._sqlite_client.fetchall(_LIST_RECENT, (_positive_limit(limit),))
        return tuple(
            _decode(
                str(row["payload_json"]),
                expected_review_id=str(row["review_id"]),
            )
            for row in rows
        )


def _positive_limit(limit: int) -> int:
    if isinstance(limit, bool) or limit < 1:
        # 上限是调用方编程合同（HTTP 已限 1..100）：坏值按编程错误暴露。
        raise ValueError("account period review list limit must be positive")
    return limit
