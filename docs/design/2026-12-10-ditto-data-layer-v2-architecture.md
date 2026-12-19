# Ditto 数据层 v2 完整架构与运行规格

> **日期**：2026-12-10（**2026-12-19 实盘审计与 ADR 0024 对齐修订**）
> **状态**：Accepted（存储五域与三纯净 SQLite 裁决见 [ADR 0024](../adr/0024-five-domain-storage-layout-three-sqlite-and-metadata-retirement.md)，业务时间 PIT 见 [ADR 0020](../adr/0020-point-in-time-by-business-time-only.md)，精益数据湖见 [ADR 0021](../adr/0021-lean-two-tier-data-lake-and-quant-platform-simplification.md)；**Tushare 15000 积分接口选型、`<domain>_<entity>_<grain>` 表契约、双时相 PIT 矩阵与 `2010` 全史范围权威规范见 [数据平台权威手册 v3.0](../../packages/data/docs/data-manual.md)**，26 表加固批次见 [local-212..217](../evidence/734-local-handoff/local-tickets/local-212.md)）
> **参考实测史**：[2026-12-19 全 26 表实盘核验证据](../evidence/2026-12-19-lake-v2-26-table-audit/README.md) · [Tushare 接口坑全清单](../data/tushare-interface-pitfalls.md) · [财报与 ETF 份额增量实跑](../research/2026-12-04-ditto-tushare-incremental-coverage.md)

---

## 1. 中国 10 年期国债收益率调研结论与接入设计

1. **Tushare 现状核验**：Tushare Pro 的 `yc_cb`（中债国债收益率曲线，`doc_id=201`）属于脱离常规 15,000 积分体系的独立付费接口，项目历史实测（[Tushare 坑清单](../data/tushare-interface-pitfalls.md)与集成测试）已确认当前代理返回 `403`。
2. **统一可插拔接口 `CnBondYieldProvider`**（输出 `CN_BOND_YIELD_1Y / 2Y / 5Y / 10Y / 30Y`，单位小数与百分比口径归一）：
   - **主源（免费日频）**：中债登/中国货币网官方收盘收益率曲线（工作日约 17:30 发布）或东方财富中美国债收益率同源 JSON（~30 行纯 `httpx`，日频回溯至 2002 年，10 年 <200KB）；
   - **可配置切换源**：保留既有 `TushareBondYieldAdapter` (`yc_cb`)，未来若开通权限可单行配置切回；
   - **低频交叉校验源**：FRED 月频 OECD `IRLTLT01CNM156N`（仅作历史极端值核对，不冒充日频）。

---

## 2. 统一时空模型：双时相业务时间 PIT（Two-Phase Business-Time PIT）

### 2.1 逻辑查询时钟

全系统（Web 晚间图表、盘后选股、因子评估、策略信号、手工仓位测算、Paper 执行、向量化与事件回测）统一使用唯一查询时钟 **`QueryClock(as_of_date: date, phase: Phase)`**，彻底消灭 `local-161` 取得时间裂脑、`local-165` `released=True` 特例补丁与 `local-152` 财报双重滞后：

- **`PRE_OPEN(D)`（交易日 $D$ 盘前，等价于北京时间 `D 09:00`）**：可见截至 $D-1$ 交易日收盘及之前公布的全部信息 + $D-1$ 晚间至次晨 `09:00` 前到件的上市公司公告、境内 ETF 净值、宽基自算估值、隔夜海外市场/FRED 全序列、T-1 两融与 ETF 份额。严禁可见 $D$ 日行情或 $D$ 日公告。
- **`POST_CLOSE(D)`（交易日 $D$ 盘后决策点，对齐实盘 `D 20:15` Wave 2 可得边界）**：可见 $D$ 日 `15:00` 已收盘并在 `20:15` 前稳定就绪的完整行情/复权/涨跌停/估值/分档资金流/筹码/触板榜/龙虎榜/申万全层级行业指数/股指期货贴水/中债日频曲线。**凡晚于 `20:15` 才持续更新或次晨发布的品种（全部无时分秒上市公司公告、官方 `20:30` 更新的境内 `fund_nav`、晚间自算 `index_dailybasic`）一律收紧至 `PRE_OPEN(next_trading_day)` 可见**，确保回测可见绝不早于实盘 `20:15` Wave 2 可得。盘后信号严格于 $D+1$（`open`/`vwap`/`close`）执行。

