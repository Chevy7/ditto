# local-177 · Phase 3：策略 5 积木 Studio、信号否决、单账本与量化×PA/ICT/威科夫复盘驾驶舱（含全站 15 路由终审）

- 本地 ID：`local-177`
- 状态：开放，等待前置 `local-176` 完成
- 标签：`ready-for-agent`
- 负责人：未认领
- 父票：[local-173](local-173.md)
- 关联：[ADR 0021](../../../adr/0021-lean-two-tier-data-lake-and-quant-platform-simplification.md) · [四层评审与瘦身蓝图](../../../design/2026-12-10-ditto-quant-platform-simplification-blueprint.md) · [Workstation UI/UX v2 蓝图](../../../design/2026-12-10-ditto-workstation-ui-v2-blueprint.md) · [工程底座与 DevOps 蓝图](../../../design/2026-12-11-ditto-engineering-devops-blueprint.md)
- Blocked by：[local-176](local-176.md)
- 创建：2026-12-10 · 更新：2026-12-11
- GitHub 同步：未同步；URL：无

## 目标与范围

收敛策略与账本碎片化，打通“盘后筛选变化与次日计划 → 5 积木策略激活 → 自动 Paper 跟跑 → 今日信号执行/主动否决 → 单一手工实盘账本 → 量化×PA/ICT/威科夫/聪明钱深度复盘驾驶舱”完整全栈闭环，打造 Ditto 核心护城河并完成全站 15 路由的日夜视觉一致性终审。

## 核心交付项

1. **6 套并行策略抽象收敛为单一 5 积木 `StrategySpec`**：
   - 统一 5 积木可组合模型：`Universe & Mask` → `Alpha/Ranking` → `Regime & Exit Overlay`（接入全球宏观与市场宽度、移动止损、四月小市值空仓规则）→ `Allocation & Rebalance`（含等权/波动率倒数/风险平价与 **Buffer 阈值缓冲换仓**）→ `Execution Assumptions`；
   - 吸收退役 `SelectionPipeline`、`IndustryRotationService`（去掉硬编码权重）、`ETFAllocationCommand`、`StrategySpec` v1 与 7/8 垫片节点的旧 `StrategySpecV2`；
   - Web 选股器 `/markets/screener` 直接复用前两积木，支持一键无损转为策略草稿（消灭 `HandoffGap`）。
2. **极简 3 态治理、Paper 自动跟跑与单手工账本**：
   - 15+ 步多角色审批流压缩为 `Draft / Active / Archived` 三态；删除多角色确认短语与滥用 `strategy_artifact` 存储授权/分配记录的逻辑；
   - `Active` 策略每晚 Wave 2 后自动生成次日信号包，Paper 账户支持按 `next_open`/`next_vwap` 自动机械跟跑（保留人工干预覆盖口）；
   - Manual 全面统一至事件溯源单账本（`account_journal_*`，支持交割单导入、精准分红/税费、银证转账与冲正更正），在计划与成交事件扩展可选风控字段 `{ planned_entry, planned_stop, planned_target, risk_1r }` 与 `data/state/attachments/` 本地轻快照相对路径引用（SQLite 严禁存 Blob），彻底退役重叠的 `trade_intents`/`execution_fills` 平行栈。
3. **量化 × PA/ICT/威科夫/聪明钱复盘驾驶舱**：
   - **自动化组合归因**：Brinson–Fachler 归因（行业配置 + 个股选择 + 交互收益 vs 全收益/ETF 基准）、Top-10 盈亏贡献榜、市值/风格暴露与宏观状态分段收益、实盘激活因子的滚动 IC 衰减健康灯；
   - **Model → Paper → Manual 四腿执行 Alpha 瀑布**：任意复盘周期（周/月/季/年）自动拆解为：执行摩擦 + PA/ICT/威科夫择时价差 Alpha（Timing）+ 否决信号事后表现 Alpha（Veto）+ 主观覆盖与提前止盈止损 Alpha（Override & Exit），保证收益恒等式对平；
   - **日/周 K 线交易回放 + 聪明钱/威科夫副图**：自动标注模型信号日与实际买卖加减仓点、单笔交易 MAE（最大不利偏移）/ MFE（最大有利偏移）及占 `1R` 比例、主力大单净流 / ETF 份额流 / 相对强弱线与关键量价/高低点结构标记；
   - **结构化交易标签统计学与月度日历**：每笔 Manual 成交与周期复盘支持勾选预设与自定义标签（`ICT_FVG`、`ICT_LiquiditySweep`、`Wyckoff_Spring`、`Wyckoff_UTAD`、`PA_BOS_Retest`、`违纪_追高` 等），自动统计笔数、胜率、盈亏比、**基于 `risk_1r` 精确分母的期望 R 倍数**与平均 `MAE/MFE`；新增按自然日聚合的月度盈亏与纪律日历接口。
