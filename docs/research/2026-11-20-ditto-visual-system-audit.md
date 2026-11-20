# Ditto Graphite Studio 视觉审计与业界对照

2026-11-20 · 面向个人量化日用工作台 · 建议按读数准确、任务效率和跨页一致性排序

**结论。** 保留 Graphite 深色、Lapis、统一令牌和金融数字排版。优先改正式页面里的字号分工、首屏信息顺序和必要状态的对比。新版回测原型在抽样视口把净值和差值带到同一首屏，维护者试评也更偏好新布局。落地时使用 Ditto 的产品字体、组件和图表令牌呈现。

## 证据与口径

- **产品依据。** Ditto 的产品约定面向高密度、低噪声的个人专业工作台。视觉基础为 Graphite 深色灰阶、Lapis 品牌强调色、分域语义色和图表令牌。规范说明设计意图，实际表现由正式页面核对。[产品说明](../../apps/web/PRODUCT.md) · [Graphite 设计系统](../../apps/web/DESIGN.md) · [数据视图规范](../../apps/web/design/specs/12_ditto_data_views_spec.md)
- **本次页面取样。** 使用 `d15cdbd98` 的正式 Web 构建与同提交的隔离 API，在 1280×720 CSS px 的 Chromium 默认深色中检查回测目录、两次测试运行的对比，以及 Today、Markets、Portfolio、System 入口。另在同尺寸检查新回测原型。两组回测的数值不同，本次只对照版式、元素尺寸和可见顺序。色值对比由读取的 OKLCH 与令牌换算为 sRGB 相对亮度。取样证据覆盖该环境，浅色、其他系统字体、缩放和所有组件状态待正式验收。[新页原型](https://p.superdesign.dev/draft/076d9dea-1fa0-48e4-8a80-24591e9f33fb?variant=new) · [现有对比系统用例](../../tests/system/backtest-multi-run.spec.ts)
- **同行证据。** Koyfin 与 TradingView 的登录层实机记录采于 11 月 12 日，动画、字号与布局随版本或配置仍可变化。Deepvue 使用官方功能页与演示图。KovaView 使用留存的公开 Web 预览和官方 iPad 截图，11 月 20 日官网轮动页返回 403。行业实例说明机制及取舍，像素尺寸只引用已实测样本。[Koyfin 试用记录](../../.cache/research/align-r3-koyfin.md) · [TradingView 试用记录](../../.cache/research/align-r4-tradingview.md) · [官方公开素材记录](../../.cache/research/align-r7-public-docs.md)

## 对标产品的视觉取舍

| 对标与证据 | 可迁移机制 |
| --- | --- |
| **KovaView · 历史官方画面。** iPad 首屏把市场状态和子分作为首层，跨资产瓦片并列短趋势、数字、正负号和更新时间。Web 轮动矩阵用数值叠加强弱底色，缺项另标，说明底色的相对基准。 | Today 用一个主判断带少量证据，状态及数据时点靠近数字。图表可在线尾标关键系列和值。热力矩阵注明颜色对应收益、超额或其他指标，缺数据有独立状态。保留 Ditto 的石墨灰面层和 A 股涨跌习惯。[官方 iPad 截图](../../.cache/research/align-r7-shots/kova-ipad-dashboard.png) · [轮动矩阵公开预览](../../.cache/research/kovaview-shots/kv-07-rotation-matrix.png) · [原调研](2026-11-12-kovaview-ui-benchmark-research.md) |
| **Koyfin · 试用实测。** 在 1280×720 的 Compact Table widget，三档行高／代码字号为 `20/12`、`16/10`、`14/8` CSS px。同次经典 Watchlist 为 `30/12`。具名列集可以承接不同监测目标。 | 把密度放在任务层。全市场扫读可以紧凑，中文证据、复杂筛选和纠错留更高行距。切密度保留列定义、所选对象及位置。8px 说明英文监视 widget 的极端取舍，Ditto 的默认值用中文名、数值和键盘命中做读数验收。[实测尺寸与限制](../../.cache/research/align-r3-koyfin.md#1-compact-table-三档密度实测) · [Koyfin Views](https://www.koyfin.com/help/my-views/) |
| **Deepvue · 一手功能说明与演示。** 切换到图表布局时缩窄表格，给所选个股的行情、量能、统计与证据面板分配空间，可用空格推进到下一行并带动各窗格。选中数在页尾常显，部分统计用小条配数值。 | 筛选和研究适合区分扫读与细读两种空间分配。宽屏保留列表并给主图完整画布，证据只围绕当前选择。收益符号、重要数值、行选中和焦点各有明确形状或文字。窄屏仍保留所选标的和回程。[Deepvue 筛选、表图与键盘](https://deepvue.com/features/core-features/screeners/#reading-the-results) · [官方工作面演示留存](../../.cache/research/align-r7-shots/dv-workbench-dashboard.png) |
| **TradingView · 官方文档及试用。** 筛选表、图表和热图共享筛选集合。热图将面积、颜色和分组作为不同控制。图表工作区可按标的、十字线、周期或日期范围选择同步。 | 直接命名「面积」「颜色」及其单位。Ditto 的面积默认成交额，可切流通市值，红涨绿跌旁有符号和图例，零涨跌与无覆盖分别表达。曲线比较优先共用时间轴，跨图联动需显式说明同步维度。[TradingView 热图](https://www.tradingview.com/support/solutions/43000794279-heatmap-view-mode/) · [TradingView 图表同步](https://www.tradingview.com/support/solutions/43000629992-how-to-sync-the-charts-of-my-layout/) |
| **QuantConnect · 官方结果说明。** 回测结果将曲线与交易事件分别组织，可从订单表打开资产图。提交、更新、取消和成交采用不同符号，点位及表行互相呼应。 | 回测首层并列净值和关键差值。原报告及成交证据靠近所选运行。继续区别研究条件、模拟成交和手工记录，颜色也承担明确的系列或状态语义。[QuantConnect 回测结果与资产图](https://www.quantconnect.com/docs/v2/cloud-platform/backtesting/results) |

## 无障碍下限与专业工作台基准

| 维度 | 依据与对 Ditto 的建议 |
| --- | --- |
| **配色与状态** | WCAG 2.2 AA 对通常文本为 4.5∶1，大字为 3∶1。理解控件状态或图形信息所必需的非文本元素适用相邻色 3∶1。颜色之外保留文字、符号、线型或形状。验收应检查实际面层叠加后的结果，覆盖选中、焦点、警告、正常涨跌和数据缺失。装饰性网格可以低对比，关键刻度和数据线需要清晰可读。[文本对比](https://www.w3.org/TR/WCAG22/#contrast-minimum) · [非文本对比](https://www.w3.org/TR/WCAG22/#non-text-contrast) · [颜色使用](https://www.w3.org/TR/WCAG22/#use-of-color) · [Carbon 数据色板](https://www.carbondesignsystem.com/building-blocks/data-visualization/color-palettes) |
| **中文和金融排印** | W3C 中文排版需求讨论中西混排与断行，正负号、百分号和币种符号应与数字保持整体。推出新版前先明确中文正文的字体链和行高，用实际中文长名称及混排单位验证截断、换行和回退字体。表格数列使用等宽数字、右对齐和同列有效精度，百分比与百分点分开，长 ID 在证据区展示。14–15px 中文阅读正文、12–13px 专业表格与 12px 辅助标签可作为 Ditto 的试验起点。[中文排版需求草案](https://www.w3.org/TR/clreq/#h-digits_and_their_prefix_and_suffix) · [CSS 数字替换特性](https://www.w3.org/TR/css-fonts-4/#font-variant-numeric-prop) · [Carbon 表格排印示例](https://www.carbondesignsystem.com/building-blocks/core/components/data-table/specifications#typography) |
| **间距、密度与空间** | Carbon 用同一空间尺度统一组件内边距与跨列间距，表格示例从 24px 紧凑行到 64px 双行，桌面面板打开时重新分配内容栅格。Ditto 可保留共用间距尺度，用约 28/34/42px 单行表格做紧凑、标准、宽松试样。间距承载分组和主次，工具条与状态区优先留实际数据所需空间。WCAG 1.4.12 关注用户覆盖间距后是否丢内容或功能。[Carbon 表格结构](https://www.carbondesignsystem.com/building-blocks/core/components/data-table/specifications#structure) · [Carbon 栅格](https://www.carbondesignsystem.com/building-blocks/foundations/2x-grid/guidelines) · [WCAG 文本间距](https://www.w3.org/TR/WCAG22/#text-spacing) |
| **图标与操作目标** | 笔画、画布尺寸、光学对齐和语义保持一致。Carbon 使用 16px 为常用图形画布，并明确图形尺寸与命中区域分开。WCAG 2.5.8 对指针目标给出通常至少 24×24 CSS px 的下限，并规定间隔或等效控件等例外。Ditto 可按 16px 常用图形配 28–32px 桌面命中区，触控常用操作优先试 44px。主要及陌生动作保留文字，常见图标保持可访问名称、可见焦点和按需提示。同行桌面风格不能单独证明 WCAG 达标。[Carbon 图标规范](https://www.carbondesignsystem.com/building-blocks/foundations/icons/guidelines) · [WCAG 最小目标](https://www.w3.org/TR/WCAG22/#target-size-minimum) · [WCAG 名称、角色和值](https://www.w3.org/TR/WCAG22/#name-role-value) |

## Ditto 实测与优化优先级

| 维度 | 正式页面与原型的差异 | 建议 |
| --- | --- | --- |
| **空间和信息顺序** | 正式回测对比抽屉宽 1152px，先排运行身份、解释和口径表。净值画布从 `y=599px` 开始，首屏约见 121px，指标首行在 `y=1001px`。新原型画布从 `y=354px` 开始，差值首行在 `y=388px`，图和关键数同屏。两者提高可读性的主要变量是空间分配和阅读顺序。 | 比较页首层用一条运行与口径摘要，上方确认是否可比，下方并列净值／回撤和差值。详细核对、来源、成交与研究判断放在可到达的下一层。宽度由图最小可读范围和表格最小列宽共同决定，窄时按图→差值→证据排。Today 首层留给下一步，Markets 保留候选与快查，Portfolio 保留账户和期间切换，System 把影响和动作放前面。[现有比较实现](../../apps/web/src/features/backtest/components/backtest-overlays.tsx) · [原型](https://p.superdesign.dev/draft/076d9dea-1fa0-48e4-8a80-24591e9f33fb?variant=new) |
| **字体和数字** | 入口页标题抽查为 16px，正式回测的搜索、比较按钮、口径及风险说明、指标表多处复用 10px／13.3px 行高。指标身份列的等宽数字设置正确。原型标题 34px、指标行 12px／18px，字体是系统字体。正式字体资源为 Latin 子集，中文依系统回退；部分中英混合标签整段应用了等宽栈。 | 以语义分级替换关键场景对 `text-xs` 的滥用。首轮候选为页标题 20–24px，段标题 15–16px，中文正文 14–15px，表格、常用动作与重要状态 12–13px。中文、单位说明和混排句子走 UI 字体，证券代码、数值和技术 ID 才用等宽。为简体中文建立稳定的字形基线，在 Mac 和 Windows 用长证券名、全角标点和金额单位实测回退。样例值保留同列精度，百分比和百分点分别写清。[字号别名](../../apps/web/src/styles/globals.css) · [字体资产](../../apps/web/src/styles/core-fonts.css) · [正式字体令牌](../../apps/web/src/styles/design-tokens/tokens-base.css) |
| **配色和对比** | 抽样主文／应用底约 16.14∶1，次文／面板约 6.00∶1，三级文字／应用底约 4.98∶1，警告文字／应用底约 8.07∶1。三级文字移到较亮浮层同一组合约 4.08∶1，现有偏好菜单标题可遇到这组令牌。面板与底约 1.03∶1，适合克制的面层变化，临界分组仍依赖空间或标题。原型沿用接近的石墨底，主线与变体使用局部自定蓝紫、入口页使用统一令牌。 | 保留石墨底和 Lapis，使用更清楚的面层节奏与必要边界。关键次要文字在浮层用较高对比的次文角色。编辑、选中、禁用、加载、失败和警告各有明确文字或形状。图表系列色负责区分序列，涨跌色保留 A 股语义，警告用独立状态；需要看清的轮廓用必要图形对比标准核查。检查真实背景和叠加，勿把单组数值当作全站结果。[语义令牌](../../apps/web/src/styles/design-tokens/tokens-semantic.css) · [偏好菜单](../../apps/web/src/features/shell/components/view-preferences-menu.tsx) · [WCAG 2.2](https://www.w3.org/TR/WCAG22/) |
| **行高、间距和表面** | 设计已有 4px 基础及 12/16/24 等步骤，表密度理论行高 `34/36/42px`。本次正式对比表实测 30px，原型差值首行约 37px。并非每个正式表都受同一令牌约束。抽屉中有多段平行说明与边界，主图的有效首屏面积小。 | 页内按信息关系使用间距，保留紧密的字段组和表格，用较大的间隔区分任务块。试验 `28–32px` 扫读、`34–38px` 正常核对、`40–44px` 编辑或复盘行高。密度切换保留语义列、焦点和当前行。默认避免多层卡框，信息面与次要证据面采用一致的间距角色。[密度令牌](../../apps/web/src/styles/design-tokens/tokens-density.css) · [Koyfin 实测](../../.cache/research/align-r3-koyfin.md) |
| **图标和操作** | 正式五域 Rail 的命中区为 36×36，已有可访问名称。回测导出与移出高 24px，账号／偏好控件 28×28，醒目标识为字母 C。五域图标的语义在悬停或辅助技术中较清楚，单看图形仍要记住含义。原型使用有文字的五域顶栏和图表切换。 | 一级入口与关键业务动作保留可见名称，研发版的旧／新切换用明确文字。统一同一语义的图形、笔画粗细及 16/20 尺寸，用约 32×32 的桌面目标来承载常用图标。用文字加图标区分查看原报告、导出、重试、移出和恢复。需要仅图标的熟悉动作保留可见焦点和悬停／聚焦提示。[导航实现](../../apps/web/src/features/shell/components/rail.tsx) · [Carbon 图标](https://www.carbondesignsystem.com/building-blocks/foundations/icons/guidelines) |
| **图表与热力图** | 正式对比有图例、可比性和时间单位。样例中两条净值重叠，单看颜色难以追踪。原型加入线尾数值、虚线市场基准与差值并列。KovaView 的轮动存档还展示了绝对数值上叠相对色阶的读数风险，颜色含义在标题附近说明。 | 统一关键曲线的颜色、线型和直接标签，支持十字线读值并避免尾端标签碰撞。网格安静，零线和关键水平清楚。Markets 树图把面积和颜色分开标明，保留成交额／流通市值切换、符号和图例，同时分辨零值、停牌与缺数。小块无空间显示标签时，用选中详情和可访问表承接。[Chart Cockpit 设计](../../apps/web/design/specs/21_chart_cockpit_design.md) · [KovaView 轮动样本](../../.cache/research/kovaview-shots/kv-07-rotation-matrix.png) · [TradingView 热图](https://www.tradingview.com/support/solutions/43000794279-heatmap-view-mode/) |

## 如何用于双版本试评

1. **最优先验证读图顺序。** 用同一组固定运行与异常，在两版分别查基线、差值、原报告与回程。记录首屏是否看到图与差值，能否说出关键变化和是否可比，以及错选或恢复时停在了哪里。样例中原型和正式页的时间范围及内容各有差异，正式试评统一输入。
2. **接着校准可读性。** 对比同一中文长名称、百分比与百分点、密集多运行的表格、真实警告、选择焦点与菜单浮层。在常用桌面宽度同时核对文字对比、紧凑行高、键盘命中、放大后的裁切和证据合理分层。
3. **最后检查全站是否像一个系统。** 五域共用动作名称、语义色、同类控件和状态表达，再分别为扫读、证据分析、表单编辑分配空间。两版各做同一业务任务，切换或在另一标签页对照时核对对象与进度。试用期间记录旧版既有排印和密度，把验证有效的视觉规则推广到新版各域。[双版实施裁定](../evidence/734-local-handoff/local-tickets/local-058.md#2026-11-20-全站双版本试用裁定)
