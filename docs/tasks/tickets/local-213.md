# local-213 · Batch A（P0）：`smart_holder_trade` 端到端闭环、实盘 12 项 P0 一次性止血与“回测=实盘可得”可见性对齐

- 本地 ID：`local-213`
- 状态：T1.1–T1.11 全部实现并实机签收通过（T1.1–T1.10 已合入 `main@6d511539c`；T1.11 本机 2026 全 26 表 SLA 矩阵 26/26 全绿，待合入实盘边界修复 PR 后正式核销并解锁 `local-214`）
- 标签：`ready-for-agent`
- 负责人：未认领
- 父票：[local-212](local-212.md)
- 权威规范：[数据平台权威手册 v3.1](../../../packages/data/docs/data-manual.md) · [全栈命名、Schema、API 与深模块规范](../../architecture/naming-schema-and-api-standards.md)
- 证据归档：[2026-12-19 全 26 表实盘核验与交叉复核证据](../../evidence/2026-12-19-lake-v2-26-table-audit/README.md)
- 关联：[ADR 0020](../../adr/0020-point-in-time-by-business-time-only.md) · [ADR 0021](../../adr/0021-lean-two-tier-data-lake-and-quant-platform-simplification.md) · [ADR 0024](../../adr/0024-five-domain-storage-layout-three-sqlite-and-metadata-retirement.md) · [local-214](local-214.md)（下游）
- Blocked by：无
- 创建：2026-12-19 · 更新：2026-12-19
- GitHub 同步：无

## 目标与范围

一次性闭合全部已在 2026 正式数据湖中坐实的 **12 项实盘 P0 缺陷**（原 7 项 P0 + 交叉核验提级的 5 项实盘硬伤 + “回测可见 = 实盘 `20:15` Wave 2 可得”可见性对齐 + 股票与 ETF 统一物理涨跌停“接口优先 + 本地 `Decimal` 规则回填落库 + 双轨旁路互验”架构），完成 `smart_holder_trade` 跨栈端到端修复，并在合并发布后完成本机 2026 全 26 表数据湖止血重刷与核心列非空率（Non-Null SLA）矩阵验收。

---

## 详细技术设计规格

### D1 · `smart_holder_trade` 原生 6 列主键、三态阶段分类真值表与跨栈 DTO 契约

1. **Parquet Schema 与可空复合自然键**：
   - 在 `packages/data/src/ditto_data/lake/schemas.py` 与 `layout.py` 为 `smart_holder_trade` 增补：
     - `begin_date: pl.Date`（**允许为 `NULL`**，注册入 `NULLABLE_PK_COLUMNS["smart_holder_trade"] = frozenset({"begin_date"})`）
     - `close_date: pl.Date`（必填非空，过滤空值并记 `HOLDER_TRADE_MISSING_PK_DROPPED` 告警）
     - `cur_stage: pl.String`（可选展示/分类锚点列，兼容第三方代理网关偶发静默吞列）
   - 自然主键：`("instrument_id", "ann_date", "holder_name", "in_de", "begin_date", "close_date")`；增量合并与 `LakePartitionWriter` anti-join 统一启用 `join(..., nulls_equal=True)`，入湖前仅对**全部列逐字完全相等**的同页回显重复行去重，严禁按 4 列窄键删明细。
2. **单一权威阶段分类器（`packages/data/src/ditto_data/lake/holder_trade.py`）**：
   - `classify_holder_trade_stage(frame: pl.DataFrame) -> pl.DataFrame` 按严格优先级生成 `trade_stage: Literal["plan", "plan_summary", "actual"]`：

   | 优先级 | 命中条件 | 输出 `trade_stage` | 业务含义与消费策略 |
   | --- | --- | --- | --- |
   | **1** | `cur_stage` 非空且包含 `"预案"` 或 `"计划"` | `"plan"` | 预披露增减持计划（`change_vol` 为拟变动上限，未实际发生） |
   | **2** | `close_date > ann_date` | `"plan"` | 代理吞掉 `cur_stage` 时的确定性日期特征回退（截止日晚于公告日必为未来计划） |
   | **3** | 同 `(instrument_id, ann_date, holder_name, in_de)` 组内存在 $\ge 2$ 行，且当前行 `[begin_date, close_date]` 严格覆盖同组多条子明细区间，同时 (`after_share IS NULL` 或 (`after_share == 0` 且子明细含 `after_share > 0`)) | `"plan_summary"` | 减持计划期满结果公告中的区间汇总行（须与同公告分笔明细隔离，防 `2×` 重复累加） |
   | **4** | 其余全部记录（`close_date <= ann_date`） | `"actual"` | 已实际发生的增减持成交明细 |

   - **排雷窗口判定 `filter_active_reduction_risk(frame, as_of_date, lookback_days=30)`**：
     - 仅在已满足 `PRE_OPEN(next_trading_day(ann_date)) <= QueryClock` 的可见帧上运行；
     - `in_de.str.to_uppercase() == "DE"`；
     - 命中条件：`(trade_stage == "plan" & (as_of_date <= close_date) & (begin_date.is_null() | (begin_date <= as_of_date + 30d))) | (trade_stage == "actual" & (close_date >= as_of_date - 30d))`（`"plan_summary"` 不重复阻塞已过期计划）。
