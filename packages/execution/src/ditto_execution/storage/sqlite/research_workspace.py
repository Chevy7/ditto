"""SQLite store for N3C study drafts, falsified hypotheses, evidence, notes & replay."""

from __future__ import annotations

import sqlite3
from collections.abc import Mapping
from datetime import datetime
from typing import cast

from ditto_platform.foundation import SQLiteClient
from ditto_platform.foundation.storage.sqlite_client import is_sqlite_int64

from ditto_execution.contracts import (
    BlindReplayCaliber,
    BlindReplaySessionRecord,
    FalsifiedHypothesisRecord,
    PrivateResearchNoteRecord,
    ResearchStudyDraftRecord,
    SavedComparisonEvidenceRecord,
    StudyQuestionType,
    StudyValidationScope,
)
from ditto_execution.errors import ExecutionError

__all__ = [
    "RESEARCH_WORKSPACE_DDL",
    "ResearchWorkspaceStorageError",
    "SqliteResearchWorkspaceStore",
]


class ResearchWorkspaceStorageError(ExecutionError):
    """Raised when research workspace SQLite persistence fails."""


_CREATE_RESEARCH_STUDY_DRAFTS = """
CREATE TABLE IF NOT EXISTS research_study_drafts (
    study_id                TEXT PRIMARY KEY,
    preset_key              TEXT NOT NULL,
    formula                 TEXT NOT NULL,
    universe_scope          TEXT NOT NULL,
    date_start              TEXT NOT NULL,
    date_end                TEXT NOT NULL,
    cost_bps                REAL NOT NULL,
    question_type           TEXT NOT NULL CHECK (
        question_type IN (
            'crash_breadth', 'holding_inversion', 'concentration', 'custom'
        )
    ),
    regime_highlight        TEXT NULL,
    validation_scope        TEXT NOT NULL CHECK (
        validation_scope IN (
            'all_crash_3of3', 'failed_only_2of3', 'inversion_pair', 'full'
        )
    ),
    ablated_months_json     TEXT NOT NULL DEFAULT '[]',
    observation_months_json TEXT NOT NULL DEFAULT '[]',
    active_month            TEXT NULL,
    trial_max_weight        REAL NULL,
    checked_at              TEXT NULL,
    origin_snapshot_json    TEXT NOT NULL DEFAULT '{}',
    updated_at              TEXT NOT NULL
);
"""

_CREATE_IDX_STUDY_DRAFTS_PRESET_UPDATED = (
    "CREATE INDEX IF NOT EXISTS idx_research_study_drafts_preset_updated "
    "ON research_study_drafts(preset_key, updated_at DESC);"
)

_CREATE_FALSIFIED_HYPOTHESES = """
CREATE TABLE IF NOT EXISTS falsified_hypotheses (
    hypothesis_id    TEXT PRIMARY KEY,
    formula          TEXT NOT NULL,
    universe_scope   TEXT NOT NULL,
    evidence_summary TEXT NOT NULL,
    archived_date    TEXT NOT NULL,
    created_at       TEXT NOT NULL
);
"""

_CREATE_IDX_FALSIFIED_ARCHIVED = (
    "CREATE INDEX IF NOT EXISTS idx_falsified_hypotheses_archived "
    "ON falsified_hypotheses(archived_date DESC, created_at DESC);"
)

_CREATE_SAVED_COMPARISON_EVIDENCES = """
CREATE TABLE IF NOT EXISTS saved_comparison_evidences (
    evidence_id            TEXT PRIMARY KEY,
    baseline_run_id        TEXT NOT NULL,
    variant_run_id         TEXT NOT NULL,
    active_tab             TEXT NOT NULL,
    cursor_date            TEXT NULL,
    zoom_start             TEXT NULL,
    zoom_end               TEXT NULL,
    snapshot_readings_json TEXT NOT NULL DEFAULT '{}',
    user_judgment          TEXT NOT NULL DEFAULT '',
    created_at             TEXT NOT NULL
);
"""

