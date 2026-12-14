# Ditto Workstation UI/UX v2 架构与交互蓝图（前后端融合版）

> **日期**：2026-12-10
> **状态**：Accepted（随 [ADR 0021](../adr/0021-lean-two-tier-data-lake-and-quant-platform-simplification.md) 正式定稿，吸收并升级原 [local-058](../evidence/734-local-handoff/local-tickets/local-058.md) 前端改造规划，按垂直切片并入总纲规格 [local-173](../evidence/734-local-handoff/local-tickets/local-173.md) 与分期票 [local-174](../evidence/734-local-handoff/local-tickets/local-174.md)–[local-178](../evidence/734-local-handoff/local-tickets/local-178.md) 推进）
> **基线**：`main`（`117a630d4`）；`apps/web/src/` ~17.4 万行 + 外部原型/合同/脚本 ~13.8 万行；项目尚未上线、零历史兼容包袱。

---

## 0. 已裁决的核心定调（2026-12-10）

维护者明确确认在纯 Web UI 一体化个人量化工作站（[PRODUCT.md](../../apps/web/PRODUCT.md)）方向上，与后端数据层 v2 / 因子 / 双速回测 / 策略复盘重构采取**同一套“极简本质复杂度 + 彻底清零偶然复杂度”原则**：

1. **彻底取消“全站新旧双版本共存切换”与“原型冻结 / 页面合同 JSON 剧院”**：不再维护 39 个页面的旧/新双布局和双标签页对照基础设施，归档/删除 `apps/web/prototype/`（~99.9K LOC）、43 份原型脚本与测试（~18K LOC）、`apps/web/contracts/pages/*.json` 与生成的 `page-contracts.generated.ts`（~10.5K LOC）以及 16 个“点开即告暂不可用”的合同占位弹窗；验收全面回归 **TypeScript + OpenAPI 契约 + Playwright 系统旅程 + Impeccable 视觉与可访问性审计**。
2. **信息架构大收口（39 路由 → 15 核心路由）+ Graphite G 日夜双主题**：保留克制的五域横向一级导航（`今日 · 市场 · 研究 · 组合 · 系统`），各业务域常驻 36px 二级导航栏彻底消灭孤儿页；全面落地已选定的 **Graphite G（矿蓝 × 中性灰）** 日夜色板并清零全部装饰性“AI 味”特效；下线已暂停的 Product Agent 全局入口与首页卡片、63K 级实验/审批/Holdout 表单、重叠账本与死依赖（`ag-grid`、`@radix-ui/react-dialog`）。
3. **前后端垂直切片同频推进**：废除前端独立排期，把每一个前端页面重塑、旧路由清理与 API 契约演进精确咬合进 `local-174`（Phase 1A）→ `local-178`（Phase 4）的五个阶段，杜绝“后端瘦身、前端两张皮”。

---

## 1. 现状前端基线审计（17.4 万行源码 + 真实截图实证）

截至 2026-12-10，`apps/web` 的实测体量与 6 大结构性病灶如下（现场证据见 [五域浏览器实测](../research/workstation-ux-2026-12-03/browser-evidence.md) 与 [12 月 3 日全站评估](2026-12-03-workstation-product-assessment.md)）：

