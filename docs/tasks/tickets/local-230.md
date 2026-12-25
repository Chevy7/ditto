# local-230 · 验证完整性闭环、远端防重跑与跨 Attempt 制品隔离、统一 Mac 专项与发行平台硬证明、主干日常 Mac 降频及影子收据净收益校准

- 本地 ID：`local-230`
- 状态：`done`（`B1 → B4` 全部四个原子批次及文档同步已合入 `main@b05fcc908`：`B1` PR #148 `c4074a698`、`B2` PR #149 `3d582d368`、`B3` PR #151 `1e9760bf0`、`B4` PR #152 `d1806d2b7`、文档同步 PR #154 `b05fcc908`；工作树与已合并分支已核销清理）
- 标签：`done`
- 负责人：已完成（2026-12-25）
- 父票与子票：无。票内 `B1 → B4` 为四个按依赖递进、可独立评估与回退的原子实施批次。
- 权威规范：[领域词汇表](../../../CONTEXT.md) · [Agent Harness 说明](../../engineering/agent-harness.md) · [测试指南](../../engineering/testing.md) · [工具链说明](../../engineering/toolchain.md) · [交付约定](../../engineering/development-workflow.md) · [Actions 治理](../../../.github/workflows/README.md) · [ADR 0023](../../adr/0023-delivery-reliability-closure-and-merge-freeze-retirement.md)
- 关联：[`local-229`](local-229.md)（`V0 → V5` 已合入 `main@5d7eb1120`，文档同步 PR #147 已合入 `main@c49d51482`；本票承接 `local-229` 独立复评与二审识别的完整性缺口、重跑黑洞与 macOS 调度重构） · [`local-228`](local-228.md) · [`local-227`](local-227.md)
- Blocked by：无前置阻塞。
- 可交接范围：**`B1 → B4` 全部四个批次规格、实例化验收判据（`E1–E4`）与公开测试接缝均已定稿（`ready-for-agent`）**；`shadow_receipt.py` 的 `EXECUTION_SKIP_ENABLED` 在本票全程维持 `False`（不开放本地跳测放行）。
- 创建与更新：2026-12-25 创建（基于 `72c6e7b26..c49d51482` 独立复评、线上 26 次工作流与 38 个主干代码版本回放、Vitest 原始 blob 取证及全仓二审定稿）。
- GitHub 同步：无。以[本地任务台账](../README.md)与本票为唯一事实源。

---

## Problem Statement

`local-229`（`V0 → V5`，PR #141–#146 及文档同步 PR #147）已将依赖图热加载压缩至 `0.14s–0.20s`、本地 Web 单测压至 `93.73s`、后端汇总压至 `37s–52s`、系统 E2E 单组最长耗时压至 `164s–165s`，全栈 PR 单次成功双绿达 `273s`（PR #145）。但经两轮独立只读复核、线上制品解码与历史回放，当前验证与发布体系仍存在 **四类影响结论可信度、返工成本与主干发布健康的核心问题**：

1. **本地分阶段验证存在 6 处漏验/重跑与完整性校验缺口（`B1`）**：
   - **显式 `--base` 在第二阶段丢失且错误被静默吞没**：`runner.py` 组装 `--full` 命令时未向 `task check-tests` 传递 `--base` 与外层冻结的变更路径，`full_check.py` 退回默认 `origin/main` 重算并静默忽略 `RuntimeError`（在历史基线复现实验中，253 条变更含 9 个 `.sql` 本应前置串行集成，内层实际选出 0 个）；同时非 `--full` 的升级阶梯仍走旧 `task check` + 全量未去重 `task pit`，既丢 `base_ref` 又重复执行 415 个并行 PIT 节点。
   - **`UPFRONT_SERIAL_EXPR` 漏写 `(serial or e2e)` 且前置串行缺 JUnit 恰一次证明**：`UPFRONT_SERIAL_EXPR` 未限定 `(serial or e2e)`，一旦触发前置串行会把 46 个非串行集成文件先以 `-n 0` 串行跑一遍、再在 `test-fast` 重复跑第二遍；且前置串行无 JUnit 产物、无条件将退出码 `5`（空收集）视作通过，亦未纳入后续 PIT/契约必跑节点差集核验。
   - **依赖图缓存未核对载荷摘要与引用一致性**：`impact_scope.py` 读取缓存仅检查源码指纹与 JSON 容器类型，未校验载荷完整性摘要及 `dependents` 键值集合属于 `files`；若 JSON 内某个键（如 `identity.py`）单字符损坏，`_single_closure_step` 会将其误判为无反向依赖叶模块，静默漏选测试。
   - **Web 构建自动复用仅哈希两个顶层文件**：`system_tests.py` 的 `_dist_artifact_digests` 只校验 `ditto-build-metadata.json` 与 `index.html`，未覆盖 `apps/web/dist/assets/*` 下的 JS/CSS chunk，产物损坏或篡改仍会误判可复用。
   - **系统测试并发预算未接通 & 部署手册口径滞后**：`LocalConcurrencyBudget` 计算出 `system_workers`（8 核 16GB 下为 `2`），但 `runner.py` 与 `system_tests.py` 未消费该预算，无 `--group` 时默认最多拉起 `4` 个并发槽位；`deploy/macos/README.md` 仍引用旧版三条 `--full` 命令。

