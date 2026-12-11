# local-179 · Phase 0：工程底座止血、双层 CI/发布活雷清零与双栈护栏闭环

- 本地 ID：`local-179`
- 状态：实施已完成（Batch 0A/0B/0C 均已合入 `main`，待本收尾与 CI 消红 PR 合入并验证 `main` 双层转绿解除 `DEEP_LAYER_MERGE_FREEZE` 后正式关闭）
- 标签：`ready-for-agent`
- 负责人：Codex + Antigravity（Batch 0A/0B/0C + Closeout）
- 父票：[local-173](local-173.md)
- 关联：[ADR 0021](../../../adr/0021-lean-two-tier-data-lake-and-quant-platform-simplification.md) · [工程底座与 DevOps 蓝图](../../../design/2026-12-11-ditto-engineering-devops-blueprint.md) · [ADR 0010](../../../adr/0010-polyglot-monorepo.md) · [ADR 0011](../../../adr/0011-ci-verification-scope.md) · [ADR 0015](../../../adr/0015-main-push-evidence-verification.md) · [local-174](local-174.md)
- Blocked by：无
- 创建：2026-12-11 · 更新：2026-12-11
- GitHub 同步：未同步；URL：无

## 目标与范围

在正式进入 `local-174`–`local-178` 业务与 UI 大瘦身之前，先一次性清零 2026-12-11 工程审计实证的全部 14 项 P0/P1 静默失效与活雷，确保整个重构期都运行在真实生效、双栈对等、无盲区、低耗时的工程护栏之下。

## 核心交付项

1. **AI Coding Harness 交互层解耦与双栈对等（根治 Codex 崩溃与策略绕过）**：
   - 将 `tooling/agent_harness/hook.py`（2,294 行）拆分为无循环依赖的三层模块：`interactive.py`（纯标准库、严格兼容系统 Python 3.9+、<30ms 冷启动，专责 `PreToolUse` / `PostToolUse` / `Stop`）、`policy.py`（纯函数命令策略与路径分类，清除 7 处死分支）与 `runner.py`（统一 `check-changed` 与 `verify-push` 执行器及环境变量净化：同时剥离 `git rev-parse --local-env-vars` 与设置 `_TYPER_FORCE_DISABLE_TERMINAL=1`），消除 `impact_scope.py` 延迟导入环；
   - 修复 `.codex/hooks.json` 在 macOS 系统 Python 3.9.6 崩溃导致的静默 fail-open；将 PreToolUse 拒绝响应统一对齐至 `hookSpecificOutput.permissionDecision: "deny"`；
   - 闭合 6 项实测绕过与 2 项误杀：剥离环境变量前缀/`env`/`command`/路径前缀拦截 `pip`/`pip3`/`npm`/`npx`、拦截 `git commit -n`、修复 `uv run` 带参数选项解析、修复 `cp -t` 目标解析、补齐 `routes:generate` 与 `build:tokens` 命令租约登记、修复 Bash `<<<` here-string 误杀、限定 `apply_patch` 正则仅对补丁工具生效；在 `_shared_guard` 内闭合租约续期 TOCTOU；
   - 补齐前端对等钩子：`PostToolUse` 对编辑的 `.ts/.tsx/.css/.json` 限时跑 `biome format --write`，`.pre-commit-config.yaml` 增加 Web 增量 `biome check` 与 `tooling/` 类型检查；修复 Web 受影响阶梯并发写读 `routeTree.gen.ts` 与双跑 Biome；
   - 修复 `module_graph.py` 检查 `opaque` 漏判被改动生产文件自身、生产非 `.py` 资产（`.sql`/`.j2`/`.json`）漏下游消费者、以及 `_is_test` 将 `src/test_*.py` 误判为测试跳过 PIT 的三处选测漏洞。
