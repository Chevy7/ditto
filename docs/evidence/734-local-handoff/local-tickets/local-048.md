# 个人规模的存储与物化方案证据

- 本地 ID：local-048
- 状态：已完成（研究）
- 标签：wayfinder:research
- 负责人：无（research_storage 已完成研究与复核）
- 父票：[个人量化数据架构定案与迭代路线](local-047.md)
- Blocked by：无
- 创建/更新：2026-11-17
- GitHub 同步：未同步；URL：无

## Question

一手资料支持哪些可复用数据构建模式？个人全市场日线是否需要 lakehouse、独立 PIT 服务、feature store 或逐 run 重建？比较 SQLite + 不可变 Parquet 清单与 Delta-rs/Iceberg 的未来维护成本，核查行业泛化并明确升级触发条件。

## 2026-11-17 Resolution

研究与独立复核完成。证据正文：[个人量化数据存储与物化一手核查](../../../research/2026-11-17-personal-data-storage-evidence.md)。

推荐原始观察档案与单一版本化规范数据；共享版本应是基础能力，增量优化按测量推进。SQLite 窄发布目录适合单机单写；Delta-rs 无需 Spark，但单表事务不能替代多表版本组合和业务 PIT。没有证据支持“行业中位数”“Qlib 无 PIT”或先降低哈希校验等原泛化。

后续复核指出性能基线必须比较相同物化阶段；短窗窄列下整文件校验可能抵消 Parquet 裁剪，需测试决定分区粒度。该反馈已纳入实施规格。

研究分支：`codex/research/personal-data-architecture`；成果已复制到仓库持久文档，研究分支/临时 worktree 不再是交接所必需的唯一来源。本轮未运行性能基准或产品测试，未更改产品代码。
