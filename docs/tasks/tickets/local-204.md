# local-204 · Stage S4：真多资产（29 表数据湖）、策略同源核心与冷启动架构终局闭环

- 本地 ID：`local-204`
- 状态：`ready-for-agent`
- 标签：`ready-for-agent`
- 负责人：未认领
- 父票：无（全量清零总纲 Stage S4，见 [总纲蓝图](../../plans/2026-12-17-ditto-v15-craft-and-sota-final-closure-roadmap.md)）
- 权威规范：[全栈命名、Schema、API 与深模块规范](../../architecture/naming-schema-and-api-standards.md) · [数据平台权威手册 v3.1](../../../packages/data/docs/data-manual.md)
- 关联：`local-150`（并入 S4A） · `local-155`（并入 S4A） · `local-197` · `local-199` · `local-200` · `local-201` · [local-215](local-215.md) · [local-217](local-217.md) · [local-218](local-218.md) · [local-219](local-219.md) · [ADR 0020](../../adr/0020-point-in-time-by-business-time-only.md) · [ADR 0021](../../adr/0021-lean-two-tier-data-lake-and-quant-platform-simplification.md) · [ADR 0024](../../adr/0024-five-domain-storage-layout-three-sqlite-and-metadata-retirement.md)
- Blocked by：[local-218](local-218.md)、[local-219](local-219.md)（排在数据湖 27 表英文规范化 `local-217`、后端五域深模块与 `InstrumentMicrostructure` 重构 `local-218` 及 `/api/v1` 契约净化 `local-219` 收官之后实施）
- 创建：2026-12-17 · 更新：2026-12-19
- GitHub 同步：无

## Problem Statement

PR #68（Apex SOTA）奠定了 CNE6-Lite、CVXPY 优化、外部 Alpha 信号协议与基础执行桥，但源码对抗审计确认后端在“策略三端同源、真联合资金池回测、Web 批量冷启动与多资产真实数据贯通”四个高阶能力上仍存在明显半成品与捷径，使后端综合评分停留在 79 / 100：

1. **缺少共享策略决策核心与执行计划器边界收敛（三端语义持续漂移）**：原规划的 `StrategyDecisionCore` 从未落地，导致 Track 1 向量化、Track 2 事件引擎与 Wave 2 晚间实盘信号在单票权重上限裁剪余量分配、`min_weight` 过滤、风险平价 60 日滚动窗、执行费率、创业板/北交所板块映射及配股事件处理上各自为战；执行计划器 `target_diff.py` 与盘前 `NoShortSellCheck` 对 T+0 品种隔夜未成交买单余量口径不一导致清仓卖单被盘前整笔误拒（`local-155`），且缺少最小调仓门槛、同日整手与零股拆为两笔卖单计双倍最低佣金及低现金碎单卖出负现金隐患（`local-150`）；同时 `macro_regime_filter` 仍为恒 100% 空仓或单一池均价近似，尚未消费数据湖中国宏观 ERP/利差/宽度状态。
2. **多策略联合资金池回测名实不符**：当前前端标注“联合资金池 Track 2 轧差回测”，但后端实现仅回放已落盘的历史 `eod_signal_packages`（新建组合 0 信号直接报 HTTP 422）、调用权重计算时传 `return_series=None` 致 `inverse_vol`/`risk_parity` 静默退化为等权、使用**复权价格**做 100 股手数取整（导致高复权价标的每手超 100 万元被静默跳过）、缺失 A 股 T+1/涨跌停/停牌/分红/ETF 豁免印花税撮合、期指 Beta 对冲完全未读取 `margin_ratio` 做保证金占用与真实基差展期、GC001 恒传 `None` 走 1.8% 写死利率。
3. **Web `/system` 冷启动不可用于真实空库**：Web 端“一键 26 表冷启动”后端逐表逐日循环调用单日拉取（10 年 ≈ 63,700 次顺序调用，连低频参考/财报表也逐日拉），且从未先初始化交易日历与 `instrument_master`，在全新空库上直接失败；CLI 默认冷启动仅覆 20/26 表，与 Web 口径不一致。
4. **可转债与 GC001 停留在无数据湖的孤岛库函数**：数据湖仍只有 26 表，无 `cb_daily` 与 `repo_gc001_daily` 表及抓手，导致可转债双低/强赎分析 100% 停留在 Python 工具层（且强赎 30 日计数未判转股期与不强赎公告），并直接连累同花顺交割单解析遇到可转债买卖与零价转股时因 `instrument_master` 缺失和账本零价校验失败；此外 Python 研究 SDK 缺少简洁 `ditto.research` 顶层导入入口，外部信号 `file_path` 在非本机监听场景下缺乏白名单目录约束。

