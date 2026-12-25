# 旧 SHA 发布资格恢复（#352）

适用场景：要发布一个 main 已前进的旧提交（例如回滚性热修复重打
旧版本），而该 SHA 的 main `event=push` CI 运行已失败、被取消或
产物过期。发布门（release.yml "Verify release source provenance"）
要求：目标 SHA 是 main 祖先 + 该 SHA 的 ci.yml `event=push` 且
`head_branch=main` 的**最新**运行结论为 success——workflow_dispatch
与 PR 事件运行不参与判定，不能冒充。

## 恢复流程

0. **先诊断再重跑**：查失败 job 日志区分瞬态与确定性失败——测试/
   类型/coverage/policy 的确定性失败无法靠重跑修复（不可变 SHA 上
   只会复现同样失败，还可能白删产物）；先修问题从修复提交重新走
   push 验证。只有基础设施瞬态（网络/工具链下载/runner 故障）才
   适用本恢复流程。
1. 找到该 SHA 在 **main 分支**上的精确 push 运行（同 SHA 可能在其他
   分支也有 push 运行，重跑它无法满足发布门）：
   `gh api "repos/Chevy7/ditto/actions/workflows/ci.yml/runs?head_sha=<SHA>&event=push&branch=main" --jq '.workflow_runs[0].id'`
2. **仅当该 push 运行结论不是 success 时**才需要恢复——发布门只看
   结论，不看产物保留期：成功的旧 run 即使产物过期也直接放行，不要
   为过期产物重跑成功运行。
3. 前置检查：确认当前没有**任何活跃态**的 CI 工作流 run——
   `in_progress`、`queued`、`pending`、`requested`、`waiting` 逐个
   查询 `gh run list --workflow CI --branch main --status <状态>` 均
   为空（注意不能只看 `--limit 1` 的最新 run，可能是其他工作流的
   已完成 run）；ci.yml 的 concurrency 组 `ci-CI-refs/heads/main` 带
   cancel-in-progress，恢复性重跑若与普通 main push 重叠会互相取消；
   错峰执行。
4. 原地重跑保持 event=push 身份（不新开 dispatch）。现行工作流（`local-230`
   `B2` 起）已对分片/调试/汇总产物加 `-a<run_attempt>` 尝试隔离后缀，并对单写者
   证据产物（`tested-commit-*`、`marker-dump-*`、`golden-snapshot-*`、
   `deep-web-dist-*`）显式声明 `overwrite: true`，支持同 `run_id` 直接重跑而不撞
   v4+ 不可变产物名；若恢复的是 `local-230` 之前的历史旧 run，仍需在重跑前核查并
   删除将被重跑 job 再度上传的旧无后缀产物：
   `gh api repos/Chevy7/ditto/actions/runs/<run-id>/artifacts` 列出，
   `gh api -X DELETE repos/Chevy7/ditto/actions/artifacts/<id>` 删除。
   按原结论分派：
   - failure / timed_out：默认 `gh run rerun <run-id> --failed`
     只重跑未成功 job；对 `local-230` 之前的旧 run，其中已上传过无 attempt 后缀
     产物的失败 job 须先按上段删除其产物。
   - stale：job 也以 stale 结束而非 failure，`--failed` 无可选 job——
     与 startup_failure 同样走整跑重试（旧 run 先删全部产物）。
   - startup_failure：该 run 可能没有任何 job，`--failed` 无从重跑——
     整跑重试 `gh run rerun <run-id>`（旧 run 先删全部产物）。
   - cancelled：取消态没有 failed job 可重跑，整跑重试
     `gh run rerun <run-id>`（对 `local-230` 之前的旧 run，必须先删除该 run 的
     全部产物再整跑）。
   - action_required：不是重跑问题——先处理待审批（环境保护/审批），
     再按上述分派。
   重跑产生同 run_id 的新 attempt，结论与聚合门严格取每个分片/分组的最高 attempt（若最高 attempt 失败则 fail-closed 阻断，绝不回退旧 attempt）。
5. 重跑成功后按常规发布流程触发 release；发布门按上面的规则放行。

## 边界

- **30 天重跑上限**：GitHub 只允许初跑后 30 天内重跑——更旧的失败
  run 无法恢复资格。此时该 SHA 无发布路径：要么从其树派生新提交
  走正常 push 验证（新 SHA 新身份，不冒充旧 SHA），要么明确记录
  该旧版本不可发布。

- 不存在该 SHA 的成功 push 运行且无法重跑（例如运行被删除）时，
  该 SHA 无发布资格——以 dispatch/workflow_dispatch 新建的运行不是
  `event=push`，不满足门；不得放宽门的身份过滤。
- 没有成功真实发布证据时明确记录"未验收"，不擅自触发生产发布。
- 本流程不改变发布身份合同（精确 SHA、重建 Web/OCI、smoke、扫描、
  SBOM、checksum、attestation 仍由 release 流水线强制）。

## 主干收窄与 `platform-macos.yml` 发行平台证明边界

main push 的收窄选择（[ADR 0015](../adr/0015-main-push-evidence-verification.md)）已由三腿机器证据（`MAIN_EVIDENCE` / `DEEP_EVIDENCE`）常驻执行；自 `local-230` `B3` 起，普通 `main` push 已取消逐提交托管 `macos-15` 排队（`deep-gate` 明确标注未安排托管 macOS 验证、不构成平台发行证明），日常巡检收敛为 `platform-macos.yml` 活跃开发日增量定时任务（仅在较上次实跑通过 Mac SHA 存在非文档/技能代码改动时取机）+ `deep-ci.yml` 周度全量定时任务 + 手动 `workflow_dispatch`。正式发行（`release.yml`）除核验 `ci.yml` 与 `deep-ci.yml` 结论外，还会通过 `platform-proof` 核验**同一精确 `GITHUB_SHA`** 的实跑通过 Mac 证据（`steps > 0` 且无更晚失败/取消尝试），未命中时内联拉起 `platform-macos.yml` 并在通过前硬阻断 `publish-image`（见 [Actions 治理](../../.github/workflows/README.md)）。如需离线诊断历史主干证据链，可执行：

```bash
GH_TOKEN=... uv run --no-sync python -m tooling.ci.main_evidence observe --limit 30
```
