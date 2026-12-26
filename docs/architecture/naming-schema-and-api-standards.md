# Ditto 全栈命名、存储 Schema、HTTP 接口契约与深模块架构规范

> **状态**：Accepted（2026-12-19 立宪定案；2026-12-22 随 Phase G5 `local-221` 完成全栈 ISO/IEC 11179-5 单数表名、三层正交解耦、4 类时间拓扑与 `AlignedLakeReader` 双协议落地及实盘切库核销）
> **定位**：与 [`boundaries-and-abstraction-standards.md`](boundaries-and-abstraction-standards.md)（包级职责分层）互补的全栈**横向设计宪章**，统一约束 Parquet 数据湖、三套纯净 SQLite、FastAPI/OpenAPI 3.1 契约、Python 12 能力包与 React/TypeScript 前端工作台的表/字段命名、量纲后缀、接口语义与深模块（Deep Modules）结构。
> **对标基线**：OpenBB ODP v4（TET 数据标准化）、Man Group ArcticDB & Polars Lazy（列式下推）、QuantConnect LEAN（复权双模态与五段式决策链）、NautilusTrader（标的微观结构值对象）、Beancount & Portfolio Performance（批次会计、双收益指标与资金守恒）、Google AIP-121/136/140/141/155 + IETF RFC 9457（REST 资源、量纲后缀、错误明细与写幂等）、Feature-Sliced Design (FSD) + TanStack Query v5 `queryOptions`（前端分层与缓存转换）。

---

## 1. 核心通则：零演化后缀与通用语言一致性

1. **禁止固化过程代号（Zero Evolutionary Version / Sprint Suffixes）**：
   - 领域包、目录、模块文件、公开类、公开函数、SQLite 表名、Parquet 表/列名、REST 子路径、OpenAPI DTO Schema、 Wire `error_code`、React 组件/Hook/QueryKey 以及测试文件名，**一律以持久业务职责命名，严禁携带 `v2`、`v3`、`new`、`legacy` 或冲刺批次代号（如 `n1c`、`n3a`、`s2b`）**。
   - **唯一合法例外**：HTTP 顶层版本前缀 `/api/v1/...`（全部历史离线迁移机与过渡导入端点均已于 `local-228` 退役，`package_hygiene.py` 对生产包公开模块版本后缀/冲刺代号、`frontend_gates.mjs` 对前端冲刺代号文件名均实行零豁免硬门禁）。
2. **领域通用语言同源（Ubiquitous Language）**：
   - 源码标识符严格对齐 [`CONTEXT.md`](../../CONTEXT.md) 与 [ADR 0024](../adr/0024-five-domain-storage-layout-three-sqlite-and-metadata-retirement.md)：五域存储统一使用 `lake`、`reference`、`workstation`、`lake_catalog`、`runtime`（淘汰历史遗留的 `metadata`、`ditto_db`、`trading_db`、`state_control` 混称）；策略统一 `StrategySpec`（3 态 `draft | active | archived`）；三账户统一 `Model | Paper | Manual`；业务查询时钟统一 `QueryClock(as_of_date, phase)`。
