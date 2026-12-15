# local-191 · 收尾 4（P1 · 分发前收官）：SLSA 一次构建同 Digest 双架构 `v0.1.0` 发布与零泄题真实模型盲测 Eval

- 本地 ID：`local-191`
- 状态：T4.1–T4.3 代码/流水线/盲测框架/回放改造已完成待合入；`v0.1.0` 正式 tag 推送与真实外部大模型开/关 Skill 盲测待维护者当次确认后执行
- 标签：`ready-for-review`
- 负责人：antigravity
- 父票：[local-187](local-187.md)
- 关联：[ADR 0023](../../../adr/0023-delivery-reliability-closure-and-merge-freeze-retirement.md) · [local-185](local-185.md) · [local-186](local-186.md) · [local-190](local-190.md)
- Blocked by：[local-190](local-190.md)（T3.1–T3.2 已通过 PR #57 合入 `main`；T3.3 真机切换演练待维护者确认停机窗口）
- 创建：2026-12-15 · 更新：2026-12-15
- GitHub 同步：未同步；URL：无

## 目标与范围

闭合最后两项“对外可信分发 + 实证评测”收官环：将双架构容器发布流水线升级为符合 SLSA 原则的**单次构建不可变 digest 闭环**（彻底消除扫/推二次构建漂移与 `linux/arm64` SBOM 丢失）并完成首个真实 `v0.1.0` 发布验真；同时修复轨迹评测工作树的 `git diff` 泄题、基线缺少新 Skill 与防篡改遗漏缺陷，运行并归档首份真实大模型开/关项目 Skill 盲测报告，修正 `replay.py` 统计分母失真。

## 细化任务清单

### T4.1 · 重构 `release.yml` 与 `artifact_gate.py` 为“一次构建同 Digest 原样发布”
- [x] **消除扫/推二次构建摘要漂移**：
  - 改造 `.github/workflows/release.yml` 与 `tooling/release/artifact_gate.py`：`build` 作业仅执行 `--web-only`（最小权限、不碰 BuildKit 缓存）；`publish-image` 在 tag 推送时对 `linux/amd64` 与 `linux/arm64` **各仅构建一次**（`push-by-digest=true,name-canonical=true`），随即以 `--image-ref "${IMAGE_NAME}@${DIGEST}" --skip-web` 拉取同一不可变摘要完成 Trivy、双份 SPDX SBOM 与启动冒烟；
  - 对 `workflow_dispatch` 非 tag 演练执行零 GHCR 登录/推送并显式传递 `--buildx-cache-read-only`（双架构缓存 `ditto-ci`/`ditto-ci-arm64` 均只读）。
- [x] **补齐双架构 SBOM、全架构 Digest 签名与容器排障细节**：
  - 随 Release 同步发布双架构专属 SBOM（`ditto-backend-amd64.spdx.json`、`ditto-backend-arm64.spdx.json`）与 `ditto-web.spdx.json`、`ditto-image.tar`、`ditto-web.tar`、`SHA256SUMS`（全部 6 项在零 checkout `publish` 作业签名验签）；
  - 合并双架构 OCI Index 后，对 **`INDEX_DIGEST`、`AMD64_DIGEST`、`ARM64_DIGEST` 全部执行 `actions/attest-build-provenance` 与 `gh attestation verify`**；
  - 修复 `artifact_gate.py` `_run(..., merge_stderr=True)` 合并捕获 `docker logs` `stdout`+`stderr`、兼容 `repo:tag@sha256:` 规范化匹配，并为 `linux/arm64` 默认设置 `120s` 就绪超时；
  - 在 `deploy/docker/Dockerfile` 补齐 `org.opencontainers.image.source` OCI 标签，在 `deploy/docker/docker-compose.yml` 补齐 `cap_drop: [ALL]` 并对齐 `start_period: 20s`，修正 `release.yml` 产物注释文案。
- [ ] **首次真实 `v0.1.0` 发版验真**（待维护者当次确认打 tag 后执行）：合入后推送首个真实 `v0.1.0` 标签，完成端到端双架构 GHCR 拉取、双份 SBOM 核验与 `gh attestation verify` 全通过。

### T4.2 · 修复轨迹评测泄题、防篡改漏洞并执行首轮真实模型盲测
- [x] **彻底杜绝 `git diff` / `git checkout` 泄题**：
  - 升级 `scripts/evals/tasks.json` 6 条任务的 `base_commit` 至 `ff588b5056cbb68128be86b11df4838b77d51908`（含全部 3 个项目 Skill 与 `local-188..190`）并刷新 `eval-06` 补丁；
  - 改造 `scripts/evals/agent_trajectory_eval.py`：经 `git archive` 剔除 `scripts/evals/` 与 `docs/evidence/734-local-handoff/` 后应用故障补丁并以无父历史单提交初始化独立仓库（`_assert_zero_leak` 强断言 `git status`/`git diff` 为空、`rev-list --count == 1`、无 remote、无泄漏目录）；
  - 使用 CoW 克隆（带部分失败清理回退 `shutil.copytree`）隔离 `node_modules` 并在判分前刷新，不再软链主仓可写 `node_modules`。
