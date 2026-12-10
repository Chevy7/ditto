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

隔离运行 `f271f3633…` 是一次有账本的 Top 20 账户回放。下表用产物时间和终态时间划出观察区间，区间内各函数的耗时仍需分析器测量。原隔离报告和精确重放数据于 2026-12-05 经维护者确认清理，运行终态摘要仍可读。 [运行终态](/Users/chevy/Desktop/code/ditto/.cache/cleanup-20261209/worktrees/ditto-local-107/.cache/local-119-121/matched-original-base/top20-detail.json) · [隔离状态清理](/Users/chevy/Desktop/code/ditto/.cache/cleanup-20261209/worktrees/ditto-local-107/.cache/local-107-followups/state-retirement.json)

| 观察区间（北京时间） | 间隔 | 可复核事实 |
| --- | ---: | --- |
| 20:03:16 开始 → 20:05:22 参与证据初次落盘 | 2 分 06 秒 | 已提交到同一个规范数据版本 |
| 20:05:22 → 20:31:06 最后检查点 | 25 分 44 秒 | 计算至第 1,319 个交易日，检查点有 50,275 笔成交，运行状态 JSON 约 140 MiB |
| 20:31:06 → 20:37:35 失败终态 | 6 分 29 秒 | 保存失败前缀和报告，报告 JSON 约 124 MiB |

