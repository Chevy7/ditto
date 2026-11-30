# KLineChart Pro 与 Ditto 的接入边界

2026-11-29（北京时间） · npm 发布包、固定标签源码与隔离 Chromium 复验

**建议保留为中文行情工作台的交互参考。** Pro 已提供常见画线、技术指标和周期工具栏。它的当前发布以旧版核心为实际运行前提，选用这一组合仍要接管标的切换、绘图保存、复权、证据导出及 React 卸载。Ditto 已确认的日线、相对成交量、FVG 和买卖证据可以继续从既有 Chart Cockpit 延伸。若未来专门研究 KLineChart，当前核心 10.x 值得单列为渲染层候选，其工作台需要 Ditto 自己组装。 [个股图层裁定](../../evidence/734-local-handoff/local-tickets/local-056.md#2026-11-20-resolution) · [Chart Cockpit](../../../apps/web/src/components/chart/cockpit/chart-cockpit.tsx) · [核心 V9 到 V10 迁移说明](https://klinecharts.com/guide/v9-to-v10)

## 版本、许可与维护

| 层 | 本次核实 |
| --- | --- |
| `@klinecharts/pro` | npm `latest` 为 `0.1.1`，北京时间 2023-03-24 发布，发布包 Git SHA 与 `v0.1.1` 标签吻合，均为 `ff43b5d`；GitHub 默认分支最近可见提交为北京时间 2023-05-05。发布清单列出 `lodash`、`solid-js`，核心是声明过宽的 peer `klinecharts >=9.0.0`。Pro 的发行构建将 `klinecharts` 保留为外部依赖。 [Pro npm 元数据](https://registry.npmjs.org/@klinecharts%2Fpro) · [Pro 发布](https://github.com/klinecharts/pro/releases/tag/v0.1.1) · [默认分支提交记录](https://api.github.com/repos/klinecharts/pro/commits?per_page=1) · [Pro 构建配置](https://github.com/klinecharts/pro/blob/v0.1.1/vite.config.ts#L8-L17) |
| `klinecharts` 核心 | 最新 9.x 稳定发布为 `9.8.12`（北京时间 2024-12-23），当前 npm `latest` 为 `10.1.1`（北京时间 2026-11-17）。核心 10.x 独立迭代，多 Y 轴、加载与订阅、覆盖物及指标 API 应按 10.x 指南判断。 [核心 npm 元数据](https://registry.npmjs.org/klinecharts) · [核心发布](https://github.com/klinecharts/KLineChart/releases/tag/v10.1.1) · [V9 到 V10 迁移说明](https://klinecharts.com/guide/v9-to-v10) |
| 发行许可 | 两个包均为 Apache-2.0。Pro 发行包含 `LICENSE`，两个受测核心包均含 `LICENSE` 和 `NOTICE`，核心 `NOTICE` 同时列出 KLineChart 与 TradingView Lightweight Charts 的版权署名。随分发保留相应文本，数据来源与使用权由接入方另行核实。 [Pro 许可](https://github.com/klinecharts/pro/blob/v0.1.1/LICENSE) · [核心许可](https://github.com/klinecharts/KLineChart/blob/v10.1.1/LICENSE) · [核心 NOTICE](https://github.com/klinecharts/KLineChart/blob/v10.1.1/NOTICE) |

核心 `10.1.1` 满足 Pro 的 peer 声明，却无法加载 Pro 的 ESM。发布包从核心导入 `DomPosition` 运行时枚举，10.x 只有同名类型。即使解决模块导入，Pro 源码还直接使用 10.x 已移除的 `loadMore`、`applyNewData`、`applyMoreData`、`updateData` 与 `setPriceVolumePrecision`。修复范围跨 Pro 数据接入、坐标、工具栏事件和样式，依赖版本约束只解决安装解析。 [Pro 发布包](https://registry.npmjs.org/@klinecharts/pro/-/pro-0.1.1.tgz) · [Pro 数据加载实现](https://github.com/klinecharts/pro/blob/v0.1.1/src/ChartProComponent.tsx#L234-L333) · [核心迁移说明](https://klinecharts.com/guide/v9-to-v10)

## Pro 实际提供的工作台能力

| 工作 | `0.1.1` 已核实的接口与限度 |
| --- | --- |
| 中文价量和技术指标 | 默认 `zh-CN`、`Asia/Shanghai`、主图 `MA`、副图 `VOL`，可配置标的、周期列表、主题、精度。内建指标可从工具栏增删和调整参数；主图价格轴支持普通、百分比和对数切换，副图拥有自己的窗格。Pro 公开接口提供少量 getter/setter，独立多 Y 轴属于核心 10.x 的公开能力。 [Pro 初始化默认值](https://github.com/klinecharts/pro/blob/v0.1.1/src/KLineChartPro.tsx#L35-L79) · [图表设置](https://github.com/klinecharts/pro/blob/v0.1.1/src/widget/setting-modal/data.ts#L17-L71) · [公开类型](https://github.com/klinecharts/pro/blob/v0.1.1/src/types.ts#L45-L74) · [核心多轴迁移](https://klinecharts.com/guide/v9-to-v10) |
| 手工绘图 | 工具栏有单线、多线、圆和多边形、斐波那契、浪形，以及磁吸、锁定、隐藏和清除。工具调用内部核心 `createOverlay/overrideOverlay/removeOverlay`。公开 Pro 接口没有读取、序列化或恢复绘图的入口，也没有可靠读回视窗或完整工作区的接口。网页刷新后要重开同一标的、口径、日期和原绘图，需要改造封装或直接使用核心叠加 API。 [画线工具栏](https://github.com/klinecharts/pro/blob/v0.1.1/src/widget/drawing-bar/index.tsx#L36-L110) · [工具回调](https://github.com/klinecharts/pro/blob/v0.1.1/src/ChartProComponent.tsx#L559-L566) · [Pro API](https://pro.klinecharts.com/api.html) |
| 自供 A 股与 ETF 数据 | 构造器必传 `Datafeed`，接入 `searchSymbols`、`getHistoryKLineData(symbol, period, from, to)`、`subscribe`、`unsubscribe` 即可。OHLC 是数值字段，时间戳用毫秒。Pro 提供的 `DefaultDatafeed` 是显式选择的 Polygon HTTP 与 WebSocket 实现，`unsubscribe` 在该版本为空。自供数据使用本地脚本、CSS（字体为内联资源）及本地 `symbol.logo` 或无 logo 时可离线。 [数据接入](https://pro.klinecharts.com/data-access.html) · [数据结构](https://pro.klinecharts.com/data-description.html) · [Polygon 实现](https://github.com/klinecharts/pro/blob/v0.1.1/src/DefaultDatafeed.ts#L25-L94) · [标的 logo](https://github.com/klinecharts/pro/blob/v0.1.1/src/widget/period-bar/index.tsx#L72-L77) |
| 复权、空缺与回放 | Pro 公共查询参数只有标的、周期和时间区间，无复权、发布截止、版本与快照参数。首个区间按浏览器时钟和周期倒推 500 单位，向左滚动续取，公开接口未提供回放时钟或逐根揭示控制。Ditto 若接入，要由应用选择原始／前复权／后复权、限制数据可知范围并接管分页与播放。停牌和真实缺口由应用按交易日历显式处理。 [Pro 数据与配置类型](https://github.com/klinecharts/pro/blob/v0.1.1/src/types.ts#L17-L58) · [Pro 区间计算和请求](https://github.com/klinecharts/pro/blob/v0.1.1/src/ChartProComponent.tsx#L123-L172) · [首次加载与订阅](https://github.com/klinecharts/pro/blob/v0.1.1/src/ChartProComponent.tsx#L308-L333) · [Ditto 复权与行情查询](../../../apps/web/src/features/instruments/components/instrument-chart-view.tsx#L110-L156) |
| 净值、基准、回撤和研究事件 | Pro 的主入口围绕一个标的的 OHLC、内置或注册的指标、副图和手动画线。`area` 是主图蜡烛的样式选项，公开 Pro API 不提供独立的任意数列、时点断口、逐事件定位或证据导出的契约。通过自定义核心指标和叠加可开发 FVG、相对成交量和点位；图层的价格界、确认时刻、规则版本、来源、导出和点选下钻依然由 Ditto 负责。Pro 有内建 JPEG 截图，对照 Ditto 现存的带身份 PNG/CSV 还有接入成本。 [Pro 图表样式](https://github.com/klinecharts/pro/blob/v0.1.1/src/widget/setting-modal/data.ts#L17-L30) · [Pro 公开接口](https://github.com/klinecharts/pro/blob/v0.1.1/src/types.ts#L61-L74) · [Pro 图像导出](https://github.com/klinecharts/pro/blob/v0.1.1/src/ChartProComponent.tsx#L542-L551) · [Ditto 导出](../../../apps/web/src/components/chart/cockpit/chart-cockpit.tsx#L755-L804) |
| React 生命周期 | Pro 由命令式类将 Solid 工作台渲染到 HTMLElement，类构造器没有保存 `render` 返回的 disposer，公共实例也没有 `destroy`／`dispose`。内部 `onCleanup` 能去掉 resize 监听并销毁核心，但调用方没有公共入口触发，内部清理也未调用 Datafeed `unsubscribe`。历史窗口的 `await` 缺少错误恢复和 stale-response 校验。要进入 React 路由，需能证明挂载、卸载、回开与相邻查询身份有效。 [Pro 构造与公开方法](https://github.com/klinecharts/pro/blob/v0.1.1/src/KLineChartPro.tsx#L35-L79) · [卸载和加载实现](https://github.com/klinecharts/pro/blob/v0.1.1/src/ChartProComponent.tsx#L295-L334) |

## 发布包实测

从官方 registry 下载三个完整包，校验 `dist.integrity`。使用 Playwright `1.62.1` 的 Chromium `151.0.7922.34`，在隔离浏览器上下文用 import map 加载发布 ESM 和 CSS，替换核心 ESM 的 `process.env.NODE_ENV` 为 `production`，拦截外部 HTTP 和 WebSocket。数据为内存中的 150 根合成日线。该探针只评估发布包兼容性和局部行为，不代表 Ditto 生产集成或性能排名。 [Pro 发行包](https://registry.npmjs.org/@klinecharts/pro/-/pro-0.1.1.tgz) · [核心 9.8.12 发行包](https://registry.npmjs.org/klinecharts/-/klinecharts-9.8.12.tgz) · [核心 10.1.1 发行包](https://registry.npmjs.org/klinecharts/-/klinecharts-10.1.1.tgz)

- **Pro `0.1.1` + 核心 `10.1.1`**：模块在初始化数据源前报错 `does not provide an export named 'DomPosition'`。
- **Pro `0.1.1` + 核心 `9.8.12`**：默认中文及 `Asia/Shanghai`，绘出 10 个画布，核心读到 150 根已交付日线，未产生外部 HTTP／WebSocket 请求。公开实例的 `destroy`、`dispose` 均为 `undefined`。
- **切标的复现**：挂载时延迟 A 的历史请求，期间调用 `setSymbol(B)`，再放行 A。`getSymbol()` 返回 B，实际请求和订阅只针对 A，核心仍保留 A 的 150 根和首根收盘价 9.2。官方源码中的 `loading` 分支与观测结果一致。 [标的切换实现](https://github.com/klinecharts/pro/blob/v0.1.1/src/ChartProComponent.tsx#L300-L334)
- **语言切换复现**：从默认 `zh-CN` 调用 `setLocale('en-US')` 后，`getLocale()` 返回 `en-US`，工具栏仍出现中文「指标」。当前封装部分弹窗和工具栏消费初始 props；默认中文可用，实时切换未完整传播。 [语言切换及组件属性](https://github.com/klinecharts/pro/blob/v0.1.1/src/ChartProComponent.tsx#L426-L448) · [工具栏属性](https://github.com/klinecharts/pro/blob/v0.1.1/src/ChartProComponent.tsx#L529-L561)
- **体积记录**：发布文件单独 gzip，Pro ESM `62.2 KiB`、CSS `11.1 KiB`、核心 `9.8.12` ESM `85.7 KiB`，文件合计约 `159.0 KiB`；核心 `10.1.1` ESM `104.4 KiB`。源码压缩、tree shaking、分包和 Ditto 实际网络传输需按同构建条件测。

## 对 Ditto 的取舍

KLineChart Pro 有价值的部分是中文证券价量交互和丰富的预制画线。当前主工作流需要的是共用时间坐标、独立非价格序列、固定输入复盘、可验证的来源与交易事件，外加对 React 生命周期和缺口的明确控制。用 Pro 替换已有 Chart Cockpit 会优先消耗精力在封装修补，且画线重开与可知时点仍需重新实现。确有独立中文画线工作台需求时，先用当前核心 10.x 验证一页价量、稳定绘图身份与保存恢复，再决定是否复用其能力。 [现有产品范围](../../../apps/web/PRODUCT.md) · [核心数据加载](https://klinecharts.com/guide/data-integration) · [核心迁移说明](https://klinecharts.com/guide/v9-to-v10)
