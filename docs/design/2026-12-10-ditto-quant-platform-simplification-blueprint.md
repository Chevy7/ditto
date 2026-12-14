# Ditto 个人量化平台四层深度评审与瘦身重塑蓝图

> **日期**：2026-12-10
> **状态**：Accepted（权威决策见 [ADR 0021](../adr/0021-lean-two-tier-data-lake-and-quant-platform-simplification.md)，数据层详设见 [数据层 v2 架构规格](2026-12-10-ditto-data-layer-v2-architecture.md)，前端融合设计见 [Workstation UI/UX v2 蓝图](2026-12-10-ditto-workstation-ui-v2-blueprint.md)，执行规格见 [local-173](../evidence/734-local-handoff/local-tickets/local-173.md)）
> **基线**：`main`（`117a630d4`），项目尚未上线、零历史兼容包袱。

---

## 0. 已确认的 7 项产品与架构定调

| 决策维度 | 已确认方向 | 对架构的直接约束 |
|---|---|---|
| **1. 产品与研究范式** | **纯 Web UI 一体化工作台**（坚持 [PRODUCT.md](../../apps/web/PRODUCT.md)，不建 Notebook/脚本探索流） | 表达式即测即得、回测秒级响应、模板可组合性、数据状态可视化成为一等需求；任何后台门禁卡死都会直接摧毁体验。 |
| **2. 数据层容错与精度红线** | **业界主流研究实用口径**：全链路业务时间 PIT（贯彻并扩展 [ADR 0020](../adr/0020-point-in-time-by-business-time-only.md)）+ 最新覆盖；回测用复权因子/简化除息口径；异常行单标的剔除并打标，不全局 fail-closed | 彻底终结人工查公告 PDF 补证、源码内嵌 221 份 PDF、`.env` 83KB 裁决表与回测内 FIFO 分红税档账本（**手工账户 Manual 仍按真实录入流水精确核算**）。 |
| **3. 存储拓扑与数据源预算** | **极简两层存储 + 坚守 Tushare/FRED 预算**：年分区 Parquet 黄金湖 + 轻量业务 SQLite；打通 FRED ALFRED，fuyao 退回按需抽检/兜底 | 砍掉 4 层重叠存储（~26GB → ~2.5–3.5GB）与 28 个 `canonical` 发布包，收盘更新从 12+ 分钟压到 1–2 分钟。 |
| **4. 资产与研究重心** | **双主线 + 小市值多因子 + 全球宏观**：ETF 轮动/趋势/宏观配置 + A 股中低频多因子（含小市值）+ 全球宏观状态；**执行与复盘依托 PA + ICT + 威科夫 + 聪明钱** | 必须补齐小市值命门（PIT 财务 TTM、完整 `daily_basic`、一字板、真实流动性滑点、ST/退市/北交所过滤）与全球宏观 PIT 接入；复盘必须量化“主观执行 Alpha”。 |
| **5. 回测与防过拟合平衡** | **双速回测 + 瘦身实验治理**：向量化秒级初筛 + 加速写实日频事件终验；砍掉分布式租约与 96 月硬门，留样本外/Walk-Forward、试验计数与 DSR/参数热图 | 10 年全市场初筛从 ~35 分钟压到数秒，写实终验压到十秒级；补齐 `open`/`VWAP` 成交与正确量级冲击成本。 |
| **6. 策略与 PA/ICT 复盘边界** | **Phase 1 纯日/周线 + 聪明钱流 + 量化×主观复盘闭环；Phase 2 按需小范围分钟线支持盘中执行** | 收敛 6 套并行策略抽象与 2 套手工账本；Phase 1 严禁全市场分钟线库，Phase 2 预留仅限自选/持仓/成交标的的按需分钟缓存接口。 |
| **7. 改造与减法尺度** | **分阶段大刀阔斧做减法，不背兼容包袱，追求底层干净完善与面向未来** | 允许大比例删除冗余控制面（目标裁剪数据与实验治理 60–75%），把复杂度集中投资在真正产生 Alpha 与复盘洞见的本质复杂度上。 |

---

## 1. 全局诊断：本质复杂度与偶然复杂度失衡

### 1.1 代码体量基线（2026-12-10 实测）