3. **跨栈唯一物理量纲与后缀铁律（对齐 Google AIP-140 / AIP-141）**：

   | 物理/金融维度 | 全栈唯一标准单位 | 强制后缀 / 命名规则 | 严禁出现的反模式 |
   | --- | --- | --- | --- |
   | **无量纲比例 / 收益率 / 费率 / 权重 / 涨跌幅** | **`0..1` 小数**（如 `14.8%` 存/传 `0.148`） | **`*_rate`、`*_ratio`、`*_weight`、`*_yield`、`*_margin`**（如 `change_rate`, `price_limit_rate`, `trailing_stop_rate`, `breadth_min_ratio`, `turnover_rate`） | ❌ **严禁把 `0..1` 小数命名为 `*_pct`**；<br>❌ 严禁同一接口/存储内混用 `0..1` 与 `0..100` 金融比率 |
   | **基点（Basis Points）** | **`1e-4`**（`1 bps = 0.01% = 0.0001`） | **`*_bps`**（如 `slippage_bps`, `cost_bps`） | ❌ 不带单位的模糊 `slippage` |
   | **百分点差（Percentage Points）** | **`1e-2` 差值**（如超额 `+2.35` 个百分点） | **`*_pp`**（如 `excess_return_pp`） | ❌ 与相对涨跌幅 `*_rate` 混用 |
   | **任务完成进度（非金融百分比）** | **`0..100` 百分数** | 仅限 **`progress_pct`** | ❌ 将金融指标传 `0..100`（UI 展示层自行格式化 `%`） |
   | **货币金额 / 价格 / 市值** | **人民币元（CNY）**（外币/贵金属标明原币种） | Parquet 计算层 `Float64`；SQLite 账本/计划/目标价与精确 API 统一 **`TEXT`/`string` 定点 `Decimal`**；跨币种/消歧加 `*_cny` | ❌ 原样落盘“万元/千元”；<br>❌ 价格列挂 `_pct`（如 `cost_5pct` → 须用 `chip_cost_p05`）；<br>❌ 账本与委托价使用二进制 `float`/`REAL` |
   | **股数 / 基金份额** | **股（Shares）/ 份（Units）** | 复数 **`*_shares` / `*_units`**（离散委托整股用 `Int64`/`int`） | ❌ 原样落盘“手/万股”；<br>❌ 单复数混用（`total_share` vs `total_shares`）或误用 `*_vol` 指代股本 |
   | **离散计数 / 字节 / 时长** | 个 / Bytes / 毫秒 / 交易日 | **`*_count: Int64`** · **`*_bytes: Int64`** · **`*_ms`** · **`*_days`** | ❌ `holder_num: Float64`、`company_num` |
   | **布尔标志** | Boolean（SQLite `INTEGER CHECK IN (0,1)`） | **`is_*` / `has_*` / `can_*`** | ❌ 裸动词/名词布尔（`need_pit` → `is_pit_revised`） |

---

## 2. 存储层规范：Parquet 数据湖与三套纯净 SQLite

### 2.1 Parquet 黄金数据湖表与字段设计（OpenBB TET + ArcticDB/Polars Lazy + LEAN 双价模态）

1. **三层正交解耦与三段式单数表名契约 `<domain>_<singular_entity>_<topology>`**：
   - **三层正交存储公理**（严禁静态主数据或慢变化区间冗余进千万行日频事实表）：
     - **Layer 1 主数据（`reference.sqlite`）**：全域统一分配 `instrument_id: Int64`（`instrument` 主表 + `etf_profile`、`cb_profile`、`futures_product`、`taxonomy_sector` 正交扩展聚簇表）；
     - **Layer 2 慢变化维度（SCD Type 2 `_intervals`）**：`ref_industry_intervals`（`'sw_2014' | 'sw_2021' | 'sw_pit'`）、`ref_security_status_intervals`（历史 ST 与曾用名区间）、`ref_margin_eligibility_intervals`（两融标的资格区间），已知生效轴链式封口并以非空哨兵 `9999-12-31` 收尾；
     - **Layer 3 纯 `instrument_id: Int64` 事实与事件表**：证券/指数/期货/转债/逆回购/跨市场事实表一律以 8 字节 `instrument_id: Int64` 为实体键，**物理剥离变长字符串 `ticker`、常量 `source`、静态属性列、跨表重复度量列与纯派生布尔列**（展示层通过 `ReferenceStore` 内存 `O(1)` 缓存拼装 `ticker`/`name`）。
   - **`<domain>`**：`eq`（A 股个股）、`etf`（场内基金）、`idx`（境内与全球指数及行业板块）、`fut`（境内与全球期货）、`cb`（可转债）、`rate`（中债/美债收益率曲线与交易所逆回购）、`fx`（外汇与美元指数）、`commodity`（现货贵金属与大宗）、`crypto`（加密资产，由 `local-224` 启用）、`fin`（财务报表与业绩）、`corp`（公司行为与股东事件）、`ref`（SCD2 区间参考）、`macro`（主权宏观经济指标）；**全面禁止 `cross`/`mkt` 跨品类杂烩域**。
   - **`<singular_entity>`**：遵循 **ISO/IEC 11179-5 单数英文业务名词**（如 `eq_bar_daily`、`etf_bar_daily`、`etf_nav_daily`、`cb_bar_daily`、`fin_statement_vintages`、`fin_metric_vintages`），严禁主观词（`smart_*`）、供应商前缀（`ths`、`alfred`）或将单一证券代码写死在多品种表名中（使用 `rate_exchange_repo_daily` 而非 `rate_repo_gc001_daily`）。
   - **`<topology>`（4 类正交物理时间拓扑，全面淘汰表名后缀 `_pit` 与 `_ttm`）**：
     1. **`_daily` / `_weekly` / `_monthly`**：单一发布时钟固定频率网格表（双发布时钟如 ETF 行情 vs 净值、日频中债收益率 vs 月度宏观统计必须物理拆表）；
     2. **`_vintages`**：多版本重述时间序列（财报与宏观指标，统一持久化严格 `> eff_ann_date` 的非空 `available_date: pl.Date`）；
     3. **`_events`**：离散公司与业绩公告事件（统一携带生命周期列 `available_date, event_key, is_cancelled, superseded_date`）；
     4. **`_intervals`**：同体系零重叠半开状态区间 `[effective_from, effective_to)`（未完结段填 `9999-12-31`）。
   - **物理写盘与索引契约**：凡全史规模 `> 50` 万行的增长型表一律按年分区（`{year}.parquet`），基于纯原生 Rust Polars 开启 **`statistics="full"`**、`row_group_size = 131_072`、**`data_page_size = 65_536`（64 KiB 细粒度 Page Index）**；按年截面表按 `(trade_date, instrument_id)` 排序，跨年单文件表按 `(instrument_id, available_date / effective_from)` 前导排序；每个 `LakeDatasetSpec` 同时声明正交的 `criticality_tier ("C0".."C3")` 与 `authority_tier ("statutory_exchange" | "official_macro" | "vendor_modeled")`。
