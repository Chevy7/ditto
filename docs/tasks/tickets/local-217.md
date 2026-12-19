# local-217 · Data Lake v2 全 27 表 `<domain>_<entity>_<grain>` 表名与全量字段金融英文规范化、`smart_pledge_margin` 拆表及 OpenBB 式 `LakeFieldContract` 血缘元数据封板

- 本地 ID：`local-217`
- 状态：`ready-for-agent`
- 标签：`ready-for-agent`
- 负责人：未认领
- 父票：无（[local-212](local-212.md) 三批数据逻辑收官后、`2010–2026` 全史回补与 [local-218](local-218.md) / [local-204](local-204.md) 启动前的黄金湖 Schema 一次性封板票）
- 权威规范：[全栈命名、Schema、API 与深模块规范](../../architecture/naming-schema-and-api-standards.md) · [数据平台权威手册 v3.1](../../../packages/data/docs/data-manual.md)
- 关联：[local-212](local-212.md) · [local-215](local-215.md) · [local-218](local-218.md) · [local-204](local-204.md) · [ADR 0021](../../adr/0021-lean-two-tier-data-lake-and-quant-platform-simplification.md) · [ADR 0024](../../adr/0024-five-domain-storage-layout-three-sqlite-and-metadata-retirement.md)
- Blocked by：[local-215](local-215.md)
- 创建：2026-12-19 · 更新：2026-12-19（升级纳入全湖 50+ 字段金融英文规范化、Google AIP-140 量纲后缀统一与 OpenBB 式 `LakeFieldContract` Arrow 血缘元数据）
- GitHub 同步：无

## Problem Statement

在开启 `2010–2026` 16 年全史数据湖回补与后续多资产扩表之前，当前 Data Lake v2 的 26 张 Parquet 表同时存在表级与列级两层严重命名与设计债务：

1. **表名反模式与异构混表**：滥用主观营销前缀 `smart_*`（如涨跌停统计 `smart_limit_list`、解禁 `smart_share_float`、回购 `smart_repurchase`）；`smart_pledge_margin` 将日频交易所两融与周频中登股权质押硬塞进同一张表造成半数空列与特例可见性分叉；`macro_cn_macro` 同义重复、`equity_cyq_perf` 暴露中文拼音 `cyq`；原目标名 `macro_us_alfred` 仍泄漏上游产品名、`macro_cn_series` 缺失 `_pit` 粒度、`fx/commodity_bars_daily` 目录路径语义矛盾。
2. **列级上游拼音缩写、经典错译与超长晦涩字段泛滥**：21 张表中超过 50 个字段直接照搬 Tushare 原始方言——甚至原版拆表草稿曾计划将两融已有的标准英文列回退为 7 个中文拼音缩写（`rzye`、`rzmre`、`rzche`、`rqye`、`rqmcl`、`rqyl`、`rzrqye`）；同时湖内遍布 `fd_amount`（封单拼音）、`exalter`（营业部错译）、`c_pay_acq_const_fiolta`（22 字符资本开支天书）、`total_hldr_eqy_exc_min_int`、`profit_dedt_*`、`in_de`、`unrest_pledge`、`imp_anndate`（漏下划线，与股票分红 `imp_ann_date` 分裂）以及 `fund_adj`（与股票 `adj_factor` 不同构）。
3. **语义误导与比例/价格后缀碰撞（违背 Google AIP-140）**：`equity_financial_raw.n_income` 实际入湖的是归母净利润（`n_income_attr_p`）而非合并总净利；`equity_cyq_perf.cost_5pct..cost_95pct` 存放的是**人民币元价格**却挂着百分比后缀 `_pct`；`limit_pct` 与 `pct_change` 存放 `0..1` 小数却使用百分比词汇；`end_date` 同时混指财报会计期末、股东户数登记日与回购进展截止日；`float_share` 在解禁表中指解禁股数而非总流通股本。
4. **缺少零副本膨胀的上游字段血缘机制**：以往为了“看得出对应哪个 Tushare 字段”而保留拼音列名，缺乏类似 OpenBB ODP v4 `StandardModel` 与 Apache Arrow Schema Metadata 的声明式血缘绑定机制。

