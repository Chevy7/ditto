# local-204 · Stage S4：真多资产（39 表正交数据湖 `cb_bar_daily` + `rate_exchange_repo_daily`）、LEAN 五段式策略同源核心、真联合资金池轧差回测与 `PositionLot` 对账闭环

- 本地 ID：`local-204`
- 状态：`ready-for-agent`
- 标签：`ready-for-agent`
- 负责人：未认领
- 父票：无（全量清零总纲 Stage S4，见 [总纲蓝图](../../plans/2026-12-17-ditto-v15-craft-and-sota-final-closure-roadmap.md)）
- 权威规范：[全栈命名、Schema、API 与深模块规范](../../architecture/naming-schema-and-api-standards.md) · [数据平台权威手册](../../../packages/data/docs/data-manual.md) · [PIT 安全契约](../../../.agents/skills/ditto-pit-safety/references/pit-contract.md)
- 关联：`local-150`（并入 `S4A`） · `local-155`（并入 `S4A`） · `local-215`（已核销） · `local-217`（已核销） · `local-218`（已核销） · `local-219`（已核销） · [local-221](local-221.md)（Phase G5 数据层 34 表分品类三层正交解耦、64 单数 `STRICT` SQLite 表含预建 `reference.cb_profile`、`AlignedLakeReader` 双协议） · [local-222](local-222.md)（Phase G6 摄取韧性、`C0–C3` 分级、DAG 硬阻断、AST 信号门，已吸收原 `S4B` Web `/system` 批量冷启动统一） · [local-223](local-223.md)（Phase G7 可观测性与依赖纯化） · [local-224](local-224.md)（Phase G8 跨市场多品类 37 表 OHLC 补齐与实时六组看板） · [local-216](local-216.md)（Stage S5 个人实盘决策信任闭环） · [ADR 0020](../../adr/0020-point-in-time-by-business-time-only.md) · [ADR 0021](../../adr/0021-lean-two-tier-data-lake-and-quant-platform-simplification.md) · [ADR 0024](../../adr/0024-five-domain-storage-layout-three-sqlite-and-metadata-retirement.md)
- Blocked by：[local-221](local-221.md)、[local-222](local-222.md)、[local-223](local-223.md)、[local-224](local-224.md)（严格排在 Phase G5–G8 存储/时间拓扑纯化、摄取自愈、可观测性瘦身与跨市场多品类 37 表收官之后推进，直接基于 37 表正交底座、`AlignedLakeReader`、`reference v3`、`workstation v7` 单数表与零 OTel 纯净栈一次写对，消除跨栈合并冲突与二次数据库重建）
- 创建：2026-12-17 · 更新：2026-12-22
- GitHub 同步：无

---

## Problem Statement

PR #68（Apex SOTA）与 Phase G1–G3（`local-217..219`）奠定了五域存储、`InstrumentMicrostructure`、AIP-140 `/api/v1` 契约及因子/优化基础，随 Phase G5–G8（[local-221](local-221.md)–[local-224](local-224.md)）完成 37 表分品类三层正交存储、`AlignedLakeReader` 与 CLI/Web 批量冷启动自愈统一后，后端在**策略三端同源、真联合资金池 Track 2 轧差回测、39 表多资产真实数据贯通与交割单批次对账**四个核心量化能力上仍存在必须闭合的缺口：

1. **缺少共享策略决策核心与执行计划器边界收敛（三端语义持续漂移）**：
   - 原规划的 `StrategyDecisionCore` 尚未落地，导致 Track 1 向量化、Track 2 事件引擎、Wave 2 晚间实盘信号与 Paper 自动跟跑在单票权重上限裁剪余量分配、`min_weight` 过滤、申万一级行业上限、60 日滚动风险平价窗、历史分段交易费率、板块映射及配股事件处理上各自为战；
   - 执行计划器 `target_diff.py` 与盘前 `NoShortSellCheck` 对 T+0 品种（ETF/可转债）隔夜未成交买单余量口径不一，导致清仓卖单被盘前整笔误拒（`local-155`），且缺少最小调仓门槛、同日整手与零股被拆成两笔卖单计双倍 ¥5 最低佣金及低现金碎单卖出负现金隐患（`local-150`）；
   - `macro_regime_filter` 仍为占位近似，尚未通过 `AlignedLakeReader` 消费 `rate_cn_yield_daily`、`rate_us_yield_daily`、`fx_bar_daily`（`DXY/USDCNH`）、`idx_valuation_daily` 与 `eq_bar_daily` 构建真因果中国宏观状态机。
2. **多策略联合资金池回测名实不符**：
   - 当前前端标注“联合资金池 Track 2 轧差回测”，但后端 `simulate_joint_cash_multi_strategy` 仅回放已落盘的历史 `eod_signal_package`（新建组合 0 历史信号直接报 HTTP 422）、调用成员配权时传 `return_series=None` 致 `inverse_vol` / `risk_parity` 静默退化为等权、使用**复权价格**做整手取整（导致高复权因子标的如茅台单手超百万元被静默跳过）、缺失 A 股 T+1 / 涨跌停 / 停牌顺延 / 分红送转 / ETF 与转债豁免印花税撮合；
   - 股指期货 Beta 对冲尚未消费 `reference.futures_product` 的权威 `contract_multiplier` / `default_margin_ratio` 从现金池真实扣留保证金，也未基于 `fut_index_basis_daily`（`PK=(instrument_id, trade_date)`）在 `is_roll_day` 计入真实展期基差损耗，且逆回购现金生息恒走 `1.8%` 写死利率。