2. **标准金融英文列名与 `LakeFieldContract` 上游血缘溯源（零拼音、零上游错译）**：
   - 数据湖是面向上层因子 DSL、回测与分析的唯一标准 Schema，**严禁将中文拼音缩写（`rzye`、`fd_amount`、`cyq`）、上游拼写错误（`exalter`、`imp_anndate`）或超长晦涩缩写（`c_pay_acq_const_fiolta`）带入 Parquet 列名**。
   - 采集层遵循 **OpenBB TET 分离模式**：`SourceExtractor` 仅负责分页、限流退避与代理静默吞列检测（`UPSTREAM_FIELD_OMITTED`）；字段映射、单位换算与 L1 校验统一由 `ditto_data/lake/schemas.py` 中的声明式 **`LakeFieldContract`** 驱动：
     - 强制 **`strict=True`** 类型转换（禁止 `strict=False` 将坏字符串静默转 `NULL`）与枚举列（`board`、`statement_type`、`limit_type`、`trade_direction`）允许值集合校验；
     - 复合自然主键**严禁包含 `Float64` 浮点列**；合法可空自然键列须显式登记并在增量 anti-join 时启用 `nulls_equal=True`；
     - 写入 Parquet 时将 `{vendor_endpoint, vendor_field, vendor_scale, dimension}` 自动注入 **Apache Arrow Field Metadata**，并单源生成因子字段字典与 [`data-manual.md`](../../packages/data/docs/data-manual.md)，实现零磁盘副本膨胀的 100% 上游字段可追溯性。
3. **标准业务日期列名**：
   - 市场交易日 `trade_date` · 宏观/指数观测日 `obs_date` · 财报会计期末 **`period_end_date`**（禁止与登记日/截止日混称 `end_date`）· 股东/权益登记日 `record_date` · 进展截止/到期日 `cutoff_date` / `expiration_date` · 首次/最新/实施公告日 `first_ann_date` / `ann_date` / `imp_ann_date` · 除权除息日 `ex_date` · 解禁日 `unlock_date` · PIT 首次可见日 `available_date`。
