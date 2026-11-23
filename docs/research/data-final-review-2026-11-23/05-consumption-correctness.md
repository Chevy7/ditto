# 终审研究⑤ · 消费正确性：回测、评价、导出与 Paper 输入的读侧语义

- 票：[local-087](../../../evidence/734-local-handoff/local-tickets/local-087.md) · 父图：[local-082](../../../evidence/734-local-handoff/local-tickets/local-082.md)
- 锚：机构级方法论 × 个人级资源（local-082 Notes，2026-11-23 用户裁决）
- 评估人：zcode-agent · 日期：2026-11-23
- 性质：全新独立重评。不沿用 2026-11-20 两份评估（[maturity-assessment](../2026-11-20-ditto-data-maturity-assessment.md) / [post-iteration-reassessment](../2026-11-20-ditto-data-post-iteration-reassessment.md)）的评分结论；其票面留证与 local-035/074/079/081 修复链记录仅作证据输入。基线为本地 main `3835e0495`（2026-11-23 00:40 本地工作站切换版本，local-081-validation L149-160）。
- 探针与联网：只读验证探针 3 组共 29 项测试通过（详见 §二-4）；有界联网取证 3 次查询（LEAN 归一化语义 ×2、Zipline bundle ×1）。未写任何生产数据。

## 一、子面评分表

| 子面 | 三级判定 | 一句话论据 |
| --- | --- | --- |
| 1 · 回测读数（三 cutoff / 账本 CAS / sizing 双基准，#304 链） | **达到** | `visible_daily_facts` 以 knowledge_date、收盘+15:00、published/available 三锚取 max 做 cutoff 且强制 source_snapshot_id 非空（published_history.py L143-167）；账本 `append_if_revision` 在 `BEGIN IMMEDIATE` 内对全事件流哈希做 CAS 并拒追账（account_journal.py L198-239）；sizing 保留 D 日目标 + D+1 现金/规则、持仓偏离 fail closed（etf_paper_execution.py L236-241）。 |
| 2 · 研究数据集构建与导出（analysis 边界、来源绑定、union 精确匹配） | **达到** | 导出要求精确已保存快照、逐输入版本在导出前后与写侧回调三重验证、逐输入来源快照集合与汇总身份做集合级精确匹配（`bound_sources != set(...)` 即拒），未知来源 fail closed（research_dataset_export.py L45-140），与 agent-context-pack「Research Dataset Boundary」逐条对得上。 |
| 3 · Paper/Manual 输入（reference_price_field、同版跨除息估值） | **基本达到** | `reference_price_field` 契约层限 open/close、成交绑定快照与 lineage 哈希、涨跌停带内钳制与全额费用拒绝不足现金（paper/contracts.py L51-62、reality.py L153-230）；Manual 已付现金保留与停牌估值锚有集成测试——但同版跨除息「模型/Paper/Manual 三方逐日对账」专项旅程仍挂起（E6/E7 按用途）。 |
| 4 · 策略资格入口闭合（拒绝缺输入而非静默降级） | **达到** | 覆盖查询与提交共用同一 `qualify_publication`（预检含缺表、预热、日历、成员、基准与 `verify_published_readability` 真读预检，service_factory.py L733-927），不合格提交抛 `BACKTEST_INPUT_REFUSED`（commands/backtest.py L286-316）；本轮 12 缺陷类探针全部按预期拒绝。 |
| 5 · DuckDB/Polars 双读核对有效性 | **达到（个人级定位）** | `check_duckdb_parquet.py` 先按 manifest 逐对象 sha256 与物理 schema 指纹校验，再把同一批固定文件列表交给 DuckDB CLI（threads=2、256MB 限内存）独立对读全表计数与分区边界行精确值；已在多份发布上实测（14 表 / 162 分区 / 6,725 万行级），且经 #396 裁决不作为生产第三轨、仅作独立证据核验——定位正确。 |
| **总评** | **达到（顶尖个人量化平台标准）** | 2026-11-20 复评列出的四条消费侧放行底线（末日查询假可用、撤销拖垮列表、界面缺输入静默、CSV 来源重复）当前代码全部闭合且有探针实证；残余项是按用途挂起的旅程签收（E1/E3/E6/E7/F1）与覆盖查询冷读性能，均非读侧语义破口，按 local-082「临时评分 + 显式挂起」处理。 |

