# local-221 · Phase G5：数据层顶层架构终极纯化 — 三层正交解耦（Master / SCD2 `_intervals` / 纯 `instrument_id` 事实表）、ISO 11179 全栈单数化、4 类时间拓扑（淘汰 `_pit`/`_ttm`）、`AlignedLakeReader` 深模块双协议、SQLite/Parquet 物理索引加固与零重拉离线原子迁移

- 本地 ID：`local-221`
- 状态：`ready-for-agent`
- 标签：`ready-for-agent`
- 负责人：未认领
- 父票：无（Pre-`v0.1.0` 数据层顶层设计终极封板，作为后续 [local-222](local-222.md) 摄取自愈、[local-224](local-224.md) 跨市场分品类 37 表与实时六组看板、[local-204](local-204.md) 39 表多资产及 [local-216](local-216.md) 实盘信任闭环的唯一权威存储底座）
- 权威规范：[全栈命名、Schema、API 与深模块规范](../../architecture/naming-schema-and-api-standards.md) · [数据平台权威手册](../../../packages/data/docs/data-manual.md) · [PIT 安全契约](../../../.agents/skills/ditto-pit-safety/references/pit-contract.md)
- 关联：[ADR 0020](../../adr/0020-point-in-time-by-business-time-only.md) · [ADR 0021](../../adr/0021-lean-two-tier-data-lake-and-quant-platform-simplification.md) · [ADR 0024](../../adr/0024-five-domain-storage-layout-three-sqlite-and-metadata-retirement.md) · [local-220](local-220.md) · [local-222](local-222.md)（Phase G6 摄取韧性、DAG 依赖、C0–C3 分级降级与五维监控闭环） · [local-223](local-223.md)（Phase G7 可观测性与依赖纯化） · [local-224](local-224.md)（Phase G8 跨市场多品类 37 表 OHLC 补齐与 Tier 2 六组实时看板） · [local-204](local-204.md)（Stage S4 39 表多资产与策略同源核心） · [local-216](local-216.md)（Stage S5 个人实盘信任闭环）
- Blocked by：无（当前唯一研发 Frontier；本机 `2010–2026` 27/27 全史回补已完结并通过旧版 Doctor；规格与代码分 5 个正交原子 PR 子批次 `G5A → G5B-1 → G5B-2 → G5C → G5D` 推进，`G5D` 本机实盘切库停服零网络重拉执行，完成后顺序解锁 `local-222 → local-223 → local-224 → local-204 → local-216`）
- 创建：2026-12-21 · 更新：2026-12-22
- GitHub 同步：无

---

## Problem Statement

在完成五域存储物理隔离（ADR 0024）与首轮英文化重命名后，对照国际元数据规范（ISO/IEC 11179-5）、顶级机构量化数据工程实践（CRSP `PERMNO`、Databento Security Master、FactSet Fundamentals、美联储 ALFRED、Ousterhout Deep Module）对全仓 **27 张 Parquet 数据湖表、3 套 SQLite（共 60 张表）、300+ 个字段、54 条索引** 及下游特征面板/查询链路进行逐行源码审计，确认存在 **六大架构失配** 与 **六处现行生产代码隐性 PIT / 内存缺陷**：

1. **双发布时钟硬塞同表与跨资产跨时区混装（违背单一发布时钟公理）**：
   - `etf_bars_nav_daily` 将盘后 `17:30`（`wave1`）完备的场内行情与晚间至次日 `08:45`（QDII `T+2`）才披露的基金净值及份额拼入同表，不仅将列名写进表名，更迫使 `LakeQueryService` 专门维护 `etf_daily_composite` 特例（盘后读取动态把同行净值/份额抹为 `NULL`），且每天 `wave1 → wave3 → wave4` 对同一年度 Parquet 分区反复读出、coalesce 重算覆写 3 次；
   - `macro_cn_indicators_pit` 将日频无重述的中债国债收益率曲线（`17:00` 发布，供 `wave1` 算 ERP）与滞后 10–45 天的月度/季度宏观统计（CPI/PMI/社融）混装同表，被迫每天连跑三次且共用同一水位；
   - `idx_bars_daily` 混装境内收盘指数与隔夜收盘的海外股指，迫使查询层维护 `index_daily_market` 行级分支特例。
2. **静态基础主数据与慢变化维度（SCD Type 2）越界冗余进千万行 `daily` 事实表**：
   - `eq_bars_daily`（约 1,500 万行）每天重复落盘静态属性 `board`、慢变状态 `is_st`（而历史曾用名 `namechange` 未落盘标准区间表）及纯派生布尔列 `is_limit_up` / `is_limit_down` / `is_one_word_limit`；
   - `etf_bars_nav_daily` 每天重复拷贝 `etf_category`、`settlement_cycle`、`price_limit_rate`；`eq_margin_daily` 混装每日余额事实与两融标的池资格 `is_margin_eligible`；
   - 指数、股指期货品种、汇率/大宗跨市场品种及行业板块缺少统一 `instrument` 主表注册，导致 `idx_*`、`fut_index_basis_daily`、`mkt_fx_commodity_bars_daily` 以裸字符串代码作主键并重复落盘 `market`、`category`、`spot_index_code`、`sector_name`、`lead_stock`；`ref_industry_membership_intervals` 重复携带三级中文行业名 `l1_name/l2_name/l3_name`；
   - 全湖 20+ 张事实表在已有 8 字节 `instrument_id: Int64` 的同时全部冗余携带变长字符串 `ticker` 列与常量 `source` 列，且 `eq_limit_hit_daily`、`corp_insider_trade_events`、`corp_equity_pledge_weekly`、`fin_metrics_ttm` 存在跨表重复度量列。
3. **表名尾缀 `_pit` / `_ttm` 概念错位，供应商前缀残留与列级 `available_date` 碎片化**：
   - 全湖均遵循 PIT 公理，仅 3 张表挂 `_pit` 后缀反而制造语义歧义，真正缺失的是**全湖异步/跨相位表统一的列级获知日 `available_date: pl.Date`**（现状分散为 `nav_available_date`、`realtime_start`、`first_ann_date`、`ann_date`）；`_ttm` 是列级财务滚动窗口而非表拓扑；
   - `idx_ths_sector_moneyflow_daily` 固化供应商名 `ths`；`mkt_fx_commodity_bars_daily` 拼接子品类；`eq_chip_dist_daily`、`eq_dragon_tiger_inst_daily` 残留非标截断缩写。
4. **现行下游时间对齐散落在业务层，审计揪出 6 处真实隐性 PIT / 数据失真 / 内存爆炸缺陷**：
   - **缺陷 A（财报交易日盘后偷跑 1 天）**：`packages/data/src/ditto_data/lake/financial_ttm.py:19` 将交易日当天 `ann_date = A` 直接映射为 `available_date = A`，而 `panel_builder.py:1327` 做 `allow_exact_matches=True` 的 `join_asof`，导致 `A` 日晚间披露的财报在 `A` 日 `15:00` 收盘特征上被提前偷看；
   - **缺陷 B（4 月中旬“一季报先于年报披露”导致 TTM 断档两周 `Null`）**：`financial_ttm.py:850-927` 在 `2026Q1` 已发而 `2025FY` 未发的两周窗口内发出的 `2026-03-31` 行上 `*_ttm` 全为 `None`，下游单锚点 `join_asof` 直接覆盖掉原本合法有效的 `2025Q3` TTM；
   - **缺陷 C（单发旧期差错更正导致原始报表报告期倒退 5 个季度）**：`panel_builder.py:1318` 对财报仅按 `(instrument_id, available_date)` 取当日最大 `period_end_date`，若无跃迁点单调保护，单独发布两年前旧期重述会使 `join_asof` 匹配回旧报告期；
   - **缺陷 D（两融调出标的僵尸残值无限前向填充）**：`panel_builder.py:1106-1113` 对 `eq_margin_daily` 使用无 `tolerance` 上限的 `backward join_asof`，股票调出两融池后其历史末笔融资余额会被一路填充到随后数年；
   - **缺陷 E（限售解禁排雷完全漏看 `unlock_date`，且业绩预告上修扭亏后旧预亏不失效）**：`panel_builder.py:1388-1424` 对 `corp_share_unlock_events` 仅检查 `trade_date - ann_date <= 30` 而完全未读 `unlock_date`（漏掉招股书/定增提前 1–3 年已公告的解禁洪峰）；对 `fin_earnings_events` 先滤出预亏行再 `join_asof`，导致初版预亏、次版上修扭亏后仍被误判为近期预亏；
   - **缺陷 F（16 年面板 × 事件表先按 `instrument_id` 内连接导致数亿行内存膨胀）**：`panel_builder.py:1699` 先执行 `panel_keys.join(ev_slim, on="instrument_id", how="inner")` 再滤日期，在 1,300 万行面板 × 30 万事件下产生数亿行中间态；同时 `corp_repurchase_events` 缺少按单标的方案批次切段的 `event_key` 状态折叠，直接窗口求和会把月度累计回购额重复累加。
5. **SQLite 单复数规范与实际落库严重撕裂**：
   - `reference.sqlite` 3 表全单数，`lake_catalog.sqlite` 4 复数 + 2 单数，`workstation.sqlite` 51 表中 42 复数 + 9 单数，与 Python 领域实体类及 `<entity>_id` 主键持续失配。
6. **SQLite 与 Parquet 物理索引及 `STRICT` 约束存在真实盲区**：
   - `lake_catalog.sqlite` 全 6 表漏开 `STRICT`（且实盘库 `idx_valuation_daily` 残留历史孤儿 `'all'` 代际记录）；
   - `workstation.sqlite v6` 漏建 **3 条外键子表前导索引**（`paper_reconciliations(session_id)`、`research_dataset_spec(spine_id)`、`research_dataset_snapshot(spine_snapshot_id)`），在 `universe_rebalances` 上重复建了与复合主键完全相同的冗余索引 `idx_universe_rebalances_date`，全仓对紧凑复合键/短键表 **零使用 `WITHOUT ROWID` 聚簇表**，且热状态过滤缺少 Partial Index；
   - 各领域包独立单测引导文件 `_schema.py` 与 `workstation_v6_schema.sql` 缺少自动化 DDL 同构校验；
   - Parquet 写入器当前仅开默认 `statistics=True` 与默认 1 MiB 大页，尚未开启 `statistics="full"`（含 `distinct_count`）与 `64 KiB` 细粒度 Data Page Index，且部分跨年单文件表未按 `instrument_id` 前导排序。

---

## Solution

面向业界顶尖量化数据工程标准，在**不打断、不作废当前后台运行的 `2010–2026` 全史回补**且**零新增第三方生产依赖**（纯原生 Rust `polars 1.43.2` + `SQLite 3.53.1`）前提下，拆分为 **5 个正交原子 PR 子批次（`G5A → G5B-1 → G5B-2 → G5C → G5D`）** 完成数据层一次性终极纯化：

1. **立宪与单数化总纲（`G5A`）**：三套 SQLite 共 **64 张关系表**（`reference` 7 表、`lake_catalog` 6 表、`workstation` 51 表）100% 统一为 ISO/IEC 11179-5 单数英文名词 `snake_case` + 全表 `STRICT`；Parquet 黄金数据湖彻底淘汰 `_pit` / `_ttm` 表后缀与任何 `cross` 跨品类杂烩表，统一为 `<domain>_<单数 entity>_<topology>` **4 类正交物理时间拓扑**（`_daily|_weekly|_monthly`、`_vintages`、`_events`、`_intervals`）；先行升级 `reference.sqlite v3`（7 表全域主数据，一次性支持 10 类正交 `asset_class`、可空 `futures_product.spot_instrument_id` 与预建 `cb_profile`，确保后续 [local-224](local-224.md) 与 [local-204](local-204.md) 零二次建表迁移）与 `lake_catalog.sqlite v2`（6 表 `STRICT`）。
2. **`LakeQueryService` 深模块双协议与时间拓扑代数闭环（`G5B-1`）**：将散落在下游的脆弱时间关联逻辑统一收回底座，物理隔离只读窄协议 **`AlignedLakeReader`**（仅暴露严格 `1:1` 同构的 `query_aligned` 与受右边界掩码保护的 `query_active_events`，注入特征面板与回测引擎）与 **`RawLakeReader`**（仅限 Doctor/审计/原始详情）；一次性根治上述 6 处现行隐性缺陷并锁定 6 大时间拓扑回归单测。
3. **Parquet 黄金数据湖 27→34 表分品类三层正交重划与净身切换（`G5B-2`，零 `cross` 表）**：完成双时钟与跨品类正交拆表——`etf_bar_daily` + `etf_nav_daily`、`rate_cn_yield_daily` + `macro_cn_indicator_vintages`、`rate_us_yield_daily` + `macro_us_indicator_vintages`、`idx_bar_daily`（纯境内 `POST_CLOSE`）+ `idx_global_bar_daily`（海外股指独立成表）、`fx_bar_daily`（外汇独立成表）+ `commodity_spot_bar_daily`（现货贵金属独立成表）、以及 3 张 SCD2 区间表（`ref_industry_intervals` 含 `'sw_pit'`、`ref_security_status_intervals`、`ref_margin_eligibility_intervals`）；全湖纯 `instrument_id: Int64` 化（剥离 `ticker`、`source`、静态列、跨表重复列与派生布尔列）、Polars `statistics="full"` + `64 KiB` Page Index 写盘与全栈消费者同步切换。
4. **`workstation.sqlite v6 → v7` 51 表全单数化与物理索引加固（`G5C`）**：42 张复数表改单数、7 张紧凑表启用 `STRICT WITHOUT ROWID`、补齐 3 条漏建外键前导索引、删除重复主键索引、新增 3 条热路径 Partial Index，并落地领域包 `:memory:` `_schema.py` 与权威迁移库的自动化 DDL 同构门禁。
5. **零网络重拉离线原子迁移与本机 16 年全史实盘切库（`G5D`）**：落地 `ditto ops migrate-data-architecture`，在已完结的 `2010–2026` 27 表回补基线上，断网（**0 次 HTTP 请求**）在 `< 30 秒` 内将本地 27 表 Parquet 与三套 SQLite 原子升级至 **34 表分品类终局形态**，内联 `DataLakeDoctor` 34/34 全绿终验，异常字节级自动回滚。

---

## User Stories