2. **远端分片失败黑盒、23 处 `React.lazy` 冷编译竞态与跨 `run_attempt` 同名制品并发覆盖（`B2`）**：
   - **单次失败重跑使交付耗时翻倍**：PR #146 首轮仅 `web-shards (1)` 失败，但因单用 `--reporter=blob` 吞掉终端失败输出，普通日志仅剩非零退出码；重跑整轮 CI 累计消耗 `4,959` 作业秒，双绿墙钟从 `~4.5m` 翻倍至 `10m03s`。
   - **`#146` 偶发失败根因与全仓 23 处 `React.lazy` 隐患**：解码原始 Vitest blob 证实失败点为 `risk-scenario-covariance.test.tsx:295` 找不到 `risk-scenario-recompute-panel`。`RiskPage` 在 `riskQuery.isLoading` 结束后才首次挂载 `<LazyRiskScenarioRecomputePanel />`，在 2 核 CI 分片并发 V8 覆盖率插桩下现场转换 454 行冷模块，撞上 `@testing-library/dom` 未配置的默认 `1,000ms` `asyncUtilTimeout`（而 Vitest 单测预算为 `5,000ms`）；全仓共 23 处 `React.lazy` 处于同一悬崖下。
   - **三套分片矩阵跨 `run_attempt` 制品并发覆盖竞态**：`ci.yml` 的 `web-shards`、`backend-shards` 与 `deep-ci.yml` 的 `system-e2e` 均以 `if: always()` 上传不带 `run_attempt` 的同名制品，聚合端以 `download-artifact@v8` 的 `pattern` + `merge-multiple: true` 将同一 `run_id` 下旧失败 attempt 与新成功 attempt 并发解压至同一目录，存在失败文件覆盖成功文件或 Vitest 混读双份 blob 的竞态；此外 `verify-web-shards.mjs` 未核对测试执行计数非零，`ci.yml` 两处手写契约路径漏掉第 3 个契约文件 `test_openapi_naming_and_aip140_standards.py`。

3. **发行工作流缺少真实 Mac 平台证明，而日常普通 `main` 逐提交强跑托管 Mac 长期取机饥饿（`B3`）**：
   - **发行证明漏洞（已由 `#136 → #138` 与 `#146 → #147` 两次实证）**：`release.yml` 仅检查目标 SHA 最新 `deep-ci.yml` 整体结论为 `success`，未核验 Mac 平台作业实际执行通过；紧随代码提交之后的纯文档/技能提交会跳过 Mac 并获得绿色 Deep CI。
   - **托管 `macos-15` 取机失败率达 60.5%**：连续 38 个主干代码版本中 `23` 次排队 900 秒未获分配运行器（GitHub 官方确认为托管 ARM64 容量限制），累计空等约 5 小时 45 分钟，而对 PR 合并前质量阻断贡献为 `0` 秒。
   - **本地缺统一 Mac 原生专项入口且诊断口径三分叉**：`task verify-push -- --full` 默认仅跑 Chromium，未整合四项 Mac 原生/环回/WebKit 专项；`deep-ci.yml`、`notify.yml` 与 `platform_smoke_diagnosis.py` 对取机失败与补跑资格存在三套分叉判断。

4. **影子收据净收益统计未扣除未命中轮次哈希成本且未按连续成功链核算，且缺少同机新旧配对实测（`B4`）**：
   - `shadow_receipt.py` 的 `summarize_shadow_receipts` 以 `_positive_int` 忽略所有 `miss` 轮次的 `hashing_overhead_ms`，且失败未重置候选累计链（60 次每次哈希 300ms、穿插 29 次失败、仅 1 次命中省 1,000ms 时，真实净收益为 `-17,000ms`，现行汇总却报 `+700ms` 且 `promotion_gate_ready = True`）；此外 `docs/engineering/toolchain.md` 尚缺同机交错配对的完整 `--full` 实测对照。

---

## Confirmed Maintainer Decisions（零未决灰区）

- **`D1`（批次顺序：4 个原子 PR 闭环，防重跑提前至第 2 批）**：按 **`B1`（验证完整性 P0）→ `B2`（防重跑、失败直出摘要与跨 Attempt 制品隔离，原 P3 提前）→ `B3`（统一 `task verify-macos`、发行平台硬证明与日常 Mac 降频，原 P1+P2）→ `B4`（影子收据真实净收益核算与同机配对基准实验，原 P4）** 顺序推进。
- **`D2`（正式发行门与日常 Mac 调度策略）**：
  - `release.yml` 采用**“同精确 `GITHUB_SHA` 已验证通过的可信 `platform-macos.yml` 实跑证据可复用；未命中时由 `release.yml` 直接内联调用 `platform-macos.yml` 并与 `build` 并行，共同阻断 `publish-image` 与发版”**，严禁借用父/子提交绿灯；
  - 普通 `main` push 取消逐提交托管 Mac 执行（摘要明确标注未安排平台验证，绝不伪造平台通过）；日常保留 **“活跃开发日定时最多 1 次（仅当 `main` HEAD 较上次 `platform-macos.yml` 成功 SHA 存在非文档/技能代码变更时执行，否则快速跳过）+ 现有每周全量巡检 + `workflow_dispatch` 手动按需 + 本机切版前 `task verify-macos`”**，不额外构建跨历史路径高风险状态机。
- **`D3`（CodeQL 扫描范围口径）**：保留“PR/push 使用 `.github/codeql/codeql-config.yml` 扫描生产与工具代码 + 每周 `schedule` / 手动全树无排除扫描”，在 `.github/workflows/README.md` 显式记录测试与夹具代码的 CodeQL 检测时点变化。

---

## Implementation Decisions & Examples (`spec-by-example`)

### Batch 1 (`B1`) · 本地验证完整性闭环（基线透传、串行 JUnit 不相交合流、图缓存完整性、Web 产物全树清单与并发预算打通）

1. **共享本地并发预算叶模块与系统测试限流打通**：
   - 提炼零内部依赖叶模块 `tooling/quality/concurrency_budget.py` 定义 `LocalConcurrencyBudget` 与 `compute_concurrency_budget`（消费者直接从该叶模块导入，不留跨模块 re-export）；
   - `full_check.py` 消费该模块并在预算日志中同时打印 `pytest`、`vitest` 与 `system` worker 数；
   - `tooling/dev/system_tests.py` 在未指定 `--group` 且未显式传 `--workers` 时，默认采用 `compute_concurrency_budget(env=os.environ).system_workers`（8/10 核 16GB 下为 `2`，支持 `DITTO_LOCAL_SYSTEM_WORKERS` 覆写），显式 `--group`（如 `primary` / `markets-perf` 强制 `workers=1`）与显式 `--workers` 优先级保持不变。
