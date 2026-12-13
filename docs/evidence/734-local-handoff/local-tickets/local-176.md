# local-176 · Phase 2：秒级内存因子 IDE、双速回测/2D 热图、12-03 多运行对比与实验治理大瘦身

- 本地 ID：`local-176`
- 状态：开放，等待前置 `local-175` 完成
- 标签：`ready-for-agent`
- 负责人：未认领
- 父票：[local-173](local-173.md)
- 关联：[ADR 0021](../../../adr/0021-lean-two-tier-data-lake-and-quant-platform-simplification.md) · [四层评审与瘦身蓝图](../../../design/2026-12-10-ditto-quant-platform-simplification-blueprint.md) · [Workstation UI/UX v2 蓝图](../../../design/2026-12-10-ditto-workstation-ui-v2-blueprint.md) · [工程底座与 DevOps 蓝图](../../../design/2026-12-11-ditto-engineering-devops-blueprint.md) · [ADR 0009](../../../adr/0009-impact-model-governance.md)
- Blocked by：[local-175](local-175.md)
- 创建：2026-12-10 · 更新：2026-12-13
- GitHub 同步：未同步；URL：无

## 目标与范围

彻底释放纯 Web UI 的研究迭代速度与小市值/ETF 实盘逼真度：建成亚秒/2 秒级内存因子引擎与“向量化极速初筛 + 加速写实事件终验”双速回测引擎，将 6.3 万行机构级实验治理瘦身为高信噪比个人防过拟合工具集；**同步交付前端切片 2**：重构 Factor Lab IDE、双速回测 Tearsheet、2D 参数高原热图与 12 月 3 日定案的多运行区间/固定日对比台，统一全站表格为 `DittoTable`，并彻底拆除实验/审查/Holdout 等冗余研究路由。

## 核心交付项

1. **统一单一 Polars 内存因子引擎与升级 DSL（`features` 平面）**：
   - 合并离线物化、回测因子桥、选股组装、ML 特征与独立技术分析为单一执行引擎；取消探索期落盘物化前置（保留已激活策略可选夜间缓存）；删除负收益 `SQLiteCompileCache` L2、`storage/parquet/factors/` 死代码与只锁哈希不执行的 R3 声明合同；
   - 统一表达式时间语义（移除算子隐式不对称 `shift(1)`，统一由入口 `QueryClock` 保证可见边界）；放宽表达式长度/深度上限，保留命名空间前缀以支持 `eq.*`、`fin.*`、`etf.*`、`macro.*` 跨表混算；向量化替换 Python UDF 算子，补齐 `ts_slope`、`ts_skew`、`ts_zscore`、`cs_winsorize_mad`、`cs_neutralize`、`cs_fill_industry_median`；
   - 原生落地可视化**可交易池掩码 + 预处理流水线**（ST/停牌/次新/一字涨跌停/板块开关/最低日均成交额/财报与解禁减持排雷 → MAD 去极值 → 行业中位数填充 → 申万一级行业 + `log(circ_mv)` OLS 中性化 → 标准化）；
   - 升级 Web 因子诊断面板：补齐 **A 股纯多头 Top 组超额收益（vs 全收益/ETF 基准）**、真实分组换手、扣费净超额曲线、信号秩自相关衰减、真实市场/宏观 Regime 分段 IC、ETF 专属因子（斜率 $R^2$ 动量/折溢价/份额流加速度）以及多因子相关性矩阵。
2. **Track 1 · 向量化极速初筛引擎**：
   - 基于进程内存热宽表一次性预计算全历史信号矩阵，在 Polars/NumPy 中实现 10 年全市场 **<3 秒**（ETF **<0.5 秒**）初筛回测，支持 `next_open`/`next_vwap`/`close` 价格、一字板/停牌掩码、费滑估算；
   - 上线 **2D 参数邻域稳健性热图**（5×5 参数网格 5 秒内产出，直观判别参数高原 vs 孤峰）。
