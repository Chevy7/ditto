# local-214 · Batch B（P1）：ETF / 事件表 / 期指基差官方字段对齐、公共底座 fail-closed 与波次补跑/并发写锁加固

- 本地 ID：`local-214`
- 状态：进行中（T2.1–T2.4 代码、DQ YAML 与测试已实现待合入，待合并发布后执行本机 2026 事件表/`etf_daily`/`index_futures_basis` 重刷与 26 表 SLA 复验）
- 标签：`ready-for-agent`
- 负责人：未认领
- 父票：[local-212](local-212.md)
- 权威规范：[数据平台权威手册 v3.1](../../../packages/data/docs/data-manual.md) · [全栈命名、Schema、API 与深模块规范](../../architecture/naming-schema-and-api-standards.md)
- 证据归档：[2026-12-19 全 26 表实盘核验与交叉复核证据](../../evidence/2026-12-19-lake-v2-26-table-audit/README.md)
- 关联：[ADR 0021](../../adr/0021-lean-two-tier-data-lake-and-quant-platform-simplification.md) · [ADR 0024](../../adr/0024-five-domain-storage-layout-three-sqlite-and-metadata-retirement.md) · `local-206`（并入 B3） · `local-207` · `local-209` · `local-213`（上游，已核销） · [local-215](local-215.md)（下游）
- Blocked by：无（前置 Batch A `local-213` 已于 2026-12-19 完成 T1.1–T1.11 验收并核销）
- 创建：2026-12-19 · 更新：2026-12-19
- GitHub 同步：无

## 目标与范围

校准 `etf_daily` / `etf_dividend` / 全部公司事件表 / 股指期货基差的 Tushare 官方真实字段与分页上限陷阱，将日频采集底座全面升级为 fail-closed（含沪/深/北分交易所覆盖率门禁、第三方代理静默吞列检测、瞬时限流退避重试、国债 5 日顺延熔断、18 路全量股票别名归一化与跨进程分区写锁互斥），并补齐 `weekly`（周六 `07:00` BJT）/ `monthly` 睡眠唤醒补跑与 `wave2` 失败日表选择性补拉。

---

## 详细技术设计规格

### D1 · `etf_daily` Wave 4 列级非空 `coalesce` 算法、QDII 交易日可见性与三表主档融合

1. **Wave 4 三交易日重读列级非空 `coalesce` 合并（防单接口抖动抹空历史）**：
   - 当 `Wave 3` / `Wave 4` 重刷最近 3 个交易日 `[D-2, D-1, D]` 的 `etf_daily` 时，禁止用新拉取帧直接整行 `upsert` 覆盖既有年分区行。
   - **合并协议**：先从当年 `{year}.parquet` 读取重叠日期旧行 `old_df`，以 `(instrument_id, trade_date)` 外连接新帧 `new_df`：
     - 行情与涨跌停主列（`open,high,low,close,pre_close,volume,amount,up_limit,down_limit,limit_rule,limit_source`）：`pl.coalesce(new_col, old_col)`；
     - 异步晚到辅助列（`fund_adj,unit_nav,accum_nav,nav_as_of_date,nav_available_date,fund_share,share_as_of_date`）：**严格执行 `pl.coalesce(new_col, old_col)`**，若某次盘前 `etf_share_size` 或 `fund_nav` 临时空返回，前序波次已落盘的非空净值/份额 100% 保留；
     - `fund_adj` 接口异常直接改为 **fail-closed 抛错**（不再吞错写 `NULL`）；
     - 合并完成后统一重算派生列：`nav_premium_rate`、`lagged_premium_rate`、`share_change_1d`（`_load_prior_etf_shares` 严格校验前一有值日必须等于 `trading_calendar.prev_open_date`，跨缺口日置 `None`）与 `est_net_flow_cny = share_change_1d * unit_nav`；
     - 将 `quarantine_adj_factor_jumps` 收敛至 `LakeDQGateService` 单一入口执行，消除 fetcher 与 DQ gate 双重重复扫描。