## 二、论证

### 2.1 回测读数：三 cutoff、CAS 与 sizing 双基准（#304 链终点）

**三 cutoff 传播**。`published_history.visible_daily_facts`（L143-167）对每行日频事实要求 `knowledge_date` 与 `source_snapshot_id` 两列存在且非空，否则 `ValueError`（fail closed）；可见性取三个锚的最大值——knowledge_date（转上海时区再转 UTC）、trade_date+15:00（收盘可知下限）、以及带时区强制的 published_at/available_at——必须 ≤ cutoff。这正是「knowledge date、publication cutoff、source snapshot 必须传播」不变量在消费读侧的单一实现，物化与回测共用（agent-context-pack Research Dataset Boundary；local-050 L505-517 的 DuckDB 复核亦证实 UTC 微秒可知时刻两读者一致）。

财务读侧 `_visible_financial_rows`（frozen_history.py L263-279）按 knowledge_date ≤ asof、report_date ≤ asof、effective_from/to 生效窗过滤后取每券最新修订；`_qualified_financial_members`（L282-357）对 ROE 双表做同报告期 1:1 join（`validate="1:1"`）并对 E/P 类分母做非零资格，逐表输出「可见数/成员数 + 版本知识日界」的覆盖理由——600753 晚修订类问题在此口径下按值分期可见。

**账本 CAS（#304 根因修复的存续）**。`SqliteAccountEventJournal.append_if_revision`（L198-239）把「全事件流哈希比对 + 拒绝追账日期 + 插入」放在同一 `BEGIN IMMEDIATE` 事务。#304 审计暴露的「余额按 cutoff-visible 事件算、guard 却哈希 full_stream，隐藏 debit 可带旧余额过门」缺陷，现在的实现是比对 `_LIST_EVENT_HASHES` 全流哈希（与投影重放同一口径），并发 append 必然使本方失效而非竞态通过；追账日期冲突独立抛 `AccountLedgerChronologyConflict`。Paper 成交入账（operate_paper_session.py L613-648）逐笔携带 `assumption_hash` 与 `market_lineage_hash` 进事件 note，成交身份可回溯到报价快照。

**sizing 双基准**。`EtfPaperExecution` 的最终形态（etf_paper_execution.py）：D 日冻结目标（signal package，含 dataset_snapshot_ids 与 signal_ledger_hash 绑定，L232-235），cutoff 顺序强制 `signal_cutoff ≤ reference_cutoff ≤ execution_cutoff` 且执行必须晚于信号（L152-198）；执行日持仓与信号基准偏离直接 `AppConflictError("ETF execution holdings diverged from the signal basis")` fail closed（L236-241）；买入数量用执行日收盘 + slippage + 全额费用向下取整手数封顶（`_affordable_buy_quantity`，L331-362，注释明确「用冻结信号价封顶会让涨价标的整单失败」）。这正是 #304 审计记录的最终裁决「保留 D-day target/NAV，使用 D+1 cash/规则，holding 偏离 fail closed」的落地。人工 sizing（manual_sizing_context.py L243-371）同样绑定发布版本、拒绝「决策截止时发布仍是未来」（L252-254）、强制 T+1 下一交易时段、knowledge_date ≤ 决策截止过滤。

