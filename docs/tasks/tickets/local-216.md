# local-216 · Stage S5：个人实盘决策信任闭环（AST 同源分层数据可信度胶囊、`Manual`/`Paper` 双阶段派息与 `财税〔2015〕101号` FIFO 红利税、TWR+XIRR 双收益与 7 项资金守恒、`09:20` 竞价与隔夜增量复核、整手可买性诊断及策略代际重算 Diff）

- 本地 ID：`local-216`
- 状态：`ready-for-agent`
- 标签：`ready-for-agent`
- 负责人：未认领
- 父票：无（Pre-`v0.1.0` 全量收口总纲 **Stage S5** 终局收官票，见 [总纲蓝图](../../plans/2026-12-17-ditto-v15-craft-and-sota-final-closure-roadmap.md)）
- 权威规范：[全栈命名、Schema、API 与深模块规范](../../architecture/naming-schema-and-api-standards.md) · [数据平台权威手册](../../../packages/data/docs/data-manual.md) · [PIT 安全契约](../../../.agents/skills/ditto-pit-safety/references/pit-contract.md)
- 关联：`local-202`（已核销） · `local-203`（已核销） · `local-204`（已核销，Stage S4 39 表多资产、`StrategyDecisionCore`、真联合资金池 Track 2 与 `PositionLot` 批次账） · `local-206`（并入 `B2`） · `local-217`（已核销） · `local-218`（已核销） · `local-219`（已核销） · `local-221`（已核销，Phase G5 34 表分品类三层正交解耦、`AlignedLakeReader` 双时钟与 64 单数 `STRICT` SQLite 表） · `local-222`（已核销，Phase G6 `C0–C3` 分级、`authority_tier`、`data_provenance` 与 `extract_strategy_ast_datasets` 单策略依赖解析） · `local-223`（已核销，Phase G7 可观测性纯化与受控开放 `scipy` 科学计算底座） · `local-224`（已核销，跨市场多品类 37 表与实时六组看板） · [local-225](local-225.md)（紧随本票之后的 Pre-`v0.1.0` 工程封板硬化：去 `orjson`、DSR 同事务幂等、前端开市日历与跨日缓存、`FULL` 耐久与 Mac 切版） · [ADR 0020](../../adr/0020-point-in-time-by-business-time-only.md) · [ADR 0021](../../adr/0021-lean-two-tier-data-lake-and-quant-platform-simplification.md) · [ADR 0024](../../adr/0024-five-domain-storage-layout-three-sqlite-and-metadata-retirement.md)
- Blocked by：无（前置 `local-204` 及 `local-202`/`203`/`221`..`224` 均已核销，当前唯一无阻塞研发 Frontier；收官后解锁终局工程封板硬化票 [local-225](local-225.md) 并签发 `v0.1.0` Tag）
- 创建：2026-12-19 · 更新：2026-12-23
- GitHub 同步：无

---

## Problem Statement

Ditto 严守“不连接券商自动下单”的本地优先个人全栈量化工作站定位。在 `local-221`–`local-224`（34→37 表分品类正交存储、`AlignedLakeReader` 时间拓扑、摄取自愈、`C0–C3` 分级、AST 信号门与跨市场六组实时看板）和 `local-204`（39 表多资产、`StrategyDecisionCore` 与 `PositionLot` 批次账）夯实底层平台后，围绕个人投资者**每晚 `20:30` 审阅次日信号、早盘 `09:20` 券商挂单前最后一公里复核、以及日常分红扣税与手工交割对账**的真实实盘工作流，还剩 5 项决定“敢不敢拿真金白银跟单”的信任闭环缺口：

