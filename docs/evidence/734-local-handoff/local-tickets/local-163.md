# local-163 · CI/CD 与测试效率优化（受影响范围阶梯）

- 标签：`in-progress`
- 状态：已合并。维护者 2026-12-09 06:30 指示「都合并」，三个 PR 按 #9 → #8 → #10 的顺序以 merge commit 合入 main（`b0e731cbd`）。合并前先在本地把三条分支拼成组合树（树 `06c54018a`）跑全量门，退出码 0；远端 main 的树哈希与它一致。余下待维护者定的事项见「待办」
- 负责人：ZCode（实施与评审）；合并经维护者当次授权
- 父票：无
- 关联：[ADR 0011](../../../adr/0011-ci-verification-scope.md)（2026-12-08 补充）、[local-149](local-149.md)（串行集成用例本地没有入口，回放与计时都会碰到）
- Blocked by：无
- 创建：2026-12-08 · 更新：2026-12-09
- GitHub 同步：实现已合并——[PR #9](https://github.com/Chevy7/ditto/pull/9)（`0b30f9882`）、[PR #8](https://github.com/Chevy7/ditto/pull/8)（`8b4fc546d`）、[PR #10](https://github.com/Chevy7/ditto/pull/10)（`b0e731cbd`）；远端分支未删

## Problem Statement

维护者 2026-12-08：「CI/CD 和测试相关效率实在太慢了，我要至少提升 100 倍，针对删减不会降低项目覆盖率和各类测试验证和功能保障层面，优化和精简现有测试和 CI/CD 环节代码」。

摸底（2026-12-08 下午读代码与仓库记录）：

- 本地 `task verify-push` 12.5–15.5 分钟。范围只选到「包」，按声明依赖的反向闭包取整棵测试树；静态检查串行。
- `task test-system` 18.7 分钟，39 条车道串行，遇错即停。
- CI 快速门历史中位数约 12 分钟，#538 之后没有实测。远端 Actions 目前是关闭的。
- `release.yml` 只在打 `v*` tag 时触发，仓库里没有这类 tag；CD 没有可优化的对象。

## 裁决（维护者，2026-12-08，均采纳推荐项）

1. 本地验证改成受影响范围：`task verify-push` 按模块级反向依赖选用例，PIT 与系统 e2e 也按受影响范围；静态检查只查改动文件和依赖方；`--full` 保留全量；用历史变更回放验证，漏了就退回全量。
2. PR 门禁合并前保持全量：18,511 个用例全跑，红线（PIT 证据、OpenAPI 一致性、覆盖率地板、gitleaks/OSV）一条不减；去重复收集、缩短合并尾部、合并多余 job。
3. 测试精简只做等价提速：慢用例改共享夹具；只删行为和断言完全等价的重复用例，逐条写进 PR；验收是逐文件行+分支覆盖不下降；PIT、资金账本、契约类用例不删。

## What to build

三个 PR，顺序推进，合并由维护者执行。

| PR | 分支 | 内容 | 状态 |
| --- | --- | --- | --- |
| A 无损提速 | `perf/a-lossless-suite-speed` | `task check` 两阶段并行；2 个慢 R3 套件纯数据/模板库夹具复用（AST 扫描 0 组可删重复用例；`loadgroup` 无收益未换） | 已合并 [PR #9](https://github.com/Chevy7/ditto/pull/9)（`0b30f9882`） |
| B 受影响范围阶梯 | `perf/b-affected-ladder` | 模块级导入图、`--full`、回放工具、ADR 0011 补充与文档 | 已合并 [PR #8](https://github.com/Chevy7/ditto/pull/8)（`8b4fc546d`） |
| C 系统测试与 CI 快速门 | `perf/c-system-and-ci-speed` | `system_tests.py --lane/--workers` 与有界并发（每车道独立端口 + 临时目录 `vite preview` + LPT 排序 + 按核数均分原生线程）；`ci.yml` job 去重、分片产物精简与压缩 | 已合并 [PR #10](https://github.com/Chevy7/ditto/pull/10)（`b0e731cbd`）；远端实测与刷新 `shard_durations.json` 需维护者打开 Actions |

### PR B 的选测规则（实现后的最终口径）

- 改动模块的全部（传递）导入方、改动过的测试、`conftest.py` 变动下的整棵子树。
- 导入子模块会先执行祖先包，所以改一个包的 `__init__.py` 选中所有导入它子模块的测试。
- 测试以字符串指名的模块或文件（`runpy.run_path("scripts/test.py")`、`"-m", "tooling.x"`）、测试在另起的 Python 进程里 import 的模块，都算依赖。
- 读不到目标的动态导入，或另起进程时 `-m`/`-c` 后面跟的是变量：测试侧每次常选（当前 7 个文件）；生产侧被改动触及时退回全量门（当前 0 个生产文件）。
- 非代码输入（SQL/schema/fixture）无条件放大到整棵 owner 测试树。
- Web `apps/web/src` 改动按 dependency-cruiser 的依赖图选单测。`vitest related` 在这个多项目配置下找不到任何测试（vitest 4.1.12 实测），配 `--passWithNoTests` 会静默通过，所以没有用它。
- 退回全量：根配置、`config/`、`scripts/`、包清单、文件模式异常、缺历史、未知路径。

### 实测中纠正的计划假设

- `type-all --clean` 去掉没有收益：basedpyright 1.39.9 没有增量缓存，每次都是全量（整仓约 36 秒，单文件约 1.4 秒）。
- 905 秒的 `test_planning_process_unit.py` 根因在被测的生产代码：每次预检重新封印一份 96 个月的协议（`_validated_month_closure` 一个文件里跑 8,798 次），测试侧的构造只占 2.2 秒里的 0.07 秒。改共享夹具不会快，没有改。
- Web 里重复的 lint 只有 1.8 秒，没有改。
- `tsc -b` 在这组 `noEmit` 项目上每次都判定过期（「output file 'src/bootstrap-failure.js' does not exist」），每次全量约 30 秒；把 `noEmit` 直接写进各项目配置也不变（TypeScript 6.0.3 实测）。Web 一侧的下限因此是约 33 秒，没有被这次优化解决。

## 验收与实测

### 选测的证据（2026-12-08 晚，提交 `3b2f79098`）

- **回放**（`python -m tooling.agent_harness.replay --since <sha> [--limit N]`）：只凭源码改动的导入关系去够作者同提交改过的测试文件。阶梯本来就会跑改动过的测试，所以最初那版「作者改过的测试都在选中集合里」恒为真，证明不了什么，评审指出后改掉。
  - 最近 30 个改了后端源码的已合并提交：215 个改过的测试文件，导入图全部够到；17 个受影响范围、13 个完整阶梯（都是碰了 `config/` 或根配置）。
  - 再往前一共 69 个：360 个改过的测试文件里 3 个够不到。逐个核过：这 3 个在父提交的源码上本来就是红的（旧测试在父源码上也失败），那几个提交只是把过期的断言改对，不是选测漏掉的依赖。
  - 第一次宽回放够不到 4 个，其中 `c68ccabf2` 的 e2e 测试是真的漏：它靠 `apps/backend/tests/e2e/conftest.py` 间接依赖改动模块。已补「测试依赖其各级 `conftest.py` 所导入的模块」。
- **逆向验证**（临时脚本，不入库）：24 个修复提交，把作者改过的测试放到父提交的生产源码上跑。作者测试确实会失败的 3 个（`bfb693103`、`5112c5328`、`8940a628c`），选中集合全部覆盖；其余提交的作者测试在父源码上也通过，分不出。24 个提交的改动测试全部在选中集合内。
- 选中量随规则补全而变大：30 个提交的中位数 264 → 341（祖先包）→ 更高；69 个提交的中位数 531、最大 1,147（全仓 1,432 个测试文件）。原因是包级 `conftest.py` 导入大量生产代码，那些模块一改，整棵包的测试都受影响，这与旧的包级阶梯在这类模块上一致。

（计时数字在机器负载下降后补；其他会话把负载压到 20–58 时测得的值不作为基线。粗测见下。）

- 负载 5–11 时的粗测（旧调度，仅看量级）：小改动 10 个测试路径 50–56 秒，中等改动 345 个 336 秒，大改动 935 个 412 秒；对比原来 12.5–15.5 分钟。这几组里快车道各有负载造成的 10 秒假超时。新调度（静态检查与 PIT 同时起、快车道等静态检查）预计中等改动约 220 秒。

## PR C 实测与待办

### 第三轴审查（2026-12-08 晚，1 error + 2 warning，已全部修复并补回归测试）

- **中断泄漏（error）**：`ThreadPoolExecutor` 退出时不取消排队车道，在跑的 Playwright 吞掉非零退出，第二次 Ctrl-C 或 SIGTERM 会在车道还活着时删临时目录并留下孤儿进程组。修法：取消事件 + `shutdown(cancel_futures=True)`；登记每个托管进程，中断时先全部停掉再收拢线程；SIGTERM 走 Ctrl-C 同一路径，退出码 130。
- **真实演练才抓到的缺口**：单测用假对象通过了，但真实演练里 Playwright 子进程在捕获模式下没有登记，SIGTERM 后 70 秒以上不退出，要手工结束。修法：捕获模式的子进程也走托管启动并登记。修复后同一演练（4 个夹具 API + 3 个 Vite + 3 个 Playwright 共 28 个进程在跑）14 秒内以 130 退出，零遗留进程、零遗留临时目录。
- **端口竞态（warning）**：`service_ports(0, 0)` 探测后立即关闭，到服务绑定前有 5–20 秒窗口。修法：服务启动失败且端口确已被别的进程占住时，该车道换端口重试（最多 3 次）；其他启动失败不重试。
- **并发抢核（warning）**：LPT 把四个最重的 Polars 夹具放在同一时刻起跑。实测一刀切 `POLARS_MAX_THREADS=1` 把十年车道从 125.3s 拖到 142.8s，所以改成按核数均分（本机 8 核 4 路 = 每路 2 线程），默认并发 `min(4, cpu_count // 2)`；夹具 API 就绪期限由串行时期的 30s 改为主车道同等的 60s。Playwright 全局超时与各 spec 的断言超时没动。

### `task test-system` 实测（同机，macOS ARM64 8 核，共享机）

| 配置 | 起跑时 1 分钟负载 | 墙钟 | 结果 |
| --- | ---: | ---: | --- |
| 串行基线（main `105ad08a8`，39 spec） | — | 18.7 分钟 | 39 spec 通过 |
| 并发 4 路，LPT 重排前 | 4.0 | 380.9s | 32/32 车道通过 |
| 并发 4 路，LPT 重排 + 线程均分（就绪期限仍 30s） | 11.5 | 457.2s | 31/32；`backtest-distributions` 夹具就绪 30s 超时 |
| 并发 4 路，最终代码 `836ed184e`（就绪期限 60s） | 6.6 | 395.7s | 32/32 车道通过，无重试 |

第三行起跑时负载是第二行的近三倍（其他会话的重活），不构成同负载对比；那一行暴露的就绪超时正是上条的修法。第四行在夜链进程退出后起跑，32 条车道合计 1,183.4 秒；扣掉主车道 85.3 秒后夹具车道合计 1,098.1 秒，4 路的理想下限是 274.5 秒，实际约 283 秒（按 395.7 − 85.3 − 约 27 秒 Web 构建推算，这一轮的构建时长没有单独计时）。单车道复现 `task test-system -- --lane backtest-nav`：车道 17.0s（含首次 Web 构建 44.3s）。

### 全量门（`verify-push`）

- 21:15 与 22:30 两轮都 exit 201：各 2 条 `test_planning_process_unit.py` 用例撞快车道 10 秒硬顶（18,509 通过）；22:30 那轮的 2 条单独串行重跑 2 passed in 7.5s。当时夜链 `prefect.engine` 还在跑（21:55–22:57），8 个 xdist 工作进程挤在剩余的核里。
- 第三轮（22:57:35–23:08:53，夜链进程已退出）：`PYTEST_XDIST_AUTO_NUM_WORKERS=4 POLARS_MAX_THREADS=2 task verify-push` **退出码 0**；快车道 18,511 通过、17 跳过（235.7s，8 个工作进程时 256–266s），harness 148 通过 + 116 subtests，tooling-test 285 通过。用例范围与 10 秒硬顶不变，先例是 local-078 终检的 `-n 6` + `POLARS_MAX_THREADS=2`。
- 与 PR #8、PR #9 分支的只读试合并（`git merge-tree`）均无冲突；PR C 的 `toolchain.md` 实测小节放在 2026-09-27 基线小节末尾，避开 PR B 追加小节的锚点。
- 日志：`/tmp/ditto-perf/night-gates-v3.log`、`pr-c-final-system2.log`（`/tmp` 文件 macOS 三天会清）。

### 合并记录（2026-12-09）

- 三个分支各自单独过了全量门，合到一起的组合没验过，而它们改的正是阶梯本身，所以合并前先用 `git merge-tree` / `git commit-tree` 在本地按 #9 → #8 → #10 的顺序拼出组合树（只读，不走钩子，不推），在这棵树上跑 `PYTEST_XDIST_AUTO_NUM_WORKERS=4 POLARS_MAX_THREADS=2 task verify-push`：06:35:58–06:47:24 退出码 0。新阶梯对根配置改动欠 `task check` 加 `task test-system`：`task check` 通过（快车道 18,511 通过、17 跳过，143.1s；harness 185 通过 + 116 subtests；tooling-test 285 通过；契约 conformance 4 通过），`task test-system` 32/32 车道通过、346.5s。
- 远端按同样顺序、每次钉住验过的分支尖端合并（`gh pr merge --merge --match-head-commit`）。合并后 `origin/main` 的树哈希与本地验过的组合树一致（`06c54018aa8b7b063e39df908b90aa65ec05a700`）。
- 清理：移除 worktree `.worktrees/local-152-business-time`，删除本地分支 `tmp/combined-verify` 与三条 `perf/*`，删除 `/tmp/ditto-perf`。远端的三条 head 分支没有删。
- 主检出的 `main` 没有动：它落后 `origin/main` 39 个提交，工作区有未提交改动；未跟踪的 `docs/adr/0020-point-in-time-by-business-time-only.md` 与远端那份内容不同，拉取时会被它挡住。

### 待办

- 待维护者定：9 个回测 spec 内部有 60s 断言却沿用 30s 的 Playwright 超时，是既有口径；并发会不会让这些断言更容易撞 30s，要等 4 vCPU runner 上的实测（需要打开 Actions）。按推荐暂不改。
- 远端 CI 时长与 `shard_durations.json` 刷新需要维护者打开 Actions。
- 2026-12-08 夜链（维护者问起时只读看了 worker 日志，未查成因）：日度摄取 `bold-giraffe` 22:40:51 失败，`pledge_ratio(EMPTY_DATA_UNEXPECTED/transient)`；收盘发布 `closed-a-share-history` 22:55:37 完成；ETF 图表历史准备 `vociferous-groundhog` 22:56:47 失败，`ETF chart end requires one complete market quote receipt`。是否立票待维护者定。

## 关联记录

- 待维护者定：是否考虑运行时依赖图（一种缓存）；是否授权优化生产代码的重复校验；本地票 136–163 是否入库。
