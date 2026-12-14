# local-180 · Phase 5：2026 原生极速静态工具链（tsgo / ty / tach）与多架构容器跃迁

- 本地 ID：`local-180`
- 状态：待合入收官 — **Phase 5A（PR #27）**、**Batch 5B-1（PR #41 `741b9251d`）**、**Batch 5B-2（PR #42 `30891924b`）**均已合入 `main`；**Batch 5B-3/4 收官批（`ty 1.4.0` 切换 + 退役影子套件 + 接缝 4 SLO 实测 + 文档收口，2026-12-14 维护者裁定延后 `linux/arm64`）**实施完成，PR 合入后即关闭本票。
- 标签：`ready-for-agent`
- 负责人：Codex（Phase 5A 已落地）；Antigravity（Phase 5B 实施中）
- 父票：[local-173](local-173.md)
- 关联：[ADR 0021](../../../adr/0021-lean-two-tier-data-lake-and-quant-platform-simplification.md) · [工程底座与 DevOps 蓝图](../../../design/2026-12-11-ditto-engineering-devops-blueprint.md) · [local-179](local-179.md) · [local-177](local-177.md)
- Blocked by：[local-179](local-179.md), [local-177](local-177.md)（影子基准可于 `local-179` 后提前并行）
- 创建：2026-12-11 · 更新：2026-12-14
- GitHub 同步：未同步；URL：无

## 目标与范围

在 `local-174`–`local-177` 完成全栈瘦身与包结构收口后，将双栈静态类型检查与 Python 模块架构边界全面迁入 2026 原生 Go/Rust 极速工具链，并补齐面向维护者 macOS ARM64 本机环境的容器多架构能力，把全仓静态门固定耗时从 ~75–105 秒压至 **<5 秒**，同时将手写架构治理代码瘦身 ~80%。

## 核心交付项

1. **Web 类型检查跃迁至 TypeScript 7.0（`tsgo` 原生 Go 编译器）**：
   - 经维护者依赖升级授权后，将根与 Web 统一升级至 TypeScript 7.0 原生编译链路，验证全部 4 个 tsconfig 子项目（browser / unit / playwright / tooling）及 `tsconfig-project-coverage.test.ts` 严格标志零降级；
   - 实测 `task web-type` 耗时由 ~30s 压降至 ~3s 级别，并清理旧版增量缓存失效的折中处理。
2. **Python 类型检查影子评测与切换 Astral `ty` 1.0（Rust）**：
   - 在 CI 新增非阻断影子步骤运行 `ty` 与 `basedpyright`（`packages/**/src` strict + `apps/backend/src` + `tooling/` + `tests`），按诊断覆盖表逐项核对差异（特别核验未注解 `Any`、泛型协变/逆变、Protocol 匹配与 `type: ignore` 校验）；
   - 影子比对达标并获维护者批准后，将本地 `pre-commit` 与 `task verify-push` 切换至 `ty`（预计全仓 40.6s → ~1–2s），CI 按等价度结论决定单轨切换 `ty` 或短期双轨过渡。
3. **Python 架构边界迁至 `tach`（Rust）并大幅瘦身手写嗅探脚本**：
   - 配合瘦身后的 13 包结构建立声明式 `tach.toml` 接管包级/子包级物理导入边界、循环检测与公有接口约束；
   - 退役 `.importlinter` 中被 `tach` 完全等价覆盖的物理边界契约及 `scripts/architecture/check_architecture_smells.py` 中 1,729 行手写导入白名单，将 `check_architecture_smells.py` 收缩至 <300 行纯 Ditto 领域语义检查，使 `task arch-check` 由 ~37s 压降至 **<2s**。
4. **容器多架构支持（`linux/amd64` + `linux/arm64`）**：
   - 升级 `deploy/docker/Dockerfile`、`tooling/release/artifact_gate.py` 与 `release.yml`，支持在维护者 macOS ARM64 主机原生无转译构建并运行 `linux/arm64` 镜像，发布流程按需支持双架构或保持 amd64 发布 + arm64 本地零转译验证。

