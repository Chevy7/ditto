# 本地票 local-029：送转实施事件的发行商税务证据池级供给（#766 新首阻断）

状态：待裁决（**阻断票**：#766 dividend 阶段在 local-027 ex 门清偿后的下一道门）｜来源：local-027 数据批预检实测（2026-11-15）｜优先级：高（结构性，需政策裁决）

## What to build

`implemented_cash_dividends` 的 `_share_facts` 门对每条窗口内 `stock_dividend_ratio>0`
的「实施」行要求 `share_listing_date` + 发行商税务证据（`taxable_share_income`/
`share_tax_basis`，现仅 `StockDistributionTerms` config 通道供给，生产为空）。

实测规模（真实 payload 全量扫描，2014-01-01..2026-11-11 窗口）：**~12,900 行 /
3,514 标的 / ~1,000 行每年**（含全部 payload 版本，newest 去重后同量级）。#766 是
第一条走通到这道门的股票全池链——此前没有任何全池回测消费过送转税务证据。

逐事件人工条款（ADR 0017 模式）在此规模不可行。需要政策裁决，候选方向：

- A（税会分离）：回测账本默认不做送转股息税会计（`taxable_share_income` 仅真实
  Paper/手工账户启用），引擎按「无税假设」消费送转；税务证据要求降为可配置开关。
- B（规则供给）：按公告规则+持有期默认推导 taxable_share_income（近似税基），
  显式标注推导来源，fail-closed 降级为可审计假设。
- C（源方询证）：tushare 是否有送转个税接口（社区 issue 询证，同 local-028 通道）。

## Acceptance criteria

- [ ] 裁决落定后实现（含 #766 全池验证越过本门），送转股本入账时点语义不回退
      （ex 日入账不变）。
- [ ] 若选 A/B：账本语义变更走裁决记录；真实资金链（Paper/手工）不受降级影响。

## 关联

- 前序：local-027（ex 门清偿后本门成为首阻断；预检错误串即本票证据）
- 门的位置：`cash_dividends.py _share_facts`
