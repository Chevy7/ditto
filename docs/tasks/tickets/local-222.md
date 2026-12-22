# local-222 · Phase G6：数据摄取全链路韧性、显式依赖拓扑（DAG）、四级重要度分级降级（`C0–C3`）、Web 批量冷启动统一、日历空洞自愈与五维可观测监控闭环

- 本地 ID：`local-222`
- 状态：`ready-for-agent`
- 标签：`ready-for-agent`
- 负责人：未认领
- 父票：无（与 [local-221](local-221.md) 构成 Pre-`v0.1.0` 数据层双璧：`local-221` 解决静态存储模型与 PIT 时间拓扑代数，本票解决动态数据摄取稳定性、CLI/Web 冷启动统一、DAG 依赖一致性、分级降级与自愈监控闭环，作为 [local-204](local-204.md) 推进的前置保障）
- 权威规范：[数据平台权威手册](../../../packages/data/docs/data-manual.md) · [全栈命名、Schema、API 与深模块规范](../../architecture/naming-schema-and-api-standards.md) · [PIT 安全契约](../../../.agents/skills/ditto-pit-safety/references/pit-contract.md)
- 关联：[local-221](local-221.md) · [local-220](local-220.md) · [local-223](local-223.md) · [local-224](local-224.md)（复用本票熔断/空洞自愈与 `C0–C3` 治理框架接入跨市场多品类 37 表） · [local-204](local-204.md)（已吸收原 `S4B` Web `/system` 批量冷启动引擎统一） · [local-216](local-216.md)（为 `Stage S5` `D1`/`D5` 提供同源 `authority_tier`、`data_provenance` 与 AST 单策略依赖解析器） · [ADR 0021](../../adr/0021-lean-two-tier-data-lake-and-quant-platform-simplification.md) · [ADR 0024](../../adr/0024-five-domain-storage-layout-three-sqlite-and-metadata-retirement.md)
- Blocked by：[local-221](local-221.md)（基于 `local-221` 定稿并完成切库的 34 表分品类正交 Schema、`LakeDatasetSpec` 元数据与单数化 `reference v3` / `lake_catalog v2` 落地）
- 创建：2026-12-21 · 更新：2026-12-22
- GitHub 同步：无

---

## Problem Statement

数据层是个人量化工作站最核心的生命线依赖。结合 `2010–2026` 16 年全史回补实机压测与对现有摄取调度、质量门、休眠补跑、信号门及 `/system` 监控源码的全链路审计，确认现行数据摄取体系在**传输稳定性、DAG 依赖一致性、内部空洞检测、数据集分级降级与可观测自愈**五个核心维度上存在 **7 类结构性缺陷**：

1. **传输层静态死并发 + 3 秒极短重试 + 长回补大分区无子检查点 + Web `/system` 冷启动仍走逐日死循环（稳定性与冷启动割裂）**：
   - `TushareClient` 当前采用静态并发信号量，且对瞬态网络错误仅重试 `3 次`（退避共 `1s + 2s = 3 秒`）。在长周期高负载下，上游代理网关偶发一次 `5–10 秒` 连接重置或 `429` 抖动即直接穿透重试导致进程崩溃，且并发线程不会按拥塞信号动态降速（AIMD）；
   - `bootstrap.py` 对单年需 `1,500–2,300` 次请求的稠密大表（`eq_bar_daily`）以“整年”为最小内存事务且无 `--continue-on-error` 隔离，年末最后 5% 遇到一次瞬态断网即丢弃整年已拉数据并阻断后续所有无关表；
   - **Web `/system` 冷启动与 CLI 批量引擎割裂（吸收自原 `local-204 S4B`）**：`SystemOperatorActions._execute_bootstrap`（`system_actions.py:299`）仍逐表调用 `scheduler.run_date_range` 顺序循环且未先初始化 `trading_calendar` 与 `reference.instrument`（在全新空库上直接失败，10 年跨度空转数万次请求），尚未切入按年批量自愈的 `DataLakeBootstrap`；
   - CLI 长回补进程（或 Web 后台冷启动线程）与 `org.ditto.workstation` 定时波次缺乏统一协调锁（`.bootstrap.lock`），共享同一 Token / 出口 IP 时易互撞代理 10 连接红线，迫使人工停启服务。
2. **波次摄取 DAG 存在“血缘倒挂（Lineage Inversion）”与跨波次除权依赖断裂（依赖一致性缺陷）**：
   - **上游失败仍照跑下游衍生表**：`wave_scheduler.py:1036-1039` 在 `_execute_wave_datasets_dag` 中无论上游任务 `status` 是 `"success"` 还是 **`"failed"` / `"empty_suspect"`**，均无条件执行 `completed.add(ds_done)` 解锁下游！导致当 `fin_statement_vintages` 当晚拉取失败时，衍生表 `fin_metric_vintages` 仍基于陈旧报表跑完并推进水位至今日 `status="success"`，制造“衍生表水位新于原始表”的严重血缘假绿；
   - **跨波次除权对账时序倒置**：`eq_bar_daily` 与 `etf_bar_daily` 在 `wave1 (17:30)` 执行复权跳变质检（`quarantine_adj_factor_jumps`）需要对照最新分红除权记录，但 `corp_dividend_events` 与 `etf_dividend_events` 此前被排在 `wave2 (20:15)`，且 `_INTRA_WAVE_DEPENDENCIES` 中的跨波次边在运行时被 `if dep in target_set` 静默丢弃；
   - **无重要度优先级调度**：波次内 `ThreadPoolExecutor` 未按数据集重要度排序，低优先级表可能先占满工作线程与连接令牌。
3. **单标量水位 `latest_business_date` 掩盖“内部交易日空洞（Internal Calendar Holes）”**：
   - `wave_catchup.py:235-259` 的休眠唤醒补跑 `_prior_post_close_catchup` **仅检查最近 1 个前一交易日 `prev_day`**！一旦工作站合盖休眠超过 1 个交易日（例如周二至周四休眠 3 天、周五唤醒），系统仅补跑周四与周五，随即将 `dataset_watermark.latest_business_date` 推至周五——**周二、周三永久缺失成为湖内黑洞，而水位表与 `DataLakeDoctor` 全部显示 `ready / pass`**；
   - 仓内已实现的逐证券会话覆盖审计纯函数 `audit_session_coverage` 未接入日常 `DataLakeDoctor` 与自动补洞闭环。
