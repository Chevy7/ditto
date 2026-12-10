# local-168 · 股票人工建议在正式环境走不通的三道既有门

- 标签：`needs-triage`
- 状态：2026-12-10 上午维护者过决策（「一个个过」）：**第 1 道门＝维护者自己重新核对**，核对后给出日期，ZCode 负责改常量、补证据链接、改掉钉 11-12 的测试、开 PR。这一条是 ZCode 对选项「你自己核对」的解读（指维护者本人核对，区别于推荐的「ZCode 来核对并提 PR」）；若维护者的意思是让 ZCode 核对，改按推荐项做。**第 2、3 道门＝维护者 2026-12-10 看过业界调研后裁决走 B：摄取时给 T+1 写「已声明」行，T+1 观测行到了再替代**；选项里写明 `stock_status` 的键要加知识日、属数据布局变更，选它即一并授权这项变更。代码路径调研已做，设计草案写在文末「设计前的事实」与「B 的设计草案」两节；三处分歧里**落点已定：维护者 2026-12-10 14:55 选「落库并给键加知识日」**（没有采纳推荐的发布冻结时合成）；声明行的内容维护者 2026-12-10 下午定「先沿用 T 日状态」；只读验证只为第二档服务，随 [local-171](local-171.md) 再议。规格已写进文末「B 的规格」一节，等维护者点头后开工。三道门都复现过，一道都没修
- 负责人：ZCode
- 父票：无
- 关联：[local-165](local-165.md)（批次③让晚间定标读得到信号日的收盘；股票要过了这三道门才看得到效果）、[local-050](local-050.md)（11-18 已记「下一交易日的证券状态可知证据尚未接入此发布，正式人工建议继续按原检查阻断」）
- Blocked by：无
- 创建：2026-12-10 · 更新：2026-12-10
- GitHub 同步：未同步；URL：无

## 现象

做 local-165 批次③的规格审查时发现：批次③只解决了「读不到信号日收盘」这一处；股票定标在走到估值之前还有三道既有的门，EOD 流程（`jobs/flows/eod.py:197-216`，总是带 `intended_trade_date`）每一道都过不去。ETF 定标没有这三道门，批次③对 ETF 生效。

这三道门都在批次③之前就有，与批次③、ADR 0020 都无关。正式环境的 Prefect 里现在没有 EOD 定时流程（见 local-165 查清的事实第 5 条），所以它们是潜伏问题，不是正在发生的故障。

## 三道门（按触发顺序）

**1. 规则核对时效。** `execution/manual_sizing_context.py:263-266`：股票的交易日（有 `intended_trade_date` 时是下一交易日）晚于 `RULES_OBSERVED_AT` 就报 `manual sizing rule coverage ends 2026-11-08`。这个常量在 `reality/ordinary_equity.py:46`，正式检出 `f054562fe` 里也是 `2026-11-08`。

这是有意的维护门，不是漏改：11-18 把历史回放的规则核对推进到 11-18（`a9b9ed87a`）之后，19:21 的 `94446511d`（`preserve the verified manual sizing horizon`）特意让手工定标继续用 11-08 这个核对时点，等手工路径重新核对后再推进。之后没有人推进，所以 11-09 起所有股票日的手工定标都在这里停住。

**2. 下一交易日的风险警示状态读不出来。** `manual_sizing_context.py:385-393` 单独读 `stock_status`，再按 `knowledge_date <= 信号日` 过滤。正式发布的 `stock_status` 没有知识日列：12-09 的股票版本 `393254af…` 里这张表是 `time_semantics=execution`，列为 `source_ticker, trade_date, is_suspended, suspend_timing, is_st, st_type, list_status, source_snapshot_id, source, instrument_id, suspension_alias_ticker, risk_warning_alias_ticker`。所以这一读抛 `polars.exceptions.ColumnNotFoundError`。EOD 协调器接住所有异常并落成 `failed:SIGNAL_PACKAGE_PUBLISH_FAILED`（`processes/execution/eod_coordinator.py:257-261`），不影响其他策略；但留下的是一条「列不存在」的栈，不是设计里那条业务报错。

测试夹具看不出这件事：`tests/integration/test_published_manual_rules.py:104-106` 把这张表按 `publication` 语义发布并带知识日列，所以用例是绿的。