## Solution

分 3 个原子批次（`S4A → S4B → S4C`）彻底补齐后端多资产与策略同源架构的最后一公里，将后端量化平台水位从 **79 推升至 93+ / 100**：

1. **策略同源核心、配股与真宏观滤网（`S4A`）**：抽离并落地单一权威 `StrategyDecisionCore`，统一 Track 1 / Track 2 / Wave 2 的目标配权、裁剪、费率与板块口径；将配股（rights issue）接入 Track 2 撮合；让 `macro_regime_filter` 真正消费数据湖中国宏观 ERP/10Y 利差/市场宽度状态。
2. **真多策略联合资金池 Track 2 轧差回测与批量冷启动引擎（`S4B`）**：升级联合资金池回测支持按成员 `StrategySpecV3` 实时生成历史 PIT 目标权重、真实滚动 `inverse_vol`/`risk_parity`、未复权 100 股手数与完整 A 股写实撮合、期货 `margin_ratio` 保证金资金占用与真实展期基差；将 Web `/system` 冷启动切向批量 `LakeV2Runtime.bootstrap` 并对齐 CLI 全表口径。
3. **29 表多资产数据湖（`cb_bars_daily` + `rate_exchange_repo_daily`）、Beancount/PP 式批次成本与交割单行指纹去重及 SDK/安全收口（`S4C`）**：在 [local-217](local-217.md) 27 张单域标准英文表基础上正式扩展 `cb_bars_daily`（含转股期、不强赎公告与未复权 `cb.raw_close`）与 `rate_exchange_repo_daily`（共 29 表，同时覆盖上交所 `GC001` 与深交所 `R-001`），注册转债进 `instrument_master`，贯通波次摄取、联合回测真实逆回购利率、基于 `PositionLot` 批次账的同花顺转债买卖/零价转股成本结转与交割单行指纹幂等去重；暴露 `ditto.research` 顶层导入入口与外部信号路径白名单校验。

## User Stories

### A. 共享 `StrategyDecisionCore`、配股与真宏观滤网（`S4A`）
1. 作为量化策略研究者，我希望 Track 1 向量化初筛、Track 2 事件回测与 Wave 2 晚间实盘信号共同调用同一个 `StrategyDecisionCore` 决策核心，在单票上限裁剪余量分配、`min_weight` 裁剪、申万行业上限、60 日风险平价滚动窗、执行费率（含佣金/印花税/过户费）与板块识别（主板/创业板/科创板/北交所）上口径 100% 一致，消除回测与实盘漂移。
2. 作为 A 股长周期策略回测者，我希望 Track 2 事件引擎完整处理历史配股（rights issue）除权与股本/现金变动，不再遗漏配股导致的净值断层。
3. 作为宏观择时策略研究者，我希望 `macro_regime_filter`（`risk_on_only` 与 `defensive_cash`）真正消费数据湖中国宏观 ERP 分位、中美 10Y 利差与市场宽度组合状态（在宏观表缺数时显式降级并标注原因），而不再是恒 100% 空仓或单一资产池均价近似。

