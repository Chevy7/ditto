# Ditto 数据层 v2 完整架构与运行规格

> **日期**：2026-12-10
> **状态**：Accepted（权威裁决见 [ADR 0021](../adr/0021-lean-two-tier-data-lake-and-quant-platform-simplification.md)，全局蓝图见 [四层评审与瘦身蓝图](2026-12-10-ditto-quant-platform-simplification-blueprint.md)，执行子票见 [local-174](../evidence/734-local-handoff/local-tickets/local-174.md) 与 [local-175](../evidence/734-local-handoff/local-tickets/local-175.md)）
> **参考实测史**：[Tushare 接口坑全清单](../data/tushare-interface-pitfalls.md) · [财报与 ETF 份额增量实跑](../research/2026-12-04-ditto-tushare-incremental-coverage.md)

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

- **`PRE_OPEN(D)`（交易日 $D$ 盘前，等价于北京时间 `D 09:00`）**：可见截至 $D-1$ 交易日收盘及之前公布的全部信息 + 次晨 09:00 前到件的隔夜海外市场/FRED 日频/T-1 两融与 ETF 份额。严禁可见 $D$ 日行情或当日公告。
- **`POST_CLOSE(D)`（交易日 $D$ 盘后，等价于北京时间 `D 20:30`）**：可见 $D$ 日已收盘的完整行情/复权/估值/资金流/筹码/涨跌停/龙虎榜/国内 ETF 净值/中债曲线，以及 `ann_date <= D` 的财报/预告/事件。盘后信号严格于 $D+1$（`open`/`vwap`/`close`）执行，实盘与 10 年历史回测 100% 共享同一时钟。

### 2.2 全数据集 PIT 可见性规则总表

| 数据集族 | 业务时间锚 | 供应商常规发布时间（北京时间） | 落库可见规则（`available_slot`） | 覆盖与容错策略 |
|---|---|---|---|---|
| **A 股日线/复权/涨跌停/停牌/ST/`daily_basic`** | `trade_date = D` | $D$ 日 15:30–17:00 | `POST_CLOSE(D)` | 最新值覆盖；异常复权标 `adj_status` 隔离 |
| **聪明钱与情绪日频（`moneyflow`/`cyq_perf`/`limit_list`/`top_list`/`top_inst`/`industry_flow`）** | `trade_date = D` | $D$ 日 17:30–19:30 | `POST_CLOSE(D)` | 最新值覆盖；开市日 0 行判 `EMPTY_SUSPECT` |
| **ETF 日线与复权（`etf/daily` 行情列）** | `trade_date = D` | $D$ 日 16:00–17:00 | `POST_CLOSE(D)` | 按 `etf_basic` 过滤 LOF |
| **ETF 净值（`fund_nav`）** | `nav_date = D` | 境内：$D$ 日 ~20:30；跨境 QDII：$D+1$ 或 $D+2$ 晚 | 境内 `POST_CLOSE(D)`；跨境 `POST_CLOSE(D + nav_lag_days)`（默认保守 `D+2`），保留 `nav_as_of_date` | 不阻塞价格动量策略；UI 显式提示净值滞后 |
| **两融 (`margin_detail`) & ETF 份额 (`etf_share_size`/`fund_share`)** | `trade_date = D` | **$D+1$ 早 08:30**（周五两融部分周一早到） | **`PRE_OPEN(D+1)`**（对 `POST_CLOSE(D)` 不可见） | 严格遵守交易所 T+1 盘前披露事实 |
| **财报三表 + 财务核心指标（`financial_raw`/`financial_ttm`）** | `f_ann_date`（缺则 `ann_date`，双缺丢弃） | 公告日 $A$ 晚间为主 | `POST_CLOSE(A)`（非交易日映射至 `PRE_OPEN(next_trading_day(A))`） | 同披露键按 `(report_type优先1, update_flag优先1)` + **非空字段合并**（治 `local-162`） |
| **事件披露类（`forecast`/`express`/`share_float`/`repurchase`/`holder_number`/`holder_trade`/`dividend`）** | `ann_date = A` | 公告日 $A$ | `POST_CLOSE(A)`（非交易日映射至 `PRE_OPEN(next_trading_day(A))`）；解禁排雷按 `ann_date <= D` 且 `float_date ∈ (D, D+30d]` | 同业务键非空合并 |
| **指数成分权重 (`index_weight`) & 申万行业 (`industry_member`)** | 权重 `obs_date`；行业 `[effective_from, effective_to)` | 月末快照 / 生效区间 | 权重 `PRE_OPEN(next_trading_day(obs_date))` 前向填充；行业半开区间 `effective_from <= D < effective_to` | 严禁未来成分回填 |
| **A 股/申万指数、中债曲线、股指贴水（`IF/IC/IM/IH`）** | `trade_date = D` | $D$ 日 16:00–17:30 | `POST_CLOSE(D)` | 最新值覆盖 |
| **全球指数 & FRED 日频市场序列（美债/利差/VIX/美元/原油/TIPS）** | 美东日期 `obs_date = U` | 美东收盘 ≈ 北京 $U+1$ 早 05:00–07:00 | **`PRE_OPEN(first_cn_trading_day > U)`** | 严防跨时区前视 |
| **FRED 修订类经济数据（`need_pit=True`：GDP/CPI/Core CPI/PCE/Core PCE/UNRATE/PAYEMS/M2/ICSA）** | `obs_date` + **ALFRED `realtime_start = R`** | 美东发布日 $R$ 早 08:30 ≈ 北京 $R$ 晚 | **`PRE_OPEN(first_cn_trading_day > R)`**（全史 vintage 落库，`join_asof` 取最新修订） | 真实历史 vintage，支持首报 vs 终值对照 |
| **中国宏观（PMI/CPI/PPI/M2/社融/GDP/SHIBOR/LPR）** | `period_end` | 无历史发布戳，按固定统计日程 | **显式经验滞后表**：PMI `+1d`、CPI/PPI `+12d`、M2/社融 `+15d`、GDP `+20d`、LPR/SHIBOR `+0d` | 替代抓取日错标，透明可审计 |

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

