# GitHub Actions governance

Ditto 将 CI、安全、工具链影子评测、分片时长维护与发布证据分成职责明确的工作流，并以双层门禁组织（#538）。所有第三方 Action 使用完整 40 位 commit SHA，工作流顶层默认只有 `permissions: contents: read` 且严禁顶层 `paths` 过滤；写权限只在 CodeQL 上传、merge freeze 变量与发布 attestation 的 job 局部开放。

## 双层门禁（#538）

- **`ci.yml` 快速门（阻断合并）**：repository 策略选择、backend 质量与类型（`backend-types` 单 job 内依次执行 format/lint/type-all）、无过滤 marker 收集（`marker-dump`）、**6 个均衡后端分片**（`backend-shards` `0..5`，Phase 3 Batch 3D 按瘦身后实测 ~351s 总 CPU 时长从 10 片重校为 6 片，实测单片墙钟约 35s、均衡比 1.00×，PR 快速门 p50 目标 `≤3–4 分钟`）、coverage 合并与本地权威覆盖率 4 条红线（`tooling.quality.coverage_gate`）、`@pytest.mark.snapshot` 黄金快照回归、PIT marker 与 OpenAPI conformance 红线证据、api-contract、架构/harness（`task harness-check` 覆盖 `tooling/release/tests`，浅克隆）、Web 质量/Patch 覆盖率门/构建（纯后端改动不触发无消费者的 `web-build`）、安全快检（PR 增量 gitleaks+OSV）。所有 job 经 `setup-toolchain` 的 `workspace: python|web|both` 按栈隔离安装运行时；12 个 Python workspace 包由 Astral 原生 `uv_build` 在毫秒级完成本地/CI 装配。
- **`deep-ci.yml` 深度层（异步，不阻断当前 PR）**：
  - `platform-smoke`（仅 `macos-15`；按月槽缓存 `libomp`，主干/全量路径顺序运行 `task check-web` 与 `task check-backend` 避免 3 vCPU 争用，并执行带缓存的 **macOS Playwright WebKit 烟测** `--project webkit --lane today-markets-v2 --workers 1`；Windows 一路已于 2026-12-10 移除）；
  - 共享 `deep-web-build`（单次构建 `apps/web/dist` 供 `system-e2e` 与 `container-smoke` 复用）；
  - `system-e2e`（精炼后的 11 条全栈 Playwright 旅程，`<2 分钟`，100% 覆盖 16 权威路由与 Dark/Light `@axe-core/playwright`）；
  - `container-smoke`（`workspace: python`，消费 `deep-web-build` 工件并启用 BuildKit GHA 缓存，经 `deploy/docker/Dockerfile` 离线 `uv_build` 构建 distroless 镜像并完成 Trivy/SBOM/`/readyz` 烟测）；
  - `backend-capacity`（容量慢车道）；
  - `security-full`（CodeQL）。
  - 周度 schedule（周一 01:11 UTC）强制全量，深度层不会被路径选择永久跳过。

**本地权威覆盖率门禁与 Codecov（2026-12-11 local-179）**：`backend-tests` 与 `web-quality` 已切换至无云端 SaaS 依赖的 `tooling.quality.coverage_gate` 强制阻断全部 4 条红线（后端总行 ≥90%、分支棘轮基线 `tooling/quality/coverage_baseline.json`、`backend-critical` ≥90%、双栈 PR Patch ≥90%）。Codecov 上传保留 `continue-on-error` 仅作可选展示。

### Merge freeze（深度层兜底）

`deep-ci.yml` 在 main（push/周度/手动 dispatch）上以 `freeze-manager` 维护仓库变量 `DEEP_LAYER_MERGE_FREEZE`：深度层红 → 单调并集写入/更新变量并读回校验（值记录红车道、来源 run 与 SHA，防止并发或乱序 run 覆盖或提前清空较新的冻结），此时 `ci.yml` 的 `ci-gate` 对所有 PR 拒绝通过。**403 与其他非 404 状态一律 fail-closed（exit 1）**：仓库已配置并实证可用 `DITTO_AGENT_PAT`，不允许因权限退化静默跳过冻结读写。解冻条件是当前 run 不早于冻结 run、当前提交不落后于冻结 SHA、且冻结值记录的全部红车道在本轮实际跑绿。写/删失败重试后 loud 失败。冻结期间的修复 PR 经维护者确认其 PR 深度层结果后由维护者手动合并（`--admin` 通道），合入后 main 深度层复绿自动解冻。

### 事件驱动通知（`notify.yml`）与并发保护

`pull_request_review`（submitted）与 `workflow_run`（CI/Deep CI completed）事件被 `notify.yml` 转成机器可读 JSON；配置 `DITTO_AGENT_PAT` secret 后额外发送 `repository_dispatch`（`ditto-loop-event`）。`ci.yml`、`deep-ci.yml` 与 `security.yml` 仅对 `pull_request` 开启 `cancel-in-progress: ${{ github.event_name == 'pull_request' }}`；非 PR（`main` push/schedule/dispatch）按 `github.run_id` 隔离并发组且绝不互相取消。

### 周度分片时长刷新（`shard-durations-refresh.yml`，local-177 Batch 3D）

`shard-durations-refresh.yml` 是完全只读、非阻断的周度维护工作流（每周一 03:37 UTC + 手动 `workflow_dispatch`，支持可选 `run_id` 与 `drift_threshold` 输入；顶层 `permissions: contents: read`，job 级仅追加 `actions: read` 与 `pull-requests: read`，严守 `test_repository_policy.py` 全局不变量且不触碰 `DEEP_LAYER_MERGE_FREEZE`）：

