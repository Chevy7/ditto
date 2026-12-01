# Ditto 回测效率与运行口径调研

2026-12-01，面向个人 A 股日频研究。建议把**改动量小、运行次数多的策略筛选**放在按时点复权收益的研究入口。需要回答资金、股数、成交和公司权益的问题时，再走现有账户回放。两个入口读取同一版规范行情和证券身份。对 Ditto 而言，先复用既有因子评估和回测输入，收益大小用同机实测衡量。 [规范 Parquet 裁决](../evidence/734-local-handoff/local-tickets/local-050.md)

## 公开框架的做法

| 用途 | 一手实现 | 对 Ditto 的启发 |
| --- | --- | --- |
| 快速筛选因子与组合 | Quantopian Alphalens 把每日横截面因子与后续收益配对，计算 Rank IC，组合分值转成权重后与各标的收益相乘并按日期聚合。Microsoft Qlib 支持持久化表达式和数据集，数据集按股票池、字段或表达式、时间范围和频率组织。 | 按固定版、决策日和证券池计算一次分数与可用样本，一次比较 Top 10 和 Top 20 的研究收益及目标换手。 [Alphalens 源码](https://github.com/quantopian/alphalens/blob/master/alphalens/performance.py) · [Qlib 数据缓存](https://qlib.readthedocs.io/en/latest/component/data.html#cache) |
| 复用准备结果 | Zipline Reloaded 把价格、证券身份及公司行为预处理成带时间戳的 bundle。回测可以选择指定时间及以前最近一次摄入。行情与行为通过各自 reader 读取。摄入时间与每条公告在决策时是否可知是两个时钟。 | 延续 Ditto 的单一规范数据发布。在发布阶段解决源选择、身份和补充行的重叠，扫参复用已算出的参与资格与信号。 [Zipline bundle](https://zipline.ml4trading.io/bundles.html#running-backtests-with-data-bundles) · [行为数据写入](https://zipline.ml4trading.io/bundles.html#adjustment-writer) |
| 模拟账户 | LEAN 的美股 `Raw` 模式遇到拆股调整持仓，现金红利记入现金账，`Adjusted` 和 `TotalReturn` 则把股息反映在价格中。`ScaledRaw` 历史查询允许用算法当前时点之前的行为调整历史数据。Zipline 账本按持仓查询除权日的现金及股票股息，登记后到支付日入账。 | 用按时点复权价格计算信号，账户按原始报价、交易约束和应收应付结算。A 股的登记、可卖日和付费配股继续按本地已验证规则处理。 [LEAN 行情归一化](https://www.quantconnect.com/docs/v2/writing-algorithms/securities/asset-classes/us-equity/requesting-data) · [LEAN 公司行为](https://www.quantconnect.com/docs/v2/writing-algorithms/securities/asset-classes/us-equity/corporate-actions) · [Zipline 账本源码](https://zipline.ml4trading.io/_modules/zipline/finance/ledger.html#Ledger.process_dividends) |

## Ditto 的观测与根因

当前普通回测绑定 `data_version_id`，直接消费已发布数据。每个新运行仍按证券批次生成逐日参与表，分别取行情和执行事实，再拼接停牌、预热、缺口和执行规则。全窗的 5,841 个名录证券乘以 3,125 个交易日，约为 1,825 万个证券和交易日组合，实际范围还受预热和资格过滤影响。只改变 K 时，上游的大部分输入相同。`local-050` 已确定规范 Parquet 是消费层，2026-11-17 的早期数据路径调研已由该裁决接续。 [预检入口](../../packages/application/src/ditto_application/builders/service_factory.py#L1014) · [参与表构建](../../packages/application/src/ditto_application/builders/service_factory.py#L1580) · [早期调研的后继裁决](2026-11-17-backtest-data-path-research.md)

隔离运行 `f271f3633…` 是一次有账本的 Top 20 账户回放。下表用产物时间和终态时间划出观察区间，区间内各函数的耗时仍需分析器测量。 [运行终态](/Users/chevy/Desktop/code/ditto-local-107/.cache/local-119-121/matched-original-base/top20-detail.json) · [归档运行目录](/Users/chevy/Desktop/code/ditto-local-107/.cache/local-107-followups/state/strategy-artifacts/backtest-reports/f271f3633a8c89595be5018edf88b5942e6cfc352e4782dc66bea63ba12c7182)

| 观察区间（北京时间） | 间隔 | 可复核事实 |
| --- | ---: | --- |
| 20:03:16 开始 → 20:05:22 参与证据初次落盘 | 2 分 06 秒 | 已提交到同一个规范数据版本 |
| 20:05:22 → 20:31:06 最后检查点 | 25 分 44 秒 | 计算至第 1,319 个交易日，检查点有 50,275 笔成交，运行状态 JSON 约 140 MiB |
| 20:31:06 → 20:37:35 失败终态 | 6 分 29 秒 | 保存失败前缀和报告，报告 JSON 约 124 MiB |

顺灏股份 `002565.SZ` 的股东转增为 10 转 5，2019-06-03 的原始参考前收 9.72 元，实际收盘 8.75 元。冻结中的通用股东比例公式给出约 9.69 元，因而把有原始行情证据的执行行判为公司行为未认证。真实持仓到这一天缺少可验证估值时，账户回放保存最近可信净值并停止。按留存因子换算，前收约为 9.7191 元，收盘复权日收益约为 −9.97%。股东获股、现金和可卖日依然由账户账本按权益记录处理。 [顺灏失败证据](/Users/chevy/Desktop/code/ditto-local-107/.cache/local-119-121/matched-original-base/top20-1319-suspected-valuation.json) · [原生行情核准](/Users/chevy/Desktop/code/ditto-local-107/.cache/local-119-121/matched-original-base/ordinary-quote-admission.log) · [价格校验](../../packages/execution/src/ditto_execution/reality/ordinary_equity.py#L696) · [持仓估值检查](../../packages/backtest/src/ditto_backtest/engine.py#L527)

旧版运行时已经合并因子精度和付费配股的补充行情。一次合并把 4,376 个已有因子精度补充的证券日再次写入，使预检拒绝重复键。按实际消费视图扣除既有补充后，实测还剩 1,889 个公司行为缺口，本轮可用本地证据修复其中 1,261 个。新隔离版本经 151 个规范对象校验，保留已有权益账。这个数字说明发布校验的修补范围，长窗完成情况以各运行终态为准。 [补充行情合并](../../packages/application/src/ditto_application/processes/ingestion/frozen_history.py#L1939) · [隔离发布回执](/Users/chevy/Desktop/code/ditto-local-107/.cache/local-119-121/prepare-retained-distinct-stock-quotes.json)

## 建议的最小改动和验收

1. **先让日常比较回答信号问题。** Ditto 已有 Rank IC、分组收益和时间序列评估。复用现有决策时点对齐、历史成员和远期收益标签，沿同一排序生成两个 K 的组合研究收益。统一信号截止、收益起算价和不重叠的调仓区间。结果附预热缺口、实际可比较的日期、基准和目标换手，费用若用近似模型则明示假设。信号截至决策时点，后续收益作为评价标签。 [现有因子评估](../../packages/features/src/ditto_features/evaluation/evaluator/_orchestrator.py#L120) · [远期收益与成员范围](../../packages/application/src/ditto_application/queries/forward_return_service.py#L44) · [前复权实现](../../packages/data/src/ditto_data/helpers/adjustment.py#L77)
2. **把可共用输入准备一次。** 在现有发布和产物机制上复用参与资格、复权窗口和因子值。共享身份绑定实际依赖的数据版本、证券池、区间、预热、决策日、知识截止和规则版本。只有 K 不同的这组可共用上游的日历、资格和信号。把源冲突、覆盖回退和行情补充行唯一性放在发布或构建共享输入时处理。账户运行核对版本与请求，并逐项处理实际需要成交、持有或已登记权益的资产。公开框架说明了准备复用的做法，此项的收益仍需在 Ditto 验证。 [Ditto 发布裁决](../evidence/734-local-handoff/local-tickets/local-050.md) · [Zipline bundle](https://zipline.ml4trading.io/bundles.html) · [Qlib 数据缓存](https://qlib.readthedocs.io/en/latest/component/data.html#cache)
3. **单独测账户逐日与终态。** 用同机、同版、同池、同窗口、同成本和相同输出要求，先选一个包含顺灏日期的窗口，再复跑长窗。分别计时首次输入准备、第二次同版准备、逐日计算和报告写入，同时记录峰值内存及写入量。复用前后对拍参与资格、信号、成交、逐日净值与权益。用相邻可知时点检查数据可见性，用重启恢复对拍账户结果。输入共享只改善对应阶段，检查点和报告大对象的拆分收益待测。 [检查点写入](../../packages/application/src/ditto_application/processes/execution/backtest_process.py#L706) · [现实账户与研究口径](2026-12-01-ditto-momentum-long-window.md)