2. **跨境 QDII / 港股通 ETF `nav_available_date` 精确业务时间**：
   - 保留 `fund_nav.ann_date`（官方净值披露日）；
   - `nav_available_anchor = max(fund_nav.ann_date, trading_calendar.offset_trading_days(nav_as_of_date, nav_lag_days))`（当走无 `ann_date` 的 `etf_share_size` 快捷路径时，一律使用**交易日历偏移** `offset_trading_days(..., lag)` 而非日历天 `timedelta(days=2)`，彻底杜绝周五净值加 2 日历天落周日、周一提前 1 交易日泄露）；
   - 配合 Batch A 的 `PRE_OPEN(next_trading_day)` 铁律，读侧对 `lagged_premium_rate` 同步校验所引用的历史净值在当前 `QueryClock` 下已过可见槽位。
3. **ETF 主档三表联合校准（`etf_basic` + `fund_basic` + `etf_index`）**：
   - Tushare 官方 `etf_basic` 状态参数为 `list_status="L"/"D"/"P"` 且**不含 `delist_date` 列**；必须同时拉取 `fund_basic(market="E", status="D")` 按 `ts_code` 左连接补齐已退市 ETF 的真实 `delist_date` 写入 `reference.sqlite` `instrument_master`；
   - 将 `etf_basic.etf_type`（如 `"QDII"`）与 `etf_basic.index_code`（关联 15000 积分直通的 **`etf_index`** 获取基准发布方与指数类别）透传给 `classify_etf_rules`，使跨境 QDII `T+0` 交收、港股通、货基、债基与 20% 双创宽基 ETF 分类基于官方结构化元数据而非纯中文简称猜测；
   - `fund_nav` 按代码缺口回落路径补齐 `accum_nav,update_flag` 字段。

### D2 · 公共采集底座四道防线、睡眠唤醒补跑（含 `weekly`/`monthly`）与跨进程分区写锁

1. **防线 1 — 默认 `fail_closed=True` 与单交易日完整性断言**：
   - `_collect_daily_parts` 签名默认参数改为 `fail_closed: bool = True`；仅当 `spec.auxiliary_permission_degradable == True` **且**捕获到明确的 `SourcePermissionError`（积分/专项权限不足，如未开通的特殊子接口）时才允许记录 L3 降级跳过，一切网络超时、HTTP 5xx、JSON 解析错误或分页截断一律向上抛错阻断 watermark 推进，并接入 `assert_single_trade_date` 防止上游回显错日脏行。
2. **防线 2 — 沪/深/北（`SSE`/`SZSE`/`BSE`）分交易所覆盖率门禁（防半边市场入湖）**：
   - 对 `equity_daily`、`equity_daily_basic`、`etf_daily`，按当日 `instrument_master` 中 `list_date <= trade_date and (delist_date is null or delist_date > trade_date)` 的在市证券分交易所统计：
     $$\text{coverage}_{e} = \frac{|\text{returned\_codes}_e|}{|\text{active\_master\_codes}_e|}, \quad e \in \{\text{SSE}, \text{SZSE}, \text{BSE}\}$$
   - 当某交易所当日在市数 $\ge 30$（兼容 `2021-11-15` 北交所开市前老精选层过渡期）且 $\text{coverage}_e < 0.85$ 时，直接判定 `EmptySuspectError(f"Half-market sync detected on {e}: {coverage_e:.1%}")`，拒绝覆盖旧分区并留待退避重试。
3. **防线 3 — 代理静默吞列检测与瞬时限流共享退避**：
   - `TushareClient._query` 解析请求参数 `fields`（逗号分隔集合 $F_{\text{req}}$）与响应 `data["fields"]`（集合 $F_{\text{resp}}$）：若 $F_{\text{req}} \neq \emptyset$ 且 $F_{\text{req}} - F_{\text{resp}} \neq \emptyset$，记录结构化日志并向当前摄取上下文登记 `UPSTREAM_FIELD_OMITTED` L3 异常；
   - `TushareClient` 重试装饰器捕获瞬时 `SourceRateLimitError`（识别分钟频次或代理并发上限文案，排除本地日总配额耗尽硬阻断），按 `(5s, 15s, 30s)` 带抖动退避重试；`query_each` 多通道强制共享同一个进程级 `TushareRateLimiter` 实例。