_CREATE_IDX_COMPARISON_RUNS = (
    "CREATE INDEX IF NOT EXISTS idx_saved_comparison_evidences_runs "
    "ON saved_comparison_evidences(baseline_run_id, variant_run_id, created_at DESC);"
)

_CREATE_PRIVATE_RESEARCH_NOTES = """
CREATE TABLE IF NOT EXISTS private_research_notes (
    note_id              TEXT PRIMARY KEY,
    snapshot_as_of_date  TEXT NOT NULL,
    subject_type         TEXT NOT NULL,
    subject_id           TEXT NOT NULL,
    content              TEXT NOT NULL,
    updated_at           TEXT NOT NULL
);
"""

_CREATE_IDX_PRIVATE_NOTES_SNAPSHOT = (
    "CREATE INDEX IF NOT EXISTS idx_private_research_notes_snapshot "
    "ON private_research_notes(snapshot_as_of_date DESC, subject_type, subject_id);"
)

_CREATE_BLIND_REPLAY_SESSIONS = """
CREATE TABLE IF NOT EXISTS blind_replay_sessions (
    session_id            TEXT    PRIMARY KEY,
    account_id            TEXT    NOT NULL,
    trade_ref             TEXT    NOT NULL,
    instrument_id         INTEGER NOT NULL CHECK (instrument_id > 0),
    entry_bar_index       INTEGER NOT NULL CHECK (entry_bar_index >= 0),
    replay_seen_watermark INTEGER NOT NULL CHECK (replay_seen_watermark >= 0),
    step_drafts_json      TEXT    NOT NULL DEFAULT '{}',
    locked_decision_json  TEXT    NULL,
    judgment_caliber      TEXT    NULL CHECK (
        judgment_caliber IS NULL
        OR judgment_caliber IN ('first_observation', 'rewind_review', 'retry_practice')
    ),
    revealed_outcome_json TEXT    NULL,
    bars_snapshot_json    TEXT    NOT NULL DEFAULT '[]',
    attempt_number        INTEGER NOT NULL DEFAULT 1 CHECK (attempt_number >= 1),
    created_at            TEXT    NOT NULL,
    updated_at            TEXT    NOT NULL
);
"""

_CREATE_IDX_BLIND_REPLAY_ACCOUNT = (
    "CREATE INDEX IF NOT EXISTS idx_blind_replay_sessions_account "
    "ON blind_replay_sessions(account_id, updated_at DESC);"
)

RESEARCH_WORKSPACE_DDL = (
    _CREATE_RESEARCH_STUDY_DRAFTS
    + _CREATE_IDX_STUDY_DRAFTS_PRESET_UPDATED
    + _CREATE_FALSIFIED_HYPOTHESES
    + _CREATE_IDX_FALSIFIED_ARCHIVED
    + _CREATE_SAVED_COMPARISON_EVIDENCES
    + _CREATE_IDX_COMPARISON_RUNS
    + _CREATE_PRIVATE_RESEARCH_NOTES
    + _CREATE_IDX_PRIVATE_NOTES_SNAPSHOT
    + _CREATE_BLIND_REPLAY_SESSIONS
    + _CREATE_IDX_BLIND_REPLAY_ACCOUNT
)


def _opt_str(value: object) -> str | None:
    if value is None:
        return None
    return str(value)


def _opt_float(value: object) -> float | None:
    if value is None:
        return None
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value)
    return float(str(value))


def _req_int(value: object) -> int:
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    return int(str(value))


def _req_float(value: object) -> float:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value)
    return float(str(value))


def _row_to_study_draft(row: Mapping[str, object]) -> ResearchStudyDraftRecord:
    return ResearchStudyDraftRecord(
        study_id=str(row["study_id"]),
        preset_key=str(row["preset_key"]),
        formula=str(row["formula"]),
        universe_scope=str(row["universe_scope"]),
        date_start=str(row["date_start"]),
        date_end=str(row["date_end"]),
        cost_bps=_req_float(row["cost_bps"]),
        question_type=cast(StudyQuestionType, str(row["question_type"])),
        regime_highlight=_opt_str(row["regime_highlight"]),
        validation_scope=cast(StudyValidationScope, str(row["validation_scope"])),
        ablated_months_json=str(row["ablated_months_json"]),
        observation_months_json=str(row["observation_months_json"]),
        active_month=_opt_str(row["active_month"]),
        trial_max_weight=_opt_float(row["trial_max_weight"]),
        checked_at=_opt_str(row["checked_at"]),
        origin_snapshot_json=str(row["origin_snapshot_json"]),
        updated_at=datetime.fromisoformat(str(row["updated_at"])),
    )