### 3.2 Tier 1 Parquet 黄金湖布局（`data/lake/`，合计 ~2.5–3.5GB）

```text
data/
├── lake/
│   ├── equity/
│   │   ├── daily/{year}.parquet           # A股黄金宽表 (~25MB/年)
│   │   ├── daily_basic/{year}.parquet     # 完整估值与市值 (~20MB/年)
│   │   ├── moneyflow/{year}.parquet       # 大单/特大单资金流 (+可选东财口径)
│   │   ├── cyq_perf/{year}.parquet        # 每日筹码胜率与成本分布 (2018起)
│   │   ├── financial_raw/{year}.parquet   # 合并三表原始披露
│   │   ├── financial_ttm.parquet          # 预计算 PIT 单季 + TTM + fina核心列 (~120MB)
│   │   └── earnings_events.parquet        # 业绩预告(forecast) + 业绩快报(express)
│   ├── smart_money_events/                # 极轻量高纯度事件表 (合计 <120MB)
│   │   ├── limit_list/{year}.parquet      # 涨跌停/炸板/连板高度/封单额
│   │   ├── top_list_inst/{year}.parquet   # 龙虎榜 + 机构席位净买入明细
│   │   ├── share_float.parquet            # 结构化限售股解禁 (数值列)
│   │   ├── repurchase.parquet             # 结构化回购事件 (数值列)
│   │   ├── holder_number.parquet          # 股东户数 (筹码集中度)
│   │   ├── holder_trade.parquet           # 重要股东增减持 (减持排雷)
│   │   ├── industry_flow/{year}.parquet   # 同花顺行业资金流
│   │   └── pledge_margin/{year}.parquet   # 周频质押率 + T+1 两融明细
│   ├── etf/
│   │   ├── daily/{year}.parquet           # ETF 黄金宽表 (含 nav_as_of_date/份额/自动规则列)
│   │   └── dividend.parquet               # fund_div 展示与校验
│   ├── index/
│   │   ├── daily/{year}.parquet           # A股宽基(含全收益) + 申万行业 + 全球核心指数
│   │   ├── valuation.parquet              # 15核心宽基 PE/PB (ERP底座)
│   │   ├── weights/{year}.parquet         # 历史成分权重
│   │   └── futures_basis.parquet          # 仅 IF/IC/IM/IH 4品种主力贴水率 (<5MB)
│   ├── macro/
│   │   ├── us_fred.parquet                # 51原序列 + 6全球流动性/实际利率 (含 ALFRED vintage)
│   │   ├── cn_macro.parquet               # 中国宏观(滞后表) + 中债 1Y/2Y/5Y/10Y/30Y 曲线
│   │   └── fx_commodity.parquet           # 核心6汇率 + 金银/商品基准 (零Sina爬虫)
│   └── reference/
│       ├── dividend.parquet               # 股票分红送转
│       └── industry_member.parquet        # 申万行业半开生效区间
├── (cache_root)/intraday/                 # [Phase 4 独立于 state_root] 按需 5m 原子层(聚合 5m/15m/60m) + 成交日不可变逐笔 (≤512MiB LRU, tach.toml 静态隔离)
└── state/
    └── ditto.sqlite                       # Tier 2 业务库 (<50MB, 严禁存行情与Blob)
```

