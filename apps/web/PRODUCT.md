# Product

> Ditto Workstation V15 当前权威产品范围与验收口径（对齐 [ADR 0021](../../docs/adr/0021-lean-two-tier-data-lake-and-quant-platform-simplification.md)、V15 Mist/Carbon 桌面外壳与 Phase 1–4 盘中/复盘闭环）。本文件定义产品定位、功能闭环与硬性边界；不替代具体提交的自动化与真人实盘验收证据。

## Register

product

## Users

Ditto 面向单个本地操作者的全栈个人量化投资者。用户盘前、盘中与盘后在同一个工作台内完成宏观/市场判断、选股筛选、因子研究、5 积木策略构建、双速回测验证、盘前竞价与 5 档流动性预检、次日信号执行或否决、Paper 自动跟跑、Manual 单账本实盘记录（支持可选 `executed_at` 精确成交时刻）、量化×PA/ICT/威科夫×T+1 日内微观复盘以及数据湖与分级告警运维。

用户具备金融判断力与工程理解力，偏好高密度、低噪声、键盘可达、口径诚实且可长期连续使用的专业终端，而非新手向营销界面。

## Product Purpose

Ditto 是本地优先的 A 股个股、境内 ETF 与可转债量化决策、Paper Trading 与手工实盘账户管理工作站。39 张分品类正交 Data Lake v2 表覆盖 A 股、ETF、可转债（`cb_bar_daily`）、交易所逆回购（`rate_exchange_repo_daily`）、核心/申万与全球指数、境内外期指与商品期货、中债/美债利率、汇率、贵金属、加密资产与宏观数据，构成完整市场环境、多资产交易与风险解释层。

核心工作链路：

`Observe → Discover → Research → Validate → Decide → Record → Review / Improve`

**硬性产品边界**：
- **不连接券商**：不提交、修改或撤销任何真实订单，不托管真实券商交易凭据；实时/盘后行情接入仅限只读数据。
- **非商业 SaaS / 非聊天壳**：不内置多角色审批剧院、不维护产品 Agent 聊天工作台（`packages/agent` 已退役），不把研究与复盘埋在对话流中。
- **三类组合事实物理隔离**：
  - **`Model`（钢蓝）**：`Active` 策略每晚 Wave 2 后自动生成的目标组合与信号包，只读、表达研究意图。
  - **`Paper`（灰紫）**：绑定 `Active` 策略并支持 `auto_follow`（按 `next_open` / `next_vwap` 自动机械调仓成交、保留人工覆盖口）的模拟验证账户。
  - **`Manual`（赤铜 Burnished Copper，H=42°）**：基于单事件溯源账本（`ledger_account` / `ledger_event`）维护的个人真实账户，支持买卖（含可选 `executed_at` 精确时刻）、银证转账、费用、税费、分红、拆合、多券商 CSV / 真二进制 `.xlsx`/`.xls` 交割单确定性指纹幂等导入（`stmt:{row_fingerprint}`，同花顺/东方财富/华泰/中信/招商，支持 GC001/可转债/IPO 分类与可转债转股 `TRANSFER_OUT`/`TRANSFER_IN` `PositionLot` 成本无损结转）、券商持仓与资金快照一键差异对账、以及冲正更正，不强制绑定系统信号。

## 本版任务与范围

### Workstation V15 核心闭环与 17 权威路由

工作站采用 **V15 Mist（冰川银雾，默认浅色）/ Carbon（纯炭，暗色）** 双主题四层级微步进表面架构与 `52px` 左侧五域导轨（`今日 · 市场 · 研究 · 组合 · 系统`）+ `44px` 单行子导航与工具顶栏（含全局 Active Account 账户切换器与 `G+` 键和弦 HUD）+ `28px` 全局底部状态栏 + 全局 `⌘K` 命令面板（无损焦点回退）+ `Esc` 分层回退与 `trail` 返回胶囊 + `T` 键瞬切主题 + `QueryClock` 历史时间旅行切换器 + 可切 `单图 / 双屏 / 2×2 四宫格（A/B 组十字线联动与多标的对比）` 右侧联动 K 线分屏，全部能力收口至 **17 条权威产品路由**（无孤儿页）：

