-- Ditto Phase G5A / local-221 v3 Reference & Security Master Migration
-- Upgrades reference.sqlite from v2 (3 tables) to v3 (7 singular STRICT tables,
-- 5 WITHOUT ROWID):
--   1. instrument (10 orthogonal asset classes, vendor_code, market_region, currency;
--      ETF-specific columns split out to etf_profile)
--   2. etf_profile (STRICT, WITHOUT ROWID)
--   3. cb_profile (STRICT, WITHOUT ROWID; pre-created for local-204 S4C)
--   4. futures_product (STRICT, WITHOUT ROWID; nullable spot_instrument_id)
--   5. taxonomy_sector (STRICT, WITHOUT ROWID)
--   6. instrument_alias (STRICT; drops reversed idx_instrument_alias_lookup,
--      adds FK leading index idx_instrument_alias_instrument_effective)
--   7. trading_calendar (STRICT, WITHOUT ROWID)

CREATE TABLE instrument (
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
    list_date TEXT,
    delist_date TEXT,
    is_active INTEGER NOT NULL DEFAULT 1 CHECK (is_active IN (0, 1)),
    updated_at TEXT NOT NULL CHECK (updated_at LIKE '%Z')
) STRICT;

INSERT INTO instrument (
    instrument_id,
    vendor_code,
    ticker,
    name,
    asset_class,
    exchange,
    board,
    market_region,
    currency,
    list_date,
    delist_date,
    is_active,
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
    'CN',
    'CNY',
    NULLIF(CAST(list_date AS TEXT), ''),
    NULLIF(CAST(delist_date AS TEXT), ''),
    CAST(is_active AS INTEGER),
    CAST(updated_at AS TEXT)
FROM instrument_master;

CREATE TABLE etf_profile (
    instrument_id INTEGER PRIMARY KEY REFERENCES instrument(instrument_id) ON DELETE CASCADE,
    etf_category TEXT NOT NULL,
    settlement_days INTEGER NOT NULL,
    price_limit_rate REAL NOT NULL,
    nav_lag_days INTEGER NOT NULL DEFAULT 0,
    underlying_index_id INTEGER REFERENCES instrument(instrument_id)
) STRICT, WITHOUT ROWID;

INSERT INTO etf_profile (
    instrument_id,
    etf_category,
    settlement_days,
    price_limit_rate,
    nav_lag_days,
    underlying_index_id
)
SELECT
    CAST(instrument_id AS INTEGER),
    COALESCE(NULLIF(CAST(etf_category AS TEXT), ''), 'other'),
    COALESCE(CAST(settlement_cycle AS INTEGER), 1),
    COALESCE(CAST(price_limit_rate AS REAL), 0.10),
    COALESCE(CAST(nav_lag_days AS INTEGER), 0),
    NULL
FROM instrument_master
WHERE asset_class = 'etf';

CREATE TABLE cb_profile (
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

CREATE TABLE futures_product (
    product_code TEXT PRIMARY KEY,
    instrument_id INTEGER NOT NULL UNIQUE REFERENCES instrument(instrument_id),
    spot_instrument_id INTEGER REFERENCES instrument(instrument_id),
    exchange TEXT NOT NULL,
    contract_multiplier REAL NOT NULL,
    default_margin_ratio REAL NOT NULL
) STRICT, WITHOUT ROWID;

CREATE TABLE taxonomy_sector (
    taxonomy TEXT NOT NULL,
    sector_code TEXT NOT NULL,
    sector_name TEXT NOT NULL,
    level INTEGER NOT NULL CHECK (level BETWEEN 1 AND 3),
    parent_code TEXT,
    is_active INTEGER NOT NULL DEFAULT 1 CHECK (is_active IN (0, 1)),
    PRIMARY KEY (taxonomy, sector_code)
) STRICT, WITHOUT ROWID;

CREATE TABLE instrument_alias__v3 (
    alias_id INTEGER PRIMARY KEY AUTOINCREMENT,
    instrument_id INTEGER NOT NULL REFERENCES instrument(instrument_id),
    source TEXT NOT NULL,
    alias_code TEXT NOT NULL,
    effective_from TEXT NOT NULL,
    effective_to TEXT,
    UNIQUE (source, alias_code, effective_from)
) STRICT;

INSERT INTO instrument_alias__v3 (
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

CREATE TABLE trading_calendar__v3 (
    exchange TEXT NOT NULL,
    trade_date TEXT NOT NULL,
    is_open INTEGER NOT NULL CHECK (is_open IN (0, 1)),
    session_ordinal INTEGER,
    prev_open_date TEXT,
    next_open_date TEXT,
    PRIMARY KEY (exchange, trade_date)
) STRICT, WITHOUT ROWID;

INSERT INTO trading_calendar__v3 (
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

ALTER TABLE instrument_alias__v3 RENAME TO instrument_alias;
ALTER TABLE trading_calendar__v3 RENAME TO trading_calendar;

CREATE INDEX idx_instrument_asset_exchange
    ON instrument (asset_class, exchange, is_active);

CREATE INDEX idx_instrument_ticker
    ON instrument (ticker);

CREATE INDEX idx_etf_profile_underlying
    ON etf_profile (underlying_index_id)
    WHERE underlying_index_id IS NOT NULL;

CREATE INDEX idx_cb_profile_underlying
    ON cb_profile (underlying_instrument_id);

CREATE INDEX idx_futures_product_spot
    ON futures_product (spot_instrument_id)
    WHERE spot_instrument_id IS NOT NULL;

CREATE INDEX idx_taxonomy_sector_parent
    ON taxonomy_sector (taxonomy, parent_code)
    WHERE parent_code IS NOT NULL;

CREATE INDEX idx_instrument_alias_instrument_effective
    ON instrument_alias (instrument_id, effective_from);

CREATE INDEX idx_trading_calendar_open
    ON trading_calendar (exchange, is_open, trade_date);