3. **Track 2 · 加速写实日频事件引擎与 Tearsheet 升级**：
   - 保留 T+1/T+0、历史费率阶梯、手数规则、停牌与涨跌停微结构；改造为直接消费预计算信号矩阵、数组化行访问、交互模式默认关闭每日 Checkpoint（10 年全市场 **<20 秒**、ETF **<2 秒**）；
   - 补齐 `next_open` 与 `next_vwap`（`amount/volume`）成交模式、一字涨跌停拦截与顺延；
   - 修订 `VolumeShareSlippage` 为校准后的平方根市场冲击模型（$\text{base\_bps} + Y \cdot \sigma_{20d,\text{bps}} \cdot \sqrt{Q / \text{ADV}_{20d}}$）+ 单日最大 ADV 参与率上限（测小市值容量天花板）并开放给实验层；
   - 移除回测内 FIFO 分红税档账本与 PDF 阻断（改用复权收益或简化除息现金）；
   - 升级绩效统计：A 股年化交易日数（242/244）、算术超额 Sharpe、`net_pnl` 成交统计、`cost_drag` 计入滑点、修正换手率 `%` 显示缺陷、新增 Top-N 回撤解剖表、日历月度收益矩阵、滚动指标与资金容量曲线。
4. **实验治理大瘦身（6.3 万行 → ~6–8 千行）**：
   - 删除分布式 SQLite Worker 租约调度器、1,890 行 DDL SHA-256 指纹锁、23 字段预检交叉哈希、6 文件 Holdout 单次消费锁、写死 96 个月的硬门禁与重复文本记忆库；
   - 保留并接通 4 件防过拟合利器：灵活窗口 Walk-Forward（Purge/Embargo）、自动试验计数 + DSR/CSCV PBO 风险灯、2D 参数稳健性热图、宏观/市场状态分段绩效表。
5. **前端切片 2 · Factor Lab IDE + 双速回测与 12-03 多运行对比 + 表格统一与研究路由大清理**：
   - **Factor Lab v2（`/research/factors`）**：零物化 <2s DSL 编辑器（跨表自动补全 + `⌘Enter` 即测 + **左侧可折叠字段字典/算子速查栏点击插入与行内语法报错定位**）、可视化可交易池掩码与 MAD/行业中位数/OLS 中性化开关、A 股纯多头超额收益 + Q1–Q5 单调性条、IC/滚动 IR + 多期秩衰减（点击持有期联动分位图）、真实换手率与扣费净超额、**独立统计发散色阶（蓝-灰-琥珀，0 落中性、缺失斜线，绝不随行情红绿翻转）宏观 Regime IC**、相关性矩阵、**最近 20 次会话草稿历史（Scratchpad 对比与回退）**、**今日截面 Top 20 / Bottom 20 实票透视与行业/市值偏离条（支持 `J/K` 分屏快查）**、**轻量多因子合成器（等权/ICIR/顺序正交化 + Drop-One 边际贡献 → 一键送入 5 积木策略 Block 2）**；彻底删除 `Snapshot ID` / `Registry Hash` 手填区；
   - **双速回测与对比台（`/research/backtests` + `/$id`）**：将现行 5 层顶部横幅压缩为单行口径摘要条（75%+ 首屏空间还给主图）；支持 Track 1/Track 2 切换、**10–20s 长任务真实阶段进度条 + `AbortController` 可取消按钮**、**冷启动 3 套内置经典配方**（`ETF 斜率R²动量轮动`、`小市值多因子+解禁排雷`、`全球宏观 ERP+净流动性择时`）、**2D 参数高原热图 Tab**（点击单元格右侧联动曲线与指标）、50万/500万/2000万资金容量曲线、Top-N 回撤解剖表、日历月度收益矩阵与 Walk-Forward/DSR/CSCV PBO 提示灯；**完整落地 12 月 3 日定案的多运行对比**（Chart Cockpit 升级实/虚线型与端点直标、显式选区统计按 `变体 − 基线` 百分点、悬停预览 ≠ 点击/回车固定日、图下按证券并排展开差异优先的逐笔成交与费用、主动保存研究判断持久化所选区间与运行范围并支持 Today 一键续做）；
   - **清理与表格收口**：统一全站 42 张散乱手写 `<table>` 为单一语义组件 **`DittoTable`**；删除 `/research` 空门户、`/research/experiments/*`（27 字段 7-JSON 表单）、`/research/reviews/*`、`/research/cases/*`、`/research/universes`（改为资产池抽屉）、`/research/agent`、`/research/node-descriptors`、`HoldoutEvaluationPanel` 及 `alpha-explorer`/`regime-page` 死代码。
