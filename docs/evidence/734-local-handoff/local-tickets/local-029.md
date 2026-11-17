# 本地票 local-029：送转实施事件的发行商税务证据池级供给（原 #766 阻断）

> 2026-11-17 归整：保留已完成税会分离决定；数据架构调整不改变税务、资金或账本政策。旧全池待跑由 local-033 阶段证据收口。

状态：**已裁决 A（税会分离）并实施**（2026-11-15 用户四选项裁定 A；同日实施合并，分支 `local-029-tax-separation`）｜来源：local-027 数据批预检实测（2026-11-15）｜优先级：高（结构性，需政策裁决）

## 裁决记录（2026-11-15，用户裁定 A）

四选项 A（税会分离）/B（规则供给）/C（源方询证）/A+C 并行，用户选 **A**。

落地语义（三层）：
1. `_share_facts`（data 层）：ratio/listing 三字段（bonus/capitalization/share_listing_date）永远强制；税务三字段（taxable_share_income/share_tax_basis/share_tax_knowledge_date）按组供给——全 NULL=无税假设放行，任一非 NULL 则三字段必须全且一致（半截证据 fail-closed）。
2. `frozen_history` 构造（application 层）：税务 NULL 的送转行 → `taxable_share_income=0`、`share_tax_basis=""`、公告日退回 `implementation_date`（#759/#760 语义保持）。
3. `Distribution`（portfolio 层）：`share_ratio>0` 时 listing 仍强制；税务声明文本改为「申报了应税所得（taxable>0）才必须」——无税假设不要求发行商声明。真实链现金分红税与送股入账/fractional 拒绝语义零改动。

B 不选原因：送转个税推导规则（面值计税/转增不征/持有期税率）本身是又一层政策裁决，且与门「without inventing facts」设计哲学冲突。C 未选但留通道：tushare 若证实有送转个税接口，未来可反哺 `StockDistributionTerms` 逐事件供给。

对抗轴（correctness-review，fresh subagent）：Python 三层迁移与裁决语义一致、六轴 probed clean（NULL 组校验/双版本冲突门/幂等重冻/身份/PIT 回退无前视/资金一致性含 2015-09-08 税制断代）。**1 条 error 已修（51c5ad04）**：Web transport 镜像旧不变量（share_ratio>0 必须非空 basis），无税送转报告在 Web 端整份不可读——mapBacktestReport 子句对齐新规则+空 basis 隐藏声明行+taxFree/declaredNoBasis 两例回归（指纹 9459e9949c358113）。后续验收：[local-033](local-033.md) 已记录全池 dividend 完整通过。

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

- [x] 裁决落定后实现（含 #766 全池验证越过本门），送转股本入账时点语义不回退
      （ex 日入账不变）。（实现及后续 local-033 dividend 全池阶段验收完成；不等于整 run 完成）
- [x] 若选 A/B：账本语义变更走裁决记录；真实资金链（Paper/手工）不受降级影响。
      （裁决记录见上；真实链现金分红税/送股入账/fractional 拒绝语义零改动，
      真实链遇送转解封可入账，补税会计仅在证据供给时生效）

## 关联

- 前序：local-027（ex 门清偿后本门成为首阻断；预检错误串即本票证据）
- 门的位置：`cash_dividends.py _share_facts`
