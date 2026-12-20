# local-218 · Phase G2：后端深模块归位、五域存储接缝正交拆分、Nautilus 式标的微观结构模型与 `workstation.sqlite` `v6` 净化去版本化

- 本地 ID：`local-218`
- 状态：`in-review`（G2A/G2B/G2C 及三轴评审修复已全部完成，待合入 `main` 并完成本机 `workstation.sqlite` `v6` 升库签收）
- 标签：`in-review`
- 负责人：Antigravity（`feat/local-218-phase-g2`）
- 父票：无（全栈命名、Schema、API 与架构治理 Phase G2，衔接 `local-217` 与 [local-219](local-219.md)）
- 权威规范：[全栈命名、Schema、API 与深模块规范](../../architecture/naming-schema-and-api-standards.md) · [分层与抽象标准](../../architecture/boundaries-and-abstraction-standards.md)
- 关联：[ADR 0021](../../adr/0021-lean-two-tier-data-lake-and-quant-platform-simplification.md) · [ADR 0024](../../adr/0024-five-domain-storage-layout-three-sqlite-and-metadata-retirement.md) · `local-217`（上游，已核销） · [local-219](local-219.md)（下游） · [local-204](local-204.md)
- Blocked by：无（前置 `local-217` 已于 PR #83 `3be5894c5` 合入并完成本机 T4 27/27 切表终验核销，现为当前最高优先级 Frontier 票）
- 创建：2026-12-19 · 更新：2026-12-21（G2A/G2B/G2C 实现与三轴评审修复完成，准备合入）
- GitHub 同步：无

## Problem Statement

完成 [ADR 0024](../../adr/0024-five-domain-storage-layout-three-sqlite-and-metadata-retirement.md) 五域物理文件迁移与 `local-217` Parquet 黄金湖表/列规范化后，后端 Python 12 个能力包与三套 SQLite 数据库内部仍遗留五类结构性失配，严重掣肘后续多资产扩展（`Stage S4`）、前端重构（`Stage S2/S3`）与长期维护：

1. **磁盘三纯净库，代码仍绑单巨石且存在 DI 影子碰撞与路径覆盖**：单一巨石类 `StateControlStore`（逾 3,200 行，横跨百个文件引用）仍将 RPO=0 的 `reference.sqlite`、可重建的 `lake_catalog.sqlite` 与用户 `workstation.sqlite` 耦合在一个 60+ 方法宽接口中；容器装配同时注册已退役的 `RuntimeProvider.sqlite_pool`（预期版本 `v3`）与 `TradingStorageProvider`（预期版本 `v5`）发生静默影子覆盖，单独使用数据层 Provider 即触发迁移版本冲突；配置装配将 `data_root` 硬覆盖为 `state_root`，使 ADR 0024“外置大容量盘存放 Parquet 数据湖、本地高速 SSD 存放 SQLite WAL”的物理分离失效；每次服务启动仍在执行过时的旧库在线回填。
2. **A 股标的微观交易规则碎片化且存在非法买单漏洞**：各包散写 `688`/`300` 代码前缀判断，且股票执行现实规则把科创板与北交所的 `lot_size` 设为 `1` 并沿用 `min_order_quantity = 1`（同时把北交所误写为 `"beijing"` 而非规范枚举 `"bse"`），导致手数取整器允许生成 `< 200` 股的非法科创板买单与 `< 100` 股的非法北交所买单。
3. **RPO=0 `workstation.sqlite` 混入 18+ 张已退役 v1 表且存在精度、双锚点与全表扫 JSON 缺陷**：每日核心热备库中仍残留 9 张旧磁盘因子物化表（`derived_*`、`compiled_expression_*`）、4 张旧编目血缘表（`data_catalog_entries`、`data_lineage_*`）、4 张旧 v1 策略表（`strategy_spec*`）、2 张零消费因子运行表及 `broker_events`；现行主表永久刻死 `_v3` 后缀（`strategy_specs_v3`、`eod_signal_packages_v3`）；自选、执行计划、观察记录等 RPO=0 用户表缺少不可变 `ticker` 双锚点，部分目标价/参考价仍使用二进制浮点 `REAL`，时间戳格式混杂并存在 `DEFAULT ''` 空串哨兵，账本事件与 Paper 会话因核心过滤键埋在 JSON 内触发全表反序列化扫描，且全库 0 张表启用 SQLite `STRICT`。
4. **能力平面错位与超过 2,500 行的上帝模块**：用例编排包 `ditto_application` 膨胀至近 10 万行（占后端 32.7%），吞并了本属 `ditto_features` 的 4,100 行跨表内存因子引擎和 42 个散落顶层文件；`ditto_platform` 热备模块硬编码业务三库清单；`ditto_execution` 越界托管全平台 SQLite 迁移与研究草稿存储；数据湖采集器将十余个资产域的网络分页与字段清洗堆在 3,500 行单文件内；旧 v1 策略与磁盘物化双轨死代码仍未清退。
5. **`tach.toml` 公开契约真空、异常树多根分裂与 `v2`/`v3` 过程命名债**：`tach.toml` 的 `[[interfaces]]` 暴露全部模块所有非下划线符号，编排层直接穿透导入底层 SQLite Store 叶实现；25 个自定义异常绕过 `DittoError` 直接继承标准库异常；近百个后端目录、文件、类与公开方法固化了 `V2` / `V3` / `Legacy` 演化后缀。

