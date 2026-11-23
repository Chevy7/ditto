# 终审研究⑩ · DQ 无规则数据集的等效校验核对（local-093）

- 票：[local-093](../../evidence/734-local-handoff/local-tickets/local-093.md) · 父图：[local-082](../../evidence/734-local-handoff/local-tickets/local-082.md) · 输入：[研究①](01-completeness.md) 2.5 节第 6 条与 G8、[研究⑨](09-extensibility.md) 2.1 节 DQ 段与差距 1
- 评估人：zcode-agent · 日期：2026-11-23
- 代码基线：本地 `main` = `3835e0495`（工作树只有文档未提交改动）
- 性质：只读取证。逐个通读 19 个数据集从适配器到消费入口的代码路径；对通用层做了 9 组只读探针（内存帧、临时目录、以 `mode=ro` 打开本地元数据库、parquet 惰性扫描），未改任何规则文件，未触发摄取、发布或业务写入。未联网，一手来源全部是本仓库源码、配置与本地数据根。
- 探针留痕：脚本在 `/tmp/ditto-093-probes/`（临时，不入库），关键输出已写入正文。

## 一、结论

1. **问题性质是「证明失真」，不是「数据无保护」。** 19 个数据集全部仍在 DQ 写入门的路径上，引擎对它们返回 `passed=True`；这条空过随即被记成 `write_time_l1_l2 / passed / (l1, l2)` 的质量证据和 `quality_attested=True`，收盘证据校验只核对证据的日期、校验和与行数，无法把它与一次真实检查区分。18 个数据集在 #711 冻结验收分母内（研究① 2.2），带着这条空证明。
2. **逐个核对后，L1 四项（必需列、键非空、键唯一、键类型）在其他层有等效校验的是 14 个。** 其中 4 个（`stock_status`、`calendar`、`industry_mapping`、`etf_reference`）在冻结时还经发布门按声明键重复校验；`etf_dividend` 不进规范版本，但在冻结现金分红事实时被拦截式校验。等效的方式多是构造性保证或静默过滤（丢弃、收敛、替换并留日志），不是拦截式校验，见第三节矩阵。
3. **真实的 L1 缺口有两类，严重度都低。** 一类是 4 个数据集的身份列 `source_ticker` 为空时没有任何一层检查（`futures_daily`、`futures_basic`、`earnings_forecast`、`earnings_express`），它们都是 experimental，生产读取默认被成熟度门拒绝。另一类是 `calendar` 的空主键：SQLite 允许非整数主键列为空，摄取与存储都不拦。
4. **处置：补规则 1 个，等效已够 14 个，低价值白名单 4 个。** 存量数据未见缺口成真：9 个 parquet 库共 20,936,269 行，重复键为 0，键列空值只有 `earnings_forecast.update_flag` 1 个（合法可空的键分量）；SQLite 三处隐患行的实存数均为 0。
5. **fail-closed 范围建议分两层。** 机制层对 48 个数据集无条件生效：无规则不得报通过，规则文件加载失败即失败，每个 `Dataset` 必须满足「有规则」或「在豁免登记表内」。数据集层必须有真规则的是现有 29 个加 `calendar`，其余 18 个进豁免登记表，逐条写明覆盖层与复核触发。

## 二、核对口径：一个数据集要过几道门

规则文件的检查对象是适配器输出、身份富集之前的帧（`source_ticker` 键）。等效校验分散在下列各层，本报告按这八层逐一核对。

| 层 | 位置 | 实际检查什么 | 对 19 个的覆盖 |
| --- | --- | --- | --- |
| A 摄取适配 | `sources/tushare/adapters/*`、`processors/transformer.py` | 重命名与输出列严格（缺列即报错）、类型转换、单日守卫 `assert_single_trade_date`、身份白名单、同键收敛、空值行过滤 | 19 个全部经过 |
| B 空载荷守卫 | `catalog/dataset_spec.py:31-58`、`post_ingest.py:285-301` | 全市场日频数据集空帧拒绝（#583） | 19 个里只有 `stock_status` 在名单内 |
| C 稀疏 PIT 门 | `processes/ingestion/sparse_pit.py:33-90`、`post_ingest.py:331-346` | `knowledge_date` 缺列、为空、不可解析、晚于截止，任一即整批拒绝；并要求必须配检查器 | `etf_dividend`、`top10_holders`、`top10_floatholders` |
| D DQ 写入门 | `quality/engine.py:78-81`、`quality_gate.py:23-24` | L1/L2 规则 | 19 个全部无规则，空过 |
| E 应用写入 | `processes/ingestion/data_writer.py`、`services/metadata/instrument.py` | 身份解析与过滤（整批解析失败即报错）、逐数据集专项校验 | 5 个经统一身份过滤（`stock_status`、`etf_dividend`、`index_valuation`、两个 `top10_*`）；`industry_mapping`、`namechange`、`st_history` 在各自服务里解析身份 |
| F 存储 | `ParquetStore`、`SqliteTableWriter`、`scripts/schema.sql` | 键列缺失、日期锚为空、必需非空列、主键与 NOT NULL 约束、批内去重、写入策略 | 19 个全部经过 |
| G 发布门 | `services/canonical_data.py:453-533`、`frozen_history.py:813-857` | 对每个发布数据集按声明键校验必需列、键与时间轴非空、键唯一、日期类型、非空表 | 进入规范版本的 4 个（`stock_status` 仅股票类、`calendar`、`industry_mapping` 可选、`etf_reference` 仅 ETF） |
| H 消费入口 | `catalog_maturity.py:19-21,83-107`、`queries/_maturity_gate.py:13-31` | experimental 数据集在查询 facade 与策略运行时默认拒绝读取 | 8 个 experimental 受此门约束 |

