# local-202 · Stage S2：V15 空间建筑与排印大重构 — 6 大高频核心工作台

- 本地 ID：`local-202`
- 状态：`ready-for-agent`
- 标签：`ready-for-agent`
- 负责人：未认领
- 父票：无（全量清零总纲 Stage S2，见 [总纲蓝图](../../plans/2026-12-17-ditto-v15-craft-and-sota-final-closure-roadmap.md)）
- 权威规范：[全栈命名、Schema、API 与深模块规范](../../architecture/naming-schema-and-api-standards.md) · [DESIGN.md](../../../apps/web/DESIGN.md)
- 关联：`local-198` · `local-201` · `local-206`（并入 B8/B10/B11） · [local-219](local-219.md)（上游 API 契约封板） · [local-203](local-203.md) · [V15 原型说明](../../design/2026-12-16-ditto-workstation-v15/README.md)
- Blocked by：[local-219](local-219.md)（在数据湖 `local-213..217`、后端架构 `local-218` 与 `/api/v1` 契约净化 `local-219` 全部封板后实施，确保前端重构直接对接终局 API 路径与比例量纲，零二次返工）
- 创建：2026-12-17 · 更新：2026-12-19（增补零切换成本前端四大底座换装、全栈前端优化与 7 项 V15 SOTA 量化 UI/UX 细则）
- GitHub 同步：无

## Problem Statement

即使清零了运行态 404 与裸 ID（`local-201`），用户肉眼仍感受到现网 React 应用与 95.95 分的 V15 原型之间存在巨大的视觉与交互断层（当前实测六维仅 **54.70 / 100**、Nielsen **17 / 40**）。三路实屏比对与 DOM 遥测揭示了四个结构性根因：

1. **排印字阶塌陷**：V15 依靠 `34px` 主数字（货币符号 `0.54em`、小数位 `0.56em` 退让）与 `22–29px` 结论优先标题建立瞬间可读的瑞士金融秩序；现网全仓 **0 处使用 `34px` 主数字**，80–96% 文本被压死在 `12px`，首页与复盘页可见主标题仅 `13–14px`（步进仅 `1.08:1`）。
2. **圆角卡片套娃与纵向失控**：V15 全部视图采用 **0 张 4 边圆角卡片**的 `100vh` 全幅极细线双栏分屏（左 `--surface-panel-base`、右 `--surface-canvas`、中间 1px 极细线隔离、各自独立滚动）；现网退化为带外边距的多层嵌套圆角卡片瀑布（`/portfolio/risk` 20 卡/8 嵌套/`2.69×` 纵高、`/portfolio/review` 21 卡/14 嵌套/`2.63×` 纵高）。
3. **首屏控件爆炸与渐进披露缺失**：`/research/factors` 在首屏堆出 **79 个交互控件**（字段字典 + 18 个掩码/预处理芯片 + 巨型空白编辑器）且 **0 张分析图表可见**；`/markets/screener` 把 220px 的 Block 1+2 规则表单和原生亮蓝勾选框永久摊开在表格上方，将真正要看的排名穿越表压至 `y = 500px` 且缺少右侧详情检视栏；`/portfolio/signals` 放着无标签的神秘比例按钮 `62/38 48/52 59/41` 并在空态留出 38% 空白断崖。
4. **纯炭主题发闷与原生表单出戏**：纯炭模式缺乏左/右分屏异面明度反差，整体偏灰偏平；全站残留浏览器默认亮蓝 `<input type="checkbox">` 与美式 `mm/dd/yyyy` 日期输入框，严重破坏桌面专业终端质感。
5. **前端底层组件基座薄弱与几何/状态隐患（2026-12-19 全栈技术审计补充）**：① `components/ui` 仅 6 个 `radix-ui` 浅壳，缺乏 `NumberField`（整手/最小价位）、`Popover`/`Menu`/`Tooltip` 逃逸定位与 `Combobox`；② **零图标库**，靠 ~30 处手写 `<svg>`（含 `domain-icon.tsx` `20→18px` 非整数缩放）与裸 Unicode `▾/↗/○/◇/●` 硬撑，跨系统基线漂移；③ 卸载 Recharts 后 25+ 统计图手写裸 SVG 像素算术且无法表达非时间横轴（MAE/MFE 散点、肥尾直方图）；④ `DittoTable` 定高 `540px` 二分偏移虚拟化不适应 `100vh` 弹性分屏与行内展开；⑤ `index.html` 漏 `ultra-compact` 首屏水合、表格全用等宽字体浪费 ~20% 横向列宽、前端 `◇ 试算` 用 JS 浮点存在尾差隐患、局部视图状态散落 `useState`/`sessionStorage` 且 `Vitest` 纯 `jsdom` 无法覆盖真实几何与 Canvas 命中。

## Solution

