# local-215 · Batch C（P1/P2）：财报修订 PIT / TTM 数学深化、15000 积分跨资产补齐、双源旁路核验、读写性能优化与 2014–2015 试回补

- 本地 ID：`local-215`
- 状态：`in-progress`（T3.1–T3.4 代码、DQ 规则与测试已交付完成；待合入 `main` 后执行 T3.5 `2014–2015` 试回补终验）
- 标签：`ready-for-agent`
- 负责人：未认领
- 父票：[local-212](local-212.md)
- 权威规范：[数据平台权威手册 v3.1](../../../packages/data/docs/data-manual.md) · [全栈命名、Schema、API 与深模块规范](../../architecture/naming-schema-and-api-standards.md)
- 证据归档：[2026-12-19 全 26 表实盘核验与交叉复核证据](../../evidence/2026-12-19-lake-v2-26-table-audit/README.md)
- 关联：[ADR 0020](../../adr/0020-point-in-time-by-business-time-only.md) · [ADR 0021](../../adr/0021-lean-two-tier-data-lake-and-quant-platform-simplification.md) · [ADR 0024](../../adr/0024-five-domain-storage-layout-three-sqlite-and-metadata-retirement.md) · `local-214`（上游，已核销） · [local-217](local-217.md)（下游表名规范化）
- Blocked by：无（前置 Batch B `local-214` 已于 2026-12-20 完成实机复刷与 26 表 SLA 复验并核销）
- 创建：2026-12-19 · 更新：2026-12-20
- GitHub 同步：无

## 目标与范围

收口财报多口径重述 PIT、单季扣非派生与 TTM 数学严谨性，接入 15000 积分高价值基本面排雷接口（`fina_audit_vip`、`disclosure_date`）与零新表跨资产序列（`index_global` 海外 20 核心基准、`sw_daily` 申万一/二/三级 `439` 条行业指数行情与估值、`cn_schedule` 官方宏观发布日、`CN_M1`/社融/GDP 与三大交易所两融总额 `margin`），落地 `adj_factor` vs `eltdx` `xdxr` 双源旁路核验与数据湖读写性能优化，并以 **`2014–2015` 两年历史压力试回补**作为全史回补（`2010` 物理起点 + `2008–2009` 财报基期）与 [local-217](local-217.md) 机械重命名前的终验门禁。

---

## 详细技术设计规格

### D1 · 财报多口径（`report_type` 1/4/5）重述防回抹、TTM 数学公式与 `fina_audit_vip` / `disclosure_date` 排雷

1. **财报多口径 PIT 主键与防空值回抹时序（严禁按 `update_flag` 过滤删行）**：
   - `equity_financial_raw` 自然主键扩为 5 列：`("instrument_id", "end_date", "f_ann_date", "statement_type", "report_type")`，同时采集 `report_type="1"`（合并报表最新/调整后）、`"5"`（调整前原始合并报表）与 `"4"`（本年重述调整表）；
   - **Tushare 财报铁律**：`update_flag`（`0` 未更正 / `1` 更正过）**仅用作同 `(instrument_id, end_date, f_ann_date, statement_type, report_type)` 键内的版本优先级排序键（`update_flag` 降序），绝对禁止在查询或入湖处写 `filter(update_flag == "1")`**（季报常规披露行多为 `0`，过滤会造成大批季报丢失）；
   - **重述防空值回抹正确时序**：在 `fetch_equity_financial_raw_window` 中，**第一步**先计算有效披露锚点 `eff_ann_date = coalesce(f_ann_date, ann_date)` 并完成字段对齐，**第二步**再按 `eff_ann_date.dt.year()` 加载重叠旧分区，对全部财务科目执行 `pl.coalesce(pl.col(f"{col}_new"), pl.col(f"{col}_old"))`；
   - **`monthly` 专用 8 报告期重扫 Handler**：月初 `monthly` 波次不再复用 14 天日增 `ann_date` 窗口，改为显式按最近 8 个季度 `period`（`income_vip` / `balancesheet_vip` / `cashflow_vip` / `fina_indicator_vip`）重拉，完整捕获跨年追溯重述。