| 病灶类别 | 代码与现场实证 | 对个人日常研究与复盘的直接伤害 |
|---|---|---|
| **1. 导航断裂与视口滚动裁切** | 56px 左侧 `Rail` 无文字无 Tooltip；`Markets`/`Portfolio`/`System` 无二级导航；`ResearchSubNav` 在 `/research`、`/factors*`、`/backtests*`、`/strategies*` 被隐藏；核心手工账本 `/portfolio/manual` 等 **6+ 路由为 0 入口孤儿页**；`WorkspaceShell` 锁死 `h-screen overflow-hidden` 而 4 个 Portfolio 页面缺少 `overflow-y-auto`；390px 下 Today 主工作面被 320px 右栏压至 **14px**。 | 维护者连自己的实盘手工账本都点不进去、长账单滑不动；`/portfolio/review`（事前信号）与 `/portfolio/reviews`（事后复盘）命名高度易错。 |
| **2. 首屏被僵尸信息与官僚横幅挤占** | 现行 Today 展示 2024 年 8 月已停更的假北向资金、`期权链/新闻/另类数据`、占 25% 面积的已暂停 `Agent Brief` 空壳、永久禁用的 `命令暂不可用`/`通知`/`帮助`、无回调的“查看全部 →”以及 597 行右侧技术回执；现行回测页图表上方堆叠 **5 层横幅/免责/冻结来源栏 + 7 个顶栏按钮**，吞掉 55% 视口且顶栏回撤与水下曲线自相矛盾。 | 违背“5 秒读出今天变化与研究结论”的 Operate 终端铁律，高密度变成高噪声。 |
| **3. 协议表单与“合同剧院”** | 因子页要求手填 `Snapshot ID` 与 `Registry Hash`；实验新建页要求填 **27 个字段、7 个原始 JSON 文本框与 3 段假 SHA-256 哈希**；策略重新激活要求手敲 `strategy:reactivate:...:pointer-revision:...:confirm`；手工录单要求填数字 `instrument_id`；Markets/System 挂着 **16 个只弹“暂不可用/仅重读不重跑”的假按钮**（如“Pipeline 重跑”）。 | 单人本地工作台被迫支付多角色机构清算的交互税，12 月 3 日“识别优于记忆”启发式仅得 **1/4**。 |
| **4. 重叠栈、Mock 残留与死代码** | 并存 **3 套**手工执行/录单 UI（`/portfolio/manual`、`/portfolio/model` 旧 `FillLedgerList`、`/portfolio/review` 抽屉）；生产包保留假茅台/宁德 Mock 页（1,434 行）、4,579 行已暂停 `features/agent/` + 11 页 `<ContextActions>`、**43 个导入图不可达死文件**、10 行占位路由 `/research/node-descriptors` 与开发画廊 `/showcase`。 | 同一笔成交或数据状态在多处口径打架，维护任何页面都要穿越大量僵尸代码。 |
| **5. 视觉噪声、对比度与金融语义混用** | 全站挂载 `NoiseLayer` 噪点滤镜、`useAtmosphere` 按小时变色、45 秒无限 `panel-breathe` 边框呼吸与首页径向光晕；首页 **79/92 叶文本为 10px**；主按钮深色对比度 **3.20:1**、半透明焦点 **2.30:1 / 1.94:1**、首页两图标按钮 `opacity-10`；月度 IC 热力图绑死行情红绿导致切换国际配色时统计方向翻色；组合历史页硬编码 `text-blue-700`/`text-emerald-700` 且账户色错位；Lightweight Charts 隐藏 Logo 但未提供 Apache 2.0 署名链接与 `NOTICE`。 | 长时间夜间复盘产生视觉疲劳与误读风险，且存在可访问性与开源署名缺口。 |
| **6. 图表与表格库浪费** | `ag-grid-community` / `ag-grid-react`（`DittoGrid`）**0 个生产消费者**；`@radix-ui/react-dialog` **0 消费**；`recharts` 仅 1 处消费；`DataTable` 仅 1 处消费却有 **42 张手写 HTML `<table>`**。唯有 `ChartCockpit`（Lightweight Charts 5.x 多窗格）具备高工艺价值。 | 依赖冗余而体验碎片化，表格排序、键盘导航、列宽与数字对齐缺乏统一标准。 |

---

## 2. 对 12 月 3 日旧前端规划（`local-058`）的三刀整合

原 [local-058](../evidence/734-local-handoff/local-tickets/local-058.md)（18 项任务 / 64 条用户故事，截至 2026-12-10 为 0 项落地）的审美洞察与交互微创新极具价值，但受限于 ADR 0021 之前“不动后端、保底 39 路由、全站新旧双版共存”的约束。现做明确切分：

| 处置类别 | 具体内容 | 落地去向 |
|---|---|---|
| **完整继承（6 项精华）** | ① **Graphite G（矿蓝 × 中性灰）日夜色板**与实测对比度校准；② **单行五域横向顶栏**（去 56px 左侧栏）；③ **Today A 连续工作面 + 24px 双主读数 + 右栏一键续研**；④ **ChartingLens / LuxAlgo Vela 交互范式**（悬停预览 ≠ 点击/回车固定日、筛选行内命中值/阈值、图下按标的并排展开逐笔成交与费用、保存返回严格保位保序保焦点）；⑤ **Weekly Review B 左右结构**（左栏带符号资金恒等式、右栏偏差优先计划核对）；⑥ **Lightweight Charts 5.x 主引擎**与上线前 `/api/v1` 原位演进策略。 | 完整融入 Phase 1A–3 |
| **果断废除（5 项过时包袱）** | ① 全站新旧双版切换与双标签页对照基础设施；② 39 路由逐页保底清单（[local-058-page-polish.md](../evidence/734-local-handoff/local-058-page-polish.md)）；③ 原型冻结体系与 Page-Contract JSON 剧院（~128K LOC + 16 个假按钮）；④ 围绕已退役后端概念的 UI（28 发布包排障、严格/普通历史开关、`Snapshot ID`/`Registry Hash`、27 字段实验表单、Holdout 锁、多角色短语审批、旧 `FillLedger`）；⑤ 12 月 3 日样稿中的局部语义瑕疵（`graphite-today` 正收益条用蓝色、`local-058` 禁掉板块资金流与分钟线）。 | 在 Phase 1A–3 随对应后端旧层同步删除 |
| **新增补魂（6 个核心工作面）** | ① 顶栏 **`QueryClock`（`PRE_OPEN`/`POST_CLOSE`）+ 4 波次数据健康胶囊 + 真 `⌘K` 命令面板**；② **全球宏观与情绪温度计面板**（中债 10Y / 美债 10Y / ERP / 美联储净流动性 / TIPS / `IF·IC·IM·IH` 贴水 / 涨跌停）；③ **纯 Web 2 秒级内存因子 IDE**；④ **双速回测 + 2D 参数高原热图 + 资金容量曲线 + Walk-Forward/DSR/PBO 防过拟合灯**；⑤ **5 积木统一 Strategy Studio + 选股器一键零损耗转策略 + 3 态激活与 Paper 自动跟跑**；⑥ **量化 × PA/ICT/威科夫/聪明钱复盘驾驶舱**（Brinson + Model→Paper→Manual 四腿执行 Alpha 瀑布 + K 线 MAE/MFE 回放 + 标签胜率期望矩阵 + Phase 4 `15m`/`60m` 下钻）。 | 随 `local-174`–`178` 端到端交付 |