严格以 V15 原型 1366×768 双主题实屏为视觉权威基准，归零历史组件切换成本，分 3 个原子批次（`S2A → S2B → S2C`）先完成**前端四大轻量组件底座换装 + 全栈工具链优化 + V15 空间建筑与光学排印基座**，再对用户每日最高频使用的 **6 大核心工作台**（`今日 /`、`次日信号`、`组合风险`、`深度复盘`、`因子实验室`、`选股器`）进行彻底的结构重构，将 UI/UX 水位从 **54.70 推升至 86+ / 100**：

1. **前端四大底座换装、V15 光学排印原语、极细线分屏基座与真实几何门（`S2A`）**：升级 `@base-ui/react`（建齐 12 个精密控件含 `QuantNumberField`/`SegmentedControl`/`Combobox`/`Popover`）、引入 `@phosphor-icons/react` 受控 `<DittoIcon />` + 12 枚像素对齐专有量化 SVG（清退裸 Unicode UI 箭头）、引入 `d3-scale/shape/array/hierarchy` 统一量化统计几何与非时间轴图原语、将 `<DittoTable>` 内核换装 `@tanstack/react-table` + `@tanstack/react-virtual`（动态测高 + `nullsLast` 排序 + 4 大同列共尺度表格微原语）；实施 Tabular Sans vs `Geist Mono` 光学分流、全局 `QueryClock` 历史视界 `2px` 琥珀框线、`1366px` 二栏互斥 / `>= 1800px` 三栏主从台、三区键盘焦点指示、`quant-decimal.ts` 定点试算、TanStack Router `validateSearch` 视图深链与 Vitest `browser-ui` Chromium 真实几何测试接缝。
2. **交易决策主线 3 页 V15 像素级重构（`S2B`）**：将 `/` 今日驾驶舱、`/portfolio/signals` 次日信号、`/portfolio/risk` 组合风险完整对齐 V15 参照图的零卡片双栏分屏、主数字带、结论优先横幅与单屏操作流。
3. **研究与复盘主线 3 页 V15 像素级重构（`S2C`）**：将 `/portfolio/review` 深度复盘、`/research/factors` 因子实验室、`/markets/screener` 选股器彻底收起常驻冗余表单与多出口按钮，实现进页即见结论/图表/排名表与右侧交互检视栏。

## User Stories

### A. V15 排印基座、双栏分屏与视觉纪律（`S2A`）
1. 作为长期盯着工作站的个人量化投资者，我希望每页最核心的金额与百分比指标以 `34px` 无衬线展示字体配合等宽数字（`tabular-nums`）呈现，货币符号与小数位退让至 `0.54em`/`0.56em` 且弱化亮度，以便一眼就能锁定最关键的数字而不被 `12px` 灰字淹没。
2. 作为长期盯着工作站的个人量化投资者，我希望每个核心页面的开篇是一句 `22–28px` 的中文结论标题（如当前盈亏结论、最紧急风险提示或市场宽度结论），而不是一行 `13px` 的页面名称加三行说明文字。
3. 作为 1366×768 笔记本与大屏桌面双端用户，我希望核心工作台采用零外边距、全幅 `100vh` 极细线双栏分屏（左主工作面与右上下文检视栏使用不同中性表面色并以 `1px` 极细线分隔、各自独立滚动），不再出现卡片套卡片与底部区块被状态栏切半的现象。
4. 作为夜间使用纯炭（Carbon）主题的交易者，我希望纯炭模式呈现低彩度黑曜石三级层次，左主工作面与右辅助栏之间具有清晰沉稳的明度分离，所有勾选框和日期输入框均为克制的 V15 极细线风格且采用 `YYYY-MM-DD` 中文日期格式，彻底消灭亮蓝原生控件与美式 `mm/dd/yyyy`。

### B. 今日驾驶舱 `/` 重构（`S2B`）
5. 作为早盘/盘中操盘手，我希望打开 `/` 顶部即见 `102px` 无框 4 格极细线主数字带（今日估算浮盈 `34px` · 账户总权益 `34px` · 组合 1R 止损敞口 `34px` · 待办信号与资金核对直达），以便 2 秒内掌握全账户态势。
6. 作为早盘/盘中操盘手，我希望当存在最高优先级风控或退出冲突（如跌出缓冲带、临近止损或单笔超预算）时，主数字带正下方出现 `91px` 暖琥珀底优先决策横幅，给出一句人话结论与唯一深色主按钮（直达对应核对单）；无紧急冲突时优雅收起，不占首屏高度。
7. 作为盘中持仓监控者，我希望首页左侧主体直接呈现 5 列高密度持仓表（标的 · 现价/涨跌 · 今日盈亏贡献条 · 市值/仓位 · 距止损）并带 `按风险优先 | 按盈亏贡献 | 快览 (Space)` 分段控制，且单屏 1366×768 内完整容纳不发生底部截断。
8. 作为日常工作台使用者，我希望首页右侧 `300px` 灰底副栏结构化承载三大区块（风险提醒 · 待复查的研究 · 近期持仓事件）并在底部锚定当日数据波次进度，取代原先空荡的 3 个快捷卡片。