1. 作为全栈架构维护者，我希望设计宪章与三套 SQLite（`reference` 7 表、`lake_catalog` 6 表、`workstation` 51 表，共 64 张表）100% 遵循 ISO/IEC 11179-5 单数英文名词 `snake_case` + `STRICT`，使表名、主键 `<entity>_id` 与 Python 领域实体类 1:1 同构，且在 `v7` 后至 `v0.1.0` 无需再发生任何整库重建迁移。
2. 作为编写因子与查询的量化研究者，我希望 Parquet 数据湖全面淘汰 `_pit` 与 `_ttm` 表后缀，仅保留 `_daily|_weekly|_monthly`、`_vintages`、`_events`、`_intervals` 四类时间拓扑，仅看表名即可唯一确定主键与关联算子。
3. 作为构建无未来函数回测系统的开发者，我希望所有异步披露表与跨相位网格表统一持久化经过 `first_trading_day_strictly_after(ann_date)`（严格 `> ann_date`，消除周五/周六落款漂移）折算的非空 `available_date: pl.Date`（同时保留原始 `ann_date` 作审计）。
4. 作为在夜间回测早盘竞价策略或在早间重算收盘因子的研究者，我希望 `EvaluationSpine(frame, decision_phase)` 与外部截断边界 `QueryClock` 正交解耦，在越界时立即抛 `ClockBoundError`，彻底杜绝跨相位回测时的日内偷价与错位。
5. 作为依赖特征面板与回测引擎的架构师，我希望通过窄协议 `AlignedLakeReader` 强制所有面板特征走严格保证 `out.height == spine.frame.height` 且主键顺序同构的 `query_aligned`，物理封死手写无界 `join_asof` 或 `spine × events` 笛卡尔膨胀的后门。
6. 作为使用两融与跨市场宏观特征的研究者，我希望同日历 `NEXT_PRE_OPEN` 日线表（如 `eq_margin_daily`）按日历位移做等值左连接（调出两融池次日准确归 `Null`，消除僵尸残值），跨市场/周/月频表强制受 `max_staleness` 陈旧度窗口约束（中登股权质押周报对齐 `+2` 交易日周二披露滞后）。
7. 作为在 4 月财报季运行实盘估值与质量因子的研究者，我希望财报跃迁点折叠显式分离单季锚点 `q0` 与连续 4 季闭合锚点 `q0_ttm`（且严格使用日历季度算术支持 `VintageAlignSpec(fiscal_lags=(0, 1, 4))`），既防止旧期差错更正导致报告期倒退，也消除“一季报早于年报披露”两周窗口内的 TTM 断档 `Null`。
8. 作为使用限售解禁、股东减持、股份回购与业绩预告排雷的研究者，我希望事件表通过 `[available_date, superseded_date)`（读取时严格钳制 `superseded_date > clock.as_of_date → 9999-12-31` 防右边界泄露，回购按单标的状态机切段生成 `event_key`）与双锚点 `EventWindowSpec(anchor_col, offset_start, offset_end)` 在事件侧预交集降维，原生支持已知未来 `[0, +30d]` `unlock_date` 解禁预警且将内存峰值压在百兆内。
9. 作为消费申万行业与证券状态区间的回测研究者，我希望 `_intervals` 表投影至已知生效轴 `effective_from = max(raw_effective_from, available_date)` 并以非空哨兵 `9999-12-31` 链式封口（零过渡日黑洞、零重叠、吃满 Parquet Zone Map），`ref_industry_intervals` 同时提供 `'sw_2014'`、`'sw_2021'` 与连续无穿越口径 `'sw_pit'`，且对齐输出自动剥离 `effective_to`。
10. 作为 ETF 轮动与折溢价套利研究者，我希望 `etf_bars_nav_daily` 按真实发布时钟拆分为 `etf_bar_daily`（`wave1` `POST_CLOSE`，零回写）与 `etf_nav_daily`（`wave3/4` `available_date` 门控），消灭 `etf_daily_composite` 特例与每日 3 次覆写，按 `QueryClock` 动态关联计算无前视折溢价率。
11. 作为使用 ERP 与跨市场宏观滤网的研究者，我希望彻底取消 `cross` 跨资产杂烩表，将中债与美债日频国债收益率拆分为 `rate_cn_yield_daily`（`wave1` `POST_CLOSE`）与 `rate_us_yield_daily`（`wave4` `available_date`），将海外股指、外汇与现货贵金属分别拆分为独立的 `idx_global_bar_daily`、`fx_bar_daily`、`commodity_spot_bar_daily`（全表纯 `(instrument_id, trade_date)` 主键），使每张表拥有单一纯粹的品类语义与可见相位。
12. 作为维护多品种主数据的开发者，我希望股票、ETF、境内/全球指数、境内/全球期货、可转债、逆回购、外汇、大宗商品、加密货币与基准利率统一注册进 `reference.sqlite v3` 的 `instrument` 表（10 类 `asset_class`）分配全局唯一 `instrument_id: Int64`，并将专有静态属性一次性收敛至 `etf_profile`、`cb_profile`、`futures_product`、`taxonomy_sector` 四张正交聚簇表。
13. 作为运行 16 年全市场多因子回测的研究者，我希望全湖证券/指数/跨市场事实表仅以 8 字节 `instrument_id: Int64` 作实体键，彻底剥离 `ticker`、`source`、静态属性列、跨表重复列与纯派生布尔列。
14. 作为执行历史 ST 排雷、曾用名核对与两融做空约束的研究者，我希望 `is_st` + `namechange` 抽离为 `ref_security_status_intervals`，两融标的资格抽离为 `ref_margin_eligibility_intervals`，毫秒级还原任意历史日截面状态。
15. 作为在工作台高频切换单标的 K 线与跨年面板的用户，我希望 Polars Parquet 写盘启用 `statistics="full"`、`data_page_size=65_536`（64 KiB 细粒度 Page Index）及单文件表 `instrument_id` 前导排序，在不引入重型第三方依赖的前提下兼顾截面扫描与单标的点查裁剪。
16. 作为维护 SQLite 性能与完整性的工程师，我希望三库对紧凑复合键/短键表启用 `WITHOUT ROWID` 聚簇表，补齐 `instrument_alias` 及 `workstation` 全部 3 条漏建外键前导索引，删除冗余重复索引并为热状态查询建立 Partial Index。
17. 作为保障数据库演进纪律的架构师，我希望生产运行时 `WorkstationDatabase` 100% 仅由 `PRAGMA user_version` 迁移管辖，并通过自动化架构测试强制各领域包单测 `:memory:` `_schema.py` 与 `workstation_v7_schema.sql` 字节级语义同构。
18. 作为 Web 工作台与 `/api/v1` 用户，我希望事实表剥离 `ticker` 后由查询/DTO 边界通过内存常驻 `ReferenceStore` 自动拼装展示用 `ticker` 与 `name`，确保 UI 与 API 体验零退化，同时后续 [local-224](local-224.md) 跨市场扩表（`34 + 3 = 37` 表）与 [local-204](local-204.md) 多资产扩表（`37 + 2 = 39` 表）直接零迁移对齐同一单数纯 `instrument_id` 契约。
19. 作为刚跑完 16 年全史回补的用户，我希望 `ditto ops migrate-data-architecture`（支持 `--dry-run` 与 `--yes`）在完全断网（0 次 HTTP 请求）下数秒内原地完成 27→34 表与三库无损升级，前置核验互斥锁、磁盘空间与在线预迁备份，任何一步或内联 Doctor 校验不过立即完整回滚。
20. 作为长期运维工作站的用户，我希望 `DataLakeDoctor` 强制守护 `_intervals` 同体系零重叠与 `9999-12-31` 非空哨兵、全湖 `instrument_id` 100% 存在于 `reference.instrument`、SQLite 100% 单数 `STRICT` 与无孤儿分区代际。

---

## Implementation Decisions（详细技术规格）

### 1. 执行拓扑与 Worktree 隔离编排（5 个正交原子 PR 子批次）

```mermaid
flowchart LR
    G5A["G5A: 宪章立宪 + reference v3 (7表10品类) + lake_catalog v2 (6表)"] --> G5B1["G5B-1: AlignedLakeReader 深模块双协议 + 四类拓扑对齐代数 + 6大PIT缺陷修复"]
    G5B1 --> G5B2["G5B-2: Parquet 27->34表分品类三层正交切表(零cross) + 去冗余净身 + 全栈切换"]
    G5B2 --> G5C["G5C: workstation v6->v7 (51表全单数) + WITHOUT ROWID / FK / Partial Index"]
    G5C --> G5D["G5D: 零重拉离线原子迁移器 + 本机 2010-2026 16年全史实盘切库终验"]
```

- **为什么将 `G5B` 拆为 `G5B-1` 与 `G5B-2` 两道独立 PR**：
  - `G5B-1` 专注于最高复杂度的**时间拓扑代数、双时钟协议与 6 处现行 PIT/内存缺陷修复**（不改表名，文件改动半径 `< 20` 个核心文件），使 `/code-review` 与 `/correctness-review` 能以 100% 信噪比对时间代数做对抗式形式化审查；
  - `G5B-2` 在时间代数已锁定全绿的基础上，纯粹执行确定性的 **27→34 表分品类物理 Schema 重划（零 `cross` 表）、双时钟拆表、去 `ticker`/静态列净身与全栈接线切换**，每道 PR 均可独立通过 `task verify-push` + 远端 CI Gate 合并。
- **与本地全史数据的物理安全隔离**：所有开发与测试均在独立特性分支/隔离临时目录中进行，不触碰主工作树 `/Users/chevy/Desktop/code/ditto/data/` 下已完结落盘的 `2010–2026` 全史黄金文件，直至 `G5D` 预演通过后原子切库。

---

### 2. Layer 1：`reference.sqlite` (`v2 → v3`) 与 `lake_catalog.sqlite` (`v1 → v2`) 精确 DDL 规格（`G5A`）

#### 2.1 `reference.sqlite` (`v3`，7 张单数 `STRICT` 表，主数据唯一权威源）

- **确定性全域 `instrument_id: Int64` 分配命名空间**（保持既有股票/ETF ID 100% 不变，避免重编历史账本与既有 Parquet）：
  - 既有已注册证券（股票/ETF 等）：100% 原值保留其现有 `instrument_id`；
  - 新增/纳管品种（境内与全球指数 `index`、境内与全球期货连续品种 `futures`、可转债 `cb`、交易所逆回购 `repo`、外汇与美元指数 `fx`、大宗现货 `commodity`、核心加密资产 `crypto`、国债收益率基准期限 `rate`）：统一通过 `ReferenceStore` 确定性分配器（在当前最大 `instrument_id` 之上按 `(asset_class, vendor_code)` 稳定递增分配并持久化入 `instrument` 表，同一 `vendor_code` 幂等返回同一 `instrument_id`）。

| 表名（单数） | 存储选项 | 主键 / 外键 / 唯一约束 | 精确列契约 | 索引契约 |
|---|---|---|---|---|
| **`instrument`**<br>（原 `instrument_master`） | `STRICT` | `instrument_id INTEGER PRIMARY KEY`<br>`UNIQUE (vendor_code)` | `instrument_id INTEGER`、`vendor_code TEXT NOT NULL`（原 `ts_code`）、`ticker TEXT NOT NULL`、`name TEXT NOT NULL`、`asset_class TEXT NOT NULL CHECK (IN ('stock','etf','index','futures','cb','repo','fx','commodity','crypto','rate'))`、`exchange TEXT NOT NULL`、`board TEXT`、`market_region TEXT NOT NULL DEFAULT 'CN'`（`'CN'`/`'HK'`/`'US'`/`'GLOBAL'`）、`currency TEXT NOT NULL DEFAULT 'CNY'`、`list_date TEXT`、`delist_date TEXT`、`is_active INTEGER NOT NULL DEFAULT 1 CHECK (IN (0,1))`、`updated_at TEXT NOT NULL CHECK (updated_at LIKE '%Z')`（剥离 ETF 专属 4 列至 `etf_profile`） | `idx_instrument_asset_exchange (asset_class, exchange, is_active)`<br>`idx_instrument_ticker (ticker)` |
| **`etf_profile`**<br>（新建正交扩展表） | `STRICT WITHOUT ROWID` | `instrument_id INTEGER PRIMARY KEY REFERENCES instrument(instrument_id) ON DELETE CASCADE` | `instrument_id INTEGER`、`etf_category TEXT NOT NULL`、`settlement_days INTEGER NOT NULL`（原 `settlement_cycle`）、`price_limit_rate REAL NOT NULL`、`nav_lag_days INTEGER NOT NULL DEFAULT 0`、`underlying_index_id INTEGER REFERENCES instrument(instrument_id)` | 主键 B-Tree 即聚簇索引 + `idx_etf_profile_underlying (underlying_index_id) WHERE underlying_index_id IS NOT NULL` |
| **`cb_profile`**<br>（新建可转债静态条款表，供 [local-204](local-204.md) `S4C` 零迁移直接写入） | `STRICT WITHOUT ROWID` | `instrument_id INTEGER PRIMARY KEY REFERENCES instrument(instrument_id) ON DELETE CASCADE` | `instrument_id INTEGER`、`underlying_instrument_id INTEGER NOT NULL REFERENCES instrument(instrument_id)`（正股 ID，支撑双低联动与债转股成本结转核验）、`par_value REAL NOT NULL DEFAULT 100.0`、`issue_size_cny REAL`、`maturity_date TEXT`、`convert_start_date TEXT`、`convert_end_date TEXT`、`initial_convert_price REAL`、`redeem_trigger_ratio REAL NOT NULL DEFAULT 1.30`、`put_trigger_ratio REAL NOT NULL DEFAULT 0.70` | 主键聚簇 + 外键前导索引 `idx_cb_profile_underlying (underlying_instrument_id)` |
| **`futures_product`**<br>（新建期货品种规格表，兼容境内与 [local-224](local-224.md) 全球期货） | `STRICT WITHOUT ROWID` | `product_code TEXT PRIMARY KEY`（如 `'IF'`/`'IH'`/`'IC'`/`'IM'`/`'AU'`/`'AG'`/`'ES'`/`'NQ'`/`'YM'`/`'GC'`/`'SI'`） | `product_code TEXT`、`instrument_id INTEGER NOT NULL UNIQUE REFERENCES instrument(instrument_id)`、`spot_instrument_id INTEGER REFERENCES instrument(instrument_id)`（期指/金银指向对应现货指数或现货金银 `instrument_id`，无对应湖内现货行的实物期货允许 `NULL`）、`exchange TEXT NOT NULL`、`contract_multiplier REAL NOT NULL`、`default_margin_ratio REAL NOT NULL` | 主键聚簇 + `UNIQUE(instrument_id)` + `idx_futures_product_spot (spot_instrument_id) WHERE spot_instrument_id IS NOT NULL` |
| **`taxonomy_sector`**<br>（新建多体系板块字典） | `STRICT WITHOUT ROWID` | `PRIMARY KEY (taxonomy, sector_code)` | `taxonomy TEXT NOT NULL`（`'sw_2014'`/`'sw_2021'`/`'sw_pit'`/`'ths'`/`'csrc'`）、`sector_code TEXT NOT NULL`、`sector_name TEXT NOT NULL`、`level INTEGER NOT NULL CHECK (level BETWEEN 1 AND 3)`、`parent_code TEXT`、`is_active INTEGER NOT NULL DEFAULT 1 CHECK (IN (0,1))` | 主键 `(taxonomy, sector_code)` 聚簇 + `idx_taxonomy_sector_parent (taxonomy, parent_code) WHERE parent_code IS NOT NULL` |
| **`instrument_alias`** | `STRICT` | `alias_id INTEGER PRIMARY KEY AUTOINCREMENT`<br>`UNIQUE (source, alias_code, effective_from)` | `alias_id INTEGER`、`instrument_id INTEGER NOT NULL REFERENCES instrument(instrument_id)`、`source TEXT NOT NULL`、`alias_code TEXT NOT NULL`、`effective_from TEXT NOT NULL`、`effective_to TEXT` | 保留唯一约束 `(source, alias_code, effective_from)`（删列序颠倒的冗余 `idx_instrument_alias_lookup`）；**新增外键前导索引 `idx_instrument_alias_instrument_effective (instrument_id, effective_from)`** |
| **`trading_calendar`** | `STRICT WITHOUT ROWID` | `PRIMARY KEY (exchange, trade_date)` | `exchange TEXT NOT NULL`、`trade_date TEXT NOT NULL`、`is_open INTEGER NOT NULL CHECK (IN (0,1))`、`session_ordinal INTEGER`、`prev_open_date TEXT`、`next_open_date TEXT` | 主键 `(exchange, trade_date)` 物理聚簇 + `idx_trading_calendar_open (exchange, is_open, trade_date)` |