3. **可转债与交易所逆回购停留在无数据湖孤岛，交割单去重/债转股与研究 SDK 安全待收口**：
   - 37 表数据湖尚缺第 38 表 **`cb_bar_daily`**（可转债日频行情与转股/纯债估值）和第 39 表 **`rate_exchange_repo_daily`**（上交所 `204001.SH` `GC001` 与深交所 `131810.SZ` `R-001` 真实加权年化收益率），且现有 Python 层强赎 30 日满 15 日计数器未结合 `reference.cb_profile.convert_start_date` 与因果门控的 `cb_call` 不强赎承诺期；
   - 同花顺/通用交割单导入在跨月重叠导出时缺乏确定性行指纹幂等跳过与 Dry-Run 差异预演，遇到可转债买卖及“债转股”双腿事件时无法校验正股映射并结转批次成本；
   - 零 DI 研究 SDK（现位于 `ditto_application.processes.research.sdk`）缺少遵循 `tach.toml` 与 `package_hygiene.py` 的简洁同包公开门面 `ditto_application.research`，且外部信号 `ExternalSignalRegistryService` 对 `file_path` 缺乏允许目录白名单解析校验。

> **职责边界整合说明**：原 `local-204 S4B` 中的「Web `/system` 一键批量冷启动切向 `DataLakeBootstrap`」已前移整合入前置票 [local-222](local-222.md) `G6A`（与 `.bootstrap.lock` 礼让锁及季度子检查点同源一次落地），本票 `S4B` 100% 专注联合资金池 Track 2 轧差回测引擎。

---

## Solution

基于 [local-221](local-221.md)（34 表分品类三层正交 Schema、`AlignedLakeReader`、`reference v3` 含预建 `cb_profile`、`workstation v7` 单数表）、[local-222](local-222.md)（`C0–C3` 分级、硬依赖 DAG、AST 信号门与自愈 `DataLakeBootstrap`）与 [local-224](local-224.md)（跨市场多品类 37 表 OHLC 补齐）终局底座，按 **3 个正交原子 PR 批次（`S4A → S4B → S4C`）** 闭合后端多资产与策略同源架构（**全程零二次 SQLite `user_version` 重建**）：

1. **LEAN 五段式 `StrategyDecisionCore`、执行器收敛（`150/155`）、`PositionLot` 配股与真宏观滤网（`S4A`）**：落地零 I/O 纯函数 `StrategyDecisionCore` 统一 Track 1 / Track 2 / Wave 2 / Paper 四端配权、裁剪、费率与微观结构；收敛 T+0 隔夜余量限卖与同日整手+零股合并计佣；建立不可变 `PositionLot` 批次账模型接入 Track 2 配股；基于 `AlignedLakeReader` 落地因果 `MacroRegimeEvaluator`。
2. **真多策略联合资金池 Track 2 轧差回测引擎（`S4B`）**：支持无预存 `eod_signal_package` 时按成员 `StrategySpec` 实时生成历史 PIT 目标权重、真实 60 日因果滚动 `inverse_vol` / `risk_parity`、未复权实价 + `InstrumentMicrostructure` 写实 A 股/ETF 撮合，以及消费 `reference.futures_product` + `fut_index_basis_daily` 的期货真实保证金占用、追保预警与展期基差损耗。
3. **39 表多资产数据湖（`cb_bar_daily` + `rate_exchange_repo_daily`）、因果强赎、交割单指纹幂等去重/债转股成本结转与 `ditto_application.research` 安全收口（`S4C`）**：填充 `reference.instrument`（`cb`/`repo`）与 `reference.cb_profile`，落地纯 `instrument_id` 单数事实表 `cb_bar_daily` 与 `rate_exchange_repo_daily`（共 `37 + 2 = 39` 表，完整纳入 `C1/C2` 治理、AST 信号门与 `calendar_hole_audit`），打通回测真实逆回购日利率、复用 `ledger_event.idempotency_key` 的零迁移交割单行指纹去重与债转股 `PositionLot` 成本结转，暴露 `ditto_application.research` 门面并加固外部信号路径白名单。

---

## User Stories

### A. 共享 `StrategyDecisionCore`、执行计划器收敛、`PositionLot` 配股与真宏观滤网（`S4A`）
1. 作为量化策略研究者，我希望 Track 1 向量化初筛、Track 2 事件回测、Wave 2 晚间实盘信号与 Paper 自动跟跑共同调用同一个零 I/O `StrategyDecisionCore`，在 `min_weight` 过滤、`max_single_weight` 裁剪余量再分配、`max_industry_weight` 申万一级（`'sw_pit'`）行业上限、60 日风险平价滚动窗、历史分段交易费率与板块微观结构（`"main" | "chinext" | "star" | "bse"` + ETF/可转债免印花税）上口径 100% 一致。
2. 作为交易 T+0 ETF 与可转债的投资者，我希望执行计划器统一按早盘已交收可用数量 `available_quantity` 限制当日卖出上限（将隔夜未成交买单余量显式递延至次日），同时支持最小调仓门槛、将同标的同日整手与零股合并为单笔卖单（仅计一次 ¥5 最低佣金）并拦截税费高于成交额的碎单负现金（闭合 `local-155` & `local-150`）。
3. 作为 A 股长周期策略回测者，我希望建立不可变 `PositionLot` 批次持仓模型并将历史配股（rights issue）除权、现金认购扣款（不足现金按可配整股参与，零负现金）与新增批次入账完整接入 Track 2 撮合引擎。
4. 作为宏观择时策略研究者，我希望 `macro_regime_filter`（`risk_on_only` 与 `defensive_cash`）通过窄协议 `AlignedLakeReader.query_aligned` 真实消费 `rate_cn_yield_daily`（中债 10Y `CN10Y`）、`rate_us_yield_daily`（美债 10Y `US10Y`）、`idx_valuation_daily`（沪深 300 ERP 分位）与 `eq_bar_daily`（全市场 MA20 宽度），在早期缺数窗口显式降级为 `breadth_only_fallback` 并披露。

