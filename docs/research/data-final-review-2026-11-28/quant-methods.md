# 因子研究、历史回测与消费资格复核

2026-11-28 上海时间。源码核对基线 `5855290b1`。取证包括两个当前正式规范版、财务值级覆盖、隔离规范发布和聚焦回归。正式策略覆盖接口读回采用本轮主评估的只读样本，接口返回的服务身份为 `5d9bfc04f`。 [研究票](../../evidence/734-local-handoff/local-tickets/local-106.md)

## 判定

| 维度 | 判定 | 关键证据 |
| --- | --- | --- |
| PIT 与冻结价格执行 | 核心链达到高标准 | 普通回测按规范发布读数，共享输入资格，保留历史重建限制。隔离测试验证晚到哨兵、撤销、必需报价、停牌锚与预热缺口。冻结旧版后的正式消费范围以下方实测为准。 |
| 因子工程 | 条件达标 | 编译、输入与产物身份有约束。治理因子 `momentum_1m` 的物化和策略装配仍走不同价格口径。截面秩把非有限值变成有效分，且给相同信号不同秩。 |
| 因子评价及统计 | 未达标 | 发布版绑定有效。默认标签在真实经济结构下计算错值，缺任一端点即阻断，样本诊断按日历存在性先记为已标注，IC 推断忽略依赖结构。现有终审规格的标签复用定义还需校准。 |
| 财务研究 | 近期普通历史重建有窄窗资格，严格历史未达标 | 正式发布已含两表。值级证据在 10 月 20 日附近从零骤增，与旧报告期无关。实际长窗预检按原规则拒绝。 |
| ETF 与账户消费 | 条件达标 | 13 只 ETF 的短窗已通过覆盖接口。持仓公司行为、长窗交易执行、NAV/份额策略和 Paper/Manual 同版账本分别需验证。 |

## 因子链的实际入口

- **表达式与物化。** 治理注册生成 `DerivedSpec`，按发布绑定的行情、可见时点和输入依赖编译，物化保存编译规格、源快照、版本与知识截止，读取重验来源及整截面资格后投影。`momentum_1m` 的实际 `execution_policy.adj_type` 是 `none`，选股的价格依赖则走复权计算。同一数据版本、证券池和计算日上，除权场景的同因子值可以不同。11 月 23 日 `3835e0495` 至本轮 HEAD 无因子、评价或策略装配实现变更。 [规格注册](../../../packages/features/src/ditto_features/services/spec_registration.py) [物化输入绑定](../../../packages/application/src/ditto_application/processes/materialization/runtime_input_provider.py) [按需装配](../../../packages/application/src/ditto_application/processes/selection/assemble_facts.py) [上次因子终审](../data-final-review-2026-11-23/06-factor-chain.md)
- **保存与读回。** 生产保存入口固定实际 artifact/run、规范版和计算结果，撤销会拒绝受影响的详情/比较/导出，已有结果按原定义重开。保存评价默认 `adj='none'`。Web 的图表已显示标签起止约定、持有期和复权，计算端仍需改默认。旧 CLI `ops factor-ic` 和 Agent 应用查询仍调 `evaluate()` 全量旧报告，该路线有正式环境闸门。它产生的多期年化、换手、净收益及显著性口径不能作为研究结论。 [保存入口](../../../packages/application/src/ditto_application/processes/research/create_factor_evaluation_run.py) [评价运行身份](../../../packages/features/src/ditto_features/evaluation/run_records.py) [旧 CLI](../../../apps/backend/src/ditto_apps/cli/commands/ops.py) [Agent 应用接缝](../../../packages/application/src/ditto_application/queries/research_evidence.py)
- **正式配置。** 11 月 28 日 17:06 对 `data/metadata/metadata.sqlite` 只读计数，`derived_spec`、`derived_version`、`derived_run`、`compiled_expression_cache`、`factor_evaluation_run`、`factor_evaluation_idempotency` 六表均为 0。维持无正式消费者时定时物化 `not_configured`。真实全市场评价和同版按需对拍各取一次可复核样本，再决定是否为首个消费方配置日常生产。 [现有实施规格](../../evidence/734-local-handoff/local-tickets/local-095.md)

