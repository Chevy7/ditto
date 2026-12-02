# 固定版本的因子研究、回测和账户结果可采信到哪里

2026-11-30 上海时间 21:56–22:02，正式 API 与源码提交均为 `23df29a03`。读正式 SQLite 时使用 `mode=ro`，计算仅读取报告所钉的不可变文件。三个短窗策略的历史结果和动量 v2 的原始诊断可以重开。用分位收益挑因子之前有一项可复现的样本选择问题。用统计显著性筛选信号之前还有一个小样本门槛问题。[前次量化复核](../data-final-review-2026-11-28/quant-methods.md) · [正式研究与 ETF 事件的逐项回执](../../evidence/734-local-handoff/local-tickets/local-107.md)

## 时点与实际覆盖

- **已经改对。** 动量 v2 的注册物化和选股价格读取均引用同一后复权声明。旧 v1 保留原价。截面秩按有限值平均排名。股票拆分端点按同版复权，H 个交易会话按日历定位，候选、缺行、无效值、到期和可定价逐层计数。隔离专项覆盖成员晚到、缺价、确切截止、拆分与缺失并存、撤出证据与持仓估值。普通研究保持“发布时重建”的声明，正规财报修订还须能证明截止时可见的值。[动量定义](../../../packages/features/src/ditto_features/factors/alpha.py) · [选股](../../../packages/application/src/ditto_application/processes/selection/assemble_facts.py) · [标签与可见性](../../../packages/application/src/ditto_application/queries/forward_return_service.py) · [Qlib 的财报披露与修订链](https://qlib.readthedocs.io/en/stable/advanced/PIT.html)
- **原件已从零变为一。** 正式 `derived_spec / derived_version / derived_run / factor_evaluation_run / factor_evaluation_idempotency` 五表各 1 条。正式 GET 列表、详情均为 200。专指 `momentum_1m@2`、物化 `drv-dc5ff645ba76`、A 股版本 `61b9f67e…`、报告 `b1608d5f…`，业务窗 11-02 至 11-27，信息截止 11-27 23:08:00.261072，H=5，后复权收盘至收盘。交易日分母为 20 日覆盖、19 日评价、14 日标签已到期、13 日有可用 IC。券日分母为 111,572 个应有成员记录，其中 5,711 个完全缺行、154 个候选值为空、27,836 个有限候选的标签未到期、5,612 个已到期但不可定价、72,259 个有标签。这个样本足以验证生产方法的行为，更长窗口的值级 PIT 仍须另证。[评价操作手册](../../../packages/features/docs/factor-ic-diagnosis.md) · [正式物化与保存回执](../../evidence/734-local-handoff/local-tickets/local-107.md#2026-11-29-正式切换与-t2-报告回执)

## 本次发现的三个问题

| 优先级及影响 | 现行行为与量化影响 | 建议、通过条件及预算 |
| --- | --- | --- |
| P1，毛分位收益存在事后分组；用其选择或晋级因子前处理 | 正式保存路径先把有限信号与未来有价标签作内连接，再对幸存者做当日五分位。某券日后停牌或退出，其他仍可定价券也可能换组。原 72,259 个配对中 33 个券日换组，遍及 13 个有价日。此次单组最大差 1.3542 bp、顶底毛价差最大差 1.1019 bp。预先剔除所有已知入场排除后，仍有 24 个券日受退出端缺失影响，涉及 11 日。当前没有发现该路径改变真实订单或 Rank IC。 | 按声明在 D 截止的合格、有限券上先定组，之后连接 H 日标签。各组显示应入、可定价及排除数，保留缺价的未知收益。原保存身份按旧口径复开，升级后跨口径比较有明确提示或拒绝。验收用缺价、退市、并列与倒序，其他可定价券留在原组。建议 0.5–1.5 工程日。若产品保留现口径作描述统计，表头应显式写「按事后有价样本重新分组」，并限制其作决策组合解释。 |
| P1，少量 IC 也可呈现极强显著性；依赖 p 值晋级前处理 | H>1 的现行 HAC 用实际交易会话序号，缺期不压缩，固定滞后 H−1。新版只要有限日 IC 有足够非零极差即可展示推断。H=5，仅相邻两日 IC 为 0.10、0.11，现行函数给 t=46.96、p=0（浮点下溢），v7 展示门为真。正式唯一报告有 13 个有效日，p=0.88655，此反例没有将该正式样本判成显著。H=1 当前使用普通 t 推断。 | 小样本默认只展示均值、离散度、有效日与逐日序列。明确推断方法、带宽、有效日及相应滞后可用对数。选择因子时登记时间切分与试验数，复用已有封存留出流程。最小通过条件为本例无法对外声称显著、缺期不压缩、合格样本对拍独立实现。建议 0.5–1 工程日；精确样本门属于产品方法决策，H−1 无法消除所有信号持续性与小样本误差。 |
| P2，缺价原因可能引导操作者无效补采 | 11-20 决策的 5,566 个有限券日到 11-27 到期，报告有 5,563 个 `exit_unpriced`、2 个退出停牌和 1 个入场停牌。同一固定版的这 5,563 条退出股票日线全部存在，知识日统一为 11-28，11-27 23:08 原截止的可见数为零；同批 5,563 条复权因子当时已可见。拒绝纳入收益是正确的。 | 对受限使用者显示「退出端点截止时不可见」，在已获授权的诊断面区分已观察但尚未可知与未知缺价；旧版本及原截止始终拒绝。真实缺行、停牌、晚到报价各一例，逐日及导出分母一致。建议与分位分母同批，约 0.25–0.5 工程日。 |

实际计算顺序来自[保存入口](../../../packages/application/src/ditto_application/processes/research/create_factor_evaluation_run.py)、[评价装配](../../../packages/application/src/ditto_application/queries/evaluation.py)、[序列计算](../../../packages/features/src/ditto_features/evaluation/evaluator/_orchestrator.py)和[分位计算](../../../packages/features/src/ditto_features/evaluation/metrics/portfolio.py)。因子排序组合在形成时确定分组，再观察下一期收益，是 Kenneth French 按 6 月末市值形成组合并跟踪随后一年的做法。这里借用时间顺序，Ditto 继续按自己的日频截面和券池定义。[French Data Library 的组合形成规则](https://mba.tuck.dartmouth.edu/pages/faculty/ken.french/Data_Library/det_port_form_sz.html)

现行 HAC 统计和可展示门分别在[统计计算](../../../packages/features/src/ditto_features/evaluation/metrics/ic_computation.py)与[运行记录](../../../packages/features/src/ditto_features/evaluation/run_records.py)。统计估计依赖时间序列及滞后选择；公开实现明确以连续等距时间为适用前提。建议在有晋级需求时调用现有的时间划分、purge、embargo、holdout 和试验台账。此次未验证这些研究治理门在正式工作站完成过一次晋级。[statsmodels HAC 说明](https://www.statsmodels.org/stable/generated/statsmodels.stats.sandwich_covariance.cov_hac.html) · [Ditto 研究治理门](../../../packages/analysis/src/ditto_analysis/experiments/gates.py)

### 分位影响的复算方法

固定 `factor_evaluation_run.payload_json.input_identity` 中记录的规范版和物化 run，从 `derived_partition.partition_path` 读该 run 的 `2026.parquet`。用 `CanonicalDataService.bind(version_id)` 和 `ForwardReturnService(saved_diagnostics=True, decision_window=(2026-11-02, 2026-11-27))` 复用现行成员、可见性和收盘对齐。F 为该服务的 `factor_frame`，R 为同一服务 H=5、股票、后复权的 `compute()` 输出，将两个交易日键归一为 Date。以下为独立复算核心。

```python
keys = ["trade_date", "instrument_id"]
bucket = (
    pl.col("value")
    .qcut(5, labels=list("12345"), allow_duplicates=True)
    .over("trade_date")
    .cast(pl.String)
)
paired = (
    F.with_columns(decision_bucket=bucket)
    .join(R, on=keys, validate="1:1")
    .with_columns(priced_bucket=bucket)
)
moved = paired.filter(pl.col("decision_bucket") != pl.col("priced_bucket"))
assert paired.height == 72259 and moved.height == 33
```

把 `paired` 分别按交易日与两种组别计算 `count()` 和 `mean(forward_return)`，有价日 13×5 组的现行均值与数量和正式保存结果逐项吻合（均值误差小于 1e−9）。11-05 第二组按完整决策截面为 −0.218561%，按有价样本重分为 −0.205019%。六券手算用 1…6 的因子、1% 至 6% 的标签和两组：当第 5、6 券退出报价缺失，当前算法将第 3 券从低组重新分到高组。保持决策组不变时，低组仍有第 1、2、3 券，均值仍为 2%。

## 回测、账户与投入边界

| 用途 | 当前证据 | 资格边界与下一步 |
| --- | --- | --- |
| A 股价格、财务窄窗、ETF 窄窗回测 | 在 `23df29a03` 正式 GET 同一批原 run 的状态、请求、NAV、成交、报告，全部可读。三者均 completed，净值点依次为 23、23、10 个。按完整分页和报告复核，已平仓交易依次为 65、19、4 笔，模拟成交为 107、40、7 笔。[完整分页复核](investment-check.json)请求中的 A 股版本 `61b9f67e…`、ETF 版本 `a93ae50b…` 与原件一致。此前正式 Chromium 重开及导出逐值相同。 | 这些是对原件的跨版本读回。当前三次 GET replay/proof 均为 404，现有证明入口用于保存的重放证据，本轮没有新执行一次同输入回测。升级为原样重算或正式迁移声明时，选一条实际策略在隔离根按原数据、策略、费率、滑点与规则重跑，对拍每日持仓、现金、逐笔成交与净值。 |
| 严格历史、ETF 长窗及公司行为 | 既有正式财务长窗在首个决策日共同覆盖 0/2,225 时拒绝，短窗已成交。普通历史涵盖 2014 年的日历和部分价格；对原 13 只 ETF、原十年窗口，源调查区分 47 个缺成交券日，已验证 41 条执行期估值声明可实现拒绝买卖，4 个真实份额变更日仍需可知估值和数量，两个预热日另计。 | 继续展示逐用途、逐券与最差决策日。当前已保存三例不可推广至原 ETF 十年池或财务严格历史。只在确有策略需要时按四个已定位的折算日追公告、份额、碎股、复牌价及可知时点，再跑原参数。单策短窗回报的好坏不能推出可交易超额收益。 |
| 次日建议、Paper、Manual | 正式 `trading.sqlite` 只读计数为 Paper 1 个会话、10 次执行、1 次对账。该会话交易日为 10-21、状态 paused；日记账账户只有 1 个 paper，未发现 manual 账户。当前定向隔离测试覆盖 Paper 拒绝未来/撤销/不完整规范输入、Manual 停牌估值与已付现金。 | 稳定日用前在真实授权的下一次自然会话核“目标交易日、原版本、下单/未成交原因、费用、翌日复核”。Manual 有真实用途再在其账本对拍股数、现金、分红与费用；首个持仓跨公司行动时检验估值可用同时交易被拒。只读评估未写入账本。 |
| 成交真实性和晋级 | A 股与 ETF 的费率、零量停牌、涨跌停、限价、部分成交和收盘竞价均有模型，真实 A 股短窗已有成交。日频情境不能由逐日 OHLC 恢复盘口与排队。分位毛标签关注两个收盘价，ML 另有次日开盘入场的口径。 | 策略有足够容量与换手风险时，优先复用成本、参与率和无法成交场景做敏感性对比，记录何时在费用或不能成交后翻转。已有留出与试验登记适合正式晋级。对目前日频单人产品，盘口、分钟历史和更复杂冲击模型由具体策略用途触发。 |

[正式短窗研究与 ETF 对拍](../../evidence/734-local-handoff/local-tickets/local-107.md#2026-11-30-正式研究实跑与-etf-折算接口对拍) · [四个折算日的原件](../../evidence/734-local-handoff/local-tickets/local-107.md#原池非成交估值与份额变更日) · [回测成交规则](../../../packages/backtest/src/ditto_backtest/simulation/fill.py) · [LEAN 对成交、费用及滑点的分工](https://www.quantconnect.com/docs/v2/writing-algorithms/reality-modeling/key-concepts) · [LEAN 回测与实盘的对账边界](https://www.quantconnect.com/docs/v2/writing-algorithms/live-trading/reconciliation)

## 本轮验证范围

以 `uv run --no-sync pytest -q` 对下列五个文件执行 94 项测试，全部通过，pytest 报告耗时 5.70 秒。另执行上述正式固定版本读回、分位反例、真实影响核算和小样本统计反例。正式结果来自已有 run，本轮未重提策略、生成新因子产物或办理本人签收。[标签与 PIT](../../../packages/application/tests/unit/query/test_forward_return_service_unit.py) · [IC](../../../packages/features/tests/unit/evaluation/test_ic_computation_boundary_unit.py) · [截面算子](../../../packages/features/tests/unit/test_expression_cross_section_crosscheck_unit.py) · [冻结账户估值](../../../packages/application/tests/integration/test_published_valuation.py) · [Paper 输入](../../../packages/application/tests/integration/test_published_paper_inputs.py)
