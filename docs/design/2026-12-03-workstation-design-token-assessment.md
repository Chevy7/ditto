# Ditto 工作站的设计 Token 能否撑起最终成稿

2026-12-03 · Wayfinder 研究结论 · 供维护者逐项裁定

**最新评估**　[Graphite 全站 Design Token 调整建议](2026-12-03-graphite-token-change-review.md)用本机正式版和最新 Graphite 工作站样稿复核了主按钮、焦点、账户配色、实绘字体与密度覆盖。本文保留早期独立原型的测量和竞品画面。

**后续裁定**　维护者已选 Today 连续工作面，周复盘继续采用 B 分栏。[Today A 可操作稿](workstation-ux-2026-12-03/today.prototype.html?layout=A)和[首屏截图](workstation-ux-2026-12-03/today-continuous.png)使用与下文相同的收盘样例。桌面持仓主金额已选 24px，与市场上涨占比同级，复用现有字阶。[36px 试样](workstation-ux-2026-12-03/today.prototype.html?layout=A&amount=36)使用同一份数据与字体，保留作对照。整页首见反馈仍待记录。[布局裁定](../evidence/734-local-handoff/local-tickets/local-132.md) · [Today 桌面字号裁定](../evidence/734-local-handoff/local-tickets/local-133.md)

**建议保留 Graphite 的金融语义和品牌基础，重新设计主工作区的构图，把金融数字的排版作为第一项可能需要改 Token 的议题。** 当前跨页复用的是颜色和若干尺寸，用户实际看到的字体、最醒目的对象、选中后的证据关系仍会变。上一轮以首屏可见、操作可达验证了任务结构；维护者已接受周复盘 B 的分栏方向，同时明确认为整体质感距离成稿仍远。这次评估据此重新打开视觉方向。[既有裁定](../evidence/734-local-handoff/local-tickets/local-058.md) · [全站产品与功能评估](2026-12-03-workstation-product-assessment.md)

![三份 Ditto 设计在同一视口下的完整首屏与原尺寸局部](workstation-ux-2026-12-03/design-token-comparison.png)

## 从读数到证据的交互样稿

维护者希望在既定布局上，视觉与操作也达到竞品的精细度。上一版拿同一字号、色板和首屏能放下多少字段来说明一致性，仍漏掉三个关键问题：数据和标注之间相距多远，点下去时能否解释来处，返回后视线落在哪里。本轮用 Today、研究比较与周复盘贯穿这一判断。[Today](workstation-ux-2026-12-03/workstation.prototype.html?view=today) · [研究比较](workstation-ux-2026-12-03/workstation.prototype.html?view=research) · [亏损周复盘](workstation-ux-2026-12-03/workstation.prototype.html?view=weekly&sample=loss)

| 工作面 | 画面与交互 | 可以实际验证的读数 |
| --- | --- | --- |
| Today | 市场分布、持仓贡献及自选条件在一个连续工作面。分布色标与图段对应，贡献条共用零线，研究小图的两条净值线直接标出末值。点持仓行，或用 Tab／Enter，在原行下核对份额、昨收与今收；Esc 收起，焦点回原行。 | 沪深 300 ETF 的 +720 元来自（4.216 − 4.180）× 20,000 份。一旁的市场上涨占比和合计损益保持同级。 |
| Research | 悬停时用临时线和空心点预览两次运行，固定日与它的成交费用仍在右边。点击交易日或用方向键改变固定日，回 Today 后能从同一天续做。 | 固定 11.05 时费用为 46.80／28.40 元，悬停 11.04 读净值 100.13／100.09。只有固定日切到 11.04，成交与费用才切换。 |
| Portfolio | B 分栏内采用 A 金额分项。点击净入金或扣费后损益定位核账分录；右侧同一计划的原文与执行证据可互查。选择确认未行动的计划，可看到原观察条件与本人为何继续等待。 | 入金 10,000 元、投资亏损 2,000 元时，账户仍增加 8,000 元。切到资产持平样例，两笔相抵的金额仍可核对。 |

