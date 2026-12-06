# local-130 合并三表缺键与换码回执复核

这次查询使用公开结构化接口和 Ditto 已配置的数据商接口。分别核验旧台账的 302 个整表缺键、三个沪深换码主体的 168 个旧期键，以及原标准覆盖核验中的 29 个北交所缺键。第一个分母涉及 58 家发行人、32 个不同期末、103 对发行人与报告期，224 键已有披露状态证据，另 78 键只有预约或无索引。 [缺键台账](../../.cache/local-130/issuer-archive-20261204/remaining-originals-current.json) · [78 键状态回执](../../data/operations/local-130/financial-vintages-20261204/financial-filing-status-78-structured-audit-20261205.json) · [换码存量对账](../../data/operations/local-130/financial-remainder-20261206/181-alias-and-relisting-standard-discrepancy.json) · [北交所 29 键台账](../../data/operations/local-130/financial-remainder-20261206/bse-29-structured-coverage-20261206.json)

## 第三来源对照

12 月 6 日 01:35 至 01:41 上海时间，新浪 `CompanyFinanceService.getFinanceReport2022` 和扶摇三表都读回贵州茅台 2024 年报的合并观察。两渠道的资产总计 298,944,579,918.70 元和负债合计 56,933,264,798.10 元与留存的同版东方财富回执一致。两渠道的营业收入 170,899,152,276.34 元和经营活动现金流净额 92,463,692,168.43 元也逐值相同。三表的供应商披露日均为 2026-04-17。新浪同批 `update_time` 落在 2025-04-02，历史使用仍按该版本的披露和实际留存证据。 [新浪资产负债表实测](https://quotes.sina.cn/cn/api/openapi.php/CompanyFinanceService.getFinanceReport2022?paperCode=sh600519&source=fzb&type=0&page=1&num=1000) · [新浪数据合同适配](https://github.com/akfamily/akshare/blob/main/akshare/stock/issue/stock_finance_sina.py) · [扶摇合并三表合同](https://fuyao.aicubes.cn/docs/introduction/) · [已留同日版本](../../.cache/local-130/expanded-20261203/remaining-financial-second-provider-terminal.json)

| 目标 | 新浪最后可见三表报告期 | 独立接口复查 |
| --- | --- | --- |
| 宏源证券 `000562.SZ` 2014 年报 | 2014-09-30 | 同花顺财务接口年报末期 2013-12-31。扶摇业务码 1002。 |
| 营口港 `600317.SH` 2020 年报 | 2020-09-30 | 同花顺财务接口年报末期 2019-12-31。扶摇业务码 1002。 |
| 平庄能源 `000780.SZ` 2021 年报 | 2021-09-30 | 同花顺财务接口年报末期 2020-12-31。扶摇业务码 1002。 |
| 海通证券 `600837.SH` 2024 年报 | 2024-09-30 | 同花顺财务接口年报末期 2023-12-31。扶摇业务码 1002。 |
| 康佳 `000016.SZ` 与元道 `301139.SZ` 2026 三季报 | 两者均为 2026-06-30 | 同花顺财务接口同样止于半年报，两者扶摇均为 1002。 |

新浪用 `type=0&page=1&num=1000`，核返回期数和报告期索引。先查 78 个未取得明确披露证据的缺键，再查其余 224 键，全部 302 键无对应报告期。截至 01:43，第二批 118 次查询均成功。扶摇 1002 的实际消息为 `Unknown thscode`，记录为该接口的标的覆盖限制。同花顺网页后端 `basicapi/finance/index/v1/app_data` 正对照可读当前年报，目标按各自期次复核。 [同花顺三表字段和请求参数](https://github.com/akfamily/akshare/blob/main/akshare/stock/finance/stock_finance_ths.py)

全国股转的退市板块结构化目录 `/disclosureInfoController/infoResult_en.do` 按 `companyCd` 查 2026-09-30 至 12-06。对照 `400187` 的已知历史窗口返回 8 条，含 2023 年半年报延迟提示。康佳 `400308` 终页共 2 条，确权公告披露于 10 月 30 日，目录应答 SHA-256 为 `2e70ca9d2268f0386cf4bee5db3c65d296ebb8a18eb3b7df1fb833b4d78b5484`。元道 `400309` 终页共 3 条，确权公告披露于 11 月 4 日，目录应答 SHA-256 为 `79021582b8cc0fdfae70f7779170ae93f3349936682034fb0238e795092f9131`。两者均未索引 2026 年第三季度报告。目录证明挂牌身份和披露索引范围。 [股转退市板块目录](https://www.neeq.com.cn/disclosure/snadc_announcement.html)

通达信公开 HTTP 按期发布二进制财务包。扫完 302 键涉及的 32 个包，按厂商目录核对文件大小和 MD5，并直接核索引证券代码。103 对发行人与报告期均无对应行。正对照茅台、球冠电缆、德源药业和北交所 `920185.BJ` 均有行。该包使用 float32，球冠 2023 年报资产读到 2,318,735,360 元，标准精确值为 2,318,735,456.84 元。通达信为球冠和德源同一年报标记的披露日均为 2024-03-29，Tushare 原报告为 2024-03-30。包可验证证券覆盖和数值量级，正式金额和 PIT 时钟沿用能追溯到相应版本与采集时刻的回执。 [通达信公开文件目录](https://data.tdx.com.cn/tdxfin/gpcw.txt) · [通达信字段合同](https://help.tdx.com.cn/quant/docs/markdown/TdxQuant.md/mindoc-1h10m001ic888.html) · [二进制解析参考](https://electkismet.github.io/eltdx/FINANCIAL/) · [302 键扫描回执](../../data/operations/local-130/financial-remainder-20261206/tdx-302-financial-coverage-20261206.json) · [正对照原始包索引](../../.cache/local-130/tdx-structured-finance-20261206/targets.json)

## 168 个换码键的同值和时点

每组旧代码和现代码请求新浪三表，其每一表的整个应答逐字节相同。168 个目标均返回 `合并期末/CNY`。对每个报告期逐字段用十进制比较旧库 `older_storage`，并比较供应商披露日和旧版生效日。45 个资产负债表键同时满足旧披露日及五个标准字段逐值相同。其余 123 个键的新浪观察披露更晚，其中 82 个标准字段全同，41 个至少一项不同。112 个利润表和现金流量表全部属于晚披露。 [旧库实值及现代码规范版本](../../data/operations/local-130/financial-remainder-20261206/181-alias-and-relisting-standard-discrepancy.json)

| 代码 | 目标键 | 同日同值的资产负债表 | 晚披露键 | 最后一个旧期对照 |
| --- | ---: | ---: | ---: | --- |
| `601313.SH` → `601360.SH` | 45 | 12 | 33 | 2017Q3 资产 2,639,632,499.86 元，2017-10-28 同值。收入由早版 1,584,430,242.96 元变为新浪 2018-10-31 的 8,454,168,000.00 元。经营现金流净额由 15,392,855.59 元变为 2,491,763,000.00 元。 |
| `000022.SZ` → `001872.SZ` | 54 | 15 | 39 | 2018Q3 资产 7,359,309,512.35 元，2018-10-31 同值。收入由早版 1,785,603,216.19 元变为新浪 2019-10-31 的 7,261,668,394.11 元。经营现金流净额由 568,714,502.50 元变为 3,116,080,055.12 元。 |
| `000043.SZ` → `001914.SZ` | 69 | 18 | 51 | 2019Q3 资产 12,172,619,231.06 元，2019-10-31 同值。利润表和现金流的各个标准字段同额，新浪两表披露为 2020-10-20。 |

沿已找到的 168 个同披露日同值 Tushare 留存版本恢复历史代码的规范读取。保留报告期身份、当期与后续版本、各自可见截止和回执。新浪的 45 个同日同值键可用于独立数值核对。较晚的同值和异值均以各自日期保留。 [601313 的新浪资产负债表](https://quotes.sina.cn/cn/api/openapi.php/CompanyFinanceService.getFinanceReport2022?paperCode=sh601313&source=fzb&type=0&page=1&num=1000) · [601313 的新浪利润表](https://quotes.sina.cn/cn/api/openapi.php/CompanyFinanceService.getFinanceReport2022?paperCode=sh601313&source=lrb&type=0&page=1&num=1000)

## 北交所 29 键

原分母为 13 个资产负债表、8 个利润表、8 个现金流量表。12 月 6 日的正式标准查询回执已确认其中 20 键。8 个 2023 年报资产负债表使用 Tushare 同期原报告观察，正式 `knowledge_date` 为 2024-03-30，实际取得与正式可用日为 2026-12-06。新浪在 2025 年披露的同报告期观察和同花顺 F10 均与正式表逐一同值，核对范围为总资产、总负债、归母权益、流动资产和流动负债。同花顺的日期字段为报告期，回执无披露日。 [8 键结构化金额回执](../../data/operations/local-130/financial-remainder-20261206/bse-2023fy-eight-structured-statement-candidates-20261206.json) · [8 键正式查询回执](../../data/operations/local-130/financial-remainder-20261206/bse-statement-attribution-formal-http.json)

另外 12 键来自泰祥股份 `833874.BJ → 301192.SZ`、翰博高新 `833994.BJ → 301321.SZ`、观典防务 `832317.BJ → 688287.SH`。正式名册用旧 instrument ID 覆盖期末，交易所的新码上市信息确认接续。新浪和同花顺逐值核出 53 项，泰祥和观典各一项筹资现金流在该组公开回执留空。Tushare 新码按期返回 18 个版本，11 键至少一个版本金额全部吻合，其中 6 键同时披露日吻合。利润表净利比对合并净利润，累计表使用累计字段。正式查询已覆盖全部 12 键。 [证券身份、字段及观测回执](../../data/operations/local-130/financial-remainder-20261206/bse-transfer-2022-structured-statement-candidates-20261206.json) · [Tushare 按版本对账](../../data/operations/local-130/financial-remainder-20261206/bse-transfer-tushare-cross-source-comparison-20261206.json) · [12 键正式查询回执](../../data/operations/local-130/financial-remainder-20261206/bse-transfer-statement-attribution-formal-http.json)

观典防务 2022Q1 每股收益保留 2022-05-24 的 0.03 元和 2024-07-03 的 0.02 元。其余四项金额一致。巨潮目录在前一日点返回三份转板公告事项，在后一日点列出会计差错更正及 2022 年报、2023 年和 2024Q1 的多个更正条目，其中无单列 2022Q1 更正。Tushare 分红与资产负债表证实总股本先后从 237,510,000 股扩至 308,763,000 股和 370,515,600 股。新浪的归母净利 6,133,559.77 元除以三个基数，按两位小数分别得到 0.03、0.02、0.02。结果与转增后调整口径一致，2024 年观察使用的精确加权分母仍未核实。 [巨潮信息披露目录](https://www.cninfo.com.cn/new/disclosure) · [两版本、目录及股本的逐项回执](../../data/operations/local-130/financial-remainder-20261206/guandian-2022q1-eps-disclosure-catalogue-20261206.json)

剩余 9 键为 `920680.BJ／839680.BJ` 的 2025 三季报和年报三表，以及 `920305.BJ／835305.BJ` 的 2026 半年报三表。Tushare 新旧码的合并原报及相关比较类型返回空。新浪和同花顺的 24 份整期目录回执已逐字节复取，未出现目标期。通达信相应三期包均无目标新旧代码，同时命中已知正对照。 [北交所 29 键及每个余项的来源回执](../../data/operations/local-130/financial-remainder-20261206/bse-29-structured-coverage-20261206.json)

## 授权接口的下一组对照

RQData `get_pit_financials_ex` 支持历史查询日、报告期及所有版本，并返回公告日和当期或比较期标记。理杏仁按证券业或非金融主体分不同三表接口，返回报告期、公告时间和财报类型，需 Token。前者适合对照同日原报和后来比较列，后者适合定点核目标报告期及披露日。实际取数权限和本票退市主体覆盖待验证。 [RQData PIT 财务](https://assets.ricequant.com/doc/rqdata/python/stock-mod#get-pit-financials-ex) · [理杏仁证券三表](https://www.lixinger.com/api/open-api/html-doc/cn/company/fs/security) · [理杏仁非金融三表](https://www.lixinger.com/api/open-api/html-doc/cn/company/fs/non_financial)
