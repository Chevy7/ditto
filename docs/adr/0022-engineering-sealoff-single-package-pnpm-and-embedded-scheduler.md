# 0022 - A+ 个人量化工程封板：单包原生 tach、单运行时 pnpm 10、嵌入式调度与轻量同构交付

**状态**：Accepted

**日期**：2026-12-14

## 背景

在 [ADR 0021](0021-lean-two-tier-data-lake-and-quant-platform-simplification.md)（`local-173`–`local-180`）完成数据湖瘦身、双速回测、5 积木策略、16 路由 Workstation v2 与原生静态工具链（`tsgo`/`ty`/`tach`）切换之后，2026-12-14 对全仓 CI/CD、DevOps 运行时、AI Agent Harness 与全栈技术选型开展四维复盘，识别出显著的**工程严谨度不对称**与**治理复杂度反弹**：

1. **Prefect 3.x 依赖与运维税严重倒挂**：ADR 0021 清理旧夜链后，全仓 6 个残留 Prefect 文件中有 4 个已是 0 生产调用，唯一活入口仅剩回测工作台执行与恢复；但 Prefect 仍拖入 65 个独占传递包（占 `uv.lock` 近 20%）、零生产导入的 `lupa`、将 FastAPI 锁死在单小版本窗、阻断含活跃 CVE 的 `orjson` 替换，并迫使维护独立 Server/Worker 进程、冲突的 work pool 名与脆弱的模块 monkey-patch。
2. **12 个不独立发行的子包 `pyproject.toml` 阻碍原生 `tach` 并引发依赖脑裂**：内部 11 个能力包从未单独发布，却因各自声明子 `pyproject.toml` 触发 `tach 0.35.3` 按最近 manifest 切分工作区，迫使自研硬链接投影运行器、独立双向包卫生检查器与三套并存 Python 依赖图，把 `tooling/` 推高至 ~35.8K LOC（偏离 2026-12-11 蓝图 12–15K 目标），并造成根与子包 7 处依赖声明脑裂、15 处版本号漂移与 Renovate 拆裂。
3. **双 JS 运行时互搏税与零生产消费**：Ditto 前端为纯客户端渲染 SPA，生产态零 JS 运行时需求；但开发与 CI 为在 Bun `isolated` 隔离模式下同时兼容 Vite 8 / Vitest 4 V8 覆盖率 / Playwright / Redocly / `dependency-cruiser` / `openapi-typescript`，同时强钉精确 Bun 与精确 Node 24 并维护 5 个桥接加载器/校验胶水，而 2026 年 Node 24 原生 TS 执行 + `pnpm 10` 默认禁 `postinstall` 与严格隔离已具备同等安全与原生生态兼容。
4. **真实运行时闭环与可观测性断层**：`--workers 4` 在本地单用户 SQLite 架构下引发日志无锁轮转竞争与启动期并发初始化竞争；日志异常堆栈序列化丢失帧信息；密钥预加载漏项且未先读环境变量；生产主源配置误用明文 HTTP；统一 3 库热备恢复脚本缺失导致实盘 `trading.sqlite` 账本未纳入自动热备且无版本化 SQLite 迁移；独立 Grafana 监控栈默认关闭且 4 处查询断连；容器部署缺 Web 托管与 `linux/arm64` / GHCR 交付，同时 7/11 能力包打高风险导致纯后端 PR 频繁触发 10× 计费的 `macos-15` 重复静态门。

维护者经 `/grill-me` 逐枝裁决（A1–A10），确立**一次性按依赖拓扑完成 A+ 工程封板**路线：以个人量化平台最高研发 ROI 为准绳，彻底拆除偶然基础设施税，将本机原生与容器交付收口为同构单进程架构，封板后将研发重心全面回归策略、因子与交易复盘主业。

## 决策

### 1. 运行形态与调度引擎：本机原生常驻优先，去 Prefect 换嵌入式 APScheduler 3.11

- 卸载 `prefect` 与 `lupa`，移除零调用旧流程/任务、模块 monkey-patch、独立 Prefect 容器运行器与启动脚本，解除对 FastAPI 版本窗与 `orjson` 的传递锁定。
- 采用 **APScheduler 3.11（`AsyncIOScheduler`，零额外状态数据库）** 内嵌于后端进程生命周期：结合 `trading_calendar` 与启动/系统休眠唤醒后比对 `dataset_watermarks` 自动按序幂等补跑漏跑波次，自然兼容 macOS 合盖休眠与 A 股节假日；长耗时波次摄取与 Track 2 回测经有界子进程池与带超时的文件锁隔离执行，避免阻塞 API 事件循环。
- 后端进程收敛为 **`--workers 1`**（异步 I/O + 子进程计算隔离），从根源消除多 worker 定时重复触发、SQLite 启动初始化竞争与日志文件无锁轮转冲突。

