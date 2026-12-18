# Phase 5A（`local-180`）原生静态工具链只读影子评测落地计划

- **日期**：2026-12-11
- **基线提交**：`main@916168adb`（Phase 0 Batch 0A / 0B 已合入，`pyproject.toml`、`pyright.tests.json`、`.github/actions/setup-toolchain/action.yml` 与双层门禁均为最新基线）
- **对应票据**：[local-180](../evidence/734-local-handoff/local-tickets/local-180.md)（总纲父票 [local-173](../evidence/734-local-handoff/local-tickets/local-173.md)）
- **设计依据**：[Ditto 工程底座、AI Coding Harness、CI/CD 与测试体系现代化蓝图](../design/2026-12-11-ditto-engineering-devops-blueprint.md)（§4.3 / §9） · [ADR 0010](../adr/0010-polyglot-monorepo.md) · [ADR 0011](../adr/0011-ci-verification-scope.md) · [Actions 治理](../../.github/workflows/README.md)
- **文档定位**：本文件是 `local-180` 前置可并行批次 **Batch 5A（只读影子评测与可行性探针）** 的细化施工蓝本；遵循 [plans README](README.md)，不在此复制票据进度或观测台账，认领、PR/Run SHA 证据与 2 周影子观测结论统一写回 `local-180.md`。正式生产切换（`basedpyright -> ty`、`tsc -> tsgo`、`import-linter -> tach` 与瘦身 `check_architecture_smells.py`）留待 Phase 3（`local-177`）合并后的 **Batch 5B** 执行。

---

## 0. 批次定位、边界切分与前置授权点

### 0.1 为什么 Batch 5A 现在并行启动，以及与 Batch 5B 的硬边界

```text
Phase 0 Batch 0B (已合入 main@916168adb)
   ├──► Batch 5A [本计划，零阻断、零锁文件改动]
   │      1. 落地独立非阻断 CI 工作流 .github/workflows/toolchain-shadow.yml
   │      2. 启动 ty 连续 ≥2 周 CI 影子对比窗口（与 Phase 1–3 并行跑满观测期）
   │      3. 实测 tsgo 诊断/耗时对等性 + 排查 3 处 TypeScript JS Compiler API 强耦合
   │      4. 验证 tach 影子规则（含 TYPE_CHECKING 不豁免 + [[interfaces]] + 43 契约映射）
   │
   ▼  （等待：2 周观测达标 + Phase 3 local-177 完成包瘦身）
Batch 5B [后续正式切换 PR，不在本批次范围内]
   └─ 正式替换 pyproject.toml / uv.lock / bun.lock / Taskfile.yml / ci.yml / pre-commit / runner.py
```

| 维度 | **Batch 5A（本计划）** | **Batch 5B（Phase 3 后执行）** |
|---|---|---|
| **推荐分支 / Worktree** | `codex/local-180-batch-5a-toolchain-shadow` | `codex/local-180-batch-5b-native-toolchain-cutover` |
| **是否需要 `integrator-lease`** | **不需要**（零改动契约、锁文件、迁移、生成器配置） | **需要**（改动 `pyproject.toml`、`uv.lock`、`package.json`、`bun.lock`） |
| **对现有门禁影响** | **绝对零阻断**：不修改 `ci.yml`、`deep-ci.yml`、`security.yml`、`release.yml`、`Taskfile.yml` | 正式切换 `task type`、`task arch-check`、`apps/web` `type`/`build` 与 `ci.yml` |
| **依赖与锁文件策略** | **零污染**：不修改 `pyproject.toml` / `uv.lock` / `package.json` / `apps/web/package.json` / `bun.lock`，影子工具统一通过精确版本钉死并在隔离临时环境执行 | 正式写入依赖锁文件并移除退役的 `basedpyright` / `import-linter` |
| **核心交付物** | `tooling/quality/shadow/` 影子引擎 + 3 套影子配置/探针 + 单元测试 + `.github/workflows/toolchain-shadow.yml` + 量化 Go/No-Go 门禁报告格式 | 静态检查切入新工具链并实测总耗时降至 `<5–8s` |

### 0.2 开工前需维护者确认的高风险项（依根 `AGENTS.md`）

Batch 5A 不涉及生产依赖升级、schema 迁移或架构边界变动，仅涉及新增一条非阻断 GitHub Actions 工作流与外部临时工具版本钉死，建议开工前一次确认以下 3 项：

1. **新增独立非阻断 CI 工作流 `.github/workflows/toolchain-shadow.yml`**：
   - 仅设顶层 `permissions: { contents: read }`；
   - 不接入 `ditto-main` 分支保护 Required Checks，不写入 `DEEP_LAYER_MERGE_FREEZE`，不修改 `ci.yml` / `deep-ci.yml`；
   - 触发器为 `push`（`branches: [main]`）+ 每日 `schedule`（`17 2 * * *` UTC）+ `workflow_dispatch`，预计单次总计约 1–2 分钟，用于拉满 `local-180` 要求的 ≥2 周观测窗口。
2. **三款影子工具的精确版本钉死与隔离拉取策略**：
   - 在 `tooling/quality/shadow/pins.json` 中于开工当日查询并钉死精确不可变版本（禁止 `latest` / `^` / `~`）：
     - `ty`：经 `uvx --from "ty==<exact-pin>" --no-build` 执行（遵循根 `pyproject.toml` 的 `no-build = true` 约束）；
     - `tach`：经 `uvx --from "tach==<exact-pin>" --no-build` 执行；
     - `tsgo` / TypeScript 7.0：开工当日确认 `typescript@7.x` 正式版或 `@typescript/native-preview@<exact-pin>` 的可用二进制名（`tsc` 或 `tsgo`），经隔离临时目录安装执行，**绝不触碰根 `bun.lock` 或 `apps/web/node_modules`**。