### B. 真多策略联合资金池 Track 2 轧差回测（`S4B`）
5. 作为多策略组合管理者，我希望新建由 2–5 个策略组成的 `StrategyPortfolio` 后，即便 `workstation.sqlite` 的 `eod_signal_package` 表尚无历史信号包，也能一键运行联合资金池回测——由系统按各成员 `StrategySpec` 在历史区间内严格 PIT 生成目标权重再统一轧差。
6. 作为多策略组合管理者，我希望联合资金池回测真实计算各成员过去 60 个交易日的因果收益序列驱动 `inverse_vol` 与 `risk_parity` 滚动配权，并严格遵守 `rebalance_sync_mode`（`unified` 同步调仓 / `independent` 错峰袖套漂移）。
7. 作为 A 股实盘组合管理者，我希望联合资金池撮合层严格使用 `eq_bar_daily` / `etf_bar_daily` 的**未复权实价**配合 `InstrumentMicrostructure.round_order_quantity` 取整，并完整执行 T+1 卖出冻结、涨跌停拦截、停牌顺延、`query_active_events` 分红送转与 ETF 免印花税。
8. 作为启用股指期货（`IF`/`IH`/`IC`/`IM`）Beta 对冲的组合管理者，我希望回测引擎读取 `reference.futures_product` 的权威合约乘数与保证金率，从组合单一现金池真实冻结期货保证金（相应扣减股票可用买盘与逆回购生息本金）、每日盯市检测维持保证金追保告警，并在 `fut_index_basis_daily.is_roll_day` 计入真实展期基差损益。

### C. 39 表多资产数据湖（`cb_bar_daily` + `rate_exchange_repo_daily`）、交割单指纹/债转股与研究 SDK 安全（`S4C`）
9. 作为多资产个人投资者，我希望遵循 [local-221](local-221.md) 三层正交与全栈单数规范，将可转债与交易所逆回购注册进 `reference.instrument`（`asset_class IN ('cb', 'repo')`），将可转债静态合约条款写入 `reference.cb_profile`（零冗余进日线表），并在数据湖正式新增第 38 表 **`cb_bar_daily`** 与第 39 表 **`rate_exchange_repo_daily`**（纯 `(instrument_id, trade_date)` 主键，完整纳入 [local-222](local-222.md) `C2`/`C1` 分级、DAG、冷启动、`calendar_hole_audit` 与无积分 `L3` 降级）。
10. 作为可转债双低策略研究者，我希望强赎预警“30 交易日满 15 日触发计数”严格门控在 `trade_date >= cb_profile.convert_start_date` 之后，且发行人“不行使提前赎回权”公告承诺期（`active_call_waiver_until`）严格经公告 `available_date <= trade_date` 因果门控（零前视回填），承诺期内计数归零、期满重新从 0 起算，并在因子 DSL 暴露 `cb.raw_close`、`cb.double_low`、`cb.call_trigger_days_30d`。
11. 作为闲置现金管理者，我希望联合资金池与策略回测中的逆回购现金生息优先通过 `AlignedLakeReader` 读取 `rate_exchange_repo_daily`（上交所 `204001.SH` `GC001` / 深交所 `131810.SZ` `R-001`）的 `weighted_avg_rate`（`0..1` 小数，遵循周四 3 天 / 周五 1 天占款规则），仅在缺数日回退默认利率并显式标注真实覆盖率。
12. 作为多次导出重叠区间同花顺/券商交割单的实盘投资者，我希望导入引擎基于确定性行内容指纹映射 `ledger_event.idempotency_key = "stmt:{row_fingerprint}"`（零新增 SQLite 迁移即可在预览与正式入账时 100% 幂等跳过已导入成交行），并对“债转股”业务对照 `cb_profile.underlying_instrument_id` 生成配对 `TRANSFER_OUT` + `TRANSFER_IN`（共享 `transfer_pair_id`），经 `PositionLot` 无损结转转债账面成本、重置正股持股起算日且保持零现金流变动。
13. 作为在 Jupyter/Marimo 中研发外部 ML 信号的量化研究员，我希望通过符合 `tach.toml` 与 `package_hygiene.py` 规范的同包门面 `from ditto_application.research import ResearchClient, open_research_client` 开箱即用零 DI 研究 SDK，同时 `ExternalSignalRegistryService` 强制校验 `file_path.resolve()` 落在白名单根目录内，彻底阻断路径遍历与软链越界。

