# GitHub Actions governance

Ditto 将 CI、安全与发布证据分成职责明确的工作流，并以双层门禁组织（#538）。所有第三方
Action 使用完整 commit SHA，工作流默认只有 `contents: read`；写权限只在 CodeQL 上传、
merge freeze 变量与发布 attestation 的 job 局部开放。

## 双层门禁（#538）

- **`ci.yml` 快速门（阻断合并）**：repository 策略选择、backend 质量与类型（`backend-types`
  单 job 内依次执行 format/lint/type-all）、无过滤
  marker 收集（`marker-dump`）、10 分片重切、coverage 合并与本地权威覆盖率 4 条红线
  （`tooling.quality.coverage_gate`）、`@pytest.mark.snapshot` 黄金快照回归、PIT marker 与
  OpenAPI conformance 红线证据、api-contract、架构/harness（`task harness-check` 覆盖
  `tooling/release/tests`，不再单起重复的 `release-policy` job；浅克隆）、Web 质量/
  Patch 覆盖率门/构建（纯后端改动不触发无消费者的 `web-build`）、安全快检（PR 增量 gitleaks+OSV）。
  所有 job 经 `setup-toolchain` 的 `workspace: python|web|both` 输入（底层由 `tooling/dev/toolchain.py --workspace` 执行）按栈隔离安装运行时。快速门目标 p50 ≤5 分钟（#501）：
  目标而非门，超时如实报告不判失败。
- **`deep-ci.yml` 深度层（异步，不阻断当前 PR）**：平台冒烟（只跑 macOS，按月槽缓存 `libomp`，
  主干/全量路径顺序运行 `task check-web` 与 `task check-backend` 避免 3 vCPU 争用；Windows 一路 2026-12-10 拿掉——维护者环境只有 macOS 与 Linux。被删的一路是
  Windows 两条类型门与一条只在 Windows 原生运行的用例
  （`test_artifact_file_primitives_unit.py` 的 reparse point 用例）的唯一执行者，
  拿掉后这三项不再被验证）、
  共享 `deep-web-build`（单次构建 `apps/web/dist` 供 `system-e2e` 与 `container-smoke` 复用，
  后者切为 `workspace: python` 并启用 BuildKit GHA 缓存）、安全全量（CodeQL）、系统 E2E、容量慢车道、
  Web 原型覆盖。周度 schedule（周一 01:11 UTC）强制全量，深度层不会被路径选择永久跳过。

**本地权威覆盖率门禁与 Codecov（2026-12-11 local-179）**：`backend-tests` 与 `web-quality`
已切换至无云端 SaaS 依赖的 `tooling.quality.coverage_gate` 强制阻断全部 4 条红线（后端总行 ≥90%、
分支棘轮基线 `tooling/quality/coverage_baseline.json`、`backend-critical` ≥90%、双栈 PR Patch ≥90%）。
Codecov 上传仍保留 `continue-on-error` 仅作可选展示（新仓库未在 Codecov 登记不影响权威门禁）。

### Merge freeze（深度层兜底）

`deep-ci.yml` 在 main（push/周度/手动 dispatch）上以 `freeze-manager` 维护仓库变量
`DEEP_LAYER_MERGE_FREEZE`：深度层红 → 单调并集写入/更新变量并读回校验（值记录红车道、来源 run 与 SHA，
防止并发或乱序 run 覆盖或提前清空较新的冻结），此时 `ci.yml` 的 `ci-gate` 对所有 PR 拒绝通过。
**403 与其他非 404 状态一律 fail-closed（exit 1）**：仓库已配置并实证可用 `DITTO_AGENT_PAT`，
不允许因权限退化静默跳过冻结读写。解冻条件是当前 run 不早于冻结 run、当前提交不落后于冻结 SHA、
且冻结值记录的全部红车道在本轮实际跑绿。写/删失败重试后 loud 失败。
冻结期间的修复 PR 经维护者确认其 PR 深度层结果后由维护者手动合并（仓库既有
`--admin` 通道），合入后 main 深度层复绿自动解冻。变量读写优先 `DITTO_AGENT_PAT`。

