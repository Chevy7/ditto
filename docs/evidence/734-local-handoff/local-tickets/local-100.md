# local-100 · 预热区的原生成交缺原生复权因子：收盘发布整次硬失败

- 标签：`ready-for-human`（待本人裁决是否合并）
- 状态：修复已实施在分支上，三轴评审完成（第三轴两轮，均无阻断性发现）。**未合并**：合并授权逐次有效，上一次（local-099）不外推；等用户指示。**合并本身不足以让 11-26 发出来**：ETF 范围另有一个数据侧的阻塞，见「ETF 范围」。
- 分支：`fix/local-100-warmup-quote-factor-gap` · 工作树：`.worktrees/local-100` · 比较基线：`main`（`813f9cecc`，分支已并入）· 代码提交：`3dbb9f97d`、`2bb26526c` · 测试提交：`2580fb173` · PR：无
- 负责人：zcode-agent
- 父票：[数据侧终审评估地图](local-082.md)
- 关联：[local-099](local-099.md)（前一个阻塞，已合并）· [local-097](local-097.md)（重取记录；北交所 195 只上市前的行）· #514
- Blocked by：无
- 创建：2026-11-27 · 更新：2026-11-27
- GitHub 同步：未同步；URL：无

## Problem Statement

[local-099](local-099.md) 合并之后，2026-11-27 01:01–01:07 再发布 11-26，越过了种子日，然后在更后面的一批标的上被新的 #514 挡住：

`adj_factor missing or invalid for 13 bar row(s) (instruments: [1004840, 1004866]); sample: ['1004840@2013-09-17', '1004866@2013-09-10', …]`

这 13 行都在 2013 年 9 月的预热区，是**观测到的成交**，不是合成的估值行。local-099 明确不改「原生成交缺因子」的规则，所以它挡住了。昨晚没看到这一处，是因为发布按标的分批，第一批（local-099 修的那种）失败就停了。

## 事实（2026-11-27 01:08–01:12 查证，全部只读）

- **两个标的是北交所股票在新三板时期的成交。** 1004866 是 920047.BJ 诺思兰德（旧代码 430047.BJ），注册表上市日 2020-11-24；1004840 是 920090.BJ（旧代码 430090.BJ），上市日 2021-08-09。两只都是 `csi_a_share` 成员，起始日等于各自的上市日。
- **冻结视图里确实没有这些格子的因子。** 覆盖 2013-09-10 的 adj_factor 快照有两张：2026-10-25 的旧快照 2,475 行；2026-11-26 20:44 按日重取写入的新快照 2,463 行。供应商现在这一天的全市场帧里**没有任何北交所代码的行**。新快照遮蔽旧快照，被遮蔽的证据不回落。
- **消费层里旧行还在。** `MarketQueryFacade.get_adj_factors` 读得到 920090.BJ 在 2013 年 9 月每个交易日的 1.5038。只是发布读不到。
- **范围。** 用真实数据演练读回（见「验证」）：这类格子共 76,305 个，其中 2013 年预热区 40 个（第一批报的 13 行只是其中一部分），2014–2022 年执行窗口内 76,265 个。窗口内的部分本来就由 `_clean_active_quotes` 在冻结时隔离成 `missing_quote_factor`，不报错。
- 预热区取数走的是 `get_bars` 不带执行状态的那条分支，终点是 `_with_adjustment_factors`，任何一行缺因子就抛错。这一支只在发布准备里会带着 `isolate_active_gaps=True` 运行（规格轴评审核实：`prepare_history.py` 是唯一的赋值处；`from_publication` 建的是不隔离的读取方；`prepare_strategy_inputs.py` 与 `service_factory.py` 只设 `execution_required_from`）。
- 哪些格子是「必需报价」由注册表决定：`quote_from <= trade_date < delist_date`，不看选股范围的成员关系。所以上市前的成交不是必需报价。
- 用户 2026-11-26 20:19 对上市前的行裁示「不用管了，没有意义」。

