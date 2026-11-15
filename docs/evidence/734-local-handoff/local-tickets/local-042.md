# 本地票 local-042：活体车道停牌估值无现金调整不对称（自 local-040 对抗轴 F2 留档）

状态：留档观察（触发条件=活体车道停牌日持仓跨除息日估值）｜来源：local-040 对抗轴
（2026-11-15）｜优先级：低

## 事实

- `ServiceBackedDataProvider` 调 `stock_execution_bars` 时**不带**
  `valuation_history`、其后也**不调** `cash_adjusted_suspension_marks`
  （data_provider.py:748 一带）；冻结车道两者都做（frozen_history.py:1154-1161）。
- 后果：活体车道停牌日估值锚=停牌前收盘价，若停牌段跨除息日，估值静默带
  cum-dividend 价格（冻结车道会做现金调整）。
- 这是**既有不对称**：空 timing 全天停牌行在旧代码同样走该路径；local-040
  事实归一化只是扩大了暴露面（非白名单 timing 行并入同语义）。

## 触发条件（重开条件）

活体车道（live paper/次日计划）出现停牌日持仓且停牌段跨除息日——估值偏离
现金调整口径。出现即重开本票，对齐两车道（补 valuation_history 锚+
cash_adjusted_suspension_marks，或裁决活体车道不适用并记因）。

## 验收

- [ ] 两车道停牌估值语义一致（或差异显式裁决落档）+ 对调用测。