4. **跨表主从基数失配与历史静默篡改缺少写入熔断**：
   - `EMPTY_SUSPECT` 仅按“单表较昨日行数跌 `>30%`”粗拦：若 `eq_bar_daily` 当日有 `5,100` 只交易股，而 `eq_valuation_daily` 因上游抽风仅返回 `3,700` 只（跌幅 `27.4% < 30%`），会直接写盘导致 1,400 只股票当日估值全 `Null`；
   - `writer.py` 虽计算了 `historical_drift_log`（`rows_removed / rows_modified`），但对非重述 `_daily` 表缺少**已封账历史大批删改熔断**（若上游代理异常返回残缺窗口数据，可能静默洗掉已封账历史行）；按年写入亦缺少跨年边界日（如 `12-31 → 01-02`）复权因子连续性拼接校验。
5. **数据集分级未贯穿全生命周期，且信号门“正则猜依赖 + 全站策略连坐阻断”**：
   - 现有 `LakeDatasetSpec` 仅有单一布尔值 `auxiliary_permission_degradable`，未按资产重要度区分采集顺位、重试预算、备用源切换与告警等级；
   - `signal_gate.py:87-149,298` 用手写字符串前缀猜测策略因子依赖（易漏判/误判），并将全站所有活跃策略的依赖求大并集 `union`——只要策略 B 引用的某张 `C2` 特色表（如筹码分布）当晚故障，**连完全不依赖该表的纯价量策略 A 也会被连坐封死不出信号**。
6. **运维监控缺少“完备性/空洞/陈旧余量/传输拥塞”五维 SLO 视图与一键定点补洞工具**：
   - `/api/v1/system/data-health` 与 `ditto data doctor` 目前只展示单点 `latest_business_date` 与总行数，运维者无法一眼看到“每张表在 `[available_from, as_of]` 内是否有内部空洞日、距离 `max_staleness` 还有几天违约、哪些活跃策略触发了动态升格、当前 AIMD 并发与熔断器处于什么状态”，也缺少一条按缺失日期自动精准修复空洞的 `ditto data heal-holes` 命令。

---

## Solution

对标顶级机构量化数据管线（Man Group ArcticDB、Databento）与现代分布式韧性/数据可观测性工程（Netflix `concurrency-limits` AIMD、Dagster Asset Completeness & Freshness Policy、Monte Carlo Data Observability 五支柱），在**零新增重型外部中间件**（100% 纯 Python + SQLite + Polars 内聚实现）约束下，按 **3 个正交原子 PR 批次（`G6A → G6B → G6C`）** 构建“四道防线”终局数据摄取与监控体系：

1. **第一道防线（`G6A` 自适应传输韧性、长回补季度自愈与 CLI/Web 批量冷启动统一）**：落地客户端 **AIMD 自适应并发控制器** + **三态熔断器（Circuit Breaker）** + **硬错误/瞬态错误精确分流（~45s 指数退避，C0 享 ~60s 预算）** + **`.bootstrap.lock` 跨进程/同进程统一礼让锁** + **`DataLakeBootstrap` 季度子缓存、两轮 DAG 感知补洞与进度回调，并将 Web `/system` 一键冷启动统一切入 `DataLakeBootstrap`（自动前置初始化日历与主表）**。
2. **第二 & 第三道防线（`G6B` 显式摄取 DAG、防篡改主从一致性门与日历空洞自愈）**：落地 **硬依赖阻断 / 软依赖保序 + `C0→C3` 优先级拓扑调度器**（彻底根除衍生表血缘倒挂，前移分红表至 `wave1` 闭合除权核验）、**同波次主从基数重合率门（`>= 99%`）+ 跨年复权连续性 + 历史封账防篡改 L1 熔断**、以及 **14～60 交易日多日休眠完整补洞 + `DataLakeDoctor` 日历空洞扫描 + `ditto data heal-holes` 一键定点自愈**。
3. **第四道防线（`G6C` `C0–C3` 全生命周期分级降级、AST 驱动 Per-Strategy 信号门与五维 SLO 监控闭环）**：将 34 张表（及后续 `G8`/`S4` 扩展至 39 表）纳入 **`C0 / C1 / C2 / C3` 四级治理矩阵**，用因子编译器 AST + `schema_dictionary` 权威映射实现**按单策略独立判定的细粒度信号门（零连坐）**，打通 `C0` 行情 `eltdx` / `fuyao` 应急校验兜底与 `data_provenance` 血统留痕，并升级 `/api/v1/system/data-health` 与 Q11 告警目录完成五维可观测闭环。

---

## User Stories