### 事件驱动通知（`notify.yml`）与并发保护

`pull_request_review`（submitted）与 `workflow_run`（CI/Deep CI completed）事件被
`notify.yml` 转成机器可读 JSON（run 摘要与日志）；配置 `DITTO_AGENT_PAT` secret 后
额外发送 `repository_dispatch`（`ditto-loop-event`），PAT 触发绕开 GITHUB_TOKEN 事件
防递归，供 agent 侧自动化消费。宿主会话轮询仍是本地兜底。`ci.yml`、`deep-ci.yml` 与
`security.yml` 均仅对 `pull_request` 开启 `cancel-in-progress: ${{ github.event_name == 'pull_request' }}`；
非 PR（`main` push/schedule/dispatch）按 `github.run_id` 隔离并发组且绝不互相取消，确保主干
验证、冻结状态机与发布溯源完整。

### 原生静态工具链影子评测（`toolchain-shadow.yml`，local-180 Phase 5A）

`toolchain-shadow.yml` 是完全独立、非阻断的只读观测工作流，在 `main` push、每日定时
（UTC 02:17）与手动 `workflow_dispatch` 上并行对比 Astral `ty`、TypeScript 7.0
（`tsgo`）与 `tach` 对现有静态门的诊断对等性、合成故障拦截力与耗时加速比，产物保留
30 天。它不进入 `ditto-main` Required Checks、不修改任何锁文件、不读写
`DEEP_LAYER_MERGE_FREEZE`。

## Required checks

分支保护只要求一个稳定名称（ruleset 无 merge queue 规则，未启用 merge queue）：

- `CI gate`

选择层在 `tooling/agent_harness/ci.py`（代码单一权威，不引入 YAML policy 层），输出
`required`（快速门 job）、`deep`（深度层 job）与 `needs_deep_web_build`。主分支 push 时：
- 快速门仍核验 PR 同树证据（`MAIN_EVIDENCE`，#351），命中后收窄为常驻门，未命中则回退全量快速门；
- 深度层**不再凭快速门证据跳过**：仅当同树已有绿灯 `deep-ci.yml` 证据（`DEEP_EVIDENCE`，经
  `tested-commit-deep-*` 工件核验）时收窄为 `platform-smoke`，否则按 `CHECK_BASE_SHA..GITHUB_SHA`
  diff 真实执行适用深度车道 + `platform-smoke`（基线缺失或出现非常规文件模式时 fail-closed 到全量深度层），
  闭合 7 天盲区。
普通文档保留轻量路径，skill 文本/镜像增加结构检查；根配置、共享工具、契约与未知范围 fail-closed 到全量双层。

`ci-gate`/`deep-gate` 要求各自选中的检查全部成功，不适用的检查允许跳过；失败、取消、
缺失结果或错误跳过均不能通过。快速门的红线保障（PIT marker、OpenAPI conformance、
coverage 4 条红线、snapshot 回归、gitleaks/OSV）合并前不变。

`security.yml` 由两个工作流通过 `workflow_call` 调用：

- 快速门：`full-analysis=false` → gitleaks（digest-pinned，逐 finding fingerprint 放行；PR 仅扫
  `base..head` 增量，若浅历史无法定界则先 `--unshallow` 并在仍无法定位 merge-base 时 fail-closed
  `exit 1`，`--all` 全史仅用于非 PR / `full-analysis=true`；本地增量由 pre-commit gitleaks hook 覆盖）
  + OSV 递归锁文件扫描；
- 深度层：`full-analysis=true, skip-quick=true` → CodeQL（Python、JavaScript/
  TypeScript、Actions matrix，本地分析+证据工件+Code Scanning 上传）；
- 周度：`skip-quick=false` 全量强制（gitleaks `--all` 全史），另含文档链接检查（docs-links）。

扫描器容器均固定 image digest。`security-gate` 按所选安全范围区分不适用与失败。

## Turborepo 控制面（#526/#538）