### C. 次日信号 `/portfolio/signals` 重构（`S2B`）
9. 作为盘前/盘后信号执行者，我希望次日信号页移除神秘的 `62/38 48/52 59/41` 比例按钮，改为清晰语义的 `浏览 | 核对 | 批量` 任务模式分段切换，并将活跃策略/待复核/已录/否决统计收敛到标题行单行摘要中（取消多余的 4 零 KPI 卡片行）。
10. 作为盘前/盘后信号执行者，我希望在 `核对` 模式下采用 V15 的 48/52 极细线左右分屏：左侧为高密度信号队列（支持 `J/K` 与多选），右侧直接展示选中标的的三栏对比核对表（原计划 / 同价原量 / 当前试算）、单行风控约束检查（单票 1R 与行业上限）、唯一深色缩量/确认主按钮、行内分笔成交确认单以及默认折叠的 `竞价与盘口` 手风琴。
11. 作为信号队列为空时的使用者，我希望空队列不再保持悬空的 62/38 网格留下右侧 38% 空白断崖，而是完整居中或全幅展示清晰的引导与按需展开的独立 1R 试算工具。
12. 作为跨页巡检者，我希望组合域子导航的 `次日信号` 标签实时附带待复核信号数量徽标（无待办时不显示），以便在账本/风险/复盘页也能感知未处理信号。

### D. 组合风险 `/portfolio/risk` 重构（`S2B`）
13. 作为事前风控审慎者，我希望组合风险页彻底拆平原有的 20 张嵌套卡片与 `2.69×` 纵向长页，回归 V15 100vh 无卡片极细线双栏分屏：左侧上方为情景分段切换（当前实盘 / 试算组合情景）与 4 行约束核对表，中部为带上限竖线刻度的申万一级行业暴露标尺（清晰标示原有占用、新增、超限与 10% ADV 退清天数），底部为 3 格极细线压力测试条。
14. 作为事前风控审慎者，我希望原有的 120 日模拟尾险（VaR/CVaR/Cornish-Fisher/偏度峰度）与按需协方差重算器收敛为紧凑的极细线指标带与按需展开的试算抽屉（样本为 0 时以单行诚实说明折叠，绝不平铺 6 个空 `—` 卡片）。
15. 作为事前风控审慎者，我希望风险页右侧常驻展示 `相关性最高的三组`、`120 日持仓两两相关性矩阵`（采用无障碍发散色阶，不含任何技术黑话说明）以及 `激活因子健康`（含清晰有效样本分母），所有信息一屏尽收眼底。

### E. 深度复盘 `/portfolio/review` 重构（`S2C`）
16. 作为每周固定复盘的交易者，我希望深度复盘页以一句 `28px` 结论大标题开篇（直接报出本期扣费收益及相对模型基线的百分点差，并附 1 行核心归因摘要与防折行的日期区间），右侧仅保留单一 `导出 ▾` 菜单（整合周期 Markdown 报告、原始 Markdown、CSV、PNG，告别 4 个并列重叠按钮）。
17. 作为复盘分析者，我希望页面采用 V15 清晰的 4-Tab 一屏切换（`三账户归因 | 日内成本 TCA | 纪律标签 | 独立盲测`），避免把所有分析面板堆成长达 2.63 屏的套娃卡片；在 `三账户归因` 主视角下采用 100vh 左右双栏（左为 8 步闭合执行 Alpha 瀑布与核账恒等式，右为当前选中归因柱对应的逐笔证据与下周复查提示，支持键盘 `←/→` 切柱与 `Tab` 查证）。
18. 作为尚未绑定独立三轨对照的复盘者，我希望页面不再在顶部工具栏与瀑布空态卡片里重复摆放两套 Paper/Model 下拉选择器，而是在统一入口一次完成绑定。

### F. 因子实验室 `/research/factors` 重构（`S2C`）
19. 作为量化研究员，我希望打开因子实验室的首屏控件总数从 79 个骤降至 ≤ 28 个，将 `字段字典`、12 个可交易池掩码芯片与 6 个预处理流水线芯片默认收敛为紧凑的摘要胶囊与按需展开抽屉/浮层，消除重复的 `因子库 / 外部信号` 与 `因子库浏览` 双入口。
20. 作为量化研究员，我希望公式编辑器在常态下收敛为顶部 56px 可展开的表达式条（聚焦或点击展开编辑完整多行 CodeMirror IDE），并附带单一主按钮 `转为新策略草稿 →`，以便把首屏 ≥ 70% 的面积留给真正的分析图表。
21. 作为量化研究员，我希望进入因子实验室时自动加载最近一次评估或默认经典配方的实时诊断结果（无缓存时提供一键启动），使左侧直接呈现 `分组净值 Q1–Q5`、`月度 Rank IC`（键盘 `←/→` 选月）与 `持有期衰减`，右侧直接呈现 `选择研究问题`、`环境高亮` 与 `已证伪假设归档`。