---

## Implementation Decisions（详细技术规格）

### 1. 批次 `S4A` — LEAN 五段式 `StrategyDecisionCore`、执行器收敛（`150/155`）、`PositionLot` 配股与真宏观滤网

1. **对标 QuantConnect LEAN 五段式零 I/O `StrategyDecisionCore`**：
   - 在无循环依赖的策略/组合领域边界定义纯函数管道：`UniverseMask -> AlphaRanker -> PortfolioConstructor -> RiskClamp -> TargetDiffExecutionPlanner`（通过 `tach.toml` `[[interfaces]]` 显式暴露，直接消费 `ditto_kernel.InstrumentMicrostructure` 与 `round_order_quantity`）：
     - **目标权重后处理确定性顺序**：`min_weight` 裁剪 → `max_single_weight` 迭代封顶（超额余量按策略配置在未触顶合格标的中等比再分配或留存现金）→ `max_industry_weight` 申万一级（默认 `'sw_pit'`）封顶 → `cash_target` 归一化守恒；
     - **风险平价滚动窗统一**：统一截取评估日前最近 `60` 个有效交易日（`.tail(60)`）因果协方差；
     - **历史分段交易费率与板块微观结构统一**：按规范小写 `BoardCode`（`"main" | "chinext" | "star" | "bse"`）与 `asset_class`（`"stock" | "etf" | "cb"`）统一计算佣金（含最低佣金门槛）、历史分段卖出印花税（A 股 2023-08-28 减半切换；ETF 与可转债 0 印花税）及过户费；
     - Track 1 向量化、Track 2 事件引擎、Wave 2（`wave2_signal_automation.py`）与 Paper 自动跟跑四处统一切入 `StrategyDecisionCore`，删除散落的重复配权与硬编码费率。
2. **执行计划器与盘前风控边界收敛（闭合 `local-155` & `local-150`）**：
   - **T+0 隔夜买单余量限卖一致化（`local-155`）**：`target_diff.py` 对包含 `settlement_days == 0`（T+0 ETF、可转债）在内的全部品种，统一以早盘已交收可用持仓 `available_quantity` 作为当日卖单股数硬上限；对前日受参与率限制未成交的隔夜买单余量不再计入当日可卖基数，写入显式递延诊断 `deferred_unfilled_buy_remainder_shares`，根除 `NoShortSellCheck` 盘前整笔误拒清仓单；
   - **最小调仓门槛、同日整手+零股合并单笔申报与碎单负现金保护（`local-150`）**：支持可选 `min_rebalance_notional_cny` / `min_rebalance_weight_delta`（抑制仅因手续费净值微跌触发的 1–10 股碎单）；将同一 `instrument_id` 同日的整手减仓与零股清仓合并为**单一卖单**（避免拆单付双倍 ¥5 最低佣金）；当低现金账户卖出极小零股且预计最低佣金/规费高于成交总额时，自动跳过或按零净负现金边界保护，严禁产出负可用现金。
3. **不可变 `PositionLot` 持仓批次模型与 Track 2 配股闭环**：
   - 在 `ditto_portfolio` 定义对标 Beancount / Portfolio Performance 的不可变内存批次结构：
     ```python
     @dataclass(frozen=True, slots=True)
     class PositionLot:
         lot_id: str
         instrument_id: int
         ticker: str
         acquired_date: date
         shares: Decimal
         total_cost_cny: Decimal
         cum_taxable_div_per_share: Decimal = Decimal("0")
     ```
     统一支撑本批配股、`S4C` 债转股成本结转及 [local-216](local-216.md) `D2` `财税〔2015〕101号` FIFO 持股期限红利税清算；
   - 衔接 `eltdx` / 公司行为配股事件接入 Track 2 撮合器：在股权登记/除权日按实持仓与配股价扣减可用现金（现金不足时按可认购最大整股参与并记录放弃认购股数，绝不透支现金），生成新 `PositionLot`（`acquired_date = ex_date`）入账。
4. **基于 `AlignedLakeReader` 的真因果宏观滤网（`MacroRegimeEvaluator`）**：
   - 严格注入 [local-221](local-221.md) 窄协议 **`AlignedLakeReader`**（物理禁绝调用 `RawLakeReader.query`）：
     - 从 `rate_cn_yield_daily`（`POST_CLOSE`）读取中债 10Y（`ticker == 'CN10Y'`）收益率；
     - 从 `idx_valuation_daily`（`NEXT_PRE_OPEN`）读取沪深 300 `pe_ttm` 合成 `ERP = 1 / pe_ttm - cgb_10y` 的滚动因果历史分位；
     - 从 `rate_us_yield_daily`（`max_staleness=15d`）读取美债 10Y（`ticker == 'US10Y'`）收益率合成中美 10Y 利差；
     - 从 `eq_bar_daily`（`POST_CLOSE`）计算全市场活跃股 `close > MA20` 宽度比率；
   - 输出确定性 `risk_on | neutral | risk_off` 状态及特征快照供 `risk_on_only` / `defensive_cash` 三端同源消费；早期历史若宏观序列缺失则显式标记 `regime_mode="breadth_only_fallback"`。

---

### 2. 批次 `S4B` — 真多策略联合资金池 Track 2 轧差回测引擎

