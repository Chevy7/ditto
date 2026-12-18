# Phase 0（`local-179`）分批次实施落地计划

- **日期**：2026-12-11
- **对应票据**：[local-179](../evidence/734-local-handoff/local-tickets/local-179.md)（总纲父票 [local-173](../evidence/734-local-handoff/local-tickets/local-173.md)）
- **设计依据**：[Ditto 工程底座、AI Coding Harness、CI/CD 与测试体系现代化蓝图](../design/2026-12-11-ditto-engineering-devops-blueprint.md) · [ADR 0010](../adr/0010-polyglot-monorepo.md) · [ADR 0011](../adr/0011-ci-verification-scope.md) · [ADR 0015](../adr/0015-main-push-evidence-verification.md) · [ADR 0021](../adr/0021-lean-two-tier-data-lake-and-quant-platform-simplification.md)
- **文档定位**：本文件是 `local-179` 拆分为 **Batch 0A / 0B / 0C** 三个独立可合并 PR 的细化施工蓝本；遵循 [plans README](README.md)，不在此复制票据状态或进度表，认领、SHA 证据与交接记录统一写回 `local-179.md`。

---

## 0. 三批次编排总览与前置授权点

### 0.1 批次切分与依赖

```text
Batch 0A (本地 Harness / 静态与测试盲点 / 本地覆盖率引擎 / 身份与依赖卫生)
   │  先修活本机护栏，使后续所有改动运行在零静默失效的本地检查之上
   ▼
Batch 0B (闭合 #538 main 深度层 7 天盲区 / 并发防取消 / 覆盖率与快照入 CI / CI 按 workspace 提速)
   ├──► Batch 0C (release.yml 单源化修 ./ tar Bug / Docker Compose & Debian 13 基座 / Renovate 补全)
   └──► [可提前并行] local-180 Batch 5A (CI 非阻断 ty 影子诊断对比)
```

| 批次 | 推荐分支 / Worktree | 对应 `local-179` 交付项 | 核心产出 | 合并前依赖 |
|---|---|---|---|---|
| **Batch 0A** | `codex/local-179-batch-0a-harness-hygiene` | 交付项 1、4、5（非 Renovate 部分） | 拆分 `interactive.py`/`policy.py`/`runner.py`；修 Codex 3.9 崩溃与 6 绕过/2 误杀；双栈 Biome Hook；`module_graph` 3 漏洞；落地 `coverage_gate.py`；清零 `tooling/`+核心 `scripts/` 35 类型错；修 `TID251`/`--snapshot`/`*.type-test.ts`；统一 `Chevy7/ditto` 与依赖/权限卫生 | 无（立即可开） |
| **Batch 0B** | `codex/local-179-batch-0b-ci-closure-speedup` | 交付项 2（CI 部分）、3（CI 提速部分） | `main` push 真实执行适用深度车道；`cancel-in-progress` 仅限 PR；`coverage_gate.py` 与 `@pytest.mark.snapshot` 入 CI；`toolchain.py --workspace` 隔离安装；删纯后端 `web-build`；`deep-ci` 单次共享 `web-dist`；浅克隆与增量 `gitleaks`；`slow_test_gate.py` 复用 `markers.json`；macOS `libomp` 缓存 | Batch 0A 已合并 |
| **Batch 0C** | `codex/local-179-batch-0c-release-docker-renovate` | 交付项 2（Release 部分）、3（Docker 部分）、5（Renovate 部分） | `release.yml` 删 130 行重复 bash 统一委托 `artifact_gate`；修 `./ditto-build-metadata.json` 必挂 Bug；补 `deep-ci`/无冻结前置门、Web SBOM Trivy 与全 5 制品 Attestation 校验；新增 `container_runner.py` 修 `ditto-job` 无 `/bin/sh` 必崩；统一 Debian 13 基座与依赖缓存层；Renovate 覆盖 `pre-commit` 与 5 个安全镜像 | Batch 0B 已合并 |

### 0.2 维护者已确认的高风险授权与裁决记录（2026-12-11，依根 `AGENTS.md`）

1. **Batch 0A（已授权）**：
   - `.codex/hooks.json` 切换指向 `tooling/agent_harness/interactive.py`（改后由 Codex 宿主正常提示重审信任，不改写用户信任配置、不使用 bypass）。
   - `.github/CODEOWNERS` 由 `@ChevyWang` 统一替换为 `@Chevy7`；仓库默认标识与模板统一为 `Chevy7/ditto`。
   - 依赖与锁文件清理/对齐（实施时持 `integrator-lease`）：清理 8 个死依赖、补齐 `apps/backend` `httpx`、统一根 TypeScript 至 `~6.0.2`、对齐 `@tanstack/react-router` 三包精确版本并更新 `uv.lock` / `bun.lock`。
   - **`scripts/` 类型门范围裁决（已定案）**：Batch 0A **显式排除**计划在 Phase 3 退役/清理的 `scripts/{evidence,ops,benchmarks,acceptance}/`（52 处历史一次性脚本报错），全量纳管并清零 `tooling/`（15 错）+ `scripts/architecture/check_architecture_smells.py`（20 错）= **精确 35 错** + 顶层 `scripts/{type,test,analyze_slow_tests}.py`。
2. **Batch 0B（已授权修改 CI，Token 状态实施前核实）**：
   - 授权修改 `.github/workflows/{ci,deep-ci,security}.yml` 与 `.github/actions/setup-toolchain/action.yml`。
   - 实施前核实仓库 Secret `DITTO_AGENT_PAT`（或最小权限 GitHub App，含仓库 Actions Variables 读写权限）是否已就位：若已就位则同步将 `403` 降级恢复为 fail-closed `exit 1`；若尚未配置，则先合入盲区闭合与提速改动、待 Token 就位后再切换 `403 -> exit 1`，避免砖死合并门。
3. **Batch 0C（已授权）**：
   - 授权重构 `.github/workflows/release.yml`（委托 `artifact_gate` 单源执行 + 补前置门与全 5 制品 Attestation 校验）及 `deploy/docker/Dockerfile` 基础镜像统一升级至 Debian 13 `python:3.13.14-slim-trixie@sha256:...`。

---

## 1. Batch 0A · 本地 AI Coding Harness、静态/测试盲点、覆盖率门引擎与身份依赖卫生

### 1.1 目标与约束

- 让 Codex（macOS 系统 Python 3.9.6）与 ZCode（`.venv` Python 3.13）的 `PreToolUse`/`PostToolUse`/`Stop` 100% 真实生效、双栈对等（Python Ruff + Web Biome）。
- 消除 6 项实测绕过、2 项误杀、租约续期 TOCTOU、Web 阶梯 `routeTree.gen.ts` 竞态与 `module_graph.py` 3 处选测漏洞。
- 落地无外部 SaaS 依赖的 `tooling/quality/coverage_gate.py`（纯 stdlib，确保 Batch 0B 中无 `.venv` 的 Web CI job 也能直接调用）与全套单元测试。
- 修复 `TID251`、`extraPaths`/`pythonpath`、`scripts/type.py`、`scripts/test.py`、`*.type-test.ts`、35 个 `tooling/`+核心 `scripts/` 类型报错以及仓库身份/依赖/权限卫生。

### 1.2 逐模块精确改动清单

#### A1. 拆分 `tooling/agent_harness/hook.py`（2,294 行）为三层无环模块

遵循根 `AGENTS.md`（“消费者从定义符号的源包/叶模块导入；循环依赖通过修正边界解决，不能用 re-export、TYPE_CHECKING 或延迟导入掩盖”），建立单向依赖 DAG：

```text
repository_policy.py (stdlib, Py3.9+) ──┐
lease.py (stdlib, Py3.9+) ──────────────┼──► policy.py (stdlib, Py3.9+)
                                        │       ├──► interactive.py (stdlib, Py3.9+, <30ms)
                                        │       ├──► impact_scope.py (Py3.13)
                                        │       ├──► ci.py (Py3.13)
                                        │       └──► runner.py (Py3.13, imports impact_scope + module_graph + policy)
                                        │               └──► pre_push.py (Py3.13)
```