4. **防线 4 — 全量 18 路股票别名归一化、国债 5 日顺延熔断与 `margin_secs` 盘前标的池**：
   - 将 `_normalize_ts_codes_with_aliases` 封装为公共入湖前置管道 `resolve_equity_instrument_ids(frame, alias_map, master_map, dataset_key)`：统一完成老代码（含北交所 `43/83/87 -> 920`）映射、`instrument_id` 绑定，并将未映射代码汇总写入 `dq_anomalies`（`UNMAPPED_TS_CODE_DROPPED`），全覆盖其余 17 个股票摄取入口；
   - `_fetch_cn_macro_day` 从 `prior_frame` 计算 `CN_BOND_YIELD_10Y` 尾部连续 `is_carried_forward == True` 的交易日计数 `consecutive_carry_days` 传入 `CnBondYieldProvider`，真正激活 `> 5` 交易日 fail-closed 熔断；
   - 盘前 Wave 4 增补 **`margin_secs(trade_date)`**（沪深北当日两融标的池 PIT 名单），消除用静态主档判断历史可融资融券资格的前视偏差。
5. **睡眠唤醒全周期补跑（`WaveCatchupProbe`）、选择性重试与跨进程分区写锁**：
   - **`WaveCatchupProbe` 扩展 `weekly` 与 `monthly`**：
     - `WAVE_DEFINITIONS["weekly"]` 调整为 **`Sat 07:00` BJT**（`cron="0 7 * * 6"`），数据集扩充为 `("smart_holder_number", "smart_pledge_margin", "macro_cn_macro", "macro_us_fred", "macro_fx_commodity", "index_daily")`，确保完整覆盖美股周五收盘（夏令时周六 `04:00` / 冬令时 `05:00` BJT）；若笔记本周末合盖休眠至周日/周一唤醒，探针检测到最近一个周六 `07:00` 锚点后无成功 `weekly` 运行即自动补跑；
     - `monthly`（每月首个周六 `04:00` BJT）同理检查当月首周六锚点后是否有成功 `monthly` 运行，漏跑即在唤醒 tick 自动补齐；
   - **`wave2` 选择性补拉与退避扩窗**：`wave2` 设置 `retries_failed_daily=True`，调度器自动重试退避序列由 `(2m, 5m)` 扩为 **`(5m, 15m, 30m)`**（跨过代理晚间 15–25 分钟临时抽风窗）；重试与跨波次补拉仅过滤执行 `watermark < target_business_date` 的未就绪表（绝不重拉当日已 `succeeded` 的大表），且解除 `wave1` 非核心单表失败对睡眠唤醒后 `wave2` 的阻塞；
   - **跨进程分区写协调锁**：在 `${DITTO_STATE_ROOT}/runtime/locks/` 下引入基于 `fcntl.flock` 的跨进程文件锁 `lake_write_{dataset_key}_{partition_key}.lock`（波次默认等待超时 `30s`，CLI `bootstrap`/回补等待超时 `300s`），彻底杜绝人工 CLI 历史回补与后台 LaunchAgent `wave1` 同时改写同一个 `{year}.parquet` 造成覆盖丢失；
   - **跨表安全水位与目录校验和自愈**：`StateControlStore.get_aligned_business_date(dataset_keys)` 返回一组依赖表的 `min(latest_business_date)`；`DataLakeDoctorV2` 新增 `--reconcile-catalog`，扫描物理 Parquet Footer 与 SHA-256 自动修复断电造成的 `lake_catalog.sqlite` 代际/水位漂移；
   - **Wave 2 策略回撤行情查询异常禁止静默吞错（并入 `local-206` B3）**：`wave2_signal_automation.py` 的 `_load_daily_closes_by_date` 禁止将 `lake_query.query` 抛出的读取/缺表/损坏异常仅打 `DEBUG` 日志吞掉并退回按成本估值（导致 `_compute_strategy_drawdown` 静默返回 `0.0` 使策略回撤熔断器失明）——非空持仓所需的数据集查询异常必须向上抛错 fail-closed（或显式标记回撤估值不可用并触发结构化告警，绝不向熔断器喂入伪 `0.0` 回撤）；
   - **清除 `ref_dividend` 浮点复合主键隐患 + 全量重写失效 v1 DQ YAML 规则**：
     - 将 `ref_dividend` 自然主键中的 3 个 `Float64` 列（`cash_div_tax`、`stk_div`、`base_share`）移出主键，替换为基于定点十进制规范化字符串计算的确定性 `terms_hash: pl.String`（消除 IEEE-754 浮点尾差导致的增量 anti-join 漏判或重复行）；
     - 全面重写 `config/default/dq_rules/*.yml` 中仍指向已退役 v1 列名的失效规则（如 `valuation_metrics.yml` 的 `pe_ratio/market_cap` → 真实 Lake v2 列名，`dividend.yml` 的 `dividend_per_share` → `cash_div_tax`，修正 `lake_dq_gate.py` 龙虎榜机构明细绑定至 `top_inst.yml`），并新增 CI 硬测试断言 **`LAKE_DQ_RULE_FILES` 中引用的每一列 100% 存在于 `LAKE_SCHEMAS[dataset_key]`**（且 `BusinessChecker` 遇到未知列名直接 fail-closed 报错而非静默跳过）。

