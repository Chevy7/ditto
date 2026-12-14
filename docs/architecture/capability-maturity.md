# Ditto Capability Maturity Manifest

> Date: 2026-12-13
> Status: Synchronized with post-Phase-3 v2 architecture closure ([ADR 0021](../adr/0021-lean-two-tier-data-lake-and-quant-platform-simplification.md), Phases 0–3 `local-174`–`local-177`).
> Purpose: Prevent roadmap or experimental surface language from being mistaken for current production readiness, and maintain the machine-checked API route maturity manifest.

## Maturity Levels

| Level | Meaning |
|---|---|
| `production` | Current user-facing capability with repeatable tests, operational path, and no known architectural blocker. |
| `initial-focus` | Primary personal-workstation scope with end-to-end backend, contract, and Web UI implementation and automated verification, pending maintainer real-world soak/sign-off. |
| `experimental` | Implemented or partly implemented capability useful for research or future expansion, not yet core daily workstation scope. |
| `infrastructure` | Foundation capability that supports product workflows but is not itself a user-facing investment feature. |
| `reserved` | Placeholder or planned namespace/interface; must not be treated as runtime behavior. |
| `debug` | Local diagnostic surface; must not be exposed in production deployments. |

## Product Scope

Ditto is a local-first, single-operator A-share stock and ETF quantitative decision, Paper Trading, and Manual Account workstation. Current product scope explicitly excludes real broker execution adapters, multi-tenant authentication, and Product Agent / autonomous trading (`packages/agent` was retired in Phase 2). Backend product-consumable surfaces are exposed solely through committed FastAPI OpenAPI contracts (`contracts/openapi/v1.json`) and consumed by `apps/web` through the generated typed transport layer.