- [x] **补齐防篡改恢复、执行超时与诚实成本指标**：
  - 扩展 `_verifier_restore_paths` / `_sync_verifier_files` 覆盖 `tach.toml`、全部 `conftest.py`（含 `pytest_plugins` 解析保护 `tooling/quality/pytest_layering.py`）、`pyproject.toml`、`pytest.toml`/`.pytest.toml`、全部 `apps/web/tsconfig*.json`、AST 传递依赖及非 `.py` 加载器，加装父目录/源码根 symlink 逃逸防护、独立判分 `site_dir`、`PYTHONPATH` 防遮蔽、异常清理与 `eval-05` 内存快照（`# tach-ignore` + 含别名跟踪的 `TYPE_CHECKING` 计数 + 符号链接目录拒过）；
  - 实现进程组硬超时 `--agent-timeout`（默认 600s，`start_new_session=True` + `SIGTERM`/`SIGKILL` 全进程组回收，正常退出亦清理孤儿后台子进程）；缺失 `turns`/`token_cost_usd` 严格保持 `None`/`N/A`；新增 `--disable-skills` 开关与 16 条单测（`test_trajectory_eval.py`）。
- [ ] **跑通首份真实模型开/关 Skill 隔离盲测**（待维护者当次确认模型与外部 API 预算后执行）：使用固定模型与固定预算在本地离线运行 6 题对照组（启用 `.agents/skills/` vs `--disable-skills`），将真实 Pass@1、回合数、验证耗时与成本归档至 `docs/evidence/734-local-handoff/local-191-trajectory-eval-blind-baseline.md`。

### T4.3 · 修正 `replay.py` 分母口径与历史分类器边界
- [x] **诚实拆分 `replay.py` 统计口径**：修改 `tooling/agent_harness/replay.py` 与 `policy.py`：
  - 为历史散文文件构建轻量 git index 并剥离 `GIT_*` 后向 `classify_diff` 传入 `root=tree`（复用单源 `policy.is_prose_path`），并固定 `--min-parents=1`、处理 `limit <= 0` 与非 `.py` 夹具可达性一致；
  - 明确拆分为 `affected_verified`、`full_complete`、`incomplete_escalated` 三类（带 `incomplete_reason` 与 `--format json`），严禁把 `incomplete_escalated` 计入 `0 unreached` 分母（近 30 笔实测：`3 affected_verified (0/5)`、`21 full_complete (0/542)`、`6 incomplete_escalated (270 excluded)`）。

## 授权边界与验证接缝

- **高敏授权项**：修改 `.github/workflows/release.yml` 与 `Dockerfile`/`docker-compose.yml`（ADR 0023 已拍板）；推送首个正式 `v0.1.0` tag 与执行真实外部模型 API 盲测均需维护者当次确认。
- **对应验收接缝（接缝 4）**：
  - **CD 同 Digest 验真**：验证 `release.yml` 每架构单次构建产出唯一 digest 并贯穿扫描、双份 SBOM、冒烟与 Index + 双平台 manifest digest 全签名，首个 `v0.1.0` 发布通过 `gh attestation verify`；
  - **盲测 Eval 验真**：在隔离 eval 工作树内运行 `git status`、`git diff`、`git log -n 2` 确认 0 泄题且 `git checkout -- .` 无法通过 verifier；修改 `tach.toml` 验证被防篡改回滚拦下；归档首份真实模型开/关 Skill 对照基线；
  - **诚实 `replay` 验真**：重跑近期 30 笔后端提交，输出明确拆分 `tach map` 实测覆盖数与 `incomplete` 升级数。
- **退出标准**：全部任务与接缝 4 验收通过、PR 双门绿灯合入 `main` 后，关闭 `local-188`–`local-191` 与总纲 [local-187](local-187.md)，正式达成无争议真 A+ 封板！

## 交付与验证记录（2026-12-15）

- 分支：`codex/local-191-slsa-cd-blind-eval-replay`（基线 `ff588b505`，实现提交 `150854e2c` + 三轴审查修复 `948019397` + 复审收口 `50cceac1e`）。
- 三轴审查与复审：首审闭合 11 项发现（隔离仓库剔除 `scripts/evals/` 与 `local-handoff` 防补丁泄题、独立判分 `site_dir`、`PYTHONPATH` 防遮蔽、父目录 symlink 逃逸、`conftest.py` `pytest_plugins` 保护 `pytest_layering.py`、进程组硬超时回收、`_clone_tree` 清理回退、`TYPE_CHECKING` 别名与悬空 symlink、`replay.py` `limit=0`/`--min-parents=1`/夹具可达性一致/`GIT_*` 清理、`artifact_gate.py` `repo:tag@sha256:` 规范化与 `arm64` 默认 120s 超时）；复审再收口 2 项安全边界（`src_root` symlink 逃逸与 pytest 9 `pytest.toml`/`.pytest.toml`/嵌套 `pyproject.toml` 配置劫持 + 正常退出孤儿进程组清理）。
- 本地验证（`948019397` / `50cceac1e`）：`actionlint` 0 告警、Python 3.9.6 兼容校验通过、`ty check scripts/evals/agent_trajectory_eval.py` 通过、`agent_trajectory_eval.py --verify-baseline` **6/6 通过**（0 泄题 + `tach.toml` 篡改阻断）、`replay --limit 30`（`3 affected_verified 0/5`, `21 full_complete 0/542`, `6 incomplete_escalated / 270 excluded`）、`task harness-check`（68 + 106 + 2 passed）、`task check-contract`（384 passed）、`task pit`（386 passed）、`task verify-push -- --base main`（`10601 passed, 17 skipped`）全绿。
- 剩余人工确认项：推送首个正式 `v0.1.0` tag 与运行付费外部大模型开/关 Skill 盲测基准（等待维护者当次明确确认后执行）。
