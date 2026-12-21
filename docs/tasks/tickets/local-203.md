# local-203 · Stage S3：V15 其余 11 页全覆盖收口与真实视觉像素门禁

- 本地 ID：`local-203`
- 状态：`ready-for-agent`
- 标签：`ready-for-agent`
- 负责人：未认领
- 父票：无（全量清零总纲 Stage S3，见 [总纲蓝图](../../plans/2026-12-17-ditto-v15-craft-and-sota-final-closure-roadmap.md)）
- 权威规范：[全栈命名、Schema、API 与深模块规范](../../architecture/naming-schema-and-api-standards.md) · [DESIGN.md](../../../apps/web/DESIGN.md)
- 关联：`local-198` · `local-206`（并入 B7/B9） · `local-219`（已核销） · `local-202`（Stage S2，已合入核销） · [V15 原型说明](../../design/2026-12-16-ditto-workstation-v15/README.md)
- Blocked by：无（前置 `local-202` Stage S2 已完成实现并合入核销，现为前端主线 Frontier 票）
- 创建：2026-12-17 · 更新：2026-12-21（`local-202` 合入解锁并承接 Stage S2 遗留深度收口项）
- GitHub 同步：无

## Problem Statement

在 6 大高频工作台完成重构（`local-202`）后，全站其余 11 个工作台路由仍保留着严重的旧时代 CRUD 后台风格与高认知负担问题，导致用户在日常工作流中跨页切换时体验骤降：

1. **市场与看图域体验割裂**：`/markets` 将行业热力图和 ETF 轮动隐藏在大号边框 Tab 后，默认呈现 4 个被底部截半的宏观象限卡片；`/markets/watchlist` 右侧 300px 永久浪费在三段静态 SQLite 开发说明书上，底部表单被状态栏截断；`/instruments/$id` 在 K 线图上方堆叠 **5 层工具栏（约 190px、31 个控件）** 且 `ChartCockpit` 基准对比叠加能力全站零接线、画线刷新即丢；`/markets/calendar` 把新建表单常驻在底部导致截断。
2. **回测、账户与策略域仍停留在工程调试形态**：`/research/backtests` 仍是一个英文 `Backtest Runs` CI 任务队列表，满屏 24 位哈希截断且 **0 年化/夏普/最大回撤/换手/净值对比**；`/portfolio/accounts` 居中漂浮在灰边里的 SaaS 卡片墙默认强开空白 `Manual` 页签（无视已有 Paper 账户），右侧塞入“边界确认”免责声明框；策略库与工作室存在嵌套卡片且子导航标签与 V15 参照顺序不一致。
3. **系统运维与偏好设置严重膨胀和反直觉**：`/system` 高达 **6,017px（7.83× 视口高度）**、存在嵌套双滚动条、堆砌 26 张卡片（16 嵌套）、67 个状态徽章与 15 行英文 snake_case 受影响用途清单，同行按钮文案漂移（`一键执行 wave1` vs `一键拉取 Wave 1`）；`/system/settings` 采用居中单列把 V15 招牌的实时视觉预览挤到 30 按钮告警矩阵之下完全不可见。
4. **缺少全站 17 路由自动化视觉工艺防回退门禁**：现有自动化只测了少量基础元素，无法自动拦截嵌套卡片、双滚动条、字阶塌陷、低对比度占位或实时 4xx 回归。

## Solution

复用 `local-202` 建立的四大前端底座（`@base-ui/react`、`@phosphor-icons/react` `<DittoIcon />`、`d3-scale` 统计几何层、`@tanstack/react-table`+`virtual`）、V15 光学排印原语与 `WorkspaceSplitLayout` 基座，分 3 个原子批次（`S3A → S3B → S3C`）完成其余 11 个工作台路由的 V15 全覆盖对齐、升级 `ChartCockpit`（Lightweight Charts `5.3+`）直接操纵与多图能力，并上线覆盖全部 17 路由的真实视觉工艺与 DOM 回归守护门，将整体 UI/UX 推升至 **96+ / 100（Nielsen 36+ / 40）**：

