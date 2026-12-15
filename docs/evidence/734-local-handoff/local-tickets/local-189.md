# local-189 · 收尾 2（P0）：GitHub 服务端 Ruleset 加固、退役 Merge Freeze、Code Scanning 清零与 CI/Harness 防线回补

- 本地 ID：`local-189`
- 状态：开放（等待收尾 1 合并后解锁）
- 标签：`ready-for-agent`
- 负责人：未认领
- 父票：[local-187](local-187.md)
- 关联：[ADR 0023](../../../adr/0023-delivery-reliability-closure-and-merge-freeze-retirement.md) · [local-188](local-188.md) · [local-190](local-190.md)（下游）
- Blocked by：[local-188](local-188.md)
- 创建：2026-12-15 · 更新：2026-12-15
- GitHub 同步：未同步；URL：无

## 目标与范围

将主干合并保护从“口头自律”升级为真正的 GitHub 服务端硬门禁，同时按维护者拍板彻底**退役存在并发竞态的 `DEEP_LAYER_MERGE_FREEZE`**（改为 PR 并行等待 `CI gate` + 适用 `Deep CI gate`），清零 2 条 GitHub Code Scanning 高危告警，废除 `tooling/ ≤ 15,000 LOC` 扭曲红线，系统回补因代码压缩丢失的 11 处 `policy.py` PreToolUse 防御、安全回归测试、本地/远端统一 JUnit 执行证明、PR 阶段 `.gitleaksignore` 全史存活校验、`AGENTS.md` 门禁以及 `renovate.json` / `shard_durations` 缺陷。

## 细化任务清单

### T2.1 · 退役 `DEEP_LAYER_MERGE_FREEZE` 与 PR 并行深度门改造
- [ ] **清除全局冻结状态机与 PAT 强耦合**：
  - 从 `.github/workflows/deep-ci.yml` 删除 `freeze-manager` 作业及 `DEEP_LAYER_MERGE_FREEZE` 读写逻辑；
  - 从 `.github/workflows/ci.yml`（`ci-gate`）与 `.github/workflows/release.yml` 删除冻结变量 `curl` 检查；
  - 清理仓库远端 Actions Variable `DEEP_LAYER_MERGE_FREEZE`（若存在），更新 `AGENTS.md`、`.github/workflows/README.md` 与 `SECURITY.md`；如 `notify.yml` 仍保留事件通知，明确其 PAT 仅限最小 `contents: write` 或可选降级，不阻塞任何 CI/发布门禁。
- [ ] **调整 PR 深度门与主干 macOS 触发策略**：
  - 确认 PR 阶段 `ci.yml` 与 `deep-ci.yml` 并行触发并均输出稳定门禁名 **`CI gate`** 与 **`Deep CI gate`**（对纯文档/纯技能 PR，`Deep CI gate` 按适用性快速放行），合并前同时要求两者通过；
  - 修复 `tooling/ci/ci.py:145`：当主干 `push` 仅改动文档或技能（`docs` / `skills`）时**跳过 `macos-15` `platform-smoke`**，不再为 1 行文档合入在 macOS 上重跑全套 Web 构建与 WebKit；
  - 删除 `.github/workflows/deep-ci.yml:111-133` 的 3 步废弃 `libomp`（`lightgbm` 早已卸载，`.venv` 0 二进制链接 `libomp`）；
  - 审视后端高风险路由改动分类（`policy.py` + `ci.py:74`），确保无前端消费者的纯后端路由/模型改动不误触无意义的全量前端与技能作业。

