# GitHub Actions governance

Ditto 将 CI、安全、分片时长维护与发布证据分成职责明确的工作流，并按 [ADR 0023](../../docs/adr/0023-delivery-reliability-closure-and-merge-freeze-retirement.md) 采用“PR 并行快速门 + 适用深度门 + GitHub 服务端 `ditto-main` Ruleset”治理（原存在并发竞态的全局 `DEEP_LAYER_MERGE_FREEZE` 已正式退役）。所有第三方 Action 使用完整 40 位 commit SHA，工作流顶层默认只有 `permissions: contents: read` 且严禁顶层 `paths` 过滤；写权限只在 `security.yml` CodeQL 上传（`security-events: write`，不进入 `ci.yml`）与 `release.yml` GHCR/attestation/Release job 局部开放。

## 并行双门禁（ADR 0023）

- **`ci.yml` 快速门（稳定必需检查：`CI gate`）**：
  - `repository-policy`（`fetch-depth: 0`）：路径选择（`tooling/ci/ci.py` 区分纯后端路由/模型/高危与全栈改动，纯后端非容器入口改动跳过 `web-build`/`web-quality`/`skill-validation`/`container-smoke`）、`MAIN_EVIDENCE` 同树核验、PR 阶段全史提交级+树级 `.gitleaksignore` 存活校验（`python3 -m tooling.ci.gitleaksignore --require-full-history`）与 diff hygiene；
  - `backend-types`（单 job 内依次执行 format/lint/type-all）、无过滤 marker 收集（`marker-dump`）、**6 个均衡后端分片**（`backend-shards` `0..5`）、coverage 合并与本地权威覆盖率 4 条红线（`tooling.quality.coverage_gate`，PR 场景下 `web-quality` 使用 `fetch-depth: 0` 确保 Patch 覆盖率 diff 完整）、`@pytest.mark.snapshot` 黄金快照回归、PIT marker 与 OpenAPI conformance 红线证据；
  - `api-contract`：OpenAPI 导出/Redocly/`oasdiff`/Web schema 零漂移检查 + cohort 兼容性校验；Web-only PR 未运行 `backend-shards` 时直跑 `task contract-conformance -- --junitxml=...` 并经 `tooling.quality.required_suite_evidence --junit-file` 证明非空且 `skipped == 0`；
  - `architecture-harness`（`task arch-check` + `task harness-check`）、`skill-validation`（改动 `.agents/skills/**` 或 `AGENTS.md`/`**/AGENTS.md` 时执行 `task harness-validate`）、`web-quality` / `web-build`、`security-quick`（调用无写权限 `security-quick.yml`，执行 PR 增量 `ghcr.io/gitleaks/gitleaks` + OSV）。
  - `ci-gate` 权限为 `{}`，`timeout-minutes: 5`；不依赖任何 `DITTO_AGENT_PAT` 或仓库变量。
- **`deep-ci.yml` 深度层（稳定必需检查：`Deep CI gate`）**：
  - PR 阶段与 `ci.yml` 并行触发；纯文档与纯技能/`AGENTS.md` PR 无适用深度车道，`deep-gate` 快速放行（不跳过、不悬挂），后端/Web/全栈 PR 按适用范围并行运行 `system-e2e` / `container-smoke` / `security-full`；
  - `platform-smoke`（仅 `macos-15`；仅在非纯文档/非纯技能的 `main` push、周度 schedule 或 `workflow_dispatch` 运行，纯文档/纯技能主干推送直接跳过 macOS 巡检；按 Playwright 版本钉死 WebKit 缓存，执行 `task platform-native-test` + `task platform-backend-unit` + `task platform-api-smoke` + macOS WebKit 烟测；已移除无消费者的废弃 `libomp` 安装步骤；Windows 一路已于 2026-12-10 移除）；
  - 共享 `deep-web-build`（单次构建 `apps/web/dist` 供 `system-e2e` 与 `container-smoke` 复用）；
  - `system-e2e`（11 条全栈 Playwright 旅程，100% 覆盖 16 权威路由与 Dark/Light `@axe-core/playwright`；当 `needs-backend-capacity == 'true'` 时在同一 job 内运行 `@pytest.mark.capacity` 慢测试）；
  - `container-smoke`（`workspace: python`，消费 `deep-web-build` 工件并复用 `ditto-ci` BuildKit GHA 缓存，仅 `main` push 写回缓存、PR/定时/非主干 dispatch 走 `--buildx-cache-read-only`；经 `deploy/docker/Dockerfile` 离线构建单包 `ditto` wheel 与内嵌静态 Web 的 distroless 镜像，完成非 root Trivy `:ro` 扫描/SBOM/`/readyz` + 静态 Web 烟测）；
  - `security-full`（调用 `security.yml` 执行 CodeQL）。
  - 周度 schedule（周一 01:11 UTC）强制全量，深度层不会被路径选择永久跳过；`deep-gate` 权限为 `{}`，`timeout-minutes: 5`。