| 目标文件 | 精确改动内容 |
|---|---|
| **新增** `tooling/agent_harness/policy.py` | 1. 严禁任何第三方库及 Python 3.10+ 运行时特性（仅用 `from __future__ import annotations` + stdlib，兼容 macOS 系统 Python 3.9.6；`isinstance` 不写 `X \| Y` 联合语法，改用 `(X, Y)` 元组）。<br>2. **词法与 here-string 修复**：`_SHELL_WORDS`（原 `hook.py:133`）将 `<<<` 放在 `<<-?` 之前（`<<<\|<<-?`），使 `jq ... <<<"$var"` 识别为 here-string 而非未加引号的 heredoc。<br>3. **统一命令包装剥离 `_strip_command_wrappers(tokens)`**：连续剥离前导 `KEY=VAL` 环境变量赋值、`env`（含 `-i`/`-u VAR`/`VAR=VAL`）、`command`（含 `-p`/`-v`），对命令名取 `Path(token).name`（拦截 `/usr/bin/pip`、`/usr/local/bin/npm` 等路径前缀）。<br>4. **闭合命令策略 6 绕过**：<br>   - `_git_violation`：仅在 `commit` 子命令拦截 `-n` 与组合短旗标（如 `-nm`、`-an`，排除 `--` 后参数；注意 `git push -n` 语义是 `--dry-run`，切勿误杀 `push -n`），与 `--no-verify` 等价；<br>   - `_javascript_package_violation`：改用 `_strip_command_wrappers`，闭合 `NODE_ENV=prod npm install`、`NODE_ENV=prod npx ...`；<br>   - 新增 `_python_package_violation(tokens)` 替代原 `re.match`（原 `hook.py:322-332`，同时消除对 `command` 的重复分词）：经 `_strip_command_wrappers` 后识别 `pip`/`pip3`/`pip3.13`、`python`/`python3` `-m pip`、`pixi`、`poetry`、`conda`/`mamba` 的变更子命令，闭合 `FOO=1 pip install`、`pip3 install`、`/usr/bin/pip install`、`env pip install`；<br>   - `_command_after_executable`、`_generator_arguments` 与 `_known_command_write_targets`：补齐 `uv` 全局及 `uv run` 带值选项跳过表（`--python`/`-p`、`--with`、`--with-editable`、`--with-requirements`、`--directory`、`--cwd`、`--group`、`--extra`、`--package`、`--from`、`--env-file`、`--index` 等），同时闭合 `uv --python 3.13 add polars` 与 `uv run --no-sync --python 3.13 python -m tooling.contracts.export_openapi --write` 两类绕过；<br>   - `_direct_write_targets`：解析 `cp`/`mv`/`install` 的 `-t DIR` / `--target-directory DIR` / `--target-directory=DIR`，将其作为写目标纳入受保护路径校验。<br>5. **路径分类与清除 7 处死分支**：<br>   - 清除 `_redirection_targets` 行 376–379 的 2 处不可达分支（`>>x` / `>x`：`_SHELL_WORDS` 永远将 `>>`/`>` 单独切词，加引号字面量 `redirect=False` 已在行 372 跳过）及死常量 `APPEND_REDIRECT_PREFIX_LENGTH`；<br>   - 清除 `_is_harness` 行 793–801 中被 `_ROOT_GATE_PATHS` 和 `_material_category` 永久遮蔽的 4 处冗余分支（`Taskfile.yml`/`.pre-commit-config.yaml`、`AGENTS.md`、近端 `*/AGENTS.md`、`docs/engineering/agent-harness.md`）；<br>   - 清除 `_path_categories` 行 1003–1008 对 `docs/` 及 `.md`/`.rst` 的重复分支（仅保留 `deploy/**/*.txt`）；<br>   - 修复 `_is_test(path)`（原 `hook.py:805-810`）：删除 `Path(path).name.startswith("test_")`，严格按 `"/tests/" in path or path.startswith("tests/")` 判定，避免 `packages/*/src/**/test_*.py` 被误判为测试而跳过 PIT。 |
| **新增** `tooling/agent_harness/interactive.py` | 1. 仅导入 `policy`、`lease` 与 stdlib，零第三方依赖，兼容 Python 3.9+，目标冷启动 `<30ms`；专责 `--event pre-tool\|post-tool\|stop`。<br>2. **PreToolUse 标准拒绝协议**：新增 `_deny(reason: str)`，统一输出 `{"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny", "permissionDecisionReason": reason}}`（替换原 `hook.py:695,703,2189,2226,2257` 的旧版 `{"decision": "block", "reason": ...}`）。<br>3. **消除 `apply_patch` 正则误杀**：`extract_edited_paths` 仅在 `payload.get("tool_name") == "apply_patch"` 时对 `tool_input["command"]` 运行 `^\*\*\* (?:(?:Add\|Update\|Delete) File\|Move to):` 匹配，绝不对 `Bash` heredoc 误触发。<br>4. **双栈对等 `PostToolUse`**：<br>   - `.py` 文件：保持限时 5s 调用 `.venv/bin/ruff format <files>`；<br>   - `.ts`/`.tsx`/`.css`/`.json` 文件（限定 `apps/web/`、`tests/` 与根受 Biome 管控文件，跳过生成目录 `apps/web/src/api/generated/` 与 `routeTree.gen.ts`）：限时 5s 调用 `apps/web/node_modules/.bin/biome format --write <files>`（复用同一 POSIX 进程组超时回收 `_terminate_formatter`，缺失二进制或超时输出非阻断 `additionalContext`）。 |
| **新增** `tooling/agent_harness/runner.py` | 1. 承接原 `hook.py` 下半部 `check-changed`、`affected_plan`、`run_affected`、`verification_commands` 与 `verification_decision`。<br>2. **统一环境变量净化 `sanitized_environment(root)`**：合并原 `pre_push.py:169-180` 与 `hook.py:1994-1999`，同时剥离 `git rev-parse --local-env-vars` 并注入 `PYTHON_KEYRING_BACKEND=keyring.backends.null.Keyring` 与 `_TYPER_FORCE_DISABLE_TERMINAL=1`。<br>3. **修复 `_web_steps`（原 `hook.py:1644-1668`）竞态与双跑 Biome**：在并发静态步前插入前置准备步 `web-routes-generate`（仅当 `apps/web/src/routeTree.gen.ts` 缺失或需刷新时执行一次，且 `web-type` 并发阶段不与 `web-architecture`/`web-lint` 争写）；同步移除 `apps/web/package.json:20` `arch:check` 中重复的 `bun run lint &&`（`web-lint` 已在 `web-static` 与 `_web_steps` 中独立执行，消除双跑 Biome）。<br>4. **修复非 `.py` 生产资产下游漏选（原 `hook.py:1492-1504` `_widened_trees`）**：对非 `.py` 非文档的生产文件（如 `packages/data/src/**/schema.sql`、`apps/backend/src/**/*.j2`、非测试 `.json`），改调 `impact_scope.plan_backend_scope(non_py_prod, graph=..., usage=...)` 将 `closure_owners` 与 `usage_owners` 的全部 `tests/` 纳入选测范围（而不再仅选直接 owner）。 |
| **删除** `tooling/agent_harness/hook.py` | 彻底移除巨石文件，无残留 re-export 包装层。 |
| **修改** `tooling/agent_harness/impact_scope.py`<br>`tooling/agent_harness/ci.py`<br>`tooling/agent_harness/pre_push.py`<br>`tooling/agent_harness/replay.py` | - `impact_scope.py:407`：移除函数内 `# noqa: PLC0415` 延迟导入，改为模块顶层 `from tooling.agent_harness.policy import classify_diff`。<br>- `ci.py:19`：改从 `tooling.agent_harness.policy` 导入 `classify_diff`。<br>- `pre_push.py:19-27`：改从 `policy` 导入 `classify_diff`，从 `runner` 导入 `AffectedPlan`/`affected_plan`/`needs_full_check_fallback`/`prepare_fast_lane`/`run_affected`/`sanitized_environment`/`verification_commands`，删除本地重复 `_sanitized_environment()`。<br>- `replay.py:25`：改从 `policy` / `runner` 直接导入所需符号。 |
| **修改** `.codex/hooks.json`<br>`.zcode/config.json`<br>`tooling/agent_harness/validate.py`<br>`Taskfile.yml` | - `.codex/hooks.json` 与 `.zcode/config.json`：命令目标由 `tooling/agent_harness/hook.py` 更新为 `tooling/agent_harness/interactive.py`，`PostToolUse` `statusMessage` 更新为 `"Formatting edited Python and Web files"`。<br>- `validate.py:89-98,313,448`：校验目标同步指向 `tooling/agent_harness/interactive.py`。<br>- `Taskfile.yml:124`：`check-changed` 改为 `uv run --no-sync python -m tooling.agent_harness.runner --event check-changed {{.CLI_ARGS}}`。 |