## Solution

抓住 16 年全史回补尚未启动的唯一窗口，在 [local-215](local-215.md) 数据逻辑与 `2014–2015` 试回补验收通过后，以**单一高内聚标准化批次（零取数算法与 PIT 数学语义变更）**一次性完成黄金湖 Schema 封板：

1. **全量 26 → 27 表 `<domain>_<entity>_<grain>` 终局表名规范化与 `smart_pledge_margin` 正交拆表**：将异构合表无损拆分为日频 `eq_margin_daily` 与周频 `corp_equity_pledge_weekly`（移除 `pledge_margin_composite` 特例），并将全部 27 张表切换至无主观词、无供应商名、粒度清晰的规范表名与物理目录。
2. **全湖 50+ 字段 100% 标准金融英文重命名与 AIP-140 量纲后缀统一**：彻底清零中文拼音、上游错译与 `_pct` 小数混用；所有 `0..1` 比例统一使用 `*_rate` / `*_ratio` / `*_yield` / `*_margin` / `*_weight`，股数统一复数 `*_shares`，计数统一 `*_count: Int64`，日期按业务语义精确区分为 `trade_date`、`obs_date`、`period_end_date`、`record_date`、`cutoff_date`、`unlock_date`、`first_ann_date`、`ann_date`、`imp_ann_date`、`ex_date`、`available_date`。
3. **落地 OpenBB 式声明式 `LakeFieldContract` 与 Parquet Arrow Field Metadata 血缘烙印**：在数据湖 Schema 层以单一 `LakeFieldContract` 注册表统一声明标准英文列名、Polars 类型、物理量纲、上游接口名、上游原字段名、缩放系数与允许枚举值；写入 Parquet 时自动将上游血缘写入 Arrow Schema Metadata，并单源自动生成因子 DSL 字段字典与数据手册字段表。
4. **提供 `< 5s` 零网络请求离线原子迁移器 `ditto ops migrate-lake-schema`**：在停机维护锁保护下，对本机存量 `2026` 与 `2014–2015` Parquet 分区一次性原地完成拆表、目录移动、Polars 列重命名、Arrow Metadata 烙印、`lake_catalog.sqlite` 代际/水位单事务更新与 `DataLakeDoctor` 全表终验。

## User Stories

1. 作为编写跨表因子公式的量化研究员，我希望所有数据湖列与因子字典均使用直观一致的标准金融英文（如 `margin_buy_balance`、`seal_order_amount`、`capex`、`parent_equity`、`chip_cost_p50`），以便无需翻阅 Tushare 拼音对照表也不会被 `n_income` 或 `cost_5pct` 的误导命名带偏。
2. 作为同时研究 A 股股票与场内 ETF 的策略开发者，我希望 `eq_bars_daily` 与 `etf_bars_nav_daily` 共享完全同构的核心行情、复权因子（`adj_factor`）与物理涨跌停列名（`up_limit`、`down_limit`、`price_limit_rate`、`limit_rule`、`limit_source`），以便同一套因子与撮合逻辑零分支跨资产复用。
3. 作为核查上游数据源口径的研究员与审计者，我希望通过读取任意 Parquet 分区的 Arrow Schema Metadata 或工作台字段字典即可直接看到每个标准英文列对应的精确 Tushare/FRED 接口名、原始字段名与量纲换算系数（如 `tushare.margin_detail.rzye × 1.0 -> CNY`），以便在不污染代码命名、不存三份磁盘副本的前提下保留 100% 上游溯源能力。
4. 作为跨表使用比例与收益率指标的开发者，我希望所有 `0..1` 小数列统一以 `_rate`、`_ratio`、`_yield`、`_margin` 或 `_weight` 命名且绝不出现 `_pct` 后缀或人民币价格伪装成 `_pct` 的情况，以便从根源上杜绝 100 倍量纲乘除事故。
5. 作为使用时间条件做 PIT 关联的研究员，我希望财报会计期末明确命名为 `period_end_date`、股东户数统计日命名为 `record_date`、回购截止日命名为 `cutoff_date`、解禁日命名为 `unlock_date`、ETF 与股票分红实施公告日统一命名为 `imp_ann_date`，以便再也不会把不同业务语义的日期混为一谈或因漏下划线写错列名。
6. 作为单机工作站维护者，我希望通过一条幂等、带事务回滚日志的离线 CLI 命令在 5 秒内无损完成存量数据湖拆表、移目录与列重命名，无需消耗任何外部 API 配额重新拉取历史数据，并在中途任何 I/O 异常时 100% 自动回滚至原状。