4. **双层读取引擎与深模块窄协议隔离（`AlignedLakeReader` vs `RawLakeReader`）**：
   - `LakeHotCache`（进程内代际锚定 LRU）仅缓存**近 2 个活跃年份分区与小型参考/事件单文件表**；跨多年历史回测与因子面板评估一律由因子 AST 提取精确依赖列集合，通过 **`pl.scan_parquet(paths)`** 将列裁剪与 Row-Group / 64 KiB Page Index 谓词下推直达读取器；
   - **物理封死下游手写脆弱时间关联**：向 `FactorPanelBuilder`、回测引擎与宏观状态机仅注入只读窄协议 **`AlignedLakeReader`**（强制通过保证 `out.height == spine.frame.height` 同构的 `query_aligned` 与右边界钳制的 `query_active_events` 访问数据湖），`RawLakeReader.query` 仅限 `DataLakeDoctor`、运维审计与单标的原始详情服务使用。
5. **复权与真实价格双模态契约（对齐 QuantConnect LEAN `DataNormalizationMode`）**：
   - 因子与选股面板必须同时提供两套语义明确的价格序列：
     - **`eq.open/high/low/close/vwap`（及 `etf.*`）**：基于截至 `QueryClock` 已知复权因子的连续后复权序列（专供收益率、动量、均线、波动率等相对变化算子）；
     - **`eq.raw_open/raw_close`（及 `etf.raw_close`、`cb.raw_close`）**：历史当日交易所真实未复权成交价（专供 A 股面值退市排雷 `eq.raw_close >= 2.0`、未复权筹码成本对比 `eq.raw_close / eq.weighted_avg_cost`、可转债双低值与真实手数资金门槛判断）；
   - 订单撮合、手数离散化、保证金占用与三账户账本重放**严格只允许使用未复权实价（`Raw`）配合显式公司行为事件**。

### 2.2 三套纯净 SQLite 表设计规范（`reference` · `lake_catalog` · `workstation`）

1. **严格按 RPO 归属分库，禁止跨界寄居**：
   - `reference/reference.sqlite`（`reference_schema.sql`，RPO=0，单步基线 `v3` 共 7 张单数 `STRICT` 表，其中 5 张 `WITHOUT ROWID`）：存放全域 10 类正交 `asset_class`（`'stock' | 'etf' | 'index' | 'futures' | 'cb' | 'repo' | 'fx' | 'commodity' | 'crypto' | 'rate'`）主数据 `instrument`（含权威面值 `par_value`）、正交静态扩展表（`etf_profile`、`cb_profile`、`futures_product` [可空 `spot_instrument_id`]、`taxonomy_sector`）、`instrument_alias`（含外键前导索引）与 `trading_calendar`；
   - `catalog/lake_catalog.sqlite`（`catalog_schema.sql`，可重建，单步基线 `v2` 共 6 张单数 `STRICT` 表）：仅存放 `lake_generation`、`dataset_watermark`、`ingestion_run`、`dq_anomaly`、`historical_drift_log` 与 `alert_dispatch_log`；
   - `workstation/workstation.sqlite`（`workstation_schema.sql`，RPO=0，基线 `v9` 共 52 张单数 `STRICT` 表；全新库 `0 → v9` 一步直建，跟跑窗口保留 `v8 → v9` 单步在线热备升级）：**仅存放不可再生的用户资产与活跃策略/回测/风控运行记录**，严禁混入可重建编译缓存或已退役旧架构表。