3. **跨栈 HTTP 契约与前端渲染键**：
   - 后端 DTO（`packages/application` / `apps/backend` 风险画像与市场日历响应）：股东增减持条目新增 `begin_date: date | None`、`close_date: date`、`trade_stage: Literal["plan", "plan_summary", "actual"]`；
   - `calendar_workspace.py` 事件唯一 ID 升级为：`f"holder_trade:{ts_code}:{ann_date.isoformat()}:{holder_key}:{in_de}:{begin_date.isoformat() if begin_date else 'na'}:{close_date.isoformat()}"`；
   - 前端 `instrument-meta-strip.tsx` 与 `instrument-fundamentals-view.tsx` 列表 `key` 同步纳入 `${begin_date ?? "na"}:${close_date}:${trade_stage}`，并在 UI 渲染“减持计划”与“实际减持”语义徽章。

### D2 · 板块码中文规范化 + 股票/ETF 物理涨跌停“接口优先 + 规则回填落库 + 双轨核验”

1. **板块码规范化映射（主档播种 + Wave 1 刷新 + `equity_daily` 构建同源）**：
   - 统一纯函数 `normalize_cn_equity_board(raw_market: str | None, ts_code: str) -> Literal["main", "chinext", "star", "bse"]`：
     - 显式映射：`{"主板", "中小板", "MAIN", "main"} -> "main"`、`{"创业板", "CHINEXT", "chinext"} -> "chinext"`、`{"科创板", "CDR", "STAR", "star"} -> "star"`、`{"北交所", "BSE", "bse"} -> "bse"`；
     - 代码前缀强校验兜底：`ts_code.endswith(".BJ") -> "bse"`，`ts_code.startswith(("688", "689")) -> "star"`，`ts_code.startswith(("300", "301", "302")) -> "chinext"`，其余 `.SH`/`.SZ` -> `"main"`；
     - 对齐 `tradable_mask.py` 与 `position_sizing.py` 中北交所枚举字符串为 `"bse"`。
2. **股票与 ETF 统一物理涨跌停 Schema**：
   - `equity_daily` 新增：`limit_source: pl.String`（取值 `"exchange" | "rule_fallback"`）；
   - `etf_daily` 新增物理持久化列：`up_limit: pl.Float64`、`down_limit: pl.Float64`、`limit_rule: pl.String`、`limit_source: pl.String`、`is_limit_up: pl.Boolean`、`is_limit_down: pl.Boolean`（与 `equity_daily` 保持完全同构的撮合/选股读取接口，消灭读时临时重算）。