---

## 3. Workstation v2 信息架构：39 路由 → 15 核心路由

### 3.1 全局壳层与导航拓扑

- **单行一级顶栏（48px）**：左侧 `Ditto` 极简标识 + 五域横向导航（`今日` · `市场` · `研究` · `组合` · `系统`）+ 右侧三个**全部真实可用**的常驻工具：
  1. **可执行 `⌘K` 命令面板按钮**：采用“跳转 + 动作双模面板”——支持按股票/ETF 代码、中文名、拼音首字母、五域页面、最近对象即时跳转，并直接执行高频命令（如 `> 录一笔手工成交`、`> 切换历史时点`、`> 触发 Wave 1 补数`、`> 新建因子表达式`、`> 切换红绿/暗亮`）；配全站极简快捷键（按 `?` 弹出速查卡：`G T/M/F/S/B/P/R` 切域、`J/K` 扫行、`Space` 开关 K 线分屏、`W` 加自选、`P` 记计划、`[`/`]` 逐日步进、`⌘Enter` 即测因子/快测）；
  2. **`QueryClock` 时间旅行与 4 波次数据健康胶囊**：默认显示当前最新业务时钟（如 `POST_CLOSE 12-10` 或 `PRE_OPEN 12-11`）与 4 波次状态摘要（全绿安静中性灰，有滞后/隔离/降级源时亮琥珀点，点击展开各波水位并直达 `/system`）；**支持点击一键切入“历史时间机器（PIT Time-Travel）”**——将全站时钟拨回任意历史交易日与盘前/盘后时相，顶栏显示克制的琥珀细状态带（`历史时点视图 · 严禁剧透未来 · 一键返回今日`），全站严格按该日当时可知口径渲染宏观、行业、选股与右侧截断 K 线；
  3. **工作台偏好菜单**：日夜主题（Graphite G 暗/亮）、A 股/国际涨跌色（红涨绿跌 / 绿涨红跌）、三档密度（紧凑 34px / 标准 36px / 宽松 42px）、首页默认账户选择，支持点外与 `Esc` 关闭。
- **常驻域内二级导航（36px）与全局右侧联动分屏（Linked Quick-Chart Split）**：除 Today 外，进入 `市场` / `研究` / `组合` / `系统` 时顶栏下方固定显示当前域的全部二级 Tab，**任何核心页面永远 1–2 次点击可达**；全站 7 个高频列表（Today 持仓/自选、Markets 行业成分与 ETF 矩阵、Screener、Watchlist、Signals、Backtests 成交表、Review 交易表）复用同一个**右侧可拖宽（默认 45%）联动 K 线快查分屏**（`J/K` 切行即时刷新 K 线/聪明钱/排雷，`Space` 开关，`Enter` 扩为全屏 `/instruments/$id`，`Esc` 收起保焦点）。
- **统一滚动与响应式契约**：外壳内容区保证 `min-h-0 flex-1 overflow-y-auto`（独立全屏画布页按需内控滚动），彻底消灭 Portfolio 裁切；桌面优先适配 `1536×900`、`1366×768`、`1200×800`，窄屏（`<1024px` / `390px`）自动折叠辅栏、工具栏允许换行，保障主工作面不被压扁。

### 3.2 15 核心路由全景映射表