探针确认的四条通用行为（第三节矩阵的依据）：

- **适配器对缺列的处理分三种。** 重命名表里的列缺失即报错；透传列缺失即报错；同名类型列缺失则补成整列空值。日期解析不严格，解析失败得到空值；`transform` 路径的数值转换严格，非数值即报错（P1）。
- **Parquet 存储对键的处理。** 键列缺失即报错；日期锚缺失或为空即报错；非日期键列为空照常写入；值列缺失照常写入。批内重复键：`verify_identical` 下同值静默去重、异值报错；`keep_last` 与 `error` 下异值也静默收敛成一行，只留告警日志，探针里 `keep_last` 下留下的是先到的那行（P2）。夜间非强制写入默认是 `verify_identical`，强制与回补走 `keep_last`（`dataset_registry.py:384-406`）。
- **SQLite 允许非整数主键列为空。** 以 `trading_calendar` 的表结构建内存库，`trade_date` 为空的行可以被写入；只有 `is_open` 同时为空时才被 NOT NULL 约束拦下（P3）。
- **空帧不经过 DQ 门。** `process_fetched_data` 在 DQ 门之前就分流了空帧（`post_ingest.py:285-329` 早于 `:348`），规则文件管不到空载荷；是否拒绝由 B 层名单决定。

## 三、L1 四项等效矩阵

✔ 有拦截式等效校验；◐ 有等效但只是静默处理（过滤、收敛、替换，留日志），或只在特定写入策略下成立；✗ 没有等效。四项依次是必需列、键非空、键唯一、键类型。发布门一列的「—」表示该数据集不进规范版本，这一列只对进入规范版本的数据集有意义。

| 数据集 | 必需列 | 键非空 | 键唯一 | 键类型 | 发布门 |
| --- | --- | --- | --- | --- | --- |
| `calendar` | ✔ | ◐ `trade_date` 可空 | ◐ 主键替换 | ◐ | ✔ |
| `stock_basic` | ◐ 新登记行才报错 | ✔ 表约束 | ◐ 重复跳过 | ◐ | — |
| `etf_basic` | ◐ | ✔ 表约束 | ◐ 重复跳过 | ◐ | — |
| `index_basic` | ✔ | ✔ 表约束 | ◐ 重复跳过 | ◐ | — |
| `global_index_daily` | ✔ | ✔ 码白名单 | ◐ | ◐ | — |
| `stock_status` | ✔ | ✔ 构造保证 | ✔ | ✔ | ✔ |
| `etf_reference` | ✔ | ✔ | ✔ | ✔ | ✔ |
| `etf_dividend` | ✔ | ✔ | ◐ | ✔ | 经现金分红事实 |
| `industry_classification` | ✔ 服务层 | ◐ 见 N6 | ◐ 主键替换 | ◐ | — |
| `industry_mapping` | ✔ | ✔ | ◐ 无物理唯一约束 | ◐ | ✔ |
| `futures_daily` | ✔ | ◐ 身份列 ✗ | ◐ | ◐ | — |
| `futures_basic` | ✔ | ◐ 身份列 ✗ | ◐ | ◐ | — |
| `earnings_forecast` | ✔ | ◐ 身份列 ✗ | ◐ | ◐ | — |
| `earnings_express` | ✔ | ◐ 身份列 ✗ | ◐ | ◐ | — |
| `index_valuation` | ✔ | ◐ 身份过滤 | ◐ | ◐ | — |
| `top10_holders` | ✔ | ✔ 知识日；身份 ◐ | ◐ 适配器收敛 | ✔ | — |
| `top10_floatholders` | ✔ | ✔ 知识日；身份 ◐ | ◐ 适配器收敛 | ✔ | — |
| `namechange` | ✔ | ✔ 逐行拒绝 | ◐ | ✔ | — |
| `st_history` | ✔ | ✔ | ✔ | ✔ | — |