## 修复

都在 `FrozenHistoryProvider`（`frozen_history.py`，+65/−15）：

1. 新增 `_warmup_bars`：不带执行状态取数时，隔离开启且给定了执行起点，就把**执行起点之前**没有原生因子的成交剔除，记为 `missing_quote_factor`（执行窗口内既有逻辑用的就是同一个原因）。被剔除的键同时从冻结的 `stock_daily` 帧里拿掉，并追加进 `quarantined_quotes` 证据，与窗口内的做法对称。原因：已发布版本的读取方不隔离，帧里留下一行没有因子的成交，读取方读到就会报 #514。
2. `require_quote_coverage` 的兜底报错带上已记录的缺口原因（只在隔离开启时做）。
3. 估值行隔离（local-099）和第 1 条共用 `_isolate_unfactored`，估值行那部分没有行为变化。

不做的部分：

- **不按上市日剔除上市前的行。** 见 D1。
- **不放松必需报价的规则。** 注册表认定必需的报价在预热区缺因子，仍然整次硬失败；集成用例的 `factor` 参数断言的就是这条，报错文字由 #514 变成带原因的 `lacks required quotes`。一个附带的变化：这类报价若落在覆盖率检查本来就豁免的交易日（已核实的停牌日、发行人披露），现在会被隔离并放行，原先报 #514；没有测试覆盖这一种。
- **不改估值锚点的选取。** 执行数据的各批在第一次预热取数之前已经读完，冻结帧的改动发生在那之后。

## 影响（数字来自「验证」里的真实数据演练）

- **11-26 及之后的版本**，相对 11-25 的版本：

  | 原因 | 11-26（演练） | 11-25 |
  | --- | --- | --- |
  | `missing_quote_factor` | 76,305 | 3,989 |
  | `missing_valuation_factor`（local-099） | 11,877 | 312 |
  | `unverified_corporate_action` | 1,707 | 11,125 |
  | `unverified_price_limit` | 510 | 510 |
  | `invalid_quote` | 2 | 2 |

  - 新增的 `missing_quote_factor` 是北交所股票上市前的成交。这些日期不在选股范围内，读取方也读不到它们：演练版本里 76,305 个缺口键没有一个还留在 `stock_daily` 里。
  - `unverified_corporate_action` 从 11,125 降到 1,707 是重取的效果（因子口径统一后，原先无法核验的九千多处不再成疑），与两次修复无关。
- **已发布的版本**（截止 11-25）不变。
- **既有观察，与本次无关**：发布版的 `stock_daily` 里有几十行 2013 年之前的成交没有对应的因子行（11-25 版本 51 行，演练版本 52 行），是给长期停牌股票保留的估值锚点。读取窗口从版本起点（2013-01-01）开始，读不到它们。

## 待裁决与留档

- **D1 北交所股票上市前的行怎么处理（待裁决）。** 两条路：
  - (a) 本票的做法：不认识「上市前」，只认识「没有因子就没有可消费的价格」。通用、改动小。代价是版本里多出约 7.6 万行缺口记录。
  - (b) 按注册表上市日把上市前的行挡在发布之外（local-097 里的 b3）。发布内容更干净，与供应商、注册表的口径一致。需要一条新的范围规则和它的测试，改动更大。
  - agent 的倾向：先用 (a) 解阻，(b) 另行决定。两者不冲突。
- **D2 估值行可能锚定在一笔随后被剔除的成交上（留档，第三轴复审的 info 级发现）。** 第一段循环用尚未剔除的 `stock_daily` 生成估值行，第二段循环才剔除预热区的无因子成交；估值行的隔离只看自己当天的因子。所以一笔无因子的预热区成交若正是某个估值行的锚点，这个估值行会带着一个只存在于 `quarantined_quotes` 里的锚点被发布；修复前这种数据是整次硬失败。估值行的价格不受影响。触发条件在当前数据下不可达：成功的发布里只有非必需的成交会被剔除，也就是北交所上市前的成交，而上市日之前的估值行本来就被抑制。要做「锚点被剔除时连带隔离估值行」需要新逻辑，本次没有做。
- **合并授权。** 分支已推进到可合并状态，等用户指示。

