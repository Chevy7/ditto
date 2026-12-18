# 架构决策记录 (Architecture Decision Records)

**版本**: v0.7.0
**最后更新**: 2026-12-18
**状态**: ✅ 稳定

## 概要

本目录包含 Ditto 项目的架构决策记录（ADRs）。

## 什么是 ADR？

ADR 记录项目中的重要架构决策，每个 ADR 包含：
- **背景**：驱动该决策的问题或需求
- **决策**：所做出的选择和方案
- **后果**：决策带来的积极和消极影响
- **替代方案**：考虑过但未采用的其他方案

## ADR 索引

| 编号 | 标题 | 状态 | 日期 | 概要 |
|------|------|------|------|------|
| [0000](0000-use-adrs.md) | 使用 ADR 记录架构决策 | Accepted | 2024-01-01 | 说明 ADR 的目的、模板和用法 |
| [0001](0001-project-stack-selection.md) | 项目技术栈选择 | Accepted | 2024-01-01 | 选择 Python 3.12+、Polars、FastAPI、Prefect 等技术栈 |
| [0002](0002-monorepo-structure.md) | Monorepo 结构 | Accepted | 2024-01-01 | 采用 monorepo + packages 分离的代码组织结构 |
| [0003](0003-data-storage-strategy.md) | 数据存储策略 | Accepted | 2024-01-01 | 混合存储：Parquet（时序数据）+ SQLite（元数据）+ DuckDB（分析查询） |
| [0004](0004-domain-layer-subdomains.md) | Domain Layer 子领域分层定位 | Accepted | 2026-01-17 | 明确 dq/ml/factor 等 Domain Layer 的分层定位 |
| [0005](0005-domain-restructure-fundamental-capital.md) | DataHub 域重构 - Fundamental 与 Capital 域拆分 | Accepted | 2026-01-30 | 将 Capital 域拆分为 Fundamental（企业基本面）和 Capital（资金与市场）两个独立域 |
| [0006](0006-hybrid-plane-v2-accepted-deviations.md) | Hybrid Plane v2 — 已接受的设计偏离 | Accepted | 2026-04-03 | 记录 Hybrid Plane v2 重构中 6 项已接受的架构偏离决策 |
| [0007](0007-datafeed-lookback-strategy.md) | 回测引擎 DataFeed 数据加载策略 | Accepted | 2026-04-13 | DataFeed start_date 向前扩展 max_lookback，EngineLoop 仅步进 config 区间 |
| [0008](0008-strategy-artifact-io-layering.md) | 策略产物 I/O 分层 | Accepted | 2026-04-13 | 文件读取下沉到 Data 层 BacktestArtifactReader，App 层通过服务接口调用 |
| [0009](0009-impact-model-governance.md) | 影响模型 ImpactModel 治理 | Accepted | 2026-04-13 | 非法值统一抛 ValueError，合法值限定为 none 和 volume_share |
| [0010](0010-polyglot-monorepo.md) | 联邦式双技术栈 Monorepo | Accepted | 2026-09-04 | Task 根任务图、uv Python、Bun workspace、OpenAPI 契约与完整前端历史导入 |
| [0011](0011-ci-verification-scope.md) | 分层验证与 CI 证明范围 | Accepted | 2026-09-08 | 普通 PR 按粗粒度影响范围验证，高风险与未知全量；同提交完整覆盖率证明 |
| [0012](0012-development-skills-ownership.md) | 通用开发 skills 与 Ditto 治理的职责边界 | Accepted | 2026-09-08 | 上游独立维护，项目适配与交付闭环 |
| [0013](0013-repository-knowledge-lifecycle.md) | 仓库知识归属与生命周期 | Accepted | 2026-09-08 | GitHub 管任务，仓库保存长期知识 |
| [0014](0014-agent-sdk-agui-goalx-alignment.md) | 研究 Agent SDK 与 AG-UI 对齐 GoalX | Accepted | 2026-09-20 | 沿用 Python SDK，统一交互栈，保留 Ditto 状态、审批和恢复边界 |
| [0015](0015-main-push-evidence-verification.md) | main push 收窄选择的机器证据核验 | Accepted | 2026-09-29 | 三腿身份链（合并关联/head CI gate 成功/树同一）；存疑退全量 |
| [0016](0016-etf-conversion-source-conflict-adjudication.md) | ETF 折算源-公告矛盾裁决（510210/512100） | Accepted | 2026-11-14 | 公告+fund_share 为份额权威；源因子编码价格连续性比例、内嵌溢价/折价楔子（240/33.5 量子），无单一比例双口径满足，维持 fail-closed |
| [0017](0017-etf-share-conversion-drift-and-odd-lot-accounting.md) | 折算声明逐条漂移容差与碎份会计规则 | Accepted | 2026-11-14 | ShareConversion 增 factor_drift_quanta（159901 2 量子逐条放宽）与 odd_lot floor 规则（510500 公告「舍去计入基金财产」、无现金腿）；默认行为不变 |
| [0018](0018-pre-2016-stock-status-coverage-adjudication.md) | 2016 前 stock_status 覆盖裁决 | Accepted | 2026-11-14 | 旧「源无覆盖」结论被实测推翻（#791 后源可服务，采样 2,4xx-2,8xx 行/日）；缺口=留存快照，补数属真实根写入（local-012） |
| [0019](0019-data-availability-by-use.md) | 工作台基线按实际用途验收 | Accepted | 2026-12-04 | 单一工作台基线，按用途证明覆盖和可见性，历史缺口按消费影响和证据重开 |
| [0020](0020-point-in-time-by-business-time-only.md) | 时点只按业务时间，数据不做多版本 | Accepted | 2026-12-08 | 可见性只看记录自带的业务时间，来源改值用最新覆盖；取得时间只用于运维，每晚发布包保留（由 ADR 0021 扩展至全链路双时相 PIT） |
| [0021](0021-lean-two-tier-data-lake-and-quant-platform-simplification.md) | 极简两层数据湖、双时相 PIT 与个人量化平台全栈瘦身架构 | Accepted | 2026-12-10 | 两层存储（Parquet 黄金湖 + <50MB SQLite）、双时相业务时间 PIT、4 波次解耦调度与 3 级 DQ、统一内存因子与双速回测、5 积木策略与 PA/ICT/威科夫复盘闭环，以及单轨 15 路由 Workstation UI v2（部分取代 0003/0016–0019，修订 0009，扩展 0020） |
| [0022](0022-engineering-sealoff-single-package-pnpm-and-embedded-scheduler.md) | A+ 个人量化工程封板：单包原生 tach、单运行时 pnpm 10、嵌入式调度与轻量同构交付 | Accepted | 2026-12-14 | 去 Prefect 换嵌入式 APScheduler 3.11 + `--workers 1`、12 子包收口单一根 `pyproject.toml` 解锁原生 `tach` 并强压 `tooling/ ≤15K`、退 Bun 收敛 `Node 24 + pnpm 10`（生产 0 JS 运行时）、下线独立 Grafana/OTLP、补齐分级热备（默认仅核心 `trading.sqlite` + 空间熔断）与 `PRAGMA user_version` 迁移、单镜像 `amd64+arm64` 推 GHCR 与 CI/Agent 封板（部分取代 0001/0010，修订 0002/0011） |
| [0023](0023-delivery-reliability-closure-and-merge-freeze-retirement.md) | 交付可靠性收口、退役全局 Merge Freeze、服务端 Ruleset 加固与废除 15K 硬行号卡线 | Accepted | 2026-12-15 | 退役并发不安全的 `DEEP_LAYER_MERGE_FREEZE` 改 PR 并行等待适用 `Deep CI` + 开启 GitHub 服务端 `ditto-main` Ruleset；废除 `tooling/ ≤15K` 硬卡线回补 `policy.py` 与安全回归；修账本恢复回滚/备份脑裂/macOS `spawn` 密钥与端口冲突；升级 SLSA 一次构建同 digest 双架构 CD 与零泄题真实盲测 Eval（修订 0011/0022） |
| [0024](0024-five-domain-storage-layout-three-sqlite-and-metadata-retirement.md) | 五域存储布局、三纯净 SQLite 边界与 `metadata.sqlite` 彻底退役 | Accepted | 2026-12-18 | 退役 `data/state/` 与 820 MB 遗留 `metadata.sqlite`，确立 `workstation/`（含 `attachments/`）+ `reference/` + `catalog/` + `lake/` + `runtime/` 五域布局与三套纯净轻量 SQLite（`workstation.sqlite` + `reference.sqlite` + `lake_catalog.sqlite`）；每日 `core` 热备默认 `("workstation", "reference")`；账本事件固化不可变 `ts_code`；新增 `ditto ops migrate-storage-v2` 并下线 `compact-legacy-metadata`（部分取代 0021/0022） |