1. **无预存信号包自动 PIT 生成**：
   - 查询 `workstation.sqlite` 单数表 `strategy_portfolio`、`strategy_portfolio_member` 与 `eod_signal_package`：当请求区间 `[start_date, end_date]` 内缺失预存信号包时，按各启用成员的 `StrategySpec`（读自 `strategy_spec`）与调仓频率通过 `FactorPanelBuilder`（`AlignedLakeReader`）+ `StrategyDecisionCore` 实时生成逐调仓日 PIT 目标权重矩阵，彻底消除新建组合 HTTP 422。
2. **真实 60 日因果成员配权与错峰同步模式**：
   - 在每个组合再平衡时点 $t$，截取各成员在 `[t-60, t-1]` 的因果模拟日收益序列传入 `compute_strategy_member_weights`，使 `inverse_vol` 与 `risk_parity` 真实生效（禁止传 `return_series=None` 静默退化等权）；完整兑现 `rebalance_sync_mode="unified" | "independent"` 袖套权重漂移与跨策略买卖内部轧差（节省双边冲击成本与印花税）。
3. **未复权实价 + A 股写实撮合**：
   - 撮合层统一读取 `eq_bar_daily` / `etf_bar_daily` 未复权 `open` / `close`、`up_limit` / `down_limit`、`is_suspended`，结合 `InstrumentMicrostructure.round_order_quantity` 执行整手/科创板 `200+1`/北交所 `100+1` 取整；通过 `AlignedLakeReader.query_active_events` 注入 `corp_dividend_events` / `etf_dividend_events`（`~is_cancelled`, `stage=='实施'`）处理除权日现金派息与送转拆合，并严格执行 T+1 卖出冻结、一字涨跌停拒单/停牌顺延及 ETF 免印花税。
4. **股指期货 Beta 对冲真实保证金冻结与展期基差损益**：
   - 从 `reference.futures_product`（`reference v3`）读取目标对冲品种（`IF`/`IH`/`IC`/`IM`）的 `instrument_id`、`spot_instrument_id`、`contract_multiplier` 及 `default_margin_ratio`（策略显式配置 `FuturesHedgeConfig.margin_ratio` 时覆写）；
   - 空头名义市值所需的期货保证金从组合现金池真实冻结为 `locked_futures_margin_cny`（自由可用现金 `free_cash = total_cash - locked_futures_margin_cny` 才允许用于股票建仓与逆回购生息）；每日按 `fut_index_basis_daily`（`PK=(instrument_id, trade_date)`）盯市结算盈亏，触及维持保证金比例时记录 `margin_call_events`，并在 `is_roll_day == True` 计入真实展期基差跳变损耗。

---

### 3. 批次 `S4C` — 39 表正交数据湖（`cb_bar_daily` + `rate_exchange_repo_daily`）、交割单指纹/债转股与 `ditto_application.research` 收口

#### 3.1 Layer 1 + Layer 2/3：第 38、39 表精确三层正交契约（零 SQLite `user_version` 迁移）

- **Layer 1 主数据填充（直接写入 [local-221](local-221.md) `G5A` 已建好的 `reference v3` 表）**：
  - 可转债（Tushare `cb_basic`）：写入 `reference.instrument`（`asset_class='cb'`, `min_buy_qty=10, buy_step_qty=10, settlement_days=0, price_increment=Decimal('0.001')`）并同步填充 **`reference.cb_profile`**（`underlying_instrument_id` 精确绑定正股 `instrument_id`、`par_value=100.0`、`issue_size_cny`、`maturity_date`、`convert_start_date`、`convert_end_date`、`initial_convert_price`、`redeem_trigger_ratio`、`put_trigger_ratio`）；
  - 交易所质押式逆回购：将上交所 `204001.SH`（`GC001`）与深交所 `131810.SZ`（`R-001`）幂等注册入 `reference.instrument`（`asset_class='repo'`）。

| # | 域 | 新版单数规范表名（第 38、39 表） | 物理路径模板 | 波次 | 拓扑与可见相位 | `criticality_tier` / `authority_tier` | 精确主键（PK） | 核心业务列（纯 `instrument_id: Int64`，零 `ticker`/静态列） |
|---|---|---|---|---|---|---|---|---|
| 38 | **CB** | **`cb_bar_daily`** | `cb/bar_daily/{year}.parquet` | `wave1` | `_daily` (`POST_CLOSE`) | `C2` / `statutory_exchange` | `(instrument_id, trade_date)` | `open, high, low, close, pre_close, volume, amount, current_convert_price, conversion_value, conversion_premium_rate, pure_bond_value, pure_bond_premium_rate, active_call_waiver_until, call_status` |
| 39 | **Rate** | **`rate_exchange_repo_daily`** | `rate/exchange_repo_daily/{year}.parquet` | `wave1` | `_daily` (`POST_CLOSE`) | `C1` / `statutory_exchange` | `(instrument_id, trade_date)` | `open_rate, high_rate, low_rate, close_rate, pre_close_rate, weighted_avg_rate, volume, amount` |