### D3 · 事件表与 `index_futures_basis` 官方字段、主键与触顶分片规格

| 目标表 | Tushare 官方真实字段校准与新增列 | 更新后自然主键 / 去重策略 | 关键边界与消费规则 |
| --- | --- | --- | --- |
| **`etf_dividend`** (`fund_div`) | 显式请求 `ts_code,ann_date,imp_anndate,base_date,div_proc, record_date,ex_date,pay_date,earpay_date,net_ex_date, div_cash,base_unit,ear_distr,ear_amount,account_date,base_year`（修正官方不存在的 `ex_base`/`baseline_year`） | `("instrument_id", "ann_date", "ex_date", "div_proc")`（允许 `ex_date` 在预案行可空） | 回测派息与除权核验严格限定 `div_proc == "实施"`；按在市/退市 ETF 分批或 `90d` 滚动窗消除实施晚于预案 `>14d` 漏拉 |
| **`smart_holder_number`** (`stk_holdernumber`) | `ts_code,ann_date,end_date,holder_num` | `("instrument_id", "end_date", "ann_date")` | 过滤空 `ann_date`/`end_date`；按主键确定性去重抵御代理同页重复；回看窗取 `max(14d, today - last_watermark + 7d)` |
| **`smart_repurchase`** (`repurchase`) | 补取 `high_limit,low_limit,end_date,exp_date` | `("instrument_id", "ann_date", "proc", "end_date", "exp_date")`（`end_date`/`exp_date` 可空豁免） | 隔离 `ann_date > fetch_date` 的上游错填未来行（记 L2/L3 异常）；消费侧区分 `预案/股东大会通过`（拟回购上限）与 `实施/完成`（实际累计回购，取同轮最新截止日防月度重复相加） |
| **`smart_limit_list`** (`limit_list_d`) | 补取 `fd_amount,first_time,last_time,open_times,up_stat,limit_times,turnover_ratio`（金额转元、比率转小数） | `("instrument_id", "trade_date", "limit_type")` | `limit` 为空或未知时严禁伪造为 `"U"`（丢弃并记异常）；明确文档与代码注释：该表不含 ST，涨跌停事实仅认 `equity_daily.is_limit_*` |
| **`smart_pledge_margin`** (`pledge_stat`) | 校验 `record_type == "pledge"` 分支 | `("instrument_id", "trade_date", "record_type")` | `LakeQueryService` 确认 `pledge` 行严格走 `PRE_OPEN(next_trading_day(trade_date))`，消除周五盘后前视 |
| **`ref_industry_member`** (`index_member_all`) | 保留完整 `l1_code,l1_name,l2_code,l2_name,l3_code,l3_name,in_date,out_date,is_new` | `("instrument_id", "l3_code", "effective_from")` | 移除冗余手写 while 翻页改用 `client.query`；去重前按 `effective_to.is_null()` 降序排列确保在任记录优先；修正 `out_date` 半开转换无缝衔接 |
| **`smart_share_float`** (`share_float`) | `ts_code,ann_date,float_date,float_share,float_ratio,holder_name,share_type`（`float_share * 10_000`，`float_ratio * 0.01`） | `("instrument_id", "ann_date", "float_date", "holder_name", "share_type")`（同键拆单聚合求和 `float_share`/`float_ratio`） | 冷启动追加 `[today + 1d, today + 365d]` 未来解禁日查询并过滤 `ann_date <= today`；针对无 `offset` 约 9000 行硬顶，单窗返回 `>= 5500` 行时自动递归二分日期区间直至单日（单日仍 `>= 8800` 行触发告警）；消费侧按 `(instrument_id, float_date)` 聚合总解禁规模 |
| **`index_futures_basis`** (`fut_daily` + `fut_mapping` + `fut_basic`) | 关联官方 `fut_mapping.mapping_ts_code` 与 `fut_basic(exchange="CFFEX").delist_date`；新增 `dominant_contract: pl.String`、`days_to_expiry: pl.Int32`、`is_roll_day: pl.Boolean`、`pre_settle: pl.Float64` | `("product", "trade_date")` | 用开市日历精确计算剩余交易日 `days_to_expiry`：**当 `days_to_expiry <= 0`（主力合约交割日仍被映射为主力）时，`annualized_basis_rate = None`**（严禁除零或按 1 天放大 252 倍）；`settle` 为空回落 `close` |