## 四、19 个数据集逐行核对

成熟度与 R2 范围取自目录（`catalog/metadata.py:187-255`、`dataset_spec.py:127-152`）。台账数字取自本地元数据库 `ingestion_log` 的当前态（P6），19 个全部在产。

| # | 数据集 | 成熟度 · R2 · 存储 | 等效校验所在层 | L1 真缺口 | 当前真实消费者 | 建议处置 |
| --- | --- | --- | --- | --- | --- | --- |
| 1 | `calendar` | initial-focus · hard · SQLite | A 重命名与输出列严格；F `is_open NOT NULL`、主键替换；G 以 `trade_date` 为键校验非空与唯一 | `trade_date` 为空时 SQLite 接受空主键，A 与 F 都不拦（低危，实存 0 行） | 全部交易日判定、发布日历、策略种子；台账 44 行 | **补规则**（最小 L1） |
| 2 | `stock_basic` | initial-focus · hard · SQLite | F `ticker`、`exchange`、`source_ticker` 均 NOT NULL，映射表主键，逐标的事务；A 对缺失的原始列补空值，由 F 的约束兜底 | 无 L1 缺口。空响应按「已验证无数据」记成功（N4） | 全部带 `instrument_id` 键的数据集的身份解析、发布名册；台账 24 行 | 等效已够 |
| 3 | `etf_basic` | initial-focus · hard · SQLite | A 过滤 `list_date` 非空且交易所为 SSE 或 SZSE；F 表约束；观察表 NOT NULL 加 CHECK | 无 L1 缺口。过滤丢行不计数（N5）；空响应记成功（N4） | ETF 行情、复权、净值的品种交集，ETF 身份，Paper；台账 22 行 | 等效已够 |
| 4 | `index_basic` | initial-focus · hard · SQLite | A 严格；F 表约束 | 无 L1 缺口。空响应记成功（N4） | 指数身份（基准行情、指数估值外键）；台账 22 行 | 等效已够 |
| 5 | `global_index_daily` | initial-focus · hard · Parquet | A 21 个代码白名单，未知或空代码即报错，输出列严格；F 键列缺失与日期锚为空即报错 | 无拦截式缺口。同值重复与强制写入下的异值重复静默收敛 | 市场背景查询（展示参考）；台账 19 行成功 | 等效已够 |
| 6 | `stock_status` | initial-focus · hard · Parquet | A 合并器按代码去重、日期为字面量，各子响应逐个过单日守卫；B 空帧拒绝；E 身份过滤；G 键校验与执行帧 schema 校验 | 无 | 执行帧的停牌与 ST 标记、因子物化依赖 `market.stock_status`、选股；台账 3,370 行 | 等效已够 |
| 7 | `etf_reference` | initial-focus · deferred · SQLite | A 声明文件全量校验（必填、重复声明拒绝、版本重叠拒绝、字段白名单、数值非负）；E 身份未解析即报错；F NOT NULL 加 3 条 CHECK；G | 无 | ETF Paper 交易规则（手数、最小报价单位、币种、费用）、手工仓位上下文；台账 3 行 | 等效已够 |
| 8 | `etf_dividend` | experimental · deferred · SQLite | A 品种域、代码一致性、实施行缺公告日即报错、确定性收敛；C 整批拒绝；E 身份过滤；F 必需列与主键 | 无拦截式缺口 | ETF 回放的现金分红（E3）；当前 20 行、未排程 | 等效已够（晋级前复核） |
| 9 | `industry_classification` | initial-focus · hard · SQLite | E 服务层必需列；F `industry_name`、`industry_level` NOT NULL，主键替换 | 空 `industry_id` 被写成字符串 "None"（N6，实存 0 行） | 行业名录 API、行业读模型联表；台账 20 行 | 等效已够 |
| 10 | `industry_mapping` | initial-focus · hard · SQLite | A 标的代码正则加非空过滤；E 必需列，全部未解析即报错；F 逻辑键幂等写入；G 四列键校验 | 无拦截式缺口。无物理唯一约束 | 核心因子目录的行业输入与中性化、策略运行时；台账 19 行 | 等效已够 |
| 11 | `futures_daily` | experimental · deferred · Parquet | A 单日守卫、输出列严格；F 键列缺失与日期锚为空即报错 | **身份列 `source_ticker` 为空无任何一层检查** | 期货 API 与 CLI（实验态）；台账 3,132 行 | 低价值白名单（晋级前补） |
| 12 | `futures_basic` | experimental · deferred · Parquet | A 输出列严格；F 同上 | 同上 | 同上；台账 19 行 | 低价值白名单（晋级前补） |
| 13 | `earnings_forecast` | experimental · deferred · Parquet | A 公告日或报告期为空的行被滤除、输出列严格；F | 同上 | 财务 API 与 CLI（实验态）；台账 4,702 行 | 低价值白名单（晋级前补） |
| 14 | `earnings_express` | experimental · deferred · Parquet | 同上 | 同上 | 同上；台账 4,702 行 | 低价值白名单（晋级前补） |
| 15 | `index_valuation` | experimental · deferred · Parquet | A 单日守卫；E 身份过滤，整批失败即报错；F | 无拦截式缺口 | 资金面 API 与 CLI（实验态）；台账 3,132 行 | 等效已够 |
| 16 | `top10_holders` | experimental · deferred · Parquet | A 按披露键确定性收敛、冲突留 WARN、空知识日出口丢弃；C 兜底；E 身份过滤；F | 无拦截式缺口 | 资金面 API 与 CLI、稀疏 PIT 快照（实验态）；台账 99 行 | 等效已够 |
| 17 | `top10_floatholders` | experimental · deferred · Parquet | 同上 | 同上 | 同上；台账 77 行 | 等效已够 |
| 18 | `namechange` | initial-focus · deferred · SQLite | A 同键收敛、歧义键丢弃并告警；E 缺生效日或未知身份逐行拒绝，存储层再校验一次；F `new_name NOT NULL`、主键 | 无拦截式缺口（拒绝方式是计数告警） | 选股的时点名称、元数据 API；台账 19 行 | 等效已够 |
| 19 | `st_history` | initial-focus · deferred · SQLite | A 按标的与生效日收敛；E 缺生效日或缺可知时间抛错；F 唯一索引 | 无 | 选股的 ST 状态、元数据 API；台账 19 行 | 等效已够 |