## Implementation Decisions

### 1. 全量 26 → 27 表 `<domain>_<entity>_<grain>` 终局映射矩阵

| 领域 | 旧 `dataset_key` | 终局规范 `dataset_key` | 物理相对路径（`lake/` 下） |
| --- | --- | --- | --- |
| `eq` | `equity_daily` | `eq_bars_daily` | `eq/bars_daily/{year}.parquet` |
| `eq` | `equity_daily_basic` | `eq_valuation_daily` | `eq/valuation_daily/{year}.parquet` |
| `eq` | `equity_moneyflow` | `eq_moneyflow_daily` | `eq/moneyflow_daily/{year}.parquet` |
| `eq` | `equity_cyq_perf` | `eq_chip_dist_daily` | `eq/chip_dist_daily/{year}.parquet` |
| `eq` | `smart_limit_list` | `eq_limit_hit_daily` | `eq/limit_hit_daily/{year}.parquet` |
| `eq` | `smart_top_list_inst` | `eq_dragon_tiger_inst_daily` | `eq/dragon_tiger_inst_daily/{year}.parquet` |
| `eq` | `smart_pledge_margin` (`margin`) | `eq_margin_daily` | `eq/margin_daily/{year}.parquet` |
| `fin` | `equity_financial_raw` | `fin_statements_pit` | `fin/statements_pit/{year}.parquet` |
| `fin` | `equity_financial_ttm` | `fin_metrics_ttm` | `fin/metrics_ttm.parquet` |
| `fin` | `equity_earnings_events` | `fin_earnings_events` | `fin/earnings_events.parquet` |
| `corp` | `ref_dividend` | `corp_dividend_events` | `corp/dividend_events.parquet` |
| `corp` | `smart_repurchase` | `corp_repurchase_events` | `corp/repurchase_events.parquet` |
| `corp` | `smart_share_float` | `corp_share_unlock_events` | `corp/share_unlock_events.parquet` |
| `corp` | `smart_holder_trade` | `corp_insider_trade_events` | `corp/insider_trade_events.parquet` |
| `corp` | `smart_holder_number` | `corp_holder_count_events` | `corp/holder_count_events.parquet` |
| `corp` | `smart_pledge_margin` (`pledge`) | `corp_equity_pledge_weekly` | `corp/equity_pledge_weekly/{year}.parquet` |
| `etf` | `etf_daily` | `etf_bars_nav_daily` | `etf/bars_nav_daily/{year}.parquet` |
| `etf` | `etf_dividend` | `etf_dividend_events` | `etf/dividend_events.parquet` |
| `idx` | `index_daily` | `idx_bars_daily` | `idx/bars_daily/{year}.parquet` |
| `idx` | `index_valuation` | `idx_valuation_daily` | `idx/valuation_daily/{year}.parquet` |
| `idx` | `index_weights` | `idx_constituent_weights_monthly` | `idx/constituent_weights_monthly/{year}.parquet` |
| `idx` | `smart_industry_flow` | `idx_ths_sector_moneyflow_daily` | `idx/ths_sector_moneyflow_daily/{year}.parquet` |
| `fut` | `index_futures_basis` | `fut_index_basis_daily` | `fut/index_basis_daily.parquet` |
| `ref` | `ref_industry_member` | `ref_industry_membership_intervals` | `ref/industry_membership_intervals.parquet` |
| `macro` | `macro_us_fred` | `macro_us_indicators_pit` | `macro/us_indicators_pit.parquet` |
| `macro` | `macro_cn_macro` | `macro_cn_indicators_pit` | `macro/cn_indicators_pit.parquet` |
| `mkt` | `macro_fx_commodity` | `mkt_fx_commodity_bars_daily` | `mkt/fx_commodity_bars_daily/{year}.parquet` |