3. **制度生效区间、哨兵清洗与双轨核验规则**：
   - **无涨跌幅哨兵清洗**：Tushare `stk_limit` 在新股上市无涨跌幅日会返回 `up_limit = 99999.99`（或 `>= 9999.0` 且 `up_limit / pre_close > 5.0`）。入湖时检测到该哨兵必须将 `up_limit = None`、`down_limit = None`、`is_limit_up = False`、`is_limit_down = False`、`limit_rule = "unrestricted"`。
   - **A 股历史分段制度表（驱动 `limit_rule` 标签、`2007` 前规则回填与 `2007+` 旁路互验）**：

   | 板块 (`board`) | 风险警示 (`is_st`) | 交易日期区间 (`trade_date`) | 首日/前 5 日新股规则 | 常规涨跌幅与 `limit_rule` | 最小报价单位 |
   | --- | --- | --- | --- | --- | --- |
   | `"main"` | `False` | `< 2023-04-10` | 首日 44% (`"ipo_44pct"`) | $\pm 10\%$ (`"main_10pct"`) | `0.01` 元 |
   | `"main"` | `False` | `>= 2023-04-10`（全面注册制） | 前 5 交易日无限制 (`"unrestricted"`) | $\pm 10\%$ (`"main_10pct"`) | `0.01` 元 |
   | `"main"` | `True` | **`< 2026-07-06`** | — | **$\pm 5\%$ (`"st_5pct"`)** | `0.01` 元 |
   | `"main"` | `True` | **`>= 2026-07-06`（2026 新规）** | — | **$\pm 10\%$ (`"main_st_10pct"`)** | `0.01` 元 |
   | `"chinext"` (`300/301/302`) | `False` / `True` | `< 2020-08-24` | 首日 44% | 非 ST $\pm 10\%$ (`"chinext_10pct"`)；ST $\pm 5\%$ (`"st_5pct"`) | `0.01` 元 |
   | `"chinext"` (`300/301/302`) | `False` / `True` | `>= 2020-08-24` | 前 5 交易日无限制 (`"unrestricted"`) | $\pm 20\%$ (`"chinext_20pct"`，创业板 ST 同步 20%) | `0.01` 元 |
   | `"star"` (`688/689`) | `False` / `True` | `>= 2019-07-22` | 前 5 交易日无限制 (`"unrestricted"`) | $\pm 20\%$ (`"star_20pct"`) | `0.01` 元 |
   | `"bse"` (`.BJ`) | `False` / `True` | 全区间 | 首日无限制 (`"unrestricted"`) | $\pm 30\%$ (`"bse_30pct"`) | `0.01` 元 |

   - **场内 ETF 双轨拼接（`etf_limit` + `Decimal('0.001')` 规则回填）**：
     - `trade_date >= 2019-06-26`：调用 Tushare **`etf_limit`**（15000 积分实测单日返回全市场 `2,256` 只 ETF，精确到 `0.001` 元并原生覆盖除息/折算日参考价），写入 `limit_source = "exchange"`；
     - `trade_date < 2019-06-26`（或 `etf_limit` 极个别漏行）：按 `etf_price_limits.py` 跟踪科创/创业板指数的 20% ETF（`>= 2020-08-24` / `2019-07-22`）取 `0.20`、北证 ETF 取 `0.30`、其余取 `0.10`，以 `Decimal(str(pre_close)) * (1 ± pct)` `ROUND_HALF_UP` 至 `0.001` 元写入 Parquet，标 `limit_source = "rule_fallback"`；
     - **双轨旁路互验**：在 `stk_limit` / `etf_limit` 覆盖期内，逐行对比 `|up_limit_exchange - up_limit_rule|`，若偏离 `> 1 tick` 且当日无分红除权记录、非新股前 5 日/复牌无限制日，登记 `PRICE_LIMIT_RULE_DIVERGENCE` L3 稽核异常（不阻断入湖）。

### D3 · “未知 ≠ 否（Unknown ≠ False）”三态防呆与伴随表覆盖率硬门禁

1. **`is_st` 三级确定性回退链**：
   - 首选：`stock_st(trade_date)`（`2016+` 官方每日风险警示名录）；
   - 二级回退（`trade_date >= 2016-01-01` 且当日 `stock_st` 空返回/未覆盖）：自动调用单次批量备份接口 **`bak_basic(trade_date)`** 提取当日快照 `name` 判定 `"ST" in name.upper()`，并写入 `STOCK_ST_FALLBACK_ACTIVATED` L3 告警；
   - 三级历史回退（`trade_date < 2016-01-01` 或 `bak_basic` 亦未覆盖）：强制调用 `namechange` 左闭右开区间 `start_date <= trade_date < end_date` 重建当日真实历史简称判定 ST，**彻底禁止将未覆盖交易日默认填为 `is_st = False`**。
2. **伴随表逐日覆盖率 fail-closed 门禁**：
   - `fetch_equity_daily_dates` 在拼装完 `daily + adj_factor + stk_limit` 后，对当日有成交行（`volume > 0`）统计：
     - `adj_factor` 非空率必须 `>= 0.99`（全历史）；
     - 非 `"unrestricted"` 行的 `up_limit` 非空率必须 `>= 0.99`（`trade_date >= 2007-01-04`）；
     - 任一低于 `99%` 立即抛 `CompanionCoverageError` 阻断写入，杜绝半残宽表落盘。
3. **排雷掩码依赖表水位守卫**：
   - `panel_builder.py` 在计算 `exclude_recent_holder_reduce_30d`、`exclude_earnings_warning`、`exclude_recent_unlock` 前查询 `StateControlStore`：若目标数据集从未成功入湖、物理行数为 `0` 或状态为 `failed`，在严格模式抛 `DatasetNotReadyError`、在信号生成模式将该表加入 `EodSignalPackageV3.degraded_datasets` 并跳过伪安全布尔掩码。
4. **L1 强类型 `strict=True`、枚举域守卫、`base_share` 万股换算与防恶化静态门禁**：
   - 将 `schemas.py` `validate_and_align_frame` 中的 `.cast(dtype, strict=False)` 升级为 **`strict=True`（或精确统计转型新增空值并触发 L1 拒写）**，严禁将上游脏字符串静默吞为 `NULL`；
   - 为核心枚举列（`board ∈ {"main","chinext","star","bse"}`、`statement_type ∈ {"income","balance","cashflow"}`、`adj_status`、`limit_type`、`in_de`）增加 L1 允许值集合校验；
   - Tushare `dividend.base_share` 原始单位为**万股**，在 `_lake_v2_fetchers.py` 入湖时补齐 **`× 10_000.0`** 换算为股；
   - 在 `tooling/quality/package_hygiene.py` 同步上线 Phase G0 防恶化静态门禁（锁死未继承 `DittoError` 的存量异常白名单只减不增，阻断新建 `*_v2` / `*_v3` 模块文件）。

