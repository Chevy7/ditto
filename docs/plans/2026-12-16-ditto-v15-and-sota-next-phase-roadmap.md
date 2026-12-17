# Ditto 下一阶段（V15 落地、`local-178` 合流与 SOTA 量化能力建设）总纲蓝图

- **日期**：2026-12-16
- **基线提交**：`main@c04e9810f`（[ADR 0021](../adr/0021-lean-two-tier-data-lake-and-quant-platform-simplification.md)–[ADR 0023](../adr/0023-delivery-reliability-closure-and-merge-freeze-retirement.md) 与 [local-192](../evidence/734-local-handoff/local-tickets/local-192.md) 工程底座封板已合入 `main`）
- **状态**：Accepted（维护者于 2026-12-16 经三轮全量决策树深挖 Q1–Q19 正式定案）
- **权威输入**：
  - [V15 UI/UX 最终修改计划](../design/2026-12-16-ditto-workstation-v15-design-plan.md) · [V15 交互工作站设计候选](../design/2026-12-16-ditto-workstation-v15/README.md)
  - [Phase 4（`local-178`）微观结构、盘中执行预检与日内 TCA 四批次方案](2026-12-14-local-178-phase4-intraday-microstructure-and-review-plan.md)
  - [2026-12-15 日用能力与界面设计评审](../research/workstation-ux-2026-12-15/README.md) · [PRODUCT.md](../../apps/web/PRODUCT.md) · [DESIGN.md](../../apps/web/DESIGN.md)
- **执行票据**（按 [plans README](README.md)，本文件只承载架构、裁决与分期设计，不复制实时进度；执行状态与验收证据写回各本地票）：
  - Stage N1（当前唯一 Frontier）：[local-193](../evidence/734-local-handoff/local-tickets/local-193.md)
  - Stage N2（合流 [local-178](../evidence/734-local-handoff/local-tickets/local-178.md)）：[local-194](../evidence/734-local-handoff/local-tickets/local-194.md)
  - Stage N3：[local-195](../evidence/734-local-handoff/local-tickets/local-195.md)
  - Stage N4：[local-196](../evidence/734-local-handoff/local-tickets/local-196.md)

---

## 1. 背景与核心战略判断

截至 `main@c04e9810f`，Ditto 个人量化工作站的工程底座（单包原生 `tach`、Node 24 + pnpm 10 + `tsgo`、嵌入式 APScheduler 3.11、Tier-1 热备与灾难回滚、macOS Keychain 无明文密钥、GitHub 服务端双门 Ruleset）已正式封板。

结合 2026-12-15 实盘走查、2026-12-16 源码全量审计与 V15 设计定稿，当前核心矛盾已从“工程基建”全面转向**四条产品与量化能力断层**：

1. **信任底线断层（P0）**：`StrategyV3Service.run_full_backtest()` 实际仍在跑 Track 1 向量化初筛并静默丢弃 Block 1/2/3/4 约束且不落库；Signals 行内录单硬编码 25 万资金造成与 1R 试算器 5.2× 偏差且切换账户串草稿；`QueryClock` 回拨后 4 页不重取导致未来信号可操作；策略激活未实绑 Paper 账户；复盘缺独立对照静默回退且把未解释残差并入主观覆盖；数据湖 7/26 表无波次抓手且 Fuyao 降级与空返卫兵 0 调用方。
2. **V15 设计与现有 Web 实现断层**：V15 确立了 `52px` 左侧五域栏 + `44px` 单行子栏、日间默认**冰川银雾 (`mist`)** / 夜间**纯炭 (`carbon`)**、非彩色高对比主 CTA、`12px` 字号硬底线（根治现有 `text-xs=10px` 遍布 891 处的问题），并定义了 12 项需要前后端协同建模的新决策原语与状态机。
3. **`local-178` 与 V15 的架构合流需求**：`local-178`（`eltdx` `5m` 原子缓存/逐笔/纯内存实时报价/竞价预检/A 股 T+1 日内 TCA）代码完成度为 0%，但 V15 已将其 UI 完整融入 17 视图。若先在旧 Graphite G 16 路由上开发 `local-178` 前端再迁 V15，将产生 60%+ 返工，必须一次性合流。
4. **超越 V15 的业界最佳（SOTA）纵深断层**：在坚守个人本地优先、不接券商自动下单、不做机构审批/聊天壳红线的前提下，距个人全栈 A 股/ETF 量化工作站 SOTA 仍需系统性补齐：**macOS/邮件克制告警引擎、Barra-Lite 轻量 6 风格风险与归因模型、多策略组合（Portfolio of Strategies）与跨资产避险 ETF 防御、回测稳健性压测（调仓日运气/成本曲线/块状 Bootstrap）与实盘偏移自动对账、多实盘账户合并总览，以及后置按需接入的同花顺交割单解析**。