- **关键采集、量纲与因果防前视铁律**：
  - `cb_bar_daily`：显式向 Tushare `cb_daily` 请求非默认隐藏估值列 `bond_value,bond_over_rate,cb_value,cb_over_rate`（经 `LakeFieldContract` `strict=True` 映射为 `pure_bond_value, pure_bond_premium_rate, conversion_value, conversion_premium_rate`，两个溢价率乘 `0.01` 存 `0..1` 小数）；关联 `cb_price_chg` 获取当日有效 `current_convert_price`；对 Tushare `cb_call` 赎回/不强赎公告，**必须先按 `available_date = first_trading_day_strictly_after(ann_date)` 折算可见日，仅在 `available_date <= trade_date` 时将当时已知的 `active_call_waiver_until` 与 `call_status` 因果投影至 `trade_date`**（严禁将未来发布的不强赎截止日回填至公告发布前的历史行！）；
  - `rate_exchange_repo_daily`：从 Tushare `repo_daily` 提取 `204001.SH` 与 `131810.SZ`，将原始年化百分数利率统一乘 `0.01` 存 `0..1` 小数（`weighted_avg_rate`、`close_rate` 等）；
  - 两表完整接入 `LakePartitionWriter`（`statistics="full"`, `data_page_size=65_536`）、Arrow Footer 元数据、DQ 规则、`DataLakeDoctor`（`39/39` + `calendar_hole_audit`）、`DataLakeBootstrap`、`extract_strategy_ast_datasets` 及积分受限 `L3_DEGRADE_WITH_BADGE` 降级。

#### 3.2 可转债强赎计数、逆回购真实日利率与交割单指纹/债转股 `PositionLot` 闭环

- **因果可转债双低与强赎 30 日满 15 日计数器**：
  - 在 `FactorPanelBuilder` / `schema_dictionary.py` 暴露 `cb.raw_close`、`cb.conversion_value`、`cb.conversion_premium_rate`、`cb.pure_bond_value`、`cb.pure_bond_premium_rate`、`cb.double_low`（`cb.raw_close + 100.0 * cb.conversion_premium_rate`）及 `cb.call_trigger_days_30d`；
  - 强赎触发计数严格关联 `reference.cb_profile`：① `trade_date < convert_start_date` 期间恒为 `0`；② 当日因果已知 `active_call_waiver_until` 非空且 `trade_date <= active_call_waiver_until` 期间恒归 `0`，且承诺期结束后从第 1 个交易日起重新累计（不跨不强赎承诺期拼接旧计数）。
- **回测逆回购真实日利率注入**：
  - `S4B` 联合资金池与单策略回测闲置现金生息优先读取 `rate_exchange_repo_daily`（默认上交所 `204001.SH` `weighted_avg_rate`，遵循 T+1 交收周四 3 天、周五 1 天占款计息），缺数日显式回退至 `default_annual_rate` 并在回测报告披露真实利率覆盖率。
- **零数据库迁移的交割单行指纹幂等去重与债转股双腿结转**：
  - 对解析出的每行成交记录计算确定性指纹：`row_fingerprint = sha256(f"{account_id}|{trade_date}|{instrument_id}|{business_type}|{shares}|{price}|{gross_amount}|{contract_no_or_row_ord}")`，直接映射为 `workstation v7` `ledger_event.idempotency_key = f"stmt:{row_fingerprint}"`（100% 复用既有 `UNIQUE (account_id, idempotency_key)` 唯一约束，无需修改 SQLite DDL）；
  - `/api/v1/portfolio/accounts/{account_id}/statement-imports/preview` 批量比对既有 `idempotency_key`，清晰返回新增待入账行数、幂等跳过重复行数与异常阻断行；
  - 对“债转股”业务：核验转出转债 `cb_instrument_id` 在 `reference.cb_profile.underlying_instrument_id` 中与转入正股 `stock_instrument_id` 精确匹配，原子写入共享同一 `transfer_pair_id` 的 `TRANSFER_OUT`（扣减转债 `PositionLot`）与 `TRANSFER_IN`（按被扣减转债批次账面总成本等额生成正股 `PositionLot`：`total_cost_cny` 100% 守恒、`cash_delta == 0`、正股批次 `acquired_date = trade_date`、`cum_taxable_div_per_share = Decimal("0")`），同时继续严拒普通买卖的零价异常。

#### 3.3 同包零 DI 研究 SDK 门面与外部信号路径白名单安全

- **遵循 `impact_scope.py` 与 `package_hygiene.py` 的研究 SDK 门面**：
  - 全仓机器门禁要求顶层模块前缀为 `ditto_*`（`impact_scope.py`）且严禁跨包 `__all__` 重导出（`package_hygiene.py`）；因此不新建孤立的 `ditto` 命名空间包，而是在同一 owner 包 `packages/application/src/ditto_application/research/__init__.py` 暴露简洁零 DI 门面 **`from ditto_application.research import ResearchClient, open_research_client`**（仅导出 `ditto_application` 自身定义的门面类与工厂，并在 `tach.toml` `[[interfaces]]` 显式登记）。
- **外部信号文件路径白名单加固**：
  - `ExternalSignalRegistryService.register_file` 强制对输入 `file_path` 执行 `Path(file_path).expanduser().resolve(strict=True)` 并验证 `resolved.is_relative_to(allowed_dir)`（默认允许目录为 `<state_root>/external_signals`，支持环境变量 `DITTO_EXTERNAL_SIGNAL_ALLOWED_DIRS` 追加），对任何 `..` 遍历、软链接逃逸或越界绝对路径直接抛 `FactorValidationError`；在 `/system` 热备说明中提示外部信号目录归属用户自管区；同步刷新 `apps/web/PRODUCT.md` 与 `DESIGN.md` 至 39 表终局口径。

