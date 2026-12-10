# 指标与因子：预计算还是按需计算——行业做法与 Ditto 分界草案

| 项 | 内容 |
|---|---|
| 日期 | 2026-12-07（访问日期） |
| 问题 | Ditto 的指标与因子哪些预先物化（如夜间批算）、哪些在筛选、回测、看图时按需计算；分界怎么划、两侧各怎么实现 |
| 方法 | 只读 `curl` 到 raw.githubusercontent.com、`git ls-remote` 取提交号、WebFetch／WebSearch 读官方文档；Ditto 源码只读 `main@c5f7778d`；未克隆、未运行项目代码或测试 |
| 约束遵守 | 只新建本文件；未运行 gh；`api.github.com` 调用 0 次 |
| 标注 | 「读到」＝读了该提交的源码；「文档」＝官方文档页；「README 级」＝只读了 README；「推断」＝本笔记的推理 |

## 结论

1. **实践中是混合，分界在「输入落盘、指标消费时算、只缓存被重复算的」**。读到的四个引擎没有一个预先算好整库指标：Qlib 明说磁盘上「typically only some basic data are stored on disk(such as OHLCV)」，表达式在加载时由表达式引擎算；zipline 按块懒算并缓存；Lean 逐数据点推送更新；freqtrade 来新 K 线才整列重算。
2. **预先算的是数据商和调度器，不是回测引擎**。Tushare `daily_basic`「交易日每日15点～17点之间」更新，`stk_factor`／`stk_factor_pro`「由Tushare社区自产，覆盖全历史」，因子库 301 个因子「数据每日更新」；米筐 `get_factor`「默认返回指定因子上一个交易日的值」。样本中可见两种做法，一是配置磁盘缓存后首访生成（Qlib 普通 client 的 expression_cache 默认为 None），二是按调度物化（Tecton Batch）。[Qlib 配置](https://raw.githubusercontent.com/microsoft/qlib/54355232463878d2eebb91fe0ee5fa7fa1f5976c/qlib/config.py)
3. **特征库的三种叫法与标准**。Feast 是 batch／stream／on-demand feature view：on-demand 是「existing features and request time data」上的转换，并自述「executed locally」，「does not scale well to offline retrieval」。Tecton 是 Batch／Stream／Realtime：Realtime「run transformations at request time based on data from a Request Source」，且「directly affect online serving latencies」。一个定义服务多种模式的现成做法是 Feast 的 `write_to_online_store`：同一段转换可选写时算或读时算。
4. **增量刷新是预计算侧的必备件**。Qlib `DiskExpressionCache.update` 只重算尾部再追加；Timescale 连续聚合「refreshed automatically in the background as new data is added」，并把物化层与最新原始数据合并；PostgreSQL 的 `REFRESH` 是「completely replaces the contents」，`CONCURRENTLY` 只保证不阻塞读、要求唯一索引、同一视图同时只跑一个刷新。
5. **对现行裁决的含义**。行业证据支持「按需为默认」：前次短窗登记为 6.55 秒（19 个输出日），按需样本为 6.20 秒。后续单列旧动量全历史隔离实测进程耗时 20.88 秒，五项整批另验（见[复核实测](2026-12-07-ditto-indicator-compute-independent-review.md)），预计算的理由不是 CPU，而是同一份全池截面的复用广度、读回速度和可保存的不可变身份。「相同输入重复计算且超预算」这个触发条件缺一个维度：消费广度与时效。
6. **按需侧缺值级缓存**。现有 `SQLiteCompileCache` 缓存的是编译结果，读到的模块里没有因子值缓存，每次请求都重新执行表达式。
7. **最先补的缺口**：(1) 时序因子窗口一变就拒绝复用，等于每次全窗；(2) 定时物化未配置，规格无 `universe_id` 时收盘环节直接跳过；(3) 同一因子三种窗口口径没有进身份；(4) 14 条 Python 型因子没有执行器；(5) 同一指标两套实现（表达式与技术快照）；(6) 复权口径决定能否复用。
8. **会改变推荐的证据**：因子数量或消费频率使单次运行超过约 1 分钟（已裁缺陷的重开条件）；出现需要盘中刷新的消费者；夜批赶不上决策时刻；全池截面因子成为每日固定消费；修掉窗口与复权口径后同身份重算仍对不齐。

## 1. 开源引擎何时算因子

基线（未重新推导）：Ditto 42 个算子编译为 Polars 表达式，按需路径从规范 Parquet 取数后执行。

| 引擎（提交） | 何时算 | 落盘什么 | 预热历史怎么来 | 跨日复用与增量 | 依据 |
|---|---|---|---|---|---|
| Qlib（microsoft/qlib `main@54355232`） | 加载时算。`Expression.load` 以 `(表达式串, 标的, 起止索引, *args)` 为键查内存缓存 `H["f"]`，未命中调 `_load_internal`。Handler 在 `setup_data` 一次加载整段数据集，再对全帧跑 processors | 原始数据只有基础字段，`scripts/dump_bin.py` 把 CSV／Parquet 转 `.bin`。磁盘表达式缓存 `DiskExpressionCache`：键 `hash(instrument, field, freq)`，命中读切片；未命中且不是原始字段时按整段日历算一次再写盘；`$close` 这类原始字段不缓存。`default_disk_cache: 1` 是请求的缓存选项，普通 client 默认不装载磁盘表达式缓存；`D.features(disk_cache=)`「whether to skip(0)/use(1)/replace(2)」 | 查询窗口按表达式自己声明的左右扩展量放大：`lft_etd, rght_etd = expression.get_extended_window_size()`，`query_start = max(0, start_index - lft_etd)` | 有。`update` 读元数据里的 `last_update`，只取此后的新日历，截掉尾部 `min(rght_etd, 已有行数)` 行后重算并追加写，再把 `last_update` 推到新末日 | 读到 `qlib/data/base.py` L184–203、`qlib/data/data.py` L845–882 与 L1177–1178、`qlib/data/cache.py` L505–560 与 L583–642、`qlib/config.py` L189–190、`qlib/data/dataset/handler.py` L173–193 与 L513–560、`qlib/data/ops.py` L60／L266／L690；文档 `docs/component/data.rst` L26、L114、L521、L592–601 |
| Qlib 在线日更（同上） | `OnlineManager.routine`：「Update predictions -> Prepare tasks -> Prepare online models -> Prepare signals」 | 未读到落盘实现 | 同上 | 最新一段每次重算覆盖：「Even if the latest signal already exists, the latest calculation result will be overwritten」 | 读到 `qlib/workflow/online/manager.py` L194–195、L258–284（`qlib/workflow/online.py` 在该提交为 404） |
| zipline-reloaded（`main@bdf356f`） | **该提交不是逐日批算**。`attach_pipeline(pipeline, name, chunks=None, eager=True)` 默认分块 `chain([5], repeat(126))`，注释「one week, then every half year」。`_pipeline_output` 先查 `_pipeline_cache.get(name, today)`，未命中才 `run_pipeline(pipeline, today, next(chunks))`，结果连同 `valid_until` 写回。`eager=True` 的管线在 `before_trading_start` 之前算 | 不落盘。`self._pipeline_cache = ExpiringCache()`，进程内 | 每项 term 声明「how many extra rows each term needs from its inputs」，引擎按依赖图拓扑序取数 | 块内逐日复用，最多 126 个交易日；进程结束即丢。引擎留了 `_populate_initial_workspace` 钩子放「cached or otherwise pre-computed terms」，默认只放 lifetimes 矩阵 | 读到 `src/zipline/algorithm.py` L309、L593–597、L2195–2236、L2274–2325；`src/zipline/pipeline/engine.py` 模块 docstring 步骤 2、4–6 |
| Lean（QuantConnect/Lean `master@5871a1d`） | 流式。`IndicatorBase.Update(IBaseData input)` 是抽象方法，每个数据点推送一次；`RollingWindow<T>`「this[0] refers to the most recent item in the window」 | 指标状态不落盘（所读文件内无持久化） | `SetWarmup(TimeSpan)`「does not take into account market hours/weekends」；`SetWarmup(int barCount, …)`「resolving a start date that would send that amount of data into the algorithm」。文档：回测里「it changes the start date of your algorithm to an earlier time」，实盘「fetches data from before your deployment and fast forwards through your strategy up to the present day」，预热「processes universe selection and updates all the indicators」 | 无跨日物化；历史走 `IHistoryProvider`。文档索引页：Rolling Window「more efficient to store data than to make many historical data requests」 | 读到 `Indicators/IndicatorBase.cs` L101、`Common/Indicators/RollingWindow.cs`、`Algorithm/QCAlgorithm.History.cs` L46、L63–67、L104–112；文档 warm-up 页与 historical-data 索引页 |
| freqtrade（`stable@5defb92`） | 每个机器人循环 `strategy.analyze(active_pair_whitelist)`。`_analyze_ticker_internal` 用 `__last_candle_seen_per_pair` 判断是否新 K 线，`process_only_new_candles=True`（默认）时否则跳过：「Skipping TA Analysis for already analyzed candle」。新 K 线到达后整列重算，不是增量更新 | 不落盘，算完 `dp._set_cached_df` 存进程内 | `startup_candle_count`。文档：「This should be set to the maximum number of candles that the strategy requires to calculate stable indicators.」 | 无。低周期 informative 另有缓存：「entries expire two informative candles after their last update」，`maxsize=500`。文档：`merge_informative_pair`「safely and consistently, without lookahead bias」 | 读到 `freqtradebot.py` L335、`strategy/interface.py` L110、L128、L184、L1206–1239、L1241–1274、`strategy/informative_decorator.py` L44–48；文档 strategy-customization 页 |
| vectorbt（`master`，未取到提交号） | 向量化即时算。README：「Fast, vectorized backtesting … with pandas, NumPy, and Numba」「NumPy arrays, Numba acceleration, and an optional Rust engine」 | README 未提缓存 | README 未提 | 未读到 | README 级 |

三点对照（推断）：

- **分界点一致**：落盘的是基础输入，派生值在消费时算；差别只在缓存放在哪一层（Qlib 可配置磁盘、zipline 进程、Lean 与 freqtrade 只有状态或最新一帧）。
- **预热靠声明而非预估**：Qlib 与 zipline 都由每个算子报告自己需要多少历史，引擎据此扩大取数窗口。Ditto 的 `compiled.analysis.lookback` 是同一思路。
- **任务说明里「zipline 逐日批算」的前提在该提交不成立**：它是半年一块的懒算。逐日批算的成本被 126 天的块摊薄，对日频单机是直接可借的形态。

## 2. 国内数据与量化平台：服务端算好什么，客户端算什么

| 平台与接口 | 服务端已算好 | 更新时点 | 口径说明 | 依据 |
|---|---|---|---|---|
| Tushare `daily_basic` | pe、pe_ttm、pb、ps、ps_ttm、dv_ratio、dv_ttm、total_mv、circ_mv、turnover_rate、turnover_rate_f、volume_ratio 等 | 「更新时间：交易日每日15点～17点之间」 | 「单次请求最大返回6000条数据，可按日线循环提取全部历史」；pe「亏损的PE为空」 | 文档 doc_id=32 |
| Tushare `stk_factor` | 34 个输出参数，含基于前复权价的 MACD、CCI 等技术指标 | 页面无 | 「获取股票每日技术面因子数据，用于跟踪股票当前走势情况，数据由Tushare社区自产，覆盖全历史」；「本接口技术指标都是基于前复权价格计算」；「本接口的前复权行情是从最新一个交易日开始往前复权，是历史当日的数据快照数据不更新」；「单次最大10000条」 | 文档 doc_id=296 |
| Tushare `stk_factor_pro` | 复权与不复权价格列、估值列、`ma_bfq_*`（N=5/10/20/30/60/90/250）、`macd_dif_bfq`（SHORT=12, LONG=26, M=9）、`rsi_bfq_6/12/24`、KDJ、`atr_bfq`（N=20）、`cci_bfq`（N=14）、BBI 等 | 页面无 | 「输出参数_bfq表示不复权，_qfq表示前复权 _hfq表示后复权」；「5000积分每分钟可以请求30次，8000积分以上每分钟500次」；「单次调取最多返回10000条数据」 | 文档 doc_id=328 |
| Tushare 因子库 `factor_list`／`factor_value` | 「因子库当前共包含 301 个因子（还在继续增加中），涵盖 9 大因子类别」 | 「数据每日更新」；「因子值数据最早可追溯至 2010 年」 | 「截面标准化：大部分因子采用截面排名处理，映射至 [0, 1] 区间」 | 文档 doc_id=485 |
| 米筐 rqdatac `get_factor` | 「支持财务衍生指标、技术指标、alpha101 因子、alpha191 因子和 Fama–French 三因子指标等」 | 「默认返回指定因子上一个交易日的值」；页面无更新时刻与因子总数 | 「可查询 get_all_factor_names() 得到所有有效因子字段」；`market_cap_3`「总股本 * A 股未复权收盘价 此处采用了 PIT 处理方式」 | 文档 stock-mod 页 |
| 通达信公式系统 | 不适用：公式在客户端算 | 不适用 | 导航列出四类公式（技术指标、条件选股、专家系统、五彩K线，仅标题）；「A:CLOSE;{输出每根K线的收盘价}」；「可设置为CLOSE/HIGH等序列行情」；「打开客户端 → 公式编辑器 → 插入函数，即可查看通达信公式系统所支持的函数明细」 | 文档 基本概念页；「每张图各自算」为推断 |
| 聚宽 jqdata、同花顺、Wind | 未取到 | 未取到 | 见「没查到的事项」 | — |

三点观察（推断）：

- **数据商把「全市场、每天、口径固定」的指标做成了服务端日批**：估值、换手、市值、常用技术指标、截面秩因子。这正是 Ditto local-138 首批三个字段（20 日动量、20 日波动、20 日日均成交额）的形态。
- **预计算把口径冻结在产物里**：`stk_factor` 的前复权是「历史当日的数据快照数据不更新」，与 `pro_bar` 的动态复权「会存在不一致的可能」。Ditto 的物化产物同样要把复权口径写进身份。
- **服务端日批的时点明确可依赖**（15～17 点、上一交易日），本地日批需要同样明确的「何时可读」。

## 3. 特征库的词汇与规则

| 体系 | 三种模式的名字 | 文档给的选用标准 | 一个定义服务多模式 | 依据 |
|---|---|---|---|---|
| Feast | Batch feature view；Stream feature view；On-demand feature view（概念页标 Alpha，参考页标 Beta） | Stream：「should be used instead of normal feature views when there are stream data sources … available to provide fresh features in an online setting」。On-demand：「allows data scientists to use existing features and request time data … to transform and create new features」，「executed in both the historical retrieval and online retrieval paths」，并自述「This is fine for online serving, but does not scale well to offline retrieval」 | On-demand 转换「either during data ingestion (at write time) or during feature retrieval (at read time), controlled via the `write_to_online_store` parameter」；写时算「can improve online feature retrieval performance by reducing computation during reads」。Batch view 是「Composable DAG of FeatureViews」，物化或取数时自动解析依赖。基础 feature view 不做转换：「Since Feast does not transform data, a field is essentially a schema」 | 文档 `docs.feast.dev/master/getting-started/concepts/feature-view`、`batch-feature-view`、`stream-feature-view`，`reference/beta-on-demand-feature-view` |
| Tecton | Batch Feature View；Stream Feature View；Realtime Feature View | Batch「run transformations on one or more Batch Sources」，「on a schedule」，可「materialize feature data to the Online and/or Offline Feature Store on a schedule」。Stream「transform features in near-real-time against a Stream Source, or Push Data Source」。Realtime「run transformations at request time based on data from a Request Source」，「directly affect online serving latencies」 | 破坏性变更导致「rematerialization of feature values」 | 文档 `docs.tecton.ai/docs/defining-features/feature-views` |
| Databricks、Hopsworks | 未读 | 未读 | 见「没查到的事项」 | — |

推断：两家把三种模式的差别归为两点——**数据何时到达**（批、流、请求时才有）与**新鲜度要求**。只要数据在批源里、能容忍调度间隔的延迟，就用批；请求时才有的数据只能按需。按需转换被定位为「轻量、在线够用、离线不划算」，这与 Ditto「单券看图按需、全池研究走物化」是同一条线。

## 4. 增量物化机制

| 机制 | 官方怎么说 | 依据 |
|---|---|---|
| Qlib 磁盘表达式缓存 | 见 §1：按 `last_update` 取新日历，截尾重算后追加 | 读到 `qlib/data/cache.py` L583–642 |
| TimescaleDB 连续聚合 | 「Continuous aggregates in TimescaleDB are a kind of hypertable that is refreshed automatically in the background as new data is added」。实时聚合「combine pre-aggregated data from the materialized view with the most recent raw data」。「In TimescaleDB v2.13 and later, real-time aggregates are DISABLED by default」。失效：「When data older than the invalidation threshold is changed, each transaction logs the minimum and maximum timestamps」；同一事务改动 10:00 与 15:00 两个桶时，中间所有桶都会在刷新时重算 | 文档 continuous-aggregates 页（刷新策略的窗口参数在未读的子页） |
| PostgreSQL 物化视图 | `REFRESH MATERIALIZED VIEW`「completely replaces the contents of a materialized view」。`CONCURRENTLY`：「without locking out concurrent selects」；不带它时「could block other connections which are trying to read from the materialized view」；要求「at least one UNIQUE index on the materialized view which uses only column names and includes all rows」；「only one REFRESH at a time may run against any one materialized view」 | 文档 sql-refreshmaterializedview 页 |
| Apache Flink | 「a framework and distributed processing engine for stateful computations over unbounded and bounded data streams」；「supports traditional batch queries on bounded data sets and real-time, continuous queries from unbounded, live data streams」 | 文档 flink.apache.org 首页 |
| Apache Beam | 「the two are unified in Beam and bounded and unbounded PCollections can coexist in the same pipeline」 | 文档 `beam.apache.org/documentation/basics/` |
| Spark Structured Streaming | 未取到关键句 | 见「没查到的事项」 |
| DuckDB | 「designed to support analytical query workloads, also known as online analytical processing (OLAP)」，负载特征是「complex, relatively long-running queries that process significant portions of the stored dataset, for example aggregations over entire tables」；「uses a columnar-vectorized query execution engine」 | 文档 `duckdb.org/why_duckdb` |
| Polars | 惰性优化页列出 Predicate pushdown、Projection pushdown、Slice pushdown，以及「Cache subtrees/file scans that are used by multiple subtrees in the query plan」 | 文档 `docs.pola.rs/user-guide/lazy/optimizations/`（只读到标题与片段） |

推断：

- **批与流统一的前提是带状态的逐事件计算**（Flink、Beam），Ditto 没有事件流，这一层用不上；已裁「流式不重开」与此一致。
- **「引擎够快就不必预聚合」在官方文档里没有直接表述**。DuckDB 只声明擅长整表聚合扫描，不谈预计算。支持按需的证据来自实测（6.20 秒）和 Qlib 的做法，不来自 DuckDB 或 Polars 的主张。
- **可借的增量形态是「截尾重算并追加」加「物化层与最新原始数据合并」**，不是逐行增量。数据架构决定 §6.3 已裁「不做任意 DAG／逐行增量引擎」并要求「局部重建等价全量」，方向相同；缺的是把它落到因子上。

## 5. Ditto 现有两条路径

读到（`main@c5f7778d`）：

| 路径 | 触发 | 身份与版本 | 有无增量或缓存 |
|---|---|---|---|
| 表达式按需 | 筛选、回测输入装配等消费方调用编译与执行；执行侧 `_factor_bundle.py` 从 `CompiledDerivedExpression` 推出 `factor_history_days` 与 `uses_observed_close_row` | `compute_compile_cache_key` 返回 `(cache_key, analysis, compile_identity, ast)`，`cache_key` 由 `compile_input_hash` 与 `compiler_fingerprint` 哈希得到（`expression/compiler.py` L53–123） | `SQLiteCompileCache` 两级：进程内 LRU 与 SQLite 持久层，「Lookup order: L1 -> L2 -> full compile」，L2 命中仍要重新编译（`compile_cache.py` L1–11）。缓存的是编译结果；所读模块里没有因子值缓存 |
| 个券技术快照 | `TechnicalAnalysisService.analyze`：「Compute the closed v1 registry without I/O or latest-data fallback」，输入由调用方装好 | `snapshot_id = technical-analysis:sha256:<digest>`，摘要覆盖 `input_hash`、`spec_hash`、`registry_version`、`as_of`、`knowledge_cutoff`、`publication_cutoff`、`source_snapshot_ids`；`_REGISTRY_VERSION = "technical-indicator-registry.v1"`（`technical_analysis/service.py` L646–752） | 纯函数，不落盘，每次重算 |
| 物化 | `register_governed_factor` 注册规格，编排器 `materialize_daily(mode="incremental")` 以 `(trade_date, trade_date)` 窗口、`SCHEDULED` 触发、`source_snapshot_id = canonical:<data_version_id>` 发请求（`orchestrator.py` L691–721） | 注册是幂等的：「同 (derived_id, version) 同 spec_hash 直接复用；spec_hash 漂移即身份漂移，拒绝且提示修订走新版本号」。白名单 `DEFAULT_MATERIALIZABLE_FACTOR_IDS = ("momentum_1m",)`；`adj_type="none" if version == 1 else factor.price_adjustment`（`services/spec_registration.py` L1–8、L41、L66–68） | 见下 |

物化的复用规则（读到 `orchestrator.py` L618 调用处与 `_reusable_window`）：

- 只有上一次成功运行的 `source_snapshot_id` 相同才可能复用。
- 窗口不同时，若 `scope not in {"scalar", "cs"}`、或 `adj_type == "qfq"`、或前次窗口没有落在本次窗口内，直接 `return None`，走全窗重算。时序因子因此永远不复用。
- 落盘走三阶段检查点：「写入前落 PLANNED 意图；部分失败时目录停留可发现的恢复态，读取侧拒绝非 COMPLETE 分区」；分区按年（`materialization/planner.py`）。`_published_history` 保留「checksum-verified immutable history」，即读取旧运行的整帧再拼回。
- `_verify_deterministic_retry`：相同输入身份重试必须产出一致内容，否则拒绝发布。
- 收盘环节 `materialize_close_session` 用 `hydrate_spec(record).universe_id != scope_key` 过滤，规格没有 `universe_id` 就被跳过（L723–743）。

推断：复用规则拒绝了便宜的情形。时序因子在窗口扩大、输入版本不变、非前复权时，旧行的值不变，本可像 Qlib 那样截尾追加；现行规则只允许 `scalar`／`cs` 且窗口嵌套时复用。数据架构决定 §6.3 另有一条约束要保留：「截面排名：一个标的变动可影响当天整个截面，不能只更新该标的」。

## 6. 行业画线的标准（推断）

| 标准 | 行业依据 | 对 Ditto 的含义 |
|---|---|---|
| 时效 | Tecton Batch「on a schedule」、Stream「near-real-time」；Tushare 日批有明确时点 | 日频没有盘中消费者，批调度足够，不需要流 |
| 复用广度 | Qlib 只缓存被访问过的表达式；Ditto 裁决「相同输入实际重复计算」 | 全池每天固定读的列才值得落盘，单券或探索性参数不落盘 |
| 单次计算成本对存储成本 | Feast 写时算的理由是「reducing computation during reads」 | 6 秒级计算不值得为省 CPU 落盘；落盘的收益是读回 1 秒内和可保存的身份 |
| 能否增量 | Qlib 截尾追加；Timescale 自动后台刷新；PostgreSQL 全量替换 | 时序因子按窗口截尾；截面因子按日整截面重算；递推类按数据架构决定「无法证明局部安全时重算该标的后缀」 |
| 依赖范围 | zipline 每项 term 声明 extra rows；Qlib 声明左右扩展量 | 按需路径已有 `lookback`；物化路径应直接用它决定截尾长度 |
| 时点与修订 | RiceQuant `market_cap_3` 标明 PIT；Tushare 前复权快照不更新；Feast 同一转换跑历史与在线两条路径 | 身份必须含窗口口径、复权口径、数据版本与可见性策略（§7 已裁），且按需与物化必须同值 |
| 一个定义多种模式 | Feast `write_to_online_store` | 同一表达式既可按需执行也可进日批，不另写一套公式 |

## 7. 映射到 Ditto 的原始分界草案

12 月 7 日维护者已完成裁决。下表保留讨论时的备选，实施按[日批与按需计算规格](../evidence/734-local-handoff/local-tickets/local-146.md)执行。

| 归类 | 指标与因子 | 理由 | 依据 |
|---|---|---|---|
| (a) 夜间预计算发布 | 规范输入（日线、复权、`daily_basic` 的换手与市值列、1 日收益）；股票 20 日动量 `momentum_1m v2`、20 日未年化波动、20 日日均成交额；指数 20 日收益与波动 | 全池每日固定消费，评价要落盘并带不可变身份 | local-138「首批字段交付顺序」第 2 行；行业形态见 §2 |
| (a) 满足条件后加入 | 同池每日重复消费的 5／60 日收益、池内秩、流动性秩、`log_free_float_cap` | 首版按需，「只有实际反复消费的列才增加日批」 | local-138 第 2 行与字段表 |
| (b) 按需加缓存 | 5 日反转、低波分数、20 日最大回撤、相对基准 60 日收益（先补执行路径）、探索性参数 | 单次或小范围消费，派生自 (a) 的列 | local-138 第 3 行 |
| (c) 个券技术快照与图表 | RSI14、ATR14、MACD、MA5、已收周与年化波动、相对量、支撑阻力 | 单券、看图时才要，输入是本券 K 线；与 Lean、freqtrade 同形态 | 现有 `TechnicalAnalysisService` |
| 直取不计算 | `stk_factor_pro` 的 RSI6、MA5、MACD DIF 等供应商列 | 外部成品留原值作观察与对账 | local-138 字段表 |

缺口（前四项为高优先）：

| 缺口 | 现状（读到或已裁） | 行业参照 | 草案动作 |
|---|---|---|---|
| 物化无真增量（R-33） | 时序因子窗口一变即全窗，整年分区重写并留全量副本 | Qlib 截尾追加；数据架构决定 §6.3 分区级重建 | 时序因子按 `lookback` 截尾重算后追加；每次与全量构建对账后才启用 |
| 定时物化未配置，且会被跳过 | 规格无 `universe_id` 时 `materialize_close_session` 跳过 | Tushare、Tecton 都有明确调度与时点 | 给首例规格补 `universe_id`，配置夜链，记录「何时可读」 |
| 三种窗口口径（R-34） | 单日与物化止于 T，普通回测止于 T−1，严格研究 19 段；身份未编码 | §7 已裁身份覆盖窗口与可见性；Tushare 把复权口径写进说明 | 窗口口径进身份；按需与物化同值对账（local-138 已列为验收） |
| Python 型因子无执行器 | 14 条被按需路径拒绝 | Feast 单一定义两种执行时机 | 先补执行器，再谈权属归类 |
| 按需侧无值级缓存 | 只有编译缓存 | Qlib 以 (定义, 标的, 窗口) 为键的内存缓存 | 先测重复执行的实际耗时，超预算再加进程内值缓存 |
| 同一指标两套实现 | 表达式与技术快照各自实现，RSI14 口径待修 | Feast 同一转换跑两条路径 | 统一到一个权威实现（local-138 1A 已排） |
| 复权口径四套（R-40） | v1 注册固定 `none`，`qfq` 拒绝复用 | Tushare 把复权口径写进产物说明 | 物化身份显式含复权口径，换口径即换版本 |

## 没查到的事项

| 事项 | 情况 |
|---|---|
| 聚宽 jqdata 因子库（因子数、更新时间）与 `get_factor_values` | 官方页对当前网络返回「当前地区暂不支持访问」，WebFetch 取回空页 |
| 同花顺公式引擎、问财、iFinD；Wind | 搜索只命中 iFinD 数据接口帮助中心的链接，未读正文；公式引擎的官方说明未检索到 |
| rqfactor 表达式库 | `raw.githubusercontent.com/ricequant/rqfactor` 的 README 在 `main`、`master` 均为 404，`git ls-remote` 未返回分支 |
| NautilusTrader 指标基类 | `nautilus_trader/indicators/base.pyx` 与 `crates/indicators/src/base.rs` 在 `nightly` 未取到内容 |
| Tushare `stk_factor`、`stk_factor_pro` 的更新时刻 | 两个文档页都没有更新时间 |
| 米筐因子总数与更新时刻 | stock-mod 页没有 |
| Lean 数据方预计算的输入（公司行动 factor files、基本面数据集） | factor-files 文档页 404，`LocalFactorFileProvider.cs` 未取到正文 |
| Tecton 何时选 Realtime 的详细指引、「continuous materialization」措辞 | 所读页面只有定义与一句延迟影响 |
| Databricks、Hopsworks 的按需与预计算规则 | 未读（预算） |
| Spark Structured Streaming 的统一模型表述 | 页面返回 200，但文本提取没有定位到关键句 |
| Timescale 刷新策略的窗口参数、PostgreSQL `CONCURRENTLY` 是否增量计算 | 前者在未读的子页；后者官方页只说明锁与索引要求 |
| DuckDB、Polars 关于「扫描够快所以不需要预聚合」的主张 | 官方页没有这类表述 |
| Qlib `online.py` 的落盘实现、`last_update` 的调用方 | 未读 |
| Ditto 按需路径在所读模块之外是否有值缓存 | 未读 |
| vectorbt、NautilusTrader 的提交号 | `git ls-remote` 未返回 |

## 来源

源码（提交号取自 `git ls-remote`，2026-12-07）：

- microsoft/qlib `main@54355232463878d2eebb91fe0ee5fa7fa1f5976c`：`qlib/data/base.py`、`qlib/data/data.py`、`qlib/data/cache.py`、`qlib/data/ops.py`、`qlib/config.py`、`qlib/data/dataset/handler.py`、`qlib/workflow/online/manager.py`、`docs/component/data.rst`
- stefan-jansen/zipline-reloaded `main@bdf356fa8af4673a87fa9544d5e2040d826b78d8`：`src/zipline/algorithm.py`、`src/zipline/pipeline/engine.py`、`src/zipline/gens/tradesimulation.py`
- QuantConnect/Lean `master@5871a1d2832b2e604d65060abce3ecd5d9a14c6a`：`Indicators/IndicatorBase.cs`、`Indicators/Indicator.cs`、`Common/Indicators/RollingWindow.cs`、`Algorithm/QCAlgorithm.History.cs`、`Algorithm/QCAlgorithm.Indicators.cs`
- freqtrade/freqtrade `stable@5defb92b6064de80c19c197f7d7668015118f4ba`：`freqtradebot.py`、`freqtrade/strategy/interface.py`、`freqtrade/strategy/informative_decorator.py`
- polakowo/vectorbt `master`（未取到提交号）：`README.md`
- Ditto `main@c5f7778d`：`packages/features/src/ditto_features/services/spec_registration.py`、`compile_cache.py`、`expression/compiler.py`、`technical_analysis/service.py`、`materialization/planner.py`；`packages/application/src/ditto_application/processes/materialization/orchestrator.py`、`processes/execution/_factor_bundle.py`

官方文档：

- Qlib：`docs/component/data.rst`、`docs/component/workflow.rst`（仓库内）
- Lean：<https://www.quantconnect.com/docs/v2/writing-algorithms/historical-data/warm-up-periods>、<https://www.quantconnect.com/docs/v2/writing-algorithms/historical-data>
- freqtrade：<https://www.freqtrade.io/en/stable/strategy-customization/>
- Tushare Pro：<https://tushare.pro/document/2?doc_id=32>、`doc_id=296`、`doc_id=328`、`doc_id=485`
- 米筐：<https://www.ricequant.com/doc/rqdata/python/stock-mod>
- 通达信：<https://help.tdx.com.cn/gspt/docs/markdown/tdxgs-1d1k7b2r1ihug>
- Feast：<https://docs.feast.dev/master/getting-started/concepts/feature-view>、`…/concepts/batch-feature-view`、`…/concepts/stream-feature-view`、<https://docs.feast.dev/master/reference/beta-on-demand-feature-view>
- Tecton：<https://docs.tecton.ai/docs/defining-features/feature-views>
- TimescaleDB：<https://www.tigerdata.com/docs/use-timescale/latest/continuous-aggregates>
- PostgreSQL：<https://www.postgresql.org/docs/current/sql-refreshmaterializedview.html>
- Flink：<https://flink.apache.org/>；Beam：<https://beam.apache.org/documentation/basics/>
- DuckDB：<https://duckdb.org/why_duckdb>；Polars：<https://docs.pola.rs/user-guide/lazy/optimizations/>

Ditto 内部（基线，未重新推导）：

- `docs/design/2026-11-17-personal-quant-data-architecture.md` §6.3、§7
- `docs/evidence/734-local-handoff/local-tickets/local-138.md`（字段表、「首批字段交付顺序」、`2　研究／产品`）
- `docs/research/2026-12-06-ditto-factor-research-backtest-assessment.md`（R-33、R-34、R-40 与性能表）