---

## 2. 经维护者拍板的全部 19 项关键架构与产品裁决（2026-12-16 定案）

### 2.1 前置定调（3 项）
- **P1 · V15 直接作为实施基线**：不等待外部 5 人首见测试，直接以 V15（95.95/100，536 项脚本全过）作为生产落地基线，在真实页面日用中持续微调。
- **P2 · 同花顺交割单解析后置**：主力券商终端为同花顺，暂以手工录单（含可选 `executed_at`）先行，交割单自动解析排在 Stage N4 末尾按需补齐。
- **P3 · 通知渠道锁定为 macOS 原生通知 + 邮件**：复用仓内已有 SMTP 邮件通道与 Keychain 托管密钥，新增轻量 macOS 原生通知发送器。

### 2.2 第 1 轮顶层结构裁决（Q1–Q6）

| 编号 | 裁决主题 | 定案结论 |
|---|---|---|
| **Q1** | 总阶段顺序与合流策略 | 严格按 **`N1（P0 信任止血）→ N2（后端 local-178 4A/4B + macOS/邮件告警 + 前端 V15 壳层/OKLCH 令牌与 4C 合流）→ N3（V15 多笔执行/双时态/研究与盲测状态机）→ N4（SOTA 量化纵深）`** 推进，彻底避免两遍前端施工。 |
| **Q2** | 权威路由拓扑（17 生产路由） | 权威生产路由从 16 条扩至 **17 条**：在现有 16 条基础上新增 **`/markets/calendar`（事件日历）**，同步更新 `audit-route-coverage.mjs`；研究域子标签直达最近/选定策略工作室与回测且保留 `$id` 深链；V15 的 `tokens` 设计规范页仅在开发态（`import.meta.env.DEV`）或 `/system/settings` 折叠入口暴露。 |
| **Q3** | V15 主题与图表引擎工程口径 | 100% 采纳 V15 **日间默认「冰川银雾 (`mist`)」+ 夜间「纯炭 (`carbon`)」+ 非彩色主 CTA + `52px` 左栏 + `12px` 字号底线**；全部色值精确转写为 OKLCH 写入 `src/styles/design-tokens/*.css`（严守零裸色值、`features/` 零 `style={{`、`≤300 KiB` gzip）；生产 K 线坚守 **`Lightweight Charts 5.x`**，将防碰撞右侧价签、偏移括号、在途空心柱与 14% VPOC 沉淀为 LWC `ISeriesPrimitive` 插件。 |
| **Q4** | 策略终验与双速回测收口 | **真双速分工**：Track 1 补齐核心 5 积木约束管 `<3s` 初筛与 2D 热图；`StrategyV3Service.run_full_backtest()` **真正桥接加速版 Track 2 事件驱动 `BacktestEngine`**，完整执行全部 5 积木约束与规则触发次数统计，结果自动持久化入 `/research/backtests` 支持版本对比；清理已无消费的旧 `/strategies/*` 冗余栈。 |
| **Q5** | 数据源预算与 7 张缺位波次表 | 严守**零新增付费预算**（Tushare + FRED + 中债免费源 + `eltdx`）；N1 一次性补齐 7 张缺失定时抓手表（`equity_financial_raw/ttm` 增量、`smart_top_list_inst`、`equity_cyq_perf`、`etf_dividend`、`index_weights`、`macro_fx_commodity`）+ `suspend_d` 精确停牌 + `macro_cn_macro` 中国宏观 6 序列，并接线 `FuyaoEmergencyFallbackGuard` 与空返重试/二分卫兵；积分受限辅助表按 L3 显式降级不阻断主线。 |
| **Q6** | 告警前置与 N4 优先级 | **macOS 原生通知 + 邮件告警前置并入 N2**；N4 内部按 **`Barra-Lite 与组合风控` → `多策略组合与跨资产防御` → `SOTA 稳健性与实盘漂移对账` → `同花顺交割单解析`** 顺序推进。 |

### 2.3 第 2 轮状态机、数学口径与存储归属裁决（Q7–Q13）