#### A2. `lease.py` 续租 TOCTOU 闭合与生成器命令补全

| 目标文件 | 精确改动内容 |
|---|---|
| `tooling/agent_harness/lease.py` | 1. **闭合续租 TOCTOU（行 463–490）**：在 `authorize_paths` 读取 `metadata.lease_path` 与 `metadata.identity_path` 时包裹 `with _shared_guard(metadata):`，防止 `acquire_lease` 刚替换完 `lease_path`、尚未替换 `identity_path` 时并发 `PreToolUse` 误报 `LeaseConflict`。<br>2. **补全 `_GENERATOR_COMMAND_REGISTRY`（行 74–110）与 `_GENERATOR_PATH_REGISTRY`（行 68–72）**：<br>   - `routes:generate` / `apps/web/scripts/generate-route-tree.mjs` / `scripts/generate-route-tree.mjs`（`requires_write_flag: False`，目标 `("apps/web/src/routeTree.gen.ts",)`）；<br>   - `build:tokens` / `apps/web/scripts/export-tokens.ts` / `scripts/export-tokens.ts`（`requires_write_flag: False`，注意 `export-tokens/index.ts:43` 写入 `apps/web/dist/tokens`，同步将 `"apps/web/dist/tokens/"` 加入 `_GENERATOR_PATH_REGISTRY` `design-token` 的 `prefixes` 或以 `"apps/web/scripts/export-tokens.ts"` 作为受保护资源锚点；另注意 `export-tokens.ts --check` 亦会执行管线，确认其是否写入磁盘后再决定是否对 `--check` 放行）。<br>3. 核验 `lease.py` 自身保持 Python 3.9+ 兼容（行 125–130 已有 `_UTC` 3.9 回退，确认 `from __future__ import annotations` 下无 3.10+ 运行时类型判断）。 |

#### A3. `module_graph.py` 选测漏洞修复

| 目标文件 | 精确改动内容 |
|---|---|
| `tooling/agent_harness/module_graph.py` | 1. **闭合自改动 `opaque` 漏判（行 1051–1054）**：将 `affected_all = (set(changed) & set(graph.facts)) | affected` 抽为局部变量，同时用于返回 `affected=tuple(sorted(affected_all))` 与 `opaque=graph.incomplete or any(graph.facts[path].opaque for path in affected_all if not is_test_side(path))`。<br>2. 确认 `is_test_path` / `is_test_side` 同样不因 `src/test_*.py` 误判（与 `policy._is_test` 一致）。 |

#### A4. 双栈 `pre-commit` 与静态/测试盲点清零

| 目标文件 | 精确改动内容 |
|---|---|
| `.pre-commit-config.yaml` | 1. 在 `repo: local` 中新增 `biome-check`（`entry: apps/web/node_modules/.bin/biome check --no-errors-on-unmatched`、`files: ^(apps/web/(src\|scripts)\|tests)/.*\.(ts\|tsx\|js\|mjs\|css\|json)$`、排除 `apps/web/src/api/generated/` 与 `routeTree.gen.ts`）。<br>2. 扩展 `basedpyright-src` 的 `files` 正则（或新增 `basedpyright-tooling`），使改动 `tooling/`（非 `tests/`）与核心 `scripts/` 时在提交前即刻执行增量类型检查。 |
| `pyproject.toml`<br>`Taskfile.yml`<br>`tooling/quality/tests/test_type_gate_coverage.py` | 1. `[tool.ruff.lint].select`（行 165–188）加入 `"TID251"`，使第 302–303 行 `banned-api "pandas"` 正式生效；实跑 `task lint` 确认零存量违例。<br>2. `[tool.basedpyright].extraPaths`（行 384–397）与 `[tool.pytest.ini_options].pythonpath`（行 408–422）补齐 `"packages/agent/src"`。<br>3. `[tool.basedpyright].include`（行 328）显式扩展为字面目录清单：`["packages/**/src", "apps/backend/src", "tooling/agent_harness", "tooling/contracts", "tooling/dev", "tooling/quality", "tooling/release", "scripts/architecture", "scripts/type.py", "scripts/test.py", "scripts/analyze_slow_tests.py"]`，并在 `[tool.basedpyright].exclude` 显式排除 `scripts/evidence`、`scripts/ops`、`scripts/benchmarks`、`scripts/acceptance`（已由维护者裁决先排除，随 Phase 3 清理旧脚本）。<br>4. **清零全部 35 个活类型报错**（2026-12-11 实测清单）：<br>   - `scripts/architecture/check_architecture_smells.py`（20 错）<br>   - `tooling/quality/test_shards.py`（4 错：行 137 缺第 4 元组元素 `str` 类型注解、行 434 隐式字符串拼接）<br>   - `tooling/quality/slow_test_gate.py`（4 错：行 403 `frozenset` vs `AbstractSet`/`Set`、行 574/580 隐式拼接、行 635 `dict_values` 转 `list(...)`）<br>   - `tooling/contracts/approved_breaks.py`（3 错：`SafeConstructor.construct_mapping` 重写返回与参数类型）<br>   - `tooling/contracts/check_contract.py`（2 错：隐式字符串拼接）<br>   - `tooling/release/trivy_ignore.py`（2 错：隐式字符串拼接）<br>5. `Taskfile.yml:111`：`harness-type` 升级为 `uv run --no-sync basedpyright tooling/agent_harness tooling/contracts tooling/dev tooling/quality tooling/release {{.CLI_ARGS}}`。<br>6. `tooling/quality/tests/test_type_gate_coverage.py`：新增守卫断言 `tooling/{agent_harness,contracts,dev,quality,release}` 与核心 `scripts/` 均在 `[tool.basedpyright].include` 中，防止未来回退。 |
| `scripts/type.py` | 1. 保留剔除 `--clean`/`--tests`/`--all` 后的剩余参数 `extra_args` 并透传至 `basedpyright` 命令（支持 `task type -- packages/data/src/...` 定点检查）。<br>2. `--all` 模式改用两个 `subprocess.Popen` 并发执行 `basedpyright --warnings` 与 `basedpyright --project pyright.tests.json`，汇总输出并返回 `rc1 or rc2`（缩短全量类型检查墙钟）。 |
| `scripts/test.py` | 1. `--snapshot` 模式（行 54–59）：将报错参数 `--snapshot-update` 改为 `inline-snapshot` 默认只读校验模式（**切勿使用 `--inline-snapshot=disable`，那会禁用断言导致假绿**；直接运行 `pytest -n 0 -m snapshot --strict-markers` 或 `--inline-snapshot=report`，发现漂移即失败）；新增 `--snapshot-fix` 对应 `--inline-snapshot=fix` 供人工有意刷新黄金快照。<br>2. 消除 `-v`/`-q` 冲突（行 32 与行 89）：仅在非 `--fast` 且 `forwarded` 不含 `-q`/`--quiet` 时添加 `-v`。<br>3. 修复默认模式（行 97）并行跑 `serial`/`capacity`：改为 `"-m", "not snapshot and not sandbox_live and not serial and not capacity", "-n", "auto"`（`--unit` 同步排除 `serial`/`sandbox_live`/`capacity`；`serial` 走 `--integration` 或显式 `pytest -m serial -n 0`，`capacity` 走 `task backend-test-capacity`）；同步更新 `tooling/dev/tests/test_test_command.py` 补全全部模式断言。 |
| `apps/web/tsconfig.browser.json`<br>`apps/web/tsconfig.unit.json`<br>`apps/web/vitest.config.ts`<br>`apps/web/src/api/generated-api-paths.type-test.ts` | 1. `tsconfig.browser.json:10`：`exclude` 追加 `"src/**/*.type-test.ts"`，阻止 `vitest` 泄漏进浏览器编译图。<br>2. `tsconfig.unit.json`：`include` 追加 `"src/**/*.type-test.ts"`，保证 `tsc -b` 全量强检两份类型测试文件。<br>3. `vitest.config.ts:46`：`unit` project `include` 改为 `["src/**/*.test.{ts,tsx}", "src/**/*.type-test.ts"]`；`coverage.exclude`（行 64）追加 `"src/**/*.type-test.ts"`。<br>4. `generated-api-paths.type-test.ts`：补充一条轻量 `describe/it` 断言 `const ok: GeneratedApiIncludesRequiredLivePaths = true; expect(ok).toBe(true);`，避免 Vitest 运行纯类型文件时报 `No test suite found`；同时核对 `apps/web/scripts/` 中任何 tsconfig 覆盖测试通过。 |

