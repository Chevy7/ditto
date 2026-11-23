# 终审研究⑥ · 因子链：表达式、物化、评价与统计方法学

- 票：[local-088](../../evidence/734-local-handoff/local-tickets/local-088.md) · 父图：[local-082](../../evidence/734-local-handoff/local-tickets/local-082.md)
- 锚：机构级方法论 × 个人级资源（local-082 Notes，2026-11-23 用户裁决）；统计方法学错误按数据错误计、从严
- 评估人：zcode-agent · 日期：2026-11-23 · 代码基线：本地 `main` `3835e0495`
- 性质：全新独立重评。不沿用 2026-11-20 两份评估（factor-consumption-maturity / post-iteration-reassessment）的评分结论；其留证与 local-070/071/081 修复链只作证据输入。
- 取证：只读探针 13 组（隔离临时目录，未写正式状态根）；联网 2 次检索 + 4 次原始文件抓取（Alphalens、qlib 主源共 8 个文件）；定向回归 762 项通过。GitHub API 返回 403，#268-270、#749/#750 票面取自本地合并提交正文。

三级判定口径：**达标 / 条件达标 / 未达标**（同 local-083、local-092）。

## 一、子面评分表

| 子面 | 三级判定 | 一句话论据 |
| --- | --- | --- |
| 1 · 表达式求值（expr-v3） | **条件达标** | 手算金标 63 例、未来哨兵、编译身份绑定算子版本 + Polars 版本 + 程序字节、同身份重试内容一致校验、嵌套窗口分步程序（11-18 根因修复）构成扎实的求值纪律；但 `cs_rank` 并列值按物理行序打破、NaN 输入排为最高、±∞ 排成有限秩，通用表达式的截面统计语义不成立（治理集合仅 `momentum_1m`，当前暴露面小）。 |
| 2 · 物化 | **条件达标** | 派生物化绑定规范版本、manifest、有限值 DQ、目标日覆盖阈值，隔离回归充分；策略按需路径全市场 6.20 秒已证。但唯一治理因子的物化用原价而策略路径用 hfq，正式根零规格、零产物、零评价；「无消费者维持未配置」裁定复核仍成立。 |
| 3 · 评价（Rank IC、分位毛前向收益、样本覆盖诊断） | **未达标** | 2026-11-20 四缺口在保存诊断路径均已修复并经本轮复核；但标签默认不复权且 Web 无入口改选、任一不可定价端点即整体拒绝并把样本误报为已标注、t/p 忽略重叠、旧全量报告仍可经 CLI 与 Agent 工具产出错误统计。 |
| 4 · 统计方法学正确性 | **未达标** | Spearman（平均秩）与分位 qcut 正确，标签的可用时点、成员、截止对齐达到机构级；但复权口径在因子侧与标签侧双双默认错误，重叠标签推断与多重比较无门，表达式内非有限值被秩「洗白」。 |
| **总评** | **未达标** | 阻塞集中在评价默认口径与两套标签实现（差距 G1–G5），均为低成本根因修复；表达式与物化的工程纪律不构成阻塞。修复 G1–G4 并以一次真实全市场窗口（含除权与停牌）评价通过，是转「条件达标」的条件。 |

## 二、论证

### 2.1 表达式求值（expr-v3）：求值纪律扎实，截面统计语义有洞

权威实现：`packages/features/src/ditto_features/expression/`（lexer → parser → analyzer → codegen → `CompiledDerivedExpression`）。

**达到的部分**

- **编译身份**：`compile_input_hash` 绑定 id、版本、表达式、键与算子版本；`compiler_fingerprint` 绑定 `expr-v3`、analysis 版本、Polars 版本、序列化格式与全局编译旗标（`compiler.py` L84-123）。产物身份含完整可执行步骤字节（`contracts.py` L88-94），替换中间步骤会改变身份（local-050 L476-477）。
- **PIT 结构性防御**：滚动算子统一 `shift(1)`，窗口只看 `[T-window, T-1]`（`_builders.py` L86-124）；`ts_rank`、`ts_corr` 等无 `closed` 参数的算子以 shift 为唯一防线并加组内位置门（`_ts_operators.py` L50-69）。
- **嵌套窗口**：内层窗口先落为临时步骤再算外层（`_visitor.py` L212-220），修复了单条 Polars 表达式下 CS(TS)、TS(TS) 全空或错位的问题（local-050 L476-478）。
- **独立参考**：`test_operator_golden_data.py` 每例为手算期望值（L1-14），共 63 例；另有截面、时序、复合、标量四组交叉核对与引擎测试 120 例。
- **复杂度硬门**：长度 500、深度 10、节点 100、回溯 252（`compiler.py` L47-50、L197-231）。

**未达到的部分（探针实证，Polars 1.43.2）**

