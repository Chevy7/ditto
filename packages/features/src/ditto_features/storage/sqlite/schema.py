"""Centralized canonical v6 STRICT DDL fragments for features workstation tables."""

from __future__ import annotations

from typing import Final

__all__ = [
    "CUSTOM_FACTORS_DDL",
    "EXTERNAL_ALPHA_SIGNALS_DDL",
]

CUSTOM_FACTORS_DDL: Final[str] = """
CREATE TABLE IF NOT EXISTS custom_factors (
    factor_id TEXT PRIMARY KEY,
    name TEXT NOT NULL UNIQUE,
    expression TEXT NOT NULL,
    asset_class TEXT NOT NULL DEFAULT 'stock' CHECK (asset_class IN ('stock', 'etf')),
    category TEXT NOT NULL DEFAULT 'custom',
    description TEXT,
    tags_json TEXT NOT NULL DEFAULT '[]' CHECK (json_valid(tags_json)),
    last_ic REAL,
    last_icir REAL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
) STRICT;

CREATE INDEX IF NOT EXISTS idx_custom_factors_updated_at
    ON custom_factors(updated_at DESC);
"""

EXTERNAL_ALPHA_SIGNALS_DDL: Final[str] = """
CREATE TABLE IF NOT EXISTS external_alpha_signals (
    signal_name TEXT PRIMARY KEY,
    storage_path TEXT NOT NULL,
    file_format TEXT NOT NULL CHECK (file_format IN ('parquet', 'csv')),
    asset_class TEXT NOT NULL DEFAULT 'stock' CHECK (asset_class IN ('stock', 'etf')),
    description TEXT,
    row_count INTEGER NOT NULL DEFAULT 0 CHECK (row_count >= 0),
    instrument_count INTEGER NOT NULL DEFAULT 0 CHECK (instrument_count >= 0),
    min_trade_date TEXT,
    max_trade_date TEXT,
    has_available_at INTEGER NOT NULL DEFAULT 0 CHECK (has_available_at IN (0, 1)),
    checksum_sha256 TEXT,
    registered_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
) STRICT;
"""
