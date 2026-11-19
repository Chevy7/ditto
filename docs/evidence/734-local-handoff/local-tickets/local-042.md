# 本地票 local-042：活体车道停牌估值无现金调整不对称（自 local-040 对抗轴 F2 留档）

状态：并入关闭（superseded；专项验收由 local-050 阶段 2 跟踪）｜来源：local-040 对抗轴
（2026-11-15）｜优先级：低

2026-11-17 归整：责任转 [local-050](local-050.md) 同版本估值一致性验收。关闭的是重复任务入口，当前风险仍存在；跨除息停牌、历史锚、无锚拒绝和不重复调整须实际通过。如新架构前先触发真实故障，可重开为独立修复。

2026-11-19 核对：已有 [Manual 停牌估值及已付分红现金接缝](../../../../packages/application/tests/integration/test_published_valuation.py)和 [Paper 固定执行表接缝](../../../../packages/application/tests/integration/test_published_paper_inputs.py)。同一版本上的日常、Paper、回测跨除息估值、现金不重复与无锚拒绝仍需一起验收。

## 事实

- `ServiceBackedDataProvider` 调 `stock_execution_bars` 时**不带**
  `valuation_history`、其后也**不调** `cash_adjusted_suspension_marks`
  （data_provider.py:748 一带）；冻结车道两者都做（frozen_history.py:1154-1161）。
- 后果：活体车道停牌日估值锚=停牌前收盘价，若停牌段跨除息日，估值静默带
  cum-dividend 价格（冻结车道会做现金调整）。
- 这是**既有不对称**：空 timing 全天停牌行在旧代码同样走该路径；local-040
  事实归一化只是扩大了暴露面（非白名单 timing 行并入同语义）。

## 历史触发条件（现已纳入阶段 2 必做验收）

活体车道（live paper/次日计划）出现停牌日持仓且停牌段跨除息日——估值偏离
现金调整口径。出现即重开本票，对齐两车道（补 valuation_history 锚+
cash_adjusted_suspension_marks，或裁决活体车道不适用并记因）。

## 验收

- [ ] 两车道停牌估值语义一致（或差异显式裁决落档）+ 对调用测。
