"""Centralized canonical v7 STRICT DDL fragments for strategy specs & portfolios."""

from __future__ import annotations

from typing import Final

__all__ = [
    "EOD_SIGNAL_PACKAGES_DDL",
    "SCREENER_SAVED_RUNS_DDL",
    "SCREENER_WATCHED_FILTERS_DDL",
    "STRATEGY_PORTFOLIOS_DDL",
    "STRATEGY_SPECS_DDL",
]

STRATEGY_SPECS_DDL: Final[str] = """
CREATE TABLE IF NOT EXISTS strategy_spec (
    strategy_id TEXT NOT NULL,
    version INTEGER NOT NULL,
    state TEXT NOT NULL CHECK (state IN ('draft', 'active', 'archived')),
    spec_hash TEXT NOT NULL,
    auto_follow_paper INTEGER NOT NULL DEFAULT 0 CHECK (auto_follow_paper IN (0, 1)),
    paper_price_mode TEXT NOT NULL DEFAULT 'next_open',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    payload_json TEXT NOT NULL CHECK (json_valid(payload_json)),
    PRIMARY KEY (strategy_id, version)
) STRICT;

CREATE INDEX IF NOT EXISTS idx_strategy_spec_state
    ON strategy_spec(state, updated_at DESC);
CREATE INDEX IF NOT EXISTS idx_strategy_spec_active
    ON strategy_spec(strategy_id, version DESC)
    WHERE state = 'active';
"""

SCREENER_WATCHED_FILTERS_DDL: Final[str] = """
CREATE TABLE IF NOT EXISTS screener_watched_filter (
    screener_id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    spec_hash TEXT NOT NULL,
    enabled INTEGER NOT NULL DEFAULT 1 CHECK (enabled IN (0, 1)),
    updated_at TEXT NOT NULL,
    payload_json TEXT NOT NULL CHECK (json_valid(payload_json))
) STRICT;
"""

SCREENER_SAVED_RUNS_DDL: Final[str] = """
CREATE TABLE IF NOT EXISTS screener_saved_run (
    run_id TEXT PRIMARY KEY,
    screener_id TEXT NOT NULL,
    spec_hash TEXT NOT NULL,
    trade_date TEXT NOT NULL,
    as_of_phase TEXT NOT NULL CHECK (as_of_phase IN ('PRE_OPEN', 'POST_CLOSE')),
    created_at TEXT NOT NULL,
    payload_json TEXT NOT NULL CHECK (json_valid(payload_json)),
    UNIQUE (screener_id, spec_hash, trade_date, as_of_phase)
) STRICT;

CREATE INDEX IF NOT EXISTS idx_screener_saved_run_lookup
    ON screener_saved_run(screener_id, spec_hash, trade_date DESC);
"""

EOD_SIGNAL_PACKAGES_DDL: Final[str] = """
CREATE TABLE IF NOT EXISTS eod_signal_package (
    package_id TEXT PRIMARY KEY,
    strategy_id TEXT NOT NULL,
    strategy_version INTEGER NOT NULL,
    signal_date TEXT NOT NULL,
    intended_trade_date TEXT NOT NULL,
    spec_hash TEXT NOT NULL,
    created_at TEXT NOT NULL,
    payload_json TEXT NOT NULL CHECK (json_valid(payload_json)),
    UNIQUE (strategy_id, strategy_version, signal_date)
) STRICT;

CREATE INDEX IF NOT EXISTS idx_eod_signal_package_date
    ON eod_signal_package(signal_date DESC, strategy_id);
"""

STRATEGY_PORTFOLIOS_DDL: Final[str] = """
CREATE TABLE IF NOT EXISTS strategy_portfolio (
    portfolio_id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    weighting_mode TEXT NOT NULL
        CHECK (weighting_mode IN ('fixed', 'inverse_vol', 'risk_parity')),
    rebalance_sync_mode TEXT NOT NULL DEFAULT 'unified'
        CHECK (rebalance_sync_mode IN ('unified', 'independent')),
    status TEXT NOT NULL DEFAULT 'active'
        CHECK (status IN ('active', 'paused', 'archived')),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
) STRICT;

CREATE TABLE IF NOT EXISTS strategy_portfolio_member (
    portfolio_id TEXT NOT NULL,
    strategy_id TEXT NOT NULL,
    fixed_weight REAL,
    enabled INTEGER NOT NULL DEFAULT 1 CHECK (enabled IN (0, 1)),
    PRIMARY KEY (portfolio_id, strategy_id),
    FOREIGN KEY (portfolio_id)
        REFERENCES strategy_portfolio(portfolio_id) ON DELETE CASCADE
) STRICT, WITHOUT ROWID;

CREATE INDEX IF NOT EXISTS idx_strategy_portfolio_member_strategy
    ON strategy_portfolio_member(strategy_id);
"""
