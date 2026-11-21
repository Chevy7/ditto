# Ditto 数据层复评 · local-076 正式切换后

2026 年 11 月 21 日 16:54（上海时间）。本轮核查本地 main、正式 Web/API、四条 Prefect 部署、只读存储与隔离反例。产品目标为顶尖个人 A 股与 ETF 日频量化工作台。验收按实际用途、版本和业务日裁定。人工签收沿既定安排暂缓。 [上轮复评](2026-11-20-ditto-data-post-iteration-reassessment.md) · [local-076 范围与裁决](../evidence/734-local-handoff/local-tickets/local-076.md)

## 裁定

**数据架构与普通 A 股日频研究基础达到高标准，整条数据产品链尚未达到顶尖日用水准。** local-076 已正式切换，旧财务误放行和单标覆写市场账都有实质修复。仍有三类可复现的日用差距。普通回测丢失策略调仓频率，ETF 份额资格在行情残缺时可误报，在定点补齐后又可能无法收敛，曾发布的版本失效时无法持续进入恢复待办。正式交互还出现过超过客户端预算的响应。11 月 23 日仍是首轮自然排程验收窗口。 [普通回测入口](../../apps/backend/src/ditto_apps/jobs/flows/backtest.py#L169) · [覆盖判定](../../packages/application/src/ditto_application/fund_share_coverage.py#L20) · [收盘恢复](../../apps/backend/src/ditto_apps/jobs/close_session.py#L325)

## 上轮五项回归

| 任务 | 本轮证据与结论 |
| --- | --- |
| T1 财务回测误放行 | 通过原反例。正式预检用个股选股轮动 v1，2018-01-02 至 02-28、2024-03-01 至 04-30 均拒绝。两张必需财务表在 2018 年窗口首个被阻断日均为 0/3,467，在 2024 年窗口首个被阻断日均为 0/5,352。近期财务、同一 2018 年窗口的纯价格策略、近期 ETF 预检仍可用。此处只证明期限内相应样本资格。当前校验只要求至少一只证券同时具备输入和排名资格，成功响应未证明 Top 20 等策略声明的实际选股宽度。 [共同可用条件](../../packages/application/src/ditto_application/processes/ingestion/frozen_history.py#L1381) |
| T2 ETF 份额分母 | 部分通过。已证行情集合下能识别等行数漏标的，完整重取后成功，重跑可跳过。正式 11 月 20 日物理存储的 1,721 只报价 ETF 均有份额，份额来源状态为 `fresh`，而行情来源市场证据为 `missing`。隔离证明行情不全时份额也能获得市场 `COMPLETE`。当天真实缺行情的证券尚无实证。 [共有的覆盖规则](../../packages/application/src/ditto_application/fund_share_coverage.py#L20) · [写侧](../../packages/application/src/ditto_application/processes/ingestion/post_ingest.py#L405) |
| T3 市场日账 | 原缺陷通过，定点补偿保留独立回执与市场证据。正式 11 月 19 日补采 `562720.SH` 后，1,721 只报价 ETF 已全部有份额，页面准确显示已存覆盖、市场回执待核验。市场尝试 `FAIL/WRITE_ERROR` 原因为响应中两条当前无法确证品种的 `027944.OF` 与 `027945.OF`，与隔离反例的纯缺项原因不同。隔离重演中补齐后重取仍只返回旧子集，市场状态反复 `ETF_COVERAGE_PENDING`。 [市场日志写门](../../packages/application/src/ditto_application/processes/ingestion/evidence_commit.py#L341) · [覆盖的读侧提示](../../packages/application/src/ditto_application/queries/catalog.py#L348) |
| T4 双范围发布及恢复 | 正式 11 月 20 日收盘回执和 Chromium 均读到当前 A 股、ETF 双范围，首页核心数据 5/5。正式回执无已知范围问题。两范围的原始发布时间未记录，22:45 的原 `open_at_check` 沿用，次晨 07:30 原证据为 `ready_by_deadline`。旧日期真实回执可展示部分发布，例如 11 月 19 日仍有 A 股身份并显示 ETF 缺回执。已证版本失效时的持续跟踪仍有缺口。 [回执范围与时间](../../apps/backend/src/ditto_apps/jobs/close_session.py#L671) |
| T5 ETF NAV | 按用途保留。以估值日与同日实存行情对拍，11 月 19 日估值为 1,695/1,721，20 日为 1,654/1,721。来源健康中的 10,164/10,124 行是对应响应证据计数，包含其他估值日。现有价格与执行路径可继续使用，严格历史 NAV 或折溢价启用前须核对估值日、公告时间、修订和窗口覆盖。 [NAV 适配入口](../../packages/data/src/ditto_data/sources/tushare/adapters/etf.py#L502) · [NAV 查询](../../packages/application/src/ditto_application/queries/market.py#L386) |

正式 Web、API 和四条 Prefect 部署均为 `82b3b5e1146ebfc2f2ba244d2f16aedf27949562`。四条部署状态为 READY。正式 Web/API 契约为 `eaed39287c9f7294918bacc6fe4621de7a1fd11b21434be70aa22e209f148596`。11 月 20 日两范围的对象校验通过，返回以下原始身份。 [实际对象校验入口](../../apps/backend/src/ditto_apps/registry/contexts/canonical_recovery.py#L54)

- A 股价格与执行 `fc5def7b9a9d36ee9322c547b45a46d48dad2a4a86b8d66a961a99ea3f188e74`
- ETF 价格与执行 `26d7a8930d3a307603a63be5100450b2e616d5f0146acb2e259576256bef3628`

## 会影响正式使用的反例

1. **P0 · 普通回测声明月频却按日生成调仓计划。** 正式 API 读回 `seed_stock_selection_rotation` v1 的运行配置为 `M`，模板也声明 `monthly`。普通回测 worker 创建配置时未带入该值。初始化默认 `daily`，历史财务决策日和执行引擎沿用此配置。读回既有真数据隔离回测 `76389999` 的报告和检查点，留存的参数是月频，但 11 月 2–19 日检查点覆盖的 14 个交易日每天有计划检查，11 月 3 日起每天同时有买卖。在 11 月 2 日仍持有的证券于 11 月 3 日出现新生成的卖出计划，例如 `plan-order-21`。这会改变样本时点、换手、费用和收益。当前代码路径仍存在，具体生产历史运行影响范围未普查。 [普通请求默认值](../../packages/application/src/ditto_application/processes/execution/backtest_process.py#L173) · [实际传递](../../packages/application/src/ditto_application/builders/service_factory.py#L591) · [财务决策日](../../packages/application/src/ditto_application/builders/service_factory.py#L1331) · [引擎配置](../../packages/application/src/ditto_application/processes/execution/backtest_process.py#L624)
2. **P1 · ETF 份额分母资格和定点恢复尚未闭环。** 第一条隔离反例用两只上市 ETF，仅一只行情落盘且无市场完成回执，相应一只份额仍完整并被跳过。第二条反例两只都有行情，市场缺一只份额，再经真实单标补采后物理齐全，市场重取仍报告 1/2。先核验行情分母。先用已有完整市场重取收敛，只有实证上游会持续遗漏个别合法 ETF 时，再用同来源、同业务日、同证券范围的完成证据核验最小组合，保留原市场和逐标记录。 [读取端的市场回执复查](../../packages/application/src/ditto_application/fund_share_coverage.py#L80) · [市场写入调用](../../packages/application/src/ditto_application/processes/ingestion/post_ingest.py#L405)
3. **P1 · 发布异常能读出，后续修复待办会丢失。** 在隔离目录用当前 A 股、ETF 的真实版本对象与 11 月 20 日双范围回执，仅撤销临时目录中的 ETF 目录条目。日修补返回 `VERSION_UNAVAILABLE`，生产器未被调用。首次发布记录仍为 `published`。把恢复扫描日期推进到 11 月 23 日后，`open_days` 为空。保留首次历史正确，但应把后来发现的失效持久化成现有后续待办，直到可验证恢复或明确复核处置。维持明确的版本替换权限和原因。 [待办枚举](../../apps/backend/src/ditto_apps/jobs/close_session.py#L132) · [定时修补写门](../../apps/backend/src/ditto_apps/jobs/close_session.py#L325) · [显式重建分支](../../apps/backend/src/ditto_apps/jobs/close_session.py#L414)
4. **P1 · 交互预算出现实测超限。** 串行抽样正式收盘健康 5.87 秒，近期财务预检 5.12 秒。两者并行时分别为 6.18 和 4.41 秒。三路 HTTP 与本机测试并跑时，观测到 18.73 和 10.51 秒，超过 Web 默认的 10 秒。正式浏览器快速选择用途及日期后，也实际显示了 10 秒预检超时并禁用提交。样本规模不足以估算 p95。健康查询在调用中重新校验两个范围共 154 个对象的完整字节。优先测量该段耗时并减少同版重复读校验，保留正式发布、恢复与坏件拒绝所需的完整校验。复评期间卷曾只有约 4 GiB，盘后再查约 13 GiB，仍需夜链记录实际 RSS 和临时盘水位。 [客户端预算](../../apps/web/src/api/transport.ts#L120) · [浏览器预检与禁用](../../apps/web/src/workflows/backtest-catalog/backtest-create-form.tsx#L104) · [逐对象校验](../../packages/data/src/ditto_data/services/canonical_data.py#L876)

## 因子、Fuyao 与产品边界

- **因子。** 按需计算已有固定版本研究证据。自动规格在正式回执为 `not_configured`，首条启用前用该消费者的真实可参与集合对拍候选、有效值及排除理由。现规则有限值大于零即可算完成，前轮已复现 5,500 个候选只有 1 个有效值仍计完成。本轮确认规则仍在。评价首版沿已裁决的固定样本 Rank IC、分位前向收益和覆盖诊断。可执行的扣费净值从策略回测读取。 [收盘因子完成谓词](../../apps/backend/src/ditto_apps/jobs/close_session.py#L482) · [因子口径裁决](../evidence/734-local-handoff/local-tickets/local-070.md)
- **Fuyao。** 保持 Tushare 主源与 Fuyao 的 A 股复权事件对账，使用留存原件、有效前收和独立的比较分母。既有离线盘后样本 11 月 18 日 6/6、19 日 5/5 相对容差内，17 日 10/11 可比，单边证券保留缺证。当前正式 11 月 19、20 日的首份与最新对账均为空，尚无正式自然闭环。11 月 23 日按实际部署校验同业务日原件摘要、观察时间、主源身份、候选/配对/可比/冲突和页面结果。辅源短时不可用可接受，页面必须明确说明，影响持仓或执行的未核实证券沿原规则处理。 [Fuyao 证据与字段](../evidence/734-local-handoff/local-tickets/local-073.md)
- **覆盖、扩展与长期维护。** 现有 47 项验收库存、十年以上固定普通回放、有效历史成员与可追溯发布是扎实底座。47 项为读取及用途台账，ETF 真实生命周期、严格财务、公司行为结算、次日建议与 Paper 仍靠各自实证。Qlib 的修订时点、LEAN 的历史宇宙和按市场日历调仓、Zipline 的可选摄取批次均支持现设计路线。继续沿用 SQLite 目录、Parquet 对象及现有收盘台账。有限准入、标旧回退、少量边界证券隔离和大窗口后台运行都可按说明交付。 [47 项证据](../data/readiness-711-2026-11.md) · [Qlib PIT](https://qlib.readthedocs.io/en/stable/advanced/PIT.html) · [LEAN 研究指南](https://www.quantconnect.com/docs/v2/writing-algorithms/key-concepts/research-guide) · [LEAN 调仓示例](https://www.quantconnect.com/docs/v2/writing-algorithms/key-concepts/algorithm-performance) · [Zipline 数据版本](https://zipline.ml4trading.io/bundles.html)

## 最小改进顺序与验收

| 顺序 | 工作及完成条件 |
| --- | --- |
| 1 | 统一普通回测的有效调仓频率。复用已有频率解析和交易日历，让预检、启动、续跑和报告绑定同一频率及决策日。以一个月频财务策略和一个周频 ETF 策略跨边界验新决策、原有待成交及风控动作，保留一个日频正例。原报告身份保留，按影响范围重跑并清楚标记旧样本。 [严格研究现有解析](../../packages/application/src/ditto_application/builders/_research_execution_bindings.py#L195) |
| 2 | ETF 先证明行情分母，再收敛市场日账。同一批用两个反例、完整重取、已有单标隔离和 11 月 19/20 日正式证据对拍。历史缺证向读侧露出，待核实品种继续留证。 |
| 3 | 让原发布仍可追溯，同时把撤销、缺件和摘要损坏形成跨交易日待办。验其中一个范围失败、另一范围仍可读、第二天仍能找回待办、核准修复后的新身份可消费及原截止保留。 |
| 4 | 用工作台首页、收盘健康、同日预检和真实夜链并发做有限测量。以现有 Web 10 秒为硬预算并留余量，检查正常、缺版回退、撤销和坏件路径。优先合并重复读取或复用已验证且具备失效约束的结果。 |
| 并行里程碑 | 11 月 23 日 21:55 主链及 22:45 截止，24 日 02:00 补偿与 07:30 复查，四项目前均为 `Scheduled`。验收绑定实际运行 SHA、原业务日、双范围身份、首次截止与补证、Fuyao 结果和磁盘峰值。现 SMTP 为 `not_configured`，实际邮件送达待证。若当晚仍执行当前版本，只记该版本的真实结果。 |
| 条件门 | 首条自动因子规格启用前验消费者覆盖。新增严格 NAV、折溢价、超出普通财务已证区间或新的账本用途时，仅补实际消费所需字段、日期和证据。 |

独立定向测试 155 项、PIT 952 项通过。另跑 ETF 隔离反例 2 项。架构检查 43 项约束通过，契约检查的 4 项 HTTP 合规测试通过。正式浏览器读回 11 月 20 日双范围状态。逐步等待预检完成后，2018 年日期窗口也在浏览器显示明确的财务缺证，提交不可用。正式验证只读，具体策略结果的真数据证据来自既有隔离运行。47 项逐字段、当前完整历史深度、自然运行连续性和整机恢复时间仍沿原专项取证。