2. **显式 `--base` 与冻结变更路径端到端透传 + 升级阶梯单轨化**：
   - `_resolve_verify_push_paths(root, base_arg, full=full)`：当调用方显式传入 `base_arg` 且无法解析（非法 ref 或无 merge-base）时，无论 `full` 真假一律 fail-closed 抛出 `RuntimeError`；仅当 `base_arg is None` 且 `full=True` 处于无 `main`/`origin/main` 的游离发布检出时允许空分支差异继续全量检查；
   - `runner.py` 将 `direct["full"]`、`verification_commands` 非受影响回退、`_pre_push_escalated_commands`、`execute_commands` 退出码 5 回退与 `_run_escalation` 统一收敛至 `_check_cmd`（`--full` 执行 `task check-static` → `task check-tests -- --include-pit [--base <base_ref>]` → `task test-system`；非 `--full` 回退/升级执行 `task check [-- --include-pit] [--base <base_ref>]` 并按需追加 `task test-system`；单包 `high-risk` 范围快车道若返回退出码 5 亦自动合并升级为 `task check -- --include-pit` 并跳过末尾重复 `task pit`），消除旧 `task check` + 重复 `task pit` 双重执行；同时在 `execute_commands` 与 `_run_escalation` 中通过环境变量 `DITTO_VERIFICATION_FROZEN_PATHS` 向子阶段传递外层冻结路径快照（显式 `--base` 时命令行与环境变量双重对齐，非法或 `-` 开头 `--base` 一律 fail-closed），`Taskfile.yml` 的 `check` 任务亦支持向 `check-tests` 透传参数；
   - `full_check._resolve_changed_paths` 对显式 `--base` 解析失败或 `pm.changed_paths` 失败一律 fail-closed 报错，严禁吞异常退化为空列表。
3. **`UPFRONT_SERIAL_EXPR` 不相交修正与前置串行 JUnit 恰一次证明**：
   - `tooling/quality/test_selection.py` 将 `UPFRONT_SERIAL_EXPR` 修正为 `"(serial or e2e) and not slow and not snapshot and not sandbox_live and not capacity"`，使其与 `FAST_LANE_EXPR` 严格不相交；
   - `full_check.py` 为 `upfront-serial-integration` 绑定 `upfront_junit`：允许 pytest 在该文件集确实不含 `UPFRONT_SERIAL_EXPR` 节点时先返回退出码 `5`，但在证据核验阶段必须对照独立无过滤 `marker-dump` 精确计算 `expected_upfront_nodes`——若 `expected_upfront_nodes` 非空而退出码为 `5` 或缺失 JUnit，立即 fail-closed 报错；若非空则调用 `verify_junit_report` 校验无重复、无缺漏且与 `expected_upfront_nodes` 一一对应，并将 `upfront_report` 与 `fast_report` 一并传入 `_run_remainder_suite`（消除串行 PIT 二次重跑并拦截必跑项跳过）。
4. **依赖图缓存载荷摘要与引用完备性校验**：
   - `impact_scope.py` 升级 `_CACHE_SCHEMA_VERSION = 3`，在缓存 JSON 中写入规范化 `payload_sha256`；
   - `_try_load_cached_graph` 必须同时满足：（a）`payload_sha256` 匹配；（b）`files` 精确等于当前磁盘扫描候选集、`source_roots` 精确等于当前 `tach.toml` 解析结果；（c）`dependents` 的全部键与全部值、`conftests`、`always_selected`、`opaque_modules`、`pit_tests` 及 `tests_by_dir` 的全部测试路径均为 `files` 的合法子集且满足各自路径谓词；任一不满足立即丢弃缓存并冷建重写。
5. **Web 构建自动复用全树不可变清单哈希 & 部署文档同步**：
   - `tooling/dev/system_tests.py` 升级指纹为 `ditto.web-build-fingerprint.v2`，递归遍历 `apps/web/dist` 全树（仅排除运行期动态覆写的 `ditto-runtime-config.json`；拒绝任何符号链接目录或符号链接文件；要求 `ditto-build-metadata.json` 与 `index.html` 必在位），对每个文件的相对路径、权限模式与完整字节进行长度帧化 SHA-256 校验；
   - 更新 `deploy/macos/README.md` 前置准备说明，对齐分阶段 `--full` 命令输出。
- **实例化验收规范（`E1`）**：
  - **主实例**：在干净检出上指定包含 `.sql` 或共享夹具改动的历史 `--base <sha>` 运行 `verify-push -- --full --base <sha>`，`dry-run` 与实际执行均向 `check-tests` 传入 `--base <sha>`，前置串行仅选中真实带 `serial`/`e2e` 标记的集成节点并生成 JUnit，串行 PIT 节点在后续 `pit` 差集阶段不再重复运行，最终组合证据核验恰一次通过。
  - **相邻边界**：
    1. 传入不存在的 `--base nonexistent-ref`：`verify-push -- --full --base nonexistent-ref` 与 `full_check --phase tests --base nonexistent-ref` 均直接以非零退出码阻断，绝不回退为空变更集；
    2. 无 `main` / `origin/main` 分支引用的游离发布目录运行无 `--base` 的 `verify-push -- --full`：正常跑满三阶段完整验收；
    3. 篡改 `impact_graph_cache.json` 中任一 `dependents` 键（如 `identity.py → identitx.py`，即使同步伪造外层 `payload_sha256`）：因 `identitx.py not in files` 触发冷重建，`test_identity.py` 仍被完整选中；
    4. 修改、删除或新增 `apps/web/dist/assets/app-chunk.js` 单字节（保持 `index.html` 与 `ditto-build-metadata.json` 不变）：`web_build_reusable()` 返回 `False` 并触发重新构建；仅更新 `ditto-runtime-config.json` 时仍允许安全复用。
  - **不变量**：`FAST_LANE_EXPR` 与 `UPFRONT_SERIAL_EXPR` 的节点交集恒为空集；任何 `marker-dump` 证明应执行的串行或必跑节点不得以退出码 `5` 或 `skipped` 混过。

### Batch 2 (`B2`) · 远端防重跑、失败直出摘要、`React.lazy` 异步稳定性与跨 Attempt 制品确定性隔离

1. **Web 分片失败可读日志与 GitHub Step Summary 直出**：
   - `apps/web/package.json` 的 `test:coverage:shard` 启用 `--reporter=default --reporter=blob`（兼顾实时终端失败堆栈与覆盖率合并 blob），并新增轻量结果摘要脚本，在分片失败时解析失败用例名、所属文件与断言摘要写入 `$GITHUB_STEP_SUMMARY` 及 GitHub Actions `::error::` 注解。