1. **决策面缺乏按策略真实依赖裁剪的溯源可信度呈现**：`local-222` `G6C` 在运维面（`/system`）建立了 39 表五维 SLO、应急源血统 `data_provenance` 与 `authority_tier`，但每日交易高频页（`/` 今日驾驶舱与 `/portfolio/signals` 次日信号）顶栏仍停留于笼统的全湖计数，未向决策者直观呈现“**当前这套策略实际引用的 $M$ 张表**是否全部来自交易所法定披露、是否混入供应商估算模型列、宏观指标顺延了几天、或当日是否启用了 `eltdx`/`fuyao` 应急行情源”。
2. **`Manual` / `Paper` 账本缺少 A 股“派息全额入账 + 卖出日 FIFO 差别化红利税补扣”、TWR+XIRR 双收益对照及 `Paper` 原始价精确回撤重放（`local-206` B2）**：
   - A 股真实制度并非派息日扣税，而是派息/送转当日 100% 税前入账、股票卖出交割时由中登按 FIFO 持股期限（$\le 1\text{ 个月}$ `20%`、$1\text{ 个月}..1\text{ 年}$ `10%`、$>1\text{ 年}$ 免税）差别化补扣个税，且资本公积转增、公募 ETF 分红与债转股新股起算日各有严格法定边界；
   - 账户与复盘工作台尚缺剔除出入金择时的 **时间加权收益率 `twr_rate`** 与反映真实资金回报的 **内部收益率 `mwr_xirr_rate`** 双轨并列及 **7 项资金守恒等式**硬核验；
   - `wave2_signal_automation.py` 的策略回撤扫描仍采用“锚定末日复权价近似”（高现金仓位账户在净值峰值早于最近一次除权时回撤读数偏小，`local-206` B2）。
3. **早盘 `09:20–09:25` 挂单前缺少“隔夜 Wave 4 增量排雷 + 实时不可撤竞价快照”一键复核**：昨晚 `20:20` 生成次日信号包后，晚间 `20:30` 至次晨 `08:45` Wave 4 可能新入湖晚间迟发业绩暴雷/减持公告、最新 `etf_nav_daily` 真实净值及外盘异动，且 `09:20` 集合竞价可能跳空逼近涨停或跌破持仓 `1R` 止损线，目前需人工跨多页拼凑核对。
4. **策略晋升与次日计划缺少针对个人真实资金规模 $E$ 的整手离散化可买性诊断**：在小资金账户（如 10 万～30 万元）运行 20～30 只持仓策略或含高价科创板（`200+1` 股）标的时，整手截断会产生显著跟踪误差与闲置现金拖累，目前在 `Draft -> Active` 晋升时无定量预警。
5. **数据湖修订/补洞后缺少“Active 策略原信号快照 vs 最新代际重算”无副作用一键 Diff**：当上游财报重述或 `ditto data heal-holes` 修复某张表后，用户无法在 `/portfolio/signals` 一键看清昨晚已落盘的 `eod_signal_package` 若在最新 `lake_generation` 下同 `QueryClock` 重算会发生哪些标的进出与权重变化，以及究竟是该策略引用的哪张表触发了变化。

---

## Solution

零新增第三方生产依赖、零 SQLite `user_version` 重建迁移，深度复用 `local-221` 双时钟 `AlignedLakeReader`、`local-222` `extract_strategy_ast_datasets` / `authority_tier` / `data_provenance` 以及 `local-204` `PositionLot` / `StrategyDecisionCore`，按 **3 个正交原子 PR 批次（`S5A → S5B → S5C`）** 完成个人实盘信任终局收口并签发 `v0.1.0`：

1. **批次 `S5A`（`D1` + `D5`：AST 同源分层数据可信度胶囊与 Active 策略代际重算 Diff）**：打通策略级数据血统摘要 DTO 与 `/`、`/portfolio/signals` 顶栏可信度胶囊，并落地严格限定在策略 AST 依赖域内的无副作用代际重算 Diff 抽屉。
2. **批次 `S5B`（`D2`：双阶段派息、`财税〔2015〕101号` FIFO 红利税、TWR+XIRR 双收益/7 项资金守恒与 `Paper` 原始价回撤重放 [`local-206` B2]）**：基于 `PositionLot` 与 `wave1` 分红事件表闭合股票/ETF/转债转股税务与派息记账、双收益指标、7 项净值守恒断言及 `wave2_signal_automation.py` 未复权收盘价 + 完整账本重放精确回撤。
3. **批次 `S5C`（`D3` + `D4`：`09:20` 竞价与 Wave 4 隔夜增量复核、真实净值整手离散化诊断与业务信任闭环收官）**：落地 `PreOpenPlanCheckService`（对比 `PRE_OPEN(D)` 与昨晚信号快照 `POST_CLOSE(D-1)` 增量 + `09:20` 竞价快照，并对 Wave 4 未完结状态显式防假绿灯）、账户净值整手误差诊断，解锁终局工程封板硬化票 [local-225](local-225.md)。

