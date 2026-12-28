# GitHub Actions governance

Ditto 将 CI、安全、分片时长维护与发布证据分成职责明确的工作流，并按 [ADR 0023](../../docs/adr/0023-delivery-reliability-closure-and-merge-freeze-retirement.md) 采用“PR 并行快速门 + 适用深度门 + GitHub 服务端 `ditto-main` Ruleset”治理（原存在并发竞态的全局 `DEEP_LAYER_MERGE_FREEZE` 已正式退役）。所有第三方 Action 使用完整 40 位 commit SHA，工作流顶层默认只有 `permissions: contents: read` 且严禁顶层 `paths` 过滤；写权限只在 `security.yml` CodeQL 上传（`security-events: write`，不进入 `ci.yml`）与 `release.yml` GHCR/attestation/Release job 局部开放。

## 并行双门禁（ADR 0023）

- **`ci.yml` 快速门（稳定必需检查：`CI gate`）**：
  - `repository-policy`（`fetch-depth: 0`）：路径选择（`tooling/ci/ci.py` 区分纯后端路由/模型/高危与全栈改动，纯后端非容器入口改动跳过 `web-shards`/`web-build`/`web-quality`/`skill-validation`/`container-smoke`）、`MAIN_EVIDENCE` 同树核验、PR 阶段全史提交级+树级 `.gitleaksignore` 存活校验（`python3 -m tooling.ci.gitleaksignore --require-full-history`）与 diff hygiene；
  - `backend-types`（单 job 内依次执行 format/lint/type-all）、无过滤 marker 收集（`marker-dump`）、独立并行 `@pytest.mark.snapshot` 黄金快照回归（`golden-snapshot`，上传 `junit-snapshot.xml`）、**6 个均衡后端分片**（`backend-shards` `0..5`）、coverage 合并与本地权威覆盖率 4 条红线（`tooling.quality.coverage_gate`，PR 场景下 `web-quality` 使用 `fetch-depth: 0` 确保 Patch 覆盖率 diff 完整）、PIT marker + OpenAPI conformance + 黄金快照（`--marker snapshot` 对齐 `marker-dump`）红线证据；
  - `api-contract`：OpenAPI 导出/Redocly/`oasdiff` 审阅差异/Web schema 零漂移单提交契约一致性检查；Web-only PR 未运行 `backend-shards` 时直跑 `task contract-conformance -- --junitxml=...` 并经 `tooling.quality.required_suite_evidence --junit-file` 证明非空且 `skipped == 0`；
  - `architecture-harness`（`task arch-check` + `task harness-check`）、`skill-validation`（改动 `.agents/skills/**` 或 `AGENTS.md`/`**/AGENTS.md` 时执行 `task harness-validate`）、**3 个并行前端覆盖率分片**（`web-shards` `1..3`，输出经 SHA-256 清单认证的 Vitest blob）与 `web-quality`（合并原始 V8 覆盖率计数、校验全仓未触及源文件分母完整并执行全局/API 分支与 PR Patch 90% 门禁）、`web-build`、`security-quick`（调用无写权限 `security-quick.yml`，执行 PR 增量 `ghcr.io/gitleaks/gitleaks` + OSV）。
  - `ci-gate` 权限为 `{}`，`timeout-minutes: 5`；不依赖任何 `DITTO_AGENT_PAT` 或仓库变量。
