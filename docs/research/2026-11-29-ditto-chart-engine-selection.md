# Ditto 行情图表引擎选型

2026-11-29，Asia/Shanghai。核对官方发布包、版本源码和许可，复查 Ditto `af511bd0db2a4c421dd8141a54020d57ff5d71e5` 的图表调用链，并用相同的合成日线挂载各候选。

**当前路径建议沿用 Lightweight Charts。** 标的日线、回测、因子序列继续走 Chart Cockpit。已确认的 FVG 价区、相对成交量、成交证据和逐根复盘可以沿这套接口做。实施重点是历史研究的可见数据边界、缺口表达及导出证据。[现行图层范围](../design/2026-11-19-ditto-workstation-ux-plan.md#统一迭代计划) · [现有 Chart Cockpit](../../apps/web/src/components/chart/cockpit/chart-cockpit.tsx)

**将 Vela OSS 留作独立个股研究工作区的候选。** 当画线编辑、对象树、跨会话保存和多图联动组成一个经常使用的任务时，现成工具才可能抵消负载和接入成本。届时按路由延迟加载，研究与回测结果图继续由 Chart Cockpit 承担。现有通用统计折线和面积图已用 Recharts，继续按图表用途组合。KLineChart Pro 适合作为中文工具栏参考，其发布包与当前核心的版本断层足以排除本轮接入。[Vela 工作区](https://github.com/LuxAlgo/Vela/blob/v0.10.19/docs/user/workspace.md) · [Recharts 通用折线](../../apps/web/src/components/chart/line-chart.tsx) · [KLineChart 迁移说明](https://klinecharts.com/guide/v9-to-v10)

## 从零建设复评与初步决策建议

2026-11-29。复评以 Ditto 的盘后 A 股／ETF 研究与组合复盘目标为基准，把既有投入和迁移成本记为零，比较 Lightweight Charts `5.3.0` 与 Vela OSS `0.10.19` 从零交付各类任务的设计收益和新建成本。[Ditto 产品范围](../../apps/web/PRODUCT.md) · [Lightweight Charts 发布](https://github.com/tradingview/lightweight-charts/releases/tag/v5.3.0) · [Vela 发布包](https://registry.npmjs.org/@luxalgo%2fvela/0.10.19)

### 设计与使用者任务

| 任务 | 初步判断及理由 |
| --- | --- |
| 复核净值、基准、回撤和成交 | **Lightweight Charts。** 量化研究者可以将多运行、基准和任意数值序列放到同一时间轴，按同日、同口径比较，再从价格标记回到成交、策略版本和证据。设计师自行组织页面顺序与下钻，可复用窗格、绘制和无障碍插件。Vela 也支持自供数据及指标扩展，接入以标的、数据源或指标为入口。[Lightweight Charts 扩展](https://tradingview.github.io/lightweight-charts/docs/plugins/intro) · [无障碍插件](https://tradingview.github.io/lightweight-charts/plugins/accessibility) · [QuantConnect 回测复核](https://www.quantconnect.com/docs/v2/local-platform/backtesting/results) |
| 多周期看图、手绘和次日续做 | **Vela OSS。** 技术分析使用者直接获得画线、磁吸、撤销、对象树、布局和多图同步。设计师可裁剪工具和顶栏，按窄屏改用底栏与面板。开源包提供回放 API，完整操作栏属商业 Pro。按标的及复权口径保存手绘、按固定时点展示研究证据由产品负责。[Vela 工作区](https://github.com/LuxAlgo/Vela/blob/v0.10.19/docs/user/workspace.md) · [Vela 绘图](https://github.com/LuxAlgo/Vela/blob/v0.10.19/docs/user/drawing-tools.md) · [OSS／Pro 对照](https://docs.luxalgo.com/vela-pro/get-started/why-vela-pro#feature-comparison) |
| 在筛选或持仓表内快查价量 | **Lightweight Charts。** 图表嵌入业务页面，查看完可以在原行继续扫。少量业务控件可以随页面布局设计。Vela 也能嵌裸图，完整工作区的收益主要出现在用户需要反复操作图表的任务中。[Lightweight Charts 产品定位](https://tradingview.github.io/lightweight-charts/docs/product-comparison) · [Vela 单图模式](https://docs.luxalgo.com/vela/user/workspace) |

两款发布包使用同一份 3,000 根合成日线，在 Chromium 的 1120px 和 390px 视口完成挂载。Vela 的桌面对象树和窄屏绘图面板均可打开。这一轮验证交付的界面控件与窄屏布局，实际日用效率、辅助技术体验和拖缩性能仍待同任务验证。两种方案都由 Ditto 定义涨跌色、上海交易日、量价单位、缺口、复权与时点证据。[Vela 移动布局](https://docs.luxalgo.com/vela/user/workspace#mobile) · [Lightweight Charts 时区](https://tradingview.github.io/lightweight-charts/docs/time-zones)

### 公开落地证据

- Macro Momentum Terminal 的宏观主图使用 Lightweight Charts，把价量、市场宽度和风险指标放在共享时间轴上。该产品的独立 Vela 工作区接入自己的 OHLC 和市场状态数据，在浏览器中保存布局、指标和画线，公开定位为实验工作区。这是按任务混用的可核查实例。[宏观主图](https://www.macromomentumterminal.com/macro-superchart) · [Vela 工作区和数据说明](https://www.macromomentumterminal.com/velaworkspace)
- Freqtrade 的第三方图表扩展使用 Lightweight Charts 展示策略指标、信号与成交，提供另一类回测复盘实例。上述产品提供公开落地证据，关于 Ditto 使用者效率的判断来自任务推演。[Freqtrade 图表扩展](https://github.com/CharlesLehnen/LightweightCharts-for-Freqtrade)

### 初步决策建议（待采纳）

1. **整套 Ditto 只选一个引擎时，选 Lightweight Charts。** 覆盖常规行情、筛选和持仓快查、回测对比、因子序列与成交复核。系统生成的 FVG、相对成交量及成交证据沿这套绘图接口呈现。
2. **独立个股技术研究工作区若明确成为核心任务，选 Vela OSS。** 触发条件是使用者经常重开同一标的图，继续手绘、保留指标布局或做多图联动。如果量化复盘与该工作区都是首版核心，建议从首版就按页面分工混用。常规行情与研究结果用 Lightweight Charts，个股技术研究工作区按需加载 Vela。
3. **混用沿同一业务身份验收。** 两边共用标的、交易日、复权、数据版本和研究证据，均能回原报告或事件。手绘与布局按标的和复权口径续做。用同一股票和 ETF 比较画线保存、重开、复盘及证据回查的耗时和误操作，再核对真实分包与载入成本。[同题验证安排](#混用的触发条件与验证顺序)

## 选型针对的 Ditto 工作

| 已有或已裁定的工作 | 当前证据和接入含义 |
| --- | --- |
| 盘后观察 A 股和 ETF | 现有标的页支持日、周、月与原价／前复权／后复权。`/market/chart` 选择服务端当下决策时点可见的已保留行情与交易日历证据，返回 `as_of`、两个 cutoff、来源快照、缺失交易日和逐根 `available_at`/`published_at`。`end_date` 界定观察区间。显示另有 MA 等指标与 ETF NAV，指标、NAV 的接口明确为 `latest_available`，严格历史回放需要另有合资格输入。[产品范围](../../apps/web/PRODUCT.md) · [正式请求](../../apps/web/src/features/instruments/api/instrument-workspace.ts#L30) · [服务端时钟与指标](../../apps/backend/src/ditto_apps/api/routes/market.py#L73) · [图表数据合同](../../apps/backend/src/ditto_apps/models/market.py#L142) · [观察页图层](../../apps/web/src/features/instruments/components/instrument-chart-view.tsx#L130) |
| 从研究证据进入标的，再回原运行 | 买卖点能从回测跳到当日标的图，页面分别标出 run 的 `as_of` 和本次行情截止。现有成交标记按日期和方向显示，同日多个事件、实际成交价、事件身份需沿来源补齐。价图和研究图共用键盘操作、光标、窗格、来源水位、缺口状态、标记点击与带身份 PNG/CSV 导出。替换底座须逐项复验这些行为。[成交下钻](../../apps/web/src/features/backtest/components/backtest-trades.tsx#L153) · [标的下钻与导出](../../apps/web/src/features/instruments/components/instrument-chart-view.tsx#L533) · [Chart Cockpit 浏览器回归](../../tests/system/chart-cockpit.spec.ts) |
| 对照多次回测、因子和基准 | 回测总览和比较、因子序列与因子评价均使用 Chart Cockpit。主要对象是固定运行已产出的净值、回撤、IC、分组及基准等序列。它们需要易比较的任意序列、单位和来源，而证券工具栏在这些页面价值有限。[回测总览](../../apps/web/src/features/backtest/components/backtest-overview.tsx#L109) · [多运行比较](../../apps/web/src/features/backtest/components/backtest-multi-run-compare.tsx#L382) · [因子图](../../apps/web/src/features/research/components/factor-series-charts.tsx#L134) · [因子比较](../../apps/web/src/features/research/components/factor-evaluation-workbench.tsx#L446) |

已确认的首轮增量是沿裸 K 和量图增加价格行为、一个可开关的 FVG、相对成交量与研究事件，据此解释确认、失效与交易证据。工作台的主节奏是盘后研究与次日计划，逐笔足迹、订单流和 Pine 编辑器的投入应有另外的日用场景和输入数据支持。[图层验证范围](2026-11-20-price-action-ict-chart-overlays.md#首轮验证建议) · [Web 产品说明](../../apps/web/PRODUCT.md)

## 三款候选的实际边界

### TradingView Lightweight Charts

- **目前最合适。** 当前锁定 `5.2.1`，上游最新 `5.3.0`。内置 K 线、折线、面积和柱图，多窗格、历史点更新、标记与价格／时间坐标映射。业务可通过 series/pane primitives 画价区、水位或证据层。锁定版已经支持价格锚定标记。官方有辅助访问、锚定文本、用户价格线等 npm 插件，现有版本满足其 peer 范围。绘图编辑器、通用指标计算与回放控制由宿主或额外组件提供。[根锁文件](../../bun.lock#L945) · [5.3.0 发布](https://github.com/tradingview/lightweight-charts/releases/tag/v5.3.0) · [官方插件发布](https://github.com/tradingview/lightweight-charts/releases/tag/plugins-2026-11-13) · [价格标记](https://tradingview.github.io/lightweight-charts/docs/5.2/api/interfaces/SeriesMarkerPrice)
- **改动聚焦到现有图表。** Chart Cockpit 已有按时间范围画底色的 primitive。FVG 增加按开始／结束日期和价格上下边界绘制的图层，计算结果及可知时点由 Ditto 提供。相对量使用既有副图；成交使用价格锚定标记、事件 ID 和可键盘访问列表。合成测试里 `{time}` 能保留缺 K 时间槽，默认折线仍连过内部缺失日。对需要断线的研究序列，应按连续有效段绘制并核对画布。当前 mock 测试只能证明喂了空点。[已有底色 primitive](../../apps/web/src/components/chart/cockpit/pane-bands.ts) · [空点映射](../../apps/web/src/components/chart/cockpit/chart-data.ts#L124) · [版本专项证据](chart-engines-2026-11-29/lightweight-charts.md)
- **署名已有可核查缺口。** Apache-2.0，TradingView 的发布说明要求 `NOTICE` 署名及用户可达页面上的链接，`attributionLogo` 可满足链接项。目前 Chart Cockpit 设为 `false`，Web 源和公开静态文件检索未见替代链接。锁版 npm 包含 `LICENSE`，专项检查未见 `NOTICE`。下一候选制品核对同版 NOTICE 和用户实际可达的署名链接。[Chart Cockpit 配置](../../apps/web/src/components/chart/cockpit/chart-cockpit.tsx#L392) · [上游署名条款](https://tradingview.github.io/lightweight-charts/docs#license-and-attribution) · [锁版 NOTICE](https://github.com/tradingview/lightweight-charts/blob/v5.2.1/NOTICE)

### LuxAlgo Vela

- **OSS 的独有收益在工作区交互。** `@luxalgo/vela 0.10.19` 提供 WebGL2 和 Canvas 2D、React 可挂载的 DOM 工作区、中文包、原生价量指标、丰富绘图和对象树、布局与同步以及版本化状态。自供 `OHLCV[]` 可离线，也有自定义 provider。单图和工作区都有回放 API。Vela 支持手点 K 线的 FVG、Order Block 等绘图工具，带编辑与触达显示。系统自动确认的 FVG 仍需 Ditto 给出定义、确认和来源。开源布局持久化有 `getState/applyState`，切标的默认保留画线，按标的和复权口径保存、恢复需要宿主实现。[0.10.19 发布包](https://registry.npmjs.org/@luxalgo%2fvela/0.10.19) · [绘图工具](https://github.com/LuxAlgo/Vela/blob/v0.10.19/docs/user/drawing-tools.md) · [工作区与持久化](https://github.com/LuxAlgo/Vela/blob/v0.10.19/docs/user/workspace.md) · [本地化](https://github.com/LuxAlgo/Vela/blob/v0.10.19/docs/user/localization.md)
- **回放与许可有两套边界。** OSS 可用 `chart.replay` 逐根步进，它按 bar 开盘毫秒定位，从已装载的历史揭示，退出恢复历史。`BarRange` 提供范围与数量，没有 Ditto 的快照／可知性字段。完整回放 UI、Footprint、TPO、订单流研究、Pine 编辑器与部分终端模块属于商业 Pro。开源核心 Apache-2.0，`NOTICE` 要求每个显示图表的页面或屏幕有可见 Vela 署名链接。可选 PineTS addon 及对应 PineTS 包是 AGPL，托管 Vela 平台的行情权益与商业脚本库为另行授权。OSS 已足够做候选试验。[回放 API](https://github.com/LuxAlgo/Vela/blob/v0.10.19/docs/user/api-reference.md#chartreplay--the-bar-replay-control-surface) · [时间范围合同](https://github.com/LuxAlgo/Vela/blob/v0.10.19/src/core/ports/MarketDataFeed.ts#L89-L103) · [OSS／Pro 功能表](https://docs.luxalgo.com/vela-pro/get-started/why-vela-pro#feature-comparison) · [Vela NOTICE](https://github.com/LuxAlgo/Vela/blob/v0.10.19/NOTICE) · [PineTS addon 元数据](https://registry.npmjs.org/@luxalgo%2fvela-pinets/0.3.5)
- **活跃且仍处于公开早期。** npm 首包于北京时间 2026 年 8 月 6 日发布，`0.10.19` 于 11 月 25 日发布。近期版本拆出 UI kit，存在导入、布局状态与渲染行为的升级成本。工作区用明确的 ESM 子路径，发布 IIFE 未暴露 `VelaWorkspace`。若进入候选，固定核心和 UI kit 版本，使用一个独立页面实测大小、键盘、图层持久化和释放。[npm 版本时间](https://registry.npmjs.org/@luxalgo%2fvela) · [升级指南](https://github.com/LuxAlgo/Vela/blob/v0.10.19/docs/user/upgrading.md) · [版本专项证据](chart-engines-2026-11-29/vela.md)

### KLineChart Pro

- **中文证券工作台开箱功能可借鉴。** Pro `0.1.1` 有简中、上海时区、行情切换、周期、指标参数、画线工具栏和截图。传入自己的 `Datafeed` 即可本地运行，示例 `DefaultDatafeed` 是可选的外部数据源。适配 `9.8.12` 的隔离环境已挂载成功。Pro 公共 API 对快照、复权切换、研究事件持久化和回放支持有限，投入主要落在宿主接入与旧壳维护。Pro 与核心均为 Apache-2.0，核心发行 `NOTICE` 同时保留 KLineChart 和 TradingView 的署名。[Pro 文档](https://pro.klinecharts.com/api.html) · [自供数据](https://pro.klinecharts.com/data-access.html) · [Pro 许可](https://github.com/klinecharts/pro/blob/v0.1.1/LICENSE) · [核心 NOTICE](https://github.com/klinecharts/KLineChart/blob/v9.8.12/NOTICE)
- **维护断层有直接运行证据。** Pro 最近公开发布在北京时间 2023 年 3 月 24 日。核心仍迭代，当前 `10.1.1`。Pro 声明 `klinecharts >=9.0.0`，和 v10 合用在 Chromium ESM 导入时因缺少 `DomPosition` 中止。因此即使包管理器安装成功也需要锁旧核心或维护 fork。锁 v9 后的独立探针还重现了 A 的请求未完成时切到 B，界面标的是 B 而底层保留 A 数据。公开实例也缺销毁方法。这些都是频繁切标的的真实接入问题。维护中的独立核心 10.x 与此 Pro 包要分开判断。[Pro 发布与依赖](https://registry.npmjs.org/@klinecharts%2fpro) · [核心发布](https://github.com/klinecharts/KLineChart/releases/tag/v10.1.1) · [迁移指南](https://klinecharts.com/guide/v9-to-v10) · [Pro 加载源码](https://github.com/klinecharts/pro/blob/v0.1.1/src/ChartProComponent.tsx#L295-L334) · [复现与边界](chart-engines-2026-11-29/klinechart-pro.md)

## 同输入隔离验证

Bun `1.3.14`，以 browser target minify、单入口无分包，gzip 使用 Node 默认设置。用 macOS arm64 Chromium `151.0.7922.34`，DPR 1、1000×600 图表容器，将 3,000 根从 2014-01-02 起跳过周末的合成日线交给各引擎。样例跨年，用相同 OHLC 和成交量，分别按 API 换算秒或毫秒。Vela 固定 Canvas 2D 并关动画。HTTP 和 WS 对外请求被拦截并计数。[各包发布元数据](https://registry.npmjs.org/lightweight-charts/5.2.1) · [Vela](https://registry.npmjs.org/@luxalgo%2fvela/0.10.19) · [Pro](https://registry.npmjs.org/@klinecharts%2fpro/0.1.1) · [v9 核心](https://registry.npmjs.org/klinecharts/9.8.12)

| 隔离入口 | JS 原始 / gzip | 浏览器观察 |
| --- | ---: | --- |
| Lightweight Charts `5.2.1`，K 线＋成交量 | 163 / 53 KiB | 载入 3,000 根后置一处 K 线空点，时间槽仍可定位，余 2,999 根有价，双窗格、TradingView 链接和销毁均通过。 |
| Vela `0.10.19` 裸图，含 `vela-ui 0.4.5` | 1,369 / 384 KiB | 离线挂载首尾日期、可见署名与销毁通过。 |
| Vela `0.10.19` 单图 Workspace ＋简中包 | 1,895 / 523 KiB | 离线挂载，倒回后剩余 10 根，单步后 9 根，退出恢复，销毁后画布清零。 |
| KLineChart Pro `0.1.1` ＋核心 `9.8.12` | 372 / 108 KiB | 另加 CSS 36 / 11 KiB。自供 Datafeed 送出 3,000 根，简中与上海时区下挂载，实例无公共销毁方法。 |

四个入口的外部请求记录与页面错误均为零。专项额外验证了 Vela 趋势线跨实例恢复和 PNG、Lightweight Charts 的实际折线连线，以及 Pro 切标的竞态。体积包含实际进口、样例与最小挂载代码。Vela 工作区与裸图功能量不同，数字衡量构建负担。Ditto 的实际 Vite 路由增量、缩放响应、长期内存、目标浏览器、生产行情和真人任务待测。[Vela 证据](chart-engines-2026-11-29/vela.md#发布制品和最小实跑) · [Lightweight Charts 证据](chart-engines-2026-11-29/lightweight-charts.md#实际运行发现) · [Pro 证据](chart-engines-2026-11-29/klinechart-pro.md#发布包实测)

仓库门槛是首屏 JS gzip ≤300 KiB、CSS gzip ≤120 KiB、任一原始 chunk ≤500 KiB。截至本次检查，本机已存在 `5d9bfc04f5a034395b2a6e6c403d885046066640` 的 Web 制品，重跑预算脚本得到首屏 JS 181.96 KiB、CSS 28.44 KiB、最大 chunk 379.97 KiB。Vela 的隔离 JS 结果使首屏直载缺乏可行依据。独立路由仍须验证真实分包及最大 chunk 门槛，并同时记录首次进入该页的加载成本。[构建预算](../../apps/web/scripts/check-build-budget.mjs#L13) · [Vite 路由分包](../../apps/web/vite.config.ts#L86)

## 混用的触发条件与验证顺序

1. **沿现有图表做首轮个股研究。** 用一个固定股票样例画 FVG 及相对量，加入带实际价格的成交与图外事件列表。固定证据重开时读取原始数据版本和截止。正式图表的 `end_date` 和图上回测水位仅支持观察与下钻，历史研究应从可重开的固定版本读行情、指标与事件。每一步按 `available_at`、发布截止和事件确认时点放行，验证未来 bar 和迟到修订只在允许时点出现。区分停牌、行情缺失和节假日，成交用形状和文字辅助识别买卖方向。[PIT 合同](../../.agents/skills/ditto-pit-safety/references/pit-contract.md) · [标的图合同](../../apps/backend/src/ditto_apps/models/market.py#L142) · [回测水位与行情源的区别](../../apps/web/src/features/instruments/components/instrument-chart-view.tsx#L533)
2. **确认高级工作区有独立价值再对测 Vela。** 用一个含停牌和除权的 A 股样例及一个跨节假日的 ETF，完成「开固定候选 → 切复权与周期 → 画线 → 保存并重开 → 多图逐根回看 → 点击事件回原证据」。两个实现使用同一 Ditto 数据和研究事件，测从入口到解释结果的时间、错误／重做及回退。保留红涨绿跌、人民币单位与上海交易日，核对图中、键盘列表及 PNG/CSV 的价格、标的、时间和来源一致。Vela 的回放时钟只用于交互推进，历史输入依 Ditto 的可见性规则。另核实断网、切换竞态、挂载销毁、两个标签页状态和实际路由大小。[Vela 回放与状态](https://github.com/LuxAlgo/Vela/blob/v0.10.19/docs/user/workspace.md) · [Ditto 验收边界](../../apps/web/PRODUCT.md#产品验收与放行)
3. **仅在验证结果支持时按用途混用。** 普通行情与研究证据页复用 Chart Cockpit。单独的高级标的工作区只加载 Vela，使用现有 typed API 和 feature view model，布局和手绘状态绑定标的及复权口径。回测和策略决策的权威证据继续来自 Ditto，界面需要能回到来源运行。先让同题实际操作证明省掉了重要的重复工作，再承担两个引擎的维护；优先采用现有的视图模型接缝，等出现真实共用需求再评估进一步抽象。[前端架构](../../apps/web/docs/engineering/frontend-architecture.md) · [现有技术选型](2026-11-20-ditto-web-components-and-stack.md)