- **`ReferenceReaderPort` 新增权威日历与主档原语**：
  - `first_trading_day_strictly_after(day: date, *, exchange: str = "SSE") -> date`：底层 `bisect_right(open_days, day)`（严格满足返回日 `> day`；日历未覆盖右界时 fail-closed 抛 `LookupError`，严禁使用 `ceil_to_trading_day + 1`）；
  - `offset_trading_days(day: date, offset: int, *, exchange: str = "SSE") -> date`：支持将任意自然日/交易日精确前移或后移 `k` 个开市交易日；
  - 内存常驻 `instrument_id <-> (ticker, name, asset_class, board)` 与 `etf_profile` / `cb_profile` / `futures_product` / `taxonomy_sector` `O(1)` 字典快照缓存（随本地写入计数器自动失效刷新），供应用层和 HTTP DTO 零 SQL I/O 拼装展示用 `ticker` / `name` 及静态合约属性。

#### 2.2 `lake_catalog.sqlite` (`v2`，6 张单数 `STRICT` 表）

| 新版单数表名 | 原表名 | 存储选项 | 核心变更与索引加固 |
|---|---|---|---|
| **`lake_generation`** | `lake_generations` | `STRICT` | `lake_generation_id INTEGER PRIMARY KEY AUTOINCREMENT`；索引升级为 `idx_lake_generation_latest (dataset_key, partition_key, lake_generation_id DESC)`；迁移时清理非按年表/按年表的孤儿历史 `partition_key`（如按年表残留的 `'all'` 记录） |
| **`dataset_watermark`** | `dataset_watermarks` | `STRICT WITHOUT ROWID` | `dataset_key TEXT PRIMARY KEY` 短键聚簇（行宽 `< 140B`） |
| **`ingestion_run`** | `ingestion_runs` | `STRICT` | `run_id TEXT PRIMARY KEY`；保留 `(wave, started_at DESC)` 与 `(dataset_key, started_at DESC)` 索引 |
| **`dq_anomaly`** | `dq_anomalies` | `STRICT` | **删除冗余供应商列 `ts_code`**（仅留 `instrument_id INTEGER`）；新增未决异常部分索引 **`idx_dq_anomaly_open ON dq_anomaly (severity, detected_at DESC) WHERE disposition = 'open'`** |
| **`historical_drift_log`** | 同名 | `STRICT` | 补齐 `STRICT` 与 `CHECK (json_valid(sample_keys_json))` |
| **`alert_dispatch_log`** | 同名 | `STRICT` | 补齐 `STRICT`；保留去重索引 `(rule_key, subject_key, trade_date, channel)` 与 `(dispatched_at DESC)` |

---

### 3. 深模块双协议与四类时间拓扑代数精确契约（`G5B-1`）

#### 3.1 强类型值对象与窄协议签名（`ditto_kernel` / `ditto_data.lake`）

```python
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from enum import IntEnum
from typing import Literal, Protocol
import polars as pl
from ditto_kernel.query_clock import QueryClock


class ClockPhase(IntEnum):
    PRE_OPEN = 0    # 09:00 CST 早盘集合竞价前
    POST_CLOSE = 1  # 20:30 CST 晚间收盘跑批后


@dataclass(frozen=True, slots=True)
class EvaluationSpine:
    """目标评估网格：主键为 (instrument_id, trade_date) 或无实体表 (trade_date,)。"""
    frame: pl.DataFrame
    decision_phase: ClockPhase


@dataclass(frozen=True, slots=True)
class VintageAlignSpec:
    """_vintages 状态跃迁点预折叠规约。"""
    fiscal_lags: tuple[int, ...] = (0,)          # 日历季偏移 q0 - lag，如 (0, 1, 4)
    prevent_period_regression: bool = True       # 过滤旧期差错更正引发的 q0 报告期倒退
    dual_ttm_anchor: bool = True                 # fin_metric_vintages 分离 q0 (单季) 与 q0_ttm (连续4季闭合)


type EventAggOp = Literal["count", "any", "sum", "min", "max"]


@dataclass(frozen=True, slots=True)
class EventWindowSpec:
    """_events 事件侧预交集滑动窗口压平规约（输出严格 1:1 对齐 spine）。"""
    anchor_col: str = "available_date"           # 信息到达锚点 "available_date" 或已知日程锚点如 "unlock_date"
    offset_start: int = -30                      # 相对评估日 d 的有符号起偏移（自然日，如过去30天=-30，未来窗口=0）
    offset_end: int = 0                          # 相对评估日 d 的有符号止偏移（自然日，如过去窗口=0，未来30天=+30）
    aggs: tuple[tuple[str, EventAggOp, str], ...] = ()  # (source_col_or_star, op, output_alias)
    filter_expr: pl.Expr | None = None           # 注意：必须在全版本链算完 superseded_date 之后再应用！


class AlignedLakeReader(Protocol):
    """注入 FactorPanelBuilder、回测引擎与研究特征导出的唯一只读窄视图（物理禁绝裸 query 旁路）。"""

    def query_aligned(
        self,
        dataset_key: str,
        *,
        spine: EvaluationSpine,
        clock: QueryClock,
        columns: Sequence[str] | None = None,
        partition_filter: Mapping[str, str] | None = None,
        vintage_spec: VintageAlignSpec | None = None,
        event_window: EventWindowSpec | None = None,
    ) -> pl.DataFrame: ...

    def query_active_events(
        self,
        dataset_key: str,
        *,
        clock: QueryClock,
        start_date: date | None = None,
        end_date: date | None = None,
        instrument_ids: Sequence[int] | None = None,
        columns: Sequence[str] | None = None,
    ) -> pl.DataFrame: ...


class RawLakeReader(Protocol):
    """仅限 DataLakeDoctor、运维审计 CLI 与单标的原始公告详情 UI 服务使用。"""

    def query(
        self,
        dataset_key: str,
        *,
        clock: QueryClock,
        start_date: date | None = None,
        end_date: date | None = None,
        instrument_ids: Sequence[int] | None = None,
        columns: Sequence[str] | None = None,
    ) -> pl.DataFrame: ...
```

#### 3.2 六大核心时间代数与防破窗硬不变量

1. **双时钟边界校验（入口快速失败）**：
   - 将 `QueryClock.phase` 映射为 `ClockPhase`（`PRE_OPEN=0, POST_CLOSE=1`）；若 `spine.frame` 非空且 `(max(spine.trade_date), spine.decision_phase) > (clock.as_of_date, clock_phase)`，立即抛出 `ClockBoundError`。
   - 入参完整性快速失败：目标表拓扑为 `_events` 但 `event_window is None` → 抛 `LakeAlignmentContractError`；目标表为含多分类体系的 `_intervals`（如 `ref_industry_intervals`）但未传唯一 `partition_filter={"taxonomy": ...}` → 抛 `LakeAlignmentContractError`。
   - 出口 `1:1` 同构硬断言：内部为输入 `spine.frame` 附加临时 `_spine_row_id = pl.int_range(0, spine.frame.height)`，对齐完成后按 `_spine_row_id` 还原精确行序并剥离辅助列，强制断言 `result.height == spine.frame.height`，支撑下游直接横向 `pl.concat(..., how="horizontal")`。
2. **固定频率网格表的两类对齐（根除 `eq_margin_daily` 僵尸残值与跨相位偷价）**：
   - **同日历 `_daily` 表（严禁用无界 `join_asof`）**：
     - `availability_phase == "POST_CLOSE"`（如 `eq_bar_daily`、`etf_bar_daily`、`idx_bar_daily`、`rate_cn_yield_daily`）：当 `spine.decision_phase == POST_CLOSE` 时按 `trade_date == d` 等值左连接；当 `spine.decision_phase == PRE_OPEN` 时将源表 `trade_date` 经日历映射至 `next_trading_day(trade_date) == d`（即 `d` 早盘只见 `prev_trading_day(d)` 收盘行）做等值左连接；
     - `availability_phase == "NEXT_PRE_OPEN"`（如 `eq_margin_daily`、`idx_valuation_daily`）：入湖即持久化 `available_date = first_trading_day_strictly_after(trade_date)`；无论 `spine.decision_phase` 为 `PRE_OPEN` 还是 `POST_CLOSE`，统一按 `available_date == d` 做 **Left Equi-Join**——标的调出两融池次日无记录即准确归 `Null`。
   - **跨日历 / 低频网格 / 滞后净值表（`etf_nav_daily`、`idx_global_bar_daily`、`rate_us_yield_daily`、`fx_bar_daily`、`commodity_spot_bar_daily`、`corp_equity_pledge_weekly`、`idx_constituent_weight_monthly`，及 [local-224](local-224.md) `crypto_bar_daily` / `fut_global_bar_daily`）**：
     - 入湖统一持久化折算至 A 股开市日的非空 `available_date`（其中 `corp_equity_pledge_weekly` 按中登周二挂网实情设为 `offset_trading_days(trade_date, +2)`；跨时区外盘/美债/外汇/现货商品/加密日线折算为 `first_trading_day_strictly_after(trade_date)`，当长假多日映射至同一 `available_date` 时先按 `(instrument_id, available_date)` 取最新 `trade_date`）；
     - 统一按 `available_date <= d` 执行带 `LakeDatasetSpec.max_staleness` 容忍上限的 `backward join_asof`（跨市场/ETF净值 `15d`、周频 `21d`、月频 `45d`；当 `d - matched_available_date > max_staleness` 时自动置 `Null`）；
     - 对无 `instrument_id` 的全局宏观表（`macro_cn_indicator_vintages`、`macro_us_indicator_vintages`），先在 `spine.frame.select("trade_date").unique().sort("trade_date")`（仅数千行）上完成对齐，再 Left Join 广播回 `spine`。
3. **`_vintages` ~40 万状态跃迁点预折叠、双锚点 `(q0, q0_ttm)` 与日历季严格寻址**：
   - 修复 `financial_ttm.py:19`：所有财报与财务指标 `available_date` 统一走 `first_trading_day_strictly_after(eff_ann_date)`（消除交易日当天 `POST_CLOSE` 1 天偷跑）；
   - 在 `~40 万` 个 `(instrument_id, available_date)` 状态跃迁点（比 1,300 万行日频 `spine` 小 30 倍）上完成预折叠：
     - **防跨期重述倒退**：对单标的按 `available_date` 升序维护累计最高已知报告期 `q0 = cum_max(period_end_date)`；当旧期重述（如 `2026-05-15` 更正 `2024Q4` 或 `2025Q1`）到达时，锚点仍锁定在 `q0`（如 `2026Q1`）并在该跃迁点刷新受影响滞后期与 YoY/TTM；
     - **4 月“一季报先于年报披露”双锚点分离**：对 `fin_metric_vintages` 显式分离单季/资产负债时点锚点 `q0 = max_visible(period_end_date)` 与滚动闭合锚点 `q0_ttm = max_visible(period_end_date where TTM chain is non-null)`（`FY_prev` 严守日历 `(year - 1)-12-31`），使 `04-16 .. 04-28` 期间单季指标与单季 YoY 即刻更新至 `2026Q1`，同时 `*_ttm` / `*_8q` 合法维持 `2025Q3` 闭合值直至 `04-29` 年报可见后无缝跳升至 `2026Q1` TTM（附 `_anchor_period_end` 与 `_ttm_anchor_period_end` 审计列）；
     - **日历季度算术多期展开**：`VintageAlignSpec(fiscal_lags=(0, 1, 4))` 严禁做行号 `.shift()`（避免 IPO 前及北交所早期半年度报表缺 `Q1/Q3` 串位），统一按标准季序号 `q_idx - lag` 精确寻址（缺失期填 `Null`），列名确定性输出为 `lag=0 → {col}`、`lag=k (k>=1) → {col}_fq{k}`，最后向 `spine` 做一次线性 `join_asof`。
4. **`_intervals` 已知生效轴链式投影、`9999-12-31` 哨兵与 `O(N)` 无笛卡尔对齐**：
   - 入湖构建 `_intervals` 时保留 `raw_effective_from: pl.Date` 备查，令主区间起点 `effective_from = max(raw_effective_from, available_date)`，按同标的（及同 `taxonomy`）时间序链式封口 `prev.effective_to = next.effective_from`（若投影后 `effective_from >= effective_to` 则折叠消去），未完结段统一填非空哨兵 **`date(9999, 12, 31)`**（消灭过渡日空集黑洞，且无需 `COALESCE` 即可命中 Parquet Min/Max Zone Map）；
   - `ref_industry_intervals` 显式物化 `'sw_2014'`、`'sw_2021'`（`available_date >= 2021-12-13`）及连续无穿越口径 **`'sw_pit'`**（`2021-12-13` 前为 `sw_2014`，该日起无缝切换至 `sw_2021`）；
   - `query_aligned` 利用同体系内区间互不重叠不变量，执行单次 `O(N)` `join_asof(left_on="trade_date", right_on="effective_from", by="instrument_id", strategy="backward")` + `pl.when(trade_date < effective_to)` 掩码，并在返回前强制 `.drop(["effective_from", "effective_to", "raw_effective_from", "available_date"])` 隐藏未来结束日。