3. **代码库审计发现的 3 项前置事实确认**（已在 Section 2–4 展开，开工无需改现网，仅记录到 Phase 5B 清单）：
   - `packages/*/src`、`apps/backend/src`、`tooling/`、`scripts/` 当前 `# type: ignore` 与 `# pyright: ignore` 实测均为 **0 处**（Pragma 迁移历史债为零）；
   - `reportImplicitStringConcatenation = "error"`（`pyproject.toml:387`）目前仅由 `basedpyright` 强制，`[tool.ruff.lint].select`（`pyproject.toml:163-187`）尚未启用 `ISC`；
   - Web 侧存在 **3 处直接依赖 `typescript` JS Compiler API 的脚本**（`dependency-cruiser-typescript-loader.mjs` 及其单测、`tsconfig-project-coverage.test.ts`），纯 Go 二进制 `tsgo` 无法进程内提供该 API，Batch 5A 必须产出明确的 Phase 5B 解耦结论。

---

## 1. 影子架构、文件落位与零污染护栏

### 1.1 目标文件布局

| 动作 | 文件路径 | 职责与约束说明 |
|---|---|---|
| **新增** | `tooling/quality/shadow/__init__.py` | 包标记与公共导出列表（纯 stdlib，零第三方依赖） |
| **新增** | `tooling/quality/shadow/pins.json` | 单一事实源：钉死 `ty`、`tach`、`tsgo` 的精确版本号、包名、二进制名与检索日期 |
| **新增** | `tooling/quality/shadow/common.py` | 公共结构：统一计时器、JSON/Markdown 报告 Schema、`ToolRunResult`、隔离临时目录上下文、`basedpyright`/`tsc`/`lint-imports` 基线命令封装 |
| **新增** | `tooling/quality/shadow/ty.shadow.toml` | `ty` 影子配置（精确映射 `pyproject.toml:314-414` 的生产 strict/standard 两层与 `typings/` 路径） |
| **新增** | `tooling/quality/shadow/ty_shadow.py` | Track 1 执行器：生产门 + 测试门（动态读取 `pyright.tests.json` 19 个字面目录）诊断对比 + 6 类注入故障探针 |
| **新增** | `tooling/quality/shadow/tsgo_shadow.py` | Track 2 执行器：隔离安装 `tsgo`、`apps/web/tsconfig.json` 四子工程诊断/耗时对比 + 5 类严格语义注入探针 + 3 处 JS Compiler API 解耦探针 |
| **新增** | `tooling/quality/shadow/tach.shadow.toml` | `tach` 影子架构配置（显式 `ignore_type_checking_imports = false` + `forbid_circular_dependencies = true` + 13 个 `source_roots` + 代表性 `[[interfaces]]`） |
| **新增** | `tooling/quality/shadow/tach_shadow.py` | Track 3 执行器：`tach check` vs `lint-imports` + `check_architecture_smells.py` 耗时与结果对比 + 43 契约覆盖核对 + 4 类注入违规探针 |
| **新增** | `tooling/quality/shadow/cli.py` | 统一 CLI 入口（`python3 -m tooling.quality.shadow --track ty\|tach\|tsgo\|all --output-dir .cache/toolchain-shadow`） |
| **新增** | `tooling/quality/tests/test_toolchain_shadow.py` | 纯本地快速单测：配置漂移守卫、差异归类逻辑、Markdown 渲染与工作流隔离断言 |
| **新增** | `.github/workflows/toolchain-shadow.yml` | 独立非阻断 CI 影子观测工作流（双并行 job：`python-shadow`、`web-shadow`） |
| **修改** | `.github/workflows/README.md` | 增补 1 小节说明 `toolchain-shadow.yml` 的非阻断定位，保持治理文档与仓库一致 |

> [!IMPORTANT]
> **刻意不改动的文件（最小表面原则）**：
> - 不修改 `pyproject.toml`、`uv.lock`、`package.json`、`apps/web/package.json`、`bun.lock`；
> - 不修改 `.github/workflows/{ci,deep-ci,security,release}.yml`；
> - 不修改 `Taskfile.yml`（遵守根 `AGENTS.md` “根 Taskfile 是零改动 facade” 原则，影子工具经 `python3 -m tooling.quality.shadow` 直接调用，待 Batch 5B 再切换 `task type` / `task arch-check`）；
> - 不新建 `tooling/quality/shadow/tests/` 目录——测试直接放在已有 `tooling/quality/tests/test_toolchain_shadow.py`，天然落入 `pyright.tests.json` 已登记的 19 个字面测试目录，无需扩表；
> - 源码放于 `tooling/quality/shadow/` 下，自动纳入 `pyproject.toml:333` 的 `[tool.basedpyright].include = [..., "tooling/quality", ...]` 类型门；
> - 本地运行产物全部落盘于 `.cache/toolchain-shadow/`（已由 `.gitignore:179` 忽略），零污染工作区。

### 1.2 必须满足的仓库策略测试硬约束

改动合入前将自动接受 `tooling/release/tests/test_repository_policy.py`、`tooling/release/tests/test_codecov_policy.py` 与 `tooling/quality/tests/test_type_gate_coverage.py` 校验，设计必须天生满足全部 6 条全局不变量：

1. **绝不触碰 `ci.yml` / `deep-ci.yml` 的 Job 图与 `continue-on-error` 白名单**：
   - `test_ci_runs_parallel_semantic_jobs_and_has_fail_closed_gate`（`test_repository_policy.py:41`）断言 `ci-gate` / `deep-gate` 的 `needs` 与文件内全部 job 严格一致；
   - `test_codecov_policy.py:74-84` 断言 `backend-tests` 与 `web-quality` 中仅 Codecov 上传步骤允许 `continue-on-error: true`。
   - 因此影子评测**必须独立成 `.github/workflows/toolchain-shadow.yml`**。
2. **顶层只读权限 + 禁用顶层 `paths` 过滤**（`test_repository_policy.py:851-859`）：
   - `toolchain-shadow.yml` 顶层必须精确声明 `permissions: { contents: read }`；
   - `on:` 下任何触发器（含 `push`）均不得包含 `paths` 或 `paths-ignore`。