6. **工程底座同频切片 2 · 回测 E2E 下沉、双速等价 Oracle 与全量契约模糊校验**：
   - 将 `tests/system/` 中 16 个纯后端回测会计口径变体（创业板/科创板/退市/分红/派息/费率/份额折算等）下沉为亚秒级 FastAPI ASGI 集成测试，消除系统层倒金字塔并退役 905 秒级巨型实验单测文件；
   - 新增基于 `Hypothesis` 的 **Track 1（Polars 向量化）vs Track 2（事件驱动）零摩擦同口径数值等价 Oracle 属性测试**；
   - 将 `task contract-conformance` 中的 Schemathesis 覆盖率从 3/215 (1.4%) 扩展至全量只读 GET 与 422 校验路由（基于轻量隔离夹具 ASGI app），并将 `test_validation_error_compatibility.py` 正式纳入 `task contract-conformance`。

## 验收与测试边界

- **接缝 2（FastAPI 公共契约 + `task pit`）**：
  - 向量化初筛 vs 事件回测在零摩擦同口径下逐日收益对账一致；
  - `next_open`/`next_vwap`、一字板拒单顺延、平方根冲击随资金规模单调递增与 ADV 上限拦截全部有边界断言；
  - 任意跨 `eq`/`fin`/`etf`/`macro` 表达式通过未来哨兵防前视测试；多因子合成（等权/ICIR/正交）与 Drop-One 归因通过手算基准验证；研究判断创建与读回完整持久化所选区间。
- **接缝 3（Playwright `task test-system` + Impeccable 复核）**：验证因子 IDE 字段字典插入、草稿历史回退、截面 Top/Bottom 20 分屏联动、多因子合成推送、统计热图切换红绿不翻色、2D 参数热图点击联动、Track 2 可取消进度条、3 套冷启动内置配方，以及“Today 一键续做 → 对比区间 `−0.2142 pp` → 固定日费用差 `+5.00 元` → 图下展开逐笔并保持焦点 → 保存研究判断隔日重开”完整 PC 旅程。
- **接缝 4（架构门 + 隔离真源性能实测）**：`task arch-check` / `task check-contract` / `task verify-push` 全绿；10 年真源实测满足 Web 因子评估 `<2s`、向量化快测 `<3s`、5×5 参数热图 `<5s`、写实事件终验 `<20s`。

## Batch 2A 交付与验收证据（2026-12-12）

- **分支**：`codex/local-176-batch-2a-factor-dual-speed-engine`（基于 `main@d962559e7`）
- **已完成工作流（A1–A5）**：
  - **A1 统一内存因子引擎与 DSL v2**：`ditto_application.factor_engine.*`（`schema_dictionary`、`panel_loader`、`pipeline`、`combiner`、`presets`）、DSL v2 `^` 幂与局部绑定及 7 个零 UDF Polars 算子、6 个 ETF/资金流专属因子、融合 Polars A 股纯多头实用诊断 + Drop-One 边际归因，清理 `SQLiteCompileCache` L2 与 `storage/parquet/factors/` 死代码。
  - **A2 Track 1 向量化初筛与 2D 参数热图**：`ditto_backtest.vectorized.{models,engine,sweep}`（ISO 周历对齐、`signal_lag` 对齐 Track 2 `execution_delay`、可选 `lot_size`、`active_rows` 稀疏重排与 2D 网格扫描）。
  - **A3 Track 2 写实事件加速、市场冲击与 Tearsheet**：`checkpoint_interval_days=0`（保留协作取消末日恢复点）、列式快照、O(1) `OrderBook._pending` 索引与阶段进度回调；`ImpactModel.SQUARE_ROOT`、`next_open`/`next_vwap`、一字涨跌停拦截、单日 ADV 上限、可选简化除权除息（不触碰 `Manual` 真实账本）；5 项统计口径修正（`TRADING_DAYS_PER_YEAR=244`、算术超额 Sharpe、`net_pnl`、含滑点 `cost_drag` + `total_slippage`、`turnover_ratio_x`）及 5 项 Tearsheet 分析。
  - **A4 防过拟合工具链、研究判断区间契约与 10 条 API 路由**：`ditto_analysis.validation.{walk_forward,deflated_sharpe,cscv_pbo}`、Tier 2 SQLite `strategy_trial_counter`、`ResearchJudgment` 区间/固定日持久化、`ValidationToolsPort` + `AnalysisValidationAdapter` 六边形解耦、10 条 Factor Lab / Dual-Speed Backtest 路由 + `trades?trade_date=...`，100% 向后兼容 `contracts/openapi/v1.json` 与 Web 类型重生、R3 API Surface 盘点同步。
  - **A5 Hypothesis 双速数值等价 Oracle、6 大回测不变量与性能基线**：`test_dual_speed_oracle_hypothesis.py`（`close`/`next_open`/`next_vwap` × `daily`/`weekly`/`monthly` 零摩擦逐日 NAV 与收益偏差 `<= 1e-8`）、`test_backtest_invariants_hypothesis.py`（资金守恒、T+1/T+0、成本单调性、ADV/手数硬上限、停牌/一字板拒单、除权无跳变）。
