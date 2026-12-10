# local-172 · macOS 冒烟的并行门在 PR #17 的运行里超时失败

- 标签：`needs-triage`
- 状态：2026-12-10 立票，未开工，先观察。合并 #16、#17 之后 main 上有深度层运行，看 `Platform smoke (macos-arm64)` 还红不红；连续出现再处理
- 负责人：未认领
- 父票：local-163（CI/CD 与测试效率优化）
- 关联：[local-167](local-167.md)（合并前已知的红项）、[`.github/workflows/deep-ci.yml`](../../../../.github/workflows/deep-ci.yml) 的「macOS dual-stack gates (parallel)」
- Blocked by：无
- 创建：2026-12-10 · 更新：2026-12-10
- GitHub 同步：未同步；URL：无

## 现象

[PR #17](https://github.com/Chevy7/ditto/pull/17) 在 `e11231a44` 上的深度层运行（2026-12-10 12:35–13:07）里，`Platform smoke (macos-arm64)` 失败。同一个任务在 #16 的运行里是绿的；12-09 的 #11、#12 上它不在失败清单里（当时没有单独读它的结论）。

「macOS dual-stack gates (parallel)」一步把 `task check-backend` 与 `task check-web` 并行跑，注释里的估计是后端 326 秒、Web 229 秒；这次跑了 30 分钟，两路都以退出码 1 结束。

- 后端 `test-fast`：8 个失败、18,559 个通过，8 个全是 `Failed: Timeout (>10.0s) from pytest-timeout`。
  - `packages/application/tests/integration/test_canonical_backtest_flow.py` 6 个
  - `packages/application/tests/unit/process/materialization/test_derived_materialization_orchestrator_unit.py` 1 个
  - `apps/backend/tests/unit/architecture/test_external_package_metadata_unit.py` 1 个
- Web `web-test`：1 个失败、2,322 个通过，`etf-allocation-editor.test.tsx` 的 `Test timed out in 5000ms`。

## 判断

是环境下的超时，不是 #17 引入的回归：#17 只改了 Python 的评价记录与它的两个测试文件，上面 9 个用例都没碰；同一套用例在 #17 的 Linux 十个分片上通过，本地全量阶梯也通过。小规格 macOS runner 上前后端并行时，快车道的 10 秒硬顶与 Web 的 5 秒超时会被挤爆。此前 #13 的这一项被取消过一次，原因没查，可能同源。

## 可以怎么处理（没有裁决，先不动）

- 这一步改回前后端串行（#538 之前的做法），墙钟变长。
- 只在这一步放宽快车道硬顶与 Web 超时。
- 这个任务失败后自动重跑一次。

三者都要维护者定。观察期里如果 main 上连续红，再拿出来过。

## 验收

- 同一提交的 macOS 冒烟连续三次通过；或者失败后自动重跑能恢复，且重跑不掩盖真实回归。
