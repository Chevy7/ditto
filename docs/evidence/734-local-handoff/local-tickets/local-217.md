# local-217 · Data Lake v2 表名与物理目录 `<domain>_<entity>_<grain>` 规范化及 `smart_pledge_margin` 异构合表拆分

- 本地 ID：`local-217`
- 状态：`ready-for-agent`
- 标签：`ready-for-agent`
- 负责人：未认领
- 父票：无（[local-212](local-212.md) 三批数据逻辑收官后、[local-204](local-204.md) 扩表与 `2010` 全史回补前的独立纯机械标准化批次）
- 权威规范：[数据平台权威手册 v3.0 第 4 章](../../../../packages/data/docs/data-manual.md#4-全数据集目录domain_entity_grain-命名标准与主键非空率契约)
- 关联：[local-212](local-212.md) · [local-215](local-215.md) · [local-204](local-204.md) · [ADR 0021](../../../adr/0021-lean-two-tier-data-lake-and-quant-platform-simplification.md) · [ADR 0024](../../../adr/0024-five-domain-storage-layout-three-sqlite-and-metadata-retirement.md)
- Blocked by：[local-215](local-215.md)
- 创建：2026-12-19 · 更新：2026-12-19
- GitHub 同步：无

## 背景与问题

当前 `LAKE_DATASET_SPECS` 的 26 个表名存在五类历史遗留反模式：
1. **滥用主观营销前缀 `smart_*`**：将交易所涨跌停触板统计（`smart_limit_list`，易与涨跌停限价接口 `stk_limit` 混淆）、限售股解禁（`smart_share_float`）、股份回购（`smart_repurchase`）、股东户数（`smart_holder_number`）、股东增减持（`smart_holder_trade`）、两融与股权质押（`smart_pledge_margin`）全部冠以 `smart_`；
2. **同一业务域碎片化**：分红在 `ref_dividend` / `etf_dividend`，回购、解禁、增减持却散落在 `smart_*`；
3. **单表混装异构频率与实体**：`smart_pledge_margin` 用 `record_type` 硬拼日频交易所两融与周频中登股权质押，造成半数空列与 `pledge_margin_composite` 特例可见性分叉；
4. **同义词重复与跨资产错位**：`macro_cn_macro` 前后重复 `macro`，外汇与贵金属日线被塞入 `macro_fx_commodity`；
5. **粒度后缀缺失与上游拼音缩写泄漏**：`equity_cyq_perf` 暴露中文拼音 `cyq`，多张日频/事件表缺少 `_daily` / `_events` 粒度后缀。

为避免几千行重命名 diff 干扰 [local-213](local-213.md)～[local-215](local-215.md) 的 PIT 与数学审查，本票在 `local-215` 合入后、启动 `2010` 全史回补与 [local-204](local-204.md) 之前，以**独立单 PR（纯重命名 + 拆表、零取数/数学逻辑变更、本机文件原子 `mv` 免重拉）**一次性收口。

---

## 详细技术设计规格

### D1 · 全量 26 → 27 表 `<domain>_<entity>_<grain>` 映射矩阵

| 领域前缀 | 旧 `dataset_key` | 新规范 `dataset_key` | 新物理相对路径（`lake/` 下） |
| --- | --- | --- | --- |
| `eq_` | `equity_daily` | `eq_bars_daily` | `eq/bars_daily/{year}.parquet` |
| `eq_` | `equity_daily_basic` | `eq_valuation_daily` | `eq/valuation_daily/{year}.parquet` |
| `eq_` | `equity_moneyflow` | `eq_moneyflow_daily` | `eq/moneyflow_daily/{year}.parquet` |
| `eq_` | `equity_cyq_perf` | `eq_chip_dist_daily` | `eq/chip_dist_daily/{year}.parquet` |
| `eq_` | `smart_limit_list` | `eq_limit_hit_daily` | `eq/limit_hit_daily/{year}.parquet` |
| `eq_` | `smart_top_list_inst` | `eq_dragon_tiger_inst_daily` | `eq/dragon_tiger_inst_daily/{year}.parquet` |
| `eq_` | `smart_pledge_margin` (`margin`) | `eq_margin_daily` | `eq/margin_daily/{year}.parquet` |
| `fin_` | `equity_financial_raw` | `fin_statements_pit` | `fin/statements_pit/{year}.parquet` |
| `fin_` | `equity_financial_ttm` | `fin_metrics_ttm` | `fin/metrics_ttm.parquet` |
| `fin_` | `equity_earnings_events` | `fin_earnings_events` | `fin/earnings_events.parquet` |
| `corp_` | `ref_dividend` | `corp_dividend_events` | `corp/dividend_events.parquet` |
| `corp_` | `smart_repurchase` | `corp_repurchase_events` | `corp/repurchase_events.parquet` |
| `corp_` | `smart_share_float` | `corp_share_unlock_events` | `corp/share_unlock_events.parquet` |
| `corp_` | `smart_holder_trade` | `corp_insider_trade_events` | `corp/insider_trade_events.parquet` |
| `corp_` | `smart_holder_number` | `corp_holder_count_events` | `corp/holder_count_events.parquet` |
| `corp_` | `smart_pledge_margin` (`pledge`) | `corp_equity_pledge_weekly` | `corp/equity_pledge_weekly/{year}.parquet` |
| `etf_` | `etf_daily` | `etf_bars_nav_daily` | `etf/bars_nav_daily/{year}.parquet` |
| `etf_` | `etf_dividend` | `etf_dividend_events` | `etf/dividend_events.parquet` |
| `idx_` | `index_daily` | `idx_bars_daily` | `idx/bars_daily/{year}.parquet` |
| `idx_` | `index_valuation` | `idx_valuation_daily` | `idx/valuation_daily.parquet` |
| `idx_` | `index_weights` | `idx_constituent_weights_monthly` | `idx/constituent_weights_monthly/{year}.parquet` |
| `idx_` | `smart_industry_flow` | `idx_sector_moneyflow_daily` | `idx/sector_moneyflow_daily/{year}.parquet` |
| `fut_` | `index_futures_basis` | `fut_index_basis_daily` | `fut/index_basis_daily.parquet` |
| `ref_` | `ref_industry_member` | `ref_industry_membership_intervals` | `ref/industry_membership_intervals.parquet` |
| `macro_` | `macro_us_fred` | `macro_us_alfred` | `macro/us_alfred.parquet` |
| `macro_` | `macro_cn_macro` | `macro_cn_series` | `macro/cn_series.parquet` |
| `fx_` | `macro_fx_commodity` | `fx_commodity_bars_daily` | `fx/commodity_bars_daily.parquet` |

*(注：后续 [local-204](local-204.md) 新增可转债与逆回购直接采用规范名 `cb_bars_daily` 与 `rate_repo_gc001_daily`。)*

### D2 · `smart_pledge_margin` 异构合表无损拆分 Schema 设计

彻底移除 `record_type` 判别列与 `VisibilityRule` 中的 `pledge_margin_composite` 特例，拆分为两张正交单域表：

1. **`eq_margin_daily`（A 股个股融资融券日频表）**：
   - **路径与分区**：`eq/margin_daily/{year}.parquet`（按 `trade_date` 年分区，`available_from = 2010-03-31`）
   - **主键与排序**：PK `("instrument_id", "trade_date")`，排序 `("trade_date", "instrument_id")`
   - **列集合**：`instrument_id: Int64`, `ts_code: String`, `trade_date: Date`, `rzye: Float64`, `rzmre: Float64`, `rzche: Float64`, `rqye: Float64`, `rqmcl: Float64`, `rqyl: Float64`, `rzrqye: Float64`, `is_margin_eligible: Boolean`（来自 `margin_secs`）
   - **归属波次与可见性**：`wave4`（`08:45`），`visibility_rule = "next_pre_open_trade_date"`。
2. **`corp_equity_pledge_weekly`（中登上市公司股权质押周度快照表）**：
   - **路径与分区**：`corp/equity_pledge_weekly/{year}.parquet`（按 `trade_date` 截止日年分区）
   - **主键与排序**：PK `("instrument_id", "trade_date")`，排序 `("trade_date", "instrument_id")`
   - **列集合**：`instrument_id: Int64`, `ts_code: String`, `trade_date: Date`, `pledge_count: Int64`, `unrest_pledge: Float64`, `rest_pledge: Float64`, `total_share: Float64`, `pledge_ratio: Float64`（`0..1` 小数）
   - **归属波次与可见性**：`weekly`（`Sat 07:00`），`visibility_rule = "next_pre_open_trade_date"`。

### D3 · 全栈受影响模块地图与离线原子迁移事务协议

1. **受影响代码面清单（零业务逻辑改动）**：
   - `packages/data`：`lake/layout.py`、`lake/schemas.py`、`lake/query_service.py`、`services/lake_v2_runtime.py`、`services/_lake_v2_fetchers.py`、`services/_lake_v2_extended_fetchers.py`、`services/capital_store.py`、`services/fundamental_store.py`、`services/market_service.py`、`services/macro_service.py`、`quality/lake_dq_gate.py`、`quality/rules/*.yml`；
   - `packages/features`：`panel/panel_builder.py`、派生查询与因子元数据绑定；
   - `packages/application`：`data_lake_waves.py`、`processes/ingestion/signal_gate.py`、`processes/ingestion/doctor_v2.py`、`processes/ingestion/wave_catchup.py`、`system_data_health` 组装器；
   - `apps/backend` & `apps/web`：若 `/api/v1/system/data-health` 或冷启动请求 DTO 含 `dataset_key` 字符串枚举/白名单，同步走 `ditto-contract-pipeline` 刷新快照与前端常量。
2. **`ditto ops migrate-lake-table-names` 离线免重拉原子迁移步骤**：
   - **前置门禁**：校验并独占获取 `${DITTO_STATE_ROOT}/runtime/.server.lock`（若 `org.ditto.workstation` 正在运行则 fail-closed 提示先停机），校验可用磁盘空间 $\ge 512\text{ MiB}$；
   - **阶段 1（无损拆表 Staging）**：读取既有 `lake/smart_money_events/pledge_margin/{year}.parquet`，按 `record_type == "margin"` 与 `record_type == "pledge"` 过滤并裁剪列，写出至临时 `.staging/` 下的 `eq/margin_daily/{year}.parquet` 与 `corp/equity_pledge_weekly/{year}.parquet`，核对 `margin_rows + pledge_rows == original_rows` 并计算 SHA-256；
   - **阶段 2（事务回滚日志 + 文件原子 `os.replace`）**：先写 `runtime/migrate_table_names_journal.json`，将全部 25 张单对单重命名表及阶段 1 拆分出的 2 张新表移动至新规范目录（若中途异常按 journal 逆向恢复原路径），清理已空的旧目录（如 `smart_money_events/`）；
   - **阶段 3（`lake_catalog.sqlite` 单事务迁移）**：在 `BEGIN IMMEDIATE` 事务内更新 `lake_generations`、`dataset_watermarks`、`ingestion_runs`、`dq_anomalies`、`historical_drift_log` 中的 `dataset_key` 与文件路径（将 `smart_pledge_margin` 的水位拆分为 `eq_margin_daily` 与 `corp_equity_pledge_weekly` 两条精确记录），同步迁移 `catalog/bootstrap_v2_checkpoint.json`；
   - **阶段 4（幂等与 Doctor 终验）**：若检测到已为新规范布局则幂等返回 `NOOP_ALREADY_MIGRATED`；迁移完成后自动内联运行 `DataLakeDoctorV2` 核对全部 27 表物理文件存在性、Schema、行数与 SHA-256 100% 一致（全程 **0 网络请求，耗时 `< 3s`**）。

---

## 细化执行任务与验证门禁

- [ ] **T1 · 拆分 `smart_pledge_margin` 为 `eq_margin_daily` 与 `corp_equity_pledge_weekly`**：按 D2 更新 `schemas.py`、`layout.py`、`query_service.py`（删除 `pledge_margin_composite`）、`_lake_v2_fetchers.py`、`capital_store.py`、`panel_builder.py` 与 `data_lake_waves.py`（`wave4` 只管 `eq_margin_daily`，`weekly` 只管 `corp_equity_pledge_weekly`）。
- [ ] **T2 · 全仓 `dataset_key` 与物理目录机械重命名**：按 D1 映射矩阵更新全部生产者、消费者、`signal_gate.py`、DQ YAML 绑定及测试套件（若影响 OpenAPI DTO 同步跑 `ditto-contract-pipeline`）；全文检索确保业务源码中 `smart_limit_list`、`smart_share_float`、`macro_cn_macro`、`equity_cyq_perf` 等旧标识符清零（仅保留迁移器旧名映射字典）。
- [ ] **T3 · 实现并单测 `ditto ops migrate-lake-table-names` 离线迁移器**：覆盖“正常 26→27 表迁移与拆表行数守恒”、“中途 IO 错误按 journal 全量回滚”、“重复执行幂等跳过”与“服务运行锁冲突 fail-closed”四组集成测试。
- [ ] **T4 · 合并发布后本机 3 秒无损停机切换**：停 `org.ditto.workstation` → 运行 `ditto ops migrate-lake-table-names` → 运行 `ditto data doctor` 校验 27/27 全绿 → 切新 release 重启服务并验证 `/readyz` 与 `/api/v1/system/data-health`。

- **必过门禁**：`task pit`、`task check-contract`、`task verify-push`、三轴独立审查零阻断、远端 `CI gate` + `Deep CI gate` 全绿合入 `main`、本机 `ditto data doctor` 27/27 全绿。