- **已验证质量门（全绿，含三轴审查修复与全部回归单测）**：
  - `task check`（含 `toolchain-check`、`lint`、`fmt-check` 2,984 文件、`type-all` `src`/`tests` 0 错误、`arch-check` 40/40 契约 + smell check、`check-web` 261 文件 2,123 用例、`check-contract` OpenAPI v1 零破坏、`harness-check` 356+2 用例、`test-fast` **16,096 passed**）
  - `task pit`（**688 parallel + 22 serial = 710 passed**，含跨表 `eq.*`/`fin.*`/`etf.*`/`macro.*`、QDII ETF NAV、历史行业区间与因果 Regime 未来哨兵测试）
- **三轴代码与对抗正确性审查闭环**：
  - 完成 Standards + Spec + Adversarial Correctness 三轴独立评审，修复全部 14 项 `error` 与 10 项 `warning`（涵盖 Track 1 `adj_open`/`adj_vwap` 复权口径一致、QDII ETF `nav_available_date` 历史掩码、历史行业区间保留、诊断因果 Regime 与分期基准超额、Rank IC 有效交集对齐、CSCV PBO 严格互斥分桶、Track 2 简化除权 `AdjType.HFQ`、部分卖出整手/科创 200 股规则、实际成交量滑点重算、一字板/开盘微观结构无当日泄漏、Walk-Forward 重叠 OOS 去重、2D 参数扫描配置轴全覆盖、Tearsheet JSON 序列化与分项滑点落盘、单调进度条及 `LetBlockNode` 组合草稿提升）并补齐全部回归测试。
- **10 年合成全量性能实测**：
  - 因子评估（10y × 1,000 股，244 万行）：**0.463s**；10y × 3,800 股（927 万行）：**1.885s**（目标 `< 2.0s`）
  - Track 1 向量化（10y × 100 ETF）：**0.046s**（目标 `< 0.5s`）；全市场 10y × 5,000 股：**0.198s**（目标 `< 3.0s`）
  - Track 1 5×5 参数热图（10y × 100 ETF）：**0.887s**；全市场 10y × 5,000 股：**2.634s**（目标 `< 5.0s`）
  - Track 2 写实事件终验（10y × 100 ETF，4,826 笔成交 + 完整 Tearsheet）：**1.434s**（目标 `< 2.0s`）；多股周调 10y × 500 股：**5.766s**；10y × 2,000 股：**15.721s**（目标 `< 20.0s`）

## Batch 2B 交付与验收证据（2026-12-13）