1. 优先从近期 `main` 上成功的 `ci.yml` run 下载完整 6 片 `backend-shard-*` 工件中的 `junit-*.xml`；若近期 `main` push 均命中 `MAIN_EVIDENCE` 跳过分片，则自动回退到最近合入 `main` 的 PR 对应成功 `ci.yml` run。
2. 通过 `tooling.quality.shard_durations_refresh` 复用权威 `tooling.quality.test_shards.refresh_durations`（含自动裁剪已删测试条目）生成候选 `shard_durations.json`，并与仓内基线比对新增/删除条目数及耗时漂移。
3. 将候选清单、`shard-durations.patch`、`drift-report.json` 与 `drift-summary.md` 上传为 30 天 artifact 并写入 Step Summary；漂移超阈值时输出直接可应用的 PR 建议与命令。

### 原生静态工具链影子评测（`toolchain-shadow.yml`，local-180 Phase 5A）

`toolchain-shadow.yml` 是完全独立、非阻断的只读观测工作流，在 `main` push、每日定时（UTC 02:17）与手动 `workflow_dispatch` 上对比 Astral `ty` 对现有静态门的诊断对等性、合成故障拦截力与耗时加速比（Web TypeScript 7.0 / `tsgo` 已于 Batch 5B-1 正式切换并退役 `web-shadow`，Python 架构 `tach` 已于 Batch 5B-2 正式切换并退役 `tach` 影子轨），产物保留 30 天。它不进入 `ditto-main` Required Checks、不修改任何锁文件、不读写 `DEEP_LAYER_MERGE_FREEZE`。

## Required checks

分支保护只要求一个稳定名称（ruleset 无 merge queue 规则，未启用 merge queue）：

- `CI gate`

选择层在 `tooling/agent_harness/ci.py`（代码单一权威，不引入 YAML policy 层），输出 `required`（快速门 job）、`deep`（深度层 job）与 `needs_deep_web_build`。主分支 push 时：
- 快速门仍核验 PR 同树证据（`MAIN_EVIDENCE`，#351），命中后收窄为常驻门，未命中则回退全量快速门；
- 深度层**不再凭快速门证据跳过**：仅当同树已有绿灯 `deep-ci.yml` 证据（`DEEP_EVIDENCE`，经 `tested-commit-deep-*` 工件核验）时收窄为 `platform-smoke`，否则按 `CHECK_BASE_SHA..GITHUB_SHA` diff 真实执行适用深度车道 + `platform-smoke`（基线缺失或出现非常规文件模式时 fail-closed 到全量深度层）。

`ci-gate`/`deep-gate` 要求各自选中的检查全部成功，不适用的检查允许跳过；失败、取消、缺失结果或错误跳过均不能通过。

`security.yml` 由两个工作流通过 `workflow_call` 调用：
- 快速门：`full-analysis=false` → gitleaks（digest-pinned，PR 增量 `base..head` + shallow fail-closed）+ OSV 递归锁文件扫描；
- 深度层：`full-analysis=true, skip-quick=true` → CodeQL（Python、JavaScript/TypeScript、Actions matrix，本地分析+证据工件+Code Scanning 上传）；
- 周度：`skip-quick=false` 全量强制（gitleaks `--all` 全史），另含文档链接检查（`docs-links`）。

## 构建与范围控制面（ADR-0021）

根 `Taskfile.yml` + `uv`（12 包原生 `uv_build`）+ `bun` + `tooling/agent_harness/impact_scope.py`（Python 包依赖图与 Web dependency-cruiser）构成唯一本地与 CI 控制面；路径分类与 fail-closed 验证范围升级由 `tooling/agent_harness` 单源承担；历史范围回放命令：

```bash
uv run --no-sync python -m tooling.agent_harness.impact_scope report \
  --base <sha> --head <sha>
```

## Release artifacts

`release.yml` 在 `vX.Y.Z` tag 或显式手动版本上构建并验证最小发布集：统一委托单源 CLI `python -m tooling.release.artifact_gate` 构建与核验 backend Docker image tar（Debian 13 distroless 基座、阶段 2 离线 `uv_build` 非编辑轮包构建，真实启动并通过 `/readyz` 与四字段身份回读）、Web 静态制品 tar（核验 live runtime config）、Backend 与 Web 各一份 SPDX SBOM、双栈 Trivy HIGH/CRITICAL 扫描、`SHA256SUMS` 与 GitHub 原生 artifact attestation。发布前置门要求发布 SHA 位于 `main`、精确 SHA 已有成功的 `ci.yml` 与 `deep-ci.yml` 运行，且仓库无活跃的 `DEEP_LAYER_MERGE_FREEZE`（仅 HTTP 404 放行）。`publish` job 零 checkout，并对全部 5 项制品逐一执行 `gh attestation verify` 后发布。

## Repository settings required outside Git

这些设置无法由仓库文件安全完成，必须在 GitHub 管理面配置：

- 启用 branch protection/ruleset，并把唯一稳定检查 `CI gate` 设为 required（快速门即合并标准；深度层靠 merge freeze 兜底，不进 required checks）；
- 启用 Code scanning；
- 启用 artifact attestations；
- 配置具备 Actions Variables 读写权限的 `DITTO_AGENT_PAT` secret（**必需**：`ci-gate`、`freeze-manager` 与 `release.yml` 依赖它对 `DEEP_LAYER_MERGE_FREEZE` 执行 fail-closed 读写，403 会直接阻断；`notify.yml` 亦复用该 PAT 发送 `repository_dispatch`）；
- 安装并授权 Renovate GitHub App，只保留 Renovate 一个依赖机器人；
- 配置 tag/release ruleset，限制 `v*` tag 创建权限；
- 如仓库属于组织，配置 Actions allowlist，仅允许已批准的 SHA-pinned Action。