#### A5. 新增本地权威覆盖率门禁引擎（`tooling/quality/coverage_gate.py`）

> 设计铁律：**零第三方依赖（纯 Python 3.12+ stdlib）**，确保 Batch 0B 中不装 Python `.venv` 的 `web-quality` CI job 也能直接通过系统 `python3 -m tooling.quality.coverage_gate` 执行前端 Patch 90% 门禁。

| 目标文件 | 精确改动内容 |
|---|---|
| **新增** `tooling/quality/coverage_gate.py` | 1. **CLI 接口**：<br>   - `--backend-json <path>`（消费 `coverage.json`，由 `coverage json` 生成）<br>   - `--web-json <path>`（消费 `apps/web/coverage/coverage-final.json`，Istanbul 格式）<br>   - `--branch-baseline <path>`（指向 `tooling/quality/coverage_baseline.json`，格式 `{"backend_branch_pct": <float>}`）<br>   - `--line-floor 0.90`、`--critical-floor 0.90`、`--patch-floor 0.90`（可覆写默认值）<br>   - `--base <git-ref>`（PR 增量基线，传入时激活双栈 Patch 90% 门禁；解析 `git diff --unified=0 --no-renames <base>...HEAD` 提取变更行号）<br>2. **4 条阻断红线（全部 fail-closed）**：<br>   - **总行覆盖率**：`totals["covered_lines"] / totals["num_statements"] >= 0.90`；<br>   - **分支覆盖率棘轮**：`totals["covered_branches"] / totals["num_branches"] >= baseline["backend_branch_pct"]`（防分支覆盖退化）；<br>   - **高危金融包地板（`backend-critical`）**：聚合 `packages/{backtest,execution,portfolio,risk}/src/` 下全部文件的 `covered_lines / num_statements >= 0.90`；<br>   - **双栈 PR Patch 90%**：对 diff 新增/修改行号，过滤 `.github/codecov.yml` 同款忽略规则（`**/tests/**`、`**/conftest.py`、`apps/web/src/api/generated/**`、`apps/web/src/routeTree.gen.ts`、`*.type-test.ts`、`*.d.ts`），仅统计命中的可执行语句行（后端取 `executed_lines` ∪ `missing_lines` 交集，前端取 Istanbul `statementMap` 起始行映射 + `s[id] > 0`），要求 `covered_patch / executable_patch >= 0.90`（若本次 diff 无可执行语句行则打印 `patch: n/a (0 executable lines)` 并放行）。<br>3. 输出结构化摘要与具体未覆盖 `file:line` 清单，任一红线未达标返回退出码 `1`。 |
| **新增** `tooling/quality/coverage_baseline.json` | 首次在当前干净 `main` 上实测一次完整后端覆盖率后，以实测分支覆盖率向下保留 1 位小数写入基线（防棘轮卡死首 PR，之后随分支率提升只升不降）。 |
| **新增** `tooling/quality/tests/test_coverage_gate.py` | 覆盖：总行 <90% 拒绝、分支低于棘轮拒绝、`backend-critical` 单组 <90% 拒绝、后端/前端构造 Patch 89% 拒绝与 90% 放行、纯注释/空行/测试文件 diff 放行、JSON 损坏/缺失 fail-closed。 |
| **修改** `Taskfile.yml` | 新增 `coverage-gate` 任务入口，指向 `uv run --no-sync python -m tooling.quality.coverage_gate {{.CLI_ARGS}}`。 |

#### A6. 仓库身份、依赖卫生、`/showcase` 隔离与权限清理

| 目标文件 | 精确改动内容 |
|---|---|
| `.github/CODEOWNERS`<br>`SECURITY.md`<br>`.github/PULL_REQUEST_TEMPLATE.md`<br>`tooling/agent_harness/main_evidence.py` | - `.github/CODEOWNERS`：全部 `@ChevyWang` 替换为维护者确认的 `@Chevy7`。<br>- `SECURITY.md:7`、`.github/PULL_REQUEST_TEMPLATE.md:13,20`：`cosmos-arc/ditto` 替换为 `Chevy7/ditto`。<br>- `tooling/agent_harness/main_evidence.py:93`：默认仓库由 `"cosmos-arc/ditto"` 改为 `"Chevy7/ditto"`。<br>- **同步更新耦合测试**：`tooling/release/tests/test_repository_policy.py:809`（`assert "@Chevy7" in codeowners`）与 `tooling/agent_harness/tests/test_main_evidence.py:237`（`assert _repo() == "Chevy7/ditto"`）。 |
| `pyproject.toml`<br>`packages/backtest/pyproject.toml`<br>`packages/data/pyproject.toml`<br>`apps/backend/pyproject.toml`<br>`uv.lock` | 持 integrator lease 后执行：<br>- 根 `pyproject.toml`：核实零引用后删除 `importlib-metadata>=8`、`pydantic-settings>=2.10,<3`；<br>- `packages/backtest/pyproject.toml`：删除未导入的 `numpy`；<br>- `packages/data/pyproject.toml`：删除未导入的 `xxhash`；<br>- `apps/backend/pyproject.toml`：删除未导入的 `click`，补齐已导入的 `httpx`；<br>- 运行 `uv lock` 更新 `uv.lock` 并执行 `task python-install`。 |
| `package.json`<br>`apps/web/package.json`<br>`bun.lock`<br>`apps/web/copilot-baseline.mjs`<br>`apps/web/final-verify.mjs` | 持 integrator lease 后执行：<br>- 根 `package.json`：删除 `dependencies.source-map-js`（`overrides.source-map-js` 若仍为传递漏洞钉版本则保留）；`devDependencies.typescript` 由 `"5.9.3"` 升级对齐为 `"~6.0.2"`；<br>- `apps/web/package.json`：删除 `@radix-ui/react-dialog`、`globals`；将 `@tanstack/react-router`、`@tanstack/router-generator`、`@tanstack/router-plugin` 对齐至同一精确版本（如 `"1.168.48"`）；<br>- 删除废弃脚本 `apps/web/copilot-baseline.mjs` 与 `apps/web/final-verify.mjs`，同步清理 `apps/web/biome.json`（行 8–9、137）与 `apps/web/docs/engineering/frontend-architecture.md:67` 中的残余引用；<br>- 运行 `bun install` 更新 `bun.lock`。 |
| `apps/web/src/routes/showcase.tsx`<br>`apps/web/scripts/audit-route-coverage.mjs`<br>`tests/system/chart-cockpit.spec.ts`<br>`tooling/dev/system_tests.py` | **防回归要点**：当前 `tests/system/chart-cockpit.spec.ts:36` 与 `tooling/dev/system_tests.py:638` 在**生产 Web 构建**上访问 `/showcase`，且 `audit-route-coverage.mjs:11` 静态扫描 `src/routes/**/*.tsx` 并将 `"/showcase"` 列在 `ALLOWED_NON_PRODUCT_ROUTES`。<br>- 将 `showcase.tsx` 改为 `if (!import.meta.env.DEV) { throw notFound(); }`（彻底杜绝生产包渲染演示页）；<br>- 同步将 `chart-cockpit.spec.ts` 改为在 `system_tests.py` 的真实业务路由（含 `ChartCockpit` 实例）验证缩放/导出/无障碍，或将纯 fixture 图表壳测试迁移至 `apps/web` Vitest/Playwright dev 套件并从 `system_tests.py:638` 解绑，确保 `task test-system` 绿灯。 |
| 本地 `0600` 文件（77–81 个已跟踪文件）+ `Taskfile.yml` | - 将 `git ls-files` 中本地磁盘权限为 `0600` 的已跟踪文件（含 `deploy/docker/Dockerfile`、`config/default/dq_rules/*.yml` 等）恢复为 `0644`；<br>- `Taskfile.yml:314-317`：`clean` 清理列表补入 `test-results/ .turbo/ .turbo-local/`。 |

### 1.3 Batch 0A 验收门禁与耦合测试清单

