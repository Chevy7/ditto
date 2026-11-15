# 本地票 local-030：dividend 冲突门残留两族阻断（null-fact 孪生 + 53 真冲突）

状态：待实施（**阻断票**：#766 dividend 阶段在 local-028 之后的下一阻断）｜来源：local-028 全池横扫（2026-11-15）｜优先级：中

## What to build

local-028 落地「同事件公告时间戳选晚」后，全池横扫（按冻结 lineage 语义重建：
ticker 域窗优先、最新观察者胜，见 `docs/evidence/research-2014-766-768/
local-028-pool-sweep-*.csv`）发现 #766 dividend 阶段的后续阻断分两族：

1. **null≡0.0 事实孪生（~1.1k 组，983 标的）**：同一事件两次公告行（不同
   knowledge_date），其中一航 `gross_dividend_per_share`（或比率）为 null、
   另一行为 0.0（例：000008.SZ ex 2015-03-13，imp/record 全同）。当前在
   `implemented_cash_dividends` 的「unknown gross dividend / unknown stock
   distribution ratio」null 门先失败。local-027 裁决代码已有「gross 归一
   null≡0.0」先例；null 与 0.0 同为无主张（占位行判定同语义）。裁定方向：
   null≡0.0 归一是否上移到门的冲突/null 检查（同一事件组内归一），或按
   公告时间戳选晚同族处理。
2. **53 组真经济冲突**：同 (ticker, ex) 两条存活行在经济事实（金额/比率/
   登记除权派息日）上真不同（null≡0.0 归一后仍 distinct，见
   `local-028-pool-sweep-econ-conflicts-null-normalized.csv`）。这是
   tushare issue 1957 的原始 hard 情形（cash_div/cash_div_tax 冲突），
   需逐事件裁定（沿 local-027 裁决清单模式）或源方答复。

并入本票实施范围（local-028 对抗轴留档预存项，与族 1 强相关）：

- 完全平局孪生行存活者依输入序（旧行为同）——族 1 归一实施时须给出
  确定性行为或显式维持留档；
- `dividend_per_share`（净额）不在坍缩键——族 1 归一键设计时一并核对
  是否纳入。

## Acceptance criteria

- [ ] 族 1 裁决落定并实施（含横扫全量重放验证）。
- [ ] 族 2 逐事件裁定清单落 config（或源方答复路径），#766 dividend 阶段
      全池通过或推进到下一真实阻断。
