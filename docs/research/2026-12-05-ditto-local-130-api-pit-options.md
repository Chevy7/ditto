# local-130 历史接口补数与使用边界

本轮历史补数通过结构化接口取得。标准发布固定接口回执、业务日期、可证明的披露或生效日期和实际取得时间。查询、选股、回测和执行绑定这些发布。已有历史缺口沿 12 月 4 日按用途验收的裁决，以下选项供讨论。 [ADR 0019](../adr/0019-data-availability-by-use.md) · [local-130 验收台账](../evidence/734-local-handoff/local-tickets/local-130.md)

## 业界做法

- ALFRED 用 `realtime_start` 和 `realtime_end` 指定历史时点可见的版本。Tushare `adj_factor` 的请求维度是证券和交易日，输出为证券、交易日和因子。标准发布可补齐接口当前提供的历史值，并登记本次实收时间。严格供应商回放仅接受决策截止已可验证的版本。 [ALFRED 版本区间](https://fred.stlouisfed.org/docs/api/fred/realtime_period.html) · [Tushare 复权因子](https://tushare.pro/document/2?doc_id=28)
- LEAN 建议用历史动态证券池，避免使用存续到回测结束的标的。其 `ScaledRaw` 用算法时点以前的分红和拆合股调整历史行情，亦有因子精度不足时缩短支持窗的做法。Feast 在样本时间向过去查找，并以数据集时效界限约束取值。Ditto 可据此保留历史名册和缺值分母，按策略核对所需字段。 [LEAN 研究手册](https://www.quantconnect.com/docs/v2/writing-algorithms/key-concepts/research-guide) · [LEAN 复权模式](https://www.quantconnect.com/docs/v2/writing-algorithms/securities/asset-classes/us-equity/requesting-data#05-Data-Normalization) · [LEAN 精度处理](https://www.quantconnect.com/docs/v2/writing-algorithms/historical-data/common-errors#06-Numerical-Precision) · [Feast 时点连接](https://docs.feast.dev/getting-started/concepts/point-in-time-joins)

## 待讨论的使用范围

1. **早期行情与复权。** 10 月 3 日前未找到当时可用的供应商复权版本。现有候选的价格动量在默认决定截止下，从 10 月 20 日至 12 月 4 日连续 34 个交易日覆盖齐全。建议严格回放依各策略的合格窗口开通。若有更早的策略需求，先定策略、名册、字段和起点，再用带时点的接口、未复权标准行情及已知公司行动验证是否能发布独立的历史重建版本。重建结果应标明来源、规则和可用范围。 [逐日验收](../evidence/734-local-handoff/local-tickets/local-130.md#12-05-1202-全市场候选续验)
2. **早期名册与交易状态。** Tushare `bak_basic` 按日提供历史股票列表。现有四个交易日接口样本如下。建议用它补核有实际研究需求的历史名册，按上市、退市、改码和停复牌接口校对。退市样本按当时状态进入分母，未知身份或状态单列，依赖可交易性的策略逐键检查。 [历史列表文档](https://tushare.pro/document/2?doc_id=262) · [四日接口回执](../../.cache/local-130-big-ready-20261205/tushare-historical-roster-interface-probe.json)

   | 交易日 | 名册 | 同日日线 | 仅名册 | 仅日线 |
   | --- | ---: | ---: | ---: | ---: |
   | 2026-09-30 | 5,577 | 5,561 | 17 | 1 |
   | 2026-12-04 | 5,586 | 5,578 | 8 | 0 |
   | 2018-01-02 | 3,477 | 3,282 | 228 | 33 |
   | 2016-01-04 | 0 | 2,592 | 0 | 2,592 |

   12 月 4 日的三只未映射代码都出现在历史名册中，上市日均为 `0`。继续记录为身份待确认。 [三条上市日接口回执](../../.cache/local-130-big-ready-20261205/unmatched-status-bak-basic-probe.json)

3. **合并财报。** 台账有 302 个整表缺键。另一次口径审计发现 647 个披露键缺对应截止的合并版本，其中 633 个已有更晚观察。两次盘点按各自范围和截止使用。若历史财务策略确有需要，可用 RQData `get_pit_financials_ex` 定点验证。其文档列出报告期、历史查询日、公告日期、当期或比较期标志及版本选择。采信仍需核对合并范围、单位、历史可见时间和实收时间，缺值保持未知。覆盖要先在受影响策略的日期与字段上实测。 [财报口径台账](../evidence/734-local-handoff/local-tickets/local-130.md#12-05-合并报表口径修正) · [RQData PIT 财务](https://assets.ricequant.com/doc/rqdata/python/stock-mod#get-pit-financials-ex)
4. **ETF 份额与历史限价。** 截至 12 月 3 日有 715 个市场日待取得合格场内份额，其中 713 个早于深交所日档可核范围。专用接口按交易日和交易所请求，以万份计量，跨境 ETF 可能晚到。规模展示沿用最近合格观察并标实际日期，份额变化和流量只在相邻交易日两端同口径合格时计算。另有 2,301 个早期日缺合格原生限价。若要支持命中该范围的精确成交回放，先确定策略需要的日期、ETF 范围和原生限价精度，按范围验证接口覆盖。 [历史覆盖与使用边界](../evidence/734-local-handoff/local-130-use-acceptance.md) · [Tushare ETF 份额](https://tushare.pro/document/2?doc_id=408)