## Solution

在不改变现有 HTTP 外部行为（外部契约净化独立归属下游 [local-219](local-219.md)）的前提下，分 **3 个高内聚子批次（`G2A → G2B → G2C`）** 彻底理顺后端深模块架构、SQLite `v6` 存储契约与领域通用命名：

1. **五域存储代码接缝正交拆分与 `--data-root` 恢复（`G2A`）**：按 ADR 0024 RPO 边界将 `StateControlStore` 拆解为窄只读 `ReferenceStore`（`reference.sqlite`）与 `LakeCatalogStore`（`lake_catalog.sqlite`），移除影子 `RuntimeProvider.sqlite_pool` 与启动期旧库回填，在组合根以 `WorkstationStorageProvider`（`WorkstationDatabase`）统一托管 `workstation.sqlite` 迁移，并在 `RuntimePaths` 中真正解耦 `data_root` 与 `state_root`。
2. **Nautilus 式 `InstrumentMicrostructure` 统一规则 + 双轨死代码清退 + `workstation.sqlite` `v6` `STRICT` 净化迁移（`G2B`）**：在 `ditto_kernel` 建立正交的标的微观交易结构值对象与单一手数离散化函数（彻底修复科创 `200+1`、北交 `100+1`、主板/ETF `100+100`、可转债 `10+10` 规则）；下线旧 v1 磁盘物化与旧 v1 策略存储双轨代码；执行带自动在线备份守卫的 `workstation.sqlite` `v6`（及 `reference.sqlite` `v2`）顺序迁移——清退 18+ 张已退役表、表名去 `_v3` 并统一复数命名、补齐 `(instrument_id, ticker)` 双锚点、统一价格/金额 `TEXT` Decimal 与 UTC ISO-8601 时间戳、为账本与 Paper 会话提取 JSON 索引列并全面启用 SQLite `STRICT`。
3. **能力平面深模块归位、全仓异常单根化、后端去 `v2`/`v3` 化与 `tach.toml` 窄接口封板（`G2C`）**：将内存因子引擎归位 `ditto_features`、研究工作区存储归位 `ditto_analysis`、交割单解析归位 `ditto_execution`、业务库清单移出 `ditto_platform`，按 OpenBB TET 模式将巨型采集器按资产域拆分为独立模块；将 25 个标准库派生异常统一挂回包根异常 `-> DittoError`；全面清除后端目录、文件、类与方法上的 `v2`/`v3` 后缀（将 5 积木核心正式正名为 `StrategySpec`）；收紧 `tach.toml` 为显式包级公开 `[[interfaces]]` 并细分 `ditto_backtest` 与 `ditto_apps` 子模块边界。

## User Stories

