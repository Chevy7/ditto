"""Centralized canonical v6 STRICT DDL fragments for analysis research review tables."""

from __future__ import annotations

from typing import Final

__all__ = [
    "ACCOUNT_PERIOD_REVIEWS_DDL",
    "NEXT_DAY_PLANS_DDL",
    "RESEARCH_JUDGMENTS_DDL",
    "RESEARCH_WORKSPACE_DDL",
]

NEXT_DAY_PLANS_DDL: Final[str] = """
CREATE TABLE IF NOT EXISTS next_day_plans (
    plan_id TEXT PRIMARY KEY,
    observation_date TEXT NOT NULL,
    created_at TEXT NOT NULL,
    payload_json TEXT NOT NULL CHECK (json_valid(payload_json))
) STRICT;

CREATE INDEX IF NOT EXISTS idx_next_day_plans_recent
    ON next_day_plans(created_at DESC, plan_id DESC);
CREATE INDEX IF NOT EXISTS idx_next_day_plans_observation
    ON next_day_plans(observation_date DESC, created_at DESC, plan_id DESC);
"""

RESEARCH_JUDGMENTS_DDL: Final[str] = """
CREATE TABLE IF NOT EXISTS research_judgments (
    judgment_id TEXT PRIMARY KEY,
    created_at TEXT NOT NULL,
    payload_json TEXT NOT NULL CHECK (json_valid(payload_json))
) STRICT;

CREATE INDEX IF NOT EXISTS idx_research_judgments_recent
    ON research_judgments(created_at DESC, judgment_id DESC);
"""

ACCOUNT_PERIOD_REVIEWS_DDL: Final[str] = """
CREATE TABLE IF NOT EXISTS account_period_reviews (
    review_id TEXT PRIMARY KEY,
    created_at TEXT NOT NULL,
    payload_json TEXT NOT NULL CHECK (json_valid(payload_json))
) STRICT;

CREATE INDEX IF NOT EXISTS idx_account_period_reviews_recent
    ON account_period_reviews(created_at DESC, review_id DESC);
"""

RESEARCH_WORKSPACE_DDL: Final[str] = """
CREATE TABLE IF NOT EXISTS research_study_drafts (
    study_id TEXT PRIMARY KEY,
    preset_key TEXT NOT NULL,
    formula TEXT NOT NULL,
    universe_scope TEXT NOT NULL,
    date_start TEXT NOT NULL,
    date_end TEXT NOT NULL,
    cost_bps REAL NOT NULL,
    question_type TEXT NOT NULL CHECK (
        question_type IN (
            'crash_breadth', 'holding_inversion', 'concentration', 'custom'
        )
    ),
    regime_highlight TEXT,
    validation_scope TEXT NOT NULL CHECK (
        validation_scope IN (
            'all_crash_3of3', 'failed_only_2of3', 'inversion_pair', 'full'
        )
    ),
    ablated_months_json TEXT NOT NULL DEFAULT '[]'
        CHECK (json_valid(ablated_months_json)),
    observation_months_json TEXT NOT NULL DEFAULT '[]'
        CHECK (json_valid(observation_months_json)),
    active_month TEXT,
    trial_max_weight REAL,
    checked_at TEXT,
    origin_snapshot_json TEXT NOT NULL DEFAULT '{}'
        CHECK (json_valid(origin_snapshot_json)),
    updated_at TEXT NOT NULL
) STRICT;

CREATE TABLE IF NOT EXISTS falsified_hypotheses (
    hypothesis_id TEXT PRIMARY KEY,
    formula TEXT NOT NULL,
    universe_scope TEXT NOT NULL,
    evidence_summary TEXT NOT NULL,
    archived_date TEXT NOT NULL,
    created_at TEXT NOT NULL
) STRICT;

CREATE TABLE IF NOT EXISTS saved_comparison_evidence (
    evidence_id TEXT PRIMARY KEY,
    baseline_run_id TEXT NOT NULL,
    variant_run_id TEXT NOT NULL,
    active_tab TEXT NOT NULL,
    cursor_date TEXT,
    zoom_start TEXT,
    zoom_end TEXT,
    snapshot_readings_json TEXT NOT NULL DEFAULT '{}'
        CHECK (json_valid(snapshot_readings_json)),
    user_judgment TEXT,
    created_at TEXT NOT NULL
) STRICT;

CREATE TABLE IF NOT EXISTS private_research_notes (
    note_id TEXT PRIMARY KEY,
    snapshot_as_of_date TEXT NOT NULL,
    subject_type TEXT NOT NULL,
    subject_id TEXT NOT NULL,
    content TEXT NOT NULL,
    updated_at TEXT NOT NULL
) STRICT;

CREATE TABLE IF NOT EXISTS blind_replay_sessions (
    session_id TEXT PRIMARY KEY,
    account_id TEXT NOT NULL,
    trade_ref TEXT NOT NULL,
    instrument_id INTEGER NOT NULL CHECK (instrument_id > 0),
    ticker TEXT NOT NULL,
    entry_bar_index INTEGER NOT NULL CHECK (entry_bar_index >= 0),
    replay_seen_watermark INTEGER NOT NULL CHECK (replay_seen_watermark >= 0),
    step_drafts_json TEXT NOT NULL DEFAULT '{}' CHECK (json_valid(step_drafts_json)),
    locked_decision_json TEXT
        CHECK (locked_decision_json IS NULL OR json_valid(locked_decision_json)),
    judgment_caliber TEXT CHECK (
        judgment_caliber IS NULL
        OR judgment_caliber IN ('first_observation', 'rewind_review', 'retry_practice')
    ),
    revealed_outcome_json TEXT
        CHECK (revealed_outcome_json IS NULL OR json_valid(revealed_outcome_json)),
    bars_snapshot_json TEXT NOT NULL DEFAULT '[]'
        CHECK (json_valid(bars_snapshot_json)),
    attempt_number INTEGER NOT NULL DEFAULT 1 CHECK (attempt_number >= 1),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
) STRICT;

CREATE INDEX IF NOT EXISTS idx_research_study_drafts_preset_updated
    ON research_study_drafts(preset_key, updated_at DESC);
CREATE INDEX IF NOT EXISTS idx_falsified_hypotheses_archived
    ON falsified_hypotheses(archived_date DESC, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_saved_comparison_evidence_runs
    ON saved_comparison_evidence(baseline_run_id, variant_run_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_private_research_notes_snapshot
    ON private_research_notes(snapshot_as_of_date DESC, subject_type, subject_id);
CREATE INDEX IF NOT EXISTS idx_blind_replay_sessions_account
    ON blind_replay_sessions(account_id, updated_at DESC);
"""
