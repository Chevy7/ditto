# 冻结架构调研：我们的实现、业界对照与个人量化平台成本（2026-11-17）

> 2026-11-17 后继裁决：本文为初步研究，执行建议已由 [local-050](../evidence/734-local-handoff/local-tickets/local-050.md) 替代。当前 payload 是归一帧、摘要为逻辑 XXH3，并非原始 HTTP 字节 SHA；复现还需固定映射、规则、代码与环境，不能仅靠 frozen_at。直接读规范 Parquet 是必做，pin 不再等待扫参触发；旧计时仅为历史基线。勘误与一手依据见[存储研究](2026-11-17-personal-data-storage-evidence.md)及 [PIT 研究](2026-11-17-pit-release-semantics-evidence.md)。

触发：#766 全窗历史重建单次 ~1.5-2h+（冻结 ~70 分钟为大头），用户要求调研
优化空间。实测数据采自真跑 `62d460bb…`（进行中）与真实根。

## 1. 我们的实现实测

### 1.1 架构职责（冻结=数据平台→回测引擎的正确性边界）

PIT 钉死（`frozen_at` 截断快照可见性）+ 证据身份（逐行 source_snapshot_id，
payload 字节 sha256）+ 血统收敛（逐 (标的×日) 格多版本裁决 KEEP_LAST）+
知识日过滤 + 派生语义一次算清（停牌估值/锚/执行状态）——同 frozen_at 必
然同字节同结果，回放因此秒级。

### 1.2 分段耗时（真跑 62d460bb 实测，5,846 标的 × 2014-2026 全窗）

| 段 | 实测 | 备注 |
| --- | --- | --- |
| stock_daily 冻结 | 167s | 25.5M 行/14 chunk |
| adj_factor | 182s | 25.5M 行 |
| **stock_status** | **645s** | 25.6M 行——**快照 vintage 最多**（47k 快照里 status 占比最高：回补多轮叠加），血统裁决最贵 |
| stock_limit | 154s | 25.6M 行 |
| index_daily+锚搜索 | ~40s | 六次 span 扩窗探锚 |
| dividend 血统 | ~245s | 61 chunk（local-026 已 407x 提速后） |
| 财务合并 | ~40min（历史基线） | 六端点×窗口行身份——**最大单段**，本次进行中 |
| 合计冻结 | ~70min | 回放段时长待首通补录 |

### 1.3 磁盘实测（个人平台规模）

| 项 | 值 |
| --- | --- |
| data/ 总量 | **21G**（含 5G 备份×1；净 ~16G） |
| provider_payloads（不可变证据） | 5.8G / **47,414 快照 / 2.06 亿行** |
| metadata.sqlite | ~3.9G——大头**不是摄取日志**，是 valuation_metrics(1G)/margin_trading(0.5G)/etf_reference_observation(0.35G) 等指标明细+索引 |
| market/fundamental canonical | 475M+276M |

## 2. 业界实现细节

### 2.1 Zipline（Quantopian 一脉，[文档](https://zipline.ml4trading.io/bundles.html)）

显式 `ingest` 构建时间戳 bundle（bcolz 列存），**多回测共享复用**；重建=
全量重 ingest（社区工具 zipline-refresh 做增量减负）。**无 PIT 修订语义**
（map 只管改名连续性）——数据进 bundle 即「当前口径」。

### 2.2 LEAN（QuantConnect，[格式文档](https://www.quantconnect.com/docs/v2/lean-cli/datasets/format-and-storage)）

`Data/{SecurityType}/{market}/{Resolution}/{ticker}.zip` 平面 zip/CSV +
**map_files（迁码史）** + **factor_files（拆分/分红复权）** 辅助 zip，日更。
回测直接读本地文件，**复用**。map_files 正是业界对我们「迁码别名」问题的
标准答案（Ditto 本周用 instrument_mapping 别名窗独立解决了同款问题）。
无证据级 PIT（文件即当前事实）。

### 2.3 Qlib（微软，[论文 arXiv:2009.11189](https://ar5iv.labs.arxiv.org/html/2009.11189)、[数据层文档](https://qlib.readthedocs.io/en/v0.9.7/component/data.html)）

每标的一个二进制文件（列式紧凑格式）→ RAM 数组态供向量化科研；**表达式
缓存**（算过的特征落盘复用）+ **日级特征预计算缓存**（夜间批任务）——
「冻结一次、扫参多次」的科研工作流典范。**默认无 PIT 修订语义**（数据是
当前口径，PIT 需专用数据集）。

