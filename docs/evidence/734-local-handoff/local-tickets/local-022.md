# 本地票 local-022：fund_div 请求字段补 net_ex_date/base_unit（身份塌缩类）

> 2026-11-17 归整：依据票内已交付记录纠正滞后的验收勾选，未重新运行产品验证；历史测试结果不代表本轮 HEAD 的新验收。

状态：已实施（2026-11-15，分支 local-021-022-etf-dividend-fields）｜来源：local-013 接口横向审计 GAP-risky（2026-11-14，docs/data/tushare-interface-field-audit-2026-11-14.md）｜优先级：中

## 实施与实测裁定（2026-11-15）

- **doc_id=120 复核**：16 字段全部默认显示（Y），本例属「未请求」非「隐藏」——与 dividend 的默认隐藏列案不同型。`net_ex_date`=净值除权日；`base_unit`=基准基金份额，官方口径**万份**。
- **7 只分红 ETF 实测**（159547.SZ + 池内 510050/510180/510300/510500/159901/159902，代理 2026-11-15）：**#1942 行对已消失**——每事件单行，net_ex_date/base_unit 直接有值或 NULL（159547.SZ 2026 年两事件 net_ex_date NULL；510180/510500 现行事件 base_unit NULL）。有值时 net_ex_date 与 ex_date 同日。
- **折叠语义裁定**：现行单行形态下无折叠需求；adapter 内加确定性保险——同事件行对（仅 net_ex_date/base_unit 异）回归时按「两列非空优先」排序去重，不把选择权交给写侧 KEEP_FIRST 的到达序（测试 `test_fund_dividend_collapsed_pair_keeps_valued_row` 钉住）。
- **schema 随动**：ETF_DIVIDEND_MAPPING 输出 +`net_ex_date`(Date)/`base_unit`(Float64)；DIVIDEND_SPEC 同步（可空，股票行恒 NULL）；schema.sql DDL +2 列；真实根 `ALTER TABLE dividend ADD COLUMN` 已执行并过影子库规范化等价校验。
- **真实根重采**：13 成员池 force 重采 13/13 SUCCESS，新列全池落地（NULL 形态与源端一致：510180 两行 net_ex NULL+六行 base_unit NULL、510500 两行 base_unit NULL）。
- **连带根因修**（本票发现）：`_write_fundamental` SQLite 分支丢弃 `on_duplicate`，force 的 KEEP_LAST 静默退化为冲突忽略——存量行新列/值修永不落地，也违反「无 conflict_columns 的表 KEEP_LAST 须响亮失败」的写入器契约。已贯通五张 fundamental 表 save_* 签名；DIVIDEND_SPEC 声明 `conflict_columns`=表主键。其余四表未声明冲突目标：force→KEEP_LAST 现按契约响亮失败（此前为静默 KEEP_FIRST），若未来财务表需 force 值修再按表裁决。NULL ex_dividend_date 预案行不命中冲突子句（SQLite NULL 互异），走插入路径与既有基线一致（writer 级测试钉住 KEEP_LAST/KEEP_FIRST 两态）。
- **DQ 层处置**（Spec 轴问询）：无需扩展——net_ex_date/base_unit 是可空记录型事实列，无消费方即无值域校验对象；现有 announcement-DQ 键（knowledge_date/div_proc 族）不含新列。若未来消费方出现（如按净值除权日对账）再立 DQ。
- **对抗轴记录（2026-11-15，F3 已修）**：行对保险初版仅按两列 null 标志排序——双有值修订对（net_ex_date 9/18 vs 9/17、base_unit 双 null）按到达序平局胜出，同数据不同序产生不同载荷。修复：排序键改两列值降序 nulls_last（回归测试 `test_fund_dividend_valued_pair_dedup_is_order_independent` 双序断言恒等）。对抗轴同时探明干净：mapping/spec/schema.sql 三层列集对齐、empty 帧类型化 schema 构造覆盖新列。
- **运行证据工件**：`docs/evidence/research-2014-766-768/etf-dividend-reharvest-2026-11-15.json`（三段运行：统一起点首跑/按上市日重试/force 全池）。

## What to build

`fetch_etf_dividend`（etf.py）请求 `ts_code,ann_date,imp_anndate,div_proc,record_date,ex_date,pay_date,div_cash`。社区案 [waditu/tushare#1942](https://github.com/waditu/tushare/issues/1942)（2026-10 开放无回复）：fund_div 同一分红事件返回两行，**仅 base_unit/net_ex_date 两列不同**（一行空一行有值）——两列均不在我们的请求集，行对在我们字段集上塌缩为完全重复。当前 div_cash 等值相同、写侧 KEEP_FIRST 折叠无值损；源若让行对的 div_cash 分歧则静默取先见者（无标记列可判版本）。与 dividend end_date 案同族（隐藏身份差异→误判冗余）。

修复：fields 补 `net_ex_date`（必）与 `base_unit`（可选，记录用）；ETF_DIVIDEND_MAPPING/_ETF 列集扩展与下游 schema 随动；同键行去留语义（保留有值行/独立成行）依补字段后的实测形态裁定并留档。重采真实根 etf_dividend 声明留存（沿 #767 补证路径）。

## Acceptance criteria

- [x] 官方文档 doc_id=120 全字段表对照复核（16 列全 Y，无默认隐藏列——与 dividend 不同，本例是「未请求」而非「隐藏」）。
- [x] 实测至少 5 只分红 ETF 的行对形态（含 #1942 的 159547.SZ）后裁定折叠语义并写测试。
- [x] fields/mapping/schema 扩展，DQ 复核后维持现规则（可空事实列、无新增消费者）；真实根重采验证完成。