**读数正确性的实测背书**。local-081 D1 四固定范围（A 股价量短/长窗、财务、ETF）普通入口与直接 Parquet 的经济摘要、读取计划、逻辑对象用量逐项对拍一致（local-081-validation L20-49）；3,122 日 / 32,242 笔模拟成交的全窗回放可按原身份重开（local-050 L656；2026-09-26 审计的 replay validation `fill_match/account_state_match` 断言仍在 queries/backtest.py L80-94 的 `ReplayEvidenceSummary` 契约中）。旧频率错配的 38 条历史运行不静默重放，由审计确认的 `_LEGACY_FREQUENCY_MISMATCHES` 台账逐条标注（queries/backtest.py L118-163，证据 local-077-evidence）。

### 2.2 研究数据集构建与导出

`ResearchDatasetQuery` 只读目录身份、不能构建或导出；构建走 `ResearchDatasetBuildProcess` → analysis `ResearchArtifactService` 不可变发布 → `ResearchCatalogService` 提交完成快照；同内容重试复用发布身份（含创建时间），目录提交失败可对原文件重试、冲突不可变文件拒绝（agent-context-pack L33-63，与 analysis/research/catalog_service.py、artifact_service.py 实现对应）。

导出（commands/research_dataset_export.py）的关键防线全部在代码中：① 必须精确已保存快照（`asdict(saved) != expected` 即 `ExperimentIntegrityError`，L51-58）；② `validate_research_input_versions` 在读取前、读取后、以及 `export_dataset` 的 validate 回调三处执行（L59、L68、L74-76）——「后来上游元数据不能追认旧输入」由导出时重验完成；③ 逐输入来源快照绑定完整（每输入非空字符串列表）、universe 输入恰一份，且 `bound_sources`（逐输入来源之并）必须与快照汇总 `source_snapshot_ids` 做**集合级精确匹配**（L119-124，多一个少一个都拒）；④ 每个来源快照实体存在且自洽（`snapshot_id == expected_snapshot_id()`），来源使用约束未知即拒（L125-139，tushare/fuyao/fred 均为 personal_local_research_only，注释明确「删掉审批流程不得静默扩大再分发权利」）；⑤ 导出目标必须位于研究工件根内（L62-66）；⑥ manifest 边车 + 完整数据文件 + checksum 的原子发布、SQLite 导出拒 NaN（SQLite 会静默变 NULL）——见 agent-context-pack L51-63 与 analysis 实现对齐。

### 2.3 Paper/Manual 输入

**成交价语义**。`FillAssumption.reference_price_field` 在契约构造即校验只能是 `"open"` 或 `"close"`（paper/contracts.py L51-62）并进入 `assumption_hash`；成交用 `getattr(snapshot, assumption.reference_price_field)` 取参考价（reality.py L166），经 slippage、tick 取整、涨跌停带钳制（注释引 #679 verdict A：带内收盘证明有对手方，滑点抬价钳到带上沿仍是可成交价），限价单另走 `_limit_order_outcome`；费用为佣金+过户费+印花税全额组件，买入 `金额+费用 > 可用现金` 直接 `insufficient_cash` 拒绝（L189-199）。成交记录携带 `reference_price`、`market_snapshot_hash`、`market_lineage_hash`（L215-224）——Paper 成交可被第三方复算。停牌/零量/涨跌停封板给出 `DEFERRED` 及原因而非编造价格（L118-151）。ETF Paper 现行假设固定 `etf-eod-close-v1` / `close`（etf_paper_execution.py L306-311），语义显式。

**输入资格**。`test_paper_rejects_non_current_or_incomplete_canonical_inputs`（parametrized：非当前版本/身份缺失等）与 `test_forward_paper_reads_same_prepared_execution_and_exact_rules` 本轮实跑通过——Paper 前向读取同一准备好的执行表与精确规则，不合格规范输入整单拒绝。Manual 侧 `test_manual_history_preserves_paid_cash_with_prepared_suspension_marks`（none/cleared/future 三态）与 `test_published_valuation_refuses_ambiguous_or_incomplete_inputs`（future/calendar/missing_identity/same_asset 四缺陷）实跑通过：已付分红现金不被停牌估值重复调整、撤销与歧义输入拒绝（test_published_valuation.py L108-146、L149+）。

