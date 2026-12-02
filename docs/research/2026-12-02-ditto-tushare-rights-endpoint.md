# Ditto 付费配股接口与权限核查

2026-12-02

## Tushare 官方公开接口

按 Tushare Pro 的公开接口契约，Ditto 把没有公开定义的 `rights` 当作配股接口调用，接入有误。官方接口目录、积分表、独立权限列表和更新日志均未列出 `rights` 或独立配股接口。官网站内搜索 `rights` 显示无结果，搜索“配股”只命中现金流量表的“分配股利”字段。 [数据接口目录](https://tushare.pro/document/2) · [各接口所需积分](https://tushare.pro/document/1?doc_id=108) · [积分和独立权限](https://tushare.pro/document/1?doc_id=290) · [更新日志](https://tushare.pro/document/1?doc_id=9) · [现金流量表](https://tushare.pro/document/2?doc_id=44)

官方 Python SDK 的 `DataApi.__getattr__` 会将任意方法名传入 `query`，再作为请求体的 `api_name` 发给服务端。能够构造 `pro.rights()` 无法验证服务端支持情况。 [官方 SDK 源码](https://github.com/waditu/tushare/blob/master/tushare/pro/client.py#L31-L49)

## 实际请求和响应

Ditto 的 `corporate_actions` 依次查询 `repurchase`（股票回购）、`share_float`（限售股解禁）和 `rights`（适配器预期的配股数据）。客户端向正式配置的 `https://t.xiaodefa.top/` 发送 HTTP POST，用请求体字段 `api_name` 选接口。Tushare 公开 HTTP 文档列出的 HTTPS 原站是 `https://api.tushare.pro`。 [公司行动适配器](../../packages/data/src/ditto_data/sources/tushare/adapters/capital_corporate.py#L258) · [HTTP 客户端](../../packages/data/src/ditto_data/sources/tushare/client.py#L357) · [正式启动配置](/Users/chevy/Desktop/code/ditto-local-107-etf-valuation-live/.cache/local-107-live/cohort.py:64) · [Tushare HTTP 文档](https://tushare.pro/document/1?doc_id=130)

12 月 2 日的脱敏回执显示，同一网关和凭据下，`repurchase` 与 `share_float` 均返回业务码 `0`。按 11 月 30 日、12 月 1 日公告日和 `000901.SZ` 单标的查 `rights` 的三次探测均为 HTTP `200`、业务码 `2002`，响应文字称 token 不对。官方 HTTP 文档将 `2002` 定义为通用权限问题。正式回执只证实该请求在所用网关被拒，网关是否曾支持同名接口和本次拒绝的具体原因仍需网关方证据。 [正式脱敏回执](/Users/chevy/Desktop/code/ditto/.cache/2026-12-02-workstation/provider-probe.json) · [官方 HTTP 错误码](https://tushare.pro/document/1?doc_id=130)

## 接入时间与配股证据

2026-03-20 的 `cdeb3612d` 已有独立配股适配器，向 Tushare 客户端传入 `"api_name": "rights"`。2026-10-06 的 `531450c50`（#517 随 #534 合入）把 `rights` 加入日更 `corporate_actions` 的第三路，并在当时实测的 `50101` 下继续保存回购和解禁。11 月 30 日夜链已记录 `2002`。12 月 2 日的 `bfb693103` 将处理覆盖到 `rights` 单路 `2002`，前提是同一客户端已成功读取回购和解禁。近期新增的付费配股回测处理使用发行人原公告和已留存的 Fuyao 配股事件，结合 Tushare 原生行情与复权事实核证。 [11 月合同核查](../data/tushare-interface-field-audit-2026-11-14.md#L30) · [11 月 30 日原运行记录](data-review-2026-11-30/operations.md#L10) · [当前处理](../../packages/data/src/ditto_data/sources/tushare/adapters/capital_corporate.py#L270) · [付费配股验收](../../docs/evidence/734-local-handoff/local-tickets/local-121.md#L33)

| 公开接口 | 文档定义的能力 |
| --- | --- |
| `dividend` | 分红、送股和转增，包含登记日和除权日等字段。付费认购价格和配股比例需另有证据。 [分红送股](https://tushare.pro/document/2?doc_id=103) |
| `stk_seasoned` | A 股增发数据，含原股东优先配售字段。公开合同未声明覆盖独立的付费配股事件。 [股票增发](https://tushare.pro/document/2?doc_id=494) |
| `anns_d` | 单独开通的上市公司公告索引，提供标题、发布时间和原文下载链接。可用于定位原件，结构化认购条款仍需从原件核实。 [上市公司全量公告](https://tushare.pro/document/2?doc_id=176) |

## 增发接口对照

深交所规则区分两种发行方式。配股按相同比例向登记在册的原股东配售。公开增发也可以安排原股东优先配售，余额可供其他投资者申购。`stk_seasoned` 的 `fo_type` 只注明 `公开`、`非公开`，`old_sh_pre_plac_qty`、`old_sh_pre_plac_ratio`、`old_sh_pre_plac_dt` 分别记录原股东优先配售股数、百分比和日期。识别配股仍须核对发行对象和原公告条款。 [深交所承销细则第十至十二条](https://docs.static.szse.cn/www/lawrules/rule/allrules/bussiness/W020250328670513818195.pdf#page=3) · [Tushare 字段文档](https://tushare.pro/document/2?doc_id=494)

`fo_vol_high`、`fo_vol_low` 是预计发行股数的上下限，`fo_vol_act` 是实际发行股数，`onl_pch_vol` 是网上有效申购股数，`onl_pch_num` 是网上有效申购户数，`list_circ_qty` 是本次上市流通股数。`first_ann_date` 是首次公告日，`ann_date` 是公告日，`onl_issue_date`、`right_reg_dt`、`ex_right_dt`、`new_share_list_dt` 分别对应网上发行、登记、除权和新股上市。接口覆盖预案、审批、实施和终止等阶段，统计实际发行笔数需按发行项目核对实施公告。 [Tushare 字段文档](https://tushare.pro/document/2?doc_id=494)

| 航天科技（`000901.SZ`） | 发行人披露 |
| --- | --- |
| 2014 年配股 | 3 月 25 日董事会审议，3 月 27 日首次披露。10 月 13 日发布发行公告，10 月 15 日登记，10 月 16–22 日缴款，10 月 24 日公告结果并除权，11 月 4 日上市。每 10 股配 3 股，6.65 元/股，可配 75,107,737 股，实际发行 73,265,099 股。 [董事会公告](https://static.cninfo.com.cn/finalpage/2014-03-27/63730640.PDF) · [发行公告](https://static.cninfo.com.cn/finalpage/2014-10-13/1200289817.PDF) · [结果公告](https://static.cninfo.com.cn/finalpage/2014-10-24/1200323590.PDF) · [上市公告](https://static.cninfo.com.cn/finalpage/2014-11-03/1200360816.PDF) |
| 2020 年配股 | 2019 年 8 月 30 日首发预案，2020 年 2 月 24 日发布发行公告，2 月 26 日登记，2 月 27 日至 3 月 4 日缴款，3 月 6 日公告结果并除权，3 月 16 日上市。每 10 股配 2.1 股，6.97 元/股，可配 128,980,050 股，实际发行 125,179,897 股。 [预案](https://static.cninfo.com.cn/finalpage/2019-08-30/1206730884.PDF) · [发行公告](https://static.cninfo.com.cn/finalpage/2020-02-24/1207317397.PDF) · [结果公告](https://static.cninfo.com.cn/finalpage/2020-03-06/1207347653.PDF) · [上市公告](https://static.cninfo.com.cn/finalpage/2020-03-13/1207368074.PDF) |
| 2016 年非公开发行 | 2016 年 1 月 19 日首次披露重组预案。同一项目以 30.72 元/股分两批向特定对象发行，募集配套资金 54,380,006 股于 2016 年 11 月 18 日上市，购买资产 31,456,252 股于 2017 年 1 月 3 日上市。 [重组预案](https://static.cninfo.com.cn/finalpage/2016-01-19/1201922338.PDF) · [募集配套资金上市公告摘要](https://static.cninfo.com.cn/finalpage/2016-11-17/1202832367.PDF#page=2) · [购买资产上市公告摘要](https://static.cninfo.com.cn/finalpage/2016-12-30/1202974450.PDF#page=2) |

## 正式代理实查

2026-12-02 17:12–17:19（北京时间），按 Tushare 文档的 `api_name` 向正式第三方网关只读请求。以 `000901.SZ` 全记录及两次发行窗口对照发行人原件。公告及公司行为窗口分别为 2014-10-13 至 2014-11-05、2020-02-24 至 2020-03-17，增发另查覆盖预案的 2012–2014、2019–2020 两段。

| 查询 | 代理实际返回 |
| --- | --- |
| `stk_seasoned` | 航天科技全量成功 3 条，均为非公开发行。2010 年购买资产 28,599,124 股、11.13 元，2016 年重组的两批分别为 31,456,252 和 54,380,006 股、均为 30.72 元。两个配股窗口业务码 `0`、各 0 条。平安银行 `000001.SZ` 返回官方样例的 7 条。 [官方文档及样例](https://tushare.pro/document/2?doc_id=494) |
| `dividend` | 航天科技全量查询业务码 `0`、80 条。2014 和 2020 年相关记录是现金分红、转增或对应预案。例如 2020-07-02 实施的转增与派现。两次配股登记或除权日均未命中。 [官方字段](https://tushare.pro/document/2?doc_id=103) |
| `rights` | HTTP 200、业务码 `2002`，该请求被拒绝。 |
| `anns_d` | 两个窗口均 HTTP 200、业务码 `403`，提示联系管理员开权限。公开文档约定的是公告标题与 PDF 链接。 [公告索引文档](https://tushare.pro/document/2?doc_id=176) |
| `repurchase`、`share_float`、`new_share` | 回购的两次结果分别 35、229 条，结果里有其他标的，字段描述回购。解禁两个窗口均为成功空集。IPO 查询两个窗口各 11 条，按 `000901` 和认购代码 `080901` 核对均无匹配。 [回购](https://tushare.pro/document/2?doc_id=124) · [解禁](https://tushare.pro/document/2?doc_id=160) · [IPO](https://tushare.pro/document/2?doc_id=123) |
| `daily`、`adj_factor`、`daily_basic`、`stk_limit`、`suspend_d` | 两期成功，能看行情、因子、股本、涨跌停和停复牌。两次除权日的 `daily.pre_close` 分别为 28.37 和 11.83 元。用 `daily_basic.total_share`（万股）计算，登记日到除权日分别增加 73,265,099 和 125,179,897 股，与实际配股一致。必要的认购条款从发行资料取证。 [日线](https://tushare.pro/document/1?doc_id=27) · [每日指标](https://tushare.pro/document/2?doc_id=32) |

格力电器 `000651.SZ` 的公开增发为额外正对照。2012-01-11 记录明确为 `fo_type=公开`，发行 189,976,689 股、17.16 元，`old_sh_pre_plac_qty=44147832`、`old_sh_pre_plac_ratio=0.3`。公告口径是每 10 股最多优先认购 0.3 股（每股 0.03 股）。这个字段的实际量纲需与公告对照。广汇能源 2018 年的已知配股窗口也只返回一条非公开发行。 [格力增发公告](https://static.cninfo.com.cn/finalpage/2012-01-11/60429867.PDF#page=4) · [广汇配股结果](https://static.cninfo.com.cn/finalpage/2018-03-28/1204527139.PDF)

旧版 TuShare 的 `EquAllot` 确实提供配股，但走通联 DataYes，使用通联凭据。2018 年官方迁入 Pro 客户端时移除了 `Equity` 实现。现行官方接口目录和发布的数据技能清单中均未找到配股专用接口。原站认证正对照 `stock_basic`、`trade_cal` 均收到 `40101`，钥匙串为同一凭据。实际数据判断采用工作站代理的响应。 [旧版配股文档](https://github.com/waditu/tushare/blob/master/docs/datayes.rst#L250-L257) · [历史方法](https://github.com/waditu/tushare/blob/95fc6ad4804c3677d971bfc3297fea0bb292fee0/tushare/datayes/equity.py#L16-L38) · [Pro 切换](https://github.com/waditu/tushare/commit/b4be26992671b4cc810a4fc3d1c259db8b2fc54b) · [官方数据技能](https://tushare.pro/document/1?doc_id=473)

## 有实际数据的候选

东方财富配股页使用 `RPT_IPO_ALLOTMENT`。2026-12-02 17:19:58（北京时间）用 `SECURITY_CODE=000901` 匿名查 JSON，HTTP 200、`code=0`、`count=2`。两笔的配股价、每十股配售数、实际发行股数、登记、缴款起止、除权、上市日与发行人公告逐项相符。两笔的发行股数乘价格分别等于返回的募集总额 487,212,908.35 和 872,503,882.09 元。实际 `PLACING_RATIO` 一笔是数字 `3`，一笔是字符串 `"2.1"`。 [页面数据调用](https://data.eastmoney.com/newstatic/js/xg/pg.js) · [000901 可重现 JSON](https://datacenter-web.eastmoney.com/api/data/v1/get?reportName=RPT_IPO_ALLOTMENT&columns=ALL&source=WEB&client=WEB&sortColumns=EQUITY_RECORD_DATE&sortTypes=-1&pageSize=50&pageNumber=1&filter=%28SECURITY_CODE%3D%22000901%22%29)

`FIRST_NOTICE_DATE` 在本样本对应发行公告日，2014-10-13、2020-02-24，早期方案在此之前。实配数字是缴款完成后的结果，当前网页汇总记录可用于查找历史条款与对照原件，原件及其披露时点用于认定历史可见性。以上结论的实际对账范围为航天科技两次发行。 [2014 结果公告](https://static.cninfo.com.cn/finalpage/2014-10-24/1200323590.PDF) · [2020 结果公告](https://static.cninfo.com.cn/finalpage/2020-03-06/1207347653.PDF)

| 其他渠道 | 实测或留存读回 |
| --- | --- |
| Fuyao 除权事件 | 核验 2026-12-01 收盘留存对象 `c21aa753…`，读回 2014-10-24（`allotment_ratio=0.30`，`allotment_price=6.65`）和 2020-03-06（`0.21`，`6.97`）。可核对估值所需字段，登记、缴款、实际发行股数和新增股份上市日期要另取。 [留存源读取](../../apps/backend/src/ditto_apps/registry/infra/retained_fuyao.py#L42) |
| 新浪分红配股页 | HTML 可读两笔且关键日期、价格、比例匹配。表中部分股数为舍入值，用于定位和交叉核对。 [000901 原始页面](https://vip.stock.finance.sina.com.cn/corp/go.php/vISSUE_ShareBonus/stockid/000901.phtml) |
| 巨潮结构化 `p_stock2232` | 匿名请求到达后返回业务码 `451`、`token null`。两次的发行人 PDF 可公开直接核对。 |

## 社区线索与参数复验

2026-12-02 17:34–17:37（北京时间），用现有代理和同一凭据完成 26 个只读请求。增发以官方 `ts_code`、`ann_date`、`start_date`、`end_date` 为准。航天科技两个区间覆盖预案首披至新增股份上市，单日分别查预案、发行公告和发行结果。 [增发输入参数](https://tushare.pro/document/2?doc_id=494) · [分红输入参数](https://tushare.pro/document/2?doc_id=103)

| 复验 | 代理实际响应 |
| --- | --- |
| `stk_seasoned` 仅 `ts_code=000901.SZ` | 分别省略 `fields` 和传空字符串，均为业务码 `0`、69 列、同样 3 条非公开发行。 |
| `stk_seasoned` 改用认购代码 `080901.SZ` 或裸代码 `000901` | 两次均为业务码 `0`、0 条。 [认购代码原件](https://disc.static.szse.cn/download/disc/disk02/finalpage/2020-02-24/de2ce061-acb4-4780-adbd-ce3b48a5ba82.PDF#page=4) |
| `stk_seasoned` 仅日期范围 | 20140327–20141104 返回全市场 577 条，20190830–20200316 返回 250 条。两个区间在响应中按股票代码筛选，航天科技均为 0 条。 |
| `stk_seasoned` 仅 `ann_date` | 首披、发行公告及发行结果六个单日均为业务码 `0`，全市场分别返回 2、3、1 和 4、5、2 条，航天科技均为 0 条。同一参数查 20160527 返回航天科技已知的两笔非公开发行，查 20140716 命中官方样例中的平安银行。 |
| `dividend` 用该股加精确日期 | 分别用两次配股的登记日、除权日、发行公告日查 `record_date`、`ex_date`、`imp_ann_date`，六次均成功空集。同一股票用 `ex_date=20200702` 成功返回 1 条实际分红转增。 |
| `rights`、`anns_d` | `rights` 省略字段查股票和按两次发行结果日查询，三次均被代理以业务码 `2002` 拒绝。`anns_d` 改用精确发行结果公告日并省略字段选择，仍是业务码 `403`。 |

公开社区检索中未找到能复现 `stk_seasoned` 或 `rights` 返回付费配股条款的请求。Tushare 数据技能仓库的外部贡献者提交过接口目录补录，将 `stk_seasoned` 列入并描述其接口探测情况。AIstock 维护者报告已采集增发进程并验证 2026-10-30 分区，公开记录的内容是增发采集和校验。在 Tushare 的 `adj_factor` 讨论中，发帖用户明确用通达信 `gbbq` 验算公司行为。另两个开源实现把 Tushare 用作基础信息或行情源，配股价格和比例来自通达信的 `gbbq`、XDXR。 [社区目录补录提案](https://github.com/waditu/tushare-data/pull/1) · [AIstock 原始采集记录](https://github.com/licong01-cloud/AIstock/issues/7092) · [Tushare 用户反馈](https://github.com/waditu/tushare/issues/1951#issuecomment-7180947196) · [open_quant 数据说明](https://github.com/cb6e310/oq#readme) · [ashare 复权说明](https://github.com/Shiniese/ashare#readme)

复验支持 `stk_seasoned` 在现有代理未覆盖航天科技两个配股样本。`rights` 与 `anns_d` 仍处在请求被拒阶段，后续若得到网关方实际可重复的成功样例，可用上述公告字段复验。
