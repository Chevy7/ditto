# local-130 ETF 场内份额补数接口

12 月 6 日的结构化复查新增两个值得定点验证的供应商入口。理杏仁的接口单列场内份额。RQData 的公开样例在一个深市货币 ETF 的 12 个交易日与交易所精确值一致。公开接口复验未新增可采信的目标键。现有分母为 713 个早期交易日的 28,863 个深市键和 13 个沪市键，另有 2025-05-19 的 20 个深市跨境 ETF 键及 2018-01-25 的 `511760.SH` E 类键。 [既有缺口](../evidence/734-local-handoff/local-130-use-acceptance.md) · [逐日逐券分母](../../.cache/local-130/issuer-archive-20261204/remaining-originals-current.json)

## 公开结构化接口复验

- **深交所基金子站历史规模。** 01:14 上海时间直接请求 `fund_jjgm`，四份 XLSX 的返回日期均正确，列为 `基金规模(份)`。5 月 16 日和 20 日的 20 只目标 ETF 均逐份吻合已存主站工作簿，21 日也全部有值。5 月 19 日全表 741 行，20 只目标均缺。子站与主站 JSON 样本 `current_size` 只到万份两位，需逐份时取 XLSX。 [5 月 16 日](https://fund.szse.cn/api/report/ShowReport?SHOWTYPE=xlsx&CATALOGID=fund_jjgm&TABKEY=tab1&txtStart=2025-05-16&txtEnd=2025-05-16) · [5 月 19 日](https://fund.szse.cn/api/report/ShowReport?SHOWTYPE=xlsx&CATALOGID=fund_jjgm&TABKEY=tab1&txtStart=2025-05-19&txtEnd=2025-05-19) · [5 月 20 日](https://fund.szse.cn/api/report/ShowReport?SHOWTYPE=xlsx&CATALOGID=fund_jjgm&TABKEY=tab1&txtStart=2025-05-20&txtEnd=2025-05-20) · [既有精度对照](../../.cache/local-130/expanded-20261203/szse-2025-05-19-adjacent-20-exact-exchange-reconciliation.json)
- **深市早期边界。** 01:11 的两站 `159915` 日请求在 2014-01-02、2016-12-02 均为零行。01:13 请求 `159902` 的 2016-12-05 至 08 日，两站 XLSX 字节一致，SHA-256 为 `7b8c703dab5a0746066468b2675fdb20d383ad450bac46a3a22bc9ca6df9a0fb`，只返回 7 日和 8 日的 618,426,849 份及 616,926,849 份。12 月 3 日留存回执还有 5 日。该结果支持公开日档会滚动，保留已核定回执。既有两只 ETF 的公开镜像早期采用成交量与换手率估算，重合日只核到百份精度。 [12 月 6 日深交所工作簿](https://fund.szse.cn/api/report/ShowReport?SHOWTYPE=xlsx&CATALOGID=fund_jjgm&TABKEY=tab1&txtStart=2016-12-05&txtEnd=2016-12-08&txtDm=159902) · [12 月 3 日回执](../../.cache/local-130/continuation/official-etf-share-159902.jsonl) · [镜像方法](https://etf.zluna.ai/) · [镜像精度复核](../../.cache/local-130/expanded-20261203/szse-archived-community-two-ticker-comparison.json)
- **沪市目标。** 早期 13 键是 `510710.SH` 2015 年 6 月的 6 天和 `511980.SH` 2015 年 11 月的 7 天。`511760.SH` 的 2018-01-25 是 E 类最后运作日，已有两项 Tushare 份额接口均缺当日记录，1 月 24 日的两个接口值也有冲突。三个代码应作为独立的目标测试。 [逐键分母](../../.cache/local-130/issuer-archive-20261204/remaining-originals-current.json) · [既有结构化复查](../evidence/734-local-handoff/local-tickets/local-130.md)

## 有授权时优先验证的入口

| 来源 | 字段、覆盖与实测约束 |
| --- | --- |
| [理杏仁基金份额](https://www.lixinger.com/api/open-api/html-doc/cn/fund/shares) | `POST /api/cn/fund/shares`，按代码和起止日，单窗上限 10 年。 `et_shares` 是场内份额，`s` 是总份额。正确设置 gzip 后无 Token 请求实际返回 HTTP 401。其 `159915` 展示页标注基础数据源为深交所、每日 08:30 更新，早期保留范围、目标日期和摘牌 E 类覆盖仍待样本。 [159915 数据说明](https://www.lixinger.com/equity/fund/detail/sz/159915/159915/shares) |
| [RQData 日度份额](https://assets.ricequant.com/doc/rqdata/python/fund-mod#fund-get-daily-units) | `fund.get_daily_units` 按代码与日期，`units` 定义为期末总份额，单位为份。其 `159001` 2026-04-15 至 30 的公开样例 12 行与主站 XLSX 逐日逐份相同，4 月 15 日为 17,065,207 份。样本支持该标的的同日一致性。不同份额类别及早期、摘牌覆盖要另验，真实取数需 RQData 授权。 [交易所样本](https://www.szse.cn/api/report/ShowReport?SHOWTYPE=xlsx&CATALOGID=scsj_fund_jjgm&TABKEY=tab1&txtStart=2026-04-15&txtEnd=2026-04-30&txtDm=159001&jjlb=ETF) · [取数认证](https://assets.ricequant.com/doc/rqdata/http/data-process) |
| [369 ETF 清算份额](https://www.369.top/docs/etf/share) | `GET /api/a/etf/share`，`date` 为清算所属日，`shares_w` 为万份。文档范围为深市 2017-06 起和沪市 2021 起，所以只考虑 2025 年 20 键。该接口要求基础版及以上，无 Key 请求实际返回 HTTP 401。 |
| [AmazingData](https://amazing.ptradeapi.com/) · [集思录](https://www.jisilu.cn/data/etf/) | 前者 `InfoData.get_fund_share` 按沪深 ETF 返回日期索引，需登录，已公开合同缺少单位、场内分项和最早日期。后者历史查询器仅会员可用，份额以盘前口径记录。若能获得历史样本，需用真实交易日历和相邻对照验证盘前与前一交易日盘后关系。 [查询器](https://www.jisilu.cn/data/fund/amount/) |

## 小样验收

优先要求理杏仁和 RQData 给出 `159915` 的早期样本及一个已有场内、总份额差异的日期，另取一只 2025-05-19 跨境 ETF 的 5 月 16、19、20 日及三只沪市目标的目标日和已存对照日。对照要同时核实交易所、交易代码、份额类别、统计所属日、单位、精度及实际接口取得时间。5 月 19 日的 20 个供应商存量值全部等于 5 月 16 日交易所值，5 月 20 日有 15 个数值变化，因此只有能证明 19 日归属的清算记录才可签收。通过的小样按同口径扩大，真实缺值保留原因与分母。规模展示可给最近合格日期，相邻日两端都合格才计算份额变化。 [原日期对照](../../.cache/local-130/expanded-20261203/szse-2025-05-19-adjacent-20-exact-exchange-reconciliation.json) · [用途验收](../adr/0019-data-availability-by-use.md)