- **并列值按行序**：`cs_rank` 用 `rank(method="ordinal")`（`_cs_operators.py` L48-55）。四个并列的 1.0 依物理行序得到 0.167、0.333、0.5、0.667；同一批数据按 `instrument_id` 升序与降序排列，同一证券的秩不同。物化前帧按 `(instrument_id, trade_date)` 排序（`types.py` L314-315），所以并列时「代码小的排前」——确定但无经济含义。该行为是既有契约（`test_expression_cross_section_crosscheck_unit.py` L129-140），但其参考实现是同一条 Polars 表达式，不构成独立语义验证。
- **非有限值被秩洗白**：`cs_rank(x)` 对 `x = NaN` 输出 1.0（最高），`+inf` 输出 0.8，`-inf` 输出 0.2。表达式内 0/0 产生的 NaN（Polars 浮点除法）或除零产生的 ±∞，经截面算子后变成有限值，可通过输出级有限值门并被计为有效。输出边界的 ±∞ 门是有的（见 2.3），但只看最终值。
- **窗口语义与业界惯例不同**：`ts_mean(close, 3)` 在 T 日用 T-3 至 T-1，不含当日；`ts_delta`、`ts_pct_change` 含当日（探针输出）。qlib 的 `Mean`/`Ref` 为标准滚动，含当日（`qlib/data/ops.py` L781-841）。Ditto 的选择更保守且自洽（当日收盘在 15:00 决策时不可得），但算子参考文档是标为历史的旧文档，未写明该语义。
- **窗口按观测行计数**：证券停牌缺行时，`ts_pct_change(close, 3)` 跨过缺口取到更早的 bar（探针：02-07 的值取 02-02 的收盘）。标签侧对会话严格（缺端点即拒绝），因子侧对行宽松，两者不对称。
- **嵌套回溯未求和**：单表达式内嵌套窗口的 lookback 取 `max` 而非求和（`analyzer.py` L169-178）。当前无害：物化重放完整已发布前缀（`runtime_input_provider.py` L107-113），策略装配取 400 日历日与 `lookback+5` 的较宽者（`assemble_facts.py` L821-865）。一旦启用按回溯裁剪的增量或检查点物化即成缺陷。

### 2.2 物化：机制可靠，正式根无产物，裁定维持

**机制**

- **输入绑定**：一次 `bind` 后只读不可变规范发布；行情经 `visible_daily_facts` 按信息截止过滤并带可用时点锚（`runtime_input_provider.py` L98-188、`published_history.py` L143-167）；派生上游按同版本 run 的已发布前缀读取，不足即拒绝（L226-286）；截面资格先整段判定再投影证券（local-081 A1/A4，台账 L9）。
- **身份与确定性**：manifest 绑定规格哈希、编译缓存键、代码版本、环境锁哈希、日历、时区、时序语义版本、来源快照、知识截止与数据版本（`manifest_builder.py` L46-75）；相同身份重试须逐值相等，否则拒绝（`orchestrator.py` L1283-1328）。
- **质量与覆盖**：最小 DQ 对主键、行数、NaN、可计算行 fail-closed（`minimal_dq.py` L62-104、`orchestrator.py` L956-978）；收盘因子按成员、有限值、缺行、阈值资格化（`orchestrator.py` L374-442）。
- **增量复用的护栏**：窗口不同的复用只允许 `scalar`/`cs` 作用域、非 qfq、旧窗口被包含（`orchestrator.py` L896-902），时序因子不会在无前缀的行上求值。
- **按需性能**：11 月 18 日固定发布上，原全市场策略单日因子输入 5,551 个候选、5,391 个有效综合分，6.20 秒、峰值约 0.93 GiB（local-050 L705-708）。这是策略按需路径（`assemble_facts.py`），不是派生物化路径。

**正式根只读核对（2026-11-23 09:20，`data/metadata/metadata.sqlite`）**

`derived_spec`、`derived_version`、`derived_run`、`compiled_expression_cache`、`factor_evaluation_run`、`factor_evaluation_idempotency` 六表均 0 行；`data/` 下无派生产物目录。收盘回执 11-19、11-20 均 `factor_status = not_configured`、预期/完成 0/0，因子段耗时 0.06 与 0.07 秒。即：派生物化 → 保存评价这条链在正式根从未产出过任何产物，其全部证据来自隔离根（如 local-071 L99 的五股 17 日样本）。

**「无消费者维持未配置」裁定复核：仍成立，建议维持**