1. 作为运行数小时全史回补或晚间波次的用户，我希望客户端遇到代理瞬时抖动或 `429` 时通过 AIMD 自动将并发减半并执行最长 45～60 秒带抖动指数退避，网络恢复后平滑爬升回满速，而遇到 `401` 鉴权失效或日配额耗尽时立即 0 重试熔断报警，不再发生“3 秒重试打穿直接崩盘”或“无效死磕配额”。
2. 作为在后台运行 `org.ditto.workstation` 的个人用户，我希望在终端直接跑 `ditto data bootstrap` 或 `ditto data heal-holes` 时，后台定时波次检测到 `.bootstrap.lock` 自动礼让延后并在回补结束后立即自动执行一次补跑，从此无需人工 `launchctl bootout` 停启服务。
3. 作为回补单年超 2,000 次请求大表（`eq_bar_daily`）或在新装机空库上点击 Web `/system`「一键全量初始化」的用户，我希望 CLI 与 Web 共用同一个支持季度子检查点、前置初始化 `trading_calendar` + `reference.instrument` + 代码别名、实时逐表/逐年进度汇报与尾轮降并发自动补洞的 `DataLakeBootstrap` 引擎，彻底告别 Web 端 6 万次逐日空转与空库失败。
4. 作为依赖财务指标 `fin_metric_vintages` 与期指基差 `fut_index_basis_daily` 的策略研究者，我希望当上游硬依赖表（`fin_statement_vintages`、`idx_bar_daily`）拉取失败或 `EMPTY_SUSPECT` 时，调度器严格阻断下游衍生表运行并标记 `blocked_by_upstream`（绝不拿旧上游重算出假绿新水位）。
5. 作为依赖精确复权因子的回测研究者，我希望 `corp_dividend_events` 与 `etf_dividend_events` 在 `wave1` 先于行情表更新，且按年/增量写入自动校验跨年边界日复权连续性，消除除权日合法跳变误报与跨年断层。
6. 作为核对估值面板完整性的研究者，我希望 `eq_valuation_daily` 在写入前强制对比同日 `eq_bar_daily` 非停牌交易股集合（重合率 `< 99.0%` 直接判 `COMPANION_COVERAGE_DEFICIT` 拒写重拉），杜绝“逃过 30% 阈值却漏掉上千只股票估值”的半残截面入湖。
7. 作为防范第三方代理静默回退或脏数据污染的用户，我希望非重述 `_daily` 表对超过 3 个交易日前的已封账历史出现删行或批量价格篡改时，自动触发 `L1_HISTORICAL_TAMPER_SUSPECT` 熔断拒写并推送 P0 告警（仅显式带 `--allow-historical-rewrite` 维护授权时放行）。
8. 作为经常出差或合盖休眠多日的 MacBook 工作站用户，我希望开机唤醒后 `WaveCatchupProbe` 自动对比 `trading_calendar` 回扫过去至少 14 个开市交易日（最高可配 60 日），按时间正序把休眠期间漏掉的**每一个交易日**完整补齐，彻底消灭“只补昨天 1 天、水位推到今天把前天掩盖成永久黑洞”的漏洞。
9. 作为长期运维数据湖的用户，我希望 `ditto data doctor` 在亚秒级扫描全湖 34 表实际交易日集合对比 `trading_calendar`，精准揪出任何历史内部空洞日期（区分停牌/未上市等合法缺席与真数据缺口），并能通过 `ditto data heal-holes` 按缺失日期一键幂等 Upsert 修复。
10. 作为同时运行多套策略（如策略 A 纯价量估值、策略 B 依赖筹码与两融）的投资者，我希望晚间 `wave2` 信号门基于因子 AST 精确推导每套策略自己的物理表依赖集并**按策略独立放行**：当晚若仅筹码表故障，策略 A 照常生成次日信号包，仅策略 B 标记 `held_pending_recovery` 等待 `wave3 (22:15)` 自愈补发，彻底消除全站连坐停摆。
11. 作为将数据集按重要程度差异化治理的架构师，我希望全湖 34 表严格按 `C0`（生命线行情/主档日历）、`C1`（核心估值/净值/利率/财报/除权/状态区间）、`C2`（策略条件升格特征、跨市场分品类表与公司事件）、`C3`（探索性高积分增强表）四级策略运行，在采集顺位、重试预算、备用源兜底、降级徽标与 P0/P1/静默告警上各司其职。
12. 作为应对极端主源故障的实盘用户，我希望当 `C0` 行情表在 Tushare 代理侧持续不可用时，系统支持受控启用 `eltdx` 通达信直连源或 `fuyao` 应急通道核验/补齐当日核心 OHLCV，并在 Catalog 水位、信号包与 UI 上显式烙印 `data_provenance="eltdx_emergency"` 血统徽标。
13. 作为每日查看 `/system` 数据健康工作台的用户，我希望直观看到 34 张表的五维可观测指标（`C0–C3` 等级、交易日历覆盖率 `%` 与内部空洞数、距 `max_staleness` 违约剩余天数、触发动态升格的活跃策略名、上游阻断原因、以及 AIMD 实时并发/熔断器/数据源状态），并在出现内部空洞或历史篡改拦截时收到分级告警。

---

## Implementation Decisions（详细技术规格）

### 1. 全湖 34 表四级重要度（`C0–C3`）与显式依赖拓扑（DAG）权威矩阵

在 `LakeDatasetSpec`（衔接 [local-221](local-221.md) `G5B-2` 预埋槽位与 [local-216](local-216.md) `D1` 权威源分级）中正式固化以下五项声明式治理契约字段：
- `criticality_tier: Literal["C0", "C1", "C2", "C3"]`（决定采集顺位、重试预算、空洞容忍度与故障降级）
- `authority_tier: Literal["statutory_exchange", "official_macro", "vendor_modeled"]`（决定决策面数据溯源胶囊的权威等级：`eq_moneyflow_daily`、`eq_chip_distribution_daily`、`idx_sector_moneyflow_daily`、`fx_bar_daily` 为 `"vendor_modeled"`；`rate_cn_yield_daily`、`rate_us_yield_daily`、`macro_*_vintages` 为 `"official_macro"`；其余交易所/中登/上市公司法定披露表为 `"statutory_exchange"`）
- `hard_dependencies: tuple[str, ...] = ()`（上游未就绪则下游严禁运行、严禁推进水位）
- `soft_ordering_dependencies: tuple[str, ...] = ()`（同波次内优先排在前面跑完；若上游失败，下游允许按既有本地最新快照继续运行但打 `degraded` 审计标记）
- `companion_coverage_anchor: tuple[str, float] | None = None`（同日主表及最低标的重合率，如 `("eq_bar_daily", 0.99)`）

#### 1.1 `C0–C3` 四级治理策略矩阵