2. **表与列强约束规范（ISO/IEC 11179-5 全栈单数化 + `STRICT` + 紧凑表 `WITHOUT ROWID`）**：
   - 三套 SQLite 共 **65 张关系表**（`52 + 7 + 6`）统一使用 **ISO/IEC 11179-5 单数英文名词 `snake_case`**（如 `instrument`、`strategy_spec`、`eod_signal_package`、`ledger_account`、`ledger_event`、`universe`、`next_day_plan`，与主键 `<entity>_id` 及 Python 领域实体类 1:1 同构，零 `_v2`/`_v3` 后缀；全新库一步建至 `0 -> 9/3/2`，跟跑窗口保留 `workstation v8 -> v9` 单步在线热备升级，其余历史中间 `user_version` `1..7` / `1..2` / `1` 一律 fail-closed 报错阻断）；
   - 所有含证券标的的 RPO=0 `workstation` 用户表必须同时持久化 **`(instrument_id INTEGER NOT NULL, ticker TEXT NOT NULL)`** 双锚点；
   - 时间戳统一使用 `TEXT` UTC ISO-8601 固定格式（`YYYY-MM-DDTHH:MM:SS.ffffffZ`），业务日期统一 `TEXT`（`YYYY-MM-DD`）；缺失值一律使用 `NULL`，**严禁使用 `TIMESTAMP`/`DATE` 非标亲和类型或 `DEFAULT ''` 空字符串哨兵**；
   - JSON 载荷列统一以 **`*_json`** 结尾并附带 **`CHECK (json_valid(<col>))`**；凡用于 `WHERE` / `ORDER BY` / `JOIN` 的高频属性必须提升为关系列或 `GENERATED ALWAYS AS (json_extract(...)) STORED/VIRTUAL` 索引列；
   - **100% 强制启用 SQLite `STRICT` 模式**，对单行载荷紧凑（`<= ~200B`、无大 JSON 溢出列）的复合键/短键字典与关联表启用 **`STRICT WITHOUT ROWID`** 聚簇存储；所有 `FOREIGN KEY` 约束 100% 必须具备子表前导索引（连接池强制 `PRAGMA foreign_keys = ON`）；全部 DDL 唯一收敛于顺序 `PRAGMA user_version` 迁移脚本，并通过自动化架构测试强制各领域包 `:memory:` `_schema.py` 与权威 schema SQL 100% 同构。

---

## 3. HTTP 接口与跨栈契约规范（Google AIP + RFC 9457）

1. **URL 资源拓扑与单一版本前缀**：
   - 版本号仅存在于顶层 `/api/v1/...`，子路径、DTO 类名与错误码严禁再嵌 `v2`/`v3`；
   - 顶层业务域收敛为正交复数/领域根：`/api/v1/{today, markets, instruments, research, strategies, strategy-portfolios, backtests, portfolio, system}`（基础设施探针 `/healthz`、`/readyz` 位于根路径并标记 `tags=["system"]`；不在 OpenAPI 暴露与单进程静态 SPA 冲突的 `GET /`）；
   - 严禁同域单复数双树并存（统一 `/markets/*`、`/portfolio/reviews/*`、`/portfolio/accounts/{account_id}/*`）。
2. **HTTP 方法、自定义动作与状态码纪律**：
   - 单资源与有界过滤查询一律用 `GET`；仅复杂结构化分析载荷（如多因子公式评估、组合情景压力重算、批量行情矩阵）使用 `POST /.../query` 或明确计算子资源（返回 `200 OK`）；
   - 资源状态流转动作采用 `POST /.../{id}/<kebab-verb>`（如 `/activate`、`/archive`、`/cancel`），非写入预演统一采用 `POST /.../preview`（废除 `:preview` 冒号混用）；
   - 同步新建资源返回 `201 Created`；启动异步后台作业（回测运行、全湖冷启动）返回 `202 Accepted`；删除资源统一返回 `200 OK` + `APIResponse[DeleteReceipt]`（`{deleted_id: str, deleted: Literal[True]}`）；
   - 所有改变状态的非幂等写接口（账本记账/冲正、交割单导入、信号确认/分笔录单、Paper 订单、回测触发）统一通过标准 HTTP 请求头 **`Idempotency-Key`** 传递幂等键。