---

## 逐批次原子执行计划与量化退场门（Step-by-Step Execution Plan）

| 批次 | 主要触达模块 / 文件范围 | 有序执行步骤 | 验证命令与量化退场门（Exit Criteria） |
|---|---|---|---|
| **`S4A`**<br>LEAN 五段式 `StrategyDecisionCore` + 执行器 `150/155` + `PositionLot` 配股 + 真宏观滤网 | - `packages/strategy/src/ditto_strategy/`（决策核心与宏观状态机）<br>- `packages/portfolio/src/ditto_portfolio/`（`PositionLot` 批次模型与配权适配）<br>- `packages/execution/src/ditto_execution/target_diff.py`<br>- `packages/backtest/src/ditto_backtest/`（Track 1/2 切入共享核心 + 配股撮合）<br>- `packages/application/src/ditto_application/processes/execution/wave2_signal_automation.py`<br>- `tach.toml` | 1. 落地纯函数五段式 `StrategyDecisionCore`（统一 `min_weight`、`max_single_weight` 再分配、`'sw_pit'` 行业上限、60 日风险平价窗、历史分段费率与 `InstrumentMicrostructure` 板块规则），将 Track 1、Track 2、Wave 2 与 Paper 自动跟跑四端统一切入<br>2. 在 `target_diff.py` 收敛 T+0 隔夜买单余量按早盘 `available_quantity` 限卖并输出递延诊断（`local-155`）；新增最小调仓门槛、同日同标的整手+零股合并单笔卖单及碎单负现金保护（`local-150`）<br>3. 在 `ditto_portfolio` 建立不可变 `PositionLot` 模型，并在 Track 2 撮合器接入历史配股除权、现金扣款（不足按可配整股参与）与新批次入账<br>4. 基于窄协议 `AlignedLakeReader.query_aligned` 实现纯因果 `MacroRegimeEvaluator`（消费 `rate_cn_yield_daily` + `rate_us_yield_daily` + `idx_valuation_daily` + `eq_bar_daily`）替换占位滤网 | - `task pit`<br>- `task arch-check`<br>- `task check`<br>- **退场门**：<br>  1. 跨三端一致性属性测试：同输入下 Track 1 / Track 2 / Wave 2 目标权重偏差 `< 1e-9`、费率 100% 一致<br>  2. T+0 隔夜部分成交次日清仓 `NoShortSellCheck` 0 误拒；同日整手+零股仅计 1 次最低佣金；配股与碎单全程现金 `>= 0` 且净值守恒<br>  3. `@pytest.mark.pit` 未来哨兵：篡改未来收益率/美债/宽度不改变历史宏观切换日；`tach` 0 违规 |
| **`S4B`**<br>真多策略联合资金池 Track 2 轧差回测引擎 | - `packages/backtest/src/ditto_backtest/joint_portfolio_netting.py`<br>- `packages/portfolio/src/ditto_portfolio/strategy_portfolio_netting.py`<br>- `packages/application/src/ditto_application/processes/backtest/`<br>- `apps/backend/src/ditto_apps/api/routes/` & `apps/web/src/features/strategies/` | 1. 升级联合资金池回测编排：当 `eod_signal_package` 无历史记录时，按成员 `StrategySpec` + `StrategyDecisionCore` 实时生成历史 PIT 目标权重（消除新建组合 HTTP 422）<br>2. 计算各成员 `[t-60, t-1]` 因果日收益序列注入 `compute_strategy_member_weights`，激活真实 `inverse_vol` / `risk_parity` 与 `unified` / `independent` 调仓模式<br>3. 组合撮合层切换为 `eq_bar_daily` / `etf_bar_daily` 未复权实价 + `InstrumentMicrostructure.round_order_quantity`，完整接入 T+1、涨跌停、停牌顺延、`query_active_events` 分红送转与 ETF 免印花税<br>4. 接入 `reference.futures_product` 与 `fut_index_basis_daily`：真实冻结 `margin_ratio` 保证金扣减自由现金、盯市追保告警并在 `is_roll_day` 计入真实展期基差损益 | - `uv run --no-sync pytest packages/backtest/tests packages/portfolio/tests packages/application/tests -q`<br>- `task pit`<br>- `task verify-push`<br>- **退场门**：<br>  1. 新建 0 历史信号的 2–3 策略组合一键跑通联合资金池回测<br>  2. `risk_parity` 与 `equal_weight` 产出可验证显著差异；`adj_factor=15` 高复权价股正常按未复权实价建仓不被跳过；ETF 卖出印花税恒为 `0`<br>  3. 期指保证金真实压降股票可买现金与逆回购计息本金，展期日反映真实主/次合约基差 |
| **`S4C`**<br>39 表多资产扩表（`cb_bar_daily` + `rate_exchange_repo_daily`）+ 交割单指纹/债转股 + `ditto_application.research` 安全收口 | - `packages/data/src/ditto_data/{lake,ingestion,quality,reference}/`<br>- `packages/features/src/ditto_features/panel/{panel_builder.py,schema_dictionary.py,external_signals.py}`<br>- `packages/portfolio/src/ditto_portfolio/` & `packages/application/src/ditto_application/commands/account_ledger.py`<br>- `packages/application/src/ditto_application/research/`<br>- `contracts/openapi/` & `apps/web/{PRODUCT.md,DESIGN.md}` | 1. 扩充 `reference.instrument`（`cb`/`repo`）与 `reference.cb_profile` 采集同步；在 `LAKE_DATASET_SPECS` / `LAKE_FIELD_CONTRACTS` / 波次 / 冷启动 / DQ / `DataLakeDoctor` / `extract_strategy_ast_datasets` 注册第 38 表 `cb_bar_daily`（`C2`，因果 `cb_call` `available_date <= trade_date` 门控，暴露 `cb.raw_close` / `cb.double_low` / `cb.call_trigger_days_30d`）与第 39 表 `rate_exchange_repo_daily`（`C1`，`204001.SH` + `131810.SZ` `weighted_avg_rate` `0..1`）<br>2. 实现门控 `convert_start_date` 与因果 `active_call_waiver_until` 的转债强赎 30 日满 15 日计数器；将 `rate_exchange_repo_daily` 真实日利率接入联合/单策略回测逆回购生息<br>3. 落地交割单 `ledger_event.idempotency_key = "stmt:{row_fingerprint}"` 幂等跳过与 `/statement-imports/preview` Diff 预演；基于 `cb_profile.underlying_instrument_id` 实现债转股 `TRANSFER_OUT` + `TRANSFER_IN` 双腿 `PositionLot` 成本结转（零 SQLite `user_version` 变更）<br>4. 暴露同包 `ditto_application.research` 门面并注册 `tach.toml`；在 `ExternalSignalRegistryService` 落地 `resolve()` 目录白名单拦截越界路径；刷新 `PRODUCT.md` / `DESIGN.md` 对齐 39 表 | - `task pit`<br>- `task arch-check`<br>- `task check-contract`<br>- `task verify-push -- --full`<br>- **退场门**：<br>  1. `len(LAKE_DATASET_SPECS) == 39`，`DataLakeDoctor` 39/39 校验全绿，无积分时 `cb_bar_daily` `L3` 降级不阻断主线<br>  2. 转债强赎计数在转股期前与因果不强赎期内恒为 `0`（`@pytest.mark.pit` 验证未来不强赎公告不提前清零历史计数）；回测逆回购真实采用湖内日利率<br>  3. 重叠交割单二次导入 100% 幂等 0 重复记账；债转股双腿总成本守恒且现金流变动为 `0`；`workstation.sqlite` 保持 `user_version == 7`<br>  4. `from ditto_application.research import ResearchClient` 冒烟 + `package_hygiene` + 路径遍历/软链越界拦截测试全绿 |

