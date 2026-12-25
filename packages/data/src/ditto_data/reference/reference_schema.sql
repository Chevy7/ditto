-- Ditto RPO=0 Reference & Security Master Pure Baseline Schema (PRAGMA user_version = 3)
-- 7 singular STRICT tables (5 WITHOUT ROWID) + 8 explicit indexes:
--   instrument, etf_profile, cb_profile, futures_product,
--   taxonomy_sector, instrument_alias, trading_calendar.

CREATE TABLE IF NOT EXISTS instrument (
    instrument_id INTEGER PRIMARY KEY,
    vendor_code TEXT NOT NULL UNIQUE,
    ticker TEXT NOT NULL,
    name TEXT NOT NULL,
    asset_class TEXT NOT NULL CHECK (
        asset_class IN (
            'stock', 'etf', 'index', 'futures', 'cb',
            'repo', 'fx', 'commodity', 'crypto', 'rate'
        )
    ),
    exchange TEXT NOT NULL,
    board TEXT,
    market_region TEXT NOT NULL DEFAULT 'CN' CHECK (
        market_region IN ('CN', 'HK', 'US', 'GLOBAL')
    ),
    currency TEXT NOT NULL DEFAULT 'CNY',
    par_value REAL NOT NULL DEFAULT 1.0 CHECK (par_value > 0.0),
    list_date TEXT,
    delist_date TEXT,
    is_active INTEGER NOT NULL DEFAULT 1 CHECK (is_active IN (0, 1)),
    updated_at TEXT NOT NULL CHECK (updated_at LIKE '%Z')
) STRICT;

CREATE TABLE IF NOT EXISTS taxonomy_sector (
    taxonomy TEXT NOT NULL,
    sector_code TEXT NOT NULL,
    sector_name TEXT NOT NULL,
    level INTEGER NOT NULL CHECK (level BETWEEN 1 AND 3),
    parent_code TEXT,
    is_active INTEGER NOT NULL DEFAULT 1 CHECK (is_active IN (0, 1)),
    PRIMARY KEY (taxonomy, sector_code)
) STRICT, WITHOUT ROWID;

CREATE TABLE IF NOT EXISTS trading_calendar (
    exchange TEXT NOT NULL,
    trade_date TEXT NOT NULL,
    is_open INTEGER NOT NULL CHECK (is_open IN (0, 1)),
    session_ordinal INTEGER,
    prev_open_date TEXT,
    next_open_date TEXT,
    PRIMARY KEY (exchange, trade_date)
) STRICT, WITHOUT ROWID;

CREATE TABLE IF NOT EXISTS cb_profile (
    instrument_id INTEGER PRIMARY KEY REFERENCES instrument(instrument_id) ON DELETE CASCADE,
    underlying_instrument_id INTEGER NOT NULL REFERENCES instrument(instrument_id),
    par_value REAL NOT NULL DEFAULT 100.0,
    issue_size_cny REAL,
    maturity_date TEXT,
    convert_start_date TEXT,
    convert_end_date TEXT,
    initial_convert_price REAL,
    redeem_trigger_ratio REAL NOT NULL DEFAULT 1.30,
    put_trigger_ratio REAL NOT NULL DEFAULT 0.70
) STRICT, WITHOUT ROWID;

CREATE TABLE IF NOT EXISTS etf_profile (
    instrument_id INTEGER PRIMARY KEY REFERENCES instrument(instrument_id) ON DELETE CASCADE,
    etf_category TEXT NOT NULL,
    settlement_days INTEGER NOT NULL,
    price_limit_rate REAL NOT NULL,
    nav_lag_days INTEGER NOT NULL DEFAULT 0,
    underlying_index_id INTEGER REFERENCES instrument(instrument_id)
) STRICT, WITHOUT ROWID;

CREATE TABLE IF NOT EXISTS futures_product (
    product_code TEXT PRIMARY KEY,
    instrument_id INTEGER NOT NULL UNIQUE REFERENCES instrument(instrument_id),
    spot_instrument_id INTEGER REFERENCES instrument(instrument_id),
    exchange TEXT NOT NULL,
    contract_multiplier REAL NOT NULL,
    default_margin_ratio REAL NOT NULL
) STRICT, WITHOUT ROWID;

CREATE TABLE IF NOT EXISTS instrument_alias (
    alias_id INTEGER PRIMARY KEY AUTOINCREMENT,
    instrument_id INTEGER NOT NULL REFERENCES instrument(instrument_id),
    source TEXT NOT NULL,
    alias_code TEXT NOT NULL,
    effective_from TEXT NOT NULL,
    effective_to TEXT,
    UNIQUE (source, alias_code, effective_from)
) STRICT;

CREATE INDEX IF NOT EXISTS idx_instrument_asset_exchange
    ON instrument (asset_class, exchange, is_active);

CREATE INDEX IF NOT EXISTS idx_instrument_ticker
    ON instrument (ticker);

CREATE INDEX IF NOT EXISTS idx_taxonomy_sector_parent
    ON taxonomy_sector (taxonomy, parent_code)
    WHERE parent_code IS NOT NULL;

CREATE INDEX IF NOT EXISTS idx_trading_calendar_open
    ON trading_calendar (exchange, is_open, trade_date);

CREATE INDEX IF NOT EXISTS idx_cb_profile_underlying
    ON cb_profile (underlying_instrument_id);

CREATE INDEX IF NOT EXISTS idx_etf_profile_underlying
    ON etf_profile (underlying_index_id)
    WHERE underlying_index_id IS NOT NULL;

CREATE INDEX IF NOT EXISTS idx_futures_product_spot
    ON futures_product (spot_instrument_id)
    WHERE spot_instrument_id IS NOT NULL;

CREATE INDEX IF NOT EXISTS idx_instrument_alias_instrument_effective
    ON instrument_alias (instrument_id, effective_from);