### 2. Python 打包收口为单包，逻辑边界与原生 `tach` 全面统一

- 完整保留全部 12 个逻辑能力目录、近端 `AGENTS.md` 与 `tach.toml` 严苛模块/接口/无环契约，将 11 个不独立发行的内部子 `pyproject.toml` 收口至仓库根唯一 `pyproject.toml`。
- 补充轻量静态规则持续锁死 `ditto_kernel` 零第三方依赖与 `cvxpy` 仅允许 `ditto_portfolio` 导入。
- 退役硬链接投影包装与独立跨子包依赖卫生器，直接运行原生 Rust `tach check` 与 `tach map --direction dependents`，合并三套并存 Python 依赖图，并将 `tooling/` 总代码量强压回 **≤15,000 LOC**（生产代码 ≤8,500 LOC）。

### 3. 前端工具链收敛为单一 `Node 24 + pnpm 10` 运行时，生产态零 JS 运行时

- 退出 Bun，统一以 `Node 24 + pnpm 10` 作为唯一前端包管理与脚本运行环境（启用 `onlyBuiltDependencies: []` 保持默认零 `postinstall` 供应链安全与原生严格依赖隔离），删除双运行时桥接与 isolated 兼容胶水文件及专用安装 Action，仅保留 1 份 TypeScript 7 (`tsgo`) 的 `openapi-typescript` 兼容垫片待上游支持后卸载。
- 删除零调用且贡献 5/8 OSV 豁免的死依赖 `style-dictionary`，Biome 启用警告即报错。
- 生产运行态坚持 **0 JS 运行时**（不引入 `Bun.serve()`、Node BFF 或独立 Nginx 容器）：后端 API（Granian）通过可选静态目录挂载直接托管构建产物与 SPA 路由回退，实现单进程、单端口、同源零 CORS。

### 4. 轻量原生可观测性、数据安全底线与单镜像双架构 GHCR 发布

- 下线长期关闭且仪表盘断连的独立 Grafana/VictoriaMetrics/Vector 套件，移除闲置 OTLP HTTP exporter 依赖（保留 `ditto_kernel` 零依赖 tracing 抽象）；修通结构化 JSONL 日志（完整多帧堆栈、UTC 时间戳、防字段覆盖）、`/readyz`（含 SQLite 探针与调度器心跳）、`/system` 工作台状态面板与失败时 Telegram/Webhook 通知。
- 建立极简 `PRAGMA user_version` 顺序 SQL 迁移器（零 Alembic），统一纳管 `ditto.sqlite`、`metadata.sqlite` 与 `trading.sqlite`。
- 交付分级存储预算感知的权威热备/恢复 CLI（SQLite Online Backup API + 完整性与逻辑 SHA-256 校验 + 标准库 `gzip`）：能力支持全 3 套 SQLite 库与不可重拉附件/产物按需手动导出（`--profile full --dest <外部路径>`），但**每日盘后末波自动热备（`--profile core`）默认仅开启不可重拉的核心账本 `trading.sqlite`**（`ditto.sqlite` 与 `metadata.sqlite` 按显式配置按需开启，避免本机受限磁盘被大库撑爆），并强制四道存储防线——内容哈希去重（无变更跳过落盘）、GFS 轮转（7 日 + 4 周，最多 11 份）、目录空间硬上限（默认 `500 MiB`，至少保留最新 2 份）与目标卷剩余空间 `< 2 GiB` 前置熔断告警；恢复前强检归档校验和与无活跃写锁。
- 本机 macOS 提供注册完整的 `ditto` CLI、`ditto serve`、单条 `launchd KeepAlive` 模板与 `mise.toml`；容器端收敛为**单一 `linux/amd64 + linux/arm64` distroless 镜像**（内嵌静态 Web + APScheduler + `--workers 1`）并接通 GHCR 发布与全仓版本一致校验，完成首个正式 `v0.1.0` 验真。
- 同步修复 CI 门禁漏洞与成本热点：拆分纯后端高风险分类跳过无消费 Web、`macos-15` 仅在主干与周度执行平台敏感子集、移出关键路径上的非阻断 `slow_test_gate` 收集、强断言 `skipped == 0`、清理并保活 `.gitleaksignore`；同时推进测试夹具拆分、PIT 并行、文档路径保活、2 项新增按需 Skill 与 5–8 条真实历史任务轨迹级 Agent Eval。

## 后果

### 积极面

