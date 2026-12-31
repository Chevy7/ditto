# Ditto 数据平台权威手册：Tushare 15000 积分接口规范、Data Lake v2 表契约与 PIT 铁律

- **版本**：v3.7（对齐 [ADR 0020](../../../docs/adr/0020-point-in-time-by-business-time-only.md) · [ADR 0021](../../../docs/adr/0021-lean-two-tier-data-lake-and-quant-platform-simplification.md) · [ADR 0024](../../../docs/adr/0024-five-domain-storage-layout-three-sqlite-and-metadata-retirement.md) · [全栈命名与 Schema 规范](../../../docs/architecture/naming-schema-and-api-standards.md) 及已核销批次 `local-212..215` / `local-217..224` + Stage S4 `local-204` 39 表跨市场多资产正交湖）
- **最后更新**：2026-12-23
- **适用对象**：`packages/data`、`packages/application`、因子/策略/回测开发者及全体 Coding Agents

---

## 目录

1. [五域存储架构与物理量纲不变量](#1-五域存储架构与物理量纲不变量)
2. [Tushare Pro（15000 积分档）全接口选型、隐藏字段与代理防线规范](#2-tushare-pro15000-积分档全接口选型隐藏字段与代理防线规范)
3. [FRED / ALFRED、中债与 `eltdx` 多源协同及双源核验边界](#3-fred--alfred中债与-eltdx-多源协同及双源核验边界)
4. [全数据集目录、`<domain>_<entity>_<grain>` 命名标准与主键/非空率契约](#4-全数据集目录domain_entity_grain-命名标准与主键非空率契约)
5. [PIT（Point-in-Time）时间语义铁律与双时相 `QueryClock` 矩阵](#5-pitpoint-in-time时间语义铁律与双时相-queryclock-矩阵)
6. [历史数据拉取完整时间范围规范（`2010` 物理起点 + 双窗口回测准则）](#6-历史数据拉取完整时间范围规范2010-物理起点--双窗口回测准则)
7. [新增/变更数据集准入清单](#7-新增变更数据集准入清单)

---

## 1. 五域存储架构与物理量纲不变量

### 1.1 五域存储布局（ADR 0024）

Ditto 运行于单机本地优先五域架构（旧 `metadata.sqlite` 与 `data/state/` 已彻底退役）：

| 存储域 | 默认相对路径（`DITTO_STATE_ROOT` 下） | 职责与灾备等级 |
| --- | --- | --- |
| **`lake`** | `lake/` | Tier 1 Golden Parquet 数据湖（39 张分品类正交表，Zstd level 3，`row_group_size = 131_072`，`statistics="full"` + `data_page_size = 65_536`）；可由上游重拉重建 |
| **`reference`** | `reference/reference.sqlite` | `v3` `STRICT` 7 张单数主数据表（`instrument` [10 类正交 `asset_class`]、`etf_profile`、`cb_profile`、`futures_product`、`taxonomy_sector`、`instrument_alias` [含外键前导索引]、`trading_calendar`，其中 5 张紧凑表启用 `WITHOUT ROWID`）；**RPO=0，纳入每日 Wave 3 `--profile core` 强制热备**，确保 `instrument_id` 跨湖重建永不漂移 |
| **`workstation`** | `workstation/workstation.sqlite` + `attachments/` | 单事件溯源三账户账本（`Model`/`Paper`/`Manual`）、策略/信号/组合/复盘/告警偏好；**RPO=0，纳入每日 `--profile core` 强制热备** |
| **`catalog`** | `catalog/lake_catalog.sqlite` + `bootstrap_checkpoint.json` | `v2` `STRICT` 6 张单数运维表：数据湖分区代际（`lake_generation`）、水位（`dataset_watermark` `WITHOUT ROWID`）、摄取记录（`ingestion_run`）、DQ 隔离台账（`dq_anomaly`，仅保留 `instrument_id` 并带 `WHERE disposition = 'open'` 部分索引）、历史回写漂移日志（`historical_drift_log` 含 `json_valid`）与告警去重日志（`alert_dispatch_log`）；可重建 |
| **`runtime`** | `runtime/` | 进程/波次/冷启动文件锁（`.server.lock`、`wave_*.lock`、`.bootstrap.lock`）、调度器运行态（`scheduler_state.json`）与应急源开关（`fallback_source_state.json`）；瞬态不备份 |

### 1.2 全局物理量纲不变量（入湖前必须在 Fetcher/Adapter 完成换算）

任何写入 `lake/` 的 Parquet 列必须严格遵守以下统一物理单位，**严禁把上游“万元/千元/手/百分点”原样写入数据湖**：

| 物理维度 | 数据湖唯一标准单位 | Tushare 常见原始单位与必做换算 |
| --- | --- | --- |
| **货币金额 / 市值 / 资金流** | **人民币元（RMB Yuan，`Float64`）** | `daily.amount` / `fund_daily.amount` / `index_daily.amount`（千元 → `× 1_000`）；`daily_basic.total_mv/circ_mv`、`moneyflow.*`、`forecast.net_profit_*`、`pledge_stat`（万元 → `× 10_000`）；`income_vip`/`balancesheet_vip`/`cashflow_vip`/`express_vip`（已为元 → `× 1.0`） |
| **成交量 / 股本 / 基金份额** | **股（Shares）、份（Units）或 张（Bonds，`Float64` / `Int64`，统一复数 `*_shares`）** | `daily.vol` / `fund_daily.vol`（手 → `× 100` 股/份）；`cb_daily.vol`（手 → `× 10` 张，每张面值 100 元）；`daily_basic.total_share/float_share/free_share`、**`dividend.base_share`**、`fund_share.fd_share`（万股/万份 → **`× 10_000`**）；`share_float.float_share`、`stk_holdertrade.change_vol`（股 → `× 1.0`） |
| **比率 / 收益率 / 换手率 / 涨跌幅 / 质押率 / 利率** | **小数（Decimal Fraction，`Float64`，如 `5.2%` 存 `0.052`；强制使用 `*_rate` / `*_ratio` / `*_yield` / `*_weight` / `*_margin` 后缀，严禁把 `0..1` 小数列命名为 `*_pct` 或把价格列命名为 `cost_*pct`）** | Tushare 与 FRED 绝大多数百分比字段（`pct_chg`、`turnover_rate*`、`dv_ratio`、`winner_rate`、`pledge_ratio`、`p_change_min/max`、`roe`、`grossprofit_margin`、`cn_cpi`/`cn_m`、**FRED 全部 `unit == "%"` 序列如 `DGS10`/`UNRATE`/`SOFR`**、`cb_over_rate`/`bond_over_rate`、`repo_daily.weight_r`）均为百分点（`5.2`），入湖必须 **`× 0.01`**；仅在最终 UI 展示层按需格式化为 `%` |
| **证券身份与上游字段溯源** | **`instrument_id: Int64` + Arrow Field Metadata（`reference.instrument` 唯一主档）** | 所有摄取路径必须先经 `instrument_alias` 归一化老代码（含北交所 `43/83/87 → 920`）并解析 `reference.instrument` 分配的全局唯一 `instrument_id: Int64`；展示用 `ticker` / `name` 由应用与 DTO 边界经 `ReferenceStore` 内存 `O(1)` 快照拼装；湖内列名 100% 采用标准金融英文（零中文拼音、零上游错译），由声明式 `LakeFieldContract` 自动在 Parquet Arrow Field Metadata 写入 `{vendor_endpoint, vendor_field, vendor_scale, dimension}` 保留 100% 血缘 |
| **板块枚举（`board`）** | **`"main" \| "chinext" \| "star" \| "bse"`** | Tushare `stock_basic.market` 返回中文（`主板`/`中小板`/`创业板`/`科创板`/`CDR`/`北交所`），入湖必须转换为规范英文枚举（含 `300/301/302 → chinext`、`688/689 → star`、`.BJ → bse`） |

**解禁披露**　[`share_float` 来源定义](https://tushare.pro/document/2?doc_id=160)中 `float_share` 已是股，`float_ratio` 乘 0.01。解禁日与公告日两个入口共用字段契约。原字段缺失或空值保留未知，布尔值、无法解析的数值及非有限数拒收。按公告后的下一交易日生效，同一证券、解禁日、持有人和股份类型组成版本链。同一开盘日生效取最新公告，剔除已替代版本后再排撤销。摄取时按证券、公告日、解禁日、持有人和股份类型归组。来源没有独立批次号，同键有多行股数或占比为正时，保留该事件，股数和占比均置为未知。原授予量和当期解除量可能在同键下并列，量不同也无法证明可加。其他户单独保留。按证券和解禁日分别求和，股数或占比任一分量缺失时该项总数未知，合法零保留。大额提示只比较该日占比与 5%，持仓提醒独立。旧来源尺度未经核验时股数、估值及比例均不可用，增量混写受阻。

对另有来源冲突的证券日，分区回执的 SHA-256 同时覆盖 Parquet 页脚 `ditto.unlock_review`。原始披露数值留在物理分区用于查源。决策查询自复核材料可用且判定生效的业务钟起，量未决时扣留股数和比例，仅分母未决时扣留比例，事件保留。跨期窗口逐决策日生效。日汇总先用该钟可见且活跃的原始记录检查跨公告拆行、原始缺值和合计超限，再隐藏未决数值。日汇总用完整查询结果，含仅在查询时派生的冲突标记 `_unlock_day_disputed`，不可先裁列。例行补拉保留限制和待核水位，只有据实完整重建才可更换复核记录。见[存量核对与恢复](../../../docs/runbooks/share-unlock-recovery.md)。

---

## 2. Tushare Pro（15000 积分档）全接口选型、隐藏字段与代理防线规范

当前生产环境具备 **15000 积分档** 等效完整权限（官方直连 500 次/分；第三方代理 `t.xiaodefa.top` 并发线程硬上限 10 路，进程级 `_MAX_INFLIGHT_REQUESTS = 8`）。

### 2.1 全业务域接口选型总表（权威选用 vs 禁用/反模式替换）

> **核心选型铁律**：15000 积分档下，凡存在按日期（`trade_date`/`ann_date`）或按报告期（`period`）批量拉取全市场的 **`*_vip` 或全市场批量端点**，**严禁在波次或历史回补中按 `ts_code` 逐股循环调用单股端点**（5,400 次请求 vs 1～2 次请求，相差 2,500 倍）。

| 业务域 | 权威选用接口（15000 积分最佳实践） | 调用粒度与关键说明 | 严禁误用 / 已淘汰做法 |
| --- | --- | --- | --- |
| **日历与证券主档** | `trade_cal`、`stock_basic`（`L/D/P` 三态全拉）、`bse_mapping`、`namechange` | Wave 1 每日增量 upsert 主档与北交所映射；`monthly` 滚动刷新未来一年日历 | ❌ 只拉 `list_status="L"`（丢失退市股造成严重幸存者偏差） |
| **股票日线与伴随状态** | `daily` + `adj_factor` + `stk_limit`（`2007-01-04` 起）+ `suspend_d` + `stock_st`（`2016+`）+ `bak_basic`（`2016+` 批量备份）/ `namechange`（`<2016` PIT ST） | 按 `trade_date` 整日单页（页宽 `10000`）批量拉取并校验交易行覆盖率 $\ge 99\%$；清洗 `stk_limit >= 9999` 无涨跌幅哨兵 | ❌ `stock_st` 空返回或 `<2016` 时把 `is_st` 盲填 `False`；<br>❌ 直接调 `pro_bar` 动态前复权落盘 |
| **股票每日估值与股本** | `daily_basic`（页宽 `10000`） | 按 `trade_date` 单次拉全市场 PE/PB/PS/股息率/总市值/流通市值/自由流通股本/换手率 | ❌ 用当前静态 `stock_basic` 股本乘历史股价算历史市值 |
| **财务三表与指标** | **`income_vip`**、**`balancesheet_vip`**、**`cashflow_vip`**（页宽 `9000`）、**`fina_indicator_vip`**（页宽 `10000`） | 冷启动按 `period`（自动预拉 `start_year - 2` 起 8 个基期季度！）拉 `report_type="1"`（合并报表）、`"5"`（调整前原表）、`"4"`（调整表）；日增按 `ann_date` 窗口；月度按近 8 个 `period` 重拉 | ❌ 批量任务调非 VIP 的 `income`/`balancesheet`/`cashflow`/`fina_indicator`（`fina_indicator` 标准版单页仅 100 行！）；<br>❌ 按 `update_flag` 过滤删行（会误删季报） |
| **业绩预告/快报/审计/预约日** | **`forecast_vip`**、**`express_vip`**、**`fina_audit_vip`**（审计意见）、**`disclosure_date`**（预约与实际披露日） | `fina_audit_vip` 识别非标审计意见硬排雷；`disclosure_date` 捕捉财报推迟披露预警；注意 `forecast` 净利润单位为**万元**而 `express` 为**元** | ❌ 混淆 `forecast`（万元）与 `express`（元）量纲；<br>❌ 忽略同日修订 `update_flag` |
| **股票分红与公司行为** | `dividend`（支持按 `imp_ann_date` / `ann_date` / `ex_date` 批量查询）、`repurchase`、`share_float` | `dividend` 仅 `div_proc == "实施"`（或实施公告已可见）计入除权派息；`share_float` 按自然日/小窗口分片防 9000 行无 offset 硬顶 | ❌ 误以为存在 `dividend_vip`（官方无此端点）；<br>❌ 将 `repurchase` 预案拟回购上限与实际已回购金额混加 |
| **股东户数与增减持** | `stk_holdernumber`、`stk_holdertrade` | `stk_holdertrade` 必传 `begin_date,close_date,cur_stage`，6 列主键原样落盘，消费侧分离 `plan` / `plan_summary` / `actual` | ❌ 用 4 列窄主键去重或因同日“计划+进展”并存触发 L1 拒写 |
| **资金流、筹码与打板** | `moneyflow`、`cyq_perf`（`2018+` 可降级辅助）、`limit_list_d`（`2020+` 非 ST 触板明细）、`top_inst`、`moneyflow_ind_ths` | `eq.industry_net_amount` 统一按申万 PIT 成分股聚合 `moneyflow`；`limit_list_d` 不含 ST，涨跌停事实一律由 `eq_bar_daily`（`close`/`high`/`low`/`up_limit`/`down_limit`）向量化派生 | ❌ **严禁入湖 `stk_factor` / `stk_factor_pro` / `cyq_chips` / `stk_nineturn`**（前复权动态锚点未来函数 + 黑盒平滑初值 + 10× 存储膨胀）；<br>❌ **严禁恢复 `hk_hold` 日度因子**（2024-08 起北向日度个股持仓已永久停更） |
| **两融与股权质押** | `margin`（三市交易所总额汇总，3 行/日）、`margin_detail`（个股明细，页宽 `6000`）、`margin_secs`（盘前两融标的池 PIT）、`pledge_stat`（周频质押，页宽 `1000`） | 两融与 ETF 份额均为次日盘前 `08:30` 发布，`Wave 4` 重读近 3 个交易日并统一走 `PRE_OPEN(next_trading_day)` 可见 | ❌ 把 `pledge_stat` 周五截止日当作周五盘后立即可见 |
| **ETF 全生命周期** | `etf_basic`（`list_status=L/D/P`）+ `fund_basic(market="E")`（补退市日）+ `etf_index`（基准元数据）、`fund_daily`、`fund_adj`、**`etf_limit`**（`2019-06-26` 起，此前本地 `0.001` 元规则回填落库）、`etf_share_size` + `fund_nav`/`fund_share` 缺口回落、`fund_div` | 盘前 `Wave 4` 三日重读必须做**非空字段 coalesce 合并**（严禁单源抖动用 `NULL` 覆写已有净值/份额）；货基 ETF 单独处理百元报价 vs 1 元净值 | ❌ 尝试从 `stk_limit` 查 ETF（返回 0 行）；<br>❌ 仅靠中文名称关键字猜 ETF 类别而丢弃 `etf_basic.etf_type`/`index_code` |
| **指数、申万全层级与期指** | `index_daily`、`index_dailybasic`、`index_weight`、**`index_classify(src="SW2021", level="L1/L2/L3")`** + **`sw_daily`**（单次请求返回全部 `439` 条 L1+L2+L3 行情与 PE/PB，`2012-08-01` 起）、`index_member_all`（PIT 成分区间）、`index_global`（海外 21 指数，无 `HSCEI`）、`fut_daily` + `fut_mapping`（`mapping_ts_code`）+ `fut_basic` + `fut_holding` | 申万分层使用铁律：**L1（31）用于风险中性化与行业权重上限**；**L2（124）用于中观赛道轮动与行业 ETF 映射**；**L3（259）仅用于同行估值对标，禁用作回归哑变量** | ❌ 拿申万行业名直接字符串 join 同花顺 90 行业名；<br>❌ 期指主力合约到期当日 `days_to_expiry=0` 不做除零保护 |
| **可转债与逆回购（S4 扩展）** | `cb_basic`、`cb_daily`、`cb_call`、`cb_share`、`repo_daily`（`204001.SH` `GC001` & `131810.SZ` `R-001` `weight_r`） | 15000 积分实测全部直通；`cb_daily` 必须显式请求隐藏估值列 | ❌ `cb_daily` 传空 `fields=""`（会漏掉全部转股价值与溢价率列！） |
| **中国宏观与汇率商品** | `cn_schedule`（官方宏观发布日程）+ `cn_cpi`、`cn_ppi`、`cn_pmi`、`cn_m`（同取 `m1_yoy` 与 `m2_yoy`）、`sf_month`、`cn_gdp`、`shibor`、`shibor_lpr`、`fx_daily` | `cn_schedule` 优先决定月/季频真实 `available_date`；显式标注 `2025-01` 央行 `M1` 新统计口径断点；中债收益率走 `CnBondYieldProvider` 直连中债官网为主（`yc_cb` 需额外专项权限） | ❌ 在周六 `weekly` 波次写入 `obs_date=周六` 的中债伪顺延行 |
| **高阶另类研究源（按需选配）** | `report_rc`（卖方盈利预测一致预期）、`stk_surv`（机构调研纪要）、`block_trade`（大宗交易折溢价） | 15000 积分实测均可用；消费 `report_rc` 必须以 `report_date` 按滚动窗口即时聚合一致预期变化，严禁跨期前视 | — |

---

### 2.2 Tushare 必传“非默认隐藏字段（`默认显示=N`）”强制核对表

Tushare 多个核心接口在 `fields=""` 时**不会返回**关键主键或业务列，Adapter 请求时必须显式列入 `fields` 字符串：

| 接口名 | 必须显式写入 `fields` 的非默认关键列 | 漏传后果 |
| --- | --- | --- |
| **`stk_holdertrade`** | `begin_date,close_date,cur_stage` | 同一公告下计划与进展碰撞（2026 实测 91 行冲突触发 L1 拒写） |
| **`dividend`** | `imp_ann_date,base_date,base_share` | 丢失实施公告日（导致预案当实施前视泄露）与派息股本基数 |
| **`cb_daily`** | `bond_value,bond_over_rate,cb_value,cb_over_rate` | 实测默认只返回 OHLCV，100% 丢失纯债价值、转股价值与双低溢价率 |
| **`forecast_vip`** | `first_ann_date,last_parent_net,update_flag` | 丢失同日业绩预告更正标志与上年同期归母净利基数 |
| **`limit_list_d`** | `fd_amount,first_time,last_time,open_times,up_stat,limit_times` | 涨停封单额 100% 为空，无法刻画封板强度与炸板次数 |
| **`fina_indicator_vip`** | `q_dtprofit,dt_netprofit_yoy,q_netprofit_yoy,roe_waa,roic,fcff,profit_dedt` | 注：`q_dtprofit_yoy` 在上游恒为空列，单季扣非同比须由 `q_dtprofit` 跨年同季差分派生 |
| **`income_vip` / `balancesheet_vip` / `cashflow_vip`** | `f_ann_date,report_type,update_flag,comp_type,end_type` 及 `rd_exp`、`c_pay_acq_const_fiolta`、`free_cashflow` | 丢失真实首次披露锚点 `f_ann_date`、合并调整前/后口径及研发/Capex 因子列 |
| **`fund_div`** | `imp_anndate,base_date,div_proc,net_ex_date,base_unit,base_year` | 注意官方字段名为 `imp_anndate`（无下划线）与 `base_date`/`base_year` |

---

### 2.3 分页契约与第三方代理源（`t.xiaodefa.top`）四道生存防线

1. **精确页宽契约（禁止用单一默认 2000 冒充全接口上限）**：
   - 必须维护在 [pagination.py](../src/ditto_data/sources/tushare/transport/pagination.py)：全市场日频表（`daily_basic`/`adj_factor`/`stk_limit`/`moneyflow`/`cyq_perf`/`bak_basic`/`fina_indicator_vip`/`suspend_d`）页宽 `10000`；财务三表 VIP（`income_vip`/`balancesheet_vip`/`cashflow_vip`）硬顶 **`9000`**（设 10000 会把 9000 满页误判为短页取尽而静默截断！）；`pledge_stat` 与 `stock_st` 硬顶 **`1000`**；`margin_detail` `6000`；`etf_basic`/`fund_daily`/`etf_share_size` `5000`；`sw_daily`/`index_global` `4000`。
   - **禁止“二分保护嵌套自动翻页”**：已支持 `offset` 自动翻页的接口按年/月合理分块直调 `client.query`；仅对不支持 `offset` 或大区间易触发代理回显的接口（如 `share_float`）按小日期窗口分片 + 触顶二分。
2. **防“半边市场就绪（Half-Market Sync）”——分交易所覆盖率门禁**：
   - 盘后 `16:30–18:30` 上游常先出沪市（~2,300 行）后出深市（~2,900 行）。`eq_bar_daily`、`eq_valuation_daily`、`etf_bar_daily` 必须按 **`SSE` / `SZSE` / `BSE` 分交易所**核对在市主档覆盖率（各交易所均 $\ge 85\%$），任一交易所缺失即抛 `EmptySuspectError` 延后重试。
3. **防“代理静默吞列（Silent Column Omission）”**：
   - 第三方代理偶发不报错直接少返回请求列（如实测吞掉 `stk_holdertrade.cur_stage`）。`TushareClient` 解析响应时须比对 `requested_fields` 与返回 `data.fields`，缺失列立即记录 `UPSTREAM_FIELD_OMITTED` L3 质量异常，且下游分类器须具备确定性回退规则。
4. **防“上游静默改历史”与传输层 AIMD / 三态熔断（Phase G6 `local-222`）**：
   - `TushareClient` 内置 **AIMD 自适应并发控制器**（初始/上限 `<= 8`，遇 429/503/超时/断连或近 20 样本 P95 > 4.0s 立即乘性减半至最低 1 路，连续 30 次健康请求且不含队列等待的 P95 < 1.5s 线性 +1 恢复）与 **三态熔断器（`CLOSED → OPEN → HALF_OPEN`）**（60s 窗 `>=10` 样本瞬态失败率 `>=60%` 熔断 30s，单次触发 P0 告警 `ops_upstream_circuit_open`，401/403/权限不足/400 参数错不计入熔断且零重试）。
   - **分级指数退避（按 `criticality_tier`）**：`C0` 最多 5 次重试（`2/4/8/16/32s`）、`C1` 4 次、`C2` 3 次、`C3` 2 次；全链共享同一 `TushareClient` 连接池与实时遥测。
   - **显式 DAG 硬/软依赖拓扑 + `C0→C3` 优先级调度**：`DataLakeWaveScheduler` 先执行硬依赖（如 `corp_dividend_events → eq_bar_daily → eq_valuation_daily`）再解锁下游；上游当日失败时自动短路下游并记录 `blocked_by_upstream`，杜绝血缘倒挂。
   - **主从 99%/98% 伴随重合率门 + 跨年 `adj_factor` 连续性 + 历史封账防篡改熔断**：伴随表（`eq_valuation_daily` ≥99%、`eq_moneyflow_daily` ≥98%）与主表交易行重合率不达标即拒写；跨年分区写入检验末日/首日复权因子断崖；写入 `trade_date < max_existing_date - 7d` 且修改或删除 `>10` 行或 `>1%` 时触发 **`L1_HISTORICAL_TAMPER_SUSPECT`** 熔断拒写并触发 P0 告警 `ops_historical_tamper_blocked`（合法历史重刷须显式传 `--allow-historical-rewrite`）。
   - **冷启动礼让锁 `.bootstrap.lock` + 季度暂存 + 二轮自愈 + Web `/system` 统一**：CLI 与 Web `/system` 一键冷启动共享同一 `DataLakeBootstrap` 管线与 `runtime/.bootstrap.lock`（存在活跃非僵死冷启动时，嵌入式调度器自动推迟日波次并累加 `waves_deferred_by_bootstrap`，冷启动结束后立即补跑）；宽表按季度落暂存 Parquet 再原子合并，尾部自动对漏网年份执行二轮自愈补拉。
   - **多日休眠补跑（30–90 天）与亚秒级日历空洞巡检 / 自愈**：`WaveCatchupProbe` 支持跨 30–90 天休眠自动按交易日有序补跑；`DataLakeDoctor.calendar_hole_audit()`（16 年 34 表实机实测 `227.9ms`）按 `trading_calendar` 与 `available_from` 识别每表缺失交易日，配合 `ditto data heal-holes [--dry-run | --yes]` 及 `SystemOperatorActions.heal_holes` 精准补洞；Wave 3 尾声若发现 `C0/C1` 新空洞自动触发 P0 告警 `ops_calendar_hole_detected`。
   - **AST 单策略零连坐信号门与五维 SLO**：彻底删除正则前缀表，由唯一权威 `extract_strategy_ast_datasets(spec)`（`tokenize → ExpressionParser → analyze_expression + schema_dictionary`）解析每条 Active 策略真实引用的物理数据集；`evaluate_per_strategy_signal_gate` 按策略独立裁决（`emit` / `emit_degraded` / `held_pending_recovery` / `blocked_c0`），互不连坐、Wave 3 幂等补发且局部发包时隔离 `Paper` 跟跑并推迟未齐成员的联合组合轧差；全部 `C3` 表静默不推送；`/api/v1/system/data-health` 暴露单表 10 项五维 SLO 字段、`ingestion_telemetry` 与 `strategy_gate_decisions`。

---

## 3. FRED / ALFRED、中债与 `eltdx` 多源协同及双源核验边界

### 3.1 FRED / ALFRED 机构级规范
1. **全序列启用真实 `realtime_start`**：不仅月/季频修订序列（`GDP`/`CPI`/`PCE`/`PAYEMS`/`UNRATE`/`M2`/`INDPRO`/`RSAFS`），日频美债 H.15（`DGS*`/`DFF`/`SOFR`/`EFFR`，美东次日 16:15 发布 = 北京周三盘前才可见周一值）、周频美联储资产负债表 H.4.1（`WALCL`/`WTREGEN`，周四美东 16:30 发布 = 北京周五盘前可见）与周频汇率 H.10（周一发上周）也一律拉取真实 ALFRED `realtime_start`，严禁硬编码 `realtime_start = obs_date`。
2. **杜绝 `output_type=1` 窄窗伪版本与跨基期撕裂（Vintage Tear）**：
   - FRED 默认 `output_type=1` 在传入窄 `realtime_start` 时会将旧观测的 `realtime_start` 截断为请求起点，按主键 upsert 会制造大批伪版本；而 `output_type=2/3` 返回动态宽列名且无 `realtime_end`。
   - **标准同步协议**：对 `need_pit=True` 修订序列先查 `/fred/series/vintagedates?realtime_start=LAST_SYNC`；仅当存在新 vintage 时，以 `output_type=1` + `realtime_start='1776-07-04'` 拉取完整未截断历史并按 `indicator_code` 原子替换（一次覆盖跨 10～40 年重定基期）；对 `need_pit=False` 日/周频序列传 `realtime_start='1776-07-04'` + `observation_start = target_date - 60d`。
3. **单次 `QueryClock` 宇宙内变换铁律 & 全序列版本去重**：
   - 读侧对全部 FRED 序列（不论 `need_pit`）统一按 `(indicator_code, obs_date)` 取截止 `QueryClock` 最新可见 `realtime_start` 去重（消除 `NFCI` 与 IMF 商品 18× 重复行）；
   - 任何水平指数（`CPIAUCSL`/`PCEPI`/`M2SL`/`INDPRO`）的同比（YoY）/ 环比 / Z-Score 派生，**必须在同一 `QueryClock` 选出的同一 vintage 截面内完成**，严禁在跨日折叠后的对角线 PIT 序列上直接跨行算 `.pct_change(12)`。
4. **停更心跳与合规边界**：`system_data_health` 按频率监控 FRED 序列停更（日 >7d、周 >16d、月 >48d、季 >115d）；本地 Parquet 仅作个人单机研究缓存，严禁向第三方镜像或再分发。

### 3.2 双源核验（Dual-Source Verification）架构边界
- **核心原则**：**历史回测湖坚持单一权威源入湖**（避免多源微小复权基期差异在回测中制造伪信号）；第二数据源仅作**旁路异步稽核探针（Out-of-Band Reconciler）**，差异写入 `dq_anomaly`。
- **三层核验分工**：
  1. **`eltdx` 直连通信达 TCP 旁路双源核验与 `C0` 应急行情回退（零 Token 成本）**：① 周度对比 `eq_bar_daily.adj_factor`/`etf_bar_daily.adj_factor` 隐含除权跳变与 `corp_dividend_events`/`etf_dividend_events` 残差，利用 `eltdx` `xdxr` 全权息类别（1～14）精准捕获 Tushare 分红表不含的**股票配股、缩股与 ETF 份额拆分/合并折算**；② 周度抽样核对持仓/异动标的日线 `close`/`pre_close`/`volume` 与在市证券总只数；③ 当 Tushare 不可用且应急开关开启时，`fetch_c0_bars_eltdx_emergency`（及 `fuyao_fallback`）为 `C0` 三表（`eq_bar_daily`/`etf_bar_daily`/`idx_bar_daily`）提供自动降级接管，保留本地最新 `adj_factor` 并在水位与 `EodSignalPackage.data_provenance` 永久标注 `"eltdx_emergency"` / `"fuyao_fallback"` 血统。
  2. **内部数学/会计双轨核验（全量逐行、零外部爬虫依赖）**：① `stk_limit`/`etf_limit` 接口涨跌停价 vs 本地制度规则公式全量逐行互验；② 财报资产负债恒等式与单季累加勾稽核验。
  3. **不做双源核验的估算表**：`moneyflow` 分档资金流与 `cyq_perf` 筹码胜率属供应商私有模型估算，不做跨供应商比对，仅在 UI 数据可信度胶囊中如实标注“供应商估算层”。

---

## 4. 全数据集目录、`<domain>_<entity>_<grain>` 命名标准与主键/非空率契约

### 4.1 表命名规范（`<domain>_<singular_entity>_<topology>` 三段式单数标准）

为彻底消除早期 `smart_*` 营销词滥用、拼音缩写泄漏、跨时钟/跨品类混装以及 `_pit`/`_ttm` 后缀语义错位，数据湖按 [全栈命名、Schema、API 与深模块规范](../../../docs/architecture/naming-schema-and-api-standards.md) 与 Phase G5（`local-221`，PR #97/#98/#99/#101/#103）确立最终三段式单数命名与 4 类时间拓扑（已完整落地 `reference v3`、`lake_catalog v2`、`workstation v7` 共 64 张单数 `STRICT` 关系表、`AlignedLakeReader` / `RawLakeReader` 双协议、四类时间拓扑对齐代数、`64 KiB` Parquet Page Index + `statistics="full"`、34 张分品类正交表、8 项 `DataLakeDoctor` 门禁及本机 16 年存量零网络离线原子切库）：

- **`<domain>`（客观资产/业务域，禁止 `cross`/`mkt` 杂烩域）**：`eq`（A 股个股）、`etf`（场内基金）、`idx`（境内与全球指数及板块）、`fut`（境内与全球期货）、`cb`（可转债）、`rate`（中债/美债收益率与交易所逆回购）、`fx`（外汇与美元指数）、`commodity`（现货贵金属与大宗）、`crypto`（加密资产，`local-224`）、`fin`（财务报表与业绩）、`corp`（公司行为与股东事件）、`ref`（SCD2 状态与分类区间）、`macro`（主权宏观经济指标）。
- **`<singular_entity>`（ISO/IEC 11179-5 单数英文业务名词，严禁 `smart`/`alpha`/`hot`、供应商前缀 `ths`/`alfred` 或将单一证券代码写死在表名中）**。
- **`<topology>`（4 类正交物理时间拓扑，全面淘汰 `_pit` 与 `_ttm` 表后缀）**：`_daily` / `_weekly` / `_monthly`（单一发布时钟固定频率网格）、`_vintages`（多版本重述序列）、`_events`（离散公告事件）、`_intervals`（已知生效轴链式零重叠半开区间，未完结段以 `9999-12-31` 非空哨兵封口）。

### 4.2 全数据集清单（39 张分品类正交黄金表）

> **去冗余与单源契约**：39 表全部声明 `criticality_tier`、`authority_tier`、`hard_dependencies` / `soft_ordering_dependencies`、`companion_coverage_anchor` 与 `max_staleness`；全湖事实表零 `ticker`/`source` 列、零 `_pit`/`_ttm`/`cross` 表，展示用 `ticker`/`name` 统一由消费边界经 `ReferenceStore` 内存 `O(1)` 缓存拼装，涨跌停布尔与 ETF 折溢价/份额流在面板与查询层动态无前视派生。

| 规范 `dataset_key`（39 表） | 分区方式 | 自然主键（严禁含 `Float64` 列；括号注明可空主键列） | 归属波次 | 核心规范列非空率 SLA 下限 |
| --- | --- | --- | --- | --- |
| `eq_bar_daily` | 按年 `trade_date` | `(instrument_id, trade_date)` | `wave1` | 交易行 `close`/`adj_factor`/`up_limit`/`limit_source` $\ge 99.9\%$（`is_st` 迁入 `ref_security_status_intervals`，`is_limit_*` 向量化派生） |
| `eq_valuation_daily` | 按年 `trade_date` | `(instrument_id, trade_date)` | `wave1` | `total_market_cap`/`float_market_cap`/`free_float_turnover_rate` $\ge 99\%$ |
| `eq_moneyflow_daily` | 按年 `trade_date` | `(instrument_id, trade_date, source_caliber)` | `wave2` | 非停牌行 `net_amount`/`net_amount_rate` $\ge 99\%$ |
| `eq_chip_distribution_daily` | 按年 `trade_date` | `(instrument_id, trade_date)` | `wave2` | `winner_rate`/`chip_cost_p50`/`weighted_avg_cost` $\ge 99\%$（`2018-01-02` 起） |
| `eq_limit_hit_daily` | 按年 `trade_date` | `(instrument_id, trade_date, limit_type)` | `wave2` | `limit_type` 100%，涨停行 `seal_order_amount` $\ge 95\%$（`2020-01-02` 起，不含 ST） |
| `eq_dragon_tiger_seat_daily` | 按年 `trade_date` | `(instrument_id, trade_date, side, seat_name, reason)` | `wave2` | `side`/`seat_name` 100%，`net_buy_amount` $\ge 99\%$ |
| `eq_margin_daily` | 按年 `trade_date` | `(instrument_id, trade_date)` | `wave4` | 非空 `available_date` 100%，`margin_buy_balance`/`margin_buy_amount`/`short_sell_balance` $\ge 99\%$（`2010-03-31` 起） |
| `etf_bar_daily` | 按年 `trade_date` | `(instrument_id, trade_date)` | `wave1` | `wave1` 一次写完零回写；`close`/`adj_factor`/`up_limit`/`down_limit`/`limit_source` $\ge 99.5\%$ |
| `etf_nav_daily` | 按年 `trade_date` | `(instrument_id, trade_date)` | `wave3` / `wave4` | 非空 `available_date` 100%，`unit_nav`/`fund_shares` $\ge 95\%$（`share_available_date` 逐行 PIT 掩码） |
| `etf_dividend_events` | 单文件 | `(instrument_id, ann_date, [可空 ex_date, stage])` | `wave1` | 非空 `available_date`/`event_key`/`is_cancelled`/`superseded_date` 100%，实施行 `ex_date`/`cash_div_per_unit` $\ge 95\%$ |
| `idx_bar_daily` | 按年 `trade_date` | `(instrument_id, trade_date)` | `wave1` | 境内宽基 + `439` 条申万 `SW_L1`/`SW_L2`/`SW_L3`，`close` $\ge 99.9\%$ |
| `idx_global_bar_daily` | 按年 `trade_date` | `(instrument_id, trade_date)` | `wave4` | 非空 `available_date`（`strict > trade_date`）100%，Tushare 20 全球指数 + Yahoo 补齐 `NDX/SOX/VIX/STOXX50E` 及热备，`close` $\ge 99.5\%$ |
| `idx_valuation_daily` | 按年 `trade_date` | `(instrument_id, trade_date)` | `wave1` | 非空 `available_date` 100%，核心宽基与申万全层级 `pe`/`pb` $\ge 98\%$ |
| `idx_constituent_weight_monthly` | 按年 `obs_date` | `(index_instrument_id, instrument_id, obs_date)` | `monthly` | 非空 `available_date` 与 `weight` 100%，单期权重和 $\in [0.95, 1.05]$ |
| `idx_sector_moneyflow_daily` | 按年 `trade_date` | `(taxonomy, sector_code, trade_date)` | `wave2` | `taxonomy` 默认 `'ths'`，`net_amount`/`change_rate` $\ge 99\%$（`2024-09-10` 起） |
| `fut_cn_bar_daily` | 按年 `trade_date` | `(instrument_id, trade_date)` | `wave1` | 境内 10 连续主力期货（`IF/IH/IC/IM + AU/AG/CU/SC/RB/I`）真实未复权 OHLC + `settle`/`is_roll_day`，`close`/`settle` $\ge 99.5\%$ |
| `fut_global_bar_daily` | 按年 `trade_date` | `(instrument_id, trade_date)` | `wave4` | 非空 `available_date`（`strict > trade_date`）100%，全球 8 连续主力期货（`ES/NQ/YM/GC/SI/HG/CL/BZ`，Yahoo v8），`close` $\ge 99.5\%$ |
| `fut_index_basis_daily` | 单文件 | `(instrument_id, trade_date)` | `wave1` | 硬依赖 `idx_bar_daily` + `fut_cn_bar_daily` 零重拉派生；`IF/IC/IM/IH` `basis`/`days_to_expiry` 100%（`2010-04-16` 起） |
| `crypto_bar_daily` | 按年 `trade_date` | `(instrument_id, trade_date)` | `wave4` | 非空 `available_date`（`strict > trade_date`）100%，白名单 `BTCUSDT/ETHUSDT/SOLUSDT`（Binance Vision UTC 1d，7d 时效窗，`2017-08-17` 起），`close` 100% |
| `rate_cn_yield_daily` | 单文件 | `(instrument_id, trade_date)` | `wave1`，同日递补值在 `wave3` 复取 | 中债 `CN1Y/CN2Y/CN5Y/CN10Y/CN30Y` `yield_rate`（`0..1` 小数）100% |
| `rate_us_yield_daily` | 单文件 | `(instrument_id, trade_date)` | `wave4` | 非空 `available_date` 100%，美债 H.15 `US3M/US2Y/US5Y/US10Y/US30Y` `yield_rate`（`0..1` 小数）100% |
| `fx_bar_daily` | 按年 `trade_date` | `(instrument_id, trade_date)` | `wave4` | 非空 `available_date` 100%，`DXY` + 7 货币对（`TwelveData` 主源 → `Tushare fx_daily` 中间价 → `Yahoo v8` 禁 `CNH=X`），零周末杂波，`close` 100% |
| `commodity_spot_bar_daily` | 按年 `trade_date` | `(instrument_id, trade_date)` | `wave4` | 非空 `available_date` 100%，伦敦金银（`XAUUSD/XAGUSD`）+ 上金所 `sge_daily`（`Au99.99/Au(T+D)/Ag(T+D)`），零周末杂波，`close` 100% |
| `fin_statement_vintages` | 按年 `available_date` | `(instrument_id, period_end_date, available_date, statement_type, report_type)` | `wave2` + `monthly` | 非空 `available_date`（`strict > eff_ann_date`）100%，三表核心科目 $\ge 95\%$ |
| `fin_metric_vintages` | 单文件 | `(instrument_id, period_end_date, available_date)` | `wave2` + `monthly` | 非空 `available_date` 100%，满 4 季标的 `revenue_ttm`/`net_profit_ttm`/`roe_ttm` $\ge 90\%$ |
| `fin_earnings_events` | 单文件 | `(instrument_id, event_type, period_end_date, ann_date, update_flag)` | `wave2` | 非空 `available_date`/`event_key`/`event_stage`/`is_cancelled`/`superseded_date` 100%，业绩预告/快报/审计列 $\ge 90\%$ |
| `corp_dividend_events` | 单文件 | `(instrument_id, ann_date, [可空 imp_ann_date], ex_date, [可空 period_end_date, base_date, stage], terms_hash)` | `wave1` | 非空生命周期列 100%，实施行 `ex_date`/`imp_ann_date` 100%，`base_shares` 已乘 `10_000` |
| `corp_repurchase_events` | 单文件 | `(instrument_id, ann_date, stage, [可空 cutoff_date, expiration_date])` | `wave2` | 状态机切段非空 `event_key`/`is_cancelled`/`superseded_date` 与 `ann_date`/`stage` 100% |
| `corp_share_unlock_events` | 单文件 | `(instrument_id, ann_date, unlock_date, [可空 holder_name, share_type])` | `wave2` | 非空生命周期列与 `ann_date`/`unlock_date`/`unlock_shares` $\ge 99\%$ |
| `corp_insider_trade_events` | 单文件 | `(instrument_id, ann_date, holder_name, trade_direction, [可空 begin_date], close_date)` | `wave2` | 非空 `available_date`/`event_key`/`event_stage`/`is_cancelled`/`superseded_date` 及 PK 列 100% |
| `corp_holder_count_events` | 单文件 | `(instrument_id, record_date, ann_date)` | `weekly` | 非空生命周期列与 `ann_date`/`record_date`/`holder_count`(`Int64`) 100% |
| `corp_equity_pledge_weekly` | 按年 `trade_date` | `(instrument_id, trade_date)` | `weekly` | 非空 `available_date`（`+2` 交易日）100%，`pledge_ratio`（`0..1` 小数）$\ge 99\%$ |
| `ref_industry_intervals` | 单文件 | `(taxonomy, instrument_id, effective_from)` | `monthly` | `'sw_2014'`/`'sw_2021'`/`'sw_pit'` 同体系零重叠、非空 `9999-12-31` 哨兵与 `available_date` 100%，在市股覆盖 $\ge 98\%$ |
| `ref_security_status_intervals` | 单文件 | `(instrument_id, effective_from)` | `wave1` | 零重叠、非空 `9999-12-31` 哨兵与 `is_st`/`available_date` 100%（含 `historical_name` 曾用名与摘帽退出跃迁） |
| `ref_margin_eligibility_intervals` | 单文件 | `(instrument_id, effective_from)` | `wave4` | 零重叠、非空 `9999-12-31` 哨兵与 `is_margin_buy_eligible`/`available_date` 100%（含调出 `False` 退出跃迁） |
| `macro_us_indicator_vintages` | 单文件 | `(indicator_code, obs_date, available_date)` | `wave4` + `weekly` | 非空 `available_date`（`strict > max(obs_date, realtime_start)`）100%，`%` 序列已乘 `0.01` |
| `macro_cn_indicator_vintages` | 单文件 | `(indicator_code, obs_date, available_date)` | `wave3` + `weekly` | 非空 `available_date`/`obs_date`/`value`/`unit` 100%，无非交易日伪顺延 |
| `cb_bar_daily` | 按年 `trade_date` | `(instrument_id, trade_date)` | `wave1` | `C2` 权限可降级；显式请求隐藏估值列（`conversion_value`/`conversion_premium_rate`/`pure_bond_value`/`pure_bond_premium_rate` 乘 `0.01` 存 `0..1`）且 `cb_call` 严格按 `available_date <= trade_date` 因果投影 `active_call_waiver_until`/`call_status`，`close` $\ge 99\%$（`2018-01-02` 起） |
| `rate_exchange_repo_daily` | 按年 `trade_date` | `(instrument_id, trade_date)` | `wave1` | `C1`；上交所 `204001.SH`（`GC001`）+ 深交所 `131810.SZ`（`R-001`）`weighted_avg_rate`/`close_rate`（`0..1` 小数）$\ge 99\%$ |

---

## 5. PIT（Point-in-Time）时间语义铁律与双时相 `QueryClock` 矩阵

### 5.1 六条不可违背的 PIT 铁律

1. **业务时间唯一门控（[ADR 0020](../../../docs/adr/0020-point-in-time-by-business-time-only.md)）**：历史可见性**只由记录自身的业务时间（交易日、实际公告日、官方发布日、生效区间）与显式传入的 `QueryClock(as_of_date, phase)` 决定**；全序关系严格为 `PRE_OPEN(D) < POST_CLOSE(D) < PRE_OPEN(D+1)`。严禁使用 `date.today()` / `datetime.now()` 或本机抓取落盘时间戳门控回测可见性。
2. **“回测可见 = 实盘 `20:15` Wave 2 可得”对齐铁律与严格下一交易日原语**：
   - 实盘每晚 `20:15`（`Wave 2`）以 `QueryClock.post_close(D)` 生成供次日 `D+1` 开盘执行的信号包。
   - 任何在交易日 `D` 当晚 `20:15` **尚未完整稳定发布**的数据——包括**全部上市公司公告（无时分秒时间戳，晚间持续上传至午夜）、境内 ETF 当日 `unit_nav`（官方 `20:30` 后更新）、Tushare 盘后晚间自算 `index_dailybasic`、交易所两融明细与 ETF 份额（次晨 `08:30` 发布）**——其非空获知日统一通过 `ReferenceReaderPort.first_trading_day_strictly_after(day)`（底层 `bisect_right(open_days, day)`，严格满足返回日 `> day`，消除周五/周六落款漂移且日历缺覆盖时 fail-closed 抛 `LookupError`）折算，最早可见槽位一律定义为 **`PRE_OPEN(first_trading_day_strictly_after(B))`**，绝不允许在 `POST_CLOSE(B)` 提前暴露给回测！
   - 下游特征面板、回测引擎与宏观状态机已于 Phase G5（`G5B-1`）统一收敛至只读窄协议 **`AlignedLakeReader`**（`EvaluationSpine(frame, decision_phase)` + `QueryClock` 双时钟边界硬校验，由 `ty` 与 `test_aligned_lake_reader_boundary_unit.py` AST 架构测试双重守护），`RawLakeReader.query` 仅限 Doctor、审计与原始公告详情服务使用。
3. **“未知 ≠ 否（Unknown ≠ False）”三态铁律**：
   - 状态与排雷数据缺失（如某日 `stock_st` 空返回、或 `corp_insider_trade_events` 尚未初始化为 0 行）代表 **`Unknown`（必须回退历史 `namechange` PIT 或 fail-closed 报错/降级标注）**，严禁静默填充为 `False`（误判为“非 ST”或“无股东减持风险”）。
4. **半开区间语义 `[effective_from, effective_to)` 与 `9999-12-31` 非空哨兵**：
   - 行业归属（`ref_industry_intervals`）、证券状态（`ref_security_status_intervals`）、两融资格（`ref_margin_eligibility_intervals`）与代码别名（`instrument_alias`）统一采用左闭右开：`effective_from <= as_of_date and effective_to > as_of_date`；入湖已知生效轴投影 `effective_from = max(raw_effective_from, available_date)`、同组链式封口零重叠，未完结段统一使用非空 `date(9999, 12, 31)` 哨兵（由 `DataLakeDoctor` `intervals_invariants` 强制守护）。
5. **重述防回抹与禁删季报铁律**：
   - 财报优先以首次实际公告日 `first_ann_date`（为空回落 `ann_date`）锚定业务时间；后续重述行若部分非核心科目为空，按字段 `coalesce(new_val, prev_non_null)` 防止抹除已知历史事实；`update_flag` 仅用于同披露日版本排序，**严禁按 `update_flag` 过滤删行**。
6. **滚动窗口零双重偏移 & 未来哨兵必测（`@pytest.mark.pit`）**：
   - 所有时序算子（`ts_mean`、`ts_std`、`ts_pct_change`）在已由 `LakeQueryService` 按 `QueryClock` 截断的帧上对称计算 `[T - W + 1, T]`（`PRE_OPEN(D)` 已自动排除 `D` 日行情，自然消费 `[D - W, D - 1]`，严禁暗中二次 `.shift(1)`）；
   - 任何涉及查询、关联、窗口或新表的改动，必须附带 `@pytest.mark.pit` **未来哨兵测试**（注入晚于 `clock` 的极端哨兵行验证结果零变化，推进一格 `clock` 验证立即生效，并校验 `visible(PRE_OPEN(D)) <= visible(POST_CLOSE(D)) <= visible(PRE_OPEN(D+1))` 单调性）。

### 5.2 全数据集 `QueryClock` 精确可见性槽位矩阵

| 数据类别与代表表/列 | 业务时间锚点列 $B$ | 最早可见 `QueryClock` 槽位 | 时间语义依据 |
| --- | --- | --- | --- |
| **A 股/ETF/可转债/境内宽基与申万指数收盘行情、复权、涨跌停、估值、分档资金流、筹码、龙虎榜、触板榜、期指基差、中债与交易所逆回购日频曲线** | `trade_date = D`（注：`cb_bar_daily` 伴随 `cb_call` 公告按 `available_date = next_cn_trading_day(ann_date) <= trade_date` 因果投影） | **`POST_CLOSE(D)`** | `15:00` 收盘确定，`Wave 1 (17:30)` / `Wave 2 (20:15)` 实盘已齐备；转债不强赎公告杜绝回填至公告日前历史行 |
| **上市公司财务三表、财务指标、TTM（`fin_*`）** | `eff_ann = coalesce(f_ann_date, ann_date) = A` | **`PRE_OPEN(next_cn_trading_day(A))`** | 对齐 [ADR 0020](../../../docs/adr/0020-point-in-time-by-business-time-only.md)“自公告日次日起可用”，消除 `20:15` 后晚间公告前视 |
| **全部公司行为与披露事件（业绩预告/快报/审计、分红 `imp_ann_date`/`ann_date`、回购、解禁、股东户数、股东增减持）** | `ann_date`（分红实施取 `imp_ann_date`）`= A` | **`PRE_OPEN(next_cn_trading_day(A))`** | 无盘中精确时间戳，经 `Wave 3 (22:15)` / `Wave 4 (08:45)` 收敛后于次一交易日盘前 100% 对齐 |
| **境内 ETF 净值（`etf_nav_daily.unit_nav`/`accum_nav`）及大盘指数估值（`idx_valuation_daily`）** | `available_date` / `trade_date = D` | **`PRE_OPEN(next_cn_trading_day(D))`** | 官方 `fund_nav` `20:30+` 更新晚于 `20:15` Wave 2，`Wave 3/4` 入湖后次晨盘前稳定可得；折溢价在查询/面板层按 `QueryClock` 无前视动态派生 |
| **跨境 QDII / 港股通 ETF 净值（`etf_nav_daily`）** | `B = max(fund_nav.ann_date, offset_trading_days(nav_as_of_date, nav_lag_days))` | **`PRE_OPEN(next_cn_trading_day(B))`**（注：若有明确公告日 `ann_date` 则 `PRE_OPEN(next_cn_trading_day(ann_date))`） | 杜绝日历天 `+2d` 落周末提前泄露；滞后折溢价仅消费截至当日已知的历史净值 |
| **融资融券明细/标的池（`eq_margin_daily` / `ref_margin_eligibility_intervals`）、ETF 份额（`etf_nav_daily.fund_shares`）、中登周度股权质押（`corp_equity_pledge_weekly`）** | `trade_date` / `share_available_date` | **`PRE_OPEN(next_cn_trading_day(D))`**（质押 `+2` 交易日） | 交易所次一交易日 `08:30` 发布，中登质押周末/周一发布 |
| **指数成分权重（`idx_constituent_weight_monthly`）** | `obs_date = D` | **`PRE_OPEN(next_cn_trading_day(D))`** | 月末收盘后编制发布，次一交易日盘前生效并向后前推 |
| **海外指数（`idx_global_bar_daily`）、外汇贵金属（`fx_bar_daily` / `commodity_spot_bar_daily`）、美债收益率（`rate_us_yield_daily`）与美国 FRED 修订序列（`macro_us_indicator_vintages`）** | `max(obs_date/trade_date, realtime_start) = R` | **`PRE_OPEN(first_cn_trading_day > R)`** | 欧美收盘及 H.15/H.4.1 发布均在北京时间次日凌晨，于紧随其后的首个中国交易日盘前 `08:45` Wave 4 可见 |
| **中国月/季频宏观指标（`macro_cn_indicator_vintages`）** | 优先 `cn_schedule.publish_date = P`（无则 `period_end_date + 经验滞后`） | **`PRE_OPEN(next_cn_trading_day(P))`** | 优先绑定官方宏观发布日程，消除春节月固定滞后偏差 |

---

## 6. 历史数据拉取完整时间范围规范（`2010` 物理起点 + 双窗口回测准则）

### 6.1 为什么不建议仅从 `2014` 起拉底层数据？

若底层行情与财报从 `2014-01-01` 才存第 1 行，则 **8 季度（2 年）财务稳定性、252–504 日波动率/协方差半衰期、以及 3～5 年滚动沪深 300 ERP / 申万行业估值分位数** 将耗尽 `2014–2016` 作为热身期（Warm-up），导致有效样本被迫从 `2016H2–2017` 才开始，**直接丢失 `2014.11–12` 大小盘极端劈叉与 `2015.06–2016.01` 杠杆疯牛崩盘/千股停牌/熔断这一 A 股最重要的尾部压力测试周期**。

反之，`2007` 年以前处于股权分置改革前与旧企业会计准则时代（且无 `stk_limit`），历史数据与现代市场不可通约。

### 6.2 权威物理拉取起点与分层 `available_from` 标准

**推荐全量冷启动物理起点：`--start-year 2010`（其中财报底层自动预拉 `2008–2009` 八个基期季度）**。

- **成本极低**：2010–2013 年在市股票仅 1,700～2,460 只，多拉这 4 年（含 `2008–2009` 财报热身）总磁盘增量仅约 **200 MB Parquet**，15000 积分下仅多耗时约 20 分钟；
- **收益极大**：使 `2012-08`（申万全层级行业指数起点）与 `2014-01`（主回测起点）首日即具备 **100% 满血的 3～4 年宏观/估值分位与 8Q 财报热身窗口**。

各表按真实制度/接口诞生起点自动截断（`LakeDatasetSpec.available_from`），严禁对诞生前年份发起无效空请求：

| 时间梯队 | 物理起始日 | 涵盖数据集与制度里程碑 |
| --- | --- | --- |
| **T0 · 财报热身基期** | **`2008-01-01`** | `fin_statement_vintages`、`fin_metric_vintages`（含 `fina_indicator_vip`，新会计准则已实施，为 `2010+` 提供完整 8Q 与 TTM 基期） |
| **T1 · 现代 A 股量化基准起点** | **`2010-01-01`** | `eq_bar_daily`（`stk_limit` 已完备）、`eq_valuation_daily`、`eq_moneyflow_daily`（`2010-01-04` 起）、`etf_bar_daily`、`etf_nav_daily`、`idx_bar_daily`、`idx_global_bar_daily`、`idx_valuation_daily`、`idx_constituent_weight_monthly`、`corp_dividend_events`、`etf_dividend_events`、`ref_industry_intervals`、`ref_security_status_intervals`、`fin_earnings_events`、`corp_share_unlock_events`、`corp_repurchase_events`、`corp_holder_count_events`、`corp_insider_trade_events`、`corp_equity_pledge_weekly`、`rate_cn_yield_daily`、`rate_us_yield_daily`、`rate_exchange_repo_daily`、`fx_bar_daily`、`commodity_spot_bar_daily`、`macro_us_indicator_vintages`、`macro_cn_indicator_vintages` |
| **T2 · 两融与股指期货元年** | **`2010-03-31` / `2010-04-16`** | `eq_margin_daily`、`ref_margin_eligibility_intervals`（两融 `2010-03-31` 起）、`fut_index_basis_daily`（`IF` 上市 `2010-04-16` 起） |
| **T3 · 申万一/二/三级行业全量起点** | **`2012-08-01`** | `sw_daily`（`SW2021` L1/L2/L3 共 `439` 条行业指数行情与 PE/PB 统一自 `2012-08-01` 起） |
| **T4 · 现代特色微观数据集起点** | **`2018` / `2019` / `2020` / `2024`** | `eq_chip_distribution_daily`（`2018-01-02`）、`cb_bar_daily`（`2018-01-02`）、`etf_limit` 接口（`2019-06-26`）、`eq_limit_hit_daily`（`2020-01-02`）、`idx_sector_moneyflow_daily`（`2024-09-10`） |

### 6.3 策略研究与参数校准“双窗口准则”

1. **现代注册制主校准窗（`2019-07-22` / `2020-08-24` ～ 至今）**：涵盖科创板开板、创业板 20% 涨跌幅、全面注册制、北交所、`etf_limit` 精确限价与现代量化微观结构，作为**因子配权、换手惩罚与交易执行模型的主拟合/定参窗口**。
2. **全周期跨牛熊压力检验窗（`2013-01-01` / `2014-01-01` ～ 至今，依托 `2010–2013` 满血热身）**：作为基本面、红利价值、多资产风险平价与宏观状态机策略的**样本外极端环境生存门禁**（必测 2014.12 风格暴动、2015 千股停牌、2018 贸易摩擦单边熊、2024.01 微盘流动性冲击四段压力期）。
3. **分阶段回补执行纪律**：完成架构/数据修复后，先执行 **`2014–2015` 两年压力试回补**（验证 `<2016` `namechange` ST 回退与 2015 停牌潮），验收全绿后再一次性拉通 **`2010–2025`（含 `2008–2009` 财报热身）** 全史数据湖。

---

## 7. 新增/变更数据集准入清单

任何新增或修改数据湖表必须逐项通过以下 6 道关卡方可合入：
1. **命名与量纲**：符合 `<domain>_<entity>_<grain>` 三段式命名，金额统一为元、股数统一为股/份、比率统一为小数，证券代码经 `instrument_alias` 映射至稳定 `instrument_id`。
2. **接口与分页**：优先选用 15000 积分批量/`*_vip` 接口，核实并显式写入全部非默认隐藏列，在 `pagination.py` 登记实测精确页宽（严禁二分嵌套自动翻页）。
3. **主键与可空性**：定义真实业务自然主键（复合主键中合法可空列须在 `schemas.validate_and_align_frame` 显式豁免并用 `nulls_equal=True` 做增量 anti-join），严禁用无序 `.unique()` 静默删合法业务明细。
4. **PIT 槽位与三态防呆**：在 `LakeQueryService` 绑定满足“回测可见 = 实盘可得”的 `QueryClock` 规则，遵守“未知 ≠ 否”，附带 `@pytest.mark.pit` 未来哨兵测试（`task pit` 全绿）。
5. **质量门、重要度与 AST 依赖映射**：在 `LakeDatasetSpec` 声明 `criticality_tier`（`C0–C3`）、`authority_tier`、`hard_dependencies` / `soft_ordering_dependencies` 与 `max_staleness`；配置 L1（主键/类型/伴随重合率/历史防篡改拒写）、L2（复权跳变等行级隔离）、L3（分交易所覆盖率、核心列最低非空率、请求列吞列告警）规则，并在 `schema_dictionary.py` / `strategy_dependencies.py` 登记规范 DSL 字段映射。
6. **波次、冷启动与空洞自愈闭环**：注册进 `LAKE_DATASET_SPECS`（含 `available_from`、`wave`、`require_non_empty_on_open_day`）与 `DEFAULT_DESCRIPTOR_REGISTRY`（`DatasetIngestionDescriptor`），通过 `ditto data doctor`（含 `calendar_hole_audit`）校验。
