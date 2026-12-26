# 仓库文件地图

根级每个文件与目录的作用、机器引用和处置边界。面向维护者；外部读者看 [README](../../README.md) 的简表。
基线为 2026-12 工程收口（[ADR 0022](../adr/0022-engineering-sealoff-single-package-pnpm-and-embedded-scheduler.md) / [ADR 0023](../adr/0023-delivery-reliability-closure-and-merge-freeze-retirement.md)：单包原生 `tach`、Node 24 + pnpm 10、嵌入式调度、AI Agent 极速闭环与服务端 Ruleset / Harness 防线补齐；原 `tooling/ ≤ 15K LOC` 硬行号红线已按 ADR 0023 正式废除）后的实盘状态。

引用以机制（配置键、函数、task 名）描述，不绑定行号；行号随代码漂移，机制相对稳定。

## 根级单文件

| 文件 | 作用 | 机器引用 |
|---|---|---|
| `AGENTS.md` | 仓库级 agent 指南：事实入口、关键不变量、授权边界 | 归入 `skills` 范围触发 `task harness-validate` / CI `skill-validation`；每周 lychee 链接扫描 |
| `CONTEXT.md` | 唯一领域词汇表：`QueryClock`、Data Lake v2、5 积木 `StrategySpec`、单事件账本、`1R`、四腿执行 Alpha 与 Brinson 术语 | 人工与 agent 领域权威参考 |
| `README.md` | 项目门面：定位、仓库地图、快速开始 | 每周 lychee 链接扫描 |
| `CHANGELOG.md` | 版本变更记录（发布历史） | GitHub 门面惯例，无机器引用 |
| `SECURITY.md` | 安全策略与 agent 会话边界 | GitHub 门面惯例，无机器引用 |
| `NOTICE` | 第三方开源归属声明（TradingView Lightweight Charts™ Apache 2.0） | Web 设置页归属引用 |
| `LICENSE` | 许可证 | 法律必需 |
| `conftest.py` | 仓库根 pytest 层级钩子入口（注册 `tooling/quality/pytest_layering.py`） | 全仓/分片 pytest 收集；`impact_scope.py` |
| `osv-scanner.toml` | OSV 锁文件已知漏洞限时豁免配置（过期或闲置均 fail-closed） | `security-quick.yml` `osv` 作业 |
| `.trivyignore` | 容器镜像 Trivy 限时漏洞豁免清单（每条须附未过期 `# exp: YYYY-MM-DD`） | `tooling/release/artifact_gate.py` |
| `Taskfile.yml` | 唯一跨栈任务 DAG；所有 `task` 入口 | CI workflows 全量调用；hook `_is_harness` |
| `pyproject.toml` | 单包 Python 工程根（`name = "ditto"`，`hatchling` 装配 12 个逻辑能力目录，`requires-python = ">=3.13,<3.14"`，锁 `Linux x86_64` + `Linux ARM64 (aarch64)` + `macOS ARM64`）+ Ruff / Astral `ty` / pytest 全家配置 | `task type/lint/test`；`tooling/release/tests/test_repository_policy.py` |
| `mise.toml` | 本地多工具声明式版本清单（与 `.python-version`/`.node-version`/`.task-version`/`package.json` 及 `uv` 范围对齐，供 `mise install` 一键拉齐） | hook `_ROOT_GATE_PATHS`；Renovate `mise` manager |
| `uv.lock` | Python 环境锁（uv） | `task python-install --locked`；Dockerfile 构建输入 |
| `pnpm-lock.yaml` | Web 依赖唯一锁文件 | `task web-install`；`test_validation.py` pnpm-only 断言 |
| `pnpm-workspace.yaml` | pnpm 10 workspace 与安全安装策略（`onlyBuiltDependencies: []`、严格隔离） | `pnpm install --frozen-lockfile`；`test_repository_policy.py` |
| `package.json` | 根 JS manifest，`packageManager` 钉死 pnpm 10 版本 | `.github/actions/setup-toolchain` 解析 `packageManager`；`toolchain.py` 版本比对 |
| `.github/codecov.yml` | 覆盖率忽略规则同源配置（权威 4 红线门禁由本地 `tooling/quality/coverage_gate.py` 执行；Codecov SaaS 上传已退役） | `tooling/quality/coverage_gate.py`；`tooling/release/tests/test_codecov_policy.py` |
| `ty.tests.toml` | 测试代码独立 Astral `ty` 配置（19 个字面测试目录 `include` + `extra-paths`，零 baseline） | `scripts/type.py` 与 `.pre-commit-config.yaml`；`tooling/quality/tests/test_type_gate_coverage.py` |
| `tach.toml` | Rust `tach` 架构契约（171 模块 + 24 条 `[[interfaces]]`、`exact = true`、跨包 `_private` 封装）：依赖边界的机器权威 | `task tach-check`（`tooling/quality/tach_check.py`） |
| `.pre-commit-config.yaml` | pre-commit 钩子：ruff、`ty`（src/tests）、biome、gitleaks、conventional commits、pre-push（外部钩子全部钉死 40 位 commit SHA） | `task pre-commit-install/run/update` |
| `.gitleaks.toml` | gitleaks 配置（extend 默认规则集） | security workflow 单版本容器扫描；pre-commit gitleaks hook |
| `.gitleaksignore` | 已审计误报指纹（commit:path:rule:line 精确到行） | security workflow 扫描必须全过；策略测试禁止宽泛排除 |
| `.knowledge-policy.toml` | 机器输入位置哨兵 | `task harness-validate`（`tooling/agent_harness/validate`） |
| `.redocly.yaml` | OpenAPI lint 配置 | `task contract-static`；integrator lease 单写路径 |
| `.ignore` | ripgrep/fd 检索排除：历史材料对人开放、对 agent 检索隐藏 | 检索工具行为，无门禁 |
| `.gitattributes` | 生成物标记：eol=lf + linguist-generated（契约、schema 等） | 契约配置测试；hook `_ROOT_GATE_PATHS` |
| `.gitignore` | 忽略规则总表 | git 本身 |
| `.dockerignore` | docker build context 过滤 | `tooling/release/artifact_gate.py`（context: `.`） |
| `.node-version` / `.python-version` / `.task-version` | Node 24、Python、go-task 精确版本钉死 | `setup-toolchain` composite action；`toolchain.py`；renovate |