| 模块 | 源码文件 | 源码 LOC | 测试 LOC | 现状诊断 |
|---|---:|---:|---:|---|
| `packages/application` | 489 | **161,446** | 179,593 | 仅 `processes/experiments/` 就占 116 文件 / 42,103 LOC |
| `packages/data` | 396 | **60,205** | 63,099 | 4 层存储 + 28 发布包 + 44MB 内嵌 PDF + 184 个存储薄封装文件 |
| `packages/analysis` | 92 | **26,321** | 24,980 | 含 1,890 行 SQLite DDL SHA-256 锁死与分布式 Worker 租约调度器 |
| `packages/agent` | 88 | 22,145 | 14,877 | 产品侧已暂停，保持边界隔离即可 |
| `packages/features` | 127 | 21,816 | 21,178 | 122 个内置因子仅 1 个默认可物化，存在多处静默数学 Bug |
| `packages/strategy` | 93 | 17,595 | 19,904 | 6 套并行策略/选股/轮动抽象并存 |
| `packages/execution` | 74 | 13,423 | 23,651 | A 股交易规则写实度高，但存在 2 套重叠手工账本 |
| `packages/backtest` | 60 | **12,280** | 27,649 | 核心撮合/滑点/结算仅 616 LOC，却配了 6.3 万行外部实验治理 |
| `packages/portfolio` + `risk` | 57 | 9,951 | 11,899 | 组合三轨对比与风险分析结构较清晰 |
| `apps/backend` + `apps/web` | 1,187 | **249,931** | — | 216 个 FastAPI 端点 + 17.2 万行 React 前端 |
| **合计** | **2,740+** | **~602,000** | **~400,000+** | **核心量化数学与策略逻辑仅占整体约 10%** |

### 1.2 现状 vs 目标架构总览

```mermaid
flowchart LR
    subgraph Current["现状架构 (~60万行源码, ~26GB 本地数据)"]
        direction TB
        C_Src["Tushare + FRED(ALFRED未接) + fuyao + Sina + 221 PDFs"] --> C_T0["Tier 0: Raw JSON 5.8GB"]
        C_T0 --> C_T1["Tier 1: provider_payloads 7.1GB"]
        C_T1 --> C_T2["Tier 2: metadata.sqlite 9.6GB + Parquet 1.7GB"]
        C_T2 --> C_T3["Tier 3: canonical 28个发布包 4.8GB (重建12min)"]
        C_T3 --> C_F["4套割裂因子引擎 (预物化前置/多处数学Bug)"]
        C_F --> C_S["6套并行策略抽象 + 15步审批门禁"]
        C_S --> C_BT["纯Python逐日回测 (~35min/10年, 仅close成交) + 6.3万行治理"]
        C_BT --> C_REV["2套手工账本 + 纯文本复盘记事本"]
    end

    subgraph Target["目标架构 (~15-20万行精干源码, ~2.5-3.5GB 数据湖)"]
        direction TB
        T_Src["Tushare 主源 + FRED(ALFRED+滞后表) + 中债曲线 + fuyao按需"] --> T_L1["Tier 1: 年分区 Parquet 黄金湖 (~2.5-3.5GB, 双时相PIT)"]
        T_Src --> T_L2["Tier 2: 轻量业务 SQLite (<50MB: 主数据/日历/状态/账本)"]
        T_L1 --> T_F["统一 Polars 内存因子引擎 (Web秒级即测 + 完整预处理/中性化)"]
        T_F --> T_S["单一 5 积木策略模型 (筛选/轮动/多因子/宏观一脉相承, 3态流转)"]
        T_S --> T_V["Track 1: 向量化极速初筛 (10年<3s + 2D参数热图)"]
        T_S --> T_E["Track 2: 写实日频事件引擎 (Open/VWAP/一字板/平方根滑点, 10年<20s)"]
        T_V --> T_AN["轻量防过拟合 (Walk-Forward + 试验计数/DSR + 宏观分段)"]
        T_E --> T_AN
        T_S --> T_EX["Paper 自动跟跑 + 单一手工事件账本"]
        T_EX --> T_PM["量化×PA/ICT/威科夫复盘驾驶舱 (Brinson + 四腿执行Alpha + MAE/MFE + 标签胜率)"]
        T_L2 -. "Phase 4 预留" .-> T_INTRA["按需自选/持仓/成交标的 15m/60m 缓存"]
    end
```