| 编号 | 裁决主题 | 定案结论 |
|---|---|---|
| **Q7** | 多笔分批成交与末笔撤销语义 | 在 `trading.sqlite` 新增 `signal_execution_plans` 与分笔关联表，严守数量守恒 `planned = booked + confirmed_pending + remaining`；`confirmed_pending` 仅存草稿态（撤回确认不碰账本）；对已入账末笔执行 `撤销第 N 笔登记` 时**严守不可变事件溯源铁律，自动追加关联 `reversal` 冲正事件**（绝不物理删行），计划视图统计净有效腿并将末笔量/价/时刻退回草稿。 |
| **Q8** | 策略激活与 Paper 账户绑定 | 确立 **“1 条 Active 策略 ↔ 1 个独立专用 Paper 账户”1:1 隔离模式**：激活勾选跟跑时自动以策略名建专属 Paper 账户（默认沿用策略初始资金，可修改）并完成绑定与回读确认；选已有被占用账户须显式弹窗确认换绑；彻底消灭内部 ID 手填。 |
| **Q9** | 复盘瀑布、Brinson 与否决口径 | ① 缺独立 Paper/Model 对照时强制隐藏四腿瀑布并给绑定入口（保留资金等式/贡献/标签）；② 升级为 **8 步闭合瀑布**，独立拆出 `未解释残差`；③ Brinson 改用**显式可选的真实指数权重基准** + 多期 Carino 链接（缺权重显式标注降级）；④ Model 收益按**期间调仓日信号包逐段连乘**；否决反事实窗口默认对齐策略调仓周期（或默认 T+5 收盘，扣 Paper 同口径费滑）并明示假设。 |
| **Q10** | `QueryClock` 历史快照三层规则 | ① 今日/选股/信号/账本/看图/回测 **100% 硬截断至 `as_of`** 并锁死写操作，允许记入绑定快照日的私人研究手记；② 因子/策略库/复盘/风险/自选/日历保留自身独立时间窗并挂“独立时段 · 账本与计划只读”横幅；③ `local-178` 全部盘中实时端点在历史态**前后端双重短路零发网**。 |
| **Q11** | macOS/邮件告警分级与防打扰 | ① **P0 运维故障（macOS + 邮件双推）**：Wave 失败、L1 拒写/严重 DQ、热备失败、磁盘逼近 2 GiB 熔断；② **P1 决策风控（默认 macOS，可选邮件）**：20:20 Wave 2 信号就绪摘要、09:24 盘前竞价异常拦截（仅一字/停牌/Gap > 1.5 ATR 触发）、交易时段持仓破 `1R` 止损或自选破入场线（每标每日限 1 次）、持仓未来 3 交易日解禁/除权/业绩预告前瞻；均可在 `/system/settings` 开关。 |
| **Q12** | 事件日历三源合一 | `/markets/calendar` 聚合：① 黄金湖个股事件（分红/解禁/业绩窗/回购增减持）实时联动持仓与退出进度；② 仓库内轻量年度宏观日程配置（FOMC/LPR/CPI/PMI，零脆弱爬虫）；③ 用户自定义 SQLite 个人备忘事件。 |
| **Q13** | 个人研究与自选态入库热备 | 将**自选池（含入场/止损/目标/依据/失效条件）、独立观察、因子研究草稿与证伪库、回测比较证据、历史快照手记、盲测记录**全部通过 `PRAGMA user_version` 迁移落入本地 SQLite 并自动纳入 Tier-1 热备（首次升级自动无损迁移浏览器 `localStorage` 自选）；浏览器仅留主题/密度/分屏宽等纯 UI 偏好。 |

### 2.4 第 3 轮 N4 业界 SOTA 量化内核裁决（Q14–Q19）

