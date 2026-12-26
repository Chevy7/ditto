# Ditto Agent 指南

Ditto 是面向个人全栈量化投资者的本地优先 A 股与 ETF 量化决策、Paper Trading 和手工账户管理工作站，不连接券商下单。Python/uv 与 React/TypeScript（Node 24 + pnpm 10）独立构建，以同一提交、跨栈契约和发布制品身份验收；Web/API 兼容通过单提交 `apiContractSha256` 精确身份匹配保障（多队列 `cohort-compatibility-policy` 已于 `local-228` 退役）。

## 事实与阅读入口

机器约束、源码/测试、架构文档、本文件依次优先；改动位置的近端 AGENTS 补充局部约束。命令以根 `Taskfile.yml` 与 CI 为准，依赖边界以 `tach.toml` 和 Web dependency graph 为准。

- 涉及跨包、公共 API、DI 或目录归属：读 [架构快速参考](docs/architecture/agent-context-pack.md)；新增概念、设计表/字段/接口或调整抽象时读 [边界标准](docs/architecture/boundaries-and-abstraction-standards.md) 与 [全栈命名、Schema、API 与深模块规范](docs/architecture/naming-schema-and-api-standards.md)。
- 涉及 HTTP DTO、OpenAPI 或 Web transport：读 [契约指南](contracts/AGENTS.md) 与 [兼容性](contracts/openapi/README.md)，按需加载 `ditto-contract-pipeline` 技能。
- 涉及日志、关联 ID、运行指标、健康探针或异常脱敏：读 [可观测性规范](docs/architecture/observability-standards.md)。
- 涉及 Bug、行为变化或验证安排：读 [测试指南](docs/engineering/testing.md)。
- 涉及 Git 检查、验证范围或共享写入：读 [Harness 说明](docs/engineering/agent-harness.md)。
- 涉及实现交付、PR/CR 审查与修复、通用 skill 适配或跨会话接手：读 [交付约定](docs/engineering/development-workflow.md)。
- 处理 issue/spec/review 来源：使用[任务记录约定](docs/agents/issue-tracker.md)指定的当前 tracker；状态标签见 [triage 配置](docs/agents/triage-labels.md)。
- 查询根级文件/目录作用、引用关系或清理边界：读 [仓库文件地图](docs/engineering/repository-map.md)。
- 探索领域命名或 ADR：按 [领域文档布局](docs/agents/domain.md) 检索。

## 关键不变量

- 根 `Taskfile.yml` + `uv` + `pnpm` + `tooling/agent_harness/impact_scope.py`（原生 `tach` 依赖图与 Web dependency-cruiser）是唯一构建、验证与受影响范围控制面；验证范围的 fail-closed 选择权在 `tooling/agent_harness` 策略层。Web 使用 Node 24 + pnpm 10，根保留唯一 `pnpm-lock.yaml`。不以 pip/poetry/conda 或 npm/yarn/bun 修改环境。
- 数据帧与表计算用 Polars；JSON 序列化统一单轨：HTTP 响应边界用 Pydantic v2 内置 `pydantic_core.to_json`，其余内部持久化、规范摘要、日志与外部解码统一用 `ditto_platform.foundation` 规范原语或 Python 标准库 `json`（`orjson` 已于 `local-225` 清退，`jinja2` 已于 `local-228` 清退）。
- `application` 编排能力包，`apps/backend` 是唯一 Python composition root；`kernel` 零第三方依赖、零 I/O（含零依赖 `LoggerPort`）；回测引擎 `ditto_backtest` 通过消费者拥有的 `BacktestMarketPort` 反转数据依赖（零 `ditto_data` / 裸 `loguru` 导入），并与异步 `/api/v1/backtests/runs` 单轨合流至 5 积木 `StrategySpec` Track 2 内核。
- 跨栈方向为 FastAPI → 本地 OpenAPI snapshot → generated types/runtime metadata → typed transport → feature adapter → UI。生成物通过生成器更新，前端服务端取数 100% 统一通过 `queries/*.ts` `queryOptions()` 工厂声明，组件使用 view model。
- 消费者从定义符号的源包/叶模块导入；循环依赖通过修正边界解决，不能用 re-export、TYPE_CHECKING 或延迟导入掩盖。`package_hygiene.py` 对生产包模块与目录名按词元（`helper(s)`/`util(s)`/`common(s)`、`*_v2`/`*_v3`、冲刺代号前缀）、非 `DittoError` 异常及非 Tushare 目录 `ts_code` 实行零白名单豁免硬门禁。
- 运行时 config/state/cache 显式定位；`workspace_root` 仅用于开发工具与测试。
- PIT 查询 fail closed，统一以业务时间 `QueryClock(as_of_date, phase)` 与数据湖代际传播为准。涉及查询、窗口、join、修订、因子或回测时间语义时使用 `ditto-pit-safety`；涉及五域存储（`workstation`/`reference`/`catalog`/`lake`/`runtime`）、三套单步纯净 `STRICT` SQLite 基线（`9 / 3 / 2`，全新库 `0 → 9/3/2`、跟跑期保留 `workstation v8 → v9` 单步热备升级，零 `_legacy_pre219_compat.sqlite`）、数据湖四波次摄取、嵌入式调度补跑、分级热备或三账户单事件账本时使用 `ditto-data-lake`。
- 不通过 type ignore、宽泛 noqa、跳过 Git hooks 或 no-verify 规避有效质量门；只报告实际运行结果。

