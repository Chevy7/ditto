# Ditto Capability Maturity Manifest

> Date: 2026-12-24
> Status: Synchronized with ADR 0021–0024 engineering & five-domain storage baseline, Phase G1–G3 (`local-217`–`local-219`), Phase G5–G8 (`local-221`–`local-224`: `AlignedLakeReader`, AIMD/DAG/AST signal gates, Loguru single-stack observability, Tier 2 live six-group markets), Stage S4 (`local-204`: 39-table orthogonal Data Lake v2, LEAN 5-stage `StrategyDecisionCore`, true joint-cash Track 2 netting, `PositionLot` & statement fingerprint dedup, `ditto_application.research`), Stage S5 (`local-216`: personal live-decision trust closure), and Pre-`v0.1.0` Engineering Seal-Off (`local-225`: `orjson` retired with 0 OSV exemptions, 65 singular `STRICT` SQLite tables across `reference v3` / `lake_catalog v2` / `workstation v8`, transactional DSR trial dedup & Walk-Forward meta-strategy scoping, default read-only `ResearchClient`, real-calendar `QueryClock` & selective generation cache invalidation, `FULL` durability on `workstation`/`reference`, and verifiable macOS deploy/anti-blind-rollback CLI).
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
| Five-Domain Storage ([ADR 0024](../adr/0024-five-domain-storage-layout-three-sqlite-and-metadata-retirement.md)), Data Lake v2 (39 Tables) & Embedded 4-Wave Scheduler | `initial-focus` | RPO-separated `workstation/workstation.sqlite` (`v8`, `PRAGMA synchronous = FULL`), `reference/reference.sqlite` (`v3`, `PRAGMA synchronous = FULL`, incl. `cb_profile`/`futures_product`), `catalog/lake_catalog.sqlite` (`v2`, `NORMAL`), 39-table orthogonal Zstd Parquet `lake/` (incl. `cb_bar_daily` & `rate_exchange_repo_daily`), and `runtime/`; embedded APScheduler 3.11 (`08:45` / `17:30` / `20:15` / `22:15` + 30–90d catch-up, AIMD/circuit breaker, DAG hard dependencies, calendar-hole self-healing); global `QueryClock` (`PRE_OPEN` / `POST_CLOSE`) backed by `reference` trading calendar (`/api/v1/system/trading-calendar`) with selective cross-day/generation cache invalidation; AST-aligned data-credibility capsule on `/` & `/portfolio/signals` (`local-216` S5A); tiered `core`/`full` hot backup & restore; `/system` operational console. | `v0.1.0` live Mac mini soak sign-off. |
| PIT Quarterly/TTM Financial, Corporate Events & L0/L1/L2 DQ Quarantine | `initial-focus` | Announcement-date PIT quarterly and TTM financial derivation; 10-column deduplicated dividends + weekly `eltdx` reconciliation (`local-208`), BSE legacy alias resolution & daily master upsert (`local-209`); causal `cb_call` `available_date <= trade_date` gating; automatic anomaly quarantine into `dq_anomaly`, revision tracking in `historical_drift_log`, and AST-scoped Active strategy generation recompute diff (`local-216` S5A). | `v0.1.0` live Mac mini soak sign-off. |
| Factor Lab v2, `ext.<name>` External Signals, `ditto_application.research` & CNE6-Lite Orthogonalization | `initial-focus` | Unified in-memory Polars cross-table DSL (stock/ETF/CB `cb.*` incl. causal 15/30 call counter), tradable/minefield masks, MAD/industry/CNE6-Lite 6-style OLS orthogonalization, Q1–Q5 monotonicity, Newey-West HAC IC/IR decay, macro regime IC, correlation matrix, multi-factor combiner at `/research/factors`, `ditto_application.research` zero-DI SDK facade (default `read_only=True` `mode=ro` isolation), and `<state_root>/external_signals` resolved path whitelist. | `v0.1.0` live Mac mini soak sign-off. |
| Dual-Speed Backtest Engine (Track 1 + Track 2) & Multi-Strategy Joint-Cash Portfolios | `initial-focus` | Shared zero-I/O 5-stage `StrategyDecisionCore` across Track 1, Track 2, Wave 2 & Paper; Track 1 vectorized Polars fast screen & 2D parameter plateau heatmap + Track 2 realistic event-driven A-share/ETF simulation (T+1, board price limits, suspensions, fees/tax, dividends/splits/paid rights); true single-pool joint-cash Track 2 netting (live PIT weight generation, 60d causal `inverse_vol`/`risk_parity`, `futures_product` margin freeze & roll basis, real `rate_exchange_repo_daily` GC001/R-001 sweep); Walk-Forward meta-strategy independent trial scoping, transactional `strategy_trial_dedup` (`workstation v8` `STRICT, WITHOUT ROWID`) & `strategy_trial_counter`, DSR, CSCV PBO, capacity curves, `Paper` unadjusted drawdown replay (`local-216` S5B), and multi-run comparison at `/research/backtests`. | `v0.1.0` live Mac mini soak sign-off. |
| Unified 5-Block `StrategySpec`, Screener & 3-State Lifecycle | `initial-focus` | Single immutable 5-block spec (`Universe & Mask`, `Alpha/Ranking`, `Regime & Exit Overlay` backed by causal `MacroRegimeEvaluator`, `Allocation & Rebalance` with CVXPY/Risk Parity & Buffer `K_1/K_2`, `Execution Assumptions`) with SHA-256 `spec_hash`, parent diff, and real-account NAV lot-size discretization promotion precheck (`local-216` S5C); `Draft / Active / Archived` governance; Block 1+2 Screener at `/markets/screener` and `/research/strategies` (canonical `/api/v1/strategies/*` & `/api/v1/strategy-portfolios/*`). | `v0.1.0` live Mac mini soak sign-off. |
| AST Per-Strategy Signal Gate, Paper Auto-Follow & Single Event-Sourced Manual Ledger | `initial-focus` | AST-derived per-strategy signal gate (`extract_strategy_ast_datasets`) + Wave 3 idempotent retry; Paper `auto_follow` (`next_open` / `next_vwap`), two-stage corporate actions & `财税〔2015〕101号` FIFO dividend-tax accounting (`local-216` S5B), TWR+XIRR dual returns & 7-term Decimal equity conservation, `09:20` pre-open auction + Wave 4 overnight diff re-check (fail-closed `pending`) & basket lot diagnostics (`local-216` S5C); Manual accounts on `workstation.sqlite` (`v8` `STRICT`, `FULL` sync) `ledger_account` / `ledger_event` with immutable `(instrument_id, ticker)`, `PositionLot` cost lots, deterministic `stmt:{row_fingerprint}` statement dedup, CB-to-stock `TRANSFER_OUT`/`TRANSFER_IN` zero-cash cost transfer, pre-trade `1R` calculator, Tonghuashun/CSV/`.xlsx`/`.xls` import, HTTP `Idempotency-Key` header enforcement, and `<state_root>/workstation/attachments/` refs. | `v0.1.0` live Mac mini soak sign-off. |
| Quantitative × PA/ICT/Wyckoff Review Cockpit, Intraday Microstructure/TCA & Risk Center | `initial-focus` | Zero-I/O `ditto_analysis.review_cockpit` (Brinson–Fachler Carino attribution, 4-leg Execution Alpha Waterfall, exact-`1R` MAE/MFE expectancy, blind historical review); `eltdx`-backed `5m` microstructure & traded-day tick cache (`cache_root/intraday`), live quote snapshot with Tencent fallback, pre-open auction precheck & intraday TCA (`local-178`/`194`); 120-day Cornish-Fisher/CVaR tail risk at `/portfolio/review` and `/portfolio/risk`. | `v0.1.0` live Mac mini soak sign-off. |
| Workstation V15 Web UI (17 Authoritative Routes) | `initial-focus` | `Mist` (light) & `Carbon` (dark) OKLCH token cascade, 17 authoritative routes (including `/markets/calendar`), real-calendar `QueryClock` with selective cross-day/generation cache invalidation, `ChartCockpit` (Lightweight Charts 5.x) + `useBarReplay` + VWAP/VPOC overlays, macOS/SMTP tiered alerts, verified by 11 mock-free Playwright system E2E journeys (100% 4-way `@axe-core/playwright`, macOS WebKit smoke). | `v0.1.0` live Mac mini soak sign-off. |
| Fundamental Indicators, Capital Profile & Macro Raw Query APIs | `experimental` | Explicit query facades and canonical API routes (`/api/v1/instruments/{instrument_id}/fundamentals`, `/api/v1/instruments/{instrument_id}/capital-profile`, `/api/v1/markets/macro/*`) remain guarded by application maturity gates (`allow_experimental_data` default `false` or persisted promotion override); macro FRED ALFRED PIT vintage support is wired for revision-sensitive series. | Maturity promotion review per dataset. |
| Live Broker Adapters (`BrokerGateway`) | `reserved` | Explicitly outside Ditto product scope. Only `BrokerGateway` protocols, descriptor contracts, recording/reconciliation seams, and conformance fixtures exist; zero real broker SDKs, credentials, or order routing. | Remains permanently reserved unless explicitly authorized. |
| Analysis Experiments & `LateArrivalPolicy.SHIFT_TO_NEXT_SNAPSHOT` | `reserved` | `ditto_analysis.experiments` is a placeholder namespace (`__all__ = []`); `SHIFT_TO_NEXT_SNAPSHOT` warns and leaves frames unchanged. | Implement or retire when concrete consumer arrives. |
| Platform Foundations, Single-Process Delivery & Engineering Harness | `infrastructure` | `ditto serve` single-process workstation + dual-arch distroless GHCR image + macOS `launchd` Keychain template; single-package Python (`pyproject.toml` + `hatchling` + Astral `ty` + native `tach`); `Node 24 + pnpm 10 + tsgo`; parallel `CI gate` + `Deep CI gate` under GitHub `ditto-main` Ruleset ([ADR 0022](../adr/0022-engineering-sealoff-single-package-pnpm-and-embedded-scheduler.md) / [ADR 0023](../adr/0023-delivery-reliability-closure-and-merge-freeze-retirement.md)). | Frozen in maintenance-only mode (`local-192`). |

