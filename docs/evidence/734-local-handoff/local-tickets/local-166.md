# local-166 · 受影响阶梯把工具链测试送进了 10 秒上限的快车道（缺陷修复）

- 标签：`bug`、`needs-triage`
- 状态：已修复并合并。维护者 2026-12-09 傍晚说「帮我合并」，[PR #11](https://github.com/Chevy7/ditto/pull/11) 以 merge commit `0895f9997` 进入 main（四个提交，尖端 `e677ce08b`），分支与 worktree 已清。合并前远端 CI 的红项是 main 自己的问题，见 [local-167](local-167.md)；其中 harness 任务那条也是 PR #8 带进来的回归，归 local-167 修
- 负责人：ZCode
- 父票：local-163（CI/CD 与测试效率优化）
- 关联：[ADR 0011](../../../adr/0011-ci-verification-scope.md)、`docs/engineering/agent-harness.md`、`docs/engineering/toolchain.md`
- Blocked by：无
- 创建：2026-12-09 · 更新：2026-12-09
- GitHub 同步：未同步；URL：无

## 现象

main（`b0e731cbd`）上，改动生产代码的分支跑 `task verify-push`，快车道固定失败两条：

- `tooling/release/tests/test_repository_policy.py::test_merge_freeze_state_machine`
- `tooling/quality/tests/test_shards.py::test_generated_contract_ids_are_selected_after_collection`

都是在 10.01 秒处被 `pytest-timeout` 杀掉。其余 5,781 条通过，PIT、类型、lint、架构、导入契约各步都过。

## 根因

pytest 默认只收集 `packages/*/tests` 与 `apps/backend/tests`（`pyproject.toml` 的 `testpaths`）。工具链自己的测试由 `task tooling-test` 串行跑，默认 600 秒上限，从来不受快车道 10 秒上限约束。

受影响阶梯（PR #8）把选中的测试文件全部显式传给 `scripts/test.py --fast`，包括 `tooling/` 下的测试：既有「读不到动态目标、所以总是选中」的（常选的 10 个文件里有 4 个在 `tooling/` 下），也有作为导入方被选中的（以字符串指名了连到改动的测试文件）。于是它们也被套上了 10 秒上限。实例：local-165 批次①的改动选中 562 个测试文件，其中 17 个在 `tooling/` 下；超时的那两个文件属于导入方这一类。两条超时的用例空载单独跑也要 15 秒和 23 秒：

- `test_merge_freeze_state_machine` 要多次启动冻结管理脚本，被测脚本在写冻结失败时按 5 秒间隔重试，整条用例约 15 秒。
- `test_generated_contract_ids_are_selected_after_collection` 要嵌套启动一个带两个工作进程的 pytest。

所以这不是负载造成的，是必现的。从 PR #8 合并（2026-12-08）起，选中量较大的改动本地 `task verify-push` 一直是红的。远端 CI 不受影响：CI 的工具链测试走 `tooling-test`，串行不限时。

## 更正

PR B 交付时在 `docs/engineering/toolchain.md` 把这两条记成「负载高时的假失败」。这个判断错了，已在同一文件里更正。

## 修复

阶梯把 `tooling/` 下的选中测试分到单独一条「tooling tests」车道：`pytest <文件> -m "<快车道表达式> or pit" -q -n0 --no-cov`。用例范围等于快车道与 PIT 两条车道合起来会选的集合（慢、串行、端到端的非 PIT 用例照旧留给 CI），只是串行、不套 10 秒上限。它与 PIT 车道同时开始，自带 junit 证据。快车道与 PIT 车道不再包含这些文件；PIT 车道要不要跑只看其余文件。全量门的口径不变。

一个用例都没选中的工具链车道按合法结果处理（退出码 5，同 PIT 车道），但工具链车道里跑过的用例不会替快车道掩盖「快车道一个用例都没选中 → 升级 `task check`」。

选 `tooling/` 前缀而不是「所有默认收集范围之外的文件」，是因为根目录 `tests/` 的系统测试由 `task test-system` 单独编排，直接 `pytest` 不一定跑得起来，这次不动它（代码里以 `shortcut:` 注明）。

## 审查（三轴，2026-12-09）

- 规范轴 7 条，全部处理：ADR 0011 与 `testing.md` 仍写「两路」→ 补充；`toolchain.md` 悬空引用 → 补上修复小节；车道集合常量重复 → 合并成 `_EVIDENCE_LANES`；注释比判断条件宽 → 对齐并写明取舍；只选中工具链测试的边界、车道证据没有用例 → 补；提示文案过期、调度用例断言不够强 → 改。
- 规格轴 9 条，全部处理：悬空引用、验收证据、票面根因里「10 个文件在 `tooling/` 下」写得不准（实测批次①的改动选中 17 个工具链测试文件，超时的两个是作为导入方被选中的）。
- 正确性轴 1 条警告、2 条提示，全部处理：警告是工具链车道没带用例筛选，把标了 `slow`、需要 Web 生成文件的真实仓库用例也跑了，只装了 Python 的 worktree 会因此变红 → 车道改用快车道的用例筛选；空工具链车道原来按失败处理 → 改为合法结果；「快车道为空时升级全量门」现在更容易触发 → 属于 fail-closed，补用例钉住。

## 验证

- 新增回归用例：工作区里放一个读不到目标的工具链测试，断言它进 tooling 车道（`-n0`、带快车道的用例筛选、没有 `--timeout=10`），不进快车道与 PIT 车道。改前的代码上这条用例失败。
- 只选中工具链测试时没有快车道；工具链车道的 junit 证据计入完整性报告；空工具链车道单独是合法结果，和空的快车道并存时仍升级全量门。
- 调度用例：四个静态检查都等工具链车道跑完才结束，证明它和 PIT 同时开始、排在静态检查之前，并带 `--junitxml`。
- `task harness-test`：188 passed。`task tooling-test`：285 passed。
- `task verify-push`（本分支，harness 改动走完整阶梯，尖端 `e677ce08b`）：退出码 0。快车道 18,511 passed / 17 skipped，harness 188 passed，工具链 285 passed，Web 单测 266 个文件通过，契约一致性 4 passed。第一次跑失败在 12 条包内用例的 10 秒超时（当时审查子代理与全量门并行，一分钟负载 39），用 `PYTEST_XDIST_AUTO_NUM_WORKERS=4 POLARS_MAX_THREADS=2` 重跑通过。
- 用修好的阶梯验证 local-165 批次①（高危，562 个测试文件、其中 17 个在 `tooling/` 下；借用本分支的 harness 代码跑那个 worktree）：退出码 0，279 秒。快车道 121 秒、工具链车道 147 秒、PIT 车道 279 秒都过。

## 风险

- 两条不限时车道各占一个工作进程，静态检查阶段从三路并行降为两路；阶梯总时长仍由 PIT 车道决定。
- 工具链车道与快车道可能短暂重叠（工具链车道里最慢的两条共约 40 秒）。快车道要等静态检查结束才开始，届时工具链车道通常已经跑完；PIT 车道本来就一直和快车道并存。
