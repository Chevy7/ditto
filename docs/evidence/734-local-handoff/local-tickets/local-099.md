# local-099 · 缺原生复权因子的合成估值行落在种子日：收盘发布整次硬失败

- 标签：`needs-triage`（D1 待裁决：停牌日的因子要不要合成）
- 状态：修复已实施，前两轴评审的发现已处理；第三轴评审、合并与 11-26 发布验证待完成。D1、D2 开放。
- 分支：`fix/local-099-warmup-valuation-gap` · 工作树：`.worktrees/local-099` · 比较基线：`main`（`ea15f0946`）· 代码提交：`9f4122d25`、`cac333ed9` · PR：无（远端冻结期间本地合并）
- 负责人：zcode-agent
- 父票：[数据侧终审评估地图](local-082.md)
- 关联：[local-097](local-097.md)（发现经过、重取记录与整体验证）· [local-040](local-040.md)（停牌估值线）· #514
- Blocked by：无
- 创建：2026-11-27 · 更新：2026-11-27
- GitHub 同步：未同步；URL：无

## Problem Statement

2026-11-26 起，每个交易日的收盘发布都被同一类错误拒绝：`adj_factor missing or invalid for 1 bar row(s) (instruments: [1000253]); sample: ['1000253@2013-12-31']`（#514）。直接原因是 Tushare 回溯修订了 adj_factor，按日重取之后库里是供应商现行口径，而现行数据对一部分停牌日不再提供复权因子。估值行是合成的，不是观测到的成交；它缺因子时系统本有「隔离并记缺口」的路径，但这条路径漏掉了一个位置。

## 事实（2026-11-26 夜至 11-27 凌晨查证）

### 1. 供应商现行数据缺多少

- 11-25 的版本里共 333,341 个合成估值行（`is_valuation_only`），涉及 3,284 只股票；2013 年 119 个，2014 年 49,963 个，2015 年 95,388 个，逐年递减到 2026 年的 2,416 个。
- 按日现取供应商帧对照（只读探针，每年抽 3 个交易日；2013 年的估值行只落在 1 个日期上，所以共 40 个交易日、3,976 个估值行）：3,846 个仍有因子，**130 个没有（3.3%）**，涉及 42 只，多是长停牌股票。
- 分年看：2017 年 2.5%、2018 年 3.2%、2019 年 33%、2020 年 49%、2021 年 19%、2022 年 7%；2023 至 2026 年抽到的 12 个交易日里没有。
- 按各年估值行数加权，执行窗口（2014-01-01 起）内估计约 1.1 万个估值行在现行数据里没有因子。这是抽样估计，确切数字以发布后的版本为准。

### 2. 为什么挡在 2013-12-31

- **种子日。** 发布不是从执行起点开始组装的。`_prepare_execution`（`prepare_history.py`）把 `execution_start` 取为执行起点之前的最后一个交易日，用来给首个执行日的因子与价格核验提供前一日；股票范围的执行起点是 2014-01-01，种子日就是 2013-12-31。预热区（种子日之前）只取真实成交，不合成估值行，所以 2013 年的 119 个估值行全部落在种子日当天。
- **隔离只覆盖执行窗口。** `_execution_bars`（`frozen_history.py`）把缺原生因子的合成估值行隔离并记为 `missing_valuation_factor`，但带一个 `trade_date >= execution_required_from` 的下限。种子日比它早一天，落在缝隙里，直接撞上 #514。
- **遮蔽不回落。** 按日重取为每个交易日写入了新快照，冻结读取按天取最新快照；被遮蔽的旧证据不回落（PIT 不变量）。所以库里旧值还在，但发布读不到。
- **报错只报 1 行，实际是 4 行。** 2013 年的抽样是全量的（119 个里有 4 个缺因子）。发布按标的分批调用 `get_bars`，第一批失败就抛出，那一批里只有 000751 这一行。

### 3. 只扩到种子日还不够（实施时由测试发现）