1. **市场与看图域全对齐及 `ChartCockpit` 5.3+ 量化画布升级（`S3A`）**：重构 `/markets`、`/markets/watchlist`、`/instruments/$id`、`/markets/calendar`；升级 LWC `5.3+` 支持右侧决策留白槽、A 股分时休市接缝/停牌空槽/涨跌停临近线、图上拖拽 `◇` 试算止损/入场线、悬停 vs `Click` 双游标锚点区间测算、`1+2` 非对称主从多图布局与基准叠加/画线持久化。
2. **研究与账本域全对齐（`S3B`）**：重构 `/research/backtests`、`/portfolio/accounts`、`/research/strategies` 及策略工作室，统一全站子导航标签顺序与命名。
3. **系统运维、设置与 17 路由自动化视觉门（`S3C`）**：重构 `/system` 与 `/system/settings` 彻底消灭 7.83× 纵滚与双滚动条，上线覆盖全 17 路由的 Playwright + DOM + Impeccable 视觉工艺守护门。

## User Stories

### A. 市场与看图域（`S3A`）
1. 作为宏观与板块观察者，我希望打开 `/markets` 市场全景即在一屏内看到 `22px` 市场宽度结论与 3 格核心宏观 KPI 带、中部并排的跨资产归一走势与核心 ETF 轮动表、下方申万一级行业 10 日动量扩散热力图（并可通过同域轻量切换深入宏观四象限与行业树图细节），不再被大号边框 Tab 割裂。
2. 作为跟踪候选标的的投资者，我希望 `/markets/watchlist` 删掉右侧 300px 静态 SQLite 说明书，改回 V15 交互式检视栏——展示聚焦标的的可视化 `PriceRuler`（止损—入场—现价—目标相对标尺）、失效条件、关注依据以及 `核对计划 | 看最新 5 分钟图` 快捷入口；“记录次日计划”以抽屉按需打开，不截断底部表格。
3. 作为 PA/ICT/威科夫盘中复核者，我希望 `/instruments/$id` 标的看图页将 K 线图上方原有的 5 层工具栏（~190px）压缩为 V15 精炼的 **2 行控制栏**（第 1 行标的名/现价/涨跌/计划状态与视图切换，第 2 行 5 周期 + `计划线 / VWAP / VPOC` + `指标 ▾` + `区间与复权 ▾` + `专注 (F)`），把 ≥85% 的视口还给 K 线与右侧盘口/速切栏。
4. 作为看图对比分析者，我希望在 `/instruments/$id` 图表顶栏可以直接叠加宽基指数（如沪深 300）或其他标的的归一对比曲线（真实消费 `ChartCockpit` 基准叠加能力），并且我绘制的趋势线/水平线/价格通道按标的持久保存，切股或刷新后不丢失。
5. 作为事件跟踪者，我希望 `/markets/calendar` 采用 100vh 极细线双栏分屏（左为完整月历网格并高亮今天与简洁事件胶囊，右为选中日期或筛选视图的事件明细与持仓退出进度），将“新增个人事件”收纳至触发抽屉中，零截断。

### B. 研究与账本域（`S3B`）
6. 作为量化策略研究员，我希望 `/research/backtests` 彻底告别英文 CI 任务队列表，展示全中文绩效对比工作台：每行直接展示策略名称、版本、引擎（Track 1 / Track 2）、可比区间、年化收益、夏普比率、最大回撤与换手成本，不再展示截断的 24 位哈希；勾选 2 条以上运行后原地呈现双缩放净值曲线与右侧首分歧归因明细。
7. 作为管理三账户的个人投资者，我希望 `/portfolio/accounts` 废除居中的 SaaS 大卡片墙和右侧静态“边界确认”免责声明，回归 V15 全幅极细线双栏：顶部 `34px` 当前账户权益与近 1 年 TWR 配合紧凑 3 态分段切换（`Model 目标 | Paper 模拟 | Manual 实盘`，默认落位首个有数据账户），左侧展示三账户 TWR 净值对比与持仓/流水表，右侧 `348px` 灰底栏常驻 6 字段实盘登记单及券商快照对账/交割单导入抽屉入口。
8. 作为策略研发者，我希望 `/research/strategies` 策略库与策略工作室消除嵌套圆角卡片、采用极细线双栏排布，并确保全站五域的子标签名称与顺序与 V15 一致（市场域保留便捷看图入口、研究域清晰呈现因子实验室/策略库/策略工作室/回测记录、组合域按次日信号/三账户账本/组合风险/深度复盘排序）。