def _row_to_falsified_hypothesis(
    row: Mapping[str, object],
) -> FalsifiedHypothesisRecord:
    return FalsifiedHypothesisRecord(
        hypothesis_id=str(row["hypothesis_id"]),
        formula=str(row["formula"]),
        universe_scope=str(row["universe_scope"]),
        evidence_summary=str(row["evidence_summary"]),
        archived_date=str(row["archived_date"]),
        created_at=datetime.fromisoformat(str(row["created_at"])),
    )


def _row_to_comparison_evidence(
    row: Mapping[str, object],
) -> SavedComparisonEvidenceRecord:
    return SavedComparisonEvidenceRecord(
        evidence_id=str(row["evidence_id"]),
        baseline_run_id=str(row["baseline_run_id"]),
        variant_run_id=str(row["variant_run_id"]),
        active_tab=str(row["active_tab"]),
        cursor_date=_opt_str(row["cursor_date"]),
        zoom_start=_opt_str(row["zoom_start"]),
        zoom_end=_opt_str(row["zoom_end"]),
        snapshot_readings_json=str(row["snapshot_readings_json"]),
        user_judgment=str(row["user_judgment"]),
        created_at=datetime.fromisoformat(str(row["created_at"])),
    )


def _row_to_private_note(row: Mapping[str, object]) -> PrivateResearchNoteRecord:
    return PrivateResearchNoteRecord(
        note_id=str(row["note_id"]),
        snapshot_as_of_date=str(row["snapshot_as_of_date"]),
        subject_type=str(row["subject_type"]),
        subject_id=str(row["subject_id"]),
        content=str(row["content"]),
        updated_at=datetime.fromisoformat(str(row["updated_at"])),
    )


def _row_to_blind_replay(row: Mapping[str, object]) -> BlindReplaySessionRecord:
    raw_caliber = _opt_str(row["judgment_caliber"])
    caliber = cast(BlindReplayCaliber, raw_caliber) if raw_caliber is not None else None
    return BlindReplaySessionRecord(
        session_id=str(row["session_id"]),
        account_id=str(row["account_id"]),
        trade_ref=str(row["trade_ref"]),
        instrument_id=_req_int(row["instrument_id"]),
        entry_bar_index=_req_int(row["entry_bar_index"]),
        replay_seen_watermark=_req_int(row["replay_seen_watermark"]),
        step_drafts_json=str(row["step_drafts_json"]),
        locked_decision_json=_opt_str(row["locked_decision_json"]),
        judgment_caliber=caliber,
        revealed_outcome_json=_opt_str(row["revealed_outcome_json"]),
        bars_snapshot_json=str(row["bars_snapshot_json"]),
        attempt_number=_req_int(row["attempt_number"]),
        created_at=datetime.fromisoformat(str(row["created_at"])),
        updated_at=datetime.fromisoformat(str(row["updated_at"])),
    )