1. 调度已接线且有门：`_finish_factors` 调 `materialize_close_session`，只跑 `published` 状态的 SERIES/STATE/OFFLINE 规格且 `universe_id` 等于 A 股范围，无规格即如实报 `not_configured`（`close_session.py` L846-884、`derived/reader.py` L287-298）。治理注册只建 `draft` 且不设 `universe_id`（`spec_registration.py` L55-65、L137-147），收盘覆盖还需 `minimum_close_coverage`（`orchestrator.py` L864）。启用需要三处显式选择，符合 F1「启用前硬门」。
2. 当前无生产消费者依赖定时产物：筛选装配即时算因子（hfq），回测因子输入取历史复权价（`assemble_facts.py` L731-789、`_factor_bundle.py` L284-286），两者都不读派生产物；保存评价与研究数据集拼接读取的是任一成功 run，手动 run 即可；产品范围未承诺每日自动因子（`apps/web/PRODUCT.md` L44-58）。
3. 第一个真实消费者是 E5 次日建议（「D 同版规范数据与因子包」，local-081 L115），其自身依赖 F1 且尚未放行。

**但启用前必须先修 G2**：F1 的验收条件是「同版按需逐证券对拍」（local-081 L118）。按现状，任何在回溯窗内有除权的证券，物化值与策略按需值必然不等，F1 过不了。这不是推翻裁定，而是给 F1 加一个前置修复。

### 2.3 评价：2026-11-20 四缺口修复现状复核

保存诊断路径是 `CreateFactorEvaluationRun.create` → `FactorEvaluationFacade.evaluate_series(saved_diagnostics=True)` → `ForwardReturnService`。逐项复核：

| 2026-11-20 缺口 | 现状 | 证据 |
| --- | --- | --- |
| 样本身份自报进入权威口径 | **已修**。样本身份由服务端按已绑定发布生成（资产类别、范围键、来源、样本哈希、信息截止、各分母）；比较口径用 `scopeKey + sampleHash`，无样本证据的旧运行被排除出比较。请求里的 dataset/universe 仍是注解，会进 run_id 预像但不进可比轴。 | `forward_return_service.py` L212-278；`sample.py` L9-56；`create_factor_evaluation_run.py` L131-149；`factor-run-comparability.ts` L31-42、L66-69 |
| 0/100 bps 不标扣费；5 日重叠标签复利成净值 | **已修**。保存路径走 `gross_only`：逐日 H 日毛前向收益与分位差，净值列置空；页面标「H 交易日分位毛前向收益与分位差」；成本字段标注不参与毛收益。 | `_orchestrator.py` L167-179；`series.py` L92-123；`factor-series-charts.tsx` L133、L138；`models/research.py` L671-673 |
| ±∞ 计入覆盖；缺候选分母 | **已修（输出级）**。评价只取有限值，样本披露候选、有效、已标注、空值、非有限、未对齐、合格成员、缺行、未成熟九类并有交叉一致性校验；分位样本数与已标注数对账。 | `forward_return_service.py` L72-74、L241-277；`run_records.py` L247-294 |
| 评估期末冒充知识截止 | **已修**。截止取自发布输入并随样本保存，页面未知时显示「未知」。 | `forward_return_service.py` L266；`factor-run-comparability.ts` L41 |

旧复利、换手、多空年化代码仍留在库内（`series.py` L126-175），只是保存诊断路径不再调用，见 2.5。

**标签时点对齐达到机构级**：每个截面整体移到首个可用决策收盘，迟到的旧截面不能替换新截面（`forward_return_service.py` L84-187）；标签端点按已发布日历数会话，未成熟无标签（L200-210）；成员按决策时点半开区间取（`published_membership.py` L149-176）；计算前后与持久化前重复核撤销。生产环境非保存路径默认拒绝（L294-298）。这一层没有发现前视。

### 2.4 本轮新证：标签与复权的默认口径错误（G1–G3）

以下三项由端到端探针在隔离临时规范发布上复现（真实编译器、输入装配、物化编排、评价门面），未触正式根。

**G1 标签默认不复权。** `adj` 在 `EvaluationOptions`（`evaluation.py` L60）、创建请求（`create_factor_evaluation_run.py` L49）、HTTP 模型（`models/research.py` L661）、Web 客户端缺省（`factor-evaluation-runs.ts` L210）四处默认 `"none"`；Web 表单没有复权字段（`factor-evaluation-workbench.tsx` L87-108）。探针：证券在 D+1 日 2:1 拆分，标签 `close[D+1]/close[D] − 1` 默认为 −50.0%，`hfq` 为 0.0%。A 股除权日落在 H 日窗内的样本都会带上这个虚假跳空；运行身份里记着 `none`，但用户无从改选。复权路径本身是存在且有测试的（`forward_return_service.py` L329-341、单测 L182-190），问题只在默认值与入口。

**G2 因子侧与标签侧、物化路径与策略路径的复权口径不一致。** `build_factor_derived_spec` 不设 `execution_policy`，内核默认 `adj_type = "none"`（`ditto_kernel/strategy.py` L41-46），所以唯一治理因子 `momentum_1m = ts_pct_change(market.close, 20)` 的派生物化用原价。策略装配路径明写「以 hfq 读取，因为治理的股票价格因子需要复权价」（`assemble_facts.py` L33-34、L739-741）。探针经真实物化路径：拆分日因子值 `none` 为 −0.5000，`hfq` 为 +0.0000。同一因子 ID、同一表达式、同一规范版本，两条路径对除权证券给出不同值。这违反「同一规则一个权威实现」，也使 F1 对拍必然失败。正式根目前零产物，故为潜在缺陷而非已落地错误。

