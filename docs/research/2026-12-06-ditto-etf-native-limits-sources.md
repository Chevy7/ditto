# 早期沪深 ETF 原生涨跌停价格接口

米筐 RQAlpha 的免费历史数据包补到了 **2014-01-02 至 2023-06-15 的 661,571 对厘位涨跌停价**。研究直接绑定正式 ETF 报价版本 `e97f22802561`，核验 2,301 个交易日、661,670 个成交报价键。每个键都有米筐记录且昨收同值。661,571 对上下限满足厘位、正价和价内校验，覆盖 2,218 个完整交易日。99 对为供应商双零，保留未知。 [逐键资格摘要](../../data/operations/local-130/etf-native-limit-coverage-20261206/rqalpha-early-etf-limit-qualification.json) · [候选 Parquet](../../data/operations/local-130/etf-native-limit-coverage-20261206/rqalpha-qualified-early-etf-limits.parquet)

## 免费米筐月包的对账

RQAlpha 官方提供场内基金日线月包供回测。其生成代码对场内基金使用不复权的 `get_price`，把 `prev_close`、`limit_up`、`limit_down` 与行情按证券写入 `funds.h5`。2026-12 月包可匿名读取，流式提取的 `funds.h5` 有 2,792 个场内基金代码，完整取得于 `2026-12-06T02:19:57.080913+08:00`，大小 266,642,760 字节，SHA-256 为 `d5eb815de7bf3ab9589dd53fe33ea29b030bff58fcd2e3b091c111e323d48124`。应答的 `Last-Modified` 为 `2026-11-30 20:56:54 UTC`。历史交易日、包时间和本系统实际观察时间各自留存。 [官方免费数据下载说明](https://github.com/ricequant/rqalpha/blob/master/docs/source/intro/install.rst) · [文件生成源码](https://github.com/ricequant/rqalpha/blob/master/rqalpha/data/bundle/daybar.py) · [场内基金字段合同](https://github.com/ricequant/rqalpha/blob/master/rqalpha/data/bundle/utils.py) · [官方包下载端点](https://bundle.assets.ricequant.com/bundles_v4/rqbundle_202612.tar.bz2)

从 2023-06-16 起至月包最后一日 2026-11-30，837 日中 **978,263 对已通过正式资格核验的限价全部同日逐值相同**，无缺键。早期 26,963 对旧分位价格加 2022 年控制日的 721 对也全部等于米筐限价按分四舍五入的结果。限价经 0.001 元整数倍核验，候选以每份基金人民币元存储。 [后期全量对账](../../data/operations/local-130/etf-native-limit-coverage-20261206/rqalpha-published-native-limit-exact-comparison.json) · [正式报价及旧精度基线](../../data/operations/local-130/etf-native-limit-coverage-20261206/etf-native-limit-full-coverage.json)

| 交易日 | ETF | 米筐昨收 | 米筐涨停／跌停 | 对照 |
| --- | --- | ---: | ---: | --- |
| 2014-01-02 | `510050.SH` | 1.571 | 1.728／1.414 | 沪市普通 ETF，交易所日线收盘 1.558 |
| 2014-01-02 | `159901.SZ` | 0.561 | 0.617／0.505 | 深交所归档昨收一致 |
| 2019-07-08 | `510050.SH` | 2.987 | 3.286／2.688 | 旧源 3.29／2.69 |
| 2019-07-08 | `159915.SZ` | 1.492 | 1.641／1.343 | 旧源 1.64／1.34，改革前 10% |
| 2020-08-21 | `159915.SZ` | 2.503 | 2.753／2.253 | 改革前最后一个交易日 |
| 2020-08-24 | `159915.SZ` | 2.546 | 3.055／2.037 | 深交所基金 20% 生效日 |
| 2020-11-16 | `588000.SH` | 1.439 | 1.727／1.151 | 沪市科创 ETF 首个交易日有非零上下限 |
| 2022-08-31 | `588000.SH` | 1.098 | 1.318／0.878 | 旧源 1.32／0.88 |
| 2023-06-15 | `159915.SZ` | 2.106 | 2.527／1.685 | 旧源 2.53／1.69 |
| 2023-06-16 | `510050.SH` | 2.602 | 2.862／2.342 | 正式厘位完全相同 |
| 2023-06-16 | `159915.SZ` | 2.179 | 2.615／1.743 | 正式厘位完全相同 |
| 2023-06-16 | `588000.SH` | 1.080 | 1.296／0.864 | 正式厘位完全相同 |

661,571 个候选只涵盖正式名册的沪深 ETF。72 条含来源 OHLC 差异，两套 OHLC 均在限价内，前收均相同，逐行附 `source_ohlc_exact` 并保留差异账。99 对双零内，96 对恰在正式挂牌日与米筐首行，其余三对为 2022-02-25 的 `515520.SH`、`512920.SH` 与 `511310.SH`。首行和双零均缺乏把交易日定为无涨跌幅限制的证据。 [OHLC 差异及两路价格](../../data/operations/local-130/etf-native-limit-coverage-20261206/rqalpha-early-etf-ohlc-differences.jsonl) · [99 对零值及挂牌上下文](../../data/operations/local-130/etf-native-limit-coverage-20261206/rqalpha-early-etf-zero-pair-lifecycle-context.jsonl)

96 个挂牌首日包括沪市 72 个和深市 24 个，集中在 2014 至 2018 年。上交所历史 ETF 细则给出首日前收口径，深交所对深证 100 ETF 的历史问答明确规定首日即有 10% 涨跌幅。仍须按各标的当期规则、行情参考价和具体字段核验。东财掘金的 `get_history_symbol` 提供历史 `pre_close`、`upper_limit` 和 `lower_limit`，其中 `510300.SH` 的 2021-03-01 至 03-03 及 2022-01-13 四组公开样例与米筐逐值一致。99 个目标键尚无该接口的实际回执。 [上交所历史细则](https://star.sse.com.cn/assortment/fund/etf/rules/c/c_20150911_3985181.shtml) · [深交所 ETF 首日规则](https://www.szse.cn/aboutus/trends/news/t20060417_517445.html) · [东财掘金基金接口](https://emt.18.cn/api/quant-help/data/fund.html)

## 其他接口的实测边界

上交所公开 `yunhq` 的 `dayk` 能查到 2014 年 `510050` 和 2020 年上市的 `588000` 日线，字段为日、OHLC、量、额。`snap/510050?select=up_limit,down_limit` 则返回 2026-12-04 的 3.185／2.606，正式数据同值。强制指定日期 2023-06-16 后，应答仍标记 2026-12-04。上证信息历史商业服务另列证券基本信息文件，所需历史字段与样本需向现有合法接入方核实。 [上交所公开走势](https://www.sse.com.cn/market/price/trends/index.shtml?code=SH510050) · [上交所实时限价接口](https://yunhq.sse.com.cn:32042/v1/sh1/snap/510050?select=up_limit,down_limit) · [上证信息历史行情产品](https://www.sseinfo.com/services/assortment/historical/)

深交所当前 `1815_stock_snapshot` 基金表对早期查询回送归档边界，`1815_stock` 的 `TABKEY=tab2` 可按单日取 2014、2019、2020、2022、2023 历史行，字段包括正式前收和 OHLC。2023-06-15 的 `159915` 读回前收 2.106 和收盘 2.179，归档表缺少涨跌停价字段。深交所 2020 年技术通知说明，静态参考信息和实时行情快照会发布证券涨跌幅限制参数。 [深交所归档行情](https://www.szse.cn/market/trend/archive/index.html?code=159915) · [深交所涨跌幅技术通知](https://www.szse.cn/marketServices/technicalservice/notice/t20200529_577838.html)

准数据 REST `/api/zhunzi_v1/hist-quotes/etf/daily` 有不复权的 `limit_up/down`，其公开文档样例中 7 个沪深证券日与正式限价逐值相同。实测从 2014、2019、2020、2023 到 2026 样本的无凭据请求均返回 403／`A0301`。网盘档案与服务简介给出不同起点，旧期资料仍需实际年度权限。RQData 的独立 REST 实测 401，聚宽场内基金文档列 `high_limit/low_limit`，迅投 `stoppricedata` 属 VIP 且公开案例为股票。Wind 公开说明列历史行情服务，理杏仁基金 K 线列 OHLC 及复权字段。这些接口暂未取得目标期的实值样本。 [准数据 ETF REST](https://docs.zhundata.cn/hist-quotes-api.html#etf-日线行情查询) · [准数据网盘目录](https://docs.zhundata.cn/hist-data-cloud.html) · [RQData 取数鉴权](https://www.ricequant.com/doc/rqdata/http/data-process) · [聚宽基金行情字段](https://www.mytest.demo.joinquant.com/help/data/fund) · [迅投历史限价权限](https://dict.thinktrader.net/dictionary/stock.html) · [Wind 历史行情说明](https://www.wind.com.cn/mobile/WDS/marketdata/zh.html) · [理杏仁 ETF K 线合同](https://www.lixinger.com/api/open-api/html-doc/cn/fund/candlestick)

## 历史规则和发布口径

普通沪深 ETF 按每份 0.001 元报价。一般日限价以该日交易所参考前收乘当期比例，再四舍五入至合法价位。深圳自 2020-08-24 起将公告指定的创业板基金调至 20%，上海自 2020-08-21 起按科创股票或其他 20% 成分及交易所名单认定。在上市首日、除权除息、份额折算和复牌等证券日，应首先确认交易所参考价及适用状态。历史规则复算可以为缺字段提供独立核验，交易所或供应商的历史限价字段及其版本证据支撑原生数据归档。消费、回测和执行继续从带有效期及快照的正式标准数据读取。 [沪市历史 ETF 交易细则](https://www.sse.com.cn/assortment/fund/etf/rules/c/c_20150911_3985181.shtml) · [深市 ETF 交易单位](https://www.szse.cn/www/investor/warning/t20210104_584079.html) · [沪市 20% 通知](https://etf.sse.com.cn/ruleguide/business/c/5287913.shtml) · [深市 20% 生效日](https://www.szse.cn/aboutus/trends/conference/t20200821_580925.html)