3. **所有远端 Action 钉死 40 位完整 Commit SHA**（`test_repository_policy.py:790-805`）：
   - 复用 `ci.yml` 已审计的 SHA：`actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1`、`actions/upload-artifact@043fb46d1a93c77aae656e7c1c64a875d1fc6a0a`。
4. **Bun 安装契约字符串守卫**（`test_repository_policy.py:808-823`）：
   - 该测试对每个 `.github/workflows/*.yml` 做文本子串检查：不得出现 `BUN_VERSION:`、`bun-version:`、`oven-sh/setup-bun@`；且**若 YAML 正文出现字面 `"bun install"` 或 `"bun run"`，则必须在同一 YAML 中直接出现 `uses: ./.github/actions/setup-bun`**（不会穿透检查 `./.github/actions/setup-toolchain` 内部）。
   - 因此 `web-shadow` job 使用 `uses: ./.github/actions/setup-toolchain`（`workspace: web`）后，直接调用 `python3 -m tooling.quality.shadow --track tsgo ...`（由 Python 驱动子进程），**YAML 正文中不写字面 `"bun install"` 或 `"bun run"`**，与 `ci.yml` 风格 100% 一致。
5. **纯 Python stdlib 实现**：
   - `web-shadow` job 使用 `setup-toolchain` 的 `workspace: web` 分支，**不会创建 `.venv`**；`tooling/quality/shadow/*.py` 保持纯 Python 3.10+ stdlib（GitHub Ubuntu runner 系统 `python3` 与本地 `.venv` 均可直接运行），避免为 Web 影子 job 额外安装 Python 依赖。
6. **注入故障代码一律运行期动态生成于临时目录**：
   - 禁止在仓库中提交故意损坏的 `.py` / `.ts` fixture 文件（否则会触发 `ruff`、`basedpyright`、`biome`、`tsc` 或 `test_type_gate_coverage.py` 磁盘目录枚举告警）；所有合成故障代码均由 `*_shadow.py` 在 `tempfile.TemporaryDirectory()` 内按需写出、运行并自动清理。

### 1.3 统一报告格式（`shadow-report-<track>.json`）

三条 Track 共用同一份机器可读 JSON 结构，便于 2 周观测期后自动汇总对比：

```json
{
  "schema_version": 1,
  "track": "ty | tsgo | tach",
  "commit_sha": "<git-rev-parse-head>",
  "timestamp_utc": "2026-12-11T02:17:00Z",
  "platform": "Linux-x86_64 | Darwin-arm64",
  "tool_pin": { "package": "ty", "version": "<exact-pin>", "binary": "ty" },
  "baseline": { "command": "...", "exit_code": 0, "duration_ms": 14820, "diagnostic_count": 0 },
  "candidate": { "command": "...", "exit_code": 0, "duration_ms": 1420, "diagnostic_count": 0 },
  "speedup_ratio": 10.4,
  "parity": {
    "status": "pass | drift | tool_error",
    "matched_count": 0,
    "candidate_only_extra": [],
    "baseline_only_missed": []
  },
  "fault_probes": [
    { "id": "protocol_mismatch", "baseline_caught": true, "candidate_caught": true, "candidate_code": "...", "passed": true }
  ],
  "notes": []
}
```

---

## 2. Track 1：Astral `ty` 影子类型检查与诊断对等评测

### 2.1 当前代码库审计事实（`main@916168adb`）

- **三层严格度现实**：
  1. **Strict 层**（`pyproject.toml:371`）：`packages/**/src`（12 个能力包源码）；
  2. **Standard 层**（`pyproject.toml:324-339, 384-387`）：`apps/backend/src`、`tooling/{agent_harness,contracts,dev,quality,release}`、`scripts/architecture`、`scripts/{type,test,analyze_slow_tests}.py`，叠加 `reportUnnecessaryTypeIgnoreComment = "error"` 与 `reportImplicitStringConcatenation = "error"`；显式排除 `scripts/{evidence,ops,benchmarks,acceptance}`（Batch 0A 已定案）；
  3. **Basic 测试层**（`pyright.tests.json`）：19 个字面测试目录，无 `baselineFile`，由 `test_type_gate_coverage.py` 强制与磁盘对齐。
- **自定义 Stub 与解释器环境**：`pyproject.toml:315-321, 399-413` 声明 `pythonVersion = "3.13"`、`stubPath = "typings"`（含 `typings/annotationlib.pyi`、`typings/dishka/`、`typings/opentelemetry/`）、13 个 `extraPaths` 与 `.venv`。
- **零 Ignore Pragma 历史债**：全仓扫描 `packages/*/src`、`apps/backend/src`、`tooling/`、`scripts/` 当前 `# type: ignore` 与 `# pyright: ignore` 出现次数均为 **0**，Phase 5B 几乎无注释语法改写成本。
- **已识别规则空白**：`reportImplicitStringConcatenation = "error"` 目前仅由 `basedpyright` 承担，Ruff `[tool.ruff.lint].select`（`pyproject.toml:163-187`）未开启 `ISC`；需在 Track 1 中验证 `ty` 是否覆盖该规则，若不覆盖则把“在 Ruff 中评估开启 `ISC002`（避开与 `ruff format` 冲突的 `ISC001`）”明确记入 Phase 5B 清单。

### 2.2 `tooling/quality/shadow/ty.shadow.toml` 精确配置映射

配置独立存放，绝不污染根 `pyproject.toml`：