2. **闭合 #538 双层 CI 在 `main` 的 7 天盲区、主干并发误取消与发布活雷**：
   - 修复 `tooling/agent_harness/ci.py` 与 `main_evidence.py`：`push` 到 `main` 时不再凭快速门证据直接跳过 `system-e2e`/`container-smoke`/`backend-capacity`/`web-prototype`/`security-full`，改按变更范围在主干真实执行适用深度车道（或校验 PR 深度层同树已绿），确保红灯实时写入 `DEEP_LAYER_MERGE_FREEZE`；与维护者确认 `DITTO_AGENT_PAT`（或最小权限 GitHub App）就位后将 403 降级恢复为 fail-closed；
   - 将 `.github/workflows/{ci,deep-ci,security}.yml` 并发策略改为 `cancel-in-progress: ${{ github.event_name == 'pull_request' }}`，杜绝连续合入取消主干运行；
   - 重构 `.github/workflows/release.yml` 删除 130 行重复 bash，统一调用 `python -m tooling.release.artifact_gate` 公共 CLI：根治 `tar -C apps/web/dist .` 产出 `./ditto-build-metadata.json` 导致首发布必挂的 Bug、恢复 `_verify_live_runtime_config` 校验、非 root 运行 Syft、补充 Web SBOM/tar 漏洞扫描、验证全部 5 项制品 Attestation，并在切包前强制要求 `deep-ci.yml` 绿灯且无活跃合并冻结。
3. **CI 瘦身提速与容器基座修复**：
   - 为 `tooling/dev/toolchain.py` 新增 `--workspace python|web|both`，让 `.github/actions/setup-toolchain/action.yml` 按需安装运行时（13 个 Python job 不再安装 Node/Bun，3 个 Web job 不再装 `uv`/Python `.venv`）；
   - 从纯后端快速门移除无消费者的 `web-build`；`deep-ci.yml` 内单次构建 `web-dist` 供 `system-e2e` 与 `container-smoke` 共享；除 `repository-policy` 外改浅克隆；快速门 `gitleaks` 改扫 PR 增量 `base..head`（全史保留在周度安全全检）；`slow_test_gate.py` 直接消费同 job 的 `build/marker-dump/markers.json` 消除 5× 重复 pytest 收集；macOS 深度层缓存 `libomp`；
   - 修复 `deploy/docker/docker-compose.yml` 的 `ditto-job` 改用 Python 入口模块摆脱对无 Shell Distroless 镜像 `/bin/sh` 的依赖，healthcheck 统一使用 `/usr/local/bin/python`；`deploy/docker/Dockerfile` 统一 Builder 与 Distroless 到同一 Debian 13 基座，拆分 `uv sync --no-install-workspace` 依赖层并接入 BuildKit GHA 缓存。
4. **本地权威覆盖率门禁与静默失效测试/静态配置修复**：
   - 新增无云端 SaaS 依赖的 `tooling/quality/coverage_gate.py`，在本地与 `backend-tests`/`web-quality` 同步强制阻断：后端总行 ≥90%、分支覆盖率棘轮基线、`backend-critical`（`backtest`/`execution`/`portfolio`/`risk`）≥90%、以及双栈 PR Patch ≥90%（Codecov 仅作可选展示）；
   - 修复 `pyproject.toml` 漏选 `TID251`（恢复禁 `pandas` 生效）、补齐 `basedpyright.extraPaths` 与 `pytest.pythonpath` 缺失的 `packages/agent/src`；
   - 将 `tooling/{quality,dev,contracts,release}` 与 `scripts/` 全部纳入 `basedpyright` 清零 35 个活报错；修复 `scripts/type.py` 丢弃路径参数并改为 `src` + `tests` 并发执行；
   - 修复 `scripts/test.py`：`--snapshot` 改为 `inline-snapshot` 正确参数并将 `@pytest.mark.snapshot` 纳入 CI；修复默认 `task test` 并行跑 `serial`/`capacity` 与 `-v/-q` 冲突；
   - 修复 `apps/web/vitest.config.ts` 与 `tsconfig.browser.json` 使 `*.type-test.ts` 真实执行、排除出覆盖率且不把 `vitest` 泄漏进浏览器编译图。
5. **仓库身份、依赖卫生与 Renovate 收口**：
   - 统一 `.github/CODEOWNERS`、 `main_evidence.py` 默认仓库、`SECURITY.md`、`PULL_REQUEST_TEMPLATE.md` 及文档中的 `Chevy7/ditto` 身份（清理旧 `cosmos-arc/ditto` 残余）；
   - 统一根与 Web TypeScript 版本、对齐 TanStack Router 3 包精确版本；清理死依赖（`importlib-metadata`、`pydantic-settings`、`@radix-ui/react-dialog`、`globals`、根 `source-map-js`、冗余 `click`/`numpy`/`xxhash`，补齐 `apps/backend` 缺失的 `httpx`）与废弃脚本（`copilot-baseline.mjs`、`final-verify.mjs`），将 `/showcase` 限 `import.meta.env.DEV`；清理遗留 `0600` 文件权限与 `task clean` 补扫 `test-results/`/`.turbo/`；
   - 扩展 `.github/renovate.json` 覆盖 `pre-commit` manager 与工作流/脚本内钉死 digest 的 5 个安全容器镜像（`gitleaks`/`osv-scanner`/`lychee`/`trivy`/`syft`）。

