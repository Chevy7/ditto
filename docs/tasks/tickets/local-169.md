# local-169 · `verify-push --full` 在空范围上是空跑，却报成功

- 标签：`ready-for-agent`
- 状态：开放（2026-12-19 源码核验：`pre_push.py` 已演进为 `tooling/agent_harness/runner.py` 且 `Taskfile.yml:139` 已补 `{{.CLI_ARGS}}` 参数转发，原第 2/3 点提示与传参已解决；但 **`tooling/agent_harness/runner.py:783` `verify_paths()` 仍在检查 `full` 前执行 `if not paths: return 0`**，导致游离发布检出或零 diff 上执行 `task verify-push -- --full` 依旧静默跳过全部检查并报退出码 0）
- 负责人：未认领
- 父票：无
- 关联：`local-166`、`local-163`
- Blocked by：无
- 创建：2026-12-10 · 更新：2026-12-19
- GitHub 同步：未同步；URL：无

## Problem Statement

发布检出是游离 HEAD，位置就是 `origin/main`。在它上面按发布配方跑 `task verify-push`，实际一条检查都没跑就退出码 0：

```
task: [verify-push] uv run --no-sync python -m tooling.agent_harness.pre_push --verify --full
pre-push: identity verified; scope 'none' owes no local verification
```

`--full` 的帮助写的是「with --verify, run the whole ladder instead of the affected one」，pre-push 的提示也写着「`task verify-push --full` runs every command above」。实际在 `pre_push.main()` 里，带 `--verify --full` 时仍然先按推送范围求计划：范围是空的（`merge-base HEAD origin/main` 就是 HEAD），`verification_commands("none", [])` 返回空，于是直接报「不欠任何验证」。整套阶梯 `_FULL_CHECK` 只在「历史缺失」和「文件模式异常」两种情况下才启用。

**后果**：发布配方里「建发布检出后跑 `task verify-push`」这一步，对一个新的发布检出是静默的空跑。退出码 0 会让人以为发布件验证过了。12-10 早上如果不是去读了输出，`7f221adc9` 就会带着一个「通过」的假象被切进正式环境。以前几次切换是不是也这样空跑过，没有核对。

**第二处**：pre-push 提示里的命令写法 `task verify-push --full` 在当前 Task 版本下直接失败——`--full` 被 Task 当成自己的参数，报 `unknown flag: --full`、退出码 2。要写成 `task verify-push -- --full` 才能传到任务里。

## What to build

1. `--verify --full` 时无条件跑整套阶梯，不看范围是不是空的（范围只用来选受影响的那一套）。补一条用例：游离检出、空范围、`--full` 必须列出并执行 `task check`、`task test-system`、`task pit`。
2. 空范围而不带 `--full` 时，提示里说明「没有改动，什么都没跑」，别只说「不欠验证」。
3. 提示里的命令改成能照抄运行的写法（`task verify-push -- --full`），或者在 Taskfile 里给 `verify-push` 加 `ignoreErrorCode`/参数转发，使 `--full` 不被 Task 吃掉；`tooling/agent_harness` 里钉提示文案的用例跟着改。
4. 发布配方（`docs/` 或记忆里）写明正确的跑法，并要求读输出里的「verify: task …」行，不能只看退出码。

## 当前的绕法（12-10 实跑通过）

给阶梯一个有意义的范围——正式环境现在跑的提交到发布提交：

```bash
PRE_COMMIT_FROM_REF=<正式环境当前的提交> task --dir <发布检出> verify-push -- --full
```

范围覆盖全部包时阶梯判为 `unknown`，欠 `task check`、`task test-system`、`task pit`，与完整阶梯一致。

## 验收

- 游离检出上 `task verify-push -- --full` 真的跑完整阶梯；空范围不带 `--full` 时输出里写明没跑任何检查。
- 提示里的命令可以照抄运行。
- `task harness-test`、`task tooling-test` 通过；改到 skill 路径或文档时按受影响阶梯升级。