1. **系统 Python 3.9 实机交互钩子回归**（独立临时 worktree，强制用 `/usr/bin/python3` 执行 `interactive.py`）：
   - 6 项绕过全被 `hookSpecificOutput.permissionDecision == "deny"` 拦截：`FOO=1 pip install x`、`pip3 install x`、`/usr/bin/pip install x`、`NODE_ENV=prod npm install x`、`git commit -n -m x`、`uv run --no-sync --python 3.13 python -m tooling.contracts.export_openapi --write`、`cp -t contracts/openapi/ a.json`、`bun run routes:generate`（无 lease 时）；
   - 2 项原误杀全部放行：`jq '.x' <<<"$json"`、含 `*** Update File: contracts/openapi/v1.json` 的 `Bash` heredoc；
   - `PostToolUse` 实测编辑 `.py` 与 `.tsx` 均在 `<0.5s` 内触发格式化；
   - 并发线程复现 `acquire_lease` 续租 + `authorize_paths` 100 次零误拒。
2. **耦合测试同步迁移**：更新 `tooling/agent_harness/tests/{test_hook,test_hook_regressions,test_affected_ladder,test_validation,test_pre_push,test_impact_scope,test_lease,test_main_evidence}.py` 导入源为 `policy`/`interactive`/`runner` 与新 Deny 协议。
3. **全套本地质量门**：
   - `task harness-check`（含 `harness-validate`、`harness-test`、`tooling-test`、`harness-type`）
   - `task lint`（验证 `TID251` 生效）与 `task fmt-check`
   - `task type-all`（验证 35 活错清零且 `--all` 并发加速）
   - `task check-web`（验证 `*.type-test.ts` 真跑、零覆盖污染、TS 6 与 Router 版本对齐）
   - `task test -- --snapshot`（验证 3 条黄金快照真实执行且通过）
   - `uv run --no-sync python -m tooling.agent_harness.replay --since HEAD~30`（历史 30 提交零漏选）
   - `task verify-push --full` 与 `task pre-commit-run`

---

## 2. Batch 0B · 闭合双层 CI 主干盲区、权威覆盖率入 CI 与按 Workspace 提速

### 2.1 目标与约束

- 彻底消除 `push` 到 `main` 后仅跑 `platform-smoke` 导致其余 5 个深度车道最长 7 天不跑的盲区。
- 杜绝连续合入取消 `main` 流水线，保障 `DEEP_LAYER_MERGE_FREEZE` 与 `release.yml` 溯源可靠。
- 在 CI `backend-tests` 与 `web-quality` 正式启用 `tooling/quality/coverage_gate.py`（四条红线本地阻断）与 `@pytest.mark.snapshot` 黄金基线回归。
- 落实 6 项 CI 瘦身提速（按 workspace 安装工具链、纯后端去 `web-build`、`deep-ci` 单次共享 `web-dist`、浅克隆收口、PR 增量 `gitleaks`、`slow_test_gate.py` 复用 `markers.json`、macOS 缓存 `libomp`），将快速门 p50 向 ≤ 3–4 分钟推进。

### 2.2 逐模块精确改动清单

#### B1. 闭合 #538 双层 CI 主干 7 天盲区与主干并发保护

| 目标文件 | 精确改动内容 |
|---|---|
| `tooling/agent_harness/main_evidence.py` | 1. 保留现有 `verify(commit_sha)`（核验 `ci.yml` 快速门同树证据，供快速门收窄使用）。<br>2. 新增 `verify_deep(commit_sha)`（或扩展 `verify` 同时输出 `deep_outcome=verified\|full-required`）：查询关联 PR `head_sha` 最新 `deep-ci.yml` run，仅当 `Deep CI gate` 结论为 `success` 且对应被测 tree OID == `main` 最终 commit tree OID（通过 `deep-ci.yml` 上传的 `tested-commit-deep-*` 证据核验）时返回 `verified`，否则返回 `full-required`。<br>3. 同步输出 `base_sha`（取合并 PR 对应的 base 或 `main` `commit_sha~1`），供 `ci.py` 在 `main` push 时计算精准变更路径而非盲退全量或盲跳深度层。 |
| `tooling/agent_harness/ci.py` | 1. **重构 `event == "push"` 分支（行 110–119）**：<br>   - `required`（快速门）：`MAIN_EVIDENCE == "verified"` 时维持 `set(_ALWAYS)`，否则 `set(FAST_JOBS)`；<br>   - `deep`（深度层）：**不再凭 `MAIN_EVIDENCE` 跳过深度车道**！若 `DEEP_EVIDENCE == "verified"` 则取 `{"platform-smoke"}`；否则对 `git diff --raw -z --no-renames <BEFORE_SHA> <GITHUB_SHA>` 调 `_tiers(paths)`，得到 `deep = scoped_deep | {"platform-smoke"}`（若 `<BEFORE_SHA>` 为空/全零或存在非 `100644` 文件模式异常则 fail-closed 为 `set(DEEP_JOBS)`）。<br>2. **纯后端移除无消费 `web-build`（行 60）**：从 `_FAST_BACKEND` 中删除 `"web-build"`（`_FAST_WEB` 与 `FAST_JOBS` 仍保留）。<br>3. `DEEP_JOBS` 保持现有 6 项，并新增衍生输出 `needs_deep_web_build`（布尔：`bool(deep & {"system-e2e", "container-smoke"})`），用于驱动 `deep-ci.yml` 共享构建作业。 |
| `.github/workflows/ci.yml`<br>`.github/workflows/deep-ci.yml`<br>`.github/workflows/security.yml` | 1. **主干不取消并发**：三份 workflow 顶层 `concurrency.cancel-in-progress` 全部由 `true` 改为 `${{ github.event_name == 'pull_request' }}`。<br>2. **`deep-ci.yml` `repository-policy` 与 `freeze-manager` 隐藏 Bug 修复**：<br>   - `repository-policy` 传入 `CHECK_BASE_SHA: ${{ github.event.pull_request.base.sha || github.event.before }}` 与 `DEEP_EVIDENCE: ${{ steps.evidence.outputs.deep_outcome }}` 给 `ci.py select`，并上传 `tested-commit-deep-${{ github.run_id }}` 供 `main_evidence.verify_deep` 闭环核验；<br>   - **修复 `freeze-manager`（行 329）将 `skipped` 车道误记入红车道列表的 Bug**：原 `failed = sorted(k for k, v in lanes.items() if v != "success")` 会把未选跳过的车道一并写入 `lanes=`，导致后续同域复绿无法解冻；改为 `v not in {"success", "skipped"}`（若 `failed` 为空如 `repository-policy` 失败则 fail-closed 记为 `repository-policy`）。<br>3. **Freeze 403 fail-closed 切换**（需维护者确认 `DITTO_AGENT_PAT` / App 已配置）：将 `ci.yml:414-416` 与 `deep-ci.yml:343-351,364-370` 的 `403` 分支由 `::warning::` 放行改为 `exit 1`（若 Token 暂未就绪，明确记录在 PR 描述中并保留 403 告警直至 Token 落地）。 |

#### B2. 权威覆盖率门与 `@pytest.mark.snapshot` 正式接入 CI

| 目标文件 | 精确改动内容 |
|---|---|
| `.github/workflows/ci.yml` | 1. **`backend-tests` 替换内联覆盖率检查（行 175–178）**：<br>   保持步骤名 `Verify shard completeness and coverage floor` 不变，将第 178 行内联 Python 替换为：<br>   - PR 事件：`uv run --no-sync python -m tooling.quality.coverage_gate --backend-json coverage.json --branch-baseline tooling/quality/coverage_baseline.json --base "${{ github.event.pull_request.base.sha }}"`<br>   - 非 PR（`push`/`merge_group`/`dispatch`）：省略 `--base`（强制校验总行 ≥ 90% + 分支棘轮 + `backend-critical` ≥ 90%）。<br>2. **`backend-tests` 增加黄金快照回归步**：在 `Required suite evidence` 后（或合并前）执行 `task test -- --snapshot`，确保 `packages/backtest/tests/integration/test_golden_baseline.py` 3 条黄金基线在每次后端 CI 真实跑通。<br>3. **`web-quality` 增加前端 PR Patch 90% 门禁**：PR 事件时浅拉 `${{ github.event.pull_request.base.sha }}`（`git fetch --no-tags --depth=1 origin "$BASE_SHA"`，确保 `git diff "$BASE_SHA...HEAD"` 可计算，或以 PR commit 数拉取合并基），在 `Web CI` 步骤后执行纯 stdlib 命令 `python3 -m tooling.quality.coverage_gate --web-json apps/web/coverage/coverage-final.json --base "${{ github.event.pull_request.base.sha }}"`（不依赖 Python `.venv`）。 |

#### B3. 按 Workspace 隔离运行时与消除冗余构建 / 全史克隆 / 5× 收集

