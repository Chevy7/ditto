"""Analysis research workspace contracts (study drafts, hypotheses, evidence)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Literal, Protocol

__all__ = [
    "BlindReplayCaliber",
    "BlindReplaySessionRecord",
    "FalsifiedHypothesisRecord",
    "PrivateResearchNoteRecord",
    "ResearchStudyDraftRecord",
    "ResearchWorkspaceStorePort",
    "SavedComparisonEvidenceRecord",
    "StudyQuestionType",
    "StudyValidationScope",
]

type StudyQuestionType = Literal[
    "crash_breadth",
    "holding_inversion",
    "concentration",
    "custom",
]
type StudyValidationScope = Literal[
    "all_target_regime",
    "failed_only",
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
        self, record: ResearchStudyDraftRecord, *, create_only: bool = False
    ) -> ResearchStudyDraftRecord | None:
        """Return None if a create-only write would replace an existing draft."""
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