---

## 2. 数据层评审摘要（完整设计与 Schema 见专题规格）

数据层详细架构、中国 10 年期国债收益率调研、双时相 PIT 时钟、18 张黄金湖表 Schema、4 波次调度时间轴、8 类降级手册与性能预算见独立主规格：
👉 [2026-12-10-ditto-data-layer-v2-architecture.md](2026-12-10-ditto-data-layer-v2-architecture.md)

### 全量 49 数据集二次精审摘要

- **纠偏保留并升级的高 ROI 轻量表**：`limit_list_d`（情绪温度计）、`top_list` + `top_inst`（机构/游资聪明钱）、`earnings_forecast` + `earnings_express`（1 月/4 月小市值排雷与 PEAD，改用 `ann_date + 1d`）、`corporate_actions`（拆出结构化数值列 `share_float` 解禁与 `repurchase` 回购）、`cyq_perf`（2018 起筹码分布）、`index_valuation`（ERP 底座）、`margin_trading`（迁出 SQLite 至 Parquet）、`fina_indicator`（精简保留 ~15 个扣非/单季/FCFF 核心列并入 `financial_ttm`）、`fx_daily`/`commodity_daily`（去 Sina 爬虫腿）。
- **坚决删除的低 ROI 存量**：Tier 0/1/3 冗余存储与 28 个 `canonical` 发布包、SQLite 内全部时序与 Blob 表（9.6GB → <50MB）、221 份源码内嵌 PDF（44MB）、6 份手工裁决 JSON、`.env` 83KB 裁决配置、88KB `etf_reference.json`、`etf_limit` 空表、184 个薄存储封装类、`futures_basic`/`futures_daily`（8,979 个全商品合约）、`fund_portfolio`（32,903 只公募滞后持仓）、`top10_holders`/`top10_floatholders`（脏文本榜）、已于 2024-08-19 停更的日频北向明细链路（`hk_hold`/`hsgt_top10`）、以及 `sources/sina/` 匿名爬虫。
- **高价值补漏项**：中国 10 年期国债收益率（中债登/中国货币网或东财免费日频收盘曲线，保留 `yc_cb` 可配置切换）、FRED 6 个全球净流动性与实际利率王牌（`WALCL`/`WTREGEN`/`RRPONTSYD`/`DFII10`/`NFCI`/`ICSA`）、`stk_holdernumber`（股东户数）、`stk_holdertrade`（重要股东增减持）、`moneyflow_ind_ths`（行业资金流）与可选 `moneyflow_dc`（按代理权限实测）、仅 `IF/IC/IM/IH` 4 品种主力贴水率、以及宽基全收益/ETF 后复权基准。

---

## 3. 因子层深度评审与目标设计（`packages/features`）

### 3.1 P0/P1 数学与逻辑缺陷清零清单（Phase 1B 必修）