```toml
# 影子评测专用配置（不改变生产 basedpyright 门禁）
[environment]
python-version = "3.13"
extra-paths = [
  "typings",
  "packages/platform/src",
  "packages/kernel/src",
  "packages/data/src",
  "packages/features/src",
  "packages/analysis/src",
  "packages/strategy/src",
  "packages/portfolio/src",
  "packages/risk/src",
  "packages/execution/src",
  "packages/backtest/src",
  "packages/application/src",
  "packages/agent/src",
  "apps/backend/src",
]

[src]
include = [
  "packages",
  "apps/backend/src",
  "tooling/agent_harness",
  "tooling/contracts",
  "tooling/dev",
  "tooling/quality",
  "tooling/release",
  "scripts/architecture",
  "scripts/type.py",
  "scripts/test.py",
  "scripts/analyze_slow_tests.py",
]
exclude = [
  "**/__pycache__",
  "**/node_modules",
  ".venv",
  "build",
  "dist",
  "tests",
  "**/tests",
  "scripts/evidence",
  "scripts/ops",
  "scripts/benchmarks",
  "scripts/acceptance",
]

[rules]
# 对应 pyproject.toml:384 reportUnnecessaryTypeIgnoreComment = "error"
unused-ignore-comment = "error"

# 核心 strict 层（对应 pyproject.toml:371 strict = ["packages/**/src"]）
[[overrides]]
include = ["packages/*/src/**"]
[overrides.rules]
# 开工按 pinned ty 版本精确核对规则名（保留严格未解析/不可归约/注解检查）
possibly-unresolved-reference = "error"
redundant-cast = "error"
```

> **测试层（19 个字面目录）运行方式**：不硬编码第二份目录表，由 `ty_shadow.py` 运行期直接读取根 `pyright.tests.json` 的 `include` 列表并传给 `ty check --python .venv --config-file <generated-tests-config> <19 literal dirs>`（放宽到对应 `basic` 等级），彻底避免与 `test_type_gate_coverage.py` 漂移。

### 2.3 `tooling/quality/shadow/ty_shadow.py` 实现要点

1. **双门全量对等执行（Prod + Tests）**：
   - 基线（`basedpyright`）：
     - Prod：`uv run --no-sync basedpyright --warnings --outputjson`
     - Tests：`uv run --no-sync basedpyright --project pyright.tests.json --outputjson`
   - 候选（`ty`）：
     - Prod：`uvx --from "ty==<pin>" --no-build ty check --python .venv --config-file tooling/quality/shadow/ty.shadow.toml --output-format gitlab`
     - Tests：`uvx --from "ty==<pin>" --no-build ty check --python .venv --config-file <tmp_tests_toml> --output-format gitlab <pyright.tests.json entries>`
   - 同时记录单次冷/热执行耗时（毫秒）及退出码；对 `ty` 输出的 GitLab Code Quality JSON 规范化为 `(rel_path, line, rule_id, severity, message)`。
2. **诊断集合归类器**：
   - 将 `(rel_path, line)` 级诊断划分为 `matched_by_location`、`ty_only_extra`（`ty` 新增报警，须人工分拣是误报还是更严谨检出）与 `pyright_only_missed`（`basedpyright` 报而 `ty` 漏报）。
   - 特别标记涉及 `typings/`（`dishka`、`opentelemetry`、`annotationlib`）的诊断条目，供维护者一眼识别自定义 stub 兼容性问题。
3. **6 类自动化合成故障注入探针**（在 `tempfile.TemporaryDirectory()` 内生成独立 `.py` 探针，使用仓库 `.venv` + `typings/` 同步跑 `basedpyright` 与 `ty`，不触碰仓库源码）：

| 探针 ID | 对应 `local-180` / 仓内不变量 | 合成错误样例 | 期望基线 vs `ty` |
|---|---|---|---|
| `protocol_mismatch` | `Protocol` 结构子类型 | 类缺失 `Protocol` 要求方法或参数类型不兼容 | 双报（缺一即红） |
| `strict_none_narrowing` | 严格 `None` 窄化 | `x: Decimal \| None` 未判空直接做算术/属性访问 | 双报 |
| `strict_generic_invariance` | `packages/**/src` strict 泛型不变性与非法返回 | 将 `list[int]` 传入要求 `list[int \| float]` 的参数 + 返回类型违背声明 | 双报 |
| `tooling_type_error` | `tooling/` 纳管有效性 | 模拟 `tooling/` 模块参数类型错配 | 双报 |
| `unused_type_ignore` | `reportUnnecessaryTypeIgnoreComment = "error"` | 正确赋值语句尾部挂 `# type: ignore` | 双报 |
| `implicit_string_concat` | `reportImplicitStringConcatenation = "error"` 迁移核验 | 括号内相邻两字符串字面量无逗号拼接 | 记录实测结果（若 `ty` 不报，自动写入 Phase 5B `Ruff ISC002` 待办提示，不判探针崩溃） |

---

## 3. Track 2：TypeScript 7.0（`tsgo`）影子评测与 JS Compiler API 解耦调研

### 3.1 当前代码库审计事实（`main@916168adb`）

- **配置形态高度契合 TS 7.0**：
  - `apps/web/tsconfig.json` 聚合 4 个项目引用：`tsconfig.browser.json`、`tsconfig.unit.json`、`tsconfig.playwright.json`、`tsconfig.tooling.json`，全部继承 `apps/web/tsconfig.base.json`；
  - `tsconfig.base.json` 已无废弃的 `baseUrl`，且已开启全套严格选项：`strict`、`exactOptionalPropertyTypes`、`noUncheckedIndexedAccess`、`noPropertyAccessFromIndexSignature`、`erasableSyntaxOnly`、`noUncheckedSideEffectImports`、`verbatimModuleSyntax`、`allowImportingTsExtensions`；
  - 根 `package.json` 与 `apps/web/package.json` 已在 Batch 0A 统一对齐到 `"typescript": "~6.0.2"`，无版本分裂。
- **已识别的 Phase 5B 关键阻断点（JS Compiler API 强耦合清单）**：
  TypeScript 7.0 原生 Go 编译器（`tsgo`）不再在 Node/Bun 进程内暴露同步 JS Compiler API，经审计仓内共有 **3 处直接消费 JS API 的脚本** 与 **3 处硬编码 CLI 路径**：

