# 本地票 local-012：config 声明手动留存路径缺 lifecycle COMPLETE 证据

状态：**待实施**｜来源：local-001 解阻后 #767/#768 重提暴露（2026-11-13，用户裁定「留档必须立票」例行转录）｜优先级：高（现为 #767/#768 真实运行的第一阻断）

## What to build

批次 E 既定维护者手动留存路径（`scripts/evidence/research_2014_retain_config_declarations.py`，
ProviderPayloadWriter+ProviderSnapshotWriter）只写载荷与快照，不写 `ingestion_partition_checkpoints`
的 COMPLETE 证据行；`SnapshotReadService.read`（packages/data/src/ditto_data/catalog/
snapshot_reader.py:89-92 经 snapshot_completion.snapshot_completed）对该快照 fail-closed。

对照：`etf_reference` 走正式 config 摄取链（ingest_daily）有 COMPLETE 行，可读。

## 实证

- 真实根快照 `snapshot:config:etf_share_conversions:sha256:2de2edd7…`（created
  2026-11-12T13:35:57Z，4 行）在 `ingestion_partition_checkpoints` 零行。
- run 806e1854…（#767）/9f304c6c…（#768）2026-11-13 重提均在 `freeze_share_conversions`
  阶段以 `provider snapshot has no COMPLETE checkpoint` 失败（分红冻结全段已通过）。
- 证据链见 docs/evidence/research-2014-766-768/real-runs.json
  blockers.config_declaration_lifecycle_evidence。

## Acceptance criteria

- [ ] 手动留存路径补写与正式摄取链等价的 lifecycle 证据（plan→PAYLOAD_COMMITTED→COMPLETE，
      payload_id/complete_evidence_id 按 checkpoint_matches_snapshot 绑定快照身份），或改走
      正式 config 摄取链并废弃手动脚本。
- [ ] 真实根补齐后 #767/#768 沿原配置重提越过本阶段（下一阻断按 real-runs.json 既有清单）。
- [ ] 修复含防回归：手动留存产出的快照必须能被 SnapshotReadService.read 读出。

## 备注

- 修复涉及真实根生产状态写入（补证据行），执行前需用户明确授权。
- 恢复语义必须保持 fail-closed：不得为绕过本缺口放宽 read 的 COMPLETE 校验。