### D4 · 财报冷启动 2 年基期自动预拉与核心列非空率（Non-Null SLA）门禁

1. **财报冷启动 8 季热身窗口**：
   - `LakeV2Runtime.bootstrap(start_year=Y, end_year=E)` 在拉取 `equity_financial_raw`（三表 `*_vip` + `fina_indicator_vip`）前，自动将报告期列表向左扩展 2 个完整财年：`periods = [f"{yr}{q}" for yr in range(max(2007, Y - 2), E + 1) for q in ("0331", "0630", "0930", "1231")]`；
   - 因此无论是单年回补 `2026`（自动预拉 `2024–2025`）还是全史回补 `2010`（自动预拉 `2008–2009`），`financial_ttm.py` 计算首年 Q1 TTM（`YTD_Q1 + FY_{t-1} - YTD_{t-1,Q1}`）与 8 季度盈利稳定性时均具备 100% 完备基期。
2. **核心列预期非空率门禁（`EXPECTED_NON_NULL_SLAS`）**：
   - 在 `packages/data/src/ditto_data/quality/lake_dq_gate.py` 与 `packages/application/src/ditto_application/processes/ingestion/doctor_v2.py` 注入声明式非空率契约表（对齐 [26 表审计证据 SLA 矩阵](../../evidence/2026-12-19-lake-v2-26-table-audit/README.md)）：
     - 例如：`equity_financial_ttm`（上市满 2 年标的 `revenue_ttm`, `net_profit_ttm` $\ge 0.85$）、`equity_daily`（交易行 `adj_factor`, `up_limit` $\ge 0.99$）、`equity_moneyflow`（交易行 `net_amount_rate` $\ge 0.99$）、`smart_limit_list`（涨停行 `fd_amount` $\ge 0.95$）；
     - 低于下限时自动触发 Tier 2 降级/Doctor 失败告警，彻底封死“表行数正常但关键列 100% NULL”的静默盲区。

### D5 · “回测可见 = 实盘 `20:15` 可得” `LakeQueryService` 槽位矩阵与 FRED 无伪版本状态机

1. **`LakeQueryService` 可见性谓词精确变更**：
   - `financial_ann_date`：`eff_ann = coalesce(f_ann_date, ann_date)` → 仅当 `clock >= PRE_OPEN(next_trading_day(eff_ann))` 时可见（淘汰 `POST_CLOSE(eff_ann)`）；
   - `event_ann_date`：公告锚点 `A`（分红实施行取 `imp_ann_date`）→ 仅当 `clock >= PRE_OPEN(next_trading_day(A))` 时可见；
   - `etf_daily_composite`：行情与涨跌停列在 `POST_CLOSE(trade_date)` 可见；**境内 ETF 的 `unit_nav`、`accum_nav`、`nav_premium_rate` 以及全部 ETF 的 `fund_share`、`share_change_1d`、`est_net_flow_cny` 在 `POST_CLOSE(trade_date)` 统一掩码置 `NULL`，直至 `PRE_OPEN(next_trading_day(nav_available_date / trade_date))` 方才暴露**；
   - `index_valuation`：`visibility_rule` 由 `post_close_trade_date` 切换为 `next_pre_open_trade_date`。
2. **货基 ETF 溢价率、申万 PIT 行业资金流与中债波次解耦**：
   - **货基 ETF**：当 `etf_category == "money_market"`（或 `50.0 <= close <= 150.0` 且 `0.5 <= unit_nav <= 2.0`）时，若 `abs(unit_nav * 100.0 - close) / (unit_nav * 100.0) < 0.05`（如场内实时申赎百元报价货基 `511990.SH`/`511880.SH`），按 `close / (unit_nav * 100.0) - 1.0` 计算真实微小折溢价率；对净值恒定 `1.0000` 无二级折溢价语义的摊余成本货基异常偏离直接置 `nav_premium_rate = None`。
   - **`equity_moneyflow.net_amount_rate` 与 `eq.industry_net_amount`**：入湖时以 `net_amount / total_turnover_amount`（关联当日 `daily.amount` 或四档买卖均值）填充真实小数 `net_amount_rate`；`panel_builder._attach_industry_flow` 废除同花顺行业字符串连接，直接对当日可见 `ref_industry_member`（申万 `l1_code`）分组汇总 `sum(net_amount) / sum(amount)`。
   - **中债 `wave1` 解耦与周六截断**：`wave1 (17:30)` 拉取当日中债为空时，若有 `prior_frame` 则顺延不报错，若冷启动无 `prior_frame` 则返回 `optional_skip`（绝不置 `wave1` 为 `failed`），留待 `wave3 (22:15)` 正式入湖；非交易日或 `weekly` 波次调用 `_fetch_cn_macro_day` 时强制 `effective_target = calendar.prev_or_same_open_date(target_date)`，严禁生成 `obs_date = 周六` 的顺延记录。
