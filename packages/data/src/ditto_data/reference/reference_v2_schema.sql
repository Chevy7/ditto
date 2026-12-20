-- Ditto ADR 0024 / local-218 v2 Reference & Security Master Migration
-- Rebuilds all 3 reference tables with SQLite STRICT enforcement, widens
-- instrument_master.asset_class to include 'cb' and 'repo', renames
-- limit_pct -> price_limit_rate, normalizes nullable empty strings to NULL,
-- and normalizes updated_at timestamps to UTC ISO-8601 (...Z).

CREATE TABLE instrument_master__v2 (
    instrument_id INTEGER PRIMARY KEY,
    ts_code TEXT NOT NULL UNIQUE,
    ticker TEXT NOT NULL,
    name TEXT NOT NULL,
    asset_class TEXT NOT NULL CHECK (
        asset_class IN ('stock', 'etf', 'cb', 'index', 'futures', 'repo')
    ),
    exchange TEXT NOT NULL,
    board TEXT,
    list_date TEXT,
    delist_date TEXT,
    is_active INTEGER NOT NULL DEFAULT 1 CHECK (is_active IN (0, 1)),
    etf_category TEXT,
    settlement_cycle INTEGER,
    price_limit_rate REAL,
    nav_lag_days INTEGER,
    updated_at TEXT NOT NULL CHECK (updated_at LIKE '%Z')
) STRICT;

INSERT INTO instrument_master__v2 (
    instrument_id,
    ts_code,
    ticker,
    name,
    asset_class,
    exchange,
    board,
    list_date,
    delist_date,
    is_active,
    etf_category,
    settlement_cycle,
    price_limit_rate,
    nav_lag_days,
    updated_at
)
SELECT
    CAST(instrument_id AS INTEGER),
    CAST(ts_code AS TEXT),
    CAST(ticker AS TEXT),
    CAST(name AS TEXT),
    CAST(asset_class AS TEXT),
    CAST(exchange AS TEXT),
    NULLIF(CAST(board AS TEXT), ''),
    NULLIF(CAST(list_date AS TEXT), ''),
    NULLIF(CAST(delist_date AS TEXT), ''),
    CAST(is_active AS INTEGER),
    NULLIF(CAST(etf_category AS TEXT), ''),
    CASE WHEN settlement_cycle IS NULL THEN NULL ELSE CAST(settlement_cycle AS INTEGER) END,
    CASE WHEN limit_pct IS NULL THEN NULL ELSE CAST(limit_pct AS REAL) END,
    CASE WHEN nav_lag_days IS NULL THEN NULL ELSE CAST(nav_lag_days AS INTEGER) END,
    CASE
        WHEN updated_at LIKE '%+00:00'
            THEN substr(updated_at, 1, length(updated_at) - 6) || 'Z'
        WHEN updated_at LIKE '%Z'
            THEN updated_at
        ELSE replace(updated_at, ' ', 'T') || 'Z'
    END
FROM instrument_master;

CREATE TABLE instrument_alias__v2 (
    alias_id INTEGER PRIMARY KEY AUTOINCREMENT,
    instrument_id INTEGER NOT NULL REFERENCES instrument_master(instrument_id),
    source TEXT NOT NULL,
    alias_code TEXT NOT NULL,
    effective_from TEXT NOT NULL,
    effective_to TEXT,
    UNIQUE (source, alias_code, effective_from)
) STRICT;

INSERT INTO instrument_alias__v2 (
    alias_id,
    instrument_id,
    source,
    alias_code,
    effective_from,
    effective_to
)
SELECT
    CAST(alias_id AS INTEGER),
    CAST(instrument_id AS INTEGER),
    CAST(source AS TEXT),
    CAST(alias_code AS TEXT),
    CAST(effective_from AS TEXT),
    NULLIF(CAST(effective_to AS TEXT), '')
FROM instrument_alias;

CREATE TABLE trading_calendar__v2 (
    exchange TEXT NOT NULL,
    trade_date TEXT NOT NULL,
    is_open INTEGER NOT NULL CHECK (is_open IN (0, 1)),
    session_ordinal INTEGER,
    prev_open_date TEXT,
    next_open_date TEXT,
    PRIMARY KEY (exchange, trade_date)
) STRICT;

INSERT INTO trading_calendar__v2 (
    exchange,
    trade_date,
    is_open,
    session_ordinal,
    prev_open_date,
    next_open_date
)
SELECT
    CAST(exchange AS TEXT),
    CAST(trade_date AS TEXT),
    CAST(is_open AS INTEGER),
    CASE WHEN session_ordinal IS NULL THEN NULL ELSE CAST(session_ordinal AS INTEGER) END,
    NULLIF(CAST(prev_open_date AS TEXT), ''),
    NULLIF(CAST(next_open_date AS TEXT), '')
FROM trading_calendar;

DROP TABLE instrument_alias;
DROP TABLE instrument_master;
DROP TABLE trading_calendar;

ALTER TABLE instrument_master__v2 RENAME TO instrument_master;
ALTER TABLE instrument_alias__v2 RENAME TO instrument_alias;
ALTER TABLE trading_calendar__v2 RENAME TO trading_calendar;

CREATE INDEX idx_instrument_master_asset_exchange
    ON instrument_master (asset_class, exchange, is_active);

CREATE INDEX idx_instrument_master_ticker
    ON instrument_master (ticker);

CREATE INDEX idx_instrument_alias_lookup
    ON instrument_alias (alias_code, source, effective_from, effective_to);

CREATE INDEX idx_trading_calendar_open
    ON trading_calendar (exchange, is_open, trade_date);