- **`deep-ci.yml` 深度层（稳定必需检查：`Deep CI gate`）**：
  - PR 阶段与 `ci.yml` 并行触发；纯文档与纯技能/`AGENTS.md` PR 无适用深度车道，`deep-gate` 快速放行（不跳过、不悬挂），后端/Web/全栈 PR 按适用范围并行运行 `system-e2e` / `backend-capacity` / `container-smoke` / `security-full`；
  - `platform-smoke`（仅 `macos-15`；普通 `main` push 已按 `local-230` `B3` / `D2` 取消逐提交托管 Mac 排队，并在 `deep-gate` 摘要中显式标注“本次主干推送未安排托管 macOS 验证，不构成平台发行证明”；仅在周度 schedule 与手动 `workflow_dispatch` 中经共享 composite action `./.github/actions/verify-macos-platform` 调用单一入口 `task verify-macos` 执行四项平台专项并上传 `platform-macos-receipt-*` 回执；Windows 一路已于 2026-12-10 移除）；
  - 共享 `deep-web-build`（单次构建 `apps/web/dist` 供 `system-e2e` 与 `container-smoke` 复用）；
  - `system-e2e` 与 `system-e2e-verify`（按 `tooling/ci/system_e2e_groups.py` 的 `SYSTEM_E2E_GROUPS` 拆为 `primary` / `decision-factors` / `visual-backtest` / `markets-perf` 4 组并行覆盖全部 9 条隔离车道与 17 权威路由 + `@axe-core/playwright`，并由 `system-e2e-verify` 按 `$GITHUB_SHA` 清单 fail-closed 核验 4 组/9 车道不重不漏；其中 `primary` 保持独立跨域与重启/黑洞/失配语义，`markets-perf` 保持 `workers=1` 独占资源运行 5,000 股 `<=33ms` 热图帧率断言；通过 `tooling.ci.playwright_linux_deps` 缓存并校验 Chromium、headless-shell、`ldd` 共享库、CJK 字体清单与实机无头启动探针，命中时免 `apt` 安装，任一车道失败即时输出 `::error::` 注解与复现命令）；
  - `backend-capacity`（独立并行 job，保持 `OMP/OPENBLAS/MKL/POLARS=1` 与 `-n 0 --no-cov` 执行 `@pytest.mark.capacity` 慢测试，并经 `required_suite_evidence --marker capacity` fail-closed 核验）；
  - `container-smoke`（`workspace: python`，消费 `deep-web-build` 工件并复用 `ditto-ci` BuildKit GHA 缓存，仅 `main` push 写回缓存、PR/定时/非主干 dispatch 走 `--buildx-cache-read-only`；经 `deploy/docker/Dockerfile` 离线构建单包 `ditto` wheel 与内嵌静态 Web 的 distroless 镜像，完成非 root Trivy `:ro` 扫描/SBOM/`/readyz` + 静态 Web 烟测）；
  - `security-full`（调用 `security.yml` 按变更栈语言矩阵 `codeql_languages` 执行 CodeQL；PR/push 使用 `.github/codeql/codeql-config.yml` 聚焦生产与工具链源码，周度 schedule 与手动 `workflow_dispatch` 保留全树无排除扫描。**检测时点变化（`D3`）**：`.github/codeql/codeql-config.yml` 排除的测试与夹具路径 `**/tests/**`、`tests/**`、`apps/web/src/test/**`、`apps/web/src/**/*.test.ts`、`apps/web/src/**/*.test.tsx`、`apps/web/src/**/*.type-test.ts` 内的 CodeQL 告警不在常规 PR/push 阶段扫描，改由每周一 01:11 UTC `schedule` 与手动 `workflow_dispatch` 全树扫描统一发现；生产包 `packages/*/src`、`apps/backend/src`、`apps/web/src` 非测试代码、`tooling/`、`scripts/` 与 `.github/workflows/*` 仍在每次适用 PR/push 实时扫描）。
  - 周度 schedule（周一 01:11 UTC）强制全量，深度层不会被路径选择永久跳过；`deep-gate` 权限为 `{}`，`timeout-minutes: 5`。
- **`platform-macos.yml` 独立可复用 macOS 平台验证（`local-230` `B3` / `D2`）**：
  - 同时支持 `workflow_call`（供 `release.yml` 内联调用）、`workflow_dispatch`（按需单独跑 Mac 专项）与每日活跃开发日 `schedule`（`23 17 * * *` UTC）；
  - `precheck` 轻量 Linux 作业通过纯标准库 `tooling/ci/macos_platform_proof.py` 决策：`schedule` 模式下定位最近一次 `Platform smoke (macos-arm64)` 实跑通过（`steps > 0`）的 `main` SHA，若当前 `main` HEAD 累计无非文档/非技能代码或文件模式变化则直接跳过不申请 `macos-15` 运行器；`release`（`if-unproven`）模式下仅当**同一精确 `GITHUB_SHA`** 已具备实跑通过且无更晚失败/取消尝试的 Mac 证据时免重复取机，否则内联拉起 `platform-smoke`；
  - 两个工作流的 `platform-smoke` 都先记录取得 runner，再在同一作业中检出当前提交一次并关闭凭据留存。Linux 作业的文件不会带到 Mac，本地动作加载前必须已有仓库。检出或加载失败时保留 `runner_started`，查首个失败步骤，区分启动失败与套件失败。
  - 两者共用 `./.github/actions/verify-macos-platform` -> `task verify-macos` -> `tooling/dev/verify_macos.py`（单源消费 `tooling/quality/platform_manifest.py` 的 `MACOS_PLATFORM_SUITE` 四项专项）。

