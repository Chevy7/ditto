# local-216 · 个人实盘决策信任闭环：分层数据可信度胶囊、`Manual` 派息与卖出红利税闭环、`09:20` 竞价复核、整手诊断与修正重算信号 Diff

- 本地 ID：`local-216`
- 状态：`backlog`
- 标签：`backlog`
- 负责人：未认领
- 父票：无（[local-212](local-212.md) 数据湖治理与 [local-217](local-217.md) 规范化收官后的个人工作台实盘决策闭环增强票）
- 权威规范：[数据平台权威手册 v3.0](../../../../packages/data/docs/data-manual.md)
- 关联：[local-212](local-212.md) · [local-217](local-217.md) · [local-202](local-202.md) · [local-204](local-204.md) · [ADR 0021](../../../adr/0021-lean-two-tier-data-lake-and-quant-platform-simplification.md) · [ADR 0024](../../../adr/0024-five-domain-storage-layout-three-sqlite-and-metadata-retirement.md)
- Blocked by：[local-215](local-215.md)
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
2. **契约与展示**：在 `EodSignalPackageV3` 与次日计划响应 DTO 增加 `data_lineage_summary`（含 `aligned_business_date`、`lake_generation_id`、`degraded_datasets`、`macro_carry_forward_days` 及当前策略实际引用的 `authority_tiers`），前端顶栏胶囊精准呈现“法定源齐备 / 含供应商估算因子 / 某辅助表 L3 降级”，取代笼统的 `27/27 完备`。

### D2 · `Manual` / `Paper` 账本“派息送转入账 + 卖出日 FIFO 差别化红利税清算”双阶段闭环（`财税〔2015〕101号`）

1. **法规与税务精确口径（`财税〔2012〕85号`、`财税〔2015〕101号`）**：
   - **派发日（阶段一）**：A 股上市公司派息、送红股、转增股本及场内公募 ETF 分红在除权/派息当日**暂不扣缴个人所得税**（100% 税前全额派现与新增股数入账）；
   - **股票卖出转让日（阶段二，中登按先进先出 FIFO 核算补税）**：
     - 持股期限 $T_{\text{hold}}$（自取得日起至转让交割日）：$T_{\text{hold}} \le 1\text{ 个月}$ 税率 **$20\%$**；$1\text{ 个月} < T_{\text{hold}} \le 1\text{ 年}$ 税率 **$10\%$**；$T_{\text{hold}} > 1\text{ 年}$ **免税（$0\%$）**；
     - **应税基数边界**：仅包含该卖出批次持有期间获派的**现金股利** + 以未分配利润/盈余公积派发的**送红股（`stk_bo_rate`，按每股 1.00 元面值计税）**；股份发行溢价形成的**资本公积转增股本（`stk_co_rate`）**及**场内公募 ETF 基金分红（`etf_dividend_events`）**严格**免征个人所得税（税基为 0）**。
2. **事件溯源账本批次模型（遵循 `workstation.sqlite` 追加只写不变量）**：
   - 重放持仓事件流时维护内存 `FifoTaxLot(lot_id, instrument_id, acquired_date, qty, cum_taxable_div_cny_per_share)`（送转新增股份的 `acquired_date` 严格继承原母批次取得日）；
   - **阶段一**：除权/派息日在 `/today` 与账户页生成待确认 `CASH_DIVIDEND` / `STOCK_DISTRIBUTION` 卡片（`Manual` 一键确认追加账本事件，`Paper` 自动记账）；
   - **阶段二**：当 `Manual` 用户录入/导入股票卖出成交且 FIFO 匹配批次在持有期 $< 1\text{ 年}$ 内曾获应税分红送股时，自动弹出预估中登次日补扣 `DIVIDEND_TAX_WITHHOLDING` 待确认项（`Paper` 自动入账扣现），确保手工账本现金余额与四腿执行 Alpha（$\Delta_{\text{Override\&Exit}}$）精确对平。