## 验收与测试边界

- **接缝 4（交互钩子 & 租约子面）**：以系统 Python 3.9+ 在独立临时 worktree 上实跑 `interactive.py` / `.codex/hooks.json` 命令，验证全部 6 项绕过反例被 `permissionDecision: "deny"` 拒绝、here-string 与普通 Bash 放行、Py/Web `PostToolUse` 亚秒级格式化与跨 worktree 租约续期无竞态。
- **接缝 4（双层 CI / 覆盖率 / 静态门子面）**：`task harness-check`、`task type-all`（含全量 `tooling/`+`scripts/`）、`task lint`（含 `TID251`）、`task check-web`（含 `*.type-test.ts`）、`task entry-consistency` 全绿；`replay.py --since <sha>` 历史 30 提交零漏选；覆盖率门对低于 90% 的构造补丁与低分支样本 fail-closed 拒通过；CI 状态机测试证明 `main` 深度层不跳过、主干并发不取消、freeze 写清闭环成立。
- **接缝 4（容器与发布单源验证子面）**：`task artifact-gate`（与 `release.yml` 共用唯一 CLI）端到端通过，验证 `ditto-web.tar` 成员路径无 `./` 前缀、`docker compose` 拉起 `ditto-api` 与 `ditto-job` 均健康通过、双栈 SBOM/Trivy 扫描通过且 `release.yml` 策略测试确认深度层与全 5 制品 Attestation 校验生效。

## 执行记录与收尾核验（2026-12-11）

### 已合入主干的三批交付

