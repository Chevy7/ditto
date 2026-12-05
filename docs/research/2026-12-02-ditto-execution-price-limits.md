# A 股与 ETF 涨跌停价的来源与使用

核对日期为 2026 年 12 月 2 日。

## 数据供应商

Tushare 的正式更新日志记载，2026 年 9 月 7 日将 ETF 涨跌停数据从 `stk_limit` 迁至 `etf_limit`。`stk_limit` 的说明仍写「包含 A/B 股和基金」，其输出表的 `asset_type` 写为 `STK`。`etf_limit` 明确提供沪深 ETF 的证券代码、交易日、`up_limit` 和 `down_limit`，并可显式请求 `pre_close`、`asset_type` 和 `exchange`。文档给出的 08:40 左右为预期更新时间，实时资格仍以当日的实际观察时刻和完整性为准。文档示例使用了迁移前的日期，历史可用区间与账户权限应按实际响应确认。 [Tushare 更新日志](https://tushare.pro/document/1?doc_id=9) · [股票涨跌停接口](https://tushare.pro/document/2?doc_id=183) · [ETF 涨跌停接口](https://tushare.pro/document/2?doc_id=491)

## 交易所

深交所集中竞价行情的 STEP 消息直接发布涨停价和跌停价，分别为 `MDEntryType` 的 `xe` 和 `xf`，价格在 `MDEntryPx`。该协议定义了无价格限制的专用取值。开市前另按证券与竞价时段发布 `cashauctionparams`，包括价格档位、是否设限、百分比或绝对变动额。深交所技术问答说明，依参数推导时须按相应公式计算，再按价格档位四舍五入。 [深交所 STEP 行情规范 Ver1.17](https://www.szse.cn/www/marketServices/technicalservice/interface/P020250328368855912431.pdf#page=30) · [深交所数据文件规范 §3.4](https://www.szse.cn/www/marketServices/technicalservice/interface/P020250328367238567039.pdf) · [深交所交易系统问答第 17–18 项](https://www.szse.cn/www/marketServices/technicalservice/introduce/P020180328467244590967.pdf#page=49)

上交所 2026 年《交易规则》第 3.3.11、3.3.13 与 3.3.17 条规定基金价格档位、通常限幅和计算取整。低价证券还可能触发最小一档的规则。第 4.3.3 条规定除权除息日通常以该日的除权除息参考价为涨跌幅基准。用上一根未复权日线的实际收盘价代入时，除权除息日就可能偏离交易所当日价格界限。深交所 2026 年规则也分别约定基金通常限幅、适用 20% 的基金类别和按价档计算的办法。 [上交所 2026 年交易规则](https://www.sse.com.cn/lawandrules/sselawsrules2025/stocks/exchange/c/c_20260424_10816482.shtml) · [深交所 2026 年交易规则第 3.3.11–19 条](https://docs.static.szse.cn/www/lawrules/rule/trade/current/W020260424690713155663.pdf#page=12)

## 量化回测框架

聚宽把 `high_limit` 和 `low_limit` 作为当日可读取的数据字段，基金历史行情也提供对应字段。米筐 RQAlpha 的 Bar 价格板从当前证券和当前阶段的行情读取 `limit_up`、`limit_down`。其撮合器启用限价约束时，将这些价格和证券档位传入触及上限或下限的判定，随后按模拟撮合策略处置订单。此处能确认的是框架实际消费行情限价字段，成交行为还取决于撮合模型。 [聚宽股票数据](https://test.demo.joinquant.com/help/data/stock) · [聚宽基金数据](https://www.mytest.demo.joinquant.com/help/data/fund) · [RQAlpha Bar 价格板](https://github.com/ricequant/rqalpha/blob/0bf04946e8250b457e30c3c81d338a6b925da0bb/rqalpha/data/bar_dict_price_board.py#L27-L39) · [RQAlpha 撮合器](https://github.com/ricequant/rqalpha/blob/0bf04946e8250b457e30c3c81d338a6b925da0bb/rqalpha/mod/rqalpha_mod_sys_simulation/matcher/base.py#L192-L218) · [RQAlpha 涨跌停判断](https://github.com/ricequant/rqalpha/blob/0bf04946e8250b457e30c3c81d338a6b925da0bb/rqalpha/utils/price_limits.py#L13-L36)

从这些原件可推导出适合执行验收的优先级。优先消费已核证的同证券、同交易日原始上下限，绑定来源快照与实际可见截止。证券类别、价档、有效期与回转规定仍有独立用途。历史缺原价且具备交易所基准价、当日规则和取整证据的记录，可以标明为推导值并用于相应研究。来源冲突、来源缺件和交易所明确无涨跌幅限制需要各自有可读的含义。

## 12 月 2 日正式冻结版的执行来源

| 消费入口 | 涨跌停价的产生与消费 |
| --- | --- |
| A 股普通回测 | `stk_limit` 摄取为 `stock_limit`，按证券、交易日加入 `stock_execution`，保留 `limit_source_snapshot_id`。日期规则用来验证供应商价格以及明确无涨跌幅的情形。有冲突时登记 `unverified_price_limit`，该行的上下限置空并依执行缺口处理，估值锚仍可使用。 |
| ETF 普通回测 | `etf_daily.pre_close` 为基准，按当日声明的限幅与 `0.001` 元档位推导 `etf_execution.limit_up/limit_down`。有股息或折算时，相关校验还要求前收对上经核证的参考价。 |
| ETF Paper | 从固定规范版本读 `etf_execution` 已生成的上下限，再传入 Paper 撮合与价格预检。规则声明还提供报价档位、单位和回转。 |

生成上述正式冻结版时，`etf_limit` 接口名已登记在 Tushare 客户端的分页表。ETF 执行仍使用当时的日期规则。 [股票限价摄取](../../packages/data/src/ditto_data/sources/tushare/adapters/stock.py) · [股票规范执行输入](../../packages/data/src/ditto_data/services/market_status.py) · [执行边界校验与 ETF 推导](../../packages/execution/src/ditto_execution/reality/ordinary_equity.py) · [ETF Paper 读回](../../packages/application/src/ditto_application/queries/published_paper_inputs.py)

## 按固定版本对拍

- **A 股。** 12 月 2 日正式版 `9aa6f3fa…` 的 5,574 条 `stock_execution` 记录中，5,567 条有上下限。5,567 条的两项价格和 `limit_source_snapshot_id` 与同版 `stock_limit` 一致，其余 7 条保留空值。贵州茅台 `600519.SH` 为 1,629.17／1,332.95 元。对应原始观察 `437f3508…` 于北京时间 21:56:03.045 到达，共 5,659 行。
- **ETF。** 11 月 23 日、12 月 1 日和 12 月 2 日的三份留存 `stock_limit`，对 `3bd92492…` 的 13 只名册均覆盖 0/13。12 月 2 日 23:13:20.813 用现有代理只读取 `etf_limit`，返回全市场 2,246 行，固定池 13/13 只均有成对上下限。与当天 `etf_execution` 对照，13/13 只的两项价格全部一致。`510300.SH` 前收 4.159、涨停 4.575、跌停 3.743 元。该次取数属于事后对拍，观察晚于原正式 ETF 版本的 22:11:00.573 来源截止。
- **历史边界。** 同一代理读取 `159915.SZ` 的 2020-08-21 与 2020-08-24，原生上下限分别为 2.750／2.250 和 3.060／2.040 元，对应 10% 与 20% 两段。该两行的 `pre_close` 源字段为空，历史资格仍按各期实际证明判定。

追加历史全市场抽样。`etf_limit` 在 2014-03-03 和 2019-01-02 均返回成功空集，2022-08-31 和 2026-09-04 分别返回 1,179 和 2,146 行，宽基池两个样本均有 13 个唯一且有效的上下限对。这些点样本给出了接入前需要裁决的历史缺档情形。 [历史覆盖抽样](/Users/chevy/Desktop/code/ditto/.cache/local-123-production/evidence/etf-limit-historical-samples.json)

## 原生限价接入候选

- A 股 `stk_limit` 与 ETF `etf_limit` 复用日期校验、来源留存及按证券交易日关联的逻辑。可信原生上下限进入执行表，同时记录来源快照。日期规则、正确的除权参考价和实际成交区间用于核验。出现冲突时保留原件和估值，该证券日的执行资格挂起。
- 新建 ETF 历史研究可在原生缺档时按已核参考价、当日规则和最小档位推导。`etf_execution.price_limit_source` 按证券日写为 `native` 或 `rule_derived`。发布清单列出推导的证券日数。原有固定版本仍可按原身份读回。
- 新 ETF 正式收盘登记要求当日有成交的标的具备原生两价。缺档留在 ETF 收盘修补，源数据补到后可完成同业务日登记，A 股范围独立推进。ETF Paper 和正式人工建议按固定版本核验原始记录、值、身份和截止。ETF 行情沿既有 D+1 可知口径。真实次日 Paper 读回与人工建议的资格测试使用各自的截止。

逐证券对拍、源截止和历史抽样见下列证据。 [12 月 2 日逐证券对拍](/Users/chevy/Desktop/code/ditto/.cache/local-123-production/evidence/native-limit-comparison.json) · [原生限价调度与正式登记](../../packages/application/src/ditto_application/processes/ingestion/advance_history.py) · [Paper 原件核验](../../packages/application/src/ditto_application/queries/published_paper_inputs.py)

隔离验收使用正常摄取入口留存 12 月 2 日 2,246 行，上游快照为 `snapshot:tushare:etf_limit:sha256:9367d5d353a636412e347cf56e45f857cffa49080f08e3ee616fffac1363bd72`，实际观察时刻为北京时间 23:39:05.881637。候选 `d12193cd2cccfdfcfe347921652e217da9770ad6b723911cdcaa0d09bb8008a0` 的来源截止为 23:55:32.264652。固定宽基池当天 13/13 成对读回原价，前一交易日 13/13 明确标记为 `rule_derived`。候选执行窗共登记 286 个推导证券日。以 12 月 3 日 00:00 的知识截止回放，`510300.SH` 的 Paper 读回为 4.575／3.743 元。前一日的推导、早于限价观察的截止和原正式旧版均被新执行入口拒绝。旧版两日执行表与原发布指针核对一致。 [真实源留存与回放回执](/Users/chevy/Desktop/code/ditto/.cache/local-123-production/evidence/replay-native.json)

## 12 月 4 日补核历史精度与开源做法

沪深交易所早已有基金 `0.001` 元报价档位。上交所 2012 年修订的交易规则第 3.4.11、3.4.13 条给出基金价档与限价取整，深交所 2020 年基金交易细则第八条同样给出 `0.001` 元。上交所 2022 年 8 月的市场参与者接口规范已将 `cpxx0201MMDD.txt` 的价格档位和涨跌幅上下限定义为 `N11(3)`，另有涨跌幅限制类型字段帮助判断上下限的适用性。 [上交所 2012 年修订规则](https://www.sse.com.cn/lawandrules/sselawsrules/repeal/rules/c/c_20230418_5720138.shtml) · [深交所 2020 年基金交易细则](https://docs.static.szse.cn/www/disclosure/notice/W020201204583453961510.pdf#page=3) · [上交所 2022 年接口规范](https://www.sse.com.cn/services/tradingtech/development/c/10781338/files/b251f026187849cdb57db7d4e2205269.pdf#page=78)

按归档的 SHA-256 复核并读取 Ditto 所用网关的 `etf_limit` 留存返回。2023 年 6 月 15 日，沪市 640 对、深市 612 对，全部只到整分。6 月 16 日，沪市 627／639 对、深市 608／612 对至少一端落在非整分的档位。6 月 16 日是现有样本支持的来源精度分界。Tushare 公开日志记载 2026 年 9 月 7 日的接口迁移，精度损失发生在哪一环节仍待供应商确认。 [6 月 15 日留存返回](/Users/chevy/Desktop/code/ditto/.cache/local-130/expanded-20261203/etf-native-precision-originals/objects/c32561c3e1296af36bbcc54de084d393445f7779be480fae836f2eabd091a360.json) · [6 月 16 日留存返回](/Users/chevy/Desktop/code/ditto/.cache/local-130/expanded-20261203/etf-native-precision-originals/objects/f5f87f17fdb9ea9b77d9da724d84fa7b5402f879eb164ef0c994e3c00b7404bc.json) · [Tushare 更新日志](https://tushare.pro/document/1?doc_id=9)

复算 2019 年定点留证的 8 个行情越界证券日。用 `fund_daily.pre_close`、当时的 10% 限幅和 `0.001` 元档位重算，8 个成交区间都落在推导上下限内。将这 8 对推导价再四舍五入到分，逐对匹配 `etf_limit` 返回，8 次 `stk_limit` 定点查取均为空。比如 2019 年 8 月 15 日沪市 `510440.SH` 的基准价为 1.451 元，推导跌停价为 1.306 元，日内最低也是 1.306 元，而 `etf_limit` 返回 1.31 元。这组样本支持「历史返回只保留到分」，精确原价仍需按使用场景核证。 [逐证券三接口回执](/Users/chevy/Desktop/code/ditto/.cache/local-130/expanded-20261203/etf-native-2019-quote-limit-conflicts-originals.json)

- **需要精确价格时取原始字段。** 交易所提供产品参考文件或实时行情快照。商业 API 也可以取专门字段，例如米筐 `get_price` 支持 ETF tick，返回表列出 `prev_close`、`limit_up` 和 `limit_down`。历史补证前先查请求证券、日期、原始精度与账户权限，再按实际覆盖决定是否接入。 [上交所产品字段](https://www.sse.com.cn/services/tradingtech/development/c/10781338/files/b251f026187849cdb57db7d4e2205269.pdf#page=78) · [深交所快照及参数说明](https://www.szse.cn/www/marketServices/technicalservice/introduce/P020180328467244590967.pdf#page=49) · [米筐行情 API](https://www.ricequant.com/doc/rqdata/python/generic-api.html#get-price)
- **研究回测允许显式近似。** Qlib 可以按涨跌幅阈值或买卖方向各自的表达式判断是否可成交，输出为交易限制布尔值。OSkhQuant 从昨收推导并用行情高低价校验，越界时跳过限价校验。该实现的公共限价计算仍统一取两位，适合用来理解宽松回测的行为边界。ETF 按交易所规则重建时应使用当日有效参考价、适用限幅和 `0.001` 元档位按规则取整。 [Qlib 限价判断](https://github.com/microsoft/qlib/blob/54355232463878d2eebb91fe0ee5fa7fa1f5976c/qlib/backtest/exchange.py#L273-L292) · [OSkhQuant 两位推导](https://github.com/khscience/OSkhQuant/blob/84b8eb8df70c97288074a0f55f6122043a331bad/khTrade.py#L61-L66) · [OSkhQuant 越界处理](https://github.com/khscience/OSkhQuant/blob/84b8eb8df70c97288074a0f55f6122043a331bad/khTrade.py#L293-L314) · [深交所计算口径](https://www.szse.cn/www/marketServices/technicalservice/introduce/P020180328467244590967.pdf#page=49)

Ditto 可复用现有的 `rule_derived` 供允许推导的历史回测，并在普通 ETF 收盘发布使用相同资格。前提是当日参考价、限幅和档位可核，重算后与成交高低价相容。遇分红、折算或 10%／20% 切换，按有日期证据的参考价和规则裁决。Paper 继续在涉及的证券日读取有来源快照的原价。只有具体策略确实需要早期精确成交回放时，才按证券和日期试取其他供应商或交易所留档，并先做有重叠期的逐价对拍。 [Ditto 规则推导与冲突判定](../../packages/execution/src/ditto_execution/reality/ordinary_equity.py#L823) · [正式 ETF 收盘门](../../packages/application/src/ditto_application/processes/ingestion/advance_history.py#L310) · [Paper 原生价格读取](../../packages/application/src/ditto_application/queries/published_paper_inputs.py#L203)