| 等级 | 覆盖数据集（共 34 张 Parquet + `reference`，兼容 `G8`/`S4` 扩至 39 表） | 波次调度顺位 & 重试预算 | 写入一致性与防篡改门禁 | 故障降级、备用源与信号门行为 | 告警路由 |
|---|---|---|---|---|---|
| **`C0`**<br>生命线核心 | `reference.{trading_calendar, instrument}`, `eq_bar_daily`, `etf_bar_daily`, `idx_bar_daily`（及 S4 `cb_bar_daily`） | 顺位 `0`（最先抢占令牌）；最多 `6 次` 重试（退避累计 `~60s`）；`bootstrap` 严禁跳过 | 0 空洞容忍；开市日交易所覆盖率硬门禁；跨年边界复权连续；`>3` 交易日前历史删改 `L1` 拒写 | **绝对 Fail-Closed**：阻断一切信号、Paper 跟跑、风控与回测（严禁前向填充旧价）；支持受控切 `eltdx` / `fuyao` 应急源并烙印 `provenance` | **P0 双通道立即推送**（macOS + Email） |
| **`C1`**<br>核心估值/财务/除权/状态 | `eq_valuation_daily`, `etf_nav_daily`, `rate_cn_yield_daily`, `rate_us_yield_daily`, `corp_dividend_events`, `etf_dividend_events`, `fin_statement_vintages`, `fin_metric_vintages`, `ref_security_status_intervals`, `ref_industry_intervals`（及 S4 `rate_exchange_repo_daily`） | 顺位 `1`；最多 `5 次` 重试（累计 `~45s`）；`bootstrap` 严禁跳过 | `eq_valuation_daily` 对齐同日活跃 `eq_bar_daily >= 99.0%`；`etf_nav_daily` T+1/T+2 对齐 `etf_bar_daily >= 98.0%`；`_intervals` 零重叠 | - 日频估值/利率缺日：阻断依赖该资产的策略信号，自动排入 `wave3 (22:15)` / `wave4 (08:45)` 重拉补发；<br>- 财报/净值异步表：在 `max_staleness` 内合法使用已知最新期，超期置 `Null` 报警 | 日频缺日 → **P0**<br>陈旧预警 → **P1** |
| **`C2`**<br>策略条件升格层 | `eq_moneyflow_daily`, `eq_chip_distribution_daily`, `eq_limit_hit_daily`, `eq_margin_daily`, `ref_margin_eligibility_intervals`, `fut_index_basis_daily`, `fin_earnings_events`, `corp_share_unlock_events`, `corp_insider_trade_events`, `corp_repurchase_events`, `corp_equity_pledge_weekly`, `idx_global_bar_daily`, `idx_valuation_daily`, `idx_constituent_weight_monthly`, `fx_bar_daily`, `commodity_spot_bar_daily`, `macro_cn_indicator_vintages`, `macro_us_indicator_vintages`（及 G8 `crypto_bar_daily`, `fut_global_bar_daily`, `fut_cn_bar_daily`） | 顺位 `2`；`4 次` 重试（累计 `~30s`）；`bootstrap` 首轮可记入 `failed_partitions` 隔离跳过、尾轮降并发自动补洞 | 主键/枚举/Non-Null SLA；网格表受 `max_staleness`（`7d/15d/21d/45d`）与历史防篡改门保护 | **AST 驱动 Per-Strategy 动态升格**：<br>- 引用该表的活跃策略：独立挂起 `held_pending_recovery` 等 `wave3` 补发；<br>- 未引用该表的活跃策略：**零连坐正常出信号**；<br>- 无策略引用时记 `degraded_datasets` + UI 琥珀胶囊 | 有活跃策略引用 → **P0**<br>无策略引用 → **P1 日报摘要** |
| **`C3`**<br>探索/高积分增强层 | `eq_dragon_tiger_seat_daily`, `idx_sector_moneyflow_daily`, `corp_holder_count_events` | 顺位 `3`（最后执行，拥塞时优先礼让）；`3 次` 重试 | 基础 L1 Schema / PK 校验 | **自动 `L3_DEGRADE_WITH_BADGE`**：积分不足或超时永不阻断波次、热备与无关策略，UI 字段标灰提示“源受限/陈旧” | 仅落库 Catalog 与 `/system` 灰标（零推送打扰） |

#### 1.2 显式波次与表间依赖拓扑（根除血缘倒挂与除权时序倒置）

```mermaid
flowchart LR
    subgraph W1["Wave 1 (17:30 CST 盘后核心波)"]
        CAL["reference.trading_calendar & instrument (C0)"] --> CDIV["corp_dividend_events (C1)"]
        CAL --> EDIV["etf_dividend_events (C1)"]
        CAL --> RSTAT["ref_security_status_intervals (C1)"]
        CDIV -.soft.-> EQBAR["eq_bar_daily (C0)"]
        RSTAT -.soft.-> EQBAR
        EDIV -.soft.-> ETFBAR["etf_bar_daily (C0)"]
        EQBAR ==hard==> EQVAL["eq_valuation_daily (C1, >=99% join coverage)"]
        CAL --> IDXBAR["idx_bar_daily (C0)"]
        IDXBAR ==hard==> FUT["fut_index_basis_daily (C2)"]
        IDXBAR -.soft.-> IDXVAL["idx_valuation_daily (C2)"]
        CAL --> YIELD["rate_cn_yield_daily (C1)"]
    end

    subgraph W2["Wave 2 (20:15 CST 晚间财报/特征/信号波)"]
        FRAW["fin_statement_vintages (C1)"] ==hard==> FMET["fin_metric_vintages (C1)"]
        EQBAR ==hard==> MF["eq_moneyflow / chip / limit_hit (C2)"]
        FMET --> GATE["Per-Strategy AST Signal Gate (20:20)"]
        MF --> GATE
    end
```

- **硬依赖短路铁律（修复 `wave_scheduler.py:1039`）**：
  - 在 `_execute_wave_datasets_dag` 中区分 `succeeded_or_degraded: set[str]`（仅含 `status in {"success", "degraded"}`）与 `terminated: set[str]`；
  - 若某表 `ds` 的任一 `hard_dependency`（同波次执行结果或跨波次当日水位）处于 `{"failed", "empty_suspect", "skipped"}`，调度器**绝不调用 `ds` 的采集/计算处理器**，直接生成 `WaveTaskOutcome(dataset_key=ds, status="skipped", error_message="BLOCKED_BY_UPSTREAM:<dep>")` 记入 `ingestion_run`，保持 `ds` 原水位与原 Parquet 分区纹丝不动，彻底消灭衍生表血缘倒挂。
- **就绪队列优先级排序**：每次从 `pending` 挑出依赖已满足的 `ready` 集合后，严格按 `(spec.criticality_tier_rank, -downstream_dependents_count, ds)` 排序提交线程池，确保 `C0` 行情表永远第一时间拿满并发通道。

---

### 2. 第一道防线：自适应传输韧性、熔断与长回补自愈规格（`G6A`）