*(注：下游 [local-204](local-204.md) 扩展表直接采用终局规范表名 `cb_bars_daily` 与 `rate_exchange_repo_daily`。)*

### 2. OpenBB 式声明式 `LakeFieldContract` 与 Arrow Schema Metadata 契约

在数据湖 Schema 核心模块引入不可变字段契约结构，取代手写散落的列名/缩放代码：

```python
# Decision schema shape for declarative vendor-to-canonical field governance
@dataclass(frozen=True, slots=True)
class LakeFieldContract:
    canonical_name: str
    dtype: pl.DataType
    dimension: Literal[
        "id", "code", "date", "enum", "text", "boolean",
        "price_cny", "currency_cny", "price_native",
        "shares", "count", "decimal_rate", "multiple", "index_level",
    ]
    vendor_endpoint: str          # e.g. "tushare.margin_detail", "fred.observations", "derived"
    vendor_field: str             # e.g. "rzye", "c_pay_acq_const_fiolta"
    vendor_scale: float = 1.0     # e.g. 10_000.0 for 万股/万元, 1_000.0 for 千元, 0.01 for %
    nullable: bool = True
    allowed_values: frozenset[str] | None = None
```

- **入湖校验与写入烙印**：`LakePartitionWriter` 写出 PyArrow Table 时，将每个字段的 `vendor_endpoint`、`vendor_field`、`vendor_scale`、`dimension` 编码写入 PyArrow `pa.field(..., metadata=...)`；`DataLakeDoctor` 一并校验字段名、类型与必填非空率。
- **单一真源字典同步**：因子实验室与选股器的字段字典直接从 `LakeFieldContract` 读取量纲与上游溯源描述，消除手工重复维护漂移。

### 3. 全湖列级金融英文规范化映射表（覆盖全部拼音/错译/量纲后缀改造列）

- **通用证券代码与涨跌幅列归一**：
  - 全部含证券标的表的冗余代码列由 `ts_code` 统一重命名为 **`ticker`**（值保持规范 `"600519.SH"` / `"000001.SZ"` / `"920001.BJ"`，彻底消除供应商专有词 `ts_code`）；
  - 全部日线/指数/板块/外汇表的 `pct_change`（存 `0..1` 小数）统一重命名为 **`change_rate`**；`etf_bars_nav_daily.limit_pct`（存 `0..1` 小数）重命名为 **`price_limit_rate`**。
