# 价格行为、ICT、资金提示与买卖点标注对标

2026-11-20 · 公开一手文档与公开课程说明

研究目标是在 Ditto 的标的图上把「价格发生了什么」「哪条规则触发」「随后是否成交」讲清楚。这里核对的是研究方法的概念来源、工具行为与数据口径，策略在 A 股日线上的增量价值仍待独立验证。

范围裁定以[统一迭代计划](../design/2026-11-19-ditto-workstation-ux-plan.md#统一迭代计划)为准。市场的行业与成分股热力分块优先。个股图层首轮围绕价量做解释、回放和重开，资金提示后续优先评估行业／板块。下文保留资金口径与可扩展方向的调研。

## 业界怎样做

| 对标 | 已核对的做法 | 对 Ditto 的启示 |
| --- | --- | --- |
| Brooks 与 ICT 的原始材料 | Brooks 的术语和课程按趋势、区间、摆动、突破与回撤组织。Michael J. Huddleston 的公开课第 3 集讨论区间内流动性与市场结构转变，第 6 集讨论 FVG 与结构转变，并披露交易风险与历史表现局限。 | 价格行为先承担走势背景与关键位置。ICT 作为可切换的研究视角，先选一个可明确写成规则的形态。把原术语与 Ditto 的具体判定条件并列写清楚。[Brooks 价格行为术语](https://www.brookstradingcourse.com/price-action-trading-terms-glossary/) · [ICT 官方简介](https://theinnercircletrader.com/) · [第 3 集](https://www.youtube.com/watch?v=nQfHZ2DEJ8c) · [第 6 集](https://www.youtube.com/watch?v=Bkt8B3kLATQ) |
| LuxAlgo / Vela 的 ICT 叠加与管理 | FVG 用价位区间框表示，有最小阈值和关闭条件。既可展示活跃区间，也可保留已回补价位的参考线。Vela 在添加图层前介绍计算含义、默认项及适用数据，预设保存图层与参数，订单线、日志标注及回测标记拥有各自的来源。 | 借鉴「选图层前看说明、图层分别开关、点击某区间看依据」。规则版本和参数需要可见，预设只改变观察方式。先选一个 ICT 规则检验可读性。[LuxAlgo FVG 说明](https://www.luxalgo.com/library/indicator/fair-value-gap/) · [Vela 指标管理](https://docs.luxalgo.com/platform/charts/indicators) |
| TradingView 的图层、警报与回放 | 主图可叠加线、框和点，独立窗格显示额外序列，对象树管理手绘与自动结果。Pine 文档建议默认在摆动确认时点绘制，向过去标注只作为显式显示选项。警报可在收盘触发，创建时会保存脚本、参数、标的及周期，规则警报与模拟成交事件分别处理。Bar Replay 可用图层和画线，但文档明确部分交易面板与服务器警报仍取实时数据。 | 保持裸 K 可随时恢复。价格位置放主图，成交量或资金口径放副图。历史复盘按确认时点逐步可见，当前日期或实时来源要单独标明。先验证使用者点开能解释，后续确需提醒时才接收盘提醒。[视觉与图层](https://www.tradingview.com/pine-script-docs/visuals/overview/) · [对象树](https://www.tradingview.com/support/solutions/43000484389-how-to-restore-hidden-drawings-indicators-charts/) · [重绘和回填](https://www.tradingview.com/pine-script-docs/concepts/repainting/) · [警报语义](https://www.tradingview.com/pine-script-docs/concepts/alerts/) · [回放限制](https://www.tradingview.com/support/solutions/43000474024-how-do-i-turn-bar-replay-on/) |
| QuantConnect 的成交复盘 | 回测结果从订单表打开标的图，不同图形标记提交、更新、取消和成交。悬停订单行带动标的图高亮与标签，缩远可合并同日事件，成交标记按成交价放置。 | 区分研究触发、人工计划与回测／Paper／手工账户的成交来源。点图标可回原运行或账本，同日多个事件缩远可以合并为数量。[QuantConnect 回测结果](https://www.quantconnect.com/docs/v2/cloud-platform/backtesting/results) |
| TradingView Pine Screener 的复用 | 特定指标的输出或警报条件可以用在自选列表或指数扫描，匹配值可作结果列，能力受适配周期、单次脚本和历史窗口限制。 | 后续若加入 Markets，可复用同一版已确认事件给候选表及标的图。先通过单标的回放证明识别和解释可靠。[Pine Screener 要求](https://www.tradingview.com/support/solutions/43000742436-tradingview-pine-screener-key-features-and-requirements/) |

## 「资金」提示要显示计算口径

| 数据 | 可以写在图上的名称与解释 | 数据前提 |
| --- | --- | --- |
| 日线价量 | **相对成交量**显示当日量相对之前完整交易日均量的倍率。OBV 按收盘涨跌给成交量赋方向，CMF 用收盘在日内区间的位置加权成交量，均适合标为**量价代理**。 | 成交量与对应复权／行情口径可解释，缺样本显示缺口，相对量的分母只用之前完整交易日。先做一个可核对的相对成交量提示。[TradingView 相对量](https://www.tradingview.com/support/solutions/43000635874-how-do-we-calculate-relative-volume-and-relative-volume-at-time/) · [OBV](https://www.tradingview.com/support/solutions/43000502593-on-balance-volume-obv/) · [CMF](https://www.tradingview.com/support/solutions/43000501974-chaikin-money-flow-cmf/) |
| A 股供应商资金统计 | **主动买卖净额 · Tushare**。`moneyflow` 按成交金额分档，并提供来自 L2 订单的供应商净额字段。文档要求直接使用该字段。东方财富口径 `moneyflow_dc` 是独立产品，公开文档另列其盘后更新和历史起点。 | 显示接口、适用标的、金额单位、交易日和实际发布时间，缺数据留空。大单描述的是金额分类，机构身份需要独立数据证据。[Tushare 个股资金流向](https://tushare.pro/document/2?doc_id=170) · [东方财富口径](https://tushare.pro/document/2?doc_id=349) |
| 逐笔订单流 | **逐笔主动成交差**使用来源能证明的交易主动侧。TradingView Volume Delta 区别交易所／数据商标注、买卖盘距离推断和价格方向估算，并在图例披露方法。Sierra Numbers Bars 的历史精确买卖成交量需要逐笔及可靠的对应历史数据。 | 只有实际获得足够的历史逐笔、方向或报价证据时才评估 CVD、足迹图。主动成交量与盘口挂单量分别标注。[TradingView Volume Delta](https://www.tradingview.com/support/solutions/43000725057-volume-delta/) · [Sierra Numbers Bars](https://www.sierrachart.com/index.php?page=doc%2FNumbersBars.php) |

## Ditto 的接入位置和现有边界

放在现有标的 K 线，作为[改造分期](../evidence/734-local-handoff/local-tickets/local-056.md#2026-11-20-resolution)中的独立研究增量。Markets 后续可在候选理由里引用一条已验证的观察，Research 承担规则验证与回放，Portfolio 从对应成交或复盘记录回查。首个样例只用一个盘后 A 股日线任务。

| 现有入口 | 建议怎样复用 |
| --- | --- |
| 标的图已有 K 线、成交量、日线指标、复权、时间联动和来源身份。 | 保持裸 K 优先。用细线表示价格结构，用淡色价区表示 ICT 区间，量能和资金留在副图。图层独立开关，当前选中的一条事件展开解释。同一标的的其他研究方法可复用这些表达。现有时间区间底色只覆盖起止日期，FVG 还需要明确上下价界。[标的图表](../../apps/web/src/features/instruments/components/instrument-chart-view.tsx) · [Chart Cockpit](../../apps/web/src/components/chart/cockpit/chart-cockpit.tsx) |
| 回测成交可从证据面板跳到标的日线、按买卖方向画出标记并回到运行。 | 成交继续用带来源的买卖箭头。研究触发用不同形状和文字，人工批注独立显示。扩展到同日多笔时带原始事件身份，标记与事件列表能双向定位。[成交证据入口](../../apps/web/src/features/backtest/components/backtest-trades.tsx) · [现有定位上下文](../../apps/web/src/features/instruments/types.ts) |
| 沪深个股资金画像是需显式开启的实验性数据，读取观察日期窗内库中现存的行。 | 可试一个零轴柱状副图，用于当前观察。展示来源、单位、最新可用日和覆盖。若缺实际发布时间，明确写未知。读回时间或交易日不足以证明历史可知性。历史符合条件的资金输入依赖按当时截止及版本可重建的发布证据。Tushare 大单分档以该接口文档为准，旧原型的阈值需重核。[资金画像页面](../../apps/web/src/features/instruments/components/instrument-capital-view.tsx) · [资金画像接口](../../apps/backend/src/ditto_apps/api/routes/capital.py) · [Tushare 统计口径](https://tushare.pro/document/2?doc_id=170) |

可扩展性先体现为规则和证据可复用。记录规则名称、版本、参数、适用市场与周期和所需数据，输出带时间或价区、状态、确认时间与来源快照的事件。先用一条内置规则和现有成交来源证明点、线、区间及证据入口能共用。新方法有实际使用场景时，再确定是否需要扫描、提醒或新增数据源。正式策略、信号与 Paper 沿既有治理。[产品定位与边界](../../apps/web/PRODUCT.md)

## 首轮验证建议

1. **选一个 A 股日线工作流。** 从固定候选结果打开标的图，先看已确认摆动高低点，观察「跌破前低后收回」及接下来是否满足事前约定的结构条件。量能先用相对成交量。ICT 先做 FVG 区间的展示样例，例如第三根完整 K 线的最低价高于第一根的最高价，且该行情已经可知时标出区间，反向规则对称。触达、完整回补与失效需要分别定义。FVG 区间由 K 线结构推导，区间内是否发生过成交需要逐笔证据。[LuxAlgo FVG 定义与显示](https://www.luxalgo.com/library/indicator/fair-value-gap/)
2. **标注保留来源与时间。** 「人工计划买／卖点」「已确认买入／退出条件」「回测成交」「Paper／手工账户记录」用不同形状和文字。点开看到发生日、确认时间、适用周期和复权、规则及版本、输入来源和对应结果。可选附预期价格与有效条件。摆动需等待右侧 K 线时，图标在确认时可见，详情可指回结构原点。盘后发布数据按实际可知时刻呈现，模拟执行另按首个合资格时点处理。[TradingView 重绘说明](https://www.tradingview.com/pine-script-docs/concepts/repainting/) · [TradingView 触发与执行](https://www.tradingview.com/pine-script-docs/faq/strategies/) · [Ditto PIT 规则](../../.agents/skills/ditto-pit-safety/SKILL.md)
3. **分开验证读图与增量价值。** 样例覆盖已确认、未确认、失效或未成交，以及停牌、缺 K 线和复权切换。重开同一样例时可重现标签和证据。缩短普通行情页的截至日期只裁切观测窗口，当前版本仍按服务端时钟读取。历史样例固定数据和截止，验证追加未来 K 线或晚到修订不会改变截止前的结果，并验证截止内的确认信息可被纳入。后续研究规则效果时，先固定定义和样本，再比较价格行为基线、加入相对量能、再加入 ICT 的样本外增量、信号数量、成本和回撤。[当前行情查询](../../apps/backend/src/ditto_apps/api/routes/market.py) · [Ditto PIT 合同](../../.agents/skills/ditto-pit-safety/references/pit-contract.md)