## ETF 范围：另一个阻塞（数据侧，不在本票修复范围）

收盘发布要求股票和 ETF 两个范围都合格。股票范围的演练通过之后，用同样的办法演练了 ETF 范围（`/tmp/dryrun-prepare-etf-1126.py`，请求结构照 `PublishCloseHistory._prepare_etf`：`universe=csi_etf_broad`、`asset_class=etf`、`start` 与 `trading_from` 取自 11-25 的 ETF 版本），16.6 秒后失败：

`canonical publication lacks required quotes: [{"instrument_id":2001193,"trade_date":"2026-11-26"}, …]`

- **原因**：11-26 的 `etf_daily` 一行都没有入库。台账：11-20 至 11-25 每天 1,721–1,739 行；11-26 是 FAIL、2 次尝试，`rows` 为空。21:55 被限流；02:00 修补重试时报 `ETF coverage pending: 2197 raw rows, 1738 ETF rows, 1 unresolved rows (['158088.SZ'])`。
- **158088.SZ 是一只新 ETF**：11-26 当天首次出现在供应商的行情帧里，注册表（`instrument`、`instrument_mapping`、`instrument_etf`）里没有它，02:20 时供应商的 ETF 基础信息（1,871 条，最新上市日 11-24）里也还没有它。`ditto_data/sources/tushare/adapters/etf.py` 的规则是：行情帧里有解析不到已知 ETF 的行，整天的数据集判为覆盖待定并失败，同时丢弃名册缓存，等下一次重试能看到新增。
- **性质**：供应商自己两侧数据的时间差（日行情先出、基础信息后出），由既有的保守规则挡下。不是代码或配置问题，agent 无法处理。
- **解法**：等供应商的基础信息里有 158088.SZ 之后，重取 11-26 的 `etf_daily`。在此之前，即使合并本票，11-26 仍然发不出来（股票范围会通过，ETF 范围挡住）。
- **连带影响**：11-27 的版本要跨越 11-26 和 11-27 两个交易日，`_check_closed_sessions` 要求其间每个交易日都有数据，所以 11-26 的 ETF 行情不入库，今晚夜链对 11-27 的发布也会被挡。
- 11-26 台账里另外两个失败不挡发布：`fund_share`（供应商未发布，已尝试 3 次；11-25 那天也是这样）；`global_index_daily`（「重试数据与已有值不一致」，修补流程归为非瞬态、不自动重试，02:00:03 记了「待人工裁决」）。

## 验证（工具：Python 3.13.14、pytest 9.1.1、polars 1.43.2、ruff 0.15.11、basedpyright 1.39.9；命令均在 `.worktrees/local-100` 下执行）

