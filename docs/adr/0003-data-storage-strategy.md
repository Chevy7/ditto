# 0003 - Data Storage Strategy

Status: Superseded by [ADR 0021](0021-lean-two-tier-data-lake-and-quant-platform-simplification.md) & [ADR 0024](0024-five-domain-storage-layout-three-sqlite-and-metadata-retirement.md)

Date: 2024-01-01（2026-11-17 修订：local-050 规范数据发布；此前 #396 移除 DuckDB 查询轨）

## Context

A quantitative trading system needs to store:
1. **Market data**: Daily OHLCV for stocks/ETFs (large volume, time-series)
2. **Metadata**: Security master, trading calendar (small volume, relational)
3. **Point-in-Time (PIT) data**: Historical identifier mappings
4. **Pipeline state**: Data ingestion tracking

We need a storage strategy that balances:
- Query performance
- Storage efficiency
- Data integrity
- Simplicity (single-user, Windows environment)

## Decision

We adopt a **hybrid storage approach**:

### Market Data: Parquet with Year Partitioning
- **Format**: Apache Parquet with zstd compression
- **Partitioning**: By year (e.g., `stock_daily/2024.parquet`)
- **Library**: Polars for read/write
- **Advantages**:
  - Columnar compression (10-100x smaller than CSV)
  - Fast partial reads (column projection)
  - Random access via year partitions

### Metadata: SQLite with Thread-Local Pool
- **Format**: SQLite database
- **Connection**: Thread-local connection pool
- **Features**:
  - ACID transactions
  - Foreign key constraints
  - PIT support via effective_from/effective_to columns
  - File locking for concurrent access

### Query Path: Polars Only（2026-10-03 修订）
- 分析查询统一经 Polars DataFrame 管道（含 `PITQueryService` 的快照绑定
  PIT 可见性过滤），不存在第三条 SQL 查询轨。
- 原承诺的"DuckDB Views over Parquet"查询轨从未在生产路径接线，库文件
  从未生成；#396 删除其引擎、装配与 `duckdb` 依赖。

### 不可变规范发布（2026-11-17，local-050）

源观察与规范消费版本承担不同职责。显式准备任务固定来源集合、身份映射、规则和代码/环境，完成业务检查后发布；运行固定已完成版本并直接读取 Parquet，不隐式重放来源。无满足范围的版本时返回“先准备数据”。生产迁移及验收状态以 `local-050` 为准，不以本 ADR 表示全部消费者已切换。

首版由一个构建/发布锁保护，分区文件和清单按实际内容寻址、不可覆盖；文件落盘并校验完成后，短 SQLite 事务登记版本并切换对应范围的当前指针。失败可以留下不可见孤儿，不能暴露半版本或破坏当前版本。更新重建完整受影响分区，内容未变的文件共享；不能证明局部等价时扩大重建。

首次读取完整校验实际解析的固定字节，日期/证券/列筛选仍由 Polars 完成。校验扫描必须计入性能测量，不以 mtime 或仍会读盘的 LazyFrame 作为已验证缓存。年分区为当前已测候选；全窗/窄窗和完整准备预算继续由实测验收，不引入新的数据库或存储引擎。

```text
state_root/canonical/
├── objects/<sha256>.parquet   # 不可覆盖的规范分区
├── versions/<sha256>.json    # 固定来源、范围、规则、环境及实际文件
├── catalog.sqlite           # 已完成版本、撤销状态、按范围的当前指针、收盘批次登记
└── publish.lock             # 单写者；读者消费已完成版本
```

日常收盘按 A 股和 ETF 分别发布。每个范围在切换自身指针的同一事务登记精确业务日、范围版本及时间。
同日后补合并该日登记，保留其他范围已登记的原版本和时间。跨范围用途要求同一业务日的两份证据。
明确要求联合发布或历史联合存档时，仍一次事务登记所需范围。历史存档保留较新的当前指针。
目录提交后，由实际读取和完整对象核验产生可用证据。即使进程在回执落盘前退出，重新核验仍以原登记版本及时间为准。
旧目录可直接读取，缺少登记的历史版本保持时间未知。新版发布时按需创建附加表，旧版读取器仍可使用原目录和指针表。
恢复校验同时检查登记引用的固定版本、范围和业务日。

发布服务与绑定版本的读取归 data；准备与运行编排归 application；apps 注入显式 state/cache 路径。旧方案尚未上线，不提供双轨兼容、旧产物迁移或历史环境恢复；当前正确版本、在途固定输入和 PIT 必需的披露/修订证据仍须保留。实际恢复验收和完整性能达标是交付条件。工作台基线及各用途的历史覆盖边界见 [ADR 0019](0019-data-availability-by-use.md)。

## Consequences

### Positive
- **Parquet** provides excellent compression and query performance
- **Year partitioning** allows efficient date-range queries
- **SQLite** is lightweight, requires no server setup
- **PIT support** ensures historical accuracy
- **单一查询轨**（Polars）减少引擎与依赖维护面

### Negative
- **SQLite** has limited write concurrency (acceptable for single-user)
- **Year partitions** require manual management
- **No built-in replication** (acceptable for single-user)
- 更正需要写新的完整分区；旧对象不原地覆盖。文件与 SQLite 不共享事务，故必须先完成文件再登记发布。
- 跨年复杂分析失去 SQL 引擎选项（当前无此类生产查询；如出现按需评估）

## Alternatives Considered

### PostgreSQL instead of SQLite
**Rejected**: Overkill for single-user system. Requires server setup and adds operational complexity.

### HDF5 instead of Parquet
**Rejected**: HDF5 has worse tooling support and is less flexible for schema changes.

### All data in SQLite
**Rejected**: SQLite is inefficient for large time-series data. Storage and query performance would be poor.

### InfluxDB/TimescaleDB
**Rejected**: Time-series databases are overkill for daily data. Parquet + Polars is sufficient and simpler.

### DuckDB SQL analytics track
**Rejected (2026-10-03)**: 引擎、DI 装配与依赖从未被任何生产查询消费，
作为第三查询轨只会误导方向；分析查询由 Polars 管道承担。

### Cloud storage (S3, Azure Blob)
**Rejected**: We're a single-user Windows system. Local storage is simpler and has no latency.

## Related Decisions

- [ADR 0001 - Project Stack Selection](0001-project-stack-selection.md)
- [ADR 0002 - Monorepo Structure](0002-monorepo-structure.md)

## References

- Design docs: `docs/design/02_data_design.md`
- 数据层精简审阅（历史归档 `data-layer-review-2026-10.md`）（D11：移除无消费者的 DuckDB 第三查询轨）