- **分支**：`codex/local-176-batch-2b-factor-lab-backtest-compare-ui`（基于 `main@d5a5d14ec`，提交 `4f5a3e493` + 三轴审查修复提交 `f0625f9ec`）
- **已完成工作流（B1–B4）**：
  - **B1 图表引擎、长任务、Today 续做与语义数据可视化底座**：升级 `ChartCockpit`（支持实/虚/点线型、双坐标轴各自 `priceToCoordinate` 右端直标、主图/副图时间轴并集读数、图表重建自动恢复 `selectedRange`/`pinnedTime`）；新增 `pollLongTask` 协作取消与阶段进度条（`apps/web/src/api/long-task.ts`）；补齐 Today 续做卡（`recent-research` 持久化与 `?compareTab=1` 独立标签页隔离）；落地 `StatHeatmapGrid`（蓝-灰-琥珀独立统计发散色阶，绝不随红绿设置翻转）、`MonthlyReturnMatrix`、`DrawdownAnatomyTable` 与 `FactorMonotonicityStrip`。
  - **B2 Factor Lab v2 内存因子 IDE（`/research/factors`）**：零物化 <2s DSL 编辑器（语法高亮、左侧可折叠字段/算子字典点击插入、`⌘Enter` 运行与 `expression:L:C` 报错定位）、可视化可交易池掩码与 MAD/行业中位数/OLS 中性化条、2×2 诊断象限（纯多头超额 + Q1–Q5 单调性条、IC/滚动 IR + 多期秩衰减联动、独立统计发散色阶宏观 Regime IC 与扣费净超额、相关性矩阵与多因子合成器 + Drop-One 归因 → 一键送入 Strategy Block 2 草稿）、今日截面 Top 20 / Bottom 20 实票与行业/市值偏离条（支持 `J/K` 快查）、20 条会话草稿 Scratchpad 历史对比回退、资产池（PIT `useUniverseMembers` 严格 fail-closed）/目录抽屉（彻底移除手填 `Snapshot ID` / `Registry Hash`）。
  - **B3 双速回测（Track 1 / Track 2）、2D 参数热图与 12-03 多运行对比台（`/research/backtests` + `/$id`）**：单行口径摘要条释放 75%+ 首屏主图；Track 1 向量化初筛 / Track 2 写实事件切换与阶段进度条 + 取消按钮；3 套冷启动内置配方；2D 参数高原热图点击联动右侧净值/指标 + 按需 Walk-Forward OOS 与 50 万–2,000 万资金容量曲线；单运行 Tearsheet 补齐 DSR/CSCV PBO 风险灯（统一 `--color-risk-*` 令牌）、Top-N 回撤解剖表与月度收益矩阵；完整落地 `local-058` 12-03 多运行对比（显式选区 `变体 − 基线` pp 统计、悬停 ≠ 点击/回车固定日、分页读取固定日逐笔成交与按证券差异优先并排对比、研究判断默认绑定基线+当前变体并持久化区间/固定日）。
  - **B4 冗余研究路由拆除与全站表格统一 `DittoTable`**：删除 `/research` 空门户、`/research/experiments/*`、`/research/reviews/*`、`/research/cases/*`、`/research/universes`、`/research/agent`、`/research/node-descriptors`、`HoldoutEvaluationPanel` 及 `alpha-explorer`/`regime-page` 死代码（活动路由收口为 22 条）；统一全站活动手写表格为单一语义组件 `DittoTable`（新增类型安全 `sortKey` 与受控焦点游标）。
- **已验证质量门（全绿，含三轴审查修复）**：
  - `task web-static`（Biome lint/format 0 错误、`tsc -b` 0 错误、`dependency-cruiser` 0 违规、`frontend_gates.mjs` PASS、`audit:routes` 22 路由 PASS）
  - `task web-coverage`（**232 test files, 1,905 passed**，Vitest 4 项阈值全绿）
  - CI Patch 覆盖率门禁（`tooling.quality.coverage_gate --base main`）：**PASS web-patch: 92.87% (1968/2119) >= 90.00%**
  - `task web-build`（initial JS gzip `166.31/300 KiB`、initial CSS `24.37/120 KiB`、largest chunk `375.47/500 KiB`、32 dynamic entries）
  - `impeccable detect --json --changed`：**`[]`**（0 项视觉/反模式违规）
  - `task test-system`（全量 Playwright E2E）：**33/33 lanes passed in 314.0s (0 failed)**