---

## Implementation Decisions（详细技术规格）

### D1 · 基于 `G6C` AST 同源依赖集的决策面“分层数据可信度与溯源胶囊”（`S5A`）

1. **单一权威元数据复用（零重复枚举）**：
   - 直接读取 `local-221` / `local-222` 在 `LakeDatasetSpec` 上固化的 `authority_tier: Literal["statutory_exchange", "official_macro", "vendor_modeled"]`、`criticality_tier`（`C0..C3`）及 `lake_catalog` 水位中的 `source`（`data_provenance`：`"tushare" | "eltdx_emergency" | "fuyao_fallback"`）；
   - 调用 `local-222 G6C` 的 **`extract_strategy_ast_datasets(spec)`** 获取当前策略真实引用的物理数据集集合 $\text{Req}(S_k)$（而非扫描全湖无关表）。
2. **契约与前端展示（走 `ditto-contract-pipeline`）**：
   - 在 `EodSignalPackage`（对应 `workstation v7` 单数表 `eod_signal_package`）与次日计划响应 DTO 增加向后兼容结构 `data_lineage_summary`：
     - `aligned_business_date: date`、`max_lake_generation_id: int`、`referenced_dataset_count: int`；
     - `authority_tiers: list[SourceAuthorityTier]`（当前策略实际触达的权威层级）；
     - `emergency_provenance_datasets: list[str]`（是否存在应急行情源兜底表）；
     - `degraded_datasets: list[str]`（是否存在 `C2/C3` `L3` 降级表）；
     - `macro_carry_forward_days: int | None`（当引用 `official_macro` 表时的最大顺延自然日数）；
   - 前端 `/` 与 `/portfolio/signals` 顶栏胶囊精准呈现策略级人话状态（如 `法定源齐备 (6/6)`、`含估算筹码/资金流因子`、`应急行情源 (eltdx)` 或 `辅助表 L3 降级`），彻底淘汰写死的 `29/29 完备`。

### D2 · `Manual` / `Paper` 双阶段派息、`财税〔2015〕101号` FIFO 红利税、TWR+XIRR 与 7 项资金守恒及 `Paper` 原始价回撤重放（`S5B`）

1. **法规与多资产税务精确口径（`财税〔2012〕85号`、`财税〔2015〕101号`）**：
   - 通过 `local-221` `AlignedLakeReader.query_active_events` 读取 `wave1` 的 `corp_dividend_events` 与 `etf_dividend_events`（严格过滤 `~is_cancelled` 且最新有效版本 `stage == '实施'`），经 `ReferenceStore` 内存缓存拼装 `(instrument_id, ticker)` 双锚点；
   - **阶段一（除权/派息日）**：A 股派息（`cash_div_per_share_pretax`）、送红股（`bonus_share_ratio`）、资本公积转增（`transfer_share_ratio`）及场内公募 ETF 分红（`cash_div_per_unit`）当日 **100% 税前全额入账**（暂不扣缴个税）；送转新增股份并入母 `PositionLot`（严格继承母批次原始 `acquired_date`，按比例摊薄每股成本与每股累计应税股息 `cum_taxable_div_per_share`）；
   - **阶段二（A 股股票卖出转让交割日，中登 FIFO 核算补税）**：
     - 持股期限 $T_{\text{hold}}$（按自然月/年对日口径自批次 `acquired_date` 至卖出交割日）：$T_{\text{hold}} \le 1\text{ 个月}$ 税率 **`0.20`**；$1\text{ 个月} < T_{\text{hold}} \le 1\text{ 年}$ 税率 **`0.10`**；$T_{\text{hold}} > 1\text{ 年}$ **免税（`0.0`）**；
     - **应税基数铁律**：仅含该 FIFO 卖出批次持有期内获派的 **现金股利** + **送红股（`bonus_share_ratio`，按每股 `1.00` 元法定面值计入税基）**；股份发行溢价形成的 **资本公积转增（`transfer_share_ratio`）** 与 **场内公募 ETF 分红** 税基恒为 **`0`**；由 `local-204` `S4C` **可转债转股（`TRANSFER_IN`）** 生成的正股 `PositionLot` 按中登规定自**转股交割日**起算 `acquired_date`，且转股时初始 `cum_taxable_div_per_share = 0`（转股前债券付息不混入正股红利税基）；
   - **三账户交互差异**：`Paper` 自动跟跑在除权日自动落库 `CASH_DIVIDEND` / `STOCK_DISTRIBUTION`（含份额拆合 `SPLIT`/`MERGE`）并在卖出命中 `< 1 年` 应税批次时自动追加 `DIVIDEND_TAX_WITHHOLDING` 扣现；`Manual` 在 `/` 与 `/portfolio/accounts` 生成待确认入账/补税卡片供用户一键核对入账。