**3. 就算有知识日列，也没有提前声明的行。** 发布里这张表只到版本的最后一场（12-09 的版本最后一行是 12-09，共 5,583 行），没有「下一交易日」的行。原因（正确性评审读代码给出的出处，我没有逐行复核）：为信号日 T 冻结的发布 `end=T`（`advance_history.py:118-131`、`execution/prepare_strategy_inputs.py:171-183`），状态网格只到 T（`frozen_history.py:2277-2284`、`:2880`）。设计里的检查 `published sizing lacks known trade-day risk-warning status`（`:395-398`）要求下一交易日的状态在信号日已声明，正式数据上过不了。夹具里的注释写明了设计意图：「下一交易日的状态声明可以在当天可知；不要从当天的状态推断，也不要读下一交易日的价格来凑这个证据。」

## 复现

没有入库脚本。做法：在隔离的临时目录里用 `test_published_manual_rules._stock_release` 造一个发布，读出它的三张表，把 `stock_status` 去掉 `knowledge_date` 列、按 `execution` 语义重新发布，然后像 EOD 那样带 `intended_trade_date` 调 `ManualSizingContextBuilder.build`。

- 信号日 2026-12-09：第 1 道，`manual sizing rule coverage ends 2026-11-08`。
- 信号日 2026-10-28（在时效内）：第 2 道，`ColumnNotFoundError: unable to find column "knowledge_date"`。发布里带不带次日的行情行都一样。
- 同一个发布不带 `intended_trade_date`：信号日的收盘读得到（批次③的效果），参考价 10.0、可交易性已核实。

## 要维护者定的

1. **第 1 道：要不要现在重新核对并推进？** 要读上交所、深交所、北交所 11-08 之后的规则变更并留证，改的是资金相关规则的有效期，所以等你说做再动。也可以顺手定个节奏（比如每月核对一次），免得再悄悄过期。
2. **第 2、3 道：下一交易日的风险警示状态从哪里来？**
   - 甲：接入交易所提前公告的风险警示变更（新数据集，带公告时间），检查原样保留。最贴合现有设计，工作量最大，新增数据源要授权。
   - 乙：没有已声明的变更时，按信号日的状态定标，建议上标「下一交易日状态未核实」。这放宽了一道 fail-closed 的门，并且与夹具里「不要从当天状态推断」的设计注释相反，属于产品裁决。
   - 丙：维持阻断，股票不做晚间人工建议。

   不管选哪个，第 2 道的 `ColumnNotFoundError` 都应该变成设计里的那条业务报错。改动很小，但做法取决于第 3 道怎么定（保留检查还是放宽），所以没有并进批次③。

## 业界与社区调研（2026-12-10，第 2、3 道门）

只读调研，没有跑 Ditto 代码、没有调用需要令牌的接口。证据等级：〔官方〕读过原文；〔实测〕亲手核对；〔社区〕读过非官方原文；〔摘要〕只看到搜索摘要。

**一句话结论。** 有出处的做法分两类。主流框架（聚宽、米筐、Qlib）把 ST 与停牌建成「当交易日的状态」，决策时点放在 T+1 开盘前或盘中。回测选池按实施日、撤销日还原逐日状态。「T 日晚上用已公告事件预判次日、其余沿用当日状态」有交易所规则和带公告日、生效日的数据支撑，但没找到把它写成标准做法的权威出处；「最常见」的排序没有统计依据。

**交易所规则**〔官方〕

- 沪主板 9.3.10、科创板 12.4.6、深市 9.1.5、北交所 10.3.3 同构：公告披露日停牌 1 天，自复牌之日起实施或撤销。所以非 ST 与 ST 的切换中间必隔一个全天停牌日；例外是交易所依职权直接实施（沪 9.1.6）和已是 ST 股票的「叠加」变更。
- 停牌申请须在非交易时间办理（上交所指引第 4 号第二十一条；北交所指南第 1 号要求 T-1 日 16:30 前提出）。T+1 的新停牌与复牌原则上 T 日盘后已确定；T+1 当天早间的紧急停牌在 T 日晚上不可能知道。
- 真实案例〔实测〕：聆达股份 300125（2024-04-27 公告、04-29 停牌、04-30 起生效；2025-04-24 公告、04-25 生效）、世纪华通 002602（11-10 晚发布、巨潮公告日 11-11、11-11 停牌、11-12 生效）、创意信息 300366（11-30 盘后发布、公告日 12-01、12-02 生效）。公告日期不早于实际发布日，按公告日当知识时间是保守的。

