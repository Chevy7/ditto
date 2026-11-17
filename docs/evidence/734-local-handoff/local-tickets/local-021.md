# 本地票 local-021：零行载荷 artifact 与空帧 schema 演进互斥

> 2026-11-17 归整：依据票内已交付记录纠正滞后的验收勾选，未重新运行产品验证；历史测试结果不代表本轮 HEAD 的新验收。

状态：已实施（2026-11-15，分支 local-021-022-etf-dividend-fields，裁决 b）｜来源：local-013 correctness 轴 F2 留档（2026-11-14）｜优先级：低（触发条件=重跑 etf_dividend 空申报史成员补证）

## 裁决与实施（2026-11-15）

**裁决 (b) 空载荷 schema 分歧容忍**：`FilesystemProviderPayloadStore` 两个撞车分支（exists 路径与竞态写入路径）在「留存帧与新帧双双零行」时保留首见 schema 工件不动、结构化告警（`provider_payload_empty_schema_drift`）后按同身份返回；非空帧值校验和随内容分化、不存在此退化，维持 fail-closed（既有 int32/int64 测试钉住）。测试补 exists 路径与竞态路径两例（`test_zero_row_schema_drift_*`）。

**真实根验证**：13 成员池整池重采（含 5 个 #767 零分红成员）不再砖死——首只零成员经容忍路径 SUCCESS(0)，其余零成员按各自上市日窗口 SUCCESS(0)，全池 13/13 SUCCESS。

## 对抗轴记录（2026-11-15，correctness-review F1/F2 已修）

- **F1（error，已修）**：容忍路径初版透传调用方帧的新 schema 指纹→快照证据行钉新指纹、物理工件保旧 schema，`SnapshotReadService.read`（freeze/audit 消费面）必炸——对抗轴在真实根复现。修复：容忍返回按物理留存 schema 标注（`replace(artifact, schema_fingerprint=…)`）+ `ingestion_evidence` 优先采用返回身份指纹；真实根当日写入的 6 行分歧快照已重钉为物理指纹，经 SnapshotReadService 6/6 读回验证（回归测试 `test_tolerated_artifact_pin_survives_snapshot_read`）。
- **F2（warning，已修）**：容忍路径跳过 `_publish_fingerprint` 使 sidecar 缺失永不自愈（读时「fingerprint is missing」永久化）。修复：容忍返回前补发物理帧 sidecar（回归测试 `test_tolerated_artifact_heals_missing_sidecar`）。
- 对抗轴探明干净：竞态 temp 清理（finally 覆盖容忍 return）、on_duplicate 贯通无其他调用面、DIVIDEND_SPEC 冲突目标与 PK 一致（SQLite 冲突匹配经验证序无关）。

## 相邻边界（留档，不另修）

- **空身份塌缩在快照层的同族现象**：空帧校验和常量使同数据集同窗零行观察共享一个 snapshot 身份，而 `response_metadata.source_ticker` 按标的不同→第二只起 `immutable provider snapshot conflict`（SNAPSHOT_WRITE_FAILED）。#767 时代（2026-11-12，统一起点 2004-01-01）与本次重采（统一起点 1990-12-01）均触发；按成员上市日窗口天然分离身份、无碰撞（local-013 股票池即此形态）。影响×成本评估：触发条件苛刻（同数据集+同窗+多零行标的）、响亮失败非静默、常规按标的补证路径不触发——留档接受，不改快照身份契约。两次事件的 8 条 PAYLOAD_COMMITTED 残留 checkpoint（无 canonical 写、无快照）已手术清除，etf_dividend 39 条 checkpoint 全 COMPLETE。

## What to build

`ChecksumCompute.from_dataframe` 对空帧返回恒同摘要（空字节 xxh3），同数据集全部零行载荷共享一个 artifact 路径。local-013 修复了空帧计算列类型推断（`dividend_yield` 由 String 回落改为声明的 Float64）后，真实根内 #767 时期留存的旧 schema 零行 artifact（`provider_payloads/tushare/etf_dividend/99aa06d3….parquet`，dividend_yield=String）与新代码生成的空帧（Float64）在 `retain_payload` 的 schema 一致性检查上必然相撞：`provider payload checksum collides across schemas` → `R2_PROVIDER_PAYLOAD_RETENTION_FAILED`，artifact 不可变且无迁移，幂等重跑永久失败。

## Acceptance criteria

- [x] 裁决 b 并实现：双零行 schema 分歧时保留首次物理 artifact，带告警返回该物理 schema 指纹，快照按实际 artifact 身份留存；非空分歧仍拒绝。
- [x] `FilesystemProviderPayloadStore` 测试：先留存旧 schema 空帧，再留存新 schema 空帧，断言裁决后的既定行为。
- [x] 真实根对 #767 零分红成员（159903/510290/159915/159949/588000）重跑 ETF 补证脚本验证不再砖死。

## 触发与影响面

- 触发：任何对存量零行 artifact 同数据集的重拉（当前唯一已知路径=etf_dividend 空申报史成员）。
- 不影响：dividend 股票池补证（全量运行始于 schema 修复之后，无旧 artifact）；非空载荷（校验和随内容分化，不共享路径）。
