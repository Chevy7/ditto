# Ditto Capability Maturity Manifest

> Date: 2026-12-19
> Status: Synchronized with ADR 0021–0024 engineering & five-domain storage baseline, Phase 4 intraday microstructure/TCA (`local-178`/`194`), Apex SOTA (`local-197..201`), and Data Lake v2 26-table v3.0 manual.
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

Ditto is a local-first, single-operator A-share stock and ETF quantitative decision, Paper Trading, and Manual Account workstation. Current product scope explicitly excludes real broker execution adapters, multi-tenant authentication, and autonomous Product Agent trading (`packages/agent` was retired in ADR 0021). Backend product-consumable surfaces are exposed solely through committed FastAPI OpenAPI contracts (`contracts/openapi/v1.json`) and consumed by `apps/web` through the generated typed transport layer.

| Capability Area | Maturity | Evidence / Boundary | Next Review |
|---|---|---|---|
| Five-Domain Storage ([ADR 0024](../adr/0024-five-domain-storage-layout-three-sqlite-and-metadata-retirement.md)), Data Lake v2 (26 Tables) & Embedded 4-Wave Scheduler | `initial-focus` | RPO-separated `workstation/workstation.sqlite`, `reference/reference.sqlite`, `catalog/lake_catalog.sqlite`, Zstd Parquet `lake/`, and `runtime/`; embedded APScheduler 3.11 (`08:45` / `17:30` / `20:15` / `22:15` + sleep-wakeup catch-up); global `QueryClock` (`PRE_OPEN` / `POST_CLOSE`) time-travel; tiered `core`/`full` hot backup & restore; `/system` operational console. | `local-212..217` 26-table Non-Null SLA hardening & `<domain>_<entity>_<grain>` table normalization. |
| PIT Quarterly/TTM Financial, Corporate Events & L0/L1/L2 DQ Quarantine | `initial-focus` | Announcement-date PIT quarterly and TTM financial derivation; 10-column deduplicated dividends + weekly `eltdx` reconciliation (`local-208`), BSE legacy alias resolution & daily master upsert (`local-209`); automatic anomaly quarantine into `dq_anomalies` and revision tracking in `historical_drift_log`. | `local-213..215` 2014–2015 stress backfill & full 2010+ historical bootstrap. |
| Factor Lab v2, `ext.<name>` External Signals & CNE6-Lite Orthogonalization | `initial-focus` | Unified in-memory Polars cross-table DSL, tradable/minefield masks, MAD/industry/CNE6-Lite 6-style OLS orthogonalization, Q1–Q5 monotonicity, Newey-West HAC IC/IR decay, macro regime IC, correlation matrix, and multi-factor combiner at `/research/factors`. | V15 progressive-disclosure layout refactor (`local-202` S2C). |
| Dual-Speed Backtest Engine (Track 1 + Track 2) & Multi-Strategy Portfolios | `initial-focus` | Track 1 vectorized Polars fast screen & 2D parameter plateau heatmap + Track 2 realistic event-driven A-share/ETF simulation (T+1, board price limits, suspensions, fees/tax, dividends/splits); Walk-Forward, persistent `strategy_trial_counter`, DSR, CSCV PBO, capacity curves, and multi-run comparison at `/research/backtests`. | Shared `StrategyDecisionCore`, rights-issue simulation & joint-cash Track 2 closure (`local-204`). |
| Unified 5-Block `StrategySpecV3`, Screener v2 & 3-State Lifecycle | `initial-focus` | Single immutable 5-block spec (`Universe & Mask`, `Alpha/Ranking`, `Regime & Exit Overlay`, `Allocation & Rebalance` with CVXPY/Risk Parity & Buffer `K_1/K_2`, `Execution Assumptions`) with SHA-256 `spec_hash` and parent diff; `Draft / Active / Archived` governance; Block 1+2 Screener v2 at `/markets/screener` and `/research/strategies`. | Convertible bond & GC001 multi-asset expansion (`local-204` S4C). |
| Tier 1/2 Wave Signal Gate, Paper Auto-Follow & Single Event-Sourced Manual Ledger | `initial-focus` | Cross-wave Tier 1/Tier 2 signal gate (`local-206` A1) + Wave 3 idempotent retry; Paper `auto_follow` (`next_open` / `next_vwap`) & multi-leg fills; Manual accounts on `workstation.sqlite` `account_journal_*` with immutable `ts_code`, non-negative cash & position invariants, pre-trade `1R` calculator, Tonghuashun/CSV import, and `<state_root>/workstation/attachments/` refs. | FIFO dividend-tax accounting & pre-open `09:20` re-check (`local-216`). |
| Quantitative × PA/ICT/Wyckoff Review Cockpit, Intraday Microstructure/TCA & Risk Center | `initial-focus` | Zero-I/O `ditto_analysis.review_cockpit` (Brinson–Fachler Carino attribution, 4-leg Execution Alpha Waterfall, exact-`1R` MAE/MFE expectancy, blind historical review); `eltdx`-backed `5m` microstructure & traded-day tick cache (`cache_root/intraday`), live quote snapshot with Tencent fallback, pre-open auction precheck & intraday TCA (`local-178`/`194`); 120-day Cornish-Fisher/CVaR tail risk at `/portfolio/review` and `/portfolio/risk`. | V15 spatial & `d3-scale` non-time-axis scatter/histogram polish (`local-202`). |
| Workstation V15 Web UI (17 Authoritative Routes) | `initial-focus` | `Mist` (light) & `Carbon` (dark) OKLCH token cascade, 17 authoritative routes (including `/markets/calendar`), `ChartCockpit` (Lightweight Charts 5.x) + `useBarReplay` + VWAP/VPOC overlays, macOS/SMTP tiered alerts, verified by 11 mock-free Playwright system E2E journeys (100% 4-way `@axe-core/playwright`, macOS WebKit smoke). | V15 full 17-route spatial/typography craft refactor (`local-202` & `local-203`). |
| Fundamental, Capital, Macro, FX & Commodity Raw Query APIs | `experimental` | Explicit query facades and API routes remain guarded by application maturity gates (`allow_experimental_data` default `false` or persisted promotion override); macro FRED ALFRED PIT vintage support is wired for revision-sensitive series. | Maturity promotion review per dataset. |
| Live Broker Adapters (`BrokerGateway`) | `reserved` | Explicitly outside Ditto product scope. Only `BrokerGateway` protocols, descriptor contracts, recording/reconciliation seams, and conformance fixtures exist; zero real broker SDKs, credentials, or order routing. | Remains permanently reserved unless explicitly authorized. |
| Analysis Experiments & `LateArrivalPolicy.SHIFT_TO_NEXT_SNAPSHOT` | `reserved` | `ditto_analysis.experiments` is a placeholder namespace (`__all__ = []`); `SHIFT_TO_NEXT_SNAPSHOT` warns and leaves frames unchanged. | Implement or retire when concrete consumer arrives. |
| Platform Foundations, Single-Process Delivery & Engineering Harness | `infrastructure` | `ditto serve` single-process workstation + dual-arch distroless GHCR image + macOS `launchd` Keychain template; single-package Python (`pyproject.toml` + `hatchling` + Astral `ty` + native `tach`); `Node 24 + pnpm 10 + tsgo`; parallel `CI gate` + `Deep CI gate` under GitHub `ditto-main` Ruleset ([ADR 0022](../adr/0022-engineering-sealoff-single-package-pnpm-and-embedded-scheduler.md) / [ADR 0023](../adr/0023-delivery-reliability-closure-and-merge-freeze-retirement.md)). | Frozen in maintenance-only mode (`local-192`). |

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