## Guard Rules

- Reserved namespaces must be listed in this manifest before they can appear in package docs or public API.
- New market, asset, strategy template, broker, or analysis surfaces must declare one maturity level.
- Public docs and API text must not describe `experimental`, `infrastructure`, `reserved`, or `debug` capabilities as production-ready.
- OpenAPI path operations must carry `x-ditto-maturity` and a visible capability maturity note, with unique stable `operationId` values free of path/version/HTTP suffixes.
- Experimental raw dataset reads (`/markets/macro/*`, `/instruments/{instrument_id}/fundamentals`, `/instruments/{instrument_id}/capital-profile`, and experimental `asset_class` instrument chart reads) must flow through application maturity gates with default-off `allow_experimental_data` or a persisted promotion override.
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
| `/healthz` | infrastructure | `main.py` |
| `/readyz` | infrastructure | `main.py` |
| `/today` | initial-focus | `api/routes/today.py` |
| `/markets` | initial-focus | `api/routes/markets.py` |
| `/markets/macro` | experimental | `api/routes/macro.py` |
| `/instruments` | initial-focus | `api/routes/metadata.py` |
| `/research` | experimental | `api/routes/research_catalog_routes.py` |
| `/strategies` | initial-focus | `api/routes/strategy_v3_routes.py` |
| `/strategy-portfolios` | initial-focus | `api/routes/strategy_portfolios.py` |
| `/backtests` | initial-focus | `api/routes/backtest.py` |
| `/portfolio` | initial-focus | `api/routes/portfolio_comparison.py` |
| `/system` | infrastructure | `api/routes/system_ops.py` |
| `/api/v1/logs` | debug | `api/routes/debug.py` |

`/instruments` and `/markets` are `initial-focus` for A-share/ETF/index daily reads and workspace queries, while explicit experimental dataset reads (`/instruments/{instrument_id}/fundamentals`, `/instruments/{instrument_id}/capital-profile`, `/markets/macro/*`) and `/research` remain guarded by the application maturity gate with default-off `allow_experimental_data` or a persisted promotion override. Legacy zero-consumption `/source`, `/fx`, `/commodity`, and `/datasets` routes were retired in Phase G3 (`local-219`).
