# local-149 · Paper 五日预验收证据哈希与已提交制品不符（既有失败）

- 标签：`ready-for-agent`
- 状态：两个问题当晚都有了答案，修复未开工。2026-12-07 晚在 main `c5f7778d7` 的检出上单独跑，同样失败，实际哈希与分支上相同，所以与 local-144、local-147 无关，是既有失败。维护者当晚答复「其他问题都按推荐」，定了顺序：先查「快车道为什么没有选到这个用例」，哈希漂移排在后面。查询已完成（见「调查记录」）：快车道没选到它是目录规则使然；漂移是内容变了，不是环境差异，归因到 main 上的 `ee2448dcb`。余下三件事：重新生成制品；覆盖洞怎么补（待维护者定）；两处过期的配套记录。**2026-12-10 上午维护者选「重新生成制品」（随 local-167 一起裁决），已在分支 `ci/local-167-inherited-reds` 的提交 `4923e0500` 做完**：生成器在隔离环境里重放（`ENVIRONMENT=testing`，各根目录与 `HOME` 指到 `/tmp`），157 个叶子变 12 处（5 个 `request_hash`、5 个 `reconciliation_checksum`、`evidence_hash`、`generated_at`），其余 145 处相同，结果仍是 PASS；新 `evidence_hash` 是 `sha256:3dd6bcea9e27c8653b8295715b19e95f6dc59a18344b6998b8013bc8b8a71aa7`，与上面记录的实际值一致。更新了制品、集成用例钉值、配套 `.md`（第 24 行哈希与新一段说明）；`manifests/Q4.json` 按仓库自己的 `build_gate_manifest` 重建后 `verify_gate_manifest` 通过。成因的两个事实已核实（`_request_hash` 把整个 `TradingRuleSet` 序列化进请求身份；`ee2448dcb` 给它加了 `delisting_first_session`），没有在旧代码上重算做二分。集成用例单独调用 1 passed（提交前与尖端上各一次）。**订正票面两处时间**：`Q4.json` 的条目停在 11-07，自 11-09 的 #757 起就过期（不是 11-18）；`.md` 第 24 行的哈希自 #791（11-09）起就过期。**余下：覆盖洞怎么补仍待维护者定**（三个做法见「调查记录」）；`manifests/Q6.json` 在本次改动前就校验失败（3 条过期，两条与本案无关），没动
- 负责人：未认领
- 父票：无（不属于当前研究基础建设计划的范围）
- 关联：[local-147](local-147.md)（查出处）
- Blocked by：无
- 创建：2026-12-07 · 更新：2026-12-07
- GitHub 同步：未同步；URL：无

## Problem Statement

`apps/backend/tests/integration/test_paper_five_day_preacceptance_integration.py` 重新生成 Paper 五日预验收的证据，与代码里写死的哈希和已提交的制品 `docs/evidence/personal-workstation/20260831-paper-five-day-preacceptance.json` 对照。2026-12-07 在本机失败：

- 期望的 `evidence_hash` 是 `sha256:93a5a9ad…54c48908`，实际得到 `sha256:3dd6bcea…bc8b8a71aa7`。断言在比对哈希的第一处就停了，后面与已提交制品的逐字段比对没有跑到。
- 失败发生在 local-147 的改动之前：把 local-147 的未提交改动暂存后，在分支 `codex/local-144-ex-ante-sizing` 的已提交树上单独跑，同样失败。
- 该分支相对 main `c5f7778d7` 没有改这个脚本、这份制品和 Paper 的执行代码。**main 上同样失败**：2026-12-07 在 main 的检出上单独跑这个用例，断言停在同一处，实际哈希同为 `sha256:3dd6bcea…bc8b8a71aa7`。环境差异还是漂移没有查。
- 与 Docker 无关。同一次运行里另一项失败依赖 Docker，项目目前忽略，不在本票。

## 调查记录（2026-12-07 晚，ZCode）

**为什么本地没选到它。** 票面原先写的「没有标记，按规则属于快车道」不成立。测试文件本身确实没有标记，但 `tooling/quality/pytest_layering.py:43-45` 把 `integration` 目录映射成 `integration` 加 `serial` 两个标记，由根 `conftest.py:8` 注册的插件对每个用例自动加上。于是：

