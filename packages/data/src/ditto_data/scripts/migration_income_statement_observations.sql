-- Run with sqlite3 -bail and a verified backup before enabling the new writer.
PRAGMA foreign_keys = ON;
BEGIN IMMEDIATE;

CREATE TEMP TABLE check_income_statement_migration (legacy INTEGER CHECK (legacy = 1));
INSERT INTO check_income_statement_migration
SELECT (SELECT count(*) FROM pragma_table_info('income_statement')) = 18
    AND NOT EXISTS (
        SELECT 1 FROM pragma_table_info('income_statement') WHERE name = 'observed_at'
    );
DROP TABLE check_income_statement_migration;

ALTER TABLE income_statement RENAME TO income_statement_previous;
CREATE TABLE IF NOT EXISTS income_statement (
    instrument_id INTEGER NOT NULL,
    report_date DATE NOT NULL,
    knowledge_date DATE NOT NULL,
    effective_from DATE NOT NULL,
    effective_to DATE,
    revenue REAL,
    operating_revenue REAL,
    operating_profit REAL,
    net_profit REAL,
    eps REAL,
    operate_cost REAL,
    sale_exp REAL,
    admin_exp REAL,
    fin_exp REAL,
    rd_exp REAL,
    total_profit REAL,
    income_tax REAL,
    diluted_eps REAL,
    observed_at TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (instrument_id, report_date, knowledge_date, observed_at, effective_from),
    FOREIGN KEY (instrument_id) REFERENCES instrument(instrument_id)
);

INSERT INTO income_statement (
    instrument_id, report_date, knowledge_date, effective_from, effective_to,
    revenue, operating_revenue, operating_profit, net_profit, eps, operate_cost, sale_exp,
    admin_exp, fin_exp, rd_exp, total_profit, income_tax, diluted_eps
)
SELECT
    instrument_id, report_date, knowledge_date, effective_from, effective_to,
    revenue, operating_revenue, operating_profit, net_profit, eps, operate_cost, sale_exp,
    admin_exp, fin_exp, rd_exp, total_profit, income_tax, diluted_eps
FROM income_statement_previous;

DROP TABLE income_statement_previous;
CREATE INDEX IF NOT EXISTS idx_income_statement_pit
    ON income_statement(instrument_id, effective_from, effective_to);
CREATE UNIQUE INDEX IF NOT EXISTS idx_income_statement_legacy_version
    ON income_statement(instrument_id, report_date, effective_from)
    WHERE observed_at = '';

CREATE TABLE IF NOT EXISTS income_statement_receipts (
    source_observation_ids TEXT PRIMARY KEY NOT NULL,
    normalized_checksum TEXT NOT NULL,
    observed_at TEXT NOT NULL UNIQUE
);
COMMIT;
