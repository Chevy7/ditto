# 正式交付、来源覆盖与恢复能力

2026-11-30，上海时间。这次核查使用本机正式 API、只读模式的 SQLite、已保存的来源原件和发布对象。Web、API、值守与实际领取的夜链均可追到提交 `23df29a03`。此前按时率与本次候选分别计算。

## 盘后真实运行

| 时刻 | 可核实的事实 | 对使用者的意义 |
| --- | --- | --- |
| 21:55 | 原排程 `01a22cac-10ca-7407-bbf7-2a492cd1faf0` 实际领取，部署、队列、执行 SHA 一致，正式读回 14 条部署。 | 已证明现行调度、制品身份与接续观察生效。 |
| 21:55–21:57 | 首试四项在摄取台账留下上游业务码 429：资产负债表、利润表、全球指数和 ETF 净值。公司行为的 `rights` 返回权限/认证码 2002。基金份额为空。当日两融随后也收到空响应。 | 财务、展示、份额及配股各有不同可用边界；权限错误持续重试无法补齐。12 月 1 日才到该两融业务日的新 09:50 首抓。 |
| 21:56:30–21:57:01 | 沪深 300 当日 1 行、收盘 4,114.3166 的原件已到，复算 SHA-256 为 `377e72050f37ada437f91b9f2388af918f26a13ec53b40e805bd4fde765577ff`。另外八个指数取数失败，整份 `index_daily` 正确拒绝部分应答。代码将批量申万行情作为一个 DataFrame 加入 `dfs`，摘要中的“15/188 codes fetched”实际以十五个结果帧计数，不能当成功代码数。 | 此次两个发布范围各自唯一基准都是沪深 300，范围间解耦后仍然共享指数分区。核心基准和其他指数的完整性可分别检验。 |
| 21:59:02 → 22:02:35 | 收盘基础从 3/5 升至 5/5。首个摄取子流程 22:01:27 为 FAILED。自动重取在 22:02:20 写入 177 行指数，距初次失败约 5 分 19 秒。22:02:35 的就绪 API 同时返回基础 ready、规范发布 waiting；上一可读版本仍覆盖到 11 月 27 日。 | 同一自然运行已证明输入修补奏效。收盘表齐套、规范版产生、原截止按时资格和次日可用是四个可分别核对的结果。 |
| 22:01:26 | Fuyao 对账在规则 v4 下有 12 个主源变化与 12 个对照事件，12 对可比且落在容差内，0 冲突，保存真实观察时间，官方发布时间未知。 | 日常对账有正式证据。11 月 24 日仅匹配 6/4,721 个主源变化，25–27 日分别匹配 18/18、10/10、20/20。结论必须带每次可比范围。 |

