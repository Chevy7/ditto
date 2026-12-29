# local-238 · 同一份终验报告的试验次数与统计样本一致

- 本地 ID　`local-238`
- 状态　`ready-for-agent` · 程序已修复，D7 同版隔离及统计一致性复验通过
- 标签　`ready-for-agent`
- 负责人　Codex，回测与研究共同复核
- 父票与关联　[local-227](local-227.md#统一签收) · [local-234 执行17](../../runbooks/local-234/matrix.md#e5-长任务与发布)
- Blocked by　无。可独立于 [local-239](local-239.md) 做隔离复测
- 创建与更新　2026-12-29，主干 `cce9e487014cee390286e977e002a5da6f78fcf1`

## 已复现

一个工作室报告中，主回测和滚动验证可能使用不同的同族试验次数。暂停签收该场景的统计校正。2026-12-29 只读核对 `:8100` 持有的工作站库，`backtest_run`、`backtest_artifact`、`strategy_trial_counter`、`strategy_trial_dedup` 与 `saved_comparison_evidence` 均为 0，正式运行列表也为空。当前库无已存报告可回查。没有推断外部副本或正式发生率。见[存量范围初筛](local-239.md#存量范围初筛)。

沿用 [355 日 ETF 用例](../../../apps/backend/tests/integration/api/test_z3_single_track_async_backtest_api.py#L994) 的隔离 SQLite、ASGI 和进程内工作线程。固定同一策略、版本与摘要，初始资金 500,000，`PRE_OPEN(days[-1])`，最后完整日为 `days[-2]`。A 从 `days[15]` 开始，B 从 `days[16]` 开始。两次请求各用独立意图。

1. 在空库通过 `POST /api/v1/backtests/runs` 提交 A，`studio_validation=true`。仅在 A 已计试验、首次按 `walk_forward_design` 且 `record=False` 读取前，用有超时的事件暂停。保持计数器实现及返回值原样。
2. 对照直接释放 A。交错组等 B 完成再释放 A。分别让 B 走原同步终验和另一笔异步终验。读回 A 的持久报告，核对 `screen.trial_count` 与 `walk_forward.dsr.n_trials`，重查运行与去重表。
3. 两组控制均为 1 / 1。两组交错均为 **1 / 2**，库内各两条运行、两条去重记录。双异步时 B 为 2 / 2。本机 `.cache/accept-20261229/` 中 `test_trial_snapshot.py` 与 `probe.log`、`test_two_jobs.py` 与 `two.log` 为隔离验证记录。上述步骤可在其他工作树重建。没有修改产品或常驻测试。

**排查顺序（2026-12-29 已定）**　按[统一签收](local-227.md#统一签收)优先核对仍在用的报告，尤其是与当前持仓、自选相关的报告。同时只读检查全部可得历史报告的运行身份、计数与校正输入。每批先刷新使用情况，分列已证实差异、证据不足及已排除项。本次库内两批均为空，保留并发复现及修复要求。不得覆盖旧报告或写入正式库。

## 通过条件

- [x] 先把上述对照和交错复现放进既有异步集成用例。核 [主回测登记](../../../packages/application/src/ditto_application/processes/strategy/track2_runner.py#L1836)、[工作室终验](../../../packages/application/src/ditto_application/processes/strategy/service.py#L1166)、[滚动校正读取](../../../packages/application/src/ditto_application/processes/execution/dual_speed_backtest.py#L2301) 与[去重事务](../../../packages/strategy/src/ditto_strategy/storage/sqlite/trial_counter.py#L346)。
- [x] 同一报告各段按本次试验登记时的次数和对应样本做统计校正。上述 A 为 1 / 1，B 为 2 / 2。交换完成顺序、先有一笔历史、异族插入、重复请求分别核对。独立复算校正输入和结果，不能只改展示次数或锁住整个计算。
- [x] 复验 65 日无折与 355 日有折、同步和异步一致、独立滚动验证、取消、失联接管、输入换代及同代被换。计数一次，失败不虚报完成，重开和导出保持冻结身份。历史报告仅只读辨认可能受影响的范围，不回写原件。
- [x] 既有 3 项报告等价与 4 项输入变更控制在本基线通过。修复后另验上面的交错反例和相邻控制，按项目门禁附同一提交的验证结果。把新候选交 [local-236 D7](local-236.md#独立评审和停止条件) 差异复验。

## 2026-12-29 实施与交接

- `codex/local-239-238` 基于 `cce9e4870`。在真实 SQLite 登记事务返回后暂停 A，保持事务和返回值原样。修复前定向用例中 4 项交错失败。修复后主回测携带不可变的策略族、次数与夏普样本，工作室滚动验证在各自报告中取同一份登记结果。独立滚动验证保留原有登记和只读语义。统计校正仍在事务外，未新增表或改变 HTTP 数据结构。
- 同步和异步插入时 A 为 1 / 1、B 为 2 / 2，先完成 A 或 B 均一致。先有一笔同族历史时分别为 2 / 2 和 3 / 3。历史窗口取 `days[-12]`，确保样本离散度高于公式下限。逐段以样本标准差与正态分布独立复算预期最大夏普及概率。另验异族、重发、重开、65 日无折与 355 日有折。
- 异步 API、因子及双速 API、SQLite 去重和只读 SDK 三文件 114 项通过，含原 3 项报告对照、4 项输入变更、取消、退出接管与重试。Web 下载 JSON 的测试核运行、原始输入、试验次数与校正概率。只读复查 v9 工作站，运行、报告、两张试验表及已保存比较均为空，库外副本未验。旧报告不回写。
- 复验发现 A 在登记后失联，B 先完成，接管 A 时两段原会一起误取 3 次。现将按运行 ID 绑定的回执与计数写入同一事务，沿用 `backtest_artifact` 中的诊断记录及最近 1,000 个有效样本的上限。接管 A 保持 2 次及原样本，B 为 3 次。同策略另一运行读取当时次数。交错、接管、写入失败回滚及回执损坏拒读等 14 项定向检查通过。
- 首版 `c1b7753da` 提交前 `task check-changed` 通过，覆盖 527 项契约、449 项 PIT 和 9 条系统流程（含 N3、V15，共 65 项）。评审修复 `fd1d5bd95` 的后端受影响检查通过。最终代码身份、全检和双门见[本批 PR](https://github.com/Chevy7/ditto/pulls?q=is%3Apr+head%3Acodex%2Flocal-239-238)。本机留证 `.cache/local-239-238-cce9e4870/`。交 [236 D7](local-236.md#独立评审和停止条件) 差异复验。正式切版与真人验收仍归 [227](local-227.md#统一签收)。

## D7 复验

2026-12-29　以 `267e4c0b5` 重跑同步与异步、65 日和 355 日交错、重开与接管等定向用例。三种有效负载共 90 份已发布报告复读，各组单一窗口计数、去重和样本均为 1。另一窗口取消后无报告，计数不变。按[同版测量](../../runbooks/local-236/performance.md)签收本票工程行为。性能和正式切换分别归 234、227，未改旧报告。