| 编号 | 裁决主题 | 定案结论 |
|---|---|---|
| **Q14** | Ditto CNE6-Lite 多风格模型 | 基于现有黄金湖零新源构建 **申万一级行业 + 6 风格（Size/Beta/Momentum/Volatility/Value/Liquidity）** WLS 横截面模型（流通市值平方根加权 + 既有 Ledoit-Wolf 收缩协方差），同时赋能 Factor Lab 风格中性化/Fama-MacBeth/真实宏观四象限 Regime IC、Review 风格归因，以及 Risk 120d 相关性矩阵、退清天数（10% ADV_20）与情景协方差 VaR 重算。 |
| **Q15** | 多策略组合与跨资产防御 | ① 单策略 Block 3 补齐 **高水位追踪止损（HWM）**、**ATR 动态止损**、**目标波动率控仓**与**防御替代资产（国债/短融/黄金 ETF 替代 0% 现金）**，Block 4 接通既有 CVXPY 换手惩罚优化器与事前申万行业硬拦截；② 新增轻量 **`StrategyPortfolio` 组合层**（绑定 2–5 条 Active 策略、固定/反波/风险平价配权、输出策略相关性矩阵与 Wave 2 跨策略持仓净额轧差总信号）。 |
| **Q16** | SOTA 稳健性与实盘漂移对账 | 补齐 **调仓日运气矩阵（周一至周五）**、**1×/2×/3× 成本敏感度曲线**、**10 日块状 Block Bootstrap 蒙特卡洛（95%/99% 回撤置信区间）**，以及 **Live/Paper vs Backtest 同窗逐日漂移归因** + 一键导出**结构化 Markdown 周期复盘报告**。 |
| **Q17** | 因子合成 ML 边界 | 暂不引入 LightGBM/PyTorch 重型依赖；仅用仓内 NumPy/Polars 补齐**滚动带正则岭回归（Walk-Forward Ridge）截面合成与因子权重时变监控**，保持 100% 可解释与零新重依赖。 |
| **Q18** | 多实盘账户合并总览 | 在 `/portfolio/accounts` 与 `/portfolio/risk` 增加只读 **“全部实盘合并（Consolidated Manual）”虚拟聚合视图**（总权益/总现金/合并持仓/合并行业暴露/合并 120d 相关性与 VaR；录单仍强制落单账户），零新增路由。 |
| **Q19** | 规划落盘方式 | 落盘本蓝图、修订 `local-178.md`、新建 `local-193..196` 规格票并更新本地任务索引，确认 **`local-193` 为下一唯一 Frontier**。 |

---

## 3. 四阶段交付拓扑与依赖关系

```mermaid
flowchart TB
    BASE["基线 main@c04e9810f\n(ADR 0021-0023 工程封板)"]

    N1["Stage N1 · local-193 (P0 信任止血 · 1.5-2周)\n• StrategyV3 真接 Track 2 + 全5积木 + 落库\n• 补齐 7/26 黄金湖波次 + suspend_d + 中国宏观 + 卫兵接线\n• Review 强制独立对照/8步瀑布/真Carino Brinson/调仓Model\n• 清零 Signals 5.2x/切户串单/QueryClock 4页/激活绑Paper/图轴专色"]

    N2["Stage N2 · local-194 合流 local-178 (3-4周)\n• 后端 4A+4B: eltdx 5m原子层/逐笔/内存实时/tach隔离/executed_at/TCA双口径\n• 后端告警: macOS 原生通知 + 邮件双轨分级引擎\n• 前端合流: V15 银雾纯炭 OKLCH + 52px左栏 + 12px底线 + LWC5 Primitive + 4C盘中UI\n• 4D 对抗: PIT反例 + tach探针 + eltdx 4陷阱 + 双主题 Axe 0违规"]

    N3["Stage N3 · local-195 (3-4周)\n• 3A: SignalPlan 1:N 分批成交(不可变冲正撤销) + 批量固定/余量试算 + 4独立草稿\n• 3B: 双时态对象(今日计划/明日候选) + SQLite 自选/观察迁移 + /markets/calendar\n• 3C: StudyDraft(3/3 vs 2/3/Top-2消融/证伪库) + 首分歧日证据 + 反偷看独立盲测"]

    N4["Stage N4 · local-196 (4-6周, 按需滚动)\n• 4.1: Ditto CNE6-Lite 6风格+申万行业归因/剥离 + 120d相关性/退清/情景VaR\n• 4.2: StrategyPortfolio 多策略配权轧差 + HWM/ATR止损 + 避险ETF + CVXPY优化\n• 4.3: 调仓日运气/成本曲线/块状Bootstrap + Live vs Backtest漂移对账 + 多账户汇总 + 周报\n• 4.4 (后置): 同花顺交割单解析器"]

    BASE --> N1 --> N2 --> N3 --> N4
```

---

## 4. V15 像素级还原、原型缺陷修正、业界最佳 Design Token 体系与现代前端工程规范