5. **`_events` 状态机切段、`superseded_date` 右边界防泄露与事件侧区间预交集算法**：
   - **确定性 `event_key` 与生命周期建模**：
     - `corp_dividend_events` / `etf_dividend_events`：`event_key = "{instrument_id}:{period_end_date or base_date}"`；
     - `fin_earnings_events`：`event_key = "{instrument_id}:{event_type}:{period_end_date}"`；
     - `corp_holder_count_events`：`event_key = "{instrument_id}:{record_date}"`；
     - `corp_repurchase_events`（上游无 `plan_id`）：入湖 ETL 按单标的时间序列执行**状态机切段（Sessionization）**——跟踪方案状态流转，遇到终态（`完成` / `实施完毕` / `停止实施` / `股东大会未通过` / `取消`）封口当前 `plan_seq`，后续新出现预案/进展递增生成 `event_key = "{instrument_id}:repurchase:{plan_seq}"`，并标记 `is_cancelled: pl.Boolean`。
   - **右边界防泄露铁律**：
     - 入湖时对同一 `(event_key, available_date)` 按最高阶段去重并生成下一版取代日 `superseded_date`（末版 `9999-12-31`）；
     - 在 `query_active_events` 与 `query_aligned` 读取入口，**先执行 `available_date <= clock.as_of_date` 截断，立即在全量版本链上将 `superseded_date > clock.as_of_date` 强制钳制重置为 `date(9999, 12, 31)`，最后才允许执行业务 `filter_expr`**（既封死 `superseded_date` 泄露 5 天后终止公告的通道，又保证“初版预亏、次版上修扭亏”在扭亏生效日自动截断旧预亏的有效期）。
   - **事件侧预交集 + 交易日序号差分前缀和（根除 `13M × 300k` 内存爆炸）**：
     - 对任意 `EventWindowSpec(anchor_col, offset_start, offset_end)`，先在数十万行事件表侧求交集：
       `_eff_from = max(available_date, anchor_col - offset_end)`，`_eff_to = min(superseded_date, anchor_col - offset_start + 1d)`，直接剪枝丢弃 `is_cancelled` 或 `_eff_from >= _eff_to` 的记录；
     - 对 `count` / `any` / `sum` 聚合，通过二分查找 `search_sorted` 将 `[_eff_from, _eff_to)` 映射至紧凑开市交易日整数序号 `0..T-1`，执行 `O(N_spine + N_events)` 差分前缀和还原到 `spine`；对 `min` / `max` 聚合在剪枝后的窄窗口（宽度恒 `<= offset_end - offset_start + 1`）上做有界扫描，峰值内存压制在百兆以内；
     - 将 `FactorPanelBuilder` 限售解禁排雷升级为 `EventWindowSpec(anchor_col="unlock_date", offset_start=-15, offset_end=30, ...)`（覆盖即将到期与刚解禁洪峰，且严格受 `available_date <= d` 门控）。
6. **Parquet 物理写入与索引契约（零新增生产依赖，基于纯原生 Rust `polars 1.43.2`）**：
   - 经环境实测校验：当前工作区为纯原生 Rust `polars 1.43.2`（未安装 `pyarrow` / `duckdb`），遵循 `AGENTS.md` 简洁与零不必要生产依赖原则，**不引入 ~80 MB 的 `pyarrow` 依赖**；
   - `LakePartitionWriter` 统一配置：`compression="zstd"`、`compression_level=3`、`row_group_size=131_072`、**`data_page_size=65_536`（64 KiB 细粒度数据页，写出原生 Parquet V2 ColumnIndex / OffsetIndex Page Index）** 与 **`statistics="full"`（完整写出 `min`、`max`、`null_count`、`distinct_count`）**；
   - 排序局部性优化：高基数按年截面表按 `(trade_date, instrument_id)` 排序（单 Row Group 约 24 个交易日）；跨年单文件表（`_vintages`、`_intervals`、`_events`）统一按 **`(instrument_id, available_date / effective_from)`** 排序，使 `pl.scan_parquet` 单标的点查直接利用 Row Group Zone Map + 64 KiB Page Index 裁剪掉 99%+ 无关数据块。

---

### 4. Layer 2 & Layer 3：Parquet 黄金数据湖 34 表分品类精确 Schema 规格（`G5B-2`，零 `cross` 表）

| # | 域 | 新版规范表名（34 表） | 原表名 / 离线拆分来源 | 物理路径模板 | 波次 | 拓扑与可见相位 | `max_staleness` | 精确主键（PK） | 保留 / 新增核心业务列 | 剥离冗余列 / 迁移去向 |
|---|---|---|---|---|---|---|---|---|---|---|
| 1 | **Equity** | `eq_bar_daily` | `eq_bars_daily` | `eq/bar_daily/{year}.parquet` | `wave1` | `_daily` (`POST_CLOSE`) | — | `(instrument_id, trade_date)` | `open, high, low, close, pre_close, volume, amount, adj_factor, up_limit, down_limit, limit_rule, limit_source, is_suspended, suspend_timing, adj_status` | 删 `ticker, source`；`board → instrument`；`is_st → ref_security_status_intervals`；`is_limit_*` 改为读取向量化派生 |
| 2 | | `eq_valuation_daily` | 同名 | `eq/valuation_daily/{year}.parquet` | `wave1` | `_daily` (`POST_CLOSE`) | — | `(instrument_id, trade_date)` | `pe, pe_ttm, pb, ps, ps_ttm, dividend_yield, dividend_yield_ttm, total_market_cap, float_market_cap, total_shares, float_shares, free_float_shares, free_float_turnover_rate, volume_ratio` | 删 `ticker` |
| 3 | | `eq_moneyflow_daily` | 同名 | `eq/moneyflow_daily/{year}.parquet` | `wave2` | `_daily` (`POST_CLOSE`) | — | `(instrument_id, trade_date, source_caliber)` | `net_amount, buy_elg_amount, sell_elg_amount, buy_lg_amount, sell_lg_amount, buy_md_amount, sell_md_amount, buy_sm_amount, sell_sm_amount, net_amount_rate` | 删 `ticker` |
| 4 | | `eq_chip_distribution_daily` | `eq_chip_dist_daily` | `eq/chip_distribution_daily/{year}.parquet` | `wave2` | `_daily` (`POST_CLOSE`) | — | `(instrument_id, trade_date)` | `hist_low_price, hist_high_price, chip_cost_p05, chip_cost_p15, chip_cost_p50, chip_cost_p85, chip_cost_p95, weighted_avg_cost, winner_rate` | 删 `ticker`；表名补全 `distribution` |
| 5 | | `eq_limit_hit_daily` | 同名 | `eq/limit_hit_daily/{year}.parquet` | `wave2` | `_daily` (`POST_CLOSE`) | — | `(instrument_id, trade_date, limit_type)` | `limit_turnover_amount, seal_order_amount, first_seal_time, last_seal_time, open_times, limit_streak_stat, limit_times` | 删 `ticker` 及与 `eq_bar_daily`/`eq_valuation_daily` 重复的 `close, change_rate, amount, turnover_ratio` |
| 6 | | `eq_dragon_tiger_seat_daily` | `eq_dragon_tiger_inst_daily` | `eq/dragon_tiger_seat_daily/{year}.parquet` | `wave2` | `_daily` (`POST_CLOSE`) | — | `(instrument_id, trade_date, side, seat_name, reason)` | `buy_amount, sell_amount, net_buy_amount` | 删 `ticker`；`inst` 正名为 `seat` |
| 7 | | `eq_margin_daily` | 同名 | `eq/margin_daily/{year}.parquet` | `wave4` | `_daily` (`NEXT_PRE_OPEN`) | — | `(instrument_id, trade_date)` | 新增非空 **`available_date`**；留 `margin_buy_balance, margin_buy_amount, margin_repay_amount, short_sell_balance, short_sell_volume, short_sell_balance_shares, total_margin_short_balance` | 删 `ticker`；抽离 `is_margin_eligible → ref_margin_eligibility_intervals` |
| 8 | **ETF** | `etf_bar_daily` | 拆自 `etf_bars_nav_daily` | `etf/bar_daily/{year}.parquet` | `wave1` | `_daily` (`POST_CLOSE`) | — | `(instrument_id, trade_date)` | `open, high, low, close, pre_close, volume, amount, adj_factor, up_limit, down_limit, limit_rule, limit_source, adj_status`（`wave1` 一次写完零回写） | 删 `ticker, source, is_limit_*`；静态 `etf_category, settlement_cycle, price_limit_rate → etf_profile` |
| 9 | | `etf_nav_daily` | 拆自 `etf_bars_nav_daily` | `etf/nav_daily/{year}.parquet` | `wave3` / `wave4` | `_daily` (`available_date` 门控) | `15d` | `(instrument_id, trade_date)` | 非空 **`available_date`**（原 `nav_available_date`）、`unit_nav, accum_nav, fund_shares, share_available_date` | 移除预存派生列 `nav_premium_rate, lagged_premium_rate, share_change_1d, est_net_flow_cny`（查询/面板层按 `QueryClock` 动态关联无前视计算）；彻底退役 `etf_daily_composite` |
| 10 | | `etf_dividend_events` | 同名 | `etf/dividend_events.parquet` | `wave1` | `_events` | — | `(instrument_id, ann_date, ex_date, stage)` | 新增非空 **`available_date, event_key, is_cancelled, superseded_date`**；留既有分红明细列（前移至 `wave1` 先于 `etf_bar_daily` 提供除权对账依据） | 删 `ticker` |
| 11 | **Index** | `idx_bar_daily` | 拆自 `idx_bars_daily`（仅境内） | `idx/bar_daily/{year}.parquet` | `wave1` | `_daily` (`POST_CLOSE`) | — | `(instrument_id, trade_date)` | `open, high, low, close, pre_close, volume, amount, change_rate` | `index_code → instrument_id`；删 `market`；海外股指独立拆入 `idx_global_bar_daily`；退役 `index_daily_market` |
| 12 | | `idx_global_bar_daily` | 拆自 `idx_bars_daily`（海外指数） | `idx/global_bar_daily/{year}.parquet` | `wave4` | `_daily` (`available_date` 跨日历) | `15d` | `(instrument_id, trade_date)` | `instrument_id, trade_date`、非空 **`available_date`**（`strict > trade_date`）、`open, high, low, close, pre_close, volume, amount, change_rate`（[local-224](local-224.md) 进一步补齐 `NDX/SOX/VIX/STOXX50E`） | `index_code → instrument_id`（`asset_class='index'`, `market_region != 'CN'`）；删 `market` |
| 13 | | `idx_valuation_daily` | 同名 | `idx/valuation_daily/{year}.parquet` | `wave1` | `_daily` (`NEXT_PRE_OPEN`) | — | `(instrument_id, trade_date)` | 新增非空 **`available_date`**；留 `total_market_cap, float_market_cap, pe, pe_ttm, pb, turnover_rate, free_float_turnover_rate` | `index_code → instrument_id` |
| 14 | | `idx_constituent_weight_monthly` | `idx_constituent_weights_monthly` | `idx/constituent_weight_monthly/{year}.parquet` | `monthly` | `_monthly` (`available_date` 门控) | `45d` | `(index_instrument_id, instrument_id, obs_date)` | `index_instrument_id: Int64`、`instrument_id: Int64`、`obs_date`、非空 **`available_date`**、`weight` | `index_code → index_instrument_id`；删 `ticker` |
| 15 | | `idx_sector_moneyflow_daily` | `idx_ths_sector_moneyflow_daily` | `idx/sector_moneyflow_daily/{year}.parquet` | `wave2` | `_daily` (`POST_CLOSE`) | — | `(taxonomy, sector_code, trade_date)` | 新增 `taxonomy`（默认 `'ths'`）、`sector_code, trade_date, change_rate, constituent_count, net_buy_amount, net_sell_amount, net_amount` | 去供应商名 `ths`；删中文展示列 `sector_name → taxonomy_sector`、`lead_stock` |
| 16 | **Futures** | `fut_index_basis_daily` | 同名 | `fut/index_basis_daily.parquet` | `wave1` | `_daily` (`POST_CLOSE`) | — | `(instrument_id, trade_date)` | `instrument_id`（关联 `futures_product`）、`trade_date, dominant_contract, futures_close, futures_settle, pre_settle, spot_close, basis, basis_rate, annualized_basis_rate, days_to_expiry, is_roll_day, volume, open_interest` | `product → instrument_id`；删冗余 `ticker, spot_index_code` |
| 17 | **Rate** | `rate_cn_yield_daily` | 拆自 `macro_cn_indicators_pit`（中债） | `rate/cn_yield_daily.parquet` | `wave1` | `_daily` (`POST_CLOSE`) | — | `(instrument_id, trade_date)` | `instrument_id`（`asset_class='rate'`, 如 `CN1Y/CN2Y/CN5Y/CN10Y/CN30Y`）、`trade_date`、`yield_rate`（`0..1` 小数） | 从月度宏观表剥离中债日频国债收益率，拥有独立 `instrument_id` 与 `wave1` 水位 |
| 18 | | `rate_us_yield_daily` | 拆自 `macro_us_indicators_pit`（美债 H.15） | `rate/us_yield_daily.parquet` | `wave4` | `_daily` (`available_date` 跨日历) | `15d` | `(instrument_id, trade_date)` | `instrument_id`（`asset_class='rate'`, 如 `US3M/US2Y/US5Y/US10Y/US30Y`）、`trade_date`、非空 **`available_date`**（`strict > trade_date`）、`yield_rate`（`0..1` 小数） | 从美国宏观重述表剥离无重述日频美债收益率曲线，统一一等公民 `instrument_id` |
| 19 | **FX** | `fx_bar_daily` | 拆自 `mkt_fx_commodity_bars_daily` (`fx`) | `fx/bar_daily/{year}.parquet` | `wave4` | `_daily` (`available_date` 跨日历) | `15d` | `(instrument_id, trade_date)` | `instrument_id`（`asset_class='fx'`）、`trade_date`、非空 **`available_date`**、`open, high, low, close, pre_close, change_rate`（`G5D` 离线迁移现有 6 货币对，[local-224](local-224.md) 补齐 `DXY/USDCNY` 与 16y 标准 OHLC） | `symbol → instrument_id`；删 `category, source`；彻底拒绝 `cross` 杂烩表 |
| 20 | **Commodity** | `commodity_spot_bar_daily` | 拆自 `mkt_fx_commodity_bars_daily` (`commodity`) | `commodity/spot_bar_daily/{year}.parquet` | `wave4` | `_daily` (`available_date` 跨日历) | `15d` | `(instrument_id, trade_date)` | `instrument_id`（`asset_class='commodity'`）、`trade_date`、非空 **`available_date`**、`open, high, low, close, pre_close, volume, amount, change_rate`（`G5D` 离线迁移 `XAUUSD/XAGUSD`，[local-224](local-224.md) 补齐 16y OHLC 与上金所 `Au99.99`） | `symbol → instrument_id`；删 `category, source`；与外汇物理分表 |
| 21 | **Financial** | `fin_statement_vintages` | `fin_statements_pit` | `fin/statement_vintages/{year}.parquet` | `wave2` / `monthly` | `_vintages` | — | `(instrument_id, period_end_date, available_date, statement_type, report_type)` | 非空 **`available_date`**（`strict > eff_ann_date`）、`first_ann_date, ann_date, update_flag, company_type, period_type` + 16 项三大表核心科目 | 删 `ticker`；淘汰 `_pit` 后缀 |
| 22 | | `fin_metric_vintages` | `fin_metrics_ttm` | `fin/metric_vintages.parquet` | `wave2` / `monthly` | `_vintages` | — | `(instrument_id, period_end_date, available_date)` | 非空 **`available_date`**（修复交易日偷跑）、`first_ann_date, ann_date` + 33 项单季/TTM/YoY/8Q 财务指标 | 删 `ticker` 及与 `fin_statement_vintages` 重复的 `total_assets, total_liabilities, parent_equity`；淘汰 `_ttm` 表后缀 |
| 23 | | `fin_earnings_events` | 同名 | `fin/earnings_events.parquet` | `wave2` | `_events` | — | `(instrument_id, event_type, period_end_date, ann_date, update_flag)` | 新增非空 **`available_date, event_key, event_stage, is_cancelled, superseded_date`** + 业绩预告/快报/审计列 | 删 `ticker` |
| 24 | **Corporate** | `corp_dividend_events` | 同名 | `corp/dividend_events.parquet` | `wave1` | `_events` | — | `(instrument_id, ann_date, imp_ann_date, ex_date, period_end_date, base_date, stage, terms_hash)` | 新增非空 **`available_date, event_key, is_cancelled, superseded_date`** + 分红送转列（前移至 `wave1` 先于 `eq_bar_daily` 提供除权对账依据） | 删 `ticker` |
| 25 | | `corp_repurchase_events` | 同名 | `corp/repurchase_events.parquet` | `wave2` | `_events` | — | `(instrument_id, ann_date, stage, cutoff_date, expiration_date)` | 新增非空 **`available_date`** + 状态机切段 **`event_key, is_cancelled, superseded_date`** + 回购数量/金额/价格上限 | 删 `ticker`；根治进展公告累计额重复累加 |
| 26 | | `corp_share_unlock_events` | 同名 | `corp/share_unlock_events.parquet` | `wave2` | `_events` | — | `(instrument_id, ann_date, unlock_date, holder_name, share_type)` | 新增非空 **`available_date, event_key, is_cancelled, superseded_date`** + `unlock_date, unlock_shares, unlock_share_ratio, holder_name, share_type` | 删 `ticker` |
| 27 | | `corp_insider_trade_events` | 同名 | `corp/insider_trade_events.parquet` | `wave2` | `_events` | — | `(instrument_id, ann_date, holder_name, trade_direction, begin_date, close_date)` | 新增非空 **`available_date, event_key, event_stage, is_cancelled, superseded_date`**（`disclosure_stage` 规范为 `event_stage`） | 删 `ticker` 与附带冗余 `total_shares` |
| 28 | | `corp_holder_count_events` | 同名 | `corp/holder_count_events.parquet` | `weekly` | `_events` | — | `(instrument_id, record_date, ann_date)` | 新增非空 **`available_date, event_key, is_cancelled, superseded_date`** + `record_date, holder_count` | 删 `ticker` |
| 29 | | `corp_equity_pledge_weekly` | 同名 | `corp/equity_pledge_weekly/{year}.parquet` | `weekly` | `_weekly` (`available_date` `+2` 交易日) | `21d` | `(instrument_id, trade_date)` | 新增非空 **`available_date`**（`offset_trading_days(trade_date, +2)` 对齐中登周二披露）+ `pledge_count, unrestricted_pledged_shares, restricted_pledged_shares, pledge_ratio` | 删 `ticker, total_shares` |
| 30 | **Ref SCD2** | `ref_industry_intervals` | `ref_industry_membership_intervals` | `ref/industry_intervals.parquet` | `monthly` | `_intervals` | — | `(taxonomy, instrument_id, effective_from)` | `taxonomy`（`'sw_2014'`/`'sw_2021'`/`'sw_pit'`）、`instrument_id`、`l1_code, l2_code, l3_code`、`raw_effective_from`、`effective_from`、非空 `effective_to`（`9999-12-31`）、非空 **`available_date`** | 删 `ticker, industry_code, is_new` 及全部中文名列 `industry_name, l1_name, l2_name, l3_name → taxonomy_sector` |
| 31 | | `ref_security_status_intervals` | 新建（抽离 `is_st` + `namechange`） | `ref/security_status_intervals.parquet` | `wave1` | `_intervals` | — | `(instrument_id, effective_from)` | `instrument_id, historical_name, is_st, status_reason, raw_effective_from, effective_from`、非空 `effective_to`（`9999-12-31`）、非空 **`available_date`** | 承接原 `eq_bars_daily.is_st` 与全市场曾用名区间 |
| 32 | | `ref_margin_eligibility_intervals` | 新建（抽离 `margin_secs`） | `ref/margin_eligibility_intervals.parquet` | `wave4` | `_intervals` | — | `(instrument_id, effective_from)` | `instrument_id, is_margin_buy_eligible, is_short_sell_eligible, raw_effective_from, effective_from`、非空 `effective_to`（`9999-12-31`）、非空 **`available_date`** | 承接原 `eq_margin_daily.is_margin_eligible` |
| 33 | **Macro** | `macro_us_indicator_vintages` | `macro_us_indicators_pit`（剥离美债收益率） | `macro/us_indicator_vintages.parquet` | `wave4` / `weekly` | `_vintages` | `45d` | `(indicator_code, obs_date, available_date)` | `indicator_code, series_id, obs_date`、非空 **`available_date`**（由 FRED `realtime_start` 折算至 A 股 `first_trading_day_strictly_after`）、`realtime_start, value, is_pit_revised, frequency, unit` | 剥离日频美债收益率至 `rate_us_yield_daily`；淘汰 `_pit` 后缀与 `realtime_end` 冗余列 |
| 34 | | `macro_cn_indicator_vintages` | `macro_cn_indicators_pit`（剥离中债收益率） | `macro/cn_indicator_vintages.parquet` | `wave3` / `weekly` | `_vintages` | `45d` | `(indicator_code, obs_date, available_date)` | `indicator_code, obs_date, period_end_date`（修正原 `period_end`）、`ann_date`、非空 **`available_date`**（`strict > ann_date`）、`value, frequency, unit` | 剥离 `source='cn_bond'` 至 `rate_cn_yield_daily`；删 `source` |

