# 本地票 local-038：哈希家族盘点调研（只调研不改码）

状态：待调研｜来源：证据链 ROI 裁决 Q9c（docs/research/2026-11-15-evidence-chain-roi-verdict.md §5/§6；机制盘点+契约扫描）｜优先级：低-中

## 事实

- 房内并存 13+ 哈希命名族：input_hash / canonical_sha256 / integrity_hash /
  manifest_hash / content_hash / bundle_hash / spec_hash / snapshot_hash /
  registry_hash / evidence_hash / reproduction_fingerprint / payload_hash /
  ledger_hash / plan_hash / result_hash / schema_fingerprint…（契约 v1.json
  内 run_id 65 处、source_snapshot_ids 40 处等）。
- 语义重叠状况未知：哪些是同一语义不同名字（历史堆积），哪些是真实不同的
  身份轴（内容寻址 vs 参数指纹 vs 完整性 vs 版本钉住）。
- 维护税真实存在：每个新 surface 都要重新理解该用哪族；语义重叠违反
  「同一规则一个权威实现」。

## What to build

**只调研不改码**：

1. 盘点各族：生产者、消费者、计算口径（输入什么、哈希什么）、语义轴归属。
2. 输出重叠矩阵：每族一句语义 + 重叠/独有判定。
3. 结论若存在同语义多实现，立收敛实施票（动契约须先过裁决票，不预支重构）；
   若各族语义真实不同，落档词汇表即收官。

## 验收

- [ ] 盘点报告落 docs/research（或 docs/data），含重叠矩阵。
- [ ] 每族一句语义+判定，无「语义未知」残留项。
- [ ] 若建议收敛：另立实施票并注明须先过契约裁决；本票收官。