### `ty.tests.toml` 为何保留独立文件

生产源码检查用 `pyproject.toml` 的 `[tool.ty]`（含 `unused-ignore-comment = "error"`、`blanket-ignore-comment = "error"` 与 `packages/*/src/**` 严格覆盖）；测试检查用本文件（19 个字面测试目录 `include` + `extra-paths`，同样启用 `unused-ignore-comment = "error"` / `blanket-ignore-comment = "error"`）由 `scripts/type.py` 与 `pre-commit` 显式经 `--config-file ty.tests.toml` 驱动，并由 `test_type_gate_coverage.py` 守卫与磁盘测试树完全一致且零 baseline。

## 根级目录

| 目录 | 作用 | 关键引用 |
|---|---|---|
| `.agents/` | 宿主无关 skill 唯一编辑源：`skills/{ditto-pit-safety,ditto-contract-pipeline,ditto-data-lake}/` + `skills/registry.toml` | validator `SKILL_REGISTRY`；Codex/ZCode/Antigravity 直读；CI `skill-validation` |
| `.codex/` | Codex 宿主薄适配：hooks 接共享 `tooling/agent_harness/interactive.py --host codex` | validator `_validate_host_configs` |
| `.zcode/` | ZCode 宿主薄适配：hooks 嵌套 `hooks.events` 且要求 `enabled: true` | validator `_validate_host_configs` |
| `packages/` | **11 个**逻辑能力目录（`kernel` 零依赖核心 → `platform`/`data`/`features`/`analysis`/`strategy`/`portfolio`/`risk`/`execution`/`backtest` → `application` 编排），由根 `pyproject.toml`（`hatchling`）统一装配，各含 `AGENTS.md` | `tach.toml` 契约；pytest testpaths；`test_repository_policy.py` |
| `apps/` | `backend`（第 12 个 Python 逻辑能力目录，唯一 Python composition root，FastAPI/CLI/Jobs）与 `web`（React/TypeScript 7.0/Node 24 + pnpm 10 SPA，Workstation V15 银雾/纯炭 OKLCH 令牌体系，17 条权威产品路由） | Taskfile、release workflow、`audit:routes` |
| `contracts/` | 跨栈契约：`openapi/v1.json` 唯一权威快照（单提交 `apiContractSha256` 精确身份匹配） | `task check-contract`；Web 构建内嵌单提交身份 |
| `tooling/` | 内部工具包（**`local-228` `Z6` 起功能冻结，仅做 bugfix 与既有门禁维护**）：`agent_harness`（含 `policy.py`、`impact_scope.py`、`full_check.py`、`runner.py`、`shadow_receipt.py`）/ `ci`（含 `attempt_artifacts.py`、`ci.py`、`macos_platform_proof.py`、`main_evidence.py`、`platform_smoke_diagnosis.py`、`playwright_linux_deps.py`、`system_e2e_groups.py`）/ `contracts` / `dev`（含 `supervisor.py`、`system_tests.py`、`platform_smoke.py`、`verify_macos.py`）/ `quality`（含 `tach_check.py`、零历史白名单棘轮 `package_hygiene.py`、`frontend_gates.mjs`、`concurrency_budget.py`、`coverage_gate.py`、`platform_manifest.py`、`test_shards.py`、`shard_durations_refresh.py`）/ `release` | Taskfile 全量；CI 各 job |
| `scripts/` | 任务图辅助脚本（`type.py`、`test.py`、`analyze_slow_tests.py`、`architecture/`）与本地轨迹 Eval（`evals/`） | 见下节 |
| `config/` | 运行时配置：`default/` DQ 规则与环境 `.env` 域文件 | platform config loader `config/{environment}/*.env` |
| `deploy/` | `docker/`（单镜像双架构 `linux/amd64` + `linux/arm64` Debian 13 distroless，内嵌静态 Web + FastAPI + 嵌入式 APScheduler，单服务 `docker-compose.yml`）与 `macos/`（原生 `launchd` plist 模板与常驻指南） | `artifact_gate.py`；release workflow |
| `tests/` | 精炼后的根级 Playwright 全栈系统 E2E（9 条隔离车道，CI 经 `system_e2e_groups.py` 拆为 `primary` / `decision-factors` / `visual-backtest` / `markets-perf` 4 组并行并由 `system-e2e-verify` fail-closed 核验，100% 覆盖 17 权威路由与银雾/纯炭 `@axe-core/playwright`，含 macOS WebKit 烟测） | `task test-system`（`tooling/dev/system_tests.py`） |
| `docs/` | 精炼后的 11 个单一职责文档域：`tasks`（活跃任务台账）/ `architecture` / `adr` / `runbooks` / `engineering` / `agents` / `design` / `plans` / `evidence` / `research` + `data/coverage-contract.yaml`（历史废旧文档与根 `artifacts/` 已于 2026-12-19 退出工作树） | `task harness-validate`；每周 lychee |
| `.github/` | workflows（`ci.yml` 6 后端分片 + 并行 `golden-snapshot` + 3 前端分片 `web-shards`、`deep-ci.yml` 4 组并行 `system-e2e` + `system-e2e-verify` + 独立并行 `backend-capacity`、`platform-macos.yml` 独立可复用 macOS 平台验证、`security-quick.yml`、`security.yml`、`release.yml`、`notify.yml`、`shard-durations-refresh.yml`）、`codeql/codeql-config.yml`、composite actions（`setup-toolchain`、`expose-gha-cache`、`verify-macos-platform`）、CODEOWNERS、renovate、codecov.yml | `uses: ./.github/actions/...`；`test_repository_policy.py` |