根 `turbo.json` 是任务图/缓存/affected 的图事实源（`experimentalPythonWorkspaces` +
`experimentalTaskCommand`，turbo 精确 pin `2.11.7` + `bun.lock` 锁定，升级需显式同步
两处）。根 Taskfile 是零改动 facade：`task` 入口与本地验证阶梯保持不变，全退役待迁移
实测后另裁。turbo 对未知路径 affected=0 是结构性 fail-open，验证范围选择的 fail-closed
兜底由 `tooling/agent_harness`（`classify_diff`/根门路径）承担；迁移验收比较器：

```bash
uv run --no-sync python -m tooling.agent_harness.impact_scope turbo-compare \
  --base <sha> --head <sha>
```

对历史 base/head 回放并断言 turbo 选择 ∪ wrapper 升级 ⊇ 策略闭包的单调性。本地缓存
一律 `--cache-dir`（比较器用 `.turbo-local/cache`，已忽略入库），不得写默认共享
worktree 缓存污染主仓。

## Release artifacts

`release.yml` 在 `vX.Y.Z` tag 或显式手动版本上构建并验证最小发布集：统一委托单源 CLI
`python -m tooling.release.artifact_gate` 构建与核验 backend Docker image tar（Debian 13
distroless 基座，真实启动并通过 `/readyz` 与四字段身份回读）、Web 静态制品 tar（无 `./` 前缀，
并核验 live runtime config）、Backend 与 Web 各一份 SPDX SBOM、双栈 Trivy HIGH/CRITICAL 扫描
（容器镜像 + Web SBOM）、`SHA256SUMS` 与 GitHub 原生 artifact attestation。发布前置门要求：
发布 SHA 位于 `main`、该精确 SHA 已有成功的 `ci.yml` 与 `deep-ci.yml` 运行，且仓库无活跃的
`DEEP_LAYER_MERGE_FREEZE`（仅 HTTP 404 放行）。`publish` job 零 checkout，并对全部 5 项制品
逐一执行 `gh attestation verify` 后，Tag 运行发布为 GitHub Release 附件、手动运行保留 90 天
Actions artifact。工作流不部署服务，也不推送容器 registry。

cohort manifest/自验证封套/离线 verifier/next-cohort 兼容策略注册链已于
2026-09 退役（issue #152）；回加条件为出现外部用户或需要离线分发的部署目标。

根 `task artifact-gate`（与 `release.yml` 及深度层 `container-smoke` 共用同一 CLI 权威实现；
深度层中由前置 `deep-web-build` 产出 `apps/web/dist` 供 `container-smoke` 消费，并启用 BuildKit GHA
cache）在读取 `HEAD` 并给制品写入 `git_sha` 前，会检查 staged、unstaged tracked 以及所有
未被 ignore 的 untracked 文件；任何 dirty source 都会 fail closed。被 ignore 的构建
输出不影响 provenance 检查。

## Repository settings required outside Git

这些设置无法由仓库文件安全完成，必须在 GitHub 管理面配置：

- 启用 branch protection/ruleset，并把唯一稳定检查 `CI gate` 设为 required
  （快速门即合并标准；深度层靠 merge freeze 兜底，不进 required checks）；
- 启用 Code scanning；公开仓库可用，组织私有仓库需启用
  [GitHub Code Security](https://docs.github.com/en/code-security/concepts/code-scanning/codeql/codeql-code-scanning)；
- 启用 artifact attestations；私有或内部仓库需要
  [GitHub Enterprise Cloud](https://docs.github.com/en/actions/how-tos/secure-your-work/use-artifact-attestations/use-artifact-attestations)；
- 配置具备 Actions Variables 读写权限的 `DITTO_AGENT_PAT` secret（**必需**：`ci-gate`、
  `freeze-manager` 与 `release.yml` 依赖它对 `DEEP_LAYER_MERGE_FREEZE` 执行 fail-closed 读写，
  403 会直接阻断；`notify.yml` 亦复用该 PAT 发送 `repository_dispatch`）；
- 安装并授权 Renovate GitHub App，只保留 Renovate 一个依赖机器人；
- 配置 tag/release ruleset，限制 `v*` tag 创建权限；
- 如仓库属于组织，配置 Actions allowlist，仅允许已批准的 SHA-pinned Action。