**数据**〔官方，Tushare 文档〕

- `namechange`（doc 100）：`ann_date` 公告日、`start_date` 生效日。Ditto 的 `st_history` 已在夜里按 `ann_date` 摄取（窗口 T−45 至 T），知识时间是供应商 `published_at` 优先、缺省才用本机取到时间（`services/metadata/instrument.py`、`docs/data/pit-time-semantics.md` 1.3 节）。
- `suspend_d`（doc 214）：`trade_date` 覆盖停牌到复牌的连续日期，没有公告日。每日 10 次更新（含 16:03、21:03、21:28）。**T 日晚上有没有 T+1 的行，文档没说，未核验**，这是最关键的未决项。
- `stock_st`（doc 397）：每日 ST 名单，每天 9:20 更新；推断 T 日晚上只有 T 日及更早的名单。
- `st`（doc 423，6000 积分）：`pub_date` 发布日、`imp_date` 实施日的事件流。当前积分能否调用未核验。
- 社区报告：`suspend_d` 留有被取消的预计复牌（issue #1932）；`namechange` 早期 `ann_date` 有空值（#1647、#1901，未对账）。

**框架**〔官方文档〕：聚宽日频默认在 `before_trading_start`（9:20）与 `handle_data`（9:30）决策，`get_current_data` 提供当天的停牌与涨跌停价；米筐 `is_st_stock`、`is_suspended` 是「当天是否」；Qlib 用当日 NaN 表示停牌，ST 靠用户自备字段。zipline、backtrader、vn.py 没有 ST 或停牌的公告建模。反例：Qlib issue #1236 用下一交易日的停牌状态过滤，属前视。

**由此可用的事实。** T 日正常交易的非 ST 股票，T+1 不可能变成 ST。T 日停牌且 T+1 复牌并改变状态的股票，公告不晚于 T 日。停牌不能用同一份数据得知：T+1 新开始的停牌在 T 日晚上需要另外的来源，当晚的紧急停牌不可知。

### 调研后收窄的做法

| 做法 | 内容 | 改动范围 | 残留 |
|---|---|---|---|
| A 读路径叠加 | 定标读 T 日 `stock_status`（当晚发布），叠加 `st_history` 里「生效日不晚于 T+1、知识时间不晚于截止时间」的事件得出 T+1 的 ST 状态；T 日停牌的股票不给建议，除非有可见公告 | 只改 `manual_sizing_context.py` 的 `_published_rules` 与测试；不动摄取与契约 | T+1 新开始的停牌当晚不知道（建议挂出去也成交不了）；T 日停牌股票的建议缺失；交易所依职权直接实施的变更不覆盖；`is_st` 建议按简称前缀判定，不按 `change_reason` 文本 |
| B 摄取写「已声明」行 | 夜链给 T+1 写一行声明行，T+1 观测行到了再替代 | 摄取、`dataset_spec` 来源声明、PIT 校验；`stock_status` 自然键要加知识日，属数据布局变更 | 要区分声明行与观测行，与夹具注释「不要从当天的状态推断」冲突 |
| C 定标时点后移 | 定标挪到 T+1 开盘前，或在 A 之上加一次盘前复核 | 产品流程变更：新增定时流程，页面提示改为「待盘前复核」 | 依赖供应商 9:20 更新是否已完成（未核验）；前一晚看不到完整建议 |

- A 放宽了一道 fail-closed 的门，但有交易所规则作依据；与夹具注释「不要从当天的状态推断」只在不一致的地方不同，属产品裁决，待维护者定。
- 上面「要维护者定的」第 2 条里的甲（新数据集）对 ST 不再必要，`st_history` 已有公告日与生效日；停牌若要覆盖，取决于 `suspend_d` 晚间有没有 T+1 的行。
- 需要令牌的三个只读验证（调研没做）：T 日约 22:00 调 `suspend_d(trade_date=T+1)` 与次日实际名单对比；T 日夜间调 `namechange(start_date=T, end_date=T+2)` 看晚间公告的 `ann_date` 记当天还是次日；确认当前积分能否调 `st`。
- 附带核对：调研提到创业板 ST 涨跌幅是 20%。Ditto 规则库已是 20%（`ordinary_equity.py` 的 `_risk_warning_history`，成长板 0.2，主板 0.05、2026-07-06 起 0.1），无问题。
- 没查清：`suspend_d` 的 T+1 行、`namechange.ann_date` 的取值、交易所名单晚间何时补入次日数据（上交所与北交所只观察到白天截至当日）、深交所官网本机连不上、Wind 与掘金的字段表。