---

## 细化执行任务与原子验收清单

### T2.1 · `etf_daily` Wave 4 非空 `coalesce`、QDII 交易日可见性与主档三表校准
- [x] 修改 `_lake_v2_fetchers.py`、`lake_v2_runtime.py` 与 `lake/writer.py`：落地 D1 Wave 4 列级非空 `coalesce`、`fund_adj` fail-closed、相邻交易日 `share_change_1d` 校验及 `LakeDQGateService` 单次跳变扫描。
- [x] 升级 QDII / 港股通 `nav_available_date` 为 `max(ann_date, offset_trading_days(nav_as_of_date, lag))` 并为 `lagged_premium_rate` 补读侧可见性门控。
- [x] 校准 `etf_basic(list_status="L"/"D"/"P")` + `fund_basic(market="E", status="D").delist_date` + `etf_index` 基准元数据接入 `classify_etf_rules`；`fund_nav` 回落补 `accum_nav,update_flag`。
- **完成判据**：模拟 Wave 4 `etf_share_size` 抛空/失败时，前两日已落盘 `fund_share` 与 `unit_nav` 100% 保留不置空；周五 QDII 净值不再于周一盘前提前泄露；退市 ETF `delist_date` 非空并被历史股票池准确剔除。

### T2.2 · 公共底座四道防线、`weekly`/`monthly` 唤醒补跑与跨进程分区写锁
- [x] `_collect_daily_parts` 默认切 `fail_closed=True` 并接入 `assert_single_trade_date`。
- [x] 实现 `SSE`/`SZSE`/`BSE` 分交易所覆盖率校验（`< 85%` 抛 `EmptySuspectError`）与 `TushareClient` 请求/响应字段差集 `UPSTREAM_FIELD_OMITTED` 告警。
- [x] 为 `TushareClient` 补瞬时 `SourceRateLimitError` `(5s, 15s, 30s)` 退避重试与共享 `TushareRateLimiter`；激活 `_fetch_cn_macro_day` 国债 5 日顺延熔断计数；17 路股票摄取统一接入 `resolve_equity_instrument_ids`；盘前接入 `margin_secs`。
- [x] 扩展 `WaveCatchupProbe` 支持 `weekly`（改至 `Sat 07:00` BJT 并纳入海外/FRED/外汇）与 `monthly` 唤醒补跑；`wave2` 开启选择性失败日表补拉与 `(5m, 15m, 30m)` 重试；修复 `wave2_signal_automation.py` `_load_daily_closes_by_date` 行情查询异常静默吞错返回 `0.0` 伪回撤（`local-206` B3）；实现 `runtime/locks/` 跨进程分区 `fcntl` 写锁、`StateControlStore.get_aligned_business_date` 与 `DataLakeDoctorV2 --reconcile-catalog`。
- **完成判据**：单测验证沪市有数而深市 0 行时触发 `EmptySuspectError`；代理少返 1 列触发 `UPSTREAM_FIELD_OMITTED`；连续第 6 交易日中债顺延触发 fail-closed 报错；周末休眠周一唤醒自动补跑 `weekly`；`lake_query.query` 抛错时回撤扫描 fail-closed 告警而非静默返回 `0.0`；双进程并发写同一年分区按锁有序排队零丢行。