#### 核心黄金宽表关键列规范
- **`equity/daily/{year}.parquet`**：`(instrument_id, trade_date)` 主键 + `ts_code`, `board` (`MAIN`/`CHINEXT`/`STAR`/`BSE`), `open/high/low/close/pre_close`, `volume`（股）, `amount`（元）, `adj_factor`, `up_limit/down_limit`（无涨跌幅置 `NULL`，消灭 `100000` 哨兵）, `limit_rule` (`NORMAL`/`NO_LIMIT_IPO`/`NO_LIMIT_OTHER`/`DELISTED`/`UNKNOWN`), `is_suspended`, `is_st`, `is_limit_up`, `is_limit_down`, `is_one_word_limit`, `adj_status` (`OK`/`SUSPECT_JUMP`/`MISSING`), `source` (`tushare`/`fuyao_fallback`)。
- **`equity/daily_basic/{year}.parquet`**：补齐 `pe_ttm`, `ps_ttm`, `dv_ttm`, `circ_mv`, `turnover_rate_f`, `volume_ratio`（金额元、股数股、换手小数）。
- **`etf/daily/{year}.parquet`**：含 `etf_category`, `fund_adj`, `adj_status`, `unit_nav`, `accum_nav`, `nav_as_of_date`, `nav_available_date`, `nav_premium_rate`（仅同日有效非错位时计算）, `lagged_premium_rate`, `fund_share`, `share_as_of_date`, `share_change_1d`, `est_net_flow_cny`, `settlement_cycle` (`0`/`1`), `limit_pct` (`0.10`/`0.20`)。
- **`macro/us_fred.parquet`**：在原 51 序列基础上补齐 **`WALCL`**、**`WTREGEN`**、**`RRPONTSYD`**（合成美联储净流动性）、**`DFII10`**（10Y TIPS 实际利率）、**`NFCI`**（金融状况指数）、**`ICSA`**（周频初请失业金，ALFRED PIT）。

