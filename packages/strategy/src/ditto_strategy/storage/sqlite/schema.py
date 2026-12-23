"""Centralized canonical v7 STRICT DDL fragments for strategy workstation tables."""

from __future__ import annotations

from typing import Final

from ditto_strategy.specs._schema import (
    EOD_SIGNAL_PACKAGES_DDL,
    SCREENER_SAVED_RUNS_DDL,
    SCREENER_WATCHED_FILTERS_DDL,
    STRATEGY_PORTFOLIOS_DDL,
    STRATEGY_SPECS_DDL,
)

__all__ = [
    "BACKTEST_ARTIFACTS_DDL",
    "BACKTEST_RUNS_DDL",
    "EOD_SIGNAL_PACKAGES_DDL",
    "SCREENER_SAVED_RUNS_DDL",
    "SCREENER_WATCHED_FILTERS_DDL",
    "STRATEGY_PORTFOLIOS_DDL",
    "STRATEGY_SPECS_DDL",
    "STRATEGY_TRIAL_COUNTER_DDL",
    "STRATEGY_TRIAL_DEDUP_DDL",
]

STRATEGY_TRIAL_DEDUP_DDL: Final[str] = """
CREATE TABLE IF NOT EXISTS strategy_trial_dedup (
    dedup_key TEXT PRIMARY KEY,
    strategy_family TEXT NOT NULL,
    trial_scope TEXT NOT NULL
        CHECK (trial_scope IN ('candidate', 'walk_forward_design')),
    recorded_trials INTEGER NOT NULL CHECK (recorded_trials >= 0),
    spec_fingerprint TEXT NOT NULL,
    first_recorded_at TEXT NOT NULL
) STRICT, WITHOUT ROWID;

CREATE INDEX IF NOT EXISTS idx_strategy_trial_dedup_family_scope
    ON strategy_trial_dedup (strategy_family, trial_scope);
"""

STRATEGY_TRIAL_COUNTER_DDL: Final[str] = (
    """
CREATE TABLE IF NOT EXISTS strategy_trial_counter (
    strategy_family TEXT PRIMARY KEY,
    trial_count INTEGER NOT NULL DEFAULT 0 CHECK (trial_count >= 0),
    sharpe_samples_json TEXT NOT NULL DEFAULT '[]'
        CHECK (json_valid(sharpe_samples_json)),
    best_sharpe REAL,
    updated_at TEXT NOT NULL
) STRICT;
"""
    + STRATEGY_TRIAL_DEDUP_DDL
)

BACKTEST_RUNS_DDL: Final[str] = """
CREATE TABLE IF NOT EXISTS backtest_run (
    run_id TEXT PRIMARY KEY,
    strategy_id TEXT NOT NULL,
    strategy_version INTEGER,
    mode TEXT NOT NULL DEFAULT 'backtest',
    status TEXT NOT NULL DEFAULT 'pending',
    started_at TEXT,
    completed_at TEXT,
    error_message TEXT,
    parent_run_id TEXT,
    progress_pct REAL NOT NULL DEFAULT 0.0,
    current_step TEXT,
    completed_days INTEGER NOT NULL DEFAULT 0,
    total_days INTEGER NOT NULL DEFAULT 0,
    config_json TEXT CHECK (config_json IS NULL OR json_valid(config_json))
) STRICT;

CREATE INDEX IF NOT EXISTS idx_backtest_run_strategy_id ON backtest_run(strategy_id);
CREATE INDEX IF NOT EXISTS idx_backtest_run_status ON backtest_run(status);
CREATE INDEX IF NOT EXISTS idx_backtest_run_parent_run_id
    ON backtest_run(parent_run_id);
-- Aligned with backtest_run schema/lifecycle (started_at + 'pending'/'running';
-- backtest_run has no created_at column and never persists 'queued').
CREATE INDEX IF NOT EXISTS idx_backtest_run_inflight
    ON backtest_run(started_at ASC)
    WHERE status IN ('pending', 'running');

CREATE TABLE IF NOT EXISTS backtest_run_checkpoint (
    run_id TEXT PRIMARY KEY,
    strategy_id TEXT NOT NULL,
    strategy_version INTEGER,
    mode TEXT NOT NULL DEFAULT 'backtest',
    completed_trade_date TEXT NOT NULL,
    resume_from TEXT,
    completed_days INTEGER NOT NULL DEFAULT 0,
    total_days INTEGER NOT NULL DEFAULT 0,
    nav REAL NOT NULL DEFAULT 0.0,
    order_count INTEGER NOT NULL DEFAULT 0,
    fill_count INTEGER NOT NULL DEFAULT 0,
    account_state_json TEXT
        CHECK (account_state_json IS NULL OR json_valid(account_state_json)),
    account_state_hash TEXT,
    settlement_state_json TEXT
        CHECK (settlement_state_json IS NULL OR json_valid(settlement_state_json)),
    settlement_state_hash TEXT,
    runtime_state_json TEXT
        CHECK (runtime_state_json IS NULL OR json_valid(runtime_state_json)),
    runtime_state_hash TEXT,
    updated_at TEXT
) STRICT;

CREATE INDEX IF NOT EXISTS idx_backtest_run_checkpoint_strategy_id
    ON backtest_run_checkpoint(strategy_id);
CREATE INDEX IF NOT EXISTS idx_backtest_run_checkpoint_completed_trade_date
    ON backtest_run_checkpoint(completed_trade_date);
"""

BACKTEST_ARTIFACTS_DDL: Final[str] = """
CREATE TABLE IF NOT EXISTS backtest_artifact (
    artifact_id TEXT PRIMARY KEY,
    strategy_id TEXT NOT NULL,
    run_id TEXT NOT NULL,
    artifact_type TEXT NOT NULL,
    file_path TEXT,
    metadata TEXT NOT NULL DEFAULT '{}' CHECK (json_valid(metadata)),
    status TEXT NOT NULL DEFAULT 'active',
    created_at TEXT NOT NULL
) STRICT;

CREATE INDEX IF NOT EXISTS idx_backtest_artifact_strategy_id
    ON backtest_artifact(strategy_id);
CREATE INDEX IF NOT EXISTS idx_backtest_artifact_status
    ON backtest_artifact(status);
CREATE INDEX IF NOT EXISTS idx_backtest_artifact_run_kind
    ON backtest_artifact(run_id, artifact_type, created_at DESC);
"""
