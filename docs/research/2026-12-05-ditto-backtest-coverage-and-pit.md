# Ditto 回测的数据范围、缺口与可见时点

2026-12-05，北京时间。调研用于决定哪些数据缺口应拦截正式回测、哪些可以缩窗或按明确规则继续，以及 Tushare 周频和次交易日数据何时有资格进入策略。外部结论来自官方文档、开源实现和维护者原帖。

**判断。** Ditto 对会改变成交、持仓净值或历史可见性的缺口保持硬门是合理的。现有引擎已经能隔离个别证券日，财务策略也接受部分候选缺字段。值得先处理的是按自然日拒绝已证休市的结束日、预检与正式提交之间缺少可操作的覆盖诊断，以及周频质押把统计期当作可知日。建议先给出可核验的缩窗和按用途继续选项，再以实际策略决定是否需要更多降级。

## 业界平台的实际做法

| 平台 | 文档或源码可证的行为 | 证据 |
| --- | --- | --- |
| 米筐 RQAlpha | `history_bars` 默认跳过停牌。其基础数据源对股票过滤零成交量行，单日 `get_bar` 按精确日期匹配，取不到返回空。日频回测盘前只能看到上一交易日日线。周线可从日线聚合，周五休市时标签对齐上一交易日。`include_now=False` 的周线分支在本周周一截断，显式开启时才把截至可见日期的本周日线纳入。跳过停牌后的 N 根行情，可能横跨超过 N 个交易日。 | [历史行情 API](https://rqalpha.readthedocs.io/zh-cn/develop/api/base_api.html#rqalpha.api.history_bars) · [日线与周线实现](https://github.com/ricequant/rqalpha/blob/master/rqalpha/data/base_data_source/data_source.py#L203-L345) |
| QuantConnect / LEAN | 美股订阅默认以最近行情补空切片，可逐证券关闭。陈旧成交另由成交模型处理，市场单可能警告成交或等待新数据，随数据分辨率而异。预热可能因不活跃、上市日、休市或数据故障取得较少样本，示例直接检查指标是否就绪，预热期间禁止下单。 | [行情订阅](https://www.quantconnect.com/docs/v2/writing-algorithms/securities/asset-classes/us-equity/requesting-data#08-Fill-Forward) · [陈旧价格成交](https://www.quantconnect.com/docs/v2/writing-algorithms/reality-modeling/trade-fills/key-concepts#06-Stale-Fills) · [预热和缺数](https://www.quantconnect.com/docs/v2/writing-algorithms/historical-data/warm-up-periods) |
| Microsoft Qlib 0.9.7 | 收盘无记录或全为空时，该标的被引擎按不可成交处理。持仓在此情形保留已有价格。个别指定成交价为空时，代码另有回落到当前区间收盘价的规则。这些是特定引擎的建模约定。源故障和真实停牌可能进入同一分支，接入端须自行证实缺数原因。 | [可交易与价格回退](https://github.com/microsoft/qlib/blob/v0.9.7/qlib/backtest/exchange.py#L354-L480) · [持仓价格更新](https://github.com/microsoft/qlib/blob/v0.9.7/qlib/backtest/account.py#L205-L228) |
| Zipline Reloaded | 分钟数据未成交时，`price` 可读到最近成交收盘，`last_traded` 保留实际成交时间。这一分钟的原始 OHLC 仍为空，成交量为零。导入的数据包可按 `bundle-timestamp` 选用旧版本，方便复现曾运行的输入。 | [行情字段定义](https://zipline.ml4trading.io/api-reference.html#zipline.protocol.BarData.current) · [数据包版本选择](https://zipline.ml4trading.io/bundles.html) |
| Freqtrade | 加密交易对的内部 K 线空档可合成前收盘 OHLC、零成交量的空 K 线，日志会告警。全交易对一起空时，项目 FAQ 建议核对交易所是否中断。加载窗口向前扩展供预热。应预热却完全读不到请求起点之前的行情时，可告警并推迟实际起点。无可用数据时运行失败。报告记录实际起止。 | [缺 K 线 FAQ](https://www.freqtrade.io/en/stable/faq/#im-getting-missing-data-fillup-messages-in-the-log) · [读取预热](https://github.com/freqtrade/freqtrade/blob/stable/freqtrade/data/history/datahandlers/idatahandler.py#L380-L430) · [起点调整](https://github.com/freqtrade/freqtrade/blob/stable/freqtrade/configuration/timerange.py#L116-L143) · [回测报告](https://www.freqtrade.io/en/stable/backtesting/#summary-metrics) |

### 社区给出的实际建议

- Freqtrade 维护者 xmatthias 在 Kraken 个案中对照了交易所记录，确认低活跃交易对的零成交时段本来就没有 K 线。他同时指出，回测假设有足够成交量可能在极低流动性下生成现实难以获得的成交，点差也会放大误差。采集日志里的空 K 线告警应结合是否全市场同时异常和是否有真实成交来解释。 [维护者原帖](https://github.com/freqtrade/freqtrade/issues/9751)
- QuantConnect 员工 Derek Melchin 在一个日线策略盘中调仓的帖子中定位到陈旧价格成交。建议使用决策时刻已生成的更细粒度行情，或把调仓时刻对齐所用行情的实际完成时刻。 [平台员工原帖](https://www.quantconnect.com/forum/discussion/9713/help-me-improve-this-retiree-friendly-low-volatility-stock-algo-with-93-psr/)

这些实现支持把行情读取、持仓估值和模拟成交分别约束。对 Ditto 来说，应按空档影响到的决策、成交和风险指标定级。即使只有一天，恰好落在调仓或除权日也可能改变整条持仓路径。已证实的休市或停牌属于交易日历或可交易状态，数据供应商少返回一行属于待归因的证据缺口。 [上交所休市安排](https://www.sse.com.cn/disclosure/dealinstruc/closed/) · [Qlib 订单和持仓行为](https://github.com/microsoft/qlib/blob/v0.9.7/qlib/backtest/exchange.py#L354-L425)

## Ditto 当前拦截是否合理

### 正式接口只读复核

2026-12-05 15:17–15:19，北京时间。`/api/v1/status` 报告正式环境提交 `6ca7b79bd3d570bcfe383fc45787ff9648165974`。用策略 v1 和 `historical_reconstruction=false` 查询 `GET /api/v1/backtests/historical-coverage`。A 股规范版为 `e21ca7145602fd311342f1fee6450f566558da9b23cbe3fe2dcd9aea088e4b6f`，ETF 规范版为 `690192fe67f13ae0c8216b3b6f58cee6dd8277219d8001e6a19ffd493600eb4b`。表中完整预检使用 `preview=false`。两版均带「历史信息重建」限制，严格原始快照认证和实际成交回放各有独立证据。 [历史覆盖端点](../../apps/backend/src/ditto_apps/api/routes/backtest_query_routes.py#L372) · [用途约定](../../CONTEXT.md#历史数据使用)

| 场景 | 读取结果及判断 |
| --- | --- |
| 股票动量 `seed_stock_price_momentum`，2026-11-02 至 12-04 | 完整预检通过。12-04 是覆盖末日，窗口有 5 个计划周度调仓日。即使发布清单记录某些证券日存在缺口，选定请求仍可通过输入预检。 |
| 股票动量，固定 2026-11-30 起日及同一版本，分别查 12-04、12-05、12-07 | 三次均 HTTP 200。12-04 通过，12-05 周六和 12-07 周一均被同一日期规则拒绝。对周六请求，12-04 已覆盖最后一个开市日。周一是发布未覆盖的后续交易日。保留对后者的拦截即可，前者可按已证交易日历规范化。 [末端比较](../../packages/application/src/ditto_application/processes/ingestion/frozen_history.py#L771) · [表单日期](../../apps/web/src/workflows/backtest-catalog/backtest-create-form.tsx#L258) |
| ETF 趋势 `seed_etf_trend_swing`，2026-11-02 至 12-03 | 完整预检通过，版本末日同样是 12-04。把起日改为 10-30，返回执行证据覆盖不足，缺表为空。这里确实多请求了一个开市日。保持执行证据门，直接给用户可选起日 11-02。 |
| 财务轮动 `seed_stock_selection_rotation`，2026-11-02 至 12-03 | 完整预检通过。12-01 决策日，名册 5,580 只，实际可参与 5,572 只，必需财务字段共同覆盖 5,571 只。现行门允许样本缺口，分母取实际可参与证券。 |
| 同一财务策略及 A 股版本，2014-01-01 至 02-01 | 快速预览显示可提交验证。完整预检在首个决策日 2014-01-02 拒绝，信息截止 01-01，实际可参与 2,220 只，财务共同覆盖为 0，缺表为空。在同一精确版本上，这属于当时可见证据不足。把失败理由和日期选择前移即可改善体验。 |

### 发布、提交和执行各自保护什么

| 关口 | 现行行为与裁决 |
| --- | --- |
| **规范发布** | 绑定不可变版本、来源、证券身份与可交易日。测试证实缺应有的基准会话时保持旧 A 股发布，补齐后推进。交易日轴、必需行情及执行证据继续按用途验收。另有一条已实现的运行规则，能证明指数只用于报告的普通 A 股价格动量回测，可以在已发布版本缺指数收盘时保留绝对账户结果。扩到其他策略须验证实际依赖。 [发布缺基准对照](../../packages/application/tests/integration/test_canonical_backtest_flow.py#L2482) · [已验的仅报告基准规则](../evidence/734-local-handoff/local-tickets/local-122.md) |
| **入场预检** | 固定策略版本、数据版本、范围与预热，核日历、所需表、历史成员及可读性，并须取得下一可结算交易日。ETF 样本证明执行起点门有效。开市资格有证时，首尾休市日可按实际开市窗口解析。代码为下一交易日搜索使用 31 个自然日，并在覆盖末端扣同样缓冲。若以后实测它挡住了已知下一交易日的请求，再核定按实际用到的结算日期验证。 [资格实现](../../packages/application/src/ditto_application/builders/service_factory.py#L836) · [日期缓冲](../../packages/application/src/ditto_application/builders/service_factory.py#L951) · [下一交易日](../../packages/application/src/ditto_application/builders/service_factory.py#L673) |
| **财务与增强数据** | 股票 Web 用快速预览确认范围，提交前由后端完整校验，拒绝时不会创建运行。财务资格在各实际决策日检查同一候选是否同时有必需字段和参与资格，零共同覆盖才触发该门。以至少一只作为可运行底线时，仍需判断横截面是否支持原计划的 Top K 和代表性。基础行情策略应继续只要求其真实使用的数据。实验数据授权是输入资格，缺失字段仍需各自的策略约定。 [预览与完整预检](../../packages/application/src/ditto_application/builders/service_factory.py#L933) · [提交顺序](../../packages/application/src/ditto_application/commands/backtest.py#L210) · [财务分母](../../packages/application/src/ditto_application/processes/ingestion/frozen_history.py#L1597) |
| **订单和持仓** | 现有执行缺口与参与记录能隔离个别证券日，缺成交报价时该订单无成交。限价证据有争议时，已核实收盘可继续估值，受影响成交条件另行处理。持仓或已登记权益遇到不可核实估值，停在最后可信净值日并保存前缀，运行记为失败。隔离测试同一缺口下有持仓会停，无持仓可以完成。 [缺口分类](../../packages/application/src/ditto_application/processes/ingestion/frozen_history.py#L4582) · [缺报价时无成交测试](../../packages/backtest/tests/integration/test_backtest_invariants.py#L299) · [有仓与无仓对照](../../packages/application/tests/integration/test_canonical_backtest_flow.py#L367) · [归档终态](../../packages/application/src/ditto_application/processes/execution/backtest_process.py#L813) |

已有结果页能查看请求、冻结版本、参与原因、基准断点和已保存成交前缀。提交前还可以增加完整预检入口和可选的连续区间。结果首屏可以复用现有报表，合并呈现请求及实际完成日期、受影响的决策和采用的处理方式。 [请求与参与明细](../../apps/web/src/features/backtest/components/backtest-request-panel.tsx#L107) · [基准缺口](../../apps/web/src/features/backtest/components/backtest-overview.tsx#L103) · [保存前缀](../../apps/web/src/features/backtest/components/backtest-trades.tsx#L33)

## T+1 数据在回测中何时可用

**按实际决策时刻读当时可见的版本。** 业务日或报告期标识数据描述的时间，外部披露和本地取得并通过资格检查的时刻决定各自何时可见，成交还有本品种独立的交易与可售时钟。LEAN 用数据 `EndTime` 控制策略何时收到完结的 bar。Qlib PIT 为同一报告期保存不同披露日期的版本。圣路易斯联储 ALFRED 可以按历史日期返回当时已知的经济指标版本，其接口的天级精度对应日级查询。 [LEAN 时间前沿](https://www.quantconnect.com/docs/v2/writing-algorithms/key-concepts/time-modeling/timeslices) · [Qlib PIT 数据结构](https://qlib.readthedocs.io/en/stable/advanced/PIT.html) · [ALFRED 可见期间](https://fred.stlouisfed.org/docs/api/fred/realtime_period.html)

- **ETF 份额。** `etf_share_size` 408 将 `trade_date` 定义为份额所属交易日，描述上一交易日通常次日约 08:30 由交易所更新，供应商分批入库，部分海外 ETF 更晚。`fund_share` 207 的契约没有同样时刻保证。工作站可以在普通页面显示最近已核值及数据年龄。策略在 09:15 决策时，应读取当时已证可用的版本。假设某日记录到 10:05 才合格，下一次有资格使用的时点是其后的实际策略决策，日频盘前策略通常要再等一个开市日。两日份额差需要同口径的前后两个业务日观测。 [ETF 专用份额接口](https://tushare.pro/wctapi/documents/408.md) · [基金规模接口](https://tushare.pro/wctapi/documents/207.md) · [Ditto 份额实测](2026-12-04-ditto-etf-share-availability.md)
- **两融。** `margin` 58 写交易所约 08:30 更新上一日，接口说明最晚 09:05 更新。`margin_detail` 59 另列深交所、北交所周五数据下周一上午更新。这些时刻可用于安排抓取。回测的可用性仍用该市场、业务日及截止的实际证据核准，尤其避免把沪市先到当成沪深齐备。 [融资融券交易汇总](https://tushare.pro/wctapi/documents/58.md) · [融资融券交易明细](https://tushare.pro/wctapi/documents/59.md)
- **A 股可售与 ETF 回转。** 可售数量按成交、持仓以及该证券当时适用的回转交易和交收规则判定。沪深 2026 年规则自 7 月 6 日生效，允许列举的部分基金当日回转。回放跨规则生效日时使用历史版本。 [上交所交易规则 3.1.4–3.1.5](https://www.sse.com.cn/lawandrules/sselawsrules2025/stocks/exchange/c/c_20260424_10816482.shtml) · [深交所交易规则施行通知与附件](https://www.szse.cn/lawrules/rule/trade/current/t20260424_620190.html)

历史信息重建可以采信具有原始披露时点和当时内容的证据。重放工作站自己的历史决策还须复用当时系统实际能读到的版本。迟到或重述进入新可见版本，旧归档保留原版本和截止。只有日期且同日先后会影响结论时，采用能证明的更晚时点。更早的决定要求相应的可见性证据。 [Ditto 历史数据使用约定](../../CONTEXT.md#历史数据使用) · [工作台基线 ADR 0019](../adr/0019-data-availability-by-use.md)

### Ditto 已有的时间约束

- 两融写入将 `knowledge_date` 校准到下一 A 股交易日，周末或长假由交易日历推进。普通回测的默认策略信息截止仍是决策日减一个自然日。若周五两融证据在周一盘前才具备，按现有默认日期截止，周一决策依旧看不到这条新记录。这个保守性可以保留给日级历史证据。若确有盘前策略要用，需证明该次快照在下单决策前已合格，并单独验证采用的盘前时点和成交规则。若统一放开区间截止，其他字段可能一并提前可见。 [两融可知日策略](../../packages/application/src/ditto_application/processes/ingestion/knowledge_date_policy.py#L48) · [回测默认截止](../../packages/application/src/ditto_application/processes/execution/backtest_process.py#L130) · [模拟时钟](../../packages/backtest/src/ditto_backtest/synchronizer.py#L41)
- 工作台场内份额已有可复用的行为。通过绑定版读取最近合格份额，只有上一开市日和本日都有同源观测时才计算日变化，返回所用截止和前一快照。份额到件迟时，独立的股票或 ETF 行情策略仍可走自己的发布资格。 [现行份额读取](../../packages/application/src/ditto_application/processes/ingestion/workstation_baseline.py#L374) · [实际输入边界](../evidence/734-local-handoff/local-130-use-acceptance.md)

## Tushare 周频数据更新与使用

| 接口 | 周期标签与更新时间的官方说明 | 建议用法 |
| --- | --- | --- |
| `weekly` 144 | A 股每周最后一个交易日更新，`trade_date` 是该交易日。积分权限表写常规周五 15:00–17:00。节假日周用交易日历确定周末交易日，实际齐备仍须读回。 | 周末级行情源或对照。原始周涨跌为未复权口径。用在正式策略前核对复权与可见性。 [周线行情](https://tushare.pro/wctapi/documents/144.md) · [基础积分权限](https://tushare.pro/wctapi/documents/108.md) |
| `stk_weekly_monthly` 336 | 每日更新，`trade_date` 标识周或月，`end_date` 是计算截至日。官方示例周标签为 2025-10-24，计算只到 10-23，已能直接证明未完周与周标签同时存在。 | 周中可显示截至日。某一段是否封口以市场日历、计算截至日及合格输入确认。 [日更周月线](https://tushare.pro/wctapi/documents/336.md) |
| `stk_week_month_adj` 365 | 文档写每天 17:00 与 22:00 更新。输出 `trade_date` 为周五或月末标签，`end_date` 为计算截至日，提供多种价格复权口径。 | 对照复权周线。回测的复权因子按所绑定版本和当时可见事件计算，观察时间另留证。 [日更复权周月线](https://tushare.pro/wctapi/documents/365.md) |
| `index_weekly` 171 | 端点提供指数周线和交易日标签，权限表列每周盘后更新。 | 指数周线可作同一周、同口径的对照。用于策略或相对强度指标时，仍要核对该指数所属市场的周末会话和实际可见时间。 [指数周线](https://tushare.pro/wctapi/documents/171.md) · [基础积分权限](https://tushare.pro/wctapi/documents/108.md) |
| `pledge_stat` 110 | `end_date` 定义为统计截止日，官方样本连续落在周五。权限表写服务每天 21:00 刷新。接口文档没有每周对应批次的首次公开时点或节假日截止约定。 | 新一期按实际证据登记可用。快照水平型信号可按事先声明的最大年龄读取前一期，周环比等需要相邻有效周的计算须等待新一期。 [股权质押统计](https://tushare.pro/wctapi/documents/110.md) · [基础积分权限](https://tushare.pro/wctapi/documents/108.md) |

周线图与周频策略可以复用已发布的 A 股或 ETF 日线，按各市场开市日聚合 OHLC、成交量和成交额。未完周可展示本周累计及截至日。使用完整周线的策略在最后一个开市日结束、所需日线和复权信息合格后才使用该周。以 2026 年中秋周为例，上交所周五 09-25 休市，该周最后一个开市日是周四 09-24。LEAN 提供按日历聚合与自定义周期钩子，RQAlpha 基础数据源存在周五标签回拨到前一开市日的实践。周频质押是独立披露的数据，需按自己的统计截止和真实到件证据更新。 [上交所休市公告](https://www.sse.com.cn/disclosure/announcement/general/c/c_20260915_10832273.shtml) · [Tushare ETF 日线](https://tushare.pro/wctapi/documents/127.md) · [LEAN 日历聚合](https://www.quantconnect.com/docs/v2/writing-algorithms/consolidating-data/consolidator-types/calendar-consolidators) · [RQAlpha 周聚合](https://github.com/ricequant/rqalpha/blob/master/rqalpha/data/base_data_source/data_source.py#L268-L340)

### Ditto 周线和周度质押的现状

- **周线。** 市场图表的周／月线已从截止时可见的日线聚合，带 `partial` 和缺会话信息。普通回测中的周调仓以每个自然周的第一个开市日为常规调仓日，新运行的首个开市日也会调仓。两者可以作为下一步实现基础。若策略声明使用「上个已收周」，决策日只取当时合格的完整周。若声明「本周截至当前」，回放须用当时可见的组成日线重建，随后到达的周五或复权修订进入新决策。实际开市日、上市边界和停牌需参与完整度判断。 [周线与状态](../../packages/application/src/ditto_application/queries/market_chart.py#L309) · [周调仓日](../../packages/backtest/src/ditto_backtest/engine_steps.py#L185) · [既有周线研究规格](../evidence/734-local-handoff/local-tickets/local-124.md#L47)
- **质押更新。** 12-05 15:18 只读 SQLite 时，最近报告期 11-27 有 2,267 行。按 11-30、12-01、12-02、12-03 请求都记录了 2,267 行成功，读取层的最新报告期仍是 11-27。12-04 的摄取日志报 `EMPTY_DATA_UNEXPECTED`，该报告期无已存行，既有同日源端复核至 12-05 14:34 也为零。现行请求会把日期折叠为最近星期五，因此应按实际报告期判断新周期是否到件。一次空返回只证明这次未取得新一期。 [最近周五映射](../../packages/data/src/ditto_data/sources/tushare/fundamental_source.py#L233) · [12-05 定点复核](../evidence/734-local-handoff/local-tickets/local-130.md)
- **质押可见性。** 以实际有数据的 `instrument_id=1000001` 核对正式 `GET /api/v1/capital/pledge-ratio`。查询 11-26 最新值为 11-20，查 11-27 已返回 11-27 的数据，且 `knowledge_date=11-27`。同一报告期最早留存的 Tushare 精确日期非空快照时间是 11-30 02:01（北京时间）。当前 `pit_asof` 读法没有要求工作台到件时间。外部此前是否已刊登仍待原始证据。同一路由在 12-05 仍返回 11-27 值，附带的静态历史覆盖说明又仍止于 09-18。应从真实到件识别新鲜度，区分上期读数、本期待到与历史覆盖说明。已有种子价格和财务回测输入中没有质押依赖，本例影响的是质押读取资格及未来使用它的策略。 [可知日映射](../../packages/data/src/ditto_data/sources/tushare/processors/mappings/capital.py#L191) · [质押读取端点](../../apps/backend/src/ditto_apps/api/routes/capital.py#L493) · [静态覆盖口径](../../packages/data/src/ditto_data/coverage/limits.py#L572) · [内置策略声明](../../packages/strategy/src/ditto_strategy/alpha/seeds.py)

每个周频源分别确定期别、应更新窗口和验收依据。周线按市场日历确认封口。质押按接口声明的统计期取证，节假日截止需要验证。复用现有摄取回执，按实际返回的报告期判断是否有新一期，核全页、适用证券范围和来源身份，再保存首个合格观察及修订。在预期窗口内显示待到，超过窗口后显示延迟或未取到，按已有补偿流程有界重试。旧周快照只按显式期限供显示或水平型因子使用，周环比和要求本周数据的策略须有对应的合格期。无时点证据的旧质押可以作历史背景，严格策略的历史可见资格须单独取证。 [质押源合同](https://tushare.pro/wctapi/documents/110.md) · [现行来源异常归因](../../packages/application/src/ditto_application/queries/catalog.py#L595)

## 对个人工作站的建议

| 请求遇到的情况 | 默认行动 |
| --- | --- |
| **按原策略运行**，请求含休市日，或有证据的上市前、停牌、退市后的非适用记录 | 按交易日历规范化请求，保留原区间和实际开市日。已证停牌可按已定义规则估值，记录最后可信报价及日期。仍持有的退市余额、权益或除权需要相应处置与估值证据。正常缺席与未知缺口分别计数。 |
| **提示后按用户选择运行**，核心窗口缺头、缺预热或缺尾，但另有合格连续区间 | 给出建议日期及原因，用户确认后锁定实际窗口和版本。缺尾可截止到最后合格交易日，缺预热可后移起点，两者都要核实际输入。若源待发布，保留原请求供补齐后重新验证。仅已证休市的日期调整可以自动应用。 |
| **原请求硬拦截**，缺开市判定、整场核心行情、必要成交规则、持仓估值、真实权益或所依赖的时间证据 | 即使只缺一天也拦截受影响的正式回放。中段缺口保留最后可信前缀，或以已说明的初始状态分别运行有证据的连续区段。跨缺口的净值、回撤、波动率和相对收益无可比资格。核心发布按适用市场和日历保证连续，旧版继续可重开。 |
| **隔离个别证券日**，活跃证券报价缺失、限价或状态无证 | 该证券日没有可证成交，保留原始候选池与实际剔除理由。按现有规则处理估值，触及持仓或已登记权益的未知估值则停。若影响排名或计划调仓，按事先声明的候选池、持仓上限和缺值策略判定是否可用于正式结果。 |
| **局部降级**，非必需特征暂无，或纯展示基准缺失 | 独立的核心回测可照常运行。纯比较基准缺失时可给绝对净值，相对指标显示不可得。若基准参与风险开关或信号，或晚到数据是选股必需，则按该策略已定义的等待或跳过调仓规则执行，未声明处理时给出缩窗选项。禁用因子、换基准或改调仓规则都记录成新的有效配置，按受限研究解释。 |

**何时值得确认继续。** 缺口落在哪一天、什么操作依赖它，比总共缺几天更有解释力。一个缺失的调仓日或除权日可能改变数月持仓，几个已证休市日可以无影响。涉及横截面研究时显示有效候选数、原始分母、行业或市值集中度，以及样本是否够原策略实际的 Top K。阈值由策略和对照实验确定，采用一致候选池重跑后才将降级结果用于策略比较。 [Ditto 分用途验收](../adr/0019-data-availability-by-use.md) · [财务共同覆盖分母](../../packages/application/src/ditto_application/processes/ingestion/frozen_history.py#L1597)

**结果页交代实际覆盖。** 在现有结果中保存请求与实际起止、计划与完成的交易日数、计划与有效调仓次数、有效候选占适格名册比、实际预热、所用策略参数与数据版本、来源截止、实质缺口、受影响的持仓或订单、执行过的降级，以及仍可计算的指标。结果区明列无成交、已证停牌估值、旧值和无法估值的情形。重开、比较和导出使用同一份归档摘要，部分结果标示最后可信日。用 12-05 周六请求验「请求末日 12-05、实际末日 12-04」，要求两种输入经济结果相同。 [现有参与明细](../../apps/web/src/features/backtest/components/backtest-request-panel.tsx#L134) · [Freqtrade 运行范围例子](https://www.freqtrade.io/en/stable/backtesting/#summary-metrics) · [Zipline 版本回放](https://zipline.ml4trading.io/bundles.html)

**建议落地顺序。** 先用现有预检提供按开市日规范化的区间、可选起止和完整预检理由。同时修复质押的实际到件和可用时点，将上期与本期待到明确显示。结果摘要沿现有逐日参与、冻结来源、失败前缀补齐。等真实策略明确要用盘前 T+1、部分横截面、纯展示基准降级或本周累计时，再扩展对应策略口径。用同一固定版验证休市与真实缺日、缺中间调仓日、停牌持仓、迟到版本在截止前后的对照，以及节假日短周。 [技术就绪规格](../evidence/734-local-handoff/local-tickets/local-124.md) · [迟到版本可见性](../../.agents/skills/ditto-pit-safety/references/pit-contract.md)

## 本轮验证范围

- **正式读回。** 2026-12-05 只读查询上述窗口和对照，并核对同一正式数据库的质押行、来源回执和日常摄取记录。本轮正式证据为输入预检和查询。此前隔离环境的 3,125 交易日动量回放有独立结果。 [长窗研究结果](2026-12-01-ditto-momentum-long-window.md)
- **本地验证。** 当前提交下，规范历史到回测、命令、引擎约束与 Tushare 适配器专项共 199 项通过。市场图表与可知日策略的定向 PIT 测试 131 项通过，18 项未选中。回测表单及请求摘要的 Web 测试 28 项通过。 [规范回测测试](../../packages/application/tests/integration/test_canonical_backtest_flow.py) · [图表时点测试](../../apps/backend/tests/integration/api/test_market_chart_api_integration.py) · [披露时点测试](../../packages/application/tests/unit/processes/ingestion/test_knowledge_date_policy_unit.py) · [表单测试](../../apps/web/src/workflows/backtest-catalog/backtest-create-form.test.tsx)

改造顺序、决策状态和交付验收已登记到 [local-135](../evidence/734-local-handoff/local-tickets/local-135.md)。