| 分类 | 文件与行号 | 当前用法 | Batch 5A 必须产出的验证结论 |
|---|---|---|---|
| **JS Compiler API** | `apps/web/scripts/dependency-cruiser-typescript-loader.mjs:4` | 直接导入 `node_modules/typescript/lib/typescript.js` 供 `dependency-cruiser` 解析 TS 语法与 `tsconfig` | 验证候选 TS 7.0/`tsgo` 包是否附带 JS API 垫片；若无，验证 `dependency-cruiser` 能否以内置 TypeScript/SWC/Acorn 解析器脱离 `typescript.js`，或评估是否需在 Phase 5B 临时保留轻量解析器 |
| **JS Compiler API** | `apps/web/scripts/dependency-cruiser-typescript-loader.test.mjs:8` | 校验上述 loader 的行为 | 随上一项同步给出迁移/退役方案 |
| **JS Compiler API** | `apps/web/scripts/tsconfig-project-coverage.test.ts:2` | 调用 `ts.readConfigFile` 与 `ts.parseJsonConfigFileContent` 枚举 4 个 `tsconfig.*.json` 覆盖的磁盘文件集 | 实测 `tsgo -p <tsconfig> --listFilesOnly`（或 `--showConfig`）能否无损替代上述两个 JS API 调用（零依赖 `typescript.js`） |
| **硬编码 CLI 路径** | `apps/web/package.json:8,13`<br>`tooling/agent_harness/runner.py:646` | 直接写死 `node_modules/typescript/bin/tsc` | 登记入 Phase 5B 切换清单，Batch 5A 不改现网 |

### 3.2 `tooling/quality/shadow/tsgo_shadow.py` 实现要点

1. **零锁文件污染的隔离安装**：
   - 读取 `pins.json` 中的 `tsgo` 包名与精确版本（例如 `@typescript/native-preview@<exact-pin>` 或已正式发布的 `typescript@7.<exact-pin>`，开工当日核定）；
   - 在隔离目录 `.cache/toolchain-shadow/tsgo-bin-<version>/`（仅含一个极简临时 `package.json`，位于仓外/忽略区）执行 `bun add --exact <pkg>@<version>`，获得独立可执行文件 `<bin_dir>/node_modules/.bin/<binary>`；
   - **绝对不修改** 根 `package.json`、`apps/web/package.json`、`bun.lock` 与 `apps/web/node_modules`。
2. **四子工程诊断与耗时对等评测**：
   - 先运行 `bun scripts/generate-route-tree.mjs`（工作目录 `apps/web`）确保 `routeTree.gen.ts` 与当前源码同步，避免基线与候选看到不同生成树；
   - **基线**（TS 6.0.2）：在 `apps/web` 下依次测量 `--force --noEmit`（冷）与增量（热，使用独立临时 `tsBuildInfoFile` 或标准 `-b` 对比并清理，不污染工作区未跟踪文件）耗时；注意 `tsc -b` 不支持直接混用 `--noEmit`，与 `apps/web/tsconfig.base.json` 已配 `"noEmit": true` + `"composite": true` 行为核对后，采用精确等价命令：
     - `node --import ../../tooling/dev/node-runtime.mjs node_modules/typescript/bin/tsc -b --force`（基线冷态）
     - `<isolated-tsgo-bin> -b --force`（候选冷态，注意检查 `tsgo` 是否写出 `.tsbuildinfo` 并在结束时比对 `git status --short` 确保零残留！）
   - 解析两者的标准 `file(line,col): error TSxxxx: message` 诊断列表，生成 `matched_by_location` / `candidate_only_extra` / `baseline_only_missed` 与加速比（目标 `~30s -> ~3s`）。
3. **5 类严格语义合成故障探针**（在 `tempfile.TemporaryDirectory()` 中生成临时 `tsconfig.probe.json` 继承 `apps/web/tsconfig.base.json`，附带 5 个微小 `.ts` 故障文件，同时用当前 `tsc` 与 `tsgo` 检查）：
   - `exact_optional_property_types`：给 `{ a?: string }` 显式赋 `{ a: undefined }`；
   - `no_unchecked_indexed_access`：对 `Record<string, number>` 下标取值未判空直接运算；
   - `no_property_access_from_index_signature`：对索引签名对象使用点号访问而非 `obj["key"]`；
   - `erasable_syntax_only`：写入非可擦除语法（如传统 `enum` 或构造函数参数属性 `constructor(public x: number)`）；
   - `generic_contract_mismatch`：泛型函数/组件 props 契约类型不匹配。
4. **JS Compiler API 解耦自动探针（`js_api_audit`）**：
   - 自动检测两件事并写入报告：
     1. 隔离安装的 `tsgo` 包目录内是否提供 `lib/typescript.js`；
     2. `<isolated-tsgo-bin> -p apps/web/tsconfig.browser.json --listFilesOnly`（以及其余 3 个 `tsconfig.*.json`）返回的文件集，与当前 `tsconfig-project-coverage.test.ts` 的 `ts.parseJsonConfigFileContent` 输出是否逐文件完全一致。
   - 若一致，即证明 `tsconfig-project-coverage.test.ts` 在 Phase 5B 可零风险脱离 `typescript` JS API；同时记录 `dependency-cruiser` 脱离 `typescript.js` 的实测验证结果（在独立子进程以默认/无 TS loader 配置试跑 `dependency-cruiser --dry` 对比结果）。

---

## 4. Track 3：`tach`（Rust）影子可行性、43 契约映射与 `check_architecture_smells.py` 拆分盘点

### 4.1 当前代码库审计事实（`main@916168adb`）

- **`.importlinter`（695 行，43 条契约）结构全景**：
  - `layers`（1 条）：`layered-architecture`；
  - `acyclic_siblings`（1 条）：`acyclic-packages`；
  - `forbidden`（41 条）：覆盖核心层隔离（`kernel` / `platform`）、能力包边界（`data` / `features` / `strategy` / `portfolio` / `risk` / `execution` / `backtest`）、研究/生产隔离（`analysis`）、`agent` 隔离、`apps` / `application` 边界、`R8` CQRS 隔离（6 条）、`data` 内部 `storage` / `sources` 子域隔离（10 条）。
  - **关键红线不变量（`.importlinter:30`）**：`exclude_type_checking_imports = false`。根 `AGENTS.md` 明确要求“不能用 re-export、`TYPE_CHECKING` 或延迟导入掩盖循环依赖”。而 `tach` 默认 `ignore_type_checking_imports = true`——若影子配置不显式反转该开关，将出现灾难性漏检！
