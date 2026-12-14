# Ditto Agent Context Pack

## Fast Architecture Model

主路径为 `apps -> application -> {data, features, strategy, portfolio, risk, execution, backtest, analysis} -> kernel`。
`platform` is horizontal technical foundation.

Data, features, strategy, portfolio, risk, execution, backtest are **peer capability planes**.
Analysis is research-only, not imported by production packages.
`tach.toml` enforces module boundaries without imposing a semantic ranking among peer capability planes.

## Placement Rules

| Need | Place |
|---|---|
| HTTP/CLI/job DTO | `apps` |
| Use case orchestration | `application.processes`, `application.commands`, `application.queries` |
| Data source/storage/quality/catalog | `data` |
| Expression/factor/evaluation/materialization | `features` |
| Strategy definition, signal, alpha pipeline | `strategy` |
| Portfolio, accounting, rebalancing | `portfolio` |
| Pre/post-trade risk, constraints | `risk` |
| Orders, fills, broker gateway, audit | `execution` |
| Backtest runtime, simulation, performance | `backtest` |
| Research validation (`validation/`) & research artifacts/judgments/plans/reviews | `analysis` |
| Shared stable value object | `kernel` |
| Business-agnostic config/observability/db utilities | `platform` |

Reports, diagnostics, and screeners are reserved/future analysis
namespaces, not current runtime APIs.

## Research Dataset & Validation Boundary

- `research_dataset_build_flow` → `ResearchDatasetBuildProcess.build` resolves
  specs, spine and PIT inputs → analysis `ResearchArtifactService` publishes
  immutable content → `ResearchCatalogService` commits the completed snapshot.
- `ResearchDatasetQuery.get_snapshot/load_build_report` reads exact catalog
  identities and existing reports; it cannot build. Existing snapshot
  paths and hashes are retained without rewriting.
- Same inputs and content reuse the published identity, including creation time.
  A failed catalog commit is retried against those files; a conflicting immutable
  file is rejected. Partial publication has no completed catalog entry.
- `ditto_analysis.validation` owns pure, zero-I/O walk-forward split construction,
  Deflated Sharpe Ratio (`periods_per_year=244`), and CSCV PBO statistics;
  `ditto_analysis.research` owns append-only `ResearchJudgment`, `NextDayPlan`,
  and `AccountPeriodReview` records plus immutable artifact storage.

## Portfolio Comparison Boundary

| Responsibility | Owner / Provider | Direct Consumers | Contract |
|---|---|---|---|
| Same-valuation normalization, pairwise drift, target constraints | `portfolio` / deterministic services | `application` | `PortfolioValuationInput`, `PortfolioDriftView` |
| Exposure, stress, and constraint findings | `risk` / deterministic scenario service | `application` | `PortfolioScenarioInput`, `ScenarioPreview` |
| Signal Package + Paper/Manual ledger + Paper execution + retained PIT price join | `application.queries` / `LivePortfolioComparisonSource` | application queries | `PortfolioComparisonSourcePort` |
| Three-column aggregation and no-write preview | `application.queries` | `apps` | `PortfolioComparisonView`, `PortfolioScenarioPreviewView` |
| HTTP projection and physical dependency injection | `apps/backend` / FastAPI and `apps.registry` | Web (`apps/web`) | OpenAPI `/api/v1/portfolio/*` |

The comparison fails closed unless all three portfolios share `as_of`, valuation
snapshot, provider snapshot set, and CNY currency. The Signal Package checksum
selects Model targets; Paper and Manual are rebuilt from separate append-only
ledgers. `tach.toml`, `arch-check`, PIT future sentinels, no-side-effect
tests, and the static OpenAPI snapshot enforce this boundary.

## Test Placement

Unit tests live beside the owning package under `tests/unit`.
Cross-package behavior goes to the highest package that owns the user-facing workflow.
E2E belongs in `apps/backend/tests/e2e`.

## Naming Rules

Known acronyms stay uppercase in class names: ETF, FX, API, SQL, DQ, PIT, HTTP.
Do not create new `Manager`, `Helper`, or `Utils` names without a specific owned resource or domain noun.

## Before Editing

Run `rg` for nearby patterns and import direction.
When changing imports, run `task arch-check`.

## Tracing

`@traced` lives in `kernel.tracing`. Default is no-op. Install handler via `install_trace_handler()`.
Composition root (`apps.registry`) wires OTel bridge at startup.

## 验证入口

按[测试指南](../engineering/testing.md)选择 Task 验证范围；PR 的绿色结果只证明
当前提交所选中的检查，完整证明由 main、merge queue、定期 CI 和发布要求承载。
具体选择与聚合见[Harness 验证分工](../engineering/agent-harness.md#本地与-ci-的验证分工)。
