# Ditto 工程底座、AI Coding Harness、CI/CD 与测试体系现代化蓝图

**版本**：v1.0.0 · **日期**：2026-12-11
**状态**：Accepted（随 [ADR 0021](../adr/0021-lean-two-tier-data-lake-and-quant-platform-simplification.md) 全栈瘦身架构同步定稿，作为 [local-173](../evidence/734-local-handoff/local-tickets/local-173.md) 的工程底座设计正文；执行子票见 [local-179](../evidence/734-local-handoff/local-tickets/local-179.md)、[local-174](../evidence/734-local-handoff/local-tickets/local-174.md)–[local-177](../evidence/734-local-handoff/local-tickets/local-177.md) 与 [local-180](../evidence/734-local-handoff/local-tickets/local-180.md)）

---

## 1. 定位原则与核心诊断

Ditto 是面向个人全栈量化投资者的**本地优先 A 股/ETF 决策、Paper Trading 与手工账户工作站**（不连接券商下单，主力运行环境为 macOS ARM64 与 Linux，由个人维护者叠加 AI 编码代理高频迭代）。工程底座的“业界顶尖”标准不是叠加机构级平台工具，而是达成三项可量化目标：

1. **零静默失效的 fail-closed 护栏**：安全、PIT、账本、跨栈契约、双层门禁与发布证明不允许因配置漂移、环境版本差异或外部云服务未接入而静默降级为“假绿灯”。
2. **单一控制面与 ~50% 治理瘦身**：截至 2026-12-11，仓库自定义治理代码（`tooling/` 25.8K LOC + `scripts/architecture/check_architecture_smells.py` 3.05K LOC）合计 ~29K LOC，且存在四套重叠范围/任务层（`Taskfile.yml` + 幽灵 `turbo.json` + `impact_scope.py` + `module_graph.py`）。目标将其维护面压减 40–55%，同时把剩余工具链全部纳入静态类型检查与零闲置校验。
3. **2026 原生极速反馈闭环**：借助 `uv_build`、TypeScript 7.0 (`tsgo`)、Astral `ty` 1.0 与 `tach`（Rust），叠加轻量化 `conftest.py`、并行化 PIT 与精炼测试金字塔，把本地与 CI 反馈提速 3–10×。

---

## 2. 2026-12-11 实证活雷与结构短板（Phase 0 必清清单）