2. **Portfolio Performance 式双收益指标（AIP-140 `0..1` 小数）与 7 项资金守恒硬断言**：
   - 在 `/portfolio/accounts` 顶栏与 `/portfolio/review` 资金核对条并列输出 **`twr_rate`**（时间加权收益率，剔除外部出入金择时评价策略交易水平）与 **`mwr_xirr_rate`**（资金加权内部收益率，直接采用 `local-223` 显式授权给 `ditto_portfolio` 的 `scipy.optimize.brentq` 区间保底求根，避免手写牛顿法在多次大额申赎或极端负收益区间发散）；
   - 全程以定点 `Decimal` 校验并闭合 **7 项净值守恒恒等式**（残差 `== Decimal("0.00")`）：
     $$\text{期末净值} = \text{期初净值} + \text{外部净入金} + \text{已实现价差损益} + \Delta\text{未实现浮盈亏} + \text{税前现金分红} - \text{红利税与预扣税} - \text{交易佣金与规费}$$
3. **根治 `Paper` 策略回撤估值缩放偏差（闭合 `local-206` B2）**：
   - 在 `Paper` 已完整入账公司行为事件的基础上，将 `wave2_signal_automation.py` 的 `_compute_strategy_drawdown` 与历史收盘价加载器彻底从“锚定末日后复权价近似”切换为 **`eq_bar_daily` / `etf_bar_daily` / `cb_bar_daily` 未复权真实收盘价 + `AccountLedgerRebuilder` 逐日账本事件重放净值序列**，消除高现金仓位账户跨大额分红/高送转时的回撤低估。

### D3 · `09:20–09:25` 盘前集合竞价与 Wave 4 隔夜增量排雷复核（`S5C`）

- 构建无状态按需查询服务 `PreOpenPlanCheckService`（遵循 `local-221` 双时钟代数并复用 `ditto_analysis.intraday.precheck` 微观评估原语，严格将**实时竞价快照**与**隔夜 Wave 4 入湖完结状态**拆为独立状态位）：
  1. **隔夜 Wave 4 精确信息差（`PRE_OPEN(D)` vs 昨晚信号快照 `POST_CLOSE(D-1)`）**：先核对当日 `08:45` Wave 4 相关数据集水位是否已完结就绪——**若当日 Wave 4 仍在补拉/重试中尚未就绪，必须 fail-closed 显式返回 `wave4_status = "pending"`（UI 渲染琥珀色「隔夜公告补拉中（未知）」提示，严禁将湖内 0 行静默渲染为“隔夜零暴雷”假绿灯，且不阻塞实时竞价返回）**；Wave 4 已就绪时，对比昨晚 `eod_signal_package` 生成时绑定的 `lake_generation_id` 与今晨完结后的 `QueryClock(D, PRE_OPEN)` 可见数据——精准捕获昨晚 `20:15` 后披露、今晨 `available_date == D` 首次可见的 `fin_earnings_events`（业绩下修/预亏/非标审计）、`corp_insider_trade_events`（新增重要股东减持预披露）、`corp_share_unlock_events`、`etf_nav_daily.unit_nav`（昨日真实基金净值）及分品类跨市场表（`idx_global_bar_daily`、`fut_global_bar_daily`、`fx_bar_daily`、`commodity_spot_bar_daily`、`rate_us_yield_daily` 隔夜外盘/汇率/美债跳变）；
  2. **`09:20` 不可撤单竞价快照融合（`eltdx` 主源 + `LiveQuoteFallbackAdapter` 腾讯兜底）**：
     - **拟买单预警**：`09:20` 竞价匹配价距 `up_limit` `<= 0.005`（`0.5%`，排板难成交或炸板风险）、ETF 实时竞价相对 `etf_nav_daily` 最新 `unit_nav` 折溢价率越界、或命中隔夜新增排雷公告；
     - **持仓/拟卖单预警**：竞价虚拟匹配价跳空跌破持仓 `1R` 结构止损价或触及 `down_limit`。