- 集成用例 `test_warmup_keeps_real_quotes_and_carried_dividends_at_execution_boundary[False-False-prelisting_factor]`（`packages/application/tests/integration/test_canonical_backtest_flow.py`），走完整的 `PrepareCanonicalHistory.run`：上市日 2014-09-18，上市日之前的因子全部拿掉，另拿掉窗口内 2014-10-16 一天的因子。未修复的代码上报 `adj_factor missing or invalid for 13 bar row(s) … (#514)`，与生产同形。修复后：发布成功；14 条 `missing_quote_factor` 缺口（13 条上市前、1 条窗口内）；`quarantined_quotes` 14 行、键唯一、覆盖全部缺口键（两类隔离行拼接进同一帧）；用 `FrozenHistoryProvider.from_publication` 读回，第一行在上市日，窗口内那天的缺口也读不到。第一版修复（只从返回帧剔除）在这一步读回时复现了评审者的反例，报 #514。其余 10 个参数不变，其中 `factor` 参数的预期报错由 #514 改为带原因的 `lacks required quotes`。
- 单元回归测试 `test_quote_without_a_native_factor_is_isolated_only_before_the_window`：不隔离的 provider 仍报 #514；隔离开启后，窗口内的报价不剔除、仍报 #514；窗口之前的无因子报价被剔除并记缺口，冻结帧里不再有它，`quarantined_quotes` 里有它。
- 相关文件：`.venv/bin/pytest packages/application/tests/unit/process/strategy/test_frozen_history_provider.py packages/application/tests/unit/process/strategy/test_frozen_history_chunking.py packages/application/tests/integration/test_canonical_backtest_flow.py packages/application/tests/integration/test_published_history.py -q -p no:cacheprovider`，在 `2580fb173` 上 170 passed，23.52 秒。
- 全量 PIT 套件：`PYTHON_KEYRING_BACKEND=keyring.backends.null.Keyring uv run --no-sync pytest -m pit -q -n0 --no-cov`，三次都是 1032 passed、0 failed：`3dbb9f97d` 的代码上 242.03 秒，`2bb26526c` 上 205.17 秒，最终提交 `67146fd86`（代码与测试定型的那个，其后只有文档提交）上 189.28 秒。
- 提交门：`.venv/bin/pre-commit run --files <三个改动文件>`，每个代码与测试提交上均全部通过。
- **真实数据演练**（只读正式环境；输出到 `/tmp/ditto-dryrun-1126`，跑完即删）：`/tmp/dryrun-prepare-1126.py` 用应用容器取正式的元数据、配置与证据，按 `AdvanceAShareHistory.run` 的请求结构（`universe=csi_a_share`、`asset_class=stock`、`start=2013-01-01`、`end=2026-11-26`、`trading_from=2014-01-01`、含财务与估值）调用 `PrepareCanonicalHistory(metadata, snapshots, CanonicalDataService(临时), settings, FreezeScratchLayout(临时), implementation).run(request)`，不带 `advance_from`。
  - 第一版修复（`3dbb9f97d` 的代码）：成功，485.8 秒，输出 764MB。
  - 修正冻结帧之后（`2bb26526c` 的代码）：成功，453.0 秒，输出 764MB。没有第三个阻塞。
  - 读回（`/tmp/dryrun-reader-parity-1127.py`）：`stock_daily` 13,047,030 行，`adj_factor` 13,390,836 行；76,305 个 `missing_quote_factor` 缺口键没有一个还在 `stock_daily` 里（按年：2013 年 40，2014 年 356，2015 年 4,874，2016 年 10,655，2017 年 10,431，2018 年 6,952，2019 年 8,845，2020 年 14,308，2021 年 12,052，2022 年 7,792）；`quarantined_quotes` 76,307 行（76,305 加 2 行无效报价），两类隔离行拼接成功；读取方从 2013-01-01 读 000001.SZ、000751.SZ、920047.BJ、920090.BJ 到 2014-03-03，不报错、无空因子，北交所两只没有行。
  - 演练与前一次（`2bb26526c` 之前）相比没有变慢（453 秒对 486 秒）。
  - 演练没有覆盖的部分：发布后的登记与回执、`advance_from` 的前任校验。ETF 范围另行演练，失败，见「ETF 范围」。

## 验收

- [x] 集成用例与单元回归测试通过，见「验证」。
- [x] `task pit` 全量通过（最终提交 `67146fd86`：1032 passed、0 failed）。
- [x] 真实数据演练：用本分支代码在临时目录里把 11-26 股票范围的准备流程完整走通，读取方读回无报错。
- [x] 三轴评审的发现处理完毕。
- [ ] 用户指示合并。
- [ ] 11-26 的 `etf_daily` 入库（等供应商的基础信息收进 158088.SZ 后重取）。
- [ ] 合并后发布 11-26 成功，读回正式版本核对与演练数字一致。