### B. 真多策略联合资金池 Track 2 轧差回测与批量冷启动（`S4B`）
4. 作为多策略组合管理者，我希望在新建一个由 2–5 个策略组成的 `StrategyPortfolio` 后，即使尚未积累每日 Wave 2 信号包，也能一键触发历史联合资金池轧差回测——由系统按每个成员的 `StrategySpecV3` 在历史区间内 PIT 严格生成各自目标权重再统一轧差。
5. 作为多策略组合管理者，我希望联合资金池回测真实计算并执行 `inverse_vol` 与 `risk_parity` 滚动成员权重，而不再静默退化为 `1/N` 等权。
6. 作为 A 股实盘组合管理者，我希望联合资金池回测严格使用**未复权实价**做 100 股手数取整（避免高复权价标的如茅台因单手超百万元被误跳过），并完整执行 T+1、涨跌停拦截、停牌顺延、现金分红与 ETF 豁免印花税规则，做到名副其实的“联合资金池 Track 2 轧差回测”。
7. 作为带股指期货 Beta 中性对冲的组合管理者，我希望启用 `IF`/`IC`/`IM`/`IH` 对冲时，回测引擎严格按 `margin_ratio` 从现金池真实扣留期货保证金（影响可用于股票和 GC001 生息的可用现金）、检测保证金不足告警，并在合约展期日计入真实基差/展期损耗，而非无成本空手套白狼或以现货收益替代展期收益。
8. 作为新装机个人用户，我希望在 `/system` 点击“一键全量历史初始化”时，后端真正调用按年批量摄取引擎并自动先初始化交易日历与全市场证券主表，几分钟到数十分钟内可靠拉完历史全表（而不是陷入 6 万次逐日空转失败），且 CLI 与 Web 默认全表范围完全一致。

### C. 29 表多资产数据湖（`cb_bars_daily` + `rate_exchange_repo_daily`）、转债对账与 SDK 安全（`S4C`）
9. 作为多资产个人投资者，我希望数据湖在 27 张单域基础表之上正式纳入第 28、29 张规范英文黄金表：`cb_bars_daily`（可转债日频行情、`conversion_value`、`conversion_premium_rate`、`pure_bond_value`、`pure_bond_premium_rate`、`convert_start_date` 与 `call_waiver_until`，并在 DSL 暴露 `cb.raw_close`）与 `rate_exchange_repo_daily`（上交所 `204001.SH` `GC001` / 深交所 `131810.SZ` `R-001` 每日真实加权年化收益率 `weighted_avg_rate` `0..1` 小数口径），并纳入日常波次与历史冷启动（Tushare 积分不足时按 L3 诚实降级不阻断主线）。
10. 作为可转债双低策略研究者，我希望强赎预警的“30 交易日满 15 日触发计数”严格门控在 `convert_start_date` 转股期之后，并在发行人发布“不行使提前赎回权”公告后自动归零重新起算，且强赎/双低分析结果可通过 API 与策略/组合工作台透明查看。
11. 作为闲置现金管理者，我希望联合资金池与策略回测中的逆回购生息优先读取 `rate_exchange_repo_daily` 真实历史日利率（覆盖周四 3 天、周五 1 天占款规则），仅在缺数日回退至可配置默认利率并显式标注口径。
12. 作为多次从同花顺导出时间区间重叠的实盘交割单的投资者，我希望可转债已注册进 `instrument_master`，导入含可转债买卖及“转债转股（转债扣减 + 对应正股零现金结转原始批次成本）”的真实 Excel 交割单时，系统先提供 **Dry-Run 差异预演并基于确定性行内容指纹自动幂等跳过已导入过的历史成交行**，顺利完成双腿批次成本结转（`TRANSFER_OUT` / `TRANSFER_IN`）而不发生重复入账或零价报错。
13. 作为在 Jupyter/Python 中研发外部 ML 因子的研究员，我希望直接通过 `import ditto.research` 使用零 DI 开放研究 SDK，同时系统对外部信号注册接口（`ext.<name>`）的 `file_path` 强制校验处于允许的数据根目录白名单内，杜绝路径遍历隐患，并在热备提示中标明外部信号文件归属用户自定义目录。

## Implementation Decisions

### 1. 批次 `S4A` — LEAN 五段式 `StrategyDecisionCore`、Beancount 式 `PositionLot` 配股与真宏观滤网
- **对标 QuantConnect LEAN 五段式纯函数 `StrategyDecisionCore`**：在策略/组合核心领域包边界内定义纯函数式无 I/O 的 `StrategyDecisionCore`（`UniverseMask -> AlphaRanker -> PortfolioConstructor -> RiskClamp -> TargetDiffExecutionPlanner`，遵循 `tach` 显式公开接口约束并消费 [local-218](local-218.md) `InstrumentMicrostructure`），统一封装：
  - 目标权重求解后处理管线（单票上限裁剪 + 剩余合格标的可配置再分配 / 现金留存、`min_weight` 裁剪、申万一级行业上限裁剪、60 日滚动风险平价窗对齐）；
  - 统一交易费用模型与规范小写板块映射（`"main" | "chinext" | "star" | "bse"` 及 ETF/可转债豁免印花税与历史分段费率，对齐 [local-213](local-213.md)）；
  - 由 Track 1、Track 2、Wave 2 及 Paper 自动跟跑四处统一消费，并新增跨三端一致性属性测试。