1. 作为把 Parquet 数据湖挂载在外置高速盘、把 SQLite 状态放在本机 SSD 的个人工作站用户，我希望 `--data-root` 与 `--state-root` 在配置与 DI 容器中完全独立生效，以便大容量历史行情不再挤占本机系统盘空间且 SQLite WAL 始终运行在本地 POSIX 文件系统上。
2. 作为编写只读行情、因子或对账模块的开发者，我希望仅依赖窄只读接口 `ReferenceReaderPort` 读取证券主档、代码别名与交易日历，而无需引入任何数据湖水位或摄取运行写入方法，以便模块职责最小化且单测零冗余桩件。
3. 作为交易科创板（`688`/`689`）、北交所（`.BJ`）、主板/创业板、场内 ETF 与可转债的 A 股投资者，我希望事前 `1R` 仓位试算、执行计划器、Track 1/2 回测、晚间信号与 Paper 模拟全部共享同一套 `InstrumentMicrostructure` 手数与最小价位规则，以便绝不会生成低于 200 股的科创板买单或低于 100 股的北交所买单。
4. 作为依赖每日 `--profile core` 热备保护个人实盘账本与研究资产的用户，我希望 `workstation.sqlite` 彻底清除 18+ 张已退役的 v1 派生缓存、旧血缘与旧策略表，使备份归档只包含纯粹、紧凑的 RPO=0 个人核心资产。
5. 作为跨数据湖重建长期维护自选股、次日计划、观察记录与盲测会话的用户，我希望所有涉及证券标的的 `workstation.sqlite` 表均与账本一样同时持久化 `(instrument_id, ticker)` 双锚点，且所有计划价/止损价/参考价均以定点十进制 `TEXT` 存储，以便身份永久可自愈且不出现二进制浮点尾差。
6. 作为积累了数万条账本分录与 Paper 会话的长期用户，我希望按账户、交易日期、标的或状态查询账本与模拟会话时直接命中 SQLite 关系/生成列索引，而不再每次追加或查询都对整表做全量 JSON 反序列化扫描。
7. 作为维护 SQLite 存储稳定性的工程师，我希望所有新建与重建的 SQLite 表启用原生 `STRICT` 类型约束、`CHECK (json_valid(...))` 与标准 UTC ISO-8601 时间戳（可空列统一使用 `NULL` 而非空字符串），且所有建表 DDL 唯一由 `PRAGMA user_version` 迁移器托管，以便任何脏类型或非法 JSON 在写入瞬间即 fail-closed 拦截。
8. 作为在 `ditto_features` 扩展新因子预处理与面板逻辑的研究开发者，我希望跨表因子面板构建、去极值/中性化流水线、可交易掩码与字段字典全部归位在 `ditto_features` 能力平面内（通过消费者定义的查询 Port 读取数据湖），以便因子引擎可在脱离 `ditto_application` 编排层的情况下独立复用与测试。
9. 作为新增或排障数据源适配器的工程师，我希望数据湖采集层按资产域（股票、ETF、指数与期指、财务、公司事件、宏观与跨市场）拆分为职责清晰的 OpenBB TET 模块，以便修改某一域抓手时局部性极强、不再面对 3,500 行混杂大文件。
10. 作为处理系统异常与编写架构门禁的开发者，我希望全仓所有业务与平台异常 100% 继承自 `DittoError` 体系，且 `tach.toml` 以显式白名单公开各能力包的契约与门面、封死 `storage.sqlite.*` 内部实现并拦截 `apps` 路由直连能力包，以便依赖越界与异常漏捕在静态检查阶段即被 100% 阻断。
11. 作为阅读与维护代码的开发者和 Coding Agent，我希望核心领域概念直接使用干净的权威名词（`StrategySpec`、`EodSignalPackage`、`ScreenerService`、`DataLakeDoctor`、`MarketsQueryFacade`、`WorkstationStorageProvider`），彻底告别 `V2`/`V3`/`TradingStorage`/`Metadata` 等历史包袱名称。

## Implementation Decisions

### 1. 五域存储接缝正交拆分与 DI 容器治理（`G2A`）