**挂起项**。local-042 归整（L8）：「同一版本上的日常、Paper、回测跨除息估值、现金不重复与无锚拒绝仍需一起验收」。接缝各自有测试，但「同版跨除息三方逐日对账」作为一条旅程（local-081 E6/E7，按账户触发）尚未执行；活体车道（live paper/次日计划）停牌段跨除息的估值锚对称性以 local-042 历史触发条件（出现即重开）管理。Frozen 车道的现金调整锚 `cash_adjusted_suspension_marks` 与 `valuation_history` 在 prepare_history.py L521、frozen_history.py L4128 均在位。

### 2.4 策略资格入口闭合（含本轮探针）

**单一权威资格判断**。`BacktestHistoricalCoverageQuery.read` 直接委托 `qualify_publication`（queries/backtest.py L174-187）——与提交路径 `_qualify_new_submission` 调同一 callable（commands/backtest.py L210-216、L286-316），不合格即 `BACKTEST_INPUT_REFUSED`。资格判断本身（service_factory.py L733-927）不是元数据查询而是**真读预检**：绑定发布 → `missing_published_datasets` 报全部缺失表（即使日期也需修正，L855-862）→ 预热与 T+1 有效起点（`_effective_history_dates` 全日历含休市日校验，published_history.py L118-140）→ 成员解析、基准解析、决策日、结算日历 → `validate_published_request` + `verify_published_readability` 实际可读性验证；缺表时同时给 `alternatives`（`iter_usable_publications` 按所需财务表过滤后的合格版本，L764-792）。

**界面消费**。表单（backtest-create-form.tsx L255-312）显示覆盖终点、范围、版本、预热起点、实际调仓频率、限制，`coverage.reason` 以危险色 `role="alert"` 呈现且 `coverageBlocked` 禁用提交；替代版本以可点按钮切换 `dataVersionId`。`checkCoverage` 对所有新提交默认开启（仅丢失回执的重放跳过客户端预检——但服务端提交路径仍强制再资格，客户端门是提示层、服务端门是权威）。「界面显示可用日期却缺必需输入」在当前代码不再成立：缺表时 end_date 仍显示但 `eligible=false`、reason 明示缺哪两张表、提交被双门拒绝。

**本轮只读探针**（2026-11-23，main `3835e0495`）：
- `test_preflight_checks_only_the_run_inputs` 12 缺陷类（limit_up/close/later_calendar_gap/no_t_plus_one/missing_tables/future_financials/visible_financials/unusable_financials/mismatched_financials/overflow_margin_financials/ineligible_financials/gap_financials）**12/12 通过**，全部按预期拒绝并给 reason/missing_datasets/alternatives；
- `test_published_paper_inputs.py` + `test_published_valuation.py` **17/17 通过**；
- 覆盖查询含缺表分支的 `_assert_publication_preflight`（test_canonical_backtest_flow.py L902-933：缺 balance_sheet/income_statement 时 `blocked.missing_datasets` 精确等于该二元组）由上述套件内断言覆盖。

**非静默降级的横向证据**：治理窄池缺固定成员证据整池拒绝 `MEMBERSHIP_EVIDENCE_MISSING`（local-078 review L29）；派生截面不合格时按需/直连/研究拼接/评价同判拒绝或待验（local-080 review P0-A1，local-081 A1/A4 修复并重放反例，validation L9）；两条 ETF 种子策略对 `csi_etf_broad` 无可用发布时覆盖查询显式拒绝而非给假日期（local-074 验证记录 L111）。

### 2.5 DuckDB/Polars 双读核对有效性