2. **财务指标空列替换与 TTM 因果数学公式（`financial_ttm.py`）**：
   - 生产实探已坐实上游 `fina_indicator_vip.q_dtprofit_yoy` 为 100% 空列，而单季扣非净利 **`q_dtprofit`（元）**、`dt_netprofit_yoy`、`q_netprofit_yoy`、`roe_waa`、`roic`、`fcff`、`profit_dedt` 全部高非空返回；
   - 在严格满足 `eff_ann_date_hist <= eff_ann_date_curr` 的因果可见集合内，统一采用以下无失真公式：
     - **单季扣非净利同比**：
       $$\text{q\_dtprofit\_yoy}(q) = \frac{\text{q\_dtprofit}(q) - \text{q\_dtprofit}(q - 4\text{Q})}{|\text{q\_dtprofit}(q - 4\text{Q})|} \quad (\text{当 } |\text{q\_dtprofit}(q - 4\text{Q})| > 0)$$
     - **TTM 每股收益（消除送转拆股跨期不可加失真）**：废除把 4 个单季未除权 `basic_eps` 直接相加的做法，统一按当期最新披露总股本计算 $\text{eps\_ttm}(q) = \text{net\_profit\_ttm}(q) / \text{total\_share}(q)$（总股本缺失或 `<= 0` 时置 `None`）；
     - **TTM ROE / ROA（消除 YTD 退化伪回落）**：严格按 $\text{roe\_ttm}(q) = \text{net\_profit\_ttm}(q) / \text{mean\_equity\_4q}(q)$ 计算，缺满 4 季滚动分母时诚实置 `None`（绝不拿 Q1 单季 YTD ROE 冒充 TTM ROE）；
     - **增量重算热身窗口**：由 6 期扩至 **$\ge 12$ 个报告期**，确保 8 季度盈利波动率与稳定性指标（8Q ROIC/毛利率标准差）在增量波次中不退化为空；同时约束 `fina_indicator_vip` 记录的可见日 `>=` 对应定期报告 `eff_ann_date`。
3. **15000 积分基本面排雷闭环（`forecast_vip` + `fina_audit_vip` + `disclosure_date`）**：
   - `equity_earnings_events`：显式请求 `forecast_vip` 隐藏列 `type,first_ann_date,last_parent_net,update_flag`，主键扩为 `("instrument_id", "event_type", "end_date", "ann_date", "update_flag")`；修正 `express_vip` 的 `is_audit` 与 `n_income_attr_p`；
   - 接入 **`fina_audit_vip`**（审计意见，`event_type="audit"` 落入 `equity_earnings_events` 或附加审计列，年均仅 1 次批量请求）：当最新可见年报/半年报 `audit_result != "标准无保留意见"`（如无法表示意见、否定意见、保留意见、带持续经营重大不确定性段落）时，供 `tradable_mask` / `panel_builder` 的 `exclude_non_standard_audit` 硬排雷；
   - 接入 **`disclosure_date`**（财报预约与实际披露日）：当 `actual_date` 为空且 `as_of_date > pre_date`（逾期未发）或预约日较首次预约推迟 $\ge 7$ 天时，输出 `delayed_disclosure_flag` 预警信号。

### D2 · 零新表跨市场 / 申万全三级（`439` 指数）/ 中国宏观 `cn_schedule` 扩展

1. **海外核心基准指数（`index_global` -> `index_daily`）**：
   - 在 Wave 4（拉 `[D-7, D-1]`）、`weekly` 与冷启动接入 `index_global`（`pct_chg * 0.01`），锁定 Tushare 官方真实支持的 20 个高价值代码（**剔除官方不支持的 `HSCEI`**）：
     `("SPX", "DJI", "IXIC", "RUT", "HSI", "HKTECH", "XIN9", "N225", "KS11", "TWII", "FTSE", "GDAXI", "FCHI", "CSX5P", "AS51", "SENSEX", "SPTSX", "IBOVESPA", "RTS", "CKLSE")`；可见规则为 `PRE_OPEN(first_cn_trading_day > trade_date)`。
