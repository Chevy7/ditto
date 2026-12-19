# local-216 · Stage S5：个人实盘决策信任闭环（分层数据可信度胶囊、`Manual`/`Paper` 派息与卖出红利税闭环、TWR+XIRR 双收益与 7 项资金守恒、`09:20` 竞价复核、整手诊断与重算信号 Diff）

- 本地 ID：`local-216`
- 状态：`ready-for-agent`
- 标签：`ready-for-agent`
- 负责人：未认领
- 父票：无（全量收口总纲 **Stage S5**：数据湖治理 [local-212](local-212.md)/[local-217](local-217.md)、架构契约净化 [local-218](local-218.md)/[local-219](local-219.md) 与 V15/多资产终局 [local-202](local-202.md)..[local-204](local-204.md) 收官后的个人实盘决策信任闭环终局票，见 [总纲蓝图](../../plans/2026-12-17-ditto-v15-craft-and-sota-final-closure-roadmap.md)）
- 权威规范：[全栈命名、Schema、API 与深模块规范](../../architecture/naming-schema-and-api-standards.md) · [数据平台权威手册 v3.1](../../../packages/data/docs/data-manual.md)
- 关联：[local-212](local-212.md) · [local-217](local-217.md) · [local-218](local-218.md) · [local-219](local-219.md) · [local-202](local-202.md) · [local-203](local-203.md) · [local-204](local-204.md) · `local-206`（并入 B2） · [ADR 0021](../../adr/0021-lean-two-tier-data-lake-and-quant-platform-simplification.md) · [ADR 0024](../../adr/0024-five-domain-storage-layout-three-sqlite-and-metadata-retirement.md)
- Blocked by：[local-203](local-203.md)、[local-204](local-204.md)
- 创建：2026-12-19 · 更新：2026-12-19
- GitHub 同步：无

## 背景与目标

Ditto 严守不连接券商自动下单的本地优先工作站定位。在 [local-212](local-212.md)（`local-213..215`）与 [local-217](local-217.md) 把底层数据湖正确性、调度可用性与表契约夯实后，围绕个人投资者每晚 `20:30` 审阅次日计划、早盘 `09:20` 券商挂单前复核及日常手工交割对账的真实工作流，补齐 5 项高投产比、零重型基建膨胀的产品信任闭环能力。

---

## 详细技术设计规格

### D1 · 决策面“分层数据可信度与溯源胶囊”（`/today` & `/signals`）

1. **数据源权威三层分级（`SourceAuthorityTier`）**：
   - `"statutory_exchange"`（交易所/中登/上市公司法定披露：日线、复权、涨跌停、两融、财报、分红、股东增减持、ETF 份额/净值）；
   - `"official_macro"`（央行/统计局/中债/美联储 ALFRED 官方序列，单独透传顺延天数 `carry_forward_days`）；
   - `"vendor_modeled"`（供应商私有模型估算：`eq_moneyflow_daily` 分档资金流与 `eq_chip_dist_daily` 三角衰减筹码分布）。
2. **契约与展示**：在 `EodSignalPackage` 与次日计划响应 DTO 增加 `data_lineage_summary`（含 `aligned_business_date`、`lake_generation_id`、`degraded_datasets`、`macro_carry_forward_days` 及当前策略实际引用的 `authority_tiers`），前端顶栏胶囊精准呈现“法定源齐备 / 含供应商估算因子 / 某辅助表 L3 降级”，取代笼统的 `29/29 完备`。

### D2 · `Manual` / `Paper` 账本“派息送转入账 + 卖出日 FIFO 差别化红利税清算”与 Portfolio Performance 式双收益/7 项资金守恒闭环

