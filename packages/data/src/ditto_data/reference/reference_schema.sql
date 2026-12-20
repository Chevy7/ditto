-- Ditto ADR 0024 RPO=0 Reference & Security Master Database (data/reference/reference.sqlite)
-- Strictly 3 canonical reference tables (~1.5 MB). Included in daily --profile core hot backup.
-- Never wiped when rebuilding data/lake/ or data/catalog/ so ledger instrument_ids stay stable.

PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS instrument_master (
    instrument_id INTEGER PRIMARY KEY,
    ts_code TEXT NOT NULL UNIQUE,
    ticker TEXT NOT NULL,
    name TEXT NOT NULL,
    asset_class TEXT NOT NULL CHECK (asset_class IN ('stock', 'etf', 'index', 'futures')),
    exchange TEXT NOT NULL,
    board TEXT,
    list_date TEXT,
    delist_date TEXT,
    is_active INTEGER NOT NULL DEFAULT 1 CHECK (is_active IN (0, 1)),
    etf_category TEXT,
    settlement_cycle INTEGER,
    limit_pct REAL,
    nav_lag_days INTEGER,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_instrument_master_asset_exchange
    ON instrument_master (asset_class, exchange, is_active);

CREATE INDEX IF NOT EXISTS idx_instrument_master_ticker
    ON instrument_master (ticker);

CREATE TABLE IF NOT EXISTS instrument_alias (
    alias_id INTEGER PRIMARY KEY AUTOINCREMENT,
    instrument_id INTEGER NOT NULL REFERENCES instrument_master(instrument_id),
    source TEXT NOT NULL,
    alias_code TEXT NOT NULL,
    effective_from TEXT NOT NULL,
    effective_to TEXT,
    UNIQUE (source, alias_code, effective_from)
);

CREATE INDEX IF NOT EXISTS idx_instrument_alias_lookup
    ON instrument_alias (alias_code, source, effective_from, effective_to);

CREATE TABLE IF NOT EXISTS trading_calendar (
    exchange TEXT NOT NULL,
    trade_date TEXT NOT NULL,
    is_open INTEGER NOT NULL CHECK (is_open IN (0, 1)),
    session_ordinal INTEGER,
    prev_open_date TEXT,
    next_open_date TEXT,
    PRIMARY KEY (exchange, trade_date)
);

CREATE INDEX IF NOT EXISTS idx_trading_calendar_open
    ON trading_calendar (exchange, is_open, trade_date);