- **各表专属字段重命名明细**：
  - **`eq_margin_daily`**（拆分自 `smart_pledge_margin` `margin` 行，PK `(instrument_id, trade_date)`，`wave4`）：`instrument_id`, `ticker`, `trade_date`, `margin_buy_balance`（原 `rzye`）, `margin_buy_amount`（原 `rzmre`）, `margin_repay_amount`（原 `rzche`）, `short_sell_balance`（原 `rqye`）, `short_sell_volume`（原 `rqmcl`）, `short_sell_balance_shares`（原 `rqyl`）, `total_margin_short_balance`（原 `rzrqye`）, `is_margin_eligible`（来自 `margin_secs`）。
  - **`corp_equity_pledge_weekly`**（拆分自 `smart_pledge_margin` `pledge` 行，PK `(instrument_id, trade_date)`，`weekly`）：`instrument_id`, `ticker`, `trade_date`, `pledge_count: Int64`, `unrestricted_pledged_shares`（原 `unrest_pledge`）, `restricted_pledged_shares`（原 `rest_pledge`）, `total_shares`（原 `total_share`）, `pledge_ratio`（`0..1` 小数）。
  - **`eq_valuation_daily`**：`total_mv -> total_market_cap`, `circ_mv -> float_market_cap`, `total_share -> total_shares`, `float_share -> float_shares`, `free_share -> free_float_shares`, `turnover_rate_f -> free_float_turnover_rate`, `dv_ratio -> dividend_yield`, `dv_ttm -> dividend_yield_ttm`。
  - **`eq_chip_dist_daily`**：`his_low -> hist_low_price`, `his_high -> hist_high_price`, `cost_5pct..cost_95pct -> chip_cost_p05..chip_cost_p95`, `weight_avg -> weighted_avg_cost`（保留 `winner_rate`）。
  - **`eq_limit_hit_daily`**：`fd_amount -> seal_order_amount`, `limit_amount -> limit_turnover_amount`, `up_stat -> limit_streak_stat`, `first_time -> first_seal_time`, `last_time -> last_seal_time`。
  - **`eq_dragon_tiger_inst_daily`**：`exalter -> seat_name`, `net_buy -> net_buy_amount`（明确 5 列主键 `(instrument_id, trade_date, side, seat_name, reason)` 与代码聚合粒度一致）。
  - **`idx_ths_sector_moneyflow_daily`**：`ts_code -> sector_code`, `industry -> sector_name`, `company_num -> constituent_count: Int64`, `pct_change -> change_rate`。
  - **`fin_statements_pit`**：`end_date -> period_end_date`, `f_ann_date -> first_ann_date`, `n_income -> net_profit_parent`, `operate_profit -> operating_profit`, `operate_cost -> operating_cost`, `total_liab -> total_liabilities`, `total_hldr_eqy_exc_min_int -> parent_equity`, `n_cashflow_act -> operating_cash_flow`, `c_pay_acq_const_fiolta -> capex`, `money_cap -> cash_and_equivalents`, `total_cur_assets -> total_current_assets`, `total_cur_liab -> total_current_liabilities`, `rd_exp -> rd_expense`, `total_share -> total_shares`, `comp_type -> company_type`, `end_type -> period_type`。
  - **`fin_metrics_ttm`**：`end_date -> period_end_date`, `f_ann_date -> first_ann_date`, `profit_dedt_q/ttm/yoy_q -> deducted_net_profit_q/ttm/yoy_q`, `total_equity -> parent_equity`, `ocfps -> ocf_per_share`。
  - **`fin_earnings_events`**：`end_date -> period_end_date`, `p_change_min/max -> net_profit_yoy_min/max`, `n_income -> net_profit_parent`, `revenue -> total_revenue`, `last_parent_net -> prior_year_net_profit_parent`。
  - **`corp_dividend_events`**：`end_date -> period_end_date`, `div_proc -> stage`, `cash_div_tax -> cash_div_per_share_pretax`, `stk_div -> stock_div_per_share`, `stk_bo_rate -> bonus_share_ratio`, `stk_co_rate -> transfer_share_ratio`, `base_share -> base_shares`。
  - **`corp_repurchase_events`**：`proc -> stage`, `vol -> repurchased_shares`, `end_date -> cutoff_date`, `exp_date -> expiration_date`, `high_limit -> max_price_limit`, `low_limit -> min_price_limit`。
  - **`corp_share_unlock_events`**：`float_date -> unlock_date`, `float_share -> unlock_shares`, `float_ratio -> unlock_share_ratio`。
  - **`corp_insider_trade_events`**：`in_de -> trade_direction`（规范枚举 `"increase" | "decrease"`）, `cur_stage -> disclosure_stage`, `change_vol -> change_shares`, `after_share -> post_trade_shares`, `after_ratio -> post_trade_holding_ratio`, `total_share -> total_shares`。
  - **`corp_holder_count_events`**：`end_date -> record_date`, `holder_num -> holder_count: Int64`。
  - **`etf_bars_nav_daily` & `etf_dividend_events`**：`fund_adj -> adj_factor`（与股票同构！）, `fund_share -> fund_shares`, `limit_pct -> price_limit_rate`；`div_proc -> stage`, `imp_anndate -> imp_ann_date`, `div_cash -> cash_div_per_unit`, `earpay_date -> earnings_pay_date`, `ear_distr -> distributable_earnings`, `ear_amount -> distributed_amount`。
  - **`idx_valuation_daily` & `macro_us_indicators_pit`**：`total_mv -> total_market_cap`, `float_mv -> float_market_cap`, `turnover_rate_f -> free_float_turnover_rate`；`need_pit -> is_pit_revised`。

