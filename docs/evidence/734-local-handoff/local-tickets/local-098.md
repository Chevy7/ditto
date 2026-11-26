# local-098 · 02:00 修补流程的收盘恢复：某一天的会话抛出非预期异常，会中断其余日期与修补汇总

- 标签：`ready-for-agent`
- 状态：开放。2026-11-26 第三轴评审发现，未修。
- 负责人：未认领
- 父票：[数据侧终审评估地图](local-082.md)
- 关联：[local-096](local-096.md)（开关已在启动器里默认开启，这段代码从 2026-11-27 02:00 起在生产里执行）· [local-095](local-095.md) T1（修补流程的三个阶段与终态判定）
- Blocked by：无
- 创建：2026-11-26 · 更新：2026-11-26
- GitHub 同步：未同步；URL：无

## Problem Statement

`DITTO_PUBLISH_A_SHARE_HISTORY` 默认开启之后，02:00 的修补流程会对每个未完成的交易日按日期升序执行收盘会话。这段代码此前在生产里从未执行过。评审时发现：其中某一天的会话如果抛出 `CloseEvidenceError` 以外的异常，后面的日期不再处理，修补流程也在落盘汇总之前就失败。

## 事实（2026-11-26 第三轴评审，用临时证据目录调用真实的 `resume_close_sessions` 验证）

- `resume_close_sessions`（`ditto_apps/jobs/close_session.py`）对每个待处理日调用 `_close_recovery_outcome`，后者只捕获 `CloseEvidenceError`。`_publish_session` 的兜底只覆盖 `AppError`、`ValueError`、`OSError`。所以 `PlatformError`、`DataError`、polars 的异常，以及写回执时的 `OSError`，都会原样抛出。
- 三个未完成的交易日 11-24、11-25、11-26，最早那天的会话抛出 `RuntimeError` 或 polars 的 `ColumnNotFoundError` 时，异常离开 `resume_close_sessions`，只处理了 11-24。抛出 `CloseEvidenceError` 时三天都处理完。
- `daily_repair_flow`（`ditto_apps/jobs/flows/repair.py`）在 `resume_close_sessions` 之后才记 `repair_nightly_summary` 并做终态判定（`require_resolved`），这两步一起被跳过。
- 前面的三个修补阶段（重试、近窗刷新、空洞扫描）在收盘恢复之前已经跑完，不受影响。

## What to build

- 单日隔离：某一天的收盘会话抛出任何异常时，把这一天记成一条带原因的回执（沿用 `record_recovery_error` 的形状），继续处理后面的日期。
- 汇总先于结论：收盘恢复里无论哪一天出问题，`daily_repair_flow` 都要记下 `repair_nightly_summary`，终态判定要把失败的日期算进去。
- 回归测试：两个未完成的交易日，较早那天的 `run_close_session` 抛出 `RuntimeError`；断言较晚的那天仍被处理、失败被记为 blocked、`repair_nightly_summary` 仍然写出。

## 验收

- 上述回归测试通过；`apps/backend/tests/unit/jobs/test_close_session_unit.py` 与修补流程相关的测试全过。
- 第三轴评审：异常类型（`DittoError` 族、polars 异常、`OSError`）逐类覆盖。

## 关联记录

- 发现经过：[local-096](local-096.md)「2026-11-26」里开关改动的评审，F3。