## 五、逐数据集说明

### 5.1 补规则（1 个）

**`calendar`。** 这是 19 个里唯一一个主键可以为空且没有任何一层在落库前检查的数据集。适配器的日期解析不严格，解析不了的 `cal_date` 得到空日期（P1）；`is_open` 整列缺失会被补成空值，但表上的 NOT NULL 约束会拦下。`CalendarWriter.upsert` 直接把记录写进表（`calendar_writer.py:51-85`），SQLite 接受空的非整数主键（P3）。发布门会在规范版本处拦下带空日期的日历，但 SQLite 表本身是摄取排程读的那一份。影响面判断为低：空日期行不会被任何按区间或等值查询命中。建议补一条最小 L1 规则，`required_columns` 加 `not_null` 加 `unique`，约 15 行，只动配置；替代方案是在写入器里拒绝空日期，二选一。规则文件管不到的是日历的真实风险（缺日、开市标志错误），那属于完整性与跨表一致性，不在本票范围。

### 5.2 等效已够（14 个）

- **`etf_reference`（第三节矩阵全 ✔）。** 声明式配置源自带结构校验，重复声明与版本重叠直接拒绝（`reference_config.py:114-134,166-237`）；写入门对未解析身份是抛错而不是过滤（`data_writer.py:813-845`）。规则文件在这里完全冗余。
- **`stock_status`、`namechange`、`st_history`。** 唯一性与非空由适配器和写入器的构造保证，并有第二层兜底：`stock_status` 有发布门键校验，两张历史表有主键或唯一索引，存储层对缺生效日、缺可知时间再次抛错（`name_history_writer.py:111,142`、`st_change_history_writer.py:65,86`）。`namechange` 对同键不同名的行是丢弃并告警而不是拒绝（`stock.py:830-852`），这是 #507 与 #515 评审后的既定取舍。
- **`etf_dividend`、`top10_holders`、`top10_floatholders`。** 知识日先由出口丢弃（留告警，`fundamental_source.py:456-484`），稀疏 PIT 门兜底做拦截式校验，比规则文件的 `not_null` 多一条截止约束。唯一性由适配器按披露键收敛实现（`capital_flows.py:60-105`），规则文件放在适配器之后永远不会触发，补了是死规则。`etf_dividend` 与已有规则的 `dividend` 共用表和写入器，必需列由 `DIVIDEND_SPEC` 的非空列声明保证。
- **`industry_mapping`、`global_index_daily`、`index_valuation`。** 键非空靠适配器过滤或字面量，`global_index_daily` 另有代码白名单。`industry_mapping` 进发布门，另两个不进。
- **`stock_basic`、`etf_basic`、`index_basic`、`industry_classification`。** 身份表的主键与 NOT NULL 约束由 SQLite 在逐标的事务里保证，比规则文件更强：规则检查的是富集前的帧，约束保证的是落库后的身份。