- **执行计划器与盘前风控边界收敛（并入 `local-155` & `local-150`）**：
  - **T+0 隔夜买单余量与 `NoShortSellCheck` 一致化（`local-155`）**：`ExecutionPlanner` 对所有结算周期品种（含 `settlement_days == 0` 的 T+0 ETF 与可转债）统一按早盘已交收可用数量 `available_quantity` 限制当日计划卖出上限，将隔夜受参与率限制尚未成交的买单余量推迟至成交次日再规划卖出并写入显式执行诊断，彻底消除 `NoShortSellCheck` 盘前整笔误拒清仓单。
  - **最小调仓门槛、同日整手+零股合并申报与零股负现金保护（`local-150`）**：在 `AllocationRebalanceBlock` / 执行计划器支持可选最小调仓金额或权重差门槛（抑制仅因手续费扣减净值或极小价格漂移触发的 1–13 股碎单调仓）；将同一标的同日的整手与零股减仓/清仓合并为单笔卖单（消除拆两笔付双倍 ¥5 最低佣金）；在低可用现金卖出碎单时增加税费高于成交额的保护（禁止产出负可用现金）。
- **统一 `PositionLot` 持仓批次模型与配股事件接入 Track 2**：在 `ditto_portfolio` 建立对标 Beancount / Portfolio Performance 的不可变内存批次投影 `PositionLot(lot_id, instrument_id, ticker, acquired_date, shares, total_cost_cny, cum_taxable_div_per_share)`（同时服务本批配股、S4C 债转股成本结转与 [local-216](local-216.md) `财税〔2015〕101号` FIFO 红利税）；衔接 [local-215](local-215.md) D3.1 `eltdx` `xdxr` 配股识别接入 Track 2 撮合器，在除权登记日按实持仓计算现金扣款（不足现金时按可配整手参与并记录放弃部分）与新增批次入账。
- **真宏观 Regime 滤网**：将中国宏观数据湖指标（沪深 300 ERP 历史分位、中美 10Y 利差与全市场 MA20 宽度）封装为纯因果 `MacroRegimeEvaluator`，供 `risk_on_only` 与 `defensive_cash` 在 Track 1 / Track 2 / Wave 2 三端同源调用；历史缺数日按显式 `fallback` 标注退化并禁止前视。

### 2. 批次 `S4B` — 真联合资金池 Track 2 轧差回测与批量冷启动
- **联合资金池回测架构升级**：
  - **历史信号自动补齐**：当组合在回测区间内无预存 `eod_signal_packages` 时，按各成员 `StrategySpecV3` 与对应调仓日历实时生成 PIT 目标权重矩阵（复用 `StrategyDecisionCore`）。
  - **真实动态成员配权**：计算各成员滚动因果历史收益序列，传给 `inverse_vol` 与 `risk_parity` 权重求解器（不再传 `None` 退化等权），并遵循 `rebalance_sync_mode`（`unified` / `independent` 错峰结转）。
  - **A 股写实未复权撮合**：组合撮合层改用未复权开/收盘价执行 100 股手数取整，独立记录分红现金、送转股本、T+1 卖出冻结、涨跌停拦截、停牌顺延及 ETF 免印花税，消除高复权价标的误跳过问题。
  - **期货保证金与展期真实性**：`FuturesHedgeConfig.margin_ratio` 真实锁定组合现金池中的保证金份额（扣除后剩余自由现金才参与股票建仓与 GC001 生息），在亏损触发维持保证金线时记录追保事件；合约展期日读取真实主力/次主力期货合约收益差而非用现货收益代替。