| 目标文件 | 精确改动内容 |
|---|---|
| `tooling/dev/toolchain.py`<br>`.github/actions/setup-toolchain/action.yml` | 1. `toolchain.py`：新增 CLI 参数 `--workspace`（choices `both`/`python`/`web`，默认 `both`）；`installed_toolchains(workspace=...)` 与 `validate_toolchain(root, workspace=...)` 仅探查/校验对应栈工具（`python` 仅校 `python`/`uv`/`task`；`web` 仅校 `bun`/`node`/`task`，不加载 `pyproject.toml` 中的 `uv` 约束，确保 Ubuntu runner 自带 `python3` 可无 `.venv` 直跑）。<br>2. `.github/actions/setup-toolchain/action.yml`：<br>   - `setup-bun` 增加 `if: ${{ inputs.workspace != 'python' }}`（13 个 Python job 不再安装 Node/Bun）；<br>   - `astral-sh/setup-uv` 增加 `if: ${{ inputs.workspace != 'web' }}`；<br>   - 删除原行 40–45 为 `web` job 建空 `.venv` 的步骤；<br>   - `Validate runtime versions` 拆分为两条条件步：`inputs.workspace != 'web'` 跑 `task toolchain-check -- --workspace ${{ inputs.workspace }}`，`inputs.workspace == 'web'` 跑 `python3 tooling/dev/toolchain.py --workspace web`。<br>3. 同步更新 `tooling/dev/tests/test_toolchain.py` 覆盖 `python`/`web`/`both` 三模式。 |
| `.github/workflows/deep-ci.yml` | 1. **单次构建 `web-dist` 供 `system-e2e` 与 `container-smoke` 共享**：<br>   - 新增 `deep-web-build` job（`needs: repository-policy`、`if: ${{ needs.repository-policy.outputs.needs-deep-web-build == 'true' }}`、`workspace: web`，执行 `task web-build` 并上传 `deep-web-dist-${{ github.run_id }}`，保留 1 天）；<br>   - `system-e2e` 与 `container-smoke` 改 `needs: [repository-policy, deep-web-build]`，删除各自内联的 `task web-build` 步骤，改为 `download-artifact` 到 `apps/web/dist`（且 **`container-smoke` 可随之切为 `setup-toolchain` `workspace: python`**，免装 Node/Bun！）；`deep-gate` 的 `needs` 纳入 `deep-web-build`（未选时允许 `skipped`）。<br>2. **`platform-smoke`（macOS）缓存 `libomp`**：在 `Install libomp` 前增加 `actions/cache` 缓存 `/opt/homebrew/Cellar/libomp` 与 `/opt/homebrew/opt/libomp`（key 绑定 `runner.os` + `macos-15` + 周/月槽），未命中时用 `HOMEBREW_NO_AUTO_UPDATE=1 HOMEBREW_NO_INSTALL_CLEANUP=1 brew install libomp`。 |
| `tooling/quality/slow_test_gate.py`<br>`.github/workflows/ci.yml` | 1. `slow_test_gate.py`：新增 `--markers <path>` 参数，复用 `required_suite_evidence.load_marker_dump(path)` 一次性派生 `raw_collected`（全集 key）、`raw_slow_marked`（含 `slow`/`capacity`）、`unit` 与 `integration` 集合，**直接消除 4 次全量 `pytest --collect-only`**（原行 620, 650, 653, 656）。<br>2. `ci.yml:181`：`New test duration report` 步骤追加 `--markers build/marker-dump/markers.json`。 |
| `.github/workflows/ci.yml`<br>`.github/workflows/security.yml` | 1. **浅克隆收口**：`ci.yml:223` `architecture-harness` 移除 `fetch-depth: 0`（回归默认浅克隆）。保留 `repository-policy`（diff）、`backend-tests`（PR diff + `slow_test_gate` 基线 worktree）、`api-contract`（`oasdiff` 既查 `origin/main` 又查 `v*` 发布 tag，需保留历史/tag），`web-quality` 在 PR 事件按需浅拉 `${{ github.event.pull_request.base.sha }}` 供 patch 覆盖率 diff。<br>2. **`gitleaks` PR 增量扫描（保单镜像约束）**：`security.yml` `gitleaks` 保持**单条** `docker.io/zricethezav/gitleaks:v8.30.1@sha256:...` 调用（满足 `test_repository_policy.py:583` `len(gitleaks_refs) == 1`），通过条件变量在 `github.event_name == 'pull_request'` 且 `!inputs.full-analysis` 时传入 `--log-opts="${BASE_SHA}..${HEAD_SHA}"`（checkout 仅拉 PR 提交范围）；`push`/`schedule`/`full-analysis` 仍保留 `fetch-depth: 0` + `--log-opts=--all` 全史扫描。 |

### 2.3 Batch 0B 验收门禁与耦合测试清单

1. **必须同步更新的耦合策略测试**：
   - `tooling/agent_harness/tests/test_ci.py`：新增 `main` push 时 `MAIN_EVIDENCE=verified` 但 `DEEP_EVIDENCE=full-required` 仍按 diff 执行深度车道的断言；更新 `_FAST_BACKEND` 不再含 `web-build` 的断言；验证三 workflow `cancel-in-progress` 均为 `${{ github.event_name == 'pull_request' }}`。
   - `tooling/agent_harness/tests/test_main_evidence.py`：补齐 `verify_deep` 成功、缺失、tree 不匹配、API 报错 fail-closed 单测。
   - `tooling/quality/tests/test_slow_test_gate.py`：新增 `--markers` 复用路径测试，断言零次额外调用 `collect_ids` 且判定结论与 live 收集 100% 等价。
   - `tooling/release/tests/test_repository_policy.py`：
     - 行 65–74：更新 `deep-ci.yml` 拓扑断言纳入 `deep-web-build`；
     - 行 268–285 与行 759–772：更新 `system-e2e` 与 `container-smoke` 断言为消费 `deep-web-build` 工件；
     - 行 307–315：更新 `backend-tests` 覆盖率步断言指向 `tooling.quality.coverage_gate`；
     - 行 88–90 与行 234–255（仅当本批切换 403 fail-closed 时同步更新）。
   - `tooling/release/tests/test_codecov_policy.py`：确认 `Verify shard completeness and coverage floor` 与 `Web CI` 仍保持阻断且无 `continue-on-error`。
2. **实跑命令**：
   - `task harness-check`
   - `task verify-push --full`
   - PR 推送后观察真实 `CI` 与 `Deep CI`：确认 Python-only job 日志无 Node/Bun 安装、Web-only job 日志无 `uv`/`.venv` 安装、纯后端 PR 不触发 `web-build`、`slow_test_gate` 秒级完成、覆盖率 4 条红线与快照回归均在 CI 真实产出日志。

---

## 3. Batch 0C · 发布工作流单源化、容器可运行/基座修复与 Renovate 补全

### 3.1 目标与约束

- 彻底删除 `.github/workflows/release.yml` 中 130 行重复 bash，统一委托 `python -m tooling.release.artifact_gate` 执行，根治首发布必挂的 `./ditto-build-metadata.json` tar 前缀 Bug。
- 在发布切包前强制校验 `deep-ci.yml` 绿灯与无活跃 `DEEP_LAYER_MERGE_FREEZE`，补齐 Web SBOM Trivy 扫描、非 root Syft、`_verify_live_runtime_config` 与全 5 制品 Sigstore Attestation 校验。
- 修复 `docker-compose.yml` `ditto-job` 对无 Shell Distroless 镜像调用 `/bin/sh` 必崩缺陷，统一 `Dockerfile` 至 Debian 13 基座并拆分 `uv sync` 依赖缓存层接入 BuildKit GHA 缓存。
- 补全 `.github/renovate.json` 对 `pre-commit` 与 5 个安全容器镜像的自动升级覆盖。

### 3.2 逐模块精确改动清单

#### C1. 升级 `tooling/release/artifact_gate.py` 为单源权威 CLI