- **三轴代码与对抗正确性审查闭环（提交 `f0625f9ec`）**：
  - 修复 Spec / Standards / Adversarial Correctness 全部 11 项 `error` 及关键 `warning`：Factor Lab 资产池成员 PIT 动态加载（fail-closed，严禁空成员静默退化全市场）、`QueryClock` 闰年安全起止日期双端夹紧、DSL `expression:L:C` 解析与高亮、按资产类别过滤预设、取消与陈旧响应防护、多因子合成器 chip 反选缺陷、2D 热图 `sharpe_grid[y][x]` 轴向对齐与逗号解析防空值变 `0`、按需 Walk-Forward/资金容量曲线接入、`pollLongTask` 中途取消守卫、`fetchBacktestTradesByDate` 自动分页、`ChartCockpit` 双轴独立坐标投影与重建状态保持、`DittoTable` 空选中键键盘 `Tab` 可达性、`StatHeatmapGrid` 缩网格聚焦钳制、多运行对齐起点与区间错配拒算、对比加载失败错误重试及 `?compareTab=1` 独立标签页同步隔离。
- **Batch 2C 交接说明**：
  - `strategy-governance-detail-page.tsx` 当前仍消费 `useReviewPacket`（`GET /api/v1/research/experiments/{id}/review-packet`），Strategy Studio 仍消费 `node-descriptors.ts`，故 Batch 2B 保留这两条底层读接口以保证现有策略治理与 Studio 页面不中断，留待 Batch 2C 同步退役后端旧实验治理与路由时一并收口。

## Batch 2C 交付与验收证据（2026-12-13）