| 严重度 | 模块位置 | 缺陷详情 | 影响 |
|---|---|---|---|
| **P0** | `ditto_features.factors.volatility` (`vol_ratio`) | `volatility_60` 被覆盖为年化 `* sqrt(252)` 而 `volatility_20` 未年化 | 波动率比因子系统性缩小 15.87 倍 |
| **P0** | `ditto_features.factors.technical` (`rsi_14`/`rsi_6`) | 用 `ts_mean(r)/ts_mean(abs(r))` 代替 `avg_gain/avg_loss` | 均值收益为负时 RSI 变负，连跌时除零产生 `±inf` |
| **P0** | `ditto_features.factors.volatility` (`overnight_vol`) | 计算 `open / close - 1` 而非 `open / prev_close - 1` | 误算为日内波动而非隔夜波动 |
| **P0** | `ditto_features.factors.{quality,growth,fundamental}` | 在日频面板上使用滞后 `4`/`8` | 将 4/8 季度误算为 4/8 个交易日，98% 日期恒为 `0.0` |
| **P0** | `ditto_features.factors.value` | `value_ps`/`value_pcf`/`value_evebitda` 文档称倒数实际算原值 | 与 `bp_ratio`/`ep_ttm` 符号方向完全相反 |
| **P0** | `ditto_features.evaluation.evaluator` (`estimate_avg_turnover`) | 计算跨日市场平均收益差值 `mean(abs(diff(mean_ret)))` | 伪换手率（~0.01），完全不反映分组持仓换手 |
| **P0** | `ditto_features.evaluation.evaluator` (`net_return_after_cost`) | 对已是小数的 `annual_return` 再次除以 `100.0` | 扣费净收益缩小 100 倍 |
| **P0** | `ditto_features.evaluation.metrics.portfolio` | $H > 1$ 重叠持有期收益被按 1 日收益逐日复利并乘 244 | 年化收益与分组净值虚高约 $H$ 倍 |
| **P1** | `ditto_features.evaluation.metrics.{tail_risk,ic_report}` | Polars `kurtosis()` 默认已是超额峰度却又 `- 3.0`；`regime_adjusted_ic` 按 `abs(IC)` 中位数分组 | 尾部风险与市场状态 IC 诊断失真 |
| **P1** | `ditto_features.evaluation.metrics.orthogonalization` | 控制因子 $K \ge 2$ 时序列形状错位与行膨胀 | 多因子正交化不可用 |
| **P1** | `ditto_features.expression` | 滚动算子隐式 `shift(1)` 而延迟算子不 `shift(1)`；`ts_mean(close, 252)` 触顶报错；`ColumnRefNode` 丢弃 `dataset` 前缀；`ts_argmax`/`ts_decay_linear` 走 Python UDF | 隐蔽前视/错位风险与性能断崖 |

### 3.2 目标架构：纯 Web 亚秒级内存因子引擎

1. **统一单一执行引擎、取消探索期物化前置**：合并 Offline Materialization、Backtest `FactorBridge`、Screener `assemble_facts`、ML 特征生成以及独立 `technical_analysis` 为唯一 Polars 内存因子引擎；Web 输入表达式基于内存热宽表 **<1–2 秒**直接返回诊断，物化仅保留为已激活实盘策略的可选夜间缓存。
2. **清理负收益与死代码**：删除 `SQLiteCompileCache` L2（命中后依然全量重编译 `pl.Expr`）、`storage/parquet/factors/`（零消费）、1,912 行只锁哈希不执行的 R3 声明合同、`ConcurrentMaterializer`、`StockFactorRiskEstimator`、`hypothesis.py`。
3. **升级表达式 DSL**：
   - 消除算子隐式 `shift(1)`，由入口统一通过 `QueryClock(D, POST_CLOSE)` 保证仅暴露可见历史；
   - 放宽长度/深度限制（2,000 字符 / 20 层），支持局部变量/公共子表达式复用、`^` 幂运算、保留命名空间前缀（支持 `eq.*`、`fin.*`、`etf.*`、`macro.*` 跨表混算，自动按日期广播宏观、按 `available_date` 做财务 `join_asof`）；
   - 补齐向量化 `ts_argmax`/`ts_argmin`/`ts_decay_linear`、`ts_slope`、`ts_skew`、`ts_zscore`、`cs_winsorize_mad`、`cs_neutralize(x, industry, log_mcap)`、`cs_fill_industry_median`。
4. **内置可交易池掩码 + 预处理流水线**：Web 一键配置剔除 `ST/*ST`、停牌、次新（上市 `< N` 天）、一字涨跌停、板块过滤（含北交所/科创板开关）、最低日均成交额与财报/解禁/减持排雷 → MAD 去极值 → 行业中位数填充 → 申万一级行业 + `log(circ_mv)` OLS 中性化 → 截面 Z-Score/Rank。
5. **A 股实战级因子诊断面板**：保留 Newey-West 修正 t 值与决策日无前视分桶，新增**纯多头 Top 组超额收益与信息比率（vs 沪深 300/中证 500/中证 1000/全收益基准）**、真实分组换手率与扣费净超额曲线、信号秩自相关衰减（Lag 1/5/10/20）、真实市场/宏观 Regime 分段 IC、以及候选因子相关性/冗余矩阵。

---

## 4. 回测与实验层深度评审与目标设计（`packages/backtest` + `packages/analysis`）