| 类别 | 实证缺陷 | 根因与影响 | 根治方案 |
|---|---|---|---|
| **AI Harness 现场失效** | `.codex/hooks.json` 调用 `/usr/bin/env python3`（macOS 系统 Python 3.9.6），导入 2,294 行巨石 `tooling/agent_harness/hook.py` 时因顶层依赖 `tomllib`(3.11+) 与 `Path.walk()`(3.12+) 立即崩溃退出 | Codex 全部 3 个交互钩子静默 fail-open；且 `impact_scope.py` 与 `hook.py` 存在循环延迟导入 | 拆分为 `interactive.py`（纯标准库、严格兼容 3.9+、<30ms 冷启动）、`policy.py` 与 `runner.py`，消除循环导入 |
| **PreToolUse 绕过与误杀** | `FOO=1 pip install`、`pip3`、`/usr/bin/pip`、`env pip`、`NODE_ENV=prod npm install`、`git commit -n`、`uv run --no-sync --python 3.13 ... --write`、`cp -t` 均可绕过；误杀 Bash `<<<` here-string 与 heredoc 内 `*** Update File:`；输出旧版 `decision: block` | 安全拦截存在穿透与误拒；与 Codex `hookSpecificOutput.permissionDecision: "deny"` 协议不一致 | 统一命令前缀/环境变量剥离、补齐生成器命令登记、限定 `apply_patch` 解析仅对 patch 工具生效、对齐标准 Deny 协议 |
| **受影响选测漏洞** | `module_graph.py` 检查 `opaque` 时漏判被改动生产文件自身；生产目录 `.sql`/`.j2`/`.json` 改动丢掉跨包消费者测试；`_is_test` 将生产 `src/test_*.py` 误判为测试跳过 PIT；Web 梯次并发写读 `routeTree.gen.ts` 并双跑 Biome | 本地 `task verify-push` 存在漏选与竞态风险 | 修复 `opaque` 与非 `.py` 下游闭合；严格按 `/tests/` 区分测试；先生成路由树再并行静态检查并去重 Biome |
| **#538 双层 CI 7 天盲区** | `main_evidence.py` 只验证快速门 `ci.yml` 通过，合入 `main` 后 `deep-ci.yml` 仅跑 `platform-smoke`，跳过 `system-e2e`/`container-smoke`/`backend-capacity`/`web-prototype`/`security-full` 直到周一定时跑 | 深度层红灯最长 7 天不被发现，削弱 `DEEP_LAYER_MERGE_FREEZE` 兜底 | `main` push 时按 diff 执行适用深度车道（或校验 PR 深度层同树全绿）；配置 `DITTO_AGENT_PAT`/App 后 403 恢复 fail-closed |
| **主干并发误取消** | `ci.yml`、`deep-ci.yml`、`security.yml` 对 `main` 也开启 `cancel-in-progress: true` | 连续合入取消前序 `main` 验证，破坏 `release.yml` 溯源与冻结状态机 | 统一改为 `cancel-in-progress: ${{ github.event_name == 'pull_request' }}` |
| **发布工作流活雷** | `release.yml` 用 `tar -C apps/web/dist .` 产生 `./ditto-build-metadata.json`，但 `artifact_gate._verify_web_artifact_metadata` 要求精确等于 `ditto-build-metadata.json`；且不校验 `deep-ci.yml`/冻结、漏验 live runtime config、只验单个制品 attestation | 首个真实 `vX.Y.Z` tag 必挂；发布门禁与本地门禁漂移 | 删掉 `release.yml` 130 行重复 bash，统一调用 `python -m tooling.release.artifact_gate` 公共 CLI，并补齐深度层/冻结前置门、Web SBOM Trivy 与全 5 制品 attestation 校验 |
| **容器运行断裂** | `deploy/docker/docker-compose.yml` 的 `ditto-job` 对无 shell 的 distroless 镜像设 `entrypoint: ["/bin/sh", "-c"]`；healthcheck 用裸 `python`；`Dockerfile` 混用 Debian 12 builder 与 Debian 13 runtime 且无依赖层缓存 | `docker compose up` 必崩；底层 libc/libssl ABI 存在跨发行版漂移；代码小改即全量重装依赖 | `ditto-job` 改用 Python 入口模块与绝对路径 `/usr/local/bin/python`；统一 Debian 13 基座；拆分 `uv sync --no-install-workspace` 依赖层 + BuildKit GHA cache |
| **覆盖率与测试盲点** | `pyproject.toml` `fail_under = 0` + Codecov 未注册 `continue-on-error: true` 致 `backend-critical` 90%、分支地板与 PR Patch 90% 全部空转；`task test -- --snapshot` 传错参数 `--snapshot-update` 必崩且 CI 零跑快照；默认 `task test` 并行跑 `serial`；Schemathesis 仅覆盖 3/215 (1.4%) 接口 | 关键金融包与新增代码无覆盖率门；回测黄金快照失去自动化回归 | 落地无 SaaS 依赖的 `tooling/quality/coverage_gate.py` 强制 4 条红线；修 `--inline-snapshot` 并入 CI；修 `scripts/test.py`；扩展 Schemathesis 覆盖全量只读/422 路由 |
| **静态分析与工具链缺口** | `ruff` 漏选 `TID251` 致禁 `pandas` 死配置；`extraPaths`/`pythonpath` 漏 `packages/agent/src`；`scripts/type.py` 吞掉路径参数且串行跑 src/tests；`tooling/` 8K+ LOC + `scripts/` 零类型检查藏 35 个活错；Web `*.type-test.ts` 不执行却计 0% 覆盖并泄漏进 `tsconfig.browser.json`；前端零 pre-commit/PostToolUse 钩子 | 规则形同虚设、工具链自身失保、双栈体验割裂 | 启用 `TID251`、补齐 `packages/agent/src`、全量 `tooling/`+`scripts/` 纳管清零 35 错、修 `*.type-test.ts`、补齐前端 `PostToolUse` + `pre-commit` Biome 增量检查 |
| **身份与依赖漂移** | `.github/CODEOWNERS` 仍为 `@ChevyWang`，多处默认值/链接指向 `cosmos-arc/ditto`；根 TS `5.9.3` vs Web TS `~6.0.2` 裂版；TanStack Router 三包 patch 漂移；8 个死依赖与 2 个废弃脚本留仓；Renovate 未管 `pre-commit` 与工作流内容器镜像 | 运维工具默认查错仓、隐性依赖冲突、安全扫描器无法自动跟进 | 统一 `Chevy7/ditto` 与正确 CODEOWNERS、对齐 TS/Router 版本、清死依赖、扩展 Renovate 规则覆盖 `pre-commit` 与 workflow digest |