- **分支**：`codex/local-176-batch-2c-governance-demolition-and-testing`（基于 `main@346e793eb`，PR `#36`）
- **已完成工作流（C1–C2）**：
  - **C1 后端 6.3 万行实验治理与 `agent` 全栈大拆除 + 白名单零闲置收口**：
    - 完整移除 `packages/agent/`、`apps/backend` 29 份 agent 路由/CLI/注册/脚本与 `packages/application` agent 命令/流程及 7 份零消费 Agent 证据查询门面（`{account_event,market_context,portfolio_comparison,technical_analysis,selection}_evidence*`）；同步从 `pyproject.toml`（13→12 包）、`apps/backend/pyproject.toml`（移除 `ditto-agent`/`openai`/`openai-agents`/`mcp`）、`packages/application/pyproject.toml`（移除无剩余消费者的 `lightgbm`，仅原 `processes/experiments/model_candidates.py` 消费）、`uv.lock`、`pyright.tests.json`（19→18 测试根）、`.importlinter`（40→34 契约）、`tooling/agent_harness/validate.py`、`tooling/quality/shadow/{tach,ty}.shadow.toml`、`.knowledge-policy.toml`（移除已无消费者的 `research-schema-v1.sql`）与架构文档（`AGENTS.md`、`docs/architecture/{README,agent-context-pack,boundaries-and-abstraction-standards,capability-maturity,public-api}.md`、`packages/analysis/AGENTS.md`）收口。
    - 拆除 `packages/analysis` 旧实验/战役/案例/经验模块及 6 个无消费 `Experiment*`/`ResearchCaseIntegrityError` 错误类（保留 `validation/` Walk-Forward/DSR/PBO 与 `research/{judgments,plans,reviews}`）、`packages/application` 116 份实验治理流程/验证协议/R3 构建器/孤儿 `ExperimentIdResolver` 与 `apps/backend` `r3_*` 注册与实验 CLI；退役 ~422 份废弃实验与 agent 测试（含 905s `test_planning_process_unit.py`），并将 `tooling/quality/shard_durations.json` 由 1,176 修剪至 754 条目（0 悬空）。
    - 前端解耦 `strategy-governance-detail-page.tsx`（同步校验 `specHash` 替代 `useReviewPacket`）与 `node-descriptors.ts`（内置静态节点描述清单），删除 4 份死研究 API/hook/fixture；删除 47 条废弃 OpenAPI 操作（46 条清单路由：`agent_routes`、`research_{experiment,selection,candidate,review}_routes`、`research-cases`、`node-descriptors`、`factors/{id}/diagnostics`，加 1 条强依赖已删 `processes/experiments/regime_diagnostics_reader.py` 且前端已在 2B 拆除的 `GET /api/v1/market/regime`；保留 `/api/v1/portfolio/reviews`），在 `contracts/openapi/approved-breaks.yaml` 精确登记 47 项 `(id, fingerprint)`，重生成 `contracts/openapi/v1.json`（166 路径 / 183 操作）及 `apps/web/src/api/generated/*`；`scripts/architecture/check_architecture_smells.py` 清理 -1,146 行过时白名单至零闲置。
  - **C2a 14 份回测系统 E2E 下沉为无浏览器 ASGI 集成测试**：
    - 在 `apps/backend/tests/integration/backtest/` 新增 6 份无浏览器 ASGI 集成测试模块（`_harness.py` + `boards` / `historical_request_and_fees` / `corporate_actions` / `lifecycle_and_factors` / `decade_and_nav`，共 17 用例，含 ADR 0021 `simplified_corporate_actions=True` HFQ 总收益连续性验证与容器清理回归；`test_financial_factors_pit_*` 已标注 `@pytest.mark.pit` 纳入 `task pit`；13 年双策略容量回测 `test_decade_*` 标注 `@pytest.mark.capacity` 承接 `Deep CI/backend-capacity` 慢车道，`historical_fees` 标注 `@pytest.mark.slow` 满足 5s 集成预算），将共享 `lake_v2_seed.py` / `retained_payload.py` 迁入 `apps/backend/tests/fixtures/`；删除 17 份废弃/下沉 Playwright 规格（14 份 `backtest-*.spec.ts` + `research-governance.spec.ts` + `agent-approval.spec.ts` + `published-history.ts`）及 16 份孤儿夹具 app；同步清理 `portfolio-agent.spec.ts`、`cohort.spec.ts`、`factor-charts.spec.ts`（消除 `Escape` 关闭弹窗动画竞争）与 `tooling/dev/system_tests.py`（`FIXTURE_LANES` 32→16）。
  - **C2b Schemathesis 全量 OpenAPI 模糊契约门与 10 项实盘缺陷修复**：
    - 新增 `apps/backend/tests/contract/_seeded_app.py` 隔离只读种子夹具（独立 `tmp_path` Tier 1 Parquet + Tier 2 SQLite，禁用外网与 keyring，零 SQLite 副作用断言置于夹具 teardown 消除用例顺序依赖），扩展 `apps/backend/tests/contract/test_openapi_conformance.py` 覆盖 **100% 只读 `GET`（113/113）** + 26 项已种实体 `200 OK` Schema 校验 + **全部 63 条写请求体 `POST`/`PUT` 非对象载荷及基于 OpenAPI 属性 Schema 的对象字段级非法入参 `422`** + **全部 70 条 `POST`/`PUT`/`DELETE` 非法契约头 `422`**。
    - 本地模糊测试、ADR 0021 回归与 Linux/macOS CI 模糊探测共实盘捕获并修复 **10 处生产缺陷**：
      1–3. 抽取共享 `ditto_platform.foundation.storage.sqlite_client.is_sqlite_int64`，全覆盖 `StateControlStore`（`get_instrument`/`list_instruments` 全界 limit+offset/`list_instrument_dq_anomalies`/`get_ts_codes_by_ids`）、`strategy_spec_store`/`strategy_governance_store` 与 `SQLiteDerivedCatalogReader` 全部 8 个版本读方法的 SQLite int64 `OverflowError`；
      4–5. `CatalogQueryFacade` 与 `MacroQueryFacade` 严格校验 `YYYY-MM-DD`（禁止 `[:10]` 静默截断、禁止在空目录/无水位早退前跳过校验、`MacroQueryFacade` 显式拒绝 `datetime` 防 `QueryClock.post_close` `TypeError`）；
      6–7. `apps/backend/src/ditto_apps/models/_date_helpers.py` `parse_date` 拒绝非字符串对象与 `datetime` 时改抛 `ValueError`（修复 6 条 POST 路由 `TypeError` → 500）并让 `models/macro.py` 复用共享 `DateField`（修复 `POST /api/v1/macro/indicators` 第 7 条 500）；
      8. `LakeBacktestDataProvider.get_bars` 修复 `BarQuery.adj="none"` 默认值遮蔽 `default_adj=AdjType.HFQ` 及 HFQ 下 `up_limit`/`down_limit` 未同步复权的 ADR 0021 缺陷；
      9. Linux glibc `strftime("%Y")` 对 `< 1000` 年份不补前导零及极端 UTC 偏移 `OverflowError`（在 `_date_helpers.format_utc_timestamp`、`metadata.py`、`portfolio_comparison.py`、`etf_candidates.py` 与 `lake_market.py:clock_from_cutoff` 统一改用 OS 无关 4 位年份格式化与边界保护）；
      10. Polars `Int64` `is_in()` 遇到 Int128 `instrument_ids` 抛出 `TypeError`（在 `LakeQueryService.query`/`query_industry_history`、`StateControlStore.list_instruments`/`get_ts_codes_by_ids` 与 `historical_universe._restrict_registry_members` 统一以 `is_sqlite_int64` 过滤无效整数 ID）。
