# ETF 日度份额的到达时间与缺测处理

2026-12-04，local-130。用官方接口契约、Ditto 只读实测和开源项目的公开原记录核对。下文观测时刻均为北京时间。

## Tushare 两个接口的时钟

`fund_share` 的 `trade_date` 是交易或变动日期，`fd_share` 单位万份，查询含沪市、深市及场外市场，单次上限 2,000 行。官方列出的可调积分和频率不包含固定发布时间。`etf_share_size` 是 ETF 专用接口，`total_share` 单位万份，单次上限 5,000 行，需 8,000 积分。其文档称交易所在次日约 08:30 更新上一交易日，数据分批入库，部分海外 ETF 会更晚。08:30 只用于理解后者的采集窗口。 [基金规模接口](https://tushare.pro/wctapi/documents/207.md) · [ETF 份额规模接口](https://tushare.pro/wctapi/documents/408.md)

2026-12-04 02:01，`fund_share` 的 12-03 交易日记录仍为空。23:39 只读同一网关，12-03 返回 1,745 行，12-04 仍返回 0 行。只能确认 12-03 数据在 02:01 后、23:39 前到件，不能由两次观察推出准确的首见时间或判断整个 T+1 都没有数据。12-03 的两所原表另覆盖 1,738 个经行情回执确认的场内标的，份额覆盖需要比对证券身份、市场、业务日、分页和口径。网关首见与工作台合格完成是各自的时点。 [12-03 交易所核验与实物读回](../evidence/734-local-handoff/local-tickets/local-130.md#L470)

11 月留存也有相同的差别。11-23 业务日的源载荷最早留存于 11-24 17:41，完整市场回执首次出现于 11-25 02:05。11-24 至 11-26 的首份完整回执在各自 T+2 凌晨出现。这些是观测与回执时刻，不能作供应商每天的承诺。 [11 月已留存的时间与回执](data-final-review-2026-11-28/operations.md#L31)

## 社区原帖与代码

- **遇到近期空响应时保留重试机会。** ifund 的合并代码以日为粒度分页获取 `fund_share`，最近五个自然日返回零行时不推进水位，留待后续重试。a-share-flow-dashboard 的合并记录在完整份额窗口通过后才生成正式 ETF 资金流和排名，按 `fund_share` 的 2,000 行上限检查触顶，全量验证后原子发布。两者可以证明社区如何处理同接口的空响应与不完整窗口。 [ifund 合并改动](https://github.com/benking007/ifund/pull/1) · [ifund 调度脚本](https://github.com/benking007/ifund/blob/c7ce259f7a7d2f7cd4a58215534b50a6cc197f8c/backend/scripts/run_fund_share_incremental.sh#L1-L7) · [a-share-flow-dashboard 合并改动](https://github.com/cyijun/a-share-flow-dashboard/pull/1)
- **相邻端点也有晚到的自述。** stock-mcp 维护者记录，2026-04-29 盘中 `etf_share_size` 最新可见到 04-27，16:00 仍未见 04-28，当晚才到。项目撤回了依赖已删除 AKShare 函数的兜底，并接受展示数据年龄。这是 `etf_share_size` 的个案。在 Tushare 官方 GitHub 的公开 issue 与本轮能取得的社区原帖中，尚未找到带确切时点、可独立复核的 `fund_share` 同类记录。 [stock-mcp 维护者原帖和结案复核](https://github.com/1guan-cn/stock-mcp/issues/3#issuecomment-4341902575) · [Tushare 官方问题库](https://github.com/waditu/tushare/issues?q=%22fund_share%22)

## 交易所原件与量化工具

- **交易所规模表能用于定点补证。** 上交所 ETF 规模页注明统计值来自当日清算后，并有独立的交易型货币基金入口。AKShare 的沪市封装接受统计日并将原表万份换算为份，深市封装返回基金名单的当前规模，接口参数不支持指定历史日。若要做完整市场的日期对照，应先核统计日、场内基金身份、份额单位和市场分母。Ditto 现有双所原件可支持这种复核。 [上交所规模页](https://www.sse.com.cn/market/funddata/volumn/etfvolumn/) · [AKShare 沪市代码](https://github.com/akfamily/akshare/blob/0aa4d480560b67493da1af3ef40055c1d0590beb/akshare/fund/fund_etf_sse.py#L14-L65) · [AKShare 深市代码](https://github.com/akfamily/akshare/blob/0aa4d480560b67493da1af3ef40055c1d0590beb/akshare/fund/fund_etf_szse.py#L17-L65)
- **PCF 可补有明确日期字段的证据。** 管理人盘前披露当日申赎清单。FtShare 从次一交易日 PCF 核对前一业务日的原始单位净值，例如用 2025-09-12 清单的 `PreTradingDay=20250911` 和 `NAV=1.4599` 补 159571 的 09-11 净值。其日度净申购仍以日期对齐的日份额与净值估算，不完整日列出原因，上市前快照须经公告核验才作为首日基准。此例的 PCF 字段只能证明对应净值，日份额仍须单独核验。 [深交所 ETF 披露说明](https://investor.szse.cn/warning/activities/fundIntroduction/t20230317_599286.html) · [FtShare 数据说明及实作案例](https://etf.jtxaionline.com/)
- **数据接入层保留各自契约。** DolphinDB EasyTushare 将 `etf_share_size` 接为 ETF 份额规模表，将 `fund_share` 接为公募基金规模表。独立保存来源与观测时刻，再按同口径逐日认定资格，可以避免用一个接口的时钟解释另一个。 [DolphinDB 接入表目录](https://docs.dolphindb.cn/zh/tutorials/easy_tushare.html)

## Ditto 的处理边界

正常的 T+1 凌晨空响应或部分市场响应继续留作等待，使用既有近窗补偿。行情及现有合格用途独立推进。份额页面可显示最近已核值及业务日期。正式份额变化和资金流需实际达到所声明的截止与覆盖，使用同口径的相邻有效观察，确认拆分、合并等事件。只有具体用途持续等不到时，才按待补业务日尝试现有交易所原件或对拍 ETF 专用接口，在源到件前保持未就绪。 [迟发补偿入口](../../apps/backend/src/ditto_apps/jobs/flows/repair.py#L601) · [份额使用边界](../../packages/application/src/ditto_application/processes/ingestion/workstation_baseline.py#L341)

## 12 月 5 日专用接口对照

北京时间 00:07 用同一正式网关按原业务日只读调用 `fund_share.fd_share` 和 `etf_share_size.total_share`。两字段单位均为万份。按沪深代码、业务日过滤，分别逐键对照正式库里已有 COMPLETE 回执的同日 ETF 行情名单。两接口的未过滤行数可能包含名单以外的基金。

| 份额业务日 | 已核 ETF 行情身份 | `fund_share` 覆盖 | `etf_share_size` 覆盖 | 数值情况 |
| --- | ---: | ---: | ---: | --- |
| 2026-12-04 | 本轮只复查份额到件 | 0 | 0 | 当时两个接口均未返回 |
| 2026-12-03 | 1,738 | 1,738 | 1,738 | 两接口原始回包均为 1,745 行，逐值相同。1,738 个已报价标的也与留存的两所原件逐值相同 |
| 2025-05-19 | 1,161 | 1,157 | 1,161 | 共同的 1,157 个值相同。专用接口多返回 `159001.SZ`、`159003.SZ`、`159005.SZ` 和 `159902.SZ` |
| 2016-12-02 | 142 | 141 | 142 | 共同的 141 个值里 95 个有差异，需要同日交易所或发行人原件裁决 |

2025-05-19 留存另有 20 个跨境 ETF 的同日归属疑点。两个 Tushare 端点曾给出相同值，且与深交所前一交易日的值一致。专用接口补齐声称的日期键，仍需独立证据判断这些键的正确日期。 [历史同日归属核验](../evidence/734-local-handoff/local-tickets/local-130.md#L416)

`etf_share_size` 的字段和单页容量适合做日常沪深 ETF 主源候选。已有对照显示部分历史行情身份覆盖更广，也显示同值缺档及早期口径差异。继续留存各自的来源、日期和实际到件时点，使用同日交易所原件核对分歧，再按具体用途决定切换范围。已归档的固定版本继续读取各自绑定的原件。 [ETF 专用接口](https://tushare.pro/document/2?doc_id=408) · [基金规模接口](https://tushare.pro/document/2?doc_id=207)