### G. 选股器 `/markets/screener` 重构（`S2C`）
22. 作为每日收盘后筛选候选标的的投资者，我希望打开选股器立即看到顶部 44px 紧凑控制条（`全部 | 新增 | 退出` 变化分段 + 预设方案 + `编辑筛选条件 ▾` 触发钮），紧接全幅高密度排名穿越表（左栏）与 `340px` 当前聚焦标的详情检视栏（右栏，含排名轨迹、`保存观察` 与 `打开图表`），支持 `J/K` 无缝逐行检视。
23. 作为需要调整筛选条件的研究员，我希望原有的 Block 1 + Block 2 规则构建表单收敛在按需展开的抽屉/面板中，平时不占用表格上方的 220px 黄金高度，编辑保存后即刻刷新排名结果。

## Implementation Decisions

### 1. 批次 `S2A` — 前端四大底座换装、V15 光学排印原语、极细线分屏基座与几何守护
- **四大轻量组件底座与前端工具链升级（单写者统一更新 `package.json`、`pnpm-lock.yaml` 与 `vite.config.ts` Rolldown 分包）**：
  - **`@base-ui/react` 替换 `radix-ui`**：建齐 `Button`、`SegmentedControl`、`QuantNumberField`（100 股整手、`0.01`/`0.001` 价位步进、`Shift+↑/↓` 10× 步进）、`Combobox`（修复 `⌘K` 滚出视口与焦点逃逸；同时在 `useInstrumentSearchOptions` `hooks/use-instrument-search.ts` 中将调用方传入的种子 ID 向主表异步解析真实代码与简称或由目录命中覆盖，消灭策略防御资产/风险情景/日历/手工起草未输入前的 `#id` 占位，并入 `local-206` B10）、`DittoCheckbox`、`DittoDateInput`（`YYYY-MM-DD`）、`Popover`、`Menu`、`Tooltip`（共享延迟组 + `Positioner` 逃逸裁剪）、`Dialog`、`Drawer`、`Tabs`。
  - **`@phosphor-icons/react` 受控 `<DittoIcon />` + 12 枚 `16×16`/`18×18` 整数像素对齐量化专有 SVG**：`16px Regular` 常规、`13–14px Bold` 紧凑、`Fill` 激活态；修复 `domain-icon.tsx` `20→18px` 亚像素发虚；三态决策符（`○/◇/●`）与 UI 控件箭头全面禁用裸 Unicode，标题与普通表头零装饰图标。
  - **`d3-scale` + `d3-shape` + `d3-array` + `d3-hierarchy` 统计几何层**：消除手写像素插值与命中错位（`<rect>` 自身即命中与键盘单点漫游焦点目标），支撑非时间横轴专业图表（MAE/MFE 偏移散点图、120 日 Cornish-Fisher/CVaR 肥尾分布直方图、AUM 容量曲线），并将仓内三份重复的末端标签防碰撞求解器（`components/chart/cockpit/right-end-labels.ts` `resolveLabelPositions`、`collision-price-labels-overlay.ts` 与宏观迷你图 `spreadEndLabels`）收敛为单一共享纯函数（统一上下边界钳位、前向推开与溢出回推规则，并入 `local-206` B8）。
  - **`@tanstack/react-table` + `@tanstack/react-virtual` 驱动 `<DittoTable>` 内核**：`ResizeObserver` 动态行高适配 `100vh` 分屏与行内展开、强制 `nullsLast` 排序、首列冻结阴影、保留 `J/K + Space + Enter`；统一 **4 大同列共尺度表格微原语**（`ZeroAxisContributionBar`、`RankTrajectoryCell` 标清 `○前 → ●今 │ 越右越前` 渐粗楔形线与 `Top K1` 4% 钢蓝区、`StopDistanceBullet`、`ShareConservationBar`）。
  - **状态、定点算术、陈旧缓存提示、水合与字体分包**：可深链视图上下文（`tab/mode/account/focusMonth`）迁入 `@tanstack/react-router` `validateSearch`；`QueryProvider` 实施历史/收盘 PIT 长缓存 + 确定性失效分层 `staleTime`，并在顶栏警示/数据健康胶囊 `title` 与悬停描述中附带 `dataUpdatedAt`（「上次核对时间」）、在 `/instruments/$id` 身份后台刷新失败但保留缓存数据（`isError && data`）时渲染单行轻量「身份信息可能已过期」提示（并入 `local-206` B11）；新增零依赖 `src/lib/quant-decimal.ts` 定点算术支撑 `◇ 当前试算`；修复 `index.html` `ultra-compact` 首屏水合漏项；将 3 份静态 `Geist Mono` 合一为 `@fontsource-variable/geist-mono` 并预加载核心 Latin WOFF2（保持纯 Oxc `@vitejs/plugin-react`，不回引 Babel）。