定位：#396 已裁决删除「DuckDB Views over Parquet」生产第三轨（无消费者、从未接线，adr/0003 L46-47），DuckDB 保留为**独立证据核对器**：`scripts/evidence/check_duckdb_parquet.py` 对精确绑定的发布逐数据集取 manifest `files[].sha256`，复制对象到独占临时目录、逐对象摘要校验、物理 schema 指纹比对，然后把同一份固定文件列表交给 DuckDB CLI `read_parquet([...], hive_partitioning=false)`（显式关闭 hive 分区推断防目录混版）做全表行数、逐列非空数与分区边界行逐值对读（脚本 L1-60+；实测记录 local-050-baseline README L320-334）。

有效性证据：DuckDB 1.5.4（本机 `--version` 复核同版本）与 Polars 1.43.2 在多份发布上对读——存储基线 4 数据集/61 分区/1,578 万行（12.6 万行逐值）、含财报的全市场发布 14 表/161 分区/6,725 万行（57 万边界行逐值）、受限历史发布 38 分区 1.46 万行全列逐值、两账户样本 11 数据集含停牌公告记录（local-050 L565、L584、L617、L631；local-050-baseline L377-408）。发现的真问题（核验后按原路径重开文件的竞态、`9007199254740993` 精度、UTC 微秒时区语义）均反馈回生产核验器修复（local-050 L505-517）——双读不是摆设，是抓过 bug 的活工具。局限：它是按需 CLI 而非每发布自动门（每发布已由 Polars 侧摘要/页脚行数强校验兜底），个人级取舍合理。

### 2.6 对抗面：2026-11-20 放行底线清单逐条复核

| 2026-11-20 底线项 | 当时证据 | 当前代码/证据 | 结论 |
| --- | --- | --- | --- |
| **界面显示可用日期却缺必需输入**（复评 P0「回测末日查询」：`seed_stock_selection_rotation:1` 缺两财务表仍返回 200+覆盖日） | post-iteration-reassessment L44-48 | 覆盖查询与提交共用 `qualify_publication` 真读预检；缺表 → `missing_datasets` + reason + alternatives；表单 alert + 提交禁用；`BACKTEST_INPUT_REFUSED`（service_factory.py L855-862；backtest-create-form.tsx L283-291；commands/backtest.py L311-315）；本轮 12 缺陷类探针通过 | **已闭合** |
| **错误成交**（复评底线「无缺失填正常」） | 同上 L67-71 | Paper fill 带钳制/费用/不足现金拒绝/lineage 哈希；D1 四范围普通入口 vs 直接 Parquet 成交逐笔对拍一致；E1 报告读回对坏 NAV 明确报错（local-081-validation L16、L20-49） | **已闭合**（旅程签收挂起） |
| **公司行为会计**（错把供应商事件量用于账本） | 同上 L69（512100 折算按 ADR 拒绝、159917 退市补证） | 分红以公告可知时间冻结、裁决变体剔除、退市后除权事件拒绝、`late_cash_claims`/`cash_dividends`/`share_conversions` 入发布 scope（published_history.py L72-103；frozen_history.py L1046-1134）；10,521 个复权精度差异日可由普通回放语义解释（local-050 L565）；ETF 份额 B4 两日市场补偿已核销（local-081-validation L162-175） | **已闭合**（E3 真实 ETF 持仓回放按用途挂起） |
| **丢失旧输入身份**（一份撤销使整页不可用 / 旧结果身份） | 复评 P0：撤销旧版后 `list_recent` 整体抛 `EVALUATION_INPUT_REFUSED`（L50-52） | `list_recent` 逐记录捕获 `EVALUATION_INPUT_REFUSED` 并以 `unavailable_reason` 标注受影响行，合格行照常返回（factor_evaluation_runs.py L223-252）；`unusable_versions` 单快照联合复核撤销；详情/比较/导出/幂等重开仍按原资格拒绝（evaluation.py L362-382） | **已闭合** |
| **CSV 导出不可用**（P1：逐日重复完整来源清单，长窗理论 2.34 GB） | 同上 L54-56 | 逐日行只携带稳定身份（sample_hash/run_id/data_version_id），来源观测以独立 `source_observation` 行经 sample_hash 关联（factor-run-comparison-csv.ts L130-221）；local-074 T8 测试覆盖 3,122 行 × 7,620 条来源引用 | **已闭合** |
| **快照完成截止**（P1：06:00 创建 10:00 完成、截止 08:00 仍入选） | 同上 L58-61 | `observed_snapshot_ids` 要求 created_at ≤ cutoff 且 `completed_snapshots(completed_before=cutoff)`（catalog_freshness.py L522-556）；local-074 T4 有无日期范围均排除的反例 | **已闭合** |
| **自动因子假成功**（P1：目标日空值仍计已产出） | 同上 L60 | `_qualify_close_coverage` 区分空成员/缺阈值/低于声明阈值，回执带 valid_value_count/eligible_count/coverage_reason（orchestrator.py L366-403）；5,500 仅 1 有限值按 80% 门槛阻断有反例（local-079 L183-184） | **已闭合**（首条正式规格 F1 按用途） |
| **市场上下文整页不可用**（P0：旧商品/外汇快照校验失败拖垮上下文） | 同上 L38-42 | local-072 已验收合入 main，正式页面恢复读回（local-072 L34-38：同截止 Chromium 1.8 秒渲染，degraded 按实际输入显示缺项） | **已闭合** |