**参考链接**

- Tushare：`namechange` https://tushare.pro/document/2?doc_id=100 ；`suspend_d` https://tushare.pro/document/2?doc_id=214 ；`stock_st` https://tushare.pro/document/2?doc_id=397 ；`st` https://tushare.pro/document/2?doc_id=423 ；`anns_d` https://tushare.pro/document/2?doc_id=176
- 上交所股票上市规则（2026 年 4 月修订）https://www.sse.com.cn/lawandrules/sselawsrules2025/stocks/mainipo/c/c_20260424_10816589.shtml ；科创板 https://www.sse.com.cn/services/listingwithsse/home/policy/supervise/c/c_20250516_10779158.shtml ；指引第 4 号停复牌 https://www.sse.com.cn/lawandrules/sselawsrules2025/stocks/mainipo/c/c_20250516_10779127.shtml
- 深交所股票上市规则（2026 年修订）https://docs.static.szse.cn/www/lawrules/rule/stock/W020260424747613955674.pdf ；北交所股票上市规则 https://www.bse.cn/cxjg_list/200028220.html ；北交所指南第 1 号 https://www.bse.cn/cxjg_list/200025668.html
- 聚宽 API https://cdn.joinquant.com/help/img/JoinQuantAPI.pdf ；RQAlpha https://rqalpha.readthedocs.io/zh_CN/latest/api/base_api.html ；Qlib https://qlib.readthedocs.io/en/latest/component/data.html ；Qlib issue #1236 https://github.com/microsoft/qlib/issues/1236
- Tushare issues：#1858 https://github.com/waditu/tushare/issues/1858 ；#1647 …/issues/1647 ；#1901 …/issues/1901 ；#1932 …/issues/1932 ；#1960 …/issues/1960

## 不在本票范围

- 批次③本身（[local-165](local-165.md)）：信号日行情与 ETF 原生涨跌停价的读取时钟。
- ETF Paper 成交链仍按知识日期（local-165 裁决 2）。

## 设计前的事实（2026-12-10 代码路径调研，只读）

**摄取**

- `stock_status` 只在 21:55 夜链按单日抓一次（`jobs/flows/daily.py:522-557`、`eod.py:568-572`），早上没有状态摄取；02:00 修补只在它有瞬态失败记录时重试它。
- 落 Parquet 库 `market/stock/status/{年}.parquet`，键 `(instrument_id, trade_date)`、KEEP_LAST、行上没有知识时间（`status_writer.py:10-23`、`di/market.py:67-68`）。这个 store 与 stock_bars、stock_adj、etf_bars、index_bars、fx、commodity 共用。给已有分区写入多一列 `knowledge_date` 的帧会抛 `ShapeError`（列数不同不能追加）。
- 证据层每次留存抓取原始帧与一份快照，快照带请求区间（单日）与 `created_at`。
- `st_history` 在同一流程的 level 0、先于 level 1 的 `stock_status`，但没有显式依赖；`stock_status` 的摄取闭包不含 `st_history`。存 SQLite 表 `st_change_history`（`instrument_id, effective_from, is_st, st_type, effective_to, source, observed_at`），不带股票简称，`is_st` 由 `change_reason` 文本推出。

**发布**

- 规范发布从证据层快照重建，不读 Parquet 库（`frozen_history.py:3113-3183`）。
- T 日发布的 `stock_status` 只到 T：冻结请求 `end=T`（`advance_history.py:118-135`），格子是 `date_range(first, end)`（`frozen_history.py:2877-2880`）；只有日历多冻 31 天（`:2277-2284`）。
- 表是 `execution` 语义、键 `(instrument_id, trade_date)`、没有知识时间列（`frozen_history.py:1021-1085`）。读 T+1 抛 `canonical stock_status has no partition for requested window`。
- `time_semantics` 在读路径上不参与（`canonical_data.py:234-243`），只有 `publication` 语义要求表里有 `knowledge_date` 列。
- 每晚一个新版本，范围 `[scope.start, T]`；配方没变的数据集复用上一版的字节；旧版本不可变；同日重跑不重建 T。
- 既有注释：`Daily status/limits are realized execution facts only. Do not invent a publication/receipt timestamp for provider rows that lack one.`（`frozen_history.py:3466-3473`）。