2. **申万一/二/三级（`SW_L1`/`SW_L2`/`SW_L3`）全量 `439` 条行业指数行情与估值（`sw_daily`）**：
   - 利用 Tushare `sw_daily(trade_date=D)` **单次请求即返回当日全部 `439` 条申万 2021 行业指数**（`L1` 31 + `L2` 124 + `L3` 259，`available_from = 2012-08-01`）的特性，零额外请求成本同时落入：
     - `index_daily`：`open,high,low,close,pre_close,change,pct_chg(*0.01),vol(*100),amount(*10_000)`，`market` 按 `index_classify(src="SW2021")` 精确标记为 `"SW_L1"` / `"SW_L2"` / `"SW_L3"`；
     - `index_valuation`：**先将物理布局升级为按 `trade_date` 年分区（`{year}.parquet`，避免写入 15 年 439 条申万指数 ~175 万行后单文件日更写放大）**，写入 `pe`、`pb`、`total_mv(*10_000)`、`float_mv(*10_000)`，同时将科创 50（`000688.SH`）与中证 1000（`000852.SH`）纳入 `CORE_INDEX_VALUATION_CODES` 并补取 `turnover_rate_f`；
   - **架构分层消费约束**：风险模型行业中性化与组合行业权重上限仅消费 `SW_L1`（防 `L3` 极小样本奇异矩阵过拟合）；中观行业动量轮动与行业 ETF 基准映射消费 `SW_L2`；个股相对行业估值分位对标消费 `SW_L3`。
3. **中国宏观 `cn_schedule` 官方发布日程、`CN_M1` 口径断点与显式量纲元数据**：
   - `macro_cn_macro` 新增 `unit: pl.String` 列（对齐 `macro_us_fred`，明确区分 `"decimal_rate"`、`"diffusion_index"` 如 `CN_PMI`、`"currency_cny"` 等），拉取 `cn_schedule`（官方宏观经济发布日程表），对月/季频指标优先以 `cn_schedule.publish_date` 生成真实 `available_date`（`PRE_OPEN(next_trading_day(publish_date))`），仅在早期历史无日程记录时回退带春节宽限的经验滞后表；
   - 从既有 `cn_m` 响应零额外请求提取 `CN_M1`（`m1_yoy * 0.01`，在指标元数据显式记录 `regime_break_date = 2025-01-01` 央行个人活期/非银备付金新口径），并接入 `sf_month`（社融存量同比与当月增量）、`cn_gdp` 及 `margin`（沪/深/北三大交易所每日全市场两融总额汇总，带 `unit="currency_cny"`）；
   - 按多因子需求扩充 `equity_financial_raw` 与 `smart_pledge_margin` 关键指标列（注：两融扩展列在 [local-217](local-217.md) 统一采用标准英文 `margin_repay_amount`、`short_sell_balance_shares`、`total_margin_short_balance`、`unrestricted_pledged_shares`、`restricted_pledged_shares`，严禁固化拼音），**严禁引入 `stk_factor`/`stk_factor_pro`/`cyq_chips`/`stk_nineturn`/日度 `hk_hold`**。
4. **因子与选股面板“后复权 + 未复权实价”双模态契约（对标 QuantConnect LEAN `DataNormalizationMode`）**：
   - 在 `panel_builder.py` 与因子字段字典中，除保留连续累乘后复权价格 `eq.open/high/low/close/vwap` 与 `etf.open/high/low/close/vwap`（专供收益率、动量、均线、波动率等相对变化算子）外，**同步暴露未复权真实成交价 `eq.raw_open`、`eq.raw_close`、`etf.raw_open`、`etf.raw_close`**：
     - 支撑选股器与 `StrategySpec` Block 1 新增 **A 股面值退市风险硬排雷掩码（`exclude_face_value_delisting_risk`: `eq.raw_close >= 2.0`）**；
     - 修正筹码获利/成本偏离因子（`eq.raw_close / eq.weighted_avg_cost - 1.0`）的量纲匹配，彻底消除用数千元后复权价除以未复权筹码均价的 10× 失真。

