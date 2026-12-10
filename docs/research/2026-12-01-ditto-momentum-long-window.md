# A 股价格动量长窗比较与源数据审计

2026-12-01，两笔隔离普通回测跑完原请求区间 2014-01-01 至 2026-11-11。实际执行首日为 2014-01-02，共 3,125 个交易日。研究运行用 `23df29a03`，初始资金 100 万元，同一 A 股池、费用、滑点与沪深 300 基准。两笔冻结在规范版 `502a346036f47af3ddc7563638da012ee151645b2633fbded475e131e35f0f97`，策略规格唯一差异为入选数 20 或 10。早期阻塞运行保留原身份和检查点。两笔最终运行截至 2025-12-10 的 2,904 个净值点及各自 6,179／3,461 笔成交与对应前缀精确一致。 [比较回执](/Users/chevy/Desktop/code/ditto-local-107/.cache/local-107/resume-20261201/ningke-comparison.json) · [检查点与重开回执](/Users/chevy/Desktop/code/ditto-local-107/.cache/local-107/resume-20261201/ningke/handoff-receipt.json)

完成依赖两次输入核证。起始版 `c3cf79a27…` 在 2019-05-13 缺皇台酒业的持仓估值因子。已核证的备选版 `503d14db0…` 含该日原生因子与停牌标记，但两笔均在 2025-12-11 因宁科重整缺可验证估值停跑。最终版在隔离根依据发行人公告去掉误判的原持有人送股事件，恢复该日执行行并保留正式指针。复跑把检查点间隔由 1 日改为 20 日，逐笔对拍上述原前缀。两处估值证据进入正式冻结流程的验收跟踪于 [local-120](../evidence/734-local-handoff/local-tickets/local-120.md)。 [阻塞原件](/Users/chevy/Desktop/code/ditto-local-107/.cache/local-107/resume-20261201/valuation-blockers.md) · [隔离发布回执](/Users/chevy/Desktop/code/ditto-local-107/.cache/local-107/resume-20261201/ningke/publication-receipt.json)

| 结果 | Top 20 | Top 10 |
| --- | ---: | ---: |
| 期末净值（元） | 9,539.94 | 4,759.48 |
| 全窗净收益 | −99.046% | −99.524% |
| 最大回撤 | 99.159% | 99.642% |
| 全窗成交 / 已平仓交易 | 6,206 / 3,690 | 3,471 / 2,076 |
| 全窗实际费用（元） | 131,734.06 | 146,974.38 |
| 全窗实际滑点金额（元） | 79,371.50 | 93,033.05 |
| 2022-01-04 至 2026-11-11 净收益 | −49.348% | −60.016% |
| 2022-01-04 至 2026-11-11 最大回撤 | 51.244% | 61.720% |

同期沪深 300 收益为 +75.527%，2022 年起比较段为 −17.502%。Top 10 在预先登记的比较段落后 10.668 个百分点。按该段已发生的成交再计 10 基点成本，差距为 10.743 个百分点。此项是固定成交的线性估计，成交数量、拒单和后续仓位沿原运行。收窄到前 10 名未达到本轮采用条件。先前已查看的 2026-10-27 至 11-26 短窗与该比较段尾部重叠。独立留出在后续晋级时另行冻结。 [原研究登记](/Users/chevy/Desktop/code/ditto-local-107/.cache/local-107/research-protocol.md) · [基准、换手、费用分项及敏感性原值](/Users/chevy/Desktop/code/ditto-local-107/.cache/local-107/resume-20261201/ningke-comparison.json)

## 可复核的完成项