2. **`React.lazy` 冷编译竞态根治（严守 5s 单测预算）**：
   - `apps/web/src/test/setup-dom.ts` 配置 `@testing-library/dom` `configure({ asyncUtilTimeout: 2500 })`（严格低于且不触碰 `vitest.config.ts` 的 `5000ms` 单测硬超时），消除全仓 23 处 `React.lazy` 在 CI 2 核 V8 覆盖率现场转换下的 1,000ms 假超时；
   - `risk-scenario-covariance.test.tsx` 先等待 `risk-account-state-banner` 落定再断言懒加载的 `risk-scenario-recompute-panel`，分离接口层与懒加载层故障定位。
3. **三套分片矩阵跨 `run_attempt` 制品确定性隔离与单源契约证明**：
   - `ci.yml`（`web-shards`、`backend-shards`）与 `deep-ci.yml`（`system-e2e`）统一将门禁制品限制在 `if: success()` 上传，制品名后缀 `-a${{ github.run_attempt }}` 且清单记录 `run_attempt`、`status: "passed"`（`verify-web-shards.mjs` 同步核验测试文件/用例执行总数 `> 0`）；失败现场另通过 `if: failure()` 上传独立 `*-debug-*-a${{ github.run_attempt }}` 制品；
   - 聚合端以 `merge-multiple: false` 下载各 attempt 子目录，由 `verify-web-shards.mjs`、`test_shards.py`、`system_e2e_groups.py` 按每个分片/分组确定性选取**最高 `run_attempt`**（核验 `commit == GITHUB_SHA`、`status == "passed"` 与摘要一致）并拷贝至干净合并目录后再执行覆盖率/清单汇总；
   - `required_suite_evidence.py` 新增 `--contract-conformance` 统一消费 `CONTRACT_CONFORMANCE_FILES`（3 个契约文件），替换 `ci.yml` 两处手写双文件参数。
- **实例化验收规范（`E2`）**：
  - **主实例**：模拟同一 `run_id` 下分片 2、3 仅有 `attempt=1` 成功制品，分片 1 同时存在 `attempt=1`（失败/旧摘要）与 `attempt=2`（成功）制品，聚合器精确选出 `(1@a2, 2@a1, 3@a1)` 并通过完整性与覆盖率合并。
  - **相邻边界**：若某分片最高 `run_attempt` 制品状态为失败、SHA 不匹配或缺失，聚合器必须 fail-closed 阻断，绝不回退借用更低 `run_attempt` 的旧成功制品。
  - **不变量**：全部覆盖率阈值（`90/80/88/92%`、5 核心 API `90%` 分支、PR 补丁 `90%`）与 Vitest `5s` / Python `10s` 单测超时硬红线零放宽。

### Batch 3 (`B3`) · 统一 Mac 平台专项入口、发行平台硬证明与主干日常 Mac 降频

1. **四项平台专项清单单源化与本地 `task verify-macos`**：
   - 将四项 Mac 平台检查（`platform-native-test`、`platform-backend-unit`、`platform-api-smoke`、WebKit `today-markets-v2 --workers 1`）收敛至单一权威模块/配置，供 `platform_manifest.py`、本地 `Taskfile.yml` 新增的 `task verify-macos` 及远端可复用工作流 `.github/workflows/platform-macos.yml` 共同消费；
   - `task verify-macos` 强制单线程数值库环境变量与临时隔离目录（严禁触碰 `~/.local/state/ditto` 真实数据），输出 OS/架构、Git SHA、构建身份与四项实跑回执摘要，并更新 `deploy/macos/README.md` 切版前验收步骤。
2. **独立可复用 `platform-macos.yml`、发行平台硬门禁与诊断口径统一**：
   - 抽离 `.github/workflows/platform-macos.yml`（支持 `workflow_call`、`workflow_dispatch` 与活跃日 `schedule`：定时触发时先在轻量 Linux 预检作业比对最新成功 `platform-macos.yml` 的 `head_sha` 与当前 `main` HEAD，若无非文档/技能代码差异则直接跳过不申请 Mac 机器）；
   - 加固 `release.yml`：除校验目标 `GITHUB_SHA` 属于 `main` 且最新 `ci.yml` / 适用 `deep-ci.yml` 成功外，必须核验**同一精确 `GITHUB_SHA`** 具备可信 `platform-macos.yml`（或历史同 SHA `Platform smoke (macos-arm64)` 实跑步骤 `> 0` 且 `conclusion == "success"`、无更晚同 SHA 平台失败）通过证明；若尚未具备，则由 `release.yml` 直接调用 `platform-macos.yml` 与 `build` 并行执行并在 `publish-image` 前硬性等待成功；
   - 统一 `platform_smoke_diagnosis.py`、`deep-ci.yml` 与 `notify.yml` 判定来源（`notify.yml` 仅消费同一诊断模块输出，核对最新运行状态、无 runner 分配与 `steps == 0`）；
   - `tooling/ci/ci.py` 取消普通 `main` push 的默认 `platform-smoke` 选择（`deep-ci.yml` 摘要明确输出“本次主干推送未安排托管 macOS 验证，不构成平台发行证明”），保留每周 `schedule` 全量与 `.github/workflows/README.md` CodeQL 时点说明。
- **实例化验收规范（`E3`）**：
  - **主实例**：主干先合入代码提交 `A`（未跑或未取到 Mac），紧接着合入纯文档提交 `B`（`ci.yml` 与 `deep-ci.yml` 全绿）；对 `B` 触发 `release.yml` 时，预检识别 `B` 无同 SHA 真实 Mac 通过记录，自动拉起 `platform-macos.yml` 并在其真实通过前阻断 `publish-image`。
  - **相邻边界**：候选 `SHA` 已通过手动 `platform-macos.yml` 拿到同 `SHA` 实跑绿灯（且其后无同 `SHA` 失败重跑），随后对该 `SHA` 推送版本 Tag 触发 `release.yml`：预检精确命中同 `SHA` 平台证据，无需二次排队申请 Mac；若同 `SHA` 最新一次平台运行失败或取消，则拒绝复用旧绿灯。
  - **不变量**：`ditto-main` Ruleset 的 `CI gate` 与 `Deep CI gate` 必需状态检查名称、同树 `MAIN_EVIDENCE` / `DEEP_EVIDENCE` 验证链与 SLSA 发布证明保持不变。