注意这不是「全部改 hfq」：`value_pe@3` 按裁定要用与披露 EPS 同股本口径的可见原价（local-081 B6）。正确形态是复权口径成为每个因子的声明属性。

**G3 任一不可定价端点使整个评价拒绝，覆盖诊断却报全部已标注。** `compute` 对任一候选的 D 或 D+H 收盘缺失、非有限或非正即抛错（`forward_return_service.py` L343-360），单测把这固化为契约（`test_forward_return_service_unit.py` L142-148）。探针：三个候选中一只证券在 D 日停牌无行，`evaluate_series` 整体返回 `EVALUATION_INPUT_REFUSED`，而同一次调用的样本披露为 `candidate_count = valid_value_count = labeled_count = 3`——因为「已标注」只看日历上是否有成熟终点，不看能否定价（L241-245）。

真实数据的停牌日绝大多数没有日线行（`docs/data/price-identity-verification.md` L46、L63-66）。据此推断：任何含停牌起始或退市的真实全市场窗口，保存评价都会被整体拒绝。这是推断，本轮没有在真实数据上执行（需要向状态根写物化产物）。它与「不静默缩宇宙」的底线不冲突（拒绝而非丢弃），但结果是评价在全市场规模上不可用，且诊断不说明原因。

**根因是两套标签实现。** 同一包内的 ML 研究标签 `research_labels.py` 已经是正确形态：决策收盘 → 次日开盘入场 → 持有 5 会话 → 终点收盘；标签值为复权因子缩放的总回报；每个样本带 `mature / unfillable_entry / unfillable_exit / path_incomplete` 状态，被排除样本保留区间与状态（L1-14、L38-52、L294-319）；会话按日历序数而非行数。因子评价没有复用它。G1 与 G3 的修复方向因此是合并到一个权威标签实现，而不是各打补丁。

### 2.5 旧全量报告路径仍在可达面（G5）

`FactorEvaluator.evaluate`（`_orchestrator.py` L210-262）产出完整 `FactorEvaluationReport`，local-070 的四项修正没有触及它。本轮探针逐项确认其统计错误：

- **重叠标签复利**：`ls_nav_series` 对相邻 5 日各 10% 的标签输出 1.1 → 1.61051（`series.py` L151-175）。
- **H 日收益按日年化**：每日 4% 的 5 日价差报年化 +976%（`mean × 244`，未除 H，`portfolio.py` L163-164）。
- **换手估算不是换手**：`estimate_avg_turnover` 算的是「各分位平均收益的日间绝对变化」。因子归属完全不变、收益有噪声时得 0.0069；所有证券每天都换分位、收益恒定时得 0.0（`_helpers.py` L124-146）。Alphalens 的 `quantile_turnover` 是「本期新进入该分位的证券占比」（`performance.py` L568-598）。
- **单位混用**：`net_return_after_cost` 的输入是 `annual_return / 100`（`_orchestrator.py` L418-419），成本项小三个数量级（探针 3.36e-05）。
- **Grinold-Kahn IR 公式用错参数**：Ritter 修正中的 T 取 244 而非再平衡频率（`tail_risk.py` L116；对照 `portfolio.py` L236-238），「宽度」取 `n_dates × (N−1)/N` 而非独立赌注数（`_orchestrator.py` L356）。

仓库自己的留档是实证：2026-10-04 的 `momentum_1m` 真实全市场报告（56 日、309,011 观测）给出 Q1 年化 214.49%、Q5 −590.96%、多空年化 −805.45%、Sharpe −12.46、GK IR −10.99、成本后净收益 −8.06%、IC 衰减各阶全为 nan（`docs/evidence/factor-materialization-slice1-20261004/factor-ic-momentum-1m.md` L38-47、L59-98）。

该路径有两个调用方：`ditto ops factor-ic`（非生产环境 CLI，无复权选项，`cli/commands/ops.py` L861-906）与 Agent 工具 `research_factor_evidence`（`queries/research_evidence.py` L233-296 → `packages/agent/src/ditto_agent/tools/research.py` L70-85）。后者用默认 `adj = none`、`cost_bps = 0`、持有 5 日，并要求调用方提供 `dataset_id` 与 `universe` 后原样回显校验——2026-11-20 的「样本身份自报」在这条路径上原样存在，结果被封为内容寻址证据。Agent 数据面在本地图 Out of scope，但统计内核属于本维，照录。

