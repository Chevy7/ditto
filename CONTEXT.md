# 领域词汇表（CONTEXT.md）

按 [Domain Docs](docs/agents/domain.md) 约定：本文件是唯一领域词汇表，只收术语定义，不收实现细节；架构决策见 [ADR 索引](docs/adr/README.md)（核心瘦身与重塑决议见 [ADR 0021](docs/adr/0021-lean-two-tier-data-lake-and-quant-platform-simplification.md)）。

## 数据保证（总称）

“数据保证”在票据与评审中默认指以下三分全体；单指某块时必须用全称，避免歧义。

- **正确性保证**：时间语义的正确性——什么时点可知什么。载体为 PIT 约束（`QueryClock`、`knowledge_date`、publication cutoff 与 source snapshot 传播，fail-closed）。
- **可用性保证**：存储的持久化、热备与恢复。定位约束见“重拉恢复”。
- **质量保证**：对账、覆盖/水位核对、`dq_anomalies` 隔离与 `historical_drift_log` 漂移审计。

## `QueryClock`（业务查询时钟）

全站统一的业务时间锚点，由 `as_of_date` 与时相 `phase ∈ {PRE_OPEN, POST_CLOSE}` 组成。所有行情、宏观、选股、因子、回测与复盘查询都以 `QueryClock` 为严格可知上界（fail-closed）：`PRE_OPEN` 仅可见前一交易日收盘及此前已披露信息，`POST_CLOSE` 可见当日收盘后已完备数据。前端顶栏支持将 `QueryClock` 拨回任意历史交易日进行“历史时间旅行（PIT Time-Travel）”，并与 K 线逐根推演（Bar Replay）联动截断未来数据。

## 两层数据湖（Data Lake v2）

由 [ADR 0021](docs/adr/0021-lean-two-tier-data-lake-and-quant-platform-simplification.md) 确立的极简数据存储架构，取代历史四层物化与规范发布包：

- **Parquet 不可变数据湖**：按数据集与分区存放 A 股/ETF 日线行情、复权因子、PIT 单季与 TTM 财务、ETF 品类规则与份额流、解禁/回购/停牌排雷、以及全球宏观与跨市场序列。
- **轻量 SQLite 控制面（`<50 MB`）**：维护标的字典与别名（`instrument_master` / `instrument_alias`）、交易日历（`trading_calendar`）、代际快照（`lake_generations`）、数据集水位（`dataset_watermarks`）、摄取记录（`ingestion_runs`）、隔离异常（`dq_anomalies`）、历史漂移日志（`historical_drift_log`）、策略试验计数（`strategy_trial_counter`）与信号否决记录（`signal_vetoes`）。
- **4 波次盘前/盘后调度**：按市场与数据源实际公布节奏划分 4 个每日摄取波次（08:45 盘前外盘与排雷、17:30 A 股收盘与 ETF、20:15 资金流与份额/两融、22:15 财务与宏观/对账），异常行自动隔离而非静默污染读取。

## 重拉恢复

从留存来源证据重建或从上游重新取得可重建数据。重新拉取当前版本不等于恢复原版本或原快照；Paper/Manual 事件账本、本地轻快照附件（`data/state/attachments/`）、信号否决与复盘笔记，以及不可重新取得的来源版本与研究产物，属于备份保证范围。是否可省略某个派生文件，取决于其重建证据，而非文件类型。

## 数据就绪

一个数据集在有依据的范围、历史起点、频率与读取用途内，通过身份、覆盖与水位、时间与版本、异常隔离、实际消费与恢复的共同证据门。物理有行、请求成功或状态标签不能单独证明就绪；最新观察的就绪也不表示任意历史时点均可用于严格 PIT 研究。

## 历史数据使用

- **业务日期窗**：本次查询关注的事实发生区间，不自动限定信息何时可知。
- **信息截止**：本次判断允许使用信息的最晚时点；历史研究只按记录自带的业务时间与该截止比较，本机取得时间不参与可见性。
- **最新观察**：查询时已取得且当下可用的信息，可包含对历史业务日期的迟发披露或后续修订；日常资金画像采用此口径，不表示这些内容在事实发生当时已经可知。
- **历史信息重建**：按记录自带的业务时间（交易日、公告日、生效日等）判断某条信息在历史时点是否可用，取截至该时点最新的一条。行情、估值和复权因子按交易日判断，都不早于当日收盘；财报与 TTM 指标按公告日严格 PIT 生效；ALFRED 宏观修订序列按 `realtime_start / realtime_end` 还原当时初值。不依赖本机何时取得，是回测的唯一口径。
- **受限历史研究**：使用没有业务时间、无法判断历史时点可得性的数据开展探索，并明确证据限制；不作为回测口径，也不算按历史信息重建验收过的研究。

## 5 积木 `StrategySpec` 与 3 态治理

统一的不可变策略规范结构（携带 SHA-256 `spec_hash` 与相对父版本字段级差异），收敛取代所有历史并行策略抽象：

1. **`Block 1 · Universe & Mask`**：资产池与可交易/小市值排雷掩码（一字板、停牌、ST、近 30 日解禁等）。
2. **`Block 2 · Alpha / Ranking`**：多因子表达式打分与合成（与 Factor Lab v2 及选股器共享同一定义）。
3. **`Block 3 · Regime & Exit Overlay`**：宏观与市场宽度滤网、移动止损及季节性空仓规则。
4. **`Block 4 · Allocation & Rebalance`**：仓位权重分配（等权、波动率倒数、风险平价）与 **Buffer 阈值缓冲换仓**（排名 $\le K_1$ 买入、$> K_2$ 卖出、$(K_1, K_2]$ 持仓保留以降低换手）。
5. **`Block 5 · Execution Assumptions`**：成交价模式（`next_open` / `next_vwap` / `close`）、冲击与滑点、ADV 上限及费率。