**读取方（14 处）**

- 只有定标（`manual_sizing_context.py:382-415`）需要 T+1 的行和 `knowledge_date`。
- 假定同键恰一行的三处：发布构建（重复即抛 `duplicate stock status rows`，`market_status.py:238-248`，状态与行情的连接是 `validate="1:1"`）、历史证券池（抛 `HISTORY_REVISION_CONFLICT`）、定标（列表逐元素相等）。其余读取方显式去重或只取固定列。
- 读 Parquet 库或证据快照的（摄取后巡检、回执核对、复权对账、活车道、选池事实）不读发布里的这张表。
- 回测与执行用的是 T+1 自己的观测（执行行情帧里的 `is_suspended`、`is_st`，`participation.py:140-173`），不读 `stock_status` 表。
- 发布表多一列 `knowledge_date` 会波及：活车道把行上的日期当成当天 15:00 的 `available_at`、复权对账多一道过滤、`_enrichment` 的左连接多出一列、发布 schema 指纹变化（该数据集不再复用上年文件，整表重写一次）。
- 发布里出现 T+1 行会波及：前向收益服务（`forward_return_service.py:548-594`，会把声明为停牌的行当成已确认停牌）、覆盖审计（请求窗口含 T+1 而行情未到时归因 `status_trading_no_bar`）、年分区上下界延到 T+1。实施时要逐个核对。

**先例**

- 没有「往逐日状态表里为未来日写声明行」的先例。最接近的是发行人公告停牌：独立的本地声明（`issuer_suspensions.json`），冻结时派生成行，按 `knowledge_date`（公告日）与 `observed_at` 读取（`issuer_suspensions.py:14-26, 76-81`），1:1 叠加到供应商状态上，公告优先（`issuer_suspensions.py:189`）。
- 键里带知识日的现成物理形态：`etf_nav`、`stock_limit`、`fund_share`（`(instrument_id, trade_date, knowledge_date)`，`di/market.py:71-72`）。
- 财报的行级版本表已被 ADR 0020 裁决退役。

**夹具**

- `tests/integration/test_published_manual_rules.py:58-66` 给下一交易日造的是单行声明，`knowledge_date` 取信号日，按 `publication` 语义发布，范围 `end=D+1`——与生产的 `execution` 语义、`end=T` 都不同。

**与 ADR 0020 的张力**

- ADR 写「状态类看交易日」「不做多版本，最新覆盖」「不再往里加版本逻辑」；现行全部机制（物理键、发布键、执行行情重复守卫、1:1 合并）都假定同键一行。把知识日加进键、让声明行与观测行并存，14 处读取方里假定唯一的都会受影响，还要给共用的 store 拆键、重写全部历史分区。

**没核实的**

- 正式环境 Prefect 的实际部署与暂停状态；Tushare `suspend_d`、`stock_st` 在 T 日晚上是否返回 T+1 的行（要联网和令牌）；已发布策略的 `required_datasets` 里有没有 `st_history`；12-09 正式发布 `393254af…` 的实际列（12 列来自本票前面的记录，调研复现的是不含别名列的 10 列）。

## B 的设计草案（待维护者定）

目标：T 日晚的发布里，`stock_status` 有 T+1 每只股票的一行「已声明」状态，知识日为 T；T+1 的发布里是观测行。

**推荐的形状：声明行在发布冻结这一步合成，不落库、不改键。**

1. 冻结时 `stock_status` 的格子延到下一交易日（同日历多冻 31 天的做法），T+1 的格子用 T 日观测行派生。
2. 发布表加一个可空的 `knowledge_date` 列：声明行是 T，观测行是空。表的语义仍是 `execution`。定标现有的读法（读 T+1、过滤 `knowledge_date <= 信号日`）原样可用。
3. T+1 的发布由观测行自然替代：T 的发布不可变、留的是声明行，T+1 的发布是观测行。