### Batch 4 (`B4`) · 影子收据真实净收益核算与同机交错配对基准实验

1. **影子收据全成本净收益与连续成功链口径修复**：
   - `tooling/agent_harness/shadow_receipt.py`：`EXECUTION_SKIP_ENABLED` 继续锁定 `False`；
   - 修正 `summarize_shadow_receipts`：计入全部已观测轮次（含 `miss` 轮次）的 `hashing_overhead_ms`，令 `net_critical_path_saved_ms = total_confirmed_hit_saved_ms - total_hashing_overhead_ms`（允许为负数，严禁截断为 `0`）；`consecutive_passing_candidates` 在遇到任何非中断真实执行失败（`actual_ok is False` 且非 `aborted`）或差异失效时归零重计；`promotion_gate_ready` 必须同时要求 `consecutive_passing_candidates >= PROMOTION_MIN_CANDIDATES`、`net_critical_path_saved_ms > 0`、`shadow_hits > 0` 且零误报/未失效。
2. **同机无副作用交错配对实验与文档更新**：
   - 在独立临时检出上按统一口径记录新版完整阶段与历史遥测/对照样本的分项与端到端耗时、首错反馈时间与局限说明，如实更新 `docs/engineering/toolchain.md` 与 `docs/engineering/agent-harness.md`（不夸大未达成的长期 P50 或跳测收益）。
- **实例化验收规范（`E4`）**：
  - **主实例**：30 个不同成功代码候选间穿插 29 次其他候选失败、最后命中 1 次成功候选（每次执行 `1,000ms`、每次哈希开销 `300ms`，共 60 次）：汇总必须输出 `total_hashing_overhead_ms = 18000`、`potential_saved_ms = 1000`、`net_critical_path_saved_ms = -17000`、`promotion_gate_ready = False`。
  - **相邻边界**：连续 30 个不同成功代码候选（零失败穿插）+ 足够命中次数使累计节省严格大于全部 miss 与 hit 的累计哈希总开销：`net_critical_path_saved_ms > 0` 且 `promotion_gate_ready = True`（仍不自动跳过执行）。

---

## Testing Decisions（公开测试接缝）

所有测试仅在以下已确认公开模块接缝处验证可观察行为，禁止耦合内部私有辅助函数结构或同源自证：

1. **Harness 规划、阶段执行与图缓存接缝**（`tooling/agent_harness/tests/`）：
   - 通过 `runner.main`、`runner.verification_commands`、`full_check.main`、`full_check.run_tests_phase`、`impact_scope.load_module_graph` / `select_affected_tests` 与 `shadow_receipt.summarize_shadow_receipts` 验证显式/非法/缺失 `--base`、不相交串行 JUnit 合流、缓存单字符篡改冷重建与影子负净收益反例。
2. **系统测试构建复用、并发预算与平台清单接缝**（`tooling/dev/tests/test_system_tests.py`、`tooling/quality/tests/`）：
   - 通过 `system_tests.web_build_reusable`、`system_tests.main`、`concurrency_budget.compute_concurrency_budget`、`platform_manifest.validate_platform_manifest` 与 `required_suite_evidence.main` 验证 `apps/web/dist/assets/*` chunk 篡改失配、默认 `system_workers` 限流与 `--group` `workers=1` 隔离。
3. **Web 分片、懒加载单测与远端 CI/发行策略接缝**（`apps/web/scripts/vitest-projects.test.mjs`、`apps/web/src/features/portfolio/components/risk-scenario-covariance.test.tsx`、`tooling/ci/tests/`、`tooling/release/tests/test_repository_policy.py`）：
   - 通过 `verify-web-shards.mjs`、`test_shards.py`、`system_e2e_groups.py` CLI/导出接口验证跨 `run_attempt` 确定性选片与阻断，通过 `test_ci.py` / `test_platform_smoke_diagnosis.py` / `test_repository_policy.py` 验证 `release.yml` 平台硬证明与 `main` push 降频契约。

---

## Handoff Log

### 2026-12-25 · Batch 1 (`B1`) 待合并（`MERGEABLE / CLEAN`）