1. **法规与税务精确口径（`财税〔2012〕85号`、`财税〔2015〕101号`，消费 `corp_dividend_events` 规范列）**：
   - **派发日（阶段一）**：A 股上市公司派息（`cash_div_per_share_pretax`）、送红股（`bonus_share_ratio`）、转增股本（`transfer_share_ratio`）及场内公募 ETF 分红（`etf_dividend_events.cash_div_per_unit`）在除权/派息当日**暂不扣缴个人所得税**（100% 税前全额派现与新增股数入账）；
   - **股票卖出转让日（阶段二，中登按先进先出 FIFO 核算补税）**：
     - 持股期限 $T_{\text{hold}}$（自取得日起至转让交割日）：$T_{\text{hold}} \le 1\text{ 个月}$ 税率 **$20\%$**；$1\text{ 个月} < T_{\text{hold}} \le 1\text{ 年}$ 税率 **$10\%$**；$T_{\text{hold}} > 1\text{ 年}$ **免税（$0\%$）**；
     - **应税基数边界**：仅包含该卖出批次持有期间获派的**现金股利** + 以未分配利润/盈余公积派发的**送红股（`bonus_share_ratio`，按每股 1.00 元面值计税）**；股份发行溢价形成的**资本公积转增股本（`transfer_share_ratio`）**及**场内公募 ETF 基金分红**严格**免征个人所得税（税基为 0）**。
2. **复用 `ditto_portfolio.PositionLot` 批次账本重放与双收益/7 项资金守恒（对标 Beancount & Portfolio Performance）**：
   - 直接复用 [local-204](local-204.md) 建立的 `PositionLot` 内存重放模型（送转新增股份的 `acquired_date` 严格继承母批次取得日并自动摊薄单位成本与累计应税分红额）；
   - **阶段一 & 二工作流**：除权/派息日在 `/` 与 `/portfolio/accounts` 生成待确认 `CASH_DIVIDEND` / `STOCK_DISTRIBUTION` 卡片（`Manual` 一键确认追加账本事件，`Paper` 自动记账）；卖出命中 $< 1\text{ 年}$ 应税批次时自动生成 `DIVIDEND_TAX_WITHHOLDING` 待确认扣税项（`Paper` 自动扣现）；
   - **TWR + MWR（XIRR）双收益指标与 7 项资金守恒恒等式**：在 `/portfolio/accounts` 顶栏与 `/portfolio/review` 资金核对条并列输出 **时间加权收益率 `twr_rate`（剔除入金择时评价策略/交易水平）** 与 **资金加权内部收益率 `mwr_xirr_rate`（反映个人真实投入资金回报）**，并硬断言闭合 **7 项净值守恒等式**：
     $$\text{期末净值} = \text{期初净值} + \text{外部净入金} + \text{已实现价差损益} + \Delta\text{未实现浮盈亏} + \text{税前现金分红} - \text{红利税与预扣税} - \text{交易佣金与印花税}$$
3. **根治 `Paper` 公司行为账本记账与策略回撤精确重放（并入 `local-206` B2）**：
   - `Paper` 自动跟跑引擎在除权除息/份额拆合日自动写入 `CASH_DIVIDEND` 与 `STOCK_DISTRIBUTION`（含送红股、转增股本与 ETF 拆合 `SPLIT`/`MERGE`）账本事件，使 `workstation.sqlite` 账本持仓股数与现金全周期保持真实除权后口径；
   - 同步将 `wave2_signal_automation.py` 的 `_compute_strategy_drawdown` 与 `_load_daily_closes_by_date` 从“锚定扫描末日复权价近似（高现金占比账户在峰值早于最近一次除权时回撤读数偏小）”切回**未复权真实收盘价 + 完整账本事件流重放**，彻底消除公司行为前后的回撤估值缩放偏差。

### D3 · `09:20–09:25` 盘前集合竞价与隔夜排雷最后一公里复核

