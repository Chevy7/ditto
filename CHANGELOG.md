# Changelog

All notable changes to Ditto are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

## [Unreleased] — `0.1.0` Workstation Baseline (2026-12)

### Added

- **Five-Domain Storage & Three Pure SQLite Databases ([ADR 0024](docs/adr/0024-five-domain-storage-layout-three-sqlite-and-metadata-retirement.md))**: Strict RPO separation under `DITTO_STATE_ROOT` into `workstation/workstation.sqlite` (RPO=0 user ledger, plans, reviews, research state, and `attachments/`), `reference/reference.sqlite` (RPO=0 `instrument_master`, `instrument_alias` with BSE legacy mapping, `trading_calendar`), `catalog/lake_catalog.sqlite` (rebuildable lake generations, watermarks, DQ anomalies, drift logs), `lake/` (Zstd Parquet Golden Lake), and `runtime/` (locks and scheduler state), plus offline `ditto ops migrate-storage-v2` and immutable `ts_code` persistence on ledger events.
- **Data Lake v2 (15000-Credit Tushare + FRED + `eltdx`, [ADR 0020](docs/adr/0020-point-in-time-by-business-time-only.md) / [ADR 0021](docs/adr/0021-lean-two-tier-data-lake-and-quant-platform-simplification.md))**: 26-table Zstd Parquet lake with 4 daily waves (`08:45` / `17:30` / `20:15` / `22:15` CST), weekly/monthly sweeps, tiered L0/L1/L2 DQ quarantine, cross-wave Tier 1/Tier 2 EOD signal gating, PIT quarterly & TTM financial materialization, and `eltdx` 5-minute/tick intraday microstructure cache & live quote snapshot fallback.
- **Unified Quant Research, Strategy & Dual-Speed Backtest Engine**:
  - Business-time `QueryClock(as_of_date, phase)` fail-closed PIT visibility and historical Time-Travel across all APIs and UI views.
  - Polars in-memory cross-table Factor Lab v2 DSL (`ext.<name>` external signal protocol, rank IC/IR with Newey-West HAC, quantile spread, decay, and Barra/CNE6-Lite 6-factor orthogonalization).
  - Unified 5-block immutable `StrategySpecV3` (`Universe & Mask`, `Alpha / Ranking`, `Regime & Exit Overlay`, `Allocation & Rebalance` with buffer hysteresis & CVXPY/risk-parity sizing, `Execution Assumptions`) with `Draft → Active → Archived` governance and multi-strategy portfolio allocation.
  - Dual-Speed Backtest: Track 1 sub-second vectorized screening & 2D parameter heatmaps + Track 2 realistic A-share/ETF event simulation (T+1, board price limits, suspensions, dividends/splits, Walk-Forward, DSR, CSCV PBO).
- **Three-Account Single Event-Sourced Ledger & Review Cockpit**: Unified `Model` / `Paper` (`auto_follow`) / `Manual` accounting, Tonghuashun/CSV delivery-note import, pre-trade `1R` position sizing, 4-leg closed Execution Alpha waterfall ($\Delta_{\text{Friction}} + \Delta_{\text{Timing}} + \Delta_{\text{Veto}} + \Delta_{\text{Override\&Exit}}$), intraday TCA, Brinson–Fachler Carino attribution, 120-day Cornish-Fisher/CVaR tail risk, and blind historical replay.
- **Workstation V15 Web UI**: 17 authoritative product routes (`/` Today, `/markets/*`, `/instruments/$id`, `/research/*`, `/portfolio/*`, `/system/*`), `Mist` (light) and `Carbon` (dark) OKLCH semantic token system, `ChartCockpit` (TradingView Lightweight Charts 5.x with Bar Replay, VWAP/VPOC, and trade/plan overlays), and 11 full-stack mock-free Playwright system E2E journeys.
- **Single-Process Delivery & Engineering Sealoff ([ADR 0022](docs/adr/0022-engineering-sealoff-single-package-pnpm-and-embedded-scheduler.md) / [ADR 0023](docs/adr/0023-delivery-reliability-closure-and-merge-freeze-retirement.md))**:
  - `ditto serve` hosting FastAPI, optional same-origin static Web (`--web-dist`), and embedded APScheduler 3.11 with sleep-wakeup catch-up (`--workers 1`), macOS `launchd` daemon template with Keychain secret preloading, and tiered hot backup/restore (`core` / `full`).
  - Dual-architecture (`linux/amd64` + `linux/arm64`) Debian 13 distroless single container (`ghcr.io/chevy7/ditto`) with SLSA single-build digest attestation and SPDX SBOMs.
  - Single-package root `pyproject.toml` (`hatchling` + Astral `uv` + `ty` + Rust `tach` boundary enforcement), `Node 24 + pnpm 10 + TypeScript 7 (tsgo)` Web stack, parallel `CI gate` + `Deep CI gate` under GitHub server-side `ditto-main` Ruleset, and cross-host Agent Harness (`.agents/skills/` + affected-module incremental test runner).

### Removed

- Legacy Data Lake v1 4-layer storage, 28 content-addressed `canonical/` bundles, and monolithic `metadata.sqlite` (`data/state/` and `trading.sqlite` consolidated under ADR 0024).
- Retired `packages/agent` (`ditto_agent`), `deploy/agent-sandbox/`, `deploy/observability/` (Grafana/VictoriaMetrics/Vector/OTLP), Prefect 3.x external server/worker, Bun, Pixi, Turborepo, Codecov SaaS upload, global `DEEP_LAYER_MERGE_FREEZE`, and legacy 39-route prototype/Page-Contract Web scaffolding.
