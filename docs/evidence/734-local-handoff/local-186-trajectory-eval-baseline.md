# Ditto Local Trajectory-Level Agent Eval Report

- Mode: `suite-integrity-audit`
- Evaluated at (UTC): `2026-12-15T06:24:45Z`
- Repository HEAD: `e84bda5eec53134924fe5e5cfcb78ecb2b15bb49`
- Suite Integrity: **6/6** (faulty_fail=6/6, gold_pass=6/6)
- Live Agent Pass@1: `N/A` (use `--run-cmd` to benchmark a model)
- Total verify duration: **65.81s**

| Task ID | Category | Skill | Historical Fix | Faulty Fails | Gold Passes | Verify (s) |
| --- | --- | --- | --- | :---: | :---: | ---: |
| `eval-01-pit-future-leakage` | `pit-safety` | `ditto-pit-safety` | `d5a5d14ec` | PASS | PASS | 14.38 |
| `eval-02-openapi-contract-increment` | `contract-pipeline` | `ditto-contract-pipeline` | `8ae520c54` | PASS | PASS | 11.06 |
| `eval-03-manual-ledger-conservation` | `manual-ledger` | `ditto-data-lake-v2` | `8ae520c54` | PASS | PASS | 5.21 |
| `eval-04-lake-l2-quarantine` | `data-lake-quarantine` | `ditto-data-lake-v2` | `fafd2705e` | PASS | PASS | 2.90 |
| `eval-05-tach-architecture-boundary` | `architecture-boundary` | `AGENTS.md` | `49a421b36` | PASS | PASS | 4.88 |
| `eval-06-scheduler-wakeup-catchup` | `embedded-scheduler` | `ditto-data-lake-v2` | `dac51705a` | PASS | PASS | 27.38 |

## Verification Commands & Provenance

### `eval-01-pit-future-leakage` — PIT post-close visibility & future-sentinel isolation (PASS)

- [faulty] `uv run --no-sync pytest packages/data/tests/unit/test_query_clock_hypothesis_pit.py packages/data/tests/unit/lake/test_financial_ttm_pit_unit.py -q -n 0 --no-cov` -> exit `1` in `9.41s`
- [gold] `uv run --no-sync pytest packages/data/tests/unit/test_query_clock_hypothesis_pit.py packages/data/tests/unit/lake/test_financial_ttm_pit_unit.py -q -n 0 --no-cov` -> exit `0` in `4.97s`

### `eval-02-openapi-contract-increment` — Cross-stack OpenAPI snapshot & Web schema/type parity (PASS)

- [faulty] `uv run --no-sync python -m tooling.contracts.export_openapi --check` -> exit `1` in `4.02s`
- [gold] `uv run --no-sync python -m tooling.contracts.export_openapi --check` -> exit `0` in `3.02s`
- [gold] `uv run --no-sync python -m tooling.contracts.generate_web_schema --check` -> exit `0` in `1.12s`
- [gold] `pnpm --dir apps/web run type` -> exit `0` in `2.91s`

### `eval-03-manual-ledger-conservation` — Manual event-sourced ledger conservation & reversal (PASS)

- [faulty] `uv run --no-sync pytest packages/portfolio/tests/unit/test_account_ledger_properties.py packages/portfolio/tests/unit/test_account_ledger_unit.py -q -n 0 --no-cov` -> exit `1` in `4.33s`
- [gold] `uv run --no-sync pytest packages/portfolio/tests/unit/test_account_ledger_properties.py packages/portfolio/tests/unit/test_account_ledger_unit.py -q -n 0 --no-cov` -> exit `0` in `0.88s`

### `eval-04-lake-l2-quarantine` — Data Lake v2 anomaly L2 quarantine isolation (PASS)

- [faulty] `uv run --no-sync pytest packages/data/tests/unit/quality/test_adj_quarantine_unit.py packages/data/tests/integration/lake/test_lake_query_service_pit.py -q -n 0 --no-cov` -> exit `1` in `1.59s`
- [gold] `uv run --no-sync pytest packages/data/tests/unit/quality/test_adj_quarantine_unit.py packages/data/tests/integration/lake/test_lake_query_service_pit.py -q -n 0 --no-cov` -> exit `0` in `1.31s`

### `eval-05-tach-architecture-boundary` — Native tach cross-domain architecture boundary fix (PASS)

- [faulty] `uv run --no-sync python -m tooling.quality.tach_check` -> exit `1` in `1.43s`
- [gold] `uv run --no-sync python -m tooling.quality.tach_check` -> exit `0` in `1.47s`
- [gold] `uv run --no-sync python -m tooling.quality.package_hygiene` -> exit `0` in `1.98s`

### `eval-06-scheduler-wakeup-catchup` — Embedded APScheduler 4-wave sleep-wakeup catch-up & holiday skip (PASS)

- [faulty] `uv run --no-sync pytest apps/backend/tests/unit/jobs/test_embedded_scheduler_unit.py apps/backend/tests/integration/test_local_184_single_process_runtime_seam2.py -q -n 0 --no-cov` -> exit `1` in `14.19s`
- [gold] `uv run --no-sync pytest apps/backend/tests/unit/jobs/test_embedded_scheduler_unit.py apps/backend/tests/integration/test_local_184_single_process_runtime_seam2.py -q -n 0 --no-cov` -> exit `0` in `13.19s`
