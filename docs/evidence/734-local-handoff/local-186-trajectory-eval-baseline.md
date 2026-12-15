# Ditto Local Trajectory-Level Agent Eval Report

- Mode: `baseline-verifier-audit`
- Evaluated at (UTC): `2026-12-15T05:53:33Z`
- Repository HEAD: `2f080f48396e40b7bfb1fce6fd6e21d2a1cc6362`
- Pass@1: **6/6** (100.0%)
- Total verify duration: **39.25s**

| Task ID | Category | Skill | Base -> Fixed | Pass@1 | Turns | Verify (s) | Token Cost ($) |
| --- | --- | --- | --- | ---: | ---: | ---: | ---: |
| `eval-01-pit-future-leakage` | `pit-safety` | `ditto-pit-safety` | `d962559e7` -> `d5a5d14ec` | 1 | 0 | 6.51 | 0.0000 |
| `eval-02-openapi-contract-increment` | `contract-pipeline` | `ditto-contract-pipeline` | `f703c0306` -> `8ae520c54` | 1 | 0 | 11.51 | 0.0000 |
| `eval-03-manual-ledger-conservation` | `manual-ledger` | `ditto-data-lake-v2` | `f703c0306` -> `8ae520c54` | 1 | 0 | 2.25 | 0.0000 |
| `eval-04-lake-l2-quarantine` | `data-lake-quarantine` | `ditto-data-lake-v2` | `595423276` -> `fafd2705e` | 1 | 0 | 1.60 | 0.0000 |
| `eval-05-tach-architecture-boundary` | `architecture-boundary` | `AGENTS.md` | `c3156b265` -> `49a421b36` | 1 | 0 | 3.67 | 0.0000 |
| `eval-06-scheduler-wakeup-catchup` | `embedded-scheduler` | `ditto-data-lake-v2` | `49a421b36` -> `dac51705a` | 1 | 0 | 13.71 | 0.0000 |

## Verification Commands & Provenance

### `eval-01-pit-future-leakage` — PIT factor engine, TTM & future-sentinel isolation (PASS)

- `uv run --no-sync pytest packages/data/tests/unit/test_query_clock_hypothesis_pit.py packages/data/tests/unit/lake/test_financial_ttm_pit_unit.py packages/application/tests/unit/factor_engine/test_factor_engine_pit_and_pipeline_unit.py -q -n 0 --no-cov` -> exit `0` in `6.51s`

### `eval-02-openapi-contract-increment` — Cross-stack OpenAPI snapshot & Web schema parity (PASS)

- `uv run --no-sync python -m tooling.contracts.export_openapi --check` -> exit `0` in `3.46s`
- `uv run --no-sync pytest apps/backend/tests/unit/api/test_openapi_snapshot_unit.py tooling/contracts/tests/test_generate_web_schema.py -q -n 0 --no-cov` -> exit `0` in `8.04s`

### `eval-03-manual-ledger-conservation` — Manual event-sourced ledger conservation & reversal (PASS)

- `uv run --no-sync pytest packages/portfolio/tests/unit/test_account_ledger_properties.py packages/portfolio/tests/unit/test_account_ledger_unit.py apps/backend/tests/unit/api/routes/test_account_ledger_route_unit.py -q -n 0 --no-cov` -> exit `0` in `2.25s`

### `eval-04-lake-l2-quarantine` — Data Lake v2 anomaly L2 quarantine isolation (PASS)

- `uv run --no-sync pytest packages/data/tests/unit/quality/test_adj_quarantine_unit.py packages/data/tests/unit/quality/test_business_and_adj_quarantine_coverage_unit.py packages/data/tests/integration/lake/test_lake_query_service_pit.py -q -n 0 --no-cov` -> exit `0` in `1.60s`

### `eval-05-tach-architecture-boundary` — Native tach cross-domain architecture boundary fix (PASS)

- `uv run --no-sync python -m tooling.quality.tach_check` -> exit `0` in `1.53s`
- `uv run --no-sync python -m tooling.quality.package_hygiene` -> exit `0` in `2.14s`

### `eval-06-scheduler-wakeup-catchup` — Embedded APScheduler 4-wave sleep-wakeup catch-up & hot backup (PASS)

- `uv run --no-sync pytest apps/backend/tests/unit/jobs/test_embedded_scheduler_unit.py apps/backend/tests/integration/test_local_184_single_process_runtime_seam2.py -q -n 0 --no-cov` -> exit `0` in `13.71s`
