# Ditto Agent Harness

根 `AGENTS.md`、近端指引与 `.agents/skills/` 提供跨宿主规则。自 2026-12-26 起 Ditto 不注册 Agent 事件回调。质量检查在 Git 三阶段、显式 Task 和 CI 执行。历史[调研](../research/agent-hooks-best-practices.md)与当前[决策](../adr/0023-delivery-reliability-closure-and-merge-freeze-retirement.md)分别保留。

## 结构与事实源

```text
AGENTS.md                    跨宿主共享根指令
packages/*/AGENTS.md         包级约束
.agents/skills/              Skills 唯一编辑源
tooling/agent_harness/       验证、选测和测试
  policy.py                  Git 变更分类、组合义务并集与本地 JSONL 遥测
  impact_scope.py            原生 tach Python 影响图（含 __init__.py 子模块闭包与内容校验图缓存）与 Web depcruise 影响范围
  full_check.py              三阶段本地全量编排（十秒纯静态屏障、统一并发预算测试池与精确 nodeid 差集去重）
  runner.py                  check-changed、pre-push 与 verify-push 阶梯执行器
  shadow_receipt.py          闭合输入影子验证收据记录器（只记录不跳步）
  lease.py                   common-dir 单写者 lease
tooling/ci/                  双层 CI 选择器（ci.py）、主干证据（main_evidence.py）、跨 attempt 制品选片（attempt_artifacts.py）、macOS 发行证明与活跃日巡检（macos_platform_proof.py）、单源饥饿诊断（platform_smoke_diagnosis.py）、Linux 浏览器依赖校验（playwright_linux_deps.py）与系统 E2E 分组校验（system_e2e_groups.py）
```

`tach.toml` 是依赖边界机器事实源（由 `tooling/quality/tach_check.py` 与 `tooling/quality/package_hygiene.py` 协同执行）。Task tasks、Ruff、Astral `ty`、pytest 和 CI 执行质量规则；Markdown 只保留路由、风险和不变量。

## Skills

项目维护三项按需加载的领域技能（唯一编辑源为 `.agents/skills/`，注册于 `.agents/skills/registry.toml`）：

- `ditto-pit-safety`（`backend`）：`QueryClock` 业务时间可见性、半开版本区间、滚动/as-of join 与未来哨兵测试；
- `ditto-contract-pipeline`（`cross-stack`）：FastAPI → 无副作用 OpenAPI snapshot → Redocly/`oasdiff` → `openapi-typescript` / `operation-contracts` → typed transport/adapter 与 integrator 单写 lease 协奏；
- `ditto-data-lake`（`backend`）：五域存储与三纯净 SQLite（`workstation` / `reference` / `catalog`，[ADR 0024](../adr/0024-five-domain-storage-layout-three-sqlite-and-metadata-retirement.md)）、声明式数据湖四波次摄取、APScheduler 3.11 休眠补跑、分级 DQ 隔离、`PRAGMA user_version` 迁移、分级核心热备与三账户单事件溯源账本不变量。

API 兼容规则见 [OpenAPI 文档](../../contracts/openapi/README.md)，架构和测试规则由根 AGENTS 路由；
产品、设计和页面合同由 [Web AGENTS](../../apps/web/AGENTS.md) 按任务路由。
Web 校验与生成辅助脚本位于 `apps/web/scripts/`（如 `generate-route-tree.mjs`、`related-unit-tests.mjs`、`audit-route-coverage.mjs`、`verify-web-shards.mjs`、`summarize-web-shard-failures.mjs`、`export-tokens.ts`），与 Node 24 / pnpm 10 依赖一起运行。

编辑 `.agents/skills`、`AGENTS.md` 或策略路径后运行：

```bash
task harness-check
```