| Capability Area | Maturity | Evidence / Boundary | Next Review |
|---|---|---|---|
| Data Lake v2 (Parquet + `<50 MB` SQLite control plane) & 4-Wave Ingestion | `initial-focus` | Two-tier Parquet lake + SQLite `schema_v2.sql` control store (`instrument_master`, `trading_calendar`, `lake_generations`, `dataset_watermarks`, `ingestion_runs`, `dq_anomalies`, `historical_drift_log`); 4-wave scheduler (08:45 / 17:30 / 20:15 / 22:15); global `QueryClock` (`PRE_OPEN` / `POST_CLOSE`) time-travel; automatic ETF category/rule resolution; ChinaBond 10Y + FRED ALFRED PIT vintage support; operational console at `/system`. | Real-world multi-week natural wave soak (`local-178` / post-Phase-3). |
| PIT TTM Financial, Disclosure & DQ Isolation | `initial-focus` | Single-quarter and TTM PIT financial derivation keyed strictly by announcement date; structured unlock/buyback/dividend/adjustment pipelines; automatic `adj_factor` and BSE anomaly quarantine into `dq_anomalies` without polluting reads. | Expanded historical backfill coverage across full 2014+ universe. |
| Factor Lab v2 & Cross-Table DSL | `initial-focus` | Unified in-memory Polars factor engine (`<2s` evaluation target), cross-table DSL, tradable/small-cap minefield masks, MAD/industry/OLS neutralization, long-only Top-group excess vs total-return/ETF benchmark, Q1–Q5 monotonicity, IC/IR decay, macro regime IC, correlation matrix, and multi-factor combiner at `/research/factors`. | Live real-data evaluation latency benchmarking. |
| Dual-Speed Backtest Engine (Track 1 + Track 2) | `initial-focus` | Track 1 vectorized Polars fast screen (`<3s`, powers 5×5 2D parameter plateau heatmap) + Track 2 realistic event-driven A-share simulation (`<20s`, T+1, price limits, suspensions, fees/tax, stock cash dividends, ETF share splits/conversions); Walk-Forward, persistent `strategy_trial_counter`, DSR, CSCV PBO, capacity curves, and multi-run comparison at `/research/backtests`. | Full 10-year real-data Track 2 regression benchmark. |
| Unified 5-Block `StrategySpec` v3, Screener v2 & 3-State Lifecycle | `initial-focus` | Single immutable 5-block spec (`Universe & Mask`, `Alpha/Ranking`, `Regime & Exit Overlay`, `Allocation & Rebalance` with Risk Parity & Buffer `K_1/K_2`, `Execution Assumptions`) with SHA-256 `spec_hash` and parent diff; `Draft / Active / Archived` 3-state governance + clone; Block 1+2 Screener v2 daily change list and lossless `to_strategy_draft()` handoff at `/markets/screener` and `/research/strategies/$id`. Legacy parallel strategy/selection/multi-role governance stacks demolished in Batch 3C. | Real-world strategy iteration dogfooding. |
| Wave 2 Signal Automation, Paper Auto-Follow & Single Event-Sourced Manual Ledger | `initial-focus` | Wave 2 EOD hook generates target signal packages for `Active` strategies; Paper sessions support deterministic `auto_follow` (`next_open` / `next_vwap`); Manual accounts consolidated exclusively on `account_journal_*` with fail-closed non-negative cash & position invariants (Hypothesis property-tested), pre-trade `1R` calculator (100/200 lot floor), `signal_vetoes`, CSV statement import, reversal preview, PA/ICT/Wyckoff tags, and safe `<state_root>/attachments/` relative refs (zero SQLite Blobs). Legacy `trade_intents`/`execution_fills` parallel stack demolished in Batch 3C. | Natural daily manual & Paper reconciliation soak. |
| Quantitative × PA/ICT/Wyckoff Review Cockpit & Portfolio Risk Center | `initial-focus` | Pure zero-I/O math engine in `ditto_analysis.review_cockpit`: Brinson–Fachler attribution with Carino multi-period linking ($\sum(A+S+I) = R_p - R_b$), 4-leg Model→Paper→Manual Execution Alpha Waterfall, trade-level MAE/MFE & exact-`1R` tag expectancy matrix (strictly over `risk_1r > 0`), PIT-safe Swing H/L / ICT FVG / RVOL overlays, monthly PnL & discipline calendar, and active-factor rolling IC decay health lights at `/portfolio/review` and `/portfolio/risk`. | Maintainer weekly review sign-off on live personal ledger. |
| Workstation Web UI v2 (16 Authoritative Routes) | `initial-focus` | Graphite G Dark/Light WCAG 2.2 AA design system, 48px 5-domain header + 36px sub-nav + 45% linked quick-chart split, `ChartCockpit` (Lightweight Charts 5.x) + `useBarReplay`, `DittoTable` with 4 task presets, lightweight semantic SVG visualizations (`recharts`/`ag-grid` removed), verified by 11 Playwright E2E journeys (100% `@axe-core/playwright` Dark+Light, macOS WebKit smoke). | Phase 4 `60m`/`15m`/`5m` intraday drill-down, live watchlist/holdings quotes, pre-open auction precheck & intraday TCA (`local-178`). |
| Fundamental, Capital, Macro, FX & Commodity Raw Query APIs | `experimental` | Explicit query facades and API routes remain guarded by application maturity gates (`allow_experimental_data` default `false` or persisted promotion override); macro FRED ALFRED PIT vintage support is wired for revision-sensitive series. | Maturity promotion review per dataset. |
| Intraday Microstructure Cache & Ephemeral Live Layer (`5m` atom → `5m`/`15m`/`60m`, traded-day ticks, live quotes/auction) | `reserved` | Finalized in Phase 4 (`local-178`, `docs/plans/2026-12-14-local-178-phase4-intraday-microstructure-and-review-plan.md`): `eltdx`-backed Tier-2.5 on-demand cache under `cache_root/intraday` (`5m` atom + immutable traded-day ticks, `tach.toml`-isolated from features/backtest/lake) + pure-memory Tier-3 live batch quotes / 5-level depth / pre-open auction precheck / A-share T+1 TCA; not yet implemented. | Phase 4 (`local-178`) Batch 4A kickoff. |
| Live Broker Adapters (`BrokerGateway`) | `reserved` | Explicitly outside Ditto product scope. Only `BrokerGateway` protocols, descriptor contracts, recording/reconciliation seams, and conformance fixtures exist; zero real broker SDKs, credentials, or order routing. | Remains permanently reserved unless explicitly authorized. |
| Analysis Experiments & `LateArrivalPolicy.SHIFT_TO_NEXT_SNAPSHOT` | `reserved` | `ditto_analysis.experiments` is a placeholder namespace (`__all__ = []`); `SHIFT_TO_NEXT_SNAPSHOT` warns and leaves frames unchanged. | Implement or retire when concrete consumer arrives. |
| Platform Foundations & Engineering Harness | `infrastructure` | Config/observability/SQLite pool foundations in `ditto_platform`; single-package Python (`pyproject.toml` + `hatchling`) enforcing 12 logical capability boundaries via native `tach`; `Taskfile.yml` + `uv` + `pnpm` (Node 24) + `tooling/agent_harness` single control plane; dual-layer GitHub Actions CI + local authoritative `coverage_gate`. | Batch 3 embedded APScheduler migration (`local-184`). |

## Guard Rules