3. **FRED `vintagedates` 无伪版本同步状态机**：
   ```text
   for ind in FRED_INDICATORS:
     if ind.need_pit:
       new_vintages = fred.get_vintage_dates(ind.series_id, realtime_start=last_sync_date)
       if new_vintages:
         full_df = fred.get_observations(ind.series_id, output_type=1,
                                         realtime_start="1776-07-04", observation_start="1990-01-01")
         us_fred_table = replace_indicator_partition(us_fred_table, ind.code, full_df)
     else:
       recent_df = fred.get_observations(ind.series_id, output_type=1,
                                         realtime_start="1776-07-04", observation_start=target_date - 60d)
       us_fred_table = upsert_by_pk(us_fred_table, recent_df, pk=("indicator_code", "obs_date", "realtime_start"))
   ```
   - 读侧 `LakeQueryService` 对全部指标过滤 `first_cn_trading_day_after(max(obs_date, realtime_start)) <= clock.as_of_date` 后，统一按 `(indicator_code, obs_date)` 排序取最大 `realtime_start` 最后一行去重；
   - **FRED 百分比序列入湖 `0..1` 小数量纲统一**：对 `FRED_INDICATORS` 中全部 `unit == "%"` 的利率/通胀/失业率/增速序列（如 `DGS10`、`UNRATE`、`SOFR`、`EFFR`、`T5YIFR`），在 `fred/adapters/macro.py` 入湖转换时统一执行 **`value * 0.01`** 并记录规范量纲 `unit = "decimal_rate"`（与 `macro_cn_macro` 及数据手册第 1.2 节完全对齐，彻底消除 `macro.us_10y` 与 `macro.cn_10y` 100 倍量纲撕裂）。

---

## 细化执行任务与原子验收清单

### T1.1 · `smart_holder_trade` 数据层 6 列主键与原生保真入湖
- [x] 修改 `packages/data/src/ditto_data/sources/tushare/adapters/smart_money_v2.py`：`fetch_holder_trade` 请求字段增补 `begin_date,close_date,cur_stage`，更新 `_HOLDER_TRADE_SCHEMA`。
- [x] 修改 `packages/data/src/ditto_data/lake/layout.py` 与 `schemas.py`：主键更新为 6 列，将 `begin_date` 加入 `NULLABLE_PK_COLUMNS["smart_holder_trade"]`，确认增量写入 anti-join 开启 `nulls_equal=True`。
- [x] 修改 `packages/data/src/ditto_data/services/_lake_v2_fetchers.py`（`fetch_smart_holder_window`）与 `lake_v2_runtime.py`：接入 `_normalize_ts_codes_with_aliases`、过滤空必填键并计数、仅去逐字完全重复行、将 `smart_holder_trade` 加入 `_DEFAULT_BOOTSTRAP_DATASETS`。
- **完成判据**：注入同一股东同日“1 条减持计划（`begin_date=NULL`）+ 2 条分日实际成交”及同页重复行样本，L1 校验 0 拒写，落盘精确保留 3 条业务行。

### T1.2 · `smart_holder_trade` 权威阶段分类、跨栈契约与前端渲染闭环
- [x] 新建 `packages/data/src/ditto_data/lake/holder_trade.py`：实现 `classify_holder_trade_stage`（按 D1 四级真值表）与 `filter_active_reduction_risk`。
- [x] 更新 `capital_store.py`、`packages/features/src/ditto_features/panel/panel_builder.py`、`calendar_workspace.py`、`instrument_risk_profile.py`、`today_summary.py`。
- [x] 更新 HTTP DTO（`models/markets_v2.py` / `api/routes/instrument_risk.py`），严格按 `ditto-contract-pipeline` 顺序执行 OpenAPI 导出 → Web schema/transport 生成 → 更新 `apps/web` 中 `instrument-meta-strip.tsx` 与 `instrument-fundamentals-view.tsx` 唯一 `key` 及阶段徽章。
- **完成判据**：`task check-contract` 全绿；前端 Vitest 渲染同股东同日多事件 0 React duplicate-key warning；`plan_summary` 绝不被重复统计。