| 域 | v2 正式路由（共 15 个） | 核心职责与产品闭环 | 退役/合并的旧路由（共减 25 个） |
|---|---|---|---|
| **今日** (1) | `/` | 盘后/盘前双时相工作台（Today A 连续画布：市场广度+宏观脉冲、指定账户持仓贡献、自选越线与激活策略新信号；右栏一键续做最近因子/回测/复盘） | — |
| **市场** (4) | `/markets` | 市场总览三视角（同页切换，不增路由）：① **宏观四象限实战仪表**（CSI300 ERP 10 年分位带、中美利差 vs 汇率、美联储净流动性 + TIPS 10Y vs 黄金/纳指、小盘风格拥挤度 `IM/IC` 贴水+涨跌停温度计）；② **申万一级行业→成分股热力图**（成交额/流通市值双模 + 行业主力资金流 + 等价可排序表）；③ **ETF 全景轮动矩阵**（大类分组、`5D/20D/60D/YTD` 动量/斜率 $R^2$/波动率/近 5 日份额净申赎/折溢价/QDII 滞后 + `J/K` 联动分屏） | 合并 `/markets/industries`；删除 `/markets/a-shares` |
| | `/markets/screener` | 复用 5 积木前两块（可交易掩码 + 小市值排雷 + 因子打分）；支持**每日跟踪筛选新增/退出变化清单**（按标的一行聚合、行内近 10 日缩略图与命中值/阈值）、**一键无损转策略草稿**、**一键记入次日计划（保存后原行保位）** | —（重构替代旧 `SelectionPipeline`） |
| | `/markets/watchlist` | 混合股/ETF 自选（默认各看最新并标实际行情日，可一键切“最近共同交易日”且明确留缺，彻底闭环 `local-129`）+ 次日计划回看与附注（显式绑定条件自动核对，自由文本人工核对） | — |
| | `/instruments/$id` | 标的驾驶舱：裸 K 优先、`周线/日线`（Phase 4 加 `60m/15m`）、复权切换、ETF 净值与跨境滞后标注、**PA/ICT/威科夫/聪明钱图层开关**（Swing H/L、ICT FVG 价区、相对成交量、主力资金/ETF 份额流/筹码副图）、近 30 日解禁/减持/业绩预告排雷胶囊、观察日锚定与返回保位 | 修复 `overview`/`fundamentals` 重复 Tab 与 `?tab=` 非受控 Bug |
| **研究** (4) | `/research/factors` | **纯 Web 2 秒级因子 IDE**：DSL 公式编辑器 + 左侧可折叠**字段字典与算子速查栏**（悬停看定义/单位/波次、点击插入、行内语法定位）、可视化可交易掩码与 MAD/行业中位数/OLS 中性化芯片、纯多头 Top 组超额（vs 全收益/ETF 基准）、Q1–Q5 单调性、IC/IR 与多期秩衰减、真实换手与扣费净超额、独立统计色阶宏观 Regime IC、相关性矩阵、**会话迭代草稿历史（最近 20 次）**、**今日截面 Top/Bottom 20 实票透视与行业/市值偏离条**、**轻量多因子合成器（等权/ICIR/正交 + Drop-One 贡献）**及一键送入策略打分 | 合并 `/research`、`/research/factors/$id`、`/research/universes`（收进资产池抽屉） |
| | `/research/strategies` | 策略库：按 `Draft` / `Active` / `Archived` 三态筛选、显示核心指标/最新信号/Paper 自动跟跑开关、模板与克隆入口 | 删除 `/research/strategies/$id` 冗余中间页（点策略直入 Studio） |
| | `/research/strategies/$id` | **统一 5 积木 Strategy Studio**：`1. 资产池与排雷` → `2. 打分排序` → `3. 宏观与择时滤网` → `4. 权重与 Buffer 缓冲换仓` → `5. 执行假设`；自动高亮相对父版本差异；顶栏内置 **`⚡ 3 秒极速初筛`**、**`🎯 20 秒写实终验`** 与 **3 态切换 / 一键激活 Paper** | 删除旧双轨编辑器、多角色短语审批弹窗与 `/research/node-descriptors` |
| | `/research/backtests`（+ `/$id`） | **双速回测、稳健性与多运行对比台**：单运行 Tearsheet（单行口径条取代 5 层旧横幅 + 净值/基准/水下回撤 + Top-N 回撤解剖 + 月度收益矩阵 + 50万/500万/2000万容量曲线 + Walk-Forward/自动试验计数/DSR/CSCV PBO 灯）；**2D 参数高原热图 Tab**（5×5 网格 5 秒出图、点击单元格联动曲线）；**多运行对比 Tab**（12 月 3 日版区间选区、`变体 − 基线`、固定日、图下按标的展开逐笔成交差异、带区间的研究判断保存与重开） | 删除 `/research/experiments/*`（3 页）、`/research/reviews/*`（2 页）、`/research/cases/*`（2 页，判断回归回测上下文）、`/research/agent` |
| **组合** (4) | `/portfolio/signals` | **今日执行与信号流**：激活策略今晚目标 vs 当前 Paper/Manual 持仓差异、一字板/停牌/解禁排雷提示、内置**事前 `1R` 仓位与风险试算器**（按总资金与单笔风险 % + 入场/结构止损价自动按 100/200 股取整算股数与仓位占比）；逐条提供**“记入实盘成交”**（自动带入 `1R` 风险参数）或**“放弃信号并选否决理由（PA/ICT/威科夫）”**，自动沉淀 Veto Alpha 样本 | 重命名替代易混淆的 `/portfolio/review` |
| | `/portfolio/accounts` | **统一三账户与单账本工作面**：页首无刷新切换 `Model（只读目标）` / `Paper（自动跟跑会话与对账）` / `Manual（单事件溯源账本：代码联想录单、交割单 CSV 导入、冲正现金预览、内联 `1R` 计划止损/目标与 PA/ICT/威科夫结构/纪律标签芯片、本地轻快照与 Markdown 笔记附件）` | 合并 `/portfolio`、`/portfolio/model`、`/portfolio/paper`、`/portfolio/manual`；退役 `/portfolio/transactions` 与旧 `FillLedgerList` |
| | `/portfolio/review` | **量化 × PA/ICT/威科夫深度复盘驾驶舱**：顶栏固定 `账户 + 期间（周/月/季/自定义）`；① 左栏 Weekly Review B 带符号资金恒等式 + 右栏交互式 **Model→Paper→Manual 四腿执行 Alpha 瀑布桥图**；② **Brinson–Fachler 归因 + Top-10 盈亏贡献** 与 **PA/ICT/威科夫标签胜率期望矩阵（基于精确 `1R` 分母）**；③ **月度盈亏与纪律日历热力格** + 偏差优先计划对照 + 原位滑出 **K 线买卖点 / MAE·MFE / 聪明钱副图回放与 `[`/`]` 逐根推演**（Phase 4 支持 `60m/15m` 下钻）+ 一键 PNG/Markdown 复盘归档导出 | 替换旧 `/portfolio/reviews` 纯文本记事本 |
| | `/portfolio/risk` | 组合集中度、申万行业/市值/风格暴露、滚动回撤与尾部风险、已激活策略的实盘因子滚动 IC 衰减健康灯 | 删除假 VaR Mock 工作区 |
| **系统** (2) | `/system` | **数据湖与 4 波次运维台**：受影响用途优先 + 4 波次时间轴（08:45/17:30/20:15/22:15）+ 18 张黄金湖表水位矩阵 + `dq_anomalies` 隔离清单 + `historical_drift_log` + 真实可执行动作（单表/区间定点重拉、运行 `ditto data doctor`、切换 `fuyao` 应急通道、立即热备 SQLite） | 删除重复的 `/system/jobs`、`/system/audit` 及 `/system/agent`、`/system/approvals` |
| | `/system/settings` | 日夜主题、CN/Intl 涨跌色、密度、首页默认账户、Tushare/FRED/中债只读源状态、TradingView Apache 2.0 署名与 `NOTICE` 入口 | 删除 `/showcase`（移出生产路由） |

