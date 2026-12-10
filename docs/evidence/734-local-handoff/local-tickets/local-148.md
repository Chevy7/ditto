# local-148 · Paper 两处「买得起的数量」收敛到共用实现

- 标签：`ready-for-agent`
- 状态：已裁决，排在 [PR #5](https://github.com/Chevy7/ditto/pull/5) 合并之后。做 local-147 的规范轴评审查出。2026-12-07 晚维护者过决策时答复「其他问题都按推荐」：两处收敛到共用实现，单独一个小 PR，走三轴评审；取整保持现状，在函数说明里写明少算一手只在费用为零的整倍数下出现（Paper 恒有费用，到不了）
- 负责人：ZCode
- 父票：[研究基础建设计划 · 指标、因子、评价与回测](local-138.md)
- 关联：[local-147](local-147.md)（引入共用函数的那一片）
- Blocked by：无
- 创建：2026-12-07 · 更新：2026-12-07
- GitHub 同步：未同步；URL：无

## Problem Statement

「可用资金含费用买得起的最大整手数」现在有三份实现，规则相同，起点价、取整方向和返回值不同：

- `ditto_execution.quantity_rounding.affordable_buy_quantity`。回测引擎用，盘前缩量与成交时的资金闸共用。local-147 引入，提取自经纪里原有的实现。
- `ditto_application.etf_paper_execution._affordable_buy_quantity`。ETF Paper，按上取整到最小变动价位的执行价向下逐手试。
- `ditto_application.processes.execution.manual_sizing._affordable_buy_quantity`。手工定量，按参考价加估算费用向下逐手试，同时返回费用。

仓库约定同一规则只有一个权威实现，见根 `AGENTS.md`「简洁与必要性」。

## What to build

以 `affordable_buy_quantity` 为权威实现，Paper 的两处改为调用它，各自的定价与费用估算作为 `cost_of` 传入。两处现有的返回值与整手语义不变。手工定量需要的费用由调用方另行计算。

收敛时顺带裁决一处取整。`affordable_buy_quantity` 按 `int(可用资金 / 单价)` 折算向下取整手的起点，浮点除法在恰好是整倍数时可能少算一手：复核者用人工构造的整倍数网格 24,358 例里有 143 例，贴近实际的网格里 0 例。结果仍然买得起，偏保守；经纪里原有的实现也是这样算的。要不要改成精确折算，在这里一并定。

## 验收

- 两处现有单元测试不改断言，全部通过。
- 每处补一条与现实现逐数量对照的等价测试，覆盖差一手、差一手的手续费、买不起一手三种边界。
- 不新增公共参数。`affordable_buy_quantity` 的签名若要调整，回测的盘前缩量与成交资金闸同步，三版金样不变。
- 这是 Paper 的资金路径，三轴评审走完后再合并。

## 关联记录

- 来由：local-147 规范轴评审的判断项「同一逻辑的第三份实现」。当时没有并入，因为那一片只动回测引擎。