项目技能直接由宿主从 `.agents/skills` 发现，不维护镜像。每个宿主的发现与实际调用分开验证。
validator 按 [Agent Skills 开放规范](https://agentskills.io/specification)核查名称与描述，仓库将正文精简建议落实为 `SKILL.md` 少于 500 行的校验。另核查根、应用、契约及能力包的 `AGENTS.md`、`CONTEXT.md`、`docs/engineering/{agent-harness,toolchain,testing}.md`、`.agents/skills/**/*.md` 的仓内链接/章节锚点以及 `policy.py` 高风险路径列表全部存活。

## 编辑与显式验证

从实际工作树核对根和近端指引，按任务读取技能。操作前确认目录、分支、授权、原件和恢复路径。执行命令前没有项目级危险命令或包管理器拦截。编辑之间不自动格式化。会话结束时没有项目脏树提醒或自动续跑。第三方插件、编辑器、上级工作树及受管策略分别核查来源，保留本机信任和会话设置。

按需显式运行测试。提交前[整理本批文件](toolchain.md#提交前整理)，复核混合归属并在有待提交差异时执行下方检查。验证失败可加 `-- --format json` 获取摘要和复现命令。`runner.py` 将阶段耗时、候选身份、首错及选测比例等允许字段写入本地限量日志 `.cache/ditto-agent-harness/telemetry.jsonl`。可用 `DITTO_HARNESS_TELEMETRY=0` 关闭。

`task check-changed` 实查工作区的暂存、未暂存、未跟踪、删除和改名两侧，并核对当前受保护差异的
[单写者身份](#integrator-单写者-lease)。Git pre-push 核对推送身份和范围。两者误传 `--dry-run` 均以用法错误退出。

只有 `task verify-push -- --dry-run --base <基线SHA>` 提供[计划预览](../../tooling/agent_harness/runner.py)，
加 `--format json` 可读步骤、触发路径和升级原因。与实跑一样，取基线和 HEAD 的共同祖先至 HEAD
的差异与当前工作区并集，按[整体分类](../../tooling/agent_harness/policy.py)选路。末次提交仅补文档也须保留
之前的跨栈责任。钩子的跳过设置不影响显式推送验证。显式非法基线会失败。预览不会启动验证、签发成功收据或追认写入。
送审实跑按[交付约定](development-workflow.md#提交审查与交付)在干净工作树执行。

- 所选范围无差异时默认零步骤。显式 `--full` 仍执行完整阶梯，预览时列出全部步骤。
- 普通文档：无强制本地验证；链接由 security workflow 每周 lychee 作业兜底。
- `skills` 包括项目技能文本和元数据、各级 `AGENTS.md` 及指定工程文档。普通 `100644` 文件仅累加 `harness_validate`（运行 `task harness-validate`，检查结构、仓内链接与锚点）。
- **组合式验证义务单调并集（local-229 V2）**：`policy.compute_obligations` 按路径逐项累加原子义务集合（`backend_affected` / `web_affected` / `harness_validate` / `tooling_tests` / `contract_gate` / `pit_gate` / `system_e2e` / `full_check_escalation`），满足 $\text{Obligations}(A \cup B) \supseteq \text{Obligations}(A) \cup \text{Obligations}(B)$。代码改动同时更新普通 `AGENTS.md` 或技能文本时仅正交追加 `harness-validate` 而不再引爆 `root` 全栈检查；若同时触及契约/高危路径与未知/根级路径，既触发 `full_check_escalation` 也绝不丢失 `contract_gate`、`pit_gate` 或 `system_e2e`。`--dry-run` 同步展示 `obligations`、`trigger_paths` 与 `escalation_reasons`。
- `root`、`harness` 和 `unknown` 默认运行 `task check`（拆分为十秒级纯静态 Fail-Fast 阶段 `task check-static` 与受控并发预算的 `task check-tests`），其中包含 `task harness-check`。
- 仅测试：改动的测试、导入它的测试与整棵所属测试树（改的是 `conftest.py` 时），整仓
  Ruff format-check/lint，以及这些测试文件的类型检查。
- Web `apps/web/DESIGN.md` 与 `apps/web/PRODUCT.md` 是产品/设计权威源，改动时归入 `web` 范围触发只读 `web-static-check` + `web-test`（含 WCAG 对比度与令牌导出校验）；普通 `docs` 阅读说明保留轻量路径。
- 归入 `web` 范围的 `apps/web/src` 改动使用只读 `routes:check`（确定性内容比对，零磁盘写入）、环境检查、lint、类型、产品/令牌/架构审计，以及按 dependency-cruiser
  依赖图选出的单测（`vitest run <文件>`，在静态检查结束后执行）；
  触及 `apps/web/src/routes/`、文件不在依赖图里或巡航失败时回退至只读 `task web-static-check`（内含 `web-type-check` → `routes:check && tsc -b`，绝不暗改 `routeTree.gen.ts`）+ `task web-test`。
- 后端生产代码与测试：按**模块级导入闭包**选测试（`tooling/agent_harness/impact_scope.py`，基于原生 Rust `tach.extension.DependentMap`）——
  改动模块的全部（传递）导入方（含测试树内经 `conftest.py` `sys.path` 导入的辅助模块）、
  CPython 父包初始化语义下 `pkg/__init__.py` 对应的全部子模块消费者并集（零入度叶模块精确收敛而不误炸整包，已删/改名路径自动计算基线+候选双侧图闭包）、
  改动过的测试、`conftest.py` 变动下的整棵子树，以及测试的各级 `conftest.py`（含仓库根
  `conftest.py`）所导入的模块和测试以字符串指名（路径、模块名）或在另起的 Python 进程里
  import 的模块；非代码输入
  （SQL/schema/fixture）按路径归属放大到整棵 owner 测试树。模块依赖图在构建时对大小写不敏感文件系统（如 macOS APFS 下 `Account.py` 与 `account.py` 同 inode 别名）按规范磁盘路径与所属包 `__init__.py` 双向合流反向依赖，结果经全量文件内容/模式/未跟踪文件与配置 SHA-256、载荷校验和（`payload_sha256`）及全集引用一致性（`dependents` 键值与派生索引均受 `files` 封闭约束）缓存于 `.cache/ditto-agent-harness/impact_graph_cache.json`（同机 ABBA 配对实测冷建 `10.28s–11.00s` → 热命中 `0.18s–0.19s`，单字节篡改、载荷损坏或新增未跟踪文件即刻失效冷建）。选中文件做**单次合并**的
  `--fast` 调用（10s/用例硬顶，表达式单源维护于 `tooling/quality/test_selection.py`，触及生产源码时同步输出本地 PR 改动行覆盖率预览），
  带 `pit` 标记的选中文件另跑快车道之外的 PIT 用例（`-n0`）；`tooling/` 下的选中测试不在
  pytest 默认收集范围内，另走一条串行、不限时的工具链车道（用例范围等于快车道加 PIT 两条车道
  会选的集合，一个用例都没选中时是合法结果）。静态检查：整仓 lint/format、
  全量类型检查（`task type-all`，Astral `ty` 单次全仓 ~1.7s）与 `task arch-check`（仅测文件改动跳过 `arch-check`）。先并发完成静态检查阶段（任一静态失败立即 fail-fast，不启动测试车道），再并发执行测试车道（快车道、PIT 与工具链车道）；结尾汇总各步耗时。执行完整性与统一 JUnit 证据证明：所有通过的测试车道均调用与远端 CI 共用的 `tooling.quality.required_suite_evidence.verify_junit_report`，严格拒绝空测试报告、必测项（PIT 与契约）被跳过以及重复必测掩盖缺项；快车道一个用例都没选中（退出码 5）时升级 `task check`（PIT/tooling 车道退出码 5 不屏蔽快车道核验）。
- 读不到目标的动态导入或另起进程的代码：测试侧每次常选；生产侧被改动触及时 fail closed。
  工作区任意 Python 文件不可读或不可解析时同样 fail closed。
- `contract`、`contract-high-risk` 和 `cross-stack` 在 `task check` 之外运行 `task test-system`。默认走 `task check` 的范围若含根目录 `tests/` 下的文件，也会追加系统测试。高危路径通过 `task check -- --include-pit` 在第二阶段以精确 `nodeid` 差集完成零重复 PIT 验收。
- `task check` 与 `task web-quality` 都会调用路由生成器。只读核对路由用 `pnpm --dir apps/web run routes:check`。新工作树可能缺少被 Git 忽略的路由树，按[路由检查指引](../../.agents/skills/ditto-contract-pipeline/references/pipeline-checklist.md#route-freshness)处理。
- 根配置、Harness 实现、契约和跨栈改动开 PR 前显式运行 `task verify-push -- --full`（显式指定 `--base <ref>` 时自动透传至第二阶段，非法 `--base` fail-closed 阻断），按三阶段顺序执行 `task check-static`（十秒纯静态屏障）、`task check-tests -- --include-pit`（受控总并发预算 + 不相交前置串行 JUnit 与快车道同候选精确 `nodeid` 证据差集去重，仅补跑未通过的 PIT/契约节点并经 `required_suite_evidence` 核验零遗漏与零异常空集）与 `task test-system`（消费同一本地并发预算，自动安全复用同候选输入及除 `ditto-runtime-config.json` 外全树文件清单校验一致的 `apps/web/dist`）。
  回放验收：`python -m tooling.agent_harness.replay --since <sha>`，只凭源码改动的导入关系
  去够作者同提交改过的测试文件，够不到的逐个报告并以非零退出。

显式验证失败返回非零退出码。最终答复必须报告实际执行的检查和失败；
没有提示不能证明通过。普通讨论和只读任务不应因已有改动自动运行全库门禁。

**影子模式闭合输入验证收据（只读观察阶段）**：`tooling/agent_harness/shadow_receipt.py`
在本地验证运行前后按实际执行步骤推导闭合输入集（全量受管/未跟踪源码、测试、`routeTree.gen.ts`、
跨目录系统测试夹具种子、监督脚本、契约/配置/工作流/文档/锁文件、行为环境变量白名单、
平台/已安装工具版本与本地/UTC/上海三时区业务日历日）执行双重内容摘要核验，向
`.cache/ditto-agent-harness/shadow_receipts.jsonl` 仅记录逐步命中归因、全部已观测轮次（含 `miss`、`hit`、`false_positive` 及 `>1 MB` 日志轮转归档入 `shadow_receipt_state.json["archived_totals"]` 的历史记录）累计哈希开销（`total_hashing_overhead_ms`）、
全成本净关键路径省时（`net_critical_path_saved_ms = potential_saved_ms - total_hashing_overhead_ms`，允许为负数，不截断为 `0`）、
连续成功代码候选链（`consecutive_passing_candidates`，遇到任何非用户中断 `aborted` 的真实执行失败或差异失效即归零重计）与假阳性审计事件（可通过 `python -m tooling.agent_harness.shadow_receipt summary`
查看，`DITTO_HARNESS_SHADOW_RECEIPTS=0` 可关闭；远端 CI 存在任意非空 `CI`/`GITHUB_ACTIONS`
时自动禁用；起始/结束双哈希本身不覆盖运行中途篡改后又还原的 ABA 窗口，且当 `task test-system` 在新 `HEAD` SHA 上原位重编 `apps/web/dist` 时会因前后产物摘要变化记为 `mid_run_mutation` 而不缓存收据）。当前阶段
`EXECUTION_SKIP_ENABLED = False`，**绝不跳过任何实际测试执行**（`local-230` 工作树 7 次完整 `--full` 实测为 `0` 命中、`7` 未命中、`total_hashing_overhead_ms = 10,578ms`、`net_critical_path_saved_ms = -10,578ms`）；正常终止但出现任何一次
“启动前预测命中而实跑失败”或持久化状态/日志损坏时，立即落盘独立不可压缩哨兵文件并永久标记
`scheme_invalidated` fail-closed；是否开放本地同候选复核放行需在同时满足 `consecutive_passing_candidates >= 30`、`code_hits > 0`（非 `skills` 代码域确认命中 `> 0`）、`net_critical_path_saved_ms > 0`、零假阳性且未失效后，经维护者二次明确授权。

## Integrator 单写者 Lease

以下路径只能由当前 integrator worktree 写入：

- `contracts/**` 与 `apps/web/src/api/generated/**`；
- 根 `pnpm-lock.yaml`、`uv.lock`；
- 非 `docs/**` 的 migration 目录或 `migration_*` 源文件；
- `.redocly.yaml`、`tooling/contracts/**`、Web OpenAPI/routeTree/design-token 生成器脚本及其受管输出（`apps/web/src/routeTree.gen.ts`、`apps/web/dist/tokens/**`）。

共享 lease 与原子 guard 位于 Git common-dir，因此同一仓库的所有 worktree 共享协作授权；元数据更新使用 OS 文件锁；owner/task/worktree/lease ID/acquired/expiry 的本地 identity 位于各自 git-dir，
不会在 worktree 间共享。活动 lease 冲突、身份缺失、metadata 损坏或已过期都会
fail closed；格式正确的过期 lease 可由新 integrator 原子回收。TTL 最大四小时。

OS 锁只保护 lease 元数据更新，进程退出后释放；不把操作前授权描述为业务写入全程互斥。
升级 guard 实现前停止所有旧版 lease writer，并在所有参与 worktree 更新实现。旧版 `.guard`
目录存在时新实现拒绝迁移；确认没有存活 writer 后再人工处理遗留目录。不要同时运行两版 guard。

```bash
task integrator-lease -- acquire \
  --owner <agent-id> --task <canonical-task> --ttl-seconds 1800
task integrator-lease -- status
```

1. 先在实际目标工作树执行 `git rev-parse --show-toplevel` 与 `task integrator-lease -- status`。已有他人持有或身份存疑时，停止相关写入，保留双方差异，交实际持有人处理。
2. 领取后记录 `owner`、`task`、`lease_id` 和期限。写入前、长操作后和释放前核对状态。须同时满足 `active`、`owned_by_this_worktree` 为真，共享记录与本地身份中的工作树、持有人、任务、ID、领取及到期时刻一致。命令退出码为零也可能表示没有持有人。
3. 覆盖生成、检查和最终差异复核。中途失效时先停，确认并发改动与恢复依据，再按原规则重领、重验。有权属冲突或无原件恢复依据时保护现场。续期中断造成两份记录不同时，保留现场，不凭旧 ID 放行。原共享记录到期后再核对并重领。普通路径无需领取。
4. 仍有变更时运行 `task check-changed`，变更后重新核验。最终核对身份后用 `task integrator-lease -- release` 释放。

该检查对暂存、未暂存、未跟踪、删除和改名两端可见的受保护差异校验当前身份。没有写前拦截，不能证明历史写入者，也看不到仅在提交历史、被忽略或已经还原的操作。单独保留写入证据。pre-push、`verify-push` 与 CI 不追认本机 lease。

## Policy 回归

`tests/test_policy.py` 覆盖 Git 差异、模式、分类、受管文档、验证命令、空密钥环与遥测。`test_affected_ladder.py` 验证选测与推送范围，`test_lease.py` 验证多工作树授权，`test_validation.py` 验证指引、技能和工具链。`test_shadow_receipt.py` 验证输入失效且不跳测。真实 Agent 效果仍需实际任务证据。

### 轨迹评测与增量回放定性（2026-12-16 冻结为按需工具）

[scripts/evals/](../../scripts/evals/README.md)（6 题零泄题本地轨迹评测）与 `tooling/agent_harness/replay.py`（历史提交增量选测回放）均已完成防作弊与口径收口，自 **2026-12-16 起正式定性为冻结态按需诊断工具（on-demand / maintenance-only）**，不再作为常规工程迭代项持续投入，主线精力全面回归数据补齐、因子研究、策略回测与实盘/Paper 工作流：

- **明确不做**：不接入 PR/定时 CI 门禁，不扩充题库，不随每个 PR 滚动评测基线，不再为评测框架本身追加新特性或榜单系统。
- **`scripts/evals/` 使用与再评估条件**：仅在**切换主力大模型、对比外部 Agent CLI 或大幅改写 `AGENTS.md` / `.agents/skills/`** 时按需运行一次 `skills-on` vs `skills-off` 盲测对照；仅当某类业务高危 Bug（如新的资金、撮合或 PIT 口径错误）被 Agent 连续复发 2–3 次时，才考虑顺手补 1 道回归题。
- **`replay.py` 使用与再评估条件**：日常零维护保留；待后续正常业务开发积累 20–30 个非重构提交后按需执行一次 `--limit 30` 核查真实增量命中率，未出现明显漏测或高频回退全量时不调优 `impact_scope.py`。

## 分支保护

`main` 由 GitHub 服务端 ruleset `ditto-main` 强制保护（[ADR 0023](../adr/0023-delivery-reliability-closure-and-merge-freeze-retirement.md)）：要求通过 PR 合入（单人维护 `required_approving_review_count: 0`、`dismiss_stale_reviews_on_push: false`）、必需状态检查 `CI gate` 与 `Deep CI gate`（`strict_required_status_checks_policy: true`，`integration_id: 15368` 钉死 GitHub Actions）、阻断 force push（`non_fast_forward`）与删除（`deletion`）并要求线性历史（`required_linear_history`）；`bypass_actors: []`（零常驻豁免）——「限制 direct push」由 require PR 加空 bypass 隐含覆盖。紧急故障时仅允许仓库管理员临时编辑 `ditto-main` ruleset（所有修改自动记入 GitHub Ruleset History 不可篡改审计日志）并在恢复后立即还原。「不在 main 直接 commit/push、不 force push」由该 ruleset 在服务端强制，本地 pre-commit 提供主干提交反馈。仓库级 rulesets API 没有 description 字段，留痕与预期变更要求以本节及 [Actions 治理](../../.github/workflows/README.md) 为事实源。

对 live rulesets API 形状的机器断言（`branch_protection.py`）已随 2026-09 harness
分层退役（#156）：GitHub 服务端强制已是唯一权威，CI 断言只增加 live API 脆性；
ruleset 的预期形状以上段文字为准。

## 本地与 CI 的验证分工

提交时按[工具链](toolchain.md#提交前整理)检查暂存内容。重检查由显式 `check-changed`、`verify-push` 和 CI 承担。
普通 Markdown/RST 走文档范围；根与包级 `AGENTS.md`（`**/AGENTS.md`）归入 `skills` 范围并在本地与 CI 执行 `task harness-validate`（含仓内链接与章节锚点保活）；可执行文件、符号链接、模式变化、
schema、脚本和配置仍保守分类。产品与设计源 `apps/web/{DESIGN,PRODUCT}.md` 保留 Web 静态与单测检查。
文档 freshness 审计已随 `web-manifest-check` 退役（2026-09-13 工程审计,#159）。

PR 复用 changed-scope 并行选择快速门（`CI gate`）与适用深度门（`Deep CI gate`）；仅 skill 文本或 `AGENTS.md` 选择 `skill-validation`（执行 `harness-validate`），`Deep CI gate` 快速放行；普通 `main` push 已取消默认 `macos-15` 排队（托管 macOS 收敛至 `platform-macos.yml` 活跃日增量巡检/按需/`release.yml` 同精确 SHA 硬门禁与 `deep-ci.yml` 周度全量巡检）。根配置、共享工具和未知范围选择完整检查。
主分支和定期 CI 执行全套类型、行为、边界、平台、安全与制品验证。
每周 mutation 证据任务已退役（2026-09-14 工程审计,#169）；发布仍要求对应提交完整 CI 与发布制品身份验证；Web/API 兼容继续遵守单提交 `apiContractSha256`
[精确身份策略](../../contracts/openapi/README.md)。
稳定 CI gate 始终运行，显式区分不适用与失败导致的跳过，缺失结果不会通过。

## 维护规则

- **冻结 `tooling/` 功能边界（`local-228` `Z6` 封板）**：`tooling/{agent_harness,ci,contracts,dev,quality,release}` 自研工具链已达功能闭环，正式进入**维护冻结态（feature-frozen / maintenance-only）**——严禁扩建新的自研 Harness 子系统、跳步收据执行引擎、自定义测试运行器或元框架；仅允许随业务模块路径迁移同步路径映射、修复明确缺陷，以及在既有 `package_hygiene.py` / `frontend_gates.mjs` 内维护窄静态 AST 断言。
- 不新增通用 planning/debugging/review/worktree/subagent skill；使用宿主原生能力。
- 新 skill 必须解决 Ditto 特有知识或可复用流程，保留标准 `name`/`description`，可选 metadata 不设仓库私有格式门。
- `docs/archive`、`docs/plans/archive` 等历史目录不参加活跃 workflow 依赖扫描。
- 分开记录配置校验、技能发现、规则注入与真实行为。没有项目事件不代表宿主没有其他来源的回调。

## 验收

```bash
task harness-check
task check
task ci
git diff --check
task pre-commit-run
```

`harness-check` 执行 validator、policy/Harness 回归、开发/契约/质量工具测试和类型检查。
validator 检查技能与 registry 一致性、指引文件、链接锚点、依赖工具和策略路径。仓库构建与验证无需安装个人技能。

从仓库根、`apps/web` 和目标 capability package 检查宿主发现：项目应发现三项注册技能（`ditto-pit-safety`、`ditto-contract-pipeline`、`ditto-data-lake`），
用户全局技能和本机信任状态 不由仓库脚本修改。宿主实际发现与 CLI 验证分别报告。

### 推送范围验证

推送前先确认 `git status --short` 为空。pre-commit 可能临时收起已跟踪文件的未暂存修改，在推送检查后原样恢复，单凭钩子通过无法证明工作区干净。

pre-push 只承担推送身份与范围核对（#340）。它拒绝与当前 HEAD 不符的提交和检查时可见的脏树，
随后按同一 changed-scope 分类打印本范围送审前**欠下的显式
验证命令**，但不执行它们。pytest、全量类型、PIT 与 system 已退出同步 push 路径——普通
小步推送快速通过，验证责任转移到送审前的 `task verify-push`（同一计划的显式执行入口，
默认按模块级影响范围运行，`task verify-push -- --full` 运行完整阶梯。工作树为空时默认核对 HEAD 对
origin/main fork point）与权威 PR CI。纯 Web 推送和文件删除
同样进入范围分类；缺少基线历史或模式异常时计划 fail-closed 为 `task check` 并说明原因，
扩大的是显式验证范围，不把重测试暗中加回 push。

显式执行的检查子进程启动前按 [Git 官方说明](https://git-scm.com/docs/githooks#_description)
清除 `git rev-parse --local-env-vars` 列出的仓库环境变量。显式验证、影响报告与回放都按当前工作树
读取提交、索引和工作区。仅 pre-push 钩子沿用 Git 提供的推送上下文。
测试创建临时仓库时不得继承 `GIT_DIR`、`GIT_INDEX_FILE` 等变量并误写当前仓库。

常规使用单分支推送；上游 pre-commit 不承诺逐一验收一次 push 的所有 ref。本地结果只覆盖
选定范围，合并/发布仍以目标提交上的 CI 与服务端规则为准；轻量 push 通过不等于已通过
完整验证。若未来明确要求所有 ref 在本地通过，须在 Git 原始 stdin 边界另行实现合同，
不能仅从单组环境变量推断全覆盖。

本地与 CI 使用 gitleaks 8.30.1；staged 扫描与历史扫描的范围仍不同。远端 hook 版本 tag
沿用 pre-commit 官方工作流；固定 SHA 是可独立选择的可重复性增强，不与版本升级混用。