### 独立反例

在临时目录用现有 `publish_market_inputs` 写隔离不可变规范版，测试两个完整成员，推理会话为 2026-01-05 15:00，信号可用时间 14:59:59，发布源截止 2026-01-13 20:00。读真实 `ForwardReturnService` 保存诊断路径，完整样本版本 `132989c7…`，缺一价样本版本 `4e929948…`。截面排序用实际编译器求值。 [规范版测试接缝](../../../packages/application/tests/published_materialization_support.py) [标签与分母](../../../packages/application/src/ditto_application/queries/forward_return_service.py) [截面排序实现](../../../packages/features/src/ditto_features/expression/codegen/_cs_operators.py)

| 反例 | 实际结果 | 实际影响 |
| --- | --- | --- |
| D+1 发生 2:1 拆分，证券 1 原价收盘 20→10，因子 1→2 | 默认 `none` −50%，`hfq` 0%。证券 2 正常 +5% | 分位、IC 和价差可以被公司行为改写。复权后的价格收益应表述为复权价隐含回报，持仓现金、税费和实际成交由回测/账本核对。 |
| 证券 2 在 D+1 缺报价 | `sample()` 报 eligible=2、valid=2、labeled=2，`compute()` 报精确会话缺价。保存入口整体失败 | 当前没有生成一份带错误分母的成功保存结果。真实市场任何成员的端点缺失仍可阻断研究。 |
| 同一证券同一价格路，分别使用现有评价标签和 ML 标签，H=5 | 收盘 D→D+5 收盘 +20%，D+1 开盘→D+5 收盘 0% | 隔夜段的取舍足以改变评价。直接替换标签会改变业务定义。 |
| 并列 A/B 与 NaN、±∞ | A/B 在输入反序后由 `0.4/0.6` 变为 `0.6/0.4`。NaN、+∞、−∞ 分别成为 `1.0/0.8/0.2` | 截面排序能绕过最终值有限性检查。 |

### 当前改进规格需要调整的三处

