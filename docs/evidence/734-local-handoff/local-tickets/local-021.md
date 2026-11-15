# 本地票 local-021：零行载荷 artifact 与空帧 schema 演进互斥

状态：已实施（2026-11-15，分支 local-021-022-etf-dividend-fields，裁决 b）｜来源：local-013 correctness 轴 F2 留档（2026-11-14）｜优先级：低（触发条件=重跑 etf_dividend 空申报史成员补证）

## 裁决与实施（2026-11-15）

**裁决 (b) 空载荷 schema 分歧容忍**：`FilesystemProviderPayloadStore` 两个撞车分支（exists 路径与竞态写入路径）在「留存帧与新帧双双零行」时保留首见 schema 工件不动、结构化告警（`provider_payload_empty_schema_drift`）后按同身份返回；非空帧值校验和随内容分化、不存在此退化，维持 fail-closed（既有 int32/int64 测试钉住）。测试补 exists 路径与竞态路径两例（`test_zero_row_schema_drift_*`）。

**真实根验证**：13 成员池整池重采（含 5 个 #767 零分红成员）不再砖死——首只零成员经容忍路径 SUCCESS(0)，其余零成员按各自上市日窗口 SUCCESS(0)，全池 13/13 SUCCESS。

## 相邻边界（留档，不另修）

- **空身份塌缩在快照层的同族现象**：空帧校验和常量使同数据集同窗零行观察共享一个 snapshot 身份，而 `response_metadata.source_ticker` 按标的不同→第二只起 `immutable provider snapshot conflict`（SNAPSHOT_WRITE_FAILED）。#767 时代（2026-11-12，统一起点 2004-01-01）与本次重采（统一起点 1990-12-01）均触发；按成员上市日窗口天然分离身份、无碰撞（local-013 股票池即此形态）。影响×成本评估：触发条件苛刻（同数据集+同窗+多零行标的）、响亮失败非静默、常规按标的补证路径不触发——留档接受，不改快照身份契约。两次事件的 8 条 PAYLOAD_COMMITTED 残留 checkpoint（无 canonical 写、无快照）已手术清除，etf_dividend 39 条 checkpoint 全 COMPLETE。

## What to build

`ChecksumCompute.from_dataframe` 对空帧返回恒同摘要（空字节 xxh3），同数据集全部零行载荷共享一个 artifact 路径。local-013 修复了空帧计算列类型推断（`dividend_yield` 由 String 回落改为声明的 Float64）后，真实根内 #767 时期留存的旧 schema 零行 artifact（`provider_payloads/tushare/etf_dividend/99aa06d3….parquet`，dividend_yield=String）与新代码生成的空帧（Float64）在 `retain_payload` 的 schema 一致性检查上必然相撞：`provider payload checksum collides across schemas` → `R2_PROVIDER_PAYLOAD_RETENTION_FAILED`，artifact 不可变且无迁移，幂等重跑永久失败。

## Acceptance criteria

- [ ] 裁决并实现其一：(a) 零行 artifact 迁移（按当前 mapping schema 重发布，保留原 created_at 语义）；或 (b) 空载荷在「由当前 mapping 固定 schema」前提下的 schema 分歧容忍（带告警）。
- [ ] `FilesystemProviderPayloadStore` 测试：先留存旧 schema 空帧，再留存新 schema 空帧，断言裁决后的既定行为。
- [ ] 真实根对 #767 零分红成员（159903/510290/159915/159949/588000）重跑 ETF 补证脚本验证不再砖死。

## 触发与影响面

- 触发：任何对存量零行 artifact 同数据集的重拉（当前唯一已知路径=etf_dividend 空申报史成员）。
- 不影响：dividend 股票池补证（全量运行始于 schema 修复之后，无旧 artifact）；非空载荷（校验和随内容分化，不共享路径）。