### 3.3 Tier 2 轻量状态库（`data/state/ditto.sqlite`，<50MB）
仅保留 8 张数据控制表（加策略/Paper/Manual/复盘业务表）：`instrument_master`、`instrument_alias`、`trading_calendar`（预计算 `session_ordinal`/`prev_open_date`/`next_open_date`）、`lake_generations`（递增代号驱动内存缓存增量刷新）、`dataset_watermarks`（Web 顶部健康胶囊唯一真相源）、`ingestion_runs`（含 `EMPTY_SUSPECT` 防毒化状态）、`dq_anomalies`（隔离标的详情）、`historical_drift_log`（上游历史改数监测）。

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

    Note over Vendors,User: 08:30 交易所披露 T-1 两融与 ETF 份额 | 美股/FRED 已于 05:00 收盘
    Scheduler->>Vendors: Wave 4 (08:45 盘前波): margin, etf_share, global_index, FRED, 昨夜补偿
    Vendors-->>Scheduler: 返回数据 (约 20-40s)
    Scheduler->>Lake: 原子更新分区 + generation_id++
    User->>Lake: 09:00 盘前复核: 隔夜全球宏观 + 两融/份额流 + 确认今日手工计划 [PRE_OPEN(D)]

    Note over Vendors,User: 09:30 - 15:00 交易时段 (主湖纯只读; Phase 4 按需写 intraday_cache)

    Note over Vendors,User: 15:30 - 17:00 行情/复权/估值/指数 + 中债曲线 就绪
    Scheduler->>Vendors: Wave 1 (17:30 盘后快波): daily, adj, limit, suspend, st, daily_basic, etf_daily, index, CN_10Y, 贴水率
    Vendors-->>Scheduler: 返回数据 (约 45-90s)
    Scheduler->>Lake: 原子重写当年黄金宽表 + generation_id++ (<0.5s IO)
    User->>Lake: 17:45 初步复盘: 当日完整K线、涨跌停、手工账本估值与 PA/威科夫看盘 [POST_CLOSE(D) Core]

    Note over Vendors,User: 18:30 - 20:00 moneyflow, cyq_perf, limit_list_d, top_list, 行业流, fund_nav, 公告就绪
    Scheduler->>Vendors: Wave 2 (20:15 决策全量波): 聪明钱全套 + 财报/预告/解禁/回购/减持 + 国内 fund_nav
    Vendors-->>Scheduler: 返回数据 (约 60-120s)
    Scheduler->>Lake: 原子更新 + 派生 financial_ttm + generation_id++
    Scheduler->>Lake: 20:20 触发 EOD 策略信号 + Paper 自动机械单 + 次日计划 [POST_CLOSE(D) Full]
    User->>Lake: 20:30 深度研究与复盘: 因子即测、回测、审阅明日计划、打 PA/ICT/威科夫标签

    Note over Vendors,User: 21:50 bak_basic 就绪 + 晚到净值/财报
    Scheduler->>Vendors: Wave 3 (22:15 夜间巡检波): bak_basic 状态复核 + 晚到 nav + Wave 1/2 重试 + 历史漂移 Diff
    Vendors-->>Scheduler: 补齐尾单
    Scheduler->>Lake: 更新 dq_anomalies & historical_drift_log + 在线热备 ditto.sqlite
```

### 4.2 全周期运维矩阵
- **冷启动 Bootstrap**：`calendar` → `stock_basic(L,D,P)` + `etf_basic` + `alias` → 按年断点续传回填 2014–今 → 批量派生 `financial_ttm` → `ditto data doctor` 体检（预计 30–60 分钟）。
- **财报/预告高峰加密（1/4/8/10 月）**：Wave 2 高频增量扫描 `forecast`/`express` 与三表，增量重算 `financial_ttm`。
- **周度深度巡检（周六 03:00）**：重扫近 10 交易日复权与行情、拉周频 `pledge_stat`/`stk_holdernumber`/FRED 周频序列、跑轻量 `fuyao` 黄金样本抽检、校验 SQLite 备份。
- **月度全史体检（每月首周末）**：拉月度 `index_weight`/`industry_member`/中国月度宏观、**复扫 >2 年前旧报告期财报重述**（闭合 8 季窗口盲区）、全湖复权异常复核。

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

- **一致性**：单写者 `fcntl` 锁 + 写临时 Parquet 并 `fsync` 校验 + POSIX `os.replace()` 原子替换（旧句柄靠 inode 语义完整读旧版，零脏读、零半截文件）+ 单 SQLite WAL 事务同步更新 watermark 并递增 `lake_generation_id`。
- **稳定性**：保留唯一 `MinIntervalThrottle` + 429 `Retry-After` 退避 + 满页截断防漏（9,000/6,000/1,000 行自动二分窗口递归）+ 空响应防毒化 + 单表故障隔离 + 显式 `DITTO_DATA_ROOT`/`DITTO_STATE_ROOT` 校验。
- **可靠性**：Tier A 不可再生 `ditto.sqlite`（<50MB）每晚 SQLite Online Backup API 原子热备（Zstd <10MB，本地滚存 30 天 + 可同步至云盘目录）；Tier B 可重建 `data/lake/`（~2.5–3.5GB）按需重拉；每日写入前计算历史行 Diff 入 `historical_drift_log`；提供 30 秒一键体检命令 `ditto data doctor`。
- **性能预算**：
  - 磁盘占用：**~2.5–3.5 GB**（对比旧架构 ~26GB 下降 ~88%）；
  - 日常收盘写入：重写当年 1 分区 IO **<0.5s**，单波总耗时 30s–2min；
  - 进程内只读热缓存（Read-Through Arrow Cache，10 年全市场核心列 ~500–700MB RAM，随 `lake_generation_id` 变化增量重读当年分区 ~50ms）→ Web 因子计算 **<0.5–1.5s**、10 年向量化初筛 **<2–3s**、10 年写实事件回测 **<15–20s**。
