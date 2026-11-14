# 本地票 local-027：dividend「实施」缺除息日两类处理——占位行剔除（已修）+ 送转缺 ex 溯源裁决（待裁）

状态：引擎批已实施（2026-11-15 凌晨，用户裁决「按推荐」）；数据裁决批待做｜来源：#766 run bfbb6b62 全池首跑至 `implemented dividend lacks ex date` 门｜优先级：高（#766 现第一阻断）

## 发现（103,155 笔「实施」行中 93 笔缺 ex_dividend_date，两类）

1. **纯空占位 37 笔**：仅 ticker+div_proc='实施'+knowledge_date，其余事实字段全空、
   dividend_per_share=0.0——源端占位噪声，无任何会计主张。
2. **送转缺除息日 56 笔**（窗内 2014+ 39 笔）：真实送股/转增事件（ratio/bonus/cap>0、
   有 record/implementation 日），但源端未填 ex_dividend_date。送转的股本入账与价格
   调整都锚定除权日，无时点即不可消费。002192.SZ 另有 4 笔 ratio=0.0 仅剩
   report_date 的边界形态，归入裁决批一起看。

## 引擎批（已实施）

`implemented_cash_dividends` 在「实施」过滤后、ex 门之前剔除**事实字段全空**的占位行
（`_fact_free_stubs`：14 个事实列任一非空或 dividend_per_share>0 即构成主张）。
语义收紧而非放宽：带任何事实字段却缺 ex 的行**仍然 fail-closed**。单测钉住三分支
（占位剔除/混入正常行照常选出/送转缺 ex 仍炸）。

## 数据裁决批（待做，#766 在此之前保持诚实阻断）

方法提案：A 股除权日=股权登记日次一交易日，逐笔按公告溯源 ex_date 并以
adj_factor 跳变日交叉验证后回填源数据（39 笔窗内优先，17 笔 2014 前随后；
002192 ratio=0.0 特例单独定性——疑似「不分配决议」的实施标记）。
窗内 39 笔清单（ticker/ann/record/impl/ratio/bonus/cap/report）已在交付会话
留档于本票创建时的 DB 快照查询，复现查询见票内 SQL。

## 关联

- 门的位置：`cash_dividends.py implemented_cash_dividends`（#767 期设计，全池首跑暴露）
- 前序：local-026 族（本次 run 冻结链全线通过后的下一道门）