- **`scripts/architecture/check_architecture_smells.py`（3,050 行）职责拆解清单**：

| 归属方向 | 现有类 / 函数（精确行号） | 规模 | Phase 5B 去向 |
|---|---|---|---|
| **可迁移至 `tach` 声明式模块/接口规则** | `CompositionImportAllowance`（L43）、`ApplicationAnalysisWiringAllowance`（L51）、`CrossPackageExport`（L1898）、`check_application_analysis_import_allowlist`（L1989）、`check_apps_non_registry_capability_imports`（L2072）、`check_cross_package_exports`（L2676） | ~1,730+ 行（大量手工白名单表与 AST 导包遍历） | 以 `tach.toml` 的 `[[modules]]`、`depends_on`、`strict = true` 与 `[[interfaces]]` 声明替代 |
| **必须保留在瘦身后 `<300` 行 Ditto 领域语义检查器** | `check_missing_init_py`（L1929）、`check_missing_dunder_all`（L1959）、`check_execution_no_simulation_ownership`（L2006）、`check_execution_sqlite_legacy_not_extension_point`（L2017）、`check_application_provider_no_environment_reads`（L2257）、`check_experiment_source_no_type_checking`（L2294）、`check_process_provider_wiring_only`（L2355）、`check_external_package_metadata`（L2836）、`check_runtime_package_versions_removed`（L2888）、`check_package_metadata`（L2933） | 9 项业务/工程语义规则（非 import 拓扑检查） | 保留在精简后的 `check_architecture_smells.py`，不被 `tach` 替代 |

### 4.2 为什么 Batch 5A 先做“影子验证 + 映射审计”，Phase 3 后再定稿生产 `tach.toml`

Phase 1B–3（`local-175`–`local-177`）将大幅瘦身 `packages/data`、`packages/analysis` 与 `packages/strategy`（移除多个 `data.storage` / `data.sources` 子域和冗余模块）。在 Batch 5A 阶段：
- **要证明**：`tach` 的性能收益（目标 `<2s` vs 现有 `task arch-check` ~37s）、`ignore_type_checking_imports = false` 的真实阻断力、传递禁止契约的等价表达方式、`[[interfaces]]` 对 `CrossPackageExport` 的替代能力；
- **不浪费**：不在 `.importlinter` 旁平行维护一套每次重构都要双改的 43 契约强阻断规则，避免制造双权威维护负担。

### 4.3 `tooling/quality/shadow/tach.shadow.toml` 与 `tach_shadow.py` 实现要点

1. **影子配置骨架（`tooling/quality/shadow/tach.shadow.toml`）**：
   - 显式声明：
     - `exact = false`（或在验证严格闭包模块上设置 `strict = true`）；
     - **`ignore_type_checking_imports = false`**（强制与 `.importlinter:30` 对齐，并由单元测试锁死）；
     - **`forbid_circular_dependencies = true`**（对应 `acyclic-packages`）；
     - `source_roots` 列出全部 13 个 `packages/*/src` + `apps/backend/src`；
   - 顶层 13 个包（`ditto_kernel`、`ditto_platform`、`ditto_data`、`ditto_features`、`ditto_strategy`、`ditto_portfolio`、`ditto_risk`、`ditto_execution`、`ditto_backtest`、`ditto_analysis`、`ditto_application`、`ditto_agent`、`ditto_backend`）完整声明封闭的 `depends_on` 有向无环图，并抽样编码 3 组精细子模块规则作为可行性样板：
     - `ditto_application.{queries,commands,builders,processes}`（对应 6 条 R8 CQRS 契约）；
     - `ditto_features.expression` / `ditto_features.materialization`（对应 `features-expression-no-materialization`）；
     - 1 组 `[[interfaces]]` 样板（例如为 `ditto_kernel` 或 `ditto_risk` 声明公开导出面，验证 `tach` 拦截绕过公开接口直接导入私有子模块的能力）。
2. **43 契约逐条等价性对照表（内嵌于 `tach_shadow.py` 静态审计）**：
   - 运行时解析根 `.importlinter`，对 43 条契约逐条标注映射模式：`direct_allowlist_closed`（封闭 `depends_on` 直接覆盖）、`transitive_closure_verified`（需确认无中转包桥接绕过）、`subpackage_module_split`（Phase 5B 需拆子模块）或 `interface_rule`（需用 `[[interfaces]]`）；
   - **重点核验“传递禁止 vs 直接允许”差异**：`import-linter` 的 `forbidden` 默认拦截传递依赖（`A -> B -> C`），而 `tach` 的 `depends_on` 校验直接依赖；当全图封闭声明 `depends_on` 时，若 `B` 允许依赖 `C` 且 `A` 允许依赖 `B`，则 `A` 仍会传递依赖 `C`——`tach_shadow.py` 自动读取 `tach.shadow.toml` 构建有向图并计算传递闭包，**程序化校验每一条 `.importlinter` 传递 `forbidden` 契约在 `tach` 依赖图中是否仍成立**，把任何潜在中转桥接漏洞在 Batch 5A 直接暴露出来！
3. **4 类自动化合成违规注入探针**（在临时副本/临时工作区覆盖层中运行 `uvx --from "tach==<pin>" --no-build tach check`，绝不修改真实工作区）：
   - `kernel_reverse_import`：`ditto_kernel` 新增 `import ditto_platform`；
   - `cross_capability_import`：`ditto_strategy` 新增 `import ditto_data`；
   - `type_checking_hidden_cycle`：在 `if TYPE_CHECKING:` 块内构造隐蔽循环依赖（专项验证 `ignore_type_checking_imports = false` 真实生效，而非默认放行）；
   - `interface_private_bypass`：消费方绕过 `[[interfaces]]` 白名单直接导入被保护包的私有子模块。
   - 同步记录 `task lint-imports` + `check_architecture_smells.py` 基线耗时与 `tach check` 耗时（验证目标 `<2s`）。