### C. 系统运维、偏好设置与 17 路由像素守护（`S3C`）
9. 作为本地工作站运维者，我希望 `/system` 彻底终结 `6017px (7.83×)` 纵向调试墙和双滚动条，按 V15 重构为 100vh 极细线双栏：左栏呈现 `22px` 人话业务就绪结论（如“可看盘，也可核对信号”或清晰冷启动指引）、4 波次水平时钟轴（08:45 · 17:30 · 20:15 · 22:15）与 4 行波次状态表；右栏呈现当前选中波次详情、ADR 0024 三库存储（`workstation.sqlite` / `reference.sqlite` / `lake_catalog.sqlite`）与每日热备回执、日内缓存与快捷操作；27 表水位矩阵（`local-217` 规范化后 27 表，[local-204](local-204.md) 扩表后 29 表）、DQ 隔离记录与历史漂移日志收入清晰的二级标签页，彻底移除 15 行英文 snake_case 列表并统一按钮文案。
10. 作为注重长时间护眼与信息密度的桌面使用者，我希望 `/system/settings` 采用 V15 50/50 左右极细线分屏：左侧承载主题（银雾/纯炭）、涨跌配色（中国红涨绿跌/国际绿涨红跌）、信息密度四档及可折叠的告警规则偏好矩阵；右侧常驻活体预览（`+¥8,530.00` 主数字、5 行实时密度持仓表与临界状态样板），点击任意选项立即在同屏右侧看到真实变化。
11. 作为工程维护者，我希望每次 PR 的自动化监督测试对全部 17 条路由在 `1366×768` 双主题下自动执行 V15 视觉工艺与结构断言，一旦有人重新引入卡片套娃、双滚动条、扁平字阶、低对比度占位、重复 `<h1>` 或开屏 4xx 即刻阻断合入。

## Implementation Decisions

### 1. 批次 `S3A` — 市场与看图域重构及图表能力完整接线
- **市场全景 `/markets`**：重构默认总览为 V15 三段一体化无卡片布局（`100px` 结论+3 KPI 带 → 中部 58/42 跨资产归一走势与核心 ETF 轮动 → 底部申万一级 10 日动量热力图）；将原有宏观四象限深度图、申万树图与完整 ETF 筛选矩阵保留为同一页面内的轻量视角切换，既不丢失已建成的深度分析功能，又保证首屏呈现 V15 权威全景。
- **混合自选 `/markets/watchlist`**：移除静态“保存与证据边界”文本栏，使用 `WorkspaceSplitLayout` 右侧 `340px` 渲染聚焦标的的 `PriceRuler`、关注依据、失效条件与操作按钮；计划编辑收进抽屉。
- **标的看图 `/instruments/$id` 与 `ChartCockpit`（LWC 5.3+）量化交互进化**：
  - 将 5 层工具栏重构为 2 行紧凑栏（指标多选与复权/日期区间收入 `@base-ui/react` 轻浮层，去除英文 `experimental` 字样，周期/视角/对比状态同步至 TanStack Router `validateSearch`）；
  - 在标的看图容器层接通 `ChartCockpit` 的 `comparisonSeries` 接口，支持选择沪深 300/中证 500/中证 1000 或自选标的叠加对比；画线标注按 `instrument_id` 持久化至本地存储（并支持一键清空）；
  - **四项画布级量化升级**：① 右侧 `17%–25%` 决策留白槽（Decision Margin）+ 折线引线接管默认杂乱 Y 轴 `lastValueVisible`；② A 股分时 `09:30/13:00` 休市接缝微虚线、个股停牌空槽（严禁跨停牌伪连线）与距涨跌停 `2.5%` 内自动浮现天花板/地板线；③ 图上直接拖拽 `◇` 试算止损/入场线（按 `quant-decimal.ts` 吸附 `0.01/0.001` 价位，60fps 联动 `1R` 股数与风险预算）；④ 悬停临时游标 vs `Click` 锁定锚点日 `📌 MM-DD`（固定右栏证据并实时显示悬停区间 `Δ` 收益/超额）；多图分屏增补实战高频 **`1+2` 非对称主从布局**（左 56% 日线结构+`VPOC`，右上 44% `15m/5m` `VWAP`，右下 44% 行业 ETF/基准）及 `[◉ 时间] [○ 标的] [○ 区间]` 显式同步胶囊。
- **事件日历 `/markets/calendar`**：改用 100vh 双栏分屏，新建个人事件按钮弹出轻量抽屉；月历单元格使用紧凑中文短标签防截断。