- **目标与决定**：按已确认决定 `D1–D3` 完成 `B1`（共享并发预算叶模块与 `system_workers` 限流、`--base` 与单跳 `DITTO_VERIFICATION_FROZEN_PATHS` 透传及子测试套隔离、`pre-push` 惰性默认基线解析、`UPFRONT_SERIAL_EXPR` 不相交化与前置串行 JUnit 证据合流、`impact_scope` v3 图缓存 `payload_sha256` 与完备引用核验、`system_tests.py` v2 `apps/web/dist` 全树不可变清单哈希与单槽位隔离、`deploy/macos/README.md` 同步，以及并行 xdist `httpx` 全局脱敏过滤器跨测试隔离）。`shadow_receipt.EXECUTION_SKIP_ENABLED` 保持 `False`。
- **分支 / Worktree / 基线 / HEAD / PR**：
  - 分支：`codex/local-230-b1-verification-integrity`
  - Worktree：`/Users/chevy/Desktop/code/ditto-wt-local-230`（干净工作区）
  - 比较基线：`main@c49d514826546d702f80973e5eae5ef05246889e`
  - 当前 HEAD：`72d03d663f42d6110029ff7c4bcc27e040a2f6bb`
  - PR：[PR #148](https://github.com/Chevy7/ditto/pull/148)（`mergeStateStatus: CLEAN`，`mergeable: MERGEABLE`）
  - 主工作区未提交改动归属：`/Users/chevy/Desktop/code/ditto` 上保留维护者既有 `docs/` 未提交材料及本票 `docs/tasks/tickets/local-230.md`，未触碰。
- **验证与审查回执（绑定 `72d03d663f42d6110029ff7c4bcc27e040a2f6bb`）**：
  - 独立三轴首审（`Standards` / `Spec` / `Correctness`）+ 集中根因修复 + 修复复审终审：**三轴全部 `PASS`（零阻断）**。
  - 本地验证：`task harness-check`（`98/98`）+ `task tooling-test`（`145/145` Python + `2/2` Node）+ `task verify-push -- --full`（Phase 1 12 项静态检查、Phase 2 含 `506/508` 契约与 `415/428` PIT 节点去重、Phase 3 `9/9` 系统 E2E 车道全部通过）。
  - 远端门禁：首轮一次双绿，零重跑——`CI` run `51720704595`（`4m48s` `success`）+ `Deep CI` run `51720704584`（`8m13s` `success`），共 38 项检查通过、0 失败、0 未解决评审线程。
- **下一步**：等待维护者确认合并 [PR #148](https://github.com/Chevy7/ditto/pull/148)；合入 `main` 后基于新基线推进 `B2`（Web 失败直出摘要、`React.lazy` `asyncUtilTimeout` 稳定性与三套分片矩阵跨 `run_attempt` 制品隔离）。

### 2026-12-25 · Batch 1 (`B1`) 已合入 & Batch 2 (`B2`) 待合并（`MERGEABLE / CLEAN`）

- **合并进展**：[PR #148](https://github.com/Chevy7/ditto/pull/148) 已按维护者确认 squash 合入 `main@c4074a69827007a39a631a5013026d2b1b8d1750`，本地与远端分支 `codex/local-230-b1-verification-integrity` 已清理。
- **目标与决定（`B2`）**：完成远端防重跑、失败直出摘要、`React.lazy` 异步稳定性与跨 `run_attempt` 制品确定性隔离——（1）`apps/web/package.json` `test:coverage:shard` 启用 `--reporter=default --reporter=blob`，新增单一职责 `apps/web/scripts/summarize-web-shard-failures.mjs` 将失败文件、行号、用例名、去色断言与本地复现命令直出至 `$GITHUB_STEP_SUMMARY` 与 `::error::` 注解；（2）`apps/web/src/test/setup-dom.ts` 设置 `@testing-library/dom` `configure({ asyncUtilTimeout: 2_500 })`（保持 Vitest `5,000ms` 单测预算与全部覆盖率阈值零放宽），`risk-scenario-covariance.test.tsx` 先等待 `risk-account-state-banner` 再断言懒加载面板；（3）新增纯 Python 3.9+ 标准库叶模块 `tooling/ci/attempt_artifacts.py`，联动 `verify-web-shards.mjs`、`test_shards.py`、`system_e2e_groups.py`、`shard_durations_refresh.py` 与 `ci.yml`/`deep-ci.yml`/`security.yml` 实现门禁制品 `if: ${{ success() }}` + `-a<run_attempt>`、失败现场制品 `*-debug-*-a<run_attempt>`（保证失败高 attempt 阻断绝不回退旧 attempt）、单写者制品 `overwrite: true` 防重跑 `409`、`run_shard` 在途覆盖率子进程落盘等待与进程内 `Coverage.combine(strict=False, keep=False)` 归并，以及 `required_suite_evidence.py --contract-conformance` 单源消费全部 3 个契约文件。`shadow_receipt.EXECUTION_SKIP_ENABLED` 保持 `False`。
- **分支 / Worktree / 基线 / HEAD / PR**：
  - 分支：`codex/local-230-b2-anti-rerun-attempt-isolation`
  - Worktree：`/Users/chevy/Desktop/code/ditto-wt-local-230`（干净工作区）
  - 比较基线：`main@c4074a69827007a39a631a5013026d2b1b8d1750`
  - 当前 HEAD：`be466adf3b18d38b24c688a986104441f1c3e8c3`
  - PR：[PR #149](https://github.com/Chevy7/ditto/pull/149)（`mergeStateStatus: CLEAN`，`mergeable: MERGEABLE`）
  - 主工作区未提交改动归属：`/Users/chevy/Desktop/code/ditto` 保留维护者既有 `docs/` 未提交材料及本票 `docs/tasks/tickets/local-230.md`，未触碰。
- **验证与审查回执（绑定 `be466adf3b18d38b24c688a986104441f1c3e8c3`）**：
  - 独立三轴首审 + 修复复审 + 增量终审（`Standards` / `Spec` / `Correctness`）：**三轴全部 `PASS`（零阻断）**。
  - 本地验证：`task web-scripts-test`（`15/15` 文件、`229/229` 用例，含真实 2 分片 Vitest `default+blob+json` -> `record` -> `verify-shards --attempts-dir` -> `--merge-reports` 端到端与 `web-shard-debug-*-a2` 阻断测试）、`task harness-check`（`98/98` + `145/145` + `2/2` + `ty` strict）及 `task verify-push -- --full`（Phase 1 12 项静态门、Phase 2 含 `506/508` 契约与 `415/428` PIT 去重、Phase 3 `9/9` 系统 E2E 车道全部通过）。
  - 远端门禁：首轮一次双绿，零重跑——`CI` run `51737983170`（**`4m44s`** `success`）+ `Deep CI` run `51737983124`（**`4m24s`** `success`），共 `41/41` 项检查通过、0 失败、0 未解决评审线程。
- **下一步**：等待维护者确认合并 [PR #149](https://github.com/Chevy7/ditto/pull/149)；合入 `main` 后推进 `B3`（单源四项 Mac 专项与 `task verify-macos`、独立可复用 `platform-macos.yml`、`release.yml` 同精确 SHA 平台硬证明、诊断口径统一及普通 `main` push Mac 降频）。

### 2026-12-25 · Batch 2 (`B2`) 已合入 & Batch 3 (`B3`) 待合并（`MERGEABLE / CLEAN`）

- **合并进展**：[PR #149](https://github.com/Chevy7/ditto/pull/149) 已按维护者确认 squash 合入 `main@3d582d368996325927488a8938dfe95bc65e41e1`，本地与远端分支 `codex/local-230-b2-anti-rerun-attempt-isolation` 已清理。
- **目标与决定（`B3`）**：按已确认决定 `D1–D3` 与 `E3` 完成统一 Mac 平台专项入口、发行平台硬证明与主干日常 Mac 降频——（1）`tooling/quality/platform_manifest.py` 定义单源 `MACOS_PLATFORM_SUITE` 与 `MACOS_SINGLE_THREAD_ENV`（无 `platform-macos.yml` 时 fail-closed 阻断），新增 `tooling/dev/verify_macos.py`（`task verify-macos`，先跑 `python-environment-check`，再强制单线程数值库与临时目录隔离、`DITTO_WORKSTATION_SQLITE_PATH`/`DITTO_*_DIR` 脱敏与覆写、`DITTO_SYSTEM_OUTPUT_ROOT` 产物重定向，输出 `ditto.macos-platform-receipt.v1` 回执）与共享 composite action `.github/actions/verify-macos-platform/action.yml`；（2）新增 `.github/workflows/platform-macos.yml` 与纯 Python 3.9+ 标准库 `tooling/ci/macos_platform_proof.py`（优先解析 `workflow_call` `inputs.mode` 并对未知模式 fail-closed、支持活跃日 `schedule` 基于最近一次 `steps > 0` 实跑 Mac 绿灯累计差异跳过纯常规 `docs`/`skills` 取机、单行净化 `$GITHUB_OUTPUT` 与 `clean_git_env()` 超时隔离），加固 `.github/workflows/release.yml` 并行接入 `platform-proof`（`mode: if-unproven`，仅复用同一精确 `GITHUB_SHA` 实跑通过且无更晚失败/取消的 Mac 证明，否则内联实跑阻断 `publish-image` 与 `publish`）；（3）统一 `tooling/ci/platform_smoke_diagnosis.py` 与 `.github/workflows/notify.yml`（`actions/checkout` 钉死默认分支 `ref`，`notify-event` 单源诊断并忽略 `Platform smoke` `skipped` 的兄弟运行、严格拦截 `precheck` 阶段活跃兄弟运行与异常 `/jobs` 载荷）；（4）`tooling/ci/ci.py` 取消普通 `main` `push` 默认 `platform-smoke` 排队（`deep-gate` 显式输出未安排托管 macOS 验证且不构成发行证明声明），并在 `.github/workflows/README.md` 精确同步 `.github/codeql/codeql-config.yml` `D3` 检测时点说明；同步最新 `origin/main@68fb0f065`（`#150`）并在 `integrator-lease` 下清空已由基线吸收的 `contracts/openapi/approved-breaks.yaml` 单次记录。`shadow_receipt.EXECUTION_SKIP_ENABLED` 保持 `False`。
- **分支 / Worktree / 基线 / HEAD / PR**：
  - 分支：`codex/local-230-b3-macos-suite-release-proof`
  - Worktree：`/Users/chevy/Desktop/code/ditto-wt-local-230`（干净工作区，`integrator-lease` 已释放）
  - 比较基线：`main@68fb0f06573e1be981bbdd9a84be76b5d0fffcd6`
  - 当前 HEAD：`89606a5270675d765b4ccba8a70dd73100d30edb`
  - PR：[PR #151](https://github.com/Chevy7/ditto/pull/151)（`mergeStateStatus: CLEAN`，`mergeable: MERGEABLE`）
  - 主工作区未提交改动归属：`/Users/chevy/Desktop/code/ditto` 保留维护者既有 `docs/` 未提交材料及本票 `docs/tasks/tickets/local-230.md`，未触碰。
- **验证与审查回执（绑定 `89606a5270675d765b4ccba8a70dd73100d30edb`）**：
  - 独立三轴首审 + 两轮根因修复复审终审（`Standards` / `Spec` / `Correctness`）：**三轴全部 `PASS`（零阻断）**。
  - 本地验证：本机 `task verify-macos`（`4/4` 项：`37` 原生 + `123` 后端核心单测 + `platform-api-smoke` + `4/4` WebKit `today-markets-v2` `p95=27ms<=33ms`，耗时 `76.4s`）、`task harness-check`（`98/98` + `151/151` + `2/2` Node + `ty` strict）、宿主 `/usr/bin/python3`（3.9.6）纯标准库导入校验、`task contract-static` + `task cohort-compatibility-check` + `task contract-conformance`（`507/507`）及完整 `task verify-push -- --full`（Phase 1 静态门、Phase 2 单元/集成/契约/PIT 去重套件、Phase 3 `9/9` 系统 E2E 车道 `206.4s` 零失败）。
  - 远端门禁：最新 HEAD 一次双绿——`CI` run `51753181881`（**`4m58s`** `success`）+ `Deep CI` run `51753181899`（**`4m53s`** `success`），共 `38` 项检查通过、`3` 项按策略跳过、`0` 失败、`0` 未解决评审线程。
- **下一步**：等待维护者确认合并 [PR #151](https://github.com/Chevy7/ditto/pull/151)；合入 `main` 后推进收官批次 `B4`（`shadow_receipt.summarize_shadow_receipts` 全轮次哈希成本扣除与连续成功候选链修复、同机无副作用交错配对基准实验及 `docs/engineering/{toolchain,agent-harness}.md` 更新）。

### 2026-12-25 · Batch 3 (`B3`) 已合入 & 收官批次 Batch 4 (`B4`) 待合并（`MERGEABLE / CLEAN`）

- **合并进展**：[PR #151](https://github.com/Chevy7/ditto/pull/151) 已按维护者确认 squash 合入 `main@1e9760bf0925f1f7adf3ac48b50586c42040284a`（主干合入后 `push` `CI` `51754676752` 与 `Deep CI` `51754676768` 已直接双绿通过，不再发生托管 Mac 排队阻塞），本地与远端分支 `codex/local-230-b3-macos-suite-release-proof` 已清理。
- **目标与决定（`B4`）**：按已确认决定 `D1` 与 `E4` 完成收官批次——（1）`tooling/agent_harness/shadow_receipt.py` 维持 `EXECUTION_SKIP_ENABLED = False` 锁定不变；修正 `summarize_shadow_receipts` 计入全部已观测轮次（`miss` + `hit` + `false_positive`）及 `>1 MB` JSONL 轮转归档（`shadow_receipt_state.json["archived_totals"]`）的累计 `hashing_overhead_ms`，令 `net_critical_path_saved_ms = potential_saved_ms - total_hashing_overhead_ms`（允许负数、不截断为 `0`），在非用户中断真实失败（`actual_ok is False` 且 `miss_reason != "aborted"`）或失效/差异时重置 `consecutive_passing_candidates = 0`，并要求 `consecutive_passing_candidates >= 30`、`code_hits > 0`、`net_critical_path_saved_ms > 0`、`false_positives == 0` 且 `not scheme_invalidated` 才置 `promotion_gate_ready = True`；同时通过单一权威 `_record_envelope_valid` + `_classify_summary_record` 实现对全部 JSONL 字段类型完备的语义损坏判定与非空失效哨兵原因持久化；（2）在同机独立临时检出开展 `ABBA` 交错配对基准实验，定位并修复 macOS 大小写不敏感 APFS 下 `tach` 反向依赖键别名（如 `Account.py`、`services/Notification/__init__.py`）导致的 `impact_graph_cache.json` v3 缓存失配与反向依赖漏连（`tooling/agent_harness/impact_scope.py` 采用 `casefold + lstat` 防跨目录软硬链接碰撞、自动补齐首层大小写分歧父包 `__init__.py` 并对 `SCAN_ROOTS` 外模块 fail-closed `incomplete=True`，使真仓 2,092 个 Python 文件热加载恢复至 `0.181s–0.187s` vs 冷建 `10.28s–11.00s` `~58×`）；（3）将 `ABBA` 分项耗时、首错反馈时间（`~1.4s–2.6s`）及未达成的客观边界（无争用 `verify-push -- --full` `497s–573s` 未进入 `180s–260s`、远端双门长期 P50 `~285s–300s`、本地 7 次连续 `--full` 影子命中 `0` / 净收益 `-10,578ms`）如实更新至 `docs/engineering/toolchain.md` 与 `docs/engineering/agent-harness.md`。
- **分支 / Worktree / 基线 / HEAD / PR**：
  - 分支：`codex/local-230-b4-shadow-receipt-and-benchmark`
  - Worktree：`/Users/chevy/Desktop/code/ditto-wt-local-230`（干净工作区）
  - 比较基线：`main@1e9760bf0925f1f7adf3ac48b50586c42040284a`
  - 当前 HEAD：`c9977d27054ea41e761c02e4df3227d1e73da579`
  - PR：[PR #152](https://github.com/Chevy7/ditto/pull/152)（`mergeStateStatus: CLEAN`，`mergeable: MERGEABLE`）
  - 主工作区未提交改动归属：`/Users/chevy/Desktop/code/ditto` 保留维护者既有 `docs/` 未提交材料及本票 `docs/tasks/tickets/local-230.md`，未触碰。
- **验证与审查回执（绑定 `c9977d27054ea41e761c02e4df3227d1e73da579`）**：
  - 独立三轴首审 + 两轮修复复审 + 跨平台夹具增量终审（`Standards` / `Spec` / `Correctness`）：**三轴全部 `PASS`（零阻断）**。
  - 本地验证：`task harness-check`（`100/100` Harness 单测 + `151/151` Tooling 单测 + `2/2` Node + `ty` strict）、`task verify-push`（Phase 1 12 项静态门 `15.8s` + Phase 2 全栈测试与契约差集）及全量 `task verify-push -- --full`（总耗时 `497s`，含 `507` 契约 + `386` PIT 节点去重与 Phase 3 `9/9` 系统 E2E 车道 `185.2s` 零失败）。
  - 远端门禁：最新 HEAD 双绿通过——`CI` run `51769324656`（**`5m22s`** `success`）+ `Deep CI` run `51769324686`（**`5m35s`** `success`），共 `38` 项检查通过、`3` 项按策略跳过、`0` 失败、`0` 未解决评审线程。
- **下一步**：等待维护者确认合并收官 [PR #152](https://github.com/Chevy7/ditto/pull/152)，合入后同步 `main`、将本票标记为已完成并清理临时工作树 `/Users/chevy/Desktop/code/ditto-wt-local-230` 与已合并分支。

### 2026-12-25 · 收官批次 Batch 4 (`B4`) 已合入 & `local-230` 全部闭环清理完成（`done`）

- **合并回执**：同步 `main@152804a80`（`#153`）为 `4324424b6` 并通过远端 `CI`（`51776576299` `success`）与 `Deep CI`（`51776576268` `success`，其中 `attempt=2` 实盘验证了 `B2` 跨 `run_attempt` `(primary@a1, decision-portfolio@a1, markets-perf@a1, visual-backtest@a2)` 定向 `--failed` 制品合并无需重跑 `CI` 与已过分片）后，[PR #152](https://github.com/Chevy7/ditto/pull/152) 已按维护者确认 squash 合入 **`main@d1806d2b797ebe8d4591dd51ca2dc33a0b93b9bf`**。
- **合并后清理与空间复测**：
  - 主工作区 `/Users/chevy/Desktop/code/ditto` 已 fast-forward 至 `main@d1806d2b797ebe8d4591dd51ca2dc33a0b93b9bf`，完成 `uv sync --locked --offline` 并清理空 `__pycache__` 残留目录；既有未提交 `docs/` 材料完整保留。
  - 已移除本票专用工作树 `/Users/chevy/Desktop/code/ditto-wt-local-230`（`1.1G`，`git worktree remove` + `git worktree prune`）及本地/远端分支 `codex/local-230-b4-shadow-receipt-and-benchmark`（`B1..B4` 四个已合并分支本地与远端全部清零）；保留 `/Users/chevy/.local/share/ditto/releases/*` 5 个发布检出与并行票工作树 `/Users/chevy/Desktop/code/ditto-wt-local-228` 未触碰。
  - `/System/Volumes/Data` 空间复测：已用由 `152Gi` 降至 **`151Gi`**，可用由 `51Gi` 升至 **`52Gi`**（释放约 `1.1 GiB`）。
- **顺带发现的独立待办线索（未越界混改）**：`tests/system/n4-sota-quant-workbench.spec.ts:237-238` 在 `strategy-v3-save.click()` 后未等待保存请求落定即立刻调用 `page.reload()`，偶发中断在途 `PUT` 请求导致重载后仍读到旧值 `"none"`，可归入 `local-227` 系统测试收口时补一行保存完成等待。
