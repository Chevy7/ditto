# Ditto 改造票与业界借鉴对照

2026-11-20 · 原调研回看 · 源码抽查基线 `cc1047512`

2026-12-03 补入 [ChartingLens 与 LuxAlgo Vela 的十项公开交互机制](../research/2026-12-03-chartinglens-vela-workstation-ux.md)。新增参照在[工作站五域复评与首屏设计](2026-12-03-personal-quant-workstation-review.md)中与现行界面逐项对照。

目标是让本人在本地工作台更顺畅地完成盘后发现、A 股与 ETF 研究、次日计划及账户复盘。本页把先前调研中的界面、布局、交互、图表和功能落回原改造目标。正式范围以[改版分期与体验验收](../evidence/734-local-handoff/local-tickets/local-056.md#2026-11-20-resolution)为准。

## 先前改造票覆盖到哪里

| 设计问题 | 找回的旧调研线索 | 当前改造落点 |
| --- | --- | --- |
| 连续选股与返回保位 | Deepvue、TradingView 的调研指向[逐股研究原型 #829](https://github.com/cosmos-arc/ditto/issues/829)和[上下文保持 #831](https://github.com/cosmos-arc/ditto/issues/831)。 | 已裁定候选行原位快查、完整标的独立页、返回保留选中行和日期。逐股模式可在盘后发现批试用。[交互裁定](../evidence/734-local-handoff/local-tickets/local-054.md#2026-11-19-resolution) · [Deepvue 历史调研](../../.cache/research/align-r7-public-docs.md) · [TradingView 历史调研](../../.cache/research/align-r4-tradingview.md) |
| 字号、密度与保存语义 | Koyfin 试用实测了紧凑表、列视图、可重跑方案与名单。旧调研关联[表格排印 #830](https://github.com/cosmos-arc/ditto/issues/830)和[保存对象语义 #832](https://github.com/cosmos-arc/ditto/issues/832)。 | 深色工作面及同屏布局已裁定。列集、表格密度、命名和保存动作可细化到用起来最频繁的筛选任务，保存的业务对象继续使用现有身份。[视觉裁定](../evidence/734-local-handoff/local-tickets/local-055.md#2026-11-19-resolution) · [Koyfin 实测记录](../../.cache/research/align-r3-koyfin.md) |
| 回测图表、因子和组合比较 | 旧 Chart Cockpit 规格列出基准、回撤、买卖点下钻和因子图表；其中对三组合历史的旧说明早于当前实现。 | 现有源码已具备单回测净值／基准／回撤图、多运行叠加、因子 IC 与分位图、三组合共同区间。改版优先整理这些功能的主次、入口和下钻。[旧图表规格](../../apps/web/design/specs/21_chart_cockpit_design.md) · [回测概览](../../apps/web/src/features/backtest/components/backtest-overview.tsx) · [因子图表](../../apps/web/src/features/research/components/factor-series-charts.tsx) · [账户历史比较](../../apps/web/src/features/portfolio/components/history-comparison-panel.tsx) |
| 首屏与复盘层级 | KovaView 的盘后动作顺序和 Deepvue 的逐条复盘都降低了从结果到下一步的摩擦。 | Today 做简报与续做，组合复盘一步进入并在页内切换对象。正式操作由各业务工作面处理。[信息架构裁定](../evidence/734-local-handoff/local-tickets/local-053.md#2026-11-19-resolution) · [简化复盘入口](../evidence/734-local-handoff/local-tickets/local-054.md#2026-11-19--简化复盘入口) |

旧 [体验对齐路线](https://github.com/cosmos-arc/ditto/issues/821)与子票的完整正文尚待远端恢复后核对。本页采用仓库中的交接记录、历史调研和当前代码定位。KovaView、Deepvue 以当时的公开页、官方截图和说明为依据。Koyfin 使用试用账户实测；TradingView 的表／图／热图切换有浏览器记录，跨窗格快捷交互主要有官方文档佐证。[本地归整记录](../evidence/734-local-handoff/architecture-reconciliation-2026-11-17.md) · [KovaView 原调研](../research/2026-11-12-kovaview-ui-benchmark-research.md)

## 借鉴什么、放到哪一批

| 维度 | 业界做法 | 推荐迁移到 Ditto | 用在哪个已裁定批次 |
| --- | --- | --- | --- |
| 首页的信息架构 | KovaView 将市场状态、驱动和可点开的决策行动放在盘后工作路径上。公开页和官方截图展示了状态分解及时效提示。 | Today 首层并列最近完整交易日、上次研究、受影响任务。每项只给摘要和可执行入口。状态分解先复用系统已有数据，完整行业与诊断留在各自页面。[KovaView 首页历史预览](../../.cache/research/align-r7-shots/kova-ipad-dashboard.png) | **首批**做 A 股研究续做；**次批**加任务级数据影响。 |
| UI 与排印 | KovaView 数值突出、轴末端直接标值、重要状态有文字；Koyfin 紧凑表能改变行高而保留列定义。 | 深色 Graphite 中采用等宽数字、符号和单位统一、数值右对齐。低饱和事件色配文字，关键中文保留阅读字号。紧凑度切换保留同一列集和当前行，默认行高用实际长中文和键盘试走验证。[KovaView 原调研](../research/2026-11-12-kovaview-ui-benchmark-research.md#23-适配性裁决flash-代理结论) · [Koyfin 紧凑表实测](../../.cache/research/align-r3-koyfin.md) | **首批**落实到回测对比真实内容，**次批**验证筛选表的密度。 |
| 布局与逐股操作 | KovaView 预览可就地展开候选；Deepvue 官方展示可收窄的列表、图表和所选标的资料，切换一行带动其他区块。 | 默认使用密集表格，证券、分数、近十日缩略图及入选状态可扫读。比较两日固定结果时，选中行可就地查进入／退出的理由和简图。在宽屏试收窄列表、右侧保留当前标的预览。方向键换行时可沿用当前排序、运行、观察日和预览方式，完整图表沿用标的页。引用次日计划时带上固定运行、观察日和候选理由。[Deepvue 筛选工作面](https://deepvue.com/features/core-features/screeners/) · [公开布局快照](../../.cache/research/align-r7-shots/dv-workbench-dashboard.png) | **次批**的候选快查和返回保位。宽屏逐股工作面作为同批试用方向。 |
| 可复用的筛选与列集 | Koyfin 将 screen、watchlist 和列视图分开；TradingView 保存筛选条件、列集、排序与图表/表格视图。 | 用业务名称分清「再跑此条件」「重开此结果」「保存列与排序」「加入观察名单」。Ditto 已有可重跑定义与固定运行，先把现有身份和入口讲清楚；列预设建议先做筛选工作台的局部偏好。[Koyfin Watchlist Views](https://www.koyfin.com/help/my-views/) · [TradingView 保存筛选](https://www.tradingview.com/support/solutions/43000718804-how-to-create-save-and-update-a-custom-screen/) · [现有筛选页](../../apps/web/src/features/selection/components/selection-workspace-page.tsx) | **次批**先做重开和上下文；自定义列预设按实际重复使用价值排后续。 |
| 同一结果的不同看法 | TradingView 公开筛选器的表格、迷你图、热图共享筛选集合，Koyfin 样例工作台按组联动表和图。 | Markets 行业到成分股的嵌套热力分块与明细表共享观察日、范围和选中行业。面积默认成交额，可切换流通市值，颜色显示涨跌幅。热图、固定筛选结果各标出当前范围，跳转时带上观察日与选中的行业或个股。[TradingView 热图说明](https://www.tradingview.com/support/solutions/43000794279-heatmap-view-mode) · [Koyfin 联动实测](../../.cache/research/align-r3-shots/03-sample-dashboard.png) | **次批独立切片**，优先于个股研究图层。[热力图面积与验收](2026-11-19-ditto-workstation-ux-plan.md#热力图面积与验收) |
| 图表呈现与联动 | KovaView 公开轮动页组合时间轴、事件层、榜单与矩阵；TradingView 按标的、周期、十字线或日期范围选择同步。 | 回测主线及基准用标签和线型区分，用现有成交详情定位证据。可后续试从回撤日期直接打开相关成交。标的页沿用 K 线、成交量、复权和指标，日期与口径匹配时再联动。当前标的图可能按当前知识截止取数，进入历史观察日时应显示两个时间口径。[KovaView 矩阵历史截图](../../.cache/research/kovaview-shots/kv-07-rotation-matrix.png) · [TradingView 图表同步](https://www.tradingview.com/support/solutions/43000629992-how-to-sync-the-charts-of-my-layout/) · [现有标的图表](../../apps/web/src/features/instruments/components/instrument-chart-view.tsx) | **首批**用现有回测图和成交下钻，**次批**验证表图位置及历史日期。 |
| 回测的功能闭环 | QuantConnect 把净值、回撤、交易、统计与当次结果放入同一任务，也提供成交回到原始数据的研究方式。 | 从固定运行进入基线和变体。左侧净值，右侧同期间净收益、最大回撤、换手、费用中可得的差值。先显示期间、池、基准与费用口径。从原报告核对条件和已有判断，再回到同一组比较。压缩首屏后仍要看得出现有多运行与未知口径。[QuantConnect 业绩报告](https://www.quantconnect.com/docs/v2/cloud-platform/backtesting/report) · [回测分析](https://www.quantconnect.com/docs/v2/research-environment/meta-analysis/backtest-analysis/) · [Ditto 比较页面](../../apps/web/src/features/backtest/components/backtest-multi-run-compare.tsx) | **首批**的核心。 |
| 行业轮动与因子视图 | KovaView 公开页使用榜单／矩阵切换、可读口径和样本不足标记；同指标多处出现时保留名称与意义。 | 行业先用固定快照的排名、覆盖和贡献解释，所选行业可成为候选入口。因子沿用 IC、分位净值和月度热图，首层露出方向、样本及覆盖，格内保留数值，缺失有独立表达。可先用现有因子排序和贡献，研究用途单独标明。[原轮动调研](../research/2026-11-12-kovaview-ui-benchmark-research.md) · [现有行业轮动](../../apps/web/src/features/selection/components/industry-rotation-page.tsx) · [现有 IC 与分位图](../../apps/web/src/features/research/components/factor-series-charts.tsx) | **次批**用现有排名承接候选；多期间轮动矩阵需确认历史输入与实际用途。 |
| 持仓差异与复盘 | Composer 将持仓变化放进策略结果的历史配置；Portfolio Performance 将外部资金流从表现口径中剥离。Deepvue 公开日志用「保存并进入下一笔」减少重复切页。 | 先把已有目标／实际／差异改为对齐列，风险原因和实际持仓权重有证据才显示。单账户复盘将资产、表现及外部入出金并列；从资金变动日期查账本。三组合沿用共同有效区间及缺口说明。连续逐笔复盘等日常量证明后再试。[Composer 历史配置](https://help.composer.trade/article/76-threshold-trading) · [Portfolio Performance 收益口径](https://help.portfolio-performance.info/en/concepts/performance/time-weighted/) · [Deepvue 复盘调研](../../.cache/research/align-r7-public-docs.md) · [Ditto 配置复核](../../apps/web/src/features/portfolio/components/etf-allocation-review.tsx) | **账户独立批**；Paper 与 ETF 展示随适用资格推进。 |
| 信息状态与恢复 | KovaView 标出盘中未最终或样本不足；QuantConnect 在当次结果上提供运行与制品状态。 | 以「哪一项、到哪天、影响什么、能做什么」展示阻断。分别表达 API 连通、摄取、规范发布和用途就绪。当前动作按实际 API 标为重读证据或恢复；历史结果带原日期和版本。[KovaView 时效披露](../research/2026-11-12-kovaview-ui-benchmark-research.md) · [QuantConnect 结果页](https://www.quantconnect.com/docs/v2/local-platform/backtesting/results) · [现有 System 操作](../../apps/web/src/features/system/components/system-overlays.tsx) | **首批**回测读回恢复，**次批**盘后数据异常和故障回程。 |

## 首批界面应让本人完成什么

1. 从 Today 打开原研究对象，看见固定运行、日期、版本与可比状态。界面要能辨认研究基线、变体和市场基准各是谁。当前多运行比较的锚点是首个已发布报告，其收益定义核对字段目前记录的是用途与历史可得性，首批应避免把这两个事实误读为已核对净收益／毛收益等完整口径。[现有可比性规则](../../apps/web/src/features/backtest/lib/comparability.ts)
2. 在 Graphite 的正式工作区同屏读净值和差值。金额、百分数和百分点分开，摘要强调结果和风险变化。回撤或成交可打开现有证据详情；样本跨度、费用或基准缺失时，保留原报告的独立阅读能力。读图日期与账本、执行、历史可得时间按原合同表达。[已裁定原型](https://p.superdesign.dev/draft/2221e744-d864-43ff-b07d-69ce4d4a8536) · [单运行图表](../../apps/web/src/features/backtest/components/backtest-overview.tsx) · [现有成交入口](../../apps/web/src/features/backtest/components/backtest-trades.tsx)
3. 从原运行详情返回时，继续看同一对运行。读取出错可重读，数据不足显示具体原因。本人以一对有效结果、一次口径冲突和一次读回失败完成签收。多运行密集表格按现有分期要求另验真实宽度。[首批验收范围](../evidence/734-local-handoff/local-tickets/local-056.md#首批实施边界)

## 另行评估的能力

- **K 线研究图层**排在市场热力分块之后。以 A 股日线试验 Price Action、可选 ICT 形态和相对成交量，明确形态、规则触发和成交的时点及来源。资金提示以后优先在 Markets 评估板块／行业层的用途与数据。[业界对标与 Ditto 建议](../research/2026-11-20-price-action-ict-chart-overlays.md)
- **值得试样的量化功能**包括从现有运行复制条件建立变体并解释字段差异、行业×期间矩阵、目标仓位的调仓预览，以及交易复盘的日历与按交易聚合。先复用 Ditto 已有的研究判断、行业快照、账本与配置版本，再按缺口决定是否需要新能力。准入条件分别是可追溯的固定运行、足够且口径一致的样本、可核验的账户与目标，以及完整的交易证据。[KovaView 功能原对标](../research/2026-11-12-kovaview-ui-benchmark-research.md#三与-ditto-的功能层对照与可借鉴机制) · [现有研究判断](../../apps/web/src/features/backtest/components/backtest-judgment-section.tsx)
- **AI 研究辅助**可保留 Deepvue 从选中筛选或标的带上下文的思路。后续若启动，优先在既有研究与回测工作面交付带来源、可核查的解释或草案，采用当前产品的只读研究与人工裁定边界。其范围依[产品定位](../../apps/web/PRODUCT.md)独立裁定。[Deepvue Terminal 公开说明](https://deepvue.com/terminal/)

原始对标证据还包括 [KovaView 轮动矩阵](../../.cache/research/kovaview-shots/kv-07-rotation-matrix.png)、[Koyfin 紧凑表设置](../../.cache/research/align-r3-shots/06-compact-settings.png)和 [TradingView 迷你图视图](../../.cache/research/align-r4-shots/05-charts-view.png)。这些是本机留存的研究截图。产品验收使用正式 Web 候选和适用的真实数据证据。