### D3 · `09:20–09:25` 盘前集合竞价与隔夜排雷最后一公里复核

- 新增无状态按需服务 `PreOpenPlanCheckService`：融合 `08:45` Wave 4 最新入湖信息（昨晚 `20:15` 后披露并于今晨 `PRE_OPEN(D)` 新可见的财报/减持/非标审计公告、昨日真实 ETF 净值溢价率、隔夜美股/汇率跳变）与 `eltdx` `09:20`（不可撤单阶段开启后）实时竞价快照：
  - **拟买单预警**：竞价涨幅逼近涨停（距 `up_limit` $\le 0.5\%$，排板难成交或炸板风险）、ETF 隔夜溢价率越界、或隔夜新增排雷命中；
  - **持仓单预警**：竞价虚拟匹配价跳空跌破持仓 `1R` 结构止损价或触及跌停。

### D4 · 个人账户真实资金规模下的整手离散化可买性诊断

- 在策略 `Draft -> Active` 晋升预检与次日计划权重转股数器中，传入目标 `Manual` / `Paper` 账户真实净值 $E$：
  - 按板块真实最小申报单位（主板/创业板/北交所/ETF `100` 股整手；科创板 `688`/`689` `200` 股起 + `1` 股递增）模拟目标权重离散化；
  - 输出三项定量指标：**单手超上限排除标的数**（$1\text{ lot} \times P > w_{\max} \cdot E$）、**L1 权重截断跟踪误差**（$\frac{1}{2}\sum |w_i^{\text{target}} - w_i^{\text{realized}}|$）与**闲置现金拖累率**；当截断误差 `> 15%` 时给出显式缩减持仓只数 $K$ 或切换 ETF 替代提示。

### D5 · 数据治理/重述后的“Active 策略影响一键对比（原样复现 vs 修正重算）”

- 对比 `workstation.sqlite` 中已持久化的 `Active` 策略最新一期 `EodSignalPackageV3`（绑定旧 `lake_generation_id`）与在当前最新 `lake_generation_id` 下同 `QueryClock` 无副作用重算的目标篮子：输出新增入选标的、剔除标的、保留标的权重变化 `|\Delta w| > 1\%` 及触发变化的具体重述/修复表名。

---

## 细化执行任务与验证门禁

- [ ] **T1 · 分层数据可信度胶囊**：在信号包与次日计划 DTO 增补 `SourceAuthorityTier` 溯源摘要，走 `ditto-contract-pipeline` 更新前端 `/today` 与 `/signals` 顶栏胶囊。
- [ ] **T2 · 双阶段派息与 `财税〔2015〕101号` FIFO 红利税闭环**：实现账本重放 `FifoTaxLot`（严格区分 `cash_div` + `stk_bo_rate` 应税与 `stk_co_rate` / 公募 ETF 免税）、除权日待确认入账卡与卖出日红利税补扣确认流（若新增账本事件枚举，遵循 `workstation.sqlite` `PRAGMA user_version` 顺序迁移）。
- [ ] **T3 · `09:20` 竞价与隔夜公告复核面板**：封装 `PreOpenPlanCheckService`（消费 Wave 4 `PRE_OPEN(D)` 新增公告 + `eltdx` 快照）并在 `/today` 次日计划卡片渲染盘前复核徽章。
- [ ] **T4 · 整手离散化诊断与 Active 策略代际重算 Diff**：接入晋升检查整手误差报告（覆盖 `100` 股与科创板 `200+1` 股规则）及 `/signals` 代际重算 Diff 抽屉。

- **必过门禁**：FIFO 红利税三档期限（$\le 1\text{m}$ $20\%$、$1\text{m}..1\text{y}$ $10\%$、$>1\text{y}$ $0\%$）及转增/ETF 免税守恒单测、`@pytest.mark.pit`、`task check-contract`、`task verify-push` 全绿。