---

### 5. `workstation.sqlite` (`v6 → v7`) 全 51 表 ISO 11179 单数化与物理索引清单（`G5C`）

- **全 51 表 100% 明确单数映射（零含糊）**：
  - **原已单数、保持表名不变（9 张）**：`execution_audit`、`backtest_audit_batch`、`saved_comparison_evidence`、`strategy_trial_counter`、`universe_constituent_prior_metadata`、`research_spine_spec`、`research_dataset_spec`、`research_spine_snapshot`、`research_dataset_snapshot`；
  - **复数统一改为精确单数（42 张）**：
    1. `reconciliation_repair_actions → reconciliation_repair_action`
    2. `ledger_accounts → ledger_account`
    3. `ledger_events → ledger_event`
    4. `paper_sessions → paper_session`
    5. `paper_session_mutations → paper_session_mutation`
    6. `paper_executions → paper_execution`
    7. `paper_reconciliations → paper_reconciliation`
    8. `paper_auto_follow_bindings → paper_auto_follow_binding`
    9. `signal_execution_plans → signal_execution_plan`
    10. `signal_plan_fill_legs → signal_plan_fill_leg`
    11. `order_draft_batches → order_draft_batch`
    12. `signal_vetoes → signal_veto`
    13. `watchlist_items → watchlist_item`
    14. `instrument_observations → instrument_observation`
    15. `calendar_custom_events → calendar_custom_event`
    16. `research_study_drafts → research_study_draft`
    17. `falsified_hypotheses → falsified_hypothesis`
    18. `private_research_notes → private_research_note`
    19. `blind_replay_sessions → blind_replay_session`
    20. `strategy_specs → strategy_spec`
    21. `eod_signal_packages → eod_signal_package`
    22. `strategy_portfolios → strategy_portfolio`
    23. `strategy_portfolio_members → strategy_portfolio_member`
    24. `screener_watched_filters → screener_watched_filter`
    25. `screener_saved_runs → screener_saved_run`
    26. `backtest_runs → backtest_run`
    27. `backtest_run_checkpoints → backtest_run_checkpoint`
    28. `backtest_artifacts → backtest_artifact`
    29. `custom_factors → custom_factor`
    30. `external_alpha_signals → external_alpha_signal`
    31. `universes → universe`
    32. `universe_constituents → universe_constituent`
    33. `universe_membership_observations → universe_membership_observation`
    34. `universe_rebalances → universe_rebalance`
    35. `next_day_plans → next_day_plan`
    36. `research_judgments → research_judgment`
    37. `account_period_reviews → account_period_review`
    38. `risk_events → risk_event`
    39. `risk_state_snapshots → risk_state_snapshot`
    40. `daily_risk_reports → daily_risk_report`
    41. `alert_preferences → alert_preference`
    42. `workstation_maintenance_markers → workstation_maintenance_marker`
- **`WITHOUT ROWID` 聚簇表精确选型（遵循 SQLite 官方单行载荷 `<= ~200B` 准则，共 7 张）**：
  - 启用 `STRICT WITHOUT ROWID`：`paper_auto_follow_binding`、`strategy_portfolio_member`、`universe_constituent`、`universe_constituent_prior_metadata`、`universe_rebalance`（同步删除与复合主键完全重复的冗余索引 `idx_universe_rebalances_date`）、`alert_preference`、`workstation_maintenance_marker`；
  - 携带变长 JSON 大字段的表（如 `strategy_spec`、`paper_session_mutation`、`strategy_trial_counter`、`universe_membership_observation`）刻意保留标准 `rowid` B-Tree 以利用溢出页机制，避免撑大内部路由节点减少扇出。
- **补齐 `v6` 审计揪出的 3 条漏建外键前导索引 + 3 条热路径 Partial Index**：
  - 新增外键前导索引（使全库 10 条 `FOREIGN KEY` 约束 100% 具备子表前导索引，消除父表检查/级联删除全表扫描）：
    1. `CREATE INDEX idx_paper_reconciliation_session_seq ON paper_reconciliation (session_id, reconciliation_seq);`
    2. `CREATE INDEX idx_research_dataset_spec_spine ON research_dataset_spec (spine_id);`
    3. `CREATE INDEX idx_research_dataset_snapshot_spine_snapshot ON research_dataset_snapshot (spine_snapshot_id);`
  - 新增热状态 Partial Index：
    1. `CREATE INDEX idx_strategy_spec_active ON strategy_spec (strategy_id, version DESC) WHERE state = 'active';`
    2. `CREATE INDEX idx_backtest_run_inflight ON backtest_run (created_at ASC) WHERE status IN ('queued', 'running');`
    3. `CREATE INDEX idx_reconciliation_repair_pending ON reconciliation_repair_action (account_id, trade_date) WHERE status = 'pending';`
- **遵循 `tach` 边界的 DDL 单一权威守护**：
  - 由于 `packages/*` 按 `tach.toml` 不可反向导入 `apps/backend`，各领域包供独立 `:memory:` 单测使用的 `_schema.py`（`ditto_execution/_schema.py`、`ditto_strategy/specs/_schema.py`、`ditto_strategy/storage/sqlite/schema.py`、`ditto_analysis/storage/sqlite/research/schema.py`、`ditto_features/storage/sqlite/schema.py`、`preferences_store.py`）全部同步升级为与 `workstation_v7_schema.sql` 完全一致的单数 `STRICT` / `WITHOUT ROWID` DDL；
  - 在 `apps/backend/tests/` 新增自动化 **DDL 同构架构测试**：断言所有领域包 `_schema.py` 在 `:memory:` 初始化出的表结构（`PRAGMA table_xinfo`、`STRICT`、`WITHOUT ROWID`、外键）与 `initialize_workstation_storage` (`v7`) 100% 一致，且生产注入 `WorkstationDatabase(schema_initialized=True)` 时零运行期建表执行。

---

### 6. 零网络重拉离线原子迁移器规格（`G5D`：`ditto ops migrate-data-architecture`）

```mermaid
stateDiagram-v2
    [*] --> PreflightLockAndSpace
    PreflightLockAndSpace --> OnlinePreBackup
    OnlinePreBackup --> BuildReferenceV3Staging
    BuildReferenceV3Staging --> Transform34ParquetStaging
    Transform34ParquetStaging --> MigrateCatalogV2AndWorkstationV7
    MigrateCatalogV2AndWorkstationV7 --> AtomicSwapDirectories
    AtomicSwapDirectories --> InlineDoctorVerification
    InlineDoctorVerification --> Committed : 34/34 tables & 3 SQLite 100% pass
    BuildReferenceV3Staging --> AutomaticRollback : Any exception
    Transform34ParquetStaging --> AutomaticRollback : Any exception
    MigrateCatalogV2AndWorkstationV7 --> AutomaticRollback : Any exception
    InlineDoctorVerification --> AutomaticRollback : Any Doctor failure
    AutomaticRollback --> [*]
    Committed --> [*]
```