另有一项属于保存诊断路径：**IC 的 t 值与 p 值按独立同分布计算**（`ic_computation.py` L183-186），随记录保存并在页面表格中与「持有期可能重叠，展示描述性统计」并列展示（`factor-evaluation-workbench.tsx` L669-693）。模拟：n = 56、lag-1 自相关 0.68 的 IC 序列（即上述留档的 0.6826），朴素 |t| 均值 2.39，Newey-West（lag 4）为 1.54；真均值 0.02、标准差 0.20 时朴素 p < 0.05 的比例达 51%。留档中 t = −5.34、p = 0.0000 的显著性被高估约 1.5 倍。

## 三、对抗面：统计陷阱逐项核门

| 陷阱 | 门 | 现状 |
| --- | --- | --- |
| 前视标签 | **有，强** | 截面整体移到首个可用决策收盘；端点按日历且 `exit_time ≤ 信息截止`；成员按决策时点；发布绑定并多次复核撤销；无会引入前视的离群值过滤（Alphalens 的 `filter_zscore` 自带前视警告，Ditto 无此功能）。`forward_return_service.py` L84-210；单测 L123-140、L164-181、L234-279 |
| 幸存者宇宙 | **有** | 成员时间线的进入与退出各自要求观察证据，未证即拒绝；名册含退市证券，每决策收盘半开区间取成员。`published_membership.py` L37-104、L149-176；单测 L322-336、L367-403。残余问题是不退市只停牌的端点被整体拒绝而非披露（G3） |
| 复权口径混用 | **无门，且默认错误** | 因子物化默认原价、策略路径 hfq（G2）；标签默认原价且 Web 不可改（G1）；运行比较轴包含 `adj`，只保证同口径可比，不保证口径正确 |
| 多重比较不校正 | **因子评价线无门** | 运行比较有五轴口径核对，但无试验计数、无校正。试验台账、Deflated Sharpe、CSCV PBO 只存在于实验线（`packages/analysis/.../trial_adjustments.py` L1、L29-30；`evidence_collector.py` L291-292），不覆盖 Rank IC / ICIR 的因子挑选 |
| 重叠标签误当独立样本 | **部分** | 保存路径不复利并有提示：有。t/p 按独立计算：无。ML 线按真实标签区间做 purge/embargo 且 embargo 不得小于标签窗（`model_candidates.py` L265-289）：有。旧路径复利：无 |
| ±∞ 处理 | **输出级有，表达式内无** | DQ 对 NaN 拒绝、只计有限值；评价过滤非有限并披露；`price_yield` 对非有限置空（`_scalar_operators.py` L31-37）。但 `cs_rank` 把 NaN 排为 1.0、±∞ 排为有限秩（2.1）；部分 ±∞ 可通过 DQ 进入产物（探针 100 行含 2 行 ±∞：`failed_checks = ()`，可计算 98/100） |
| 多日标签复利声明 | **保存路径有，旧路径无** | 见 2.3 与 2.5 |
| 最小截面宽度 | **无** | 两只证券的截面 Spearman 得 ±1.0（探针）；样本模型只要求 `instrument_count ≥ 1`，IC 帧不存逐日宽度 |
| 分位语义 | **有，需披露** | 逐日等频 `qcut`；并列多时各组不等频（探针 10 只中 7 只并列：Q1 7 只、Q2 与 Q3 空、Q4 1 只、Q5 2 只），与 Alphalens 的 `pd.qcut` 同性质。保存记录存逐日逐组样本数并与已标注数对账，属可接受 |

## 四、差距清单