### D4 · 个人账户真实净值下的整手离散化可买性诊断（`S5C`）

- 在策略 `Draft -> Active` 晋升预检 API 与 `/portfolio/signals` 权重转股数试算中，传入绑定 `Manual` / `Paper` 账户的真实净值 $E$，统一调用 `ditto_kernel.InstrumentMicrostructure` + `round_order_quantity`（主板/创业板/ETF `100+100`、科创板 `200+1`、北交所 `100+1`、可转债 `10+10`）与最新未复权收盘价 $P_i$ 模拟离散化：
  - 输出三项 AIP-140 规范指标：`excluded_over_cap_count: int`（单手金额 $q_{\min,i} \cdot P_i > w_{\max} \cdot E$ 被迫归零的标的数）、`l1_truncation_error_rate: float`（$\frac{1}{2}\sum_i |w_i^{\text{target}} - w_i^{\text{realized}}|$，`0..1`）与 `idle_cash_drag_rate: float`（因不足一手残留的额外闲置现金占比，`0..1`）；
  - 当 `l1_truncation_error_rate > 0.15` 时返回结构化缩减持仓只数 $K$ 或切换对应宽基/行业 ETF 建议。

### D5 · 基于 `G6C` AST 依赖域的 Active 策略代际重算 Diff（`S5A`）

- 提供只读无副作用重算对比服务 `ActiveStrategyGenerationDiffService`（严格对齐 [CONTEXT.md](../../../CONTEXT.md)「原样复现」与「修正重算」词汇边界）：
  - 读取 `workstation.sqlite` 的 `eod_signal_package` 中某 `Active` 策略最近一期已持久化信号包（原决策留存记录，绑定了生成时的 `QueryClock(as_of_date, phase)` 与各表旧 `lake_generation_id` 编号）；
  - 在**完全相同的 `QueryClock(as_of_date, phase)`** 下，使用当前最新 `lake_catalog.lake_generation` 通过 `StrategyDecisionCore` 内存无副作用执行**修正重算**（绝不覆写已发信号包或账本；由于数据湖采用原子替换分区不保留已被覆写的旧 Parquet 字节，响应与 UI 文案须诚实标明“同决策时钟最新代际修正重算对照（原快照仅保留信号记录与代际编号，非旧分区原字节重放）”）；
  - 输出：`added_items`、`removed_items`、`reweighted_items`（`|\Delta w| > 0.01`），并将 `lake_catalog.lake_generation` / `historical_drift_log` 中发生代际变化的表与 **`extract_strategy_ast_datasets(spec)`（$\text{Req}(S_k)$）求交集**，作为**AST 依赖域内的候选变化数据集**展示（剔除无关表噪音；当多张依赖表同时发生代际推进时诚实呈现候选集合，不虚构单表独立因果）。

---

## 逐批次原子执行计划与量化退场门（Step-by-Step Execution Plan）