4. **前端切片 3 · 选股转策略 + 5 积木 Studio + 今日信号/`1R` 试算/否决 + 单页三账户 + 复盘驾驶舱 + 全站终审**：
   - **选股器 v2（`/markets/screener`）**：直接复刻 5 积木前两块，落地每日收盘自动固定筛选的**新增/退出变化清单**（多筛选按标的一行聚合、行内近 10 日缩略图与命中值/阈值、`J/K` 分屏快查）、**一键无损“转为策略草稿”**、以及**“记入次日计划”**（支持纯观察或显式选账户、手写或一键沿用筛选条件、保存后严格回到原行/原排序/原滚动与展开态）；
   - **5 积木 Strategy Studio（`/research/strategies` + `/$id`）**：5 段清晰可视化积木编辑 + 自动高亮相对父版差异 + 3 态胶囊 + 内置“3 秒快测 / 20 秒终验 / 一键激活并开启 Paper 自动跟跑”；删除旧双轨编辑器、多角色短语审批弹窗与 `/research/strategies/$id` 冗余中间页；
   - **今日信号与统一三账户（`/portfolio/signals` + `/portfolio/accounts`）**：`/portfolio/signals` 展示激活策略目标 vs 持仓差异、一字板/解禁排雷，内嵌**事前 `1R` 仓位与风险计算器**（按总资金、单笔风险 %、入场价与结构止损价自动按 100/200 股取整算股数与买入后行业集中度），提供一键“记入实盘成交”（自动带入 `1R` 参数）或**“放弃信号并选 PA/ICT/威科夫否决理由”**；`/portfolio/accounts` 页首无刷新切换 `Model / Paper / Manual`（统一账户专色：矿蓝/灰紫/暖琥珀），Manual 录入改用代码/中文名联想（彻底消灭数字 ID）+ 内联 `1R` 止损目标与 PA/ICT/威科夫结构/纪律标签芯片 + 1–3 张本地轻快照图片与 Markdown 笔记附件 + 冲正前后现金对比；彻底删除 `/portfolio/transactions`、旧 `FillLedgerList`/`OrdersPage`、假 Mock 工作区 `portfolio-workspace`/`risk-workspace` 及 1,434 行冗余手写 `runtime-validation.ts`；
   - **深度复盘驾驶舱（`/portfolio/review`）与 K 线图层（`/instruments/$id`）**：整合 12 月 3 日 Weekly Review B（左栏带符号资金恒等式 `期初 + 净入金 + 扣费后损益 = 期末`、点分项直达账本）+ 右栏**交互式四腿执行 Alpha 瀑布桥图**（点击柱子联动筛选对应成交）+ **Brinson 归因与 Top-10 贡献** + **精确 `1R` 分母的 PA/ICT/威科夫标签胜率期望矩阵** + **月度盈亏与纪律日历热力格**（点击日期展开当日成交/计划/笔记）+ 偏差优先的计划/附注对照 + 原位滑出 **Chart Cockpit K 线交易回放与 `[`/`]` 逐根推演（Bar Replay）**（模型信号日、买卖箭头、MAE/MFE 价位带、ICT FVG 价区 Primitive、Swing H/L、相对成交量与主力大单/ETF 份额流副图）+ **一键导出带 PIT 口径的高清 PNG / Markdown 复盘备忘录 / CSV**；
   - **风险中心（`/portfolio/risk`）与全站终审**：落地集中度/行业/市值暴露与实盘激活因子滚动 IC 衰减健康灯；对全部 15 核心路由执行一次完整的 `impeccable audit` + `polish` 日夜跨页一致性终审，同步更新 `docs/architecture/capability-maturity.md`、`CONTEXT.md`、`apps/web/DESIGN.md` 与 `apps/web/PRODUCT.md`。
5. **工程底座同频切片 3 · 账本属性测试、精炼 E2E 金字塔、`uv_build` 与均衡分片收口**：
   - 新增基于 `Hypothesis` 的 **Manual/Paper 事件溯源账本现金/持仓守恒、负余额拒绝与冲正重放幂等性属性测试**；
   - 围绕 15 核心路由将 `tests/system/` 精炼收口为 **8–12 条高杠杆全栈 Playwright 旅程**（100% 覆盖 `@axe-core/playwright` 无障碍审计，macOS 深度层加跑 WebKit 烟测，全量 `task test-system` 耗时压至 **<2 分钟**）；随单组件迁移移除 334 KiB `recharts` 依赖；
   - 将 13 个 Python workspace 包的构建后端由 `setuptools/wheel` 统一迁移至 Astral 原生 Rust 构建后端 **`uv_build`**，并统一 `requires-python = ">=3.13,<3.14"`；
   - 依据全栈瘦身后的真实测试体量将 CI 后端分片重校为 **4–6 个均衡分片**（PR 快速门 p50 **≤3–4 分钟**），建立周度自动刷新 `tooling/quality/shard_durations.json` 的机制，并清理 `scripts/acceptance/` 与 `scripts/evidence/` 中已无消费的历史旧层脚本。

## 验收与测试边界

- **接缝 2（FastAPI 公共契约 + `task check-contract`）**：
  - 选股器转策略零损耗、策略 3 态流转、Buffer 换仓降低换手边界、Paper 自动跟跑生成确定性模拟成交、单手工账本冲正重建恒等；
  - 事前 `1R` 仓位试算按主板 100 股/科创 200 股精确取整、附件路径安全隔离且 SQLite 零 Blob 写入；
  - Brinson 三项之和严格等于超额收益、四腿执行 Alpha 瀑布之和严格等于 Manual 相对 Model 收益差、MAE/MFE 与基于 `risk_1r` 的期望 R 倍数通过手算样本精确对账。
- **接缝 3（Playwright `task test-system` + Impeccable 全站终审）**：完整走通纯 Web 端到端闭环（多筛选变化清单 `J/K` 分屏快查并写计划原行返回 → 一键转 5 积木策略并激活 → 今日信号用 `1R` 试算执行一条、主动否决一条 → Manual 代码联想录单、打 PA/ICT/威科夫标签并挂盘面快照 → 复盘页核对 `240k + 10k - 2k = 248k` 资金恒等式、四腿执行 Alpha 瀑布、Brinson、月度盈亏日历、K 线买卖点/MAE·MFE/FVG 回放与 `[`/`]` 推演、精确 R 倍数标签表及 Markdown/PNG 导出）；15 核心路由全数通过日夜 WCAG AA、键盘回程与 60Hz 验收。
- **接缝 4（架构门）**：`task arch-check` / `task verify-push` 全绿，验证旧并行抽象、旧手工栈、假 Mock 与废弃路由已无残留调用方。