策略生命周期采用面向个人投资者的极简 3 态治理：`Draft → Active → Archived`（任意状态支持 `clone → Draft`）。选股器直接复用 Block 1+2，支持无损转为策略草稿。

## 双速回测（Track 1 / Track 2）

- **Track 1（极速向量化初筛）**：全内存 Polars 矩阵引擎（10 年回测 `<3s`），用于快速验证构想与 5×5 2D 参数高原热图扫频。
- **Track 2（写实事件驱动终验）**：逐日模拟 A 股 T+1 交收、板块涨跌停、停牌、印花税/佣金/滑点、以及股票分红与 ETF 拆合会计（10 年回测 `<20s`），同步产出 Walk-Forward、试验计数（`strategy_trial_counter`）、DSR 与 CSCV PBO 防过拟合证据。

## 三账户事实与单事件溯源账本（`account_journal_*`）

产品内严格分离三类组合事实，并以三套物理隔离专色标识：

- **`Model`（模型目标）**：由 `Active` 策略在每晚 Wave 2 后自动生成的目标组合与信号包，只读、表达研究意图。
- **`Paper`（模拟账户）**：可绑定 `Active` 策略并开启 `auto_follow`（按 `next_open` / `next_vwap` 自动机械生成确定性模拟成交，保留人工覆盖口），用于隔离执行摩擦。
- **`Manual`（手工实盘账本）**：个人真实账户的事件溯源单账本（`account_journal_*`），支持 `OPENING_CASH`、`DEPOSIT`、`WITHDRAWAL`、`BUY`、`SELL`、`FEE`、`TAX`、`DIVIDEND`、`SPLIT`、`MERGE` 与 `REVERSAL` 冲正，强制现金非负与持仓守恒；支持交割单 CSV 导入、次日观察/账户计划、可选风控字段 `{planned_entry, planned_stop, planned_target, risk_1r}`、PA/ICT/威科夫结构与纪律标签、以及存于 `<state_root>/attachments/` 的相对路径轻快照与 Markdown 笔记（SQLite 严禁存 Blob）。

## 账户历史估值

账户、Paper 与模型历史显式绑定数据湖代际与信息截止，不在请求中静默混用未来数据。收益是所选信息截止下的事后估值：开放交易日必须有当日已准备的报价或停牌估值行，闭市日才可沿用上一交易日的值；后来复牌不能补足此前缺失的证据。外部净入金（`DEPOSIT / WITHDRAWAL`）为绩效中性，绝不计入投资损益；账本现金与持仓始终以不可变事件重放为准。

## `1R` 与事前仓位计算

- **`1R`（单笔初始风险单位）**：单笔交易从计划入场价到结构止损价之间的初始风险额（`risk_1r`），按总资金单笔风控比例与 A 股手数规则（主板/创业板/ETF 按 100 股向下取整、科创板 `688*` 按 200 股向下取整）事前计算建议股数、仓位占比、盈亏比与买入后申万一级行业集中度。
- **精确 R 倍数分母**：复盘中的实际 R 倍数、单笔 `MAE_R / MFE_R`（最大不利/有利偏移占 `1R` 比例）与结构标签期望 R 严格限定在 `risk_1r > 0` 的样本分母上计算，绝不与未设置 `1R` 的成交混算。

## 四腿执行 Alpha 瀑布与 Brinson 归因

- **四腿执行 Alpha 瀑布**：任意复盘周期内将手工实盘收益与模型理论收益之差严密闭合拆解为四条腿：
  $$R_{\text{Manual}} - R_{\text{Model}} = \Delta_{\text{Friction}} + \Delta_{\text{Timing}} + \Delta_{\text{Veto}} + \Delta_{\text{Override\&Exit}}$$
  其中 $\Delta_{\text{Friction}} = R_{\text{Paper}} - R_{\text{Model}}$ 度量机械执行摩擦，$\Delta_{\text{Timing}}$ 度量匹配信号的 PA/ICT/威科夫入离场择时价差，$\Delta_{\text{Veto}}$ 基于持久化否决表（`signal_vetoes`）度量主动放弃信号事后相对现金表现，$\Delta_{\text{Override\&Exit}}$ 闭合主观计划外交易与提前止盈止损余项。
- **Brinson–Fachler 归因**：按申万一级行业加显式 `Cash / Unclassified` 桶分解组合相对基准的超额收益为行业配置 $A_i$、个股选择 $S_i$ 与交互效应 $I_i$，多期采用 Carino 链接并硬断言 $\sum(A + S + I) = R_p - R_b$。

## 研究结果的复现与更正

- **原样复现**：使用原运行固定的数据湖代际、解释规则、策略 `spec_hash` 及运行条件重现其结果；不以最新修正替换原输入。其成立范围取决于实际留存的证据与运行条件。
- **修正重算**：使用更正后的数据、身份解释、规则或计算逻辑开展一次新运行，保留与原运行的关联和差异原因；不覆盖原结果，也不自动表示修正内容在历史决策时已经可知。