1. **先锁标签语义。** 保留产品已声明的 `D 收盘 → D+H 收盘` 研究诊断，D 取 PIT 对齐后首个合格会话。`research_labels` 的现有身份固定 D+1 开盘、D+5 收盘，依赖开盘买入和收盘卖出可成交旗标，可独立作为执行研究标签。两条路径共享会话索引、复权端点运算和缺失状态，继续使用各自的版本化合同。展示收益区间及知识截止。未来退出时点或修订不可见时单列未成熟。停牌缺价、退市终止、跌停无法卖出、源证据缺失、成员不适用用不同原因。会话、已标注、分位归属和用于 IC 的有效样本逐层对账。 [ML 标签合同](../../../packages/features/src/ditto_features/evaluation/research_labels.py) [评价标签身份](../../../packages/features/src/ditto_features/evaluation/run_records.py)
2. **先确保统计诚实，再提供显著性。** 先保留每日 Rank IC、样本量、分位毛前向收益及留出期标识，关闭未经校准的 t/p、复利净值和归因。即使 H=1，截面构成与因子状态仍可能序列相关。需要推断时以交易会话序列计算 HAC，保留缺期位置，申明带宽、样本长度和敏感性，或报告事先指定的非重叠样本；N 太小则输出不可评估。H−1 是重叠期限的一个最低敏感性设置，带宽选择仍取决于依赖结构。样本损失门按市场、因子和用途声明，另看逐日与停牌/退市等集中缺失。Alphalens 的 35% 是输入到分组结果的总损失默认，含价格、空值与分箱损失，仅用于对照。同一因子试验数与时间切分复用试验台账。 [IC 当前实现](../../../packages/features/src/ditto_features/evaluation/metrics/ic_computation.py) [Newey–West 原始论文](https://www.nber.org/papers/t0055) [自动带宽选择](https://www.nber.org/papers/t0144) [HAC 采样间隔要求](https://www.statsmodels.org/stable/generated/statsmodels.stats.sandwich_covariance.cov_hac.html) [Alphalens 缺失比例实现](https://github.com/quantopian/alphalens/blob/master/alphalens/utils.py)
3. **因子身份与单一结果。** 让物化和按需读同一因子复权声明，用独立金标对拍逐券、窗口、券池及可用时点。`value_pe` 继续要求 E/P 的报价与每股盈利同股本单位；用除权与迟报价场景验证，不能把复权默认全局传播给财务比率。`cs_rank/group_rank` 先把非有限输入置空，再以约定分母对有限值取平均秩，保留成员缺失数。升版标签/算子和诊断身份，旧结果留存原样，跨口径比较明确拒绝。CLI 改读同一已保存诊断；首次全市场评价至少含拆分、分红、停牌、退出成员与一组未来修订哨兵。 [终审 T2/T12](../../evidence/734-local-handoff/local-tickets/local-095.md) [财务 E/P 既有验收](../../evidence/734-local-handoff/local-tickets/local-081.md)

### 离线 Agent 因子证据的额外风险

在真实隔离物化里建立 15 券完整截面、旧规范版 `680804ce…`（截至 01-30 15:00）与新规范版 `8c1ffdbf…`（截至 04-02 08:00），Agent 应用接缝请求引用旧版及 01-05 至 03-13。底层 `evaluate()` 计算到了 03-13，报告外层 `catalog_snapshot_id` 显示旧版，内层 `input_identity.data_version_id` 为新版。外层回贴字段通过身份检验，但此报告最后被证据封装拒绝，错误为 `EVIDENCE_PAYLOAD_INVALID / invalid_mapping_key / quantile_annual_returns`。生产的旧报告计算另有禁止直接计算的闸门。本轮没有成功对外封装该报告。未来启用时，应在计算或读取前把可信上下文绑定到真实保存结果和发布/知识截止，重验其实际身份后投影有限统计。用同一接缝做真实旧版、新版哨兵及旧结果重开验证。此项随 Agent 工具解冻，CLI 旧统计随评价先收口。 [评价的真实输入读取与回贴](../../../packages/application/src/ditto_application/queries/evaluation.py) [证据查询](../../../packages/application/src/ditto_application/queries/research_evidence.py) [Agent 封装](../../../packages/agent/src/ditto_agent/tools/_common.py)

## 正式发布与消费资格

11 月 28 日 17:08 读取规范目录 SQLite `current`、版本 manifest 和精确绑定的两财报 Parquet 分片。A 股 `61b9f67e1e12…` 5,849 成员记录，2013-01-01 起预热、2014-01-01 起执行覆盖，末端 2026-11-27。源截止 11 月 27 日 23:08:00。ETF `a93ae50b3020…` 13 成员，预热从 2025-10-15 起、执行从 2026-11-02 起，末端 2026-11-27。源截止 11 月 27 日 23:18:16。两个 manifest 均披露历史信息重建及原始修订证据限制。ETF 带行情、执行、参考、复权、指数、日历六表，`cash_dividends/share_conversions/late_cash_claims` 各空，无份额与 NAV 表。保存、回放和账户事件仍需按用途首验。 [规范版绑定](../../../packages/data/src/ditto_data/services/canonical_data.py) [ETF 发布修复记录](../../evidence/734-local-handoff/local-tickets/local-100.md)

**财务覆盖复算。** A 股发布有 `balance_sheet` 238,224 行，实际知识日 2026-10-20 至 11-26。`income_statement` 243,867 行，实际知识日 2025-08-24 至 2026-11-26，早段例外只覆盖一只证券。两表的报告期范围均为 2011-12-31 至 2026-09-30。使用固定版成员时线与现有 `_qualified_financial_members` 计算 `roe`/`eps` 同报告期子门，分母为该截止的可见成员，未施加成交输入子门。 [财务时间与资格规则](../../../packages/application/src/ditto_application/processes/ingestion/frozen_history.py)

| 信息截止交易日 | 有效财务共同覆盖／已知成员 |
| --- | ---: |
| 2018-05-31 | 0 / 3,521 |
| 2024-05-31 | 0 / 5,363 |
| 2026-10-19 | 0 / 5,574 |
| 2026-10-20 | 5,556 / 5,574 |
| 2026-10-30 | 5,562 / 5,576 |
| 2026-11-27 | 5,579 / 5,580 |

**正式产品预检。** 本轮服务只读 `historical-coverage` 实测 11-02 至 11-27，A 股价格动量、个股选股、ETF 轮动及 ETF 趋势四条种子均 `eligible=true`。个股选股从 2014-01-02 到 2026-11-27 的正式预检测得 155 决策日，耗时约 29.8 秒，首个信息截止 2014-01-01 的合格成交候选 2,225、财务共同覆盖 0；两财表与同报告期 ROE 资格均 0/2,468，按预期拒绝。按 `missing_datasets` 推断财务缺表的旧结论需要更新。首次财务策略以近期合格窗和实际回放取证，选择用途时显示每决策日的共同覆盖、阈值与最差日。严格历史继续沿 37/96 月及值级可知规则，源证据没有补齐时维持研究范围限制。 [共用预检实现](../../../packages/application/src/ditto_application/builders/service_factory.py) [日用首批验收](../../evidence/734-local-handoff/local-tickets/local-074.md) [整体使用前验收](../../data/readiness-711-2026-11.md)

**冻结回放与账户。** 预检与提交使用同一 `qualify_publication`，按完整日历、可读性、成员、基准、分用途财务、预热与拒绝码判定。公司行为按原始价格/股数和发行人证据核对；新复权供应商口径造成的种子日停牌、无原生因子成交已隔离，缺口保留。首次触及真实持仓时对冻结回放、Paper 和 Manual 跨除息/折算的现金、份额、费用、缺价冻结和余额逐日核对。ETF 159917/512100 沿既有转换裁决。研究数据集导出已有已保存身份、校验和、逐输入源观察与受限使用校验；作为当前架构保留。 [回测提交](../../../packages/application/src/ditto_application/commands/backtest.py) [停牌种子日裁决](../../evidence/734-local-handoff/local-tickets/local-099.md) [预热期隔离](../../evidence/734-local-handoff/local-tickets/local-100.md) [研究导出](../../../packages/application/src/ditto_application/commands/research_dataset_export.py) [跨账户验收](../../evidence/734-local-handoff/local-tickets/local-081.md)

## 收口优先级与接受条件

| 优先级 | 最小实作与验收 | 建议投入 |
| --- | --- | --- |
| P0，因子评价重新准入 | 合并 T2/T12 的语义修正、分母状态、数值金标和全市场真实窗口。其中退役错误统计先做，HAC 随有效使用需要再启用。确认旧版重开、相同标签可比较，坏输入通过正常入口拒绝。 | 2–4 工程日加一次真实窗口。 |
| P1，近期财务与 ETF 正式日用 | 把 T11 从新增两表改为现有两表的实际窗口、逐决策财务值与首个回放验收。股票纯价格先走，ETF 窄池先走，历史 E3 与事件账本以真实持仓为触发。 | 每个实际用途约 0.5–1 工程日验证，额外数据考古按缺口另算。 |
| 按用途，Agent 因子证据 | 解冻前绑定真实结果、限制时点、验证封装；复用保存诊断及导出边界。 | 约 0.5–1 工程日，随该消费方启用。 |
| 可接受边界 | 缺值级修订史或成员可知证据的旧区间保持历史重建，维持明确标识与严格入口拒绝；无消费者时定时物化维持 `not_configured`。单一因子尺度变更须带独立金标。 | 以具体消费、回填证据或连续超预算触发复核。 |

## 验证说明

因子/评价五个焦点测试文件 130 项通过，包含晚到与相邻合法时点、同版重开及撤销拒绝。冻结回测、Paper 输入、Manual 估值三个集成文件带选择器合计 43 项通过，30 项未选，覆盖新预热隔离、财务阈值和停牌现金处理。另有小型临时规范发布、正式只读 SQLite 与精确绑定 Parquet 探针。正式全市场保存评价、生产交易写入、真实账户公司行为验收和完整 PIT 重跑未执行。 [因子边界测试](../../../packages/application/tests/unit/query/test_forward_return_service_unit.py) [回测及预检集成测试](../../../packages/application/tests/integration/test_canonical_backtest_flow.py) [Paper 输入集成测试](../../../packages/application/tests/integration/test_published_paper_inputs.py) [估值集成测试](../../../packages/application/tests/integration/test_published_valuation.py)
