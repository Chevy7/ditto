# 本地票 local-001：深市基金登记日==除息日语义

状态：**已完成关闭**（2026-11-17 根据本票三项历史验收及合并 `80e23428e` 纠正）｜来源：批 E #767/#768 真实运行阻断｜原优先级：高

本票同日语义阻断已解除，不代表 #767/#768 全窗研究通过。既有会计语义由 [local-050](local-050.md) 的 ETF 回归继续保护；本轮未重跑产品验证。

## 裁决（2026-11-13）

**选定**：引擎支持同日语义（选项 a）。深市基金 record==ex 是真实口径，引擎改不变量支持；数据侧忽略会永久阻断 #767/#768。记账时点按深市规则（同日现金/份额同步变动）落测试。

## What to build

引擎公司行动不变量当前要求登记日 record < 除息日 ex；深市基金真实口径存在登记日==除息日（实例：159902.SZ 2014-03-13），该日数据被引擎拒绝。支持 record==ex 的同日语义。

## Acceptance criteria

- [x] 引擎接受 record==ex 并按裁决记账；既有 record<ex 不变量测试全部不回归。
  （portfolio+backtest 1358 例全绿+application process 3236 例全绿+`task type -- --tests` 0 错；
  不变量放宽限 `asset_class=="etf"`，stock 同日与 record>ex 均维持拒绝并有测试钉住）
- [x] #767/#768 真实运行解除阻断（原诚实阻断留证见 docs/evidence/research-2014-766-768/）。
  （2026-11-13 沿原配置重提：#767=806e1854…、#768=9f304c6c…，`freeze_cash_dividends` 全段
  通过=159902.SZ 行已接受；失败推进到下一独立存量缺口 local-012，见 real-runs.json
  blockers.config_declaration_lifecycle_evidence）
- [x] 含 159902.SZ 2014-03-13 真实源数据的回归测试。
  （真实源行提取自 data/provider_payloads/tushare/etf_dividend/6ea8dd12….parquet：
  record=ex=2014-03-13、pay=2014-03-17、gross=0.02、knowledge/implementation=2014-03-06；
  会计层测试携带完整 159902.SZ 真实身份，冻结层测试携带真实日期/金额）

## 实施记录（2026-11-13）

- `Distribution` 不变量：`announcement < record`，`record < ex` 或（`record == ex` 且 etf）。
- `DividendBook.settle`：record==ex 当日从前收盘 lot（=开盘持仓，剔除当日新得 lot 保证任意
  调用序下恒等）冻结权利并同日 accrue——同日现金权利与除息同会话落账。
- `DividendBook.close`：`_record_day_rights` 单一权威实现防重复冻结；record==ex 缺权利时以
  开盘 lot 回退；跳日守卫识别 settle 已冻结的权利（不误报 missing record-day holdings）。
- 语义测试：登记日买入不享有、卖出享有（权利数量=开盘持仓，净卖出只减 remaining 不减
  支付）；NAV 同日连续（除息减值恰被应收权利对冲）；checkpoint 恢复不双付。
- 三轴 review：Standards/Spec 两轴各 1 项修毕（谓词收敛/测试诚实化）；correctness 轴 1 项
  低危发现修毕（反序调用 close→settle 时 settle 基准剔除当日 lot，附回归测试）。
- 沿袭记录：放行按 asset_class=="etf" 而非交易所（Distribution 无交易所域）；沪市 ETF 若
  出现 record==ex 源行同样按同日语义记账，视为对该行数据的诚实记账而非放行钥匙。