八条底线无一条仍在当前 main 破线。

## 三、差距清单

| # | 差距 | 严重度 × 修复成本 | 建议处置 |
| --- | --- | --- | --- |
| 1 | **E1 正式 A 股工作台旅程未签收**：本人从首页固定版走图表→按需因子→评价→回测→重开→失败恢复的同候选旅程，依赖 C1（11-23 四段夜链）与 B3 合格自然发布；11-23 夜链今晚 21:55 起跑（local-081-validation L177-187）。 | 中 × 低（等待窗口，代码已备） | 临时评分 + 显式挂起：11-24 晨复核 C1 首个自然样本后随 E1 验收关闭；不重开本维度。 |
| 2 | **同版跨除息三方对账专项未执行**（E6/E7）：模型/Paper/Manual 在同一固定版上的跨除息持仓、现金、份额逐日核对（local-042 L8 明示「仍需一起验收」）。 | 中 × 中（接缝各有测试，缺端到端旅程与真实账户触发） | 按用途挂起：首个真实 Paper/Manual 账户或真实分红持仓出现时执行；在此之前维持 local-042 的重开触发条件。 |
| 3 | **ETF 消费入口无合格发布可选**：`csi_etf_broad` 范围当前无可用规范发布，两条 ETF 种子策略覆盖查询显式拒绝（正确行为），但意味着 ETF 回放消费（E3）整体不可用；#767/768 策略与 512100/159917 事件语义验证只能等 ETF 价格执行发布。 | 中 × 低-中（B4 份额已补偿，缺 ETF 规范发布资格） | 按用途挂起：ETF 发布落地后随 E3 验收；拒绝语义本身已达底线。 |
| 4 | **覆盖查询冷读超时**：11-23 本地切换首轮历史覆盖冷读超过观察命令 10 秒超时，取证放宽到 60 秒才完成（local-081-validation L154-156）——`verify_published_readability` 真读预检的冷缓存代价。 | 低-中 × 低（复用 OS 页缓存后暖读正常；属性能而非正确性） | 并入维度⑧性能票；若日用频繁超预算，再考虑预检结果的短 TTL 缓存（不弱化提交时复核）。 |
| 5 | **正式自动因子规格 0 条**：生产回执 `not_configured`、0/0；共享资格（A1/A4）与目标日门已就绪但无真实消费者。 | 低 × 低（按 F1 启用门） | 按用途挂起；启用时按 F1 验分母/有限值/同版对拍。 |
| 6 | **DuckDB 双读为按需 CLI 非自动门**：每发布仅有 Polars 侧摘要/页脚校验，DuckDB 独立对读需手动执行。 | 低 × 低（#396 裁决的正确取舍；历史已抓出竞态与精度问题） | 维持现状；重大发布（全市场/含财报）时建议例行执行一次并留档。 |