### 4.1 现状症结
- 10 年全市场 A 股回测需 ~35 分钟（52 交易日实测 45.2s，每次调仓重算因子 + 每日 `to_dicts()` + 默认 `checkpoint_interval_days=1`）。
- 仅支持 `close` 成交（无 `open`/`VWAP`）；`VolumeShareSlippage` 存在 100× 以上量级错误（5% ADV 仅加 0.005 bps）；未区分一字涨跌停与盘中封板；年化基数用美股 252、胜率用 `gross_pnl`、`cost_drag` 漏算滑点、HTML 报告把换手率倍数拼上 `%`。
- 6.3 万行实验治理代码（分布式 Worker 租约、1,890 行 SQL DDL SHA-256 锁、804 行 23 字段预检交叉哈希、写死 96 个月硬门禁）重仪式轻诊断，`R3_RESEARCH_METRIC_SCHEMA` 声明的 17 个诊断指标几乎全为零产出。

### 4.2 目标双速回测 + 瘦身防过拟合架构

- **Track 1 · 向量化极速初筛引擎（Polars/NumPy，10 年全市场 <3s / ETF <0.5s）**：单次预计算完整 `[date × instrument]` 信号矩阵与目标权重，支持 `next_open`/`next_vwap`/`close` 价格、一字板/停牌掩码、换手费滑估算，直接驱动 Web 交互式因子回测与 **2D 参数高原热图**（5×5 参数网格 5 秒出图）。
- **Track 2 · 加速写实日频事件引擎（10 年全市场 <20s / ETF <2s）**：保留 T+1/T+0、历史费率阶梯、100 股/科创北交所手数规则、涨跌停与停牌处理；改为消费预计算信号矩阵、数组化行访问、默认关闭每日 Checkpoint；补齐 `next_open` / `next_vwap` (`amount/volume`) / `close` 三档成交、一字涨跌停拦截与顺延、校准后的平方根冲击模型（$\text{slippage\_bps} = \text{base\_bps} + Y \cdot \sigma_{20d,\text{bps}} \cdot \sqrt{Q / \text{ADV}_{20d}}$）+ 单日最大 ADV 参与率上限（测小市值资金容量）；移除回测内 FIFO 分红税档账本与 PDF 阻断（改用复权收益或除息日简化现金分红）。
- **绩效统计与 Tearsheet 升级**：统一 A 股 242/244 交易日年化、算术超额 Sharpe、`net_pnl` 成交统计、`cost_drag = fees + slippage`、Top-N 回撤解剖表（峰值/谷底/修复日/水下天数/头号亏损标的）、日历月度收益热力矩阵、滚动 Sharpe/Beta 与资金容量敏感度曲线。
- **实验治理大瘦身（6.3 万行 → ~6–8 千行）**：彻底删除分布式租约调度器、DDL SHA-256 指纹、23 字段预检交叉哈希、6 文件 Holdout 单次消费锁、96 个月硬门禁与重复的 3 套经验文本库；保留并真正接通 4 件个人防过拟合利器：**Walk-Forward（含 Purge/Embargo）**、**自动试验计数 + DSR / CSCV PBO**（复用核心数学，去脆弱前置登记）、**2D 参数邻域稳健性热图**、**宏观/市场状态分段绩效表**。

---

## 5. 策略层收口与“量化 × PA/ICT/威科夫/聪明钱”复盘闭环

### 5.1 单一 5 积木 `StrategySpec` 与极简 3 态治理

将 6 套并行策略/选股/轮动抽象（`StrategySpec` v1、`StrategySpecV2` + 7/8 垫片节点、`SelectionPipeline`、`IndustryRotationService`、`ETFAllocationCommand`、实验候选）统一为单一 5 积木模型：

1. **Universe & Mask**：资产池 + 可交易掩码 + 小市值排雷（Web 选股器直接复用 1+2 阶段并一键无损转策略，彻底消灭 `SelectionPipeline` 与 `HandoffGap`）；
2. **Alpha / Ranking**：多因子表达式打分 / 行业强弱打分 / ETF 动量-波动打分（吸收 `IndustryRotationService` 与 4 个写死模板）；
3. **Regime & Exit Overlay**：全球宏观状态（FRED 净流动性/实际利率/中美利差/ERP）+ 市场宽度 + 移动止损/均线滤网/四月小市值空仓规则；
4. **Allocation & Rebalance**：Top-K 等权 / 波动率倒数 / 风险平价 / **Buffer 阈值换仓**（进前 $K_1$ 买、跌出前 $K_2$ 卖，大幅降小市值与 ETF 换手）+ 日/周/月调仓（吸收 `ETFAllocationCommand`）；
5. **Execution Assumptions**：成交价模式、冲击滑点与费率。

