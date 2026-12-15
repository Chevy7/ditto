# local-191 · 收尾 4（P1 · 分发前收官）：SLSA 一次构建同 Digest 双架构 `v0.1.0` 发布与零泄题真实模型盲测 Eval

- 本地 ID：`local-191`
- 状态：开放（等待收尾 3 合并后解锁；如近期仅本机原生自用，可按维护者节奏在正式对外分发前执行）
- 标签：`ready-for-agent`
- 负责人：未认领
- 父票：[local-187](local-187.md)
- 关联：[ADR 0023](../../../adr/0023-delivery-reliability-closure-and-merge-freeze-retirement.md) · [local-185](local-185.md) · [local-186](local-186.md) · [local-190](local-190.md)
- Blocked by：[local-190](local-190.md)
- 创建：2026-12-15 · 更新：2026-12-15
- GitHub 同步：未同步；URL：无

## 目标与范围

闭合最后两项“对外可信分发 + 实证评测”收官环：将双架构容器发布流水线升级为符合 SLSA 原则的**单次构建不可变 digest 闭环**（彻底消除扫/推二次构建漂移与 `linux/arm64` SBOM 丢失）并完成首个真实 `v0.1.0` 发布验真；同时修复轨迹评测工作树的 `git diff` 泄题、基线缺少新 Skill 与防篡改遗漏缺陷，运行并归档首份真实大模型开/关项目 Skill 盲测报告，修正 `replay.py` 统计分母失真。

## 细化任务清单

### T4.1 · 重构 `release.yml` 与 `artifact_gate.py` 为“一次构建同 Digest 原样发布”
- [ ] **消除扫/推二次构建摘要漂移**：
  - 改造 `.github/workflows/release.yml` 与 `tooling/release/artifact_gate.py`：每个目标架构（`linux/amd64`、`linux/arm64`）**仅构建一次**（导出确定性 OCI layout/tar 或先按不可变 digest 推送至临时/by-digest 仓库引用）；
  - Trivy 非 root 漏洞扫描、Syft SPDX SBOM 生成与容器启动冒烟（`/readyz`、`/api/v1/status` 4 字段身份、`/` 静态前端首页）**全部直接消费该次构建产出的同一不可变 digest / 制品**，不再在推送阶段重新调用 `docker build`；
  - 对 `workflow_dispatch` 非 tag 演练的 `build` 作业显式传递 `--buildx-cache-read-only`，避免演练污染共享 `ditto-ci` 缓存。
- [ ] **补齐双架构 SBOM、全架构 Digest 签名与容器排障细节**：
  - 保留并随 GitHub Release 同步发布两份架构专属 SBOM（`ditto-backend-amd64.spdx.json` 与 `ditto-backend-arm64.spdx.json`，连同 `ditto-web.spdx.json`）；
  - 合并双架构 OCI Index 后，对**合并 Index digest 以及 `AMD64_DIGEST`、`ARM64_DIGEST` 全部执行 `actions/attest-build-provenance` 签名与 `gh attestation verify` 验签**；
  - 修复 `artifact_gate.py:112,490-491` 在容器就绪超时时合并捕获 `docker logs` 的 `stdout` + `stderr`（不再丢弃 Python traceback / QEMU 崩溃日志），并为 QEMU `linux/arm64` 冒烟设置合理就绪超时（如 120s）；
  - 在 `deploy/docker/Dockerfile` 补齐 `org.opencontainers.image.source` OCI 标签，在 `deploy/docker/docker-compose.yml` 补齐 `cap_drop: [ALL]` 并对齐 `start_period: 20s`，修正 `release.yml:377` 产物注释文案。
- [ ] **首次真实 `v0.1.0` 发版验真**（需维护者确认打 tag）：合入后推送首个真实 `v0.1.0` 标签，完成端到端双架构 GHCR 拉取、双份 SBOM 核验与 `gh attestation verify` 全通过。

