# 本地票 local-015：512100「上进位」碎份规则实现（条件触发）

状态：待实施（条件票：ADR 0016 解阻前无消费者，不排期）｜来源：local-003 ADR 0016/0017 留档 + real-runs.json factor_vs_announcement_ratio[512100].amended｜优先级：低（条件触发）

## What to build

512100（南方中证500ETF）2022-09-05 合并公告含「上进位」碎份规则（折算后份额向上取整），与 510500 的「小数舍去计入基金财产」（ADR 0017 已实现）不同。该事件当前被 ADR 0016 挡在声明外（源 fund_adj/除权参考价与公告矛盾，无单一比例可同时满足两口径），故引擎暂无此规则的消费者——**触发条件=源数据更正后 512100 事件可按公告比例 0.36555 声明进入引擎**。

届时实现：

1. `odd_lot_rounding` 词表与校验增 `ceil_to_integer`（或公告原文口径名），`ShareConversion.converted()` 增对应分支。
2. account/lots/trade_builder/brokerage 消费链对「取整方向」的语义核对（上限取整不产生零数量态，现有零态处置不受影响，但 lots 最大余数分配方向需镜像）。
3. 声明文件 512100 条目按公告原文补 basis 与规则字段。

## Acceptance criteria

- [ ] 声明词表、引擎换算、账本/trade builder/brokerage 消费链带「上进位」分支与不变量测试（权益守恒差额≤1 份新份额参考价、方向性正确）。
- [ ] 本票触发前不改动默认行为（词表外规则仍 fail-closed）。
