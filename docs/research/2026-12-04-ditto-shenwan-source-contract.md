# 申万行业分类、成分与日线的来源口径

2026-12-04。核对 Tushare 官方文档及申万宏源研究公开资料。

| 接口 | 合同与合适的覆盖分母 |
| --- | --- |
| `index_classify` | 2,000 积分。默认 `SW2014`，用 `src='SW2021'` 明确请求新版。支持 `level=L1/L2/L3`、`index_code` 和 `parent_code`。目录数 2014 版为 28/104/227，2021 版为 31/134/346。`industry_code` 是分类代码，`index_code` 是指数代码，`is_pub` 标示是否发布指数。官方表注成分少于 5 家不发布当期指数行情。复算官网 511 个新版示例，标作发布的是 31/124/259，共 414 个。这个数只描述网页样例，实际按适用日期和发布范围核验。 [申万行业分类](https://tushare.pro/document/2?doc_id=181) |
| `index_member_all` | 2,000 积分、单次至多 2,000 行。可按 `l1_code/l2_code/l3_code` 或 `ts_code` 取数。一行含三个层级的编码和名称、证券、`in_date/out_date` 及 `is_new`。文档用字符 `Y/N`，默认 `Y`。现状按 `Y` 取。历史需显式请求 `Y` 和 `N`、合并去重并检查截断，满页优先收细查询范围。公开合同未列 `src`、公告时间、历史日期过滤或完整的旧版回溯承诺。 [申万成分](https://tushare.pro/document/2?doc_id=335) |
| `sw_daily` | 5,000 积分、单次至多 4,000 行，交易日 18:30 更新。默认申万 2021 版，按 `trade_date` 有全行业当日截面示例，也可用 `ts_code` 和起止日分片。字段含 OHLC、点数及百分比涨跌、成交量（万股）、成交额（万元）、PE、PB、流通及总市值（万元）。文档未列 `src` 和统一历史首日，也未给所有代码在所有交易日有行情的保证。 [申万行业日线](https://tushare.pro/document/2?doc_id=327) |

## 分类版本、有效日和发布时间

申万宏源研究给出的 2021 版分类推出日为 2021-07-30，官网公告日为 07-31，配套指数调整当时尚待确定。新版分类标准覆盖 A 股、港股通及重要中概股，Tushare 的三条接口文档未承诺覆盖相同市场范围。保留分类版本，避免用当前目录反标旧日期。 [分类标准原件](https://wxweb.swsresearch.com/swsreport/2021_08/328340.pdf#page=1) · [申万新旧分类对照](https://www.swsresearch.com/institute_sw/allIndex/downloadCenter/industryType)

成分的 `in_date/out_date` 是纳入和剔除日期，可用作有效期证据。首个可知时间还要靠原调整公告、可靠的历史供应商版本或本机已有观察快照。Tushare 示例含 2021 版发布以前的纳入日期，说明业务日期可早于当前数据口径的发布时间。需要严格时点时，应分别核对公告时点和有效期边界。 [成分响应样例](https://tushare.pro/document/2?doc_id=335) · [申万指数公告入口](https://www.swsresearch.com/institute_sw/allIndex/releasedIndex/releasedetail?code=801180)

申万公开日线原始响应实测，保留的二级行业证券Ⅱ `801193` 为 1999-12-30 至 2026-12-04、4,597 行，新增一级行业美容护理 `801980` 为 2021-12-13 至 2026-12-04、1,195 行。各自是发布方当前可取得的历史范围。使用发布范围及各代码起点验收旧行情，发布方补齐的旧点位按实际取证时点登记。 [证券Ⅱ原始响应](https://www.swsresearch.com/institute-sw/api/index_publish/trend/?swindexcode=801193&period=DAY) · [美容护理原始响应](https://www.swsresearch.com/institute-sw/api/index_publish/trend/?swindexcode=801980&period=DAY)