| 批次 | PR | 合并 SHA（`main`） | 核心交付与评审收口 |
| --- | --- | --- | --- |
| **Batch 0A** | [PR #24](https://github.com/Chevy7/ditto/pull/24) | `92593bd06`（实现 `9440e85b1` / 修复 `3fdc10cf9`） | 拆分 `policy.py`/`interactive.py`/`runner.py` 删除 `hook.py`；Py3.9 兼容与 6 绕过/2 误杀闭环；标准 `permissionDecision: "deny"`；双栈 Biome `PostToolUse` + `pre-commit`；`lease.py` 续租 `_shared_guard` 与 `routes:generate`/`build:tokens`；`module_graph.py` 3 漏洞；落地纯 stdlib `coverage_gate.py` 与 `coverage_baseline.json`（79.8%）；清零 `tooling/`+核心 `scripts/` 35 类型错；`TID251`/`extraPaths`/`scripts/type.py` 并发/`scripts/test.py --snapshot`/`*.type-test.ts`；`Chevy7/ditto` 身份、死依赖与 `0600` 权限清理 |
| **Batch 0B** | [PR #25](https://github.com/Chevy7/ditto/pull/25) | `916168adb`（实现 `ba1766a76` / 修复 `bc10f5ed5`, `a5d059507`） | `main_evidence.verify_deep` + `ci.py` 闭合 `main` 深度层 7 天盲区；`ci.yml`/`deep-ci.yml`/`security.yml` 并发改为 PR-only `cancel-in-progress` + 非 PR `run_id` 隔离；`freeze-manager` 单调并集/读回/防乱序/防 `skipped` 污染；`coverage_gate.py` 与 `--snapshot` 接入 CI；`toolchain.py --workspace` 隔离运行时；纯后端去 `web-build`；`deep-web-build` 共享构建与 `container-smoke` 切 `workspace: python`；`slow_test_gate --markers`；PR 增量 `gitleaks`；macOS `libomp` 缓存 |
| **Batch 0C** | [PR #26](https://github.com/Chevy7/ditto/pull/26) | `e6ad10c01`（实现 `981ba9f72` / 修复 `844dd01d2`） | `artifact_gate.py` 单源 CLI 参数化 + Web SBOM Trivy 扫描 + 单行镜像引用；`release.yml` 删重复 bash 委托 `artifact_gate` + 增 `deep-ci`/无冻结前置门 + 全 5 制品 Attestation 校验；新增 `ditto_apps.jobs.container_runner` 去除 `ditto-job` `/bin/sh` 依赖；统一 `Dockerfile` 至 Debian 13 (`slim-trixie`) 与 `--no-install-workspace` 分层 + BuildKit GHA 缓存；扩展 `.github/renovate.json` 覆盖 `pre-commit` 与 5 个安全镜像 |

### 2026-12-11 审计复核与收尾修复（分支 `codex/local-179-closeout-ci-green`）

复核全部交付与 `main` 实时 CI（runs `48740976475`/`48740976567`/`48754444085`/`48754444053`，存在活跃 `DEEP_LAYER_MERGE_FREEZE`：`lanes=container-smoke,platform-smoke`），在本收尾批完成余项修复：

1. **OSV 快速门消红**：持 integrator lease 将 dev 传递依赖 `soupsieve` 由 `2.10` 升至 `4.1.4` 真修 3 条通告；按维护者 2026-12-11 裁决分别在根 `osv-scanner.toml`（尚无上游修复版的 `orjson`：`PYSEC-2026-4403`/`4405`/`4406`，Ditto 为本地单用户 loopback 工作站）与同目录 `deploy/agent-sandbox/osv-scanner.toml`（暂缓规划的 `deploy/agent-sandbox/sbom.spdx.json` Debian 通告：`DSA-6572-1`、`DLA-4792-1`/`4854-1`/`4867-1`）登记 30 天到期复审（`2027-01-10`）。**后续跟踪**：定期复核 `orjson` 上游修复版发布或替代迁移评估（`prefect` 传递依赖）。
2. **容器 Trivy 消红**：下载 `release-evidence` 确认 `trivy-backend.json` 4 条 HIGH 全部来自旧 Debian 13 distroless 基座（`libc6`、`libssl3t64`×2、`libzstd1`），升级 `deploy/docker/Dockerfile` 的 `distroless/python3-debian13` 与 `distroless/base-debian13` 至含已修复版本的官方最新多架构 digest（零 `.trivyignore` 豁免）。
3. **macOS `platform-smoke` 8/8 连续超时消红**：确认单跑 `etf-allocation-editor.test.tsx` 仅 1.47s，根因是 3 vCPU `macos-15` 上 `check-backend & check-web` 并行（叠加 Batch 0A 并发 `basedpyright`）造成严重 CPU 争用；改为顺序执行 `task check-web` 与 `task check-backend`。
4. **Merge Freeze 403 切换 fail-closed**：确认仓库 `DITTO_AGENT_PAT` 已配置并经 live 写冻结验证，将 `ci.yml` 与 `deep-ci.yml` 全部 403 降级分支恢复为 `exit 1` 并同步 `test_repository_policy.py`。
5. **小缺陷与文档收口**：修复 `coverage_gate.py` `.lstrip("./")` 误截点前缀路径、补齐 Codex Hook Python 3.9 兼容自动化守卫（`test_validation.py`）、修正 `docs/agents/issue-tracker.md` 残余 `cosmos-arc/ditto` 与 `system_tests.py` 过期注释、关闭 `toolchain-shadow.yml` `cancel-in-progress` 防丢主干采样、同步更新 `agent-harness.md`/`testing.md`/`toolchain.md`/`.github/workflows/README.md` 与 `local-179`/`local-180` 票据。
6. **已知留待后续关注项（非本批阻断）**：`@tanstack/router-plugin@1.169.0` 声明 peer `@tanstack/react-router ^1.170.46` 且 `bun.lock` 存在两份 `router-core`（1.169.0 / 1.171.39），后续 Web 依赖升级批需按上游真实 peer 关系对齐而非机械同号；`routeTree.gen.ts`/`dist/tokens` 为每 worktree gitignored 产物，当前纳入跨 worktree lease 存在一定体验摩擦，可结合 `local-174` 复评；生产构建 E2E 的 Chart Cockpit PNG/CSV 导出与 axe 用例在 `/showcase` 限 DEV 后已删未迁，待 `local-176`/`177` 迁至真实业务图表面板。
