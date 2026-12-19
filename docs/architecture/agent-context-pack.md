# Ditto Agent Context Pack

## Fast Architecture Model

主路径为 `apps/backend -> application -> {data, features, strategy, portfolio, risk, execution, backtest, analysis} -> kernel`。
`platform` 是横向纯技术基础设施，不含业务规则。

`data`、`features`、`strategy`、`portfolio`、`risk`、`execution`、`backtest` 是**并列能力平面（peer capability planes）**；`analysis` 是纯研究与复盘统计平面，严禁被生产领域包反向导入。
根 [`tach.toml`](../../tach.toml)（170+ 模块 + 精确公开接口）在单包 Python 工程内机器强制依赖方向与跨包 `_private` 封装。

## Placement Rules

| Need | Place |
|---|---|
| HTTP routes, Pydantic HTTP DTOs, CLI commands, embedded APScheduler wiring, DI composition root | `apps/backend` (`ditto_apps`) |
| Cross-capability use case orchestration (`commands`, `queries`, `processes`, `providers`) | `packages/application` (`ditto_application`) |
| Data sources (Tushare/FRED/`eltdx`), Data Lake v2 Parquet/SQLite stores, L0/L1/L2 DQ, `QueryClock` PIT queries | `packages/data` (`ditto_data`) |
| Cross-table factor DSL, in-memory Polars evaluation, masks/neutralization, IC/quantile diagnostics | `packages/features` (`ditto_features`) |
| 5-block `StrategySpecV3`, Screener v2, signal generation, multi-strategy allocation specs | `packages/strategy` (`ditto_strategy`) |
| Portfolio accounting, single event-sourced ledger projection, valuation, rebalancing weights | `packages/portfolio` (`ditto_portfolio`) |
| Pre-trade `1R`/lot constraints, CNE6-Lite factor exposure, stress & tail-risk checks | `packages/risk` (`ditto_risk`) |
| Target-diff order planning, A-share trading reality rules, Paper sessions, `workstation.sqlite` journal & statement import | `packages/execution` (`ditto_execution`) |
| Dual-speed backtest engines (Track 1 vectorized / Track 2 event-driven), simulated brokerage, performance stats | `packages/backtest` (`ditto_backtest`) |
| Zero-I/O statistical validation (Walk-Forward/DSR/CSCV PBO), 4-leg Execution Alpha / Brinson review math, research judgments/plans/reviews | `packages/analysis` (`ditto_analysis`) |
| Zero-dependency, zero-I/O shared value objects, `QueryClock`, enums, Protocols, exceptions | `packages/kernel` (`ditto_kernel`) |
| Business-agnostic config loader, SQLite connection/migration helpers, file locks, logging/tracing | `packages/platform` (`ditto_platform`) |

## Five-Domain State & Storage Boundary ([ADR 0024](../adr/0024-five-domain-storage-layout-three-sqlite-and-metadata-retirement.md))

`DITTO_STATE_ROOT` 下严格按 RPO 属性划分为五个正交物理子域与三套纯净 SQLite：

1. `workstation/workstation.sqlite`（及 `workstation/attachments/`）：**RPO=0**，唯一承载用户不可再生资产（Paper/Manual 单事件账本 `account_journal_*`、信号否决、次日计划、复盘判断、保存因子/策略/多策略组合、告警规则与试验计数）。
2. `reference/reference.sqlite`：**RPO=0**，承载 `instrument_master`、`instrument_alias`（含北交所老代码映射）与 `trading_calendar`，与 `workstation.sqlite` 共同纳入每日默认 `core` 热备。
3. `catalog/lake_catalog.sqlite`：**可重建**，承载数据湖代际 `lake_generations`、水位 `dataset_watermarks`、摄取日志 `ingestion_runs`、DQ 隔离 `dq_anomalies` 与历史漂移 `historical_drift_log`。
4. `lake/`：**可重拉重建**，Zstd Parquet 黄金数据湖（按数据集与年份分区）。
5. `runtime/`：**瞬态可丢弃**，存放 `.server.lock`、`wave_*.lock`、`scheduler_state.json` 与行情兜底熔断状态。

## Portfolio & Three-Account Comparison Boundary

| Responsibility | Owner / Provider | Direct Consumers | Contract |
|---|---|---|---|
| Same-valuation normalization, pairwise drift, target constraints | `portfolio` / deterministic services | `application` | `PortfolioValuationInput`, `PortfolioDriftView` |
| Exposure, stress, tail-risk, and constraint findings | `risk` / deterministic scenario service | `application` | `PortfolioScenarioInput`, `ScenarioPreview` |
| 4-leg Execution Alpha waterfall, Brinson–Fachler Carino attribution, intraday TCA & blind review | `analysis.review_cockpit` | `application` | Pure zero-I/O domain inputs/outputs |
| EOD Signal Package + Paper/Manual single event-sourced journal + PIT price join | `application.queries` | `apps/backend` | Query views & OpenAPI `/api/v1/portfolio/*` |

三账户（`Model` / `Paper` / `Manual`）对比与估值在信息截止（`QueryClock`）、数据湖代际或币种不一致时一律 fail closed；`Paper` 与 `Manual` 均从 `workstation.sqlite` 中的不可变追加事件账本重放投影。

## Test Placement

- 单元测试位于所属包 `packages/<pkg>/tests/unit` 或 `apps/backend/tests/unit`、`apps/web/src/**.test.{ts,tsx}`。
- 跨包集成与 PIT 哨兵测试位于编排该工作流的最高层包（通常为 `packages/application/tests/` 或 `packages/backtest/tests/`）。
- 全栈真实进程 E2E（构建态 Web + 真实 FastAPI）位于仓库根 `tests/system/`。

## Naming & Boundary Hygiene

- 专有缩写保持全大写：`ETF`、`FX`、`API`、`SQL`、`DQ`、`PIT`、`HTTP`。
- 禁止新建无明确领域资源归属的 `Manager`、`Helper`、`Utils`。
- 修改跨模块导入后必须运行 `task arch-check`；严禁使用 `TYPE_CHECKING`、延迟导入、re-export、`type: ignore` 或宽泛 `noqa` 掩盖边界问题。

## 验证入口

按 [测试指南](../engineering/testing.md) 与 [Harness 验证分工](../engineering/agent-harness.md#本地与-ci-的验证分工) 选择验证范围：日常改动使用 `task check-changed`，送审前执行 `task verify-push`（根配置、Harness、契约与跨栈变更使用 `task verify-push -- --full`）。
