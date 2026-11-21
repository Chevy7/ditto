BEGIN;
ALTER TABLE valuation_metrics ADD COLUMN free_float_shares REAL;
COMMIT;