### 5.3 低价值白名单（4 个）

`futures_daily`、`futures_basic`、`earnings_forecast`、`earnings_express` 有同一个缺口：它们以 `source_ticker` 为键、不建 `instrument_id`、不走身份过滤，适配器的数值与日期转换也不严格，一行空代码可以原样落库（P2 第三种情况）。目前没有生产消费者：四者都是 experimental，查询 facade 与策略运行时默认拒绝读取，数据只经显式开启的研究态 API 与 CLI 可见。存量 275 万行里没有一条空代码（P8）。建议登记为白名单，复核触发写明「晋级前必须先有规则文件」。要在存储层一次修掉也可以：`ParquetDatasetWriter._year_shards` 目前只校验日期锚（`dataset_writer.py:79-92`），加上身份列非空即可同时覆盖这 4 个；不要扩到全部键分量，`earnings_forecast.update_flag` 是合法可空的键分量。

## 六、fail-closed 范围建议

| 层级 | 范围 | 要求 |
| --- | --- | --- |
| 机制层 | 48 个数据集，无条件 | ① 无规则时结果为「未配置」，不得输出 `passed=True`，不得生成 `passed` 质量证据，`l1_l2_attested` 须区分「已检查」与「未配置」；② 规则文件解析失败时启动失败，不再告警后跳过（N2）；③ 规则名不在 `RuleType` 内时加载失败（N3）；④ 穷举守卫：每个 `Dataset` 满足「有规则文件」或「在豁免登记表内」，二者皆否即测试失败 |
| 数据集层 | 现有 29 个加 `calendar` | 必须有真规则并实际执行 |
| 豁免层 | 其余 18 个 | 进登记表，逐条写明覆盖层、残余缺口、复核触发 |

裁决时需要知道的三点：

- **机制层的四条与数据集价值无关，是本票建议列入残余计划的必修项。** 第 ① 条修的是研究⑨差距 1 的同一根因，和本票 19 个数据集是否补规则互不依赖。
- **不建议为其余 18 个数据集逐个补规则文件。** 它们的 L1 已被其他层覆盖，逐个补文件会把 29 个数据集的接入成本再推高，且规则使用富集前的 `source_ticker` 键，只能手写。如果裁决倾向「48 个一律有规则文件」，甲类 14 个的最小规则可以从 `ColumnMapping` 与 `_PRIMARY_KEYS` 机械生成，但那是形式覆盖，不增加保护。
- **生产上真正拦住写入的是 A、E、F 层的守卫。** 台账当前态 61,234 行里非成功 6,990 行：`WRITE_ERROR` 3,589、`FETCH_ERROR` 3,393、`UNKNOWN_ERROR` 5、`ETF_COVERAGE_PENDING` 1、`EMPTY_DATA_UNEXPECTED` 1、`DQ_BLOCKED` 1（P7）。规则文件贡献的拦截是 `index_daily` 2014-06-01 一个键，而那天是周日。台账只保留最近一次尝试，这个数字是当前态，不是历史累计。

与研究①两条建议的对应：G8 提出为 9 个时序或事件数据集补最小规则，核对后其中 6 个（`stock_status`、`global_index_daily`、`index_valuation`、两个 `top10_*`、`etf_dividend`）已有等效，3 个（`futures_daily`、两个 `earnings_*`）归入白名单。A9 把 `calendar` 列进「不配规则」的十个参考数据集，核对后它恰恰是唯一需要补规则的。

## 七、白名单候选清单

| 类别 | 数据集 | 覆盖层 | 复核触发 |
| --- | --- | --- | --- |
| 甲 · 等效已够，initial-focus（10 个） | `stock_basic`、`etf_basic`、`index_basic`、`global_index_daily`、`stock_status`、`etf_reference`、`industry_classification`、`industry_mapping`、`namechange`、`st_history` | 表约束、适配器构造保证、发布门 | 覆盖层变更时复核（表结构迁移、`ParquetStore` 键处理、适配器收敛逻辑、发布门键声明）；任一出现键重复或空键导致的身份事故，立即补规则。触发条件沿用研究① A9 |
| 甲 · 等效已够，experimental（4 个） | `etf_dividend`、`index_valuation`、`top10_holders`、`top10_floatholders` | 稀疏 PIT 门、身份过滤、适配器收敛 | 晋级前复核；`etf_dividend` 另加 E3 首次带分红的 ETF 回放 |
| 乙 · 低价值暂缓（4 个） | `futures_daily`、`futures_basic`、`earnings_forecast`、`earnings_express` | 仅存储层的键列缺失与日期锚校验 | 晋级前必须先有规则文件；或由存储层的身份列非空检查一次性覆盖 |