> **命令行兼容注意**：`tach check` 若在当前版本仅识别工作区根目录 `tach.toml` 而不接受 `--config` 路径，则 `tach_shadow.py` 在临时副本目录（或通过 symlink 全部 `packages/`/`apps/` + 复制 `tach.shadow.toml` 为 `<tmp>/tach.toml`）内执行 `tach check`，始终保持仓库根目录零临时文件、零 `tach.toml` 残留！

---

## 5. 独立非阻断 CI 工作流与 2 周切换门（Go/No-Go）标准

### 5.1 `.github/workflows/toolchain-shadow.yml` 精确设计

- **工作流级约束**：
  - `name: Toolchain Shadow Benchmark`
  - `permissions: { contents: read }`（满足 `test_repository_policy.py:854`）
  - `on`:
    - `push`: `branches: [main]`（每次 `main` 合入都采点，无 `paths` 过滤，满足 `test_repository_policy.py:855-859`）
    - `schedule`: `cron: "17 2 * * *"`（每日 UTC 02:17 采点，即使无提交也连续覆盖 2 周周期）
    - `workflow_dispatch`: 输入参数 `track`（`all` / `ty` / `tach` / `tsgo`，默认 `all`）与 `include_fault_probes`（boolean，默认 `true`）
  - `concurrency`:
    - `group: toolchain-shadow-${{ github.ref }}`
    - `cancel-in-progress: true`（此工作流纯观测、非阻断、不喂给 `release.yml` 与 `DEEP_LAYER_MERGE_FREEZE`，允许取消旧冗余运行节省 runner 配额）
- **并行双 Job 拓扑**：

| Job | Runner & Setup | 执行内容 | 产物与汇总 |
|---|---|---|---|
| `python-shadow` | `ubuntu-latest` + `actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1`（`fetch-depth: 1`）+ `./.github/actions/setup-toolchain`（`workspace: python`） | 依次执行 `uv run --no-sync python -m tooling.quality.shadow --track ty --output-dir .cache/toolchain-shadow` 与 `--track tach`（步骤设 `continue-on-error: true` 以便差异在 UI 中显式可见但不把工作流误报为阻断事故，且确保两者互不短路） | 汇总写入 `$GITHUB_STEP_SUMMARY` 对比表；上传 `toolchain-shadow-python-${{ github.run_id }}`（`retention-days: 30`） |
| `web-shadow` | `ubuntu-latest` + `actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1`（`fetch-depth: 1`）+ `./.github/actions/setup-toolchain`（`workspace: web`） | 直接执行 `python3 -m tooling.quality.shadow --track tsgo --output-dir .cache/toolchain-shadow`（YAML 中不出现 `"bun install"` / `"bun run"`，完全符合 `test_repository_policy.py:821-822`） | 汇总写入 `$GITHUB_STEP_SUMMARY` 对比表（含 `js_api_audit` 结论）；上传 `toolchain-shadow-web-${{ github.run_id }}`（`retention-days: 30`） |

- **文档同步**：在 `.github/workflows/README.md` 末尾新增简短说明，登记 `toolchain-shadow.yml` 属于 Phase 5A 只读观测工作流，不进 Required Checks、不操作 `DEEP_LAYER_MERGE_FREEZE`。

### 5.2 Phase 5B 切换准入量化门（Go/No-Go Rubric）

2 周观测窗口期满且 Phase 3（`local-177`）合入后，仅当下列指标逐项签字达标，方可启动 Batch 5B 正式替换；任意单项不达标则对应工具保持现网并记录延期原因到 `local-180.md`（三条工具链彼此可独立决定是否切换）：

| 工具 | 观测窗口要求 | 正确性与对等硬门 | 性能目标 | 附带解锁前提 |
|---|---|---|---|---|
| **Astral `ty`** | CI `toolchain-shadow` 连续运行 **≥14 自然日** 且覆盖 **≥10 个不同 `main` SHA** | 0 次工具崩溃；5/5 必备合成故障探针全部双报（`Protocol` / 严格 `None` / strict 泛型 / `tooling/` / 多余 `type: ignore`）；`pyright_only_missed` 分拣后 **0 处真实漏报**；`ty_only_extra` 全部分拣完毕（误报已收敛或真实 bug 已修）；`typings/` 零 stub 解析错误 | 全仓 `<2s`（现网 `basedpyright` ~15s） | 明确 `reportImplicitStringConcatenation` 由 `ty` 还是 Ruff `ISC002` 承接 |
| **TS 7.0（`tsgo`）** | ≥14 日连续记录（或 ≥5 次跨 PR 变更实测） | 4 个 `tsconfig.*.json` 诊断与 TS 6.0.2 零真实漏报；5/5 严格语义探针全部命中（含 `exactOptionalPropertyTypes`、`noUncheckedIndexedAccess`、`noPropertyAccessFromIndexSignature`、`erasableSyntaxOnly`） | 全量类型检查 `~3s`（现网 `tsc` ~30s） | 3 处 JS Compiler API 消费点（`dependency-cruiser-typescript-loader.mjs` 及其测试、`tsconfig-project-coverage.test.ts`）均有经实测验证的解耦落地方案 |
| **`tach`** | 与 `main` 同步通过连续观测 + Phase 3 后新包拓扑复核 | 4/4 合成违规探针全部拦截（尤其 `if TYPE_CHECKING:` 隐蔽循环与 `[[interfaces]]` 私有导入绕过）；43 条 `.importlinter` 契约（含传递禁止语义）在闭包审计中无盲区 | 全仓 `<2s`（现网 `task arch-check` ~37s） | Phase 3 瘦身完成，`check_architecture_smells.py` 9 项领域语义保留清单确认无遗漏 |

---

## 6. 验收测试矩阵、策略护卫联动与风险清单

### 6.1 单元测试清单（`tooling/quality/tests/test_toolchain_shadow.py`）

单测全部离线、秒级完成、不依赖网络下载 `ty`/`tach`/`tsgo`：