### T1.3 · 板块码中文规范化 + 股票/ETF 物理涨跌停双轨落库（含 `2026-07-06` 主板 ST 10% 与 `etf_limit`）
- [x] 在 `packages/data` 落地单一权威 `normalize_cn_equity_board`，串联主档播种、Wave 1 主档刷新与 `fetch_equity_daily_dates`；拉齐 `tradable_mask.py` 与 `position_sizing.py` `"bse"` 枚举。
- [x] 更新 `schemas.py`：为 `equity_daily` 新增 `limit_source`，为 `etf_daily` 新增 `up_limit`、`down_limit`、`limit_rule`、`limit_source`、`is_limit_up`、`is_limit_down`。
- [x] 实现 D2 股票涨跌停分段规则与哨兵清洗（`up_limit >= 9999.0` → `"unrestricted"`；`>= 2026-07-06` 主板 ST → `"main_st_10pct"`；补 `302`/`689` 前缀；`<2007` 规则回填）。
- [x] 在 Tushare ETF 适配器新增 `fetch_etf_limit`（`etf_limit`，页宽 `5000`），在 `fetch_etf_daily_dates` 实现 `2019-06-26+` 接口优先 + `<2019-06-26` `Decimal('0.001')` 规则回填 + 重叠窗口逐行双轨互验（偏离 `> 1 tick` 记 `PRICE_LIMIT_RULE_DIVERGENCE`）。
- **完成判据**：单测覆盖 `2026-07-01`（主板 ST 5%）与 `2026-07-09`（主板 ST 10%）、新股 `99999.99` 哨兵、`2018` vs `2026` ETF 物理涨跌停落盘及双轨互验告警。

### T1.4 · “未知 ≠ 否”三态防呆（`stock_st` → `bak_basic` → `namechange`）与伴随表覆盖率硬门禁
- [x] 修改 `_attach_stock_st_flags`：未覆盖交易日在 `2016+` 自动回退 `bak_basic(trade_date)`（记 L3 告警），在 `<2016` 或仍缺失时强制回退 `namechange` 半开区间 PIT 判定。
- [x] 在 `fetch_equity_daily_dates` 增加交易行 `adj_factor >= 99%` 与受限行 `up_limit >= 99%` 硬门禁。
- [x] 在 `panel_builder.py` 增加排雷依赖表水位/非空表守卫；将 `schemas.py` `validate_and_align_frame` 升级为 `strict=True` 强转型 + 核心枚举值域 L1 校验；在 `package_hygiene.py` 上线 `DittoError` 继承白名单棘轮与禁新增 `*_v2/*_v3` 模块静态检查。
- **完成判据**：模拟 `stock_st` 返回 0 行时 ST 标的仍被准确识别为 `is_st=True`；`adj_factor` 半截返回或枚举列注入非法中文/脏数字串时写入被 L1 fail-closed 拦截；`smart_holder_trade` 空表时排雷掩码显式报错/降级而不静默放行。

### T1.5 · 财报冷启动 `[start_year - 2, start_year - 1]` 8 季预拉与 Non-Null SLA 门禁
- [x] 修改 `lake_v2_runtime.py` 与 `_lake_v2_extended_fetchers.py`：冷启动自动前置拉取 `start_year - 2` 起 8 个基期报告期并馈入 `financial_ttm.py`。
- [x] 在 `lake_dq_gate.py` 与 `doctor_v2.py` 落地 `EXPECTED_NON_NULL_SLAS` 校验器。
- **完成判据**：仅执行单年 `start_year=2026` 冷启动测试时，`2024–2025` 基期自动预拉，`2026` Q1 `revenue_ttm`/`net_profit_ttm`/8Q 稳定性列非空率达标；人为注入全空 `revenue_ttm` 分区时 Doctor 与 DQ 门禁立即标红拦截。

### T1.6 & T1.7 · 财务/预减/质押量纲、货基 ETF 溢价率与申万 PIT 行业资金流修复
- [x] 对齐资产负债表 `statement_type="balance"`（读侧兼容 `"balancesheet"`）+ L1 枚举校验；`_EARNINGS_SEVERE_DROP_PCT = -0.50`；`pledge_ratio * 0.01` 小数入湖、路由层转百分比；**修复 `ref_dividend.base_share * 10_000.0` 万股转股**；货基 ETF 百元报价溢价率按 D5 规则归一。
- [x] 修复 `equity_moneyflow.net_amount_rate` 真实计算；重构 `panel_builder._attach_industry_flow` 基于当日申万 PIT 归属聚合个股 `net_amount`。
- **完成判据**：资产负债表查询返回非空；预减 `-60%`（湖值 `-0.60`）准确触发剔除；质押率落盘 `0..1` 且 DQ 0 误告警；货基 ETF `|nav_premium_rate| < 0.02` 或 `None`；`eq.industry_net_amount` 31 个申万一级行业 100% 匹配非空。