甲类 14 个加上乙类 4 个共 18 个，与补规则的 `calendar` 合计 19 个。建议把「有 DQ 规则文件」列为 experimental 的晋级条件之一（`catalog/metadata.py:257-261`，现有三条不含质量项），并让穷举守卫执行一条规则：initial-focus 数据集不得出现在乙类豁免里。这样乙类的复核触发不依赖人记得。现状是晋级只改一处静态集合，晋级条件只是目录里的说明文字，没有代码读它来把关。

## 八、票面之外的发现

以下七项在核对中发现，超出「19 个数据集是否有等效校验」的票面，供裁决票归入相应维度。

- **N1 空过被记成已证明（与研究⑨差距 1 同根，优先级最高）。** `quality_evidence` 的生成条件是「检查器非空」而不是「有规则被执行」（`post_ingest.py:420,513-525`、`instrument_ingestion.py:378,400-412`），证据提交与收盘校验照单接受（`evidence_commit.py:512-513`、`result_handler.py:186-262`、`jobs/eod_evidence.py:178-212`）。L3 巡检对无规则的数据集返回 `applicable=False`（`patrol.py:111-119`），是更诚实的先例，L1/L2 可以照此改。
- **N2 规则文件写坏会被静默跳过。** 缺 `description` 字段的文件加载时只记一条告警，该数据集随即变成无规则并空过（P4b，`di/quality.py:50-60`）。当前 29 个文件都正常加载，用户覆盖目录不存在（P5）。
- **N3 规则名不参与校验。** 规则以 `list[dict[str, Any]]` 原样读入，`not_nul` 这样的拼写错误会被加载成一条永不触发的规则，空键帧照样通过（P4c，`spec.py:231-239`、`technical.py:92`）。这是 #529 同形的残留，研究⑨已指出，本探针确认它在加载路径上成立。
- **N4 不应为空的参考数据集接受空响应成功。** 空帧守卫名单只有 6 个全市场日频数据集和 3 个带起始日的数据集。`stock_basic`、`etf_basic`、`index_basic`、`industry_classification`、`industry_mapping`、`futures_basic`、`futures_daily`、`index_valuation` 的空响应会被提交为零行证据并记成功，新鲜度也按有数据看待（`catalog_freshness.py:243-255`）。`calendar` 的空响应同样记成功，只有请求窗口内完全没有日历行时发布门才会拦下。这是代码阅读结论，未实测。规则文件修不了这一类，修法是给「不应为空」的数据集另立名单。
- **N5 `etf_basic` 适配器静默丢行。** `_exchange_listings` 过滤掉没有上市日期或交易所不在 SSE、SZSE 的行，不记录丢弃数量（`etf.py:76-81`）。这是 #513 的品种边界设计，但在 ETF 身份与市场分类仍是高发缺陷族（研究⑨差距 2）的当下，丢弃数量值得留痕。它和 N4 会叠加：`list_date` 是映射里的类型列，供应商若不再返回该字段，整批会被补成空日期后过滤为空（P9 已实测前半段），随后按空响应记成功；ETF 行情那条路另有空名单即报错的守卫（`etf.py:84-93`），`etf_basic` 自己的摄取路没有。
- **N6 `industry_classification` 的空代码会变成字符串 "None"。** 服务层用 `str(row["industry_id"])` 取值（`services/metadata/instrument.py:779,832`），空值会落成一个名为 None 的行业。实存 0 行（P5）。一行守卫即可，不必加规则文件。
- **N7 `quality_profile` 是死标签。** 目录里每个数据集都带 `quality_profile="default"`（`metadata.py:548`），生产代码没有任何读者。它本可以是豁免登记的落点。

## 九、证据引用

**票与兄弟报告（`docs/`）**

- `evidence/734-local-handoff/local-tickets/local-093.md:11-18`（问题与取证指路）
- `evidence/734-local-handoff/local-tickets/local-082.md:18-25`（裁决约束）
- `research/data-final-review-2026-11-23/01-completeness.md:113`（三处放行分支）、`:138`（G8）、`:157`（A9 十个参考数据集）
- `research/data-final-review-2026-11-23/09-extensibility.md:68-73`（DQ 覆盖与无 schema 校验）、`:193`（差距 1）、`:210`（候选 2）、`:278`（未验证事项）