1. **`TushareClient` 客户端 AIMD 自适应并发与三态熔断器**：
   - **AIMD 并发窗口**：设配置上限 $L_{\max} = \text{fetch\_lanes}$（`1..8`），动态活跃许可数 $L_{\text{eff}} \in [1, L_{\max}]$（初始 $L_{\text{eff}} = L_{\max}$）：
     - **乘性速降（MD）**：任一请求捕获 `SourceRateLimitError (429)`、网关并发拒绝、`httpx.TimeoutException` 或 `httpx.RemoteProtocolError / NetworkError`，立即原子下调 $L_{\text{eff}} \leftarrow \max(1, \lfloor L_{\text{eff}} / 2 \rfloor)$；
     - **加性慢升（AI）**：每连续 `30` 次请求成功且 P95 延迟未超过基线 `2.5×`，原子上调 $L_{\text{eff}} \leftarrow \min(L_{\max}, L_{\text{eff}} + 1)$。
   - **精确错误分类与分级退避预算**：
     - **硬故障（`NON_RETRYABLE_FATAL`，0 次重试立即熔断抛错）**：HTTP `401/403` Token 失效、明确匹配 `"每天最多访问"` / `"daily quota"` / `"IP超限"`、以及非 `offset` 类的 `SOURCE_PARAMETER_ERROR`；
     - **瞬态故障（`TRANSIENT_RETRYABLE`）**：网络闪断/重置、网关 `502/503/504`、超时、分钟级限流；按数据集等级匹配退避序列（带 `+0..15%` 随机正抖动防惊群）：
       - `C0`：`6` 次尝试，退避 `(1.5s, 4s, 9s, 18s, 28s)`（总跨度 `~60s`）；
       - `C1`：`5` 次尝试，退避 `(1.5s, 4s, 10s, 25s)`（总跨度 `~40s`）；
       - `C2 / C3`：`4` 次尝试，退避 `(1.5s, 4s, 12s)` / `3` 次尝试。
   - **三态熔断器（Circuit Breaker）**：若滑动 60 秒窗口内样本 `>= 10` 且瞬态失败率 `>= 60%`，状态由 `CLOSED` 切入 `OPEN`（冷却 `30 秒` 暂停新请求发往该源），冷却期满进入 `HALF_OPEN` 放行 `1` 个探测请求，成功则闭合恢复，失败则重新冷却并触发 `ops_upstream_circuit_open` P0 告警。
2. **跨进程/同进程 `.bootstrap.lock` 自动礼让协调（零人工停服务，零自死锁）**：
   - `ditto data bootstrap`、批量 `ditto data heal-holes` 及 Web `/system` 后台冷启动线程启动时，统一在 `<state_root>/runtime/.bootstrap.lock` 持有非阻塞可探测租约文件（内含 `pid`、`holder_id`、启动时间、占用车道数）；
   - `EmbeddedWaveScheduler` 定时波次触发时若探测到活跃 `.bootstrap.lock`（无论是外部 CLI 进程还是本进程 Web 冷启动后台线程持有）：均不并发争抢代理 10 连接，而是记录 `deferred_by_bootstrap` 状态并挂起；待冷启动释放租约后的下一次心跳（`<= 60s`）自动经 `WaveCatchupProbe` 无缝触发补跑。
3. **长回补季度子检查点缓存、两轮 DAG 感知自愈与 Web `/system` 批量冷启动统一（吸收自原 `local-204 S4B`）**：
   - 对单年请求数高的按年大表（`eq_bar_daily`、`etf_bar_daily`），`DataLakeBootstrap` 内部按季度 `Q1..Q4` 将拉取完的清洗前子帧暂存至 `<state_root>/runtime/bootstrap_staging/{dataset}_{year}_Q{q}.parquet`（整年合成原子写入正式 `lake/` 后立即清理该年暂存块）——中途断网重跑直接复用已落盘季度块，损失上限从 25 分钟压降至 `< 3 分钟`；
   - `DataLakeBootstrap` 新增 `--continue-on-error / --fail-fast`（默认对 `C2/C3` 开启容错隔离，对 `C0/C1` 及硬故障保持阻断）：第一轮遇到单个 `C2/C3` 分区重试耗尽先记入 `failed_partitions` 继续推进后续表；第一轮结束后自动将并发降至 `min(3, fetch_lanes)` 对 `failed_partitions` 执行**第二轮定点补洞**，仍未清零则汇总精确失败清单报错；
   - **统一 Web `/system` 后台冷启动入口**：为 `DataLakeBootstrap.run()` 增加线程安全进度回调 `on_progress` 与协作取消钩子 `cancel_event`，将 `SystemOperatorActions._execute_bootstrap`（`system_actions.py`）从旧 `scheduler.run_date_range` 循环彻底切向 `DataLakeBootstrap`（自动前置执行 `trading_calendar`、`reference.instrument` 与代码别名引导，默认物理起点 `start_year=2010` + `2008–2009` 财报基期预热，实时向 `/api/v1/system/bootstrap-status` 回报全 34 表逐表/逐年进度与 L3 降级明细）。

---

### 3. 第二 & 第三道防线：写入一致性门、14～60 日休眠补洞与一键自愈规格（`G6B`）

1. **写入前三大跨表/跨期一致性硬门禁（`LakeDQGateService v2`）**：
   - **同波次主从表基数重合率门（Companion Join-Coverage Gate）**：
     - 当 `eq_valuation_daily` 写入目标日 `d` 时，读取同日已提交 `eq_bar_daily` 中 `~is_suspended & volume > 0` 的活跃股票 ID 集 $S_{\text{bar}}$，校验 $|S_{\text{val}} \cap S_{\text{bar}}| / |S_{\text{bar}}| \ge 0.99$；不足 `99.0%` 直接按 `COMPANION_COVERAGE_DEFICIT`（等同 `EMPTY_SUSPECT`）拒写重拉，堵死 `70%–98%` 半截入湖盲区；
     - 同理校验 `etf_nav_daily`（滞后 `nav_lag_days` 后）对 `etf_bar_daily` 的覆盖率 `>= 98.0%`。
   - **跨年分区前视 1 日复权连续性拼接**：
     - 写入 `eq_bar_daily/{year}.parquet` 或 `etf_bar_daily/{year}.parquet` 时，若存在 `{year-1}.parquet`，自动读取上一年末个开市交易日的 `(instrument_id, close, adj_factor)` 拼入 `quarantine_adj_factor_jumps` 前置上下文，确保元旦跨年除权/跳变 100% 受检。
   - **已封账历史防静默篡改熔断（Historical Mass-Rewrite Breaker）**：
     - 在 `LakePartitionWriter` 计算 `_compute_drift` 后：对所有 `_daily` / `_weekly` / `_monthly` 固定网格表，若本次写入非显式维护重刷（`allow_historical_rewrite=False`），且对距今 `> 3` 个开市交易日的已封账历史行产生 `rows_removed > 0` 或核心价格/成交额列 `rows_modified > max(5, 0.001 * partition_rows)`，立即触发 `L1_HISTORICAL_TAMPER_SUSPECT` 拒写、保护原黄金文件不被覆盖，并写入 `dq_anomaly` 触发 P0 告警。
