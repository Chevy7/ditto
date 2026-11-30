# Ditto 数据分级、交付时点与 Tushare 调用依据

核查日期为 2026-11-30，时区为 Asia/Shanghai。核对官方文档、原始 SDK、社区项目和 `local-107` 的已留存运行记录。

## Tushare 官方接口

| 接口 | 官方契约及对 Ditto 的影响 |
| --- | --- |
| HTTP 与 Python SDK | JSON `POST` 带 `api_name`、`token`、`params`、`fields`，接口过滤条件放在 `params`。官方 SDK 也是发同一类请求，显式检查响应 `code`，再用 `data.fields` 和 `data.items` 解析。Ditto 还应检查身份、字段与覆盖。权限或参数拒绝、供应商限频与合法零行需要各自进入相应处理。 [官方调用](https://tushare.pro/document/1?doc_id=40) · [SDK 源码](https://github.com/waditu/tushare/blob/master/tushare/pro/client.py) |
| `trade_cal` | 按交易所和日期范围查询，结果有 `cal_date`、`is_open`、`pretrade_date`。晨窗选下一适用开市日，周末、假期和不同市场的适用日期按日历判断。 [官方日历](https://tushare.pro/wctapi/documents/26.md) |
| `daily` 与 `fund_daily` | 股票 `daily` 为未复权，官方描述交易日 15:00–16:00 入库，停牌期间无行，列明基础 5000 积分请求每次最多 6,000 条。ETF `fund_daily` 为收盘后的成交行情，单次最多 5,000 行，官方建议按日期与代码循环，未在接口页承诺统一齐套钟点。按上市与停牌事实计算覆盖；应有成交的缺行单独补证。 [股票日线](https://tushare.pro/wctapi/documents/27.md) · [ETF 日线](https://tushare.pro/wctapi/documents/127.md) |
| `fund_portfolio` | `ann_date` 为公告日，`period` 和 `start_date/end_date` 对应报告期。基金代码、公告日和报告期至少给一个。文档列明积分与频次，未列 `limit/offset`、最大偏移、排序稳定性或单一公告日齐套时间。按公告日取增量，按已核定名册分段并验证范围、重复与终页，报告期用于定位报告。 [官方持仓](https://tushare.pro/wctapi/documents/121.md) |
| `fund_share` 与 `etf_share_size` | 前者 `fd_share` 单位万份，单次最多 2,000 行，该接口页未承诺固定发布时间。后者 `total_share` 也为万份，单次最多 5,000 行，支持代码或日期循环。官方说明 ETF 规模分批入库，交易所次日约 08:30 更新上一交易日，海外 ETF 可能更迟。两者分别维护截止、适用范围与字段含义，份额观察和已核实的份额折算事件分别入账。 [基金份额](https://tushare.pro/wctapi/documents/207.md) · [ETF 份额规模](https://tushare.pro/wctapi/documents/408.md) |
| `margin_detail` | 可按 `trade_date` 查询，单次最多 6,000 行。官方描述交易所约 08:30 更新上一日，深交所和北交所周五数据于下一周周一上午更新。按应覆盖交易所检查行身份，回了任一市场时保留实际部分观察。 [官方两融明细](https://tushare.pro/document/2?doc_id=59) |
| `income` | 普通端点按单证券取历史，`income_vip` 支持按 `period` 取当季市场，积分门槛不同。`ann_date`、`f_ann_date`、`end_date` 分别为公告日、实际公告日和报告期，`report_type` 区分报告版本与口径。重建历史可见性时逐版核公开日期、适用证券身份、来源和本地观察时间。 [官方利润表](https://tushare.pro/wctapi/documents/33.md) |

## 社区做法与本机实测

- A 股本地管道 zer0share 为每张表独立设触发时间，分别安排日历、盘前状态、收盘日线和后续指标更新。作业查本地增量状态才决定是否请求，落地后由本地存储服务研究查询。调度汇总持久化，能识别未运行、部分失败和重启中断。Ditto 可沿现有栈采用逐数据集排程、近窗增量补采和重启补账。 [项目同步指南](https://github.com/zer0quant/zer0share/blob/main/docs/guides/SYNC_GUIDE.md#定时调度) · [项目通知和持久化说明](https://github.com/zer0quant/zer0share#通知与每日汇总)
- 社区 `tushare_MCP` 客户端确实把 `limit/offset` 传给 `fund_portfolio`，将逗号分隔的基金列表拆开调用，并另设展示截断。这验证了该客户端的调用实践。`local-107` 的配置网关对 33 个样本公告日接受 `offset=100000`、拒绝 `100001`，返回 `50101`。在市场和 512 基金名册范围，连续两个 6,000 行页面与既有 2,000 行页面逐行一致。恢复流程保留这些配置范围内的实测记录，受限后沿已验证名册继续。 [社区实现](https://github.com/buuzzy/tushare_MCP/blob/5ff3b882c9453f8769a5520b8e15eacb546319ee/tools/fund/fund_portfolio.py#L6-L95) · [本机持仓实测](../evidence/734-local-handoff/local-tickets/local-107.md#2026-11-30-遗留数据根因与补写)
- Tushare 原仓库有用户报告 `fund_daily` 日期缺行。Ditto 原 13 只宽基 ETF 的实际核查发现 47 个证券交易日缺原始成交行情，其中 42 个有通达信档案的零量、零额和价格对拍，另 5 个有发行人公告。票中 4 个处于执行窗的份额变更日，需要另核当日可知价格、持仓份额、生效、碎份和复牌参考价。经证据生成的零成交估值只能走估值语义，模拟成交仍拒绝。 [社区首例](https://github.com/waditu/tushare/issues/1176) · [社区复报](https://github.com/waditu/tushare/issues/1228) · [本机 ETF 证据](../evidence/734-local-handoff/local-tickets/local-107.md#原池非成交估值与份额变更日)
- 11 月 27 日两融数据，11 月 30 日 09:04:20 深交所官网取到 2,119 行，配置的 Tushare 网关在 09:15 截止前仍只返回 2,019 行沪市数据。同日区间和深市证券单取也没有提前拿到数据。09:44:38 首次观察到沪深京合计 4,492 行，09:47:54 正式补齐，保留了 09:15 原回执。这个样本可将问题在本机定位到供应商覆盖到齐晚于产品截止，尚不足以确定所有周一的到齐分布。 [深交所官网](https://www.szse.cn/disclosure/margin/margin/index.html) · [本机两融晨窗](../evidence/734-local-handoff/local-tickets/local-107.md#2026-11-30-两融晨窗)
- AKShare 的深市两融实现直接读取交易所按日期提供的报表。Ditto 已把交易所原件用于对拍，若要接入生产补充，应先核准实际消费的字段、单位、证券集合和跨日稳定性。本机对照中，上交所公开接口的融券余额列为空。 [AKShare 源码](https://github.com/akfamily/akshare/blob/main/akshare/stock/flow/stock_margin_szse.py) · [本机交易所对拍](../evidence/734-local-handoff/local-tickets/local-107.md#2026-11-30-两融晨窗)
- 本机同一财报报告期实测到 `report_type=5` 的原始合并报表和 `report_type=1` 的后出版本，样本 `update_flag` 都为 `0`。资产负债表两个探针在查询实参 `f_ann_date` 为 1990 年时仍回了 2013 年行。修复应显式获取所需版本，再用返回的实际公告日、历史证券身份和发行人原件做资格验证。 [本机财报实测](../evidence/734-local-handoff/local-tickets/local-107.md#2026-11-30-遗留数据根因与补写) · [官方资产负债表](https://tushare.pro/document/2?doc_id=36)

## 可持续运行的编排依据

- Dagster 默认在检查失败时继续运行，显式设置资产检查 `blocking=True` 并失败为 `ERROR` 时，阻断该资产的下游物化。Ditto 可按真实依赖判断某项缺失会阻断哪个发布范围、策略或账户动作。 [Dagster 资产检查指南](https://dagster.io/docs/guides/test/asset-checks#blocking-downstream-materialization) · [阻断 API](https://dagster.io/docs/api/dagster/asset-checks)
- dbt 为来源配置 `warn_after`、`error_after` 和 `loaded_at_field` 等新鲜度信号。Ditto 可分别保留到齐时效与覆盖校验，并按用途声明何时告警、何时拒绝。某一交易所准时给出第一行仍需等待该用途要求的市场集合。 [dbt 新鲜度配置](https://docs.getdbt.com/reference/resource-configs/freshness)
- Prefect 原生支持任务级条件重试、指数退避和抖动。继续用现有部署，把限流和暂时性网络故障有界重试，把还未齐的数据按业务日期补采，权限或契约错误进入明确告警。补采用数据集、范围和业务日绑定，保留首次失败与成功补齐两份结果。 [Prefect 重试](https://www.prefect.io/docs/v3/how-to-guides/workflows/retries)
- Databento 的成交聚合在没有成交时不产生 OHLCV；QuantConnect 同样区分停复牌、上市期、无成交和真实数据故障。Ditto 可沿用合法空档与估值用途的分离规则，按独立证据区分有据停牌和真缺行。 [Databento 行情契约](https://databento.com/docs/schemas/ohlcv) · [QuantConnect 缺数处理](https://www.quantconnect.com/docs/v2/cloud-platform/datasets/data-issues)

## Ditto 当前的阻断与恢复

- 收盘基础检查使用交易日历和股票日线、复权因子、股票状态、涨跌停、基准指数五项。11 月 30 日从正式 API 重读 11 月 27 日回执，五项齐，A 股和 ETF 的最近发布均截至 11 月 27 日，两融原 09:15 判待到齐或迟到，现行状态为迟到后补齐。份额另有覆盖检查，既有 ETF 价格与执行可以适格。 [基础检查](../../packages/application/src/ditto_application/processes/ingestion/eod_readiness.py) · [两融实跑](../evidence/734-local-handoff/local-tickets/local-107.md#2026-11-30-两融晨窗) · [份额和价格资格实测](2026-11-22-ditto-local-079-post-release-review.md)
- 普通收盘路径在准备 A 股制品前，先补 ETF 名册中的分红覆盖尾部。两个候选及其活跃策略的预检均通过后，才在同一批登记并推进两条指针。ETF 分红补取失败能阻断 A 股当日发布。同一范围的某条策略资格失败也能阻断整批。收盘截止回执用双范围首次核验时间。当前发布入口已有分范围版本和凭据，可以作为按用途独立交付的基础。 [正式发布入口](../../apps/backend/src/ditto_apps/registry/contexts/ingestion.py) · [提交顺序](../../packages/application/src/ditto_application/processes/ingestion/advance_history.py) · [策略预检](../../packages/application/src/ditto_application/queries/publication_verification.py) · [截止回执](../../apps/backend/src/ditto_apps/jobs/close_session.py)
- 现有 02:00 修补已经分类重试瞬态故障、近窗刷新两融和份额、近窗扫描关键行情与复权，且对工作量设了预算。修补的运行和发布资格分别核对，超出近窗的历史缺口按已登记范围处理。现有八项定向测试通过，涵盖联合发布事务、进程退出后重建已提交回执、下一开市日认定和缺失范围读回。11 月 29 日 Prefect 停机时原排程曾错过，正式 worker 自行恢复并接续补账仍需要单独演练。 [修补流程](../../apps/backend/src/ditto_apps/jobs/flows/repair.py) · [11 月 29 日停机证据](../evidence/734-local-handoff/local-tickets/local-107.md#正式切换与排程恢复)

## 对当前运营规则的建议

| 用途和输入 | 建议行为 |
| --- | --- |
| A 股或 ETF 新行情及执行 | 当期交易日历、证券身份、应到有效价格、适用交易状态与规则为必要条件。按资产范围和用途独立验证、推进规范指针。缺失时工作台显示该范围上一个已验证版本和实际日期，新产出中止在受影响的范围内。共同依赖缺失时，下游各自阻断。 |
| 复权、财务、资金策略与账户动作 | 约定的复权、公司行动、生效日与账本连续性为相应用途的必要条件。财务和两融等指标只给声明依赖它的策略设硬门。明确做跨范围一致性承诺的产出，仍核验所需范围及同日版本。 |
| 可迟到的增强数据与历史缺口 | 两融概览、份额规模、基金持仓和宏观等按自己的分母及到达窗口更新。已获准的旧事实有日期和适用期。新证据到齐后复核受影响的用途。历史覆盖不足限制请求它的日期、标的和用途，长期缺证留可查询的处置状态。 |
| 合法无行 | 停牌、未上市、休市或有源端覆盖证据的无事件，按各自证据记账。ETF 零成交只有已核身份、可见价格与公司行动时才可供估值，买卖资格单独判断。 |

**时点。** 22:45 保留为 A 股、ETF 各自收盘产品的夜间交付目标，07:30 为各自的次晨兜底检查。两融 09:15 对明确要求盘前两融的动作仍是硬截止，缺数时该动作跳过。资金看板可在同一时点展示分市场进度，按限定的补采窗口自动更新。用正常交易日、周五后的开市日和长假过后的样本测到齐分布，再确定两融看板的固定交付时刻。ETF 份额按接口和适用市场单独观察，持仓按公告日，财务和宏观按公开与修订时点。回执分别保留业务日、已知的官源公开时间、配置网关实际观察时间、全量通过时间与用途截止。新规则从生效日开始记；历史首份回执原样保留。 [既有时间边界调研](2026-11-03-data-readiness-source-boundaries.md) · [local-107 原验收](../evidence/734-local-handoff/local-tickets/local-107.md)

**恢复。** 先沿现有 Prefect、快照及回执做三件事。让核心收盘请求先占用现有供应商配额，历史回补在剩余预算内运行，记录账号下跨进程的实际请求重叠。从缺项的业务日及范围接续补采，迟到与部分覆盖按窗口复查，瞬态故障有界退避，权限、结构变更和重试耗尽按同一故障去重告警。调度进程或主机重启后，从持久回执发现漏跑任务并补当前有效范围，原计划与实际时刻分别留证。若跨进程争用继续出现，可用现有 Prefect 全局限额核实共同预算，客户端内存限流只提供进程内约束。 [现有限流器](../../packages/data/src/ditto_data/sources/tushare/utils/rate_limiter.py) · [Prefect 全局并发和频率](https://www.prefect.io/docs/v3/how-to-guides/workflows/global-concurrency-limits)

**建议验收。** 第一组用相同交易日分别注入 ETF 缺证、增强数据迟到和硬输入缺失，验证可交付的范围前进、受影响的操作按截止拒绝、上一个可用版本仍可读。第二组让源端恢复，确认只补缺的日期和范围、自动重新取得用途资格、原截止首检可回放。第三组中途停止并重启 worker 和服务，核对漏跑与未完成任务可续、无重复发布、多次同根因只形成一条可行动告警。随后沿已有三日自然发布和五交易日按用途回执取证，逐日记录准点、恢复耗时及人工干预数。可预期迟到应自动收敛，源头长期缺证应有明确处置。
