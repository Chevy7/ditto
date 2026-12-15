# local-189 · 收尾 2（P0）：GitHub 服务端 Ruleset 加固、退役 Merge Freeze、Code Scanning 清零与 CI/Harness 防线回补

- 本地 ID：`local-189`
- 状态：已闭环关闭（PR #56 已合入 `main@e1027c1f7`，且远端 `ditto-main` Ruleset `28286446`、清理 `DEEP_LAYER_MERGE_FREEZE` 404 与主干 Code Scanning 0 High 告警已全部实测验真）
- 标签：`done`
- 负责人：antigravity
- 父票：[local-187](local-187.md)
- 关联：[ADR 0023](../../../adr/0023-delivery-reliability-closure-and-merge-freeze-retirement.md) · [local-188](local-188.md) · [local-190](local-190.md)（下游）
- Blocked by：[local-188](local-188.md)（已通过 PR #55 合入 `main`）
- 创建：2026-12-15 · 更新：2026-12-15
- GitHub 同步：未同步；URL：无

## 目标与范围

将主干合并保护从“口头自律”升级为真正的 GitHub 服务端硬门禁，同时按维护者拍板彻底**退役存在并发竞态的 `DEEP_LAYER_MERGE_FREEZE`**（改为 PR 并行等待 `CI gate` + 适用 `Deep CI gate`），清零 2 条 GitHub Code Scanning 高危告警，废除 `tooling/ ≤ 15,000 LOC` 扭曲红线，系统回补因代码压缩丢失的 11 处 `policy.py` PreToolUse 防御、安全回归测试、本地/远端统一 JUnit 执行证明、PR 阶段 `.gitleaksignore` 全史存活校验、`AGENTS.md` 门禁以及 `renovate.json` / `shard_durations` 缺陷。

## 细化任务清单

### T2.1 · 退役 `DEEP_LAYER_MERGE_FREEZE` 与 PR 并行深度门改造
- [x] **清除全局冻结状态机与 PAT 强耦合**：
  - 从 `.github/workflows/deep-ci.yml` 删除 `freeze-manager` 作业及 `DEEP_LAYER_MERGE_FREEZE` 读写逻辑；
  - 从 `.github/workflows/ci.yml`（`ci-gate`）与 `.github/workflows/release.yml` 删除冻结变量 `curl` 检查；
  - 更新 `AGENTS.md`、`.github/workflows/README.md` 与 `SECURITY.md`，明确 `notify.yml` 为可选低权通知不阻塞任何 CI/发布门禁（远端 Actions Variable `DEEP_LAYER_MERGE_FREEZE` 将在 PR 合入消除 `freeze-manager` 后即刻删除并回读 404）。
- [x] **调整 PR 深度门与主干 macOS 触发策略**：
  - 确认 PR 阶段 `ci.yml` 与 `deep-ci.yml` 并行触发并均输出稳定门禁名 **`CI gate`** 与 **`Deep CI gate`**（对纯文档/纯技能 PR，`Deep CI gate` 按适用性快速放行），合并前同时要求两者通过；
  - 修复 `tooling/ci/ci.py`：当主干 `push` 仅改动文档或技能（`docs` / `skills` 且非 `diff_full`）时**跳过 `macos-15` `platform-smoke`**；
  - 删除 `.github/workflows/deep-ci.yml` 的 3 步废弃 `libomp`；
  - 收紧纯后端高风险路由/模型改动分类（`policy.py` + `ci.py`），在保留 `CONTRACT_PROVIDER_PATHS` 与 `api/static_web.py` 走全量门的前提下避免误触无意义前端/技能作业。

### T2.2 · 配置 GitHub 服务端 `ditto-main` Ruleset（单人仓库硬约束）
- [x] **升级线上 `ditto-main` Ruleset（ID `28286446`）**（2026-12-15 已通过 GitHub API 执行 `PUT /repos/Chevy7/ditto/rulesets/28286446` 并回读验收通过）：
  - 保留 `deletion`（禁删主干）与 `non_fast_forward`（禁强推）；
  - 新增 `pull_request` 规则（`required_approving_review_count: 0`、`dismiss_stale_reviews_on_push: false`，适配单人维护）；
  - 新增 `required_status_checks` 规则（强制 `CI gate` 与 `Deep CI gate`，开启 `strict_required_status_checks_policy: true`）；
  - 新增 `required_linear_history`（与 squash 合并对齐）；
  - 明确记录紧急故障时维护者维护通道（`bypass_actors: []`，紧急时经 GitHub Ruleset 审计变更），并同步修正 `SECURITY.md` 与 `.github/workflows/README.md` 与服务端真实配置 100% 一致。