## ADR 编号规则

- 格式：`NNNN-title.md`
- 编号：4 位数字，从 0001 开始递增
- 标题：使用 kebab-case（小写短横线分隔）

## 如何创建新的 ADR

### 1. 创建新文件

```bash
# 在 docs/adr/ 目录下创建新文件
cp docs/adr/0000-use-adrs.md docs/adr/0004-new-decision.md
```

### 2. 填写内容

使用以下模板：

```markdown
# NNNN - 决策标题

**状态**：Accepted | Proposed | Deprecated | Superseded

**日期**：YYYY-MM-DD

## 背景

为什么要做这个决策？问题是什么？

## 决策

我们选择什么方案？

## 后果

**积极面**：
- 好处 1
- 好处 2

**消极面**：
- 代价 1
- 代价 2

## 考虑的替代方案

### 方案 A
描述及拒绝原因

### 方案 B
描述及拒绝原因

## 相关决策
- [ADR NNNN - 相关决策标题](0004-new-decision.md)
```

### 3. 更新索引

在本文件（README.md）的 ADR 索引表中添加新记录。

### 4. 提交审查

```bash
git add docs/adr/0004-new-decision.md
git commit -m "docs(adr): 添加新决策记录 - 决策标题"
```

## ADR 状态说明

| 状态 | 说明 |
|------|------|
| **Proposed** | 提议中，正在讨论 |
| **Accepted** | 已采纳，当前生效 |
| **Deprecated** | 已废弃，不再推荐但可能仍在使用 |
| **Superseded** | 已被新决策取代 |

## 相关文档

- [设计文档](../design/README.md) - 系统架构设计
- [计划文档](../plans/README.md) - 实施计划
- [ADR 最佳实践](https://adr.github.io/) - 官方 ADR 规范参考