理由：不动 Parquet 库，不用拆共用 store 的键、不用重写历史分区；与发行人公告停牌的既有做法一致；与 ADR 0020 一致（库里不做多版本，每个发布是带日期的快照）；读 Parquet 库与快照的读取方不受影响。代价：与裁决选项里写的「摄取时写入、键加知识日」不同，那条对数据布局变更的授权用不上。

**声明行的内容，两档。**

- 只沿用：T 日观测行的 `is_st`、`is_suspended` 等原样搬到 T+1。依据是交易所规则——T 日正常交易的非 ST 股票 T+1 不可能变成 ST；T 日停牌的股票沿用停牌是保守的，当晚不给建议。
- 叠加已公告变更：再叠加 `st_history` 里「生效日不晚于 T+1、`observed_at` 不晚于冻结时点」的事件改 `is_st`，并按规则（公告披露日停牌 1 天、复牌之日起生效）把 T 日停牌且 T+1 生效的变更推定为 T+1 复牌。摘帽、戴帽后复牌的股票当晚也能得到建议。代价是冻结要依赖 `st_history` 当晚已摄取（它不在 `stock_status` 的摄取闭包里），以及 `is_st` 由 `change_reason` 文本推出，遇到「撤销叠加」可能误判。

停牌：T+1 新开始的停牌当晚不知道（`suspend_d` 晚上有没有 T+1 的行没核验），声明行按 T 日状态。

**要维护者定的**

1. 落点：**维护者 2026-12-10 14:55 定「落库并给键加知识日」**，没有采纳推荐的「发布冻结时合成」。上面「推荐的形状」与「理由」保留作为当时给出的取舍记录。
2. 内容：**维护者 2026-12-10 定「先沿用」**——声明行就是把 T 日观测行搬到 T+1。「叠加已公告变更」连同它的两个前提另立 [local-171](local-171.md)。
3. 只读验证（晚上调 `suspend_d` 与 `namechange`）：只为第二档服务，随 [local-171](local-171.md) 再议，本期不做。这是 ZCode 的默认安排，维护者没有另行要求。

**与第 1 道门的关系。** 股票定标先被 `RULES_OBSERVED_AT = 2026-11-08` 挡住，B 做完之后在正式环境要等第 1 道推进才看得到效果。

## B 的规格（2026-12-10，待维护者点头后开工）

依据上面两条裁决：落库并给键加知识日；声明行先只沿用 T 日状态。

**目标。** T 日夜链为每只有 T 日状态行的股票写一行下一交易日的声明行，知识日是 T；T+1 的观测行到了之后在库里并存。T 日晚的发布里 T+1 是声明行，T+1 的发布里是观测行。定标现有的读法不变。

**1. 存储**

- `stock_status` 的键从 `(instrument_id, trade_date)` 改成 `(instrument_id, trade_date, knowledge_date)`。观测行 `knowledge_date = trade_date`（状态在交易日当天实现，沿用既有注释「realized execution facts」，不虚构时间）；声明行 `trade_date = T+1`、`knowledge_date = T`。
- 这个 store 的键是存储级的，股票与 ETF 行情、复权因子、ETF 状态、指数、外汇、商品共 8 张表共用，所以要把 `stock_status` 挪到带知识日键的 store，照 `stock_limit`、`etf_nav`、`fund_share` 的现成形态（`di/market.py:72, 237-247`）。分区路径不变；`etf_status` 不动。
- 历史分区一次性重写：每行补 `knowledge_date = trade_date`，重写前后逐分区核对行数相等。体积已量（2026-12-10 只读）：主检出 `data/market/stock/status` 14 个年分区合计约 1.0 MB，2016 年 71 万行、2025 年 132 万行，全市场每个交易日约 2,900–5,500 行，9 列。重写本身很便宜，仍先在临时副本上演练一遍。

**2. 摄取**

- 21:55 夜链里 `stock_status` 的 T 日摄取写入之后，紧接着生成 T+1 的声明行（T+1 取日历里下一个开市日），写入同一个 store，并按证据层的规矩留一份快照。
- 重跑幂等：同键覆盖。回补历史日期不生成声明行。
- 声明这一步失败时，定标会被既有的 fail-closed 检查挡住（`lacks known trade-day risk-warning status`），不会拿到错误的状态。失败归到哪条记录、02:00 修补要不要重试它，实施时按失败分类的既有词汇定。
- 声明行的来源身份要能追溯：这一行是「T 日观测的声明」，不是供应商给的 T+1 状态。