---

## 3. 目标工程架构与五大支柱

### 3.1 单一 Monorepo 控制面与 `uv_build`
- **退役幽灵 `turbo.json`**：移除 `turbo.json`、`[tool.turbo]`、`package.json` 中的 `turbo` 依赖及 `impact_scope.py` 中的 `turbo-compare`，修订 `AGENTS.md` 与 `.github/workflows/README.md`，明确 **`Taskfile.yml`（唯一任务门面）+ `uv` workspace + `bun` workspace + `module_graph`/Dependency Cruiser（本地受影响范围）** 为唯一事实源。
- **13 个 Python Workspace 包迁至 `uv_build`**：替换 `setuptools>=61.0, wheel` 为 Astral 原生 Rust 构建后端 `uv_build`，统一全包 `requires-python = ">=3.13,<3.14"`，同步消除 `uv sync` 与 Docker `--no-editable` 构建时的隔离 Python 构建环境开销。
- **双向依赖卫生门**：扩展架构检查覆盖 `apps/backend`，同时校验缺失声明依赖与冗余未导入依赖（阻止 `httpx` 漏报、`click`/`numpy`/`xxhash` 长期残留）。

### 3.2 双栈对等 AI Coding Harness
- **分层解耦**：
  - `interactive.py`（纯 stdlib，兼容 Python 3.9+，<30ms）：承接 `PreToolUse`、`PostToolUse`、`Stop`；
  - `policy.py`：纯函数命令策略、路径分类与受保护路径解析；
  - `runner.py`：统一 `check-changed` 与 `verify-push` 执行引擎，共享环境变量净化（同时清理 `git rev-parse --local-env-vars` 并设 `_TYPER_FORCE_DISABLE_TERMINAL=1`）。
- **Py + Web 双栈微循环**：`PostToolUse` 对 `.py` 限时跑 `ruff format`，对 `.ts/.tsx/.css/.json` 限时跑 `biome format --write`；`.pre-commit-config.yaml` 补齐 Web 增量 `biome check` 与 `tooling/` 类型检查。
- **租约瘦身与原子续租**：随 ADR 0021 移除 `page-contracts` 原型保护路径，补齐 `routes:generate`/`build:tokens` 命令登记，在 `_shared_guard` 内闭合续租 TOCTOU。

### 3.3 现代量化测试金字塔与本地权威覆盖率
- **压降 `conftest.py` 爆炸半径**：将包级重型 `conftest.py` 顶层生产导入拆分为按需/惰性加载或下沉至测试子目录，使 `task verify-push` 中位选测文件数由 **531/1,432 (37%) 压降至 <100 (<10%)**。
- **PIT 套件并行化**：对 155 个 `@pytest.mark.pit` 文件执行 `#226` 同款资源隔离审计，纯内存 Polars / 独立 `tmp_path` SQLite 用例切回 `-n auto`，仅对有进程级全局状态的保留 `@pytest.mark.serial`，将本地 `task pit` 由 **287s 压降至 <45s**。
- **三组核心 Hypothesis 量化属性测试**（随 ADR 0021 业务切片落地）：
  1. 双时相 `QueryClock(as_of_date, PRE_OPEN|POST_CLOSE)` PIT 未来哨兵模糊器；
  2. Track 1（Polars 向量化）vs Track 2（日频事件引擎）零摩擦同口径数值等价 Oracle；
  3. Manual/Paper 事件溯源账本现金/持仓守恒与冲正重放幂等性。