### 2. 批次 `S3B` — 回测、账本与策略域重构
- **回测记录 `/research/backtests`**：后端列表摘要契约如缺失核心绩效字段（年化、夏普、最大回撤、换手、引擎轨、可比区间）则以向后兼容增量补齐；前端全面中文化并取消 24 位哈希主展示，勾选 2 条及以上运行（状态同步至 `validateSearch`）原地呈现双缩放净值对比（支持 `Click` 钉住分歧锚点日测算区间 `Δ`）与右侧首分歧归因；单运行详情采用 `d3-scale` 非时间轴原语准确绘制 AUM 资金容量衰减曲线。
- **三账户账本 `/portfolio/accounts`**：取消居中 `max-w-5xl` 与 3 张巨型多行切换卡片，改为全幅极细线双栏：顶部 `34px` 账户权益 + 紧凑三态分段切户（账户类型与子 Tab 同步至 URL `validateSearch`），初始化默认选择首个非空账户（无任何账户时才呈简洁内联开户引导）；右栏 `348px` `--surface-canvas` 固定承载 6 字段实盘登记单（`Combobox` 标的 + `QuantNumberField` 整手数量/价格 + `quant-decimal.ts` 定点校验 + 按账户严格草稿隔离）及快照对账/交割单导入入口。
- **策略库与工作室**：消除卡片套娃并统一域子导航标签文案、顺序与计数徽标，与 V15 信息架构保持完全一致（不增减 17 条生产路由总数）。

### 3. 批次 `S3C` — 系统、设置重构与 17 路由视觉回归门禁
- **数据与调度 `/system`**：用 `WorkspaceSplitLayout` 重构为单屏 2 栏总览（左：人话业务结论 + 4 波次时钟轴 + 4 行波次表；右：波次详情/冷启动入口/ADR 0024 三库 `workstation.sqlite`、`reference.sqlite`、`lake_catalog.sqlite` 真实体积与热备探针/缓存控制），通过页面内二级 Tab（`运行总览 | 27/29 表水位 | DQ 隔离 | 漂移日志`）隔离高行数明细表，彻底消除 `7.83×` 纵滚、嵌套双滚动条与 67 徽章倾泻。
- **偏好设置 `/system/settings`**：用 50/50 `WorkspaceSplitLayout` 让右侧活体视觉预览常驻首屏，左侧将 7 行×3 开关的告警规则矩阵收入可折叠区域（默认折叠或切 Tab，点击即展），消除底部截断。
- **17 路由自动化视觉工艺守门、路由清单单源化与全站 API 中文报错收口**：在现有 Playwright 视觉工艺 E2E 通道中扩展全 17 路由断言清单，将当前分散维护的三份 17 路由清单（`apps/web/scripts/audit-route-coverage.mjs`、`tests/system/n3-v15-decision-workbench.spec.ts` 与 `apps/web/src/routes/-heading-structure.test.tsx`）收敛至单一权威路由清单模块供脚本/E2E/Vitest 共享（并入 `local-206` B9）；同时全站排查并将剩余约 30 处直接渲染 `String(error)` / `error.message` 后端英文原文的视图（如 `markets-calendar-page.tsx`、`account-review-return-strip.tsx`、`factor-falsified-archive.tsx` 等）统一替换为 `describeApiError` / `apiErrorDetail`（`lib/api-error-text.ts`）加中文兜底（并入 `local-206` B7）；结合实屏 DOM 测量与 `impeccable detect --json` 规则逻辑，硬性校验：
  - 0 控制台错误、0 未捕获异常、0 HTTP ≥ 400；
  - 0 `<main>` 内嵌套圆角卡片、0 嵌套双垂直滚动条、0 水平溢出；
  - 每页有且仅有一个可见 `<h1>` 且无跳级/倒挂；
  - 占位符及弱文本对比度 ≥ 4.5:1（四向 Axe 0 serious/critical）；
  - UI 交互控件内 **0 裸 Unicode 箭头/几何符号**（统一走 `<DittoIcon />` 与 12 枚像素对齐专有 SVG）、**0 原生亮蓝复选框与美式日期框**；`QueryClock != latest` 时顶栏下沿 `2px` `--temporal-historical-rule` 琥珀视界线可见；`ultra-compact`（28px）刷新首帧 0 行高跳变；
  - 核心工作台首屏高度比 `<= 1.25×`、主数字位计算字号 `>= 28px`、0 裸英文系统标题与常见后端枚举泄漏；
