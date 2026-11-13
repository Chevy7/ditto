# 本地票 local-005：Paper 执行回执补 market.source 逐单来源标注

状态：待立票｜来源：#774 留档（对抗轴 F1）｜优先级：低（当前守卫已封实害）

## What to build

Paper 执行回执契约不含 market.source；UI 的「人工条件模拟/ETF 受管交接」标注当前按会话 strategy_id 前缀+服务端写路径排他性推断（#774 对抗轴根修后实害已封，但这是推断而非逐单事实）。契约扩展 market.source 字段，UI 改逐单血统标注。

## Acceptance criteria

- [ ] OperatePaperOrderBody/PaperExecutionReceipt 契约加 market.source（改契约走全链：lease→export→gen-api→R5）。
- [ ] UI 血统标注以回执字段为准，会话前缀推断退役（保留为缺省兜底需说明）。
- [ ] 受管/人工混流会话逐单正确标注的回归测试。
