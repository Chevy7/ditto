# 2026-12-02 增量数据的发布时间与日用影响

本文使用北京时间。**当晚跑过任务、上游已经返回数据、Ditto 已验证可用**是三个独立事实。以 12 月 2 日为例，境内 ETF 净值和境外 ETF 净值可分别对应前一个和前两个交易日。22:59 查询当天 ETF 份额仍为空，两融尚处于次晨披露前，基金持仓也没有查到当天公告。三者都不足以推翻已验证的价格回测结果。需要看资金画像、ETF 申赎变化或基金重仓的使用者，则要看到各自的最新业务日、覆盖范围和实际可见时间。

来自正式工作台的原始回执随数据根保存在本机。绝对路径用来在该机器复查，仓库保存本文中的测量口径、实测结果和公开来源。

| 当晚关心的问题 | 日用判断 | 建议 |
| --- | --- | --- |
| 12 月 2 日为什么只见前一日或更早的 ETF 净值？ | 510300 对应 12/1，513100（QDII）对应 11/30，两者符合各自常见披露窗口。 | 工作台写清估值日。场内成交按行情，净值信号按当时可见的披露版。 |
| 两融何时能看上一日全市场？ | 通常在次晨，沪深京可能分批到达。缺任一适用市场会改变资金画像。 | 沿用下一开市日 09:50 首抓和 21:55 兜底。五个真实开市日分别核首抓回执、市场覆盖与晚补。 |
| ETF 份额能否靠另一个接口提前拿到？ | 同一代理的两个端点在 12 月 2 日晚均为空。前两日固定池数值一致。 | 沿用近五交易日修补。仅在有明确晨间份额策略、且现有可用时点影响决策时，再试晨间定点取数。 |
| 当日基金持仓零行是否要整夜重取？ | 公募持仓随定期报告披露，普通交易日没有新公告很常见。 | 普通增量记下该公告日查询结果。单基金研究按原报告核对，全市场排名才要求公告批次、应披露名册与分页覆盖。 |

## ETF 净值 · 先问哪个估值日应当可见