- 新增无状态按需服务 `PreOpenPlanCheckService`：融合 `08:45` Wave 4 最新入湖信息（昨晚 `20:15` 后披露并于今晨 `PRE_OPEN(D)` 新可见的财报/减持/非标审计公告、昨日真实 ETF 净值溢价率、隔夜美股/汇率跳变）与 `eltdx` `09:20`（不可撤单阶段开启后）实时竞价快照：
  - **拟买单预警**：竞价涨幅逼近涨停（距 `up_limit` $\le 0.5\%$，排板难成交或炸板风险）、ETF 隔夜溢价率越界、或隔夜新增排雷命中；
  - **持仓单预警**：竞价虚拟匹配价跳空跌破持仓 `1R` 结构止损价或触及跌停。

### D4 · 个人账户真实资金规模下的整手离散化可买性诊断

- 在策略 `Draft -> Active` 晋升预检与次日计划权重转股数器中，传入目标 `Manual` / `Paper` 账户真实净值 $E$，直接调用 [local-218](local-218.md) `ditto_kernel.InstrumentMicrostructure` + `round_order_quantity`（主板/创业板/ETF `100+100`、科创板 `200+1`、北交所 `100+1`、可转债 `10+10`）模拟目标权重离散化；
  - 输出三项定量指标：**单手超上限排除标的数**（$1\text{ lot} \times P > w_{\max} \cdot E$）、**L1 权重截断跟踪误差**（$\frac{1}{2}\sum |w_i^{\text{target}} - w_i^{\text{realized}}|$）与**闲置现金拖累率**；当截断误差 `> 15%` 时给出显式缩减持仓只数 $K$ 或切换 ETF 替代提示。

### D5 · 数据治理/重述后的“Active 策略影响一键对比（原样复现 vs 修正重算）”

- 对比 `workstation.sqlite` 中已持久化的 `Active` 策略最新一期 `EodSignalPackageV3`（绑定旧 `lake_generation_id`）与在当前最新 `lake_generation_id` 下同 `QueryClock` 无副作用重算的目标篮子：输出新增入选标的、剔除标的、保留标的权重变化 `|\Delta w| > 1\%` 及触发变化的具体重述/修复表名。

---

## 细化执行任务与验证门禁

- [ ] **T1 · 分层数据可信度胶囊**：在信号包与次日计划 DTO 增补 `SourceAuthorityTier` 溯源摘要，走 `ditto-contract-pipeline` 更新前端 `/today` 与 `/signals` 顶栏胶囊。
- [ ] **T2 · 双阶段派息、`财税〔2015〕101号` FIFO 红利税、TWR+XIRR 双收益/7 项资金守恒与 `Paper` 原始价回撤重放（含 `local-206` B2）**：基于 `PositionLot` 实现应税（`cash_div_per_share_pretax` + `bonus_share_ratio`）与免税（`transfer_share_ratio` / 公募 ETF）核算、除权日待确认入账卡（`Paper` 自动写公司行为事件）、卖出日红利税补扣确认流、账户/复盘页 `twr_rate` + `mwr_xirr_rate` 与 7 项资金守恒核对式，并将 `wave2_signal_automation.py` `_compute_strategy_drawdown` 切回未复权收盘价 + 账本重放精确回撤。
- [ ] **T3 · `09:20` 竞价与隔夜公告复核面板**：封装 `PreOpenPlanCheckService`（消费 Wave 4 `PRE_OPEN(D)` 新增公告 + `eltdx` 快照）并在 `/today` 次日计划卡片渲染盘前复核徽章。
- [ ] **T4 · 整手离散化诊断与 Active 策略代际重算 Diff**：接入晋升检查整手误差报告（覆盖 `100` 股与科创板 `200+1` 股规则）及 `/signals` 代际重算 Diff 抽屉。

- **必过门禁**：FIFO 红利税三档期限（$\le 1\text{m}$ $20\%$、$1\text{m}..1\text{y}$ $10\%$、$>1\text{y}$ $0\%$）及转增/ETF 免税单测、7 项净值守恒与 TWR/XIRR 对账属性测试、`Paper` 10 送 10 + 高现金仓位除权前后精确回撤重放单测（`local-206` B2）、`@pytest.mark.pit`、`task check-contract`、`task verify-push -- --full` 全绿。
