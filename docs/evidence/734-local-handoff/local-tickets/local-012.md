# 本地票 local-012：config 声明手动留存路径缺 lifecycle COMPLETE 证据

> 2026-11-17 归整：完成证据、幂等与坏快照不可读边界继续适用；仅 freeze 直读的历史背景不约束 [local-050](local-050.md) 的统一规范发布。

状态：**已实施**（2026-11-14，分支 local-012-config-retention-lifecycle）｜来源：local-001
解阻后 #767/#768 重提暴露（2026-11-13，用户裁定「留档必须立票」例行转录）｜优先级：高（曾为
#767/#768 真实运行的第一阻断）

## What to build

批次 E 既定维护者手动留存路径（`scripts/evidence/research_2014_retain_config_declarations.py`，
ProviderPayloadWriter+ProviderSnapshotWriter）只写载荷与快照，不写 `ingestion_partition_checkpoints`
的 COMPLETE 证据行；`SnapshotReadService.read`（packages/data/src/ditto_data/catalog/
snapshot_reader.py:89-92 经 snapshot_completion.snapshot_completed）对该快照 fail-closed。

对照：`etf_reference` 走正式 config 摄取链（ingest_daily）有 COMPLETE 行，可读。

## 实施记录（2026-11-14）

选择验收项一（补写 lifecycle 证据），不改走正式摄取链：正式链强制发明
etf_share_conversions 的 canonical 写入语义，而当时该数据集只有留存快照一个消费者
（freeze 直读 retained payload），为此新建 canonical 表属过度设计。

- **潜伏缺陷一并修复**：原脚本快照 checksum 自算 sha256，与
  ProviderPayloadWriter 的载荷 XXH3 checksum 恒不等——即使补了 COMPLETE 行，
  `read_payload` 的 uri 身份校验（`ProviderPayloadArtifact.__post_init__`）也按构造
  永不可过。真实根旧快照 `2de2edd7…` 因此为不可读历史证据（sha256 身份不可变，无法
  补救）；修复后 checksum/schema_fingerprint 均取自 ProviderPayloadArtifact 本身。
- **幂等缺陷一并修复**：response_metadata 原携带随时钟变化的 `observed_at`，同内容
  重跑必触发不可变快照冲突（append_snapshot 逐字段比较）。改由观察事件账本承载
  （append_snapshot 首次插入、重观察追加事件）。
- **lifecycle 证据**：`_record_lifecycle` 补写 plan→PAYLOAD_COMMITTED→COMPLETE 三段，
  payload_id=`payload:{checksum}:{payload_uri}:{snapshot_id}`、
  complete_evidence_id=snapshot_id，按 `checkpoint_matches_snapshot` 绑定；
  chunk_id 钉载荷 checksum（`partition:config:etf_share_conversions:
  {start}:{end}:{checksum}`），声明演进落新分区不冲突；已 COMPLETE 时
  `snapshot_completed` 幂等短路。
- **防回归**：`apps/backend/tests/integration/test_research_2014_config_retention.py`
  ——read() 全门读出（COMPLETE 绑定+payload uri/校验和/行数/指纹）+ 同内容幂等重跑。
- **真实根补齐**（用户 implement 指令授权，执行前核对目标）：新快照
  `snapshot:config:etf_share_conversions:sha256:a2c118a89e1ebe0180220e17461b3e9ecdf34ce443aa88bde00dcc6b84734374`
  （checksum `13d014a7…`，4 行，含 local-003 修订）落库并经 SnapshotReadService.read
  验证读出；COMPLETE 行与 etf_reference 正式链同构。
- **#767/#768 沿原配置重提**（run `d82b8009…`/`e697fc6b…`）：两票均首次完整通过
  freeze_share_conversions，阻断推进到回放期 512100（2001453）2022-09-05 源编码 0.3622
  未声明跳变——real-runs.json 既有阻断第 2 条（ADR 0016 裁定维持 fail-closed）。
  510210 2021-01-26 跳变未触发（守卫按参与日集评估，当日两策略不参与 510210），
  实测精确化已记入 README 阻断第 2 条。

## 三轴评审记录（2026-11-14）

- **Standards/Spec 两轴**（fresh subagent）：无硬违规；三个 judgment call 已清偿——
  chunk_id 复用 `ingestion_partition_id` 权威实现（值与真实根已写行逐字节一致）、
  real-runs.json 尾行换行恢复、测试冗余别名删除。
- **对抗正确性轴**（fresh subagent）：三项发现，一次批量修复——
  - **F1（Medium）多 worktree 同内容重跑冲突**：response_metadata 嵌入脚本自身
    checkout 的绝对路径，同内容从另一 checkout 重跑必触发不可变快照冲突。修复：
    声明文件改随 `DITTO_CONFIG_ROOT` 定位（与容器同契约，消除 workspace 级
    backdoor）、metadata 去 declaration_path（request_parameters_hash 已钉相对
    路径+内容）、已存在同身份快照跳过追加只补 lifecycle（summary 报
    `snapshot_previously_retained`）。真实根对存量 a2c118a8 行复跑验证：
    exit 0、行数不变（2 快照/1 checkpoint）。
  - **F2（Low）请求窗常量陈旧无守卫**：帧内事件日期越窗时收据 silently 谎报
    覆盖。修复：`_validate_request_window` 对 announcement/effective 日期越窗
    响亮失败，常量随声明演进同笔更新（窗口语义=维护者确认地平，非帧内极值）。
  - **F3（Low）演进/断点续跑缺测试**：补 `test_declaration_evolution_retains_
    new_readable_snapshot`（声明演进 → 新快照+新分区、新旧都经 read() 全门
    可读）。断点续跑经代码路径核clean（plan 守卫+同阶段幂等推进）。
  - 对抗轴同时确认 clean：空声明 fail-closed 前置、四段写入任意崩溃点收敛、
    双 COMPLETE 行消费者按快照绑定无混淆、chunk_id 无碰撞空间、UTC 时间单点
    采样与截断门同侧一致、旧快照 2de2edd7 对 frozen_at≥2026-11-14 永不被选中。

## Acceptance criteria

- [x] 手动留存路径补写与正式摄取链等价的 lifecycle 证据（plan→PAYLOAD_COMMITTED→COMPLETE，
      payload_id/complete_evidence_id 按 checkpoint_matches_snapshot 绑定快照身份）。
- [x] 真实根补齐后 #767/#768 沿原配置重提越过本阶段（下一阻断=512100 2022-09-05，
      按 real-runs.json 既有清单第 2 条/ADR 0016）。
- [x] 修复含防回归：手动留存产出的快照必须能被 SnapshotReadService.read 读出。

## 备注

- 恢复语义保持 fail-closed：read 的 COMPLETE 校验未放宽任何一档；旧快照 2de2edd7…
  留存为不可读历史证据（冻结按观察时间选最新，永不选中）。
