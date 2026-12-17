# local-196 · Stage N4：业界 SOTA 个人全栈量化纵深（Barra-Lite、多策略防御、稳健性与偏移对账）

- 本地 ID：`local-196`
- 状态：已完成（N4.1–N4.4 全量实现与合成样本测试已通过 [PR #64](https://github.com/Chevy7/ditto/pull/64) 合入 `main` `75bdaeec8`；N4.4 同花顺解析器支持后续接入真实脱敏样本按需复验）
- 标签：`done`
- 负责人：antigravity
- 父票：无（下一阶段总纲 Stage N4，见 [下一阶段总纲蓝图](../../../plans/2026-12-16-ditto-v15-and-sota-next-phase-roadmap.md)）
- 关联：[local-195](local-195.md) · [ADR 0021](../../../adr/0021-lean-two-tier-data-lake-and-quant-platform-simplification.md) · [ADR 0023](../../../adr/0023-delivery-reliability-closure-and-merge-freeze-retirement.md)
- Blocked by：[local-195](local-195.md)（已解除）
- 创建：2026-12-16 · 更新：2026-12-17
- GitHub 同步：PR #64 已合入；URL：https://github.com/Chevy7/ditto/pull/64

## Problem Statement

完成 Stage N1–N3 后，Ditto 已经是一套高可信、具备盘中微观执行与 V15 顶级交互体验的个人量化工作站。但从**专业全栈量化研究员与多策略实盘管理者**的长期实战诉求出发，对照业界最佳（SOTA）仍存在四项超越界面之外的深层能力缺口：

1. **缺乏多风格风险剥离、真实宏观 Regime 诊断与机构级组合风控**：当前因子实验室仅做申万一级行业 + 单一流通市值中性化，无法剥离 Beta、动量、残差波动、估值与流动性等系统性风格暴露，极易把“纯小市值 + 高波贝塔”误判为独立 Alpha；因子宏观 Regime 切片仍退化为简单 20 日涨跌 `±5%`；库内已实现的 Fama-MacBeth 检验尚未开放给因子工作台；组合风险页缺少 120 日持仓两两相关性矩阵、基于成交额的流动性退清天数，以及对自定义试算情景实时重算协方差 VaR 与压力测试的能力；复盘也缺少风格收益归因。
2. **局限于单资产单策略，缺乏多策略组合管理与跨资产防御能力**：个人成熟实盘往往同时运行 2–5 条低相关策略（如核心 ETF 宏观轮动 + A 股小市值多因子 + 红利/黄金底仓），但目前无法在系统内统一做策略间配权、监控策略滚动相关性或执行跨策略持仓净额轧差（导致策略 A 买、策略 B 卖同只股票白交双边佣金与印花税）；单策略 `StrategySpec` Block 3 缺失真正的高水位追踪止损、ATR 动态止损、目标波动率控仓，且防御降仓只能干拿 0% 现金而不能自动切换至国债/短融/黄金 ETF 吃票息；仓库既有的 CVXPY 组合优化器未接通 StrategyV3，事前风控也缺申万一级行业集中度硬拦截。
3. **防过拟合压测、实盘漂移对账与多账户视角尚有盲区**：在 Walk-Forward、DSR、CSCV PBO 与 2D 参数热图之外，A 股周频/双周频调仓极易遭遇“调仓日运气偏差”（周一调仓与周三调仓收益迥异），目前缺少一键调仓日偏移检验、1×/2×/3× 成本敏感度衰减曲线、保留序列自相关的块状 Bootstrap 蒙特卡洛回撤置信区间，以及对齐同一策略实盘期 `Paper` 与同参 Track 2 回测的逐日漂移归因；同时维护多个 `Manual` 实盘账户时无法一眼看到全部实盘合并后的总仓位、总行业暴露与合并风险，复盘也缺一键归档的完整 Markdown 周期报告。
4. **国内券商交割单自动导入暂缺（低优后置）**：当前主力同花顺实盘交割单以手工录单先行，长期高频实盘后仍需支持零摩擦自动解析与幂等对账。

## Solution

严守“零新增付费数据源、零重型 ML 黑盒依赖、17 条权威生产路由零扩张”的克制架构原则，按清晰优先顺序滚动补齐四块 SOTA 量化内核：

1. **构建 Ditto CNE6-Lite 轻量多风格模型与组合风险升级（里程碑 N4.1）**：基于现有黄金湖实现申万一级行业 + 6 大核心风格（`Size` / `Beta` / `Momentum` / `Volatility` / `Value` / `Liquidity`）的流通市值平方根 WLS 横截面模型与 Ledoit-Wolf 收缩协方差，同时赋能因子工作台（6 风格中性化、Fama-MacBeth t 值、年度 IC 矩阵、真实宏观四象限 Regime IC、零新依赖滚动 Walk-Forward Ridge 合成）、复盘驾驶舱（行业 + 6 风格 + 特质选股归因）与组合风险中心（120 日持仓相关性矩阵、10% ADV 退清天数、自定义情景实时协方差 VaR 与压力测试重算）。
2. **构建多策略组合（`StrategyPortfolio`）与跨资产防御闭环（里程碑 N4.2）**：增强单策略 Block 3/4（真高水位追踪止损、ATR 动态止损、目标波动率控仓、防御替代资产如国债/短融/黄金 ETF 自动切换、接通既有 CVXPY 换手惩罚优化器与事前申万一级行业集中度硬拦截），并在其上构建轻量多策略组合实体，支持多策略配权、相关性矩阵与 Wave 2 盘后跨策略持仓净额轧差统一出信号。
3. **补齐 SOTA 稳健性压测、实盘漂移对账、多账户汇总与周期报告（里程碑 N4.3）**：在回测与复盘中提供调仓日运气偏移矩阵、成本倍数敏感度曲线、10 日块状 Block Bootstrap 蒙特卡洛回撤置信区间、Live/Paper vs Backtest 同窗逐日漂移归因、全部实盘合并只读聚合视图（零新增路由），以及一键导出结构化 Markdown 周/月复盘报告。
4. **按需后置补齐同花顺交割单解析器（里程碑 N4.4）**：基于维护者提供的真实脱敏同花顺导出样本实现编码自动探测、代码映射、同委托分拆成交合并、红股/税费/银证转账识别与幂等预览导入。

## User Stories

### A. Ditto CNE6-Lite 多风格模型、真实宏观 Regime 与组合风控升级（N4.1）
1. 作为量化研究员，我希望在不引入商业付费盈利预测库的前提下，在因子实验室一键启用基于黄金湖构建的“申万一级行业 + 6 大核心风格（市值、Beta、动量、残差波动、估值、流动性）”多风格剥离中性化，以便验证新因子的收益是纯粹特质 Alpha 还是常见风格贝塔。
2. 作为量化研究员，我希望因子实验室直接展示 Fama-MacBeth 横截面回归均值斜率与 Newey-West t 值，以及按自然年展开的年度 IC/IR 稳定性矩阵，以便识别仅在单一风格牛市生效的伪因子。
3. 作为量化研究员，我希望因子实验室的宏观 Regime IC 真正接入数据湖的宏观四象限状态（CSI300 ERP 分位、美联储净流动性方向、中美利差、市场宽度与波动率状态），彻底取代简化的 20 日涨跌 `±5%` 切片。
4. 作为量化研究员，我希望在多因子合成器中除了等权、ICIR 加权与正交化外，还可选用透明可解释的滚动带正则岭回归（Walk-Forward Ridge，纯 NumPy/Polars 零新依赖），并查看各因子权重随时间的变化曲线以防止权重剧烈漂移过拟合。
5. 作为复盘者，我希望在深度复盘的 Brinson 行业/选股归因之外查看组合的 6 风格收益归因分解（行业贡献、6 风格贡献与特质选股残差），以便清晰区分自己究竟赚的是风格敞口钱还是选股能力钱。
6. 作为风险管理者，我希望在组合风险页看到当前持仓的 120 日两两收益相关性矩阵与最高相关性持仓对提示，以便及早发现看似分散实则高度同涨同跌的隐性集中风险。
7. 作为小市值与冷门 ETF 投资者，我希望在组合风险页按申万行业与单标的看到基于过去 20 日日均成交额 10% 参与率测算的**流动性退清天数（Days-to-Liquidate）**，以便事前识别极端行情下的退出流动性瓶颈。
8. 作为风险管理者，我希望在组合风险页选中自定义试算情景（如单买或换仓草稿）时，能够点击触发按 CNE6-Lite 协方差与历史窗口实时重算该情景的 95% VaR 与三档宏观压力测试冲击（未点击重算前继续诚实标示“未重算”），以便在不猜测的前提下核实拟交易对尾部风险的精确影响。

### B. 多策略组合（`StrategyPortfolio`）与跨资产防御闭环（N4.2）
9. 作为单策略研究员，我希望在 5 积木策略的 Block 3 中配置真正基于持仓后最高价的高水位追踪止损（HWM Trailing Stop）与基于 `ATR_20` 倍数的动态止损，而不再只有固定成本止损。
10. 作为单策略研究员，我希望在 Block 3 中启用组合目标波动率控仓（Vol Targeting），当组合近期实现波动率超过目标阈值时自动按比例降仓控回撤。
11. 作为个人量化投资者，我希望当策略触发市场宽度不足、4 月小市值空仓或宏观防御滤网时，能够将空仓资金自动切换配置至指定的避险/现金管理 ETF（如国债 ETF、短融 ETF 或黄金 ETF）赚取票息或避险收益，并在 Track 1/Track 2 回测与每日实盘信号中采用同一口径执行。
12. 作为策略研究者，我希望在策略 Block 4 权重分配中能选用仓内既有的 CVXPY 换手惩罚优化器（支持单票权重上下限、申万一级行业集中度上限与换手惩罚系数），以系统性控制高频换手摩擦。
13. 作为风控严格执行者，我希望事前风控引擎补齐申万一级行业集中度硬拦截规则，并将既有风险断路器（Kill Switch）与连续风险门正式接通组合风险与信号预检，彻底消灭死代码。
14. 作为多策略并行投资者，我希望创建一个轻量**策略组合（`StrategyPortfolio`）**绑定 2–5 条 `Active` 策略，按固定比例、波动率倒数或风险平价为各策略分配资金权重，并查看各策略历史净值的滚动相关性矩阵与合成组合绩效。
15. 作为多策略并行投资者，我希望在每日 Wave 2 盘后由组合层先分别计算各成员策略的目标持仓，再执行**跨策略持仓净额轧差**输出唯一一份总目标信号包与轧差明细（明示内部对冲省下的交易额与费税），以便绝不出现策略 A 买入而策略 B 卖出同一只标的的无效损耗。

### C. SOTA 稳健性压测、实盘漂移对账、多账户汇总与周期报告（N4.3）
16. 作为严谨的量化研究员，我希望在回测详情页对周频或双周频策略一键运行**调仓日运气检验矩阵**（并行计算周一至周五 5 组调仓偏移的年化收益、夏普与最大回撤离散度），以便排除仅靠碰巧选对周几调仓而产生的假优势。
17. 作为严谨的量化研究员，我希望一键生成**交易成本敏感度衰减曲线**（1×、1.5×、2×、3× 滑点与冲击系数下的净值与夏普表现），以便评估策略在流动性恶化时的真实安全边际。
18. 作为严谨的量化研究员，我希望运行确定性种子的 **10 日块状 Block Bootstrap 蒙特卡洛检验**（保留收益序列自相关与波动聚集），获得 95% 与 99% 分位最大回撤与期末净值置信区间，以便客观设定实盘心理止损底线。
19. 作为持续实盘跟踪者，我希望在回测与复盘间查看 **Live/Paper vs Backtest 同窗逐日漂移对账面板**：系统自动用相同参数在实盘期内重跑 Track 2 回测并与同期 `Paper` 净值逐日对齐，拆解偏离究竟源于上游历史数据修订、成交价差还是停牌/涨跌停漏单。
20. 作为拥有多个实盘账户的个人投资者，我希望在三账户账本页与组合风险页切换到只读的**“全部实盘合并（Consolidated Manual）”**聚合视角，总览所有手工账户合并后的总净资产、现金占比、合并持仓、合并申万行业集中度与合并 120 日相关性/VaR，同时任何录单或转账操作仍强制指定具体单账户防止错记。
21. 作为习惯沉淀投资日记的投资者，我希望在深度复盘页一键导出结构化的 **Markdown 周期复盘报告**（完整包含资金恒等式、8 步执行 Alpha 瀑布、Brinson + 6 风格归因、日内 TCA 时段统计、纪律标签期望、实盘漂移摘要与下周复查清单），以便直接归档至本地知识库长期回溯。

### D. 后置扩展：同花顺交割单零摩擦解析（N4.4，低优先级按需开启）
22. 作为同花顺实盘用户，我希望在未来开启交割单自动导入时，直接上传同花顺导出的原始交割单文件（自动识别 GBK/UTF-8 编码与中文字段），系统自动完成证券代码到内部标的身份的映射、同委托多笔分拆成交合并、红股/股息税/佣金印花税/银证转账分类，并通过业务指纹幂等去重与导入前差异预览保障零重复入账。

## Implementation Decisions

### 1. Ditto CNE6-Lite 多风格模型与组合风险引擎（`ditto_features` · `ditto_risk` · `ditto_analysis` · `ditto_application`）
- **零新数据源的 6 风格横截面构造**：严格基于 Data Lake v2 PIT 黄金表计算每日全市场可交易池的 6 大标准化风格暴露（`Size = log(circ_mv)`、`Beta = 252d 相对沪深300回归斜率`、`Momentum = 252d 剔近 21d 累计收益`、`Volatility = 252d 残差波动率`、`Value = BP/EP_TTM 等权合成`、`Liquidity = 21d/63d 换手率与 Amihud 非流动性合成`），配合申万一级行业哑变量，按流通市值平方根权重执行每日横截面 WLS 回归产出风格收益率序列、特质残差序列与因子协方差矩阵（复用既有 Ledoit-Wolf 收缩估计，确保严格正定与 PIT 无前视）。
- **三大工作面统一消费**：
  - Factor Lab 预处理流水线新增 `neutralization_mode="cne6_lite"` 选项；诊断响应新增 Fama-MacBeth 回归汇总与年度 IC 矩阵；宏观 Regime 切片默认消费数据湖真实宏观四象限分类（支持选择 ERP/净流动性/宽度/波动率四维之一）；多因子合成器新增 `method="rolling_ridge"`（纯 NumPy/Polars 滚动 Walk-Forward L2 正则回归，输出各折正则系数与时变因子权重序列，严禁引入 LightGBM/PyTorch）。
  - Review Cockpit 归因接口新增 `style_attribution` 字段，按持仓每日风格暴露 × 风格收益逐日累计并采用 Carino 链接分解为行业贡献、6 风格贡献与特质选股贡献。
  - Portfolio Risk 概览新增 `correlation_matrix_120d`（含 Top-3 高相关对）与 `liquidity_days_to_liquidate`（按 `position_value / (0.10 * adv_20_cny)` 计算并按行业/单标汇总）；新增按需重算接口 `POST /api/v1/portfolio/risk/scenario-recompute`，基于 CNE6-Lite 协方差与历史收益窗口为自定义试算草稿即时计算情景 95% VaR 与压力冲击（默认仍保持 `uncomputed` 不在每次勾选时拖慢响应）。

### 2. 单策略防御增强与轻量 `StrategyPortfolio` 组合层（`ditto_strategy` · `ditto_backtest` · `ditto_portfolio` · `ditto_risk` · `ditto_application`）
- **StrategySpecV3 向后兼容增量扩展**：
  - Block 3 新增可选字段：`trailing_stop_mode`（`none | hwm_pct | atr_multiple`）、`trailing_stop_value`、`target_vol_annual`、`defensive_asset_instrument_id`（允许指定境内国债/短融/黄金 ETF 承接空仓与防御资金；Track 1 与 Track 2 回测均需支持股票策略在防御期持有指定 ETF，解决此前单资产标志无法跨股+避险 ETF 的限制）；
  - Block 4 新增 `allocation_method="cvxpy_turnover_penalized"`（直接接通既有 CVXPY 优化器，暴露 `turnover_penalty_lambda` 与 `max_industry_weight` 参数）。
- **事前风控与 Kill Switch 闭合**：在 `ditto_risk` 事前风控检查组合器新增 `IndustryConcentrationPreCheck`（按申万一级行业上限硬拦截/缩量），并将既有 `KillSwitch` 策略接通连续风控门与每日信号预检输出明确触发原因，消除死代码。
- **`StrategyPortfolio` 持久化与净额轧差**：在 SQLite 新增 `strategy_portfolios` 与 `strategy_portfolio_members`（支持 2–5 条 Active 策略、配权模式 `fixed | inverse_vol | risk_parity`、调仓协同设置）；应用层新增组合净额轧差引擎，先按各自策略生成目标权重与金额，再按 `(instrument_id)` 汇总净目标权重，显式产出 `gross_turnover`、`net_turnover`、`netting_saved_cny` 与成员策略滚动相关性矩阵；每日 Wave 2 盘后支持按组合生成统一目标信号包。

### 3. SOTA 稳健性压测、实盘漂移对账与多实盘合并（`ditto_backtest` · `ditto_analysis` · `ditto_portfolio` · `ditto_application` · `ditto_apps`）
- **回测压测增量端点**：
  - `POST /api/v1/backtests/rebalance-timing-sensitivity`：对指定策略在周一至周五（或周内 5 个偏移槽）并行执行回测，输出 5 组绩效表与夏普极差/标准差稳健评估；
  - `POST /api/v1/backtests/cost-sensitivity`：按 `[1.0, 1.5, 2.0, 3.0]` 倍滑点与冲击参数批量计算成本敏感度曲线与盈亏平衡成本倍数；
  - `POST /api/v1/backtests/block-bootstrap`：对回测日收益序列执行确定性种子、块长默认 10 交易日、1,000 次 Block Bootstrap 重采样，返回最大回撤与终值收益的 p50 / p95 / p99 置信区间。
- **Live/Paper vs Backtest 同窗漂移对账**：新增 `GET /api/v1/portfolio/review/live-backtest-drift`，以指定 `Paper` 账户实盘运行窗为区间、使用绑定策略对应历史版本的精确配置指纹在隔离状态下重跑同窗 Track 2 回测，逐日输出两条净值曲线及三类偏差归因（上游历史数据漂移日志匹配、成交价差、停牌/涨跌停漏单差异）。
- **多实盘合并只读视角（零新增路由）**：在账户历史、持仓与风险查询接口支持 `account_id="ALL_MANUAL"`（或显式布尔开关 `consolidated_manual=true`）虚拟只读聚合，将所有活跃 `Manual` 账户事件重放后在统一估值快照下合并净资产、现金、持仓、申万行业敞口、120 日相关性与 VaR；任何写接口收到虚拟合并标识时一律 fail-closed 拒绝。
- **结构化 Markdown 周期报告导出**：扩展复盘导出端点生成包含资金恒等式、8 步瀑布、Brinson + 风格归因、日内 TCA、纪律标签期望、漂移摘要与未解复查清单的规范 Markdown 文本流，可直接保存至本地笔记库。

### 4. 后置同花顺交割单解析适配器（`ditto_application` · 独立可插拔解析器）
- 在现有手工账本导入命令层引入可插拔 `StatementParser` 协议，保留原有 Ditto 标准 CSV 解析器，新增 `TonghuashunStatementParser`：支持 GBK/GB18030/UTF-8-SIG 自动探测、常见同花顺中文表头别名映射、证券代码经 `instrument_master` / `instrument_alias` 自动解析 `instrument_id`、同日同委托编号多笔分拆成交按量加权均价可选合并、区分买卖/分红/红股/税费/银证转账、生成幂等业务指纹去重，并先返回完整预览与差异告警待用户确认后批量落账。

## Testing Decisions

### 测试哲学
优先检验数学恒等式、PIT 零前视、资产守恒、协方差正定性、确定性可复现与端到端真实业务闭环，绝不测试内部矩阵运算临时变量或私有实现细节。

### 2 条已确认高层测试接缝与代码库先例
1. **接缝 A · 后端量化数学属性、ASGI 集成与 PIT 接缝**
   - **覆盖模块**：`ditto_features`（CNE6-Lite 与滚动 Ridge）、`ditto_risk`（相关性、退清天数、情景 VaR、事前行业硬拦截、Kill Switch）、`ditto_strategy`（HWM/ATR/避险 ETF/`StrategyPortfolio`）、`ditto_backtest`（稳健性三件套与跨股+避险 ETF 撮合）、`ditto_analysis`（风格归因与漂移分解）、`ditto_portfolio`（多实盘合并与同花顺解析器）、`ditto_apps` OpenAPI。
   - **代码库先例**：复用既有 `ditto_features` / `ditto_risk` / `ditto_analysis` / `ditto_portfolio` Hypothesis 属性测试套件、`@pytest.mark.pit` 未来哨兵测试、以及后端 ASGI 集成测试。
   - **必验外部断言**：
     - CNE6-Lite 横截面 WLS 回归满足 PIT 未来哨兵不变性、收缩协方差矩阵全特征值严格为正、风格归因多期 Carino 链接总和严格闭合总超额；Walk-Forward Ridge 零未来窗口泄漏且确定性复现；
     - Track 2 回测逐日对账验证 HWM 追踪止损（创新高后回撤触发，区别于固定成本止损）、ATR 止损、避险 ETF 切换吃息与恢复切换、以及事前申万行业硬拦截生效；
     - `StrategyPortfolio` 净额轧差属性测试证明对冲仓位零多余换手且净权重严格等于各策略加权目标之和；
     - 调仓日偏移矩阵、成本倍数曲线与 Block Bootstrap（固定种子）输出确定性单调或可复现区间；Live vs Backtest 漂移对账准确归因人为注入的成交价差与停牌漏单；
     - `ALL_MANUAL` 合并视图准确汇总多账户净资产与持仓，向其发送写请求 100% 返回明确拒绝错误；
     - 后置同花顺脱敏样本覆盖 GBK 编码、同单合单、红股分红税费与重复导入幂等零重复；
     - `task check-contract`、`task pit`、`task arch-check` 全绿。
2. **接缝 B · 生产构建 Web + 隔离真实后端 Playwright E2E 与包体门接缝**
   - **覆盖模块**：`apps/web`（Factor Lab、Strategy Studio/Library、Backtests、Portfolio Accounts/Risk/Review，坚守 17 条权威生产路由零扩张）与 `tests/system/`。
   - **代码库先例**：复用既有系统 E2E 套件、`audit-route-coverage`（17 路由）、`check-build-budget`（初始 JS `≤ 300 KiB` gzip）与双主题 `@axe-core/playwright`。
   - **必验外部断言**：
     - 因子实验室切换 CNE6-Lite 中性化与真实宏观四象限 Regime IC、查看 Fama-MacBeth 与滚动 Ridge 权重；
     - 组合风险页查看 120d 相关性矩阵与退清天数，在自定义试算情景下点击重算 VaR 由“未重算”更新为精确估算值；
     - 多策略组合创建、查看相关性与净额轧差总信号；回测页运行调仓日偏移、成本敏感度与块状蒙特卡洛；复盘页查看风格归因、实盘漂移对账并导出完整 Markdown 周报；
     - 账户页与风险页切换“全部实盘合并”查看汇总并确认无录单写入口；
     - 17 路由零扩张、双主题 Axe 0 违规、初始包体达标。

## Out of Scope
- 真实券商直连下单 API、托管实盘券商凭据与实时自动拆单算法（TWAP/Iceberg）；
- 引入 LightGBM / XGBoost / PyTorch 等重型机器学习训练框架或黑盒 AutoML；
- 引入付费商业盈利预测库（完整商业 Barra 10 风格）或外部付费分钟/Level-2 行情库；
- 多租户权限、团队协作审批流或聊天式产品 Agent 壳。

## Further Notes

### 推荐分批 PR 拓扑（4 个按优先级独立滚动交付的子里程碑）
| 批次 | 推荐分支 | 核心交付范围 | 需单写租约？ | 合并顺序 |
|---|---|---|---|---|
| **Batch N4A** (`4.1`) | `codex/local-196-n4a-cne6-lite-and-risk-upgrade` | Ditto CNE6-Lite 6 风格模型、Factor Lab 风格剥离/Fama-MacBeth/真实宏观四象限/滚动 Ridge、Review 风格归因、Risk 120d 相关性/退清天数/自定义情景协方差 VaR 重算 | **是**（OpenAPI + Web 生成物） | `local-195` 合入后首开 |
| **Batch N4B** (`4.2`) | `codex/local-196-n4b-strategy-portfolio-and-defense` | 单策略 HWM/ATR 止损 + Vol Targeting + 避险 ETF 切换 + CVXPY 换手优化 + 事前行业硬拦截 + Kill Switch 闭合 + `StrategyPortfolio` 多策略配权与 Wave 2 净额轧差 | **是**（SQLite 迁移 + OpenAPI + Web 生成物） | N4A 合入后 |
| **Batch N4C** (`4.3`) | `codex/local-196-n4c-robustness-drift-consolidated-report` | 调仓日偏移矩阵、成本敏感度曲线、10 日块状 Block Bootstrap、Live/Paper vs Backtest 逐日漂移对账、`ALL_MANUAL` 合并只读总览、Markdown 周期复盘报告一键导出 | **是**（OpenAPI + Web 生成物） | N4B 合入后 |
| **Batch N4D** (`4.4` 后置) | `codex/local-196-n4d-ths-statement-parser` | `StatementParser` 协议 + 同花顺交割单解析器（基于维护者提供的脱敏样本，低优先级按需启动） | 否（增量解析器与可选参数） | 按需独立启动 |

全部子里程碑均保持 `task verify-push` 全绿与单工作站轻量存储/热备契约完整；各批完成后按单批独立验收记录回填本票。

## 2026-12-17 验收与关票记录

- **交付 PR 与合入提交**：[PR #64](https://github.com/Chevy7/ditto/pull/64)（分支 `codex/v15-sota-next-phase-roadmap`，终版 `ef86c2445`，2026-12-17T00:56:07Z squash 合入 `main` 为 `75bdaeec8`）。
- **核心落地核验（N4A–N4D，17 路由零扩张、零新付费数据源、零重型 ML 依赖）**：
  - **N4A（CNE6-Lite 与组合风控升级）**：落地零新源申万一级 + 6 风格（`Size/Beta/Momentum/Volatility/Value/Liquidity`）WLS 横截面与 Ledoit-Wolf 正定收缩协方差，赋能 Factor Lab（`cne6_lite` 中性化、Fama-MacBeth Newey-West t 值、年度 IC 矩阵、真实宏观四象限 Regime IC、纯 NumPy/Polars 滚动 `rolling_ridge`）、Review 6 风格多期 Carino 归因，以及 Portfolio Risk（120 日相关性矩阵、10% ADV 退清天数与 `POST /api/v1/portfolio/risk/scenario-recompute` 按需协方差 VaR/压力测试重算）；
  - **N4B（单策略防御与 `StrategyPortfolio`）**：Block 3/4 扩展 HWM/ATR 追踪止损、目标波动率控仓、防御避险 ETF 切换与 `cvxpy_turnover_penalized` 优化器；补齐 `IndustryConcentrationPreCheck` 硬拦截并接通 `KillSwitch`；`metadata.sqlite` 迁移至 v3 新增 `strategy_portfolios` / `strategy_portfolio_members`，落地多策略配权、滚动相关性与 Wave 2 跨策略净额轧差；
  - **N4C（稳健性压测、实盘漂移、多实盘合并与周期报告）**：落地调仓日运气偏移矩阵、成本倍数敏感度曲线、10 日块状 Block Bootstrap 蒙特卡洛、`live-backtest-drift` 逐日漂移三类归因、`ALL_MANUAL` 虚拟合并只读总览（写接口 fail-closed 拒收）与结构化 Markdown 周期复盘导出；
  - **N4D（同花顺交割单解析器）**：引入可插拔 `StatementParser` 协议与 `TonghuashunStatementParser`（GBK/GB18030/UTF-8-SIG 自动探测、中文表头别名、代码映射、同委托合单、红股/税费/银证转账分类与幂等指纹预览）；已在合成脱敏样本上全量回归通过，后续如维护者提供真实券商导出表头变体可按需增量复验。
- **三轴审查与远端门禁**：三轴独立审查（[审查汇总评论](https://github.com/Chevy7/ditto/pull/64#issuecomment-7790158075)）发现项全部清零；远端 CI（`49944851514`）与 Deep CI（`49944851531`）**29/29 全绿**——含 OpenAPI Redocly strict 0 错、`oasdiff` 28/28 精确匹配、558/558 契约一致性测试、17/17 路由双主题 Axe 与全量 47/47 Playwright 系统 E2E、后端覆盖率 `line 93.55%` / `branch 82.13%` / `critical 95.36%` / `patch 92.63%` 与前端 `web-patch 92.10%`。本票正式关闭。