## 四、候选可接受缺陷

| 缺陷 | 触发条件（升级为必修） | 复核时点 |
| --- | --- | --- |
| 1 · E1 旅程签收挂起（差距 1） | ① 11-24 晨四段夜链全部失败或版本交接失败；② 合格自然发布落地后 3 个交易日内未完成本人旅程；③ 旅程中发现任一底线类破口 | 2026-11-24 晨（C1 + Fuyao 首个自然样本）；裁决票 local-092 签署时 |
| 2 · 同版跨除息三方对账未做（差距 2） | ① 真实 Paper/Manual 账户承载实际持仓；② 任一持仓跨除息/跨折算事件发生；③ 复算发现三方现金或份额不一致 | 首个真实账户启用时；每季度巡检一次挂起清单 |
| 3 · ETF 消费入口显式拒绝（差距 3） | ① ETF 规范发布落地后策略仍被拒且无原因；② 用户实际需要 ETF 回测而发布长期缺席 | E3 触发时；B4 后续市场补偿窗口 |
| 4 · 覆盖查询冷读慢（差距 4） | ① 暖读也超 10 秒交互预算；② 日用中频繁阻塞提交 | 维度⑧性能票结论；首次连续日用周 |
| 5 · DuckDB 双读手动执行（差距 6） | 连续两次重大发布未做独立对读，或对读发现本应被 Polars 侧拦截的错值 | 每次重大发布留档时 |

## 五、业界锚引用

