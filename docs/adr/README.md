# 架构决策记录 (Architecture Decision Records)

**最后更新**: 2026-12-26

本目录是 Ditto 架构决策记录（ADR）的唯一归档与检索入口（见 [Domain Docs](../agents/domain.md)）。已被后续重构取代或局部修订的早期 ADR 保留原始决策背景供追溯，并在状态列显式标注替代关系；**现行有效核心基线以 ADR 0007–0009、0011–0013、0015 及 0020–0025 为准**。

## ADR 索引

| 编号 | 标题 | 状态 | 日期 | 现行效力与概要 |
|------|------|------|------|------|
| [0000](0000-use-adrs.md) | 使用 ADR 记录架构决策 | Accepted | 2024-01-01 | 说明 ADR 的目的、模板和用法 |
| [0001](0001-project-stack-selection.md) | 项目技术栈选择 | Superseded by [0022](0022-engineering-sealoff-single-package-pnpm-and-embedded-scheduler.md) | 2024-01-01 | Polars + FastAPI 保留；Python 已升 3.13，Prefect 已退役并切换为嵌入式 APScheduler 3.11 |
| [0002](0002-monorepo-structure.md) | Monorepo 结构 | Superseded by [0010](0010-polyglot-monorepo.md), [0022](0022-engineering-sealoff-single-package-pnpm-and-embedded-scheduler.md) | 2024-01-01 | 逻辑 `packages/*` + `apps/*` 目录保留，现由单一根 `pyproject.toml`（`hatchling`）与原生 `tach` 统一装配 |
| [0003](0003-data-storage-strategy.md) | 数据存储策略 | Superseded by [0021](0021-lean-two-tier-data-lake-and-quant-platform-simplification.md), [0024](0024-five-domain-storage-layout-three-sqlite-and-metadata-retirement.md) | 2024-01-01 | DuckDB 与四层存储已退役；现为五域布局（Zstd Parquet 黄金湖 + 三纯净 SQLite） |
| [0004](0004-domain-layer-subdomains.md) | Domain Layer 子领域分层定位 | Superseded by [0021](0021-lean-two-tier-data-lake-and-quant-platform-simplification.md) | 2026-01-17 | 早期 `DataHub`/`ml` 子域划分，现已演进为 11 个并列能力包 |
| [0005](0005-domain-restructure-fundamental-capital.md) | DataHub 域重构 - Fundamental 与 Capital 域拆分 | Superseded by [0021](0021-lean-two-tier-data-lake-and-quant-platform-simplification.md) | 2026-01-30 | 早期 `DataHub` 拆分历史记录，现统一归入 Data Lake v2 数据集契约 |
| [0006](0006-hybrid-plane-v2-accepted-deviations.md) | Hybrid Plane v2 — 已接受的设计偏离 | Superseded by [0021](0021-lean-two-tier-data-lake-and-quant-platform-simplification.md) | 2026-04-03 | Hybrid Plane v2 过渡期偏离记录，已随能力包拆分与 v2 瘦身收束 |
| [0007](0007-datafeed-lookback-strategy.md) | 回测引擎 DataFeed 数据加载策略 | Accepted | 2026-04-13 | DataFeed `start_date` 向前扩展 `max_lookback`，EngineLoop 仅步进配置区间 |
| [0008](0008-strategy-artifact-io-layering.md) | 策略产物 I/O 分层 | Accepted | 2026-04-13 | 文件读取下沉到 Data/Analysis 存储边界，Application 层通过端口调用 |
| [0009](0009-impact-model-governance.md) | 影响模型 ImpactModel 治理 | Amended by [0021](0021-lean-two-tier-data-lake-and-quant-platform-simplification.md) | 2026-04-13 | 非法冲击模型 fail-closed 抛 `ValueError`；5 积木 `StrategySpecV3` 扩展执行冲击参数 |
| [0010](0010-polyglot-monorepo.md) | 联邦式双技术栈 Monorepo | Amended by [0022](0022-engineering-sealoff-single-package-pnpm-and-embedded-scheduler.md) | 2026-09-04 | 确立同仓双栈、根 `Taskfile.yml` 与 OpenAPI 契约治理；Bun 与多子包 `pyproject.toml` 已于 0022 迁至 `Node 24 + pnpm 10` 与单包 `hatchling` |
| [0011](0011-ci-verification-scope.md) | 分层验证与 CI 证明范围 | Amended by [0022](0022-engineering-sealoff-single-package-pnpm-and-embedded-scheduler.md), [0023](0023-delivery-reliability-closure-and-merge-freeze-retirement.md) | 2026-09-08 | 按模块级影响范围选测、高危与未知 fail-closed 全量，配合并行 `CI gate` + `Deep CI gate` 与本地权威覆盖率门禁 |
| [0012](0012-development-skills-ownership.md) | 通用开发 skills 与 Ditto 治理的职责边界 | Accepted | 2026-09-08 | 通用 skills 上游独立维护；仓内 `.agents/skills/` 只维护 Ditto 领域特有技能 |
| [0013](0013-repository-knowledge-lifecycle.md) | 仓库知识归属与生命周期 | Amended (2026-12-19) | 2026-09-08 | 仓库只保留唯一活跃规范与必要证据，过期历史退出工作树由 Git 历史恢复；任务规格统一收归 `docs/tasks/` |
| [0014](0014-agent-sdk-agui-goalx-alignment.md) | 研究 Agent SDK 与 AG-UI 对齐 GoalX | Superseded by [0021](0021-lean-two-tier-data-lake-and-quant-platform-simplification.md) | 2026-09-20 | 产品内 `packages/agent`、`deploy/agent-sandbox/` 与 AG-UI 已整体退役移除 |
| [0015](0015-main-push-evidence-verification.md) | main push 收窄选择的机器证据核验 | Accepted | 2026-09-29 | 三腿身份链（合并关联 / head CI gate 成功 / 树同一）核验通过才允许主干收窄检查，存疑退全量 |
| [0016](0016-etf-conversion-source-conflict-adjudication.md) | ETF 折算源-公告矛盾裁决（510210/512100） | Superseded by [0021](0021-lean-two-tier-data-lake-and-quant-platform-simplification.md) | 2026-11-14 | v1 逐条手工折算表时代裁决，现由 Data Lake v2 自动 `fund_adj` / `fund_share` 对账与 L2 异常隔离取代 |
| [0017](0017-etf-share-conversion-drift-and-odd-lot-accounting.md) | 折算声明逐条漂移容差与碎份会计规则 | Superseded by [0021](0021-lean-two-tier-data-lake-and-quant-platform-simplification.md) | 2026-11-14 | v1 手工折算漂移容差记录；ETF 拆合碎份 floor 会计原则在 Track 2 保留 |
| [0018](0018-pre-2016-stock-status-coverage-adjudication.md) | 2016 前 stock_status 覆盖裁决 | Superseded by [0021](0021-lean-two-tier-data-lake-and-quant-platform-simplification.md) | 2026-11-14 | v1 快照回补裁决；Lake v2 直接按交易日历、`stock_st`/`bak_basic`/`namechange` 构建 PIT 状态 |
| [0019](0019-data-availability-by-use.md) | 工作台基线按实际用途验收 | Superseded by [0021](0021-lean-two-tier-data-lake-and-quant-platform-simplification.md) | 2026-12-04 | 演化为 Data Lake v2 的 5 大业务用途就绪矩阵（`/api/v1/system/data-health`）与 26 表 SLA 门禁 |
| [0020](0020-point-in-time-by-business-time-only.md) | 时点只按业务时间，数据不做多版本 | Accepted (Extended by [0021](0021-lean-two-tier-data-lake-and-quant-platform-simplification.md)) | 2026-12-08 | 可见性只看记录自带业务时间，不看本机拉取时间；供应商历史修数覆盖写入并记入 `historical_drift_log` |
| [0021](0021-lean-two-tier-data-lake-and-quant-platform-simplification.md) | 极简数据湖、双时相 PIT 与个人量化平台全栈瘦身架构 | Accepted (Amended by [0022](0022-engineering-sealoff-single-package-pnpm-and-embedded-scheduler.md), [0024](0024-five-domain-storage-layout-three-sqlite-and-metadata-retirement.md)) | 2026-12-10 | 确立 Parquet 黄金湖、`QueryClock(as_of_date, phase)`、4 波次摄取、分级 DQ、内存因子与双速回测、5 积木 `StrategySpecV3`、单事件账本、四腿复盘及单轨 Web 工作台（存储目录后由 0024 升级为五域三 SQLite，UI 演进至 V15 17 路由） |
| [0022](0022-engineering-sealoff-single-package-pnpm-and-embedded-scheduler.md) | A+ 个人量化工程封板：单包原生 tach、单运行时 pnpm 10、嵌入式调度与轻量同构交付 | Accepted (Amended by [0023](0023-delivery-reliability-closure-and-merge-freeze-retirement.md), [0024](0024-five-domain-storage-layout-three-sqlite-and-metadata-retirement.md)) | 2026-12-14 | 退役 Prefect/Bun/Grafana/12 子包配置，收敛为嵌入式 APScheduler 3.11 + `--workers 1`、单包 `pyproject.toml` + 原生 `tach`、`Node 24 + pnpm 10`、`ditto serve` 与双架构单镜像 GHCR（15K LOC 硬卡线由 0023 废除，SQLite 热备对象由 0024 升级） |
| [0023](0023-delivery-reliability-closure-and-merge-freeze-retirement.md) | 交付可靠性收口、退役全局 Merge Freeze、服务端 Ruleset 加固与废除 15K 硬行号卡线 | Amended by [0025](0025-retire-agent-event-hooks.md) | 2026-12-15 | 退役 `DEEP_LAYER_MERGE_FREEZE`，升级为 PR 并行 `CI gate` + `Deep CI gate` 与 GitHub 服务端 `ditto-main` Ruleset 硬门禁；废除 `tooling/ ≤15K` 卡线；加固灾备回滚、端口 8100 隔离与 SLSA 同 digest 双架构发布 |
| [0024](0024-five-domain-storage-layout-three-sqlite-and-metadata-retirement.md) | 五域存储布局、三纯净 SQLite 边界与 `metadata.sqlite` 彻底退役 | Accepted | 2026-12-18 | 退役 `data/state/`、`ditto.sqlite`、`trading.sqlite` 与 `metadata.sqlite`，确立 `workstation/` + `reference/`（两域 RPO=0 默认每日 `core` 热备）+ `catalog/` + `lake/` + `runtime/` 五域布局与三套纯净 SQLite，账本固化 `ts_code` |
| [0025](0025-retire-agent-event-hooks.md) | 退役 Ditto 自建宿主事件钩子 | Accepted | 2026-12-26 | 修订 0023 第 2 节的 PreToolUse 度量，保留 Git、显式验证、单写者检查与远端双门 |

## 新增与修订规则

- **格式**：`NNNN-kebab-case-title.md`（下一可用编号为 `0026`），包含背景、决策、后果与替代方案。
- **演进原则**：已落盘 ADR 不篡改历史背景；若后续决策推翻或局部修订旧 ADR，新建高编号 ADR 记录新决策，并在旧 ADR 顶部状态行与本索引表同步标注 `Superseded by` 或 `Amended by`。
