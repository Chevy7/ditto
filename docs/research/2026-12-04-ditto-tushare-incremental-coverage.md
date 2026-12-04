# Ditto 财报与 ETF 份额增量评估

2026-12-04，local-130。建议采用同一基线，按实际用途承诺覆盖。近期财报正常自动摄取，早期冷门缺口保留已知状态，正式策略仍使用其决策时点可见的数据。

## 正式环境的增量耗时

只读核对现行工作台数据根的 `ingestion_log` 与 Prefect 的 `daily-ingestion` 实跑。耗时从北京时间 21:55 左右流程实际启动算到三表最后一张记录成功，包含同夜其他任务调度时间。样本为 2026-11-25 至 12-03 的七个交易日。复算以 `.cache/prefect-server/prefect.db` 的 `flow_run` 对 `flow.name` 筛选晚间启动，以 `data/metadata/metadata.sqlite` 的 `ingestion_log` 筛选 `source='tushare'` 和三表业务日期，取各日最大 `last_attempt_at`。

| 业务日 | 三表全部成功耗时 | 首轮情况 |
| --- | --- | --- |
| 11-25 | 2 分 18 秒 | 三表均成功 |
| 11-26 | 4 小时 9 分 17 秒 | 现金流量表、利润表次晨成功 |
| 11-27 | 3 分 6 秒 | 三表均成功 |
| 11-30 | 4 小时 11 分 11 秒 | 资产负债表、利润表次晨成功 |
| 12-01 | 3 分 7 秒 | 三表均成功 |
| 12-02 | 2 分 55 秒 | 三表均成功 |
| 12-03 | 2 分 14 秒 | 三表均成功 |