**本地权威覆盖率门禁（2026-12-11 local-179 / 2026-12-15 local-185）**：`backend-tests` 与 `web-quality` 使用无云端 SaaS 依赖的 `tooling.quality.coverage_gate` 强制阻断全部 4 条红线（后端总行 ≥90%、分支棘轮基线 `tooling/quality/coverage_baseline.json`、`backend-critical` ≥90%、双栈 PR Patch ≥90%）。废弃的 `codecov/codecov-action` 与 `id-token: write` 已从 `ci.yml` 移除；`.github/codecov.yml` 仅作为覆盖率忽略规则同源配置保留。

### 退役记录：全局 Merge Freeze（`DEEP_LAYER_MERGE_FREEZE`）

原 `#538` 引入的 `freeze-manager` 作业及仓库变量 `DEEP_LAYER_MERGE_FREEZE` 已按 ADR 0023 彻底退役，消除并发主干写入丢车道竞态及常规 CI 对高权限 `DITTO_AGENT_PAT` 的强耦合。防线由 PR 并行等待 `CI gate` + `Deep CI gate` 与 GitHub 服务端 `ditto-main` Ruleset 直接承担。

### 可选事件通知（`notify.yml`）与并发保护

`pull_request_review`（submitted）与 `workflow_run`（CI / Deep CI / macOS Platform completed）事件由 `notify.yml` 直接调用单源诊断模块 `python3 -m tooling.ci.platform_smoke_diagnosis notify-event` 输出机器可读 JSON 摘要（统一核验运行状态、同 SHA 补跑次数上限、无 runner 分配与 `steps == 0`）；若配置可选 `DITTO_AGENT_PAT`（仅需最小 `contents: write` 用于 `repository_dispatch`），会带显式超时（`--connect-timeout 10 --max-time 20`）发送 `ditto-loop-event`。**`notify.yml` 完全可选且非阻断**，未配置 PAT 时静默降级为仅摘要输出，绝不阻塞任何 CI、合并或发布门禁。

`ci.yml`、`deep-ci.yml`、`security-quick.yml` 与 `security.yml` 仅对 `pull_request` 开启 `cancel-in-progress: ${{ github.event_name == 'pull_request' }}`；非 PR（`main` push/schedule/dispatch）按 `github.run_id` 隔离并发组且绝不互相取消。

### 周度分片时长刷新（`shard-durations-refresh.yml`）

`shard-durations-refresh.yml` 是完全只读、非阻断的周度维护工作流（每周一 03:37 UTC + 手动 `workflow_dispatch`，支持可选 `run_id` 与 `drift_threshold` 输入；顶层 `permissions: contents: read`，job 级仅追加 `actions: read` 与 `pull-requests: read`）：

1. 同时检索近期 `main` 上成功的 `ci.yml` run 与最近合入 `main` 的 PR 对应成功 `ci.yml` run，按 `(created_at, run_id)` 选择拥有完整 6 片 `backend-shard-*` 工件的**最新**候选（避免 `main` 跳过分片时挑中几周前的陈旧 run），并以流式字节上限安全解压 `junit-*.xml`（所有 `gh api` 调用均配置显式超时）。
2. 通过 `tooling.quality.shard_durations_refresh` 复用权威 `tooling.quality.test_shards.refresh_durations`（含自动裁剪已删测试条目）生成候选 `shard_durations.json`，并与仓内基线比对新增/删除条目数及耗时漂移。
3. 将候选 `shard_durations.json`、`shard-durations.patch`、`drift-report.json` 与 `drift-summary.md` 上传为 30 天 artifact 并写入 Step Summary；漂移超阈值时输出直接可应用的 PR 建议。

## Required checks 与服务端 Ruleset（`ditto-main`）

GitHub 服务端 `ditto-main` Ruleset（单人仓库硬约束，未启用 merge queue）配置如下：