### D3 · 双源旁路核验（`adj_factor` vs `eltdx` `xdxr`）、读写性能优化与 `2014–2015` 试回补门禁

1. **双源旁路核验（单源入湖 + `eltdx` TCP 零成本旁路稽核）**：
   - **除权跳变残差核验器（`weekly` 波次运行）**：
     - 对每只股票/ETF 计算相邻交易日复权因子比值 $r_{\text{adj}}(t) = \text{adj}(t) / \text{adj}(t-1)$；
     - 由湖内已实施 `ref_dividend` / `etf_dividend` 推导理论分红送转除权比 $r_{\text{div}}(t) = \frac{P_{t-1} \cdot (1 + s)}{P_{t-1} - d}$；
     - 当 $|r_{\text{adj}}(t) - 1| > 0.002$ 且 $|r_{\text{adj}}(t) - r_{\text{div}}(t)| > 0.002$ 时，自动按标的单点查询 `eltdx` `xdxr`（权息类别 `1..14`）：若命中配股、缩股或 ETF 份额拆分/合并折算，写入结构化分类标签（供 [local-204](local-204.md) `S4A` 配股撮合消费与对账留证）；若 `eltdx` 亦无权息事件，则标记 `UNEXPLAINED_ADJ_JUMP` 触发单股重拉复核；
   - **行情与在市总只数抽样核验**：`weekly` 波次用 `eltdx` 对当前持仓/观察池 + 随机 50 只活跃股比对近 5 日 `close`/`pre_close`/`volume`，防范代理网关缓存陈旧数据。
2. **数据湖写入降放大、波次有界并发 DAG 与查询列裁剪**：
   - **`LakePartitionWriter` 极速校验与零变更短路**：
     - 写入前先对比新旧分区帧：当 `drift == (rows_added=0, rows_modified=0, rows_removed=0)` 时**直接短路返回**（跳过临时 Parquet 落盘、SHA-256 哈希与 `lake_generation_id` 虚增）；
     - 有变更落盘时，用 PyArrow `pq.read_metadata(tmp_path)`（`< 1ms` 仅读 Footer）校验 `num_rows == frame.height` 与列名类型一致，替换原先每次整文件二次解压 `pl.read_parquet(tmp_path)`；
   - **单波次连接复用与 3 路有界并发 DAG**：
     - 每个波次生命周期内仅实例化并共享 1 个 `TushareClient`（复用底层 HTTP Keep-Alive 连接池与 `TushareRateLimiter`）；
     - 波次内无数据依赖的独立表采用 `max_workers = 3` 有界并发拉取（严格保证进程总并发请求 $\le 8$，保留 `equity_financial_raw -> equity_financial_ttm` 拓扑先后顺序，并经 `.writer.lock` 串行提交 SQLite 水位）；
   - **ArcticDB / Polars Lazy 双层读取引擎（2 年 `LakeHotCache` + 多年 `pl.scan_parquet` 懒下推）与分页解耦**：
     - **写入端统计与排序保证**：`LakePartitionWriter` 统一开启 `statistics=True`、`row_group_size = 131_072` 并按主键时间主序确定性排序落盘；
     - **热尾层（`LakeHotCache`）**：仅驻留**最近 2 个活跃年份分区（`[current_year - 1, current_year]`）与紧凑型单文件参考/事件表**，保障工作台日常看板与看图 `< 10ms` 内存命中，彻底杜绝 16 年长回测把 `512 MiB` 热缓存全部驱逐抖动；
     - **长历史懒下推层（`pl.scan_parquet`）**：当查询跨度 `> 2` 年或传入显式列投影 `columns`（由因子 DSL AST 自动提取实际引用的最小列集）时，`LakePartitionReader` / `LakeQueryService` 直接构建 `pl.scan_parquet(paths)` LazyFrame，将**列裁剪（Projection Pushdown）与 `trade_date` / `instrument_id` Row-Group `min/max` 谓词下推**直达 Parquet 解码层后再应用 `QueryClock` 门控与 `.set_sorted()`，将 16 年单因子扫描内存与磁盘解压量降低 **6–10×**；
     - 解耦 `pagination.py` 自动翻页与外层二分重试（消除 `index_weights`/`earnings_events`/`repurchase` 5–8× 重复请求），增加 `offset=1, limit=1` 首页回显探针。