2. **多日休眠唤醒完整补洞 + `DataLakeDoctor` 日历空洞扫描 + `ditto data heal-holes`**：
   - **彻底修复 `wave_catchup.py:235` 单日盲区**：
     - `_prior_post_close_catchup` 不再只查 `prev_day` 1 天，而是从 `reference.trading_calendar` 取出 `[today - max_lookback_days, prev_day]`（默认回看 `30` 个自然日 / `~20` 个开市交易日，可配置至 `90` 日）内的**全部开市交易日列表** `[d_1, d_2, ..., d_k]`；
     - 对每个 `d_i` 核验 `ingestion_run` 与物理分区该日存在性，将所有缺失的 `(wave, d_i)` 按**日期升序、波次正序**生成 `catchup_items`，确保合盖休眠一周开机后一天不漏地逐日补齐。
   - **`DataLakeDoctor` 新增亚秒级 `calendar_hole_audit`**：
     - 对所有日频/周频/月频网格表，使用 Polars `pl.scan_parquet(...).select(pl.col(date_col).unique())` 只读日期单列（全湖 16 年耗时 `< 150ms`），与 `trading_calendar` 在 `[effective_start, watermark.latest_business_date]` 内的期望开市日求集合差，精准算出每张表的 `expected_sessions`、`present_sessions`、`missing_sessions: tuple[date, ...]`；
     - `C0 / C1` 表出现任何 `missing_sessions` 时 `Doctor` 直接判定 `status="fail"`（`C2 / C3` 判 `"warn"`）；对单标的级停牌/上市周期细粒度归因继续复用既有 `audit_session_coverage`。
   - **新增 CLI 与 `/system` 动作 `ditto data heal-holes`**：
     - 支持 `--datasets`、`--start-date`、`--end-date`、`--max-holes 60`、`--dry-run`：先执行 `calendar_hole_audit` 列出每张表的精确空洞日期清单，确认后仅针对缺失的那些 `trade_date` 调用对应采集器并以 `merge_existing=True` 幂等 Upsert 填平空洞，完结后自动复跑 `Doctor` 验证 `missing_sessions == 0`。

---

### 4. 第四道防线：Per-Strategy AST 信号门、应急源血统与五维 SLO 监控规格（`G6C`）

1. **废弃正则猜依赖，落地 AST 驱动的单一权威策略表依赖解析器与 Per-Strategy 信号门（零连坐）**：
   - **单一权威依赖解析函数 `extract_strategy_ast_datasets(spec)`**：删除 `signal_gate.py` 中手维护的 `_DSL_PREFIX_TO_DATASET` 前缀猜测表；直接调用 `ditto_features` 表达式 AST 分析器提取策略引用的规范字段名（如 `eq.winner_rate`、`fin.roe_ttm`、`fut.annualized_basis_rate`），经 `schema_dictionary.py` 单源映射至物理 `dataset_key`（叠加 `UniverseBlock` 排雷开关与 `RegimeBlock` 宏观/基准开关），同时作为本批信号门与后续 [local-216](local-216.md) `D1`（可信度溯源胶囊）及 `D5`（代际重算 Diff 归因）的唯一依赖发现源；
   - **按策略独立裁决（`PerStrategyGateDecision`）**：
     - 输入当日活跃策略列表 `[S_1, S_2, ...]`；对每套策略 $S_k$ 计算其专属必选表集合 $\text{Req}(S_k) = \text{C0\_Core}(S_k.\text{asset\_class}) \cup \text{AST\_Deps}(S_k)$；
     - 若 $\text{Req}(S_k)$ 全部就绪 → 策略 $S_k$ **立即正常生成 `EodSignalPackage`**（即便同晚其他未引用 `C2/C3` 表失败，也绝不连坐阻断 $S_k$！）；
     - 若 $\text{Req}(S_k)$ 中存在未就绪表 → 仅将策略 $S_k$ 标记为 `held_pending_recovery`（记录精确 `blocked_by_datasets`），待 `wave3 (22:15)` 自动重拉成功后，仅对尚未出单的 `held` 策略幂等补发信号！
2. **`C0` 多源应急校验/兜底与血统留痕（Data Provenance）**：
   - 当 `C0` 核心表（`eq_bar_daily` / `etf_bar_daily` / `idx_bar_daily`）在主源 Tushare 代理侧连续重试耗尽且处于开市交易日盘后时：
     - 若 `FuyaoEmergencyFallbackGuard` 已开启或操作者在 `/system` / CLI 显式授权应急兜底，允许经独立直连源（`fuyao` 或 `eltdx` 日线 + 本地最新 `adj_factor`）应急补齐当日基础行情以保障持仓盯市与止损风控不失明；
     - 所有非主源写入必须在 `lake_generation.source`、`dataset_watermark.source` 及产出的 `EodSignalPackage` / 风控报告上显式打标 `source="eltdx_emergency"` 或 `"fuyao_fallback"`，并在下次主源恢复后自动对账替换。
3. **`/api/v1/system/data-health` 五维 SLO 可观测模型与分级告警扩展**：
   - 遵循 `ditto-contract-pipeline` 规范（FastAPI DTO → OpenAPI snapshot → generated types → `/system` UI），在 `DatasetHealthEntry` 与 `SystemDataHealthResponse` 上增量扩展向后兼容字段：
     - 表级五维 SLO 字段：`criticality_tier ("C0"|"C1"|"C2"|"C3")`、`authority_tier ("statutory_exchange"|"official_macro"|"vendor_modeled")`、`data_provenance (str)`、`calendar_coverage_ratio (0..1)`、`missing_session_count (int)`、`missing_session_sample (list[date])`、`staleness_days (int | None)`、`max_staleness_days (int | None)`、`promoted_by_strategies (list[str])`、`blocked_by_upstream (list[str])`；
     - 全局摄取传输遥测块 `ingestion_telemetry`：`effective_fetch_lanes`、`configured_fetch_lanes`、`circuit_breaker_state ("closed"|"open"|"half_open")`、`bootstrap_lock_active (bool)`、`waves_deferred_by_bootstrap (list[str])`、`last_24h_transient_retries (int)`；
     - 策略放行矩阵 `strategy_gate_decisions`：展示每套活跃策略当日是 `emitted`、`held_pending_recovery` 还是 `blocked_c0`。
   - 在 `ALERT_RULE_SPECS`（Q11 告警目录）新增 3 条精准规则：
     1. `ops_calendar_hole_detected`（`P0`，当 `C0/C1` 表检出 `missing_session_count > 0` 时触发）；
     2. `ops_historical_tamper_blocked`（`P0`，当已封账历史大批删改熔断拦截时触发）；
     3. `decision_strategy_partial_hold`（`P1`，当部分策略正常出单、部分策略因 `C2` 缺数挂起待 `wave3` 补发时清晰告知用户哪些出了、哪些在等补跑）。