### 4. 因子 DSL 兼容解析与离线原子迁移器 `ditto ops migrate-lake-schema`

- **因子表达式同步更新**：同步刷新内置经典因子配方、策略预设与 `schema_dictionary` 使用新规范字段名；在 DSL 字段解析器内提供只读旧字段别名自动归一化映射表（把用户已存草稿中的旧 DSL 字段如 `eq.circ_mv`、`eq.cost_50pct` 自动归一化至 `eq.float_market_cap`、`eq.chip_cost_p50`），确保 `workstation.sqlite` 已保存草稿 100% 可重开。
- **`ditto ops migrate-lake-schema` 四阶段可回滚离线迁移协议**：
  1. **独占锁与空间预检**：获取 `.server.lock`（服务运行中则 fail-closed 退出），检查剩余磁盘空间 $\ge 1\text{ GiB}$；若检测到全部 27 表路径与新列名已在位，幂等返回 `NOOP_ALREADY_MIGRATED`。
  2. **Staging 拆表、列重命名与 Arrow Metadata 烙印**：在 `lake/.migration_staging/` 内对存量 `2026` 与 `2014–2015` 分区执行 `smart_pledge_margin` 拆表（断言 `margin_rows + pledge_rows == total_rows`）、按映射表执行 Polars 列重命名与类型对齐（如 `holder_count -> Int64`、`trade_direction` `"IN"/"DE" -> "increase"/"decrease"`）、写入 `LakeFieldContract` Arrow Field Metadata 并逐分区核对行数 100% 守恒与 SHA-256。
  3. **回滚日志 + 原子目录替换 + `lake_catalog.sqlite` 单事务切换**：先持久化 `runtime/migrate_lake_schema_journal.json`，将旧目录移入 `.migration_backup/`、将 `.migration_staging/` 原子移入正式 `lake/<domain>/<entity_grain>/`，随后在 `lake_catalog.sqlite` `BEGIN IMMEDIATE` 单事务内迁移 `lake_generations`、`dataset_watermarks`、`ingestion_runs`、`dq_anomalies`、`historical_drift_log` 的 `dataset_key` 与新 SHA-256，同步更新 `catalog/bootstrap_v2_checkpoint.json`（任一步骤异常则按 journal 完整逆向恢复 `.migration_backup/`）。
  4. **内联 `DataLakeDoctor` 终验与备份清理**：内联执行全 27 表 Schema、Arrow Metadata、行数与校验和检查，100% 通过后清理 `.migration_backup/`（全程 **0 网络请求，实测 `< 5s`**）。

## Testing Decisions

- **好测试的标准**：面向完整数据集读写、PIT 可见性不变量、因子 DSL 求值结果等价性与离线迁移异常回滚能力进行端到端验证，不耦合私有映射字典内部结构。
- **复用高层验收接缝**：
  - **接缝 1（入湖 → `LakeFieldContract` Arrow Metadata → DQ → `LakeQueryService` PIT → 因子面板与消费服务集成测试）**：验证 27 张新表全链路入湖、PyArrow 读取出完整 `{vendor_endpoint, vendor_field, vendor_scale, dimension}` 元数据、旧 DSL 公式别名与新规范公式求值数值 `100%` 逐点相等、`@pytest.mark.pit` 未来哨兵测试全部零泄露（彻底删除 `pledge_margin_composite` 后两融与周度质押各自严格遵守 `PRE_OPEN(next_trading_day)`）。
  - **接缝 2（OpenAPI 契约测试）**：验证 `/api/v1/system/data-health` 与冷启动进度响应中的 27 个规范 `dataset_key` 与跨栈生成类型零漂移（`task check-contract` 全绿）。
  - **接缝 3（离线迁移器故障注入与本机实盘 27/27 校验接缝）**：在真实临时五域目录上覆盖“正常 26→27 表拆表+重命名行数与数值守恒”、“阶段 3 模拟 I/O 抛错 100% 自动回滚原布局”、“重复运行幂等 `NOOP`”、“运行锁占用 fail-closed 拒绝”四组场景，并在合并后对本机真实数据湖执行 5 秒无损切换。