---

## 4. 视觉工艺、四套金融语义色与前端技术栈收口

工作站严格遵循 `impeccable` 的 **Operate（任务完成）模式**：高密度靠清晰层级、对齐、等宽数字与稳定位置支撑，**零装饰性动效、零渐变卡片墙、零满屏彩色徽章**。

### 4.1 Graphite G（矿蓝 × 中性灰）日夜令牌与可访问性硬门

| 维度 | 目标标准（对齐 12 月 3 日实测与 WCAG 2.2 AA） | 同步清零的现行缺陷 |
|---|---|---|
| **色板基底** | 暗色默认：画布 `#171C21` (`oklch(0.2235 0.0123 248.4)`)、雾蓝动作 `#96BDDC` + 深色按钮反色文字（对比度 ≥ 5.8:1）；亮色可选：中性微暖灰 `#EDEEEA` + 深矿蓝 `#345F87` + 亮反色文字。小面积矿蓝严格留给主动作、当前选中与键盘焦点。 | 替换深色蓝底白字 3.20:1 故障；移除 `[data-domain="ai"]` 与实时透明度衰减残留。 |
| **去“AI 味”静音** | 纯净平涂表面 + 1px 细边界；动效仅限 150–200ms 真实状态反馈，且尊重 `prefers-reduced-motion`；数字切换零动画。 | 删除 `NoiseLayer` 噪点滤镜、`useAtmosphere`、45s `panel-breathe` 呼吸动画、首页径向光晕与顶栏 5 段渐变。 |
| **排印与字阶** | 字体沿用 `Inter + CJK`（正文）与 `JetBrains Mono`（`tabular-nums slashed-zero` 右对齐数值）。正文中文 **13–14px**，表格数据 **12–13px**，Today 双主读数 **24px**，10px 仅限极少数次级角标。移除 `globals.css` 固定 px 覆盖，恢复全站 `rem` 缩放与统一 `dense(34)/compact(36)/comfortable(42)` 密度映射。 | 终结首页 79/92 叶文本 10px 泛滥、修复 `text-2xl` 文档与 CSS 不一致、修复首页 `opacity-10` 隐形按钮。 |
| **焦点与选中态** | 键盘焦点必须使用 **2px 实体高对比轮廓（≥ 3:1）**；表格选中行背景压低至 **2% 混色 + 左侧 2px 矿蓝竖条**，确保行内红绿小字对比度 ≥ 4.6:1。 | 修复现行 2.30:1 / 1.94:1 半透明焦点框和 11% 选中底色压低涨跌字对比度的问题。 |

### 4.2 四套金融语义色严密隔离规范

1. **市场方向色（Market）**：A 股默认红涨绿跌（设置页提供红/绿国际切换），**仅用于价格涨跌、持仓盈亏、成交买卖方向与行业热力涨跌**。修正 12 月 3 日 `graphite-today.png` 中正盈亏贡献条使用蓝色的瑕疵——改为**共享零线 + 低饱和红/绿定向条 + 带显式正负号与箭头/符号的金额**（色盲双编码）。
2. **统计发散色（Statistics）**：用于**月度 IC、宏观 Regime IC、2D 参数高原热图、因子相关性矩阵**，彻底与市场红绿解耦。采用色盲安全的**深蓝 — 中性灰（零值）— 暖琥珀/橙**发散色阶（或单向 Viridis 用于正收益 Sharpe/IR），**严格将 `0` 映射至中性灰、缺失值映射为空格+斜线纹理**；切换 CN/Intl 行情色时统计热图绝不翻色。
3. **账户身份专色（Accounts）**：全站曲线、徽标与图例统一锁死 `Model = 矿蓝`、`Paper = 灰紫`、`Manual = 暖琥珀`，废除一切硬编码 Tailwind 颜色类。
4. **研究对比曲线（Runs）**：固定槽位顺序色 + **强制区分线型（实线 / 虚线 / 点划线）+ 曲线右端直接标名与末值**，市场基准统一使用中性细线，确保交叉与灰度下清晰可辨。

### 4.3 图表与表格技术栈极简收口