- 依赖树大幅瘦身（预计 `uv.lock` 减少 ~25% 包数）、零死依赖 OSV 豁免，彻底解除 Prefect 对 FastAPI 与 `orjson` 的升级绑架。
- 治理代码从 ~35.8K LOC 强压回 ≤15K LOC，彻底结束“为 12 子包与双 JS 运行时写自研胶水”的维护内耗。
- 本机原生与容器部署完全同构（单进程 / 单镜像 / 同源零 CORS / 跨 amd64+arm64），实盘账本获得每日自动热备与可验证恢复演练保障，Mac 合盖休眠也能可靠按交易日历补跑 4 波次。
- macOS CI 分钟数预计下降 ≥70%，本地高影响验证与 PIT 压至 <45 秒，AI 代理获得结构化失败反馈与真实任务轨迹回归基线。

### 消极面与已接受的权衡

- 内部 11 个 Python 能力目录不再具备各自独立打包上传 PyPI 的独立 `pyproject.toml`（个人单机工作站无独立发库需求，物理与逻辑架构隔离继续由 `tach.toml` 严格执行）。
- `pnpm 10` 热缓存安装比 Bun 慢约 1–3 秒，但换取永久减少一套 JS 运行时与 5 个桥接垫片维护面，净收益为正。
- 放弃本地长期运行独立 Grafana 时序仪表盘，改为工作台内 `/system` 状态面 + 结构化 JSONL 日志 + 失败即时通知。

## 考虑的替代方案

### 方案 A：保留 Prefect 3.x 或直接用 `launchd` 分别定时触发 4 波次 CLI
- **拒绝理由**：保留 Prefect 需继续背负 65 个独占依赖与版本锁死；直接用 4 条 `launchd` 日历定时无法感知 A 股节假日、休眠唤醒扎堆误触发、难以与 `/system` UI 联动且不跨 Linux/容器。

### 方案 B：使用 DBOS（SQLite Durable Workflows）或自研纯手写轮询调度器
- **拒绝理由**：DBOS 会引入 SQLAlchemy 与 Alembic 额外状态库，对已按数据集幂等落盘的 4 波次摄取属于过度设计；完全手写时钟与并发边界则不如成熟稳定的 APScheduler 3.11 省心。

### 方案 C：维持 Bun + Node 24 双运行时，或生产态改用 `Bun.serve()` 托管 Web
- **拒绝理由**：Bun 底层为 JSC 无法跑 `@vitest/coverage-v8` 覆盖率红线且不支持 `node:module.registerHooks`，短期无法替代 Node 24；生产用 `Bun.serve()` 反而多引入一套运行时与双进程/CORS 运维面；仅靠热安装快 2–5 秒无法抵消永久维护双运行时与 5 个桥接胶水的持续成本。

## 取代与修订的既有 ADR

| 既有 ADR | 本 ADR 处置 | 说明 |
|---|---|---|
| [ADR 0001 - 项目技术栈选择](0001-project-stack-selection.md) | **部分取代** | 卸载 Prefect 3.x，改用嵌入式 APScheduler 3.11；移出闲置 OTLP HTTP exporter |
| [ADR 0002 - Monorepo 结构](0002-monorepo-structure.md) | **修订** | 保留全部 12 个能力包源码目录与 `tach.toml` 逻辑隔离，物理打包收口为单一根 `pyproject.toml` |
| [ADR 0010 - 联邦式双技术栈 Monorepo](0010-polyglot-monorepo.md) | **部分取代** | 前端由 Bun + Node 双运行时收敛为单一 `Node 24 + pnpm 10` 运行时，继续保留根 Task 控制面与 OpenAPI 跨栈契约管道 |
| [ADR 0011 - 分层验证与 CI 证明范围](0011-ci-verification-scope.md) | **扩展修订** | 后端高风险拆分跳过无消费 Web，`macos-15` 收敛至主干与周度平台敏感子集，受影响图统一至原生 `tach map` |

## 相关决策与执行规格

- 总纲执行规格：[local-181](../evidence/734-local-handoff/local-tickets/local-181.md)
- 五批次细化子票：[local-182](../evidence/734-local-handoff/local-tickets/local-182.md)（Batch 1） · [local-183](../evidence/734-local-handoff/local-tickets/local-183.md)（Batch 2） · [local-184](../evidence/734-local-handoff/local-tickets/local-184.md)（Batch 3） · [local-185](../evidence/734-local-handoff/local-tickets/local-185.md)（Batch 4） · [local-186](../evidence/734-local-handoff/local-tickets/local-186.md)（Batch 5）
- 前置架构决策：[ADR 0021](0021-lean-two-tier-data-lake-and-quant-platform-simplification.md)