- **FSD 五层单向架构、目录同构去版本化与 TanStack Query v5 `queryOptions` + `select` ViewModel 底座**：
  - **引入轻量 `src/entities/{instrument,account,query-clock}/` 封堵 `src/api/*` 后门**：将原先越界放在 `src/api/` 下的 5 个业务模块（`signal-plans.ts`、`research-workspace.ts`、`intraday.ts`、`watchlist-items.ts`、`instrument-search.ts`）分别归位至 `src/entities/` 或所属 `src/features/<domain>/api/`，收紧 `apps/web/dependency-cruiser.config.mjs` 强制 `shared -> entities -> features -> workflows -> routes` 单向依赖，并**机器禁止 `src/components/**` 通用组件直接调用 `useQuery` / `useMutation`**。
  - **Feature 目录与路由域同构 + Store 归位 + 前端去 `v2`/`v3` 化**：重命名错位目录（`features/selection -> features/screener`、`features/home -> features/today`、`features/strategy -> features/strategies`），将 7 个散落的 Zustand Store 统一归位至 `<feature>/stores/*-store.ts`（导出 `use*Store`），彻底清除前端生产文件与导出符号中的 `-v2` / `-v3` 后缀（如 `screener-v2-page.tsx -> screener-page.tsx`、`strategy-studio-v3-page.tsx -> strategy-studio-page.tsx`、`markets-v2.ts -> markets.ts`）。
  - **`queryOptions()` 工厂 + `select: mapDtoToViewModel` 解耦巨型组件**：在 `S2B` 与 `S2C` 重构 6 大核心页面时，同步将散落在 `.tsx` 内的 6–12 个内联 `useQuery`/`useMutation` 抽离为 `features/<domain>/queries/*.ts`（`queryOptions` 工厂，缓存保留原始 Wire DTO）与 `features/<domain>/model/*.ts`（纯函数 `select` 转换为 `camelCase` ViewModel），将 `signals-page.tsx`（2,225 行）、`review-cockpit-page.tsx`（1,820 行）、`screener-page.tsx`（1,449 行）拆解为单文件 `<= 400` 行的纯视图子组件，JSX 内零直读后端 `snake_case` Wire 属性。
- **核心光学排印规范**：
  - `.ditto-figure`：`Geist Sans` + `Inter`（Tabular Sans）、`34px`、`font-weight: 600`、`line-height: 1.02`、`font-variant-numeric: tabular-nums lining-nums`、`letter-spacing: -0.028em`；`.num-currency` `0.54em`、`.num-decimal` `0.56em` 退让。
  - `.ditto-verdict`：`22–28px`、`font-weight: 600`、`line-height: 1.22`、`letter-spacing: -0.015em`。
  - **数字字体光学分流**：密集表格金额与百分比列采用 `Inter`/`Geist Sans` `500` + `tabular-nums lining-nums`（省 ~20% 列宽且小数点对齐，匹配 `400` 字重中文简称）；`Geist Mono`（`tabular-nums slashed-zero`）专用于 6 位证券代码、时间戳、DSL 公式、快照哈希与整手输入；同步调整 `design-system-compliance.test.ts` 仅对 `globals.css` 内 `>= 22px` 展示类放行光学负字距。
- **全幅 100vh 极细线分屏基座（`WorkspaceSplitLayout`）、时空框线与大屏三栏适配**：强制 `padding: 0`、左 `--surface-panel-base` / 右 `--surface-canvas` / `1px` 分隔；`1366–1600px` 严守二栏（`Space` 快览原地 `55/45` 替换右栏），`>= 1800px / 4K` 支持钉住**三栏主从台（`42% 表 │ 36% 联动 K 线 │ 22% 检视核对单`）**；`QueryClock != latest` 或盲测态在 `44px` 顶栏下沿拉通 `2px` `--temporal-historical-rule` 琥珀视界线；获焦面板顶部点亮 `1px` `--brand-accent` 线并在 `28px` 状态栏提示当前面板快捷键。
- **Carbon 纯炭双面层次、工艺守护与 Vitest Browser 几何门**：微调纯炭三级中性表面（chrome ≈ `L 0.155`、canvas ≈ `L 0.180`、panel ≈ `L 0.205`，`C ≤ 0.003`）；扩展静态工艺脚本阻断 `<main>` 嵌套圆角卡与 UI 裸 Unicode 箭头；在 `vitest.config.ts` 新增基于 Playwright Chromium 的 `browser-ui` 真实几何组件测试工程。