- **8 阶段离线零网络状态机**：
  1. **`PreflightLockAndSpace`**：独占获取 `.server.lock`、`.writer.lock`、`.backup.lock`；核验剩余可用磁盘空间 `>= max(2 GiB, 1.25 * 现有 lake 体积)`；支持 `--dry-run`（只输出完整 27→34 表分区转换计划与三库迁移预检摘要，零落盘修改）与二次运行幂等检测（已为 `34 表 + reference v3 + catalog v2 + workstation v7` 时直接返回 `NOOP_ALREADY_MIGRATED`）；
  2. **`OnlinePreBackup`**：使用 SQLite Online Backup API 对 `workstation.sqlite`、`reference.sqlite`、`lake_catalog.sqlite` 生成带 UTC 时间戳与 SHA-256 校验的预迁备份文件并写入 `migration_journal.json`；
  3. **`BuildReferenceV3Staging`**：在临时 staging 副本上将 `reference.sqlite` 升级至 `v3`（含 10 类 `asset_class`、可空 `futures_product.spot_instrument_id` 与 `cb_profile` 空表就位），并离线扫描本地 `etf_bars_nav_daily`、`idx_*`、`fut_index_basis_daily`、`mkt_fx_commodity_bars_daily`、`macro_cn_indicators_pit`、`macro_us_indicators_pit`、`ref_industry_membership_intervals`、`idx_ths_sector_moneyflow_daily`，自动补齐全部境内/海外指数、期指品种、中债/美债收益率期限（`rate`）、6 个外汇品种（`fx`）与现货金银（`commodity`）的 `instrument` 注册及 `etf_profile`、`futures_product`、`taxonomy_sector` 字典行；
  4. **`Transform34ParquetStaging`**：**全程 0 网络 I/O**，用 Polars 扫描本地既有 27 表 Parquet 分区写入 `lake/.g5_staging/`：
     - 从 `eq_bars_daily.is_st`（结合本地主档与缓存简称）做按标的游程压缩（Run-Length Compaction）生成链式零重叠 `ref_security_status_intervals.parquet`（`9999-12-31` 封口）；
     - 从 `eq_margin_daily` 游程压缩生成 `ref_margin_eligibility_intervals.parquet`；
     - 将 `ref_industry_membership_intervals` 升级为含 `'sw_2014'` / `'sw_2021'` / `'sw_pit'` 且经已知生效轴投影的 `ref_industry_intervals.parquet`；
     - 将 `etf_bars_nav_daily` 拆为 `etf_bar_daily/{year}.parquet` 与 `etf_nav_daily/{year}.parquet`；
     - 将 `macro_cn_indicators_pit` 按 `source == 'cn_bond'` 拆为 `rate_cn_yield_daily.parquet` 与 `macro_cn_indicator_vintages.parquet`；将 `macro_us_indicators_pit` 中的 `US_BOND_YIELD_*` 国债收益率拆为 `rate_us_yield_daily.parquet` 与纯净 `macro_us_indicator_vintages.parquet`；
     - 将 `idx_bars_daily` 按境内/海外市场拆为纯境内 `idx_bar_daily/{year}.parquet` 与海外 `idx_global_bar_daily/{year}.parquet`；
     - 将 `mkt_fx_commodity_bars_daily` 按品类拆为 `fx_bar_daily/{year}.parquet` 与 `commodity_spot_bar_daily/{year}.parquet`（彻底消灭 `cross` 杂烩表）；
     - 重跑本地 `fin_statement_vintages → fin_metric_vintages` 离线构建（套用修复后的 `strict > eff_ann_date` `available_date`）；对全部 `_events` 表离线生成 `event_key`（含回购状态机切段）、`is_cancelled`、`superseded_date`；
     - 全 34 表统一剥离冗余列、按新主键/排序键排序，并以 `statistics="full"` + `data_page_size=65_536` + 新版 `LakeFieldContract` Footer 元数据写盘及计算 SHA-256；
  5. **`MigrateCatalogV2AndWorkstationV7`**：在 staging SQLite 上单事务升级 `lake_catalog.sqlite v2`（重写 34 表水位、精确分区代际与新 SHA-256，清除 `idx_valuation_daily:all` 等历史孤儿代际）与 `workstation.sqlite v7`（51 表全单数化）；同步将 `catalog/bootstrap_v2_checkpoint.json` 中的历史旧表名 token 精确映射重写为 34 表规范 token（剔除 `equity_daily`、`smart_*` 等退役残留项）；
  6. **`AtomicSwapDirectories`**：按 journal 记录将旧 `lake/` 原地 `os.replace` 为备份目录、将 `.g5_staging` 原子替换为正式 `lake/` 并替换三套 SQLite 与规范化后的 `bootstrap_v2_checkpoint.json`；清理 `runtime/locks/` 下所有不属于现行 34 表的历史退役表空 `.lock` 文件；
  7. **`InlineDoctorVerification`**：立即调用新版 `DataLakeDoctor` 执行全套 8 项硬校验（34/34 水位、Footer 元数据、主键唯一、Non-Null SLA、`_intervals` 零重叠与 `9999-12-31` 哨兵、全湖 `instrument_id` 100% 存在于 `reference.instrument`、三库 `STRICT` + `PRAGMA integrity_check` + `PRAGMA foreign_key_check`）；
  8. **`Committed / AutomaticRollback`**：全部通过则原子记入 `workstation_maintenance_marker` 并清理临时 staging；任一阶段抛错或 Doctor 任一项失败，立即按 journal 逆向恢复原 `lake/` 目录与三套预迁 SQLite，保证零半成品状态。

---

## 逐批次原子执行计划与量化退场门（Step-by-Step Execution Plan）

| 子批次 | 主要触达模块 / 文件范围 | 有序执行步骤 | 验证命令与量化退场门（Exit Criteria） |
|---|---|---|---|
| **`G5A`**<br>宪章立宪 + `reference v3` (7表10品类) + `lake_catalog v2` (6表) | - `docs/architecture/naming-schema-and-api-standards.md`<br>- `packages/data/docs/data-manual.md`<br>- `.agents/skills/ditto-pit-safety/references/pit-contract.md`<br>- `.agents/skills/ditto-data-lake-v2/SKILL.md`<br>- `packages/kernel/src/ditto_kernel/reference.py`<br>- `packages/data/src/ditto_data/reference/{store.py,reference_v3_schema.sql}`<br>- `packages/data/src/ditto_data/catalog/{lake_catalog_store.py,catalog_v2_schema.sql}` | 1. 核验并同步命名与数据架构宪章、数据手册及 PIT 契约技能引用<br>2. 在 `ReferenceReaderPort` 与 `ReferenceStore` 落地 `first_trading_day_strictly_after`、`offset_trading_days` 及内存 `O(1)` 主档/扩展档案（含 `etf_profile`、`cb_profile`、`futures_product`、`taxonomy_sector`）快照缓存<br>3. 编写 `reference_v3_schema.sql` 与 `v2 → v3` 迁移（7 单数 `STRICT` 表 + 5 张 `WITHOUT ROWID` [含预建 `cb_profile` 与可空 `futures_product.spot_instrument_id`] + `instrument_alias` 外键前导索引 + **10 类正交 `asset_class`**）<br>4. 编写 `catalog_v2_schema.sql` 与 `v1 → v2` 迁移（6 单数 `STRICT` 表 + `dataset_watermark` `WITHOUT ROWID` + `dq_anomaly` 删 `ts_code` 及 `WHERE disposition = 'open'` 部分索引 + `lake_generation` 倒序索引）<br>5. 同步适配 `ditto_data` / `ditto_application` 中对两套 Store 的表名与字段引用 | - `uv run --no-sync pytest packages/data/tests -q`<br>- `task check`<br>- **退场门**：<br>  1. `reference.sqlite` `user_version == 3`（7 单数 `STRICT` 表含 10 类 `asset_class` 与 `cb_profile`，既有股票/ETF `instrument_id` 100% 守恒，`EXPLAIN QUERY PLAN` 验证外键与聚簇索引命中）<br>  2. `lake_catalog.sqlite` `user_version == 2`（6 单数 `STRICT` 表，Partial Index 命中）<br>  3. `first_trading_day_strictly_after` 周五/周六/周日/长假单测 100% 映射至节后首交易日 |
| **`G5B-1`**<br>`AlignedLakeReader` 深模块双协议 + 四类拓扑代数 + 6 大缺陷修复 | - `packages/data/src/ditto_data/lake/{query_service.py,financial_ttm.py,corporate_events.py,writer.py}`<br>- `packages/features/src/ditto_features/panel/panel_builder.py`<br>- `packages/backtest/src/ditto_backtest/`（湖读取端口类型收敛） | 1. 定义 `ClockPhase`、`EvaluationSpine`、`VintageAlignSpec`、`EventWindowSpec`、`AlignedLakeReader`、`RawLakeReader`、`ClockBoundError`、`LakeAlignmentContractError`<br>2. 在 `LakeQueryService` 实现四类拓扑 `query_aligned` 与右边界钳制 `query_active_events`（含入口/出口 `1:1` 同构硬守卫、同日历位移 Left Equi-Join、有界 `max_staleness` ASOF、`~40万` 跃迁点 `(q0, q0_ttm)` 双锚点与日历季寻址、`_intervals` `O(N)` 对齐剥离 `effective_to`、事件侧 `[_eff_from, _eff_to)` 预交集 + 交易日序号差分前缀和）<br>3. 修复 `financial_ttm.py:19`（统一 `strict > eff_ann_date`）与回购单标的状态机切段器<br>4. 将 `LakePartitionWriter` 升级为 `statistics="full"` + `data_page_size=65_536`<br>5. 将 `FactorPanelBuilder` 与回测引擎切换至窄协议 `AlignedLakeReader`（移除 `query_industry_history`、无界两融 `join_asof`、`panel_keys.join(ev_slim)` 内连接与仅看 `ann_date` 的解禁逻辑） | - `task pit`<br>- `task check`<br>- **退场门**：<br>  1. **6 大时间拓扑死角回归单测矩阵（`@pytest.mark.pit`）100% 通过**<br>  2. `ditto_features.panel` 与 `ditto_backtest` 零直接调用 `RawLakeReader.query`（静态类型 `ty` + 架构测试双重守护）<br>  3. 16 年面板 × 事件特征聚合无笛卡尔中间态膨胀，`out.height == spine.frame.height` 恒成立 |
| **`G5B-2`**<br>Parquet 27→34 表分品类三层正交切表(零`cross`) + 去冗余净身 + 全栈切换 | - `packages/data/src/ditto_data/lake/{layout.py,contracts.py,schemas.py,reader.py}`<br>- `packages/data/src/ditto_data/ingestion/fetchers/`<br>- `packages/data/src/ditto_data/dq/{doctor.py,rules/*.yml}`<br>- `packages/features/src/ditto_features/panel/schema_dictionary.py`<br>- `packages/application/src/ditto_application/`（波次、信号门、行情/ETF/宏观查询 `ReferenceStore` 拼装 `ticker`/`name`）<br>- `apps/backend/` & `apps/web/src/mocks/handlers/{system,research}.ts` | 1. 切换 `LAKE_DATASET_SPECS` 与 `LAKE_FIELD_CONTRACTS` 至 **34 张分品类正交表**（同步在 `LakeDatasetSpec` 一次性预埋 `criticality_tier`、`authority_tier`、`hard_dependencies` / `soft_ordering_dependencies`、`companion_coverage_anchor` 与 `max_staleness`；完成 ETF 行情/净值拆表、中债/美债收益率拆表 `rate_cn_yield_daily` + `rate_us_yield_daily`、境内/海外股指分表 `idx_bar_daily` + `idx_global_bar_daily`、外汇与现货贵金属分表 `fx_bar_daily` + `commodity_spot_bar_daily`、新建 `ref_security_status_intervals` 与 `ref_margin_eligibility_intervals`、扩展 `ref_industry_intervals` `'sw_2014'/'sw_2021'/'sw_pit'`，并将 `corp_dividend_events` / `etf_dividend_events` 前移至 `wave1`）<br>2. 全湖剥离 `ticker`、`source`、静态属性列、跨表重复列与派生布尔/折溢价列，退役 `etf_daily_composite` 与 `index_daily_market`<br>3. 更新各域采集器（含将 `build_equity_adj_refetcher` L2 复权跳变单股核验重拉与 `etfs.py` `_fetch_fund_rows_by_code` 缺口补拉一并切换至 `_query_each` 多通道并发）、波次编排、DQ YAML 规则及 `DataLakeDoctor`（新增 `_intervals` 零重叠 + `9999-12-31` 哨兵 + 全湖 `instrument_id` 主档外键存在性门禁）<br>4. 在 `FactorPanelBuilder` 动态合成无前视 ETF 折溢价/份额净流入与涨跌停布尔特征；在应用查询/HTTP DTO 边界经 `ReferenceStore` 内存缓存拼装展示 `ticker`/`name`<br>5. 同步刷新后端测试夹具与前端 MSW mock / 单测中的 `dataset_key` 常量（确认 OpenAPI 契约兼容性） | - `task check-contract`<br>- `task verify-push`<br>- **退场门**：<br>  1. `len(LAKE_DATASET_SPECS) == 34`，全湖 0 张 `_pit`/`_ttm`/`cross` 表、事实表 0 个 `ticker`/`source` 列，34 表 `criticality_tier` 与 `authority_tier` 100% 声明完备<br>  2. `etf_bar_daily` 在 `wave1` 一次写完零回写；`DataLakeDoctor` 新 8 项门禁全绿<br>  3. `/api/v1/system/data-health` 返回 34/34 数据集状态，所有行情/ETF/财报/研究 API 响应 `ticker` 与 `name` 零退化，全栈 Python + Web CI 全绿 |
| **`G5C`**<br>`workstation v6 → v7` 51 表全单数化与索引加固 | - `apps/backend/src/ditto_apps/registry/infra/{workstation_storage.py,workstation_v7_schema.sql}`<br>- `packages/{execution,strategy,analysis,features,application,data}/` 下各 SQLite Store 与单测 `:memory:` `_schema.py` | 1. 编写 `workstation_v7_schema.sql` 与 `_apply_workstation_v7_migration`：完成 42 张复数表改单数（全库 51 张单数 `STRICT` 表）、7 张紧凑表启用 `WITHOUT ROWID`、删重复索引 `idx_universe_rebalances_date`、补齐 3 条漏建外键前导索引与 3 条 Partial Index<br>2. 同步更新各领域包窄 Store SQL 表名引用及独立单测 `:memory:` `_schema.py`<br>3. 清理未被引用的历史兼容死绑定，并在 `apps/backend/tests/` 新增 `:memory: _schema.py == workstation_v7_schema.sql` 自动化 DDL 同构架构测试及 `v6 → v7` 全数据守恒迁移集成测试 | - `uv run --no-sync pytest apps/backend/tests/integration/storage -q`<br>- `task verify-push`<br>- **退场门**：<br>  1. 三套 SQLite 合计 **64 张表（`7 + 6 + 51`）100% 单数英文名词 + 100% `STRICT`**<br>  2. 全库外键约束 100% 具备子表前导索引，`PRAGMA foreign_key_check` 0 违规<br>  3. `:memory:` `_schema.py` 与 `v7` 迁移库 `PRAGMA table_xinfo` 100% 同构 |
| **`G5D`**<br>零网络重拉离线原子迁移器与本机 16 年实盘切库 | - `packages/application/src/ditto_application/processes/maintenance/`<br>- `apps/backend/src/ditto_apps/cli/commands/ops.py`<br>- `docs/tasks/{README.md,tickets/local-220.md,tickets/local-221.md}` | 1. 实现离线原子迁移引擎与 `ditto ops migrate-data-architecture`（8 阶段状态机、锁与空间门禁、在线预迁备份、0 网络 27→34 表转换与游程压缩、孤儿代际清理、`bootstrap_v2_checkpoint.json` 新表名规范化与 `runtime/locks/` 退役表锁清理、内联 `DataLakeDoctor` 终验、异常自动字节级回滚）<br>2. 编写完整旧版沙箱（27 表 Parquet + `reference v2` + `catalog v1` + `workstation v6`）上的 `--dry-run`、正式迁移、二次幂等 `NOOP` 与全阶段故障注入回滚集成测试，合并 PR<br>3. **实机切库（基于已完结并过旧版 Doctor 的本机 `2010–2026` 27 表基线）**：先在隔离副本预演 → 停 `org.ditto.workstation` → 执行 `--yes` 实机离线迁移 → 跑独立 `ditto data doctor`（34/34 全绿）→ 构建部署新 release 并核验 `/readyz`、`/api/v1/system/data-health` 34/34 `ready` 与升级后 `core` 热备 → 核销 `local-220` 与 `local-221`，正式解锁 [local-222](local-222.md) | - `task verify-push -- --full`<br>- `ditto ops migrate-data-architecture --dry-run` / `--yes`<br>- `ditto data doctor`<br>- **退场门**：<br>  1. 迁移全程 **0 次外部网络请求**，本机 16 年全史转换耗时 `< 30s`，数值与账本事件哈希 100% 守恒<br>  2. 任一阶段故障注入 100% 完整回滚原目录与三套 SQLite<br>  3. 本机实盘 `ditto data doctor` 34/34 Parquet 0 错、`/readyz`（`workstation v7` / `reference v3` / `catalog v2`）与 `/api/v1/system/data-health` 34/34 `ready` 全绿 |