- **拆解 `StateControlStore` 为三个单一职责组件**（彻底退役 `ditto_data/state/` 目录）：
  1. **`ReferenceStore`（`ditto_data.reference`）**：专职读写 `reference/reference.sqlite`（`instrument_master`、`instrument_alias`、`trading_calendar`）；在 `ditto_kernel` 或消费者平面定义窄只读协议 `ReferenceReaderPort`（主档查询、老代码别名解析、开市日与交易日偏移），供 80% 无需感知数据湖水位的消费方注入。
  2. **`LakeCatalogStore`（`ditto_data.catalog`）**：专职读写 `catalog/lake_catalog.sqlite`（`lake_generations`、`dataset_watermarks`、`ingestion_runs`、`dq_anomalies`、`historical_drift_log`、`alert_dispatch_log`），仅注入波次调度器、`LakeHotCache`、`LakeQueryService`、`DataLakeDoctor` 与 `/system` 健康查询。
  3. **用户工作台状态归位**：原寄居在 `control_store.py` 末尾的 `custom_factors`、`external_alpha_signals`、`strategy_trial_counter`、`signal_vetoes`、`alert_preferences` Store 迁回各自所属领域包（`features`、`strategy`、`execution`、`platform`/组合根适配层）并统一接入 `WorkstationDatabase`。
- **修复 DI 影子覆盖与 `--data-root` 独立性**：
  - 删除 `ditto_data` 中已被架空的 `RuntimeProvider.sqlite_pool`、`metadata_sqlite_migrations` 与旧 `scripts/schema.sql`；删除容器启动期的 `backfill_user_authored_tables_into_trading`；将文件锁目录统一指向 `${state_root}/runtime/locks/`；
  - 将 `TradingStorageProvider` 重命名为 `WorkstationStorageProvider`（DI 令牌由 `ExecutionDatabase` 正名为 `WorkstationDatabase`，只读参数由 `read_only_metadata` 正名为 `read_only_workstation`），由组合根统一收集各领域包声明的表迁移片段按 `PRAGMA user_version` 顺序执行；
  - 为 `RuntimePaths` 增补显式 `data_root: Path` 字段（默认等于 `state_root`，当用户传入 `--data-root` 或 `DITTO_DATA_ROOT` 时独立指向 Parquet 数据湖父目录），`LakePartitionReader`/`LakePartitionWriter` 只读 `data_root / "lake"`，三套 SQLite 只读 `state_root / {workstation,reference,catalog}`。

### 2. Nautilus 式 `InstrumentMicrostructure` 与 `workstation.sqlite` `v6` / `reference.sqlite` `v2` 迁移（`G2B`）

- **单一权威标的微观交易规则（`ditto_kernel`）**：

  ```python
  # Decision value-object shape replacing scattered board/prefix lot conditionals
  @dataclass(frozen=True, slots=True)
  class InstrumentMicrostructure:
      asset_class: Literal["stock", "etf", "cb", "index", "futures", "repo"]
      board: Literal["main", "chinext", "star", "bse", "na"]
      price_increment: Decimal          # stock: 0.01; etf/cb/repo: 0.001
      min_buy_qty: int                  # main/chinext/bse/etf: 100; star: 200; cb: 10
      buy_step_qty: int                 # main/chinext/etf: 100; star/bse: 1; cb: 10
      sell_odd_lot_must_clear: bool     # True for A-share equities &cb
      settlement_days: int              # stock/domestic_etf: 1; qdii/gold/bond/money_etf & cb: 0
      contract_multiplier: Decimal = Decimal("1")
  ```

  - 提供唯一纯函数 `round_order_quantity(side, desired_qty, sellable_qty, micro)`：买入小于 `min_buy_qty` 一律返回 `0`（记 `below_min_buy_qty`），大于等于 `min_buy_qty` 按 `min_buy_qty + ((desired_qty - min_buy_qty) // buy_step_qty) * buy_step_qty` 向下取整；卖出整手加零股按交易所一次性清零规则合并处理。全栈 `1R` 仓位计算、`ExecutionPlanner`、Track 1/2、Wave 2 与 Paper 现实校验全部收口至此函数。