| 目标文件 | 精确改动内容 |
|---|---|
| `tooling/release/artifact_gate.py` | 1. **CLI 参数化**（`argparse`，保持无参调用与现有 `task artifact-gate` / `container-smoke` 100% 兼容）：<br>   - `--expected-version <ver>`：若提供，强制断言与 `package.json` 版本精确一致（供 `release.yml` tag / `workflow_dispatch` 校验）；<br>   - `--output <dir>`（默认 `dist`）；<br>   - `--image-tag <tag>`（默认 `ditto-ci:<sha12>`，`release.yml` 可传 `ditto-release:<sha>`）；<br>   - `--buildx-cache-scope <scope>`（可选；设置时使用 `docker buildx build --load --cache-from type=gha,scope=<scope> --cache-to type=gha,mode=max,scope=<scope>`，未设置时走默认 `docker build` 保障本地无 GHA 依赖）；<br>   - `--prune-scanner-reports`：验证完毕后清理临时 `ditto-backend.syft.json`/`trivy-backend.json`/`trivy-web.json`，保持 `dist/` 仅留待发布制品与 `SHA256SUMS`。<br>2. **补齐 Web SBOM Trivy 漏洞扫描**：在 `_bind_and_verify_web_sbom` 之后新增 `_trivy_web_sbom_arguments(output, workspace)` 与 `trivy-web` 容器步，对 `/work/ditto-web.spdx.json` 执行 `trivy sbom --format json --output /work/trivy-web.json --exit-code 1 --severity HIGH,CRITICAL --ignore-unfixed --ignorefile /work/.trivyignore`。<br>3. **保留并核验全部已有强门**：`_normalized_web_tar`（无 `./` 前缀，成员精确为 `ditto-build-metadata.json`）、`_verify_live_runtime_config(web_dist)`、非 root `_syft_sandbox_arguments()`、`_smoke_container`（非 root `65532:65532` + `/readyz` + `/api/v1/status` 四字段精确匹配）、`_verify_scanner_subject` 与 `SHA256SUMS` 写入；**并将行 25–32 的 `_SYFT` 与 `_TRIVY` 常量从 2 行隐式字符串拼接改为单行字符串（`# noqa: E501`）**，确保 Renovate `custom.regex` 能原子匹配并更新 tag+digest。 |

#### C2. 重构 `.github/workflows/release.yml`

| 目标文件 | 精确改动内容 |
|---|---|
| `.github/workflows/release.yml` | 1. **`Verify release source provenance`（行 35–57）补齐两道前置门**：<br>   - 保留 `origin/main` 祖先校验与 `ci.yml`（`event == "push"` && `head_branch == "main"`）最新 run == `success`；<br>   - **新增 Deep CI 绿灯校验**：查询 `actions/workflows/deep-ci.yml/runs?head_sha=$GITHUB_SHA&per_page=100`，过滤 `head_branch == "main"` 且 `event in ("push", "workflow_dispatch", "schedule")`，断言最新 run `conclusion == "success"`；<br>   - **新增无活跃冻结校验**：请求 `repos/$GITHUB_REPOSITORY/actions/variables/DEEP_LAYER_MERGE_FREEZE`（使用 `secrets.DITTO_AGENT_PAT || github.token`），仅 `404` 放行，`200`（活跃冻结）或非 404 状态一律 `exit 1` 阻断发布。<br>2. **`build` job 全面委托单源 CLI（删行 93–229 的 130 行重复 bash）**：<br>   - 使用 `./.github/actions/setup-toolchain`（`workspace: both`）准备受控 Python 与 Bun；<br>   - 保留 `Resolve immutable release identity` 输出 `product_version`/`contract_sha256`/`environment_lock_sha256`；<br>   - 注入身份环境变量运行 `task web-build`；<br>   - 单条执行：`uv run --no-sync python -m tooling.release.artifact_gate --expected-version "${{ steps.identity.outputs.product_version }}" --image-tag "ditto-release:${{ github.sha }}" --buildx-cache-scope ditto-release --prune-scanner-reports`；<br>   - 直接上传 `dist/` 为 `ditto-release-staging-${{ github.sha }}`（1 天保留）。<br>3. **`publish` job 全 5 制品 Attestation 校验（行 269–282）**：将单条 `gh attestation verify dist/ditto-image.tar` 改为对全部 5 项已签名制品（`dist/ditto-image.tar`、`dist/ditto-backend.spdx.json`、`dist/ditto-web.tar`、`dist/ditto-web.spdx.json`、`dist/SHA256SUMS`）循环执行 `gh attestation verify "$subject" --repo "$GITHUB_REPOSITORY" --bundle dist/ditto-release.attestation.json --signer-workflow "github.com/$GITHUB_REPOSITORY/.github/workflows/release.yml" --source-digest "$GITHUB_SHA" --source-ref "$GITHUB_REF" --deny-self-hosted-runners`（同时保持 `publish` 零 `checkout`、零 `bun/docker/python` 的现有策略测试约束）。 |

#### C3. 修复容器调度入口与统一 Debian 13 分层基座

| 目标文件 | 精确改动内容 |
|---|---|
| **新增** `apps/backend/src/ditto_apps/jobs/container_runner.py` | 1. 专责 Distroless 容器内 `ditto-job` 进程编排（纯 stdlib，零 shell 依赖；**注意 `Dockerfile` 仅设置 `PYTHONPATH` 未将 `.venv/bin` 加入 `PATH`，因此统一通过 `[sys.executable, "-m", "prefect", ...]` 拉起 Prefect**）。<br>2. 启动流程：<br>   - 以 `subprocess.Popen` 启动 `[sys.executable, "-m", "prefect", "server", "start", "--host", "0.0.0.0"]`；<br>   - 轮询 `http://127.0.0.1:4200/api/health`（每 1s，超时 30s，每次单请求超时 3s），若 server 提前退出或超时则终止 server 并返回非零退出码；<br>   - 就绪后启动 `[sys.executable, "-m", "prefect", "worker", "start", "--pool", "default"]`（可经 `DITTO_PREFECT_WORK_POOL` 覆盖默认 `default`）；<br>   - 注册 `SIGTERM`/`SIGINT` 处理器，收到停机信号或任一子进程异常退出时优雅终止另一子进程并透传退出码。 |
| `deploy/docker/docker-compose.yml` | 1. **`ditto-job` 去除 `/bin/sh`（行 58, 93–109）**：<br>   - `entrypoint: ["/usr/local/bin/python", "-m", "ditto_apps.jobs.container_runner"]`<br>   - 移除 15 行 shell `command` 块（可选 `command: ["--pool", "default"]`）。<br>2. **Healthcheck 统一绝对路径（行 40, 84）**：<br>   - `ditto-api`：`["CMD", "/usr/local/bin/python", "-c", "import urllib.request; r = urllib.request.urlopen('http://127.0.0.1:8000/readyz', timeout=3); raise SystemExit(0 if r.status == 200 else 1)"]`<br>   - `ditto-job`：`["CMD", "/usr/local/bin/python", "-c", "import urllib.request; r = urllib.request.urlopen('http://127.0.0.1:4200/api/health', timeout=3); raise SystemExit(0 if r.status == 200 else 1)"]` |
| `deploy/docker/Dockerfile` | 1. **统一 Debian 13 基座（行 3, 18）**：将 `docker.io/library/python:3.13.14-slim-bookworm@sha256:...` 切换为 `docker.io/library/python:3.13.14-slim-trixie@sha256:<实施时经 docker buildx imagetools inspect 核实的精确 linux/amd64 digest>`，与下方 `gcr.io/distroless/python3-debian13` / `base-debian13` 严格同发行版。<br>2. **拆分第三方依赖与源码两层构建（行 8–16）**：<br>   - 第一层仅 `COPY uv.lock pyproject.toml .python-version README.md ./` 及全部 13 个工作区成员的 `pyproject.toml`（保持目录层级），执行 `RUN --mount=type=cache,target=/root/.cache/uv uv sync --locked --no-dev --no-install-workspace --python /usr/local/bin/python`；<br>   - 第二层 `COPY packages/ ./packages/`、`COPY apps/backend/ ./apps/backend/`，执行 `RUN --mount=type=cache,target=/root/.cache/uv uv sync --locked --no-dev --all-packages --no-editable --offline --python /usr/local/bin/python`；<br>   - 保持 `ensurepip`/`pip`/`setuptools`/`wheel` 清理与 `65532:65532` 非 root 权限不变。<br>3. 同步在 `deep-ci.yml` `container-smoke` 启用 `docker/setup-buildx-action` 并传入 `--buildx-cache-scope ditto-ci`，验证代码小改命中依赖缓存层。 |

#### C4. 补全 `.github/renovate.json` 安全覆盖