1. **配置防漂移测试**：
   - `ty.shadow.toml` 的 `[environment].extra-paths` 必须包含 `"typings"` 及全部 13 个工作区 `src` 根（与 `pyproject.toml:399-413` 严格同步）；
   - `ty.shadow.toml` 的 `[src].exclude` 包含 `scripts/{evidence,ops,benchmarks,acceptance}` 与测试排除项；
   - `ty_shadow` 测试层目录加载器直接从 `pyright.tests.json` 读取全部 19 个字面目录；
   - `tach.shadow.toml` 必须显式设置 `ignore_type_checking_imports = false` 与 `forbid_circular_dependencies = true`，且 `source_roots` 与磁盘 13 个 `src` 根完全一致；
   - `pins.json` 必须全部为精确版本（拒绝 `latest`、`*`、`^`、`~`、`>=`）。
2. **解析与归类逻辑测试**：
   - 使用模拟 JSON/文本样本测试 `basedpyright` JSON、`ty --output-format gitlab`、`tsc`/`tsgo` 诊断输出解析器，验证 `matched_by_location` / `candidate_only_extra` / `baseline_only_missed` 归类准确；
   - 测试传递禁止闭包核对器能准确抓出“中转模块桥接导致传递禁止失效”的构造用例；
   - 测试 `shadow-summary-*.md` 渲染在 `pass`、`drift`、`tool_error` 三种状态下均稳定输出完整表格。
3. **CI 隔离红线守卫**：
   - 断言 `.github/workflows/toolchain-shadow.yml` 存在且顶层 `permissions == {"contents": "read"}`；
   - 断言 `ci.yml`、`deep-ci.yml`、`release.yml` 均未引用 `toolchain-shadow`；
   - 断言 `toolchain-shadow.yml` 中不包含 `DEEP_LAYER_MERGE_FREEZE`。

### 6.2 实施后验证顺序

```bash
# 1. 新增单测 + 全部仓库/类型/覆盖率策略护卫
uv run --no-sync pytest \
  tooling/quality/tests/test_toolchain_shadow.py \
  tooling/quality/tests/test_type_gate_coverage.py \
  tooling/release/tests/test_repository_policy.py \
  tooling/release/tests/test_codecov_policy.py

# 2. 确认新增 tooling/quality/shadow/*.py 通过生产 basedpyright 与 Ruff
task type-all
uv run --no-sync ruff check tooling/quality/shadow tooling/quality/tests/test_toolchain_shadow.py

# 3. 确认 Harness 校验零回归
task harness-check

# 4. 本机实跑三条影子 Track 并检查工作区零污染
uv run --no-sync python -m tooling.quality.shadow --track all --output-dir .cache/toolchain-shadow
git status --short   # 除预期新增文件外，不得出现锁文件、tsbuildinfo、tach.toml 等脏文件

# 5. 推送前完整本地验证
task verify-push --full
```

**合入后首跑核验**：PR 经维护者手动合并到 `main` 后，手动触发一次 `workflow_dispatch`（或等待首次 `main` push 运行），核验 `Toolchain Shadow Benchmark` 的 Job Summary 表格与两个 artifact 均正常产出，并将首个基线耗时与 Run 链接记录回 `local-180.md`，正式开启 2 周观测计时。

### 6.3 关键风险与缓解表

| 风险 | 触发机制 | 缓解措施 |
|---|---|---|
| **无意破坏 `test_repository_policy.py` 或 `test_codecov_policy.py`** | 在 `ci.yml` 插入影子 job/步骤，或在 `toolchain-shadow.yml` 写入字面 `"bun run"` / `paths:` 过滤 / 未 pin SHA | 独立工作流 + 顶层只读权限 + 无 `paths` + 40 位 SHA + Python 驱动子进程（YAML 无 `"bun run"`） |
| **`tach` 静默放行 `if TYPE_CHECKING:` 循环导入** | `tach` 默认 `ignore_type_checking_imports = true`，违背 `.importlinter:30` 与根 `AGENTS.md` 红线 | `tach.shadow.toml` 显式写死 `ignore_type_checking_imports = false` + 单测锁死 + `type_checking_hidden_cycle` 注入探针实测 |
| **`tach` 直接依赖模型漏掉 `.importlinter` 传递禁止契约** | `A -> B -> C` 在直接允许表下可能绕过原 `forbidden(A -> C)` | `tach_shadow.py` 对 `tach.shadow.toml` 计算有向图传递闭包，逐条对比 43 条 `.importlinter` 契约 |
| **`tsgo` 切掉 JS Compiler API 导致 Web 架构检查崩溃** | `dependency-cruiser-typescript-loader.mjs` 与 `tsconfig-project-coverage.test.ts` 强依赖 `typescript.js` | Batch 5A 设立专项 `js_api_audit` 探针，前置验证 `--listFilesOnly` 与 `dependency-cruiser` 替代方案，未验证通过不放行 Phase 5B |
| **影子评测污染 `uv.lock` / `bun.lock` / `.tsbuildinfo` / 根 `tach.toml`** | 工具在仓内写缓存或依赖 | `ty`/`tach` 经 `uvx --no-build`、`tsgo` 装入 `.cache/toolchain-shadow/` 隔离目录、`tach` 在临时覆盖层执行；验收强制 `git status --short` 零脏文件 |
| **上游 `ty`/`tsgo`/`tach` 预览版网络故障或版本漂移** | CI 拉取浮动版本导致不可复现或红灯噪音 | `pins.json` 精确版本钉死；工作流完全独立非阻断；工具拉取失败记为 `status: "tool_error"` 写入汇总，绝不影响开发主干 |
| **隐式字符串拼接检查在未来切 `ty` 时悄悄丢失** | 当前仅 `basedpyright` 开 `reportImplicitStringConcatenation = "error"`，Ruff 未开 `ISC` | Track 1 专设 `implicit_string_concat` 探针记录结果，并在切换门中强制要求给出 Ruff `ISC002` 承接决策 |