### 2.2 全数据集 PIT 可见性规则总表

| 数据集族 | 业务时间锚 | 供应商常规发布时间（北京时间） | 落库可见规则（`available_slot`） | 覆盖与容错策略 |
|---|---|---|---|---|
| **A 股日线/复权/涨跌停/停牌/ST/`daily_basic`** | `trade_date = D` | $D$ 日 15:30–17:00 | `POST_CLOSE(D)` | 最新值覆盖；`stock_st` 缺失回退 `bak_basic`/`namechange`（禁盲填 `False`）；异常复权标 `adj_status` 隔离 |
| **微观资金与打板日频（`moneyflow`/`cyq_perf`/`limit_list`/`top_inst`/`industry_flow`）** | `trade_date = D` | $D$ 日 17:30–19:30 | `POST_CLOSE(D)` | 最新值覆盖；开市日分交易所覆盖率 `<85%` 判 `EMPTY_SUSPECT` |
| **ETF 日线、复权与物理涨跌停（`etf/daily` 行情列）** | `trade_date = D` | $D$ 日 16:00–17:00 | `POST_CLOSE(D)` | 按 `etf_basic(L/D/P)` 过滤 LOF；`etf_limit`（`2019-06-26+`）+ 本地 `0.001` 规则回填物理落库 |
| **ETF 净值（`fund_nav`）与指数晚间估值（`index_valuation`）** | `nav_date` / `trade_date = D` | 境内净值：$D$ 日 `20:30+`（晚于 Wave 2）；跨境 QDII：$D+1/D+2$ 公告 | **境内净值与 `index_valuation`：`PRE_OPEN(next_trading_day(D))`**；跨境 QDII：`PRE_OPEN(next_trading_day(max(ann_date, offset_trading_days(nav_as_of_date, lag))))` | Wave 4 重读按字段非空 `coalesce` 防覆写；货基百元报价归一 |
| **两融 (`margin*`)、ETF 份额 (`etf_share_size`/`fund_share`) & 周频质押 (`pledge_stat`)** | `trade_date = D` | 两融/份额：**$D+1$ 早 08:30**；质押：周末/周一 | **`PRE_OPEN(next_trading_day(D))`**（对 `POST_CLOSE(D)` 严格不可见） | 严格遵守交易所 T+1 盘前与中登周报披露事实 |
| **财报三表 + 财务核心指标（`financial_raw`/`financial_ttm`）** | `eff_ann = coalesce(f_ann_date, ann_date)` | 公告日 $A$ 晚间持续上传 | **`PRE_OPEN(next_trading_day(eff_ann))`**（对齐 [ADR 0020](../adr/0020-point-in-time-by-business-time-only.md)） | 含 `report_type` `1/4/5`；重述字段级非空 `coalesce`；**禁按 `update_flag` 过滤删季报** |
| **事件披露类（`forecast`/`express`/`fina_audit`/`share_float`/`repurchase`/`holder_number`/`holder_trade`/`dividend`）** | `ann_date = A`（分红实施取 `imp_ann_date`） | 公告日 $A$ 晚间为主 | **`PRE_OPEN(next_trading_day(A))`**；排雷掩码对未初始化空表 fail-closed/显式降级 | 同业务键保留原生多笔明细（如 `holder_trade` 6 列主键） |
| **指数成分权重 (`index_weight`) & 申万行业 (`industry_member`)** | 权重 `obs_date`；行业 `[effective_from, effective_to)` | 月末快照 / 生效区间 | 权重 `PRE_OPEN(next_trading_day(obs_date))` 前向填充；行业半开区间 `effective_from <= D < effective_to` | 去重优先保留 `effective_to IS NULL` 当前生效行 |
| **A 股宽基、申万一/二/三级（`sw_daily` 439 指数）、中债曲线、股指贴水（`IF/IC/IM/IH`）** | `trade_date = D` | $D$ 日 16:00–18:00 | `POST_CLOSE(D)` | `fut_mapping` 到期当日 `days_to_expiry=0` 防除零；中债 `17:30` 未出不阻塞 Wave 1 |
| **全球指数（`index_global`）、外汇贵金属 & FRED 全部序列（含修订指标与 H.15/H.4.1/H.10 日周频）** | 海外交易日 / **真实 ALFRED `realtime_start = R`** | 欧美收盘或美东发布（如 H.15 次日 16:15 ET） | **`PRE_OPEN(first_cn_trading_day > R)`**（全序列按 `(indicator_code, obs_date)` 取截止时点最新 `realtime_start` 去重） | `vintagedates` 门控 + `output_type=1` `1776-07-04` 未截断原子替换，杜绝窄窗伪版本 |
| **中国宏观（PMI/CPI/PPI/M1/M2/社融/GDP/SHIBOR/LPR）** | 优先 **`cn_schedule.publish_date = P`**（无则 `period_end + 经验滞后`） | 国家统计局/央行官方日程 | **`PRE_OPEN(next_trading_day(P))`**（回退滞后：PMI `+1d`、CPI/PPI `+12d`、M1/M2/社融 `+15d`、GDP `+20d`） | 标注 `2025-01` M1 新口径断点；禁止非交易日写入中债伪顺延行 |