- 查回 **9,677 笔成交、35,525 条日终持仓估值**，核对未复权收盘价、方向滑点、涨跌停、停牌估值和退市末价。覆盖 **26,317 条原行情、27,527 条原复权因子**，分别与 163 个、189 个 Tushare 留存载荷一致。分红表只列涉及权益事件的证券，完整持仓取经校验的引擎检查点及最终账户。 [行情审计和源包读回](/Users/chevy/Desktop/code/ditto-local-107/.cache/local-107/resume-20261201/momentum-market-audit.json)
- 从期初现金、各笔成交和权益分录逐日重建股数、现金、应收、应付税及净值。两组每日对平，净值最大差异小于 0.000001 元。**51 个去重登记事件**的金额、比例和适用的派息及股份上市日期均对回供应商留存原件。税款及碎股份额按运行明示的研究规则记账。 [账户重建](/Users/chevy/Desktop/code/ditto-local-107/.cache/local-107/resume-20261201/momentum-distribution-audit.json)
- 手算海隆软件现金分红、利亚德转增和宁科重整三个案例的 20 条 OHLC。前复权为原价乘当时可见因子再除以基准因子，后复权基础计算为原价乘当时可见因子。前复权与冻结入口读回一致。迟到行情和修订因子在原截止均被排除，达到可知日期后可读。宁科原持有人无现金或股份补偿，复牌时仍持有 100 股，市值由 404 元降至 298 元，损失 106 元进账。全量核验的来源边界为两笔运行实际用到的留存包，发行人公告验证覆盖具名案例。 [复权与时点复算](/Users/chevy/Desktop/code/ditto-local-107/.cache/local-107/resume-20261201/momentum-adjustment-audit.json) · [海隆软件公告](https://static.cninfo.com.cn/finalpage/2014-03-15/63676694.PDF) · [利亚德半年报](https://static.cninfo.com.cn/finalpage/2014-08-21/1200145375.PDF#page=48) · [宁科除权公告](https://static.cninfo.com.cn/finalpage/2025-12-10/1224862404.PDF)
- 两笔已通过隔离 API 读回与交易文件对比，Top 20 另有重启后重开回执。两笔具名结果的浏览器并排比较、刷新与完整导出仍待在产品入口核验。 [重启后读回](/Users/chevy/Desktop/code/ditto-local-107/.cache/local-107/resume-20261201/ningke/top20-reopen-receipt.json)

## 开放问题

| 问题 | 实测影响与后续票 |
| --- | --- |
| 冻结历史后复权读入前复权专用血缘字段 | 公共读入口在三个样本均报 `ColumnNotFoundError: adjustment_baseline_source_snapshot_id`。本次回测信号使用前复权。 [local-117](../evidence/734-local-handoff/local-tickets/local-117.md) · [错误原件](/Users/chevy/Desktop/code/ditto-local-107/.cache/local-107/resume-20261201/hfq-frozen-provider-repro.log) |
| 种子动量 20 日窗口及换手、风控生效 | 五个决策日的 16,759 个分值吻合 19 段已观察收益。声明的 30% 换手限额缺上一期持仓权重，在两笔普通回放不生效。检查点均无组合风险日志，构建器探针复现显式传入的风险选项丢失。 [local-118](../evidence/734-local-handoff/local-tickets/local-118.md) · [信号复算](/Users/chevy/Desktop/code/ditto-local-107/.cache/local-107/resume-20261201/momentum-signal-audit.json) · [风控复算](/Users/chevy/Desktop/code/ditto-local-107/.cache/local-107/resume-20261201/momentum-risk-audit.json) |
| 退市后的估值信息 | Top 20 持有 `300362.SZ` 的 700 股，按 2021-08-27 的 1.34 元末次报价留账 1,258 个交易日，期末贡献 938 元。把这部分期末残值按零计，累计收益降低 0.0938 个百分点。实际处置及可收回价值需要另证。 [local-119](../evidence/734-local-handoff/local-tickets/local-119.md) |
| 历史估值资格与公司行动裁决 | 皇台酒业在起始冻结版缺停牌估值因子。宁科在备选版的送股标志与发行人公告范围不同，导致原持有人估值被拒。隔离正例保留两种收益口径，宁科当日按除权参考复权后为 +4.929%，原持有人市场价值变化为 −26.238%。 [local-120](../evidence/734-local-handoff/local-tickets/local-120.md) |

以两笔归档作为旧实现的回归基线。正式研究迁移、自然窗口及本人签收继续在 [local-107](../evidence/734-local-handoff/local-tickets/local-107.md) 与 [local-116](../evidence/734-local-handoff/local-tickets/local-116.md) 记账。

## 修正后的同窗重跑

用同一 `502a3460…`、原日期、同池、100 万元、沪深 300 和旧运行的有效成本配置，从普通 API 顺序提交两个独立新策略身份，保存原报告。两者截至 2014-10-23 各有 196 条可信净值，2022 年起的原比较段暂无新样本。`de5e8dcc0` 再跑两笔得到相同的日期、净值、成交和费用。 [初次对账](/Users/chevy/Desktop/code/ditto-local-107/.cache/local-107-followups/fixed-momentum-prefix-comparison.json) · [续跑守卫修订后的复跑](/Users/chevy/Desktop/code/ditto-local-107/.cache/local-107-followups/final-comparison/fixed-momentum-prefix-comparison.json)

| 2014-01-02 至 2014-10-23 | 修正后 Top 20 | 修正后 Top 10 |
| --- | ---: | ---: |
| 净收益 | −0.299% | +2.750% |
| 相对沪深 300 | −3.484 个百分点 | −0.435 个百分点 |
| 最大回撤 | 19.994% | 22.070% |
| 逐笔成交 / 已平仓交易 | 7,463 / 7,119 | 4,123 / 3,957 |
| 已入账费用（元） | 45,537.51 | 31,475.31 |
| 成交滑点（元） | 11,070.65 | 11,521.89 |
| 引擎累计实际换手 | 1,082.43% | 1,100.67% |

首建仓目标换手为 100%，随后 42 个决策日的目标换手均压至 30%。按日账本费用与成交逐笔匹配。旧算法同段 Top 20／Top 10 原值为 −12.194%／−5.047%。该对比覆盖前缀，后续采纳判断仍使用预先登记的原比较段。

新两组在航天科技 `000901.SZ` 登记日分别持有 56 股、67 股，旧两组已经清仓。原三版在 2014-10-24 同有 `unverified_corporate_action`。发行人公告确认是有偿认购，现有停牌、除息及转增会计无法表达这项策略决策。在 [local-121](../evidence/734-local-handoff/local-tickets/local-121.md) 记录认购口径及最小验证。 [发行人配股结果](https://static.cninfo.com.cn/finalpage/2014-10-24/1200323590.PDF)

原两笔 3,125 日报告已用同版隔离 Chromium 复核详情刷新、净值叠加、对比表及导出身份。两份全量已平仓 CSV 分别有 3,690／2,076 条，逐行对回归档，另有 6,206／3,471 笔实际模拟成交的费用账单。 [浏览器及逐行回执](/Users/chevy/Desktop/code/ditto-local-107/.cache/local-107-followups/archived-browser-export-receipt.json) · [实际对比 CSV](/Users/chevy/Desktop/code/ditto-local-107/.cache/local-107-followups/archived-momentum-comparison-final.csv)

## 2026-12-02 同口径账户长窗

Top 20 和 Top 10 都在隔离账户回放中完成原请求长窗。实际净值从 2014-01-02 到 2026-11-11，共 3,125 个交易日。两组使用固定数据版 `f90f75cbdf913dd6074ec894f448489b2abf603cf98483b94480cfe0645890f9`、运行代码 `be53da271`、同一 A 股池、100 万元期初资金、20 段收益、周频、30% 目标换手上限、相同费用及滑点、显式放弃付费配股和沪深 300 基准。删除选股数量后，两份已提交策略规格完全相同。 [固定版回执](/Users/chevy/Desktop/code/ditto/.cache/cleanup-20261209/worktrees/ditto-local-107/.cache/local-119-121/prepare-retained-nonholder-300209.json) · [运行与对账回执](/Users/chevy/Desktop/code/ditto/.cache/cleanup-20261209/worktrees/ditto-local-107/.cache/local-119-121/matched-current-account/verified-comparison.json)

| 结果 | Top 20 | Top 10 |
| --- | ---: | ---: |
| 期末净值，退市持仓按末价保留（元） | 61,594.71 | 69,745.04 |
| 全窗净收益 | −93.841% | −93.025% |
| 全窗最大回撤 | 96.326% | 96.205% |
| 成交笔数／已平仓交易 | 68,214／65,454 | 49,996／48,301 |
| 已入账费用（元） | 373,170.78 | 295,499.86 |
| 实际滑点金额（元） | 47,532.01 | 54,012.72 |
| 2022-01-04 至期末净收益 | −49.079% | −48.373% |
| 期末退市持仓账面值（元） | 13,091.85 | 24,446.61 |
| 退市持仓按零残值的期末净值（元） | 48,502.86 | 45,298.43 |

全窗沪深 300 收益为 +75.527%，2022 年起为 −17.502%。按末价保留时 Top 10 全窗领先 0.815 个百分点，2022 年起领先 0.707 个百分点。按已发生的成交追加 10 个基点，该比较段的估算领先为 0.736 个百分点。按零残值计算，Top 20 期末高 3,204.43 元。两组全窗都大幅跑输基准，排名受退市残值口径影响。 [逐日基准、成本与敏感性原值](/Users/chevy/Desktop/code/ditto/.cache/cleanup-20261209/worktrees/ditto-local-107/.cache/local-119-121/matched-current-account/verified-comparison.json)

Top 20 在 26 分 34 秒内完成，补齐了 2024-12-20 有棵树复牌估值。对过此前的 2,668 个净值点和 67,139 笔成交。Top 10 在第 1,572 日触发磁盘保护，从第 1,400 日的原账户、结算和运行检查点恢复。隔离续跑改用同一组经验证的 Parquet 字节进行内存扫描，所核市场数据表行完全一致。恢复后前 1,572 个净值点及其 38,945 笔成交的经济字段完全一致，重算期间少数同一时刻的成交列示顺序不同。两组 3,125 个基准点逐日一致，费用逐笔对平，每组三次登记后的放弃认购均为零现金、零获配。 [Top 20 前缀](/Users/chevy/Desktop/code/ditto/.cache/cleanup-20261209/worktrees/ditto-local-107/.cache/local-119-121/matched-current-account/top20-verified.json) · [扫描对照](/Users/chevy/Desktop/code/ditto/.cache/cleanup-20261209/worktrees/ditto-local-107/.cache/local-119-121/matched-current-account/resume-memory-reader-parity.json) · [Top 10 续跑终态](/Users/chevy/Desktop/code/ditto/.cache/cleanup-20261209/worktrees/ditto-local-107/.cache/local-119-121/matched-current-account/top10-resumed-detail.json)