- **矫正系统层“倒金字塔”**：将 `tests/system/` 中 16 个纯回测业务口径变体下沉至快速 ASGI 集成测试；系统 E2E 围绕 15 路由精炼保留 **8–12 条高杠杆 Playwright 旅程**（100% 启用 `@axe-core/playwright`，macOS 深度层加跑 WebKit 烟测），并随 Phase 1A 退役 `web-prototype`（54 文件 / 19.8K LOC）。
- **去云端依赖的本地+CI 权威覆盖率门**：统一校验总行 ≥90%、分支覆盖率棘轮基线、`backend-critical`（`backtest`/`execution`/`portfolio`/`risk`）≥90%、双栈 PR Patch ≥90%；不再受制于 Codecov 注册状态。

### 3.4 极速低耗双层 CI/CD 与可信发布
- **按 Workspace 精简 Runner 初始化**：`toolchain.py --workspace python|web|both` 让 13 个 Python job 不再安装 Node/Bun，3 个 Web job 不再安装 `uv`/Python `.venv`。
- **消除重复构建、全史克隆与冗余收集**：移除纯后端 PR 无消费者的 `web-build`；`deep-ci.yml` 内单次 `web-build` 供 `system-e2e` 与 `container-smoke` 共享；除 `repository-policy` 外改浅克隆；快速门 `gitleaks` 改扫 PR 增量 `base..head`（全史移至周度）；`slow_test_gate.py` 复用 `build/marker-dump/markers.json` 消除 5× 重复 pytest 收集。
- **重校准分片与自动权重刷新**：随 ADR 0021 代码大瘦身将后端分片重校为 **4–6 个均衡分片**，并建立周度 `shard_durations.json` 自动刷新流水线（消除当前 223 个新文件缺失 + 76 条死记录）。
- **单源可信发布**：`release.yml` 全部委托 `artifact_gate` 公共 CLI，强制校验 `deep-ci.yml` 绿灯且无 `DEEP_LAYER_MERGE_FREEZE`，补齐 Web SBOM Trivy 扫描与全 5 制品 Sigstore Attestation 核验。

### 3.5 2026 原生极速静态工具链跃迁（Phase 5 · `local-180`）
- **Web 类型检查 → TypeScript 7.0 (`tsgo`)**：Go 原生编译器预计将 `web-type` 从 **30s 压至 ~3s**（~10×）。
- **Python 类型检查 → Astral `ty` 1.0（影子验证切换）**：Rust 类型检查器与 `uv`/`Ruff` 同源，先与 `basedpyright` 影子对比 2 周，核验 `strict` 诊断覆盖达标后将本地/pre-commit 切至 `ty`（**40.6s → ~1–2s**）。
- **Python 架构边界 → `tach`（Rust）+ 精简版语义检查**：以声明式 `tach.toml` 接管物理模块边界与公有接口（替代大部分 `.importlinter` 与 1,729 行手写导入白名单），将 `arch-check` 从 **37s 压至 <2s**，`check_architecture_smells.py` 瘦身至 <300 行。
- **容器多架构支持**：增加 `linux/arm64` 构建与本地冒烟支持，匹配维护者 macOS ARM64 零转译运行体验。

---

## 4. 目标工程 SLO 与验收指标

| 关键工程指标 (SLO) | 2026-12-11 基线 | 目标态（Phase 0–5 完成后） |
|---|---|---|
| **AI 交互 PostToolUse（Py + Web）** | Codex 崩溃失效 / Web 缺失 | 双栈均 **< 0.5s** 真实生效 |
| **本地 `pre-commit`** | ~3–8s（缺 Web 与 `tooling/`） | **< 3s**（双栈 + `tooling/` 全覆盖） |
| **本地 `task verify-push` 中位耗时** | ~200–320s（中位 531 文件 + 77s 静态税） | **< 45s**（中位 <100 文件 + <5s 静态税） |
| **本地 `task pit` 全量耗时** | 287s（全串行） | **< 45s**（并行安全审计后） |
| **PR 权威快速门 CI (`ci.yml`) p50** | ~8–14 min | **≤ 3–4 min** |
| **系统 E2E (`task test-system`)** | 6.5–18.7 min（39 specs） | **< 2 min**（8–12 高杠杆旅程） |
| **自定义治理代码维护面** | ~29,000 LOC（部分零类型检查） | **~12,000–15,000 LOC**（100% 类型检查 + 零闲置白名单） |
| **护栏完备度** | 14 项 P0/P1 活雷 + 7 天深度层盲区 | **0 静默失效，主干实时兜底，双栈 Patch 90% 硬门** |