- **时序图唯一引擎**：沿用并增强 `ChartCockpit`（`Lightweight Charts 5.x`，~53 KiB gzip）——新增**线型（实/虚）+ 图例同步**、**价位矩形区间 Primitive**（供 ICT FVG 与单笔交易 MAE/MFE 带使用）、**悬停预览 vs 点击/回车固定交易日分离**、右侧直接标注、以及底部/设置页合规的 TradingView 链接与 `NOTICE` 署名。
- **非时序量化可视化**：2D 参数热图、日历月度收益矩阵、因子相关性矩阵、四腿执行 Alpha 瀑布桥图、Brinson 条形图、Today 广度与持仓贡献条全部用 **轻量语义 React SVG / CSS Grid 原生组件**实现，支持单元格键盘聚焦、精确数值提示与点击交叉过滤；行业→成分股热力图优先验证已安装的 `Recharts Treemap`（若 5,000 股全量实测帧间隔超过 33ms，则切换 4 KiB `d3-hierarchy` + 轻量 SVG/Canvas 并彻底卸载 `recharts`）。
- **表格唯一底座**：**卸载 0 消费的 `ag-grid-community`、`ag-grid-react` 与 `@radix-ui/react-dialog`**；将 42 张散乱手写 `<table>` 收敛为单一语义组件 **`DittoTable`**（粘性表头与首列、列排序、键盘 `J/K` 与 `↑/↓` 移动、`Space` 开关联动 K 线分屏、`Enter` 原位展开、`tabular-nums` 右对齐、**内置 4 套任务预设列视图 + 本地自定义列集**，长表按需接入轻量窗口虚拟化）。

---

## 5. 顶尖终端级 8 项交互与功能增强规格（不破 15 路由、严控复杂度）

在不增加新路由、不引入重型窗口管理器的前提下，为 Workstation v2 补充 8 项决定个人量化日常手感与研究深度的关键设计：

1. **全局统一“右侧联动分屏快查抽屉”（Linked Quick-Chart Split）**：挂载于 `Today` 持仓/自选、`Markets` 行业成分与 ETF 矩阵、`Screener`、`Watchlist`、`Signals`、`Backtests` 成交、`Review` 交易 7 个列表；`J/K` 切行毫秒级刷新 K 线、相对成交量、聪明钱副图与排雷胶囊，`Space` 开关，`Enter` 全屏，`Esc` 收起保焦点，彻底消除扫盘跳页摩擦。
2. **全站“历史时间机器”与逐根 K 线推演（PIT Time-Travel & Bar Replay）**：顶栏 `QueryClock` 不仅可读，还支持拨回任意历史交易日与 `PRE_OPEN`/`POST_CLOSE` 时相；前端透传历史时钟至查询键，顶栏呈现克制的琥珀细提示带（含“一键返回今日”），使全球宏观（当时 ALFRED 初值）、行业热力、选股器与右侧严丝合缝截断的 K 线按严格历史可知态呈现，并支持 `[`/`]` 快捷键逐根交易日步进回放。
3. **可执行 `⌘K` 命令面板与极简快捷键矩阵**：`⌘K` 同时支持对象跳转（代码/中文名/页面/最近记录）与动作触发（`> 录一笔成交`、`> 切换历史时点`、`> 触发 Wave 1 补数`、`> 新建因子`、`> 切换红绿/暗亮`）；配 `?` 快捷键速查浮层与 `G+X` / `J/K` / `Space` / `W` / `P` / `[`/`]` / `⌘Enter` 统一操作语法。
4. **纯 Web 因子 IDE 深度闭环（4 项轻量内嵌能力）**：
   - 左侧可折叠 **Schema 字段字典与算子速查栏**（点击插入光标处 + 行内语法错误精确定位）；
   - **会话草稿历史（Scratchpad History）**：自动保留最近 20 次测试记录（公式/IC/纯多头超额/换手/耗时），一键对比或回退；
   - **今日截面 Top 20 / Bottom 20 实票透视 + 行业/市值偏离条**（联动 `J/K` K 线分屏）；
   - **轻量多因子合成器（Factor Combiner Tab）**：勾选 2–6 个已存因子做等权/ICIR/顺序正交化合成，实时产出 Drop-One 边际贡献，一键送入 5 积木策略 Block 2。
5. **事前 `1R` 仓位计算器 + 月度盈亏日历 + 本地盘面轻快照（闭环 R 倍数分母）**：
   - 在 `/portfolio/signals`、次日计划与 Manual 录单表单内嵌 **Pre-Trade `1R` Position Sizer**：输入入场价、PA/ICT 结构止损价、目标价与单笔风控比例（如总资金 `1%`），自动按 A 股 `100 股` / 科创 `200 股` 取整计算建议股数、仓位占比、买入后行业集中度与 `risk_1r`（初始风险额），随单落库，使复盘页的**实际 R 倍数、标签期望 R 与 MAE/1R** 具备精确一致的分母；
   - `/portfolio/review` 内置**月度盈亏与纪律日历热力格**（点击日期展开当日成交、计划与复盘）；
   - 支持单笔成交与周期复盘挂载 1–3 张本地盘面快照图片与简洁 Markdown 笔记（文件存于 `data/state/attachments/`，SQLite 仅存相对路径，严禁存 Blob）。