### T1.8 ～ T1.10 · `PRE_OPEN` 可见性收紧、中债解耦、DQ 规则修正与 FRED `vintagedates` 无伪版本同步
- [x] 修改 `query_service.py` 与 `layout.py`：将公告类、境内 ETF 净值/当日溢价率与 `index_valuation` 统一收紧为 `PRE_OPEN(next_trading_day)`；更新 `@pytest.mark.pit` 套件。
- [x] 修改 `_fetch_cn_macro_day`：`wave1` 无中债时优雅顺延或 `optional_skip`；非交易日/`weekly` 将中债目标日截断至 `prev_or_same_open_date`。
- [x] 更新 `stock_daily.yml`、`etf_daily.yml`、`index_daily.yml` 成交额区间（`etf_daily`/`index_daily` `[low*vol*0.99, high*vol*1.01]`，`stock_daily` T1.11 实盘对齐北交所大宗交易折溢价放宽至 `[0.95, 1.05]`）与板块涨跌幅/零成交豁免规则。
- [x] 重构 FRED 适配器与 `macro_regime.py`：全序列真实 `realtime_start`、**全部 `%` 计价序列入湖统一乘 `0.01` 存 `decimal_rate` 小数**、`vintagedates` 门控 `1776-07-04` 未截断替换、读侧全序列按 `(indicator_code, obs_date)` 最新版本去重、增补 `T5YIFR`/`INDPRO`/`RSAFS`（不加 `CBBTCUSD`/`CBETHUSD`）并补充 H.15 / H.4.1 / H.10 `@pytest.mark.pit` 回归测试。
- **完成判据**：`task pit` 全绿（验证 `POST_CLOSE(D)` 不可见 `D` 日公告/境内 ETF 净值/`index_valuation`，`PRE_OPEN(D+1)` 立即可见；FRED 增量同步不产生窄窗伪版本且 `NFCI` 零重复行）。

### T1.11 · 合并发布后的本机 2026 数据湖全量止血与 26 表 SLA 矩阵签收（合并后执行）
- [x] 合并 PR-A 后构建切换本机 `org.ditto.workstation` 至新 `main` release；
- [x] 执行 `2024–2025` 财报基期补拉与 `2026` `equity_financial_ttm` 重建（核验 `revenue_ttm`/`net_profit_ttm` 非空率 $\ge 90\%$）；
- [x] 重刷/原地修复 2026 `instrument_master.board`、`equity_daily`、`etf_daily`（含 `etf_limit` 物理列与货基溢价率）、`smart_pledge_margin`、`equity_moneyflow`、`macro_us_fred`、`macro_cn_macro`（清除周六伪顺延行）；
- [x] 全量补跑 2026 此前缺失/残缺的 6 张表（`smart_holder_trade`、`smart_top_list_inst`、`smart_industry_flow`、`equity_cyq_perf`、`smart_holder_number`、`index_valuation`），运行 `ditto data doctor`、跨波次信号门评估与 `ditto ops backup-workstation --profile core`。
- **完成判据**：[26 表覆盖与核心列非空率 SLA 矩阵](../../evidence/2026-12-19-lake-v2-26-table-audit/README.md) 26/26 全绿，`/api/v1/system/data-health` 退出严重告警，Tier 1 信号门全绿且 Tier 2 零降级。

---

## 授权边界与验证门禁

- **授权说明**：T1.1–T1.10 为代码、契约、DQ 规则与测试变更；T1.11 涉及本机真实数据湖写入与常驻服务发布切换，在 PR-A 合并后执行。
- **必过本地与远端门禁**：`task pit`、`task check-contract`、`task verify-push`、三轴独立审查（Standards / Spec / Correctness）零阻断、远端 `CI gate` + `Deep CI gate` 全绿合入 `main`、T1.11 实机矩阵签收通过后解锁 [local-214](local-214.md)。

---

## 交接记录

### 2026-12-19 · T1.1–T1.10 代码/契约/测试交付完成（同批含 `local-169`）
- **分支**：`codex/local-213-batch-a-lake-v2-p0`（基线 `main@9a80db860`）
- **已完成**：T1.1–T1.10 全部代码、OpenAPI 契约与 Web 生成物、三轴独立审查（Standards / Spec / Correctness）修复与回归测试，以及同批微修复 `local-169`。
- **本地验证**：`task fmt-check`、`task lint`、`task type-all`、`task arch-check`、`task harness-validate`、`task harness-test`（71/71）、`task tooling-test`（112 Python + 2 Node）、`task check-contract`、`task web-quality`、`task pit`（430/430）及 `task verify-push -- --full`（含 9/9 system E2E 车道）全部通过。
- **未决项**：待 PR 合并到 `main` 后，执行 **T1.11**（切换本机 `org.ditto.workstation` release、执行 2024–2025 财报基期补拉与 2026 全 26 表止血重刷、通过 26 表 SLA 矩阵与核心热备签收），签收后关闭本票并解锁 [local-214](local-214.md)。

