# 本地票 local-023：share_float share_buyback 路径补 holder_name/share_type

状态：已实施（2026-11-15，分支 local-023-024-field-gaps）｜来源：local-013 接口横向审计 GAP-risky（2026-11-14，docs/data/tushare-interface-field-audit-2026-11-14.md）｜优先级：低-中（share_buyback 为 adapter 级路径，未入 catalog 消费面）

## What to build

`fetch_share_buyback`（capital_corporate.py:326）请求 `ts_code,ann_date,float_date,float_share,float_ratio` 五列，漏 `holder_name`/`share_type`（解禁行身份列；官方文档现为默认显示，corporate_actions 组合路径 capital_corporate.py:231 已 7 列全请求）。社区 [waditu/tushare#1130](https://github.com/waditu/tushare/issues/1130) 证实两类真实形态：同 float_date 多持有人行（3+ 行）、仅 ann_date 分歧的修订对（20180827 vs 20190827）。五列投影下：多持有人同数额行塌缩为字段完全相同；修订对被当作两个独立事件。

修复：buyback 路径字段对齐组合路径（7 列）；share_buyback 映射/schema 随动；实测一只多持有人解禁标的后裁定折叠/保留语义并写测试。

## 实施与实测（2026-11-15）

- 字段对齐 7 列 + `SHARE_BUYBACK_MAPPING` 输出列补 `holder_name`/`share_type`（String 透传）；本路径无 catalog 写入面（全仓 grep 证实零消费方），无存储 schema 随动项。
- 代理实测 002933.SZ（#1130 样例，2026-11-15）：
  - 多持有人行**现行仍在**：float_date=2021-08-30 同日多行；其中余江/兰灿红同股数（61,324）同比例（0.0523）仅 holder_name 不同——五列投影下完全重复，七列下独立，测试钉住（`test_fetch_share_buyback_multi_holder_rows_stay_distinct`）。
  - 修订对（#1130 的 20190827 重复批）**源端已收敛**：float_date=2019-08-28 现仅 ann_date=20180827 一版；修订对形态以 #1130 原始数据写入测试钉住「不折叠、保持独立行」。
- 折叠语义裁定：**透传不折叠**——holder_name/share_type 是身份列而非冗余列；修订对属披露修订事实，无写入键就没有折叠依据，留消费方裁决（docstring 已注明）。

## Acceptance criteria

- [x] 字段对齐 + 映射/存储 schema 扩展（holder_name/share_type；存储面经查无此表，无随动项）。
- [x] 多持有人解禁标的（#1130 样例）实测形态留档 + 折叠语义测试。