| 批次 | 主要触达模块 / 文件范围 | 有序执行步骤 | 验证命令与量化退场门（Exit Criteria） |
|---|---|---|---|
| **`S5A`**<br>`D1` AST 同源分层可信度胶囊 + `D5` Active 策略代际重算 Diff | - `packages/application/src/ditto_application/queries/{signals.py,today.py}`<br>- `packages/application/src/ditto_application/processes/execution/wave2_signal_automation.py`<br>- `apps/backend/src/ditto_apps/{models,api/routes}/`<br>- `contracts/openapi/`<br>- `apps/web/src/features/{today,portfolio}/` | 1. 复用 `local-222` `extract_strategy_ast_datasets`、`LakeDatasetSpec.authority_tier` 与水位 `source`，在信号包生成与次日计划查询中组装策略级 `data_lineage_summary`<br>2. 实现只读无副作用 `ActiveStrategyGenerationDiffService`：同 `QueryClock` 对比持久化 `eod_signal_package` 与最新代际重算篮子，按 `Req(S_k)` 交集精准归因重述/补洞表名<br>3. 走 `ditto-contract-pipeline` 刷新 OpenAPI 快照与前端类型，在 `/` 与 `/portfolio/signals` 渲染可信度溯源胶囊及代际重算 Diff 抽屉 | - `task pit`<br>- `task check-contract`<br>- `task verify-push`<br>- **退场门**：<br>  1. 纯价量策略胶囊显示 `statutory_exchange` 齐备；引用筹码表策略自动标注 `vendor_modeled`；应急源写入时精准显示 `eltdx_emergency` 徽标<br>  2. 修改无关 `C3` 表代际时，未引用该表的策略代际 Diff 归因表为空且权重差异为 `0`；重述策略引用的财报表时精准定位 `fin_statement_vintages` 并列出进出标的 |
| **`S5B`**<br>`D2` 双阶段派息、`财税101号` FIFO 红利税、TWR+XIRR/7 项守恒与 `Paper` 原始价回撤重放 | - `packages/portfolio/src/ditto_portfolio/{account_ledger.py,account_projection.py,account_returns.py}`<br>- `packages/application/src/ditto_application/{commands/account_ledger.py,processes/execution/wave2_signal_automation.py}`<br>- `apps/backend/src/ditto_apps/{models,api/routes}/`<br>- `contracts/openapi/` & `apps/web/src/features/portfolio/` | 1. 基于 `PositionLot` 与 `AlignedLakeReader.query_active_events`（`corp_dividend_events` / `etf_dividend_events`）实现派息日 100% 税前入账与卖出日 FIFO 三档持股期限（`<=1m 20%`、`1m..1y 10%`、`>1y 0%`）红利税核算，严格豁免资本公积转增与公募 ETF 分红，并对齐债转股批次转股日起算规则<br>2. 打通 `Paper` 除权/拆合与卖出补税自动记账，以及 `Manual` 待确认派息/补税卡片流<br>3. 实现 `twr_rate` + `mwr_xirr_rate`（`0..1`）计算与 7 项净值守恒 `Decimal` 硬断言，走契约管线接入 `/portfolio/accounts` 与 `/portfolio/review`<br>4. 将 `wave2_signal_automation.py` `_compute_strategy_drawdown` 切回未复权收盘价 + `AccountLedgerRebuilder` 完整账本重放（闭合 `local-206` B2） | - `task pit`<br>- `task check-contract`<br>- `task verify-push`<br>- **退场门**：<br>  1. FIFO 红利税单测 100% 覆盖 `<=1m` / `1m..1y` / `>1y`、跨批次部分卖出、送红股面值计税、转增与 ETF 免税、债转股转股日起算 6 类法定场景<br>  2. 含多次大额出入金、分红、补税、佣金场景的 Hypothesis 属性测试中，7 项净值守恒残差恒为 `0.00`<br>  3. `Paper` 10 送 10 + 50% 高现金仓位跨除权日回撤读数与真实净值曲线偏差 `< 1e-9`（`local-206` B2） |
| **`S5C`**<br>`D3` `09:20` 竞价与隔夜增量复核 + `D4` 整手离散化诊断 + 业务信任闭环收口 | - `packages/analysis/src/ditto_analysis/intraday/precheck.py`<br>- `packages/application/src/ditto_application/queries/{today.py,signals.py,strategies.py}`<br>- `apps/backend/src/ditto_apps/{models,api/routes}/`<br>- `contracts/openapi/` & `apps/web/src/features/{today,portfolio,strategies}/`<br>- `docs/tasks/README.md` | 1. 落地 `PreOpenPlanCheckService`：独立校验当日 Wave 4 水位（未就绪时显式返回 `pending` 防假绿灯，已就绪时对比 `QueryClock(D, PRE_OPEN)` 与昨晚信号包代际捕获新增财报/减持/解禁公告与 `etf_nav_daily` 最新净值）并融合 `09:20` `eltdx`/腾讯兜底竞价快照，在 `/` 与 `/portfolio/signals` 输出逼近涨停、ETF 溢价越界、隔夜暴雷与跳空破 `1R` 预警徽章<br>2. 基于 `InstrumentMicrostructure` + `round_order_quantity`（覆盖 `100+100`、科创 `200+1`、北交 `100+1`、转债 `10+10`）实现目标账户净值整手离散化诊断，接入策略 `Draft -> Active` 晋升预检与次日计划面板<br>3. 执行 `task verify-push -- --full` 与 17 路由视觉像素门核销本票，解锁 Pre-`v0.1.0` 工程封板硬化票 [local-225](local-225.md) | - `task pit`<br>- `task check-contract`<br>- `task verify-push -- --full`<br>- **退场门**：<br>  1. `@pytest.mark.pit` 验证 `09:20` 盘前复核仅见 `available_date <= D` 的 Wave 4 公告与 `D-1` 净值（零泄露 `POST_CLOSE(D)`），且 Wave 4 未完结时返回 `pending` 而非零暴雷绿灯<br>  2. 10 万元小账户配 25 只高价科创/主板股时准确识别单手超限排除数与 `> 0.15` 截断误差提示<br>  3. 全仓 Python + OpenAPI + Web CI + 17 路由视觉像素门 100% 绿灯，解锁 [local-225](local-225.md) |