### 2.3 核心派生契约

1. **PIT 财务单季与 TTM 构建器（`financial_ttm.parquet`）**：
   - 去重合并时对所有数值列执行 `coalesce(latest, previous_non_null)`，防止晚到 `NULL` 抹除有效字段；
   - 对每条披露（报告期 $q$、公告日 $A$），单季拆解（$Q(q) = \text{YTD}(q) - \text{YTD}(q-1\text{季})$）、TTM 滚动（$\text{TTM}(q) = \text{YTD}(q) + \text{FY}_{\text{去年}} - \text{YTD}_{\text{去年同季}}$）与单季同比均**严格限定仅引用同证券 `f_ann_date <= A` 的历史报告期**；
   - 合并 `fina_indicator` ~15 个高价值核心列（扣非净利 `profit_dedt`、单季 ROE、扣非单季增速、`fcff` 等），按 `(instrument_id, available_date, end_date)` 排序，供所有消费方单次 Polars `join_asof` 毫秒级读取。
2. **复权因子与北交所跳变自愈契约**：
   - 原始价与 `adj_factor` 分离存储；收益与跨日技术因子统一用后复权价（`close * adj_factor`），成交额/手数/涨跌停用原始价；
   - 写入自动扫描相邻交易日比值 $r_t = \text{adj}_t / \text{adj}_{t-1}$：若无除权日出现 $|r_t - 1| > 0.005$ 或连续反向大跳变，自动重拉该股全史 `adj_factor` 1 次；上游仍损坏则打标 `adj_status = 'SUSPECT_JUMP'` 并写入 `dq_anomalies`，消费端默认剔除该证券-日并披露，不再阻塞全市场回测。

---

## 3. 完整数据湖与状态库 Schema 规范

### 3.1 统一单位与类型铁律
- **金额**：统一人民币**元**（`Float64`，吞掉 Tushare 千元/万元差异）；
- **股数/份额**：统一**股/份**（`Float64`，吞掉手/万份差异）；
- **比率/涨跌幅/换手率/收益率**：统一**小数**（`Float64`，如 5.2% 存 `0.052`）；
- **身份**：全表携带跨换码稳定的 `instrument_id: Int64`（经 `instrument_alias` 归一）+ `ts_code: Utf8`；
- **物理存储**：年分区 Zstd level 3 Parquet，按 `(trade_date, instrument_id)` 排序（`row_group_size = 131_072`）。

### 3.2 五域存储与 Tier 1 Parquet 黄金湖布局（ADR 0024，合计 ~2.5–3.5GB）