顺灏股份 `002565.SZ` 的股东转增为 10 转 5，2019-06-03 的原始参考前收 9.72 元，实际收盘 8.75 元。冻结中的通用股东比例公式给出约 9.69 元，因而把有原始行情证据的执行行判为公司行为未认证。真实持仓到这一天缺少可验证估值时，账户回放保存最近可信净值并停止。按留存因子换算，前收约为 9.7191 元，收盘复权日收益约为 −9.97%。股东获股、现金和可卖日依然由账户账本按权益记录处理。 [顺灏失败证据](/Users/chevy/Desktop/code/ditto/.cache/cleanup-20261209/worktrees/ditto-local-107/.cache/local-119-121/matched-original-base/top20-1319-suspected-valuation.json) · [原生行情核准](/Users/chevy/Desktop/code/ditto/.cache/cleanup-20261209/worktrees/ditto-local-107/.cache/local-119-121/matched-original-base/ordinary-quote-admission.log) · [价格校验](../../packages/execution/src/ditto_execution/reality/ordinary_equity.py#L696) · [持仓估值检查](../../packages/backtest/src/ditto_backtest/engine.py#L527)

旧版运行时已经合并因子精度和付费配股的补充行情。一次合并把 4,376 个已有因子精度补充的证券日再次写入，使预检拒绝重复键。按实际消费视图扣除既有补充后，实测还剩 1,889 个公司行为缺口，本轮可用本地证据修复其中 1,261 个。新隔离版本经 151 个规范对象校验，保留已有权益账。这个数字说明发布校验的修补范围，长窗完成情况以各运行终态为准。 [补充行情合并](../../packages/application/src/ditto_application/processes/ingestion/frozen_history.py#L1939) · [隔离发布回执](/Users/chevy/Desktop/code/ditto/.cache/cleanup-20261209/worktrees/ditto-local-107/.cache/local-119-121/prepare-retained-distinct-stock-quotes.json)

## 建议的最小改动和验收

1. **先让日常比较回答信号问题。** Ditto 已有 Rank IC、分组收益和时间序列评估。复用现有决策时点对齐、历史成员和远期收益标签，沿同一排序生成两个 K 的组合研究收益。统一信号截止、收益起算价和不重叠的调仓区间。结果附预热缺口、实际可比较的日期、基准和目标换手，费用若用近似模型则明示假设。信号截至决策时点，后续收益作为评价标签。 [现有因子评估](../../packages/features/src/ditto_features/evaluation/evaluator/_orchestrator.py#L120) · [远期收益与成员范围](../../packages/application/src/ditto_application/queries/forward_return_service.py#L44) · [前复权实现](../../packages/data/src/ditto_data/helpers/adjustment.py#L77)
2. **把可共用输入准备一次。** 在现有发布和产物机制上复用参与资格、复权窗口和因子值。共享身份绑定实际依赖的数据版本、证券池、区间、预热、决策日、知识截止和规则版本。只有 K 不同的这组可共用上游的日历、资格和信号。把源冲突、覆盖回退和行情补充行唯一性放在发布或构建共享输入时处理。账户运行核对版本与请求，并逐项处理实际需要成交、持有或已登记权益的资产。公开框架说明了准备复用的做法，此项的收益仍需在 Ditto 验证。 [Ditto 发布裁决](../evidence/734-local-handoff/local-tickets/local-050.md) · [Zipline bundle](https://zipline.ml4trading.io/bundles.html) · [Qlib 数据缓存](https://qlib.readthedocs.io/en/latest/component/data.html#cache)
3. **单独测账户逐日与终态。** 用同机、同版、同池、同窗口、同成本和相同输出要求，先选一个包含顺灏日期的窗口，再复跑长窗。分别计时首次输入准备、第二次同版准备、逐日计算和报告写入，同时记录峰值内存及写入量。复用前后对拍参与资格、信号、成交、逐日净值与权益。用相邻可知时点检查数据可见性，用重启恢复对拍账户结果。输入共享只改善对应阶段，检查点和报告大对象的拆分收益待测。 [检查点写入](../../packages/application/src/ditto_application/processes/execution/backtest_process.py#L706) · [现实账户与研究口径](2026-12-01-ditto-momentum-long-window.md)

## 公司行为处理方案

**建议定为结构化来源优先、发布一次、账户按持仓消费。** DTC 用同一 CA ID 串起公告、持仓权益、必要的选择指令及现金或证券交付。普通分配按有权持仓计算，需选择的重组收取指令，到账后对账。发行条件或支付日后续修订有独立的更正记录。Ditto 可沿用这个顺序，业务日期和权益按 A 股本地证据确定。 [DTCC 普通分配](https://www.dtcc.com/products-and-services/asset-services/corporate-actions-processing/distributions) · [DTCC 重组](https://www.dtcc.com/asset-services/corporate-actions-processing/reorganizations) · [DTC 公告与分配字段](https://files.dtcc.com/download/assets/Service-Guide-Distributions.pdf/88f65266369511f0b7631282bb7fa251#page=11) · [DTC 后续更正](https://files.dtcc.com/download/assets/Service-Guide-Distributions.pdf/88f65266369511f0b7631282bb7fa251#page=33)

| 事件 | 哪些既有数据可以直接用 | 账本怎么记以及何时补证 |
| --- | --- | --- |
| 普通派息、送股或转增 | Tushare `dividend` 的已实施行在证券身份明确、实施公告及登记和除权日完整、金额比例和相关支付或上市日齐全且无冲突时即可发布。税前现金取 `cash_div_tax`，送股和转增分别保留比例。 | 生成现有 `Distribution`。A 股用登记日收盘持仓确权，除权日确认权益。应收于派息日到账，税款按账户模型处理，股份按上市日解锁。缺影响入账的日期或金额、出现冲突修订、存在特定税务条款时定点查原件。 [Tushare 字段](https://tushare.pro/document/2?doc_id=103) · [事件模型和账本](../../packages/portfolio/src/ditto_portfolio/accounting/dividends.py#L22) · [冻结入口](../../packages/application/src/ditto_application/processes/ingestion/frozen_history.py#L1195) |
| 付费配股，策略明确放弃 | 对已核实的单纯付费配股，冻结前留存的 Fuyao 除权日、配股比例和价格，结合证券身份、Tushare 原生参考前收、因子和交易状态，可以支持还原市场行情。 | 放弃口径的认购款和获配股份均为零。市场报价补充只适用明确放弃的历史重建，完整事件仍单独用于账户选择和披露。组合派息或送转按各自权益事实记账。Fuyao 未观察到记录时保留未知，范围完整性要由来源覆盖证明。 [配股行情核验](../../packages/application/src/ditto_application/processes/ingestion/frozen_history.py#L4023) · [适用口径](../evidence/734-local-handoff/local-tickets/local-121.md) |
| 付费配股，策略明确认购 | 用现有 `PaidRightsIssue` 固定发行要约、登记日、缴款截止、价格与比例、发行结果、除权日和新增股份上市日。龙洲股份 2015-06-24 登记，每 10 股可按每股 5.60 元认购 3 股，07-01 缴款结束，07-03 复牌，07-16 新股上市。 | 登记后按现行回测约定于缴款末日占用资金，成功发行按已证实结果确认成本和股份，上市前限制卖出。明确的策略决定、资金和权益结果缺证时给出具体原因。发行失败、退款或不同配售规则需相应事实和实现。 [龙洲发行结果](https://disc.static.szse.cn/disc/disk01/finalpage/2015-07-03/00e26d6c-3e40-463e-948d-a98d4276330a.PDF) · [新增股份上市](https://disc.static.szse.cn/disc/disk01/finalpage/2015-07-15/b2fb002b-8012-400a-814e-b0c1cfdf25cc.PDF) · [配股模型](../../packages/data/src/ditto_data/services/paid_rights.py#L53) · [认购结算](../../packages/backtest/src/ditto_backtest/brokerage.py#L208) |
| 重整、并购、退市或其他复杂分配 | 用经核实的发行人、交易所或登记结算原件确定现有持有人是否参与，以及分到哪只证券、多少股或现金，何时交付。宁科重整已核明原股东没有新增股份或现金，复牌实际收盘 2.98 元用于估值。 | 每种交付按核实条款登记。尚未处置的退市持仓按已定口径保留最后可信价格和估值日，报告另列零残值情形。现金回收按有依据的真实处置时点和金额入账。 [宁科除权结果](https://static.cninfo.com.cn/finalpage/2025-12-10/1224862404.PDF) · [隔离账户回放](../evidence/734-local-handoff/local-tickets/local-120.md) · [退市账面估值口径](../evidence/734-local-handoff/local-tickets/local-119.md) |

**市场价格、成交资格和持有人权益分别判断。** 交易所参考前收用于当日涨跌幅基准，账户收盘估值使用真实收盘，停牌沿用可核证的估值标记。持有人到账量按登记和分派条款计算。深交所交易规则允许经同意并披露的调整公式。顺灏 2019 年半年报事后确认 700 万股回购股份未参与分派，合格持有人每 10 股仍转 5 股。按实际转增 351,052,307 股摊到总股本 709,104,615 股，前收 14.53 元的除权参考价复算为约 9.72 元，与原生参考前收一致。这份 7 月报告用于事后解释，6 月决策使用当时具备资格的原生数据和权益记录。 [深交所交易规则 4.4 节](https://docs.static.szse.cn/www/lawrules/rule/trade/W020260424690713155663.pdf#page=26) · [顺灏半年报](https://static.cninfo.com.cn/finalpage/2019-07-26/1206474609.PDF#page=139) · [留存行情核准](/Users/chevy/Desktop/code/ditto/.cache/cleanup-20261209/worktrees/ditto-local-107/.cache/local-119-121/matched-original-base/ordinary-quote-admission.log)

### 发布和回放的具体约定

1. **发布时固化事实。** 复用 `PublishedHistoryScope` 中的普通分派、转股、配股及来源标识。市场有效日和实际观测时刻分别保留。登记、除权、缴款、到账、上市采用各自会话。普通分派的预案、取消及证据不足的记录保留状态，截止时已可知的实施条款才用于结算。付费配股的要约、发行结果和上市公告各按可知时点生效。固定版可以留存完整历史条款，较早的回放日只读当时可知的阶段。按时点选择来源修订，延迟观察或撤回由后续固定版反映。 [固定范围](../../packages/application/src/ditto_application/published_history.py#L83) · [配股分阶段原件](../../packages/data/src/ditto_data/services/paid_rights.py#L106)
2. **只补影响使用的缺口。** 一个可核验且字段完整的结构化来源即可通过。同证据行重复入库按既有事件标识去重，金额、权益日、身份或价格仍有实质冲突才找对应公告。统一在发布端补证，固定版可以供任意次回放直接使用。未成交、未持有且无已登记权益的证券缺口在参与表保留原因。实际订单按成交资格处理，已持仓或已登记权益的必要估值缺证才截断准确的账户净值。 [权益标识和账本幂等](../../packages/portfolio/src/ditto_portfolio/accounting/dividends.py#L109) · [持仓估值检查](../../packages/backtest/src/ditto_backtest/engine.py#L527)
3. **回放只记实际权益。** 按已发布事件及实际登记仓位推进到应收、缴款、到账和可卖阶段，随账户检查点恢复。输入修订生成新固定版及新运行，旧运行保留原读到的权益和分录。回放报告标出退市末价等估值口径，给出实际影响账本的未决事件及最后可信净值。 [普通权益结算](../../packages/portfolio/src/ditto_portfolio/accounting/dividends.py#L286) · [付费配股结算](../../packages/backtest/src/ditto_backtest/brokerage.py#L208)

目前普通分派账本、成功配股的明确认购或放弃和指定退市估值口径已有实现。顺灏一类已由隔离版本批量修补。下一步建议把市场参考价与持有人权益各自核验接入常规发布，并让已验证的事件与行情资格可复用。用一次普通分派、同一配股分别放弃和认购、一次差异化转增和迟到修订对拍原始证据与账户结果。正式发布按项目现有授权办理，任何默认配股选择由策略作者明确，原长窗使用已保存的放弃策略。 [配股验收](../evidence/734-local-handoff/local-tickets/local-121.md) · [隔离批量修补回执](/Users/chevy/Desktop/code/ditto/.cache/cleanup-20261209/worktrees/ditto-local-107/.cache/local-119-121/prepare-retained-distinct-stock-quotes.json)

有棵树把持有人权益与市场参考价分开发布。数据商原记录显示每 10 股转增 12 股，发行人实施公告确认全部新增股份用于重整，普通原股东获配为零。复牌公告与原生行情同证参考前收 4.79 元，实际收盘 5.75 元。回放可直接读取这两类已发布事实，也能核对来源及各自的可知日。 [重整实施公告](https://static.cninfo.com.cn/finalpage/2024-12-13/1222018079.PDF) · [复牌公告](https://static.cninfo.com.cn/finalpage/2024-12-20/1222076532.PDF) · [正常发布入口回执](/Users/chevy/Desktop/code/ditto/.cache/cleanup-20261209/worktrees/ditto-local-107/.cache/local-119-121/300209-notices/narrow-verification.json)

### 结算与报告生成的复测

Top 20 的真实检查点含 12,819 个已可见分派事件及 856 条已登记权益。旧送转结算逐事件筛选权益，再多次扫描同一份分录。先汇总已登记股数并索引已入账及已解锁事件后，实装函数在同一快照上重复处理 2019-06-03 七次，中位数由 788.9 毫秒降至 5.1 毫秒。同一快照分别用四个会话日期调用，新旧的股份批次和分录完全相同。组合、净值与全窗耗时另按实际回放记录。 [新旧实装对照](/Users/chevy/Desktop/code/ditto/.cache/cleanup-20261209/worktrees/ditto-local-107/.cache/local-119-121/ledger-index-actual-code-parity.json) · [账本实现](../../packages/portfolio/src/ditto_portfolio/accounting/dividends.py#L367)

旧报告逐个分派事件遍历已登记权益，并为每天的每只持仓重复查找对应证券。以 2024-12-19 的真实检查点对照两版报告函数，输入为 32,616 个可见事件、1,041 条登记权益及当日 63 只持仓。各执行一次，分派报表完全一致，耗时由 24.53 秒降至 0.39 秒。这个计时包括完整事件清单和一天持仓，长窗还包括其他会话及文件写入。 [同快照报告对照](/Users/chevy/Desktop/code/ditto/.cache/cleanup-20261209/worktrees/ditto-local-107/.cache/local-119-121/300209-notices/report-index-probe.json) · [报告实现](../../packages/application/src/ditto_application/processes/execution/backtest_serialization.py#L592)

2026-12-02 的隔离 Top 20 从 07:11:14 提交到 07:37:48 归档，共 26 分 34 秒，完整覆盖 3,125 个交易日。历史参与表在提交后 1 分 30 秒首次落盘，最后一个例行检查点在 07:37:19 记录到第 3,124 日。与此前在 2024-12-20 停止的同策略运行核对，前 2,668 日的逐日净值、基准和 67,139 笔成交经济字段完全一致。2024-12-20 已恢复可信净值，当天有棵树成交为零。 [完成回执](/Users/chevy/Desktop/code/ditto/.cache/cleanup-20261209/worktrees/ditto-local-107/.cache/local-119-121/matched-current-account/top20-detail.json) · [共同前缀对账](/Users/chevy/Desktop/code/ditto/.cache/cleanup-20261209/worktrees/ditto-local-107/.cache/local-119-121/matched-current-account/top20-verified.json)