2026-12-16 维护者进一步明确前端落地标准：**像素级优化还原 V15 UI/UX 设计、精准修正原型已知错误、基于业界最佳实践提炼 Design Token、严格遵循现代前端最佳实践工作流与质量门禁**。

### 4.1 像素级优化还原标准（守住 V15 95.95+ 工艺精髓）
- **壳层与分栏精确几何**：严格还原 `52px` 左侧五域导航栏、`44px` 单行子标签顶栏、`28px` 全局状态栏与各视图实证比例（今日默认 `1fr 312px` / 分屏 `minmax(730px, 1.18fr) minmax(0, 0.92fr)`、选股与自选 `1fr 348px`、看图默认 `1fr 276px` / 成交日回看 `1fr 320px` / 专注 `1fr 0px`、信号 `62/38` · `48/52` · `59/41`、三账户 `1fr 428px`、组合风险与研究 `1.38fr 1fr`、复盘 `1.42fr 1fr`），彻底以 `1px` 无缝发丝分隔带取代嵌套卡片框，并保持低噪徽标纪律（常态纯文本，异常才出印章）。
- **瑞士级数字排印与三态决策文法**：严格还原 `34 / 20 / 18 / 15 / 14 / 13 / 12px`（以 `rem` 表达，基准 16px）强对比字阶、币符/小数位微降权样式、`tabular-nums lining-nums` 同列右对齐与显式正负号；全站统一**三态决策符号**（`○` 计划 / `◇` 试算 / `●` 已成事实）、`90ms / 150ms / 190ms` 棘轮缓动曲线（`cubic-bezier(0.22, 1, 0.36, 1)`，严格响应 `prefers-reduced-motion`）与 6 件代表图形原语（共享零点资金标尺、Q4/Q5 倒挂局部图、固定坐标排名穿越图、防碰撞右侧价签与偏移括号、共用零基线衰减柱图、08:00–23:00 四波次时钟轴）。

### 4.2 经实测核验的 V15 原型缺陷与生产修正清单（落地时必须逐项纠正）

| 编号 | V15 原型真实缺陷（源码实证） | 生产落地修正方案 |
|---|---|---|
| **PF-1** | **`carbon + intl` 国际配色热力图前景色漏翻**：原型 `tokens.css` 在纯炭+国际色模式下将 `--hm-p2` 翻为深绿、`--hm-n2` 翻为深红，但未同步翻转 `--hm-p2-fg`（浅粉）与 `--hm-n2-fg`（薄荷绿），造成绿底粉字、红底绿字错配 | 将 CN/Intl 市场方向色前景色与背景色成对绑定于语义层，经自动化双主题 × 双区域（4 种组合）对比度与色相一致性门禁校验 |
| **PF-2** | **样式债与裸色值污染**：原型 `tokens.css` 全用 `#hex`/`rgba()`，且 `decision.css`/`ui.css` 残留 17 处裸色值与 21 处 `!important` 覆盖补丁 | 100% 升级为 W3C DTCG 三层 OKLCH CSS 令牌体系，生产代码零裸色值、零 `!important`、零 `features/` 内联 `style={{` |
| **PF-3** | **半像素字号与 macOS 独占字体栈**：原型使用 `14.5px`/`13.5px`/`12.5px` 绝对像素且写死 `SF Pro`，在 1× 外接屏/Linux 容器易发虚且不响应 200% 浏览器字体缩放 | 全部字阶收敛为基于 `16px` 的整数对齐 `rem` 阶梯（最低 `0.75rem / 12px`），字体栈锚定仓内托管 Webfont（`Geist` / `Inter` / `Geist Mono` / `JetBrains Mono`）+ 规范 CJK 回退 |
| **PF-4** | **选股器排名穿越图初次理解成本**（V15 复评实证）：空心圆起点与向右代表名次提升缺少显式方向提示 | 保留固定 `K₁=10 / K₂=30` 坐标与安静常态行，为跨线行增加清晰方向微箭头、表头紧凑图例（`○ 昨日 → ● 今日 · 右移升名`）与完整 `aria-label` |
| **PF-5** | **Impeccable 静态扫描遗留告警（退出码 2）**：动态图片赋值与两处行首竖线告警 | 生产组件采用声明式 React 渲染与统一语义选行左轨令牌（2px 钢蓝轨 + 极淡底色 + 文本双编码），确保 Impeccable 静态审计与双主题 Axe 均 0 违规 |
| **PF-6** | **硬锁 `min-width: 1200px` 与静态模拟缺少异步状态**：原型无真实网络加载/陈旧/取消/错误恢复状态，且未处理窄窗与 `200%` 缩放局部滚动 | 废除根级硬 `min-width` 溢出，改为局部表格安全横滚与 `1200/1366/1536/1920` + `200%` 缩放适配；为全部异步视图补齐零 CLS 骨架屏、stale-while-revalidate 保留旧值更新指示、`J/K` 快切 `AbortSignal` 取消与内联重试态 |
| **PF-7** | **手写 Canvas K 线与客户端内存直算**：原型用命令式 DOM 与客户端 JS 模拟全部状态和图表 | 生产端全面采用 **Lightweight Charts 5.x + `ISeriesPrimitive`** 与声明式 React 19，业务规则与持久化全部下沉后端并经 OpenAPI 生成强类型契约驱动 |