- **LEAN 数据归一化**：`DataNormalizationMode`（Raw/Adjusted/SplitAdjusted/TotalReturn/ScaledRaw）按订阅与历史请求统一调整口径，Adjusted 用全量拆分/分红史；缺失数据默认 fill-forward。[LEAN US Equity Requesting Data](https://www.quantconnect.com/docs/v2/writing-algorithms/securities/asset-classes/us-equity/requesting-data)。对照：Ditto 不在引擎层默认 fill-forward，缺行计入分母并区分「整行缺失/缺值/未成熟标签」（local-079 07），执行与估值缺锚直接拒绝——比 LEAN 默认更严格的 fail-closed 取向，符合 A 股停牌/涨跌停现实的显式建模（reality.py L118-151）。
- **LEAN 时间模型**：回测数据按发生顺序流式喂入、point-in-time 防前视。[Understanding Time](https://www.quantconnect.com/docs/v1/key-concepts/understanding-time)、[LEAN 研究指南](https://www.quantconnect.com/docs/v2/writing-algorithms/key-concepts/research-guide)（2026-11-20 评估已引，本轮复核仍有效）。对照：Ditto 的三锚可见性（§2.1）把「可知时间」细化到值级而非仅事件序。
- **Zipline bundle**：摄取与运行分离、bundle 含价格/调整/资产三库、调整在查询时由 adjustment reader 应用、`enroot` 支持增量标记、退市证券保留防幸存者偏差；默认免费 bundle 有幸存者偏差需自备 PIT 数据。[Zipline Reloaded bundles](https://zipline.ml4trading.io/bundles.html)、[QuantRocket 调整讨论](https://support.quantrocket.com/t/are-adjustments-handled-for-zipline-bundles-ingested-from-history-databases/1700)。对照：Ditto 的规范发布 ≈ bundle 的「摄取批次可选定」语义再加源观察档案与撤销门——严于 bundle（bundle 无撤销传播概念）。
- 前序对标（本轮沿用其链接、独立复核其论点）：[Qlib PIT](https://qlib.readthedocs.io/en/stable/advanced/PIT.html)、[AWS Iceberg 量化平台](https://aws.amazon.com/blogs/big-data/build-a-high-performance-quant-research-platform-with-apache-iceberg)（见 2026-11-17 backtest-data-path-research §1-2，档 2 机构中位数对照）。

## 六、证据引用

**票面留证**
- local-087（本票）· local-082（地图，锚与挂起规则 L21-24）
- local-035（摘要/分页/重开：18,268,750 行有界摘要与分页验收 L26-50）
- local-074（T1 资格预检 L58、T4 快照完成截止 L61、T5 撤销隔离 L62、T7 目标日资格 L64、T8 CSV 去重 L65；11-21 实施记录 L90-115）
- local-079（01 池外哨兵 L63、03 报告登记恢复 L66、04 异根读回 L67、07 覆盖分母 L69、08 分页 L70；候选交接 L99-207）
- local-081（A1/A4/B6/C5/E1 逐项验收 L86-121；D1 对拍 L20-49；正式验收与用途门 L74-88；2026-11-23 切换与 B4 补偿 L147-193）
- local-072（商品/外汇旧快照兼容已验收 L34-38）· local-042（同版跨除息验收转 local-050 阶段 2，L8）· local-050（发布与 DuckDB 对读证据 L505-517、L565、L584、L617、L631）
- 2026-11-20 两份评估（对抗清单输入）：[maturity-assessment](../2026-11-20-ditto-data-maturity-assessment.md)（放行底线 L87）· [post-iteration-reassessment](../2026-11-20-ditto-data-post-iteration-reassessment.md)（P0/P1 逐项 L38-61）· [local-078 复评](../2026-11-22-ditto-local-078-post-release-review.md)（L29-35）· [local-080 独立复评](../2026-11-22-ditto-local-080-independent-review.md)（L14-24）

**代码（main `3835e0495`）**
- packages/application/src/ditto_application/published_history.py L143-167（三锚可见性）、L118-140（全日历校验）
- packages/application/src/ditto_application/builders/service_factory.py L733-927（qualify_publication 真读预检与 alternatives）
- packages/application/src/ditto_application/commands/backtest.py L210-216、L286-316（提交同门拒绝）
- packages/application/src/ditto_application/queries/backtest.py L80-94、L118-163（重放证据契约、旧频率台账）、L174-187（覆盖查询）
- packages/application/src/ditto_application/queries/factor_evaluation_runs.py L223-252；queries/evaluation.py L362-382（撤销逐行标注）
- packages/application/src/ditto_application/commands/research_dataset_export.py L45-140（精确快照、union 精确匹配、fail-closed 来源）
- packages/application/src/ditto_application/processes/ingestion/frozen_history.py L263-357（财务 PIT 与同报告期 ROE）、L1046-1134（分红冻结与裁决）
- packages/application/src/ditto_application/processes/execution/manual_sizing_context.py L243-371；etf_paper_execution.py L90-198、L236-241、L331-362
- packages/application/src/ditto_application/processes/execution/operate_paper_session.py L552-597、L613-648
- packages/application/src/ditto_application/catalog_freshness.py L522-556；processes/materialization/orchestrator.py L366-403
- packages/execution/src/ditto_execution/paper/contracts.py L51-62；paper/reality.py L118-230
- packages/execution/src/ditto_execution/storage/sqlite/account_journal.py L198-239（全流 CAS）
- apps/web/src/workflows/backtest-catalog/backtest-create-form.tsx L60-116、L255-312
- apps/web/src/features/research/lib/factor-run-comparison-csv.ts L130-221
- scripts/evidence/check_duckdb_parquet.py（全文 142 行）
- docs/architecture/agent-context-pack.md L33-63（Research Dataset Boundary）

**本轮探针结果（2026-11-23）**
- `uv run --no-sync pytest packages/application/tests/integration/test_canonical_backtest_flow.py -k "preflight_checks_only_the_run_inputs"`：**12 passed**（13.51s）
- `uv run --no-sync pytest packages/application/tests/integration/test_published_paper_inputs.py packages/application/tests/integration/test_published_valuation.py`：**17 passed**（9.37s）
- DuckDB CLI 本机版本复核：v1.5.4（与 local-050-baseline 实测记录同版本）