**DQ 机制**

- 无规则即通过：`packages/data/src/ditto_data/quality/engine.py:78-81`、`:145-147`
- 写入门与未配检查器放行：`packages/application/src/ditto_application/processes/ingestion/quality_gate.py:23-24`
- 空过记成已证明：同目录 `post_ingest.py:348-357,420,513-525`、`instrument_ingestion.py:325-333,378,400-412`、`ingestion_evidence.py:284`、`evidence_commit.py:512-513`、`result_handler.py:186-262`
- 收盘校验只核日期、校验和、行数：`apps/backend/src/ditto_apps/jobs/eod_evidence.py:178-212`
- L3 的 `applicable=False` 先例：`packages/application/src/ditto_application/processes/quality/patrol.py:111-119`
- 加载器跳过坏文件：`packages/data/src/ditto_data/di/quality.py:45-60`
- 规则不校验：`packages/data/src/ditto_data/quality/spec.py:231-239`、`quality/checkers/technical.py:79-92`
- 稀疏 PIT 门：`packages/application/src/ditto_application/processes/ingestion/sparse_pit.py:33-90`

**适配器**

- 转换器三种缺列处理：`packages/data/src/ditto_data/sources/tushare/processors/transformer.py:78-79,88,91,112-125`
- 单日守卫：`packages/data/src/ditto_data/sources/tushare/adapters/_guards.py:20-64`
- `stock_status` 合并器：`.../adapters/stock.py:489-592`、`.../processors/merger.py:52-109`；`namechange` 歧义键：`stock.py:776-852`；`st_history` 收敛：`stock.py:661-691`
- `etf_basic` 过滤：`.../adapters/etf.py:76-81`；`etf_dividend`：`etf.py:403-472`
- 全球指数白名单：`.../adapters/index.py:227-304`
- 期货：`.../adapters/futures.py:127-171,190-225`
- 业绩预告与快报：`.../adapters/fundamental.py:364-407,448-483`
- 指数估值：`.../adapters/capital_market.py:466-510`
- 前十股东收敛：`.../adapters/capital_flows.py:60-105,189-218,381-451`；空知识日出口丢弃：`.../fundamental_source.py:456-484,514-583`
- 行业：`.../adapters/industry.py:222-255`
- ETF 参考声明校验：`packages/data/src/ditto_data/sources/reference_config.py:114-134,166-272`

**写入与存储**

- 路由与逐数据集处理：`packages/application/src/ditto_application/processes/ingestion/dataset_registry.py:76-106,384-406,654-1064`
- 写入器：同目录 `data_writer.py:774-845`（历史与 ETF 参考）、`:1010-1025`（全球指数）、`:1060-1084`（`stock_status`）、`:1116-1201`（期货、业绩、指数估值）、`:1443-1507`（身份过滤）、`:1623-1629`（`etf_dividend` 复用 `save_dividend`）、`:1708-1792`（前十股东）、`:1842-1863`（基础信息）
- 元数据服务：`packages/data/src/ditto_data/services/metadata/instrument.py:757-849`（行业）、`:1005-1098`（批量登记）、`:1291-1399`（名称、ST、参考观察）
- 日历写入：`packages/data/src/ditto_data/services/metadata/calendar.py:219-224`、`storage/metadata/calendar/calendar_writer.py:51-85`
- Parquet 键处理：`packages/platform/src/ditto_platform/foundation/storage/parquet_store.py:136-137,243,296-337`、`parquet_write.py:94-128`、`packages/data/src/ditto_data/storage/base/dataset_writer.py:79-92`
- 物理键声明：`packages/data/src/ditto_data/di/market.py:66-71,172-247`、`di/capital.py:168-178,257-277`、`di/fundamental.py:152-182`、`storage/fundamental/specs.py:46-103`
- SQLite 写入器与表结构：`packages/data/src/ditto_data/storage/base/sqlite_table_writer.py:36-38,71-81`、`packages/data/src/ditto_data/scripts/schema.sql:56-85,113-128,144-186,277-306,523-548`
- 主键声明无人用于写入门：`packages/data/src/ditto_data/catalog/dataset_spec.py:154-305`，唯一读者是 `queries/provider_snapshot.py:121-130`

**发布门与消费门**