| 入口 | 选择规则 | 结果 |
| --- | --- | --- |
| `task check` 里的 `test-fast` | `-m "<FAST>" --timeout=10`，含 `not serial`（`scripts/test.py:78-91`、`tooling/quality/test_selection.py:11-14`） | 反选 |
| `task pit` | `-m pit -n0`（`Taskfile.yml:72-79`） | 反选 |
| `task test-system` | 只启动 Playwright（`tooling/dev/system_tests.py:171-180`） | 不涉及 |
| `task test`（默认） | `-m "not snapshot and not sandbox_live"`（`scripts/test.py:95-97`） | 选中 |
| `task test -- --integration` | `-m "integration and not snapshot" -n 0` | 选中 |

`verify-push` 对未推送的分支只跑 `task check`、`task test-system`、`task pit`（`tooling/agent_harness/hook.py:1238-1261`），所以当晚退出码 0 与单跑失败并不矛盾：本地这三条命令都没有执行它，与超时、环境变量、夹具状态无关。

**远端 CI。** 快速门的 `backend-shards`（`.github/workflows/ci.yml:326`、`tooling/quality/test_shards.py:263-307`）会以串行道执行它；深度层不跑。按 2026-11-28 的记录，新仓库的 Actions 是关着的，当晚没有重新核对。

**是环境差异还是漂移：漂移。** 证据哈希只对 `deterministic` 字典取 sha256（`scripts/evidence/paper_five_day_preacceptance.py:377-399`），不覆盖环境变量、检出路径、时钟、随机数、代码版本和依赖版本。当晚直接运行生成器（worktree 的虚拟环境，`ENVIRONMENT=testing`，数据根指到临时目录），把输出与已提交的制品逐字段比对：

- 变了 12 处：5 个 `request_hash`、5 个 `reconciliation_checksum`、`evidence_hash`、`generated_at`。
- 其余 145 处全部相同，包括 `fill_id`、`ledger_event_id`、`ledger_hash`、`market_snapshot_hash`、各执行标识和全部 `checks`；结果仍是 `PASS`。
- 实际哈希 `sha256:3dd6bcea9e27c8653b8295715b19e95f6dc59a18344b6998b8013bc8b8a71aa7`，与失败时一致。

**归因（推断，形状吻合）。** `request_hash` 把整个 `TradingRuleSet` 对象序列化进去（`operate_paper_session.py:489-549`）。上一次重新生成是 2026-11-18 的 `edc54b27a`；此后进哈希的模块在 main 上只被一个提交改过：`ee2448dcb`（2026-12-05）给 `TradingRuleSet` 加了 `delisting_first_session` 字段（`ditto_kernel/trading.py:140`）。加一个带默认值的字段也会改变 5 个 `request_hash`，再带出 5 个 `reconciliation_checksum`，与实测的 12 处完全对上。本分支自己的提交只给 `MarketSnapshot` 加了字段，该对象不整份进哈希。制品此前已重新生成过 6 次，每次都是规则或费用的对象加了字段（`6d2c15d63`、11-09 的四次、`edc54b27a`），先例见 `docs/evidence/personal-workstation/20260831-paper-five-day-preacceptance.md:30-34`。

没有做的：没有在 `ee2448dcb` 之前的代码上重算来直接证实归因，只靠「唯一候选提交」和「差异形状」两条推断。

**覆盖洞（待维护者定）。** 本地的 `verify-push`、`task check`、`task ci` 都不执行 `apps/backend/tests/integration` 下的串行用例，这棵树只有 CI 分片兜底。Actions 关着的时候，这些用例没有任何入口在跑：当晚 PR #5 的验证就没有跑过其中与回测、Paper、研究相关的那些。可选的做法：

1. 维持现状。合并涉及执行、回测、绑定的 PR 之前，由 agent 手工跑一次后端集成目录，并写进该票的验证记录。
2. 打开新仓库的 Actions，由 CI 分片兜底。
3. 把后端串行集成本地并进 `verify-push`，每次推送多出相应时长。

**顺带发现的两处过期记录。** `docs/evidence/personal-workstation/manifests/Q4.json:8-12` 记的是 8990 字节、`3e82ca2e…`，实际是 8991 字节、`19a94ffe…`，自 11-18 起就过期，没有代码消费它。配套文档第 24 行引用的哈希还是更早的 `24b5fd20…`，11-18 那次没有更新文档。

## What to build

1. 重新生成制品并更新测试里的钉值，照 `edc54b27a` 的先例在配套文档补一段说明。行为字段没有变，变的只是 5 个 `request_hash`、5 个 `reconciliation_checksum` 和 `evidence_hash`，新内容仍然成立。
2. 一并修正上面两处过期的配套记录。
3. 覆盖洞按维护者的选择处理。

## 验收

- `task test -- --integration` 下该用例通过。
- 提交里写明哪些字段变了、为什么变。

## 关联记录

- 来由：local-147「实施记录 · 实施中查出的问题」。