**视觉取舍。** 重新打开了本机运行首页与复盘页（Web 制品 `8e87682f0`）以及仓库原首页、组合页。在 1440×900 下，运行与原首页的页头为 68px，左侧导航为 56px，主区距边界 16px，右栏为 320px。新版沿用此前裁定的五域横导航，复用 Graphite 的共享字体、页头、面板、表格及控件样式。导航方向是已经确定的产品演进；页头字阶、内距、图标笔画和数值对齐则能直接对照。样稿使用 11 月 27 日演示收盘与演示账本，部署现场只用于核对视觉结构。[原首页](../../apps/web/prototype/page-home.html) · [原组合页](../../apps/web/prototype/page-portfolio.html) · [正式外壳](../../apps/web/src/features/shell/components/workspace-shell.tsx) · [横向导航裁定](../evidence/734-local-handoff/local-tickets/local-058.md#solution)

**竞品借鉴。** ChartingLens 把图表工具靠近主图，研究入口放在侧边；Vela 的交易复盘可以从紧凑侧栏进入详情，保留账户和期间。对应到 Ditto，信息放在可以核对它的对象旁，预览和固定有不同图形，进入下一层后可以回到原行。原型复核覆盖了指针、键盘和窄屏，视觉是否达到维护者期望仍待整段试用。[ChartingLens 官方导览](https://chartinglens.com/blog/platform-walkthrough) · [Vela Journal](https://docs.luxalgo.com/platform/workspaces/journal)

组装后的完整工作面已在 Chromium 的 1366、1024、768、390、320px 宽度复核。覆盖持仓原位展开和收起、图上预览与固定日、恢复研究、查找工作面、亏损与持平样例、刷新后保留计划及明细返回。[Today 持仓展开实图](workstation-ux-2026-12-03/graphite-today.png) · [周复盘亏损实图](workstation-ux-2026-12-03/graphite-weekly.png)

本地重新打开原型可在仓库根目录运行 `python3 -m http.server 59543 --bind 127.0.0.1`，从浏览器访问 `/docs/design/workstation-ux-2026-12-03/workstation.prototype.html`。五域中的市场与系统链接通往旧原型，Today、回测比较、周复盘用于本轮试用。

## 先看画面，落差在哪里

| 样本 | 同尺寸现场 | 设计判断 |
| --- | --- | --- |
| **11 月研究比较方向稿** | 1366×768 下，累计净值图约 843×324 px。同一比较的两次运行在上方，右侧差值表第一列紧邻曲线端点，口径摘要在表上方。 | 眼睛先落到主要工作对象，再横移一点就能验证解释。这是此前选定布局最值得迁移的品质。各页可按自己的任务选择图、表或金额作主角。[原稿](https://p.superdesign.dev/draft/076d9dea-1fa0-48e4-8a80-24591e9f33fb?variant=new) · [12 月归档回测的区间、固定日和费用设计](workstation-ux-2026-12-03/research-comparison.png) |
| **Today** | 市场宽度条约 387×10 px。持仓总贡献 `+840 元` 与自选的 `2 项` 使用同级数字。右侧续研栏约 374×479 px，拥有首屏唯一的时间序列图（306×79 px）和唯一的实心宽按钮（332×36 px）。 | 三类变化都在首屏，但最强的行动和走势都在次要区。保留市场分布的横截面，持仓展示以零为基准的正负贡献，自选用「触发对象／条件／前值→现值」对齐。续做仍一键直达原运行与固定日，给它清楚的名称和焦点即可。样例没有市场多日历史，不补画走势。[Today 原型](workstation-ux-2026-12-03/today.prototype.html) |
| **周复盘 B** | `+12,000 元` 是第一个锚点，随后能读到净入金 10,000、扣费后损益 2,000。右侧读得到原计划 4,000 份、实际 2,000 份与本人写下的原因。大金额、图标底座、蓝金配色、理由底色均由本页定义。 | 保留左侧核账和右侧回看决策。总额的气势值得保留，但主金额必须和入金、损益组成一句读得通的解释。理由的视觉强弱取决于「部分执行／按计划等待」，普通复盘说明若长期铺成警示色，会使真正的异常难找。[分栏原型](workstation-ux-2026-12-03/weekly-review.prototype.html?variant=B) |

这三份画面任务不同，对照可以判断注意力分配和排印，无法得出使用速度。历史全站首页也有明确出处。冻结清单的 Home 关联 23 项输入，当前检出有 20 项哈希一致，另三项涉及图表、领域、语义 Token。今天重开该 HTML 只能作为历史结构参考。11 月的同题审计另有独立证据，在当时 1280×720 的正式比较页，图始于 y=599、差值相关指标首行 y=1001；同次方向稿分别为 y=354 和 y=388。数据不同，能比较的是空间与顺序。[全站首页原稿](../../apps/web/prototype/page-home.html) · [冻结基线](../../apps/web/prototype/.frozen-baseline.json) · [11 月视觉审计](../research/2026-11-20-ditto-visual-system-audit.md)

## 竞品给了哪些可验证的设计依据

| 一手证据 | 对 Ditto 的具体含义 |
| --- | --- |
| **ChartingLens** 的官方导览图把价格、成交量和时间轴放在连续画布内，最新价贴到价格轴。周期、指标在顶部，研究与自选在侧边。教程的蓝绿粗框属于讲解标注。[产品导览](https://chartinglens.com/blog/platform-walkthrough) · [官方配图](https://chartinglens.com/assets/walkthrough_img1.png) | 在 Research 把日期、端点和标记贴近数据；在 Today 把「哪只持仓贡献最多」「哪条条件刚越线」放在实际数值旁。连续画布能省去重复边框与图例查找，首页没有必要变成一整屏 K 线。 |
| **Vela（LuxAlgo）** 的 Journal 紧凑栏先给账户、期间、净盈亏与趋势，再列成交。放大后沿用同一账户和区间，选中对应交易可用入场三角、离场旗和带金额的虚线定位。截图用一条竖界和区段线维持主从关系。[Journal 说明](https://docs.luxalgo.com/platform/workspaces/journal) · [官方配图](https://docs.luxalgo.com/images/workspaces/journal/journal-column.webp) | 周复盘 B 选中计划后，对应的成交日、实际数量和来源记录应同时有定位。确认未行动时显示当日观察值和本人理由，无需制造成交点。图标形状要帮助区分事件，弱化每个标题都加底座的倾向。 |
| **Koyfin** 的自选视图保存列、币种、汇总、分组及排序，可在 Dashboard 与筛选结果中复用。**TradingView** 把对象、十字线、周期、时间和日期范围分开联动，百分比比较还明确窗口起点。[Koyfin 视图](https://www.koyfin.com/help/my-views/) · [TradingView 联动](https://www.tradingview.com/support/solutions/43000629992-how-to-sync-the-charts-of-my-layout/) · [比较基期](https://www.tradingview.com/support/solutions/43000543053-compare-see-how-symbols-perform-side-by-side/) | 从 Today 到自选保留对象、比较日、列序和单位；研究区分悬停预览、固定单日和保存的比较区间。缩放不应静默改写原判断的基期。这些一致性比相同的卡片外形更直接影响日用体验。 |
| **Portfolio Performance** 把收益、费用税费与业绩中性的转入转出分开对账。既有 **KovaView** 研究则记录了按矩阵读相对强弱、从候选行展开验证的方式。[Portfolio Performance 对账定义](https://help.portfolio-performance.info/en/reference/view/reports/performance/calculation/) · [KovaView 历史调研](../research/2026-11-12-kovaview-ui-benchmark-research.md) | 用中性编码表示资金流；用符号、零点、单位和标签表示表现。市场列表给高密度读数，选中对象才展开解释。KovaView 部分沿用历史留证。 |

ChartingLens 和 Vela 的界面结论来自公开演示图与功能说明。没有登录竞品、测其操作时间或取得内部设计规范。从中可以推导数据、工具、选中对象的主次，以及哪些上下文值得保留；具体灰阶、字号、圆角和图标线宽要在 Ditto 自己的画面上定。

## 回看历次竞品调研，Ditto 学到了多少视觉设计

![KovaView 市场判断、Koyfin 报价、Vela 成交和 Ditto Today 的截图局部](workstation-ux-2026-12-03/competitor-visual-details.png)

这四张局部来自不同日期、设备和任务，适合观察颜色给了谁、文字靠近哪个图形、哪组数值可以沿一条线读。左下两处裁自 Vela 同一张 Journal 官方图。右下是使用演示收盘数据的 Ditto 原型。图像比较不能证明哪家操作更快。

**KovaView 最值得学的有两层。** 官网展示 Kova AI 时，浅色大留白里只有一块深色图形，蓝绿短柱与一条细线构成视觉中心，两侧只留名称和功能。这里看到的是一个被精心呈现的产品形象。官方 iPad 工作界面换了手法。黄色环和同色判断句先给总体读数 71，右侧趋势 100、宽度 51、领涨 25 等细条马上解释为什么各项并不一致。下方密集的跨资产报价又回到小字号与固定列位。品牌展示和日用终端各用了一种合适的密度。Ditto 最值得借的是同一屏有疏有密，以及为自己的研究问题设计图形。[Kova AI 官网留图](<../../.cache/research/kovaview-shots/kv-03-Kova AI.png>) · [KovaView 官方应用图](https://apps.apple.com/us/app/id6787616899)

| 设计参照 | 从旧材料中可以指出的做法 | 回看 Ditto 的设计判断 |
| --- | --- | --- |
| Koyfin | AAPL、355.63 USD 和当日涨幅沿同一基线排列，更新时间退到下一层；曲线右端再标出 AAPL 355.63。浅色画布同样能做出专业的读数层次。[当时的 Snapshot 实测截图](../../.cache/research/align-r3-shots/18-snapshot-overview.png) | 24px 已经足够承担主金额。把对象、金额、单位、比较期排成一句可扫读的话，把总额和最大贡献项摆在同一条阅读路径上。 |
| Deepvue、TradingView、ChartingLens | Deepvue 的收盘区间列在百分数旁放一条小条，选中行决定旁边读哪只股票。TradingView 允许对同一批候选切换表格和图形视图。ChartingLens 的价格、成交量与最新价共用图面坐标。[Deepvue 筛选说明](https://deepvue.com/features/core-features/screeners/) · [TradingView 视图留证](../../.cache/research/align-r4-tradingview.md) · [ChartingLens 官方导览](https://chartinglens.com/blog/platform-walkthrough) | 持仓的共用零线、研究图的端点直标已经有价值。自选的阈值、昨值和今值还分到两个远隔的列，读者得自己把它们拼起来。 |
| Vela、Composer、Portfolio Performance | Vela 图上的 −136.1 和 AAPL 成交行的 −136.10 互相定位；账户净盈亏 −110.51 占另一个位置。Composer 提供调仓前后配置与历史权重，Portfolio Performance 解释外部现金流和投资表现的区别。[Vela Journal](https://docs.luxalgo.com/platform/workspaces/journal) · [Composer 与账户表现的历史对照](2026-11-20-ditto-industry-patterns-crosswalk.md) | 周复盘 B 的左栏已经能把入金 10,000 元、投资亏损 2,000 元、账户增加 8,000 元拆清。右栏最清楚的是 50% 进度条，最值得看的却是为什么只买了一半。「少买 2,000 份」和当时的理由应紧邻，成交日期及凭证接在下面。 |
| Simply Wall St、StockAnalysis、TIKR | Snowflake 固定用五个维度画公司画像，熟悉后仅凭轮廓也能认出产品。StockAnalysis 的组合摘要点名驱动变化的持仓，TIKR 的估值情景让人比较假设对应的结果。这组资料支持选择产品专属的数据图形和内容。[11 月行业横评，第 1 节](../../.cache/research/industry-ui-benchmark-2026-11.md) | Ditto 有三个可发展成自己识别特征的图形：全市场涨跌分布、持仓正负贡献、观察条件跨线。各自回答一个清楚的问题，三种图都要能在行内直接读数。 |
| Linear、Vercel、Raycast | 四月把三者列作灰阶和表面节奏参照；十一月又具体看了 Linear 的键盘操作与焦点保持、Vercel 的导航层级、Raycast 的上下文命令。它们能帮助处理金融图表周围的工具外壳。[早期设计参照](../../apps/web/docs/research/competitive/landscape.md) · [后续对照，第 3 节](../../.cache/research/industry-ui-benchmark-2026-11.md) | 导航图标在实际显示尺寸下校准视觉重量，图旁工具降一级，选中和键盘焦点都要看得见。首屏的最强对比留给当天要识别的变化。 |

原调研还看过 Bloomberg Terminal、Grafana、VS Code 的工作区参照，也覆盖 Portfolio123 的规则与相对排名、RiceQuant／JoinQuant 的本地研究流程，以及 QuantConnect 的回测结果和证据组织。它们影响页面该显示什么、怎么核对。判断某家字体、图标或表面材质时，仍需有对应的产品画面。Fiscal.ai 的早期记录包含二手材料，同样适合当功能线索。[四月竞品分层](../../apps/web/docs/research/competitive/landscape.md) · [九月产品复审](../research/2026-09-20-product-benchmark.md) · [十一月工作站核查](../research/2026-11-19-quant-workstation-ui-patterns.md)

**我的判断。** 这版 Today 已能查出 +840 元的来源，回测也能原地固定日期、核对成交费用。可是在截图里，市场、持仓、自选仍反复使用接近的标题、灰底和分隔线。右栏两条亮色曲线又把视线引向昨天。优先用同一份数据、同一套 Graphite 和已定的 24px，把三个关系分别画清，再看是否必须改全站 Token。验收时让使用者先指出「今天市场怎样、谁最影响我的账户、哪只自选越过什么线」，然后请他一键回到昨天固定的研究日。只有在图形与排印已经拉开主次后仍读不清的地方，才带两张原尺寸样张讨论具体 Token。

## 首轮独立原型与当时运行版本的 Token 判断

| 维度 | 已核对的差距 | 建议及影响范围 |
| --- | --- | --- |
| **金融数字与中文排版 · 最先试样** | 同一环境下，Today 主金额为 24px Courier Bold，周 B 为约 60.1px 系统无衬线；两者的中文标题都实际使用苹方。Today 加载 12 份 Token／主题 CSS，但两份原型各自的 `document.fonts` 均有 0 个字体声明。正式页加载 Inter、JetBrains Mono，取样金融数字实际使用后者。正式首页首屏 111 处可见文本元素有 94 处为 10px；Today 原型 71 处中 0 处为 10px。 | 先用正式字体资源排同一组「+840 元、−60 元、+0.70 个百分点、510300、11.27」，分清主读数、列数字和中文解释的字重、基线与单位距离。密集数字继续按位对齐；一页给少量主读数视觉优先。然后才决定要不要新增一个“关键金融读数”角色，及大金额是否可用带等宽数字特性的 UI 字体。候选字号先限新版 Today／周 B，验证 Research 后再谈全站。[基础字阶](../../apps/web/src/styles/design-tokens/tokens-base.css) · [字体资源](../../apps/web/src/styles/core-fonts.css) |
| **层面、边界、品牌色 · 先做构图** | Today 深色的面板／画布为 1.03∶1，抬升面／面板为 1.07∶1，细边／面板为 1.18∶1。许多区块采用相同背景、圆角和标题行，分组主要依赖边框。主、次、三级文字对基础面板分别为 15.62、5.97、4.83∶1。 | 建议正文先试一个连续工作面，用对齐和必要分割安排阅读顺序。将较强的层面或强调留给当前选中对象、检查侧栏、浮层和可执行操作。对照独立浅底面板时沿用同一组 Token。当前数据支持重新分配强调；全局提亮面板、换 Lapis、统一加阴影各自缺少任务证据。[语义层](../../apps/web/src/styles/design-tokens/tokens-semantic.css) · [主题](../../apps/web/src/styles/themes) |
| **密度、网格与留白 · 修正使用位置** | 正式数据行三档为 34／36／42px，面板内距 8／12／16px。Today 在 compact 下列表用密度行，外层面板另用 20px。正式版中低字号占比又高，于是可能出现框宽松、字和数字同时偏小。 | 持仓和自选共用行基线、数字右沿、单位位和可命中整行。宽屏让出最多空间给正在分析的对象，窄屏按市场→持仓→自选阅读，保留具名续研入口。正式五域上一轮已有 390px 打开侧栏后主区仅余 14px 的现场；该问题属于壳层布局，改间距不会恢复主面。[密度源](../../apps/web/src/styles/design-tokens/tokens-density.css) · [五域现场](../research/workstation-ux-2026-12-03/browser-evidence.md) |
| **图标与控件 · 可先复用** | 正式域导航约 18px、20 单位画布、1.5 线宽。Today 为 24 单位画布上的 1.5 线宽，以 12–20px 显示；相同的线宽数字在屏上会有不同粗细。周 B 的事件图标、底座和理由框有另一套局部处理。正式首页有两个入口图标用了 10% 不透明度。 | 按实绘尺寸并排看导航、续做、资料、原计划、成交五类符号。小箭头和日历适当减细节，金融事件用能辨认的轮廓；行动图标与文字同基线，数据符号与数字同基线。先用正式域图形与控件，按原尺寸检查边缘、居中、键盘焦点和整行命中。通过局部修正仍辨不清，再讨论共享图标尺寸或线宽；暂缺更换整库的证据。[正式域图形](../../apps/web/src/features/navigation/components/domain-icon.tsx) · [首页按钮](../../apps/web/src/features/home/components/home-page.tsx) |
| **图表与数据颜色 · 保留含义，增强可辨性** | 现行顺序色板头两条为蓝、青。各自对深色面板为 7.07／8.78∶1，两线彼此亮度比深色 1.24、浅色 1.03。正式多运行映射保持等宽，以颜色分辨；Today 的两次回测已经另加实虚线。线间亮度比是灰度近似线索，不能用作 WCAG 判罚。 | A 股涨跌、策略身份、账户身份和系统警告各有含义。保留策略颜色与顺序，在重叠处用线型、端点名称、固定日读数补充。净值／回撤、元／百分比／百分点标在对象旁；用中性样式表达净入金、缺测留缺口。待实际图在两主题、无色与交叉处仍会误读，再决定色板是否需变。[图表 Token](../../apps/web/src/styles/design-tokens/tokens-data-viz.css) · [多运行映射](../../apps/web/src/features/backtest/lib/multi-run-mapping.ts) |
| **状态与动效 · 优先读清谁被选中** | 规范已有 hover、pressed、selected、focus 和拖拽，画面是否把键盘焦点、固定日、成交选中关联起来，是组件责任。Today 已能恢复研究日期；周 B 的计划记录有实际行动和确认未行动两个分支。 | 悬停可预览、固定日持续可见、打开证据后能回到同一行。状态以文字、几何或边线补色。切计划时保留账户和周，日期变动保持相邻列对齐；减少动效时同样能看清切换结果。先用现行动效时长，避免在交易数字上做掩盖读数的动画。[交互 Token](../../apps/web/src/styles/design-tokens/tokens-interaction.css) · [交互状态规范](../../apps/web/design/specs/04_interaction_state_spec.md) |

### 一处会直接误导复盘的图形

周 B 早期独立稿用「分项 ÷ 总资产变化」绘制 100% 堆叠条。固定期初 240,000 元和净入金 10,000 元，在 Chromium 内仅替换演示数据，实际运行当时原型的制图函数，得到下列输出。现行工作站已按裁定使用带符号的金额分项。金额均为人民币元，损益已扣费。[早期原型入口](workstation-ux-2026-12-03/weekly-review.prototype.html?variant=B) · [现行周复盘](workstation-ux-2026-12-03/workstation.prototype.html?view=weekly&sample=loss)

| 扣费后损益 | 期末资产 | 图形实际结果 | 应让用户读出的事实 |
| ---: | ---: | --- | --- |
| +2,000 | 252,000 | 83.3%／16.7%，两段正常显示 | 账户增 12,000，其中赚 2,000 |
| −2,000 | 248,000 | 125%／−25%，第二段 SVG 宽度为 −80 | 账户增 8,000，当周投资亏 2,000 |
| −10,000 | 240,000 | 图表说明出现 Infinity% 与 −Infinity% | 期末持平，入金完全抵消亏损 |

建议让「期初 → 净入金／出金 → 投资损益 → 期末」构成一条可核对的金额关系。先试带符号的金额行与零线，若需要再用同单位的增减桥图。验图时再加一笔待解释差额、一个确认未行动的计划。金融语义成立后，蓝金纹理、条高和端点造型才有挑选价值。

### 一处会让 Token 评估得出错误结论的实现差异

正式字阶的 3xl 和 4xl 均映射至 24px。设计文档列出了标题字距 −0.02em，基础 CSS 为 0；正式 `.font-data` 设置了等宽数字，规范还写有斜线零。正式入口又用固定 px 重新声明五个间距、四个字号。浏览器内把**根字号**从 16 改到 20px，同名 12 号字和 12 单位间距在 Today 都从 12 增至 15px，在正式首页都保持 12px。此实验针对 CSS 根字号，并非浏览器整页缩放。以后评估数值变更，应同时看正式加载链与原型的最终计算值和实际绘制字体。[正式样式入口](../../apps/web/src/styles/globals.css) · [设计规范](../../apps/web/DESIGN.md) · [Token 分层约定](../../apps/web/design/specs/14_ditto_token_naming_layering_spec.md)

## 怎样把品质要求落实到全站

| 工作面 | 首屏的视觉中心 | 能验收的动作 |
| --- | --- | --- |
| Today | 市场广度、持仓主要正负贡献和刚触发的自选条件在同一阅读顺序内 | 看清 63.6% 上涨、+840 元由谁贡献、哪两条条件越线；一次回到昨日两次回测的固定日。 |
| Markets | 候选表的标的、前次同口径日期、入选或退出原因 | 周二未打开，周三仍能读出相对周二的新增／退出；展开后回原行，排序和日期保留。 |
| Research | 占主位的同尺度曲线与紧邻的差值 | 先找到差异区间，再固定一天查两边成交与费用，回图时仍是该天。能说出百分比和百分点各指什么。 |
| Portfolio | 左侧资金对账，右侧同一计划的原判断、实际行动和理由 | 在「账户增加、投资亏损」时读对两笔金额；指出为何只买了一半，或为何按计划未行动。 |
| System | 哪个用途受影响、可用数据到哪天、当前能做哪一步 | 从业务页进来能辨认最后可用日、数据缺口和恢复动作；返回后还是原对象。 |

## 本轮对照设计与验法

**先决定页面如何分区。** 已经确定 Today 的内容顺序、续研入口和周 B 的左右分工。本轮对照关注主要数据之间是否需要各自有一块独立面板。建议优先试 **A 连续工作面**，让市场横带、贡献列、自选条件共用对齐线，只给选中对象和研究检查栏明显边界。**B 独立面板**保留各区轻底色与边界，适合快速找熟悉的固定位置，但每个区都要支付标题、内距、分割的空间。研究方向稿支持 A；周 B 的两个任务始终并列，又给 B 提供了正当用途。两种方案都可保持已有功能、主题和金融配色。[布局对照与裁定](../evidence/734-local-handoff/local-tickets/local-132.md)

1. **先只比布局。** 以 11 月 27 日的 Today 为视觉小样，两稿载入相同正式字体和现行 Token，用相同字段、数值、操作名称、正常状态及桌面视口。先问「今天变了什么」，记录本人第一眼、第一次误读和一次研究恢复。周 B 用选定分区规则做迁移检查。这个设计比较不改变正式双版从 Research 开始的交付顺序。
2. **再只比数字角色。** 在同一胜出构图、同字体和密度上，比现有最大 24px 与一个候选主读数字号，例如 36px，只动主金额，单位、列数字和标题相同。随后在 Today 与周 B 用四位、七位、负数、零和「万元／元」核对层级。若变大没有改善首见，沿用当前字阶。即使改善，也只将经本人确认的使用场景纳入共享角色。
3. **最后复核例外与影响。** 深／浅、dense／compact／comfortable、桌面及 390px 窄屏、键盘和减少动效分别取样。打开严重缺数、未触发、跨零与长中文样本。旧版基线按既有双版约定保存，共用语义变更需列出所及工作面和迁移成本。配色、表面层级、图标笔画各自凭具体误读进入讨论。

**证据边界。** 本轮三稿使用 macOS Chromium 151.0.7922.34、1366×768 CSS px、DPR 1，同机比较并读取实际字形。正式首页为当次本机部署的 Web `8e87682f0`；源码为工作区 `198b90f54` 与其中的原型。首屏字号计数按直接非空文本元素、文字矩形中点可见且未被遮盖计算，含壳及状态、不含图画布，计元素而非字数。对比度取自浏览器解析颜色并按 sRGB 相对亮度计算；浅色为切换主题后的 Token 取样，未完成全站浅色或无障碍认证。文字与基础表面抽样、非交互分隔和图线辨识各有不同判定条件。上述证据支持选择下一项视觉实验；跨平台字形、本人首见与长期使用感受仍待验证。[WCAG 文字对比说明](https://www.w3.org/WAI/WCAG22/Understanding/contrast-minimum.html)
