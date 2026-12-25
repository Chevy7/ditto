# Ditto 文档索引

> **机器与架构权威来源**：[`tach.toml`](../tach.toml) + 根/包级 `AGENTS.md` + [`CONTEXT.md`](../CONTEXT.md) + [`docs/architecture/`](architecture/README.md)
> **当前任务规格与路线队列**：[`docs/tasks/`](tasks/README.md)
> **历史回溯基线**：按 [知识归属与生命周期](engineering/knowledge-lifecycle.md)，已被现行架构（[ADR 0021](adr/0021-lean-two-tier-data-lake-and-quant-platform-simplification.md)–[0024](adr/0024-five-domain-storage-layout-three-sqlite-and-metadata-retirement.md)）取代的早期历史文档、旧归档与已结项票据已退出当前工作树，可通过 `git show 782f3a22c:<path>` 查阅。

## 文档目录总览

| 目录 | 定位与职责 |
| --- | --- |
| [`tasks/`](tasks/README.md) | 当前有效开发任务规格、活跃 Frontier 与终局排期队列（水位与待办见总表，`tickets/local-NNN.md`） |
| [`architecture/`](architecture/README.md) | 跨包依赖模型、能力平面边界、命名与抽象标准、公共 API 与成熟度清单 |
| [`adr/`](adr/README.md) | 架构决策记录唯一目录（`0000`–`0024`，含明确 `Accepted` / `Amended` / `Superseded` 状态） |
| [`runbooks/`](runbooks/ops-manual.md) | 运维总手册、日常调度巡检、五域分级热备恢复与历史版本发布恢复指南 |
| [`engineering/`](engineering/repository-map.md) | 工具链、测试阶梯、跨宿主 Agent Harness、交付与审查流程、仓库文件地图、知识生命周期 |
| [`agents/`](agents/domain.md) | Agent 领域词汇与 ADR 检索约定、仓内任务追踪规则、Triage 标签映射 |
| [`design/`](design/README.md) | 2026-12 现行平台四层架构、Data Lake v2、Workstation UI v2 / V15 交互蓝图 |
| [`plans/`](plans/README.md) | 尚未完结的跨阶段实施总纲蓝图（V15 工艺重构与多资产 SOTA 终局收口）与任务模板 |
| [`evidence/`](evidence/2026-12-19-lake-v2-26-table-audit/README.md) | 活跃代码直接引用的市场交易/费率规则依据与 Data Lake v2 26 表实盘核验 SLA 证据 |
| [`research/`](research/quantitative-factor-evaluation-best-practices.md) | 长期有效的量化因子评估、跨市场数据源与 Agent Hooks 专题研究参考 |
| `data/coverage-contract.yaml` | 实验性覆盖率接口机读契约（数据湖权威手册在 [`packages/data/docs/data-manual.md`](../packages/data/docs/data-manual.md)） |

## 核心活跃文档导航

### 产品与模块入口
- **Web 产品与设计权威**：[`apps/web/PRODUCT.md`](../apps/web/PRODUCT.md) · [`apps/web/DESIGN.md`](../apps/web/DESIGN.md) · [Web 工程文档](../apps/web/docs/README.md)
- **数据平台权威手册（v3.0）**：[`packages/data/docs/data-manual.md`](../packages/data/docs/data-manual.md)
- **后端配置与部署**：[`apps/backend/docs/configuration.md`](../apps/backend/docs/configuration.md) · [macOS 常驻守护](../deploy/macos/README.md) · [Docker 双架构部署](../deploy/docker/README.md)
- **跨栈 OpenAPI 契约**：[`contracts/AGENTS.md`](../contracts/AGENTS.md) · [`contracts/openapi/README.md`](../contracts/openapi/README.md)

### 架构与决策
- [架构规范索引](architecture/README.md) · [Agent 快速参考](architecture/agent-context-pack.md) · [分层与抽象标准](architecture/boundaries-and-abstraction-standards.md) · [全栈命名、Schema、API 与深模块规范](architecture/naming-schema-and-api-standards.md) · [可观测性规范](architecture/observability-standards.md)
- [能力成熟度分级](architecture/capability-maturity.md) · [根包公共 API 清单](architecture/public-api.md)
- [架构决策记录索引 (ADR 0000–0024)](adr/README.md)

### 运维与操作手册
- [个人工作站运维总手册](runbooks/ops-manual.md)
- [日常运行巡检手册](runbooks/daily-operations.md)
- [五域核心状态热备与灾备恢复](runbooks/backup-restore.md)
- [旧 SHA 发布与重跑恢复](runbooks/old-sha-release-recovery.md)

### 工程与 Agent 协作约定
- [仓库文件地图](engineering/repository-map.md) · [开发工具链](engineering/toolchain.md) · [测试指南](engineering/testing.md)
- [Agent Harness](engineering/agent-harness.md) · [任务交付与 CR 收敛](engineering/development-workflow.md) · [知识归属与生命周期](engineering/knowledge-lifecycle.md)
- [领域文档布局](agents/domain.md) · [任务记录约定](agents/issue-tracker.md) · [Triage 标签](agents/triage-labels.md)

### 现行规划与专题研究
- [开发任务台账（活跃队列与终局排期）](tasks/README.md)
- [V15 真实视觉工艺重构与量化 SOTA 终局收口总纲](plans/2026-12-17-ditto-v15-craft-and-sota-final-closure-roadmap.md)
- [设计蓝图索引](design/README.md)
- [因子评估最佳实践](research/quantitative-factor-evaluation-best-practices.md) · [Tushare 变更与数据缺口调研 (2026-12)](research/2026-12-23-tushare-changelog-and-data-gap-research.md) · [Tushare 外汇与商品调研](research/tushare-fx-commodity-research.md) · [Yahoo / Alpha Vantage 调研](research/yahoo-alpha-vantage-data-research.md) · [Agent Hooks 最佳实践](research/agent-hooks-best-practices.md)