| # | 差距 | 严重度 × 修复成本 | 建议处置 |
| --- | --- | --- | --- |
| G1 | 评价标签默认不复权，Web 无入口改选；跨除权日的标签带虚假跳空（探针 −50.0%）。 | **高 × 低** | 标签默认改为复权因子缩放的总回报（与 ML 标签同式）；运行身份已含 `adj`，页面补口径说明；API 保留 `none` 供声明的同股本口径用途。验收：含除权日的固定样本，IC 与分位收益对拍手算 |
| G2 | 唯一治理因子 `momentum_1m` 物化用原价，策略路径用 hfq；除权证券两路径值不同。 | **高（潜在）× 低** | 复权口径成为因子声明属性（价格比值类 hfq，`value_pe` 保持原价）；加拆分金标测试；列为 F1「同版按需逐证券对拍」的前置 |
| G3 | 任一不可定价端点即整体拒绝评价；`labeled_count` 把不可定价样本报为已标注；真实全市场窗口推断不可用。 | **高（可用性）× 低-中** | 标签实现统一到 `research_labels` 语义：逐样本状态、丢弃并披露、设丢失上限门；覆盖分母增加「不可定价」类别并与 `labeled_count` 对账；先用含停牌与退市的真实窗口验证 |
| G4 | IC 的 t 值/p 值忽略重叠，显著性约高估 1.5 倍（lag-1 自相关 0.68）。 | **中 × 低** | Newey-West（lag = H−1）或非重叠子样本；显示有效样本量；p 值仅在 H = 1 或校正后展示 |
| G5 | 旧全量报告路径保留四项已裁缺口并另有年化、换手、单位、GK IR 错误；经 CLI 与 Agent 工具可达。 | **高（限可达面）× 低-中** | `get_factor_evidence` 与 `ops factor-ic` 改读保存诊断序列；删除或重写换手、多空年化、净值、GK IR；撤下按 p 值与成本后净收益调权的指引 |
| G6 | `cs_rank`/`group_rank` 并列按行序、NaN 排最高、±∞ 排为有限秩。 | **中 × 低-中** | 排名前把非有限输入置空；并列改平均秩；`cs_rank` 2.0.0 升版触发重物化；参考实现改为独立手算 |
| G7 | Rank IC 无最小截面宽度门与逐日宽度披露。 | **中低 × 低** | IC 帧加逐日 `n`；低于阈值置空并披露；样本模型加最小宽度 |
| G8 | 因子评价线无多重比较处置。 | **中 × 低-中** | 复用试验台账：按因子展示已保存运行数；可选对 ICIR 做试验数缩压；样本外切分随实际研究问题启用 |
| G9 | 部分 ±∞ 值可通过最小 DQ 进入产物。 | **低-中 × 低** | 增加 `value_has_no_inf`，或在求值边界统一把非有限置空；其他读侧的非有限处理交 local-087 核对 |
| G10 | ts 窗口按观测行计数；滚动算子不含当日；嵌套 lookback 取 max。 | **低 × 低-中** | 维持为声明语义并写入算子参考；启用增量或检查点裁剪前必须修正 lookback 求和 |
| G11 | 文档漂移：`packages/features/AGENTS.md` 两个链接指向不存在的路径；IC 诊断手册调参表引导用 p 值与成本后净收益调权；`assemble_facts.py` 模块文档仍称拒绝 CS(TS)（守卫已于 11-18 删除）。 | **低 × 低** | 修正链接与指引 |
| G12 | 正式根派生物化链零产物，全部证据来自隔离根。 | **证据边界（受裁定覆盖，非缺陷）** | 随 F1 启用取首个正式样本；在此之前评价结论不得外推到真实全市场 |

处置顺序建议：G1 + G2（同一处口径修复）→ G3 → G5 → G4 → G6、G7 → G8、G9 → G10、G11。G1–G3 完成前，建议在裁决票中写明「因子评价不作为选因子依据」。

## 五、候选可接受缺陷

| # | 缺陷 | 触发条件 | 复核时点 |
| --- | --- | --- | --- |
| A1 | 生产定时物化未配置（回执如实报 `not_configured`，0/0） | E5 次日建议或任何读取 `factor_outputs` 的消费者启用；出现需要派生上游的第二个因子 | F1 启用时；前置 G2 修复 |
| A2 | 决策日取因子可用后的首个合格收盘。真实数据的日线知识日为 T+1，信号相对数据日晚一至两日 | 评价短周期反转类因子，或需要同日收盘入场的口径时 | 首个非价格比值类因子登记时 |
| A3 | ts 窗口按观测行计数、滚动算子不含当日 | 登记对长期停牌敏感或需含当日的时序因子时 | 第二个时序治理因子登记时 |
| A4 | 分位在并列多时不等频 | 登记离散取值或大量零值的因子时 | 同上；样本数已逐组披露 |
| A5 | 嵌套 lookback 未求和 | 启用按回溯裁剪的增量或检查点物化（ADR-006）时 | 该设计开工前 |
| A6 | 部分 ±∞ 值进入产物 | 研究数据集拼接等非评价读侧开始读派生产物时 | 与 G9 一并 |
| A7 | 治理可物化集合仅 `momentum_1m` | 用户实际需要第二个自动规格时 | F1 之后 |
| A8 | `ops factor-ic` 旧报告仅存于非生产环境 | Agent 数据面恢复，或有人依该报告调权之前 | G5 修复或 Agent 面恢复，取先者 |

A1 的裁定本轮复核后建议维持，其余为新增候选，由裁决票取舍。

## 六、业界锚引用（有界联网，仅方法论锚）

