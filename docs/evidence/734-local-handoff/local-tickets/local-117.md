# 修复冻结历史后复权读回及因子血缘

- 本地 ID：local-117
- 状态：本地实现与冻结读回复验通过
- 标签：ready-for-agent
- 负责人：Codex
- 父票：[日用可信状态与首个策略比较](local-116.md)
- 关联：[数据全链路统一规格](local-107.md)
- Blocked by：无，可与 [local-118](local-118.md) 并行
- 创建／更新：2026-12-01
- GitHub 同步：未同步，URL 无

冻结版本的 `FrozenHistoryProvider.get_bars(adj="hfq")` 在三个真实股票案例均抛出缺列异常。公共入口合并调整血缘时强制读取前复权基准快照字段，后复权基础计算只有逐条因子血缘。违反的约定是每种复权口径在冻结入口按自身因子依赖读回，并保留实际使用的来源快照。本轮 A 股长窗策略读取前复权。 [复现与影响范围](../../../research/2026-12-01-ditto-momentum-long-window.md#开放问题)

验收走冻结行情公共入口。`hfq` 返回原价乘截止可见的因子与正确源快照，`qfq` 同时保留行因子和基准因子的血缘并保持原数值。覆盖现金分红和送转样本，加入截止之后的报价或因子修订，验证原截止排除与可知日期纳入。缺必要因子或截止时按既有规则拒绝。先检查股票、ETF 及其他共用入口的调用方，在共享入口修复。保留留存快照与旧回测身份。

## 2026-12-01 实施回执

`fc9770e7c` 在共用冻结入口按复权口径取血缘。后复权直接保留每行因子来源，前复权保留行因子与基准来源。股票和 ETF 回归覆盖截止前后的报价、因子修订及缺证拒绝。实际固定版 `502a3460…` 的三个公告样本共 20 条行情，通过 `get_bars(adj="hfq")` 与前复权入口复算 OHLC、因子日期与来源。固定 ETF 版 `e2fed049…` 的 `510300.SH` 四个交易日也按原收与因子复算通过。 [股票实测](/Users/chevy/Desktop/code/ditto-local-107/.cache/local-107-followups/real-frozen-hfq-audit.json) · [ETF 实测](/Users/chevy/Desktop/code/ditto-local-107/.cache/local-107-followups/real-frozen-etf-hfq-audit.json)