3. **上游异常雷达与全史回补前置门禁**：
   - `system_data_health` 增加 FRED 按频率停更心跳（日 `>7d`、周 `>16d`、月 `>48d`、季 `>115d`）并聚焦 `historical_drift_log` 中 `date < target_date - 3d` 的上游静默改数；精细化盘中临时停牌与 **15 交易日退市整理期** 标记；
   - **终验门禁：`2014–2015` 两年历史压力试回补**（自动预拉 `2012–2013` 财报基期），专项检验 `<2016` 无 `stock_st` 下的 `namechange` PIT 回退、`<2019-06-26` ETF 规则涨跌停回填、2015 千股停牌与剧烈复权跳变。

---

## 细化执行任务与原子验收清单

### T3.1 · 财报 `report_type` 1/4/5 重述防回抹、TTM 数学修正与 `fina_audit_vip` / `disclosure_date` 接线
- [x] 修改 `schemas.py`、`layout.py` 与 `_lake_v2_extended_fetchers.py`：`equity_financial_raw` 主键纳入 `report_type`（拉 `1/4/5`），修正“先对齐 `eff_ann_date` 再读重叠旧分区做字段级非空 `coalesce`”时序，确认全链路零 `filter(update_flag == ...)` 删行，实现 `monthly` 8 报告期重拉 handler。
- [x] 修改 `_FINA_INDICATOR_VIP_FIELDS` 与 `financial_ttm.py`：用 `q_dtprofit` 跨年同季差分派生 `q_dtprofit_yoy`，修正 `eps_ttm = net_profit_ttm / total_shares`，移除 `roe_ttm`/`roa_ttm` YTD 回落，增量窗口扩至 $\ge 12$ 期，约束指标可见日 $\ge$ 财报 `eff_ann_date`。
- [x] 补齐 `forecast_vip` 隐藏列 `update_flag,first_ann_date,last_parent_net` 与 `express_vip` 审计列；新增 `fina_audit_vip` 与 `disclosure_date` 适配器及 `exclude_non_standard_audit` / 推迟披露排雷特征。
- **完成判据**：重述仅含单科目的修正公告绝不把同报告期其余科目抹为 `NULL`；季报 `update_flag="0"` 行 100% 保留；10 送 10 拆股样本的 `eps_ttm` 无跨期失真；非标审计意见标的被排雷掩码准确拦截。

### T3.2 & T3.3 · 跨市场/申万全三级（`439` 指数）/中国宏观 `cn_schedule` 扩展与翻页/运维收口
- [x] 接入 `index_global` 20 个官方支持代码至 Wave 4、`weekly` 与冷启动；**将 `index_valuation` 升级为按年分区（`{year}.parquet`）**并接入单次 `sw_daily`（`439` 条 `SW_L1`/`SW_L2`/`SW_L3`，`2012-08-01+`）至 `index_daily` 与 `index_valuation`，补齐 `000688.SH`/`000852.SH` 估值与 `index_valuation` DQ 规则；在 `panel_builder.py` 与字段字典同步暴露 **`eq.raw_open/raw_close` 与 `etf.raw_open/raw_close`** 双价模态及面值退市排雷掩码。
- [x] 为 `macro_cn_macro` 增补 `unit` 列，接入 `cn_schedule` 优先定价中国宏观 `available_date`，增提 `CN_M1`（带 `2025-01` 口径断点标记）、`sf_month`、`cn_gdp` 与三市 `margin` 日度汇总；扩充财报与两融标准因子列。
- [x] 解耦自动翻页与二分保护，添加 `offset=1, limit=1` 回显探针、`index_weights` 权重和 `[0.95, 1.05]` 规则、旧版 DQ 死列清理、`_DEFAULT_BOOTSTRAP_DATASETS` 26 表全覆盖、`monthly` 交易日历滚动刷新、复权异常单股自动重拉与 15 日退市整理期标记。
- **完成判据**：`sw_daily` 单日请求一次落盘 `L1/L2/L3` 且风险中性化仅取 `SW_L1`；`index_weights` 请求次数下降 $\ge 70\%$；`cn_schedule` 存在时春节月 CPI/社融可见日精确对齐官方发布日。

