# 本地票 local-021：零行载荷 artifact 与空帧 schema 演进互斥

状态：待实施（低）｜来源：local-013 correctness 轴 F2 留档（2026-11-14）｜优先级：低（触发条件=重跑 etf_dividend 空申报史成员补证）

## What to build

`ChecksumCompute.from_dataframe` 对空帧返回恒同摘要（空字节 xxh3），同数据集全部零行载荷共享一个 artifact 路径。local-013 修复了空帧计算列类型推断（`dividend_yield` 由 String 回落改为声明的 Float64）后，真实根内 #767 时期留存的旧 schema 零行 artifact（`provider_payloads/tushare/etf_dividend/99aa06d3….parquet`，dividend_yield=String）与新代码生成的空帧（Float64）在 `retain_payload` 的 schema 一致性检查上必然相撞：`provider payload checksum collides across schemas` → `R2_PROVIDER_PAYLOAD_RETENTION_FAILED`，artifact 不可变且无迁移，幂等重跑永久失败。

## Acceptance criteria

- [ ] 裁决并实现其一：(a) 零行 artifact 迁移（按当前 mapping schema 重发布，保留原 created_at 语义）；或 (b) 空载荷在「由当前 mapping 固定 schema」前提下的 schema 分歧容忍（带告警）。
- [ ] `FilesystemProviderPayloadStore` 测试：先留存旧 schema 空帧，再留存新 schema 空帧，断言裁决后的既定行为。
- [ ] 真实根对 #767 零分红成员（159903/510290/159915/159949/588000）重跑 ETF 补证脚本验证不再砖死。

## 触发与影响面

- 触发：任何对存量零行 artifact 同数据集的重拉（当前唯一已知路径=etf_dividend 空申报史成员）。
- 不影响：dividend 股票池补证（全量运行始于 schema 修复之后，无旧 artifact）；非空载荷（校验和随内容分化，不共享路径）。