- 发布门键校验：`packages/data/src/ditto_data/services/canonical_data.py:453-533`；唯一构造点：`packages/application/src/ditto_application/processes/ingestion/frozen_history.py:813-863`
- 冻结范围与发布清单：`frozen_history.py:1046-1180`（现金分红）、`:1599-1629`（可读性校验）、`:1801-1831`、`:1861-1902`
- 成熟度与晋级条件：`packages/data/src/ditto_data/catalog/metadata.py:187-261,548`
- 消费门：`packages/application/src/ditto_application/catalog_maturity.py:19-21,83-107`、`queries/_maturity_gate.py:13-31`；调用点 `queries/capital.py:221,236,369`、`queries/fundamental.py:345,360`、`queries/futures.py:72,98`、`queries/market.py:249-258`、`builders/service_factory.py:979,1220`
- 消费者：`packages/features/src/ditto_features/materialization/dependency_registry.py:158-164`、`factors/core_daily_catalog.py:50-55`；`packages/application/src/ditto_application/providers_selection.py:133,184,317`、`queries/metadata.py:70,87-101`、`processes/execution/manual_sizing_context.py:330`、`queries/published_paper_inputs.py:74`、`processes/execution/strategy_runtime.py:51-58`

**本轮只读探针（2026-11-23 11:25–11:40）**

| 探针 | 做了什么 | 结果 |
| --- | --- | --- |
| P1 | 用 `top10_holders` 形状的映射跑 `_transform_impl`，逐个制造缺列、坏日期、非数值 | 重命名列缺失、透传列缺失、键列缺失、非数值 4 种报错；同名类型列缺失补空值；坏日期得空值 |
| P2 | 用 `futures_daily` 键形跑 `ParquetStore.write` 与 `ParquetDatasetWriter.write` | 键列缺失、日期锚为空、`verify_identical` 下异值重复 3 种报错；值列缺失、非日期键为空、同值重复、`keep_last` 与 `error` 下异值重复 4 种静默 |
| P3 | 内存库按 `trading_calendar` 结构建表 | `trade_date` 为空且 `is_open` 非空的行被接受 2 行 |
| P4 | 加载 29 个真实规则文件，与 48 个 `Dataset` 成员比对；临时目录里放坏文件 | 有规则 29、无规则 19、无游离文件；19 个对无关列表全部通过；缺 `description` 的文件被跳过；未知规则名被加载且不触发 |
| P5 | 以 `mode=ro` 打开 `data/metadata/metadata.sqlite` | `quarantine_failed_data` 0 行；日历空日期 0 行；`industry_basic` 异常 0 行；`instrument.exchange` 与 `instrument_mapping.source_ticker` 空值 0 行；名称历史 3,581 行、ST 历史 1,852 行、参考观察 2,310,995 行；用户规则覆盖目录不存在 |
| P6 | `ingestion_log` 按 19 个数据集统计 | 19 个全部有成功记录；除 `calendar`（年度窗口，末日记 2027-12-31）与 `etf_reference`（11-21）外，最近成功日落在 11-16 至 11-20；`DQ_BLOCKED` 全库只有 `index_daily` 1 个键 |
| P7 | `ingestion_log` 非成功行的错误码分布 | 见第六节第三条 |
| P8 | 9 个 parquet 库惰性扫描键列空值与重复键 | 20,936,269 行，重复键 0；空键只有 `earnings_forecast.update_flag` 1 个 |
| P9 | 用 `ETF_BASIC_MAPPING` 转换一个没有 `list_date` 的两行响应，再过 `_exchange_listings` | 转换后 `list_date` 两行均为空，过滤后 0 行；补上 `list_date` 后 2 行保留 |

## 十、未验证事项

- **逐数据集适配器的行为来自代码阅读。** 探针只覆盖了通用层（转换器、Parquet 存储、SQLite 约束、DQ 加载器）和 `etf_basic` 的一个缺列场景（P9），没有为每个适配器伪造供应商响应实测。
- **L1 之外的等效没有系统核对。** 本票核对的是 L1 四项。值级与跨表一致性的校验（研究① G8 提到的「最小规则」如果指 L2/L3）只在与结论直接相关处提及，未逐数据集盘点。
- **N4 是代码阅读结论。** 没有伪造空响应走一遍摄取链；`futures_daily` 与 `index_valuation` 在交易日是否可能合法为空，也没有对照交易所日历核实。
- **台账数字是当前态。** `ingestion_log` 每键只留最近一次尝试，历史上被 DQ 拦下后又恢复的键不会出现在 P7 的统计里。
- **收盘校验对空证明的接受是代码推断。** 没有构造一条空过数据集的证据去实际走 `eod_evidence` 校验。
- **发布门对 4 个数据集的覆盖按冻结清单的代码路径判断。** 当前规范版本只含 13 只固定池的 ETF，没有逐个读回这 4 个数据集在已发布版本里的实际校验记录。