- `deletion`（禁止删除 `main`）与 `non_fast_forward`（禁止强推）；
- `required_linear_history`（强制线性历史，与 squash 合并一致）；
- `pull_request`（强制通过 PR 合入，`required_approving_review_count: 0`，`dismiss_stale_reviews_on_push: false`）；
- `required_status_checks`（`strict_required_status_checks_policy: true`，`integration_id: 15368` 钉死 GitHub Actions）：
  - `CI gate`
  - `Deep CI gate`
- `bypass_actors: []`（零常驻豁免，杜绝误直推或带红合并）。紧急生产故障通道：仓库管理员可在 GitHub 管理面临时调整 `ditto-main` ruleset，所有变更均由 GitHub Ruleset History 不可篡改审计留痕，故障恢复后立即还原。

选择层在 `tooling/ci/ci.py`（代码单一权威），输出 `required`（快速门 job）、`deep`（深度层 job）、`needs_deep_web_build` 与 `codeql_languages`。主分支 push 时：
- 快速门仍核验 PR 同树证据（`MAIN_EVIDENCE`，#351），命中后收窄为常驻门，未命中则回退全量快速门；
- 深度层：普通 `main` push 不再默认调度 `macos-15` `platform-smoke`（`deep-gate` 显式输出未安排 macOS 验证声明，绝不伪造平台通过）；当 `MAIN_EVIDENCE == verified` 且（diff 为纯常规文件模式的 `docs`/`skills` 或同树已有绿灯 `DEEP_EVIDENCE == verified`）时深度层无需重跑任何车道，仅在 `DEEP_EVIDENCE != verified` 时按 `CHECK_BASE_SHA..GITHUB_SHA` 补跑对应 Linux 深度车道（`MAIN_EVIDENCE != verified` 或出现非常规文件模式时 fail-closed 跑满全部 Linux 深度车道）。托管 macOS 验证收敛至 `platform-macos.yml`（活跃日增量巡检 + 手动按需 + `release.yml` 发行硬门禁）与 `deep-ci.yml` 每周一定时全量巡检。

`ci-gate`/`deep-gate` 要求各自选中的检查全部成功，不适用的检查允许跳过；失败、取消、缺失结果或错误跳过均不能通过。

安全扫描按权限最小化拆为两份可复用工作流：
- `security-quick.yml`（由 `ci.yml` 通过 `workflow_call` 调用，仅需 `contents: read`，零 `security-events: write`）：gitleaks（`ghcr.io/gitleaks/gitleaks` digest-pinned，PR 增量 `base..head` + shallow fail-closed）+ OSV 递归锁文件扫描（全史 `.gitleaksignore` 存活校验同时前置到 `ci.yml` 的 `repository-policy`）；
- `security.yml`（由 `deep-ci.yml` 与周度 schedule 调用，仅 CodeQL job 局部持有 `security-events: write`）：
  - 深度层：`full-analysis=true, skip-quick=true` → CodeQL（按 `codeql_languages` 动态选择 Python / JavaScript-TypeScript / Actions 矩阵，PR/push 启用 `.github/codeql/codeql-config.yml` 排除测试树，本地分析+证据工件+Code Scanning 上传）；
  - 周度：`skip-quick=false, use-production-config=false` 全量强制（全三语言全树 CodeQL + gitleaks `--all` 全史 + OSV），另含文档链接检查（`docs-links`）。

## 构建与范围控制面（ADR 0022）

根 `Taskfile.yml` + `uv`（单包 `hatchling` + 原生 `tach` 边界）+ `pnpm`（Node 24）+ `tooling/agent_harness/impact_scope.py`（原生 `tach` Python 影响图与 Web dependency-cruiser）构成唯一本地与 CI 控制面；路径分类与 fail-closed 验证范围升级由 `tooling/agent_harness` 单源承担；历史范围回放命令：

```bash
uv run --no-sync python -m tooling.agent_harness.impact_scope report \
  --base <sha> --head <sha>
```

## Release artifacts

