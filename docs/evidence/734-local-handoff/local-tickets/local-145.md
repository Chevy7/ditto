# local-145 · 实验计划流程的一批单元用例超出时长预算，共享机器负载下被快车道硬顶误杀

- 标签：`ready-for-agent`
- 状态：开放。2026-12-06 决策日分组修复的送审验证中连续三轮触发，未修。2026-12-07 晚维护者过决策时答复「其他问题都按推荐」定下处置顺序：先看这两条用例能否提速，提不了再把它们标 slow
- 负责人：未认领
- 父票：无
- 关联：[local-138](local-138.md)（发现于其送审验证）· [测试指南](../../../engineering/testing.md)的单条用例时长预算与 `task analyze-slow-tests`
- Blocked by：无
- 创建：2026-12-06 · 更新：2026-12-06
- GitHub 同步：未同步；URL：无

## Problem Statement

`packages/application/tests/unit/process/experiments/test_planning_process_unit.py` 里有一批单元用例单条要 4 秒上下，远超单测 0.5 秒的预算，又留在快车道里。机器被别的会话占用时它们被挤到 10 秒以上，`task verify-push` 的快速套件整轮失败，被验证的代码本身没有问题。

## 事实（2026-12-06）

- 触发硬顶的两条：`test_partial_draft_replays_exactly_and_queued_replay_is_zero_write`、`test_partial_draft_rejects_immutable_request_drift_without_writes`。同文件相邻的 `test_idempotent_preflight_roundtrip_validates_and_strips_receipt`、`test_partial_draft_fences_full_request_identity_before_preflight`、`test_legacy_partial_draft_recovers_without_backfilling_creation_detail`、`test_persisted_preflight_roundtrip_reconstructs_the_full_report` 也在同一量级。
- 耗时：单独运行两条各约 4 秒；8 核机器空载、整套并行时 5.9 至 6.0 秒，套件 165 秒；后台负载均值 14 至 22 时 8.3 秒到 10 秒以上，套件 248 至 288 秒。
- 三轮 `task verify-push` 都停在 `test-fast`：分别失败 2、1、2 条，全是这批用例的 `Timeout (>10.0s)`。实验计划代码与其测试不引用当次改动的任何符号。
- 规则出处：`pyproject.toml` 写明 pytest-timeout 兜底防挂死，合法慢测试打 `slow`、`capacity` 标记进慢车道，不调大硬顶；`scripts/test.py` 的快车道注释是「硬顶只杀真异常，不误杀边界人口」（#330 B1）。
- 当次绕法：`PYTEST_XDIST_AUTO_NUM_WORKERS=4 task verify-push`，同一入口、同一选择、同一硬顶，只把并行度降到 4。

## What to build（默认，可推翻）

按 `task analyze-slow-tests` 的治理流程处置这批用例：先量出成本来源，能在不削弱断言的前提下降进预算就瘦身；降不进去的打 `slow` 标记进慢车道。把 `PYTEST_XDIST_AUTO_NUM_WORKERS` 作为共享机器上的受支持写法补进测试指南。

## 验收

- 这批用例的去向有记录：瘦身的进入预算内，其余带 `slow`，`task analyze-slow-tests` 的边界人群里不再有它们。
- 后台负载均值 15 以上时，默认并行度的 `task verify-push` 快速套件不再因这批用例超时失败。

## 关联记录

- 发现经过：[local-138](local-138.md#12-06-决策日分组修复zcode已合并) 的送审验证。