## `scripts/` 内的活跃与辅助工具

- `scripts/analyze_slow_tests.py`、`scripts/type.py`、`scripts/test.py`、`scripts/architecture/`：Taskfile 活跃引用，纳入 `[tool.ty.src].include`，保留。
- `scripts/evals/`：6 条真实历史任务本地轨迹级 Agent Eval 回归集（非阻断、不入 CI，仅本地按需运行）。

## 本地运行时目录（gitignored，不进仓库）

| 目录/文件 | 再生方式 | 处置 |
|---|---|---|
| `htmlcov/`、`coverage.*`、`.coverage` | `task test -- --cov` | 可随时删；`task clean` 覆盖 |
| `.pytest_cache/`、`.ruff_cache/`、`.tach/`、`.hypothesis/` | 对应工具任意运行 | 可随时删 |
| `build/`、`dist/` | test-shards / shard-durations-refresh / release 排练 | 可随时删；`task clean` 覆盖 `build/` |
| `.cache/` | dev supervisor / system tests / 工具链缓存 / `ditto-agent-harness/`（影响图缓存、遥测与 V5 只读影子收据） | 无运行中服务时可删 |
| `apps/web/.vitest-reports/`、`apps/web/.vitest-manifests/` | `pnpm --dir apps/web run test:coverage:shard` 与 `verify-web-shards.mjs` | 可随时删 |
| `logs/` | 后端日志默认目录 | 可删（空态） |
| `.tmp/` | 本地临时工作区 | 删除前甄别个人 scratch |
| `.pixi/` | 无（工具链已统一 uv） | 已退役；忽略规则保留防旧 worktree 残留进 untracked |
| `data/` | `lake/` 与 `catalog/` 可重拉重建；`runtime/` 停服可删；**`workstation/`（含 `attachments/`）与 `reference/` 为 RPO=0 不可再生** | **不可随手删**：详见 [ADR 0024](../adr/0024-five-domain-storage-layout-three-sqlite-and-metadata-retirement.md) |
| `node_modules/`、`.venv/` | `task web-install` / `task python-install` | 可再生，重装耗时 |