3. **身份、PIT `QueryClock`、DTO 命名与 RFC 9457 错误明细**：
   - **身份字段统一**：证券标的全接口统一 `instrument_id: int` + `ticker: str`（规范展示代码如 `"600519.SH"`，**严禁在 HTTP DTO 或非 `packages/data/src/ditto_data/sources/tushare/` 内部领域层暴露供应商列名 `ts_code` 或混用 `standard_ticker` / `instrument_code` / `symbol_or_id`**，由 `package_hygiene.py` AST 门禁强制拦截）；基准指数统一 `benchmark_code: str`；日期区间统一 `start_date` / `end_date`；
   - **PIT 时钟统一**：凡读取历史行情、估值、财务、事件、风险、选股、复盘或因子数据的端点，必须统一接收 `QueryClockParams(as_of_date: date, phase: QueryPhase = "POST_CLOSE")`（淘汰 `asof`、`knowledge_cutoff` 三元组及缺 `phase` 的裸 `as_of_date`），并在 `APIResponse.read_semantics` 显式标注 `"pit_asof" | "frozen_snapshot" | "latest_available"`；
   - **DTO 与 `operationId` 命名**：请求体模型统一后缀 **`*Request`**（淘汰 `*Body` / `*RequestBody` / `*QueryBody`），响应模型统一后缀 **`*Response`**；`APIResponse[...]` 集合泛型一律使用 `list[T]`（严禁 `tuple[T, ...]` 产生 `APIResponse_tuple_*__________`）；`operationId` 严格遵循 `<tag>_<verb>_<resource>`（`^[a-z][a-z0-9_]*$`）；
   - **错误信封与追踪头**：`ErrorResponse` 保证所有异常分支均输出 `SCREAMING_SNAKE_CASE` 的 `error_code`；`422` 参数校验失败必须在 `ErrorResponse` 中附带兼容 **RFC 9457** 的字段级列表 `errors: list[ValidationFieldError]`（含 JSON Pointer `pointer`、`code`、`detail`）；OpenAPI 标准响应统一声明 `X-Request-ID` 与 `X-Trace-ID` 响应头。
   - **零僵尸端点纪律**：未接入 Web 工作台、CLI 或外部契约的零消费 HTTP 路由不得保留在 `contracts/openapi/v1.json` 中。

---

## 4. 前后端深模块（Deep Modules）架构规范

### 4.1 后端 Python 12 包深模块与窄接口契约

1. **五域存储单一职责接缝（淘汰跨库巨石 `StateControlStore`）**：
   - `ditto_data.reference`：`ReferenceStore`（管理 `reference.sqlite`，向只读消费方暴露最小窄接口 `ReferenceReaderPort`）；
   - `ditto_data.catalog`：`LakeCatalogStore`（管理 `lake_catalog.sqlite`，仅注入摄取、数据湖缓存代际核对与 `/system` 健康巡检）；
   - `ditto_apps.registry.infra.workstation_storage`：`WorkstationStorageProvider`（绑定 `WorkstationDatabase` 连接池，统一编排 `workstation.sqlite` 顺序迁移；各领域包仅实现针对自身表的窄 Store Adapter）；
   - `RuntimePaths` 显式独立持有 `(config_root, data_root, state_root, cache_root)`，确保 `--data-root`（Parquet 湖）与 `--state-root`（SQLite WAL 本地 SSD）物理可分离。
2. **Nautilus 式标的微观结构与 LEAN 五段式策略核心**：
   - 在 `ditto_kernel` 以不可变 **`InstrumentMicrostructure`** 统一表达全市场交易微观约束：`price_increment: Decimal`（股票 `0.01` / ETF·转债·逆回购 `0.001`）、`min_buy_qty: int`（主板·创业板·北交所·ETF `100` / 科创板 `200` / 可转债 `10`）、`buy_step_qty: int`（主板·创业板·ETF `100` / 科创板·北交所 `1` / 可转债 `10`）、`sell_odd_lot_must_clear: bool`、`settlement_days: int`（股票 `1` / T+0 ETF·转债 `0`），全栈通过唯一纯函数 `round_order_quantity()` 执行手数离散化，禁止各包散写代码前缀分支；
   - `StrategyDecisionCore` 按纯函数五段管线闭合：`UniverseMask → AlphaRanker → PortfolioConstructor → RiskClamp → TargetDiffExecutionPlanner`，由 Track 1、Track 2、Wave 2 与 Paper 自动跟跑同源调用；
   - `ditto_portfolio` 以 **Beancount/Portfolio Performance 式 `PositionLot` 批次模型**统一承载持仓成本结转（债转股/配股/送转拆合）与 `财税〔2015〕101号` FIFO 持股期限红利税核算，并强制闭合 **7 项净值守恒等式**。