### T2.3 · 清零 Code Scanning 高危告警与补齐 CI/Renovate 盲区
- [x] **修复 2 条 GitHub Code Scanning `High`（`js/insecure-randomness`）**：
  - 溯源 CodeQL 真实源点（Alert #5 源点 `factor-lab-page.tsx:222` → sink `today-account-section.tsx:39`；Alert #1 源点 `manual-account-workspace.tsx:75,235`）并同步清理 `screener-v2-page.tsx` 与 `signals-page.tsx` 全部 `Math.random()` 为 `crypto.randomUUID()`，补充单测与静态策略禁令（`apps/web/src` 0 处 `Math.random(`），合入后复核主干 Code Scanning 0 High 告警。
- [x] **封堵 PR 阶段 `.gitleaksignore` 存活盲区与 Web PR 契约 `skipped` 盲区**：
  - 新增纯 stdlib `tooling/ci/gitleaksignore.py`（`git cat-file blob` + 规范相对路径校验），接入 `fetch-depth: 0` 的 `ci.yml` `repository-policy` 与 `security-quick.yml`；
  - 为 `ci.yml` `api-contract`（Web-only PR 路径）的 `task contract-conformance` 补齐 JUnit 输出与 `required_suite_evidence.py` `skipped == 0` 校验。
- [x] **修复 `.github/renovate.json` 与网络超时/分片刷新缺陷**：
  - 将 `mise.toml` 与 `.python-version`、`.node-version`、`.task-version`、`package.json`、`pyproject.toml`、`Dockerfile` 按对应工具成组归并（位于 major 拆组规则之后）；
  - 修复 `toolchain-uv` 正则与 `allowedVersions`（`/^0\.(?:[0-9]|1[0-2])\./` + `dockerfile` 显式 `"versioning": "semver"`）；
  - 为 `notify.yml` `curl`、`shard_durations_refresh.py` `subprocess.run` 补齐显式超时；
  - 修复 `tooling/quality/shard_durations_refresh.py` 按 `(created_at, run_id)` 选最新候选、对 PR run 使用 `tested-commit-{run_id}` 校验分片来源、恢复流式 zip 上限与 `shard-durations.patch` 产物；同步刷新 `tooling/quality/shard_durations.json`（清除 7 条已删文件，849 活条目）。

### T2.4 · 废除 15K 硬行号卡线、回补 `policy.py` 11 处绕过与统一 JUnit 证据证明
- [x] **正式移除 `tooling/ ≤ 15,000` 硬验收卡线**：更新 `local-181`/`local-186`/`toolchain.md`/`repository-map.md`，改以真实防绕过、零误杀、反馈速度与证据完整性为标准。
- [x] **回补 `tooling/agent_harness/policy.py` 全部 11 处已实测绕过 + 1 处误杀（并封堵审查检出的重定向/多行引号/ANSI-C/`sed -I` 等变体，保持 Python 3.9 兼容）**：
  - 拦截 `python3 -mpip`、`pip --timeout 10 install`、`uv pip`（含全局选项）、`pnpm dlx`、`corepack` 包装器；
  - 恢复未引号 heredoc、带转义双引号分隔符与 ANSI-C `$'...'` fail-closed 拒绝，修复多行引号状态机；
  - 恢复拒绝 `git --git-dir`/`--work-tree`、`GIT_DIR`/`GIT_WORK_TREE`、`env -iC` 与子 shell `(...)` 绕过保护 `main` 提交；
  - 恢复 `_uv_run_split`、`--script`/`--` 边界及 `--offline` 判定；
  - 恢复前置/后置/无空格/`>|` 重定向、`cp`/`mv`（源+目标）/`tee`/`sed -i`/`-I`/`-Ei`/`--in-place=` 写受保护路径拦截、管道子 shell `cd` 隔离与跨工作树租约目标解析；`_GEN_SPEC` 单源收纳 `gen-api.sh`；
  - 修复 `git commit -am '-n'` 误杀；
  - 拆分巨型聚合测试，恢复独立 `test_hook_regressions.py` 及 Gitleaks `--unshallow`/force-push、`release.yml` `expose-gha-cache`/`gh attestation verify`、`coverage_gate`/`vitest.config.ts` 回归断言。