---

## 5. 反模式克制边界（明确不做）

- 不引入 Nx / Bazel / Pants 或 Turborepo 远程缓存服务（双生态 1+1 应用收益为负，且跨提交测试缓存违背 fail-closed 证据原则）。
- 不启用 GitHub Merge Queue、多角色人工审批流、自托管 PR-Agent 或恢复 Windows CI（与个人维护者 + macOS/Linux 定位不符）。
- 不恢复全仓常态化 Mutation Testing（以 Hypothesis 量化属性测试 + Track 1/Track 2 对偶核验替代）。
- 不引入 Kubernetes / Terraform / 多环境云端 Staging 集群。

---

## 6. 与 `local-173` 主线的同步交付映射

| 执行单元 | 阶段定位 | 工程底座与 DevOps 交付内容 |
|---|---|---|
| **[local-179](../evidence/734-local-handoff/local-tickets/local-179.md)** | **Phase 0（前置 Frontier）** | 14 项 P0/P1 活雷清零：拆分 `interactive.py` 修 Codex 崩溃与绕过、闭合 #538 `main` 7 天盲区与 `cancel-in-progress`、`release.yml` 单源调 `artifact_gate` 修 `./` tar Bug、修 `docker-compose` `ditto-job` 与 Dockerfile 基座缓存、落地无 SaaS 本地权威覆盖率/Patch 90% 门、修 `TID251`/`extraPaths`/`--snapshot`/`*.type-test.ts`/`tooling/` 35 错、CI 按 workspace 装工具链与浅克隆加速、双栈 Biome Hook、统一 `Chevy7/ditto` 与 Renovate 补全 |
| **[local-174](../evidence/734-local-handoff/local-tickets/local-174.md)** | **Phase 1A** | 随原型剧院拆除同步退役幽灵 `turbo.json`、`web-prototype` 车道与旧 page-contract lease；将 `audit:tokens:contrast` 与 `build:tokens:check` 正式接入 `web-static` |
| **[local-175](../evidence/734-local-handoff/local-tickets/local-175.md)** | **Phase 1B** | 随旧 4 层删除同步清零 `.importlinter` 与 `check_architecture_smells.py` 过期白名单 + 补零闲置硬校验与 `apps/backend` 全覆；拆分重型 `conftest.py`（中位选测 <100 文件）；并行化 PIT 套件至 <45s；新增 `QueryClock` Hypothesis 未来哨兵属性测试；迁移 6 个误置单测并移除 Windows `gc.collect()` |
| **[local-176](../evidence/734-local-handoff/local-tickets/local-176.md)** | **Phase 2** | 新增 Track 1 vs Track 2 回测等价性 Hypothesis Oracle；下沉 16 个纯回测 Playwright 变体至 ASGI 集成测试；扩展 `task contract-conformance`（Schemathesis 全量只读/422 路由 + `test_validation_error_compatibility`） |
| **[local-177](../evidence/734-local-handoff/local-tickets/local-177.md)** | **Phase 3** | 新增 Manual/Paper 账本守恒与冲正幂等 Hypothesis 属性测试；精炼 15 路由 8–12 条 Playwright E2E（100% Axe + macOS WebKit 烟测）；13 个 Python workspace 包迁至 `uv_build`；重校 CI 为 4–6 均衡分片并自动化周度刷新 `shard_durations.json` |
| **[local-180](../evidence/734-local-handoff/local-tickets/local-180.md)** | **Phase 5（原生极速跃迁）** | 升级 TypeScript 7.0 (`tsgo`)、影子验证并切换 Astral `ty` 1.0、以 `tach`（Rust）收束模块边界并瘦身 `check_architecture_smells.py` 至 <300 行、容器支持 `linux/arm64` |