- **批量冷启动引擎统一（对齐 `2010` 物理起点 + `2008–2009` 财报基期）**：将 Web `/system` 后台冷启动动作切向 `LakeV2Runtime.bootstrap`（自动前置执行交易日历与全市场主表引导，默认物理起点 **`start_year=2010`** 并自动预拉 `2008–2009` 8 个财报基期季度，各表按 `LakeDatasetSpec.available_from` 自动截断，通过共享进度状态表实时向前端回报每张表进度与错误）；将 CLI 默认冷启动表集扩展对齐至全量规范表（经 [local-217](local-217.md) 拆表规范化后共 27 张基础表 + `S4C` 新增 2 张 = 29 张物理表）。

### 3. 批次 `S4C` — 29 表数据湖扩展、转债 `PositionLot` 对账/指纹去重闭环与 SDK/安全加固
- **数据湖 29 表 `LakeFieldContract` 注册（严格遵循 [全栈命名规范](../../architecture/naming-schema-and-api-standards.md) 与 [数据手册 v3.1](../../../packages/data/docs/data-manual.md)）**：
  - 新增 **`cb_bars_daily`** Schema 及 Tushare `cb_basic`/`cb_daily`/`cb_call`/`cb_share` 抓手（显式请求非默认隐藏列 `bond_value,bond_over_rate,cb_value,cb_over_rate` 并经 `LakeFieldContract` 标准化为英文列 **`pure_bond_value`、`pure_bond_premium_rate`、`conversion_value`、`conversion_premium_rate`**，溢价率乘 `0.01` 存 `0..1` 小数；在因子/选股面板暴露 `cb.raw_close` 支撑双低公式 `cb.raw_close + 100 * cb.conversion_premium_rate`），同步将可转债注册入 `reference.sqlite` `instrument_master`（`asset_class="cb"`，`min_buy_qty=10, buy_step_qty=10, settlement_days=0`）。
  - 新增 **`rate_exchange_repo_daily`**（取代写死单代码的 `rate_repo_gc001_daily`）Schema 及 Tushare **`repo_daily`** 抓手（同时提取上交所 `204001.SH` `GC001` 与深交所 `131810.SZ` `R-001` 的 `close` 与真实加权收益率，标准化为 **`weighted_avg_rate`** 乘 `0.01` 存 `0..1` 小数）。
  - 两张新表完整纳入 Data Lake v2 水位、Arrow 血缘元数据、DQ 隔离、波次调度与 `LakeQueryService` PIT 门控；遇到积分权限受限时严格按 L3 降级不阻断股票/ETF 主线。
- **转债强赎、交割单行指纹幂等去重与债转股 `PositionLot` 成本结转闭环**：
  - 修正可转债强赎 30 日窗口触发计数，严格排除 `trade_date < convert_start_date` 以及落在发行人不强赎公告承诺期（`call_waiver_until`）内的交易日。
  - 联合资金池回测自动从 `rate_exchange_repo_daily` 注入真实日利率至逆回购现金生息引擎（缺数日显式回退并标注）。
  - 扩展同花顺/通用交割单导入引擎（对标 Portfolio Performance 导入工作流）：① 对每一条解析出的交割记录计算确定性内容指纹 `row_fingerprint = sha256(account_id, trade_date, ticker, business_type, shares, price, gross_amount, contract_no)`，在预览（`/statement-imports/preview`）与正式入账时自动识别并幂等跳过已存在指纹行，杜绝跨月重叠导出重复记账；② 对于“债转股”双腿事件（`TRANSFER_OUT` 转债扣减 + `TRANSFER_IN` 正股转入），通过 `transfer_pair_id` 将被转股转债 `PositionLot` 的历史账面成本精确结转至新生成的正股 `PositionLot`（零现金流变动），同时继续严拒普通买卖的零价异常。
- **开放研究 SDK 入口与外部信号安全**：暴露 `ditto.research` 顶层导入包（重新导出零 DI 研究 SDK 公共 API，严格遵循 `tach` 边界不引入反向依赖）；在外部信号注册服务增加可配置允许根目录（默认 `state_root/external_signals` + 显式 env 白名单），拒绝越界绝对路径或 `..` 遍历；更新 `PRODUCT.md` 与 `DESIGN.md` 对齐 29 表与最终架构现状。

## Testing Decisions