- [x] **统一本地与远端 JUnit 执行证明 + 纳入 `AGENTS.md` 门禁 + 修正 3 处 Skill/文档偏差**：
  - 修复 `tooling/agent_harness/runner.py`：在考虑 `fast` exit 5 升级前先对全部通过车道运行 `verify_junit_report`，并校验必测规划文件（PIT/契约）真实执行且零跳过、零重复，同时不掩盖真实 `pit-tests`/`contract-tests` 失败；修复 `impact_scope.py` PIT AST 检测；
  - 将 `AGENTS.md` 与 `**/AGENTS.md` 归入 `"skills"`，并将 `CONTEXT.md` 与 `docs/engineering/{agent-harness,toolchain,testing}.md` 纳入 `validate.py` 链接保活扫描；
  - 新增零磁盘写入、内容确定性的 `routes:check` / `type:check` / `task web-type-check`（`ReadOnlyCheckGenerator` 检出过期 `createFileRoute()`、空路由文件与过期 `routeTree.gen.ts`，零 `.tanstack/tmp` 写入）；
  - 修正 3 处 Skill 与手册偏差（`pipeline-checklist.md`、`agent-harness.md`、`lake-and-ledger-invariants.md`、`ditto-data-lake-v2/SKILL.md` + `schema_dictionary.py`、`docs/ops-manual.md`、`toolchain.md`、`config/{development,production}/observability.env`）。

## 授权边界与验证接缝

- **高敏授权项**：修改 GitHub 服务端 `ditto-main` Ruleset（T2.2）、修改 `.github/workflows/{ci,deep-ci,security-quick,release,notify}.yml` 与 `.github/renovate.json`（均已于 ADR 0023 确认；执行服务端 Ruleset API 写操作前核对精确规则 JSON 并回读确认）。
- **对应验收接缝（接缝 2）**：
  - GitHub API 只读回读 `rulesets/28286446` 确认强制 PR（0 审批）+ 强制 `CI gate` & `Deep CI gate` + 线性历史；`DEEP_LAYER_MERGE_FREEZE` 返回 404 且工作流零引用；`code-scanning/alerts?state=open` 无 `High` 告警；
  - 实跑回归单测证明全部 11 处 `policy.py` 绕过均被拦截、`git commit -am '-n'` 放行、本地 `runner.py` 拒绝空 JUnit/跳过必测项、`AGENTS.md` 改动触发 `harness-validate`、PR `repository-policy` 检出孤儿 `.gitleaksignore` 条目、纯文档主干 push 跳过 `macos-15`。
- **退出标准**：全部任务与接缝 2 验收通过、服务端 Ruleset 生效且 PR 双门（`CI gate` + `Deep CI gate`）绿灯合入 `main` 后解锁 [local-190](local-190.md)。

## 交付与验证记录（2026-12-15）

- 分支：`codex/local-189-ruleset-ci-harness-closure`（基线 `e357deb6d`，实现提交 `ac6331a16` + 审查修复 `9678399eb` + 复审收口 `a2ecbd8f1`）。
- 三轴审查与复审：首审闭合 8 项正确性/安全/规范发现（PR 合成提交分片来源校验、快车道 exit 5 跳过 PIT JUnit 证明、只读 `ReadOnlyCheckGenerator` 零落盘、重定向/多行引号/包装器绕过、`.gitleaksignore` blob 与规范路径、Renovate `uv` Docker 版本语义等），复审进一步闭合 3 项边角（失败车道不误报覆盖缺失、包装器中间重定向、双引号 heredoc 转义与 ANSI-C `$'...'`）。
- 本地验证（`a2ecbd8f1`）：`/usr/bin/python3`（3.9.6）导入校验通过、`actionlint` 0 告警、`task fmt-check` / `task lint` / `task type` / `task type -- --tests` / `task arch-check` / `task harness-check`（49 + 98 + 2 passed）/ `task web-quality`（179 files / 1466 tests passed）/ `task check-contract`（384 passed）/ `task pit`（386 passed）/ `task verify-push -- --base main` 全绿。
- 远端与合入验真（PR #56，合入 `main@e1027c1f7`）：PR 29/29 全绿；回读 `GET /repos/Chevy7/ditto/rulesets/28286446` 确认 `enforcement: active`、`deletion` + `non_fast_forward` + `required_linear_history` + `pull_request`（`required_approving_review_count: 0`、`dismiss_stale_reviews_on_push: false`、`required_review_thread_resolution: true`）+ `required_status_checks`（`strict_required_status_checks_policy: true`，`CI gate` & `Deep CI gate` `integration_id: 15368`）+ `bypass_actors: []`；`GET /repos/Chevy7/ditto/actions/variables/DEEP_LAYER_MERGE_FREEZE` 返回 `HTTP 404`；`GET /repos/Chevy7/ditto/code-scanning/alerts?state=open` 返回 `0` 条告警（0 High）。