21:55 首轮单进程请求流按请求 ID、实际开始与结束时间重算，在 22:00:05 以前完成的 HTTP 请求中峰值并发为 8，滚动 60 秒最多启动 218 次。指数请求的传输层结果均为 HTTP 200，供应商响应中的业务失败另行分类。四个明确的 429 可据台账复核；该样本无法认定其他进程占槽、具体网关策略或八个指数错误均为限流。[请求观察位置](../../../packages/data/src/ditto_data/sources/tushare/client.py#L377) · [指数批处理及错误计数](../../../packages/data/src/ditto_data/sources/tushare/adapters/index.py#L322) · [并发上限原验](../../evidence/734-local-handoff/local-tickets/local-102.md) · [正式分用途交付规格](../../evidence/734-local-handoff/local-tickets/local-112.md)

此前五个业务日（11 月 23–27 日）的原始晚窗就绪 0/5，原次晨检查 1/5，该一日读到前夜手动补发。五日最终都有 A 股和 ETF 版本。首样、三日自然发布、五日按用途按截止、长期滚动可靠性分别验收。Google SRE 的管道标准分别测量新鲜度、正确性、覆盖率，并以用户获得有效结果为目标；Prefect 的状态只回答相应 flow/task 本身的执行问题。[既有逐日回执](../data-final-review-2026-11-28/operations.md) · [Google SRE 的管道指标](https://sre.google/workbook/implementing-slos/) · [Prefect 运行状态](https://docs.prefect.io/v3/concepts/states)

## 从来源行到可执行证券日

- 正式覆盖 API 的 48 项均注明测量日为 11 月 7 日，19 ready、28 partial、1 empty（ETF 分红）。此表适合作为覆盖合同。收盘首检、规范版本和规则适用范围承担今日的资格判断。整体场景验收的冻结分母另为 47 项、四场景。[覆盖 API](../../../apps/backend/src/ditto_apps/api/routes/datasets.py#L28) · [整版验收口径](../../data/readiness-711-2026-11.md)
- 11 月 27 日 A 股规范版 `61b9f67e…` 绑定 5,849 个历史成员及 11,898 份来源观察，执行起点为 2014 年；ETF 版 `a93ae50b…` 是 13 只固定宽基样本，389 份观察，数据开始于 2025-10-15，执行起点为 2026-11-02。注册表 16 个版本、2 个当前指针、0 个已撤销版本是本次盘中读数。A 股报价、现金分红、公司行动和执行适用域可独立核查。受限历史和固定 ETF 池产生的选择偏差必须随报告保留。[历史池与发布范围](../../evidence/734-local-handoff/local-tickets/local-107.md) · [规范发布](../../adr/0003-data-storage-strategy.md)
- 在该 A 股版的不可变 `execution_gaps` 文件逐证券日统计，90,420 条分别由缺报价复权 76,305、缺估值复权 11,877、公司行为未验证 1,726、涨跌停未验证 510、无效报价 2 构成。缺报价复权集中在 2013–2022 年的 241 只证券，有 63 只证券出现过估值因子缺口。11 月 23–27 日各有 14、6、16、9、19 个公司行为未验证的证券日。既有隔离能保护消费正确性。检验具体回测是否选中、持有或交易这些证券，比补齐 90,420 条的总数更值得投入。[规范版历史缺口与处理](../../evidence/734-local-handoff/local-tickets/local-107.md) · [既有复权和事件核对](../data-final-review-2026-11-28/operations.md)
- 11 月 30 日 `stock_status` 的正式收盘详情显示就绪 5,584 行，网页直接渲染 `valid_rows`。同一快照保留的规范写入为 5,581 行。按源代码反连接发现 688845.SH、301661.SZ、920319.BJ 三条仅出现在当日供方状态帧，同时均缺当日名册、行情、复权及本机注册身份。现有写入按外键过滤，这三个身份的当日上市可交易资格未知。此处有直接证据证明读数容易令人误以为全部入库，尚无证据证明既有回测有三只真实漏单。建议在已有详情显示源有效行、规范入库行及差额原因，命中适用成员或持仓才作硬阻断。[现行读取](../../../packages/application/src/ditto_application/processes/ingestion/eod_readiness.py#L402) · [状态写入](../../../packages/application/src/ditto_application/processes/ingestion/data_writer.py#L1145) · [工作台展示](../../../apps/web/src/features/home/components/close-data-health.tsx#L275)
- 两融市场凭据已经拒绝零行、沪深单边和写入不实。11 月 27 日业务日实收 4,492 行，11 月 30 日 09:47 晚补入库。对现行覆盖函数输入沪市 1 行、深市 1 行，得零个市场缺口；仅有沪市 1 行则正确报告缺深市。该检查证明所需交易所出现，逐标的完整率尚需适用日期的名册。先用现有近窗按市场行数和历史首见比对，为异常骤降给出提示；只有具名策略需要全量两融时再采购或恢复完整名册。基金份额 11 月 27 日已有 1,744 行，30 日晚首试尚空。同日期价格与执行用途各按自己的字段判断。[市场写入判定](../../../packages/application/src/ditto_application/processes/ingestion/post_ingest.py#L682) · [Tushare 两融更新与上限](https://tushare.pro/wctapi/documents/59.md) · [Tushare ETF 份额单位及分页](https://tushare.pro/wctapi/documents/207.md)
- 从 11 月 30 日自然摄取首轮读取原件，股票行情 5,578、ETF 行情 1,741 和股票涨跌停 5,658 行均有匹配的完成检查点，标明 L1/L2；ETF 名册 1,873 行和股票状态 5,584 行分别采用等效约束。旧版“缺列、坏配置或无规则全绿”的概括应撤销。现行样本已经证明这两种凭据会区分，实验态无规则、覆盖不足、正式终端通知及整轮拒绝行为继续按现有专项核销。[DQ 当前实施与专项](../../evidence/734-local-handoff/local-tickets/local-107.md) · [写入校验](../../../packages/application/src/ditto_application/processes/ingestion/quality_gate.py)

## 交付门、成本与可接受风险

| 优先级 | 建议与预算 | 验收及停止条件 |
| --- | --- | --- |
| P0 取证，沿现有排程 | 以业务日、用途、旧/新版、首次资格、原截止、后来补齐和人工介入追踪。单次人工核对控制在半日内。 | 两范围分别核三日自动发布和各自已承诺用途的五日原截止；对迟到、错版、缺基准、撤销及未验值的反例错误放行必须为零。自然流可自愈且守时则结束专项。22:05:55 此版本首轮 API 仍为基础 5/5，最近一次发布回执 waiting，父任务 RUNNING，22:45 尚未到达。 |
| P1 修已复现的诊断误导 | 将现有指数异常的逐码根因、成功唯一代码数与合法空数保留下来。收盘覆盖详情增加源行与规范写入行的差额去向。两个小改合计估 0.5–1.5 人日，可独立推进。 | 用此次 188 码配置和 5,584→5,581 路径回归；页面可区分真实缺证与暂不适用，已有完整分区拒绝和冻结的旧报告保持可重现。只有适用证券当日缺证、持仓或基准受影响时才升级。 |
| P1 有触发条件的时效改进 | 对 429 关联同账号在飞量、请求频率、端点、最终影响与剩余时间，先在夜链内部错峰、缩减不必要的查询或优先基准。首轮确实修回指数，四项辅助输入仍要观察自己的截止。 | 同一根因造成重复人工补救或用途错过硬截止，再安排 0.5–1 人日针对性实验；首次样本不足以批准分布式限流器或增加供应商订阅。对 `rights` 先核源权限，若当期实际事件涉及持仓则从发行人原件复核或继续阻断受影响用途。 |
| P1 有期限 | ETF 规则 73 条于 2027-01-01 到期；当前正式 13 只固定样本在失效边界前为 13/13、后为 0/13。 | 在首个适用开市日前按当期交易规则续证，缺规则的证券拒绝不支持的动作。两融 09:50 首抓从 12 月 1 日生效后取五个真实交易日；目标是分市场及时的画像，盘前首试历史数据保留原截止。[规则和两融原决定](../../evidence/734-local-handoff/local-tickets/local-112.md) |
| 接受当前单机与来源约束 | 46/48 个目录项的来源健康摘要没有备源。优先为实际公司行动、权益调整与争议事实做独立对账。磁盘约 13.6 GiB 可用（22:02 的 `df -k`）。已有隔离 Prefect 服务/worker 中断恢复实测，本轮没有制造正式中断或验证异故障域恢复。 | 可重拉行情与不可重造的首见、账本、研究结果按已有裁决处理。改成唯一账本、换机、或重叠读写反复破预算时重新决策。正式邮件以获准收件人实际到件和重复抑制为准。一次历史系统页五次重载 p95 0.981 秒是既有候选样本，自然发布重叠尾延迟仍需在现有预算上取证。[恢复与容量裁决](../../evidence/734-local-handoff/local-tickets/local-092.md) · [操作手册](../../operations/personal-workstation-operations.md) · [正式性能样本](../../evidence/734-local-handoff/local-tickets/local-107.md) |

## 复核入口

正式 GET 入口为 `/api/v1/status`、`/api/v1/datasets/coverage`、`/api/v1/ingestion/close-readiness?trade_date=2026-11-30` 和 `/api/v1/ingestion/catalog/source-health/summary`。来源限定同日、同源、同请求区间。元数据取 `data/metadata/metadata.sqlite` 中的 `provider_snapshots`、`ingestion_partition_checkpoints`、`ingestion_log` 及 `instrument`。按单个检查点查真实完成，按完整 `execution_gaps` 分区查执行遗漏。多次尝试的最后一行可能覆盖首个失败，需联查进程事件。以下原件留在正式工作站，由业务日和版本定位。

- 正式排程、部署、首轮领取与终态分别在 [调度观察](../../../data/operations/close-session/schedule/2026-11-30.json)、[切换回执](../../../.cache/local-112-production/delivery.json)、[自然摄取事件](../../../data/logs/close-run-70051.jsonl) 及 [Prefect 数据库](../../../.cache/prefect-server/prefect.db)。历史窗口用 [按业务日保存的原截止](../../../data/operations/close-session/deadlines)；自动修补前后由 run ID 与实际 SHA 串联。动态文件可能已较观察时刻前进。
- 固定历史样本可从两个 manifest 的版本、来源截止、成员与分区哈希逐项重算。[A 股固定版](../../../data/canonical/versions/61b9f67e1e1208f6b5c9a8f46937f92c73764cd5f05f09ea16de50441d1bdd42.json) · [ETF 固定版](../../../data/canonical/versions/a93ae50b30208e3a3eeb05711520ae69674562dfbb766c14a57db382364c5342.json)
- 当夜基准原件、股票状态来源帧与状态实际入库可定点核对。基准 `content_sha256` 复算与留存一致。状态差额按同日唯一 `source_ticker` 反连接得到。 [沪深 300 首次观测](../../../data/source_observations/observations/5d39953a165a8b12af1f030a8e7caa952dc7e8c6fc5dc9e0304806cf109f6584.json) · [状态来源帧](../../../data/provider_payloads/tushare/stock_status/d9a39f4528e56b34353954c68bcaaa18.parquet) · [规范状态分区](../../../data/market/stock/status/2026.parquet) · [Fuyao 当日对账](../../../data/operations/close-session/adjustments/2026-11-30)