---

## 逐批次原子执行计划与量化退场门（Step-by-Step Execution Plan）

| 批次 | 主要触达模块 / 文件范围 | 有序执行步骤 | 验证命令与量化退场门（Exit Criteria） |
|---|---|---|---|
| **`G6A`**<br>自适应传输韧性（AIMD + 熔断）+ 礼让锁 + 季度缓存与 CLI/Web 冷启动统一 | - `packages/data/src/ditto_data/sources/tushare/{client.py,utils/aimd_limiter.py}`<br>- `packages/data/src/ditto_data/ingestion/{bootstrap.py,wave_scheduler.py}`<br>- `packages/application/src/ditto_application/processes/ingestion/system_actions.py`<br>- `apps/backend/src/ditto_apps/jobs/embedded_scheduler.py`<br>- `apps/backend/src/ditto_apps/cli/commands/data.py` | 1. 在 `TushareClient` 实现轻量细锁 `AIMDCongestionController`（`1..fetch_lanes`）、三态 `CircuitBreaker` 与硬故障/瞬态故障精确分流（按 `C0..C3` 匹配 `60s/40s/30s` 抖动退避，401/配额耗尽 0 重试立断）<br>2. 实现 `<state_root>/runtime/.bootstrap.lock` 统一租约锁：CLI 长回补或同进程 Web 冷启动线程持锁期间 `EmbeddedWaveScheduler` 自动礼让延后并在释锁后自动触发 `catch_up`<br>3. 为 `DataLakeBootstrap` 增加大表季度暂存块 `bootstrap_staging/`、`--continue-on-error`（默认隔离 `C2/C3` 单分区故障并执行降并发第二轮补洞）与线程安全进度回调；将 `SystemOperatorActions._execute_bootstrap` 彻底切向 `DataLakeBootstrap`（空库自动前置初始化日历/主档/别名并实时汇报 34 表进度） | - `uv run --no-sync pytest packages/data/tests packages/application/tests apps/backend/tests/unit/jobs -q`<br>- `task check`<br>- **退场门**：<br>  1. 注入 `429`/连接断开时并发自动减半且跨过 20s 故障窗自愈；注入 `401`/`每天最多访问` 0 重试立即抛错<br>  2. 模拟 `eq_bar_daily` 第 4 季度断网重跑，前 3 季度 0 重复 HTTP 请求<br>  3. 空白临时目录调用 Web `start_bootstrap` 自动种日历与主表并回报全表进度；持 `.bootstrap.lock` 时定时波次 0 抢跑，释锁后 1 个心跳内自动补跑 |
| **`G6B`**<br>显式摄取 DAG 修复 + 主从/防篡改一致性门 + 14 日休眠补洞与 `heal-holes` | - `packages/data/src/ditto_data/ingestion/{waves.py,wave_scheduler.py,wave_catchup.py,doctor.py}`<br>- `packages/data/src/ditto_data/quality/lake_dq_gate.py`<br>- `packages/data/src/ditto_data/lake/writer.py`<br>- `apps/backend/src/ditto_apps/cli/commands/data.py` | 1. 重构 `_execute_wave_datasets_dag`：严格区分 `hard_dependencies`（上游失败即短路下游为 `BLOCKED_BY_UPSTREAM`，不推水位）与 `soft_ordering_dependencies`，按 `C0→C3` 优先级出队；确保 `corp_dividend_events` / `etf_dividend_events` 在 `wave1` 先于行情复权质检完成<br>2. 在 `LakeDQGateService` 与 `LakePartitionWriter` 落地同波次主从重合率门（`eq_valuation_daily >= 99%`、`etf_nav_daily >= 98%`）、跨年边界前视 1 日复权连续性核验、以及 `>3` 交易日前已封账历史删改 `L1_HISTORICAL_TAMPER_SUSPECT` 熔断<br>3. 升级 `WaveCatchupProbe` 回扫完整 `14..60` 个交易日按序补齐多日休眠缺口；在 `DataLakeDoctor` 落地亚秒级 `calendar_hole_audit`；新增 `ditto data heal-holes` CLI 与后台自愈动作，并在本机已切完的 `2010–2026` 34 表实盘湖上跑 `calendar_hole_audit`（若有历史空洞日则执行 `heal-holes` 清零验真） | - `uv run --no-sync pytest packages/data/tests packages/application/tests -q`<br>- `task check`<br>- **退场门**：<br>  1. `fin_statement_vintages` 失败时 `fin_metric_vintages` 100% `skipped` 且水位零推进<br>  2. `eq_valuation_daily` 返回 85% 标的（逃过 30% 阈值）仍被 `99%` 主从门精准拒写；篡改 10 天前历史行被 `L1` 熔断拦截<br>  3. 模拟连续休眠 5 个交易日唤醒后 5 天全部按序补齐；人为挖空中间 2 个交易日后 `Doctor` 精准报出日期且 `ditto data heal-holes` 一键填平归零；本机 16 年实盘湖 `missing_sessions == 0` |
| **`G6C`**<br>`C0–C3` 分级降级 + Per-Strategy AST 信号门 + 应急源血统与五维监控 API | - `packages/data/src/ditto_data/ingestion/signal_gate.py`<br>- `packages/application/src/ditto_application/queries/system_data_health.py`<br>- `packages/application/src/ditto_application/processes/alerts/`<br>- `apps/backend/src/ditto_apps/{models/system_ops.py,api/routes/system_ops.py}`<br>- `contracts/openapi/` & `apps/web/src/features/system/` | 1. 删除 `signal_gate.py` 正则前缀表，接入 `ditto_features` AST → `schema_dictionary` 精确表依赖解析，升级为 `PerStrategyGateDecision`（未受影响策略正常出单，受影响策略独立 `held_pending_recovery` 等 `wave3` 补发）<br>2. 贯通 `C0–C3` 四级降级与 `C0` 应急源（`eltdx` / `fuyao`）`data_provenance` 血统标记<br>3. 扩展 `/api/v1/system/data-health` 暴露五维 SLO 字段、AIMD/熔断遥测与策略放行矩阵，按 `ditto-contract-pipeline` 刷新 OpenAPI 快照与前端生成类型及 `/system` 健康面板；新增 3 条 Q11 告警规则 | - `task check-contract`<br>- `task verify-push`<br>- **退场门**：<br>  1. 双策略隔离测试：`eq_chip_distribution_daily` 失败时，价量策略 A 正常出单、筹码策略 B 挂起并在 `wave3` 恢复后精准补发（策略 A 不重复出单）<br>  2. `C3` 表权限不足时零弹窗告警、零波次阻断，`/system` 正确显示 `C3` 灰标<br>  3. `/api/v1/system/data-health` 完整返回 34 表五维 SLO 与传输遥测，全栈 Python + OpenAPI 契约 + Web 单测全绿 |