---

## Testing Decisions

- **好测试的标准**：围绕法定税务规则、会计恒等式、双时钟增量边界与真实账户微观约束编写可复核定量断言，不绑死内部 SQL 或私有辅助方法。
- **收敛至 3 处既有最高层测试接缝（零新增测试接缝）**：
  1. **接缝 1：账本税务守恒、双收益与未复权回撤重放接缝（`ditto_portfolio` + `ditto_application`）**
     - 验证 `财税〔2015〕101号` FIFO 三档税率与免税边界、Hypothesis 随机现金流/分红/拆合下 7 项净值守恒等式 + TWR/XIRR 一致性、以及 `local-206` B2 高现金跨除权精确回撤。
  2. **接缝 2：双时钟盘前复核、整手诊断与代际重算 Diff 接缝（`ditto_application` + `apps/backend` ASGI）**
     - 验证 `PreOpenPlanCheckService` 在 `PRE_OPEN(D)` 精准捕获 Wave 4 隔夜新增预亏/减持与 `etf_nav_daily` 溢价越界且在 `eltdx` 故障时平滑切腾讯兜底；验证整手诊断覆盖 4 类板块步进；验证代际 Diff 严格按 AST `Req(S_k)` 过滤归因表。
  3. **接缝 3：全栈契约与前端 `/`、`/portfolio/signals`、`/portfolio/accounts`、`/portfolio/review` 工作台接缝（`contracts/openapi` + `apps/web`）**
     - 验证新增 DTO 100% 符合 AIP-140（`*_rate` `0..1` 小数，零 `_pct`）、前端 ViewModel 转换与 V15 17 路由像素工艺门禁零回归。
- **先例参考**：复用 `test_account_ledger_unit.py`、`test_intraday_precheck_unit.py`、`test_lot_size_check_unit.py`、`test_pr2_signal_gate_and_dividend_consumers_integration.py` 与 `v15-visual-craft.spec.ts`。

---

## Out of Scope

- 不连接券商自动报单，也不代扣真实券商柜台税款（所有派息与红利税均服务于本地 `Paper` 写实仿真与 `Manual` 交割对账核验）。
- 不涉及个人综合所得年度汇算清缴或其他非证券类税种，严格限定在沪深北场内股票、公募 ETF 与可转债转股的法定股息红利差别化个人所得税口径。
- 不触发任何 SQLite 或 Parquet 破坏性 Schema 迁移（完全运行在 `local-221` + `local-224` + `local-204` 定稿的 39 表分品类数据湖与 64 单数 `STRICT` SQLite 表之上）。