6. **双主线强化：宏观四象限实战仪表 + ETF 全景轮动矩阵**：在 `/markets` 内以三视角并置（不增路由），补齐 4 张可指导仓位与风格切换的跨资产关系图（CSI300 ERP 10 年分位带、中美利差 vs 汇率、美联储净流动性 + `DFII10` vs 黄金/纳指、`IM/IC` 贴水 + 小盘成交占比拥挤度）与按大类分组的 ETF 轮动矩阵（多周期动量/斜率 $R^2$/波动率/近 5 日份额净申赎/折溢价/QDII 滞后 + `J/K` 分屏联动）。
7. **`DittoTable` 预设任务列视图**：内置 `小市值排雷`、`ETF 动量与资金`、`PA 量价强弱`、`基础行情` 4 套开箱列集，并支持本地保存自定义列序与排序偏好。
8. **桌面级微工艺（Micro-Craft）与 4 条反过度设计红线**：
   - 图表左上角固定单行等宽 **Data Window**（`日期 · O H L C · 涨跌幅 · 成交额 · 相对量 · 主力净流`），不遮挡形态且零抖动；
   - 10–20s 长任务（Track 2 写实回测 / 5×5 参数扫频）采用**真实阶段进度条 + `AbortController` 可取消按钮**；
   - 首次进入因子 IDE / Strategy Studio 提供 **3 套开箱内置经典配方**（`ETF 斜率R²动量轮动`、`小市值多因子+解禁排雷`、`全球宏观 ERP+净流动性择时`），30 秒冷启动出真图；
   - 任意图表、Tearsheet 与周复盘支持一键导出带 PIT 日期与口径的 **PNG / Markdown 备忘录 / CSV**。
   - **明确不做的 4 条红线**：不做自由拖拽/浮动多窗格布局引擎（如 GoldenLayout）、不做可视化连线节点画布（No-Code DAG）、不做 TradingView 自由画图工具栏与社交功能、不做全市场盘中 Tick 订单流盯盘。

---

## 6. 全站性能、交互与验收预算

延续并升级 12 月 3 日的可量化工程预算（每阶段实测留证）：

| 维度 | 量化预算目标 | 验证方法 |
|---|---|---|
| **Web Vitals（桌面生产构建）** | LCP ≤ 2.5s、INP ≤ 200ms、CLS ≤ 0.1 | 本地隔离生产构建 + Chromium 实测 |
| **本地热查询与交互切换** | 热缓存列表/详情 API p95 ≤ 300ms；切日/换变体/固定日展开至正确数据可读 p95 ≤ 1s | 同身份 FastAPI + 浏览器计时 |
| **研究计算端到端响应** | 10 年 Web 因子评估 `< 2s`；10 年向量化快测 `< 3s`；5×5 参数高原热图 `< 5s`；10 年写实事件终验 `< 20s` | Phase 2 隔离真源全量演练 |
| **大表与画布流畅度** | 5,000 股热力图 / 长窗 K 线 / 多运行图 60Hz 滚动与缩放帧间隔 p95 ≤ 33ms | Chromium 性能轨迹采样 |
| **视觉与无障碍质量门** | 零孤儿路由、零视口裁切、WCAG 2.2 AA（正文 ≥ 4.5:1，非文本与焦点 ≥ 3:1）、全站 15 路由完成 `impeccable audit` + `polish` 日夜双主题实看 | 每阶段 Playwright 接缝 3 + Impeccable 复核 |

---

## 7. 前后端一体化五阶段执行路线图

前端改造不再另起炉灶，而是作为垂直切片直接合入 [local-173](../evidence/734-local-handoff/local-tickets/local-173.md) 的五张分期执行票，遵循统一交付节拍：**页面与 API 契约同步定稿 → 后端实现 → `task check-contract` 生成前端类型 → 前端切片实现并同步拆除对应旧前端 → 接缝 1–4 验收与维护者合并**：

