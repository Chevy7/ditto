# 本地票 local-037：UI 证据标识收敛（A 类 12 处全长裸 ID + 截断工具合一 + 契约摘要字段）

状态：待实施｜来源：证据链 ROI 裁决 Q4-B/Q8/Q9b/Q9e（docs/research/2026-11-15-evidence-chain-roi-verdict.md §7 清单；UI 暴露审计）｜优先级：中

## 事实

- 约 12 处全长 `:sha256:` 64 位标识直渲染在正文（清单=裁决记录 §7）：首页
  findings evidence refs、portfolio 两工作台的 snapshotIds/batch_key/checksum、
  复盘 evidence id 连接串、screener LINEAGE 快照列表、实验/因子/研究用例
  证据区、图表下钻 run_id 标注。
- 房内已建成正确模式但两套风格并存：`shortIdentity` 12 位摘要、`HashRow`
  12…8 截断+title tooltip、抽屉次级面板（review packet/governance/策略交接
  已用）。
- 前端四个截断工具并存（shortRunId/shortIdentity/compactIdentity/shortCaseId），
  各自实现同一语义。
- 根因在契约层：OpenAPI 响应 DTO 只返回全长 hash 无摘要字段，前端只能各自
  截断。

## What to build

1. §7 清单 12 处迁 `shortIdentity`/`HashRow` 模式；Agent 控制台 run 列表可
   标注例外（排障正文），例外须在票内记理由。
2. 四个截断工具合一为共享 util（一处权威实现），消费点全部改指。
3. 契约层评估 short 摘要字段供给（projection 层加摘要，或明确由前端统一
   截断并记为约定）；动契约走 contract 流程，涉及兼容窗口按 approved-breaks
   规则评估。

视觉门：涉及页面更新截图基线（沿用既有视觉门方法论）。

## 验收

- [ ] 日常页面（首页 /portfolio /markets/screener）正文无 64 位十六进制串。
- [ ] §7 清单逐项勾销或标注例外。
- [ ] 截断逻辑单一实现，全仓消费点零分叉。
- [ ] 契约层决策落档（加字段或记约定），三轴 review 含契约链核对。