**本地权威覆盖率门禁（2026-12-11 local-179 / 2026-12-15 local-185）**：`backend-tests` 与 `web-quality` 使用无云端 SaaS 依赖的 `tooling.quality.coverage_gate` 强制阻断全部 4 条红线（后端总行 ≥90%、分支棘轮基线 `tooling/quality/coverage_baseline.json`、`backend-critical` ≥90%、双栈 PR Patch ≥90%）。废弃的 `codecov/codecov-action` 与 `id-token: write` 已从 `ci.yml` 移除；`.github/codecov.yml` 仅作为覆盖率忽略规则同源配置保留。

### 退役记录：全局 Merge Freeze（`DEEP_LAYER_MERGE_FREEZE`）

原 `#538` 引入的 `freeze-manager` 作业及仓库变量 `DEEP_LAYER_MERGE_FREEZE` 已按 ADR 0023 彻底退役，消除并发主干写入丢车道竞态及常规 CI 对高权限 `DITTO_AGENT_PAT` 的强耦合。防线由 PR 并行等待 `CI gate` + `Deep CI gate` 与 GitHub 服务端 `ditto-main` Ruleset 直接承担。

### 可选事件通知（`notify.yml`）与并发保护

`pull_request_review`（submitted）与 `workflow_run`（CI/Deep CI completed）事件由 `notify.yml` 输出为机器可读 JSON 摘要；若配置可选 `DITTO_AGENT_PAT`（仅需最小 `contents: write` 用于 `repository_dispatch`），会带显式超时（`--connect-timeout 10 --max-time 20`）发送 `ditto-loop-event`。**`notify.yml` 完全可选且非阻断**，未配置 PAT 时静默降级为仅摘要输出，绝不阻塞任何 CI、合并或发布门禁。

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

选择层在 `tooling/ci/ci.py`（代码单一权威），输出 `required`（快速门 job）、`deep`（深度层 job）与 `needs_deep_web_build`。主分支 push 时：
- 快速门仍核验 PR 同树证据（`MAIN_EVIDENCE`，#351），命中后收窄为常驻门，未命中则回退全量快速门；
- 深度层：若 `MAIN_EVIDENCE == verified` 且 diff 为纯常规文件模式的 `docs` 或 `skills`（含 `AGENTS.md`），直接跳过 `macos-15` `platform-smoke` 与其余深度车道；否则仅当同树已有绿灯 `deep-ci.yml` 证据（`DEEP_EVIDENCE`，经 `tested-commit-deep-*` 工件核验）时收窄为 `platform-smoke`，未命中时按 `CHECK_BASE_SHA..GITHUB_SHA` 执行适用深度车道 + `platform-smoke`（基线缺失或出现非常规文件模式时 fail-closed 到全量深度层）。

`ci-gate`/`deep-gate` 要求各自选中的检查全部成功，不适用的检查允许跳过；失败、取消、缺失结果或错误跳过均不能通过。