### T2.3 & T2.4 · 7 张事件表与 `index_futures_basis` 官方字段、触顶二分与交割日保护
- [x] 按 D3 规格表逐项更新 `etf_dividend`、`smart_holder_number`、`smart_repurchase`、`smart_limit_list`、`smart_pledge_margin`、`ref_industry_member`、`smart_share_float` 的 Adapter、Schema、Layout 与消费聚合逻辑；将 `ref_dividend` 主键中的 3 个 `Float64` 列替换为确定性 `terms_hash`；重写 `config/default/dq_rules/*.yml` 对齐真实 Lake v2 列名并新增 DQ 列存在性 CI 门禁测试。
- [x] 重构 `futures_basis.py`：接入 `fut_mapping.mapping_ts_code` + `fut_basic.delist_date`、精确交易日 `days_to_expiry`、`days_to_expiry <= 0` 年化置空保护、`is_roll_day` 与 `pre_settle`。
- **完成判据**：`share_float` 单窗模拟返回 `6000` 行时自动二分拉全且消费侧按 `(instrument_id, float_date)` 聚合无重复；`repurchase` 未来错值 `ann_date` 被隔离；期指交割日 `days_to_expiry == 0` 零 `ZeroDivisionError` 且 `annualized_basis_rate is None`。

---

## 授权边界与验证门禁

- **授权说明**：纯代码、DQ 规则与测试加固，不新增生产第三方包；合并发布后在本机重刷 2026 事件表、`etf_daily` 与 `index_futures_basis` 复验。
- **必过本地与远端门禁**：`task pit`、`task verify-push`、三轴独立审查零阻断、远端 `CI gate` + `Deep CI gate` 全绿合入 `main`、本机 26 表 SLA 矩阵复验全绿后解锁 [local-215](local-215.md)。

---

## 交接记录

### 2026-12-19 · T2.1–T2.4 代码、DQ YAML 与测试交付完成（含 `local-206` B3）
- **分支**：`codex/local-214-batch-b-lake-v2-p1`（基线 `main@98a035e5c`）
- **已完成**：T2.1（Wave 3/4 `etf_daily` 列级 `coalesce`、QDII 交易日滞后可见性与 `QueryClock` 读侧门控、三表 ETF 主档校准、`LakeDQGateService` 复权跳变收口与生产回补接线）、T2.2（日频采集默认 fail-closed + 单日守卫、分交易所覆盖率门禁、`UPSTREAM_FIELD_OMITTED` 与共享限流重试、全量 18 路股票别名归一化、中债 5 日顺延熔断、`margin_secs` 盘前标的池、`weekly`/`monthly` 唤醒补跑与选择性重试、跨进程分区 `fcntl` 写锁、`--reconcile-catalog`、`get_aligned_business_date` 及 `local-206` B3 回撤 fail-closed）、T2.3 & T2.4（7 份 DQ YAML 重写 + `BusinessChecker` 未知列 fail-closed + CI 列存在性门禁、`ref_dividend` `terms_hash` 主键、7 张事件表官方字段/去重/二分聚合校准、`index_futures_basis` `fut_mapping`/`fut_basic` 精确到期天数与交割日零除保护）。
- **三轴独立审查**：已完成独立 Standards / Spec / Correctness 三轴审查并在 `524529487` 批量修复全部 11 项 Correctness 发现及有效 Spec/Standards 发现（含对应回归测试）。
- **本地验证**：`task lint`、`task type`、`task arch-check`、`task pit`（412 parallel + 21 serial）及 `task verify-push`（11,312 fast passed + PIT + harness + type-all + biome + OpenAPI/contract 门禁）全部通过。
- **未决项**：PR 合并至 `main` 后，在本机执行发布切换并重刷 2026 事件表、`etf_daily` 与 `index_futures_basis`，复核 `ditto data doctor` 与 26 表 SLA 矩阵全绿后核销本票并解锁 [local-215](local-215.md)。