## 已退役记录

- **跟跑前终审闭环与深水区包袱清零（2026-12-26，`local-232` `F1–F3` + `local-231` `S2`）**：`F1`（PR #166 `8641f4811`）闭合 `PRE_OPEN` T+1 可卖股数、`D+1` 分笔与批量试算现金同步、Day-0 红利税基校验与未核实告警、风险 URL 与跨时钟草稿隔离；`F2`（PR #167 `b120ea5ab`）闭合因子三轴 `regime_rule_v1` 词表、`K/E` 比例、首月/动态顶部分组收益单源化、`G1` 残月排除与 ETF 零滞后同日净值；`F3`（PR #168 `040062d10`）拆除 `purge-legacy-backtest-runs` / `purge_legacy_runs`、删除 Barrel 遮蔽的 `ditto_strategy/alpha/builtins`（13 文件）、`StrategyTemplate`、3 个死适配/薄转发模块、空壳 `scripts/benchmarks/` 及前端前 `/api/v1/` MSW 死 Mock，正名 `quant-canvas-primitives.ts`，擦净 `"Markets v2"` 旧文档字符串，同步 `workstation v9` 文档并核销 `local-231` / `local-232`。

- **Post-`Z6` 终审余项 `S1` 与模糊命名分词封口（2026-12-26，`local-231`，PR #157 `539480de1` + PR #159 `9508c5967`）**：闭合隔离内存 Track 2 回测 `PRE_OPEN`/自定义 `cost_config` 漏口（复用 `resolve_backtest_clock_cutoff` 并透传 `request.cost_config`）与 ETF 轮动全字段 `QueryClock` 入口门控（按 `nav_as_of_date` 精确绑定 `unit_nav` 并遵守 `share_available_date`）；移除已完成 `Z4`/`Z5` 切版使命的 `ledger_event.ticker` 原地重建钩子与 `reference.instrument.par_value` 动态补列钩子及缺列查询兜底；删除 16 个二阶孤立 Python 模块（`evaluation/evaluator/*`、`factor_signal_spec.py`、`eod_coordinator.py`、`eod_failure.py`、`signal_package_models.py`、`contracts/execution.py`、`portfolio/construction.py`、`contracts/dataset_inputs.py`、`services/market_status.py`、`ticker_format.py`、`ditto_risk/analytics.py`、`ditto_backtest/participation.py`、`alpha/production_guard.py`）与唯一调用旧风险分析的 `scripts/benchmarks/portfolio_risk.py` 及 10 个孤立单测，同步修剪 `tach.toml`；PR #159 正名剩余 7 个 `_helpers / _utils / _common` 模块并在 `package_hygiene.py` 落地 `[_-]+` 分词级零容忍门禁（剩余 `S2` 4 文件随 `local-232` `F3` PR #168 `040062d10` 合入核销）。