### 4.3 业界最佳 Design Token 三层体系（W3C DTCG + OKLCH 单一事实源）

遵循 **W3C Design Tokens Community Group (DTCG)** 三层解耦规范，继续以 `apps/web/src/styles/design-tokens/*.css` 为唯一源码真相源，经既有自动导出与审计管线驱动 Tailwind CSS v4 `@theme inline` 与运行时图表桥：

1. **Tier 1 · 原始色阶与度量原语（Primitives，禁止业务组件直接引用）**：
   - 全量 OKLCH 感知均匀色阶：中性冷灰/银雾（Mist 0–950）、零蓝雾纯炭（Carbon 0–950）、钢蓝（Steel）、朱红（Vermilion）、翠绿（Emerald）、古铜琥珀（Brass/Ochre）、灰紫（Slate Purple）；
   - 基础空间节奏（`4 / 8 / 12 / 16 / 22 / 28px`）、圆角（`2 / 3 / 4px`）、Z-Index 层级（Base / Sticky / Split / Header / Popover / Modal / Toast）、字阶（`rem`）与动效时长/棘轮缓动曲线。
2. **Tier 2 · 语义角色令牌（Semantic Roles，按主题与区域自动切换）**：
   - **表面层级**：`surface-chrome` / `surface-canvas` / `surface-panel` / `surface-well` / `surface-hover` / `surface-selected`；
   - **前景墨色**：`ink-primary` / `ink-secondary` / `ink-muted` / `ink-muted-on-selected`（专保选行内文字对比度）；
   - **边框与焦点**：`border-hairline` / `border-strong` / `border-focus`（2px 实线高对比焦点环，严禁半透明光晕）；
   - **行动与状态分离**：非彩色主行动（`action-primary-bg/hover/fg`）、分析参考（`accent-analysis`）、注意偏离（`status-warn` 古铜黄）、硬阻断/停牌（`status-danger`）、通过/正常（`status-ok`）；
   - **四套物理隔离金融色阶（互不串色、各自独立别名）**：
     1. 市场涨跌与 7 阶热力色（随 `cn`/`intl` 成对翻转背景与前景，含 `selected` 校准前景色）；
     2. 9 阶统计发散色（钢蓝 ↔ 中性灰 ↔ 赭石，含校准前景与缺测斜纹，严禁随 `cn`/`intl` 翻色）；
     3. 三账户锁定身份色（`Model` 钢蓝 / `Paper` 灰紫 / `Manual` 古铜琥珀，即使与分析或警示同色源也保持独立语义令牌别名防误改）；
     4. 研究多运行对比色（8 色序配实/虚/点线型）。
3. **Tier 3 · 组件与密度契约令牌（Component & Density Tokens）**：
   - 壳层几何（`rail-w: 52px`、`topbar-h: 44px`、`statusbar-h: 28px`）、密度预设（`compact 35px` / `standard 42px` / `relaxed 50px` 行高与水平内距）、决策三态符号色与图表画布专用令牌（网格、十字线、成交量、VPOC、未来遮罩、风险带、五档深度条）。
4. **自动化 Token 治理流水线**：`OKLCH CSS 源` → `build:tokens:check`（W3C DTCG JSON 零漂移）→ `audit:tokens:contrast`（覆盖 Mist/Carbon × CN/Intl 全 4 组合 WCAG 2.2 AA ≥ 4.5:1 文本 / ≥ 3:1 非文本，含 `--*-soft` 与 `--bg-selected` 混合底色实算）→ `audit:tokens:dead`（零死令牌、零断链）→ `audit:tokens:diff`（变更影响面审查）。