| 阶段 & 票号 | 后端与数据平面交付 | 同步交付的前端切片（含 8 项顶尖终端增强） | 同步拆除的前端旧资产 |
|---|---|---|---|
| **Phase 1A**<br>[local-174](../evidence/734-local-handoff/local-tickets/local-174.md) | 两层 Parquet 湖 + `<50MB` SQLite、`QueryClock`、中债 10Y、FRED ALFRED + 6 序列、全市场自动 ETF 规则、4 波次调度、健康/异常 API | Graphite G 日夜令牌与 WCAG/字体修复；单行五域顶栏 + 常驻二级 Tab + 滚裁/390px 修复；**可执行 `⌘K` 与统一快捷键（`G+X`/`?`）**；**顶栏 `QueryClock` 历史时间旅行切换器 + 4 波次健康胶囊**；**全局右侧联动分屏快查抽屉（Linked Quick-Chart Split）与图表固定顶部 Data Window**；**System v2**（4 波次水位、隔离表、真定点重拉/`doctor`/`fuyao` 切源）；**Watchlist 混合行情日与共同日切换**（关闭 `local-129`） | 归档/删除 `apps/web/prototype/`（99.9K）、43 个原型脚本/测试（18K）、`contracts/pages/*.json` + `page-contracts.generated.ts`（10.5K）、16 假按钮 Overlay；卸载 `ag-grid` & `@radix-ui/react-dialog`；删 `NoiseLayer`/`panel-breathe`/`useAtmosphere`、Agent 顶栏入口、43 个死文件、`/system/{jobs,audit,agent,approvals}`、`/showcase` |
| **Phase 1B**<br>[local-175](../evidence/734-local-handoff/local-tickets/local-175.md) | PIT 单季/TTM 财务、结构化解禁/回购、`adj_factor`/北交所自动隔离、清 10 条空转 L2 DQ、全链路切入 v2 拆旧 4 层、修清 11 处因子数学 Bug | **Today v2**（Today A 连续画布 + 24px 双主读数 + 定向红绿持仓贡献条 + `+390 元` 账本对账 + 紧凑全球宏观与情绪脉冲条 + 右栏一键续研 + `J/K` 分屏联动）；**Markets v2 三视角**（**宏观四象限实战仪表** + **申万一级行业→成分股热力图双模** + **ETF 全景轮动矩阵**）；**`DittoTable` 底座与 4 套任务预设列视图**；**标的排雷胶囊与隔离披露** | 删除旧 Home `Agent Brief` / 假北向 / 597 行右侧技术日志；删除 `/markets/a-shares`、`/markets/industries` 与 28 规范发布包/严格历史 UI 残余 |
| **Phase 2**<br>[local-176](../evidence/734-local-handoff/local-tickets/local-176.md) | 统一 Polars 内存因子引擎、升级跨表 DSL、可交易掩码 & OLS 中性化、多因子合成接口、Track 1 (<3s) + Track 2 (<20s) 双速回测与可取消进度、Walk-Forward + DSR/CSCV PBO、裁撤 63K 实验治理 | **Factor Lab v2**（`/research/factors` 2 秒 DSL IDE + **左侧字段/算子速查栏与语法定位** + 掩码/中性化芯片 + 纯多头超额/Q1–Q5/IC 衰减/真实换手/独立色阶宏观 Regime IC/相关性矩阵 + **会话草稿历史 20 条** + **今日截面 Top/Bottom 20 实票透视** + **多因子合成器 Combiner**）；**双速回测与对比台**（单行口径条 + **可取消阶段进度条** + **3 套开箱内置配方** + 2D 参数高原热图 + 容量曲线 + 回撤解剖 + 月度矩阵 + Walk-Forward/DSR 灯 + **12 月 3 日版区间/固定日/图下逐笔成交对比与长期判断**）；全站 42 张散乱手写表收口至 `DittoTable` | 删除 `/research/experiments/*`（27 字段 7-JSON 表单）、`/research/reviews/*`、`/research/cases/*`、`/research/universes`、`/research/agent`、`/research/node-descriptors`、`HoldoutEvaluationPanel`、因子页 `Snapshot ID`/`Registry Hash` 手填区、`alpha-explorer`/`regime-page` 死代码 |
| **Phase 3**<br>[local-177](../evidence/734-local-handoff/local-tickets/local-177.md) | 5 积木统一 `StrategySpec`、3 态治理 + Paper 自动跟跑、单一 Manual 事件账本（含 `planned_entry`/`stop`/`target`/`risk_1r` 字段与 `data/state/attachments/` 路径引用）、Brinson 归因 + Model→Paper→Manual 四腿执行 Alpha 瀑布 + MAE/MFE/精确 R 倍数 + PA/ICT/威科夫标签统计 | **Screener + 5 积木 Strategy Studio**（每日新增/退出变化清单、行内缩略图/命中值、`J/K` 分屏快查、一键无损转策略草稿与保位次日计划、5 积木可视编辑/父版差异/3 态激活 Paper）；**`/portfolio/signals`**（目标 vs 持仓差异 + **事前 `1R` 仓位与风险计算器** + 一键录单或**主动否决选理由**）；**`/portfolio/accounts`**（单页切 Model/Paper/Manual + 代码联想 + `1R` 参数/PA·ICT 标签芯片 + 本地盘面快照与 Markdown 笔记）；**`/portfolio/review` 深度复盘驾驶舱**（Weekly Review B + 四腿执行 Alpha 瀑布 + Brinson + 精确 `1R` 标签胜率期望矩阵 + **月度盈亏与纪律日历热力格** + K 线回放与 **`[`/`]` 逐根推演** + 一键 PNG/Markdown 归档导出）；**`/portfolio/risk`** 与全站 15 路由 `impeccable audit/polish` 终审 | 删除旧双轨策略编辑器、多角色短语审批弹窗、`/portfolio/transactions` 与旧 `FillLedgerList`/`OrdersPage`、假 Mock 工作区 `portfolio-workspace` & `risk-workspace`、1,434 行冗余 `runtime-validation.ts`；同步刷新 `PRODUCT.md`、`DESIGN.md`、`capability-maturity.md` |
| **Phase 4**<br>[local-178](../evidence/734-local-handoff/local-tickets/local-178.md) | 独立按需 `cache_root/intraday`（`eltdx` `5m` 原子层无损聚合 `5m/15m/60m` + 已收盘成交日逐笔、`tach.toml` 隔离）+ 纯内存多标实时快照 / 盘前竞价与 5 档流动性预检 + A 股 T+1 日内 TCA + Manual 可选 `executed_at` | 0 新增路由：标的与复盘及 45% 分屏一键切换 `周 / 日 / 60m / 15m / 5m` + `VWAP / ORB-15 / PDH·PDL / VPOC` 叠加 + 精确成交时刻落锚与日内 TCA 面板；Today / 自选 / 持仓 / 信号页交易时段静默叠加多标实时报价与竞价/流动性红绿灯；源缺失优雅回退日线 | —（详设见 [Phase 4 四批次方案](../plans/2026-12-14-local-178-phase4-intraday-microstructure-and-review-plan.md)） |
