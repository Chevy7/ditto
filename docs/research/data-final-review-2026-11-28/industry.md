# 个人量化数据链的行业基准复核

2026-11-28 · 适用范围为单人本地 A 股与场内 ETF 日频研究、回测、Paper 和手工账户。沿用既有个人侧每年 2,000 元以下预算锚。以下把公开机制落实为可验收的产品要求。正式运行状态及得分以同轮实测记录为据。 [既有终审范围](../../evidence/734-local-handoff/local-tickets/local-082.md)

## 供应商时钟的实质性更正

Ditto 份额适配器调用 `fund_share`。官方现页给出单次 2,000 行、沪深及场外市场参数、份额单位万份，未列定时交付承诺。次日约 08:30、海外 ETF 更晚的说明写在另一个接口 `etf_share_size` 的文档里。该接口要求 8,000 积分，字段、覆盖与权限各有契约。上轮票面转引的 19:00 建议未能从当前官方页面核证。应将份额 `knowledge_date = trade_date + 1` 作为 Ditto 的保守日期规则，逐次保存首个合格观察的真实时间与覆盖。 [Ditto 适配器](../../../packages/data/src/ditto_data/sources/tushare/adapters/etf.py#L725) · [Ditto 日期映射](../../../packages/data/src/ditto_data/sources/tushare/processors/mappings/common.py#L97) · [Tushare `fund_share`](https://tushare.pro/document/2?doc_id=207) · [Tushare `etf_share_size`](https://tushare.pro/wctapi/documents/408.md) · [此前调查记录](../../evidence/734-local-handoff/local-tickets/local-101.md)

**验收要求**。用真实耗时与适用证券池定义份额的使用截止。独立显示供应商分批到达、限流、空载荷、未尝试、已存待验、覆盖不足和需要人工处理。现有按年龄分段意在管理补采，分段仅作为调度和分诊依据。用当前 2,000 行边界的齐页、重复页、晚到第二批和错误市场混入各做一例，要求经过适配器分页和市场级完成凭据后，固定的适用证券池分母和有效份额行逐只可核对。监测接近分页和计划预算的规模即可。购入新接口的触发点是已承诺用途反复失约、定点补采无法纠正，且候选接口能用同一组 ETF 样本证明增量改善。 [既有分页配置](../../../packages/data/src/ditto_data/sources/tushare/utils/pagination.py#L77) · [Google SRE 数据流水线 SLO](https://sre.google/workbook/data-processing/#define-and-measure-service-level-objectives)

## 时点、证券身份和成交语义

| 可验证实践 | Ditto 应守的线与判例 |
| --- | --- |
| LEAN 以数据 `EndTime` 推进算法可见边界。Qlib 的文件式 PIT 保留报告期、披露日和修订链。Qlib 示例采集器在披露日缺失时用日历偏移估计。 [LEAN Timeslices](https://www.quantconnect.com/docs/v2/writing-algorithms/key-concepts/time-modeling/timeslices) · [Qlib PIT](https://qlib.readthedocs.io/en/stable/advanced/PIT.html) · [Qlib 示例采集器](https://github.com/microsoft/qlib/blob/main/scripts/data_collector/pit/README.md) | 一条事实同时具备业务日、源披露或可知时间、本地观察及修订、消费截止与精确快照。报表期、日期粒度与时间戳各用声明语义。同一截止前后放入会翻转排名的利润修订或事件，验证 CLI/API、因子物化、回测和导出一致。披露证据缺失划为受限历史，在严格用途关闭。 |
| LEAN 区分原价账本、复权历史和 `ScaledRaw`。其 `Adjusted`、`SplitAdjusted`、`TotalReturn` 默认可使用全期公司行为，`ScaledRaw` 的历史调整锚受算法当前时间约束。Tushare 的前复权接口锚受请求 `end_date` 影响。 [LEAN 行情归一化](https://www.quantconnect.com/docs/v2/writing-algorithms/securities/asset-classes/us-equity/requesting-data) · [Tushare 复权行情](https://tushare.pro/document/2?doc_id=146) | 在固定旧 run 的截止之后加入拆分、股息或因子修订，核对截止之前的信号、成交和现金恒等。对价格率、绝对价、每股财务分别验证缩放和分母。研究标签的总回报与执行账本的原价、应收和现金事件各自明确。用登记、除权和到账跨日样本核数量、现金、净值及权益归属。遇到全局复权因子尺度变化时，比较相邻日比率、覆盖和实际成交，核对经济含义是否一致。 |
| Tushare `stock_basic` 默认只取上市状态。北交所官方公告及新旧表明确同一证券从 2025-10-09 切换证券代码。 [Tushare `stock_basic`](https://tushare.pro/document/2?doc_id=25) · [北交所切码公告](https://www.bse.cn/important_news/200026735.html) · [北交所新旧代码对照](https://www.bse.cn/service/code_mapping.html) | 用稳定证券身份和带生效区间的代码、上市/退市、行业及指数成员关系。证券池先定分母，再对齐数据覆盖。选公示实际切码的一只北交所标的验证前后历史不重算两只，加一个期内退市及上市前有旧源记录的案例。悬疑行可隔离，但须说明用于何种决定的缺口。 |
| 港股、美元资产和境内品种都有各自日历和时间。沪深所 2026 版规则从 7 月 6 日施行，回转交易条款按品种区分。LEAN 股票模型在限价等路线上有过时数据与订单时间过滤。 [上交所规则及附件](https://www.sse.com.cn/lawandrules/sselawsrules2025/stocks/exchange/c/c_20260424_10816482.shtml) · [深交所规则及附件](https://www.szse.cn/lawrules/rule/trade/current/t20260424_620190.html) · [LEAN 股票成交模型](https://www.quantconnect.com/docs/v2/writing-algorithms/reality-modeling/trade-fills/supported-models/equity-model) | 收盘决定从下一合格成交会话执行，适用 T+1 或品种特定回转、集合竞价、停牌和价格限制。停牌估值可继续，停牌成交必须拒绝。日线只能支持声明的近似成交模型，回测报告应清楚披露滑点、费率、最小交易单位、每日可成交规则和未成交。用旧规则和新规则各挑一日，对照股票、境内股票 ETF 与允许日内回转品种。 |

宏观修订还有现成参照。ALFRED 的 real-time period 保留选定日期已知的宏观版本，适合作为有真实宏观策略时的低维护 vintage 来源。日常页面继续使用带来源和观察时间的最新展示值。将宏观字段纳入模型才核该字段的原始 vintage 覆盖、发布日期、当地时区和回放。 [ALFRED real-time periods](https://fred.stlouisfed.org/docs/api/fred/realtime_period.html)

## 因子评价的最低合格线

1. **一个因子值有一个定义。** 同一公式、单位、母池、窗口、复权口径和 PIT 版本的物化、按需筛选、导出与评价逐只数值相等。披露去极值、缺值、行业分层、并列秩和 i.i.d. 假设。并列样本的秩对物理行序不敏感，非有限输入单列原因。用手算金标覆盖至少一只拆分证券和一个板块日。Alphalens 的信息系数按各期用 Spearman 秩相关，其实现可作为独立对照。 [Alphalens `factor_information_coefficient`](https://github.com/quantopian/alphalens/blob/master/alphalens/performance.py#L21)
2. **标签按真实会话定义。** 研究的收盘到收盘总回报与次日可执行入场到退出的净收益分别命名，保存使用的价型、入离场交易日、可得和可交易状态。选择统一权威标签实现，设置允许的标签成熟截止。样本漏斗先列预期 `(决策日,证券,持有期)`，逐层计特征缺失、端点未成熟、不可交易、不可定价、无法分箱和有效样本。按日期、板块和必要的流动性分组展示缺失集中度。Alphalens 的 35% 仅是清洗与分箱合计的默认损失容忍；将其用作正式因子合格门会掩盖整板块缺失。正式用途的最小截面宽度和失效率上限由覆盖诊断、样本敏感性及使用者承诺决定。 [Alphalens 样本合并与最大损失](https://github.com/quantopian/alphalens/blob/master/alphalens/utils.py#L419)
3. **重复试验必须留下试验范围。** 对重叠 H 日标签的 IC 序列，报告 HAC 或会话块自举区间，并用非重叠序列做敏感性对照。约定带宽以及有效样本范围，显著性样本不足时只显示描述统计。按决策交易日切分前滚样本，跨边界的训练标签须剔除，变换仅在训练段拟合。将因子组合、窗口与过滤试验计入挑选过程，留真正未参与调参的样本和运行身份。Newey–West 提供自相关稳健协方差，Harvey 等展示大量因子试验改变显著性解释，`TimeSeriesSplit.gap` 展示顺时分割和间隔，面板数据的间隔按交易日与标签结束日实现。 [Newey–West 原文](https://www.nber.org/papers/t0055) · [Harvey、Liu、Zhu 原文](https://people.duke.edu/~charvey/Research/Published_Papers/P118_and_the_cross.PDF) · [scikit-learn `TimeSeriesSplit`](https://scikit-learn.org/stable/modules/generated/sklearn.model_selection.TimeSeriesSplit.html)
4. **正式晋级需要完整日用链。** 当前已有的真数据窗口至少交一份可重开的评价，覆盖拆分、停牌、成员变更和成本。逐日 IC、分位收益、换手、毛净收益及全部剔除原因可读回，用同一版本重开并对照。首次接入自动信号时核调仓决定与实际下单日、有效样本、净成本后的 OOS 对照。无自动消费者时保留按需计算；高频计算形成瓶颈且同版对拍通过以后再为这个消费者物化。 [既有终审因子工作包](../../evidence/734-local-handoff/local-tickets/local-095.md#implementation-decisions)

## 发布、可靠性与资源回报

| 方面 | 个人机的可交付标准 |
| --- | --- |
| 发布一致性 | 一个发布者先完成文件和校验，最后提交可见清单或指针。运行绑定源修订集合、规范版本和哈希、算法及配置、证券范围、日历、费率、执行模型和随机状态。读取方一次绑定，旧版能读或明确指出哪份依赖缺失。验证中断前后、旧 run 与新发布并行、损坏对象和指针回退。Iceberg 的原子元数据替换可作机制参照。 [Iceberg 表规范](https://iceberg.apache.org/spec/#overview) · [SQLite 原子提交](https://www.sqlite.org/atomiccommit.html) · [Ditto 发布设计](../../design/2026-11-17-personal-quant-data-architecture.md#33-发布身份和原子可见性) |
| 可操作的可靠性 | 以消费者在硬截止前能读到完整适格版本计成功，每用途分别计算。留当次运行身份、第一次结论、迟发及恢复时间，按日统计限流、缺口、错版与需要介入次数。把错误分给数据、版本、质量、时间及授权，诊断页可追溯。算法变更使用相同的少量正式数据做只读影子对照和真实消费读回。现有五交易日门是初步日用证据，连续运行报告可继续显示长窗表现。 [Google SRE 数据流水线](https://sre.google/workbook/data-processing/) |
| 告警和修补 | 一个失约按用途和交易日去重告警，指出上次可用版、受影响用途及处理入口。集中约束供应商并发、请求速率和修补预算。对瞬态问题退避，对鉴权、规则、范围和修订冲突保留原因并停止无收益重试。验证夜链进程、编排服务和通信任一故障时什么仍可见，按已接受的人工值守承诺记录限制。 [Google SRE 监控](https://sre.google/sre-book/monitoring-distributed-systems/) · [AWS 超时、重试与退避](https://aws.amazon.com/builders-library/timeouts-retries-and-backoff-with-jitter/) |
| 容量和延迟 | 保留 SQLite 短事务、Parquet 分区、Polars 懒扫描。SQLite WAL 支持读写并行，仍为单写者，长读可能推迟 checkpoint。测同输入冷进程、热读、查询是否下推、读取字节、峰值 RSS 和发布重叠；沿用 Ditto 直接 Parquet 与普通回测相对门。活跃写入躲开扫描和持锁重活；出现重复切实超预算并定位到提交锁、空间或并行写入需求，才比较新库或多发布者方案。 [SQLite WAL](https://www.sqlite.org/wal.html) · [Polars `scan_parquet`](https://docs.pola.rs/api/python/stable/reference/api/polars.scan_parquet.html) · [本机性能验收规格](../../design/2026-11-17-personal-quant-data-architecture.md#62-公平基线与建议预算) |
| 恢复与留存 | SQLite Backup API 能取得单库一致快照，多个库、Parquet 和运行证据的业务一致性另需现场验证。区分历史重放所用不可替代原始观察、Paper/Manual 账本、策略激活/留出集消费与可重算缓存。接受的资源约束应列出哪些故障域下何种事实会丢失，在换机扩容或靠账户记录完成对账时复审。实查仓库 `.venv` 为 Python 3.13.14、SQLite 3.53.1，位于 WAL-reset 已修复区间。正式进程绑定和异根恢复各有单独验收。 [SQLite Backup API](https://www.sqlite.org/backup.html) · [SQLite WAL-reset 记录](https://www.sqlite.org/wal.html#the_wal_reset_bug) · [恢复配方](../../operations/workstation-backup-recipe.md) |

## 用户如何判断数据能用

在研究和回测提交前呈现用户要完成的任务是否可用，以及适用市场/样本截止、最新适格版本、预期覆盖、实际覆盖、缺口原因和一个处理入口。运行时显示进度与最近可用版本，完成后展示实际固定版本、交易时点和资格结果。在来源总览将 `已发布`、`按时`、`可用于某任务` 作为独立事实；晚发可继续显示旧版作对照，使用动作受对应资格限制。对必须等待供应商的状态显示预计下一核查窗口及其依据。覆盖与行数并列呈现，测试合法空、无规则、数据迟发、应到未到和资格过期五种看似相近的场景。状态文本配合正确 ARIA 角色，确保更新可程序化感知且键盘可操作。 [W3C WCAG 状态消息](https://www.w3.org/WAI/WCAG22/Understanding/status-messages.html) · [Google SRE 输出端指标](https://sre.google/workbook/data-processing/)

产品放行依次核对资格、完成、实际读回及用户能否自主解释结果。界面验收请用户自行确认当前哪天何版数据支持这条策略、缺口会影响谁，以及迟发后如何重开旧结果。运营页可承载源快照、差异摘要和日志详情。研究页优先保留做决定需要的信息。

## 可接受的边界与重开条件

- 单主源、重点公司行为使用交易所或 Fuyao 定点对账。只有关键用途持续不能在约定时间得到可用事实，或源端的身份、修订链存在持续不可补证缺口，才定向试用备选来源。
- 前披露档案不足的长历史按覆盖能力和使用声明分段。要求严格历史财务策略时，先验证一组报告期内披露、修订和每股口径的完整样本，证明后再扩窗。分钟线、ETF NAV、主动跨市场和主备数据使用按已声明的决策问题付费。
- 存储和编排沿用现有机制。应用锁、不可变发布和有界诊断能达到交互预算即停止优化；接入相似数据集反复触发同一类型的规则与身份缺陷时集中权威判定，再用真实适用分母做回归。行业资料支持这些机制，具体业务日、调用并发、时延、覆盖和费用预算由本机测试与产品范围决定。