### 4.4 现代最佳实践前端架构与端到端质量工作流

1. **四层状态归属铁律（零冗余真相源）**：
   - **服务端真相（Server State）**：100% 归 **TanStack Query v5**（统一 `queryOptions` 工厂、强类型 OpenAPI `openapi-fetch`、跨写操作精确 `invalidateQueries`、`J/K` 快切透传 `AbortSignal` 取消在途旧请求、5s 实时轮询强制 `refetchIntervalInBackground: false`）；
   - **可分享/可回退上下文（URL State）**：路由参数与可复现视图状态（如选中日期、账户 Tab、比较运行 ID、研究草稿 ID）归 **TanStack Router** 强类型 `validateSearch`；
   - **客户端壳层与工作草稿态（Client UI State）**：`QueryClock`、全局 `trail` 返回栈、主题/密度/区域偏好与未提交交互草稿归 **Zustand**，严禁复制服务端实体作为第二真相源；
   - **局部渲染态（Local State）**：仅限纯瞬态交互（展开折叠、十字线浮标、键盘聚焦游标）。
2. **整洁模块边界与可访问性原语**：
   - 延续 **Feature-Sliced 边界**并由 `dependency-cruiser` 机器强制（`features/*` 兄弟零横向导入，跨功能编排归 `workflows/`，OpenAPI 生成类型与 transport 仅限 `api/` 访问，零循环依赖）；
   - 全部模态窗、浮层、下拉、标签页、单选组统一基于 **`radix-ui` 无头原语** 保障真实 WAI-ARIA 语义、键盘焦点环锁定、Portal 碰撞翻转与 `Esc` 单层退回；复杂自定义图形（月度 IC、8 步瀑布、盲测 K 线）实现单一停靠点 `roving tabindex` / ARIA `slider` 键盘协议。
3. **像素与几何回归 + 8 阶前端交付门禁**：
   - 本地与 CI 统一按序通过：① Biome 格式化与 Lint → ② `tsgo` 严苛类型检查（零 `@ts-ignore`）→ ③ `dependency-cruiser` 边界与 `audit:routes`（路由覆盖）→ ④ Token 四门（DTCG 导出、4 组合 WCAG 对比度、零死令牌、零裸色值与 `features/` 零 `style={{`）→ ⑤ Vitest + Testing Library + MSW 行为单测 → ⑥ Vite 生产构建与 `check-build-budget`（初始 JS `≤ 300 KiB` gzip，单 chunk `≤ 500 KiB`，对重型抽屉/盲测/TCA 实施 `React.lazy` 分包）→ ⑦ 生产模式 Playwright E2E + **像素/几何回归断言**（核对 `1366×768` & `1536×920` × 银雾/纯炭关键坐标零错位、零重叠、改价/回退零跳动、去色语义完好）+ `@axe-core/playwright` 0 违规 → ⑧ `impeccable audit/polish` 视觉终审。

---

## 5. 不可妥协的工程与治理红线

1. **严守工程封板承诺**：四阶段内不重启工具链/CI/基础设施重构，不引入 Redis/Postgres/Kafka/Grafana/LightGBM 等重型外部依赖；所有新增业务表均通过既有 `PRAGMA user_version` 迁移落入本地 SQLite 并自动纳入 Tier-1 热备。
2. **严守 PIT 与 `tach.toml` 静态边界**：`local-178` 的 `eltdx` 与 `cache_root/intraday` 绝不允许被 `ditto_backtest`、`ditto_features`、`ditto_strategy`、`ditto_data.lake` 或 `ditto_data.state` 导入；任何历史快照页面严格 fail-closed。
3. **严守前端工艺与包体红线**：V15 令牌 100% OKLCH 化、`FEATURE_INLINE_STYLE_ALLOWLIST` 保持空、`dependency-cruiser` 零兄弟 feature 横向导入、对 `portfolio` 重型抽屉/盲测/TCA 实施路由内懒分包以守死初始 JS `≤ 300 KiB` gzip 与单 chunk `≤ 500 KiB`、17 权威路由暗/亮双主题 `@axe-core/playwright` 0 serious/critical 违规。
4. **单写租约与跨栈契约铁律**：涉及 `contracts/openapi/v1.json`、`pyproject.toml`、`uv.lock`、`pnpm-lock.yaml`、`tach.toml` 与 SQLite 迁移的 PR 均遵循单写租约与 `task check-contract` 全绿门禁。
