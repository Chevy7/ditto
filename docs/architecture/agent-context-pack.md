# Ditto Agent Context Pack

## Fast Architecture Model

主路径为 `apps/backend -> application -> {data, features, strategy, portfolio, risk, execution, backtest, analysis} -> kernel`。
`platform` 是横向纯技术基础设施，不含业务规则。

`data`、`features`、`strategy`、`portfolio`、`risk`、`execution`、`backtest` 是**并列能力平面（peer capability planes）**；`analysis` 是纯研究与复盘统计平面，严禁被生产领域包反向导入。
根 [`tach.toml`](../../tach.toml)（180+ 模块 + 12 包显式公开 `[[interfaces]]` + 私有 `*.storage.sqlite*` 包内 `visibility`）在单包 Python 工程内机器强制依赖方向与跨包 `_private` 封装。

## Placement Rules

| Need | Place |
|---|---|
| HTTP routes, Pydantic HTTP DTOs, CLI commands, embedded APScheduler wiring, DI composition root | `apps/backend` (`ditto_apps`) |
| Cross-capability use case orchestration (`commands`, `queries`, `processes`, `providers`) | `packages/application` (`ditto_application`) |
| Data sources (Tushare/FRED/`eltdx`), OpenBB TET domain fetchers (`ingestion/fetchers/`), `ReferenceStore` (`reference/`), `LakeCatalogStore` (`catalog/`), L0/L1/L2 DQ, `QueryClock` PIT queries | `packages/data` (`ditto_data`) |
| Cross-table factor DSL, in-memory Polars panel engine (`panel/` via `FactorLakePort`), zero-I/O macro 4-quadrant & ETF rotation analytics (`market_context/`), masks/neutralization, IC/quantile diagnostics | `packages/features` (`ditto_features`) |
| 5-block `StrategySpec` (`specs/`), Screener, EOD signal packages, multi-strategy allocation specs | `packages/strategy` (`ditto_strategy`) |
| Portfolio accounting (explicit split: fast mutable backtest simulation account vs live immutable single event-sourced ledger projection), valuation, rebalancing weights | `packages/portfolio` (`ditto_portfolio`) |
| Pre-trade `1R`/lot constraints, CNE6-Lite factor exposure, stress & tail-risk checks | `packages/risk` (`ditto_risk`) |
| Target-diff order planning, A-share trading reality rules, broker statement parsers (`statements/`), Paper sessions, `workstation.sqlite` journal | `packages/execution` (`ditto_execution`) |
| Dual-speed backtest engines (Track 1 vectorized / Track 2 event-driven), consumer-owned `BacktestMarketPort` (zero `ditto_data` / `loguru` imports), simulated brokerage, performance stats | `packages/backtest` (`ditto_backtest`) |
| Zero-I/O statistical validation (Walk-Forward/DSR/CSCV PBO), 4-leg Execution Alpha / Brinson review math, research judgments/plans/reviews & workspace (`workspace/`) | `packages/analysis` (`ditto_analysis`) |
| Zero-dependency, zero-I/O shared value objects, `scalars` (`finite_float` / `require_unpadded_text` / `require_utc_datetime` / `require_calendar_date`), `QueryClock`, `InstrumentMicrostructure` + `round_order_quantity`, `ETFCategory` / `TradeTagTaxonomy`, `LoggerPort`, `ReferenceReaderPort`, enums, Protocols, `DittoError` root | `packages/kernel` (`ditto_kernel`) |
| Business-agnostic config loader, `foundation.primitives` (`dates`/`io`/`json_codec`), SQLite connection/migration helpers & `storage.row_codec`, file locks, logging/tracing | `packages/platform` (`ditto_platform`) |

## Five-Domain State & Storage Boundary ([ADR 0024](../adr/0024-five-domain-storage-layout-three-sqlite-and-metadata-retirement.md))

`DITTO_STATE_ROOT`（三套 SQLite + 运行态）与 `DITTO_DATA_ROOT`（可选独立外置盘，存放 `lake/`；默认等于 `DITTO_STATE_ROOT`）严格按 RPO 属性划分为五个正交物理子域与三套纯净 SQLite：