- **`reference.sqlite` `v2` 迁移**：将 `instrument_master` 重建为 `STRICT` 表，扩充 `asset_class` `CHECK` 允许值纳入 `'cb'` 与 `'repo'`（为 Stage S4 铺平道路），并将 `limit_pct` 重命名为规范 `price_limit_rate`。
- **双轨旧栈清理与 `workstation.sqlite` `v6` `STRICT` 净化迁移**：
  - 彻底移除已无活跃业务消费者的 pre-ADR-0021 磁盘因子物化栈（`features.materialization` SQLite 编排层）与旧 v1 策略 SQLite 存储栈（将残余引用全部收敛至现行 5 积木策略模型，释放 `StrategySpec` 规范类名）；
  - 在执行 `v6` 迁移前，迁移器自动对 `workstation.sqlite` 生成带 SHA-256 校验的在线备份副本，随后在 `BEGIN IMMEDIATE` 事务内：
    1. **`DROP` 退役表**：清理 9 张 `derived_*`/`compiled_expression_*` 表、4 张 `data_catalog_entries`/`data_lineage_*` 表、4 张旧 v1 `strategy_spec*` 表、2 张 `factor_evaluation_*` 表、`broker_events` 及未注册或已废弃的孤儿表（如 `order_events` 若仍有审计时间线消费则正式纳入 `STRICT` 迁移，否则随死读取器一并清理）；
    2. **表名去版本后缀与复数规范化**：`strategy_specs_v3 -> strategy_specs`、`eod_signal_packages_v3 -> eod_signal_packages`、`account_journal_accounts -> ledger_accounts`、`account_journal_events -> ledger_events`、`saved_comparison_evidences -> saved_comparison_evidence`、`next_day_plan -> next_day_plans`、`research_judgment -> research_judgments`、`account_period_review -> account_period_reviews`、`strategy_run -> backtest_runs`、`strategy_run_checkpoint -> backtest_run_checkpoints`、`strategy_artifact -> backtest_artifacts`、`universe* -> universes / universe_constituents / ...`；
    3. **精度、双锚点、时间戳、JSON 索引与 `STRICT` 重建**：
       - 为 `watchlist_items`、`signal_execution_plans`、`instrument_observations`、`calendar_custom_events`、`blind_replay_sessions`、`signal_vetoes` 统一补齐 `(instrument_id INTEGER, ticker TEXT)` 双锚点（迁移时联查 `reference.sqlite` 自动回填 `ticker`）；
       - 将 `watchlist_items.planned_entry/stop/target`、`signal_vetoes.reference_price` 转为定点十进制 `TEXT`；将 `backtest_runs.strategy_version` 修正为 `INTEGER`；
       - 统一全部时间戳为 `TEXT` UTC ISO-8601（`...Z`）、可空列统一 `NULL`（消除全部 `DEFAULT ''` 与 `TIMESTAMP`/`DATE` 非标类型）；
       - 为 `ledger_events` 增加 `trade_date`、`event_type`、`instrument_id`、`ticker` 关系/生成索引列，为 `paper_sessions` 增加 `account_id`、`strategy_id`、`trade_date`、`status` 关系/生成索引列，消除全表扫 JSON；
       - 全部保留表启用 **`STRICT`** 与 JSON 列 `CHECK (json_valid(...))`，并移除 13 个业务 Store 类中的重复内联 `CREATE TABLE IF NOT EXISTS`。

### 3. 深模块归位、去 `v2`/`v3` 化与 `tach.toml` 窄接口封板（`G2C`）

- **能力平面深模块归位与巨石拆分**：
  - 将 `ditto_application.factor_engine`（面板构建、去极值/中性化流水线、可交易掩码、字段字典、组合器）整体迁入 **`ditto_features.panel`**（定义 `FactorLakePort` + `ReferenceReaderPort` 由 `application` 注入）；
  - 将研究工作区草稿/证伪归档/盲测会话存储从 `ditto_execution` 迁入 **`ditto_analysis.workspace`**；将券商交割单解析器从 `ditto_application.commands` 下沉至 **`ditto_execution.statements`**；将 `workstation_backup` 中的 Ditto 专属三库清单与目录常量上移至 `application`/`apps`，恢复 `ditto_platform` 100% 业务无关性；将 `ditto_application` 根下散落的 42 个松散文件归入 `contracts/`、`providers/` 或对应能力包；
  - 将 `_lake_v2_fetchers.py` 与 `_lake_v2_extended_fetchers.py` 按 OpenBB TET 模式拆分为 `ditto_data/ingestion/fetchers/{equities,etfs,indices_futures,financials,corporate_events,macro_fx}.py`（单文件 `<= 700` 行）。