---

## Testing Decisions

- **好测试的标准**：面向定量金融不变量、跨端同构性与 PIT 因果边界编写高层断言，所有涉及历史行情、宏观、强赎公告与回测的变更必须附带 `@pytest.mark.pit` 未来哨兵单测。
- **收敛至 3 处既有最高层测试接缝（零新增测试接缝）**：
  1. **接缝 1：后端 PIT / 多资产 / 策略同源与账本批次接缝（`ditto_strategy` + `ditto_portfolio` + `ditto_backtest` + `ditto_data`）**
     - `StrategyDecisionCore` 四端一致性测试、`target_diff` `local-155`/`150` 边界回归、`PositionLot` 配股与债转股成本守恒测试、`MacroRegimeEvaluator` 与 `cb_bar_daily` `active_call_waiver_until` 未来哨兵测试、联合资金池无预存信号 + 未复权高价股 + 期指保证金扣减自由现金 + `rate_exchange_repo_daily` 真实计息测试。
  2. **接缝 2：ASGI `/api/v1` 契约与交割单预览/导入集成接缝（`apps/backend` + `contracts/openapi`）**
     - 验证含转债买卖及债转股双腿的同花顺交割单首次预览/入账与重叠区间二次导入 100% 幂等跳过、新建组合直接触发联合回测 API `200/202`、以及 `ExternalSignalRegistryService` 路径白名单拦截。
  3. **接缝 3：架构门禁与前端策略组合工作台接缝（`tach` + `package_hygiene` + `apps/web`）**
     - 验证 `ditto_application.research` 满足 `tach-check`、`package_hygiene` 零跨包重导出与 `impact_scope` 归属推导，前端多策略组合页准确展示保证金占用、逆回购收益与轧差回测报告。
- **先例参考**：复用 `test_a4b_joint_netting_and_multi_asset_unit.py`、`test_a4a_open_research_sdk_and_signals_unit.py`、`test_target_diff_unit.py`、`test_lake_query_service_pit.py` 与 `test_openapi_naming_and_aip140_standards.py`。

---

## Out of Scope

- 严守不连接券商实盘自动下单红线（保持离线指令篮子导出 + 交割单/快照对账工作流）。
- 不引入重型在线深度学习训练依赖（PyTorch / LightGBM 继续在外部环境通过 `ditto_application.research` + 白名单目录 `ext.<name>` 接入）。
- 不在本票重复改造 Web `/system` 冷启动与传输层 AIMD/熔断（已统一收敛至前置票 [local-222](local-222.md) `G6A`）。
- 不触发新的 SQLite `PRAGMA user_version` 整库重建迁移（直接复用 [local-221](local-221.md) 定稿的 `reference v3` `cb_profile` 与 `workstation v7` `ledger_event.idempotency_key`）。