**3. 发布**

- 冻结时 `stock_status` 的格子延到下一交易日（现在只到 T，只有日历多冻 31 天）。
- **发布包里每个 (股票, 交易日) 仍然只出一行：知识日不晚于发布截止日 T 的最新一行。** 交易日不晚于 T 的格子出观测行，T+1 的格子出声明行。库里两行并存，发布包不并列出，假定「每只股票每天恰一行」的读取方就不用逐个改。按知识日选而不是按快照创建时间选，是为了当晚冻结与事后按日期补发（积压日）得到同样的内容。这是 ZCode 的设计取舍，维护者若要发布包也并列两行，请在开工前说。
- 发布表多一列 `knowledge_date`，全部非空；表的语义仍是 `execution`。

**4. 读取方**

- 定标：读法不变。第 2 道门（没有知识日列）随这一列消失。
- 假定唯一的读取方（发布构建、历史证券池、定标）：因发布包一格一行，不用改。
- 读 Parquet 库或证据快照的几处要逐个核对并各补一条用例：覆盖审计（窗口含 T+1 而行情未到时，声明行不能被算成 `status_trading_no_bar`）、回执核对与选池事实（T 夜创建的声明快照不能被当成 T+1 的观测回执）、摄取后巡检、活车道（行上的 `knowledge_date` 会不会把可知时刻提前到 15:00）、复权对账多出的那道过滤。
- 回测与执行读执行行情帧，不读这张表，不变。

**5. 与 ADR 0020 的衔接**

- 读取规则不变：按 (股票, 交易日) 取业务时间不晚于截止的最新一条。声明行的业务时间是声明日，观测行是交易日，两者是两条记录而不是同一记录的两个版本，不违背「不做多版本，最新覆盖」。
- ADR 0020 加一段说明，`docs/data/pit-time-semantics.md:185` 与 `frozen_history.py:3466-3473` 的注释随实现分支一起改。

**6. 夹具**

- `tests/integration/test_published_manual_rules.py` 的手工声明行改成由真实的声明步骤生成，发布语义改成正式的 `execution`，范围改成 `end=T`，消掉「夹具与正式表结构不一致」这个坑。其余给所有表补 `knowledge_date` 的夹具逐个对齐。

**验收（什么证据算过）**

1. 存储：迁移后每个历史分区每行 `knowledge_date == trade_date`，三元键下无重复，行数与迁移前逐分区相等。
2. 摄取：隔离状态根下跑一次，T 日观测行与 T+1 声明行每只股票各一行，声明行除 `trade_date`、`knowledge_date` 外与 T 日观测行相同；重跑幂等；周五晚的 T+1 是下周一。
3. 发布：T 日发布里 T+1 只有声明行，T+1 日发布里 T+1 只有观测行；事后补发 T 日时 T+1 仍是声明行；两个发布都不可变；每 (股票, 交易日) 恰一行。
4. 定标：带 `intended_trade_date` 的股票定标不再抛 `ColumnNotFoundError`；缺声明行时仍报 `lacks known trade-day risk-warning status`。
5. 读取方：第 4 节列的每一处各有一条用例。
6. PIT：过一遍 `ditto-pit-safety`——声明行在 T 日夜链写完之前不可见，T+1 观测行到达前读 T+1 只得声明行。
7. 三轴评审与全量阶梯。

**上线（合并之后，届时另行授权）**

- 正式库跑一次迁移，夜链重发股票范围（发布布局多了一列）。在那之前旧发布版本照常可读。
- 第 1 道门推进之后，正式环境才看得到股票晚间建议。

**不在本期**

- 叠加已公告变更、停牌覆盖：[local-171](local-171.md)。
- 回测侧（回测乙、活体信号④）不动。

**实施时先核对、现在没核的**

- 发布时多个快照争同一格的现行规则（同类内观察更新者胜）按什么排序。要保证补发 T 日时 T+1 仍是声明行，即按知识日不晚于 T 选，而不是按快照创建时间选。
- 声明快照的请求区间与来源标识怎么登记才过得了发布的来源校验。