### T3.4 · 双源旁路核验（`eltdx` `xdxr` + 行情抽样）、异常雷达与读写性能优化
- [x] 实现周度 `adj_factor`/`fund_adj` 隐含除权跳变 vs 分红表残差核验（联动 `eltdx` `xdxr` 识别配股/缩股/ETF 折算）与持仓/活跃样本 `eltdx` 行情抽样对账。
- [x] 在 `system_data_health` 增加 FRED 停更 SLA 心跳与 `historical_drift_log` `>3d` 静默改数高亮。
- [x] 改造 `LakePartitionWriter`（`drift==(0,0,0)` 短路 + Footer Schema/行数极速校验 + `statistics=True`）、波次级共享 `TushareClient` + `3` 路有界并发 DAG、以及 **`LakeHotCache`（近 2 年热尾）+ `pl.scan_parquet`（跨年 AST 列投影与谓词下推）双层读取引擎**。
- **完成判据**：零变更重复写入分区耗时 `< 20ms` 且不递增 `lake_generation_id`；16 年合成 Parquet 分区单因子 `scan_parquet` 仅读取 AST 依赖列且不驱逐近 2 年 `LakeHotCache` 热分区；`eq.raw_close` 准确拦截 `< 2 元` 高复权老股且筹码成本比无量纲失真；模拟配股除权跳变被 `eltdx` `xdxr` 准确识别归类；波次并发请求峰值严格 $\le 8$。

### T3.5 · 全史回补前置门禁：`2014–2015` 两年历史压力试回补终验（合并后执行）
- [ ] 合并 PR-C 后重刷 2026 相关宽表，并执行 `bootstrap --start-year 2014 --end-year 2015`（自动预拉 `2012–2013` 财报基期）；
- [ ] 逐表核验 `2014–2015` 覆盖率与核心列非空率 SLA（重点核验 `<2016` `namechange` ST 识别率、`<2019` ETF 规则涨跌停落库、2015 停牌潮 `adj_factor` 覆盖率与 `equity_financial_ttm` 非空率 $\ge 85\%$）。
- **完成判据**：`2014–2015` 试回补与 `2026` 现网 `ditto data doctor` 全绿、0 未捕获异常，正式关闭父票 [local-212](local-212.md)，解锁 [local-217](local-217.md) 机械表名规范化与 **`2010`（含 `2008–2009` 财报热身基期）** 全史回补。

---

## 授权边界与验证门禁

- **授权说明**：T3.1–T3.4 为代码、规则与测试变更；T3.5 本机 `2014–2015` 两年真实历史试回补在 PR-C 合并后执行。
- **必过本地与远端门禁**：`task pit`、`task verify-push`、三轴独立审查零阻断、远端 `CI gate` + `Deep CI gate` 全绿合入 `main`、T3.5 试回补矩阵签收全绿。

---

## 交接记录