class SqliteResearchWorkspaceStore:
    """SQLite persistence for N3C user-authored research and blind replay tables."""

    def __init__(
        self,
        sqlite_client: SQLiteClient,
        *,
        ensure_schema: bool = True,
    ) -> None:
        self._client = sqlite_client
        if ensure_schema:
            self._client.executescript(RESEARCH_WORKSPACE_DDL)
            self._client.commit()

    def list_study_drafts(
        self,
        *,
        preset_key: str | None = None,
    ) -> tuple[ResearchStudyDraftRecord, ...]:
        """List study drafts ordered newest updated first."""
        if preset_key is not None:
            rows = self._client.fetchall(
                """
                SELECT study_id, preset_key, formula, universe_scope,
                       date_start, date_end, cost_bps, question_type,
                       regime_highlight, validation_scope, ablated_months_json,
                       observation_months_json, active_month, trial_max_weight,
                       checked_at, origin_snapshot_json, updated_at
                FROM research_study_drafts
                WHERE preset_key = ?
                ORDER BY updated_at DESC, study_id ASC
                """,
                (preset_key,),
            )
        else:
            rows = self._client.fetchall(
                """
                SELECT study_id, preset_key, formula, universe_scope,
                       date_start, date_end, cost_bps, question_type,
                       regime_highlight, validation_scope, ablated_months_json,
                       observation_months_json, active_month, trial_max_weight,
                       checked_at, origin_snapshot_json, updated_at
                FROM research_study_drafts
                ORDER BY updated_at DESC, study_id ASC
                """
            )
        return tuple(_row_to_study_draft(r) for r in rows)

    def get_study_draft(self, study_id: str) -> ResearchStudyDraftRecord | None:
        """Return one study draft by ``study_id``."""
        row = self._client.fetchone(
            """
            SELECT study_id, preset_key, formula, universe_scope,
                   date_start, date_end, cost_bps, question_type,
                   regime_highlight, validation_scope, ablated_months_json,
                   observation_months_json, active_month, trial_max_weight,
                   checked_at, origin_snapshot_json, updated_at
            FROM research_study_drafts
            WHERE study_id = ?
            """,
            (study_id,),
        )
        return _row_to_study_draft(row) if row is not None else None

    def upsert_study_draft(
        self, record: ResearchStudyDraftRecord
    ) -> ResearchStudyDraftRecord:
        """Insert or update one research study draft."""
        try:
            self._client.execute(
                """
                INSERT INTO research_study_drafts (
                    study_id, preset_key, formula, universe_scope,
                    date_start, date_end, cost_bps, question_type,
                    regime_highlight, validation_scope, ablated_months_json,
                    observation_months_json, active_month, trial_max_weight,
                    checked_at, origin_snapshot_json, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(study_id) DO UPDATE SET
                    preset_key = excluded.preset_key,
                    formula = excluded.formula,
                    universe_scope = excluded.universe_scope,
                    date_start = excluded.date_start,
                    date_end = excluded.date_end,
                    cost_bps = excluded.cost_bps,
                    question_type = excluded.question_type,
                    regime_highlight = excluded.regime_highlight,
                    validation_scope = excluded.validation_scope,
                    ablated_months_json = excluded.ablated_months_json,
                    observation_months_json = excluded.observation_months_json,
                    active_month = excluded.active_month,
                    trial_max_weight = excluded.trial_max_weight,
                    checked_at = excluded.checked_at,
                    origin_snapshot_json = excluded.origin_snapshot_json,
                    updated_at = excluded.updated_at
                """,
                (
                    record.study_id,
                    record.preset_key,
                    record.formula,
                    record.universe_scope,
                    record.date_start,
                    record.date_end,
                    record.cost_bps,
                    record.question_type,
                    record.regime_highlight,
                    record.validation_scope,
                    record.ablated_months_json,
                    record.observation_months_json,
                    record.active_month,
                    record.trial_max_weight,
                    record.checked_at,
                    record.origin_snapshot_json,
                    record.updated_at.isoformat(),
                ),
            )
            self._client.commit()
        except sqlite3.Error as exc:
            self._client.rollback()
            raise ResearchWorkspaceStorageError(
                f"failed to upsert study draft {record.study_id}: {exc}"
            ) from exc
        return record

    def delete_study_draft(self, study_id: str) -> bool:
        """Delete one study draft; return True if removed."""
        cur = self._client.execute(
            "DELETE FROM research_study_drafts WHERE study_id = ?",
            (study_id,),
        )
        self._client.commit()
        return cur.rowcount > 0

    def list_falsified_hypotheses(self) -> tuple[FalsifiedHypothesisRecord, ...]:
        """List archived falsified hypotheses newest first."""
        rows = self._client.fetchall(
            """
            SELECT hypothesis_id, formula, universe_scope,
                   evidence_summary, archived_date, created_at
            FROM falsified_hypotheses
            ORDER BY archived_date DESC, created_at DESC, hypothesis_id ASC
            """
        )
        return tuple(_row_to_falsified_hypothesis(r) for r in rows)

    def get_falsified_hypothesis(
        self, hypothesis_id: str
    ) -> FalsifiedHypothesisRecord | None:
        """Return one falsified hypothesis by ``hypothesis_id``."""
        row = self._client.fetchone(
            """
            SELECT hypothesis_id, formula, universe_scope,
                   evidence_summary, archived_date, created_at
            FROM falsified_hypotheses
            WHERE hypothesis_id = ?
            """,
            (hypothesis_id,),
        )
        return _row_to_falsified_hypothesis(row) if row is not None else None

    def save_falsified_hypothesis(
        self, record: FalsifiedHypothesisRecord
    ) -> FalsifiedHypothesisRecord:
        """Insert or update one falsified hypothesis."""
        try:
            self._client.execute(
                """
                INSERT INTO falsified_hypotheses (
                    hypothesis_id, formula, universe_scope,
                    evidence_summary, archived_date, created_at
                ) VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(hypothesis_id) DO UPDATE SET
                    formula = excluded.formula,
                    universe_scope = excluded.universe_scope,
                    evidence_summary = excluded.evidence_summary,
                    archived_date = excluded.archived_date
                """,
                (
                    record.hypothesis_id,
                    record.formula,
                    record.universe_scope,
                    record.evidence_summary,
                    record.archived_date,
                    record.created_at.isoformat(),
                ),
            )
            self._client.commit()
        except sqlite3.Error as exc:
            self._client.rollback()
            raise ResearchWorkspaceStorageError(
                f"failed to save falsified hypothesis {record.hypothesis_id}: {exc}"
            ) from exc
        return record

    def delete_falsified_hypothesis(self, hypothesis_id: str) -> bool:
        """Delete one falsified hypothesis; return True if removed."""
        cur = self._client.execute(
            "DELETE FROM falsified_hypotheses WHERE hypothesis_id = ?",
            (hypothesis_id,),
        )
        self._client.commit()
        return cur.rowcount > 0

    def list_comparison_evidences(
        self,
        *,
        baseline_run_id: str | None = None,
        variant_run_id: str | None = None,
    ) -> tuple[SavedComparisonEvidenceRecord, ...]:
        """List saved comparison evidences newest first."""
        rows = self._client.fetchall(
            """
            SELECT evidence_id, baseline_run_id, variant_run_id, active_tab,
                   cursor_date, zoom_start, zoom_end, snapshot_readings_json,
                   user_judgment, created_at
            FROM saved_comparison_evidences
            WHERE (? IS NULL OR baseline_run_id = ?)
              AND (? IS NULL OR variant_run_id = ?)
            ORDER BY created_at DESC, evidence_id ASC
            """,
            (
                baseline_run_id,
                baseline_run_id,
                variant_run_id,
                variant_run_id,
            ),
        )
        return tuple(_row_to_comparison_evidence(r) for r in rows)

    def get_comparison_evidence(
        self, evidence_id: str
    ) -> SavedComparisonEvidenceRecord | None:
        """Return one saved comparison evidence by ``evidence_id``."""
        row = self._client.fetchone(
            """
            SELECT evidence_id, baseline_run_id, variant_run_id, active_tab,
                   cursor_date, zoom_start, zoom_end, snapshot_readings_json,
                   user_judgment, created_at
            FROM saved_comparison_evidences
            WHERE evidence_id = ?
            """,
            (evidence_id,),
        )
        return _row_to_comparison_evidence(row) if row is not None else None

    def save_comparison_evidence(
        self, record: SavedComparisonEvidenceRecord
    ) -> SavedComparisonEvidenceRecord:
        """Insert or update one saved comparison evidence."""
        try:
            self._client.execute(
                """
                INSERT INTO saved_comparison_evidences (
                    evidence_id, baseline_run_id, variant_run_id, active_tab,
                    cursor_date, zoom_start, zoom_end, snapshot_readings_json,
                    user_judgment, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(evidence_id) DO UPDATE SET
                    active_tab = excluded.active_tab,
                    cursor_date = excluded.cursor_date,
                    zoom_start = excluded.zoom_start,
                    zoom_end = excluded.zoom_end,
                    snapshot_readings_json = excluded.snapshot_readings_json,
                    user_judgment = excluded.user_judgment
                """,
                (
                    record.evidence_id,
                    record.baseline_run_id,
                    record.variant_run_id,
                    record.active_tab,
                    record.cursor_date,
                    record.zoom_start,
                    record.zoom_end,
                    record.snapshot_readings_json,
                    record.user_judgment,
                    record.created_at.isoformat(),
                ),
            )
            self._client.commit()
        except sqlite3.Error as exc:
            self._client.rollback()
            raise ResearchWorkspaceStorageError(
                f"failed to save comparison evidence {record.evidence_id}: {exc}"
            ) from exc
        return record

    def delete_comparison_evidence(self, evidence_id: str) -> bool:
        """Delete one saved comparison evidence; return True if removed."""
        cur = self._client.execute(
            "DELETE FROM saved_comparison_evidences WHERE evidence_id = ?",
            (evidence_id,),
        )
        self._client.commit()
        return cur.rowcount > 0

    def list_private_notes(
        self,
        *,
        snapshot_as_of_date: str | None = None,
        subject_type: str | None = None,
        subject_id: str | None = None,
    ) -> tuple[PrivateResearchNoteRecord, ...]:
        """List private research notes matching optional snapshot/subject filters."""
        rows = self._client.fetchall(
            """
            SELECT note_id, snapshot_as_of_date, subject_type, subject_id,
                   content, updated_at
            FROM private_research_notes
            WHERE (? IS NULL OR snapshot_as_of_date = ?)
              AND (? IS NULL OR subject_type = ?)
              AND (? IS NULL OR subject_id = ?)
            ORDER BY updated_at DESC, note_id ASC
            """,
            (
                snapshot_as_of_date,
                snapshot_as_of_date,
                subject_type,
                subject_type,
                subject_id,
                subject_id,
            ),
        )
        return tuple(_row_to_private_note(r) for r in rows)

    def get_private_note(self, note_id: str) -> PrivateResearchNoteRecord | None:
        """Return one private research note by ``note_id``."""
        row = self._client.fetchone(
            """
            SELECT note_id, snapshot_as_of_date, subject_type, subject_id,
                   content, updated_at
            FROM private_research_notes
            WHERE note_id = ?
            """,
            (note_id,),
        )
        return _row_to_private_note(row) if row is not None else None

    def upsert_private_note(
        self, record: PrivateResearchNoteRecord
    ) -> PrivateResearchNoteRecord:
        """Insert or update one snapshot-bound private research note."""
        try:
            self._client.execute(
                """
                INSERT INTO private_research_notes (
                    note_id, snapshot_as_of_date, subject_type, subject_id,
                    content, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(note_id) DO UPDATE SET
                    snapshot_as_of_date = excluded.snapshot_as_of_date,
                    subject_type = excluded.subject_type,
                    subject_id = excluded.subject_id,
                    content = excluded.content,
                    updated_at = excluded.updated_at
                """,
                (
                    record.note_id,
                    record.snapshot_as_of_date,
                    record.subject_type,
                    record.subject_id,
                    record.content,
                    record.updated_at.isoformat(),
                ),
            )
            self._client.commit()
        except sqlite3.Error as exc:
            self._client.rollback()
            raise ResearchWorkspaceStorageError(
                f"failed to upsert private note {record.note_id}: {exc}"
            ) from exc
        return record

    def delete_private_note(self, note_id: str) -> bool:
        """Delete one private research note; return True if removed."""
        cur = self._client.execute(
            "DELETE FROM private_research_notes WHERE note_id = ?",
            (note_id,),
        )
        self._client.commit()
        return cur.rowcount > 0

    def list_blind_replay_sessions(
        self,
        *,
        account_id: str | None = None,
        instrument_id: int | None = None,
    ) -> tuple[BlindReplaySessionRecord, ...]:
        """List blind replay sessions ordered newest updated first."""
        if instrument_id is not None and not is_sqlite_int64(instrument_id):
            return ()
        rows = self._client.fetchall(
            """
            SELECT session_id, account_id, trade_ref, instrument_id,
                   entry_bar_index, replay_seen_watermark, step_drafts_json,
                   locked_decision_json, judgment_caliber, revealed_outcome_json,
                   bars_snapshot_json, attempt_number, created_at, updated_at
            FROM blind_replay_sessions
            WHERE (? IS NULL OR account_id = ?)
              AND (? IS NULL OR instrument_id = ?)
            ORDER BY updated_at DESC, session_id ASC
            """,
            (account_id, account_id, instrument_id, instrument_id),
        )
        return tuple(_row_to_blind_replay(r) for r in rows)

    def get_blind_replay_session(
        self, session_id: str
    ) -> BlindReplaySessionRecord | None:
        """Return one blind replay session by ``session_id``."""
        row = self._client.fetchone(
            """
            SELECT session_id, account_id, trade_ref, instrument_id,
                   entry_bar_index, replay_seen_watermark, step_drafts_json,
                   locked_decision_json, judgment_caliber, revealed_outcome_json,
                   bars_snapshot_json, attempt_number, created_at, updated_at
            FROM blind_replay_sessions
            WHERE session_id = ?
            """,
            (session_id,),
        )
        return _row_to_blind_replay(row) if row is not None else None

    def upsert_blind_replay_session(
        self, record: BlindReplaySessionRecord
    ) -> BlindReplaySessionRecord:
        """Atomically upsert blind replay session with monotonic watermark."""
        conn = self._client.conn
        nested = conn.in_transaction
        sp_name = "sp_blind_replay_upsert"
        try:
            if nested:
                conn.execute(f"SAVEPOINT {sp_name}")
            else:
                conn.execute("BEGIN IMMEDIATE")
            conn.execute(
                """
                INSERT INTO blind_replay_sessions (
                    session_id, account_id, trade_ref, instrument_id,
                    entry_bar_index, replay_seen_watermark, step_drafts_json,
                    locked_decision_json, judgment_caliber, revealed_outcome_json,
                    bars_snapshot_json, attempt_number, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(session_id) DO UPDATE SET
                    replay_seen_watermark = MAX(
                        blind_replay_sessions.replay_seen_watermark,
                        excluded.replay_seen_watermark
                    ),
                    step_drafts_json = excluded.step_drafts_json,
                    locked_decision_json = excluded.locked_decision_json,
                    judgment_caliber = excluded.judgment_caliber,
                    revealed_outcome_json = excluded.revealed_outcome_json,
                    bars_snapshot_json = excluded.bars_snapshot_json,
                    attempt_number = MAX(
                        blind_replay_sessions.attempt_number,
                        excluded.attempt_number
                    ),
                    updated_at = excluded.updated_at
                """,
                (
                    record.session_id,
                    record.account_id,
                    record.trade_ref,
                    record.instrument_id,
                    record.entry_bar_index,
                    record.replay_seen_watermark,
                    record.step_drafts_json,
                    record.locked_decision_json,
                    record.judgment_caliber,
                    record.revealed_outcome_json,
                    record.bars_snapshot_json,
                    record.attempt_number,
                    record.created_at.isoformat(),
                    record.updated_at.isoformat(),
                ),
            )
            if nested:
                conn.execute(f"RELEASE SAVEPOINT {sp_name}")
            else:
                conn.commit()
        except sqlite3.Error as exc:
            if nested:
                conn.execute(f"ROLLBACK TO SAVEPOINT {sp_name}")
                conn.execute(f"RELEASE SAVEPOINT {sp_name}")
            else:
                conn.rollback()
            raise ResearchWorkspaceStorageError(
                f"failed to upsert blind replay session {record.session_id}: {exc}"
            ) from exc
        saved = self.get_blind_replay_session(record.session_id)
        if saved is None:
            raise ResearchWorkspaceStorageError(
                f"blind replay session {record.session_id} missing after upsert"
            )
        return saved