### 2. 批次 `S2B` — 交易三页（`/` · `/portfolio/signals` · `/portfolio/risk`）V15 重构与三时相/定点试算接线
- **今日驾驶舱 `/`**：取消旧版上置低密度宏观/广度大区块，将宏观摘要精简为紧凑单行（或在有缺失时退让至市场页入口）；左主区严格按三段极细线排布：`102px` 4 格主数字带 → 条件式 `91px` 琥珀优先决策横幅 → 5 列持仓表（接入 `ZeroAxisContributionBar` 共用零轴贡献条与 `StopDistanceBullet` 距止损尺，排序与分段同步至 URL `validateSearch`；盘中实时参考价静默标 `盘中 HH:mm · 非PIT`，早盘 `09:15–09:29` 提示竞价异动，休市与历史 `QueryClock` 零轮询；`Space` 原地 `55/45` 替换右栏快览，`>= 1800px` 支持钉住三栏同屏）；右 `300px` 副栏统一呈现风险提醒、待复查研究、近期持仓事件及底部波次状态条。
- **次日信号 `/portfolio/signals`**：移除 `62/38 48/52 59/41` 自定义比例按钮，替换为 V15 三态任务模式 `SegmentedControl`（`浏览` 宽表 / `核对` 48:52 决策双栏 / `批量` 勾选组合试算，接入 URL `validateSearch`；早盘 `09:15–09:29` 顶栏自动浮现 `竞价跳空/撤单异常 (N)` 快捷过滤胶囊）；空态采用全幅引导 + 可展开独立试算面板，零悬空网格；左栏信号行展示 `ShareConservationBar` 股数守恒条；右侧核对栏完整呈现三栏试算对比（经 `quant-decimal.ts` 定点十进制计算，零浮点尾差）、单行风控限额检查、一键缩量主 CTA、`QuantNumberField` 分笔整手/价位确认单与折叠竞价盘口（`>= 1800px` 可钉住中间联动 K 线并支持拖拽 `◇` 试算线）；子导航标签订阅未复核信号计数渲染小徽标。
- **组合风险 `/portfolio/risk`**：拆除 20 个独立卡片，转为 `WorkspaceSplitLayout`（左 62% / 右 38%，情景切换接入 URL `validateSearch`）：左栏自上而下为情景切换条、4 行约束核对表、申万一级行业暴露标尺（含上限刻度线与 ADV 退清天数）与底部 3 格压力条，120 日尾险/肥尾指标、**`d3-scale` 120 日 Cornish-Fisher / 99% CVaR 肥尾收益分布直方图**与按需 VaR 协方差重算收纳为顶部紧凑可展开面板；右栏为 Top-3 高相关对、发散色阶相关矩阵与激活因子健康列表。

### 3. 批次 `S2C` — 研究与复盘三页（`/portfolio/review` · `/research/factors` · `/markets/screener`）V15 重构与统计几何接线
- **深度复盘 `/portfolio/review`**：将原先 2 行臃肿工具栏压缩为 V15 单一结论头部（`28px` 收益结论 + 1 行摘要 + 日期防折行 + 4-Tab `SegmentedControl` `三账户归因 | 日内成本 TCA | 纪律标签 | 独立盲测` + 单个 `@base-ui/react` `导出` Menu）；4-Tab 状态同步至 URL `validateSearch` 并互斥渲染保证 100vh 单屏无长滚动；`三账户归因` 左栏采用 `d3-scale` 渲染 8 步闭合执行 Alpha 瀑布（`<rect>` 自身即点击命中区与 `roving tabindex` 键盘 `←/→` 停靠点，彻底根治正负柱错选与轴重叠），右栏配 `ZeroAxisContributionBar` 逐笔证据；`日内成本 TCA` 右栏采用 `d3-scale` 非时间轴原语渲染 **T+0 5m MAE/MFE 盘中偏移散点图**；`独立盲测` 自动激活顶栏 `2px` 琥珀历史视界线并隐藏实时时钟/告警。
- **因子实验室 `/research/factors`**：将字段字典、18 个掩码/预处理芯片与因子库/外部信号统一收敛为顶部 56px 公式条（懒加载 CodeMirror 6 单行胶囊→点击展开多行，含字段 PIT `available_at` 徽标与 `ext.*` 高亮）旁的 `@base-ui/react` Popover/Drawer 摘要触发胶囊，消除双“因子库”入口；页面下方为 100vh 双栏（左：Q1–Q5 分组净值 + `d3-scale` 单停靠点键盘 `←/→` `月度 Rank IC` + 含 Newey-West 误差线的 `持有期衰减`；右：研究问题卡片 + 环境高亮 4 格 + 已证伪归档），观察月与研究问题同步至 `validateSearch`（保障 `⌘K → Esc` 无损恢复原月焦点），进页自动恢复上次评估结果或一键加载默认经典配方。
- **选股器 `/markets/screener`**：将 Block 1 + Block 2 筛选条件编辑器移入可折叠抽屉（默认收起，全部采用 `DittoCheckbox` 与 `QuantNumberField`），首屏顶部仅留 48px 单行栏（`全部 | 新增 | 退出` + 方案切换 + `编辑筛选条件 (N)`，同步至 `validateSearch`），下方直接呈现 `WorkspaceSplitLayout`（左：`@tanstack/react-table`+`virtual` 驱动的 5,500 股排名穿越表，表头明确 `排名轨迹（○前 → ●今 │ 越右越前）`，`RankTrajectoryCell` 右侧 `Top K1` 铺 4% 钢蓝底纹并以渐粗楔形线表达方向；右 `340px`：聚焦标的详情、历史排名轨迹、快速加观察与打开图表）。