- **三轴代码与对抗正确性审查闭环（针对 `main@346e793eb...42700094f`）**：
  - **Adversarial Correctness（3 项阻断 `error` + 3 项 `info` 全数闭合）**：`SubmitReviewHandler`/`StrategyPromotionProcess` 强制校验 64 位小写 hex SHA-256 `spec_hash`（封堵空串/非规范哈希绕过）、`CatalogQueryFacade` 与 `MacroQueryFacade` 严格 ISO 日期校验与早退前置、`control_store.py`/`derived/reader.py` 全量 int64 守卫、`BacktestAsgiEnv.client()` `try/finally` 确保后台 flow 抛错仍关闭 Dishka 容器。
  - **Standards（3 项硬违规 + 3 项 smell 全数闭合）**：零副作用 DB 断言迁入夹具 teardown、`test_financial_factors_pit_*` 补标 `@pytest.mark.pit`、同步清理 4 份过时架构文档、抽取共享 `is_sqlite_int64`、`seed_fees_fixture` 迁入 `_harness.py`、删除 `template_handoff.py` 不可达分支与孤儿 `ExperimentIdResolver`。
  - **Spec（全项核验闭合）**：补齐全部 63 条写路由的对象字段级非法入参模糊 422 校验（顺带发现并修复上述 2 处 `parse_date` 500）、补齐 ADR 0021 `simplified_corporate_actions=True` 连续性集成测试（顺带发现并修复上述 HFQ 遮蔽缺陷）、清理 7 份零消费 Agent evidence 文件与 6 个无消费错误类与 `research-schema-v1.sql`，并如实记录 `GET /api/v1/market/regime` 与 `lightgbm` 移除依据。
- **最终已验证质量门（三轴审查修复后全绿）**：
  - `task fmt-check`（2,308 文件）& `task lint`（Ruff 0 错误）
  - `task arch-check`（`import-linter` 34 kept / 0 broken + `check_architecture_smells.py` 白名单零闲置）
  - `task check-contract`（OpenAPI v1 规范、Redocly strict、47/47 approved breaks 精确匹配、Web 生成物一致、`contract-conformance` **396 passed in 23.15s**、`cohort-compatibility-check` PASS）
  - `task harness-check`（`harness-validate` PASS、`harness-test` **204 passed**、`tooling-test` **356 passed + 2 bun tests**、`harness-type` 0 错误）
  - `task type-all`（`src`: 0 errors / 0 warnings；`tests`: 0 errors / 0 warnings）
  - `task web-ci`（`42700094f` 实测全绿，审查修复未触碰 Web 源码：`web-static` PASS、`web-coverage` **232 files / 1,904 passed**、`web-build` + asset budget PASS）
  - `task pit`（**391 parallel + 19 serial = 410 passed**，含新标 `@pytest.mark.pit` 的财务因子 PIT 用例）
  - `task test-fast`（**12,248 passed, 17 skipped in 116.67s**）
  - `apps/backend/tests/integration/backtest/`（**17 passed in 44.49s**）& `task test -- --snapshot`（**9 passed in 8.95s**）
  - `task test-system`（**17/17 lanes passed in 184.8s, 0 failed**，较 Batch 2B 的 33 lanes / 314.0s 缩减 16 条浏览器车道与 ~41% 耗时）
  - *注*：`task verify-push -- --full` 因工作区存在 4 份未跟踪用户计划文件（`docs/plans/2026-12-*.md`，按约束未修改/提交）在 `pre_push.py` 脏工作树守卫处拒跑，已直接全量执行上述等价完整阶梯门禁替代。
  - **状态**：PR `#36` 已推进至全门验证与合并收口。