- **异常单根化与全后端去 `v2`/`v3` 重命名**：
  - 将 25 个直接继承 `ValueError`/`RuntimeError` 的自定义异常全部挂回各包根异常（`DataError`、`StrategyError`、`PortfolioError`、`RiskError`、`FeaturesError`、`ExecutionError`、`PlatformError` -> `DittoError`），合并 `ditto_apps` 顶层 `errors.py` 与 `exceptions.py`，并将 `package_hygiene.py` 中的异常继承白名单清零锁死；
  - 在不改动 FastAPI 外部 URL 与 JSON 字段名（留待 [local-219](local-219.md) 单批处理）的前提下，将后端内部目录、模块与类名统一去版本后缀：`spec_v3 -> specs`（`StrategySpecV3 -> StrategySpec`、`EodSignalPackageV3 -> EodSignalPackage`）、`LakeV2RuntimeBundle -> LakeRuntimeBundle`、`DataLakeDoctorV2 -> DataLakeDoctor`、`DataLakeBootstrapV2 -> DataLakeBootstrap`、`SystemV2OperatorActions -> SystemOperatorActions`、`MarketsV2QueryService -> MarketsQueryFacade`、`SignalsV2QueryService -> SignalsQueryFacade`、`ScreenerV2Service -> ScreenerService`。
- **`tach.toml` 显式公开接口与细粒度模块契约**：
  - 移除 `tach.toml` 的全局 `from = [".*"]` 万能暴露规则，为全部 12 个逻辑包逐包声明精确 `[[interfaces]]`（仅暴露 `contracts`、`models`、`errors`、Port 协议与顶层领域服务，彻底封死跨包直接导入 `storage.sqlite.*` 内部模块）；
  - 将 `ditto_backtest` 拆分为 `vectorized`、`simulation`、`steps`、`statistics`、`observability` 子模块；将 `ditto_apps` 拆分为 `api.routes`、`models`、`cli`、`jobs`、`registry`，机器阻断 `api.routes`/`cli`/`jobs` 绕过 `application` 直连底层能力包。

## Testing Decisions

- **好测试的标准**：通过模块公开接口（Interface Seam）与真实临时 SQLite / Parquet 文件验证业务不变量、迁移前后数据守恒与架构依赖边界，不绑死内部私有函数拆分方式。
- **复用高层验收接缝**：
  - **接缝 1（存储迁移、账本守恒、微观手数与 PIT 集成接缝）**：
    - 构造包含真实 `v5` 全部用户资产（手工/Paper 账本事件、自选、信号计划、否决、5 积木策略、组合、研究草稿、复盘笔记）与 18+ 张旧 v1 表的临时 `workstation.sqlite` + `reference.sqlite`，实跑 `v6`/`v2` 迁移，断言：用户资产行数、账本重放净值与已存草稿哈希 **100% 零损一致**，`(instrument_id, ticker)` 自动回填完整，18+ 张退役表已彻底移除，所有保留表在 `sqlite_master.sql` 中均含 `STRICT`，写入错类型或非法 JSON 被 SQLite 原生拒绝；
    - 使用 Hypothesis 属性测试验证 `InstrumentMicrostructure` + `round_order_quantity` 在主板（`100+100`）、科创板（`200+1`，`<200` 买单恒为 `0`）、北交所（`100+1`，`<100` 买单恒为 `0`）、ETF 与可转债（`10+10`）上的手数守恒与盘前风控零冲突；
    - 验证 `--data-root <dirA> --state-root <dirB>` 双目录隔离下数据湖读写仅落 `dirA/lake`、三套 SQLite 与锁仅落 `dirB`。
  - **接缝 2（OpenAPI 契约无感回归接缝）**：确认本批次内部重构与 `workstation.sqlite` `v6` 升级对现有 `/api/v1` OpenAPI 快照保持 `0` 未授权破坏性差异（`task check-contract` 全绿）。
  - **架构与静态卫生接缝（`task arch-check` + `task harness-check`）**：验证 `tach` 12 包显式 `[[interfaces]]` 零越界（并构造跨包私调 `storage.sqlite` 与 `apps.api.routes` 直连能力包的负向探针测试确认拦截生效）、自定义异常 `DittoError` 零白名单例外、后端源码零新增/残留 `_v2`/`_v3` 模块名。
