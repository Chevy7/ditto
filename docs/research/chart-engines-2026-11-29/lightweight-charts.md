# TradingView Lightweight Charts 在 Ditto 的适用边界

2026-11-29（Asia/Shanghai） · 仓库基线 `af511bd0db2a4c421dd8141a54020d57ff5d71e5` · 官方发布、源码、npm 包与一次离线 Chromium 探针。

**建议继续用现有 Chart Cockpit 支撑正式标的图及研究结果。** 已裁定的裸 K、成交量、FVG 价区、相对量、研究事件与逐根回放可沿现有序列和插件接口实现。确认时间、实际可见快照、回放游标和证据回链由 Ditto 提供。完整绘图编辑、跨图工作区和可重开的大量手工对象形成日用工作时，再与 Vela 等有成套能力的候选用同一任务比较。 [现有图层裁定](../../design/2026-11-19-ditto-workstation-ux-plan.md#统一迭代计划) · [插件开发](https://tradingview.github.io/lightweight-charts/docs/plugins/intro)

## 版本、发布包和维护

- Web manifest 声明 `^5.1.0`，根锁定 `5.2.1`，依赖为 `fancy-canvas@2.1.0`。npm 的 `latest` 是 `5.3.0`（2026-11-10），`5.2.1` 于 2026-08-12 发布。GitHub 仓库 2019-05-24 建立，2026-11-27 仍有推送。5.3.0 增加价格线命中宽容度、改曲线插值、统一生产构建对 `YYYY-MM-DD` 日字符串的校验等。Ditto 已将交易日映射为 UTC 0 点的 Unix 秒，该字符串修正对现有路径没有直接收益。 [Web manifest](../../../apps/web/package.json#L52) · [根锁文件](../../../bun.lock#L945) · [GitHub 仓库元数据](https://api.github.com/repos/tradingview/lightweight-charts) · [npm 发布元数据](https://registry.npmjs.org/lightweight-charts) · [5.3.0 发布](https://github.com/tradingview/lightweight-charts/releases/tag/v5.3.0) · [Ditto 日期映射](../../../apps/web/src/features/instruments/lib/chart-mapping.ts#L9)
- 从 npm 下载二版 tarball，在内存解包并以 Python `gzip.compress(..., mtime=0)`（默认级别 9）压缩分发文件。5.2.1 tarball SHA-512 与根锁记录相符。prod ESM 之外，standalone prod ESM 已包含 fancy-canvas。以下为分发文件字节，实际 Vite chunk、首次挂载、拖动帧时与内存有待同输入测量。 [5.2.1 包](https://registry.npmjs.org/lightweight-charts/-/lightweight-charts-5.2.1.tgz) · [5.3.0 包](https://registry.npmjs.org/lightweight-charts/-/lightweight-charts-5.3.0.tgz) · [构建模式](https://tradingview.github.io/lightweight-charts/docs#build-variants)

| 发布版本 | prod ESM raw／gzip | standalone prod ESM raw／gzip |
|---|---:|---:|
| 5.2.1 | 189,213／60,281 B | 197,827／62,019 B |
| 5.3.0 | 189,919／60,608 B | 198,505／62,327 B |

- SDK 是 ES2020 的客户端 TS/JS 图表库。React 用 DOM 容器、effect 创建和 cleanup 销毁，现有接入已经完成生命周期、主题和联动。独立产物本地打包即可承载自供数据。历史向左加载可通过可见范围订阅和 `barsInLogicalRange` 触发应用请求。 [官方运行与构建要求](https://tradingview.github.io/lightweight-charts/docs#requirements) · [React 教程](https://tradingview.github.io/lightweight-charts/tutorials/react/advanced) · [5.2.1 范围接口](https://github.com/tradingview/lightweight-charts/blob/v5.2.1/src/api/iseries-api.ts#L86-L110) · [当前 React 接入](../../../apps/web/src/components/chart/cockpit/chart-cockpit.tsx#L386)

## 接口与 Ditto 的实际接入

| 任务 | 5.2.1 接口与 Ditto 落点 |
|---|---|
| 标的与回测 | 同一实例多窗格共享时间轴。蜡烛、直方图、线、面积等序列和左右轴足以承载价量、基准、净值、回撤和因子。Chart Cockpit 已服务标的、回测概览、多运行比较、因子序列及因子评价工作台。 [5.2 窗格](https://tradingview.github.io/lightweight-charts/docs/5.2/panes) · [标的图](../../../apps/web/src/features/instruments/components/instrument-chart-view.tsx#L524) · [回测概览](../../../apps/web/src/features/backtest/components/backtest-overview.tsx#L109) · [多运行比较](../../../apps/web/src/features/backtest/components/backtest-multi-run-compare.tsx#L382) · [因子评价](../../../apps/web/src/features/research/components/factor-evaluation-workbench.tsx#L468) |
| 价位矩形与事件 | 用 `ISeriesApi.attachPrimitive` 将 FVG 矩形绑定蜡烛的价轴和时间轴。官方 Rectangle 示例直接给出价和时间坐标变换参考。Ditto 的现有 `CockpitBand` 只有起止时间，适合回撤等全窗格底色。业务若要求点击区间、显示确认/回补证据，仍需应用层事件身份、命中与详情。 [5.2.1 Rectangle 源码](https://github.com/tradingview/lightweight-charts/blob/v5.2.1/plugin-examples/src/plugins/rectangle-drawing-tool/rectangle-drawing-tool.ts) · [Series primitive](https://tradingview.github.io/lightweight-charts/docs/5.2/plugins/series-primitives) · [当前 Band 和 Marker 类型](../../../apps/web/src/components/chart/cockpit/chart-cockpit.tsx#L107) |
| 相对量和日线指标 | 使用现有主图线或副图直方图，维持当前由服务端提供 MA、Donchian、MACD、RSI、ATR 序列的原则。给后台产出的相对量或 FVG 事件留可核对的参数、窗口、输入版本和可知时间。 [现有指标查询](../../../apps/web/src/features/instruments/components/instrument-chart-view.tsx#L140) · [当前主副图渲染](../../../apps/web/src/components/chart/cockpit/chart-cockpit.tsx#L552) |
| 成交证据 | 核心事件标记支持相对 K 线和指定价位。`SeriesMarkerPrice` 提供 `price` 及 `atPriceTop`／`atPriceBottom`／`atPriceMiddle`。目前 Ditto 标记仅带 id、时间、买卖方向及标签，画在 bar 上下。点击逻辑按时间取该日第一条；同日多笔和真实成交价都需要应用层补齐，点击回链应带事件身份。 [5.2 价格标记](https://tradingview.github.io/lightweight-charts/docs/5.2/api/interfaces/SeriesMarkerPrice) · [事件点击](../../../apps/web/src/components/chart/cockpit/chart-cockpit.tsx#L451) · [当前标记派送](../../../apps/web/src/components/chart/cockpit/chart-cockpit.tsx#L626) |
| 时间、截点与回放 | UTC 秒或 `BusinessDay` 适合作为渲染时间键，最终用交易日日历刻画 A 股休市和缺行情。核心 `setData` 消费升序数据，`update` 追加或更新尾部，`pop` 撤尾；没有随产品提供数据、逐根回放 UI、指标脚本计算和快照会话的 API。逐根回放只喂当步可见序列与标注；跳步重设相应数据，避免把全量数据先装入再以视口裁切。 [5.2 时间轴](https://tradingview.github.io/lightweight-charts/docs/5.2/time-scale) · [时区](https://tradingview.github.io/lightweight-charts/docs/time-zones) · [5.2.1 数据 API](https://github.com/tradingview/lightweight-charts/blob/v5.2.1/src/api/iseries-api.ts#L144-L203) · [产品差异](https://tradingview.github.io/lightweight-charts/docs/5.2/product-comparison) |
| 交互与无障碍 | Ditto 已做键盘平移缩放、框选、主题语义、读数、缺口、水位与 PNG/CSV 身份导出。混用时这些行为需要另验。跨实例联动当前用 LWC 的逻辑索引和时间；跨引擎时应交换规范交易日或绝对时间区间，由各引擎投影自身索引。 [Chart Cockpit 合同](../../../apps/web/src/components/chart/cockpit/chart-cockpit.tsx#L45) · [现有联动](../../../apps/web/src/components/chart/cockpit/cockpit-link.ts#L3) · [浏览器系统用例](../../../tests/system/chart-cockpit.spec.ts#L29) |

现有标的图的底层查询以服务端 `now` 读可见行情。回测下钻时图中水位可带回测时间，导出明确采用本次实际行情的 `as_of`。严格回放需要以固定行情及日历快照、可知/发布截止、复权和规则版本供数。FVG 画出来的起点可以落在历史 bar，首次可见受第三根完整 bar 和实际可知时间约束。研究事件、计划与真实或模拟成交分别保留原证据。 [行情入口](../../../apps/backend/src/ditto_apps/api/routes/market.py#L72) · [下钻水位及导出身份](../../../apps/web/src/features/instruments/components/instrument-chart-view.tsx#L533) · [Git 中现有图层规则](../2026-11-20-price-action-ict-chart-overlays.md#首轮验证建议)

## 官方插件与工作台边界

- TradingView 于 2026-09-16 开始独立发布官方插件，11-13 批次累计 19 个、共享工具包 `@tradingview/lwc-toolkit@1.1.0`。插件的 Lightweight Charts peer 为 `^5.0.0`，散点为 `^5.2.0`。Ditto 锁版满足全部声明；是否可引入仍按选中任务与现有包预算核对。发布包包括固定文字、竖线、可添加价格线、会话高亮、无障碍及若干序列。 [首次发行](https://github.com/tradingview/lightweight-charts/releases/tag/plugins-2026-09-16) · [第二批发行和完整清单](https://github.com/tradingview/lightweight-charts/releases/tag/plugins-2026-11-13)
- `user-price-lines` 可添加/删除价格线，提供事件；插件附着时切换十字线到 Normal，分离时清理插件的线与监听。无障碍插件提供每个 pane 的语义层、键盘焦点和读屏通知。Rectangle 是官方示例源码，未列入当前发行清单。矩形、有限的研究标注或一条水平线可按场景复用，趋势线/斐波那契工具栏、选择编辑、撤销、保存恢复和跨图工作区仍需组合。指标由调用方计算，Pine 和产品化 Replay 不在核心包内。 [User Price Lines](https://tradingview.github.io/lightweight-charts/plugins/user-price-lines) · [Accessibility 插件](https://tradingview.github.io/lightweight-charts/plugins/accessibility) · [官方产品差异](https://tradingview.github.io/lightweight-charts/docs/5.2/product-comparison) · [Rectangle 示例](https://github.com/tradingview/lightweight-charts/tree/v5.2.1/plugin-examples/src/plugins/rectangle-drawing-tool)

## 实际运行发现

以工作区已安装的 `lightweight-charts@5.2.1` standalone production JS，在 Chromium `151.0.7922.34` 离线上下文挂载 750×390、DPR 1 的真实 canvas。用三天合成输入，首尾有 OHLC/线值，中间两序列只给 `{ time }`，主图另加价格 11.3 的 `atPriceMiddle` 标记。两窗格、两根 K、两个有效线值、第三日标记价 11.3 的 API 读回成立，中间日期保有 x=348 的时间轴位置。读取 `takeScreenshot()` 副图在 x=348 的像素，默认 `LineSeries` 跨该日期画出首尾相连的品红线。单纯的 whitespace 可以保留日期槽并让该日没有 OHLC/值；严格的折线视觉断口可按连续有效段分线或自定义绘制，再用浏览器像素与读数共同核验。现有实现用同类 `LineSeries` 并把空值映射为 whitespace，mock 测试不能证明画布断线。本次证据覆盖锁版引擎的最小输入，未验证线上页面的具体缺口和各引擎性能。 [官方 WhitespaceData](https://tradingview.github.io/lightweight-charts/docs/5.2/api/interfaces/WhitespaceData) · [Ditto 映射](../../../apps/web/src/components/chart/cockpit/chart-data.ts#L124) · [现有折线调用](../../../apps/web/src/components/chart/cockpit/chart-cockpit.tsx#L523) · [测试的 mock 边界](../../../apps/web/src/components/chart/cockpit/chart-cockpit.test.tsx#L17)

## 许可与放行建议

- 核心为 Apache 2.0，`fancy-canvas@2.1.0` 为 MIT。两个 npm 核心包均含 `LICENSE` 和 `README.md`，均未附 GitHub tag 中的 `NOTICE`。TradingView 在两 tag 的 README 要求在用户可访问页面放 NOTICE 署名及 TradingView 链接；`attributionLogo` 只替代链接项。NOTICE 原文标识为 TradingView Lightweight Charts™，版权为 2025 TradingView, Inc.。发布制品应核对用户可达署名和链接、随分发保留许可文本。Ditto 的共享图在 `layout.attributionLogo` 显式配置 `false`，Web 源码与 public 未检出等效链接。 [锁版 LICENSE](https://raw.githubusercontent.com/tradingview/lightweight-charts/v5.2.1/LICENSE) · [锁版 NOTICE](https://raw.githubusercontent.com/tradingview/lightweight-charts/v5.2.1/NOTICE) · [锁版 README](https://github.com/tradingview/lightweight-charts/blob/v5.2.1/README.md#license) · [署名要求](https://tradingview.github.io/lightweight-charts/docs#license-and-attribution) · [fancy-canvas 包元数据](https://registry.npmjs.org/fancy-canvas/2.1.0) · [当前图表选项](../../../apps/web/src/components/chart/cockpit/chart-cockpit.tsx#L390)
- 先用一个固定股票候选和一个 ETF 样本走完同一旅程。固定交易日、复权、停牌缺口、同日两成交、FVG 待确认/确认/失效、下一步才可见的行情与修订哨兵。核对图层开关、逐根推进、点开证据、回原报告与重开同一结果，并检查键盘和 PNG/CSV。比较候选时固定同一 Web 入口、数据量、视口、DPR 和浏览器，测冷挂载、拖缩/读数、切标的回收与加载依赖。根构建预算按已实现门验收（首屏 JS gzip 300 KiB、CSS 120 KiB、最大 raw chunk 500 KiB）。 [Web 构建预算](../../../apps/web/scripts/check-build-budget.mjs#L13) · [既有个股图层验收意图](../2026-11-20-price-action-ict-chart-overlays.md#首轮验证建议)