3. **`tach.toml` 显式公开接口与异常单根门禁**：
   - 每个能力包通过 `tach.toml` `[[interfaces]]` 显式白名单暴露领域模型、Port 协议与门面服务，严禁跨包直接导入 `storage.sqlite.*` 叶实现；`ditto_backtest` 与 `ditto_apps` 按子域（`vectorized`/`simulation`/`steps`、`api.routes`/`cli`/`jobs`/`models`/`registry`）建立细粒度 `[[modules]]`；
   - 全仓自定义异常必须继承所属包根异常并最终归根于 `ditto_kernel.exceptions.DittoError`（由 `tooling/quality/package_hygiene.py` AST 检查机器强制）；
   - 单模块文件控制在高内聚深模块尺度（常规 `<= 800` 行，超过 `1,000` 行须按正交职责切分）。

### 4.2 前端 React / TypeScript FSD 五层单向流与 `queryOptions` 规范

1. **轻量 FSD 五层单向依赖拓扑（由 `dependency-cruiser.config.mjs` 机器强制）**：
   ```text
   src/routes/ (<60 行纯路由挂载 + validateSearch URL 状态契约)
     ↓
   src/workflows/ (跨业务域页面编排与工作流串联)
     ↓
   src/features/<domain>/ ({api, queries, hooks, stores, components, model})
     ↓
   src/entities/ ({instrument, account, query-clock} 跨业务域共享基础领域实体)
     ↓
   src/api/ (仅限 transport/errors/compatibility/generated 纯传输基座) + src/components/ui/ + src/lib/
   ```
   - **严禁将业务域 API 放入 `src/api/`** 充当跨 feature 后门；**严禁在 `src/components/**` 通用 UI 组件内直接调用 `useQuery` / `useMutation`**。
   - `src/features/` 目录名与产品路由域严格同构：`today`、`markets`、`screener`、`instruments`、`research`、`strategies`、`backtests`、`portfolio`（内部按 `accounts` / `signals` / `risk` / `reviews` 四子域内聚组织，对外保持单一公共 Barrel 与稳定路由）、`system`、`shell`、`navigation`。
   - Zustand 状态库仅承载全局持久偏好与工作台瞬态选择，统一放置于 `<feature>/stores/*-store.ts` 并导出 `use*Store`；可深链视图上下文一律托管于 TanStack Router `validateSearch`。
2. **TanStack Query v5 `queryOptions()` 工厂、Barrel 封口与务实 ViewModel 准则**：
   - 全站所有服务端取数 100% 在 `{features,entities}/**/queries/*.ts` 定义基于 `queryOptions` / `infiniteQueryOptions` 的类型安全查询工厂（`tooling/quality/frontend_gates.mjs` SWC AST 硬门禁禁止在 `queries/` 与测试文件外调用 `queryOptions` / `infiniteQueryOptions` 或向 `useQuery` / `useInfiniteQuery` / `useQueries` / `queryClient.fetchQuery` 传入内联配置，并禁止在 `queries/` 内直接调用 React Query Hooks）：React Query 缓存内保留原始 Wire DTO（确保乐观更新与多视图投影零冗余请求）；业务 `api/*.ts` 适配层不重复手写已被后端 Pydantic 与 `src/api/transport.ts` 运行时契约覆盖的 Wire 格式正则重验；
   - **业务域公共出口（`features/<domain>/index.ts`）严禁向外重导出 `*Request / *Response` 后端传输 DTO 类型**（由 `tooling/quality/frontend_gates.mjs` 静态门禁强制拦截），确保后端字段微调的影响半径严格封装在单一业务域内部；
   - **务实 ViewModel 分层**：传输层 DTO 严格私有封装在所属业务域内部；域内无派生逻辑的只读叶子表格与指标卡可直接消费编译期强类型 DTO（免除零增值的 1:1 字段改名拷贝），凡涉及多接口聚合、单位或空态派生计算、乐观更新及跨业务域公开契约，必须经 `features/<domain>/model/*.ts` 纯函数映射为 `camelCase` ViewModel；单个 `.tsx` 组件文件目标 `<= 400` 行。

---

## 5. 跨栈微观数据形态、边界解析与微原语归口速查

在包级分层与 `tach.toml` / `dependency-cruiser` 边界之内，函数签名、局部控制流与共享微原语统一遵循以下跨语言准则：

