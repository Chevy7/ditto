# 回测数据路径调研：证据层 vs 消费层、业界分档与因子分层（2026-11-17）

> 2026-11-17 后继裁决：本文初步建议已由 [local-050](../evidence/734-local-handoff/local-tickets/local-050.md) 替代。目标是来源观察档案加一套版本化规范 Parquet，立即解决重复准备和直接读取性能；不维持三套消费事实、不等扫参触发、不随机抽查完整性、不引入独立 feature store。表版本回溯不等于金融 PIT，“机构中位数”等泛化不能作事实依据，见[存储研究](2026-11-17-personal-data-storage-evidence.md)与 [PIT 研究](2026-11-17-pit-release-semantics-evidence.md)。

触发：用户对架构的根本质疑——「业界回测走证据层吗？我以为就是走消费层；
因子怎么区分证据/消费？我们的设计是否太理想化？」。前篇：
[冻结架构调研](2026-11-17-freeze-architecture-research.md)。

## 1. 业界回测数据路径：三档实况

### 档 1：个人/开源框架（人数最多的一档）

Zipline（bundle）/backtrader/LEAN（zip 文件）/Qlib（二进制）——**回测
直接读消费层**（预构建的包/文件/内存数组），**无证据层、无观察史**。
PIT 正确性是用户自己的责任：要么买 PIT 数据，要么接受幸存者/复权偏差。
用户直觉「回测=走消费层」=这一档，是业界**中位数以下的多数派**。

### 档 2：机构中位数（golden source + PIT 服务层 + 物化 as-of 抽取）

- 数据团队维护 PIT 正确的"研究库"：自建双时态库，或**买 vendor 的
  PIT 数据**（S&P Capital IQ / FactSet 的 point-in-time 产品——观察史
  由 vendor 维护，机构真金白银为它付费，证明这层数据有市场价值）；
- 回测读**共享的、缓存的、定时刷新的 as-of 物化抽取**——不是每次
  从原始证据重算；
- 现代云版本=[AWS 用 Iceberg 建量化研究平台](https://aws.amazon.com/blogs/big-data/build-a-high-performance-quant-research-platform-with-apache-iceberg)：
  lakehouse 表+**time travel**，回测 `AS OF VERSION` 读表——Iceberg
  快照版本≈我们的证据层 vintage，**物化表读取≈我们缺的共享 as-of 层**。

### 档 3：我们（Ditto）

证据层（≈Iceberg time travel 角色：不可变+观察史+内容寻址）+
**每 run 从证据重算冻结帧**（无档 2 的共享 as-of 物化）+
消费层（latest-wins，活体/查询）。

## 2. 对号入座的诚实结论

| 部件 | 业界对照 | 判定 |
| --- | --- | --- |
| 证据层（不可变+vintage） | 档 2 标配（vendor PIT/Iceberg time travel） | **不过度**：本周回溯差异诊断、dividend 裁决可回滚、源端行为取证全靠它；5.8G 存储 |
| 消费层 latest-wins | 各家 serving 层同构 | 不过度 |
| **每 run 从证据重算** | **档 2 中位数=共享 as-of 物化复用** | **偏理想**：多付 CPU；但 A 类重跑（数据修复驱动）下语义正确——你要的就是最新数据；B 类扫参才暴露成本。解=pin 复用票（挂触发） |
| 因子现算（回测内） | 业界 feature store（见 §3） | 偏理想，同 pin 机制 |

**为什么我们长成这样**：消费层天生 latest-wins（活体需要），为避免维护
第二个「PIT 服务库」而选择每 run 直接派生——用 CPU 换架构简单。这是
**工程取舍不是理念洁癖**，且在当前使用模式下代价可控。

## 3. 因子怎么分层：feature store 是标准答案

- **证据只=「源说了什么」**（行情/财报/公告原话）。因子是**我们的
  计算**，永远不是证据；
- 业界归入 **feature store/特征层**（[Quant 2.0 栈](https://altstreet.investments/blog/quant-2-architecture-modern-trading-stack-ai-mlops)
  标准件、[Qlib 表达式缓存](https://qlib.readthedocs.io/en/v0.9.7/component/data.html)）：
  派生数据+缓存+版本化，**身份=(表达式/代码版本, 输入数据指纹, 参数)**
  三要素缺一不可——因子值必须能回答「用哪版数据+哪版代码算的」；
- 我们现状：#418 因子物化已有雏形（factors/ 目录+首通 Rank IC），回测
  内因子在冻结帧上现算。终态=因子=冻结帧之上的记忆化层——**与 pin
  复用同一机制上移一层**，两票天然同族。

## 4. 真正值得讨论的「过度点」（不在三层架构本身）

**证据层校验密度**：我们每次冻结读 payload 逐快照 sha256 校验；档 2 的
Iceberg 不逐字节验（靠表级统计+提交完整性）。可降级为「登记时强校验+
读时抽查」——冻结又省一段。进优化票讨论。

## 5. 裁决建议

维持三层架构（业界档 2 同构）；补齐档 2 与我们的唯一差距=共享 as-of
物化（=pin 复用票，扫参成主力时启用）；因子层随 pin 机制同族建设；
校验密度降级作为独立小票。

## 来源

- [AWS Iceberg 量化研究平台](https://aws.amazon.com/blogs/big-data/build-a-high-performance-quant-research-platform-with-apache-iceberg) ｜ [S&P PIT vs Lagged](https://www.spglobal.com/content/dam/spglobal/mi/en/documents/general/sp-capitaliq-quantamental-point-in-time-vs-lagged-fundamentals.pdf)
- [Quant 2.0 架构](https://altstreet.investments/blog/quant-2-architecture-modern-trading-stack-ai-mlops) ｜ [W&B 量化生命周期](https://wandb.ai/site/articles/architecting-alpha-the-modern-quant-lifecycle) ｜ [缓存与可复现（Frontiers）](https://www.frontiersin.org/journals/research-metrics-and-analytics/articles/10.3389/frma.2022.861944/full)
- [PIT 回测数据实践](https://www.quant-investing.com/news/point-in-time-back-test-data) ｜ [对冲基金参考数据架构](https://aerospike.com/blog/reference-data-architecture-hedge-funds)
