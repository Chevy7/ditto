# 本地票 local-036：manifest_hash 留而未用裁决（惰性声明 vs 最小校验）

状态：待裁决｜来源：证据链 ROI 裁决 Q9a（docs/research/2026-11-15-evidence-chain-roi-verdict.md §5/§6；机制盘点发现）｜优先级：低-中

## 事实

- research artifact manifest 的校验逻辑在 ADR（`docs/architecture/adr-research-artifact-manifest.md`）
  明记 Proposed 不实现；`manifest_hash` 仅持久化、全仓无校验消费者。
- 即「写而无人读」：每次实验运行持续产出无读者的 hash 字段，属证据链 ROI
  裁决认定的唯一「留而未用」机制。
- 房内身份指纹其余各族（input_hash/canonical/integrity 等）均有真实消费者，
  本票不涉及。

## What to build

二选一裁决（ROI 裁决倾向 A）：

- **A（倾向）**：ADR 状态从 Proposed 改记「有意惰性」，停写 `manifest_hash`
  字段；连带核对存量字段读取方确为零，若有读者改走 B。
- **B**：实现最小校验（给该字段一个真实消费者），成本高于收益时仍回落 A。

## 验收

- [ ] ADR 状态更新，与代码行为一致（停写或校验在位）。
- [ ] 全仓不存在「持久化但零读者」的 hash 字段（或明记惰性豁免）。