| 锚 | 主源核验要点 | 与 Ditto 的对照 |
| --- | --- | --- |
| Alphalens `compute_forward_returns` | `prices.pct_change(period)` 再 `shift(-period)`，即 D 收盘到 D+period 收盘；`filter_zscore` 文档明示「该离群值过滤会引入前视偏差」（`utils.py` L216-298） | Ditto 标签同为收盘到收盘，但起点取因子可用的首个决策收盘，更保守；无离群值过滤，故无此类前视 |
| Alphalens 样本损失披露 | 打印「Dropped x% entries … in forward returns computation and … in binning phase」，总损失超过 `max_loss`（默认 0.35）才抛错（`utils.py` L628-664） | Ditto 任一端点缺价即整体拒绝且不披露原因（G3）；可取的形态是丢弃、披露、设上限 |
| Alphalens `quantize_factor` 与 `quantile_turnover` | 逐期 `pd.qcut` 等频分桶（`utils.py` L85-142）；换手定义为本期新进入该分位的证券占比（`performance.py` L568-598） | 分桶语义一致（A4）；Ditto 旧路径的换手估算与之不符（G5） |
| Alphalens `cumulative_returns` | 文档限定输入为「日度因子收益（即 1D 收益）」（`performance.py` L333-352） | 不用多期重叠收益累乘；Ditto 保存路径已对齐，旧路径未对齐 |
| qlib `calc_ic` | 逐日 Pearson 与 Spearman 相关，分别得 IC 与 Rank IC（`qlib/contrib/eva/alpha.py` L160-183） | 与 Ditto `rank_ic` 同义；本轮验证 Polars Spearman 等于平均秩上的 Pearson |
| qlib `risk_analysis` | 显式区分 `sum` 与 `product` 两种累积模式，年化与回撤算法随收益是否单期而变（`qlib/contrib/evaluate.py` L26-80） | Ditto 旧路径把多期收益按单期处理（G5） |
| qlib 算子窗口 | `Ref`、`Mean` 为标准滚动，含当日（`qlib/data/ops.py` L781-841） | Ditto 滚动算子不含当日（A3），属声明的保守语义，需在算子参考中写明 |
| qlib 基准配置 | 显式声明拟合窗与验证、测试切片（`examples/benchmarks/LightGBM/workflow_config_lightgbm_Alpha158.yaml` L9-10、L55-56） | Ditto 因子评价线无切分声明与试验计数（G8）；实验线有试验台账 |

来源：

- https://github.com/quantopian/alphalens/blob/master/alphalens/utils.py
- https://github.com/quantopian/alphalens/blob/master/alphalens/performance.py
- https://github.com/microsoft/qlib/blob/main/qlib/contrib/eva/alpha.py
- https://github.com/microsoft/qlib/blob/main/qlib/contrib/evaluate.py
- https://github.com/microsoft/qlib/blob/main/qlib/data/ops.py
- https://github.com/microsoft/qlib/blob/main/examples/benchmarks/LightGBM/workflow_config_lightgbm_Alpha158.yaml

## 七、验证探针与证据边界

| 探针 | 结果 |
| --- | --- |
| 治理规格复权策略 | `build_factor_derived_spec("momentum_1m").execution_policy.adj_type == "none"`；治理集合 `("momentum_1m",)` |
| `cs_rank` 并列与行序 | 并列 4 值依行序得 0.167 / 0.333 / 0.5 / 0.667；升降序结果不同 |
| `cs_rank` 非有限输入 | NaN → 1.0，+inf → 0.8，−inf → 0.2 |
| ts 窗口语义 | `ts_mean(close, 3)` 不含当日；`ts_delta`、`ts_pct_change` 含当日；缺行时跨缺口 |
| Spearman 并列 | Polars 1.43.2 结果等于平均秩上的 Pearson；2 只证券得 1.0 |
| qcut 并列 | 7/10 并列时分位规模 7、0、0、1、2；连续 5,581 只时 1117、1116×4 |
| 换手估算 | 归属不变 + 噪声收益 0.0069；归属全换 + 恒定收益 0.0 |
| 多空年化与单位 | 4% 的 5 日价差报 +976%；成本项 3.36e-05 |
| 重叠标签 t 值模拟 | 400 次、n = 56：ρ = 0 时朴素 1.01 对 NW 1.10；ρ = 0.68 时朴素 2.39 对 NW 1.54，朴素 p < 0.05 占 51% |
| 端到端（隔离临时规范发布） | 物化 `none` −0.5000 对 `hfq` 0.0000；标签同；一候选停牌 → `EVALUATION_INPUT_REFUSED` 且样本报 `labeled_count = 3` |
| 最小 DQ | 100 行含 2 行 ±∞：通过，可计算 98/100 |
| 正式根只读 | 六表 0 行；11-19、11-20 回执 `not_configured` 0/0 |
| 定向回归 | 评价、表达式、前向收益、DQ 共 762 项通过（9.29 秒） |

边界：

- 未在真实数据上执行全市场保存评价，因为那需要向正式状态根写入物化产物。G3 关于真实窗口的结论是由代码行为与停牌缺行的既有审计推断，不是实测。
- 未核对非评价读侧（研究数据集拼接、派生直读）对非有限值的处理，属 local-087 范围。
- 未重跑全库测试；`task pit` 沿用 local-081 台账的 1,028 项通过记录。
- Agent 数据面与 CLI 的实际使用频率未取证。

## 八、证据引用

**票面与留证**