**生命周期与账本收口**：
- 15+ 步多角色审批流压缩为 **`Draft` → `Active`（收盘自动出信号 + Paper 自动按开盘/VWAP 机械跟跑）→ `Archived`**；停止滥用 `strategy_artifact` 存授权与分配记录。
- Manual 全面统一为事件溯源单账本（`account_journal_*`），彻底退役重叠的 `trade_intents` / `execution_fills` 平行栈。

### 5.2 核心产品护城河：量化信号 × PA/ICT/威科夫/聪明钱复盘驾驶舱

1. **自动化组合归因**：Brinson–Fachler 归因（行业配置 + 个股选择 + 交互收益 vs 全收益/ETF 基准）、Top-10 盈亏贡献榜、市值/风格暴露与宏观状态分段收益、实盘激活因子的滚动 IC 衰减健康灯。
2. **Model → Paper → Manual 四腿执行 Alpha 瀑布**：在任意周/月/季复盘区间内，将模型理论收益到手工实盘收益的差额精确拆解为：
   - **执行摩擦**（Paper 机械开盘/VWAP 相对模型的滑点、费率与一字板漏单）；
   - **择时入场/出场 Alpha（Timing Alpha）**：实际 PA/ICT/威科夫成交价 vs 信号次日开盘/VWAP 价；
   - **信号否决 Alpha（Veto Alpha）**：模型发出买入但因结构不佳而放弃的标的后续 N 日真实表现；
   - **主观覆盖与退出 Alpha（Override & Exit Alpha）**：计划外自由交易与提前止盈/延迟止损的净贡献。
3. **日/周 K 线交易回放 + 聪明钱/威科夫副图**：自动标注模型信号日与实际买卖加减仓点、单笔交易 **MAE（最大不利偏移）/ MFE（最大有利偏移）**、主力大单资金流 / ETF 份额净申赎流 / 异常量价与关键 Swing High/Low 区域。
4. **结构化 PA/ICT/威科夫标签胜率统计**：每笔 Manual 成交与周期复盘支持勾选结构与纪律标签（如 `ICT_FVG`、`ICT_LiquiditySweep`、`Wyckoff_Spring`、`Wyckoff_UTAD`、`PA_BOS_Retest`、`违纪_追高`），自动统计笔数、胜率、盈亏比、期望 R 倍数与平均 MAE/MFE。
5. **Phase 4 微观结构与盘中执行闭环**（详设见 [Phase 4 四批次方案](../plans/2026-12-14-local-178-phase4-intraday-microstructure-and-review-plan.md)）：独立 `cache_root/intraday` 按需缓存自选/持仓/成交/计划标的 `5m` 原子层（Polars 无损聚合 `5m/15m/60m`）与已收盘成交日逐笔，叠加纯内存多标实时快照、09:20–09:29 集合竞价/5 档流动性预检与 A 股 T+1 日内 TCA 复盘，通过 `tach.toml` 与日频湖/因子/回测彻底静态隔离。

---

## 6. 前端 UI/UX v2 融合与前后端一体化分期路线

前端改造已于 2026-12-10 正式与本蓝图融合（详设见 [2026-12-10-ditto-workstation-ui-v2-blueprint.md](2026-12-10-ditto-workstation-ui-v2-blueprint.md)）：废除原 `local-058` 的全站新旧双版共存与 ~128K LOC 原型/页面合同剧院，将 39 个碎片业务路由收敛为 **15 个高密度核心路由**（零孤儿页、零滚裁），全面落地 **Graphite G（矿蓝 × 中性灰）** 日夜双主题与四套金融语义色隔离，并作为垂直切片直接随下列五阶段同步交付。