- **先例参考**：复用 `test_tach_check.py`、`test_package_hygiene.py`、`test_position_sizing_properties.py` 及既有 SQLite 迁移回滚测试。

## Out of Scope

- 不在本票内删除或重命名公开 HTTP URL 路径、OpenAPI DTO Schema 名称或前端 TypeScript 代码（全部跨栈契约变更统一收口在紧随其后的 [local-219](local-219.md)，确保存储/架构重构与外部 API 破坏性变更分批隔离、极易审查定位）。
- 不新增生产第三方 Python 依赖包。

## Further Notes

### 逐子批次原子执行计划与量化退场门

| 子批次 | 核心执行步骤 | 量化退场门（Exit Criteria） |
| --- | --- | --- |
| **`G2A` · 五域接缝正交拆分与 `--data-root` 解耦** | 1. 建立 `ReferenceStore`（`ReferenceReaderPort`）与 `LakeCatalogStore`，迁移全部 `StateControlStore` 调用方并删除 `ditto_data/state/`<br>2. 删除影子 `RuntimeProvider.sqlite_pool`、`metadata_sqlite_migrations` 与启动期旧库回填；`TradingStorageProvider`/`ExecutionDatabase` 正名为 `WorkstationStorageProvider`/`WorkstationDatabase`<br>3. `RuntimePaths` 增补独立 `data_root` 并贯穿 CLI/Server/Backup | - 全仓 `StateControlStore`、`TradingStorageProvider`、`ExecutionDatabase`、`read_only_metadata` 引用清零<br>- 双目录 `--data-root != --state-root` 集成测试全绿<br>- 单独实例化 `get_data_providers()` 零 `SQLiteMigrationError` |
| **`G2B` · `InstrumentMicrostructure` 与 SQLite `v6` `STRICT` 净化** | 1. 在 `ditto_kernel` 落地 `InstrumentMicrostructure` 与 `round_order_quantity`，统一切换 `position_sizing`、`ordinary_equity`、`ordinary_etf`、`target_diff`、`paper/reality`<br>2. 下线 pre-0021 磁盘因子物化与旧 v1 策略 SQLite 存储死代码<br>3. 落地 `reference.sqlite` `v2` 与 `workstation.sqlite` `v6` 在线备份+迁移（删 18+ 张退役表、表名复数去 `_v3`、补 `ticker` 双锚点、价格转 `TEXT` Decimal、时间戳统一 UTC `...Z`、账本/Paper 生成索引列、全表 `STRICT` + `json_valid`、清 13 处内联 DDL） | - 科创 `<200` 股与北交 `<100` 股买单 100% 归零，201/101 股合法递增通过<br>- `workstation.sqlite` 表总数由 73 张精简至 ~48 张纯 RPO=0 `STRICT` 表，v5→v6 迁移前后账本重放净值 0 误差<br>- 账本按日/标的追加与 Paper 列表查询 `EXPLAIN QUERY PLAN` 100% 走索引（0 全表 JSON 扫描） |
| **`G2C` · 深模块归位、去 `v2`/`v3` 化与 `tach` 窄接口封板** | 1. `factor_engine` 迁入 `ditto_features.panel`，研究工作区存储迁入 `ditto_analysis`，交割单解析迁入 `ditto_execution`，备份库清单移出 `ditto_platform`，收拢 `ditto_application` 42 个顶层散文件，按 6 大资产域拆分 `_lake_v2_fetchers`<br>2. 25 个异常统一继承包根异常 `-> DittoError`（白名单归 0）；后端内部目录/文件/类/函数全面去 `v2`/`v3`（`StrategySpecV3 -> StrategySpec`）<br>3. 升级 `tach.toml` 为 12 包显式 `[[interfaces]]` 并细分 `ditto_backtest` 与 `ditto_apps` 子模块 | - `ditto_application` 总代码量下降 $\ge 15\%$，数据采集单文件均 `<= 800` 行<br>- `package_hygiene` 异常单根白名单 `== 0`、后端内部 `_v2`/`_v3` 模块文件（除离线迁移脚本与待 `local-219` 切换的薄路由模型外）`== 0`<br>- `task arch-check`、`task pit`、`task verify-push -- --full` 全绿；合并后本机 `workstation.sqlite` 无损升至 `v6` 并通过核心热备校验 |

