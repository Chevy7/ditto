# 个人量化数据存储与物化复用：一手证据复核

日期：2026-11-17。范围：为[架构裁决简报](2026-11-17-architecture-verdict-brief.md)提供决策依据；本文件是研究结论，不表示用户已经接受架构。未运行新性能测试，简报中的容量与耗时只作为历史记录使用，不作为本次实测。

## 结论

**推荐目标是“原始观察档案 + 一套版本化规范数据”，由多个运行共享同一已发布版本。** `latest` 是已发布版本的指针，精确版本是回测输入；不必同时维护独立的 mutable 消费层和逐 run 从原始证据重建的冻结路径。这里的“冻结”保留为绑定不可变身份的动作，不再默认意味着全量重新加工。

这是基于个人单机、全市场日线、低写并发的工程推断，不是“行业中位数”的统计结论。归一后的规范数据必须保留历史可见性所需的修订信息；文件版本本身不能替代 PIT。

## 已核验的行业事实

| 一手资料 | 可以支持什么 | 不能支持什么 |
| --- | --- | --- |
| [Zipline bundles](https://zipline.ml4trading.io/bundles.html) | ingest 产物由后续回测复用；`bundle-timestamp` 选择不晚于给定时间的 ingest；半途失败不会发布不完整 bundle | 不能把 bundle 时间直接当成每条财报的真实披露时间；也不能称 Zipline 完全没有历史数据版本 |
| [Qlib 数据层](https://qlib.readthedocs.io/en/latest/component/data.html) | 表达式和数据集可以缓存到磁盘；因子计算不需要每次重做 | 缓存不自动具备完整输入版本身份；不能由此推导个人平台必须部署独立 feature store |
| [Qlib PIT 数据库](https://qlib.readthedocs.io/en/latest/advanced/PIT.html) | 明确支持文件式 PIT 财务数据，区分发布时间、报表期、值和后续修订索引 | “Qlib 没有 PIT”不成立；具体数据是否含足够历史版本仍须逐源检查 |
| [LEAN 格式与存储](https://www.quantconnect.com/docs/v2/lean-cli/datasets/format-and-storage) | 本地引擎读取标准目录中的压缩 CSV/JSON 文件，可重复读取同一份数据 | 文件格式说明不能证明整个系统没有 PIT，也不能证明最新本地文件足以审计所有历史源修订 |
| [Iceberg 规范](https://iceberg.apache.org/spec/) | 不可变数据文件由 manifest/snapshot 管理；快照记录表状态，创建时间服务于检查和清理 | 表快照时间并非财务原始披露时间；今天导入十年历史不会凭空产生十年前的源观察史 |
| [Delta time travel](https://docs.delta.io/delta-batch/#query-an-older-snapshot-of-a-table-time-travel) | 可以读取历史表版本；要保留可访问的旧版，日志和对应数据文件都必须存在 | “用了版本化表就可永久重放”不成立；也不自动保证 PIT |

原调研引用的 [AWS Iceberg 量化平台文章](https://aws.amazon.com/blogs/big-data/build-a-high-performance-quant-research-platform-with-apache-iceberg/)确有原文，但其试验是订单簿数据、S3、Glue 与云分析环境。它支持不可变文件与快照管理的价值，不能证明个人日线环境应采用同样基础设施，也不能把该文性能收益直接移植到 Ditto。

因此应删除或降格这些表述：“机构中位数”“业界全部如此”“Ditto PIT 最强”“feature store 是标准答案”。当前证据支持若干成熟模式，不支持行业占比或全系统正确性排名。

## 最小目标结构与成本

```text
源观察 → 原始观察档案
               ↓ 唯一归一/修订裁决/质量验证构建路径
          版本化规范数据 release
             ├─ 精确 release → 回测/研究
             └─ latest 指针 → 当前查询/Paper 输入绑定
                   ↓
             按需因子产物
```

建议优先使用 Polars、不可变 Parquet 分区和 SQLite 发布目录。SQLite 官方将低写并发的设备本地存储列为合适场景，同时明确同一数据库只能有一个写者；这与单发布者、短事务提交相符。[SQLite 适用场景](https://www.sqlite.org/whentouse.html)

此选择的维护成本不是零：需要可靠处理发布中断、重复构建、引用保留与文件/目录一致性。应限制为很小的发布协议：

1. 把所需输入快照、映射版本、转换规则和 schema 绑定为构建输入；构建阶段不读取漂移的 `latest`。
2. 先写入不可变文件，完成内容与范围校验；已有文件冲突即失败。
3. 一个 SQLite 事务登记完整 release 的 manifest 和质量证据，并更新 `latest` 指针。读者只读已完成 release，不靠扫描目录猜测成员。
4. 未改动分区由新 manifest 引用旧文件；无须为每次运行复制整个数据集。
5. 失败时旧 release 保持可读；未发布文件可成为孤儿，但不能成为可见的半份 release。文件持久化先于目录提交，恢复演练必须覆盖此顺序。

这是设计建议，并非对尚未实现协议的 ACID 认证。不能把 SQLite 事务误称为自动覆盖外部 Parquet 的事务。根[ADR 0003](../adr/0003-data-storage-strategy.md)已采用 Polars 单查询轨，2026-10 修订移除了 DuckDB；本建议没有理由恢复第三查询引擎。仓库已有 research artifact/catalog 的不可变发布模式可作为语义参照，但数据层不得反向依赖 research 平面，也不应另造横跨所有包的通用 artifact 框架。

## 是否应该直接使用 Delta-rs 或 Iceberg

不能以“需要 Spark 集群”为由拒绝它们。[Delta-rs](https://delta-io.github.io/delta-rs/latest/)支持本地文件系统，提供 Python API 与 Polars 集成；[PyIceberg](https://py.iceberg.apache.org/)不要求 JVM，也展示了本地文件与 SQLite catalog 的使用方式。

| 方案 | 长期收益 | 需要长期承担的成本 | 本轮建议 |
| --- | --- | --- | --- |
| SQLite + 不可变 Parquet + 窄 manifest | 单查询栈；发布版本能一次绑定多个数据集；运维面小 | 自己保证发布/恢复/引用安全；不提供通用表 DML 或多写者协议 | 推荐，但必须严格限制职责 |
| Delta-rs | 复用成熟单表事务、冲突检测、更新合并、压实与 time travel | 格式/读写器兼容、维护策略和 pin 生命周期；跨表一致发布仍需要业务清单 | 最有价值的升级候选 |
| PyIceberg | 标准快照、schema/partition 演进、跨引擎和对象存储生态 | catalog、兼容矩阵和维护操作；超出当前消费者需要 | 有对象存储或多引擎消费者时再评估 |

Delta-rs 官方明确其事务只覆盖单表；Ditto 的 bars、status、limit、财务等要使用一致版本组合，仍需要跨表的 release 清单。它不能替代业务质量规则、源证据或 PIT。[Delta-rs 事务边界](https://delta-io.github.io/delta-rs/latest/how-delta-lake-works/delta-lake-acid-transactions/)

这不构成无限自建的理由。**一旦自建目录开始需要通用行级 MERGE、schema/partition 演进、多发布者冲突控制、跨机器对象存储提交或多个计算引擎互操作，应停止扩大自建协议，优先重新比较 Delta-rs。** 判断依据是未来净维护成本与已出现的消费者，不是文件数量达到某个随意阈值。PyIceberg 官方本地 SQLite 示例也标注了扩展性限制，不能当作多机生产 catalog 的证明。

## 复用、增量和清理的边界

- **复用是基线，增量是优化。** 同一已发布版本应直接读取；数据变化不等于每个数据集、每个分区都重建。首版可以重新构建受影响的完整分区，先证明与全量构建等价，再考虑更细粒度。
- **因子是派生产物。** 缓存至少绑定输入 release、计算定义/版本、参数与时间可见性口径。先覆盖真实重复计算消费者，不单设在线 feature store、服务进程或 registry。
- **版本保留与缓存淘汰是两个策略。** 三份 LRU 只能限制未承诺保留的派生缓存，不能淘汰仍被留存运行引用的输入、manifest 或证据。固定“3 份捕获全部收益”尚无本地工作负载证据。
- **压实不能偷偷换掉已发布文件。** 产生新文件/新版本，让旧 pin 仍指向旧文件。Delta-rs 自身也提醒 vacuum 会使旧版本失效，因此无论技术选型如何都要先约定保留语义。[Delta-rs 表维护](https://delta-io.github.io/delta-rs/latest/usage/managing-tables/)
- **不把完整性抽查当作已证实提速手段。** 简报没有独立给出哈希成本；已知大头是合并、join 与排序。先移除重复全量加工，再 profile；不为未经证实的性能收益削弱完整性保证。

## 决策建议与待验证点

本轮可推荐目标结构，不能承诺“秒级完成全量读入”或“日更必定若干分钟”。验收应分开记录：版本解析与绑定、首次数据加载、无变化复用、单日更新、历史修订、整套重建的耗时和峰值内存。

优先顺序：明确 release/PIT 身份与保留语义 → 单一发布路径与完整性/崩溃验证 → 多运行复用与当前查询统一入口 → 受影响分区重建 → 对真实瓶颈做局部优化。源证据 GC、通用增量计算、专用血统索引和整型键优化都不应因它们“业界成熟”而自动加入首期。

若用户选择常态分钟线、多机器写入或严格永久逐字节重放，需要重估文件布局、保留预算和运行环境固定成本；这些是产品承诺变化，不是当前数据量自然推导出的结论。
