# 仓库文件地图

根级每个文件与目录的作用、机器引用和处置边界。面向维护者；外部读者看 [README](../../README.md) 的简表。
基线为 2026-12 Phase 3 收官（[ADR 0021](../adr/0021-lean-two-tier-data-lake-and-quant-platform-simplification.md)、`local-177` Batch 3D：12 包迁移 `uv_build`、CI 重校 6 分片、清理 `scripts/acceptance/` 与 `scripts/evidence/`）后的实盘状态。

引用以机制（配置键、函数、task 名）描述，不绑定行号；行号随代码漂移，机制相对稳定。

## 根级单文件

| 文件 | 作用 | 机器引用 |
|---|---|---|
| `AGENTS.md` | 仓库级 agent 指南：事实入口、关键不变量、授权边界 | hook `_is_harness` 保护；每周 lychee 链接扫描 |
| `CONTEXT.md` | 唯一领域词汇表：`QueryClock`、Data Lake v2、5 积木 `StrategySpec`、单事件账本、`1R`、四腿执行 Alpha 与 Brinson 术语 | 人工与 agent 领域权威参考 |
| `README.md` | 项目门面：定位、仓库地图、快速开始 | 每周 lychee 链接扫描 |
| `CHANGELOG.md` | 版本变更记录（发布历史） | GitHub 门面惯例，无机器引用 |
| `SECURITY.md` | 安全策略与 agent 会话边界 | GitHub 门面惯例，无机器引用 |
| `LICENSE` | 许可证 | 法律必需 |
| `Taskfile.yml` | 唯一跨栈任务 DAG；所有 `task` 入口 | CI workflows 全量调用；hook `_is_harness` |
| `pyproject.toml` | uv workspace 根（12 个 Python 包，`uv_build>=0.12.7,<0.13`，`requires-python = ">=3.13,<3.14"`）+ Ruff/basedpyright/pytest 全家配置 | `task type/lint/test`；`tooling/release/tests/test_repository_policy.py` |
| `uv.lock` | Python 环境锁（uv） | `task python-install --locked`；Dockerfile 构建输入 |
| `bun.lock` | Web 依赖唯一锁文件 | `task bun-install --frozen-lockfile`；repository_policy Bun-only 断言 |
| `bunfig.toml` | Bun 安装策略（isolated linker、禁 hoist、registry） | validate `_validate_structured_configs`；release 策略测试 |
| `package.json` | Bun workspace manifest，`packageManager` 钉死 Bun 版本 | `.github/actions/setup-bun` 解析 packageManager；release 版本比对 |
| `.github/codecov.yml` | 覆盖率忽略规则同源配置（权威 4 红线门禁由本地 `tooling/quality/coverage_gate.py` 执行，Codecov 上传为可选展示） | `tooling/quality/coverage_gate.py`；`tooling/release/tests/test_codecov_policy.py` |
| `pyright.tests.json` | 测试代码独立 basedpyright 配置（basic 模式 + 字面量 `include` + `extraPaths`） | `scripts/type.py` 显式调用；`tooling/quality/tests/test_type_gate_coverage.py` |
| `.importlinter` | import-linter 架构契约：依赖边界的机器权威 | `task lint-imports`（import-linter 默认读根路径） |
| `.pre-commit-config.yaml` | pre-commit 钩子：ruff、gitleaks、conventional commits、pre-push | `task pre-commit-install/run/update` |
| `.gitleaks.toml` | gitleaks 配置（extend 默认规则集） | security workflow 单版本容器扫描；pre-commit gitleaks hook |
| `.gitleaksignore` | 已审计误报指纹（commit:path:rule:line 精确到行） | security workflow 扫描必须全过；策略测试禁止宽泛排除 |
| `.knowledge-policy.toml` | 机器输入位置哨兵 | `task harness-validate`（`tooling/agent_harness/validate`） |
| `.redocly.yaml` | OpenAPI lint 配置 | `task contract-static`；integrator lease 单写路径 |
| `.ignore` | ripgrep/fd 检索排除：历史材料对人开放、对 agent 检索隐藏 | 检索工具行为，无门禁 |
| `.gitattributes` | 生成物标记：eol=lf + linguist-generated（契约、schema 等） | 契约配置测试；hook `_ROOT_GATE_PATHS` |
| `.gitignore` | 忽略规则总表 | git 本身 |
| `.dockerignore` | docker build context 过滤 | `tooling/release/artifact_gate.py`（context: `.`） |
| `.node-version` / `.python-version` / `.task-version` | Node、Python、go-task 精确版本钉死 | setup-bun/setup-toolchain composite actions；`toolchain.py`；renovate |