详细规格与分期可认领子票见本地任务跟踪器（[本地任务入口](../evidence/734-local-handoff/README.md)），工程底座、AI Coding Harness、CI/CD 与测试现代化详设见 [2026-12-11-ditto-engineering-devops-blueprint.md](2026-12-11-ditto-engineering-devops-blueprint.md)：

- **总纲规格**：[local-173](../evidence/734-local-handoff/local-tickets/local-173.md)（`ready-for-agent`，已吸收合流原 [local-058](../evidence/734-local-handoff/local-tickets/local-058.md) 与工程底座改造计划）
- **Phase 0（前置工程止血）**（[local-179](../evidence/734-local-handoff/local-tickets/local-179.md)）：清零 Codex Hook 崩溃与策略绕过、#538 双层 CI 主干 7 天盲区、`release.yml` tar Bug、容器 `/bin/sh` 崩溃、本地覆盖率/Patch 90% 门与双栈 Biome Hook 等 14 项 P0/P1 活雷
- **Phase 1A**（[local-174](../evidence/734-local-handoff/local-tickets/local-174.md)）：数据层 v2 地基（两层湖/双时相 PIT/中债/ALFRED/4 波次）+ **前端 Slice 1A**（拆除 128K 原型合同剧院、Graphite G 新壳/常驻二级 Tab/真 `⌘K`/`QueryClock` 健康胶囊、System v2 与 Watchlist 日期闭环 `local-129`）+ 退役幽灵 `turbo.json` 与 `web-prototype`、接入 WCAG 对比度门
- **Phase 1B**（[local-175](../evidence/734-local-handoff/local-tickets/local-175.md)）：PIT 财务单季/TTM、结构化事件表、异常隔离、旧层大清理与因子 P0 数学清零 + **前端 Slice 1B**（Today v2 连续画布与宏观脉冲条、全球宏观 Regime 板、申万行业热力图成交额/流通市值双模与标的排雷胶囊）+ 拆 `conftest`、PIT 并行化、架构零闲置门与 `QueryClock` 属性测试
- **Phase 2**（[local-176](../evidence/734-local-handoff/local-tickets/local-176.md)）：Web 秒级内存因子引擎、双速回测与瘦身防过拟合 + **前端 Slice 2**（2 秒因子 IDE、双速回测 Tearsheet、2D 参数高原热图、12 月 3 日版多运行对比与长期判断、删实验官僚表单与统一 `DittoTable`）+ 16 回测 E2E 下沉 ASGI、双速等价 Oracle 与全量 Schemathesis
- **Phase 3**（[local-177](../evidence/734-local-handoff/local-tickets/local-177.md)）：5 积木统一策略、Paper 自动跟跑、单手工账本与量化×PA/ICT/威科夫归因引擎 + **前端 Slice 3**（选股器零损耗转策略、5 积木 Studio、今日信号与主动否决流、单页三账户与内联标签录单、四腿执行 Alpha 瀑布/Brinson/K 线回放复盘驾驶舱与全站 15 路由 `polish`）+ 账本属性测试、精炼 8–12 条 E2E、`uv_build` 与 4–6 均衡分片
- **Phase 4**（[local-178](../evidence/734-local-handoff/local-tickets/local-178.md) · [细化方案](../plans/2026-12-14-local-178-phase4-intraday-microstructure-and-review-plan.md)）：`eltdx` `5m` 原子按需缓存 + 成交日逐笔 + 纯内存多标实时快照/竞价预检 + A 股 T+1 日内 TCA（`tach.toml` 严格隔离）+ **前端 Slice 4**（`周/日/60m/15m/5m` 下钻、VPOC/VWAP/ORB 叠加、精确成交时刻锚定、自选/持仓多标实时叠加与竞价流动性红绿灯）
- **Phase 5（原生极速跃迁）**（[local-180](../evidence/734-local-handoff/local-tickets/local-180.md)）：TypeScript 7.0 (`tsgo`)、Astral `ty` 1.0 影子切换、`tach`（Rust）模块边界瘦身与容器 `linux/arm64` 多架构支持

同步需在各阶段收尾时刷新 [capability-maturity.md](../architecture/capability-maturity.md)、[DESIGN.md](../../apps/web/DESIGN.md) 与 [PRODUCT.md](../../apps/web/PRODUCT.md)，保持文档基线与实现一致。