> **表名规范化说明**：物理路径正在由下表早期目录经 [local-217](../evidence/734-local-handoff/local-tickets/local-217.md) 统一标准化为 `<domain>_<entity>_<grain>` 三段式命名（并把异构合表 `pledge_margin` 拆分为 `eq_margin_daily` 与 `corp_equity_pledge_weekly`）；完整新旧对照表与 Non-Null SLA 见 [数据平台权威手册 v3.0 第 4 章](../../packages/data/docs/data-manual.md#4-全数据集目录domain_entity_grain-命名标准与主键非空率契约)。

```text
${DITTO_STATE_ROOT}/
├── lake/                                      # 域 1: Tier 1 Golden Parquet 数据湖
│   ├── equity/ (→ eq/ & fin/ in local-217)
│   │   ├── daily/{year}.parquet               # A股黄金宽表 (~25MB/年, 含 stk_limit + 规则回填落库)
│   │   ├── daily_basic/{year}.parquet         # 完整估值与市值 (~20MB/年)
│   │   ├── moneyflow/{year}.parquet           # 分档大单/特大单资金流
│   │   ├── cyq_perf/{year}.parquet            # 每日筹码胜率与成本分布 (2018起)
│   │   ├── financial_raw/{year}.parquet       # 合并三表原始披露 (2008基期起, report_type 1/4/5)
│   │   ├── financial_ttm.parquet              # 预计算 PIT 单季 + TTM + fina核心列 (~120MB)
│   │   └── earnings_events.parquet            # 业绩预告(forecast) + 快报(express) + 审计意见(fina_audit)
│   ├── smart_money_events/ (→ eq/, corp/, idx/ in local-217)
│   │   ├── limit_list/{year}.parquet          # 非ST涨跌停触板/炸板/连板/封单额 (2020起)
│   │   ├── top_list_inst/{year}.parquet       # 龙虎榜机构席位净买入明细
│   │   ├── share_float.parquet                # 结构化限售股解禁明细 (含未来1年已公告窗口)
│   │   ├── repurchase.parquet                 # 结构化回购事件 (按 proc 区分预案上限与实际实施)
│   │   ├── holder_number.parquet              # 股东户数
│   │   ├── holder_trade.parquet               # 重要股东增减持 (6列主键原生保真, 消费侧分 plan/actual)
│   │   ├── industry_flow/{year}.parquet       # 同花顺行业资金流 (2024-09起展示辅助; 因子聚合走申万PIT)
│   │   └── pledge_margin/{year}.parquet       # T+1 两融明细 + 周频股权质押 (local-217 拆为两张独立表)
│   ├── etf/
│   │   ├── daily/{year}.parquet               # ETF 黄金宽表 (含物理涨跌停/净值/份额/分类规则列)
│   │   └── dividend.parquet                   # fund_div 实施分红与校验
│   ├── index/ (→ idx/ & fut/ in local-217)
│   │   ├── daily/{year}.parquet               # A股宽基 + 申万 L1/L2/L3 (439指数) + 海外核心指数
│   │   ├── valuation.parquet                  # 核心宽基 + 申万全层级 PE/PB
│   │   ├── weights/{year}.parquet             # 历史成分权重
│   │   └── futures_basis.parquet              # IF/IC/IM/IH 4品种主力精确到期贴水率 (<5MB)
│   ├── macro/ (→ macro/ & fx/ in local-217)
│   │   ├── us_fred.parquet                    # 全序列真实 ALFRED realtime_start (无伪版本)
│   │   ├── cn_macro.parquet                   # 中国宏观(cn_schedule优先) + 社融/M1 + 中债收益率曲线
│   │   └── fx_commodity.parquet               # 核心6汇率 + 金银基准
│   └── reference/ (→ corp/ & ref/ in local-217)
│       ├── dividend.parquet                   # 股票分红送转 (10列复合自然键)
│       └── industry_member.parquet            # 申万 L1/L2/L3 行业半开生效区间
├── reference/
│   └── reference.sqlite                       # 域 2 (RPO=0 核心热备): instrument_master, instrument_alias, trading_calendar
├── workstation/
│   ├── workstation.sqlite                     # 域 3 (RPO=0 核心热备): 单事件溯源三账户账本、策略、信号、组合与复盘
│   └── attachments/                           # 交割单与复盘附件
├── catalog/
│   ├── lake_catalog.sqlite                    # 域 4 (可重建): lake_generations, dataset_watermarks, ingestion_runs, dq_anomalies, historical_drift_log
│   └── bootstrap_v2_checkpoint.json           # 冷启动按年断点续传状态
└── runtime/                                   # 域 5 (瞬态不备份): 文件锁、scheduler_state.json、应急源状态
```

*(注：`intraday/` 微观结构缓存独立位于 `DITTO_CACHE_ROOT/intraday/`，≤512MiB LRU，与 `DITTO_STATE_ROOT` 物理隔离。)*

#### 核心黄金宽表关键列规范
- **`equity/daily/{year}.parquet`**：`(instrument_id, trade_date)` 主键 + `ts_code`, `board` (`main`/`chinext`/`star`/`bse`), `open/high/low/close/pre_close`, `volume`（股）, `amount`（元）, `adj_factor`, `up_limit/down_limit`（清洗 `>=9999` 哨兵）, `limit_rule`（含 **`2026-07-06` 主板 ST 5%→10% 切换** `st_5pct`/`main_st_10pct` 及 `302`/`689`/`unrestricted`）, `limit_source` (`exchange`/`rule_fallback`), `is_suspended`, `is_st`（`stock_st` 缺失回退 `bak_basic`/`namechange`）, `is_limit_up`, `is_limit_down`, `is_one_word_limit`, `adj_status` (`OK`/`SUSPECT_JUMP`/`MISSING`), `source`。
- **`equity/daily_basic/{year}.parquet`**：补齐 `pe_ttm`, `ps_ttm`, `dv_ttm`, `circ_mv`, `turnover_rate_f`, `volume_ratio`（金额元、股数股、换手小数）。
- **`etf/daily/{year}.parquet`**：含 `etf_category`, `fund_adj`, `adj_status`, **物理落盘涨跌停列 `up_limit`, `down_limit`, `limit_rule`, `limit_source`（`2019-06-26+` 取 `etf_limit`，此前由 `Decimal('0.001')` 规则回填并双轨互验）, `is_limit_up`, `is_limit_down`**, `unit_nav`, `accum_nav`, `nav_as_of_date`, `nav_available_date`, `nav_premium_rate`（货基百元报价归一，次日盘前可见）, `lagged_premium_rate`, `fund_share`, `share_as_of_date`, `share_change_1d`, `est_net_flow_cny`, `settlement_cycle` (`0`/`1`), `limit_pct` (`0.10`/`0.20`)。
- **`macro/us_fred.parquet`**：在原核心序列基础上补齐 **`WALCL`**、**`WTREGEN`**、**`RRPONTSYD`**（合成美联储净流动性）、**`DFII10`**（10Y TIPS 实际利率）、**`NFCI`**（金融状况指数）、**`ICSA`**（周频初请失业金）、**`T5YIFR`**（5Y5Y 远期通胀预期）、**`INDPRO`**（工业产出，ALFRED PIT）、**`RSAFS`**（零售销售，ALFRED PIT），不引入晚于 `08:45` 到件的加密快照序列。

### 3.3 Tier 2 三纯净 SQLite 状态库（ADR 0024，旧 `ditto.sqlite` / `metadata.sqlite` 已退役）
按 RPO 与职责严格物理拆分为 3 个独立 SQLite WAL 数据库：
1. **`reference/reference.sqlite`（RPO=0，每日 `--profile core` 必备）**：`instrument_master`、`instrument_alias`（含北交所老代码映射）、`trading_calendar`（预计算 `session_ordinal`/`prev_open_date`/`next_open_date`），保障证券 `instrument_id` 跨数据湖重拉永不漂移；
2. **`workstation/workstation.sqlite`（RPO=0，每日 `--profile core` 必备）**：不可变三账户事件账本（`account_journal_*`，内嵌 `ts_code`）、`paper_sessions`、策略/组合/观察池、`eod_signals_v3`、复盘笔记与风险审计；
3. **`catalog/lake_catalog.sqlite`（可由物理 Parquet 自愈重建）**：`lake_generations`、`dataset_watermarks`、`ingestion_runs`、`dq_anomalies`、`historical_drift_log`、`alert_dispatch_log`。

---

## 4. 多波次 24 小时调度与完整周期运行设计

### 4.1 交易日 4 波次解耦调度（对齐供应商发布时间与用户作息）

彻底拆解“21:55 单一大任务一挂全红”的脆弱结构，按供应商真实到件时间拆成 4 个彼此隔离的波次：

```mermaid
sequenceDiagram
    participant Vendors as 上游源 (Tushare / 中债 / FRED)
    participant Scheduler as Ditto 调度器 (Wave 1-4)
    participant Lake as Parquet 黄金湖 + SQLite 状态
    participant User as 用户 (Web UI 工作台)

    Note over Vendors,User: 08:30 交易所披露 T-1 两融与 ETF 份额 | 美股/FRED 已于凌晨收盘 | 昨夜晚到公告收敛
    Scheduler->>Vendors: Wave 4 (08:45 盘前波): margin*, etf_share/nav(非空coalesce), index_global, FRED, 昨夜补偿
    Vendors-->>Scheduler: 返回数据 (约 20-40s)
    Scheduler->>Lake: 原子更新分区 + generation_id++
    User->>Lake: 09:00 盘前复核: 隔夜全球宏观 + 两融/份额/昨日净值 + 晚间公告排雷 + 确认今日计划 [PRE_OPEN(D)]

    Note over Vendors,User: 09:30 - 15:00 交易时段 (主湖纯只读; Phase 4 按需写 intraday_cache)

    Note over Vendors,User: 15:30 - 17:00 行情/复权/涨跌停/估值/申万三级指数/期指贴水 就绪 (中债可能晚出)
    Scheduler->>Vendors: Wave 1 (17:30 盘后快波): daily, adj, stk_limit/etf_limit, suspend, st, daily_basic, etf_daily, index/sw_daily, 贴水率, 中债(可选不阻塞)
    Vendors-->>Scheduler: 返回数据 (约 45-90s)
    Scheduler->>Lake: 原子重写当年黄金宽表 + generation_id++ (<0.5s IO)
    User->>Lake: 17:45 初步复盘: 当日完整K线、涨跌停、手工账本估值与 PA/威科夫看盘 [POST_CLOSE(D) Core]

    Note over Vendors,User: 18:30 - 20:00 moneyflow, cyq_perf, limit_list_d, top_inst, 行业流, 已发公告就绪
    Scheduler->>Vendors: Wave 2 (20:15 决策全量波): 微观资金/打板全套 + 财报/预告/审计/解禁/回购/减持/分红 + 失败日表选择性补拉
    Vendors-->>Scheduler: 返回数据 (约 60-120s)
    Scheduler->>Lake: 原子更新 + 派生 financial_ttm + generation_id++
    Scheduler->>Lake: 20:20 触发 EOD 策略信号 + Paper 自动机械单 + 次日计划 [POST_CLOSE(D) Full]
    User->>Lake: 20:30 深度研究与复盘: 因子即测、回测、审阅明日计划、打 PA/ICT/威科夫标签

    Note over Vendors,User: 20:30+ 官方 fund_nav 更新 + bak_basic 就绪 + 中债收盘曲线完备
    Scheduler->>Vendors: Wave 3 (22:15 夜间巡检波): etf_daily(fund_nav) + 中债补齐 + Wave 1/2 重试 + 历史漂移 Diff
    Vendors-->>Scheduler: 补齐尾单
    Scheduler->>Lake: 更新 dq_anomalies & historical_drift_log + 热备 workstation.sqlite & reference.sqlite
```

### 4.2 全周期运维矩阵
- **冷启动 Bootstrap（`2010` 物理起点 + `2008–2009` 财报热身基期）**：`calendar` → `stock_basic(L,D,P)` + `bse_mapping` + `etf_basic(L,D,P)` + `fund_basic(E)` → **财报自动预拉 `[start_year - 2, start_year - 1]`（默认 `2008–2009`）8 个基期季度** → 按年断点续传回填 **`2010–今`**（各表按 `available_from` 自动截断；全史回补前先通过 `2014–2015` 两年压力试回补门禁）→ 批量派生 `financial_ttm` → `ditto data doctor` 校验（含 26 表覆盖与核心列非空率 SLA 矩阵）。
- **财报/预告高峰加密（1/4/8/10 月）**：Wave 2 高频增量扫描 `forecast_vip`/`express_vip`/`fina_audit_vip`/`disclosure_date` 与三表 `*_vip`，增量重算 `financial_ttm`。
- **周度深度巡检（周六 `07:00` BJT，纳入 `WaveCatchupProbe` 睡眠唤醒补跑）**：覆盖美股周五收盘后拉取 `macro_us_fred`/`macro_fx_commodity`/`index_global`、周频 `pledge_stat`/`stk_holdernumber`（中债日频强制截断至 `prev_trading_day`，禁写周六伪顺延行）、执行 `adj_factor` vs 分红表残差核验（联动 `eltdx` `xdxr` 识别配股/缩股/ETF 折算）与行情样本抽检。
- **月度全史体检（每月首周六 `04:00` BJT，纳入 `WaveCatchupProbe` 睡眠唤醒补跑）**：拉月度 `index_weight`/`industry_member`、滚动刷新未来一年 `trading_calendar`、**按最近 8 个报告期（`period`）重拉财报重述**、全湖复权与目录校验和自愈对账。

---

## 5. 分级降级与异常容错手册

确立 3 级 DQ 处置策略：**L1 阻断写入 (`REJECT_WRITE`)**（仅整批结构错/主键冲突/开市日 0 行空返判 `EMPTY_SUSPECT`）→ **L2 单标的隔离 (`QUARANTINE_ROW`)**（打状态列入 `dq_anomalies`，消费端默认排除并披露）→ **L3 优雅降级 (`DEGRADE_WITH_BADGE`)**（不阻塞主链，UI 胶囊显式标明滞后/应急源）：

| 故障模式 | 自动检出 | 确定性降级与自愈 |
|---|---|---|
| **Tushare 限流/开市日 0 行空返** | 高基数日表返回 0 行或骤降 >30% 判 `EMPTY_SUSPECT` | 不推进 watermark、不覆盖旧文件；退避重试 3 次，留给 Wave 3/4 自动补偿 |
| **Tushare 多日停服** | Wave 1 连续失败且探针不可达 | 支持切 `fuyao` 应急 A 股日线（`source='fuyao_fallback'`），UI 顶栏横幅提示；恢复后周度覆盖回补 |
| **北交所/个股 `adj_factor` 跳变** | 无除权日 $|r_t - 1| > 0.5\%$ 或连续反向跳变 | 自动重拉单股全史 1 次；仍坏则标 `adj_status='SUSPECT_JUMP'` 入隔离表，默认不进回测/选股 |
| **财报后到 `NULL` 覆盖有效值** | 合并同披露键时检测非空变空 | 字段级 `coalesce(new, old_non_null)` 保底并计数 |
| **`pledge_stat` / `cn_pmi` 断供** | 连续多期空返 | 对应排雷/宏观子项降级为“沿用最近已知值（标明滞后天数）”或跳过该单条件 |
| **跨境 QDII ETF 净值晚 1–2 天** | `nav_as_of_date < trade_date` | 价格与动量照常工作；当日折溢价置 `NULL`，UI 灰标跨日参考溢价 |
| **中债免费接口临时改版/超时** | `CN_10Y` 缺失或越出 `(0.5%, 8.0%)` | 最长宽限 5 个交易日沿用 T-1 值供 ERP 计算并触发健康告警 |
| **停牌 / 退市 / 换码** | `instrument_alias` + `suspend_d` + `delist_date` | 换码统一归入 `instrument_id`；停牌持仓沿用末价估值并记锁定天数；退市按末价/零残值双列披露 |

---

## 6. 一致性、稳定性、可靠性与性能预算

- **一致性**：跨进程按分区/全局 `fcntl` 写协调锁（防 CLI 回补与定时波次并发覆写同一年分区）+ 写临时 Parquet 并以 Parquet Footer 元数据极速校验行数/Schema（零变更短路免重写）+ `fsync` + POSIX `os.replace()` 原子替换 + 单 `lake_catalog.sqlite` WAL 事务同步更新 watermark 并递增 `lake_generation_id`。
- **稳定性**：单波次共享 `TushareClient` 连接池与 `TushareRateLimiter`（进程并发上限 $\le 8$，2–3 路有界并发拉取）+ 瞬时限流有界退避重试 + 精确接口页宽表（解耦自动翻页与二分保护）+ 沪/深/北分交易所覆盖率门禁（$\ge 85\%$）+ 核心列最低非空率（Non-Null SLA）门禁 + 代理静默吞列检测。
- **可靠性**：Tier A 不可再生 `workstation.sqlite` + `reference.sqlite` 每晚 Wave 3 通过 `ditto ops backup-workstation --profile core` 原子热备（SHA-256 未变更跳过、7 日 + 4 周 GFS 轮转、500 MiB 预算与剩余空间熔断）；Tier B 可重建 `lake/` 与 `lake_catalog.sqlite` 支持按需重拉与 `ditto data doctor` 校验和自愈对账；`historical_drift_log` 聚焦 `>3d` 历史静默回写监测。
- **性能预算**：
  - 磁盘占用：**~2.5–3.5 GB**（对比旧架构 ~26GB 下降 ~88%）；
  - 日常收盘写入：重写当年 1 分区 IO **<0.5s**，单波总耗时 30s–2min；
  - 进程内只读热缓存（Read-Through Arrow Cache，10 年全市场核心列 ~500–700MB RAM，随 `lake_generation_id` 变化增量重读当年分区 ~50ms）→ Web 因子计算 **<0.5–1.5s**、10 年向量化初筛 **<2–3s**、10 年写实事件回测 **<15–20s**。