- **好测试的标准**：面向定量不变量、多端一致性与真实数据契约编写端到端测试，所有时间序列变更必须附带未来哨兵测试（`@pytest.mark.pit`）。
- **复用高层接缝**：
  - **接缝 1（后端 PIT / 数学 / 多资产引擎测试）**：
    - `StrategyDecisionCore` 三端一致性测试（相同输入下 Track 1、Track 2、Wave 2 在单票裁剪、行业上限、费率与宏观滤网行为一致）；
    - 执行计划器回归测试：T+0 ETF 隔夜部分成交买单 + 次日目标归零零拒单且余量显式递延（`local-155`），最小调仓门槛过滤微小手续费漂移、同日整手+零股合并单笔佣金及低现金碎单零负现金（`local-150`）；
    - 配股事件对 Track 2 股本与现金守恒测试；
    - 联合资金池回测端到端测试：无预存信号包自动生成、验证 `inverse_vol`/`risk_parity` 权重与等权产生真实差异、高复权因子（如 `adj_factor=15`）股票不被跳过、ETF 免印花税、期指 `margin_ratio` 真实扣减可用现金并减少 GC001 计息基数、读取 `repo_gc001_daily` 真实利率；
    - `cb_daily` 强赎计数在转股期前与不强赎承诺期内归零测试；
    - 同花顺含可转债买卖及债转股双腿 Excel 交割单端到端解析与账本守恒测试；
    - 外部信号路径遍历拦截测试与 `import ditto.research` 冒烟测试。
  - **接缝 2（OpenAPI 与单进程冷启动集成测试）**：验证 Web 批量冷启动在空临时库上自动初始化日历与 `instrument_master` 并正确推进 28 表进度，以及新增/扩展契约向后兼容。
  - **接缝 3 & 4（Web 单元测试与 Playwright E2E）**：验证多策略组合工作台在新建无历史信号组合上直接触发联合回测并展示真实保证金/GC001/轧差结果。
- **先例参考**：复用 `packages/backtest`、`packages/application` 既有 `test_a4b_*` / `test_a1b_*` 回归套件及 `task pit` / `task check-contract`。

## Out of Scope

- 严守不连接券商实盘自动下单红线（保持离线篮子导出 + 交割单/快照对账模式）。
- 不引入重型在线 ML 训练框架（PyTorch/LightGBM 等继续由用户外部脚本经 `ditto.research` + `ext.<name>` 协议接入）。
- 不涉及前端 V15 空间架构大重构（归属 [local-202](local-202.md) 与 [local-203](local-203.md)）。

## Further Notes

### 逐批次原子执行清单与量化退场门