12 月 2 日晚只能看到 12 月 1 日的境内 ETF 净值，符合通常的披露安排。境内开放式基金开始办理申赎后，管理人最迟在每个开放日的次日披露该开放日的正式净值。具体基金可能提前发出。中基协 2026 年净值公告模板分列估值日与公告送出日，并说明 QDII 一般在开放日后两个工作日内、FOF 一般在两至三个工作日内披露。普通基金的“次日”可能是周六，Tushare 自身给出了周五估值、周六公告的样例。产品的开放日、合同、所投市场休市和暂停估值公告决定具体日期。封闭期及货币基金另有安排。[证监会管理办法第十四条](https://www.csrc.gov.cn/csrc/c106256/c1653985/content.shtml) · [中基协《净值公告》模板第 2 页](https://www.amac.org.cn/xwfb/xhyw/202603/P020260326556375952216.pdf#page=2)

深交所 2026 年 9 月版《基金公司数据接口规范》举了交易当天实际见到什么的例子。多数基金揭示前一日净值，部分境外基金可以更早，以美股为例可对应前两个交易日。文件在前一日收盘后至当日 06:00 前报送交易所，通过检查后才由交易系统揭示。06:00 是该渠道的报送时限。Tushare `fund_nav` 的 20:30 是供应商的更新时点，两者都未承诺在该分钟可从代理取得每只基金当日估值。[深交所现行接口规范 §3.1](https://www.szse.cn/www/marketServices/technicalservice/interface/P020260918540945321375.pdf#page=6) · [Tushare 基金净值](https://tushare.pro/document/2?doc_id=119)

| 12/2 21:58:54 正式快照中的标的 | 最近估值日 | 来源公告日字段 | 单位净值（元） | 使用判断 |
| --- | --- | --- | ---: | --- |
| 华泰柏瑞沪深 300 ETF（510300.SH，正式池内） | 12/1 | 12/1 | 4.1591 | 可以展示最新披露值，并标“估值日 12/1”。12/2 估值在此次快照为零行。 |
| 国泰纳斯达克 100 ETF（513100.SH，QDII，池外对照） | 11/30 | 12/1 | 1.8078 | 按自身开放日和境外市场看。上一笔是 11/27 估值、11/30 公告，跨周末。 |

这两个值在 11/29 以来本机留存的来源快照中，最早均见于 12/2 21:58:54。比如 510300 的 12/1 值，即使公告字段也是 12/1，仍不能推出 Ditto 在 12/1 收盘决策时已收到它。整批来源材料有 8,534 行，163 行公告日晚于估值日，8,371 行日期相同。本次目录记 8,531 行，分母为系统登记的写入行数。当前冻结 ETF 池的 13 只均属境内，版本的输入清单也未列正式净值。普通价格回测、场内订单和账户持仓市值继续用交易行情。[本机来源快照](/Users/chevy/Desktop/code/ditto/data/provider_payloads/tushare/etf_nav/7aeafa134249cece2a976d93307eaec9.parquet) · [冻结版输入清单](/Users/chevy/Desktop/code/ditto/data/canonical/versions/3bd924923a211b3360f6991548886febcecc06da024b4f20a09163581f8eaaeb.json) · [境内基金招募说明书](https://www.sse.com.cn/disclosure/fund/announcement/c/new/2026-08-13/510300_20260813_FPSL.pdf#page=70) · [国泰基金招募说明书](https://www.guangyuandaxin.com/fund-notice-info.aspx?nid=762797)

23:15 用正式代理再次只读点查，两只基金分别按代码查询 11/30 至 12/2 并读到末页，最新日期和数值与上表一致。另按 `nav_date=20261202, limit=2` 查询公募端点，已返回两个 `.OF` 代码，均标 12/2 估值和公告，且还有后页。加 `market=E` 的首页也返回这两只。上述请求均为 HTTP 200、业务码 0。上游确有部分公募当日值，特定 ETF 是否已到仍需核证券身份和估值日。正式适配器按 ETF 名录过滤，整站公募行数不作 ETF 应到分母。[取数与名录过滤](../../packages/data/src/ditto_data/sources/tushare/adapters/etf.py#L642)

**业界用法。** 米筐的 `fund.get_nav` 提供按净值日期查询的时间序列，公开字段没有基金净值公告时分。BigQuant 的净值表分别提供公告日和净值日。QDII Lens 在缺少公布时分时标记本站首次获取时间，并区分历史回补、盘中参考净值（IOPV）折溢价和事后同估值日净值折溢价。对比成交价与较早的正式净值时应把两个日期写出来，尤其是美股 ETF。盘中要研究溢价，可以使用真实可得、时点和口径相匹配的 IOPV 与行情。事后评价跟踪效果，可以在净值公布后对齐同一估值日。深交所的投资者教育示例也用同刻场内成交价和 IOPV 估算盘中溢价。[米筐基金接口](https://www.ricequant.com/doc/rqdata/python/fund-mod) · [BigQuant 净值字段](https://bigquant.com/data/datasources/cn_fund_net_value_te) · [QDII Lens 方法](https://qdiilens.com/methodology) · [深交所场内基金交易指南](https://www.szse.cn/www/investor/warning/t20210104_584079.html)

社区也反馈过同一接口的字段到数有差异。场外基金用户在同一条记录中已读到单位净值，但近期的基金资产净值字段缺失。它提示按策略真正需要的字段验收。不能据这个历史案例推断当晚 ETF 单位净值有缺陷。[Tushare 工单 #1413](https://github.com/waditu/tushare/issues/1413)

**Ditto 的改进。** 入库已用 `trade_date` 存估值日、`knowledge_date` 存来源公告日，并回看七个自然日加当天。现有图表 API 明确按估值日取库内最新披露版本，每个点只返回日期和值，图例写“净值”。最省事的改进是将图例和末值写成“已披露单位净值 · 估值日 12/1”，有证据时另示公告日或本机首次观察时间。若产品真的增加以净值发信号的策略，再通过既有历史快照按决策截止选数。公告只有日期时，同日盘中使用需另有当时已公开且可取得的证据。供应商已可查到而本机过了策略截止仍未收到，才值得为该策略查采集链或增加采样。[日期映射](../../packages/data/src/ditto_data/sources/tushare/processors/mappings/common.py#L77) · [滚动采集](../../packages/data/src/ditto_data/sources/tushare/adapters/etf.py#L580) · [图表 API](../../apps/backend/src/ditto_apps/api/routes/market.py#L407) · [图例](../../apps/web/src/features/instruments/components/instrument-chart-view.tsx#L220)

## 两融明细 · 次晨抓上一交易日，按市场判断齐套

交易所的会员报送、交易所向市场公布、代理三市齐套各有时点。按沪深京交易所业务指南，会员在当日 22:00 前报送，交易所在下一交易日开市前公布前日信息。上游公开后，供应商仍需汇集分市场明细。[上交所业务指南](https://www.sse.com.cn/lawandrules/guide2025/stock/jyglywznylc/zn/c/c_20230404_10797853.shtml) · [深交所会员指南](https://docs.static.szse.cn/www/lawrules/service/member/W020230901534859402978.pdf#page=17) · [北交所业务指南](https://www.bse.cn/jygl_list/200013680.html)

Tushare 的 `margin_detail` 专页将 08:30 左右描述为交易所更新上一日数据的时点，并特别列出深交所和北交所周五数据在下周一上午更新。米筐的沪深两融接口采用 T+1 约 09:00，并提醒盘前策略可能读不到上一日数据。社区工单记录过按交易日一次返回 855 行深市数据、沪市缺失。一个成功应答或数百行结果，只能证明其中一部分已可读。[Tushare 明细](https://tushare.pro/wctapi/documents/59.md) · [米筐策略用数说明](https://www.ricequant.com/doc/rqalpha-plus/api/data-api#get-securities-margin-融资融券信息) · [Tushare 社区 #1431](https://github.com/waditu/tushare/issues/1431)

Ditto 过去保留的 **45 次盘前探测均未齐，13 份 09:15 终态均未就绪**。11 月 30 日复核上一交易日，09:04:20 深交所网站已有 2,119 行，09:15 前代理只有 2,019 行沪市数据。代理在 09:44:38 首次被观察到沪深京合计 4,492 行，09:47:54 正式补齐。新排程于 12 月 1 日 09:50:11 为 11 月 30 日留下 4,492 行齐套回执。12 月 2 日 22:58:58 再查 **12 月 2 日业务日**，代理成功应答、零行，按已公布节奏应看下一开市日。这些观测给出本机已知的可用时点，无法据此推算各市场精确首发分钟。[逐时观察](2026-11-30-ditto-data-operations-sources.md) · [local-112 正式回执](../evidence/734-local-handoff/local-tickets/local-112.md#2026-12-01-首个正式自然样本)

12/2 上午 09:50 这班处理的是 **12/1 业务日**。旧逻辑在 09:49:59.844780 读取时钟，提前约 155 毫秒，判断尚未到期即退出，没有写首抓回执。`bfb693103` 已改为等到计划边界再判断。12/2 16:12 实际追回沪深京 4,492 行，21:55 发现已齐并跳过重复抓取。原首抓仍然缺回执。12/3 09:50 才是这次修正后的下一次自然验证，目标业务日为 12/2。[修正位置](../../apps/backend/src/ditto_apps/jobs/flows/repair.py#L919) · [边界回归用例](../../apps/backend/tests/unit/jobs/flows/test_repair_unit.py#L60) · [正式夜间回执](/Users/chevy/Desktop/code/ditto/data/operations/published-refresh/margin-scheduled/2026-12-02/evening.json)

**处理建议。** 保留现行 09:50 首抓与 21:55 兜底，沪、深、京覆盖分别核实。计划到期没有首抓回执，应检查 worker 的领取、执行身份和回执落盘。已有回执但上游仅到部分市场，应按源端待补处理。恢复时记录真实时间，旧盘前信号继续只读当时可见数据。普通价格策略沿已验证版本运行，明确依赖全市场两融的信号等本日齐套。[两融排程与运行恢复](../operations/personal-workstation-operations.md#收盘独立值守与两融排程切换)

## ETF 份额 · 次晨可能修订，两个同源端点未显示时效差

现用 Tushare `fund_share` 返回沪深 ETF 的份额，单位万份，接口页没有给固定时刻。候选 `etf_share_size` 返回总份额（万份）、总规模（万元）等，接口页说明分批入库，交易所约次日 08:30 更新上一交易日，海外 ETF 还会晚。Tushare 维护者公开的接口索引仍列候选端点 19:00 建议拉取，两处时点用途和口径不同。深交所基金规模查询的表尾明确说明，T 日晚间值是参考数，以 T+1 早间更新的 T 日值为准。[现用接口](https://tushare.pro/wctapi/documents/207.md) · [候选接口](https://tushare.pro/wctapi/documents/408.md) · [维护者接口索引](https://github.com/waditu/tushare-data/blob/master/tushare/references/%E6%95%B0%E6%8D%AE%E6%8E%A5%E5%8F%A3.md) · [深交所基金规模数据及表尾说明](https://www.szse.cn/api/report/ShowReport/data?SHOWTYPE=JSON&CATALOGID=scsj_fund_jjgm&TABKEY=tab1)

上交所基金网站标注的 23:00 更新对象是基金市场总规模。这个时间无法用来验收单只沪市 ETF 的份额。[上交所基金市场总览](https://etf.sse.com.cn/)

12 月 2 日约 22:59，通过正式配置的同一代理按 `trade_date` 查询两个端点。下表的总行数指各接口的按日返回。数值对比仅覆盖当时正式 ETF 池（版本前缀 `3bd92492`）的 13 只。比较字段为 `fd_share` 和 `total_share`。

| 业务日 | fund_share 返回 / etf_share_size 返回 | 池内同日同证券份额 |
| --- | ---: | --- |
| 11 月 30 日 | 1,743 / 1,743，各有沪 962、深 781 | 13/13 完全相同 |
| 12 月 1 日 | 1,744 / 1,744，各有沪 963、深 781 | 13/13 完全相同 |
| 12 月 2 日 | 0 / 0，两边均成功应答，均无下一页 | 两端均未观察到当日份额 |

正式夜链对 12 月 2 日记下 0/1,738。同一份额的**第一笔原始数据**和**首份整日完成凭据**也可能相隔数小时。以 11 月 23 日为例，24 日 17:41 已有非空来源快照，25 日 02:05 才有首份完整凭据。11 月 30 日的首份完整凭据出现在 12 月 2 日 02:01，12 月 1 日的首份则在 2 日 16:12 的人工处理后出现。不能用这些完成时间倒推交易所首发，也不能用今天看到的修订值重算昨天曾可见的信号。[Ditto 份额覆盖与补采记录](../evidence/734-local-handoff/local-tickets/local-101.md)

社区用户曾报告 159880.SZ 与 iFinD 相同数值差一天，510800.SH 样本日期则一致。集思录统一使用盘前场内份额，因此与上交所盘后序列可差一个工作日。深交所不同页面还区分盘前展示和上一日盘后历史。这解释了为什么应先对齐业务日与盘前、盘后口径，再判断数据质量。另一公开资金流项目按晚间初查、次晨复查两次更新，适用的是其资金流用途。[Tushare 社区 #1819](https://github.com/waditu/tushare/issues/1819) · [集思录口径](https://www.jisilu.cn/data/etf/) · [ETF Tracker 实现](https://github.com/brfg/etf-tracker)

**处理建议。** 普通 ETF 价格回测继续使用行情、复权及其实际要求的事件与交易规则。主动申赎、份额变化或规模策略按已见份额日计算，缺失时提示末次可用日。保留已有近五交易日修补和原版本。两个端点的历史值一致且当晚同空，现有样本不足以支持买新权限或常态双抓。若晨间策略确实受阻，可先用现有代理在实际决策前只查固定池，记录能否比现路径更早取得可用份额。份额数量、资产规模和份额折算事件分别核实。[ETF 份额折算与持仓处理 ADR](../adr/0016-etf-conversion-source-conflict-adjudication.md)

## 公募基金持仓 · 按公告增量，以披露范围决定分母

Tushare `fund_portfolio` 标明季度更新，`ann_date` 是公告日，`period` 是报告期，调用还可指定基金。官方没有承诺每日某一小时到数。公募季报通常在季度结束后 15 个工作日内披露，中报在上半年结束后两个月内，年报在全年结束后三个月内。2026 年 5 月起施行的中基协 XBRL 模板区分季报和年报／中报。一般股票投资明细中，季报披露前十名，年报／中报披露全部。报告期末持有什么、何时披露、Ditto 哪次决策可以使用，要按各自证据记录。[Tushare 持仓接口](https://tushare.pro/wctapi/documents/121.md) · [证监会披露管理办法](https://www.csrc.gov.cn/csrc/c106256/c1653985/1653985/files/166-8%E3%80%8A%E5%85%AC%E5%BC%80%E5%8B%9F%E9%9B%86%E8%AF%81%E5%88%B8%E6%8A%95%E8%B5%84%E5%9F%BA%E9%87%91%E4%BF%A1%E6%81%AF%E6%8A%AB%E9%9C%B2%E7%AE%A1%E7%90%86%E5%8A%9E%E6%B3%95%E3%80%8B.pdf#page=7) · [中基协报表模板与生效日](https://www.amac.org.cn/xwfb/xhyw/202603/t20260313_27472.html)

2026 年生效的定期报告准则与对应模板可直接核对披露范围。普通季报中股票明细表列前十名，中报与年报列期末全部股票，空缺项要先看报告种类。[证监会定期报告准则](https://www.csrc.gov.cn/csrc/c101954/c7619929/content.shtml) · [季报股票明细模板](https://www.amac.org.cn/xwfb/xhyw/202603/P020260326556375698247.pdf#page=12) · [中报与年报股票明细模板](https://www.amac.org.cn/xwfb/xhyw/202603/P020260326556375986137.pdf#page=99)

12 月 2 日约 22:58，用现有代理按公告日查 12 月 2 日、11 月 27 日，两次均为空。用已知公告日 2022-03-30 做阳性对照可取到明细。此前逐只持仓对账的 `000001.OF` 在同一公告日披露 2021-12-31 年报，代理与管理人报告第 8.3 节均有 142 只，证券、股数与市值逐只一致，股票市值合计 2,498,470,826.56 元。社区 #1544 反映仅汇总场外基金时，记录数量及比例与同花顺出现差别。该工单没有判定差异根因。Ditto 的单基金正例支持这只基金的历史研究，全市场应披露名册及各基金末页仍须另验。[管理人报告第 8.3 节](https://pdf.dfcfw.com/pdf/H2_AN202203301555988912_1.pdf#page=52) · [单基金对账与历史市场分页边界](2026-12-02-ditto-five-open-decisions.md#5-2022-03-30-的公募基金持仓) · [Tushare 社区 #1544](https://github.com/waditu/tushare/issues/1544)

**处理建议。** 沿用 `T2_REPAIR` 按需批次。普通交易日空应答保留为“该次查询未见新公告”。已知应披露的基金或公告日确有缺页时，留作持仓用途的待补。全市场覆盖只在基金重仓排名、市场持仓占比等真实消费需要时核名册和分页。只研究某只基金时按该基金原报告核对即可。持仓缺口不应影响行情、动量回测及其他合格发布。盘中研究若只有公告日期、缺少可证明的时分，要等到能证实资料已公开的截止才纳入。[任务配置](../../packages/application/src/ditto_application/config/queries.py) · [持仓读侧覆盖检查](../../packages/application/src/ditto_application/queries/fundamental.py)

## 48 项数据的可用时点与用途

基线为 2026-12-02 正式 API 的收盘回执和按业务日选择的来源目录。运行清单中 47/48 个来源与数据集的任务组合成功，未成功的是 ETF 份额。另一份目录有 48 个数据集，44 项新鲜、1 项迟到、2 项缺记录、1 项登记但不适用。表中时间为北京时间，是目录给选中来源的 `freshness_at`，行数为其 `row_count`。其中部分数据采用完成／写入时间和写入行数，其余可采用来源观察时间及快照行数。这是本机处理该批材料的证据，不用来推算上游首发时刻。一个快照可以含多证券、多交易日或多个报告期。无时间的项标为“—”，零行另列。目录对 ETF 净值标记为新鲜，只说明该来源观察满足配置的时效，逐只应有的估值日要另看。FRED 和 Tushare 在两个数据集上均有观察，表中显示目录选中的来源，不能将来源行数相加作覆盖率。[当日目录](http://127.0.0.1:18059/api/v1/ingestion/catalog/source-health/summary?trade_dates=2026-12-02) · [当日收盘回执](http://127.0.0.1:18059/api/v1/ingestion/close-readiness?trade_date=2026-12-02&view=receipt)

正式发布版另有自己的时间。A 股 22:10:28、ETF 22:11:09 发布，22:45 首份截止回执均合格，股票收盘必需项为 5/5。回看近五个业务日的原 22:45 回执，11/26、11/27 当时仍未就绪，11/30、12/01、12/02 均按时。这是跨版本运行史，不能据此签署同一候选的连续五日。普通研究按所选冻结版执行，严格历史研究还要满足所研究证券、当时的决策截止与来源版本。[双范围发布原件](/Users/chevy/Desktop/code/ditto/data/operations/close-session/2026-12-02.json) · [22:45 截止原件](/Users/chevy/Desktop/code/ditto/data/operations/close-session/deadlines/2026-12-02/2026-12-02-2245.json)

### 交易日历、证券身份与规则

| 数据集 | 源端更新口径（默认北京时间） | 12/2 目录时间 · 状态 · 行数 | 用途、影响与处理 | 依据 |
| --- | --- | --- | --- | --- |
| `calendar` | 按交易所日历和休市公告更新，接口未列固定小时。 | 21:55:11 · 新鲜 · 365 | 本批为上交所 2026 年的 365 个自然日，含休市。跨市场、北向和海外按适用日历。新年先核公告。 | [接口 26](https://tushare.pro/wctapi/documents/26.md) |
| `stock_basic` | 名录随上市、退市等状态变化。按状态读取，接口未列齐套钟点。 | 21:55:15 · 新鲜 · 5,925 | 建池和证券映射。新股漏名册要点名，已上市信息以当时可见来源为准。 | [接口 25](https://tushare.pro/wctapi/documents/25.md) |
| `etf_basic` | 交易所 ETF 基本信息与终止上市名录按变动，未见逐证券齐套钟点。 | 21:55:15 · 新鲜 · 1,873 | ETF 新上市或摘牌先核身份，再判断报价是否应有。 | [接口 385](https://tushare.pro/wctapi/documents/385.md)、[接口 19](https://tushare.pro/wctapi/documents/19.md) |
| `index_basic` | 接口标每日约 18:00 更新。 | 21:55:27 · 新鲜 · 20,950 | 按所用指数查身份，缺少无关指数不影响股票研究。 | [接口 94](https://tushare.pro/wctapi/documents/94.md) |
| `etf_reference` | 本机配置来源。规则、停复牌或份额事件按有效日与确认来源更新。 | 21:55:17 · 新鲜 · 179 | 影响 ETF 模拟交易或账户权益时严格。年历和规则有效期按 local-123 分别处理。 | [规则证据](../evidence/etf-rules-758.md) |
| `namechange` | 名称变更随公告，公告日和起止日分别核证，未列固定小时。 | 21:55:53 · 新鲜 · 37 | 曾用名辅助身份研究。回扫 45 天可有重复观察，保留历史版本。 | [接口 100](https://tushare.pro/wctapi/documents/100.md) |
| `st_history` | 从名称历史与生效区间构造，沿公告更新。 | 21:55:50 · 新鲜 · 17 | 历史风险标记须核当时可知状态。09:20 的当日 ST 列表是另一个入口。 | [接口 100](https://tushare.pro/wctapi/documents/100.md)、[接口 397](https://tushare.pro/wctapi/documents/397.md) |
| `industry_classification` | 行业标准按版本发布，接口提供分类树，未列日内钟点。 | 21:56:06 · 新鲜 · 31 | 固定所用分类版本。今晚取的是申万 2021 一级 31 类。 | [接口 181](https://tushare.pro/wctapi/documents/181.md) |
| `industry_mapping` | 成分按纳入、剔除和版本变更，未列日内钟点。 | 22:02:52 · 新鲜 · 7,931 | 行业聚合可用最新已知版本，历史选股须核成员资格和可知日。 | [接口 335](https://tushare.pro/wctapi/documents/335.md) |
| `futures_basic` | 合约随挂牌、到期和合约信息变化。 | 21:56:30 · 新鲜 · 11,459 | 按具体交易所、合约和有效日映射，主力连续序列另验。 | [接口 135](https://tushare.pro/wctapi/documents/135.md) |

### 日线、交易资格、复权与估值

| 数据集 | 源端更新口径（默认北京时间） | 12/2 目录时间 · 状态 · 行数 | 用途、影响与处理 | 依据 |
| --- | --- | --- | --- | --- |
| `stock_daily` | 交易日 15:00–16:00 入库，官方总表给 15:00–17:00。停牌可无成交行。 | 21:56:05 · 新鲜 · 5,575 | 普通股票回测和收盘发布核心。核真实行情与持仓锚，停牌估值不得产生成交。 | [接口 27](https://tushare.pro/wctapi/documents/27.md)、[官方总表](https://tushare.pro/document/1?doc_id=108) |
| `stock_limit` | 当日涨跌停价格约 09:00。 | 21:56:03 · 新鲜 · 5,659 | 模拟交易和次日数量建议按当时规则验。夜间采得不证明当日盘前已采得。 | [接口 183](https://tushare.pro/wctapi/documents/183.md) |
| `stock_status` | 组合数据。ST 列表约 09:20，停复牌依公告，还涉及基础资料及行情。 | 22:00:34 · 新鲜 · 5,584 | 核心执行资格。只有所需子项均可见时才可用于当时交易。 | [接口 397](https://tushare.pro/wctapi/documents/397.md)、[接口 214](https://tushare.pro/wctapi/documents/214.md)、[接口 262](https://tushare.pro/wctapi/documents/262.md) |
| `adj_factor` | Tushare 标注当日盘前 09:15–09:20 入库。 | 22:00:30 · 新鲜 · 5,587 | 冻结版本用于价格研究。有效首值、缺映射、真实权益冲突分别核证。 | [接口 28](https://tushare.pro/wctapi/documents/28.md) |
| `etf_daily` | 交易日收盘后。接口页未列统一完成钟点。 | 21:56:09 · 新鲜 · 1,738 | ETF 价格与成交的核心输入，有报价的证券是今晚份额覆盖分母。 | [接口 127](https://tushare.pro/wctapi/documents/127.md) |
| `fund_adj` | ETF 复权因子按日更新，总表列约 17:00。 | 22:00:29 · 新鲜 · 1,742 | ETF 收益和复权历史按对应版本。份额折算还需数量与公告。 | [接口 199](https://tushare.pro/wctapi/documents/199.md)、[官方总表](https://tushare.pro/document/1?doc_id=108) |
| `index_daily` | 接口一般每日约 18:00，个别指数可迟至次日下午。总表给通用 15:00–17:00。 | 21:57:30 · 新鲜 · 177 | 核所选基准的代码、日期和完整序列。报告对照或策略实际使用的处理不同。 | [接口 95](https://tushare.pro/wctapi/documents/95.md)、[官方总表](https://tushare.pro/document/1?doc_id=108) |
| `valuation_metrics` | 每日指标 15:00–17:00。 | 22:00:33 · 新鲜 · 5,652 | 估值筛选和因子按当时可见日使用，缺值不得默补。 | [接口 32](https://tushare.pro/wctapi/documents/32.md) |
| `index_valuation` | 主要指数每日盘后指标，具体小时依所选指数，官方列明支持范围。 | 21:56:06 · 新鲜 · 15 | 估值展示、择时按选用代码核对。当晚 15 行不外推全部指数。 | [接口 128](https://tushare.pro/wctapi/documents/128.md)、[官方总表](https://tushare.pro/document/1?doc_id=108) |
| `etf_nav` | 基金净值接口约 20:30 更新，可滚动返回较早估值日。境内开放式、QDII 等披露安排按品种和合同。 | 21:58:54 · 新鲜 · 8,531 | 净值类判断按估值日、公告日、实际可见时点。今晚返回的最晚估值日为 12/1。 | [接口 119](https://tushare.pro/wctapi/documents/119.md)、[基金净值填报说明](https://www.amac.org.cn/xwfb/xhyw/202603/P020260326556375952216.pdf#page=2) |
| `futures_daily` | 各交易所每交易日盘后，未给统一小时，结算随交易所。 | 21:55:51 · 新鲜 · 1,088 | 按交易所交易日归夜盘，区分 close 与 settle，仅相应期货研究依赖。 | [接口 138](https://tushare.pro/wctapi/documents/138.md)、[上期所交易时段](https://www.shfe.com.cn/services/calenderandholidays/tradinghours/) |

### 资金、市场行为与披露制度

| 数据集 | 源端更新口径（默认北京时间） | 12/2 目录时间 · 状态 · 行数 | 用途、影响与处理 | 依据 |
| --- | --- | --- | --- | --- |
| `moneyflow` | 官方总表为交易日约 19:00。 | 21:56:03 · 新鲜 · 5,582 | 资金画像只展示有实际口径和覆盖的市场，个股资金信号单独验。 | [接口 170](https://tushare.pro/wctapi/documents/170.md)、[官方总表](https://tushare.pro/document/1?doc_id=108) |
| `cyq_perf` | 盘后约 18:00–19:00，属筹码分布估算。 | 21:56:05 · 新鲜 · 5,575 | 只在筹码研究使用，和真实登记持仓分别解释。 | [接口 293](https://tushare.pro/wctapi/documents/293.md) |
| `limit_list` | 涨跌停与炸板是收盘后事件，所用 limit_list_d 未列精确小时，口径排除 ST。 | 21:56:00 · 新鲜 · 114 | 热度与复盘核交易日，防非交易日返回前日记录。 | [接口 298](https://tushare.pro/wctapi/documents/298.md) |
| `top_list` | 龙虎榜日记录，官方总表约 20:00。 | 21:56:03 · 新鲜 · 87 | 只覆盖上榜证券。按实际交易日和榜单原因区分，一股可上多榜。 | [接口 106](https://tushare.pro/wctapi/documents/106.md)、[官方总表](https://tushare.pro/document/1?doc_id=108) |
| `top_inst` | 龙虎榜机构席位，官方总表约 20:00。 | 22:00:28 · 新鲜 · 781 | 只反映公开席位信息，按榜单事件核覆盖，普通换手研究不依赖。 | [接口 107](https://tushare.pro/wctapi/documents/107.md)、[官方总表](https://tushare.pro/document/1?doc_id=108) |
| `hsgt_top10` | 当日约 18:00–20:00 陆续更新。2024 年 8 月调整北向披露内容。 | 21:56:07 · 新鲜 · 20 | 当晚两市场 20 行均有成交总额，买入、卖出、净额均空。能看活跃度，不推净买入。 | [接口 48](https://tushare.pro/wctapi/documents/48.md)、[沪股通披露调整](https://www.sse.com.cn/lawandrules/sselawsrules2025/global/hkexsc/c/c_20250613_10781806.shtml) |
| `hk_hold` | 北向新制度按季度第 5 个对应互联互通交易日披露上季末逐证券持有量。总表的次日 08:00 不适用于当前北向日持仓。 | 21:55:49 · 新鲜 · 0 | 普通日合法空，无依据不生成连续日频持股或北向净流。现管线只接沪深北向。 | [上交所](https://www.sse.com.cn/lawandrules/sselawsrules2025/global/hkexsc/c/c_20250613_10781806.shtml)、[深交所](https://www.szse.cn/www/szhk/hkbussiness/news/t20240726_608353.html) |
| `pledge_ratio` | 服务总表约每日 21:00 刷新，质押统计有自己的截止日。 | 21:56:09 · 新鲜 · 2,267 | 风险画像标明统计期。今晚 2,267 行的统计日期均为 11/27。 | [接口 110](https://tushare.pro/wctapi/documents/110.md)、[官方总表](https://tushare.pro/document/1?doc_id=108) |
| `fund_share` | 现用接口未列齐套钟点。ETF 专题端点另有次日约 08:30、分批说明。 | — · 迟到 · — | 份额筛选、规模和净流估算等可待补。今晚有报价 ETF 的份额覆盖为 0/1,738。 | [接口 207](https://tushare.pro/wctapi/documents/207.md)、[接口 408](https://tushare.pro/wctapi/documents/408.md) |
| `margin_trading` | 明细为下一交易日早间。接口页约 08:30、总表约 09:00，分市场到达。 | — · 缺记录 · — | 按沪深京回执限定资金画像或融资因子。09:50 与 21:55/次晨补采保留实际时点。 | [接口 59](https://tushare.pro/wctapi/documents/59.md)、[官方总表](https://tushare.pro/document/1?doc_id=108) |

### 上市公司、基金定期披露与账户事件

| 数据集 | 源端更新口径（默认北京时间） | 12/2 目录时间 · 状态 · 行数 | 用途、影响与处理 | 依据 |
| --- | --- | --- | --- | --- |
| `fina_indicator` | 财报披露后更新，现行日摄取使用近期报告期的 VIP 口径。 | 22:00:19 · 新鲜 · 49,500 | 财务因子按报告期、公告、版本选数，取回行数含历史期间。 | [接口 79](https://tushare.pro/wctapi/documents/79.md) |
| `balance_sheet` | 随上市公司财报披露，接口区分公告日、实际公告日和报告类型。 | 21:57:59 · 新鲜 · 49,403 | 财务资格按报告类型及可见截止。回扫八个报告期，保留修订。 | [接口 36](https://tushare.pro/wctapi/documents/36.md) |
| `income_statement` | 随财报披露，无逐公司固定小时。 | 21:57:45 · 新鲜 · 50,054 | 盈利研究按已公开收入利润选版，同报告期可能有后续版本。 | [接口 33](https://tushare.pro/wctapi/documents/33.md) |
| `cash_flow` | 随财报披露，无逐公司固定小时。 | 21:57:44 · 新鲜 · 49,615 | 现金流、估值因子只读截止内可见版本，保留修订链。 | [接口 44](https://tushare.pro/wctapi/documents/44.md) |
| `earnings_forecast` | 业绩预告接口标注每日 20:00–21:00 更新，只有适用公告才有数据。 | 21:55:49 · 新鲜 · 0 | 预告用于预期研究，不能代替正式财报，未发生可为零行。 | [接口 45](https://tushare.pro/wctapi/documents/45.md) |
| `earnings_express` | 业绩快报按公告更新，官方总表称实时，未给统一钟点。 | 21:55:59 · 新鲜 · 0 | 快报与定期报告分别使用，按实际公告范围认定合法空。 | [接口 46](https://tushare.pro/wctapi/documents/46.md)、[官方总表](https://tushare.pro/document/1?doc_id=108) |
| `top10_holders` | 前十大股东随股东披露与报告，未列固定小时。 | 21:56:06 · 新鲜 · 230 | 按报告期与公告日看集中度，不能推成每日完整股东名册。 | [接口 61](https://tushare.pro/wctapi/documents/61.md) |
| `top10_floatholders` | 前十大流通股东随披露，未列固定小时。 | 21:55:53 · 新鲜 · 200 | 流通股分母与全部股东范围不同，保留披露版本。 | [接口 62](https://tushare.pro/wctapi/documents/62.md) |
| `dividend` | 股票分红送股接口给每日 20:00–21:00。提案、实施、登记、除权、付款各有日期。 | 21:55:54 · 新鲜 · 0 | 真实持仓现金与股份按事件阶段核证。无公告、待实施与真实漏记分别处理。 | [接口 103](https://tushare.pro/wctapi/documents/103.md) |
| `etf_dividend` | 基金分红定期或按基金公告更新，无统一日内钟点。 | — · 未启用 · — | 本次目录状态为已登记未正式启用。涉及持仓实付时从基金公告验资格。 | [接口 120](https://tushare.pro/wctapi/documents/120.md) |
| `corporate_actions` | 复合摄取，回购每日定时、限售解禁按披露，配股子接口无已确认的公开时刻。 | 21:56:11 · 新鲜 · 66 | 今晚 66 行不证明所有动作齐备。受影响持仓依股东权益处理，普通回测默认放弃付费配股。 | [接口 124](https://tushare.pro/wctapi/documents/124.md)、[接口 160](https://tushare.pro/wctapi/documents/160.md)、[配股接口评估](2026-12-02-ditto-tushare-rights-endpoint.md) |
| `fund_portfolio` | 季度采集，实际可见日为各基金公告日，此接口无盘前或全市场入库钟点。 | — · 缺记录 · — | 今日正式未尝试，晚间代理查询成功且零行，全市场当天是否有公告未经独立核证。具名年报能验单只披露，市场排名需应披露分母。 | [接口 121](https://tushare.pro/wctapi/documents/121.md) |

### 指数成分、跨境及宏观

| 数据集 | 源端更新口径（默认北京时间） | 12/2 目录时间 · 状态 · 行数 | 用途、影响与处理 | 依据 |
| --- | --- | --- | --- | --- |
| `index_weight` | 接口列月度观察，日期取月末最后一个交易日。官方历史样例也有非月末值，查实际序列。 | 21:56:42 · 新鲜 · 0 | 区分权重观察日、公布和成分生效。缺少当时成员证据时不用来构造严格历史池。 | [接口 96](https://tushare.pro/wctapi/documents/96.md) |
| `global_index_daily` | 按各市场交易日及当地收盘，所用国际指数接口未给统一北京时间。 | 21:57:15 · 新鲜 · 111 | 今晚 111 行跨日，12/2 的 10 行含恒指、日经等亚太指数。美股常规 16:00 ET 收盘，冬季对应北京次晨 05:00。 | [接口 211](https://tushare.pro/wctapi/documents/211.md)、[NYSE 交易时间](https://www.nyse.com/trade/hours-calendars) |
| `fx_daily` | 外汇日线按接口 GMT 交易日期和交易商时段，未给国内收盘对应小时。 | 21:56:30 · 新鲜 · 42 | 今晚 42 行最晚是 12/1。按已结束的相应市场交易日看。现库允许窗口内修订，严格历史策略另取已留存的版本。 | [接口 179](https://tushare.pro/wctapi/documents/179.md) |
| `macro_indicators` | 中国统计局、央行按各指标公报。美国 FRED 按系列发布，修订按 vintage。 | 21:56:32 · 新鲜 · 1,110 | 当晚国内载荷含多期历史。涉及宏观信号需核系列口径、发布日期及当时版本。 | [国家统计局发布日程](https://www.stats.gov.cn/xw/tjxw/tzgg/202512/t20251224_1962137.html)、[FRED 修订日期](https://fred.stlouisfed.org/docs/api/fred/series_vintagedates.html) |
| `commodity_daily` | 按品种、来源和当地交易时段。FRED 原油等日值另有发行时滞，金属和连续合约按各自市场。 | 21:56:10 · 新鲜 · 32 | 早间 FRED 与夜间金属/外盘报价篮子分开看。不可用一个较新的品种替另一品种宣布齐套。 | [接口 179](https://tushare.pro/wctapi/documents/179.md)、[FRED WTI 定义](https://fred.stlouisfed.org/series/DCOILWTICO) |

**北向持仓的跨年边界。** 本机北向披露日表最后核到 2026 年三季度末，对应 10/14 公布。四季度末的公布日落在 2027 年，目前代码会告警并保守采用本机提取日。第一次研究四季度北向持仓前，按港交所北向交易日历核季末后第 5 个交易日及实际披露，再补这一个季度的日期。对价格回测无需增设任务。[现有日期表](../../packages/application/src/ditto_application/processes/ingestion/hk_hold_disclosure.py#L53) · [港交所北向交易日历](https://www.hkex.com.hk/eng/csm/stockconnect/securities_trading_calendar.htm)

**境内长假与海外收盘。** Tushare 夜链先查境内交易日。遇境内长假会跳过，即使海外照常开市。国际指数、外汇及商品在复市夜链回看 D−7 自然日至 D。以上交所 2026 年春节 2/24 复市为例，该次窗口从 2/17 起，早于窗口的 2/13 美股收盘在北京时间 2/14 才发生。仅靠这次夜链取不到这一行。目前正式历史文件已有 2/13 标普 500 收盘 6,836.17，该条记录的可见时间为 10/27 15:00，北京时间。它能用于今天重看历史，无法证明 2 月的工作台看到这笔数据。FRED 的每日 07:30 独立执行。使用境外连续收益或境内复市前信号时，应先验对应序列的历史覆盖与实际可见时刻，确认存在消费缺口再按上一成功观察补取。[境内交易日判断](../../apps/backend/src/ditto_apps/jobs/flows/daily.py#L485) · [回看窗口](../../packages/application/src/ditto_application/processes/ingestion/dataset_registry.py#L355) · [FRED 独立调度](../../apps/backend/src/ditto_apps/jobs/flows/deploy.py#L327) · [上交所 2026 年休市安排](https://www.sse.com.cn/disclosure/dealinstruc/closed/c/c_20251222_10802510.shtml) · [正式全球指数历史文件](/Users/chevy/Desktop/code/ditto/data/market/index/global_bars/2026.parquet)

## 社区反馈与成熟系统的处理方式

以下引自项目自身文档、用户原始工单或维护者记录。每个案例只支持其日期、接口和症状。现有证据不足以给 48 个接口各估一个社区故障概率。

| 适用问题 | 可查到的实务或报告 | Ditto 的取舍 |
| --- | --- | --- |
| 身份、行情与复权历史 | 用户报告退市股主档部分属性缺失、特定 ETF 交易日无行情，以及历史复权因子异常。[退市身份 #1626](https://github.com/waditu/tushare/issues/1626) · [ETF 日线 #1228](https://github.com/waditu/tushare/issues/1228) · [复权 #1929](https://github.com/waditu/tushare/issues/1929) | 以真实标的、交易日、停复牌和公告复核。保留旧版可重开。IPO 首日／缺主档按已有 local-123 开展。 |
| 非交易日、榜单与资金 | 用户给出休市日的涨停查询返回前一交易日相同内容的复现。有榜单或成交总额也可能没有净买字段。[涨跌停 #1866](https://github.com/waditu/tushare/issues/1866) · [北向披露调整](https://www.szse.cn/www/szhk/hkbussiness/news/t20240726_608353.html) | 保留逐行目标日期检查、交易日历和适用市场分母。零、未公布和不再公开分别解释。 |
| 公告版本、名称及基金分红 | 社区有名称变更按公告窗口漏历史行、基金分红记录疑似重复的报告。项目自查也发现同一财务报告期可能有多个披露版本。[名称 #1858](https://github.com/waditu/tushare/issues/1858) · [基金分红 #1942](https://github.com/waditu/tushare/issues/1942) · [财务披露键核验](../data/tushare-disclosure-key-audit-2026-11-20.md) | 以公告、生效及股份现金到账的不同日期入账，按历史可见截止选财报。沪市年报为年度结束后四个月内，半年报两个月内，一、三季报一个月内，属于最迟披露期限。[沪市上市规则](https://www.sse.com.cn/lawandrules/sselawsrules2025/stocks/mainipo/c/c_20260424_10816589.shtml) |
| 指数权重、行业与期货 | 用户报告指数早期存在日频、月份缺口和不同代码覆盖差异，行业纳入/剔除日期查询也有歧义，期货连续合约曾被报告缺交易日。[权重频率 #1825](https://github.com/waditu/tushare/issues/1825) · [权重覆盖 #1718](https://github.com/waditu/tushare/issues/1718) · [申万历史 #1924](https://github.com/waditu/tushare/issues/1924) · [连续合约 #1837](https://github.com/waditu/tushare/issues/1837) | 月度是日常检查频率。指定历史指数池才核实际覆盖、公布和生效时间。品种研究按真实交易日和结算价处理。 |
| 跨时区、历史修订与研究输入 | FRED/ALFRED 用实时区间与历史修订日还原当时版本。QuantConnect 明确不同数据类型和供应商的历史请求可用时间各异。[FRED 实时区间](https://fred.stlouisfed.org/docs/api/fred/realtime_period.html) · [QuantConnect 实盘历史数据](https://www.quantconnect.com/docs/v2/writing-algorithms/historical-data/live-trading) | 个别字段用于策略时才保存并验证该输入的时区、可见截止和修订版本。全球指数和海外价格用于展示时标最近市场日期。 |
| 增量及迟到补采 | 开源 A 股工作站对两融按交易日回看缺失分区并保留市场覆盖，对基金持仓原件按报告期抓取、公告日之后使用。[项目的 TuShare 运维说明](https://runchengxie.github.io/quant-market-data-platform/operations/a-share-tushare/) | 复用现有原件、夜链、首抓和近窗修补。只修确实会误导使用者或反复重做的环节。 |

## 建议的执行顺序与停止条件

1. **优先核消费页面的日期。** 在现有数据健康或直接使用这些数据的页面，逐项核对所选业务日／估值日、最近已见日期、观察时间及覆盖现有展示。优先验 ETF 份额、两融、ETF 净值、全球指数和外汇。净值图例可先明确“已披露单位净值”和最近估值日。其他页面若已正确标注，沿用现行显示。今晚可直接用三个实例验收。ETF 净值按基金分别最近 12/1 或更早，外汇最晚 12/1，全球指数 111 行中仅 10 行属于各自市场的 12/2。三者均不应被用于尚未可见的日期。[ETF 净值快照](/Users/chevy/Desktop/code/ditto/data/provider_payloads/tushare/etf_nav/7aeafa134249cece2a976d93307eaec9.parquet) · [全球指数快照](/Users/chevy/Desktop/code/ditto/data/provider_payloads/tushare/global_index_daily/313f821d654bf5298920973d2c2496b0.parquet) · [外汇快照](/Users/chevy/Desktop/code/ditto/data/provider_payloads/tushare/fx_daily/70ed29e2630af5692b5cc4a7c755c7f7.parquet)
2. **收窄 ETF 份额单项晚发的重试。** 21:55 的份额空结果保留原错误与观察时间，按期望到数窗口呈现“待份额”。超出现有近窗、字段错误、权限拒绝、市场漏失另行处理。今晚父运行自动恢复且双范围按时发布，而份额仍为零覆盖。先查重试是否重复触发已完成的抓取，有实际重复才调整该子任务。可用今晚的结果验收。普通价格发布能按时完成，份额依赖的用户始终看见 0/1,738，后补只获得真实的较晚可见时间。[首轮子流](http://127.0.0.1:4200/runs/flow-run/c9c9c02d-bbc1-4871-87c8-56b5e5c4e953) · [重试子流](http://127.0.0.1:4200/runs/flow-run/e428ead7-bb34-4de5-88f6-bb3ce5f4228a)
3. **按现有五次观察收两融首抓。** 每次保留目标日、09:50 是否执行、首份沪深京覆盖、实际齐套时间及 21:55 是否补抓。明早首先核首抓回执。若连续观察足够支持日用，结束专项。只有明确的开盘前策略因时点或市场缺口反复失效时才对拍缺失市场的交易所原件，并核单位及等价字段。
4. **保留账户、价格和时点资格。** ETF 真实收盘价、股票复权、身份、停复牌、股东权益或费用影响订单/净值时继续严格校验。ETF 规则有效期和新股首日对账沿已有 [local-123](../evidence/734-local-handoff/local-tickets/local-123.md)。财务、持有人、行业成分及指数权重在具名策略使用时，按当时可得的公告与历史组成验证。对照指数的缺口按实际用途沿 [local-122](../evidence/734-local-handoff/local-tickets/local-122.md) 处理。
5. **完整收盘发布沿用现行截止。** 21:55 夜链及 22:45／次晨 07:30 截止继续服务完整发布。新增的傍晚复盘需求及其最少输入见下节。

## 晚饭后复盘的时间与改进建议

用户要在睡前完成市场复盘。建议试行北京时间 **18:15 取核心数据、18:45 前可在自选、日 K 和市场总览查看当日行情**，数据提前齐备就提前开放。这个范围包括看持仓标的和自选的价格、成交量、沪深 300 表现和市场涨跌分布，也可据此准备次日观察名单。账户收益归因、带权益的回测和正式策略信号继续按各自版本、公告和账本资格处理。以下为方案和已核实的现状。

**18:15 的依据。** Tushare 股票日线通常 15:00–16:00 入库，ETF 行情为盘后，基金复权因子约 17:00，一般指数日线约 18:00。2026 年 10/19、10/22、10/23 这三个业务日，本机 17:35–17:52 已取得超过 5,500 行当日股票行情，至 17:57 三天都各有一份含当日沪深 300 的指数快照。10/27 的 ETF 行情和基金复权分别在 16:20、16:25 留存，各有 1,713 行且含 510300.SH。11/2–12/2 共 23 个交易日，本机当日批量股票快照均在 21:55 后才首次留存，仍待实测现用代理傍晚能否持续齐套。米筐按品类和预期交易日返回 `ready` 及实际更新时间，这个做法适合复用。[股票日线](https://tushare.pro/document/2?doc_id=27) · [ETF 行情](https://tushare.pro/document/2?doc_id=127) · [基金复权时间](https://tushare.pro/document/1?doc_id=108) · [指数日线](https://tushare.pro/document/2?doc_id=95) · [米筐数据就绪查询](https://www.ricequant.com/doc/rqdata/python/generic-api.html) · [本机指数快照](/Users/chevy/Desktop/code/ditto/data/provider_payloads/tushare/index_daily/16ef538b62ac10613a378e2864496d21.parquet) · [本机 ETF 快照](/Users/chevy/Desktop/code/ditto/data/provider_payloads/tushare/etf_daily/63e3408fc2aea0f797e504ffa3d10470.parquet)

**晚在哪里。** 12/2 原定 21:55 开始，股票收盘五项最后于 22:00:34 完成。A 股和 ETF 分别于 22:10:28、22:11:09 首次验证发布。近三次两范围按时完成的交易日（11/30、12/1、12/2），从原定开跑到 ETF 发布用时 15–19 分钟。三次横跨版本及重试，足以选试验窗口，无法保证 18:45。22:45 是已发布版本的截止复核。[12/2 核心回执](http://127.0.0.1:18059/api/v1/ingestion/close-readiness?trade_date=2026-12-02&view=receipt) · [首次 ETF 核验](/Users/chevy/Desktop/code/ditto/data/operations/close-session/verified-publications/first/3bd924923a211b3360f6991548886febcecc06da024b4f20a09163581f8eaaeb.json)

**必须先解决展示日期。** 12/2 23:29 调正式图表接口查 12/1–12/2，000001.SZ 和 510300.SH 均只返回 12/1。单独查 510300.SH 的 12/2 得到 HTTP 200 和零根 K 线。自选行情复用图表，图表按原历史读取规则在下一自然日 15:00 才纳入 T 日日线。23:00 截止的市场总览给出的市场宽度为 −0.425444，与 12/1 的 1,533 涨、3,904 跌、5,573 个有涨跌幅的证券吻合。12/2 来源原件是 **3,803 涨、1,598 跌、分母 5,575，宽度 +0.395516**。两个方向相反。建议早复盘沿用现有展示入口及留存快照，只在交易已收市、当天对应来源和完成凭据到达且覆盖通过后展示该批价格。晚补只能从实际可见时间起使用。若当天仅部分可用，明确标明这一块的日期和缺口。历史回测仍按当时有证据的截止和版本读回。[图表截止](../../packages/application/src/ditto_application/queries/market_chart.py#L554) · [自选行情](../../apps/web/src/workflows/market-pages/market-pages.tsx#L118) · [日线日期映射](../../packages/data/src/ditto_data/sources/tushare/processors/mappings/common.py#L32) · [12/1 原件](/Users/chevy/Desktop/code/ditto/data/provider_payloads/tushare/stock_daily/f67c9de669dae075d57c3be047e2df15.parquet) · [12/2 原件](/Users/chevy/Desktop/code/ditto/data/provider_payloads/tushare/stock_daily/5705dc6e13ecfcf7f901888fcf1b4a49.parquet)

**复盘与正式发布。** 复用底层 `daily_ingestion_flow(required_datasets=...)` 和现有质量检查。晚间完整发布在整轮摄取结束后进行，同范围当天已合格会跳过常规重发。傍晚复盘可以直接引用已观察、已核验的收盘来源快照。晚发公告和正式策略各自保留真实截止。[定向摄取](../../apps/backend/src/ditto_apps/jobs/flows/daily.py#L433) · [夜链发布顺序](../../apps/backend/src/ditto_apps/jobs/flows/history_publication.py#L43) · [同日发布判定](../../apps/backend/src/ditto_apps/jobs/close_session.py#L1031)

## 其他数据也提前的分批安排（建议）

首抓安排覆盖上述 48 个数据集。所列时间为北京时间的候选任务起点。各项在实际完成、业务日和范围经过验证后可见。18:45 是核心行情的试运行交付目标，其他批次可随后补进同一工作台。

已有晨间窗口也可利用。07:30 的 FRED 按原规则独立跑；其他已闭市的海外系列可在晨间作为独立定向读取试验，核来源和当地业务日，勿让它阻塞 09:50 两融。日历和有效名录可从已验证事实直接展示。盘前已发布的限价可以提前取，股票复权当前配置依赖当日行情，直接沿用晚间依赖链到上午会请求尚未产生的当日日线；在日常盘后需求下，复权随 18:15 处理即可。国内同日的新价格只在收市后出现。[现行依赖](../../packages/application/src/ditto_application/config/queries.py#L150) · [晨间调度](../../apps/backend/src/ditto_apps/jobs/flows/deploy.py#L327)

| 日期或时间 | 数据集（每项列一次） | 如何用于复盘 |
| --- | --- | --- |
| **18:15，随核心批优先取数** | `calendar`、`stock_basic`、`etf_basic`、`index_basic`、`etf_reference`、`stock_daily`、`stock_limit`、`adj_factor`、`etf_daily`、`fund_adj`、`index_daily`、`valuation_metrics`、`index_valuation`、`limit_list`、`industry_classification`、`industry_mapping`、`futures_basic`、`futures_daily` | 先交付已核验的价量、涨跌和基准。行情复权与估值各验各的输入。行业分析可用最近生效的映射。涨停、跌停或炸板榜只按当次已见事件；国内期货核交易所交易日与结算字段。参考表按既有有效版本复用，重的映射、期货批次可随后完成。 |
| **19:10，资金与筹码** | `moneyflow`、`cyq_perf`、`hsgt_top10` | 个股资金流通常 19 点更新，筹码约 18–19 点。沪深股通活跃榜可在该时点首看，标明已见市场；20:35 复核缺的市场。北向净买额仍依披露制度。 |
| **20:35，榜单及基金净值** | `top_list`、`top_inst`、`etf_nav` | 约 20 点的龙虎榜、机构席位与约 20:30 刷新的净值合并一次取。榜单确认目标日、证券、上榜原因和席位；净值按具体基金展示估值日。 |
| **21:10，21 点前后发布的项目** | `dividend`、`earnings_forecast`、`pledge_ratio` | 分红和预告的接口窗口为 20–21 点，质押统计约 21 点。用较近的一批吸收已有披露，保留公告阶段和统计期。账本依赖的公告日覆盖仍由晚间验证。 |
| **公告发生时可先看；晚批收齐当前策略要求的范围** | `namechange`、`st_history`、`earnings_express`、`fina_indicator`、`balance_sheet`、`income_statement`、`cash_flow`、`top10_holders`、`top10_floatholders`、`corporate_actions` | 公告已留存时直接展示，保留公告日、报告期、生效日和版本。当前财报采集回扫多个报告期，建议保留一次例行回扫；如果持仓公司已有明确新公告，可早批定向取该公司。在公告频次未知时，把首次空结果记作截至观察时未见。 |
| **按月、按季或按具体事件** | `index_weight`、`hk_hold`、`fund_portfolio`、`etf_dividend` | 权重按实际观察月和生效日；北向持仓按季度第 5 个北向交易日；公募持仓按各基金报告披露。ETF 分红当前为登记未启用，涉及具体权益按已有公告核对。复盘时展示最近已验证的期间。 |
| **21:55 收尾与跨日发布** | `stock_status`、`fund_share`、`margin_trading` | 完整股票状态仍需晚间终核。份额当晚可先看，以实际业务日、覆盖和次日修订为准，沿用近窗修补。两融维持下一开市日 09:50 首抓、21:55 兜底。 |
| **按市场收盘或指标发布** | `global_index_daily`、`fx_daily`、`commodity_daily`、`macro_indicators` | 海外上一收盘和已闭合的外汇/商品日线可借晨间窗口试取；18:15 再取当时已收盘的亚洲市场及当时已经公布的国内宏观，区分原市场日期。美股按当地收盘、国内期货按交易日、宏观按系列发布日期和修订版。现行 FRED 07:30 刷新独立运作。 |

**时点依据。** Tushare 总表列明资金流、龙虎榜和质押的更新时间，筹码、股通前十和净值有各自的专页。涨跌停事件榜和 ETF 日线专页未给整批齐套分钟。国内宏观有些指标上午已公布，已被代理收录的当期值可随早批展示。[Tushare 官方总表](https://tushare.pro/document/1?doc_id=108) · [每日估值](https://tushare.pro/document/2?doc_id=32) · [筹码](https://tushare.pro/document/2?doc_id=293) · [股通前十](https://tushare.pro/document/2?doc_id=48) · [涨跌停榜](https://tushare.pro/document/2?doc_id=298) · [净值](https://tushare.pro/document/2?doc_id=119) · [分红](https://tushare.pro/document/2?doc_id=103) · [预告](https://tushare.pro/document/2?doc_id=45) · [国家统计局发布日程](https://www.stats.gov.cn/xw/tjxw/tzgg/202512/t20251224_1962137.html)

**为什么完整股票状态留在 21:55。** `stock_status` 由多个源合成。项目早先实测备用股票名单 `bak_basic` 在 17 点多曾为空，约 21:50 才拿到当日终值。适配器可以在名单为空时改取当日成交或停牌证券，仍须核实覆盖后方可用于完整执行资格。适合提前的是已知的限价、已披露的状态和价量观察。普通收盘复盘可以先用它们，默认同日成功去重则不能跳过晚间终核。[时点实测记录](../data/tushare-interface-pitfalls.md#L91) · [生产排程依据](../../apps/backend/src/ditto_apps/jobs/flows/deploy.py#L71) · [状态合成](../../packages/data/src/ditto_data/sources/tushare/adapters/stock.py#L544)

**可验证的收益。** 10/19、10/22、10/23 的涨跌停价分别在 17:36、17:52、17:53 已有 5,935–5,936 行；11/3 15:24 已留存 7,927 行行业映射。10/1–12/2 查资金、两种龙虎榜、涨跌停事件、筹码、股通活跃榜和个股估值七项，每项有 19–24 个业务日的同日单日非空原件。这个样本未留存七项中任何一项在 21:00 前的当日单日非空原件。官方时段能指导首抓，但代理在这些时段的实际覆盖率须靠早批验证。12/2 夜间在现有实验数据入口用 `000056.SZ` 只查当日，正式资金画像返回资金流 1 行、龙虎榜 1 行、机构席位 10 行，两融 0 行。该页已经支持各块独立显示最近数据日，可直接作为读侧验收入口。[限价原件](/Users/chevy/Desktop/code/ditto/data/provider_payloads/tushare/stock_limit/b3ed8a4321fd4bbafcb9f3a496e3bb47.parquet) · [行业映射原件](/Users/chevy/Desktop/code/ditto/data/provider_payloads/tushare/industry_mapping/3708fa96b50488a5000ab1538c6fc8b6.parquet) · [试验数据的画像读取](../../packages/application/src/ditto_application/queries/capital_profile.py#L145)

**试跑要求。** 早批成功后系统一般会跳过同业务日再抓，合法的零行结果也可能记录成功。对仍可能分市场补齐或晚发公告的项目，早批只记录截至当时的观察；在指定晚批定向复核，即使早批已返回零行或部分数据。常规已完成项目直接复用，保留既有重复键校验与修订规则。每批沿用其实际数据集的 DQ，单纯资金与榜单批次应跳过目前流程中无条件执行的 Fuyao 下载和股票复权对账。现有次晨/凌晨修补不能替代这些晚间观察。连续五个交易日比较各批次的页面最近业务日、覆盖、首次可见时刻和晚间新增/修订，用结果调整对应的小批；预定触发、HTTP 成功或 HTTP 零行本身均不足以证明当天已齐。[同日去重](../../packages/application/src/ditto_application/processes/ingestion/metadata_manager.py#L172) · [零行处理](../../packages/application/src/ditto_application/processes/ingestion/post_ingest.py#L310) · [批次质检与对账](../../apps/backend/src/ditto_apps/jobs/flows/daily.py#L562) · [夜修数据集](../../apps/backend/src/ditto_apps/jobs/flows/repair.py#L75)

## 业界与社区复核后，晚间复盘规划调整

以下建议细化上面的首抓表，供个人工作站决定哪些工作先做。华泰证券的每日复盘从收盘综述和赚钱效应切入，米筐按市场、品类分别返回预期日期、实际日期、成功更新时间及就绪状态。Ditto 可以用已有的自选和市场总览先回答“我的标的怎样、与指数相比怎样、上涨是否普遍、明天重点观察谁”，晚到的资料补进次日计划。验收入口用现有的“自选 → 候选理由与次日计划”。[华泰证券每日复盘 §3.7.6](https://download.htsc.com.cn/download/doc/HTSC_GJB_MANUAL_V8_40.pdf#page=55) · [米筐就绪查询](https://www.ricequant.com/doc/rqdata/python/generic-api.html) · [Ditto 次日计划](../../apps/web/src/features/markets/components/watchlist-page.tsx#L145)

**先校准会翻转判断的三个数字。**

| 复盘项目 | 12 月 2 日证据 | 对规划的调整 |
| --- | --- | --- |
| 自选和日 K 的当日涨跌 | 相邻两个交易日共同出现的 5,572 只股票中，6 只的当日参考前收与上一根原始 K 线收盘不同。300723.SZ 前一日收 25.98，当日参考前收 25.48、收 25.91，行情涨 **1.6876%**。自选按两根未复权 K 计算会显示 **跌 0.2694%**。这是用正式原件复算界面算法。 | 首批可直接用当日日线的参考前收和涨跌幅；日 K 的价格序列按所选复权方式绘制。账户盈亏仍按持仓和权益账本解释。将此个案和前文的总览日期反例一起验收。[日线字段](https://tushare.pro/wctapi/documents/27.md) · [自选取数与算法](../../apps/web/src/workflows/market-pages/market-pages.tsx#L129) · [日 K 标题算法](../../apps/web/src/features/instruments/lib/chart-mapping.ts#L53) |
| 沪深京收盘涨跌停 | 5,575 根股票日线与同日限价逐券一一匹配。按未复权收盘价相等计 **89 涨停、1 跌停**。专题榜有 **85 涨停、0 跌停、29 炸板**；逐券差异恰好是当日状态表标记 ST 的 4 涨、1 跌。另用当日日线和 ST 状态调用选股判定，300500.SZ（ST 启设）最高和收盘 6.99 元，涨 5.2711%，真实涨停价 7.97 元，现行 4.8% 阈值却返回涨停。这个反例证明函数误判，未追溯到具体策略选股或交易结果。 | 收盘家数用有效日限价与真实收盘价，按市场和证券种类取交集。无涨跌幅限制和未取得适用限价分别处理。限价缺失影响对应指标或依赖它的筛选。炸板、封板时间等专题按其非 ST 范围补。选股复用逐券当期限价和既有交易规则，不另造一套阈值。[逐券限价](https://tushare.pro/wctapi/documents/183.md) · [专题榜范围](https://tushare.pro/wctapi/documents/298.md) · [选股阈值](../../packages/application/src/ditto_application/processes/selection/facade.py#L97) · [限价原件](/Users/chevy/Desktop/code/ditto/data/provider_payloads/tushare/stock_limit/b910939f2fef1c41b28baefc9f0da3f5.parquet) · [当日状态](/Users/chevy/Desktop/code/ditto/data/provider_payloads/tushare/stock_status/74ec31c0afdce15d9d577641279385ba.parquet) |
| 沪深股票成交额 | 2026 年 7 月 6 日起，沪深 A 股和 ETF 盘后固定价格交易的适用范围扩大，盘后量额计入证券当日总量额。Tushare 股票日线的默认成交额排除这段成交，另设盘后字段。12/2 23:47 通过现用代理显式选取该字段，HTTP 200、业务码 0，5,575 行、无后页。沪深 5,218 行字段均有值，普通股票基础成交额合计 **18,181.26 亿元**，另有盘后固定价成交 **10.81 亿元**。北交所 357 行基础成交额 **167.35 亿元**，该盘后字段均为空。航天科技 000901.SZ 的盘后成交为 57 手、69,198 元，等于 5,700 股乘以收盘 12.14 元。这是当晚回查可得的字段，傍晚到齐时间待测。 | 首版标出“沪深 A 股成交额（不含盘后固定价）”和可比的上日值，沪深京统计明确纳入北交所。若要看含盘后固定价的沪深股票成交额，在同一股票请求中选取两个盘后字段，展示时加一次；在当期或基期缺数时标明口径。现有历史量价因子保留其研究定义。ETF 接口另有字段约定。[交易所修订说明](https://www.sse.com.cn/aboutus/mediacenter/hotandd/c/c_20260424_10816474.shtml) · [深交所交易规则 §3.6.10](https://docs.static.szse.cn/www/lawrules/rule/trade/current/W020260424690713155663.pdf#page=22) · [Tushare 股票日线](https://tushare.pro/wctapi/documents/27.md) · [当前取数字段](../../packages/data/src/ditto_data/sources/tushare/adapters/stock.py#L229) · [ETF 日线](https://tushare.pro/wctapi/documents/127.md) |

**社区经验对排程的两个约束。** Tushare 用户在 11/17 18:30 左右抓到当日 5,573 行日线，11/18 18:46 重试失败，19:38 连上一交易日也返回 HTTP 200、业务码 50101。帖子没有官方根因。另有用户给出 11/5 19:03 可读取当日估值和停复牌接口的时间与响应指纹，但无法从事后接口重建首次发布时间。早批可以照常提供已核实的板块，失败的标出最近可用日，在下一批定向重查。源端错误与业务上确有零事件分别记录。[Tushare 工单 #1967](https://github.com/waditu/tushare/issues/1967) · [Tushare 工单 #1960](https://github.com/waditu/tushare/issues/1960)

**终端间有差异时按影响追查。** 社区反馈 513630.SH 在 2024-09-19、159645.SZ 在 2024-05-28 存在历史报价争议。只读对照 Ditto 的 ETF 历史价表与腾讯不复权日线，前一只收盘为 1.127 / 1.134，后一只为 0.696 / 0.692。未取得这两笔的交易所原始成交凭证，差异没有裁决。某只实际持仓或策略样本受影响时才定向复核；低流动性标的可能发生全天同价成交，不因单日开高低收相等拦截整批行情。[社区反馈及复核](https://github.com/waditu/tushare/issues/1965) · [本机历史价表](/Users/chevy/Desktop/code/ditto/data/market/etf/bars/2024.parquet) · [腾讯 513630 不复权日线](https://web.ifzq.gtimg.cn/appstock/app/fqkline/get?param=sh513630%2Cday%2C2024-09-13%2C2024-09-23%2C10%2C) · [腾讯 159645 不复权日线](https://web.ifzq.gtimg.cn/appstock/app/fqkline/get?param=sz159645%2Cday%2C2024-05-24%2C2024-05-30%2C10%2C)

**晚批为持仓和明日候选补背景。** 资金流展示主动成交的买卖分档和标的覆盖，单笔金额无法识别投资者身份。12/2 龙虎榜 87 条上榜理由对应 74 只股票，既有单日又有三日原因。保留原因、期间和机构席位明细，避免跨期间或按多个理由重复加总。股通前十当晚有两市共 20 行成交额，买、卖、净额字段全空，现有 API 已按披露制度保留空值。持仓相关的分红、预告和停复牌按已见公告补充，次日操作前看晚间及盘前新增；昨晚记下的观察理由保留原时点。[个股资金流定义](https://tushare.pro/wctapi/documents/170.md) · [交易公开信息规则 §5.4](https://docs.static.szse.cn/www/lawrules/rule/trade/current/W020260424690713155663.pdf#page=31) · [龙虎榜原件](/Users/chevy/Desktop/code/ditto/data/provider_payloads/tushare/top_list/49b788961a5fb5ad34e596f859a1f8ac.parquet) · [沪深股通字段处理](../../apps/backend/src/ditto_apps/api/routes/capital.py#L393) · [上交所公告分类及披露时段](https://one.sse.com.cn/list/zj/ssgscjwt/ywcz/c/c_20260610_10821323.shtml)

**建议的实施顺序。** 先修复工作台交易日期、股票当日涨跌和选股限价判定，再启用 18:15 批次并验证 18:45 能在现有入口完成次日观察计划。如希望判断还能提前多少，五个交易日内可在 16:30 以同一代理定向试取 A 股日线和 ETF 日线，按业务日、范围、数值及晚批修订验证，合格结果当场可看并由晚批复用。既有 19:10、20:35、21:10、21:55 为后台候选时段，使用者按持仓有无新增资料决定是否再看。以连续五日实际页面时间、覆盖、是否出现涨跌方向或限价误判、晚批有无改变候选判断来决定固化哪些时段。晚到数据只影响实际可见之后的决定；已有收盘判断、下一交易日开盘入场的研究标签沿用原执行规则。[次日计划记录](../../packages/application/src/ditto_application/processes/markets/record_next_day_plan.py#L71) · [研究标签与入场规则](../../packages/features/src/ditto_features/evaluation/research_labels.py#L90)

## PA、ICT 与威科夫的输入核验

12 月 2 日晚按来源目录读取股票和 ETF 各自留存的单日全市场快照，选航天科技（000901.SZ）和沪深 300 ETF（510300.SH），两只在 11 月 4 日至 12 月 2 日均有 21 根含完整开高低收与正成交量的日线。以当前量除以此前 20 根平均量，分别得到 **1.16996 倍、0.54118 倍**。12 月 2 日两份日线原件分别在 21:56:05 和 21:56:09（北京时间）创建。这个样本能验日级量价输入和计算，无法证明当日 18:45 已就绪，也不蕴含当天存在 FVG 或某个威科夫阶段。[当日股票原件](/Users/chevy/Desktop/code/ditto/data/provider_payloads/tushare/stock_daily/5705dc6e13ecfcf7f901888fcf1b4a49.parquet) · [相对量算法](../../packages/features/src/ditto_features/technical_analysis/service.py#L423)

12 月 2 日 23:55 只读查询正式服务，标的为航天科技，区间 11 月 20 日至 12 月 2 日，未复权。日 K 和形成中的周 K 止于 12 月 1 日，日 K 收盘 11.88 元；同窗最新观察指标已给出 12 月 2 日 MA5＝11.75，MA20、RSI 和 ATR 当日为空。即使两处响应均成功，图和指标也可能使用不同截止。建议以同一快照、当时可见截止、价格与量的口径确认各项，并从显示窗之前留存的历史取足预热。一般标的图可人工读日线和量能；独立技术证据页需精确的选股运行及其候选或排除记录。该页的日／周指标不能证明普通自选和 ETF 均已取得同一技术快照。[日 K 可见性](../../packages/application/src/ditto_application/queries/market_chart.py) · [技术证据入口](../../apps/web/src/features/instruments/hooks/use-instrument-technical-analysis.ts#L88)

PA 摆动观察需足够的历史结构，右侧确认必须等后续 K 线实际可见。ICT 先限定为三根完整日线的 FVG 研究样例，第三根到达后可判断形态有无。威科夫日／周量价观察用价格振幅、收盘位置、当期量与此前区间，进行相对强弱比较时才要求同窗基准。周中只可声称本周迄今，周线确认按交易日历。日级输入可用、形态已经确认和自动识别功能各有各的证据。PA／ICT 自动图层已有独立实施安排，当前技术注册表也没有具名威科夫判相器。[PA／ICT 研究裁决](2026-11-20-price-action-ict-chart-overlays.md) · [Wyckoff Analytics 方法](https://www.wyckoffanalytics.com/wyckoff-method/) · [当前指标注册表](../../packages/features/src/ditto_features/technical_analysis/registry.py) · [晚间复盘实施规格](../evidence/734-local-handoff/local-tickets/local-124.md)