## Testing Decisions

- **好测试的标准**：验证真实渲染后的空间约束、信息层级与核心用户操作路径，不耦合内部 CSS 类名细节。
- **复用高层接缝**：
  - **接缝 4（Vitest `jsdom` 行为测试 + `browser-ui` Chromium 真实几何测试 + 令牌对比度门禁）**：针对重构后的 6 个核心工作台验证默认进页即可操作（选股器抽屉与 `RankTrajectoryCell` 方向楔形、因子实验室掩码胶囊与图表首屏呈现、信号页三态模式切换/`QuantNumberField` 定点试算与空态无悬空右栏、复盘页 4-Tab 切换与 MAE/MFE 偏移散点图、风险页情景切换与 120 日肥尾分布抽屉、首页主数字与 5 列持仓排序），在 `browser-ui` 中实测 `@tanstack/react-virtual` 动态行高、`@base-ui/react` `Positioner` 边界翻转与 `d3-scale` SVG 命中几何，并确保 `task web-ci` 100% 4 向 WCAG 对比度与 `>= 90%` patch 覆盖率通过。
  - **接缝 3（Playwright 1366×768 视觉与工艺回归）**：在真实 Granian + 构建产物上验证 6 页在 Mist 与 Carbon 下满足：0 嵌套圆角卡片、0 双滚动条、主数字计算字号 `>= 28px`、核心页有效滚动高度受控（不再 `2.6×` 膨胀）、首屏控件数大幅收敛（因子实验室 `<= 32`、选股器 `<= 30`）、无底部截断、4 向 Axe 0 严重违规。
- **先例参考**：复用 `apps/web` 既有 Vitest RTL 测试习惯、`audit:tokens` 与 `tests/system/v15-visual-craft.spec.ts`。

## Out of Scope

- 其余 11 个工作台路由（`/markets`、`/markets/watchlist`、`/instruments/$id`、`/markets/calendar`、`/research/backtests`、`/portfolio/accounts`、`/research/strategies`、`/system`、`/system/settings` 等）的结构重构归属 [local-203](local-203.md)。
- 后端多资产引擎与策略同源核心重构归属 [local-204](local-204.md)。
- **明确拒引清单（防止过度工程化与构建退化）**：严禁为 React Compiler 回引 `@babel/core` / `babel-plugin-react-compiler`（保持 Vite 8 纯 Oxc 极速编译链）；严禁引入 `react-hook-form`、`zod`、`@luxalgo/vela`、`klinecharts`、`echarts`、`ag-grid-*`、`@finos/perspective` 或 `lucide-react`。
- **批准依赖变更边界（限 `S2A` 单写者变更 `apps/web/package.json` + `pnpm-lock.yaml`）**：新增 `@base-ui/react`、`@phosphor-icons/react`、`@tanstack/react-table`、`@tanstack/react-virtual`、`d3-scale`、`d3-shape`、`d3-array`、`d3-hierarchy`、`@fontsource-variable/geist-mono`、`@vitest/browser` 及对应 `@types/d3-*`，升级 `lightweight-charts` 至 `^5.3.0`，同步移除 `radix-ui` 与静态 `@fontsource/geist-mono`。

## Further Notes

### 逐批次原子执行清单与量化退场门