`require_quote_coverage` 要求每个应有报价的格子都有成交或估值行，豁免有三类：执行起点之前的停牌（严格小于）、2013 年已复核的发行人停牌公告、发行人停牌披露。执行窗口内缺失的格子会被自动记为 `missing_quote` 并放行。种子日上的格子三类豁免都不沾（不满足严格小于），又不在执行窗口内，所以把估值行隔离掉之后，会在这一步以 `canonical publication lacks required quotes` 再次失败。既有的集成用例 `missing_baseline` 参数断言的正是这条规则。

## 修复

两处，都在 `FrozenHistoryProvider`（`frozen_history.py`），净增约 14 行：

1. `_execution_bars`：合成估值行缺原生因子时，不再按日期设下限，任何日期都隔离并记为 `missing_valuation_factor`。缺口仍须经 `_record_execution_gaps` 的「已验证来源拉取」校验，否则抛错。
2. `require_quote_coverage`：记为 `missing_valuation_factor` 的格子视为有据可查的缺口，不再当作缺失报价。只豁免这一个原因：它按定义只涉及合成估值行，从不涉及观测到的成交。别的原因和没有任何记录的缺失，在执行窗口之前仍然硬失败。

不做的部分：

- **不合成因子。** 见 D1。
- **不改原生成交的规则。** 成交行缺因子在任何日期都是硬失败（回归测试有对照）。
- **不改 `_record_unanchored_marks`。** 停牌日找不到估值锚点时，执行窗口之前仍然硬失败。
- **不改三类豁免的边界。**

## 影响

- **11-26 及之后的版本**，相对 11-25 的版本：
  - 种子日 2013-12-31：4 个估值行成为缺口。如果这只股票在首个执行日的因子相对上一可得行有跳变，该日还会按既有规则记为 `unverified_corporate_action`（见 D2）。
  - 执行窗口内：估计约 1.1 万个停牌估值行从「带因子的估值」变成 `missing_valuation_factor` 缺口（11-25 的版本里这一类是 312 个）。**这是重取加既有隔离规则的后果，不是本次修复引入的**；修复之前这些行同样会被隔离，只是发布根本走不到那一步。
  - 受影响的是长停牌股票。既有的限制说明不变：「部分证券日缺少可信报价或估值。见 execution_gaps。持仓缺价时保存最后可信净值。」
- **已发布的版本**（截止 11-25）不变。
- **ETF** 不受影响：缺口隔离只对股票范围开启（`prepare_history.py`）。

## 待裁决与留档

- **D1 停牌日的因子要不要合成（待裁决）。** 旧口径下停牌期的因子是恒定携带的；供应商现行数据对约 3.3% 的停牌估值行不再提供。一种做法是按「停牌期因子不变」携带前值，能找回约 1.1 万个估值行。但这是派生值进入规范数据，需要设计，也需要对「派生因子能不能进正式数据」的裁决。本次没有做。agent 的倾向是不做：这些行集中在长停牌股票上，隔离的代价有限，而合成会掩盖供应商数据的一个真实变化。
- **D2 种子日的行缺失后，下一日的因子跳变无法核验（留档）。** `ordinary_execution_fields`（`ditto_execution/reality/ordinary_equity.py`）比较当日与上一可得行的复权因子，跳变必须由当日的分配事件解释。种子日的行被隔离后，停牌期间除权造成的跳变会落到下一个交易日的头上，那一天没有分配事件，于是被记为 `unverified_corporate_action`。这是既有的保守规则（不从因子反推事件），缺口出现在任何其他日期时也是同样处理。要做到跨缺口核验分配事件需要新逻辑，本次没有做。集成用例 `mark_factor` 把这个传导固定成了断言。

## 验证（工具：Python 3.13.14、pytest 9.1.1、polars 1.43.2、ruff 0.15.11、basedpyright 1.39.9；命令均在 `.worktrees/local-099` 下执行）