| 批次 | 核心执行步骤 | 量化退场门（Exit Criteria） |
|---|---|---|
| **`S4A`** | 1. 在策略/组合无 I/O 领域边界落地 `StrategyDecisionCore`：统一 `min_weight` 过滤、`max_single_weight` 裁剪余量再分配、`max_industry_weight` 申万一级上限、60 日滚动风险平价窗口及全市场历史分段费率/板块映射（主板/创业板/科创板/北交所/ETF）<br>2. 将 Track 1、Track 2、Wave 2 与 Paper 自动跟跑四处统一切入 `StrategyDecisionCore`，移除重复手写配权与硬编码费率；在 `target_diff.py` 收敛 T+0 隔夜未成交买单按早盘 `available_quantity` 限卖（`local-155`）、增设最小调仓门槛并合并同日整手+零股卖单消除双倍最低佣金与碎单负现金（`local-150`）<br>3. Track 2 撮合接入历史配股（rights issue）除权除息、现金扣减（不足不产负现金）与新增股本入账<br>4. 落地纯因果 `MacroRegimeEvaluator`（消费湖内 CSI300 ERP 分位 + 中美 10Y 利差 + MA20 市场宽度），替换 `risk_on_only` 与 `defensive_cash` 占位逻辑并显式披露退化口径 | - 三端一致性测试：相同输入下 Track 1 / Track 2 / Wave 2 权重偏差 `< 1e-9`、行业上限与费率 100% 一致<br>- Track 2 执行与配股测试：T+0 隔夜余量清仓 0 盘前误拒、同日整手+零股单笔计佣、现金 + 持仓总价值与股本严格守恒且现金非负<br>- `@pytest.mark.pit` 未来哨兵：改未来宏观值不改变历史切换日<br>- `task arch-check`（`tach` 0 违规）全绿 |
| **`S4B`** | 1. 升级 `simulate_joint_cash_backtest`：<br>   - 无预存 `eod_signal_packages` 时按各成员 `StrategySpecV3` 实时生成历史 PIT 目标权重（消除新建组合 422）<br>   - 传入成员因果历史收益序列，使 `inverse_vol`/`risk_parity` 真实生效（告别 `return_series=None` 退化等权）<br>   - 切换为**未复权实价**做 100 股手数取整，完整接入 A 股 T+1、涨跌停拦截、停牌顺延、现金分红与 ETF 豁免印花税<br>   - 期货 Beta 对冲真实按 `margin_ratio` 从现金池锁定保证金（扣减股票/GC001 可用现金）、盯市追保告警并按主/次主力价差计入展期损耗<br>2. 重构 Web `/system` 后台冷启动动作切向 `LakeV2Runtime.bootstrap` 批量按年引擎（自动前置初始化交易日历与 `instrument_master`），保留逐表异步进度回报；同步对齐 CLI 默认冷启动全表范围 | - 新建 0 历史信号的 2 策略组合一键跑通联合回测<br>- `risk_parity` 权重与等权产生可验证差异；高复权因子（`adj_factor=15`）标的正常建仓不被跳过；ETF 印花税为 0<br>- 期指保证金真实压降 GC001 生息本金与可用现金<br>- 空白临时目录验证 Web 批量冷启动自动种日历与主表并完成进度回读 |
| **`S4C`** | 1. 数据湖多资产扩表（遵循 `LakeFieldContract` 标准英文命名）：新增 `cb_bars_daily`（标准化列 `conversion_value,conversion_premium_rate,pure_bond_value,pure_bond_premium_rate` + `convert_start_date,call_waiver_until`，注册可转债进 `instrument_master` `asset_class="cb"`）与 `rate_exchange_repo_daily`（Tushare `repo_daily` 提取 `204001.SH` `GC001` 与 `131810.SZ` `R-001` 的 `weighted_avg_rate` `0..1` 小数），纳入波次、Arrow Metadata、DQ、冷启动与权限不足 L3 降级<br>2. 修正可转债强赎 30 日窗口满 15 日计数（严格门控转股期后，遇不强赎公告归零）；联合回测优先消费 `rate_exchange_repo_daily` 真实日利率<br>3. 落地交割单确定性行指纹幂等去重与 Dry-Run Diff 预演，贯通可转债买卖与基于 `PositionLot` 成本结转的债转股双腿事件（`TRANSFER_OUT` + `TRANSFER_IN`）<br>4. 暴露顶层 `ditto.research` SDK 导入入口；为外部信号 `file_path` 增加根目录白名单校验防遍历；刷新 `PRODUCT.md` 与 `DESIGN.md` | - 新增 `cb_bars_daily` / `rate_exchange_repo_daily` Schema/Arrow Metadata/DQ/PIT/冷启动全绿（含估值列非空率 $\ge 98\%$），无积分时 L3 降级不阻断主线<br>- 转债强赎计数在转股期前与不强赎期内恒为 0；逆回购回测真实采用湖内日利率<br>- 重叠交割单二次导入 100% 幂等跳过 0 重复记账，债转股批次成本与账本严格守恒<br>- `import ditto.research` 冒烟 + 越界路径遍历拒绝测试全绿<br>- 后端全套件与 4 项 90% 覆盖率全绿，后端综合评分达 **95+ / 100** |

- **数据迁移与 Schema 授权提示**：`S4C` 新增 `cb_bars_daily` 与 `rate_repo_gc001_daily` 为增量 Parquet Schema（不破坏既有数据湖分区）；若 `reference.sqlite`（`instrument_master` 约束）或 `workstation.sqlite` / `lake_catalog.sqlite`（[ADR 0024](../../adr/0024-five-domain-storage-layout-three-sqlite-and-metadata-retirement.md) 三纯净 SQLite）需版本升级，严格遵循 `PRAGMA user_version` 顺序迁移并在改动前核对精确变更清单。