- **先例参考**：复用 `test_lake_query_service_pit.py`、`test_storage_migration_v2_*` 与 `test_coverage_contract_unit.py`。

## Out of Scope

- 不更改任何上游取数窗口、复权/TTM 数学公式或 `QueryClock` 业务时间语义（均已在 [local-213](local-213.md)～[local-215](local-215.md) 闭合）。
- 不在本票内拆分 `StateControlStore` 或执行 `workstation.sqlite` `v6` 表重构（归属紧随其后的 [local-218](local-218.md)）。
- 不在本票内新增可转债与交易所逆回购表（归属 [local-204](local-204.md)，届时直接按 `cb_bars_daily` 与 `rate_exchange_repo_daily` 规范列创建）。

## Further Notes

### 逐批次原子执行计划与量化退场门

| 步骤 | 核心执行内容 | 量化退场门（Exit Criteria） |
| --- | --- | --- |
| **`T1` · 声明式 `LakeFieldContract` 与 Arrow 血缘底座** | 在数据湖 Schema 模块实现 `LakeFieldContract` 注册表，为全部 27 张表声明标准英文列名、类型、量纲、上游接口/原字段/缩放系数与枚举值域；在 `LakePartitionWriter` 接入 PyArrow Field Metadata 烙印 | `pq.read_schema` 实测 27 表 100% 业务列携带完整 `vendor_endpoint`/`vendor_field`/`dimension` 元数据；0 个字段违反 AIP-140（0 个 `0..1` `_pct` 列、0 个拼音列） |
| **`T2` · `smart_pledge_margin` 正交拆表与全仓 27 表 + 50+ 列切换** | 拆分 `eq_margin_daily`（`wave4`）与 `corp_equity_pledge_weekly`（`weekly`），删除 `pledge_margin_composite`；按映射表一次性更新采集适配器、DQ YAML 规则、`LakeQueryService`、因子面板/字典（附旧 DSL 字段兼容别名）、波次定义、信号门及测试夹具；同步刷新 OpenAPI 快照（如涉及 `dataset_key` 枚举） | 全仓业务源码中 `smart_limit_list`、`macro_cn_macro`、`rzye`、`fd_amount`、`exalter`、`c_pay_acq_const_fiolta`、`imp_anndate`、`cost_50pct` 等旧表/列名清零（仅迁移器与 DSL 兼容别名表保留旧键）；`task pit` + `task check-contract` 全绿 |
| **`T3` · `ditto ops migrate-lake-schema` 离线原子迁移器** | 实现带 `.server.lock` 互斥、Staging 拆表与列重命名、journal 异常自动回滚、`lake_catalog.sqlite` 单事务更新与内联 `DataLakeDoctor` 终验的 CLI 迁移命令 | 4 组故障注入与幂等集成测试 100% 通过；2026 + 2014–2015 模拟湖迁移耗时 `< 5s`、0 网络请求、前后数值精度 `0` 误差 |
| **`T4` · 合并发布、本机 5 秒切换与解锁 `2010` 全史回补** | 合并 PR 后停机运行 `ditto ops migrate-lake-schema` 与 `ditto data doctor`，重启服务核验 `/readyz` 与 `/api/v1/system/data-health` 27/27 全绿；解锁独立窗口执行 `--start-year 2010`（含 `2008–2009` 财报热身）16 年全史回补及代码主线 [local-218](local-218.md) | `task verify-push -- --full`、三轴审查零阻断、远端 `CI gate` + `Deep CI gate` 全绿；本机 27/27 表 Doctor 与 SLA 矩阵全绿 |