| 域 | 路由 | 已交付闭环与核心能力 |
|---|---|---|
| **今日** | `/` | 盘中/盘后/盘前多时相工作面：交易时段自动展示紧凑 `LiveMarketPulseBar`（休市与历史 `QueryClock` 自动隐藏、零网络请求）、持仓 5s 静默盘中参考价与「盘中实时参考」徽标、指定账户 24px 双主读数与定向盈亏贡献条、自选越线与激活策略新信号、右栏一键续研、`J/K + Space` 联动分屏。 |
| **市场** | `/markets` | 默认一屏 V15 三段市场全景（22px 宽度结论与 3 KPI 带 → 58/42 跨资产归一走势与核心 ETF 轮动 → 申万一级 10 日动量热力图），同页轻量分段切换深入宏观四象限、申万树图与完整 ETF 筛选矩阵（URL `validateSearch` 同步）。 |
| | `/markets/screener` | 选股器：复用 5 积木 Block 1+2（宇宙/排雷 + 因子打分）；每日收盘固定筛选**新增/退出变化清单**（按标的一行聚合多筛选来源、行内 10 日缩略图与命中值/阈值）、**一键无损转策略草稿**、以及**记入次日计划**（默认纯观察不混账户、手写文本不机析、保存后严格回到原观测日/行/排序/滚动与展开态）。 |
| | `/markets/watchlist` | SQLite 持久化混合股票/ETF 自选（`WorkspaceSplitLayout` + 右侧 `340px` 交互式 `PriceRuler` 相对位置尺、关注依据、失效条件与 `核对计划 / 看图` 入口；计划编辑抽屉化零截断；支持各看最新/最近共同交易日切换与 QDII `T+1` 滞后标注）。 |
| | `/markets/calendar` | 三源合一事件日历（第 17 条权威路由）：100vh 62/38 极细线双栏分屏（左完整月历高亮今天与紧凑事件胶囊，右选中日期/即将到来事件明细与持仓分批退出进度），新增个人事件收进触发抽屉零截断。 |
| | `/instruments/$id` | 标的看图驾驶舱：2 行精炼控制栏（`≤ 80px`）、裸 K 优先、`周 \| 日 \| 60m \| 15m \| 5m` 五档周期、`ChartCockpit`（LWC 5.3+）基准归一对比叠加、按标的持久化画线、右侧决策留白槽、A 股休市接缝/停牌空槽/2.5% 涨跌停临近线、图上拖拽 `◇` 1R 试算、悬停 vs 锚点日 `Δ` 区间测算、`1+2` 非对称主从多图与 4 个 `ISeriesPrimitive` 图层插件。 |
| **研究** | `/research/factors` | 2 秒级因子 IDE + 开放研究生态：懒加载 CodeMirror 6 DSL 编辑器（语法高亮/字段与算子补全/行号诊断，覆盖股票/ETF/可转债 `cb.*` 含因果 30 日强赎计数）、可交易掩码与 MAD/行业/CNE6-Lite 6 风格中性化、Bartlett Newey-West HAC 统计与严格因果 Expanding-Window ICIR 合成、SQLite 持久化自定义因子库、零重 ML 依赖外部 Alpha 信号表协议（`ext.<name>` 严格限定 `<state_root>/external_signals` 白名单目录 Parquet/CSV + 严格 PIT 截断）、零 DI Python/Jupyter SDK（`ditto_application.research`）与 IC CSV/Parquet 导出。 |
| | `/research/strategies` | 策略库与多策略组合（`StrategyPortfolio`）：按 `Draft / Active / Archived` 3 态筛选、草稿安全删除、3 套经典模板与克隆；内置多策略配权、滚动相关性、Wave 2 净额轧差信号包，以及**联合资金池 Track 2 真实轧差仿真**（单现金池内部对冲真实省费/印花税 + GC001 闲置资金逆回购生息 + IF/IC/IM/IH 股指期货因果 Beta 中性对冲）。 |
| | `/research/strategies/$id` | 统一 5 积木 Strategy Studio：`1. 宇宙与排雷` → `2. 打分排序（CodeMirror 6 DSL + ext.* 外部信号）` → `3. 宏观与择时滤网（含标的联想防御资产）` → `4. 权重（含 Ledoit-Wolf MVO / CVXPY CVaR / Risk Parity）与 Buffer 缓冲换仓` → `5. 执行假设`；支持 `3 秒极速初筛`、`20 秒写实终验` 与 `3 态激活 + 开启 Paper 自动跟跑`。 |
| | `/research/backtests` + `/$id` | 全中文双速回测与绩效对比工作台（62/38 双栏）：直接展示策略名/引擎/区间/年化/夏普/最大回撤/换手成本（零哈希截断），勾选 ≥2 条原地双缩放净值对比与首分歧归因；单运行详情配备 `d3-scale` AUM 资金容量衰减曲线、Walk-Forward / CSCV / DSR 防过拟合灯与 5×5 参数高原热图。 |
| **组合** | `/portfolio/signals` | 次日信号与执行流：按单策略或 `StrategyPortfolio` 组合筛选（支持「仅看组合净头寸」）、离线 QMT / PTrade / 同花顺 / 东方财富指令篮子 CSV 导出与一键复制、盘前竞价与 5 档流动性预检、内嵌事前 `1R` 仓位计算器联动 5 档深度梯；逐条支持记入实盘成交或否决并记录 `signal_vetoes`。 |
| | `/portfolio/accounts` | 全幅极细线双栏三账户账本：顶部 `34px` 当前账户权益 + 紧凑 `Model / Paper / Manual` 分段切户（默认落位首个有数据账户），左侧三轨 TWR 对比与持仓/流水表，右侧 `348px` 灰底常驻 6 字段实盘登记单及券商快照对账/交割单导入抽屉入口。 |
| | `/portfolio/review` | 量化 × PA/ICT/威科夫 × **T+1 日内微观复盘**驾驶舱：左栏 Weekly Review B 带符号资金恒等式；右栏 `d3-scale` **Model → Paper → Manual 闭合执行 Alpha 瀑布**；`IntradayTcaCard`（剔除跨期 Bar + 按日期块聚类 Bootstrap 95% CI）；精确换仓日 Brinson–Fachler 与风格归因、6 列月度日历热力图、交易回放抽屉与 PNG / Markdown / CSV 导出。 |
| | `/portfolio/risk` | 实盘风险中心：62/38 双栏呈现持仓集中度、申万一级行业暴露标尺、多笔篮子情景 VaR 重算、**现仓 120 日真实日收益序列驱动的 `FatTailHistogram` 肥尾分布直方图（95%/99% CVaR、Cornish-Fisher VaR、偏度与超额峰度）**、以及持仓相关性/拥挤度预警与激活因子滚动 IC 健康灯。 |
| **系统** | `/system` | 单屏 58/42 双栏 Data Lake v2（39 表）与日内通道运维台：左栏 `22px` 人话业务就绪结论 + 5 用途单行条 + 4 波次 `08:45 / 17:30 / 20:15 / 22:15` 比例时钟轴 + 4 行可点选波次表；右栏选中波次详情、ADR 0024 三纯净 SQLite 存储（`workstation`/`reference`/`lake_catalog`）与每日热备回执（明确标注 `<state_root>/external_signals` 归属用户自管区）、AIMD/熔断遥测、日内主备源熔断器/缓存清理及 39 表冷启动回补；表水位矩阵、DQ 隔离与历史漂移收入二级 Tab。 |
| | `/system/settings` | 50/50 极细线分屏偏好设置：左侧外观主题（银雾/纯炭，`T` 瞬切）、涨跌配色（CN/Intl）、四档固定密度（28/35/42/50px）、首页默认账户、默认折叠的 P0/P1 分级告警规则矩阵、只读上游源状态与 TradingView Apache 2.0 署名；右侧常驻 `+¥8,530.00` 主数字与 5 行实时密度表活体预览。 |