### 2.4 机构自营/研究台

双时态仓库（kdb+ 日分区 append-only / Snowflake AS OF 视图）为标准形态；
as-of 抽取通常**物化并缓存复用**（按研究项目 pin）。

## 3. 对比

| 维度 | Ditto | Zipline | LEAN | Qlib | 机构 |
| --- | --- | --- | --- | --- | --- |
| PIT/证据身份 | **最强**（双时态+逐行快照 sha256） | 无 | 无 | 默认无 | 有（仓库级） |
| 修订收敛 | 逐格 KEEP_LAST（每次重算） | 进 bundle 即定 | 文件即定 | 文件即定 | 仓库 AS OF |
| 冻结复用 | **每次重冻结**（2026-11-15 裁决） | bundle 复用 | 文件复用 | 缓存复用 | 物化复用 |
| 迁码处理 | instrument_mapping 别名窗（本周） | map 连续性 | map_files | 无 | 各自 ETL |
| 全窗准备成本 | ~70min/run | ingest 一次后≈0 | 下载后≈0 | 预计算后≈0 | 抽取一次 |

**结论**：概念层我们与机构同构（双时态证据）；差异在**复用策略**——业界
全部 amortize（冻结/物化一次，多次消费），我们是纯派（每次从证据重算）。
纯派的代价在科研扫参场景被放大（同一问题改一个参数=又一轮 70min 冻结）。

## 4. 个人量化平台成本视角

- **存储**：21G（净 16G）对个人完全可负担（一块 1T SSD 装得下十年增量；
  Qlib 全市场日线 ~2-3G、LEAN 日线 zip ~数 G 同量级）。存储不是矛盾主面。
- **时间**：矛盾主面。70min 冻结对「一票一次收官」的验收跑可接受；对
  迭代科研（日多次扫参）不可接受。
- **正确性**：Ditto 的 PIT 强度是差异化资产（回测可审计可复现），不应
  为速度降级——优化应保语义。

## 5. 优化选项（按 ROI 排序，保 PIT 语义为前提）

1. **冻结产物可复用（pin 复用复议）**：上次否决的主因是知识日漂移风险；
   若 pin 显式携带 (frozen_at, 输入身份指纹) 且复用前校验指纹一致，
   语义可保。工程量：中。收益：扫参场景 70min→分钟级。**最值得复议**。
2. **财务合并段优化（~40min 最大单段）**：先 profile（六端点串行？窗口
   身份逐行守卫？），候选：端点间并行、谓词下推。工程量：中。收益：
   冻结总时长可能砍半。
3. **status 血统段（645s）**：根因=快照 vintage 叠加（多轮回补）。候选：
   血统选择下推 SQL/预计算最新观察索引（对齐 #623 的「瞬态过滤下沉 SQL」
   教训）。工程量：小-中。收益：-8~10min。
4. **Qlib 式特征/因子层缓存**（远期）：在冻结帧之上加表达式缓存，服务
   多因子科研。工程量：大。触发条件：因子研究成主力工作流。
5. **LEAN 式 map_files 采纳**：不需要——instrument_mapping 别名窗已覆盖
   且更强（PIT 窗口）。

## 6. 建议

立一张裁决票：①pin 复用是否复议（建议：带输入身份指纹的保守版）；
②财务段 profile+优化排期；③status 血统下沉。存储侧无动作（成本可忽略）。

## 来源

- [Zipline bundles 文档](https://zipline.ml4trading.io/bundles.html) ｜ [bcolz ingest（SO）](https://stackoverflow.com/questions/58154156/how-to-ingest-non-one-minute-data-in-zipline) ｜ [zipline-refresh](https://pypi.org/project/zipline-refresh)
- [LEAN 数据格式](https://www.quantconnect.com/docs/v2/lean-cli/datasets/format-and-storage) ｜ [map/factor 机制](https://www.quantconnect.com/forum/discussion/15611/downloading-lean-data)
- [Qlib 论文](https://ar5iv.labs.arxiv.org/html/2009.11189) ｜ [Qlib 数据层](https://qlib.readthedocs.io/en/v0.9.7/component/data.html) ｜ [Qlib 仓库](https://github.com/microsoft/qlib)