### 2026-12-20 · T3.1–T3.4 代码、DQ 规则与回归测试交付完成
- **分支**：`codex/local-215-batch-c-lake-v2`（基线 `main@5f46becbd`）
- **已完成**：
  - **T3.1**：`equity_financial_raw` 与 `equity_earnings_events` 扩为 5 列自然主键；接入 `report_type` `1/4/5`、全链路零 `update_flag` 过滤删行、两步法重述防空值回抹与 `FINANCIAL_NULL_ERASE_BACKFILLED` DQ 审计；`monthly` 波次 8 报告期重扫与 12 期 `fina_indicator_vip`（含 `coalesce_columns` 保护历史 `>3yr` 指标列不被置空）；因果 `profit_dedt_yoy_q`、除权免疫 `eps_ttm = net_profit_ttm / total_shares`、严格 4Q `roe_ttm`/`roa_ttm` 与 `fina_indicator_vip` 可见日锚定；接入 `forecast_vip` 隐藏列、`express_vip` 布尔 `is_audit`、`fina_audit_vip`、`disclosure_date` 及 `exclude_non_standard_audit` / `delayed_disclosure_flag` 因果排雷特征（含 `signal_gate` 映射）。
  - **T3.2 & T3.3**：20 个官方支持 `index_global` 基准（剔除 `HSCEI`）接入 Wave 4、`weekly` 与冷启动；`index_valuation` 升级按年分区（`index/valuation/{year}.parquet`），单次 `sw_daily` + 线程安全缓存落盘 439 条 `SW_L1`/`SW_L2`/`SW_L3`（风险中性化严格仅消费 `SW_L1`），补齐 `000688.SH`/`000852.SH`、`turnover_rate_f` 与 `config/default/dq_rules/index_valuation.yml`；因子面板暴露 `eq/etf.raw_open/raw_close`、`eq.weighted_avg_cost` 与 `exclude_face_value_delisting_risk`（`eq.raw_close >= 2.0`）；`macro_cn_macro` 新增 `unit`、`cn_schedule` 官方发布日程（`PRE_OPEN(next_trading_day)` 含月末同月 `CN_PMI` 映射）、`CN_M1`（`2025-01-01` 口径断点元数据）、`sf_month`、`cn_gdp` 与三市 `margin` 日度汇总；解耦自动翻页与二分保护并接线 `offset=1, limit=1` 回显探针自动降级二分、`index_weights` `[0.95, 1.05]` 权重和 DQ、26/26 冷启动全覆盖、`monthly` 交易日历滚动刷新、15 交易日退市整理期（严格零 `instrument_master.name` 未来名回退）与 `suspend_timing`。
  - **T3.4**：落地 `eltdx` 权息全类别（`1..14`）与真实 `KlineBar`（`time` / `volume_lots` / `volume_wire_value`）日线读取，拆分 `dual_source_audit.py`（除权残差核验 + 重拉校验）与 `eltdx_market_sample_audit.py`（持仓/观察池 `priority_ts_codes` + 活跃抽样对账）；`system_data_health` 增设 FRED 按频停更 SLA 心跳（损坏文件显式暴露降级）与 `>3d` 精确漂移行回写雷达；`LakePartitionWriter` 启用 Polars 原生 Footer Schema+行数极速校验与零变更短路（校验 Schema 类型与水位新鲜度）；波次级共享 `TushareClient` + 3 路有界并发 DAG；2 年热尾 `LakeHotCache` + `pl.scan_parquet` 跨年 AST 列投影/谓词下推与 `.set_sorted()`。
- **三轴独立审查**：已完成独立 Standards / Spec / Correctness 三轴审查，并在 `c9485902c` 一次性修复全部 7 项 Correctness（含 2 项 CRITICAL：月度 TTM 覆写历史 `fina_indicator`、`eltdx.models.KlineBar` 字段错读）、4 项 Blocking Spec 及 5 项 Standards 发现，补齐对应回归单测。
- **本地验证**：`task lint`、`uv run --no-sync python scripts/type.py --all`、`task arch-check`、`task pit`（parallel + 21 serial 全部通过）与 `task verify-push`（含 11,330+ fast 测试、PIT、harness、tooling、biome/web checks、contract-static）全绿通过。
- **未决项**：PR-C 合入 `main` 后执行 **T3.5**（重刷 2026 相关宽表 + `bootstrap --start-year 2014 --end-year 2015` 两年历史压力试回补与 `ditto data doctor` 终验），验收通过后正式关闭父票 [local-212](local-212.md) 并解锁 [local-217](local-217.md)。