21 个表日有 17 个首轮成功，最终全部成功。两次次晨成功的间隔包含等候 02:00 补偿，首轮有供应商限流。七晚的多数据集总任务都曾以失败收尾，12-02 的报错为份额空返回，12-03 同时有 ETF 日线及复权抓取异常。本表衡量财报落账，季报披露高峰及整条收盘链的稳定性需各用自己的记录评估。 [摄取日志字段](../../packages/data/src/ditto_data/storage/runtime/ingestion/ingestion_log_writer.py#L99) · [修补入口](../../apps/backend/src/ditto_apps/jobs/flows/repair.py)

实际运行版本按每表近期八个报告期批量拉取，在本地筛掉缺实际披露锚和截止后披露的行。样本每天三表共记账约 13.6 万行，包含同一窗口中已有的披露，日志行数不能用于统计当日新增。增量效率优先改善日常作业和补历史之间的配额竞争，并按现有回执跳过已完成范围。若采集成本仍高，可将较早报告期的复扫移到低频时段，接受更正发现延迟，并保留在用策略所需的追补入口。 [运行版窗口常量](/Users/chevy/Desktop/code/ditto/.cache/workstation-releases/8e87682f0/packages/data/src/ditto_data/ingestion/disclosure_windows.py#L8) · [运行版披露窗口](/Users/chevy/Desktop/code/ditto/.cache/workstation-releases/8e87682f0/packages/data/src/ditto_data/sources/tushare/_fundamental.py#L35)

## Tushare 的数据合同

| 用途 | 接口和适用边界 |
| --- | --- |
| 正式财务三表 | `income`、`balancesheet`、`cashflow` 按单证券查，需 2,000 积分。对应 `_vip` 需 5,000 积分，官方示例按 `period` 批量取一季全市场。普通三表支持公告日期筛选，VIP 按公告日无报告期批量查询、分页及满页行为需要以本账号实测为准。 [利润表](https://tushare.pro/document/2?doc_id=33) · [资产负债表](https://tushare.pro/document/2?doc_id=36) · [现金流量表](https://tushare.pro/document/2?doc_id=44) |
| 业绩预告与快报 | `forecast` 提供区间与类型，官方有整日公告查询示例，普通版单次 3,500 行、每日 20–21 点更新。`express` 提供已披露的初步结果和可选审计标志。两者各有按期 `_vip`，应按公告事件保存。 [预告](https://tushare.pro/document/2?doc_id=45) · [快报](https://tushare.pro/document/2?doc_id=46) |
| 披露计划与派生指标 | `disclosure_date` 的 `pre_date` 是预约日期，`actual_date` 可用于核对已披露缺表，接口单次上限 6,000。`fina_indicator` 提供 ROE、EPS 等指标，普通版单次最多 100 条，`fina_indicator_vip` 文档支持季度批量。派生指标仍受公告与版本时点约束。 [披露计划](https://tushare.pro/document/2?doc_id=162) · [财务指标](https://tushare.pro/document/2?doc_id=79) |
| ETF 份额 | `fund_share` 覆盖交易所基金及场外份额，文档把日期定义为交易或变动日，份额单位万份，单次 2,000 行。`etf_share_size` 支持按日、按沪深交易所批量，单次 5,000 行、8,000 积分。官网说明次日约 08:30 分批更新，海外 ETF 可更晚。应按各自接口口径和可用时点验收。 [基金规模](https://tushare.pro/document/2?doc_id=207) · [ETF 份额规模](https://tushare.pro/document/2?doc_id=408) |

三表输出的 `end_date` 是报告期，`f_ann_date` 为实际公告日期。三表文档定义 `report_type=1` 为最新合并报表，4 为后来公布的上年同期比较，5 为保留的调整前数值。Tushare FAQ 把重复数据里的 `update_flag=0`、1 分别解释为初始、修正。字段可以用于分类与核验，文档没有承诺完整的历史版本链或值级首次可见时间。Tushare 对外披露自己负责标准化、归档和多级质检。 [三表类型](https://tushare.pro/document/2?doc_id=33) · [FAQ 第 7 问](https://tushare.pro/document/2?doc_id=122) · [Tushare 平台介绍](https://tushare.pro/document/1)

聚宽区分给定日期可看到的财务快照与按报告期查数，并提示后者用于回测可能引入未来数据。米筐 PIT 接口同时接收报告期范围和查询日期，支持当时可见的最新记录或全版本，并返回公告发布日和同期/非同期标志。两份文档支持按用途区分最新值和历史可见值的设计，供应商内部抽检频率没有公开。 [聚宽 API 手册](https://cdn.joinquant.com/help/img/JoinQuantAPI.pdf#page=37) · [米筐 PIT 财务接口](https://www.ricequant.com/doc/rqdata/python/stock-mod#get-pit-financials-ex)

## 历史补数的投入产出

- 财报实物复算覆盖 51 季、204,530 个发行人报告期。三表仍缺 302 个整表键，占该名册下 613,590 个候选表键的 0.049%。其中 224 个已有披露状态原件，最后一批核到六份原件，解释 13 个缺键，未取得新增整表数值。2025 年以来的报告期仍有 72 个整表缺键。这些比例衡量物理有无，旧首报和修订的可见性另看证据，缺损也可能集中在某些证券和时期。 [实物复算](/Users/chevy/Desktop/code/ditto/.cache/local-130/issuer-archive-20261204/financial-live-recount-current.json) · [逐键处置](/Users/chevy/Desktop/code/ditto/.cache/local-130/issuer-archive-20261204/remaining-originals-current.json)
- ETF 早期期末查过 743 份巨潮公告 PDF，最终确认 39 个场内份额证券日，其中 24 个改正了库存数值。33 个基金总份额候选在复核后撤出场内读取层，原件继续留档。代码审查发现 9 张候选快照仍可按指定身份进入重放，须从场内份额研究资格中隔离。全市场待核仍有 715 日。继续读季度财报最多只能解决少数期末，而且需要份额类别和单位有明确证据。 [份额读回](/Users/chevy/Desktop/code/ditto/.cache/local-130/issuer-archive-20261204/etf-period-installed-readback.json) · [撤出记录](/Users/chevy/Desktop/code/ditto/.cache/local-130/issuer-archive-20261204/etf-registered-scope-projection-withdrawal.json) · [固定快照重放检查](../../packages/application/src/ditto_application/queries/provider_snapshot.py#L78)
- 严格回测有值得核的例外。Ditto 已实测迪马股份同报告期首报 EPS 为 0.043，后来版本为 0.11，两条 `update_flag` 都是 0。另一个 2014 年初的市场截面先按报告期批量定位 2,207／2,225 只的两表候选，仅剩 18 只需要进一步查报告类型、证券映射或原件。前一条说明版本错会改变信号，后一条说明例外能先由结构化数据缩小。 [实际源调用和历史截止读回](../evidence/734-local-handoff/local-tickets/local-107.md#L425)

## 可接受的降级

- **工作台和常规增量。** 批量取近期报告，自动校验身份、日期、截断、单位和重复，保存首次观察时间、源快照以及后来的变更。工作台按供应商口径显示最新合格值，缺失或源延迟时显示状态和截至日。预告、快报、正式报表分别展示。
- **正式回测。** 仅使用当时可见的快照版本。观察链开始以前，有证据的版本可用，其余缺值或缩短日期。为缺失样本记录分母、按年按分组查看，并实测对信号和入选名单的影响。延迟启用今日版本也可能前视后续重述。
- **ETF 份额。** 历史日缺来源时保留缺口，展示允许标注旧值日期。份额变化或推算流量需要同口径的两个有效观测，缺一端就留空。行情仍可独立使用。
- **复核触发。** 相同业务键和业务值的重复记录可自动归并，保留观察时间。若已披露且定点重取后关键值仍缺，或同一版本冲突、单位异常，只有会影响已承诺的策略、持仓或核心池才查公告。其余保留状态等下一次自然更新。LLM 可定位页码和表项，入库值仍要能回溯原件并通过确定性校验。普通迟到、页面截断先由已有规则与重试处理。 [Tushare 用户的重复行实报](https://github.com/waditu/tushare/issues/1692)

## local-130 的收尾建议

接受历史缺口或较窄的承诺范围，保留已知原因和影响。报价、复权、交易状态、适用公司行为等按实际执行用途验收。财务策略按声明字段设门，现有 E/P 类表达式依赖利润表，ROE 同时依赖资产负债表。现金流量表仍属实验数据，优先保留现有值和确证缺口。早期份额只阻断依赖同口径份额或申赎量的窗口，早期原生限价缺证只阻断需要精确限价的执行回放。单一基线仍要求真实工作台读回与从该基线恢复，历史未知区间继续可见。 [策略依赖](../../packages/application/src/ditto_application/processes/execution/strategy_runtime.py#L29) · [财报成熟度](../../packages/data/src/ditto_data/catalog/metadata.py#L214) · [49 项状态](/Users/chevy/Desktop/code/ditto/.cache/local-130/issuer-archive-20261204/local-130-49项未完成清单.md) · [现行基线验收范围](../evidence/734-local-handoff/local-tickets/local-130.md#L54)

建议到下一轮真实披露观察首轮耗时、次晨补齐和需人工处置的数量。涉及策略的历史缺损先看在当时有效候选池中的分母和入选影响，保留缺失标记。若某字段或时间窗暂无消费者，或已查过入口仍无同口径来源，结束本轮逐件追索，等有具体用途或新增来源再打开。

2026-12-04 维护者采纳该方案，实际执行与验收沿修订后的 local-130。 [项目决策](../adr/0019-data-availability-by-use.md) · [实施规格](../evidence/734-local-handoff/local-tickets/local-130.md)
