# Ditto 架构规范索引

> 本目录记录跨包架构规则、能力平面分工、命名词典、抽象层级与公共 API 边界。面向后续 Agent 与开发者回答“新代码应该放哪里、叫什么、依赖谁、不能做什么”。

## 当前架构与放置

- [Agent 快速参考](agent-context-pack.md) 是当前依赖方向、包归属和放置规则的首要阅读入口。
- [`tach.toml`](../../tach.toml) 与各包 `AGENTS.md` 是机器强制依赖边界与局部约束权威。
- Python 采用单一根 [`pyproject.toml`](../../pyproject.toml)（`hatchling`）统一装配 **12 个逻辑能力目录**（`apps/backend` + 11 个 `packages/*`）；Web（`apps/web`）使用 Node 24 + pnpm 10 独立构建，经同一 OpenAPI 契约与同一提交身份验收。
- 各领域能力包是并列平面（peer capability planes），不能把依赖声明顺序误解为业务上下游链条。
- 架构演进决策统一归档于 [`docs/adr/`](../adr/README.md)。

## 活跃架构文档

| 文档 | 状态 | 用途与机器绑定 |
|---|---|---|
| [agent-context-pack.md](agent-context-pack.md) | Active | Agent 快速参考：依赖拓扑、目录放置规则、测试归属与核心边界 |
| [boundaries-and-abstraction-standards.md](boundaries-and-abstraction-standards.md) | Active | 能力平面职责、模块化、命名后缀、Port 归属与抽象层级一致性标准 |
| [naming-schema-and-api-standards.md](naming-schema-and-api-standards.md) | Active | 全栈表与字段命名、物理量纲后缀（AIP-140）、SQLite `STRICT`、OpenAPI `/api/v1` 契约与前后端深模块规范 |
| [observability-standards.md](observability-standards.md) | Active | 本地优先三层内聚可观测规范：宽事件 JSONL 日志、SQLite/内存领域健康指标、跨边界关联 ID 与凭证脱敏红线 |
| [capability-maturity.md](capability-maturity.md) | Active | 能力成熟度分级与 API 路由成熟度清单（由 `test_api_maturity_manifest_unit.py` 机器校验） |
| [public-api.md](public-api.md) | Active | 12 个逻辑根包公共 API 暴露面清单（由 `test_root_public_api_unit.py` 机器校验） |

## 各包局部规范索引

| 逻辑包 | 局部指南 | 定位 |
|---|---|---|
| `kernel` | [packages/kernel/AGENTS.md](../../packages/kernel/AGENTS.md) | 零第三方依赖、零 I/O 共享原语与 Protocol |
| `platform` | [packages/platform/AGENTS.md](../../packages/platform/AGENTS.md) | 横切技术基础设施（配置、SQLite 池、并发、日志观测） |
| `data` | [packages/data/AGENTS.md](../../packages/data/AGENTS.md) | Data Lake v2 数据源、存储、分级 DQ 与 `QueryClock` PIT 查询 |
| `features` | [packages/features/AGENTS.md](../../packages/features/AGENTS.md) | 跨表因子表达式 DSL、内存面板引擎（`panel/`）、预处理与统计诊断 |
| `strategy` | [packages/strategy/AGENTS.md](../../packages/strategy/AGENTS.md) | 5 积木 `StrategySpec`（`specs/`）、选股器与信号生成 |
| `portfolio` | [packages/portfolio/AGENTS.md](../../packages/portfolio/AGENTS.md) | 组合会计、单事件账本投影、持仓估值与权重分配 |
| `risk` | [packages/risk/AGENTS.md](../../packages/risk/AGENTS.md) | 事前 `1R`/盘前约束、CNE6-Lite 暴露、肥尾风险与连续门禁 |
| `execution` | [packages/execution/AGENTS.md](../../packages/execution/AGENTS.md) | 执行计划、A 股交易现实规则、交割单解析（`statements/`）、Paper 会话、单事件账本持久化与对账 |
| `backtest` | [packages/backtest/AGENTS.md](../../packages/backtest/AGENTS.md) | 双速回测引擎（Track 1 向量化 / Track 2 写实事件模拟）与绩效统计 |
| `analysis` | [packages/analysis/AGENTS.md](../../packages/analysis/AGENTS.md) | 纯研究平面：防过拟合检验（Walk-Forward/DSR/PBO）、四腿复盘、研究判断与研究工作区（`workspace/`） |
| `application` | [packages/application/AGENTS.md](../../packages/application/AGENTS.md) | 跨能力 CQRS 用例编排（`commands` / `queries` / `processes`） |
| `apps/backend` | [apps/backend/AGENTS.md](../../apps/backend/AGENTS.md) | 唯一 Python composition root（FastAPI / CLI / 嵌入式 APScheduler 作业） |
| `apps/web` | [apps/web/AGENTS.md](../../apps/web/AGENTS.md) | Workstation V15 React SPA（17 权威路由，消费本地 OpenAPI 生成契约） |