---

## Testing Decisions

- **好测试的标准**：面向真实故障注入（Chaos / Fault Injection）与外部可观测系统不变量编写测试，验证“网络抖动不崩、上游坏了不污染下游、休眠多天不留黑洞、单表坏了不连坐无关策略、历史数据不可被静默洗改”，不绑死内部私有状态字段。
- **收敛至 3 处最高层既有测试接缝（零新增测试接缝）**：
  1. **接缝 1：传输客户端与调度/回补自愈接缝（`ditto_data`）**
     - 使用可编程故障注入 Transport 模拟：① 连续 `429` 与 `RemoteProtocolError`（验证 AIMD 并发减半 → 退避自愈 → 渐进回升，以及超阈值进入 `OPEN -> HALF_OPEN -> CLOSED`）；② `401` / 日配额耗尽（验证 0 重试立即熔断）；③ `bootstrap` 第 4 季度断网续跑复用 `Q1..Q3` 暂存块，及 `C2` 故障跳过 + 尾轮补洞成功；④ `fin_statement_vintages` 失败严格阻断 `fin_metric_vintages` 水位推进。
  2. **接缝 2：质量防篡改门、多日休眠补洞与 Per-Strategy 信号门接缝（`ditto_data` + `ditto_application`）**
     - 验证：① `eq_valuation_daily` 缺 15% 标的被 `99%` 主从重合率门拦截；② 修改 `>3` 交易日前已封账日线被 `L1_HISTORICAL_TAMPER_SUSPECT` 拒写；③ 模拟跨越 5 个开市日的休眠唤醒，`WaveCatchupProbe` 完整生成 5 天 × 各波次补跑计划；④ 在已有 3 年分区的中间挖掉 `2` 个交易日，`DataLakeDoctor.run()` 检出精确缺失日期，`ditto data heal-holes` 修复后复检 `ok: true`；⑤ 双活跃策略（价量 A + 筹码 B）在筹码表故障与 `wave3` 恢复全流程下的零连坐与幂等补发。
  3. **接缝 3：`/api/v1/system/data-health` ASGI 契约与 Q11 告警路由接缝（`apps/backend` + `apps/web`）**
     - 通过 ASGI 客户端与前端组件测试验证 34 表 `C0–C3` 五维 SLO 字段、内部空洞提示、AIMD/熔断遥测、`.bootstrap.lock` 礼让状态及 `ops_calendar_hole_detected` / `ops_historical_tamper_blocked` / `decision_strategy_partial_hold` 告警触发与冷却去重。
- **先例参考**：复用 `test_wave_scheduler_doctor_bootstrap_v2_integration.py`、`test_pr2_signal_gate_and_dividend_consumers_integration.py`、`test_embedded_scheduler_unit.py`、`test_coverage_audit_unit.py`、`test_client_unit.py` 与 `test_system_v2_and_watchlist_api.py`。

---

## Out of Scope

- 不引入任何外部重型编排或监控服务（不部署 Airflow、Dagster Daemon、Kafka、Redis、Prometheus、Grafana），所有调度、AIMD、熔断、空洞扫描与可观测视图 100% 内聚在单进程工作站与 `lake_catalog.sqlite` 中。
- 不存储无休止膨胀的原始 HTTP JSON 抓包（Tier 0 Bronze 全量报文归档对个人 Mac 磁盘负担过重，维持 ADR 0021 精简双层黄金 Parquet + `eltdx` 双源核验 + SQLite 热备路线）。
- 不在本票改动 Parquet 34 表的业务列名或 SQLite 单数表名（统一由前置票 [local-221](local-221.md) 一次性定稿）。

---

## Further Notes

- **与主线其他票据的协同关系**：
  - **[local-221](local-221.md) → `local-222` → [local-223](local-223.md) → [local-224](local-224.md) → [local-204](local-204.md) → [local-216](local-216.md)**（严格串行零冲突主线）：`local-221` 先行把 34 表分品类物理结构、`reference v3`（含 10 类 `asset_class` 与 `cb_profile` 槽位）、`workstation v7` 单数表、双时态 `AlignedLakeReader` 及 `LakeDatasetSpec` 中的 `criticality_tier` / `authority_tier` / `max_staleness` 元数据落好；本票紧随其后激活 AIMD 传输、Web/CLI 冷启动统一（吸收原 `local-204 S4B` 冷启动）、DAG 硬阻断、多日空洞自愈与 AST 单策略信号门；
  - **向下游赋能 `local-224`、`local-204` 与 `local-216`**：本票收官并经 `local-223` 纯化日志/限流栈后，`local-224` 直接复用本票自愈/监控框架扩充跨市场 37 表与实时看板，`local-204` 再扩充 `cb_bar_daily` + `rate_exchange_repo_daily` 至 39 表；`G6C` 产出的 `extract_strategy_ast_datasets`、`authority_tier`、五维 SLO 与策略级降级血统（`data_provenance` / `degraded_datasets`）直接作为 `local-216` `D1`（分层数据可信度胶囊）与 `D5`（代际重算 Diff 归因）的同源引擎。