### `pyright.tests.json` 为何保留独立文件

源码检查用 `pyproject.toml` 的 `[tool.basedpyright]`（standard 模式 + `packages/**/src` strict），并通过 `ignore` 在 IDE 中抑制 tests 诊断；测试检查用本文件（basic 模式 + 字面量测试目录 `include` + `extraPaths`）由 `scripts/type.py` 显式驱动，并由 `test_type_gate_coverage.py` 守卫与磁盘测试树完全一致。两套 profile 与 IDE 抑制语义依赖“一个 pyright 项目只有一个配置文件”的机制，故保留独立命名。

## 根级目录

| 目录 | 作用 | 关键引用 |
|---|---|---|
| `.agents/` | 宿主无关 skill 唯一编辑源：`skills/ditto-pit-safety/` + `skills/registry.toml` | validator `SKILL_REGISTRY`；Codex/ZCode 直读；CI `skill-validation` |
| `.codex/` | Codex 宿主薄适配：hooks 接共享 `tooling/agent_harness/interactive.py --host codex` | validator `_validate_host_configs` |
| `.zcode/` | ZCode 宿主薄适配：hooks 嵌套 `hooks.events` 且要求 `enabled: true` | validator `_validate_host_configs` |
| `packages/` | **11 个**能力包（`kernel` 零依赖核心 → `platform`/`data`/`features`/`analysis`/`strategy`/`portfolio`/`risk`/`execution`/`backtest` → `application` 编排），统一采用 `uv_build` 构建，各含 `AGENTS.md` | `.importlinter` 契约；pytest testpaths；`test_repository_policy.py` |
| `apps/` | `backend`（第 12 个 Python workspace 包，唯一 Python composition root，FastAPI/CLI/Jobs，`uv_build` 构建）与 `web`（React/TypeScript/Bun SPA，16 条权威产品路由，Graphite G 令牌体系） | Taskfile、release workflow、`audit:routes` |
| `contracts/` | 跨栈契约：`openapi/v1.json` 快照、`approved-breaks.yaml`、`cohorts/` 兼容策略 | `task check-contract`；Web 构建内嵌 policy |
| `tooling/` | 内部工具包：`agent_harness` / `contracts` / `dev` / `quality`（含 `coverage_gate.py`、`test_shards.py`、`shard_durations_refresh.py`、`shadow/`）/ `release` | Taskfile 全量；CI 各 job |
| `scripts/` | 任务图辅助脚本（`type.py`、`test.py`、`analyze_slow_tests.py`、`architecture/`）、运维脚本（`ops/`、`start-prefect-*.sh`）与手动基准（`benchmarks/`） | 见下节 |
| `config/` | 运行时配置：`default/` DQ 规则与环境 `.env` 域文件 | platform config loader `config/{environment}/*.env` |
| `deploy/` | `docker/`（Debian 13 distroless + 离线 `uv_build` 阶段 2）/ `observability/` / `agent-sandbox/` 部署材料 | `artifact_gate.py`；release workflow |
| `tests/` | 精炼后的根级 Playwright 全栈系统 E2E（11 条旅程 + 6 个隔离夹具，100% 覆盖 16 权威路由与 Dark/Light `@axe-core/playwright`，含 macOS WebKit 烟测） | `task test-system`（`tooling/dev/system_tests.py`） |
| `typings/` | 第三方 pyright stub（annotationlib、dishka、opentelemetry） | pyproject `stubPath` |
| `artifacts/` | tracked 历史验收证据（r2/r3/rc1 报告），不可当死数据删除 | gitleaks 指纹；pre-commit 排除 |
| `docs/` | 文档域：`architecture` / `adr` / `design` / `engineering` / `agents` / `evidence` / `plans` + `archive` 历史区 | `.ignore` 隐藏 archive；每周 lychee |
| `.github/` | workflows（`ci.yml` 6 分片、`deep-ci.yml`、`security.yml`、`release.yml`、`notify.yml`、`toolchain-shadow.yml`、`shard-durations-refresh.yml`）、composite actions、CODEOWNERS、renovate、codecov.yml | `uses: ./.github/actions/...`；`test_repository_policy.py` |