- 单元回归测试 `test_suspension_mark_without_a_native_factor_is_isolated_before_the_window`（`packages/application/tests/unit/process/strategy/test_frozen_history_provider.py`）。未修复的代码上报 #514；只做第 1 处修复时在种子日几何下报 `lacks required quotes`；两处都做后通过。它同时钉住三条对照：记成别的原因的格子不豁免，没有任何记录的缺失仍然报 `lacks required quotes`，原生成交缺因子仍然报 #514。
- 集成用例 `test_warmup_keeps_real_quotes_and_carried_dividends_at_execution_boundary[False-False-mark_factor]`（`packages/application/tests/integration/test_canonical_backtest_flow.py`），走完整的 `PrepareCanonicalHistory.run`。未修复的代码上报与生产相同的 #514；修复后发布成功，缺口为种子日的 `missing_valuation_factor` 和下一交易日的 `unverified_corporate_action`，10 月 14 日的估值行保留。其余 9 个参数不变。
- 三个相关文件：`.venv/bin/pytest <上述两个测试文件与 test_frozen_history_chunking.py> -q -p no:cacheprovider`，在 `cac333ed9` 上 164 passed，15.62 秒。
- 全量 PIT 套件：`PYTHON_KEYRING_BACKEND=keyring.backends.null.Keyring uv run --no-sync pytest -m pit -q -n0 --no-cov`（即 `task pit` 的命令），两次都是 1030 passed、0 failed：`9f4122d25` 上 215.69 秒，`cac333ed9` 上 191.60 秒。
- 提交门：`.venv/bin/pre-commit run --files <三个改动文件>`，在两个代码提交上均全部通过。

## 验收

- [x] 单元回归测试与集成用例通过，见「验证」。
- [x] `task pit` 全量通过（`cac333ed9`：1030 passed、0 failed）。
- [ ] 第三轴评审（correctness-review）问题清零。
- [ ] 合并到 main，worker 以新 HEAD 重启。
- [ ] 11-26 的收盘版本发布成功；读回版本核对种子日与执行窗口的 `missing_valuation_factor` 行数与预估相符。

## 评审记录

- **规范轴（code-review，全新子代理）。** 一条硬性违反：票面的验证记录没有绑定 SHA 与命令，票头缺分支、工作树、基线——已补。三条判断项已改：阻塞项状态、更正小节未按日期追加、验证与游标记录被推给本票。参数名 `carried_factor` 有歧义，已改为 `mark_factor`。两条未采纳：把新用例拆成独立测试（要复制约 30 行装配代码，夹具构造函数本来就按该参数分支）；`and self.execution_required_from` 是残留守卫（它现在表示「隔离是否开启」，与 `require_quote_coverage` 的同一条件成对）。
- **规格轴（code-review，全新子代理）。** 修复第 2 处比需要的宽：原先豁免任何原因、任何日期的已记录缺口，是一条开放式的豁免——已收窄为只豁免 `missing_valuation_factor`，并加了对照（宽版本上该对照报 DID NOT RAISE）。三处标注不诚实或不一致——已改（README 丢「估计」、`task pit` 的勾选状态、「16 个交易日」应为 12 个）。重取先于合并完成一事记录在 local-097。代码与票面「修复」一节一致，「不做的部分」成立，未发现实现错误。
- **第三轴（correctness-review）。** 待做。

## 2026-11-27

- 23:28（11-26）用户对解阻方式指示「按你推荐」。当时推荐的是「把停牌因子合成或隔离扩展到预热区」，并已说明合成需要另行裁决。
- 23:58（11-26）–00:19 立票并实施。实施中发现事实第 3 节：只把隔离扩到种子日会在 `require_quote_coverage` 再次失败，早前「`require_quote_coverage` 会放行」的判断是错的（夹具几何与生产不同）。按生产几何补了回归测试和集成用例后，才加上第二处修复。00:18 提交 `9f4122d25`。
- 00:19–00:30 前两轴评审并行进行；00:30–00:36 按结论修改（收窄豁免、加对照、补票面），00:35 提交 `cac333ed9`。
