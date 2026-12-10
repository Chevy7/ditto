# local-161 · 研究线、历史证券池线和几处查询读取方仍按取得时间定可见性，回测页文案还在区分严格与受限

- 标签：`needs-triage`
- 状态：待分拣，未开工。2026-12-08 实施 local-152（ADR 0020）时由规则 PR 的两轴评审查出（Spec 轴发现状态行那一半，Web 文案与研究线由 ZCode 读代码补上，查询读取方由第三轴正确性评审补上）。下面的位置都读过代码，行为没有实测
- 负责人：未认领
- 父票：无
- 关联：[local-152](local-152.md)（来由，规则 PR）、[local-138](local-138.md)（受影响的研究计划）
- Blocked by：无。指数权重的可见日已定：观察日次日（维护者 12 月 8 日下午答复「其他按你推荐」）
- 创建：2026-12-08 · 更新：2026-12-08
- GitHub 同步：未同步；URL：无

## Problem Statement

ADR 0020 定了「读取规则只有一条：业务时间不晚于信息截止的记录里取最新的一条」。local-152 的规则 PR 把它落到每晚发布的 A 股包和 ETF 包上：财报、复权因子、估值、行业映射、成分区间的进出、选股名册的状态行、财务指标。另外两条读数据的线没有动，仍按本机取得时间判断可见。下面的行号按分支 `fix/local-152-business-time` 的 `c5d6ea4e4`。

**历史证券池线。** `HistoricalUniverseQuery` 与 `PrepareHistoricalUniverse` 把 `stock_basic`、`stock_status` 和指数权重的原始回执投影成带 `available_at`、`publication_at` 的区间，两个时间都取回执的观察时刻。

- `packages/data/src/ditto_data/services/historical_universe.py:86-87`：行的 `publication_at`、`available_at` 等于 `observed_at`。`:149-159`：读取时要求 `available_at` 不晚于信息截止、`publication_at` 不晚于发布截止。
- `packages/application/src/ditto_application/queries/historical_universe.py:323-358`：`_select_observation` 只留 `observed_at` 不晚于截止的回执。
- `packages/application/src/ditto_application/processes/ingestion/prepare_historical_universe.py:140-183, 251-253`：发布时把观察时刻写进列，键里带 `available_at` 和 `publication_at`。
- 消费方：`packages/application/src/ditto_application/processes/research_dataset.py:161-164, 343-349`，研究数据集按它解析每日证券池。

状态行这一半与 local-152 改掉的选股名册是同一条规则（状态类看交易日）。成员那一半来自指数权重，指数权重的知识日现在是本机取到的日子，可见日待维护者定。

**研究线。** `ResearchDataFeed` 读研究数据集自己的冻结帧，帧由 `r3_live_snapshot_frames.py` 拼出：

- 行情帧：`packages/application/src/ditto_application/processes/research_dataset_helpers.py:123-129, 156-171`，`known_at` 取交易日上海零点（`sample_time`），不依赖取得时间。
- 成员帧：`apps/backend/src/ditto_apps/registry/live/r3_live_snapshot_frames.py:80-104`，沪深 300 篮子按「前一交易日前已到的指数权重回执」取，`known_at` 是回执 `available_at` 的日期。同样系在指数权重的裁决上。
- 财务帧：同文件 `:158-289`，直接查研究库的 `income_statement`、`balance_sheet`，`known_at` 取 `max(knowledge_date, effective_from)`。这两个字段怎么来的没有核。
- 读取：`packages/application/src/ditto_application/processes/experiments/research_data_feed.py:414-422, 616-624, 744-748`，都按 `known_at` 不晚于截止过滤。
- 这条线显式声明 `known_at_policy`（`packages/analysis/src/ditto_analysis/research/specs.py:27-31`，只有 `sample_time` 和 `explicit_cutoff` 两个取值），并写进证据身份。

**查询读取方。** 几个按截止时间读的查询仍拿取得时间过滤：

- `packages/application/src/ditto_application/queries/index_weights.py:37-41`：`available_at < before`。系在指数权重的裁决上。
- `packages/application/src/ditto_application/queries/pledge_history.py:43-45`：`available_at < before`。
- `packages/application/src/ditto_application/queries/etf_nav.py:95-99`：`available_at <= cutoff`。
- `packages/application/src/ditto_application/queries/published_etf_listings.py:35`：`available_at <= cutoff`（`etf_basic`，local-152 清点时记的是「不急」）。
- `packages/application/src/ditto_application/queries/market_context_source.py:607-612`：`published_at`、`available_at` 都卡。
- `packages/application/src/ditto_application/canonical_market.py:57-66`：截止早于现行版本的 `source_cutoff` 时，退回取在截止之前发布的一个版本。
- `packages/application/src/ditto_application/queries/historical_universe.py:411-422`：目录车道的名册 `_observed_by`。

`published_valuation.py:253-258` 保留：实时估值拒绝还没收到的价格，是 ADR 0020 第三条留的实时用途，不属于本票。

`ditto-pit-safety` 技能的契约（`references/pit-contract.md` 的「Scope」）列着这份清单，转换一处就同步删一行。

**回测页文案。** 页面仍把普通回测称作「受限历史研究」并提示「严格历史可得性未认证」：

- `apps/web/src/features/backtest/components/backtest-multi-run-compare.tsx:317`
- `apps/web/src/features/backtest/components/backtest-request-panel.tsx:13`
- `apps/web/src/features/backtest/components/backtest-usage.tsx:11`
- `apps/web/src/features/backtest/lib/export-context.ts:68`
- `apps/web/src/workflows/backtest-catalog/backtest-create-form.tsx:209, 227`
- `apps/web/PRODUCT.md:50`

ADR 0020 之后回测只有「历史信息重建」一种口径，这些话描述的区别已经不存在。`intended_use` 的 `limited` 与 `research_protocol` 要不要继续作为产品分类，没有核。

**影响没有量。** 按同一成因推断：这两条线读多年窗口时，回补得来的状态行、成员和财务要等到本机取到之后才可见，与 local-152 修之前 A 股包的症状相同，研究线上要用多年窗口的工作可能同样被挡或者悄悄缩样。这是推断，没有跑过。

## What to build

指数权重的可见日已定为观察日次日。接下来：

1. 历史证券池线的状态行按交易日可见，成员按指数权重的裁决。发布出来的 `available_at`、`publication_at` 列和键要不要留，实施时定。
2. 研究线的财务帧核对 `knowledge_date`、`effective_from` 的来源，改成公告日次日；成员帧跟指数权重。
3. 查询读取方逐个换成业务时间。业务时间是什么要先核：质押比例和 ETF 净值多半是交易日或披露日，市场语境看它读的那几个数据集。按截止退回旧版本那一条要不要留，由维护者定。
4. 回测页文案改成单一口径的说法；`intended_use` 的取值由维护者定。

## 验收

- 研究数据集在多年窗口上能看到回补的状态、成员和财务；抽一个早期日期，与 A 股包的读数一致。
- 回测页不再出现「严格历史未认证」一类提示，或者有明确的保留理由。

## 关联记录

- 来由：local-152 规则 PR 的评审。两轴评审的 Spec 轴把历史证券池线的状态行列为「缺失」；第三轴正确性评审补上查询读取方和按截止退回旧版本那一条。本票把它们和研究线、回测页文案一起记下，没有并进 [PR #7](https://github.com/Chevy7/ditto/pull/7)，因为成员那半要等指数权重的裁决。