- **全站 `queryOptions` + `select` ViewModel 收口、冲刺代号测试正名与静态架构门禁**：
  - 将其余 11 个工作台路由中超过 `1,100` 行的巨型页面（`instrument-chart-view.tsx`、`strategy-studio-page.tsx`、`strategy-portfolio-workspace.tsx`、`paper-account-workspace.tsx`、`manual-account-workspace.tsx`、`watchlist-page.tsx`、`backtest-multi-run-compare.tsx`、`system-page.tsx`）统一按 TanStack Query v5 `queryOptions()` 工厂 + `select: mapDtoToViewModel` 拆解为 `<= 400` 行的纯视图子组件，确保全站 `.tsx` 视图层不直接裸读后端 `snake_case` Wire DTO；
  - 将 31 个以历史冲刺批次代号命名的前端测试文件（`*-n1c.test.tsx`、`*-n3a.test.tsx`、`*-n3b.test.tsx`、`*-n3c.test.tsx`、`*-n4*.test.tsx`、`a2a-*`、`a2c-*`）及 `src/mocks/handlers/n3ab.ts` 统一重命名为反映持久业务能力的规范文件名，并在 `frontend_gates.mjs` 新增文件名零演化代号与 `.tsx` 架构卫生检查；
  - 完结后同步刷新 `apps/web/DESIGN.md` 与 `apps/web/PRODUCT.md` 对齐终局技术栈与设计规范。

## Testing Decisions

- **好测试的标准**：在真实构建的前端与真实后端进程上以用户视角断言视觉结构、无障碍与业务交互，拒绝用假路由响应掩盖真实 API 契约问题。
- **复用高层接缝**：
  - **接缝 2（OpenAPI 契约测试）**：验证回测列表摘要增补字段向后兼容且生成类型零漂移。
  - **接缝 3（监督式 Playwright 17 路由 E2E 与视觉工艺门）**：覆盖全部 17 路由在 `1366×768` Mist/Carbon 下的零嵌套卡、零双滚动条、零 4xx、对比度、图表基准叠加、画线重开保留、回测绩效对比、设置右侧活体预览联动及系统总览单屏收口。
  - **接缝 4（Vitest 行为测试与静态门禁）**：验证重构页面交互逻辑、包体预算与 `>= 90%` patch 覆盖率。
- **先例参考**：复用 `tests/system/v15-visual-craft.spec.ts`、`tests/system/n3-v15-decision-workbench.spec.ts` 及 `task web-ci`。

## Out of Scope

- 不新增第 18 条业务路由，不引入 GoldenLayout 自由浮窗或拖拽节点画布。
- 不在本票内修改多资产回测引擎或扩充数据湖表（归属 [local-204](local-204.md)）。

## Further Notes

### 逐批次原子执行清单与量化退场门

