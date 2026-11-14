# 本地票 local-022：fund_div 请求字段补 net_ex_date/base_unit（身份塌缩类）

状态：待实施（中）｜来源：local-013 接口横向审计 GAP-risky（2026-11-14，docs/data/tushare-interface-field-audit-2026-11-14.md）｜优先级：中

## What to build

`fetch_etf_dividend`（etf.py）请求 `ts_code,ann_date,imp_anndate,div_proc,record_date,ex_date,pay_date,div_cash`。社区案 [waditu/tushare#1942](https://github.com/waditu/tushare/issues/1942)（2026-10 开放无回复）：fund_div 同一分红事件返回两行，**仅 base_unit/net_ex_date 两列不同**（一行空一行有值）——两列均不在我们的请求集，行对在我们字段集上塌缩为完全重复。当前 div_cash 等值相同、写侧 KEEP_FIRST 折叠无值损；源若让行对的 div_cash 分歧则静默取先见者（无标记列可判版本）。与 dividend end_date 案同族（隐藏身份差异→误判冗余）。

修复：fields 补 `net_ex_date`（必）与 `base_unit`（可选，记录用）；ETF_DIVIDEND_MAPPING/_ETF 列集扩展与下游 schema 随动；同键行去留语义（保留有值行/独立成行）依补字段后的实测形态裁定并留档。重采真实根 etf_dividend 声明留存（沿 #767 补证路径）。

## Acceptance criteria

- [ ] 官方文档 doc_id=120 全字段表对照复核（16 列全 Y，无默认隐藏列——与 dividend 不同，本例是「未请求」而非「隐藏」）。
- [ ] 实测至少 5 只分红 ETF 的行对形态（含 #1942 的 159547.SZ）后裁定折叠语义并写测试。
- [ ] fields/mapping/schema/DQ 扩展与真实根重采一次验证。