- local-088（本票）、local-082（对标锚与「统计方法学计入数据侧」，L18-24）
- local-070 `#2026-11-20-resolution`：四项口径边界（`docs/evidence/734-local-handoff/local-tickets/local-070.md` L23-34）
- local-071：因子评价交付与隔离真实样本（`local-071.md` L86-100）、实现决定（L49-55）
- local-081：A1–A5、B6、F1、F4、E5 验收条件（`local-081.md` L90-94、L100、L115-121）；台账 `local-081-validation.md` L9-12、L85
- local-050：expr-v3 与嵌套窗口修复（`local-050.md` L473-478）、按需 6.20 秒（L705-708）
- local-066 `Decisions so far` L26-27；`docs/evidence/734-local-handoff/README.md` L91（#749 + #750）
- 提交 `f4346c654`（#268-270，ML 标签与 purge/embargo）、`b62cd4adc` 与 `982a052c1`（#749/#750）
- 2026-11-20 留证：`docs/research/2026-11-20-ditto-factor-consumption-maturity.md` L17-39；`2026-11-20-ditto-data-post-iteration-reassessment.md` L24-34
- 真实 IC 报告留档：`docs/evidence/factor-materialization-slice1-20261004/factor-ic-momentum-1m.md` L8-10、L32、L38-49、L59-98
- 停牌缺行：`docs/data/price-identity-verification.md` L46、L63-66

**代码**

- 表达式：`packages/features/src/ditto_features/expression/compiler.py` L45-50、L84-123、L197-231；`codegen/_cs_operators.py` L48-55；`codegen/_builders.py` L44-124、L185-207；`codegen/_ts_operators.py` L50-69；`codegen/_visitor.py` L212-220；`codegen/_scalar_operators.py` L31-37；`analyzer.py` L169-178；`contracts.py` L88-130
- 物化：`packages/application/src/ditto_application/processes/materialization/runtime_input_provider.py` L98-188、L226-286；`orchestrator.py` L366-442、L613-650、L723-744、L873-913、L956-978、L1283-1328；`minimal_dq.py` L62-104；`manifest_builder.py` L46-75；`types.py` L307-330；`published_history.py` L143-167；`published_membership.py` L37-176
- 治理与策略路径：`packages/features/src/ditto_features/services/spec_registration.py` L40、L55-65、L137-147；`packages/kernel/src/ditto_kernel/strategy.py` L41-46；`packages/features/src/ditto_features/factors/alpha.py` L10-15；`packages/application/src/ditto_application/processes/selection/assemble_facts.py` L33-43、L731-745、L789、L821-865；`packages/application/src/ditto_application/processes/execution/_factor_bundle.py` L284-286
- 调度：`apps/backend/src/ditto_apps/jobs/close_session.py` L846-884；`packages/features/src/ditto_features/storage/sqlite/derived/reader.py` L287-298
- 评价：`packages/application/src/ditto_application/queries/forward_return_service.py` L72-74、L84-210、L212-278、L280-369；`queries/evaluation.py` L34-66、L160-243；`processes/research/create_factor_evaluation_run.py` L37-55、L92-149；`packages/features/src/ditto_features/evaluation/evaluator/_orchestrator.py` L118-208、L303-376、L394-427；`metrics/ic_computation.py` L34-77、L131-196；`metrics/portfolio.py` L28-82、L90-199、L206-245、L309-328；`metrics/tail_risk.py` L79-126；`evaluator/_helpers.py` L124-146；`series.py` L92-175；`run_records.py` L37-58、L247-294；`sample.py` L9-56；`research_labels.py` L1-14、L38-52、L294-319
- 旧路径调用方：`packages/application/src/ditto_application/queries/research_evidence.py` L233-296；`packages/agent/src/ditto_agent/tools/research.py` L70-85；`apps/backend/src/ditto_apps/cli/commands/ops.py` L861-906；`packages/features/docs/factor-ic-diagnosis.md` L73-84
- 多重比较门：`packages/analysis/src/ditto_analysis/experiments/trial_adjustments.py` L1、L29-30；`packages/application/src/ditto_application/processes/experiments/evidence_collector.py` L291-292；`model_candidates.py` L265-289
- Web 与 HTTP：`apps/backend/src/ditto_apps/models/research.py` L653-673；`apps/web/src/features/research/api/factor-evaluation-runs.ts` L84-85、L209-210；`apps/web/src/features/research/components/factor-evaluation-workbench.tsx` L87-108、L669-693；`apps/web/src/features/research/lib/factor-run-comparability.ts` L31-42；`apps/web/src/features/research/components/factor-series-charts.tsx` L133、L138
- 测试：`packages/features/tests/unit/test_operator_golden_data.py` L1-14；`packages/features/tests/unit/test_expression_cross_section_crosscheck_unit.py` L129-140；`packages/application/tests/unit/query/test_forward_return_service_unit.py` L142-148、L182-190；`packages/application/tests/unit/query/test_evaluation_facade_unit.py` L89-113
- 文档：`packages/features/AGENTS.md`（链接）；`apps/web/PRODUCT.md` L44-58