- **Pre-`v0.1.0` 零兼容历史包袱全量清剿、深模块接缝纯化与五大质量门棘轮归零（2026-12-25，`local-228` `Z1 → Z6`，PR #139–#140、#150、#153、#155）**：删除 50+ 运行期不可达生产死文件（旧回放证明、旧 `broker` 网关录制层、无入口脚本、前端旧 DAG 描述/旧三套 Layout/零消费原语）与 15 个真空目录（`Z1`）；退役三套已完成离线迁移机（`migrate-data-architecture`、`migrate-lake-schema`、`migrate-storage-v2`）并将三套 SQLite 压平为无版本号后缀的单步 `STRICT` 基线 `workstation_schema.sql`（`v8` 52 表）/`reference_schema.sql`（`v3` 7 表，含 `instrument.par_value`）/`catalog_schema.sql`（`v2` 6 表）（`Z2`）；拔除 `LegacyCompatDatabase`（`_legacy_pre219_compat.sqlite`）及其维系的 `broker_events`、v1 `derived_*` 因子预物化（`factor-materialize`）、只写不读 `SQLiteDataLineage`（`verify-publications`）与旧 v1 `StrategyCatalogService`/`BacktestRuntimeBuilder`，将异步 `/api/v1/backtests/runs` 单轨合流至 5 积木 `StrategySpec` Track 2 内核并退役 `/api/v1/backtests/historical-coverage`（`Z3`）；退役 `contracts/cohorts/*` 多队列兼容策略、`approved-breaks.yaml`、`/api/v1/markets/watchlist/import-legacy`、前端 `/settings` 跳转路由、`DITTO_TRADING_SQLITE_PATH`、`allow_experimental_data`/`historical_reconstruction`、路由层 `unit_normalization.py`、前端 `legacyFastApiIssues`/`@tanstack/react-table/legacy`、Jinja2 告警分支与 `jinja2` 生产依赖，落地单提交 `apiContractSha256` 精确匹配与非 Tushare `ts_code` 封禁门禁（`Z4`）；落地消费者拥有的 `BacktestMarketPort` 与 `ditto_kernel.LoggerPort`（切断 `ditto_backtest -> ditto_data`/裸 `loguru`），宏观四象限与 ETF 轮动纯计算下沉至 `ditto_features.market_context`，统一 `ETFCategory` 与 `TradeTagTaxonomy`（`Z5`）；全站 Web 取数 100% 收敛至 `queryOptions()` 工厂并加 `frontend_gates.mjs` 硬门禁，拆解 `ChartCockpit` 与 `features/portfolio` 四子域，正名剩余 21 个 `helpers/utils/common` 模块并将 `package_hygiene.py` 全部 5 项历史白名单棘轮永久清零，冻结 `tooling/` 功能边界（`Z6`）。

- **全栈验证、双层 CI 提效与完整性/macOS 调度收口（2026-12-25，`local-229` `V0 → V5` & `local-230` `B1 → B4`，PR #141–#149、#151–#152）**：退役前端单一全局测试初始化文件 `apps/web/src/test/setup.ts`（拆为 `setup-base.ts` / `setup-dom.ts` `asyncUtilTimeout=2500ms` 与受 `dependency-cruiser` 边界保护的按需 `setup-msw.ts`，纯逻辑单测分流至 `unit-node` 并接入 3 分片原生 V8 合并与 `summarize-web-shard-failures.mjs` 失败直出摘要）；将原串行于 `deep-ci.yml` `system-e2e` 末尾的 `backend-capacity` 与串行于 `backend-tests` 末尾的 `golden-snapshot` 分别拆回独立并行作业，并将 `system-e2e` 拆为 4 组并行 + `system-e2e-verify`（三套分片矩阵统一经 `attempt_artifacts.py` 实现 `-a<run_attempt>` 确定性隔离）；新增 `platform_manifest.py` 四项平台清单单源 + 本地 `verify_macos.py`（`task verify-macos`）+ 远端 `platform-macos.yml`/`macos_platform_proof.py`（`release.yml` 同精确 `GITHUB_SHA` 平台硬证明、取消普通 `main` push 默认托管 Mac 排队并统一 `platform_smoke_diagnosis.py`）、`playwright_linux_deps.py` 缓存校验、`.github/codeql/codeql-config.yml`、`concurrency_budget.py` + 三阶段 `full_check.py`、v3 内容与引用校验影响图缓存（含 macOS APFS 大小写别名归一化）与全成本净收益校准的只读影子收据观察器 `shadow_receipt.py`。

- **AI Agent 极速闭环与工程封板（2026-12-15，ADR 0022 / `local-186` Batch 5；硬行号红线后由 ADR 0023 修订废除）**：拆分包级重型 `conftest.py` 与高扇入测试、释放可并行 PIT 套件并补齐 `portfolio`/`analysis`/`risk`/`features` Hypothesis 属性测试；`runner.py`/`interactive.py` 升级结构化失败摘要（含 `--format json`）与纯本地 JSONL 遥测；统一 `.zcode/config.json` 与 `.codex/hooks.json`；`validate.py` 增加文档链接/锚点与 `policy.py` 路径保活校验；沉淀 `ditto-contract-pipeline` 与 `ditto-data-lake-v2` 2 项按需 Skill；落地 `scripts/evals/` 6 条真实历史任务本地轨迹级 Eval；退役被 `ditto serve --web-dist` 与 Batch 4 取代的 `tooling/dev/workstation_web.py` 和 `tooling/quality/slow_test_gate.py`（`parse_junit` 收敛至 `tooling/quality/test_shards.py`，诊断辅助归位 `scripts/analyze_slow_tests.py`）。随后 ADR 0023 正式废除 `tooling/ ≤ 15K LOC` 硬卡线，完整回补 11 处 PreToolUse 绕过防御与独立清晰回归测试。

