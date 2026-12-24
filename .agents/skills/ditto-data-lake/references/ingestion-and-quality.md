# Ingestion Waves, Upstream Classification & DQ Quarantine

## Single source of truth for datasets & schedules

Inspect [layout.py](../../../../packages/data/src/ditto_data/lake/layout.py) (`LAKE_DATASET_SPECS`) and the declarative source/wave descriptors in `packages/data/src/ditto_data/ingestion/` rather than hardcoding dataset counts in prose or adding table-name `if` branches to the wave engine. Upstream endpoint credits, `<domain>_<singular_entity>_<topology>` schemas, and Non-Null SLAs live in [data-manual.md](../../../../packages/data/docs/data-manual.md).

Embedded APScheduler 3.11 (`Asia/Shanghai`, zero external scheduler DB) coordinates:

1. **Wave 4 (`08:45` pre-open)**: T-1 margin & margin eligibility intervals, ETF shares & lagged NAV (`coalesce`), overnight global indices, FX, spot commodities, US yields, US macro vintages, and failed-daily retry.
2. **Wave 1 (`17:30` post-close)**: Stock/ETF dividends (before bar adjustment checks), security status intervals, write-once `eq_bar_daily` & `etf_bar_daily`, equity/index bars & valuations, index futures basis, and non-blocking CN yields.
3. **Wave 2 (`20:15` evening decision wave)**: Moneyflow, chip distribution, limit hits, dragon-tiger seats, sector moneyflow, financial statement/metric vintages & earnings events, corporate repurchase/unlock/insider events, selective retry, and `20:20` EOD strategy signal emission + `Paper` `auto_follow`.
4. **Wave 3 (`22:15` night reconciliation & backup)**: Late ETF NAV, CN macro vintages & CN yield reconciliation, historical drift checks, held-strategy signal recovery, and automated `backup-workstation --profile core`.
5. **Weekly (`Sat 07:00`) & Monthly (`First Sat 04:00`)**: Weekly holder count, equity pledge, post-US-close sync, and `eltdx` reconciliation; monthly index constituent weights, `ref_industry_intervals`, 8-period financial restatement rescan, and rolling `trading_calendar` refresh.

## Catch-up, DAG & per-strategy signal gating

- `WaveCatchupProbe` checks `trading_calendar`, `dataset_watermark`, and `ingestion_run` on startup and 60s wakeup ticks (clock-jump aware, 30–90d catch-up window, polite deferral while `runtime/.bootstrap.lock` is active, skip when `trading_calendar` is unseeded).
- Within each wave, `DataLakeWaveScheduler` executes hard/soft DAG dependencies in `C0 -> C3` criticality order, short-circuiting dependents on hard upstream failure.
- `extract_strategy_ast_datasets(spec)` derives exact per-strategy dataset dependencies via AST (zero regex prefix tables) so `evaluate_per_strategy_signal_gate` isolates Wave 2 emission per strategy, idempotently recovers held strategies on Wave 3, and defers multi-strategy netted portfolios until all member strategies emit.

## Upstream transport, error classification & degradation

- `TushareClient` enforces AIMD concurrency (`<= 8`), 3-state circuit breaker (`CLOSED/OPEN/HALF_OPEN`), and `C0–C3` tiered backoff.
- **Error classification depends on both code and response message**: inspect `packages/data/src/ditto_data/sources/tushare/utils/http_utils.py` and `proxy_probe.py` rather than collapsing numeric codes blindly (for example, `50101` maps to `SOURCE_PERMISSION_DENIED`, `SOURCE_UNSUPPORTED`, or `SOURCE_PARAMETER_ERROR` depending on the upstream message; `2002` vs `40101` differ on endpoint-denial probing).
- **Never mask global failures as optional degradation**: global auth failures (`401` / `40101`), rate limits (`429` / `40203`), and parameter bugs (`SOURCE_PARAMETER_ERROR`) must fail closed. Endpoint-level denial degrades gracefully **only** when the dataset explicitly declares `auxiliary_permission_degradable=True`, which is restricted to `C2`/`C3` tiers (never `C0`/`C1`).

## Tiered DQ quarantine & tamper protection

- `LakePartitionWriter` enforces companion join coverage (`99%/98%`), cross-year `adj_factor` continuity, and `L1_HISTORICAL_TAMPER_SUSPECT` mass-rewrite protection (`--allow-historical-rewrite` required for intentional full rewrites).
- Anomalous rows (including `SUSPECT_JUMP` non-dividend adjustment jumps) are isolated in `dq_anomaly` and excluded from normal reads by default (`include_quarantined=False`); never silently drop rows without recording DQ evidence or leak quarantined rows into PIT queries.