---

## Testing Decisions

- **好测试的标准**：只通过高层业务与存储公开门面断言外部可观测的数据不变量（PIT 双时钟可见性、跨表拆合行数与金融数值 100% 守恒、`1:1` 面板基数与行序同构、外键与区间零重叠、迁移故障字节级回滚、API 展示零退化），不绑死私有辅助函数或内部 SQL 拼接字符串。
- **收敛至 3 处最高层既有测试接缝（零新增测试接缝）**：
  1. **接缝 1：数据湖 PIT 双协议查询门面、因子面板与 `DataLakeDoctor` 契约接缝（`ditto_data` + `ditto_features`）**
     - 验证 `etf_bar_daily`（`POST_CLOSE`）与 `etf_nav_daily`（`available_date`）动态折溢价零前视泄露、`rate_cn_yield_daily` / `rate_us_yield_daily` 与 `macro_*_indicator_vintages` 解耦、分品类跨市场表（`idx_global_bar_daily` / `fx_bar_daily` / `commodity_spot_bar_daily`）纯 `instrument_id` 对齐、事实表去冗余后选股宇宙与因子面板 100% 还原 ST 掩码/涨跌停/申万 `'sw_pit'` 行业中性化分组/双模态复权价格；
     - 验证 `DataLakeDoctor` 严格拦截 `_intervals` 重叠、缺失 `9999-12-31` 哨兵、未知 `instrument_id`、Footer 元数据失配与非 `STRICT` 表；
     - **`G5B-1` 必过 6 大时间拓扑死角回归单测矩阵（`@pytest.mark.pit`）**：

       | # | 测试用例场景 | 构造输入特征 | 预期硬断言结果 |
       |---|---|---|---|
       | 1 | **周五晚间公告落款日漂移** | 周五晚发财报，构造 `ann_date=周五` 与 `ann_date=周六` 双样本 | `available_date` 均精确落于下周一；`POST_CLOSE(周五)` 均不可见，`PRE_OPEN(周一)` 均可见 |
       | 2 | **跨期差错更正防倒退 & IPO 半年度断档** | 已披露 `2026Q1` 后单发一则 `2024Q4` 重述；另构造仅含 `06-30`/`12-31` 的半年度历史报表 | `q0` 锚点维持 `2026Q1` 不倒退（若重述 `2025Q1` 则当日刷新 `2026Q1` YoY/TTM）；`fiscal_lags=(0, 1, 4)` 按日历季对缺失 `Q1/Q3` 精确填 `Null` 不跨期串位 |
       | 3 | **4 月一季报早于年报披露** | `04-15` 披露 `2026Q1`，`04-28` 才披露 `2025FY` | `04-16 .. 04-28` 单季值与单季 YoY 更新至 `2026Q1`；TTM 不误拼 `2024FY` 且不断档变 `Null`（维持 `2025Q3` TTM，待 `04-29` 闭合跳升至 `2026Q1` TTM） |
       | 4 | **两融标的调出防僵尸残值** | 标的 `T` 日在 `eq_margin_daily` 有值，`T+1` 日起调出无记录 | `POST_CLOSE(T+1)` 可见 `T` 日值；`POST_CLOSE(T+2)` 起准确归 `Null`，绝不沿用 `T` 日旧值 |
       | 5 | **事件修订/取消、解禁未来已知窗口与 `superseded_date` 右边界防泄露** | ① 2 月回购预案 → 5 月进展 → 8 月终止取消；② 初版预亏、10 日后上修扭亏；③ 2 年前已公告的限售股临近 `unlock_date` | 面板 3 月见初版、6 月见进展（不重复累加）、9 月归零；扭亏生效日起旧预亏排雷自动解除；`anchor_col="unlock_date", offsets=(0, 30)` 准确命中未来 30 天已知解禁；`clock=6月` 调 `query_active_events` 时 `superseded_date == 9999-12-31`（零泄露 8 月终止日） |
       | 6 | **跨相位回测防日内偷价与越界拦截** | `clock=POST_CLOSE(D)` 传入 `spine.decision_phase=PRE_OPEN`；另构造 `max(spine.trade_date) > clock.as_of_date` | 历史面板每一行 `d` 仅见 `d-1` 收盘行情与 `available_date <= d` 公告；越界调用立即抛 `ClockBoundError` |

  2. **接缝 2：离线原子迁移器与三库 SQLite 版本升级接缝（`ditto_application` + `ditto_apps` CLI）**
     - 在完整旧版（27 表 Parquet + `reference v2` + `lake_catalog v1` + `workstation v6` 含真实账本/策略/回测记录与孤儿代际）沙箱上测试 `--dry-run`、`--yes`、二次幂等 `NOOP` 及阶段异常注入：断言 0 网络请求、64 张表 100% 单数 `STRICT`、`EXPLAIN QUERY PLAN` 命中聚簇/外键/部分索引、故障 100% 字节级回滚。
  3. **接缝 3：全栈 `/api/v1` ASGI 契约与 DDL 同构架构门禁接缝（`apps/backend` + `contracts/openapi`）**
     - 验证 `/api/v1/system/data-health`（34 表 `ready`）、行情/ETF/财报/研究/账本各业务端点标准 DTO `ticker`/`name` 完整返回、OpenAPI AIP-140 守卫与 `:memory: _schema.py == workstation_v7_schema.sql` 同构检查全绿。
- **先例参考**：复用 `test_lake_schema_migration_integration.py`、`test_workstation_v6_migration_integration.py`、`test_reference_v2_migration_unit.py`、`test_lake_query_service_pit.py`、`test_lake_canonical_schema_integration.py` 与 `test_openapi_naming_and_aip140_standards.py`。

---

## Out of Scope

- **不作废本机已完结的 `2010–2026` 16 年 27 表回补基线**，也不重新向 Tushare / FRED 发起 16 年历史网络全量重拉。
- 不在本票实现跨市场新增网络源（`Binance Vision` / `Yahoo v8` / `Twelve Data Free` / `CNBC`）采集器与 `crypto_bar_daily` / `fut_global_bar_daily` / `fut_cn_bar_daily`（归属 [local-224](local-224.md) `Phase G8`，扩至 `34 + 3 = 37` 表），也不在本票实现可转债 `cb_bar_daily` 与交易所逆回购 `rate_exchange_repo_daily` 采集器（归属 [local-204](local-204.md) `S4C`，已在 `G5A` 预建 `reference.cb_profile` 与 10 类 `asset_class`，届时零 SQLite 迁移扩至 `37 + 2 = 39` 张黄金表）。
- 不改变三账户事件溯源账本的既有金融核算公式、事件 payload JSON 历史哈希及复权数学定义。
- **零新增第三方生产依赖包**（纯原生 Rust `polars 1.43.2` + `SQLite 3.53.1`，不引入 `pyarrow` 或 `duckdb` 生产依赖）。

---

## Further Notes

- **交接与启动指引**：
  1. 本票规格与 5 批次执行计划现已锁定；按 **`G5A → G5B-1 → G5B-2 → G5C → G5D`** 顺序逐批提交 PR、完成三轴审查（Spec / Standards / Adversarial Correctness）并合入 `main`；
  2. 本机 `2010–2026` 27 表全史回补现已完成并通过旧版 `ditto data doctor`（`231` 个 Parquet 文件、`2.3 GB`、`ok: true`）；在 `G5D` 停服一键执行 `ditto ops migrate-data-architecture --yes` 完成本机 34 表终局切库，核销 `local-220` / `local-221` 并解锁下一主线票 [local-222](local-222.md)。

- **2026-12-22 · `G5A` 交付交接（PR #97）**：
  - **分支与提交**：`feat/local-221-g5a`（基线 `main@97c012701`；实现 `51926bd9b` + 三轴审查修复 `c38163547`），PR：<https://github.com/Chevy7/ditto/pull/97>。
  - **已交付内容**：
    1. 同步更新 [全栈命名、Schema、API 与深模块规范](../../architecture/naming-schema-and-api-standards.md)、[数据平台权威手册](../../../packages/data/docs/data-manual.md) 与 `ditto-pit-safety` / `ditto-data-lake-v2` 技能引用；
    2. 扩展 `packages/kernel/src/ditto_kernel/reference.py`（10 类 `ReferenceAssetClass`、`MarketRegion`、`InstrumentSummary`、`ETFProfileRow`、`CBProfileRow`、`FuturesProductRow`、`TaxonomySectorRow`、`ReferenceReaderPort` `O(1)` 读方法及 `first_trading_day_strictly_after` / `offset_trading_days`）；
    3. 落地 `reference.sqlite v3`（7 张单数 `STRICT` 表、5 张 `WITHOUT ROWID`、`instrument_alias` 外键前导索引、`BEGIN DEFERRED` 原子快照缓存与确定性 `register_instruments`）及 `lake_catalog.sqlite v2`（6 张单数 `STRICT` 表、显式按年/单文件孤儿 `partition_key` 清理与 `dataset_watermark` 重算、`dq_anomaly` 去 `ts_code` + `idx_dq_anomaly_open` 部分索引）；
    4. 适配全仓 `DQAnomaly*` 调用方（`DQAnomalyResponse.ticker` 经 `ReferenceStore.get_ts_codes_by_ids` 零 SQL 解析）、`storage_migration_v2.py`、`schema_migration.py` 与 wheel 打包策略测试。
  - **本地验证与三轴审查**：完成 Standards / Spec / Adversarial Correctness 独立三轴审查并闭合全部发现；`task fmt-check` / `task lint` / `task type` / `task type -- --tests` / `task arch-check`、`task contract-conformance`（497 passed）、`pytest packages/data/tests -m "not live and not network"`（2,092 passed, 8 skipped）、`task pit`（441 passed）与定向后端/迁移/打包测试（45 passed）全绿；本机 `data/` 存量数据未触碰。
  - **下一步**：`PR #97` 合入 `main` 后启动 **`G5B-1`**（`AlignedLakeReader` / `RawLakeReader` 双协议 + 四类时间拓扑对齐代数 + 6 大现行 PIT/内存缺陷修复）。