| 批次 | 核心执行步骤 | 量化退场门（Exit Criteria） |
|---|---|---|
| **`S2A`** | 1. 四大轻量底座换装：`@base-ui/react`（12 个精密控件含 `QuantNumberField`/`SegmentedControl`/`Combobox` 种子 ID 主表标签解析 `B10`/`Popover`）、`@phosphor-icons/react`（`<DittoIcon />` + 12 枚像素对齐专有量化 SVG）、`d3-scale/shape/array/hierarchy` 统计几何层（含三处末端标签防碰撞求解器归一 `B8`）、`@tanstack/react-table`+`virtual` 动态测高与 `nullsLast` 表格内核 + 4 大表格微原语 + `quant-decimal.ts` 定点算术 + 顶栏健康胶囊 `dataUpdatedAt` 与标的身份过期提示 `B11`<br>2. FSD 架构与去版本化：建立 `src/entities/{instrument,account,query-clock}/` 迁出 `src/api/` 5 个越界业务模块并收紧 `dependency-cruiser.config.mjs`（禁 `src/components/**` 直调 `useQuery`）；重命名 `features/{today,screener,strategies}`、统一 `<feature>/stores/*-store.ts` 并清除前端全部 `-v2`/`-v3` 生产文件名与导出符号后缀<br>3. 恢复 `.ditto-figure`（`34px` Tabular Sans + `-0.028em` + `0.54em/0.56em` 退让）、`.ditto-verdict`（`22–28px`）与表格数字 Tabular Sans / 代码 `Geist Mono`（单可变 WOFF2）光学分流；修 `index.html` `ultra-compact` 首屏水合与 `design-system-compliance.test.ts` 展示字距规则<br>4. 抽离 `WorkspaceSplitLayout`（`1366` 二栏互斥 / `>=1800px` 三栏主从 + 三区焦点顶线与状态栏键提示）、全局 `QueryClock` `2px` 历史琥珀视界线、`HairlineBand`、`AlertRibbon`、`FilterDrawerTrigger`；校准 Carbon 黑曜石三级明度；升级工艺守护门并上线 Vitest `browser-ui` Chromium 真实几何单测工程 | - `dependency-cruiser` FSD 五层单向规则 0 违规、`src/api/` 0 业务域模块残留、前端生产文件 0 `-v2`/`-v3` 后缀<br>- `pnpm run build:tokens:check` 与 `audit:tokens` 1,020+ 四向 WCAG AA 0 失败<br>- `task web-build` 首屏 JS `<= 300 KiB` gz、字体 `<= 300 KiB` raw<br>- Vitest `unit` + `browser-ui` 几何套件全绿，0 原生蓝勾选框/美式日期框/裸 Unicode UI 箭头残留，末端防碰撞求解器单源化且种子标的默认显真名 |
| **`S2B`** | 1. **今日 `/`**（对照 `1366-mist/carbon-view-today.png`）：102px 4 格主数字带 → 条件式 91px 琥珀优先决策横幅 → 5 列高密度持仓表（补齐现价/涨跌/贡献条/市值仓位/距止损与 `按风险/按盈亏/快览` 分段）→ 300px 灰底右栏（风险提醒·待复查研究·近期事件·底部波次条）<br>2. **次日信号 `/portfolio/signals`**（对照 `1366-mist/carbon-view-signals.png`）：移除 `62/38 48/52 59/41` 换 `浏览/核对/批量`；删多余 4 零 KPI 卡；`核对` 态 48/52 极细线分屏（左队列 + 右三栏试算/单行约束/缩量主钮/分笔确认/折叠竞价）；空队列全幅展示消 38% 空白；子导航挂未复核徽标<br>3. **组合风险 `/portfolio/risk`**（对照 `1366-mist/carbon-view-risk.png`）：拆平 20 张嵌套卡为 62/38 无卡片双栏（左：情景分段 + 4 行约束表 + 带上限刻度的行业暴露标尺 + 底部 3 格压力条，120 日尾险与 VaR 重算收入抽屉/紧凑条；右：Top-3 高相关对 + 相关矩阵 + 因子健康） | - 三页 1366×768 双主题实屏：**0 嵌套圆角卡 · 0 双滚动条 · `scroll_ratio <= 1.15`**<br>- 首页主数字 `>= 30px`、底部零截断<br>- 信号空态无悬空右栏、非空态一键缩量与分笔确认流完整<br>- 风险页 0 空白 `—` 卡片墙 |
| **`S2C`** | 1. **深度复盘 `/portfolio/review`**（对照 `1366-mist/carbon-view-review.png`）：`28px` 结论头 + 单行摘要 + 防折行日期 + V15 4-Tab 一屏互斥切换（`三账户归因 / 日内成本 TCA / 纪律标签 / 独立盲测`）+ 单一 `导出 ▾` 菜单 + 删重复对照下拉框 + 58/42 瀑布证据双栏<br>2. **因子实验室 `/research/factors`**（对照 `1366-mist/carbon-view-factors.png`）：56px 可展开顶部公式条 + `字典与因子库 ▾` 与 `掩码·预处理 ▾` 两枚摘要胶囊（合并原 79 控件、去重双因子库钮）+ `转为新策略草稿 →` 主钮；下 62/38 满屏承载 Q1–Q5 + 月度 IC + 衰减图（左）与研究问题/环境高亮/证伪归档（右），进页自动恢复上次诊断<br>3. **选股器 `/markets/screener`**（对照 `1366-mist/carbon-view-screener.png`）：Block 1+2 表单默认收进 `编辑筛选条件 (N) ▾` 抽屉；顶部 48px 控制条直连左排名穿越表 + 右 `340px` 聚焦标的检视栏（随 `J/K` 实时联动） | - 三页 1366×768 双主题实屏：**0 嵌套圆角卡 · 0 双滚动条 · `scroll_ratio <= 1.20`**<br>- 因子实验室首屏控件 `<= 32`、图表区占屏 `>= 65%`<br>- 选股器首行表头 `y <= 145px` 且右检视栏完整可用<br>- 复盘页仅 1 个导出入口、4-Tab 零纵向堆积<br>- 包体预算（JS `<= 300 KiB` gz）与 `task web-ci` 全绿 |

- **视觉自检硬动作**：`S2B` 与 `S2C` 每批合入前必须实际截取 `1366×768` Mist/Carbon 生产构建截图并与 V15 原型截图逐屏核验。
