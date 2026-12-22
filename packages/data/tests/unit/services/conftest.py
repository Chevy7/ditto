"""SQLite fixtures scoped to data service unit tests."""

from __future__ import annotations

from collections.abc import Generator
from pathlib import Path

import pytest
from ditto_platform.foundation.db.sqlite_pool import SQLitePool
from ditto_platform.foundation.storage.sqlite_client import SQLiteClient

_V7_UNIVERSE_DDL = """
DROP TABLE IF EXISTS universe_membership_observation;
DROP TABLE IF EXISTS universe_constituent_prior_metadata;
DROP TABLE IF EXISTS universe_constituent;
DROP TABLE IF EXISTS universe_rebalance;
DROP TABLE IF EXISTS universe;

CREATE TABLE universe (
    universe_id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    description TEXT,
    universe_type TEXT NOT NULL,
    source_ref TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT
) STRICT;

CREATE TABLE universe_constituent (
    universe_id TEXT NOT NULL,
    instrument_id INTEGER NOT NULL,
    ticker TEXT,
    effective_from TEXT NOT NULL,
    effective_to TEXT,
    weight REAL DEFAULT 1.0,
    source TEXT,
    source_ticker TEXT,
    created_at TEXT NOT NULL,
    PRIMARY KEY (universe_id, instrument_id, effective_from),
    FOREIGN KEY (universe_id) REFERENCES universe(universe_id)
) STRICT, WITHOUT ROWID;

CREATE TABLE universe_membership_observation (
    universe_id TEXT NOT NULL,
    instrument_id INTEGER NOT NULL,
    effective_from TEXT NOT NULL,
    known_at TEXT,
    known_at_source TEXT,
    effective_to_known_at TEXT,
    effective_to_known_at_source TEXT,
    roster_asof TEXT,
    same_day_history TEXT NOT NULL DEFAULT '[]'
        CHECK (json_valid(same_day_history) AND json_type(same_day_history) = 'array'),
    PRIMARY KEY (universe_id, instrument_id, effective_from),
    FOREIGN KEY (universe_id, instrument_id, effective_from)
        REFERENCES universe_constituent(universe_id, instrument_id, effective_from)
        ON DELETE CASCADE,
    CHECK ((known_at IS NULL) = (known_at_source IS NULL)),
    CHECK ((effective_to_known_at IS NULL) = (effective_to_known_at_source IS NULL)),
    CHECK (known_at IS NOT NULL OR effective_to_known_at IS NOT NULL
        OR roster_asof IS NOT NULL)
) STRICT;

CREATE TABLE universe_constituent_prior_metadata (
    universe_id TEXT NOT NULL,
    instrument_id INTEGER NOT NULL,
    membership_from TEXT NOT NULL,
    effective_to TEXT NOT NULL,
    weight REAL,
    source TEXT,
    source_ticker TEXT,
    PRIMARY KEY (universe_id, instrument_id, membership_from, effective_to),
    FOREIGN KEY (universe_id, instrument_id, membership_from)
        REFERENCES universe_constituent(universe_id, instrument_id, effective_from)
        ON DELETE CASCADE,
    CHECK (effective_to > membership_from)
) STRICT, WITHOUT ROWID;

CREATE TABLE universe_rebalance (
    universe_id TEXT NOT NULL,
    rebalance_date TEXT NOT NULL,
    description TEXT,
    PRIMARY KEY (universe_id, rebalance_date),
    FOREIGN KEY (universe_id) REFERENCES universe(universe_id)
) STRICT, WITHOUT ROWID;

CREATE INDEX idx_universe_constituent_current
    ON universe_constituent(universe_id, instrument_id)
    WHERE effective_to IS NULL;
CREATE INDEX idx_universe_constituent_pit
    ON universe_constituent(universe_id, effective_from, effective_to);
"""


@pytest.fixture
def sqlite_memory_pool(sqlite_schema_path: Path) -> Generator[SQLitePool]:
    """提供内存 SQLite 数据库池（legacy derived + v7 singular universes）。"""
    pool = SQLitePool(":memory:", schema_path=sqlite_schema_path)
    try:
        pool.init_schema()
        with pool.get_connection() as conn:
            conn.executescript(_V7_UNIVERSE_DDL)
        yield pool
    finally:
        pool.close()


@pytest.fixture
def sqlite_client(sqlite_memory_pool: SQLitePool) -> SQLiteClient:
    """提供 SQLite 客户端，基于内存数据库。"""
    return SQLiteClient(sqlite_memory_pool)