- **双端同构交付与 CI 精准分层（2026-12-15，ADR 0022 / `local-185` Batch 4）**：新增单进程 `ditto serve` 与可选 `DITTO_WEB_DIST_DIR` 同源静态 Web 托管、macOS `launchd` 模板与根 `mise.toml`；容器收口为双架构 `linux/amd64` + `linux/arm64` 单镜像（`ghcr.io/chevy7/ditto`）与单服务 Compose；移除死子命令（`ditto init dq`、`ditto ops factor-ic`）、`[tool.commitizen]`、Taskfile Windows 死分支、Codecov 上传与 `id-token: write`、独立 `backend-capacity` job（并入 `deep-ci.yml` `system-e2e`）、`ci.yml` 冗余 `web-dist-*` 上传与非阻断 `slow_test_gate --report`；拆分无写权限 `security-quick.yml` 并将 `.pre-commit-config.yaml` 外部钩子全面钉死 40 位 commit SHA。

- **双栈工具链统一（2026-12-14，ADR 0022 / `local-183` Batch 2）**：移除全部 12 份嵌套子包 `pyproject.toml` 改为单根 `pyproject.toml`（`hatchling`）+ 原生 `tach`（退役 `.tach/stage-*` 硬链接暂存与 `module_graph.py` 重复影响图）；全面退出 Bun（删除 `bun.lock`、`bunfig.toml`、`.github/actions/setup-bun/` 与 5 份双运行时/覆盖率/SWC 胶水脚本），切换至 Node 24 + pnpm 10 + 原生 `@vitest/coverage-v8` + 原生 `dependency-cruiser`；`ci.py`/`main_evidence.py` 移入 `tooling/ci/`（旧 `tooling/ ≤ 15K LOC` 硬红线后已由 ADR 0023 正式废除）。

- **孤儿研究沙箱与独立观测套件（2026-12-14，ADR 0022 / `local-182` Batch 1）**：归档 `deploy/agent-sandbox/`（含其 4 条 Debian OSV 豁免与静态 SBOM）与长期关闭/断连的 `deploy/observability/`（Grafana/VictoriaMetrics/Vector Compose 套件），并卸载前端死依赖 `style-dictionary` 与后端闲置 `opentelemetry-exporter-otlp-proto-http`。
- **`setuptools` / `wheel` 构建后端（2026-12，local-177 Batch 3D）**：全部 12 个 Python workspace 包统一迁至 Astral 原生 `uv_build>=0.12.7,<0.13` 与 `requires-python = ">=3.13,<3.14"`，Docker 阶段 2 非编辑轮包构建实现零外部 PEP 517 引导与纯离线构建。
- **`scripts/acceptance/` 与 `scripts/evidence/`（2026-12，local-177 Batch 3D）**：删除 7 个零引用验收脚本与 12 个无引用历史旧层脚本；仍被活测试消费的 6 个测试夹具迁入 `packages/application/tests/fixtures/` 与 `apps/backend/tests/fixtures/`，同步移除 `pyproject.toml` 与 `ty.shadow.toml` 中的过时排除项。
- **`packages/agent` 与旧并行策略/手工/原型栈（2026-12，ADR 0021 Phase 1–3）**：移除 `packages/agent`、`apps/web/prototype/`、Page-Contract JSON 剧院、`turbo.json`、`ag-grid`/`@radix-ui/react-dialog`/`recharts`、旧 6 套策略抽象与平行 `trade_intents`/`execution_fills` 栈。
- **Claude Code 宿主（2026-09）**：`.claude/`、根与全部包级 `CLAUDE.md` wrapper 与镜像校验移除；宿主集合收敛为 Codex + ZCode，`.agents/skills` 成为唯一技能源。
- **Pixi（2026-09，#97 决议统一 uv；后续 Batch 2 退役 Bun）**：工具链已全面统一为 `uv` + `Node 24 / pnpm 10` + `Taskfile.yml`。