- Reserved namespaces must be listed in this manifest before they can appear in package docs or public API.
- New market, asset, strategy template, broker, or analysis surfaces must declare one maturity level.
- Public docs and API text must not describe `experimental`, `infrastructure`, `reserved`, or `debug` capabilities as production-ready.
- OpenAPI path operations must carry `x-ditto-maturity` and a visible capability maturity note, with unique stable `operationId` values free of path/version/HTTP suffixes.
- Experimental raw dataset reads (`/market` experimental asset classes, `/source` experimental datasets, `/fundamental`, `/capital`, `/macro`, `/fx`, `/commodity`) must flow through application maturity gates with default-off `allow_experimental_data` or a persisted promotion override.
- PIT queries must fail closed on missing visibility semantics (`QueryClock` / `knowledge_date` / publication cutoff / source snapshot propagation).
- Real broker adapters remain reserved; execution work must never add production broker credentials, SDK clients, or live order-routing implementations.
- `apps/web` consumes only committed OpenAPI contracts via generated types and typed transport; zero product UI logic belongs inside `apps/backend`.

### Reserved Namespaces (enforcement source of truth)

These namespaces exist as placeholder packages (`__all__ = []`) and must not be treated as runtime behavior:

| Namespace | Package | Since |
|-----------|---------|-------|
| `ditto_analysis.experiments` | analysis | 2026-05-08 |

### Reserved API Surface

| Surface | Package | Since | Notes |
|---------|---------|-------|-------|
| `LateArrivalPolicy.SHIFT_TO_NEXT_SNAPSHOT` | analysis | 2026-05-09 | Enum member exists, warns on use, no shift semantics. |
| `Dataset.asset_class` / `Dataset.get_asset_class` | data | 2026-06-02 | Deprecated historical-compatibility helpers only; route metadata must come from `DatasetMetadata` or an application catalog boundary. |
| `BrokerGateway` (real broker adapters) | execution | 2026-05-08 | No real broker adapter exists or is in scope; only protocol, recording, and reconciliation seams remain. |

### API Route Maturity (enforcement source of truth)

This table is mirrored in `ditto_apps.api.maturity.ROUTE_MATURITY_BY_PREFIX`;
`TestOpenAPIMaturity` verifies generated OpenAPI path operations expose the
same maturity as `x-ditto-maturity` plus frontend-consumable stable
`operationId` values, and
`test_api_maturity_manifest_unit` verifies this table does not drift from the
OpenAPI prefix registry.

| Route Prefix | Maturity | Module |
|-------------|----------|--------|
| `/` | infrastructure | `main.py` |
| `/healthz` | infrastructure | `main.py` |
| `/readyz` | infrastructure | `main.py` |
| `/api/v1/status` | infrastructure | `main.py` |
| `/backtests` | initial-focus | `api/routes/backtest.py` |
| `/market` | initial-focus | `api/routes/market.py` |
| `/markets` | initial-focus | `api/routes/markets_v2.py` |
| `/metadata` | initial-focus | `api/routes/metadata.py` |
| `/strategies` | initial-focus | `api/routes/strategy.py` |
| `/today` | initial-focus | `api/routes/today.py` |
| `/universes` | initial-focus | `api/routes/universe.py` |
| `/capital` | experimental | `api/routes/capital.py` |
| `/commodity` | experimental | `api/routes/commodity.py` |
| `/datasets` | experimental | `api/routes/datasets.py` |
| `/fundamental` | experimental | `api/routes/fundamental.py` |
| `/fx` | experimental | `api/routes/fx.py` |
| `/macro` | experimental | `api/routes/macro.py` |
| `/research` | experimental | `api/routes/research_catalog_routes.py` |
| `/technical-analysis` | initial-focus | `api/routes/technical_analysis.py` |
| `/manual` | initial-focus | `api/routes/account_ledger.py` |
| `/paper` | initial-focus | `api/routes/paper.py` |
| `/portfolio` | initial-focus | `api/routes/portfolio_comparison.py` |
| `/ingestion` | infrastructure | `api/routes/ingestion.py` |
| `/source` | infrastructure | `api/routes/source.py` |
| `/system` | infrastructure | `api/routes/system_v2.py` |
| `/api/v1/logs` | debug | `api/routes/debug.py` |

`/market` is `initial-focus` for ETF/index daily reads, while explicit
experimental `asset_class` reads such as `stock`, `fx`, and `commodity` flow
through the application maturity gate with `allow_experimental_data` or a
persisted promotion override.

`/source` is an infrastructure raw-data surface; supported experimental dataset
reads such as `stock_daily` likewise enforce the application maturity gate.

`/fundamental`, `/capital`, `/macro`, `/fx`, `/commodity`, `/datasets`, and
`/research` remain `experimental` surfaces whose explicit dataset reads require
default-off `allow_experimental_data` or a persisted promotion override.
