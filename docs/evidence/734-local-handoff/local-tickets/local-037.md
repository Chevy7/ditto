# 本地票 local-037：UI 证据标识收敛（A 类 12 处全长裸 ID + 截断工具合一）

状态：待实施｜来源：证据链 ROI 裁决 Q4-B/Q8/Q9b/Q9e（docs/research/2026-11-15-evidence-chain-roi-verdict.md §7 清单；UI 暴露审计）｜优先级：中

2026-11-17 归整：独立保留，与 [local-050](local-050.md) 的版本展示对齐；复用现有工具，不扩建标识服务。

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
- 展示规则未统一；DTO 返回完整身份本身不是缺陷，短标识可以由既有前端
  工具一致派生，不需要另设服务端摘要权威。

## What to build

1. §7 清单 12 处迁 `shortIdentity`/`HashRow` 模式；Agent 控制台 run 列表可
   标注例外（排障正文），例外须在票内记理由。
2. 四个截断工具合一为共享 util（一处权威实现），消费点全部改指。
3. 明确前端统一截断约定，保留完整身份查看/复制；完整身份继续用于请求、
   匹配与校验。默认不新增 DTO short 字段，有真实独立消费者时再评估。
4. 新数据版本沿用同一规则，能区分旧版复现/修正重算；不只显示 latest
   而丢失运行实际绑定版本。

视觉门：涉及页面更新截图基线（沿用既有视觉门方法论）。

## 验收

- [ ] 日常页面（首页 /portfolio /markets/screener）正文无 64 位十六进制串。
- [ ] §7 清单逐项勾销或标注例外。
- [ ] 截断逻辑单一实现，全仓消费点零分叉。
- [ ] 前端统一截断约定落档，完整身份可查看/复制且传输语义不变；实际触及契约时走既有生成与验证流程。