`release.yml` 在 `vX.Y.Z` tag 或显式手动版本上按 SLSA 单次构建同 digest 原则构建并验证双架构发布集：
1. `build` 前置门（最小权限 `actions: read, contents: read`）调用权威函数 `assert_manifest_version_parity` 校验三清单版本一致（`pyproject.toml` / `package.json` / `apps/web/package.json`），要求发布 SHA 位于 `main` 且精确 SHA 已有成功的 `ci.yml` 与 `deep-ci.yml` 运行；分别计算 `linux/amd64` 与 `linux/arm64` 的 `environment_identity` 锁哈希，执行 `task web-build` 后调用 `artifact_gate --web-only` 生成并校验 `ditto-web.tar`、`ditto-web.spdx.json` 与非 root Trivy Web SBOM 扫描（不触碰 BuildKit 缓存），上传 `ditto-web-staging-<sha>`。与此同时，`platform-proof` 作业与 `build` 并行调用 `platform-macos.yml`（`mode: if-unproven`）：核验**同一精确 `GITHUB_SHA`** 是否已具备实跑通过（`steps > 0`）且最新尝试无失败/取消的 macOS 平台证据（严禁借用父/子提交绿灯）；若已具备则直接复用免排队，若未具备则内联在 `macos-15` 执行 `task verify-macos`，并与 `build` 共同作为 `publish-image` 与 `publish` 的硬前置依赖。
2. `publish-image` 下载并核验 `ditto-web-staging-<sha>`、解压已验证 Web 产物并安装 Buildx + QEMU：
   - **`vX.Y.Z` tag `push`**：对 `linux/amd64` 与 `linux/arm64` 各自**仅构建一次**（按各自 `DITTO_RESEARCH_ENVIRONMENT_LOCK_HASH` 与独立缓存域 `push-by-digest=true,name-canonical=true` 推送未打标签的不可变 digest）；随后立即调用 `artifact_gate --image-ref <image>@<digest> --skip-web`（`linux/arm64` 使用 `--readiness-timeout 120` 并合并捕获容器 `stdout`+`stderr`）直接拉取并校验同一不可变 digest 的 `RepoDigests`、平台、锁哈希、非 root Trivy `:ro` 扫描、架构专属 SPDX SBOM（`ditto-backend-amd64.spdx.json` / `ditto-backend-arm64.spdx.json`）与实机容器冒烟；双架构全部绿灯后才经 `docker buildx imagetools create` 合并双架构 OCI Index 推至 `ghcr.io/chevy7/ditto`，并对 **OCI Index、`linux/amd64`、`linux/arm64` 全部 3 个 digest** 签发并逐一 `gh attestation verify` 验签。
   - **`workflow_dispatch` 演练**：零 GHCR 登录与推送，对双架构各自单次调用 `artifact_gate --buildx-cache-read-only --skip-web`（绝不污染共享 `ditto-ci` / `ditto-ci-arm64` 缓存）并生成双架构 SBOM。
   - 两条路径均归集 `ditto-image.tar`（`linux/amd64`）、`ditto-backend-amd64.spdx.json`、`ditto-backend-arm64.spdx.json`、`ditto-web.tar`、`ditto-web.spdx.json` 与 `SHA256SUMS` 并上传 `ditto-release-staging-<sha>`。
3. `publish` job 零 checkout，下载 `ditto-release-staging-<sha>` 并核验 `SHA256SUMS`，对全部 6 项文件制品统一签发并逐一 `gh attestation verify` 验签，在 `vX.Y.Z` tag push 时经 `gh release create --generate-notes` 随双架构 SBOM、Sigstore bundle 与全 3 个 OCI digest 验证指引一并发布 GitHub Release。

## Repository settings required outside Git

这些设置无法由仓库文件安全完成，必须在 GitHub 管理面配置：

- 启用 `ditto-main` branch ruleset：强制 `deletion`、`non_fast_forward`、`required_linear_history`、`pull_request`（`required_approving_review_count: 0`）、`required_status_checks`（`strict_required_status_checks_policy: true`，要求 GitHub Actions 的 `CI gate` 与 `Deep CI gate`），且 `bypass_actors: []`；
- 启用 Code scanning；
- 启用 artifact attestations；
- （可选）如启用 Agent 侧事件推送，配置仅含最小 `contents: write` 权限的 `DITTO_AGENT_PAT` secret 供 `notify.yml` 发送 `repository_dispatch`；不配置也不影响任何 CI/合并/发布流程；
- 安装并授权 Renovate GitHub App，只保留 Renovate 一个依赖机器人；
- 配置 tag/release ruleset，限制 `v*` tag 创建权限；
- 如仓库属于组织，配置 Actions allowlist，仅允许已批准的 SHA-pinned Action。