1. **空态三分法（Empty Identity vs Optional vs Error）**：
   - **集合与表返代数幺元（天然空对象）**：序列、映射、数组及 Polars 表查询无匹配时一律返回空实例（`()` / `[]` / `{}` / 带完整 Schema 的空 `pl.DataFrame`），禁止写 `return None if df.is_empty() else df` 或将恒返列表的 DTO 字段标为 `list[T] | None`（仅当“合法空集”与“分母未定义/净值损坏”触发不同下游动作时如 `AccountView.position_weights()` 才返回 `| None`）。
   - **单值缺失用显式可选类型**：数学未定义或按主键查询未命中统一使用 `T | None` / `T | undefined`（只有实际调用者分别需要可选结果与缺失即失败时，才在 Store/Service 并列提供 `get() -> T | None` 与 `require() -> T`）；**严禁在同一模型内混用 `""` / `0` 魔法哨兵表示缺失**，显式使用 `is None` / `!== undefined` 判空，不用真值判断误吞合法 `0`。
   - **违约与 PIT 越界直败**：前置条件破坏、落盘行损坏或 `QueryClock` 越界一律 fail-closed 抛出 `DittoError` 子类。
2. **让非法状态不可表达（Make Illegal States Unrepresentable）**：
   - 同生共死的成对结果必须绑定为单一可选值对象或判别联合（如 `VisibleNav | None`、`{ status: "ready"; data: T } | { status: "idle" }`），禁止拆为 `tuple[A | None, B | None]`。
   - 返回值达到 3 个或同组可选过滤条件达到 4 个时检查歧义。含义清楚的局部元组或具名条件可保留。即便只有两个同型金额，若交换后仍通过类型检查且会改变结果，也应采用具名参数、`NamedTuple`、冻结的 dataclass 或具名 Options 防错。固定非空配置常量在 TypeScript 中声明非空元组类型 `readonly [T, ...T[]]`。
3. **边界一次解析与自有接缝零“类型蒙眼布”（Parse, Don't Validate）**：
   - SQLite 行、JSON、第三方行情源与 OpenAPI Wire 响应必须在 Store / Adapter 边界一次性解码收窄为强类型结构；核心领域与组件计算层禁止传递 `Mapping[str, object]` / `Record<string, unknown>` 逐层重复清洗。
   - **自有接缝零蒙眼布**：自有包与模块间禁止使用 `object` + `getattr(x, "field", default)` 静默兜底、禁止在 `src/api/` 传输基座外使用 `as unknown as T` 双重强转（由 `tooling/quality/frontend_gates.mjs` SWC AST 硬门禁拦截）、禁止在前端生产源码使用 `x!` 非空强断（由 `apps/web/biome.json` `noNonNullAssertion: "error"` 硬门禁拦截）。
4. **扁平控制流与微原语按职责归口**：
   - 先标出规则、状态变化、失败出口和资源生命周期。卫语句和穷尽匹配能简化主干时使用。只在子职责可准确命名、少传状态并降低理解或验证成本时拆分。清晰的长函数可以保留。不写仅复述函数签名的机械 Docstring。
   - `package_hygiene.py` 按词元禁止 `helper(s) / util(s) / common(s)` 等模糊模块名。小函数可以共享。第二次遇到相似转换时，核对知识、输入域、单位、失败语义、变更原因与依赖方向。同一业务判断必须由最窄的既有归属解释，禁止多个调用者分别复制。输入域和失败约定不同时保留差异，例如 `finite_float("3.5")` 返回缺失，`row_float("3.5")` 返回 `3.5`。公共表达式的语法、单位、解释与版本由所属领域负责。按职责选择现有落点。
     - **零 I/O 跨领域标量与时间校验** → `ditto_kernel.scalars`（如 `finite_float`、`require_unpadded_text`、`require_utc_datetime`、`require_calendar_date`）；
     - **平台编解码与 SQLite 严格行解码** → `ditto_platform.foundation.primitives`（`dates` / `io` / `json_codec`）与 `ditto_platform.foundation.storage.row_codec`（`row_int` / `row_opt_float` / `row_opt_str` / `row_str`），API DTO 校验归 `ditto_apps.models._iso_dates`；
     - **单一子包内多文件共享的局部校验/算子** → 该子包下按职责命名的私有叶模块（如 `_ast_arg_readers.py`、`_fetcher_primitives.py`、`_lake_frames.py`）。