安全扫描按权限最小化拆为两份可复用工作流：
- `security-quick.yml`（由 `ci.yml` 通过 `workflow_call` 调用，仅需 `contents: read`，零 `security-events: write`）：gitleaks（`ghcr.io/gitleaks/gitleaks` digest-pinned，PR 增量 `base..head` + shallow fail-closed）+ OSV 递归锁文件扫描（全史 `.gitleaksignore` 存活校验同时前置到 `ci.yml` 的 `repository-policy`）；
- `security.yml`（由 `deep-ci.yml` 与周度 schedule 调用，仅 CodeQL job 局部持有 `security-events: write`）：
  - 深度层：`full-analysis=true, skip-quick=true` → CodeQL（Python、JavaScript/TypeScript、Actions matrix，本地分析+证据工件+Code Scanning 上传）；
  - 周度：`skip-quick=false` 全量强制（gitleaks `--all` 全史 + OSV），另含文档链接检查（`docs-links`）。

## 构建与范围控制面（ADR-0021）

根 `Taskfile.yml` + `uv`（单包 `hatchling` + 原生 `tach` 边界）+ `pnpm`（Node 24）+ `tooling/agent_harness/impact_scope.py`（原生 `tach` Python 影响图与 Web dependency-cruiser）构成唯一本地与 CI 控制面；路径分类与 fail-closed 验证范围升级由 `tooling/agent_harness` 单源承担；历史范围回放命令：

```bash
uv run --no-sync python -m tooling.agent_harness.impact_scope report \
  --base <sha> --head <sha>
```

## Release artifacts

`release.yml` 在 `vX.Y.Z` tag 或显式手动版本上构建并验证双端同构最小发布集：
1. `build` 前置门调用权威函数 `assert_manifest_version_parity` 校验三清单版本一致（`pyproject.toml` / `package.json` / `apps/web/package.json`），要求发布 SHA 位于 `main` 且精确 SHA 已有成功的 `ci.yml` 与 `deep-ci.yml` 运行；同时分别计算 `linux/amd64` 与 `linux/arm64` 的 `environment_identity` 锁哈希。
2. `build` 委托单源 CLI `python -m tooling.release.artifact_gate`（`--platform linux/amd64`，复用 `ditto-ci` BuildKit 缓存）构建与核验内嵌静态 Web 的单镜像、Web 静态制品 tar、Backend 与 Web 各一份 SPDX SBOM、非 root Trivy 隔离 `:ro` HIGH/CRITICAL 扫描与 `SHA256SUMS`。
3. `publish-image` 在安装 Buildx + QEMU 后先经 `artifact_gate --platform linux/arm64` 对 `linux/arm64` 镜像同样完成 Trivy/SBOM/烟测核验，随后在 `vX.Y.Z` tag push 时分别按各自架构的 `DITTO_RESEARCH_ENVIRONMENT_LOCK_HASH` 与独立缓存域按 digest 推送 `linux/amd64` 与 `linux/arm64`，经 `docker buildx imagetools create` 合并为双架构 OCI Index 推至 `ghcr.io/chevy7/ditto`，并对 OCI Index digest 签发与校验 GitHub 原生 build provenance attestation。
4. `publish` job 零 checkout，对全部 5 项文件制品逐一执行 `gh attestation verify` 后使用 `--generate-notes` 自动汇总 PR 变更并发布 GitHub Release。

## Repository settings required outside Git

这些设置无法由仓库文件安全完成，必须在 GitHub 管理面配置：

- 启用 `ditto-main` branch ruleset：强制 `deletion`、`non_fast_forward`、`required_linear_history`、`pull_request`（`required_approving_review_count: 0`）、`required_status_checks`（`strict_required_status_checks_policy: true`，要求 GitHub Actions 的 `CI gate` 与 `Deep CI gate`），且 `bypass_actors: []`；
- 启用 Code scanning；
- 启用 artifact attestations；
- （可选）如启用 Agent 侧事件推送，配置仅含最小 `contents: write` 权限的 `DITTO_AGENT_PAT` secret 供 `notify.yml` 发送 `repository_dispatch`；不配置也不影响任何 CI/合并/发布流程；
- 安装并授权 Renovate GitHub App，只保留 Renovate 一个依赖机器人；
- 配置 tag/release ruleset，限制 `v*` tag 创建权限；
- 如仓库属于组织，配置 Actions allowlist，仅允许已批准的 SHA-pinned Action。