- **2026-12-22 · `G5B-1` 交付交接（PR #98）**：
  - **分支与提交**：`feat/local-221-g5b-1`（基线 `main@74f7e5e09`；实现 `cf172eced` + 三轴审查修复 `74f95a850`），PR：<https://github.com/Chevy7/ditto/pull/98>。
  - **已交付内容**：
    1. 零第三方依赖内核对齐契约：`packages/kernel/src/ditto_kernel/query_clock.py` 新增 `ClockPhase(IntEnum)`（`PRE_OPEN=0`/`POST_CLOSE=1`）与 `QueryClock.clock_phase`；`packages/kernel/src/ditto_kernel/lake_alignment.py` 定义 `EvaluationSpine`、`VintageAlignSpec`、`EventWindowSpec`、`ClockBoundError` 与 `LakeAlignmentContractError`；
    2. 深模块双协议与 4 类正交拓扑引擎：`packages/data/src/ditto_data/lake/protocols.py` 定义 `AlignedLakeReader` / `RawLakeReader`；`packages/data/src/ditto_data/lake/layout.py` 为 27 张表声明 `topology`/`availability_phase`/`alignment_mode`/`max_staleness`/`entity_columns`/`required_partition_columns`；`packages/data/src/ditto_data/lake/_align/{common,loader,grid,vintages,intervals,events}.py` 落地冷扫描列裁剪下推、同日历 Left Equi-Join（消除两融僵尸残值）、有界 `max_staleness` ASOF、ETF 复合列逐行 PIT 掩码、`idx_bars_daily` CN/Global/null 市场拆分、`fin_statements_pit` 合并口径过滤与 `(q0, q0_ttm)` 12 列双锚点日历季寻址、ALFRED `None` 撤回清零、`_intervals` `O(N)` 剥离边界列及 `_events` 全链 `superseded_date` 右钳制（保留分红同日冲突行）与事件侧预交集差分扫描；`LakePartitionWriter` 升级至 `statistics="full"` + `data_page_size=65_536`；
    3. 缺陷修复：`financial_ttm.py` 统一 `first_trading_day_strictly_after`（及无 store 时严格 `> eff_ann_date` 工作日推进）；`corporate_events.py` 新增 `sessionize_repurchase_events` 单标的状态机切段器（含 `>180d` 空到期日分段与同日完结先于新预案排序）；
    4. 消费端收敛与门禁：`ditto_features.panel`（`FactorLakePort`、`FactorPanelBuilder`、`macro_regime.py`）与 `ditto_backtest`（`LakeBacktestMarketPort`、`LakeBacktestDataProvider`）全部收敛至 `AlignedLakeReader` 窄协议，移除 `query_industry_history`、无界两融 `join_asof`、笛卡尔事件内连接与仅看 `ann_date` 的解禁逻辑；新增 6 大时间拓扑死角 `@pytest.mark.pit` 回归矩阵（12 用例）、Defects D/E/F 端到端单测与 AST 架构边界门禁（`test_aligned_lake_reader_boundary_unit.py`）。
  - **本地验证与三轴审查**：完成 Standards / Spec / Adversarial Correctness 独立三轴审查，闭合全部 7 项阻断正确性发现（ETF 复合列掩码、混合/空 `market` 指数 fail-closed、分红冲突行保留、空 `anchor_col`/`available_date` 拦截、周末财报版本排序与合并口径、ALFRED 空值撤回、回购状态机分段）与模块拆分/冷扫描列裁剪标准项；`task fmt-check`、`task lint`、`task arch-check`、`task type`、`task type -- --tests`、`task pit`（435 并行 + 19 串行）与 `task check-backend`（11,242 passed, 17 skipped）全绿；本机 `data/` 存量数据未触碰。
  - **下一步**：`PR #98` 合入 `main` 后启动 **`G5B-2`**（Parquet 27→34 表分品类三层正交切表净身 + `LakeDatasetSpec` `criticality_tier`/`authority_tier` 预埋 + 全栈消费者切换）。

- **2026-12-22 · `G5B-2` 交付交接（PR #99）**：
  - **分支与提交**：`feat/local-221-g5b-2`（基线 `main@9d0ca4622`；实现 `2711bd015` + 三轴审查修复 `c3408b294` + 补丁覆盖率单测 `44aece089`），Squash 合入 `main@2e67df12d`，PR：<https://github.com/Chevy7/ditto/pull/99>。
  - **已交付内容**：
    1. 34 表正交数据湖架构与治理元数据：`packages/data/src/ditto_data/lake/{layout,contracts,schemas,intervals}.py` 完成 27→34 表按资产类别三层正交切分（零 `cross`、零 `_pit`/`_ttm` 后缀、事实表零 `ticker`/`source` 列），全部 34 表声明 `criticality_tier`、`authority_tier`、`hard_dependencies`、`soft_ordering_dependencies`、`companion_coverage_anchor` 与 `max_staleness`；拆出 `etf_bar_daily`（`wave1` 一次写完零回写）+ `etf_nav_daily`、`rate_cn_yield_daily` + `rate_us_yield_daily`、`idx_bar_daily` + `idx_global_bar_daily`、`fx_bar_daily` + `commodity_spot_bar_daily`，新建 `ref_security_status_intervals` 与 `ref_margin_eligibility_intervals`，扩展 `ref_industry_intervals`（`'sw_2014'` / `'sw_2021'` / `'sw_pit'`），退役 `etf_daily_composite` 与 `index_daily_market`，并将 `corp_dividend_events` / `etf_dividend_events` 前移至 `wave1`；
    2. 采集、写入、DQ 与诊断升级：新增 `lake/intervals.py`（已知生效轴投影、链式封口、`'sw_pit'` 2021-12-13 切分、不变量校验）；`LakePartitionWriter.write_partition(merge_existing=True)` 对 `_intervals` 自动重封口、对 `_events` 全量重切段并刷新 `superseded_date`；`build_equity_adj_refetcher`（`refetch_batch`）与 `etfs.py` `_fetch_fund_rows_by_code` 升级至 `_query_each` 多通道并发；`DataLakeDoctor` 升级至 8 项硬校验（新增按 `(*required_partition_columns, *entity_columns)` 分组的 `intervals_invariants` 与全湖 `reference_instrument_fk`）；`schema_migration.py` 升级至 26→34 表并覆盖 `reference.sqlite` 回滚；
    3. 全栈消费者与前后端适配：`FactorPanelBuilder` 动态合成无前视 ETF 折溢价/份额净流入与向量化 `is_limit_*` 特征，并跨 `'sw_2014'/'sw_2021'/'sw_pit'` 解析申万行业名；应用查询与 HTTP DTO 经 `ReferenceStore` 内存缓存拼装 `ticker`/`name` 且保持 `/api/v1` OpenAPI 100% 向后兼容；`/api/v1/system/data-health` 返回 34/34 数据集状态；Web MSW handlers、命令面板与 Playwright 系统 E2E 夹具同步切换至 34 表。
  - **本地验证、三轴审查与远端双层门禁**：完成 Standards / Spec / Adversarial Correctness 独立三轴审查，闭合全部 8 项正确性发现、5 项规格项与标准项；补齐 34 表采集/Doctor/应用消费者补丁覆盖率单测后，远端 PR #99（`44aece089`）**29/29 门禁全绿**（`CI gate`、`Deep CI gate`、`Backend tests and coverage` 含 `backend-patch >= 90%`、`Web static checks and coverage`、`OpenAPI compatibility and generated types`、`Supervised backend-Web system test`、`Container build and readiness smoke`、`CodeQL` 与 `Security full analysis`）；本机 `data/` 存量数据未触碰。
  - **下一步**：基于 `main@2e67df12d` 启动 **`G5C`**（`workstation.sqlite v6 → v7` 51 表全单数化与索引加固），随后推进 **`G5D`**（零网络重拉离线原子迁移器 `ditto ops migrate-data-architecture` 与本机 16 年实盘切库）。

- **2026-12-22 · `G5C` 交付交接（PR #101）**：
  - **分支与提交**：`feat/local-221-g5c`（基线 `main@34ec1bd50`；实现 `63c4b949a` + 三轴审查修复 `f5576a57f`），Squash 合入 `main@d7a8abce3`，PR：<https://github.com/Chevy7/ditto/pull/101>。
  - **已交付内容**：
    1. `workstation.sqlite v6 → v7` 原子迁移：`apps/backend/src/ditto_apps/registry/infra/{workstation_v7_schema.sql,workstation_storage.py}` 完成 42 张复数表重命名为 ISO/IEC 11179-5 单数表名（全库 51 张单数 `STRICT` 表，三套 SQLite 合计 **64/64 单数 `STRICT`**）；7 张紧凑主键表（`paper_auto_follow_binding`、`strategy_portfolio_member`、`universe_constituent`、`universe_constituent_prior_metadata`、`universe_rebalance`、`alert_preference`、`workstation_maintenance_marker`）启用 `STRICT, WITHOUT ROWID`；删除冗余索引 `idx_universe_rebalances_date`；补齐全部 3 条外键子表前导索引（`idx_paper_reconciliation_session_seq`、`idx_research_dataset_spec_spine`、`idx_research_dataset_snapshot_spine_snapshot`，达成全库 100% 外键前导索引覆盖）；新增 3 条热路径 Partial Index（`idx_strategy_spec_active`、`idx_backtest_run_inflight` 对齐真实列与状态机 `(started_at ASC) WHERE status IN ('pending', 'running')`、`idx_reconciliation_repair_pending` 对齐真实 `RepairActionStatus.PENDING_REVIEW` `WHERE status = 'pending_review'`）；
    2. 全仓 SQLite Store 与 `:memory:` DDL 同步：更新 `apps/backend` 与 `packages/{analysis,application,data,execution,features,strategy}` 全部工作站表名及 `:memory:` `_schema.py`，清理未被引用的 `initialize_legacy_compat_storage`，加固 `user_version=0` 预埋库经 `v1→v7` 无损升级与重建后 `sqlite_sequence` 高水位守恒；
    3. 迁移与同构架构门禁：新增 `test_workstation_v7_migration_integration.py`（端到端在线备份 + SHA-256、64 表三库单数 `STRICT`、7 张 `WITHOUT ROWID`、行数/哈希守恒、100% 外键前导索引、`EXPLAIN QUERY PLAN` 命中、幂等重跑、`user_version=0` 预埋升级、自然主键 `watchlist_item.instrument_id` 合并保护与删除尾行后 `sqlite_sequence` 高水位守恒）与 `test_workstation_schema_isomorphism_unit.py`（41 张领域 `:memory:` 表与权威 `v7` 100% DDL 同构 + `sqlite3.Connection.set_trace_callback` 验证 25 项 DI 绑定零运行期 DDL）。
  - **本地验证、三轴审查与远端双层门禁**：完成 Spec / Standards / Adversarial Correctness 独立三轴审查，在 `f5576a57f` 闭合全部 3 项阻断正确性发现（`_merge_preexisting_renamed_tables` 仅对 `AUTOINCREMENT` 剥离代理主键以保护 `watchlist_item.instrument_id`、跨重建恢复 `sqlite_sequence` 高水位、`idx_reconciliation_repair_pending` 谓词对齐 `'pending_review'`）及 `set_trace_callback` 门禁强化；远端 PR #101（`f5576a57f`）**29/29 门禁全绿**（`CI gate`、`Deep CI gate`、6 后端分片、OpenAPI 兼容性、CodeQL、Web/容器构建与 Supervised 后端测试）；本机 `data/` 存量数据未触碰。
  - **下一步**：基于 `main@d7a8abce3` 启动 **`G5D`**（零网络重拉离线原子迁移器 `ditto ops migrate-data-architecture` 与本机 16 年实盘切库，签收后同步核销 `local-220` 与 `local-221`）。

- **2026-12-22 · `G5D` 代码交付交接（离线迁移器与沙箱回归）**：
  - **分支与提交**：`feat/local-221-g5d`（基线 `main@79ecb34ef`；实现 `f27132821` + 三轴审查修复与回归测试 `7fe46c230` + 本次文档同步提交）。
  - **已交付内容**：
    1. 8 阶段零网络离线原子迁移引擎：`packages/application/src/ditto_application/processes/maintenance/{data_architecture_migration,_migration_contracts,_swap_and_rollback,_reference_staging,_parquet_transforms,_parquet_fin_and_intervals,_catalog_and_verify}.py` 实现 `PreflightLockAndSpace`（非阻塞 OS `flock` + SQLite `BEGIN IMMEDIATE` 探针、`--dry-run` 零落盘 `create_locks=False`、`>= max(2 GiB, 1.25 * lake)` 空间门、幂等 `NOOP_ALREADY_MIGRATED` 与混合目录 fail-closed 保护）、`OnlinePreBackup`（SQLite Online Backup API + SHA-256 sidecar + `migrate_data_architecture_journal.json`）、`BuildReferenceV3Staging`（`v2 → v3` 离线扩充 10 类 `asset_class` / `etf_profile` 空值回填 / `futures_product` / `taxonomy_sector` 按分类体系隔离）、`Transform34ParquetStaging`（0 网络 Polars 27→34 切表、`statistics="full"` + `data_page_size=65_536` + Footer 血缘、向量化 SCD2 游程压缩、严格 PIT `available_date`）、`MigrateCatalogV2AndWorkstationV7`（单事务重写 34 表水位/清理孤儿代际、组合根 hook 升 `workstation v7`、`bootstrap_v2_checkpoint.json` 规范化与退役锁清理）、`AtomicSwapDirectories`（按卷隔离防 `EXDEV`、保留 `.writer.lock` inode、含 `-wal`/`-shm` 侧车快照与 journal `swap_plan` 落盘）、`InlineDoctorVerification`（8 项 `DataLakeDoctor` + 全湖主键唯一 + 34 表水位完整性 + 三库 64 单数 `STRICT`）与 `Committed / AutomaticRollback`；
    2. 组合根与 CLI 接入：`apps/backend/src/ditto_apps/cli/commands/ops.py` 暴露 `ditto ops migrate-data-architecture`（`--state-root`/`--lake-root`/`--dry-run`/`--yes`，未传 `--yes` 返回 `exit 2` 确认门）；`apps/backend/src/ditto_apps/registry/infra/workstation_storage.py` 在 `v7` 迁移期清理空退役 pre-v6 表（非空即 fail-closed）；`apps/backend/src/ditto_apps/registry/storage_migration_v2.py` 暴露 `migrate_workstation_db_to_v7` 与 `record_workstation_maintenance_marker_on_path`；`packages/data/src/ditto_data/lake/corporate_events.py` 兼容旧版缺 `begin_date` 列；
    3. 沙箱集成、故障注入与三轴回归测试：新增 `test_data_architecture_migration_g5d_integration.py`、`test_data_architecture_migration_regressions_integration.py` 与 `test_ops_migrate_data_architecture_unit.py`，覆盖 27→34 完整沙箱、`socket.socket.connect` 断网守卫、64 张单数 `STRICT` 表与 `EXPLAIN QUERY PLAN`、8 阶段故障注入与合成 Doctor 失败字节级回滚、运维型非湖 `dq_anomaly`（`eod_signal`/`instrument_master`）幂等、`etf_nav_daily` 严格发布日后移、未 checkpoint SQLite WAL 回滚守恒、Polars NULL Kleene 切表行守恒、跨卷 `EXDEV`、`corp_insider_trade_events` 中文 `disclosure_stage`、周末财报 `fin_metric_vintages` 对齐与 `is_margin_eligible=False`。
  - **本地验证与三轴审查**：完成 Standards / Spec / Adversarial Correctness 独立三轴审查并闭合全部 9 项正确性发现、规格与标准项；`task fmt-check`、`task lint`、`task type-all`、`task arch-check`、`task pit` 及存储/CLI 套件（34 passed）全绿；本机 `data/` 存量数据未触碰。
  - **下一步**：合入 `main` 后，按 G5D 第 3 步执行本机 16 年实盘切库预演与正式 `ditto ops migrate-data-architecture --yes` 切换、独立 `ditto data doctor` + release 验真，并同步核销 `local-220` 与 `local-221`、解锁 [local-222](local-222.md)。
