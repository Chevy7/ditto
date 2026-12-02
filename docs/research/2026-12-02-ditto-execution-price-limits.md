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

## Ditto 的实际执行来源

| 消费入口 | 涨跌停价的产生与消费 |
| --- | --- |
| A 股普通回测 | `stk_limit` 摄取为 `stock_limit`，按证券、交易日加入 `stock_execution`，保留 `limit_source_snapshot_id`。日期规则用来验证供应商价格以及明确无涨跌幅的情形。有冲突时登记 `unverified_price_limit`，该行的上下限置空并依执行缺口处理，估值锚仍可使用。 |
| ETF 普通回测 | `etf_daily.pre_close` 为基准，按当日声明的限幅与 `0.001` 元档位推导 `etf_execution.limit_up/limit_down`。有股息或折算时，相关校验还要求前收对上经核证的参考价。 |
| ETF Paper | 从固定规范版本读 `etf_execution` 已生成的上下限，再传入 Paper 撮合与价格预检。规则声明还提供报价档位、单位和回转。 |

现有 `etf_limit` 接口名仅登记在 Tushare 客户端的分页表。证券限价观察仍沿两条既有消费链。 [股票限价摄取](../../packages/data/src/ditto_data/sources/tushare/adapters/stock.py) · [股票规范执行输入](../../packages/data/src/ditto_data/services/market_status.py) · [执行边界校验与 ETF 推导](../../packages/execution/src/ditto_execution/reality/ordinary_equity.py) · [ETF Paper 读回](../../packages/application/src/ditto_application/queries/published_paper_inputs.py)

## 按固定版本对拍

- **A 股。** 12 月 2 日正式版 `9aa6f3fa…` 的 5,574 条 `stock_execution` 记录中，5,567 条有上下限。5,567 条的两项价格和 `limit_source_snapshot_id` 与同版 `stock_limit` 一致，其余 7 条保留空值。贵州茅台 `600519.SH` 为 1,629.17／1,332.95 元。对应原始观察 `437f3508…` 于北京时间 21:56:03.045 到达，共 5,659 行。
- **ETF。** 11 月 23 日、12 月 1 日和 12 月 2 日的三份留存 `stock_limit`，对 `3bd92492…` 的 13 只名册均覆盖 0/13。12 月 2 日 23:13:20.813 用现有代理只读取 `etf_limit`，返回全市场 2,246 行，固定池 13/13 只均有成对上下限。与当天 `etf_execution` 对照，13/13 只的两项价格全部一致。`510300.SH` 前收 4.159、涨停 4.575、跌停 3.743 元。该次取数属于事后对拍，观察晚于原正式 ETF 版本的 22:11:00.573 来源截止。
- **历史边界。** 同一代理读取 `159915.SZ` 的 2020-08-21 与 2020-08-24，原生上下限分别为 2.750／2.250 和 3.060／2.040 元，对应 10% 与 20% 两段。该两行的 `pre_close` 源字段为空，历史资格仍按各期实际证明判定。

追加历史全市场抽样。`etf_limit` 在 2014-03-03 和 2019-01-02 均返回成功空集，2022-08-31 和 2026-09-04 分别返回 1,179 和 2,146 行，宽基池两个样本均有 13 个唯一且有效的上下限对。这些点样本给出了接入前需要裁决的历史缺档情形。 [历史覆盖抽样](/Users/chevy/Desktop/code/ditto-local-123/.cache/local-123/etf-limit-historical-samples.json)

下一次需要提高执行限价资格时，可用现有供应商 `etf_limit` 取代已核证券日的推导限价，将命中率与差异集中在除权、折算、低价最小一档及历史换档日核对。逐日原始价和规则推导值均须带来源及可见截止，冲突时保留原件并只限制受影响的证券日。 [逐证券对拍](/Users/chevy/Desktop/code/ditto-local-123/.cache/local-123/native-limit-comparison.json)