**V15 终局视觉与架构全覆盖闭环已交付（`local-201`..`local-203`）**：
- Stage S1–S3（`local-201` 视觉与核心底座、`local-202` 四大底座与 6 大高频工作台、`local-203` 其余 11 页 V15 全覆盖 + `ChartCockpit` 5.3+ 量化画布 + 单源 17 路由清单 + 全站中文 API 报错兜底 + 17 路由 Chromium 视觉工艺门禁）均已实现。

## 历史数据口径与诚实披露

- 沪深股票与境内 ETF 覆盖 **2014 年起至少十年**的普通历史研究；晚成立标的从真实上市/存续期开始，绝不缩样本、静默丢弃成员或填造缺失值。
- 盘中实时快照、分钟 K 线与逐笔成交严格标注 `intraday_live_ephemeral` / `intraday_cached_non_pit` / `degraded_tencent_fallback` / `degraded_daily_fallback` 口径；**绝不污染 Tier-1 PIT 黄金湖表**，休市与 `QueryClock` 历史模式下零盘中轮询请求。
- ETF 历史规则覆盖股票、债券、黄金、跨境、货币与商品期货六类，按历史声明决定 T+1/T+0、涨跌幅与交易单位；跨境 ETF 不替换为境外日历。
- 普通股票现金分红按登记日持仓、除息应收与派息日现金分步记账，到账前不可再投资。
- 所有视图诚实区分最新观察、历史信息重建（PIT）与受限历史研究；异常行自动隔离进 `dq_anomalies` 并明示受影响用途。

## Brand Personality & Anti-References

- **品牌人格**：克制、可信、敏锐——冷静的专业同事语气，直接、准确、有边界感。
- **正向参照**：Bloomberg/Quant Desk 的信息秩序、TradingView 的专业图表密度、VS Code 的可记忆键盘操作、Linear/Raycast 的灰阶克制。
- **反面清单**：绝不做营销大卡片墙、AI 对话壳、霓虹发光金融大屏、功能超市导航、模板化玻璃拟态，也不做 GoldenLayout 自由浮窗、拖拽连线 DAG 画布、自由画线工具栏或全市场逐笔盘口。

## 产品验收与放行

- **逐闭环真实验收**：通过正式 UI 与真实 FastAPI 契约验证正常路径、拒绝/错误修正、保存保位与重启恢复；日常主线零内部数字 ID/哈希/协议 JSON 手填。
- **红线不妥协**：PIT 零未来泄漏、历史时钟零盘中请求、单账本非负现金与冲正守恒、Brinson 与四腿执行 Alpha 恒等式精确闭合、跨栈契约精确身份匹配、假成功/静默降级零容忍。
- **WCAG 2.2 AA**：全站 17 路由四向矩阵（`Mist / Carbon × CN / Intl`）通过 `@axe-core/playwright` 零 serious/critical 违规；色盲双编码（符号/文字/线型+颜色）、`2px` 实体高对比键盘焦点框、12px 最小字号底线、`prefers-reduced-motion` 支持、中文优先表达。