| 目标文件 | 精确改动内容 |
|---|---|
| `.github/renovate.json` | 1. `enabledManagers`（行 7–17）新增 `"pre-commit"`（纳入分组维护 `.pre-commit-config.yaml` 中 `pre-commit-hooks`、`gitleaks`、`conventional-pre-commit`）。<br>2. `customManagers`（行 83–107）新增正则管理器，覆盖 `.github/workflows/*.yml` 与 `tooling/release/artifact_gate.py` 中以 `image:tag@sha256:digest` 形式钉死的 5 个安全扫描容器镜像（`docker.io/zricethezav/gitleaks`、`ghcr.io/google/osv-scanner`、`docker.io/lycheeverse/lychee`、`ghcr.io/aquasecurity/trivy`、`ghcr.io/anchore/syft`），`datasourceTemplate: "docker"`，并在 `packageRules` 中纳入 `container-images` 分组开启 `pinDigests: true`。<br>3. 注意保持 `gitleaks` 在 `.pre-commit-config.yaml` 与 `security.yml` 同版本策略说明一致（Renovate `packageRules` 可将 `gitleaks` 归入同一 group 同步提 PR）。 |

### 3.3 Batch 0C 验收门禁与耦合测试清单

1. **新增与同步更新测试**：
   - **新增** `apps/backend/tests/unit/jobs/test_container_runner_unit.py`：mock 子进程与健康端点，验证 server 启动→健康就绪→worker 启动、server 早退 fail-fast、健康超时清理 server、SIGTERM 优雅双停。
   - **更新** `tooling/release/tests/test_artifact_gate.py`：新增 `--expected-version` 不匹配拒绝、Web SBOM Trivy 扫描调用与失败阻断、`--prune-scanner-reports` 保留精确制品集合、`--buildx-cache-scope` 命令拼装测试。
   - **更新** `tooling/release/tests/test_repository_policy.py`：
     - 行 588–638：新增断言 `publish` 对全 5 项制品执行 `gh attestation verify`；
     - 行 649–741：重构为断言 `release.yml` 前置校验 `deep-ci.yml` + `DEEP_LAYER_MERGE_FREEZE`，且 `build` job 单源调用 `python -m tooling.release.artifact_gate`（无内联 `tar`/`syft`/`trivy` 副本）；
     - 行 743–788：断言 `Dockerfile` 使用 `trixie` 同发行版基座且含 `--no-install-workspace` 分层；断言 `docker-compose.yml` 中 `ditto-job` 不含 `/bin/sh` 且两项 healthcheck 均使用 `/usr/local/bin/python`；
     - 行 805–823：断言 `.github/renovate.json` 包含 `"pre-commit"` 与 5 个安全镜像的 `customManagers` 正则能精确命中当前 `security.yml` 与 `artifact_gate.py` 中的引用。
2. **本机端到端演练**：
   - `task harness-check`、`task verify-push --full`；
   - 本机实跑 `task artifact-gate`：核验 `dist/ditto-web.tar` 成员精确为 `ditto-build-metadata.json`（无 `./` 前缀）、`_verify_live_runtime_config` 通过、Backend + Web 双 SBOM 生成与 Trivy HIGH/CRITICAL 扫描均通过、容器 `/readyz` 与 `/api/v1/status` 精确身份回读通过；
   - 使用刚构建的镜像实跑 `DITTO_IMAGE=<image_id> TUSHARE_TOKEN=ci-smoke-offline-credential docker compose -f deploy/docker/docker-compose.yml up -d`（临时隔离挂载目录），实证 `ditto-api`（`:8000/readyz`）与 `ditto-job`（`:4200/api/health`）双容器均在无 `/bin/sh` 的 Distroless 镜像下进入 `healthy` 状态，完成后 `docker compose down`。

---

## 4. 关键风险与防踩坑对照表

| 风险点 | 触发位置 | 应对措施（已嵌入对应批次） |
|---|---|---|
| 拆分 `hook.py` 触发 `validate.py` 与旧单测全红 | Batch 0A · `validate.py`、`test_hook.py` | 同步将 `.codex/hooks.json`、`.zcode/config.json`、`validate.py`、`Taskfile.yml` 切至 `interactive.py`/`runner.py`；全量更新 `tooling/agent_harness/tests/` 导入源，不留 re-export 胶水层。 |
| `basedpyright` 纳管 `scripts/` 暴增 52 个历史脚本报错 | Batch 0A · `scripts/{evidence,ops,benchmarks,acceptance}/` | 已由维护者裁决：Batch 0A 显式排除上述 4 个历史子目录（待 Phase 3 清理），全量纳管并清零 `tooling/`（15）+ `scripts/architecture/`（20）= 精确 35 错 + 顶层 `scripts/*.py`。 |
| `/showcase` 限 `DEV` 打断 `system-e2e` | Batch 0A · `tests/system/chart-cockpit.spec.ts:36` | 本批同步将 `chart-cockpit.spec.ts` 迁出生产 `/showcase`（改测真实业务页图表或归入 Web dev/unit 测试），验证 `task test-system` 全绿后再送审。 |
| `scripts/test.py --snapshot` 误用 `--inline-snapshot=disable` 造成假绿 | Batch 0A · `scripts/test.py` | `--inline-snapshot=disable` 会关闭快照断言；CI 与默认校验必须使用默认只读校验模式（或 `--inline-snapshot=report`），仅显式 `--snapshot-fix` 传 `--inline-snapshot=fix`。 |
| `deep-ci.yml` `freeze-manager` 把 `skipped` 车道误记为红车道 | Batch 0B · `deep-ci.yml:329` | 过滤 `v not in {"success", "skipped"}`（空集合时 fail-closed 记为 `repository-policy`），防止单车道失败后污染 `lanes=` 致后续无法解冻。 |
| `web-quality` 去 `.venv` 后无法跑 Python 覆盖率门 | Batch 0B · `ci.yml` `web-quality` | 强制 `tooling/quality/coverage_gate.py` 与 `tooling/dev/toolchain.py --workspace web` 仅使用 Python stdlib，直接以 Ubuntu runner 系统 `python3` 运行。 |
| `DITTO_AGENT_PAT` 未配置时强切 403 fail-closed 锁死合并 | Batch 0B · `ci.yml` / `deep-ci.yml` | Batch 0B 开工前向维护者核实 `DITTO_AGENT_PAT`/App 配置状态；未就位则先合入盲区与提速修复，Token 就位后再单独切换 403 为 `exit 1`。 |
| `test_repository_policy.py` 与 `test_codecov_policy.py` 强耦合旧 workflow 文本 | Batch 0B / 0C · `tooling/release/tests/` | 每批改动 workflow 前先核对 2.3 与 3.3 节列出的精确行号，同步升级策略测试而不是绕过或弱化断言。 |
| `artifact_gate.py` 2 行字符串拼接使 Renovate 正则静默漏匹配 | Batch 0C · `artifact_gate.py:25-32` | 将 `_SYFT` 与 `_TRIVY` 展开为单行 `image:tag@sha256:...`（`# noqa: E501`），并用策略测试验证 `.github/renovate.json` 正则可精确命中全部 5 个安全镜像。 |
| `Dockerfile` 切 `slim-trixie` 必须钉死精确 digest | Batch 0C · `deploy/docker/Dockerfile` | 实施时以 `docker buildx imagetools inspect` 查证官方 `python:3.13.14-slim-trixie` 精确 sha256 并经 `test_docker_runtime_is_digest_pinned_non_root_and_readyz_gated` 校验；`container_runner.py` 用 `[sys.executable, "-m", "prefect", ...]` 规避 `.venv/bin` 不在 `PATH`。 |

---

## 5. Phase 0 收官同步清单

三个批次全部合入 `main` 后，同步完成以下收尾动作并解锁 `local-174`（Phase 1A）与 `local-180`（Phase 5A 影子对比）：

1. 更新文档单一真相：`docs/engineering/agent-harness.md`（反映 `interactive.py`/`policy.py`/`runner.py` 分层、双栈 PostToolUse 与新 Deny 协议）、`docs/engineering/testing.md`（反映 `coverage_gate.py` 四条红线与 `--snapshot` 正确入口）、`docs/engineering/toolchain.md`（反映 `--workspace` 隔离与 CI 提速基线）、`.github/workflows/README.md`（反映主干深度层闭合、并发不取消与 `release.yml` 单源门禁）。
2. 在 [local-179.md](../evidence/734-local-handoff/local-tickets/local-179.md) 追加三批 PR 链接、最终合并 SHA、实测验证命令与结果记录，核验全部验收条款成立后关闭 `local-179`。
