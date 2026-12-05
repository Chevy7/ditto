# 工作站五域现场记录

2026-12-03 上海时间。任务是查清今天用户实际看到的页面，以及哪些布局决定会妨碍判断。桌面和窄屏均使用无既有偏好的 Chromium 上下文，视口分别为 1280×720 和 390×844，默认深色，缩放 100%。尺寸为 CSS 像素，原点在视口左上角。

## 证据身份与适用范围

| 入口 | 取样范围 | 能回答的问题 |
| --- | --- | --- |
| 本机已部署的工作站，Web 5173 / API 18059 | 读取 Web 的 `/ditto-runtime-config.json`、`/ditto-build-metadata.json` 和 API 的 `/api/v1/status`。Web 与 API 同为 `a4f6c8133424571696fd307d1d8a5069f6463c1b`。七条路由、两种视口，共十四个组合 | 证明本次入口的页面、布局、部分真实响应与可读操作。浏览器仅放行本机 GET / HEAD / OPTIONS |
| 当前源码的隔离开发入口 | `198b90f548ee356e283a1a35bbf462e05776356c`，使用仓库开发模式与现有 MSW handlers。上述七条路由及固定单结果 `/research/backtests/bt-001`，两种视口，共十六个组合 | 固定数据和初始偏好下，可复查布局、图表及控件。下列截图均来自该入口 |
| 真人使用、发布版细节与数据正确性 | 检查覆盖页面读取与窄屏侧栏折叠；未执行提交、记账、审批或持续使用 | 人工可用性、读屏器、端到端业务成功率、真实资金与研究回测结果另取证 |

工作树和运行版在近期收盘回执、净值展示和回测比较有改动，下文仅按各自入口归因。Portfolio 更有明确的分流，开发 fixture 显示预置的持仓总览，正式入口显示共同区间比较。[组合页分流](../../../apps/web/src/features/portfolio/components/portfolio-page.tsx)

## 逐域可复现观察

| 面 | 当场读数 | 对设计决定的影响 |
| --- | --- | --- |
| Today `/` | 390 宽时，56px 导航后共有 334px。默认侧栏取 320px，主工作面实际仅 14px。在正式与 fixture 各点击一次“折叠侧边栏”后，主工作面恢复到 278px。对应样例中的“今日主决策”桌面宽 870px，窄屏默认宽 2px。 | 首访窄屏应直接显示可继续的主任务，行情、告警与数据健康用可按需打开的辅面。已有折叠机制可以复用。 |
| Markets `/markets` | 12 月 3 日现场，“最近完整交易日”显示 **2027-12-31**。正式 API 的 calendar 行为 success，latest_date 正是该日。前端只取 calendar，再为周末加注说明。既有数据审计已解释 2027 年末来自年度日历窗口。 | 日历覆盖终点、行情观测日、实际可用的收盘发布应分别命名和供数。已发布证据缺失时显示未确认与受影响任务。此处没有验证整个后端数据链。 |
| Markets `/markets/screener` | 从首页地址直接打开，正式入口露出“SelectionSpec ID”、刷新历史和配置编辑。“候选与排除”标题在桌面 y=820，窄屏 y=1535。 | 比较昨天保存的候选与新建筛选分别进入结果面、编辑面。现有运行、候选和排除结构足以承接这个拆分。 |
| Research `/research`、`/research/backtests` | 正式研究页在 1280 把 300px 分给研究活动，窄屏改为下置。窄屏回测目录则把“新建回测”放在 x=390–463，“回测对比”放在 x=378–436，有外层 334px 宽、overflow-x:hidden。 | 研究活动提供了能迁移的布局反例；目录在窄屏优先保留任务入口，把状态筛选收起。 |
| Research 固定单结果 `/research/backtests/bt-001` | **仅 fixture**。净值图桌面从 y=498 开始，首屏露出约 222px；390 宽从 y=580 开始。图前有研究资格、运行身份、指标和结果导航。 | 保留使用资格与基准的可见性，减少主图前垂直堆叠。本结果无法推导固定回测集合比较的体验，两版同集合仍待实测。 |
| Portfolio `/portfolio` | 正式首面说明三组合共同有效估值、估值断口和缺腿，可分别选取来源。未选账户时“比较历史”桌面 y=335，窄屏 y=801。 | 已有口径说明和对象选择应保留。检查窄屏是否能就地选对象、读到是否可比较、再执行。 |
| System `/system` | 正式入口在 1280 给主面 884px、治理证据辅面 339px。390 宽单列，主面 334px，首张数据表宽 704px。 | 桌面证据侧栏有位置价值。窄屏优先列受影响数据用途与下一步，让宽字段在行详情展开，保留专业表横向阅读能力。 |

上述坐标来自初始落地态。表头接近视口边缘不能单独证明滚动、键盘或操作彻底失效。Today 主面宽度和折叠恢复均已实测，回测目录另查了裁剪祖先。[Today 两栏布局](../../../apps/web/src/features/shell/layouts/command-center.layout.tsx) · [日历摄取投影](../../../apps/web/src/features/markets/api/market-evidence.ts) · [观察日标签](../../../apps/web/src/features/markets/components/market-view-contracts.ts) · [年度日历窗口的历史说明](../data-final-review-2026-11-23/10-dq-gap-audit.md) · [筛选工作面](../../../apps/web/src/features/selection/components/selection-workspace-page.tsx)

## 可分享的画面

同一份内置 Today 样例在两种尺寸的原始首屏可以直接对照。窄屏截图显示侧栏占据主面，全局文档仍为 390px 宽；仅查 body 是否横向溢出会漏掉这一问题。[桌面 Today](today-1280-msw.png) · [窄屏 Today](today-390-msw.png)

回测样例的首屏保留资格说明与叠线图的初始位置。图中的标的、日期、账户、金额、提醒与运行来自仓库 fixture。未保存真实账户或真实运行截图。[桌面单结果](backtest-1280-msw.png)

## 工具结果与复查方法

- 静态执行 `impeccable detect --json apps/web/src`，退出码 2。四处均为 `overused-font`，对应 `core-fonts.css` 第 4、15、42、50 行的 Inter、Geist Sans 和两处 Geist Mono 字体声明。这是通用风格提示。Graphite 有意采用这些字体，四处命中没有证明中文读数、行高或对比度存在缺陷。[字体声明](../../../apps/web/src/styles/core-fonts.css)
- 在隔离浏览器验证脚本可注入后，对 fixture Today、Markets、单次回测三页注入检测脚本，控制台分别返回 102、41、50 个候选提示。没有逐条判成缺陷，也没有向用户浏览器呈现覆盖层。此次只保留干净的页面截图。临时开发服务、检测服务与 Chromium 均已退出。
- 重测正式入口时先配对两个制品身份并检查运行时 API 地址。在新浏览器上下文逐页读取，不滚动，使用元素的 `getBoundingClientRect()`；Today 的两栏宽度用 `[data-slot="main"]` 与 `[data-slot="sidebar"]` 的 `clientWidth`。检查控件右缘时同时追溯祖先的实际裁剪属性。
- 重测截图时在项目的 Web 开发入口运行仓库自带 MSW，浏览器将 `/ditto-runtime-config.json` 局部设为 `{"schemaVersion":1,"runtime":"mock","apiOrigin":"<当次本机开发 origin>"}`。沿用相同视口、一次性上下文和默认主题。源码、数据或图层不同的截图不能用于数值或风格偏好投票。