### 实施与验收交接记录（2026-12-21）

- **分支与提交**：`feat/local-218-phase-g2`（基于 `main` `2739893fe`）
  - `a297483de` — `G2A`：拆分 `StateControlStore` → `ReferenceStore`（`ReferenceReaderPort`）+ `LakeCatalogStore`，统一 `WorkstationDatabase`/`WorkstationStorageProvider`，移除影子 `RuntimeProvider.sqlite_pool` 与启动期旧库回填，真正解耦 `--data-root` 与 `--state-root`。
  - `3cc0f0320` — `G2B`：`ditto_kernel.microstructure`（`InstrumentMicrostructure` + `round_order_quantity` 覆盖主板/创业板 `100+100`、科创 `200+1`、北交 `100+1`、ETF、可转债）、`reference.sqlite` `v2` `STRICT`（`price_limit_rate` + `'cb'`/`'repo'`）与 `workstation.sqlite` `v6` `STRICT`（51 张纯 RPO=0 表、删 21 张退役表、15 表去 `_v3`/复数正名、`(instrument_id, ticker)` 双锚点、Decimal `TEXT`、UTC `...Z`、`ledger_events`/`paper_sessions` 生成索引列 + 在线预备守卫）。
  - `428efdd49` — `G2C`：25 个自定义异常单根化挂回 `DittoError`（`_LEGACY_NON_DITTO_EXCEPTIONS == 0`）；归位 `ditto_features.panel`、`ditto_analysis.workspace`、`ditto_execution.statements`、`ditto_application.config.backup_spec`、`ditto_data.ingestion.fetchers`（13 域文件最大 791 行）、`ditto_backtest.lake_provider`（经 `LakeBacktestMarketPort` 保持零 `ditto_platform` 传递依赖）；收拢 `ditto_application` 全部散落顶层文件（总 LOC `103,282 -> 87,570`，下降 **15.21%**）；全后端去 `v2`/`v3` 化且 `contracts/openapi/v1.json` **0 字节差异**；升级 `tach.toml` 为 12 包显式 `[[interfaces]]` + 私有 `*.storage.sqlite*` 包内 `visibility` + 负向探针测试。
  - `e3ba729cc` — 三轴独立审查（Standards / Spec / Adversarial Correctness）修复：修复北交所 `board_segment == "bse"` 涨跌停取整/ST 30%/无涨跌停豁免、`execute_storage_migration_v2` 先落 `reference.sqlite` 再迁移 `workstation.sqlite` 避免 `UNKNOWN:<id>`、`ops restore-workstation` 分离根下探查 `<data_root>/lake/.writer.lock`、分离根 `config/tushare.env` 统一落 `state_root`、`reference.sqlite` `v2` 通过 Python `format_utc_iso` UDF 规范化非 UTC 偏移时间戳、预置 v6 重命名表合并跳过自增代理主键避免静默丢行、`LegacyCompatDatabase` 补齐 `broker_events` 并在只读容器跳过写 DDL，补齐 7 项回归测试。
- **与 `local-219` 交接边界**：因本票严格保持既有 `/api/v1` OpenAPI 契约 0 差异（591/591 契约一致性测试全绿），仍在被待退场旧 `/api/v1` 端点消费的旧 v1/derived/lineage/broker 存储适配器统一隔离至一次性运行态文件 `${state_root}/runtime/_legacy_pre219_compat.sqlite`（`LegacyCompatDatabase`），不污染 `workstation/workstation.sqlite`；待 `local-219` 删除对应 44 个零消费端点时一并彻底移除 `LegacyCompatDatabase` 及旧栈代码。
- **合并后本机签收**：合入 `main` 后在停服窗口升级本机 `workstation.sqlite` 至 `v6`（及 `reference.sqlite` 至 `v2`）并执行 `ditto ops backup-workstation --profile core` 验签，完成核销退出工作树并解锁 [local-219](local-219.md)。