| 批次 | 核心执行步骤 | 量化退场门（Exit Criteria） |
|---|---|---|
| **`S3A`** | 1. **市场全景 `/markets`**（对照 `1366-mist-view-markets.png`）：默认一屏 V15 三段总览（100px 宽度结论+3 KPI 带 → 58/42 跨资产归一走势与核心 ETF 轮动 → 申万 10 日动量热力图），原四象限/树图/ETF 矩阵收作同域轻量视角切换（接入 URL `validateSearch`）<br>2. **混合自选 `/markets/watchlist`**（对照 `1366-mist-view-watchlist.png`）：删 300px 静态 SQLite 文档栏，换回 `340px` 右栏交互式 `PriceRuler` + 关注依据/失效条件；计划编辑移入抽屉<br>3. **标的看图 `/instruments/$id` & `ChartCockpit` 5.3+**（对照 `1366-mist-view-chart.png`）：5 层工具栏（190px）压缩为 **2 行（≤ 80px）**；接入 `comparisonSeries` 基准叠加、画线持久化、右侧决策留白槽、分时休市接缝/停牌空槽/涨跌停临近线、图上拖拽 `◇` 试算线、双游标锚点 `Δ` 区间测算及 `1+2` 非对称多图布局<br>4. **事件日历 `/markets/calendar`**（对照 `1366-mist-view-calendar.png`）：62/38 全屏月历+右侧事件明细双栏，新增个人事件收进抽屉 | - 4 页 **0 嵌套圆角卡 · 0 底部截断 · 0 英文状态词**<br>- 看图页工具栏总高度 `<= 88px`，基准叠加、拖拽试算、双游标 `Δ`、`1+2` 布局与刷新保留画线在 `browser-ui` 及 E2E 全部通过<br>- 自选页右栏真实渲染 `PriceRuler` 相对位置尺 |
| **`S3B`** | 1. **回测记录 `/research/backtests`**（对照 `1366-mist-view-backtests.png`）：`RunResponse` 增补可选中文名称与绩效摘要字段（年化/夏普/最大回撤/换手/成本/起止日）并跑通 OpenAPI→Web 契约流水线；前端全中文化重构为 62/38 双栏（左上绩效对比表 + 左下勾选双缩放净值对比 + 右栏详情/首分歧归因）<br>2. **三账户账本 `/portfolio/accounts`**（对照 `1366-mist-view-accounts.png`）：废居中 SaaS 卡、静态边界框与默认空 Manual 落位；改全幅 2 栏（顶部 `34px` 权益 + 紧凑 3 态分段切户 + 快照对账/交割单抽屉；左栏三轨 TWR 与持仓/流水；右栏 `348px` 灰底 6 字段实盘登记单）<br>3. **策略库、工作室与五域子导航**：清嵌套圆角卡；五域二级导航对齐 V15 命名与顺序（保持 17 路由不变） | - `task check-contract` 全绿<br>- 回测列表 0 英文表头、0 哈希截断、实显年化/夏普/回撤与双选净值对比<br>- 账户页默认落位首个有数账户、0 静态免责盒与 0 UUID 输入<br>- 五域二级导航与 V15 拓扑一致 |
| **`S3C`** | 1. **数据与调度 `/system`**（对照 `1366-mist-view-system.png`）：顶部二级 Tab（`运行总览 / 27(29) 表水位 / DQ 隔离 / 漂移日志`）；默认总览改为 58/42 单屏 2 栏（左：22px 业务就绪结论 + 5 用途单行条 + 4 波次水平时钟轴 + 4 行波次表；右：波次详情 + ADR 0024 三库真实体积与热备回执 + 日内缓存），彻底清零 15 行英文枚举、统一按钮文案<br>2. **偏好设置 `/system/settings`**（对照 `1366-mist-view-settings.png`）：50/50 左右分屏，左侧外观/密度/配色 + 可折叠告警规则矩阵，右侧常驻 `+¥8,530.00` 与 5 行实时密度表活体预览<br>3. **全站 API 中文错误兜底（`B7`）、17 路由清单单源化（`B9`）、`queryOptions+select` ViewModel 全站收口、31 个冲刺代号测试正名、像素与结构自动化回归门 + 权威文档刷新**：将剩余 ~30 处直渲英文 `error.message` 页面统一接入 `describeApiError` 中文兜底；将三份 17 路由清单合一；重命名全部 `*-n3a/n4` 测试与 mock 文件并在 `frontend_gates.mjs` 锁死组件尺寸与 ViewModel 边界；升级 `v15-visual-craft.spec.ts` + 接入 `impeccable detect --json <url>` 验证脚本覆盖全部 17 路由硬断言；同步刷新 `apps/web/DESIGN.md` 与 `apps/web/PRODUCT.md` | - `/system` 有效高度从 `6017px (7.83×)` 降至 `<= 1.15×`，**0 双滚动条 · 0 嵌套卡**<br>- `/system/settings` 切主题/密度右侧活体预览同屏即时响应，0 截断<br>- 全站 0 裸 `error.message` 英文报错直出，17 路由清单单一真源，前端测试与 mock 0 冲刺代号命名，全部重构页面采用 `queryOptions + select` ViewModel<br>- 全 17 路由 Playwright + Vitest `browser-ui` + 4 向 Axe + Impeccable URL 回归门 **0 真缺陷、0 4xx**<br>- 终审复评达到 **UI/UX ≥ 96 / 100 · Nielsen ≥ 36 / 40** |

- **与 `local-204` 并行协同**：`S3B` 修改 `RunResponse` 契约时由单写者统一生成 OpenAPI 快照，与 `S4` 无代码耦合冲突。
- **Stage S2（`local-202`）交接至 S3 收口清单**：
  1. 在 `S3C` `queryOptions + select` 全站收口中，将 Stage S2 6 个核心页（`screener-page.tsx`、`risk-page.tsx`、`factor-lab-page.tsx`、`signals-page.tsx` 等）的内联查询迁入 `features/<domain>/queries/*.ts` `queryOptions()` 工厂并进一步拆至 `<= 400` 行纯视图子组件，彻底清零 JSX 内后端 `snake_case` DTO 直读。
  2. 为已落地的 `QuantNumberField`、`FatTailHistogram`（待后端 `SimulatedHoldingsRiskResponse` 补齐 120 日原始收益序列后真实接线，严禁前端合成）及 `ExecutionAlphaWaterfall` `d3-scale` 化与 Factor Lab 全双栏 `WorkspaceSplitLayout` 完成终局收口。