## `scripts/` 内的活跃与辅助工具

- `scripts/analyze_slow_tests.py`、`scripts/type.py`、`scripts/test.py`、`scripts/architecture/`：Taskfile 活跃引用，纳入 `[tool.basedpyright].include`，保留。
- `scripts/ops/`、`scripts/start-prefect-server.sh`、`scripts/start-prefect-worker.sh`：本地运维与 Prefect 辅助脚本，保留。
- `scripts/benchmarks/`：手动性能基准入口，无 Taskfile/CI 自动执行；仅在需要实测时使用。

## 本地运行时目录（gitignored，不进仓库）

| 目录/文件 | 再生方式 | 处置 |
|---|---|---|
| `htmlcov/`、`coverage.*`、`.coverage` | `task test -- --cov` | 可随时删；`task clean` 覆盖 |
| `.pytest_cache/`、`.ruff_cache/`、`.import_linter_cache/`、`.hypothesis/` | 对应工具任意运行 | 可随时删 |
| `build/`、`dist/` | test-shards / shard-durations-refresh / release 排练 | 可随时删；`task clean` 覆盖 `build/` |
| `.cache/` | dev supervisor / system tests / 工具链缓存 | 无运行中服务时可删 |
| `logs/` | 后端日志默认目录 | 可删（空态） |
| `.tmp/` | 本地临时工作区 | 删除前甄别个人 scratch |
| `.pixi/` | 无（工具链已统一 uv） | 已退役；忽略规则保留防旧 worktree 残留进 untracked |
| `data/` | 行情 Parquet 可重拉；**`state/` 与 `state/attachments/` 不可再生** | **不可随手删**：含账本 SQLite、本地盘面快照与签名密钥 |
| `node_modules/`、`.venv/` | `task bun-install` / `task python-install` | 可再生，重装耗时 |

## 已退役记录

- **`setuptools` / `wheel` 构建后端（2026-12，local-177 Batch 3D）**：全部 12 个 Python workspace 包统一迁至 Astral 原生 `uv_build>=0.12.7,<0.13` 与 `requires-python = ">=3.13,<3.14"`，Docker 阶段 2 非编辑轮包构建实现零外部 PEP 517 引导与纯离线构建。
- **`scripts/acceptance/` 与 `scripts/evidence/`（2026-12，local-177 Batch 3D）**：删除 7 个零引用验收脚本与 12 个无引用历史旧层脚本；仍被活测试消费的 6 个测试夹具迁入 `packages/application/tests/_fixtures/` 与 `apps/backend/tests/fixtures/`，同步移除 `pyproject.toml` 与 `ty.shadow.toml` 中的过时排除项。
- **`packages/agent` 与旧并行策略/手工/原型栈（2026-12，ADR 0021 Phase 1–3）**：移除 `packages/agent`、`apps/web/prototype/`、Page-Contract JSON 剧院、`turbo.json`、`ag-grid`/`@radix-ui/react-dialog`/`recharts`、旧 6 套策略抽象与平行 `trade_intents`/`execution_fills` 栈。
- **Claude Code 宿主（2026-09）**：`.claude/`、根与全部包级 `CLAUDE.md` wrapper 与镜像校验移除；宿主集合收敛为 Codex + ZCode，`.agents/skills` 成为唯一技能源。
- **Pixi（2026-09，#97 决议统一 uv）**：工具链已全面统一为 `uv` + `bun` + `Taskfile.yml`。