## 评审记录

- **规范轴（code-review，全新子代理，`3dbb9f97d`）。** 源码与测试没有硬性违反。两条票面问题已改：票没有进索引；状态写过头（验证项没有逐项标注结果，「可合并」时验收项还开着）。判断项里已改：`_listed_from` 的 `member_from` 参数是惰性的（必需报价不看成员关系），已删；`halts` 字典取代嵌套三元；变量 `halted` 改名；local-099 测试里一句不再准确的注释已改。未采纳：「原生因子有限且为正」的判断式在文件里有三处（一行惯用式，抽成常量只增加间接）；`self.isolate_active_gaps and self.execution_required_from` 的重复（文件既有写法）；原因用字符串（文件既有约定）；`_isolate_unfactored` 与 `_clean_active_quotes` 的关系（后者在冻结时作用于整个帧，会改锚点选取，所以前者只在发布准备的预热取数里做）。
- **规格轴（code-review，全新子代理，`3dbb9f97d`）。** 没有偏离。已改：覆盖率报文里连接缺口原因的那一步原先不受隔离开关约束，已收进同一个条件块；票面三处说过头——「范围内缺因子仍然硬失败」只对仍是必需报价的格子成立、「2013 年预热区的部分由本次修复隔离」不包含种子日、「净增约 20 行」实为 +65/−15。核实一致：隔离只在发布准备里开启；不带执行状态的取数在准备用的 provider 上只有预热区那一处；`_isolate_unfactored` 是纯提取。
- **第三轴第一轮（correctness-review，全新子代理，`3dbb9f97d`）。** 一条阻断性发现：修复只把无因子的预热区成交从返回给执行数据的帧里剔除，发布的 `stock_daily` 里还留着；不隔离的读取方读到就报 #514，默认窗口的回测会从能用变成不能用。票面「没有消费方使用它们」「回测不受影响」两句因此不成立。已按评审方向修复（`2bb26526c`）：从冻结帧里一并拿掉并留隔离证据；集成用例补了读取方读回，在修复前复现反例。
- **第三轴第二轮（correctness-review，全新子代理，`2bb26526c`）。** 没有阻断性发现；结论是「不会让任何在 main 上成功的发布倒退」。一条 info 级发现并入 D2；一条 warning（两类隔离行拼接进同一证据帧没有测试覆盖，而真实发布会走到）已补测试（`2580fb173`）。评审者列出的未核对项里，「拼接在落盘分片的多批次路径上的运行时行为」和「惰性反连接链的成本」由第二次真实数据演练承担，「真实数据演练」本身已做。七类探测里边界、状态转换、异步、原子性、重试幂等、身份血缘、时间均报告干净。

## 2026-11-27

- 01:01–01:07 合并 local-099 之后发布 11-26，被本票描述的 #514 挡住。
- 01:08–01:12 查证事实；01:13–01:18 在独立分支上实施并提交 `3dbb9f97d`；01:19 立票。
- 01:19–01:30 三轴评审并行进行；01:22–01:30 第一次真实数据演练成功（第一版修复）。
- 01:45 按评审意见提交 `2bb26526c`（冻结帧修正、覆盖率报文收进隔离开关、测试整理）；01:46–01:54 第二次演练成功并读回核对。
- 01:51–02:04 第三轴复审；02:03 提交 `2580fb173`（两类隔离行的断言）；02:04 并入 main 的文档提交（`67146fd86`）；02:05–02:08 在其上跑全量 PIT 套件，1032 passed。
- 02:10 演练 ETF 范围失败：11-26 的 `etf_daily` 未入库（新 ETF 158088.SZ 供应商基础信息滞后），见「ETF 范围」。
- 02:00–02:05 02:00 修补流程的重试把 13 个限流数据集修好 11 个；剩 `etf_daily`、`fund_share`、`global_index_daily`。
- 没有合并：合并授权逐次有效。
