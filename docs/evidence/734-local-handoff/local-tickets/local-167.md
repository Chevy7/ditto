# local-167 · Actions 打开后 main 在远端 CI 上有六项红（与具体 PR 无关）

- 标签：`bug`、`needs-triage`
- 状态：六项红都查到了原因或归属。第 1 项（harness）已修并合并（[PR #14](https://github.com/Chevy7/ditto/pull/14)，main `7f221adc9`，2026-12-10 07:28）。**其余五项 2026-12-10 上午维护者逐条裁决（「一个个过」，都按推荐）：依赖升级＝授权；Windows 冒烟＝从深度层拿掉；Codecov＝先改成上传失败不阻断，登记好再恢复阻断；local-149＝重新生成制品。** 四件事已在分支 `ci/local-167-inherited-reds`（worktree `.worktrees/ci-local-167-inherited-reds`）实现并提交，尖端 `2c81bfc15`（6 个提交，基线 `7f221adc9`）；两轴评审的发现已处理，`task verify-push -- --full` 在 `2c81bfc15` 上退出码 0，已推送并开 [PR #16](https://github.com/Chevy7/ditto/pull/16)。**维护者 2026-12-10 16:56 指示「把没提交和合并的全都合并了」，16:58 已合并（main `aedc7c913`；合并提交的树与验过的尖端 `2c81bfc15` 相同），worktree、本地与远端分支已清理。合并后 CI gate 仍会红**：soupsieve 余 3 条与基础镜像 4 条通告还在，怎么处理维护者 12-10 中午没有作答，按不动处理，见「实现记录」
- 负责人：ZCode
- 父票：local-163（CI/CD 与测试效率优化）
- 关联：[local-166](local-166.md)、`.github/workflows/ci.yml`、`.github/workflows/deep-ci.yml`、`.github/workflows/security.yml`、[Actions 治理](../../../../.github/workflows/README.md)
- Blocked by：无
- 创建：2026-12-09 · 更新：2026-12-10
- GitHub 同步：未同步；URL：无

## 现象

2026-12-09 17:43 Actions 打开后，仓库里第一次跑 CI。PR #11 与 PR #12 的检查里各有四项失败，两个 PR 上一样：

| 检查 | 所在流程 | PR #11 | PR #12 |
|---|---|---|---|
| Architecture and agent harness | `CI` | 失败 | 当时还在排队 |
| Platform smoke (windows-x64) | `Deep CI` | 失败 | 失败 |
| Container build and readiness smoke | `Deep CI` | 失败 | 失败 |
| Security quick gate / OSV lockfile scan（连带 Security gate） | `CI` | 失败 | 失败 |

`Deep CI gate` 因前两项失败；`CI gate` 因 harness 与安全门失败。

## 已查明

**1. harness 任务：`TestRealRepository::test_the_web_graph_names_the_tests_that_import_a_file`。**

CI 的 `architecture-harness` 任务经 `setup-toolchain` 装了 Web 依赖，但没有任何步骤生成 `apps/web/src/routeTree.gen.ts`（只有 Web 的 type、build、test 脚本会生成它）。被测的 `_related_web_tests`（`tooling/agent_harness/hook.py`）在路由树文件不存在时返回 `None`（这是它设计好的保守做法），用例断言的是一份测试清单，于是失败：

```
AssertionError: assert None == ['src/bootstrap-failure.test.ts']
```

同一次运行里其余 187 条通过。这条用例由 `3b2f79098`（PR #8，2026-12-09 06:30 合并）引入，所以 main 自己在这项上就是红的。本地能过是因为 worktree 里做过 `task bun-install && task web-type`。已修，见「下一步」。

**2. Windows 冒烟：`ModuleNotFoundError: No module named 'fcntl'`。**

`packages/data/src/ditto_data/services/canonical_data.py:10` 无条件 `import fcntl`，第 315 行用 `fcntl.flock` 做发布的非阻塞锁。Windows 没有这个模块，`apps/backend/tests/unit` 下三个文件在收集阶段就失败。这行 import 由 `713613e38` 引入，早于今天的改动。

维护者的环境只有 macOS 与 Linux。要么给 Windows 换一把锁（`msvcrt`），要么把 Windows 冒烟从深度层的选中范围里拿掉。需要维护者定；我倾向后者，没人用的平台不值得维护一把锁。

## 其余四项

PR #11 的 `CI` 运行（48269729846）结束后又读了当时还在排队的任务，所以红项比上表多两个。

**3. OSV 锁文件扫描**（`Security quick gate / OSV lockfile scan`）。两个 PR 都没动锁文件，是 Actions 关闭这段时间里新公布的通告。osv-scanner 2.5.1 的结果：9 个包、44 条通告（3 高、11 中、26 低、4 未知），40 条有修复版本。

| 生态 | 包 | 现版本 | 修复版本 |
|---|---|---|---|
| PyPI（`uv.lock`） | filelock | 4.2.8 | 4.2.12 或 4.3.0（25 条） |
| PyPI | soupsieve | 2.9.2 | 2.10.0 / 3.0.2 / 4.0.0（4 条，含两条 7.5 分） |
| PyPI | semver | 3.0.4 | 3.1.3（8.7 分） |
| PyPI | opentelemetry-api | 1.45.1 | 1.45.2 |
| PyPI | tornado | 6.6 | 6.6.1 |
| npm（`bun.lock`） | glob | 13.0.6 | 14.0.6（2 条） |
| npm | minimatch | 10.2.6 | 11.0.8 |
| Debian（`deploy/agent-sandbox/sbom.spdx.json`） | ca-certificates、tzdata | 基础镜像自带 | 无（要换基础镜像） |

glob 与 minimatch 的修复版都是 major 跳版。`osv-scanner.toml` 里已有按通告编号写的忽略（理由是 dev-only、不进运行时制品），但这次是新的通告编号，没被覆盖；同时报告有一条忽略已用不上（`GHSA-gcqx-w48m-w2h4`）。

**4. 容器 Trivy 扫描**。`artifact-gate: FAIL: artifact command failed (1): … ghcr.io/aquasecurity/trivy:0.74.0 … image --input /work/ditto-image.tar … --exit-code 1 --severity HIGH,CRITICAL --ignore-unfixed`。退出码 1 通常表示镜像里有带修复版本的高危或严重漏洞；结果文件 `trivy-backend.json` 在运行产物里，没下载过，具体条目没读。

**5. 后端分片 7**：`apps/backend/tests/integration/test_paper_five_day_preacceptance_integration.py::test_paper_five_day_preacceptance_passes_without_duplicates` 断言两个 sha256 不相等。这是已知的 [local-149](local-149.md)（制品内容漂移），不是新问题；这种串行集成用例本地阶梯不跑，只在 CI 分片里跑。

**6. Web 检查任务**：Web 单测 266 个文件、2323 条全过，任务最后败在 Codecov 上传，`Upload queued for processing failed: {"message":"Repository not found"}`。新仓库没有在 Codecov 登记，上传用的令牌还是旧仓库的。覆盖率地板在同一个任务里已经本地校验过（不低于 90%），不依赖这次上传。

## 影响

- 每个 PR 的 `CI gate` 与 `Deep CI gate` 都是红的，CI 结果暂时不能当合并依据。两个 PR 是按本地全量门的结果合并的。
- 合并冻结读的是仓库变量 `DEEP_LAYER_MERGE_FREEZE`。新仓库里没有配置 `DITTO_AGENT_PAT` 的话，读变量会得到 403，冻结机制整体离线（放行并告警）。合并 #11、#12 时「Merge freeze state」是跳过的，没有挡住合并；之后如果补了令牌，main 上深度层是红的会直接冻结合并，要先修好第 2、4 项。
- 这四项不影响本地验证，也不影响正式环境。

## 下一步

1. ~~读 OSV 条目~~ 已读（「其余四项」第 3 条）；Trivy 的具体条目在运行产物里，没下载。
2. 第 1 项（harness）已修，已开 [PR #14](https://github.com/Chevy7/ditto/pull/14)：分支 `fix/ci-harness-web-graph`，提交 `8b1f9bcdf`（第一版是 `6209cab1e`；评审后改了三处并 amend：测试里调用生成脚本不再吞输出、加 300 秒超时，这样 CI 上失败时能看到脚本自己的输出；改用 `bun run routes:generate`，不重复 `package.json` 的命令串；测试类原来写「只读真实树」，现在写明会写这一个生成文件，并留一条 `shortcut:` 注释记下取舍）。CI 的 `setup-toolchain` 本来就执行 `task bun-install`，缺的只是路由树，所以改成让这条用例在 `apps/web/src/routeTree.gen.ts` 不存在时自己执行 `bun scripts/generate-route-tree.mjs`（生成物在 `.gitignore` 里），CI 配置不用动。本地在没生成路由树的 worktree 里先复现了 CI 的失败（`assert None == [...]`），改后通过；`task harness-test` 188 passed（在第一版上跑的）；`task verify-push` 在 `8b1f9bcdf` 上退出码 0（2026-12-10 00:43–00:49：harness 188、工具链 285、Web 2,323、快车道 18,529；这个改动不欠系统测试和 PIT 车道）。没装 Web 依赖的检出仍然失败，和改前一样。规范、标准两轴由两个只读子代理各看过一遍（测试准备类改动，没另起正确性轴），没有阻断项，发现都处理了；**没采纳的一条**：让测试结束时删掉生成的文件——阶梯里这条用例与 `web-type` 并行，删了可能撞上正在读它的类型检查。遗留一点——红的那个 CI 运行里这条用例在依赖图那半之前就失败了，那半还没在 CI 的 harness 任务里真正跑过，要等 PR #14 的运行看。**2026-12-10 早：PR #14 的 CI 上「Architecture and agent harness」通过（4 分 30 秒），依赖图那半在 CI 里也跑过了；PR 已合并。**
   - 同一个早上读了 #13 与 #14 的 CI：两个 PR 的失败集合完全一样（#14 只改一个工具链测试文件，所以都不是 PR 引入的）——`Web static checks and coverage`（第 6 项）、`Security quick gate / Security gate`（第 4 项）、OSV（第 3 项）、`Platform smoke (windows-x64)`（第 2 项）、`Container build and readiness smoke`（第 4 项）、以及 **`backend-shards (6)`**。分片 7 在这两个 PR 上是通过的，换成分片 6 失败——推测是第 5 项那条用例随测试数量变化挪到了分片 6，没有读日志确认。#13 上 `Platform smoke (macos-arm64)` 被取消（CANCELLLED），原因没查。
3. 其余五项都要维护者定，其中三项需要授权：
   - OSV 与 Trivy：升级 5 个 Python 依赖和 2 个 npm 依赖、刷新 agent-sandbox 的基础镜像，属于依赖升级。glob 与 minimatch 都是 major 跳版，要先确认「dev-only、不进运行时制品」的理由还成立。我的建议：能升的升；这两个 npm 包如果仍是 dev-only，就在 `osv-scanner.toml` 沿用原理由补上新通告编号。
   - Codecov：在新仓库登记并换上传令牌（维护者操作），或把上传步骤改成失败不阻断、登记好再恢复。覆盖率地板不靠这次上传，我倾向先改成不阻断。
   - local-149：重新生成预验收制品（原有待办）。
   - Windows `fcntl`：倾向把 Windows 冒烟从深度层的选中范围里拿掉。

## 实现记录（2026-12-10）

分支 `ci/local-167-inherited-reds`，6 个提交：

| 提交 | 内容 |
|---|---|
| `86bd2f44f` | 依赖升级；`osv-scanner.toml` 删 1 条旧豁免、加 3 条带到期日的新豁免 |
| `1b5ddd244` | 深度层拿掉 Windows 冒烟；配套策略测试与文档 |
| `d4a8bdc35` | Web 覆盖率的 Codecov 上传不阻断 |
| `4923e0500` | 重放五日预验收证据（local-149） |
| `275b2dffc` | 后端覆盖率的 Codecov 上传同样不阻断（ZCode 追加） |
| `2c81bfc15` | Windows 一路的善后：去掉单项矩阵、删无消费者的任务、文档不再写支持 Windows、独有保障核对（ZCode 追加） |

**依赖升级。** `uv.lock` 变了 12 个包，没有改任何 `pyproject.toml`：filelock 4.2.8→4.3.0（修 30 条；日志里 filelock 共 30 条通告而不是票面写的 25 条，只有 GHSA-386w-3w6q-9c53 的修复版是 4.2.12，取能全部修掉的最低版）、semver 3.0.4→3.1.3（8.7 分那条）、tornado 6.6→6.6.1、opentelemetry-api 1.45.1→1.45.2、soupsieve 2.9.2→2.10（只修 1 条）。opentelemetry 八个包互相钉等号，同批到 1.45.2 与 0.66b2。filelock 与 opentelemetry-api 是直接依赖（根 `pyproject.toml` 声明了范围），新版本都在范围内。`--exclude-newer-package` 钉到最低修复版，最后用不带参数的 `uv lock` 去掉这个选项。

- **soupsieve 余 3 条没升也没豁免**：GHSA-6655-6qjp-jx7x、GHSA-7g44-g9rc-x53w、GHSA-mmhr-3c5m-f64f（HIGH），修复版是 major（3.0.2 / 4.0.0）。它只经 `jupyter → nbconvert → beautifulsoup4` 进 dev 组，不进生产镜像。
- **npm 两条补了豁免**：`bun why` 与运行时依赖闭包核对，glob 13.0.6 只经 `style-dictionary → @bundled-es-modules/glob` 引入，minimatch 10.2.6 只经 glob 引入，style-dictionary 只被 `apps/web/scripts/export-tokens/sd-oklch-transform.ts` 引用；从 `apps/web/src` 的裸导入求闭包得 364 个包，不含这三个。豁免沿用文件头的既有规则（逐条理由与到期复审日），到期 2027-01-10。删掉的 GHSA-gcqx-w48m-w2h4 已被上游撤回。
- **基础镜像两条没动**：`deploy/agent-sandbox/sbom.spdx.json` 里 ca-certificates 20250419（DSA-6572-1）、tzdata 2026b-0+deb13u1（DLA-4792-1、DLA-4854-1、DLA-4867-1）。要换基础镜像，本机没有 Docker，验证不了。
- 核对方式：本机没有 `osv-scanner`，用 osv.dev 的同一套 API 查了整份锁。PyPI 351 个包只剩 soupsieve 3 条；npm 651 个包版本的 5 条通告全部被豁免覆盖，没有未使用的豁免。没有跑真实的 osv-scanner v2.5.1 与 Trivy。本机 uv 是 0.12.13，CI 是 0.12.24。

**Windows 冒烟。** `deep-ci.yml` 的 `platform-smoke` 只跑 macOS（`macos-15`），任务名保持 `Platform smoke (macos-arm64)`。**独有保障核对**（AGENTS.md「简洁与必要性」）：被删的一路是 Windows 两条类型门（`task type-all`、`task web-type`）与一条只在 Windows 原生运行的用例（`packages/analysis/tests/unit/test_artifact_file_primitives_unit.py:111` 的 reparse point 用例）的唯一执行者，拿掉后这三项不再被验证。`task platform-web-unit` 已删：它只在被删的那一路上跑两个 vitest 文件，macOS 的 `check-web` 覆盖同一批用例。没动的：`tooling/dev/supervisor.py`、`tooling/contracts/oasdiff.py`、Taskfile venv 路径里的 Windows 分支（本地工具，没有 CI 消费者）。

**Codecov。** `backend-tests` 与 `web-quality` 两处上传都带 `continue-on-error: true`，`fail_ci_if_error` 保留。**后端这一处是 ZCode 按同因外推的**：维护者裁决时票面只点了 Web 任务；后端上传此前因分片失败被跳过而没暴露，分片转绿后会以同样的 `Repository not found` 失败。策略测试按任务逐个钉住「只有上传步骤可以带 continue-on-error、跑地板的步骤仍阻断」。票面第 6 项「上传用的令牌还是旧仓库的」不成立：12-09 日志里 `CODECOV_TOKEN` 输入为空，用的是 OIDC 令牌，原因是新仓库没在 Codecov 登记。本地阻断的是后端总行覆盖率 90% 与 Web 地板；`.github/codecov.yml` 的 backend-critical 与 patch 门只在云端。

**local-149 制品。** 生成器在隔离环境里重放（`ENVIRONMENT=testing`，各根目录与 `HOME` 指到 `/tmp`）。157 个叶子变了 12 处：5 个 `request_hash`、5 个 `reconciliation_checksum`、`evidence_hash`、时间戳 `generated_at`，其余 145 处相同，结果仍是 PASS。新 evidence hash `sha256:3dd6bcea9e27c8653b8295715b19e95f6dc59a18344b6998b8013bc8b8a71aa7`，与分片 7 日志里的实际值一致。成因两个事实已核实：`_request_hash` 把整个 `TradingRuleSet` 序列化进请求身份；`ee2448dcb` 给它加了 `delisting_first_session`。没有在旧代码上重算做二分。顺带订正两处过期记录：`manifests/Q4.json` 的条目停在 11-07，按仓库自己的 `build_gate_manifest` 重建（`manifest_hash` 变为 `60f18174…`）；`.md` 第 24 行的哈希自 #791（11-09）起就过期。

**评审与验证。** 规范轴、规格轴各由一个只读子代理看过：方向都落实、没有无关改动；规范轴指出删 Windows 一路没核对独有保障、两处文档还写支持 Windows、单项矩阵与无消费者的任务是残留，都已在 `2c81bfc15` 处理。第三轴没有另起：改动是锁文件、生成物、工作流配置与文档，没有运行时代码。实现者实跑：策略与工作流测试、local-149 集成用例（单独调用 1 passed）、依赖相关单测 63 条与集成 33 条、`bun run deps:check`、`uv lock --check --offline`、`verify_gate_manifest`，都通过；`2c81bfc15` 上 `tooling/release/tests` 与 `test_ci.py` 73 条通过。全量阶梯与远端 CI 还没跑。

**合并后预计仍红，要维护者定：**

1. `Security gate`（连带所有 PR 与 main push 的 `CI gate`）：soupsieve 3 条、基础镜像 4 条。soupsieve 要修得升到 4.0.0（major，dev-only）；基础镜像要换 `agent-sandbox` 的基础镜像。**2026-12-10 14:40 维护者：「agent相关建设先都去了，我们后续重新规划」**，随后确认**只指 Ditto 产品里的 Agent**。所以换 `agent-sandbox` 镜像这件事不再推进；但这 4 条所在的 `deploy/agent-sandbox/sbom.spdx.json` 还在扫描范围里，豁免还是放着由维护者定。CI 这条线（soupsieve 升级、后端 Codecov 放宽）不在暂停范围里，维护者还没有作答，按不动处理。试跑过一次：`uv lock --dry-run --upgrade-package soupsieve` 只会把 soupsieve 从 2.10 升到 4.1.4，不动别的包。
2. `Backend tests and coverage`：分片转绿后败在后端 Codecov 上传——已随 `275b2dffc` 放宽，这条预计转绿。
3. `Container build and readiness smoke`：**实测没有转绿**（见下面「远端 CI」）。镜像里带 HIGH 通告的运行时依赖是 semver，已修，但 Trivy 仍以退出码 1 结束；具体条目在 275 MB 的 `release-evidence` 运行产物里，没有下载。
4. `Platform smoke (macos-arm64)`：#13 上被取消过，原因没查。
5. `manifests/Q6.json` 在本次改动前就校验失败（3 条过期：Q4 清单、release-candidate-20260902、release-preflight），与本次无关，没动。

**远端 CI（[PR #16](https://github.com/Chevy7/ditto/pull/16) 在 `2c81bfc15` 上的运行，2026-12-10 13:00 读的结果）。**

- **转绿**：`Platform smoke (macos-arm64)`（Windows 一路已不在）、`Web static checks and coverage`、`backend-shards (0)` 至 `(9)`（第 7 片即 local-149 那条用例）、`Backend tests and coverage`、`Supervised backend-Web system test`、`Architecture and agent harness`。六项红里的第 2（Windows）、第 5（分片 7）、第 6（Codecov 上传）项确认修好。
- **仍红**：`Security quick gate / OSV lockfile scan`（连带 `Security gate` 与 `CI gate`）——第 3 项只修了一部分，PyPI 余 soupsieve 3 条、Debian 基础镜像 4 条没动；`Container build and readiness smoke`（连带 `Deep CI gate`）——第 4 项没有转绿。
- 另一个观察：`release-evidence` 运行产物一次 275 MB，每个深度层运行都传一份。
- **另一次观察（[PR #17](https://github.com/Chevy7/ditto/pull/17) 在 `e11231a44` 上的运行，12:35–13:07）：`Platform smoke (macos-arm64)` 失败，这一项在 #16 上是绿的。** `macOS dual-stack gates (parallel)` 一步跑了 30 分钟：后端 `test-fast` 8 个失败全是 `Timeout (>10.0s)`（`test_canonical_backtest_flow.py` 6 个、物化编排 1 个、包元数据 1 个；18,559 个通过），Web 1 个 5 秒超时（`etf-allocation-editor.test.tsx`；2,322 个通过）。#17 只改 Python 评价记录，这 9 个用例都没碰，同一套用例在它的 Linux 十个分片上都过了。判断是小规格 macOS runner 上前后端并行的超时偶发，单独记在 [local-172](local-172.md)。

## 风险

- 在这些红项修好之前，真正的 CI 回归会混在已有的红项里，不容易被发现。合并前的依据暂时只能是本地全量门。
- Trivy 与 OSV 指向同一批新通告：镜像里的漏洞多半来自锁文件里这些包，升级依赖后两项会一起转绿；基础镜像那两条要换镜像才会消。