### 2026-12-19 · T1.11 本机 2026 全 26 表止血签收与 4 项实盘边界修复
- **分支**：`codex/local-213-t1-11-live-fixes`（基线 `main@6d511539c`）
- **发布切换**：已在 `~/.local/share/ditto/releases/6d511539c` 完成锁环境构建、生产前端产物构建、DQ 规则同步与 `org.ditto.workstation` LaunchAgent 切换。
- **实盘 4 项根因修复（T1.11 实机暴露）**：
  1. FRED `/series/observations` 服务端硬顶 2,000 个 vintage dates（日频 `DGS1`/`DGS10` 等 >5,000 vintages 传 `1776-07-04` 触发 HTTP 400）：在 `fred/client.py` 识别 `FredVintageLimitExceededError` 并对所有错误详情中的 `api_key` 脱敏；在 `fred/adapters/macro.py` 命中上限时先因果收窄至 `max(realtime_start, start_date)`，超长多十年窗口则按 `/series/vintagedates` 1,800 分片并合并边界承接行，零伪版本；
  2. `smart_holder_number` 上游 `stk_holdernumber` 含 `0.18%`（134/73,411）空 `holder_num` 占位行：在 `fetch_smart_holder_window` 过滤缺失必填键/空 `holder_num` 并按主键去重；
  3. `BusinessChecker` 假阳性：`_count_ratio_violations` 豁免 `limit_rule == "unrestricted"` 新股无涨跌幅日（消除 108 条 IPO 误报）；`_check_positive` 与 `_check_ohlc_consistency` 对零成交日（`volume == 0`）豁免交易所上报的 `open/high/low = 0.0`（保留 `close > 0` 强约束，消除 101 条零成交 ETF 误报）；
  4. `config/default/dq_rules/stock_daily.yml` 成交额区间由 `[0.99, 1.01]` 调整为 `[0.95, 1.05]`，容忍含北交所大宗交易折溢价单笔日线（`920553.BJ` `2026-11-05` VWAP/low = `0.9701`）。
- **2026 本机数据湖 26/26 实机验收证据**：
  - `instrument_master.board`：`main=3,488 / chinext=1,454 / star=623 / bse=365`（0 中文板块、0 缺失）；
  - `equity_financial_raw`：`2024 (49,610) / 2025 (68,633) / 2026 (72,037)`；`equity_financial_ttm`：`67,317` 行，2026 `revenue_ttm=99.09%`、`net_profit_ttm=99.16%`、`roe_ttm=98.31%`；
  - `equity_daily`：`1,288,481` 行（233 交易日，`main ST >= 2026-07-06` 16,438 行 100% `main_st_10pct`）；`etf_daily`：`373,320` 行（`etf_limit` 100% `"exchange"`，货基 2,951/2,952 行 `< 0.02`，唯一 `0.02155` 为 `511660.SH` `2026-05-27` 真实收盘 `102.155` 二级市场溢价，彻底消除 9,900% 伪溢价）；
  - `equity_moneyflow`：`1,243,837` 行（`net_amount_rate` 非空 `99.97%`）；`smart_pledge_margin`：`1,126,964` 行（`pledge_ratio` 最大 `0.8129`）；`ref_dividend`：`5,035` 行（`base_share` 中位数 `457,865,790` 股）；
  - `macro_us_fred`：`10,673` 行（全 **60** 项序列，`DGS10` 已转 `decimal_rate`，`LakeQueryService` 读回 0 重复）；`macro_cn_macro`：`1,259` 行（0 条 `chinabond_carry_forward` 周六伪顺延行）；
  - 6 张补跑表：`smart_holder_trade` `22,161` 行（`actual=18,793 / plan=3,188 / plan_summary=180`）、`smart_holder_number` `73,277` 行、`smart_top_list_inst` `170,012` 行、`smart_industry_flow` `20,970` 行、`equity_cyq_perf` `1,285,757` 行、`index_valuation` `1,398` 行；
  - `ditto data doctor`：`ok: true`（6/6 `pass`，28 个 Parquet 文件 0 错，26/26 `ready`，0 open anomalies，0 Non-Null SLA 违规）；
  - 跨波次信号门（`2026-12-18`）：`can_trigger=True`，`blocked_tier1_datasets=()`，`degraded_tier2_datasets=()`；
  - `ditto ops backup-workstation --profile core`：`completed`（`ditto-core-20261219T142746535029Z.tar.gz`）；
  - `http://127.0.0.1:8100/api/v1/system/data-health`：`overall_status: "healthy"`，`affected_uses: []`，5/5 工作面全部 `ready`。
- **下一步**：合入本批 4 项实盘修复 PR 后，将本机 release 工作树切换至新 `main` SHA 即可正式核销 `local-213` 并启动 [local-214](local-214.md)。