## 简洁与必要性

选择满足已确认产品、研究和 Agent 需求的最小设计。新增抽象、配置、工具或流程应说明当前消费者或可验证的研究问题、收益及维护成本；仅为假想扩展预留的机制延后到需求出现。

优先复用现有能力和成熟工具，让同一规则有一个权威实现。删除或合并前核对真实消费者与独有保障；PIT、资金与账本一致性、审批隔离、契约和恢复所需的复杂度予以保留。验证和交付按风险选取最小充分范围。

严守**个人量化工作站反过度设计六不红线**（`local-228` 封板）：① 不拆微服务、不引入外部数据库或消息中间件（Postgres/ClickHouse/Redis/Kafka/Celery）；② 前端不引入微前端、Node BFF、GoldenLayout 自由拼窗或连线式可视化 DAG 画布；③ 不维护多租户滚动升级兼容队列（坚持单提交 `apiContractSha256` 精确匹配）；④ 不为无双实现的稳定内部模块预抽空泛单实现接口；⑤ 不将 Track 2 回测高速可变内存模拟账户强塞进 `Manual` 逐笔事件溯源 + FIFO 红利税重放模型；⑥ **冻结 `tooling/` 自研 Harness 功能边界**（仅允许随业务路径变更做 bugfix 与既有静态门禁微调，不再扩建新自研框架特性）。

## 工作与授权

远端 CI 已按 [ADR 0023](docs/adr/0023-delivery-reliability-closure-and-merge-freeze-retirement.md) 升级为“PR 并行等待快速门（`CI gate`）与适用深度门（`Deep CI gate`）+ GitHub 服务端 `ditto-main` Ruleset 硬门禁”，原全局 `DEEP_LAYER_MERGE_FREEZE` 已正式退役；结构与治理说明见 [Actions 治理](.github/workflows/README.md)。

局部可逆编辑、读取和非破坏性验证直接执行。通用规划、调试、审查由宿主和模型按任务选择；普通工作不要求固定角色、评分、重复确认或隐式 commit/tag。

新增/升级生产依赖、schema/数据迁移、架构边界、CI 权限/发布配置、生产或真实数据写入、真实券商操作及难以恢复的数据删除需明确授权；当前任务已明确要求的同类操作视为已授权，执行前核对精确目标。

日常调研、小修复和文档调整在当前目录处理；大型迭代用独立分支和 worktree。各 worktree 隔离端口及 state/cache/log/browser 输出。

仓库不注册 Agent 事件回调。操作前核对授权、分支、目标与恢复依据。写契约、生成物、锁文件、迁移或生成配置前，按[单写者流程](docs/engineering/agent-harness.md#integrator-单写者-lease)核对实际工作树与 lease。提交前集中整理本批改动，复核差异并执行 `task check-changed`。

不在 main 直接 commit/push，不 force push，不提交 secrets。PR 合并由用户手动确认执行：
agent 默认只推进到可合并状态（评审落单、线程处理、适用门通过）并报告等待，仅当用户
当次明确指示时才代为合并，一次授权不外推到后续 PR。