### T2.2 · 配置 GitHub 服务端 `ditto-main` Ruleset（单人仓库硬约束）
- [ ] **升级线上 `ditto-main` Ruleset（ID `28286446`）**（需维护者确认操作或使用具备仓库管理权限的账户执行）：
  - 保留 `deletion`（禁删主干）与 `non_fast_forward`（禁强推）；
  - 新增 `pull_request` 规则（`required_approving_review_count: 0`、`dismiss_stale_reviews_on_push: false`，适配单人维护）；
  - 新增 `required_status_checks` 规则（强制 `CI gate` 与 `Deep CI gate`，开启或按单人节奏评估 `strict_required_status_checks_policy`）；
  - 新增 `required_linear_history`（与 squash 合并对齐）；
  - 明确记录紧急故障时维护者维护通道（bypass actor / 临时豁免审计规则），并同步修正 `SECURITY.md` 与 `.github/workflows/README.md` 与服务端真实配置 100% 一致。

### T2.3 · 清零 Code Scanning 高危告警与补齐 CI/Renovate 盲区
- [ ] **修复 2 条 GitHub Code Scanning `High`（`js/insecure-randomness`）**：
  - 核查并修复 `apps/web/src/features/home/components/today-account-section.tsx:39` 与 `apps/web/src/features/portfolio/components/manual-account-workspace.tsx:314` 中不安全的随机数调用（改用 `crypto.randomUUID()` / `crypto.getRandomValues()`），合入后复核主干 Code Scanning 0 High 告警。
- [ ] **封堵 PR 阶段 `.gitleaksignore` 存活盲区与 Web PR 契约 `skipped` 盲区**：
  - 在已有 `fetch-depth: 0` 的 `ci.yml` `repository-policy` 作业中直接执行提交级 + 树级 `.gitleaksignore` 存活校验（杜绝浅克隆 `architecture-harness` 静默跳过导致坏条目混入 `main`）；
  - 为 `ci.yml` `api-contract`（Web-only PR 路径）的 `task contract-conformance` 补齐 JUnit 输出与 `required_suite_evidence.py` `skipped == 0` 校验。
- [ ] **修复 `.github/renovate.json` 与网络超时/分片刷新缺陷**：
  - 将 `mise.toml` 与 `.python-version`、`.node-version`、`.task-version`、`package.json`、`pyproject.toml`、`Dockerfile` 按对应工具成组归并，确保 Renovate 升级 PR 不触发 `test_repository_policy.py` 跨文件不一致失败；
  - 修复 `.github/renovate.json:125` `uv` 正则（同步处理或固定安全范围策略，防止 `uv 0.13.0` 生成 `>=0.13.0,<0.13` 死区间）；
  - 为 `notify.yml:64` `curl`、`shard_durations_refresh.py:41` `subprocess.run` 补齐显式超时；
  - 修复 `tooling/quality/shard_durations_refresh.py:199-204` 按 `(created_at, run_id)` 比较 `main` 与已合并 PR 选最新候选（避免挑中几周前未跳分片的旧 `main` run），恢复流式 zip 读取上限，更新 `.github/workflows/README.md` 与其实际产物一致；同步刷新 `tooling/quality/shard_durations.json`（清除 7 条已删 Prefect 测试，补入新增测试）。

### T2.4 · 废除 15K 硬行号卡线、回补 `policy.py` 11 处绕过与统一 JUnit 证据证明
- [ ] **正式移除 `tooling/ ≤ 15,000` 硬验收卡线**：更新 `local-181`/`local-186` 备注与测试断言，改以真实防绕过、零误杀、反馈速度与证据完整性为标准。
- [ ] **回补 `tooling/agent_harness/policy.py` 全部 11 处已实测绕过 + 1 处误杀**：
  - 修复 `python3 -mpip install`、`pip --timeout 10 install`、`uv pip install`、`pnpm dlx` 拦截；
  - 恢复未引号 heredoc（`cat <<EOF\n$(...)\nEOF`）fail-closed 拒绝；
  - 恢复拒绝 `git --git-dir=...` / `--work-tree=...` 与 `env -iC <dir>` 绕过保护 `main` 提交；
  - 恢复 `_uv_run_split`（禁止脚本参数中的 `--no-sync` 误豁免 `uv run`，且不将无 `--locked`/`--frozen`/`--no-sync` 的 `--offline` 误判只读）；
  - 恢复无空格重定向（`>uv.lock`）、`cp`/`mv`/`tee`/`sed -i` 写受保护路径拦截，以及管道子 shell `cd` 隔离（`cd <other> | cat; ...`）与 `uv --directory <root>` / `pnpm -C <root>` 跨工作树租约目标解析；
  - 修复 `git commit -am '-n'` 误杀；
  - 拆分巨型聚合测试，恢复清晰独立的 `test_hook_regressions.py` 与被误删的高价值 CI/安全回归断言（Gitleaks `--unshallow` 与 force-push 恢复、`release.yml` `expose-gha-cache` 顺序与 `gh attestation verify` 标志、`coverage_gate` 与 `vitest.config.ts` 一致性）。