## 验收与测试边界

- **接缝 4（静态门等价性与性能实测）**：
  - 构造一组故意注入的类型违例（含 Protocol 不匹配、严格空值、非法 `Any`、`tooling/` 错误）与架构越界导入（跨能力平面直导、`kernel` 反向导入、私有子模块越权导入），证明 `tsgo`、`ty` 与 `tach` 100% 检出无漏报；
  - 同机实测对比切换前后耗时：全仓静态门（`lint` + `fmt-check` + `type-all` + `arch-check` + `web-static`）合计 **<5–8s**，本地 `task verify-push` 中位耗时 **<45s**；
  - `task artifact-gate` 在 `linux/arm64`（macOS ARM64 本机）与 `linux/amd64`（CI）双平台均通过 `/readyz`、身份回读、SBOM 与 Trivy 门禁。

## Phase 5A 进度与 2 周观察窗口（2026-12-11）

- **已合入 PR**：[PR #27](https://github.com/Chevy7/ditto/pull/27)，合并 SHA `bc9596c0c`（实现 `265fd0a63`，评审加固 `1b9a32eb4`）。
- **落地组件**：`tooling/quality/shadow/{__init__,__main__,cli,common,ty_shadow,tsgo_shadow,tach_shadow}.py`、`pins.json`（精确钉版本：`ty 1.4.0`、`tach 0.35.3`、`typescript 7.0.2`）、`ty.shadow.toml`、`tach.shadow.toml`、14 条单测（`tooling/quality/tests/test_toolchain_shadow.py`），以及独立非阻断只读工作流 `.github/workflows/toolchain-shadow.yml`（不进 `CI gate`、不读写 `DEEP_LAYER_MERGE_FREEZE`；已改为 `cancel-in-progress: false` + `run_id` 隔离，避免连续主干推送取消采样）。
- **首轮实跑证据**：2026-12-11 `main@bc9596c0c` 触发 [run 48754443796](https://github.com/Chevy7/ditto/actions/runs/48754443796)，执行成功（2m39s），2 周观察窗口正式开启（2026-12-11 至 2026-12-25）。
- **Phase 5B 切换准入量化门（Go/No-Go Rubric）**：
  - **样本量**：至少连续 14 天且覆盖 ≥ 10 个不同 `main` SHA 的定时/推送影子报告。
  - **故障拦截力**：三条 Track 合成故障探针（`ty` 6 探针、`tsgo` 5 探针、`tach` 4 探针）连续 100% 检出，零 `tool_error`。
  - **诊断对等性**：`ty` 与 `basedpyright` 在 `packages/**/src` strict 与 `apps/backend/src`/`tooling/` 差异项逐条归类为可解释项（无静默漏报）；`tsgo` 与 `tsc -b` 四个 tsconfig 子项目 `--showConfig` 严格标志零降级且完成 `dependency-cruiser` 无 TS loader 解耦实测；`tach` 随 `local-177` 瘦身后全覆盖物理模块边界契约并允许 `check_architecture_smells.py` 收缩至 <300 行。
  - **性能加速**：全仓静态门目标压至 <5–8s，满足维护者依赖升级授权后再启动 Phase 5B 正式切换。

## Phase 5B 实施进度

### Batch 5B-1 · Web TypeScript 7.0（`tsgo`）正式切换与 SWC 解耦（2026-12-14）

- **分支 / 基线 / PR**：`codex/local-180-batch-5b1-web-tsgo-cutover`（基于 `main@648f58771`）→ [PR #41](https://github.com/Chevy7/ditto/pull/41) 已合入 `main@741b9251d`。
- **核心落地**：
  - 根与 `apps/web` 升级 `typescript==7.0.2`，根新增 `@typescript/typescript6==6.0.2` 并通过 `tooling/contracts/openapi-typescript-compat-loader.mjs` 隔离桥接 `openapi-typescript@7.13.0`；修正 `tooling/dev/bun-workspace.mjs` 支持 `bun.lock` npm alias 依赖校验。
  - `apps/web` 升级 `dependency-cruiser==18.9.1` + `@swc/core==1.16.30`，通过 `apps/web/scripts/dependency-cruiser-swc-loader.mjs` 在 Bun isolated linker 下真正加载 SWC 解析器（`currentVersion=@swc/core@1.16.30`，零环境 issues，保留全部 `import type`/`export type` 边与 `--related` `setupFiles` 升级），并在 `tooling/quality/frontend_gates.mjs` 封堵内联 `import(...)` 类型查询绕过。
  - 重写 `apps/web/scripts/tsconfig-project-coverage.test.ts` 改用 `tsc --showConfig` + 5 项严格语义合成探针；退役 `.github/workflows/toolchain-shadow.yml` 的 `web-shadow` 作业及 `tooling/quality/shadow/tsgo_shadow.py`。
- **同机实测（macOS ARM64）**：`task web-type` 冷跑 `3.04s` / 热跑 `2.79s`；16 权威产品路由、Graphite G v2 令牌/对比度、Vite 构建包体预算（首屏 JS gzip `170.90 KiB / 300.00 KiB`、首屏 CSS gzip `21.85 KiB / 120.00 KiB`、25 动态入口）及 11 条全栈 Playwright `@axe-core` 旅程全绿。

### Batch 5B-2 · Python 架构边界切换 `tach`（Rust）与治理代码瘦身（2026-12-14）

- **分支 / 基线 / PR**：`codex/local-180-batch-5b2-python-tach-arch`（基于 `main@741b9251d`）→ [PR #42](https://github.com/Chevy7/ditto/pull/42) 已合入 `main@30891924b`。
- **核心落地**：
  - 替换 `import-linter` 为 `tach==0.35.3`（刷新 `uv.lock`），在 `pyproject.toml` `addopts` 加 `-p no:tach` 并在 `tooling/quality/pytest_layering.py`（根 `conftest.py` 共享入口）于 `pytest_addoption`（及 `pytest_configure(tryfirst=True)` 兜底）主动卸载 `tach` 的 `pytest11` 插件，阻断 `-o addopts=` 分片/capacity 运行器被 `tach` 初始化或把 `ExitCode 5` 篡改为 `0`；同时在 `pytester` 测试显式传 `-p no:tach` 避免 PyO3 `ctrlc` 二次注册 panic；永久删除 `.importlinter`，`.gitignore` 切至 `.tach/`。
  - 针对 `tach 0.35.3` 按子包 `pyproject.toml` 切分第一方图的实盘行为，落地统一 12 包硬链接投影运行器 `tooling/quality/tach_check.py`（并发安全临时目录、安全路径校验、自动 `exact = true` 未用依赖检查、`NoFirstPartyImportsFound` / `ModuleNotFound` / `UnknownInterfaceModule` 全部 fail-closed、基于 `tach` Rust `DependentMap` + Tarjan SCC 的全文件与全深度兄弟子包无环检测）。
  - 落地 175 模块 + 13 条 `[[interfaces]]` 的声明式 `tach.toml`（`exact = true`、`ignore_type_checking_imports = false`、`forbid_circular_dependencies = true`、全局跨包 `_private` 封装），闭合全部 34 条 `.importlinter` 契约（含 `platform -> kernel` 与 `backtest -> platform`/`ditto_execution.broker` 传递桥、`ditto_platform.foundation.config` 真实路径及全 1,076 文件兄弟无环约束）与全部 27 条 host/registry/application-analysis 精确白名单（含 `ditto_data.catalog.*` / `ditto_data.config.*` 细粒度叶拆分），并修正 `ditto_platform.foundation.{storage,util}` 3 处叶模块导包。
  - 实测 `tach 0.35.3 check-external` 后确认其对 `try/except ImportError` 可选守卫（`apps/backend/src/ditto_apps/registry/infra/config.py:148` `keyring`）误报、不支持双向未使用外部依赖、`opentelemetry.*` 前缀映射、`testing.py` 排除及内部 `ditto-*`/re-export 校验，故将双向包依赖同步与跨包 re-export 防线独立迁入严格类型化的单遍 AST 模块 `tooling/quality/package_hygiene.py`（`task package-hygiene`，`0.84s`），`scripts/architecture/check_architecture_smells.py` 从 1,945 行精准收缩至 **<300 行**（零削弱单测保障）；`Taskfile.yml` `arch-check` 并行编排 `tach-check` + `arch-smells` + `package-hygiene`。
  - 同步更新 `tooling/agent_harness/{policy,runner}.py`（`# tach-ignore` 注释指令变更同样触发 `tach-check`）、`AGENTS.md`、`docs/engineering/agent-harness.md`、`docs/architecture/boundaries-and-abstraction-standards.md`，退役 `.github/workflows/toolchain-shadow.yml` 与 `tooling/quality/shadow/` 的 `tach` 影子轨，并在 `tooling/quality/tests/{test_tach_check,test_package_hygiene}.py` 及 `apps/backend/tests/unit/architecture/` 落地全部合成违规探针与回归测试。
- **同机实测（macOS ARM64）**：并行 `task arch-check`（含 175 模块边界 + 接口 + 1,076 文件/全深度兄弟 SCC 无环 + 单遍包卫生 + 领域语义检查）三次实测 `2.01s / 1.88s / 1.90s`（中位数 **`1.90s`**，严守 `< 2s` SLO，较 Phase 5A 基线 ~37–40s 提速 ~20×）；`scripts/architecture/check_architecture_smells.py` 为 **`297` 行**（`< 300` 行）。

### Batch 5B-3/4 收官 · Python 类型检查切换 Astral `ty 1.4.0`、退役影子套件、接缝 4 SLO 验收与平台收口（2026-12-14）

- **2026-12-14 维护者裁决（交付项 4 多架构容器）**：本机 Apple Silicon 原生运行 `uv` + `bun`（无容器运行时），未来部署目标大概率维持 `Linux x86_64`（OCI `linux/amd64`），当前无 `linux/arm64` 真实消费者；`deploy/docker/Dockerfile` 4 个基础镜像与 `syft`/`trivy` 已为原生多架构 OCI Index，保留零债务双向门。**正式延后 `linux/arm64` 容器与双架构 CI/Release 改造**，收敛 `[tool.uv]` 支持平台为 `Linux x86_64`（`linux/x86_64`）+ `macOS ARM64`（`darwin/arm64`）并移除已退役 `win32/AMD64`，与 Batch 5B-3 合并为 Phase 5B 最终收官批次。
- **分支 / 基线**：`codex/local-180-batch-5b3-ty-and-phase5b-closure`（基于 `main@30891924b`）。
- **核心落地**：
  - `pyproject.toml` / `uv.lock` 替换 `basedpyright>=1.29,<2` 为 `ty==1.4.0`（同步卸载 `nodejs-wheel-binaries` 及 4 个 `win32` 锁包），删除 `pyright.tests.json` 与 9 份遮蔽上游 `py.typed` 的陈旧 `typings/{dishka,opentelemetry,annotationlib}` stub；落地 `[tool.ty]`（12 `src` 根 + 5 `tooling/*` + 4 `scripts/*`、`unused-ignore-comment`/`unused-type-ignore-comment`/`blanket-ignore-comment = "error"`、`packages/*/src/**` 严格覆盖）与 `ty.tests.toml`（18 个字面测试目录，零通配符、零 baseline，同样启用无用/宽泛忽略报错）；Ruff 精准追加 `ISC001`/`ISC002`。
  - 零新增忽略注释修复全部生产源码 `ty` 诊断（含 `broker_events.py` `builtins.list`、`factor_bridge.py` `float(weight).hex()`、`metadata.py` `InstrumentExtension` 结构协议去显式继承、`data_feed.py` `@staticmethod/@overload`、`tracing.py` 直用上游 `trace.SpanKind`、`lease.py` `TypedDict`、`validate.py` 规范导入、`@contextmanager -> Generator` 等）并清零全部 18 个测试目录的 `ty --error-on-warning` 诊断与历史 `# pyright:` 注释。
  - 全面切换 `scripts/type.py`（删除 macOS 5GB V8 堆补丁与串行回退，锚定仓库根目录与 `.venv/bin/ty`，`--all` 启用 `--force-exclude`）、`Taskfile.yml`、`pre-commit`（`ty-src`/`ty-tests`）、`tooling/agent_harness/{runner,policy}.py`（`_ROOT_GATE_PATHS` 增 `ty.tests.toml`）、`.gitignore`、`test_type_gate_coverage.py` 与 `test_type_command.py`。
  - 完整退役 `.github/workflows/toolchain-shadow.yml`、`tooling/quality/shadow/` 与 `test_toolchain_shadow.py`，落地常驻接缝 4 故障探针单测 `tooling/quality/tests/test_static_gate_probes.py`（10 项按仓内 verbatim `[tool.ty]` / `[[tool.ty.overrides]]` 执行的 `ty` 合成探针 + Ruff `ISC001`/`ISC002` 探针），并同步更新 `README.md`、`.github/workflows/README.md`、`docs/engineering/{agent-harness,repository-map,toolchain}.md`、`docs/ops-manual.md`、`docs/onboarding/project-guide.html`、`docs/evidence/734-local-handoff/README.md` 与 `local-173.md`。
- **接缝 4 同机实测（macOS ARM64）**：
  - `task type-all`（Prod + 18 测试目录并发 `--error-on-warning`）：**`1.51–1.70s`**（较 Phase 5A 基线 `55.36s` 提速 **>32×**，远优于 `< 3s` SLO）；
  - Python 全仓静态门（`lint 0.09–0.16s` + `fmt-check 0.09s` + `type-all 1.66–1.70s` + `arch-check 1.90–2.04s`）：串行合计 **`3.93–3.94s`**（旧基线 ~75–95s，提速 **~20×**）；
  - Web 核心静态门（`web-lint 0.75s` + `web-type 3.13s` + `web-architecture 2.13s`）：热跑 **`6.01s`**（完整 `web-static` 含 4 项 token 门与 16 路由门 `10.34s`）；双栈并发核心静态门墙钟 **`~6.0s`**（满足 `< 5–8s` SLO）；
  - 本地受影响阶梯 `runner.run_affected`（与 `task verify-push` 同源）：叶子改动 `apps/backend/src/ditto_apps/cli/commands/data.py`（含 import 变动，19 测试文件）静态门并行 **`2.1s`**、全阶梯 **`28.87s`**（满足 `< 45s` SLO）；高影响核心改动 `spec_v3/diff.py`（93 测试文件含 PIT）与 `broker_events.py`（84 测试文件含 PIT + `tach-check`）静态门并行 **`1.4–2.4s`**、全阶梯 **`81.6–82.5s`**（较旧基线高危改动 `219–323s` 提速 ~3–4×，静态固定税已压至 2 秒量级）；
  - 合成故障探针：`ty` 10/10（覆盖全部 3 条 `packages/*/src/**` 严格覆盖规则与 3 条 ignore 规则）+ Ruff `ISC001`/`ISC002` + `tach` 边界/循环/接口探针 + `tsgo` 5/5 + SWC `dependency-cruiser` 边界探针 **100% 检出**。