### T4.2 · 修复轨迹评测泄题、防篡改漏洞并执行首轮真实模型盲测
- [ ] **彻底杜绝 `git diff` / `git checkout` 泄题**：
  - 升级 `scripts/evals/tasks.json` 6 条任务的 `base_commit` 至**包含全部 3 个项目 Skill（`ditto-pit-safety`、`ditto-contract-pipeline`、`ditto-data-lake-v2`）的最新稳定主干**；
  - 改造 `scripts/evals/agent_trajectory_eval.py:308-335`：将故障补丁应用后，以**无父历史的独立初始化/孤儿提交**落入隔离工作树（清除 `orig`/reflog/与主仓对象库中的答案提交可达性），确保受测代理运行 `git status` / `git diff` 完全干净，且 `git checkout -- .` / `git log` 无法还原答案；
  - 隔离 `node_modules`（改用只读挂载/复制或阻断代理修改主仓 `node_modules` 符号链接目标）。
- [ ] **补齐防篡改恢复、执行超时与诚实成本指标**：
  - 扩展 `_verifier_restore_paths` 覆盖 `tach.toml`、全部 `conftest.py`、`pyproject.toml`、`apps/web/package.json`、`apps/web/tsconfig*.json` 及 verifier 模块依赖树，并为架构越界题（`eval-05`）增加禁止新增 `# tach-ignore` / `if TYPE_CHECKING:` 绕过断言；
  - 为 `subprocess.run(agent_argv, ...)` 增加硬性 `--agent-timeout`（默认如 600s）；缺失 token/费用指标时保持 `null`（`N/A`），绝不默认记为 `$0.00`。
- [ ] **跑通首份真实模型开/关 Skill 隔离盲测**：使用固定模型与固定预算在本地离线运行 6 题对照组（启用 `.agents/skills/` vs 临时禁用 `.agents/skills/`），将真实 Pass@1、回合数、验证耗时与成本归档至 `docs/evidence/734-local-handoff/local-191-trajectory-eval-blind-baseline.md`。

### T4.3 · 修正 `replay.py` 分母口径与历史分类器边界
- [ ] **诚实拆分 `replay.py` 统计口径**：修改 `tooling/agent_harness/replay.py:46,69,110`：
  - 向 `classify_diff` 传入历史提交目录 `root=tree` 而非 `HEAD` `root`；
  - 明确区分三类样本并分别统计：`affected_verified`（真正走 `tach map` 选测且可校验遗漏）、`full_complete`（策略升级全量但图完整）、`incomplete_escalated`（因删文件/未纳管路径触发 fail-closed 升级全量），**绝不再把未走 `tach map` 的 `incomplete` 用例计入 `0 unreached` 分母**。

## 授权边界与验证接缝

- **高敏授权项**：修改 `.github/workflows/release.yml` 与 `Dockerfile`/`docker-compose.yml`（ADR 0023 已拍板）；推送首个正式 `v0.1.0` tag 与执行真实外部模型 API 盲测均需维护者当次确认。
- **对应验收接缝（接缝 4）**：
  - **CD 同 Digest 验真**：验证 `release.yml` 每架构单次构建产出唯一 digest 并贯穿扫描、双份 SBOM、冒烟与 Index + 双平台 manifest digest 全签名，首个 `v0.1.0` 发布通过 `gh attestation verify`；
  - **盲测 Eval 验真**：在隔离 eval 工作树内运行 `git status`、`git diff`、`git log -n 2` 确认 0 泄题且 `git checkout -- .` 无法通过 verifier；修改 `tach.toml` 验证被防篡改回滚拦下；归档首份真实模型开/关 Skill 对照基线；
  - **诚实 `replay` 验真**：重跑近期 30 笔后端提交，输出明确拆分 `tach map` 实测覆盖数与 `incomplete` 升级数。
- **退出标准**：全部任务与接缝 4 验收通过、PR 双门绿灯合入 `main` 后，关闭 `local-188`–`local-191` 与总纲 [local-187](local-187.md)，正式达成无争议真 A+ 封板！
