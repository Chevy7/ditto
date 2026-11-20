# Ditto Web 组件与技术栈选型调研

日期 2026-11-20。本文用上游正式文档、许可文本和对应版本源码核对选型。产品案例用于检验任务和呈现方式，组件能力依据各组件的公开资料判断。

**建议沿用 React、TypeScript、Vite 和现有设计系统。** 普通短表使用语义表格，密集网格按任务验证 AG Grid Community，财务时间序列复用 Lightweight Charts，市场分块图先验证 Recharts Treemap。新旧视图用共同的业务契约和设计语义支撑，分别验证呈现与交互。依赖基线按根锁文件核对，React 19.2.8、Vite 8.3.4、AG Grid Community 35.3.1、Lightweight Charts 5.2.1、Recharts 3.10.1。[Web 依赖](../../apps/web/package.json) · [根锁文件](../../bun.lock)

## 应用框架与界面组件

| 方案 | 已核对能力 | 对 Ditto 的判断 |
| --- | --- | --- |
| React/Vite + Tailwind + Radix | Vite 的生产构建输出静态资源。Radix Primitives 以 MIT 许可提供无样式组件，对组件语义、焦点和键盘操作提供默认行为。[Vite 指南](https://vite.dev/guide/) · [Radix Primitives](https://www.radix-ui.com/primitives) · [可访问性](https://www.radix-ui.com/primitives/docs/overview/accessibility) · [Radix 许可](https://github.com/radix-ui/primitives/blob/main/LICENSE) | 沿用现有技术栈。深色工作台的排版和数字密度由 Graphite 语义变量控制。下拉、菜单、弹层等沿用已有组件，并在实际组合后复核名称、Tab 顺序、焦点返回和错误反馈。只有交付形态出现明确的服务端渲染要求时，再评估框架层方案。 |
| shadcn/ui | 以 MIT 许可分发可直接编辑的组件源码，当前官方同时提供 Base UI 和 Radix 方向。[组件分发说明](https://ui.shadcn.com/docs) · [两种基础组件方案](https://ui.shadcn.com/docs/changelog/2026-07-base-ui-default) · [shadcn 许可](https://github.com/shadcn-ui/ui/blob/main/LICENSE.md) | 适合参考缺失控件的结构与交互。使用前逐项核对它的基础组件、额外依赖和焦点行为，再纳入本地组件与 Graphite 变量。 |
| Material UI / MUI X | Material UI 是提供 Material Design 默认风格的 MIT 套件，主题可自定义，默认样式引擎为 Emotion。MUI X Community 是 MIT，高级功能另有 Pro/Premium 许可。[Material UI](https://mui.com/material-ui/) · [默认依赖](https://mui.com/material-ui/getting-started/installation/) · [主题](https://mui.com/material-ui/customization/theming/) · [MUI X 许可边界](https://mui.com/x/introduction) | 它的价值是成套控件和统一主题。Ditto 本轮优先验证分类筛选、报告对比和证据定位，现有 Graphite、Radix 与专用网格已覆盖这些任务的基础控件。仅在一组生产必需控件出现同类缺口时考虑整套方案。 |

## 表格与研究工作台

Ditto 当前有语义化 HTML 的 DataTable 和 AG Grid 封装 DittoGrid。此次在产品工作面中未找到 DittoGrid 的直接调用，是否启用先看 Markets 长表的列操作、渲染规模和回到原行的验收。Research 指标对照继续以简单表格或指标布局为起点。[DataTable](../../apps/web/src/components/data/data-table/data-table.tsx) · [DittoGrid](../../apps/web/src/components/data/dittogrid/ditto-grid.tsx)

| 方案 | 已核对能力和边界 | 建议 |
| --- | --- | --- |
| AG Grid Community | MIT。支持客户端行模型、分块加载的 Infinite Row Model、基础排序和筛选、行列虚拟化。带服务端分组和聚合的 Server-Side Row Model、单元格范围选择、内建透视表和 Excel 导出属于 Enterprise。官方说明虚拟化和 DOM 行列顺序会影响读屏，建议考察 `ensureDomOrder` 和分页。[Community 许可](https://www.ag-grid.com/eula/community/) · [功能分级](https://www.ag-grid.com/react-data-grid/community-vs-enterprise/) · [行模型](https://www.ag-grid.com/react-data-grid/row-models/) · [单元格范围](https://www.ag-grid.com/react-data-grid/cell-selection/) · [读屏说明](https://www.ag-grid.com/react-data-grid/accessibility/) | 保留给筛选结果、交易记录及需要排序和列操作的长表。验收时实测键盘进入表格、筛查、打开一行和返回原处。短版双回测指标对照优先评估语义化 HTML 表格。 |
| TanStack Table + TanStack Virtual | 两套 MIT 工具。Table 管理排序、筛选等表格状态，渲染和键盘语义由应用负责。虚拟滚动由可选的 Virtual 提供，Table 自身没有内建虚拟化。[Table 概览](https://tanstack.com/table/latest/docs/overview) · [虚拟化指南](https://tanstack.com/table/v8/docs/guide/virtualization) · [Table 许可](https://github.com/TanStack/table/blob/main/LICENSE) · [Virtual 许可](https://github.com/TanStack/virtual/blob/main/LICENSE) | 只有某张已确认的核心表格需要自定义混合行、单元格焦点或不同语义，而且现有 Grid 和普通表格均无法通过任务验收时，再做同数据的局部对比。选择 headless 方案时，要一起评估 DOM、键盘焦点、页外行数及排序说明的实现。[WAI-ARIA 网格模式](https://www.w3.org/WAI/ARIA/apg/patterns/grid/) |

## 量价与研究标注

| 方案 | 已核对能力和边界 | 建议 |
| --- | --- | --- |
| Lightweight Charts | Apache 2.0。支持多窗格、逻辑时间范围、序列事件标记和自定义绘制 primitives。上游要求保留 `NOTICE` 署名并提供 TradingView 链接，`attributionLogo` 可以满足链接一项。[许可与署名](https://tradingview.github.io/lightweight-charts/docs#license-and-attribution) · [当前依赖版本 NOTICE](https://github.com/tradingview/lightweight-charts/blob/v5.2.1/NOTICE) · [链接选项](https://tradingview.github.io/lightweight-charts/docs/api/interfaces/LayoutOptions#attributionlogo) · [窗格](https://tradingview.github.io/lightweight-charts/docs/panes) · [时间轴](https://tradingview.github.io/lightweight-charts/docs/time-scale) · [标记](https://tradingview.github.io/lightweight-charts/examples/markers-and-lines/series-markers) · [自定义绘制](https://tradingview.github.io/lightweight-charts/docs/plugins/series-primitives) | 复用 K 线、成交量和日期光标。用事件标记显示点位，用自定义图层显示经确认的区间。图外提供可键盘访问的标记列表，展示类型、日期、价格、规则及来源。策略信号和规则时间语义由 Ditto 定义。 |
| Apache ECharts | Apache 2.0，提供 Canvas 与 SVG 渲染。ARIA 描述和纹理可配置，大规模场景下应按代表数据选择渲染器。[许可](https://github.com/apache/echarts/blob/master/LICENSE) · [Canvas 与 SVG](https://echarts.apache.org/handbook/en/best-practices/canvas-vs-svg/) · [无障碍配置](https://echarts.apache.org/handbook/en/best-practices/aria/) | 作为通用可视化备选。只有现有时间坐标、窗格或绘制拓展无法满足经验证的研究任务，才用同数据核对时间对齐、选择上下文和替代访问，再比较是否值得引入。 |
| TradingView Advanced Charts | 提供内建绘图工具，接入方通过 API 连接自己的数据。官方公开许可范围为公司公开项目，不面向个人使用或测试，源码也不开放。[绘图工具](https://www.tradingview.com/advanced-charts/) · [官方许可问答](https://www.tradingview.com/free-charting-libraries/) | 对本地优先个人工作站不列为本轮选型。将双向定位标记和原始量价证据作为可参考的研究交互。 |

共用 Chart Cockpit 当前显式设置 `attributionLogo: false`，在 Web 源码中检索未找到替代的 TradingView 链接。改版验收应核对候选制品的用户可达链接和 NOTICE 署名。可评估让标志可访问，或由应用提供统一而易发现的链接。[Chart Cockpit 源码](../../apps/web/src/components/chart/cockpit/chart-cockpit.tsx#L392) · [链接要求](https://tradingview.github.io/lightweight-charts/docs/api/interfaces/LayoutOptions#attributionlogo)

## 市场行业与成分股分块图

| 方案 | 已核对能力和边界 | 判断 |
| --- | --- | --- |
| Recharts Treemap | 现有 MIT 依赖。Treemap 接收层次数据，支持 SVG 自定义节点和嵌套点击。锁定版源码中未发现 Treemap 暴露 `accessibilityLayer`，应在候选浏览器中单测图外路径。[Treemap API](https://recharts.github.io/en-US/api/Treemap/) · [锁定版实现](https://github.com/recharts/recharts/blob/v3.10.1/src/chart/Treemap.tsx) · [MIT 许可](https://github.com/recharts/recharts/blob/main/LICENSE) | 首选验证。用应用层同步图、行业选择和可排序的成分表，覆盖细小矩形、键盘操作以及锚点恢复。 |
| d3-hierarchy | Treemap 布局返回矩形坐标，可配置分块算法和间距。v3.1.2 包声明 ISC。渲染、提示、交互及可访问性语义由应用提供。[Treemap 布局](https://d3js.org/d3-hierarchy/treemap) · [包许可声明](https://github.com/d3/d3-hierarchy/blob/v3.1.2/package.json) | 若问题集中在块排布、间距和稳定过渡，可先验证同输入下的分块质量。仅在算法调整足以解题时考虑这条路径。 |
| ECharts Treemap | `leafDepth` 提供节点下钻，数值数组可使面积和颜色分别映射。渲染可选 Canvas 或 SVG。[Treemap 选项](https://github.com/apache/echarts-doc/blob/master/en/option/series/treemap.md) · [渲染器说明](https://echarts.apache.org/handbook/en/best-practices/canvas-vs-svg/) | 若图元密度、重排或下钻是实测瓶颈，用同一数据集与 Recharts 对比。键盘和读屏仍走能完成同一任务的行业和成分表。 |

同一观察日、同一成分范围下，行业分块与表格共用数据。面积默认成交额，可切换为流通市值，颜色对应涨跌幅。涨跌幅同时用带符号的数值和图例说明，缺数状态可辨认。以一份全市场盘后快照和一份单行业快照验证首次可交互、切换面积、进入行业、回退和表图对齐。记录典型桌面上的耗时与标签可辨识问题。较小矩形的标的通过列表同样可以查找、打开和返回。[WCAG 颜色使用准则](https://www.w3.org/WAI/WCAG22/Understanding/use-of-color.html)

## 何时考虑新增依赖

先记录现有组件在哪项已确认任务里复现失败，例如网格的键盘与读屏路径、行情图证据的时间对齐、或全市场分块交互。在同数据、同目标浏览器和同终点操作下做小样比较。对比结果应包括行为、许可与署名、现有 Web 制品体积预算、新旧界面表现和回退方式。只有候选实际解决缺口并取得生产依赖授权时，再提出锁文件与集成变更。视觉改版首先以任务能够读懂、能够操作、能够恢复为验收依据。

## Ditto 的运行时与双版落地

Ditto 的本地研究界面由 React、TypeScript、Vite 和 TanStack Router 运行，同身份的 FastAPI 通过 OpenAPI 供数。TanStack Query 管服务端状态，Zustand 已持久化主题和密度等本地偏好。现有产品任务依赖当前对象、固定发布、操作恢复和精确制品身份。就这些需求，现栈已提供所需的客户端运行时。Next.js 也支持静态导出，其运行时服务能力需单独部署，对当前本地、交互密集的工作面没有明确的功能收益。沿用 Bun、uv 和既有发布合同。[Web 依赖](../../apps/web/package.json) · [Web 边界](../../apps/web/AGENTS.md) · [发布 ADR](../adr/0010-polyglot-monorepo.md) · [Vite 生产构建](https://vite.dev/guide/build.html) · [Next.js 静态导出](https://nextjs.org/docs/app/guides/static-exports)

- **版式状态。** 同一业务路由和数据读取，版本放在界面偏好层，查询键继续按业务身份、数据时点与参数定义。切换保留输入、选中、排序、筛选或正在核对的对象。切版本自身不触发业务写入。现有 Zustand 界面偏好可承接长期选择。回测比较当前使用标签页的 `sessionStorage`，新对照页需要取得原页已经选好的有序运行集合，并经原读取及权限路径显示。临时版式选择限定在对照页。首批浏览器验收实际打开第二页并核对运行集合、刷新、回程和常用版。[界面偏好](../../apps/web/src/features/shell/hooks/use-ui-preferences.ts) · [回测比较选择](../../apps/web/src/features/backtest/hooks/use-backtest-comparison.ts) · [双标签页对照验收](../design/2026-11-19-ditto-workstation-ux-plan.md#双标签页对照验收)
- **构建和验证。** 复用同候选浏览器旅程与既有 Vite 构建预算，首批检查初始脚本、CSS、字体和最高单块大小。专用渲染按页面加载。组件通过键盘焦点、中文长名称、密集行、状态语义及同对象切换验收。热力图在代表性机器上用冻结的全范围样本记录冷开到可用、面积切换、悬停、下钻返回及键盘读数，候选使用同数据、视口和交互。浏览器结果会用于选型。[构建预算](../../apps/web/scripts/check-build-budget.mjs) · [回测比较系统旅程](../../tests/system/backtest-multi-run.spec.ts) · [实施验收](../evidence/734-local-handoff/local-tickets/local-058.md#testing-decisions)