- [ ] **统一本地与远端 JUnit 执行证明 + 纳入 `AGENTS.md` 门禁 + 修正 3 处 Skill/文档偏差**：
  - 修复 `tooling/agent_harness/runner.py:364`：不再丢弃 `parse_junit()` 返回值，复用统一严格的 JUnit 证据判定逻辑，明确拒绝空测试报告、必测项（PIT/契约）被跳过以及必测重复掩盖缺项；
  - 将 `AGENTS.md` 与 `**/AGENTS.md` 从 `"docs"` 改归入 `"skills"`（或专用校验类），确保只改 `AGENTS.md` 的 PR 在本地与 CI 均执行 `task harness-validate`（顺手将 `CONTEXT.md` 与 `docs/engineering/{agent-harness,toolchain,testing}.md` 纳入 `validate.py` 链接保活扫描）；
  - 修复 `runner.py:196` 在改路由文件回退 `task check-web` 时经 `web-type` 暗改 `routeTree.gen.ts` 的问题（提供只读 `web-type-check` 入口），并将基于 mtime 的过期检查改为内容/确定性比对避免新检出误报；
  - 修正 3 处 Skill 与手册事实偏差：移除 `ditto-contract-pipeline/references/pipeline-checklist.md:8` 与 `agent-harness.md:129` 对 `pnpm-workspace.yaml` 受租约保护的错误描述；修正 `ditto-data-lake-v2/references/lake-and-ledger-invariants.md:7` 为 `state/ditto.sqlite`；统一 22:15 备份波次在代码与 `ditto-data-lake-v2/SKILL.md:24` 中的命名；修正 `docs/ops-manual.md:170,181`（`/healthz` 字段与 `jq 'select(.level == "ERROR")'`）、`docs/engineering/agent-harness.md` 与 `toolchain.md` Batch 5 实测记录，清零 `config/{development,production}/observability.env` 过时 `CORS_ORIGINS=*` 注释。

## 授权边界与验证接缝

- **高敏授权项**：修改 GitHub 服务端 `ditto-main` Ruleset（T2.2）、修改 `.github/workflows/{ci,deep-ci,security-quick,release,notify}.yml` 与 `.github/renovate.json`（均已于 ADR 0023 确认；执行服务端 Ruleset API 写操作前核对精确规则 JSON 并回读确认）。
- **对应验收接缝（接缝 2）**：
  - GitHub API 只读回读 `rulesets/28286446` 确认强制 PR（0 审批）+ 强制 `CI gate` & `Deep CI gate` + 线性历史；`DEEP_LAYER_MERGE_FREEZE` 返回 404 且工作流零引用；`code-scanning/alerts?state=open` 无 `High` 告警；
  - 实跑回归单测证明全部 11 处 `policy.py` 绕过均被拦截、`git commit -am '-n'` 放行、本地 `runner.py` 拒绝空 JUnit/跳过必测项、`AGENTS.md` 改动触发 `harness-validate`、PR `repository-policy` 检出孤儿 `.gitleaksignore` 条目、纯文档主干 push 跳过 `macos-15`。
- **退出标准**：全部任务与接缝 2 验收通过、服务端 Ruleset 生效且 PR 双门（`CI gate` + `Deep CI gate`）绿灯合入 `main` 后解锁 [local-190](local-190.md)。