1. `workstation/workstation.sqlite`（`workstation_schema.sql`，基线 `v9` `STRICT`，52 张单数纯净表，其中 8 张紧凑表 `WITHOUT ROWID` 含事务级试验去重表 `strategy_trial_dedup`，100% 外键前导索引与热路径部分索引，及 `workstation/attachments/`；全新库 `0 → v9` 一步直建，25 交易日跟跑窗口保留 `v8 → v9` 单步在线热备升级）：**RPO=0**（可写连接强制 `PRAGMA synchronous = FULL`），唯一承载用户不可再生资产（Paper/Manual 单事件账本 `ledger_account` / `ledger_event`、Paper 会话 `paper_session`、策略 `strategy_spec` / 组合、EOD 信号 `eod_signal_package`、自选/计划/观察/盲测 `(instrument_id, ticker)` 双锚点、复盘判断、自定义因子/外部信号、告警规则与试验计数/去重），由 `WorkstationStorageProvider` 单事务一步建库并对历史中间 `user_version`（`1..7`）fail-closed 阻断（影子兼容库 `_legacy_pre219_compat.sqlite` 已于 `local-228` 永久退役）。
2. `reference/reference.sqlite`（`reference_schema.sql`，单步基线 `v3` `STRICT`，7 张单数表、5 张 `WITHOUT ROWID`，`ReferenceStore`）：**RPO=0**（可写连接强制 `PRAGMA synchronous = FULL`），承载 `instrument`（10 类 `asset_class` 及权威股票面值 `par_value`）、`etf_profile`、`cb_profile`、`futures_product`、`taxonomy_sector`、`instrument_alias`（含北交所老代码映射与外键前导索引）与 `trading_calendar`，对外通过窄只读 `ReferenceReaderPort` 暴露，与 `workstation.sqlite` 共同纳入每日默认 `core` 热备。
3. `catalog/lake_catalog.sqlite`（`catalog_schema.sql`，单步基线 `v2` `STRICT`，6 张单数表，`LakeCatalogStore`）：**可重建**（可写连接保持 `PRAGMA synchronous = NORMAL`），承载数据湖代际 `lake_generation`、水位 `dataset_watermark`（`WITHOUT ROWID`）、摄取日志 `ingestion_run`、DQ 隔离 `dq_anomaly`、历史漂移 `historical_drift_log` 与告警去重 `alert_dispatch_log`。
4. `${DITTO_DATA_ROOT}/lake/`：**可重拉重建**，Zstd Parquet 黄金数据湖（按数据集与年份分区）。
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
- `tooling/quality/package_hygiene.py` 在**零历史白名单豁免**下硬门禁封禁：`helper(s)` / `util(s)` / `common(s)` 分词级模糊模块或目录名（含 `_helpers` / `util` / `*_utils` 变体）、`*_v2` / `*_v3` 与冲刺代号文件名、非 `DittoError` 异常基类、非 `ditto_data/sources/tushare/` 目录的 `ts_code` 标识符、`ditto_backtest` 导入 `ditto_data`/裸 `loguru`，以及 `ditto_apps.api.routes` 越层直连 `ditto_data`/物理存储；前端 `apps/web/biome.json` 与 `tooling/quality/frontend_gates.mjs` 强制生产源码零 `x!` 非空强断、`src/api/` 外零 `as unknown as` 双重强转及全站取数 100% 走 `queries/*.ts` `queryOptions()` 工厂。
- 修改跨模块导入后必须运行 `task arch-check`（前端含 `task web-architecture`）；严禁使用 `TYPE_CHECKING`、延迟导入、re-export、`type: ignore` 或宽泛 `noqa` 掩盖边界问题。

## 验证入口

按 [测试指南](../engineering/testing.md) 与 [Harness 验证分工](../engineering/agent-harness.md#本地与-ci-的验证分工) 选择验证范围：日常改动使用 `task check-changed`，送审前执行 `task verify-push`（根配置、Harness、契约与跨栈变更使用 `task verify-push -- --full`）。
