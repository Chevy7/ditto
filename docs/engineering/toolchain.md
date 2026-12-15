# 开发与发布工具链

Task 是根任务图；uv 管理单包 Python 工程（根 `pyproject.toml` + `hatchling`，装配 12 个逻辑能力目录，边界由原生 `tach` 守卫）；Node 24 + pnpm 10 统一 Web 依赖、构建与全部前端脚本。版本声明分别在 `.task-version`、`pyproject.toml` 的 `tool.uv.required-version`、`.python-version`、`package.json` 的 `packageManager` 和 `.node-version`；根 `mise.toml` 同步声明这组版本，便于本机通过 `mise install` 一键对齐。uv 为范围声明 `>=0.12.7,<0.13`：下界由 Renovate 跟进，上界是主版本闸门（uv 0.13 发布时人工评估抬升）；本机任意满足范围的 uv（含 Homebrew/mise 安装）均可工作，`.cache/toolchains/bin` 保留 0.12.7 精确入口；CI 经 setup-uv 的 `resolution-strategy: highest` 在范围内取最高版；Docker 构建镜像继续按 digest 固定。

## 准备与只读检查

工具来源为 [uv release](https://github.com/astral-sh/uv/releases/tag/0.12.7)、[Task release](https://github.com/go-task/task/releases/tag/v3.53.1)、[Node 官方归档](https://nodejs.org/dist/v24.20.0/) 和 [pnpm release](https://github.com/pnpm/pnpm/releases/tag/v10.34.10)。使用对应平台归档及发布校验和安装声明版本，再将可执行文件加入 PATH。CI 的 `setup-toolchain` action 从相同声明按需安装，并通过 `tooling/dev/toolchain.py --workspace python|web|both`（纯 stdlib）做按栈隔离校验：Python-only job 不再安装 Node/pnpm，Web-only job 不再安装 `uv` 或构建空 `.venv`（直接用系统 `python3` 运行 `toolchain.py --workspace web` 与 `coverage_gate.py`）。

```bash
task bootstrap                 # uv locked sync、pnpm frozen install、oasdiff 准备
task browser-install           # 已安装 Playwright 的 Chromium 与 WebKit 资产
task dev
task check
task type -- --tests
task test -- --fast
uv run --no-sync pytest path/to/test.py -q -n 0
```

普通验证使用 `uv lock --check --offline` 和 `uv sync --check --locked --offline`。后续命令使用 `uv run --no-sync`，缺环境、锁漂移或缺包均失败，不自动同步。Web 依赖由根 `pnpm-lock.yaml` 与 `pnpm-workspace.yaml` 锁定，pnpm 严格依赖隔离模式阻断未声明幽灵依赖；Node 24 直接执行 Vite、Vitest、Playwright、契约 CLI 与前端脚本，无 `bunx`/`npx` 下载回退。

pnpm 安装通过根 `pnpm-workspace.yaml` 显式固化策略（`onlyBuiltDependencies: []` 零 postinstall 脚本执行、严格隔离与无隐式提升）。只有显式安装流程下载依赖和浏览器。Ruff hook 直接调用本 worktree `.venv` 中已安装的工具；Stop 不查询版本、运行项目工具或写收据。

Task 的组合任务顺序调用前置任务，失败立即传播；构建完成后才能消费其输出。验证没有结果缓存。`.venv`、`.cache` 和构建输出属于各自 worktree；uv/pnpm 下载缓存和校验后的 oasdiff 归档可共享。

## Python 迁移记录

基线为提交 `2e8b8818634275a4eba60b460d01434966ab5b15` 的 `pixi.lock`。包级映射见 [toolchain-package-mapping.csv](toolchain-package-mapping.csv)：记录平台、原包名/版本、来源和新 PyPI 分发版本。首次求解以原锁约束种子，随后删除种子；已验证所有解析版本与平台 marker 保留，维护时无需更新第二份版本约束。

唯一已确认的必要运行时版本调整：macOS 的 Conda Prefect 3.8.1 对应 PyPI 分发要求 FastAPI ≥0.139，与项目 <0.137 冲突，因此采用原 Linux/Windows 已锁定的 Prefect 3.6.24。原锁的 `pydantic-extra-types==2.11.2` 已被 PyPI 撤回（非安全原因）；本次保留，后续依赖更新单独审查。

开发解释器使用固定 uv 版本所分发的 python-build-standalone CPython 3.13.14；项目只接受 uv managed Python。生产容器在固定 digest 的 distroless Debian 13 base 上运行 CPython 3.13.14，并把构建阶段的 uv、pip 和源码 checkout 排除在最终镜像外；显式禁止解释器下载。两者来源不同，不能仅凭同一 Python 版本宣称原生 ABI 相同。

Conda 的 NumPy/BLAS、DuckDB、Polars、Lupa 由 PyPI wheel 提供；Conda 引入的 Lua、Graphviz/GTK 等系统组件不作为独立 Python 依赖复制；实际 Prefect 内存队列的 Lua 能力由 Lupa wheel 验收。`no-build` 禁止第三方源码编译；本地单包 `ditto` 经 `hatchling` 离线构建。`uv.lock` 支持范围已于 2026-12-15（`local-185` Batch 4）扩展为 **Linux x86_64**、**Linux ARM64 (`aarch64`)** 与 **macOS ARM64**，匹配双架构 OCI 容器镜像（`linux/amd64` + `linux/arm64`）与 macOS 原生 `ditto serve` 交付；锁定解析不替代各平台的真实执行证据。

```bash
# 显式准备独立生产环境，不修改开发 .venv
UV_PROJECT_ENVIRONMENT="$PWD/.cache/production-venv" \
  uv sync --locked --no-dev --no-editable
```

生产容器（`deploy/docker/Dockerfile`）构建双架构单镜像（`linux/amd64` + `linux/arm64`），仅复制非 editable 环境、固定 Python 运行时、预构建静态 Web（`/opt/ditto/web`，由 `DITTO_WEB_DIST_DIR` 同源托管）、必要系统库与配置，并通过 `ditto serve --workers 1` 单进程启动，不复制源码 checkout、uv 或 pnpm。当前发布按 [.github/workflows/release.yml](../../.github/workflows/release.yml) 和 [artifact gate](../../tooling/release/artifact_gate.py) 验证三清单版本一致性、镜像/Web 制品身份、非 root Trivy `:ro` 扫描、SPDX SBOM 绑定、checksum 与 GHCR OCI attestation。环境摘要的输入由 [environment_identity.py](../../tooling/release/environment_identity.py) 定义。

release-cohort 注册链、copied-library source provenance SPDX、release inputs 和 bundle stdlib verifier 已退役，历史 cohort 与其自带 verifier 保留原提交语境。活跃的 [Web/API 兼容策略](../../contracts/openapi/README.md) 仍校验 allowlist 字节身份，要求精确匹配并拒绝隐式兼容。

## CI 时长基线

通过 run 34100716341（`cosmos-arc/ditto run 34100716341`） 中，`Backend tests and coverage` 约 31 分 44 秒，整轮 CI 约 33 分 18 秒；16,501 个测试通过、74 个跳过。最慢的真实测试组为 scheduler capacity `[2]` 345.70 秒、capacity `[4]` 300.20 秒和 128-candidate backend e2e wrapper 303.20 秒。它们在 job 内并发，但合计占据主要窗口；这不是 public repo quota、`TUSHARE_TOKEN` 或 release scanner 造成的。release 扫描共享 Trivy DB volume，避免最终镜像与来源镜像扫描重复下载漏洞库。

2026-09-12 的排队/执行分解结论（15 个 PR runs）：排队中位数约 3 秒，full 门执行中位数
16.4 分钟（分片后 backend-shards ~14 分钟为关键路径，后置阶段串行叠加），docs 类 0.4
分钟；详见 [PR 验证时长诊断](../research/2026-09-12-pr-duration-diagnosis.md)。


### 2026-09-08 有限反馈诊断

迁移后的样本不能与上述单 job 旧基线直接比较。以下时间来自 Actions 的 run/job/step
时间戳，包含对应层级的调度与收尾，不等同单项测试耗时。

| 样本 | 整轮 | 后端分片 2 / 3 | macOS gate job |
| --- | ---: | ---: | ---: |
| #110 PR，34202493420（`cosmos-arc/ditto run 34202493420`），扫描误报及宿主修复 | 16m25s | 13m21s / 13m39s | 13m24s |
| main，34232894885（`cosmos-arc/ditto run 34232894885`），第三批广泛治理变更 | 16m49s | 13m42s / 13m29s | 13m17s |

两组后端慢分片的实际 `Run isolated shard` 步骤为 774–790 秒；macOS 的准备步骤
34–42 秒，backend gate 482–515 秒，Web gate 217–254 秒。由此可定位到测试执行
窗口，不能归因为单纯下载或队列等待。小改动也可能选择完整高风险门；这两个样本
不足以估计所有普通 PR 的分位数，更不能证明削减门禁或增加 runner 的收益。

后续仅在需要优化反馈时间时，先从慢分片的测试级记录和分配方式判断负载是否失衡，
同时保留平台验收边界。旧本地 #110 记录中的 OCI timeout 用例曾为 9.16 秒超过
8 秒，其单文件复测通过；这是调度敏感性的线索，不是放宽上限或增加重试的依据。
本次未修改分片、超时、coverage、runner 额度或验证收据政策。

进一步复核见 Issue 127（`cosmos-arc/ditto#127`）：本轮提交检查
又遇到 orphan-pipe 用例总耗时 8.05 秒。现有物理用例的 24 次八并发探测中有 6 次
失败；阶段测量另一次复现发现 inventory 为 5.37–6.63 秒，而运行仍约 3.005 秒，
清理不足 0.1 秒。原断言把另有 15 秒上限的 inventory 探测混入了运行阶段的 8 秒上限。
测试现在从 fake CLI 实际完成 inventory 的时间开始计量，仍包含运行启动与清理，
并增加 6 秒慢探测反例；生产实现和全部超时不变。该发现解释了已捕获样本，
不扩大为所有历史计时失败的根因，也不据此默认降低测试并发。

### 2026-09-27 验证阶梯与分片基线（Issue 318（`cosmos-arc/ditto#318`））

测量条件：分支 `perf/318-verify-baseline` @ `b7d2e8ee`（origin/main，#316 后）、macOS
ARM64、uv 热缓存、无并行负载；长链条顺序执行避免争用，每命令单次实测。阶梯各级耗时
为组件之和（命令构成当时与 pre-push 分级一致；#340 后同一阶梯归 `task verify-push`
与 `check-changed`，pre-push 只核对身份/范围，见 agent-harness 文档）。

组件实测：

| 组件 | 命令 | 实测 |
| --- | --- | ---: |
| Ruff lint | `task lint` | 0.2s |
| Ruff format 检查 | `task fmt-check` | 0.1s |
| 类型（全仓） | `task type-all` | 40.6s |
| 类型（仅测试） | `task type -- --tests` | 22.6s |
| skills 验证 | `task harness-validate` | 1.2s |
| Web 全检 | `task check-web` | 135.6s |
| fast 测试 kernel | `task test -- --fast packages/kernel/tests` | 4.3s |
| fast 测试 application | `task test -- --fast packages/application/tests` | 191.3s |
| fast 测试 backend | `task test -- --fast apps/backend/tests` | 129.6s |
| PIT 专项（串行，本地链条；CI 由分片承载+证据核验 #350） | `task pit` | 59.6s |
| 系统测试 | `task test-system` | 377.4s |
| 全量门 | `task check` | 507.1s |
| 单个测试文件 | `pytest <file> -q` | 2.6s |
| collection 探针（仅源码档执行） | `--fast --collect-only` | kernel 3.2s / application 22.0s |

阶梯各档合计（组件相加，探针按 owner 计入单包源码档）：

| 档位 | 合计 |
| --- | ---: |
| 纯 docs | ≈0（无命令） |
| skills | 1.2s |
| 纯 web（不含 web-input 路径） | 135.6s；触及 specs/prototype 等输入路径时另加 `task web-prototype`（未实测） |
| 仅测试文件（单文件样本） | ≈25s（该档不执行 collection 探针；删除测试或改动非 py 夹具时按 owner 目录整跑，时长升至该包套件量级） |
| 单包后端 kernel / application（含探针） | 48s / 254s |
| 单包高危 application（含探针） | 314s |
| 跨包 / root / unknown（`task check`） | 507s |
| 跨栈/契约再叠加 `test-system` | 884s |
| 最高实测组合（check + test-system + pit，不含条件性 web-prototype 门） | 944s ≈ 15.7min |

观察：#322 只降档纯后端多 owner 档（契约/跨栈/根路径折叠条件保持全量）。配对对比——
纯后端跨包高危（application + backend）现行 ≈589s（探针 + `task check` + pit），#322 后
估算 ≈444s（约 -25%）；契约/跨栈叠加 `test-system` 的 944s 组合不在 #322 降档范围。

2026-09-28（#330 B1）同机复测 fast 车道：表达式去层级化后（`not slow and not serial
and not e2e and not snapshot and not sandbox_live and not capacity`，integration 目录项
因 blanket serial 退出、低成本显式集成/contract 项进入），kernel 285 例 3.3s、
application 4295 例 124.6s/134.5s（两复测；改动前同机 4469 例 110.5s——组成不同：
-174 个 integration 目录项、+61 个低成本集成项，墙钟在本机方差内持平，收益是选择
语义稳定而非时长）、backend 2108 例 62.3s。上表其余组件构成未变。
`task type-all` 40.6s 为全仓检查，单包档也整付（记录观察，本票不改）。

#### 2026-12-08 复测：系统测试车道并发与快车道并发（local-163，PR C）

`task test-system` 原为 39 条车道串行、遇错即停；现为 `primary` 串行加 31 条夹具
车道有界并发，全部跑完再汇总失败。`--lane <名>` 只复现一条车道（`'primary'` 或
spec 名，可重复）；`--workers` 默认 `min(4, cpu_count // 2)`，并发时每条车道按核数
均分 Polars 等原生线程池。同机（macOS ARM64、8 核、共享机）实测：

| 配置 | 起跑时一分钟负载 | 墙钟 | 结果 |
| --- | ---: | ---: | --- |
| 串行基线（main `105ad08a8`，39 spec） | — | 18.7 分钟 | 39 spec 通过 |
| 并发 4 路，未按耗时排序 | 4.0 | 380.9s | 32/32 车道通过 |
| 并发 4 路，按耗时倒序 + 线程均分，夹具就绪 30s | 11.5 | 457.2s | 31/32，1 条夹具就绪超时 |
| 同上，夹具就绪 60s（最终代码 `836ed184e`） | 6.6 | 395.7s | 32/32 车道通过 |

各行负载不同，不能当同负载对比。第三行暴露的夹具就绪超时来自并发抢核：串行时期的
30s 期限在四条最重的 Polars 夹具同时起跑后不够用，夹具 API 的就绪期限改为主车道
同等的 60s；Playwright 全局超时与各 spec 的断言超时未动。线程一律限 1 个的方案实测
把 `backtest-decade` 从 125.3s 拖到 142.8s，故改为均分。单车道复现
`task test-system -- --lane backtest-nav`：车道 17.0s（含首次 Web 构建 44.3s）。

同一台机器上，全量阶梯的快车道 `-n auto`（8 个工作进程）在一分钟负载 11 以上会把
`test_planning_process_unit.py` 里约 4 秒的用例推过 10 秒硬顶（当晚两次各 2 条，单独
串行重跑全过）。夜链进程退出后用
`PYTEST_XDIST_AUTO_NUM_WORKERS=4 POLARS_MAX_THREADS=2 task verify-push` 退出码 0：
快车道 18,511 通过、17 跳过，235.7s（8 个工作进程时 256–266s）。用例范围与 10 秒
硬顶不变；判断夜里能否起重活看夜链进程是否退出，不看钟点。

### 2026-10-06 类型门覆盖完整性（Issue 539（`cosmos-arc/ditto#539`））

排查 #533 时发现 `pyright.tests.json` 的 `packages/*/tests` 单星 glob 在
basedpyright 中不展开（仅 `**` 生效）——12 个包 1020 个测试文件长期在类型门
外；`apps/backend/src` 248 个生产文件也仅是生产门的 extraPaths 而从未被报告。
同批修复：include 全部改字面目录清单（含根 `tests/`），生产门 include 显式纳
入 `apps/backend/src`，并真修暴露出的 backend 29 错与根 tests 5 错（其中
`r3_live_planning_builder` 三处为 #410 改名漏改的运行时断裂）。

语义与维护：

- ~~tests 门存量债（2480 错，按包分布见 #539）钉在入库 `pyright.tests.baseline.json`~~
  **已退役（#540 三批清零，2026-10-07）**：baseline 文件、`baselineFile` 配置与
  `.gitignore` 白名单已随清零移除，tests 门回到零基线的严格态。历史语义存档：
  baseline 曾按 规则+列宽+行数 对齐匹配（不含行号），同文件同规则同列宽的
  「修一增一」交换会被吸收到下轮重生成之前；绿档运行存量缩水时 basedpyright
  会自动改写 baseline（1.39.9 无 CLI 关闭项）。
- `tooling/quality/tests/test_type_gate_coverage.py` 守卫（已随 `local-180` Phase 5B 切换至 `ty.tests.toml` 与 `pyproject.toml [tool.ty]`）：tests include 必须与磁盘 19 个 tests 目录集合完全一致、禁用通配符、生产门必须覆盖全部 12 个能力目录 `src`/`tooling`/`scripts`、tests 门不得挂任何 baseline——新目录/新 tooling tests 目录不登记即红，杜绝静默漏保。

CI 侧（9 次成功全量 PR + 3 次后端 squash push，2026-09-27 取样）：

- PR 全量 wall 778–831s（如 run 36301251107（`cosmos-arc/ditto run 36301251107`））；
  关键路径 = backend-shards 最慢片 510–536s → Backend tests and coverage 242s；
  backend-capacity 已独立（196s）；macOS smoke ~584s 并行不在关键路径。
- 分片失衡：9/9 次运行均失衡，跨运行汇总最快片 320–367s、最慢片 510–536s；单次运行内
  最慢/最快比值为 1.42–1.64（如 367s vs 521s、320s vs 526s）。均衡分片后关键路径预计可省
  约 150–190s；是否做时长感知分片由后续票裁决。
- push 到 main 已收窄：ci.py 对 push 信任 PR 已验证的等价内容，仅补跑跨平台冒烟
  与常驻安全检查。#313/#310/#311 三次后端 squash push（runs
  36276650225（`cosmos-arc/ditto run 36276650225`）、
  36275553446（`cosmos-arc/ditto run 36275553446`）、
  36263324989（`cosmos-arc/ditto run 36263324989`））均只执行
  Repository policy / Platform smoke / Security 组，backend-shards、backend-tests、web
  覆盖率/构建/原型/系统测试等专属 job 不再重跑；平台冒烟在 push 仍重跑 macOS
  `check-backend`/`check-web` 与 Windows `type-all`/`web-type`（Windows 一路已于
  2026-12-10 拿掉，平台冒烟只剩 macOS）——后端与 Web 的基础门
  在 push 有实质重跑，去重的只是分片全量、覆盖率、契约与系统测试等重门。2026-09-18 诊断中"push 到 main 一律全量 16 分钟"的描述
  不再成立。

### 2026-12-08 受影响范围阶梯（[ADR 0011](../adr/0011-ci-verification-scope.md) 补充）

测量条件：分支 `perf/b-affected-ladder` @ `3b2f79098`、macOS ARM64、**共享机器**
（其他会话的负载在 4.5–27 之间，没有取得无并行负载的窗口）；取三个已合并提交的改动集，
在当前树上用 `run_affected` 各跑一次。快车道的 10 秒每用例硬顶会把
`test_merge_freeze_state_machine`、`test_generated_contract_ids_are_selected_after_collection`
这类工具链用例判成超时，下表中、大两行各含这类失败。当时把它记成「负载高时的假失败」是错的：
这两条空载单独跑也要 15 秒和 23 秒（见下方 2026-12-09 的修复）。

| 改动集 | 选中测试路径 | 受影响阶梯 | 开始时负载 |
| --- | ---: | --- | ---: |
| `23df29a03`（ops，3 个源文件，import 语句有变化） | 11 | 41s：lint-imports 22s，快车道 19s，arch-smells 11s | 4.5 |
| `623b77d6a`（data，高危） | 418 | 219s：PIT 219s，快车道 113s，type-all 68s | 10.7 |
| `2f3fbd4c5`（PR #6，高危） | 1,151 | 323s：PIT 323s，快车道 249s，type-all 72s | 13.4 |

同日同机的旧阶梯量级：`task check` 的快车道全量约 235 秒（负载 22–37 时）加静态检查
（`type-all` 约 36 秒、`arch-check` 含 `lint-imports` 约 40 秒）；`task pit` 全量 287 秒
（负载 5.3，1,258 例）。高危档旧阶梯合计 12.5–15.5 分钟。

观察：

- 叶子改动接近静态检查的固定成本：`arch-smells` 约 11–13 秒，import 语句变了才跑的
  `lint-imports` 约 22–25 秒，类型限定到改动文件及导入方时 1–2 秒。
- 高危改动受 PIT 车道限制：PIT 用例集中在 application、data、backtest 的集成测试里，
  选中 418 个文件时的 PIT 车道（219 秒）与全量 `task pit`（287 秒）相差不大。PIT 用例
  必须串行，这部分没有压缩。
- 选中量偏大的来源是包级 `conftest.py`：它们导入大量生产代码，那些模块一改，整棵包的测试
  都受影响。69 个已合并提交的中位选中量是 531 个测试文件（全仓 1,432 个）。
- Web：`tsc -b` 在这组 `noEmit` 项目上每次全量约 30 秒（TypeScript 6.0.3 报
  「output file … does not exist」而判定过期，把 `noEmit` 直接写进各项目配置也不变），
  `web-lint` 1 秒，`web-architecture` 3 秒；按依赖图选出的单测 39 个文件约 20 秒
  （全量 266 个文件、2,323 例约 106 秒）。

### 2026-12-09 修复：工具链测试不进快车道（local-166）

上表中、大两行里的两条失败不是负载造成的。在 `b0e731cbd` 上空载单独计时
（`pytest <nodeid> -n0 --no-cov --durations=3`，macOS ARM64，解释器启动 18 毫秒）：
`test_merge_freeze_state_machine` 15.4 秒（被测的冻结管理脚本在写冻结失败时按 5 秒间隔重试），
`test_generated_contract_ids_are_selected_after_collection` 23.2 秒（嵌套启动带两个工作进程的
pytest）。受影响阶梯把 `tooling/` 下被选中的测试交给 `scripts/test.py --fast`（`--timeout=10`），
所以 PR #8 合并后改动生产代码的分支本地 `task verify-push` 必红；全量门与远端 CI 的工具链测试走
`task tooling-test`，不受影响。

修复（`98c77aa96` 起）：`tooling/` 下的选中测试分到单独一条工具链车道（`-n0`、用例范围等于快车道
加 PIT 车道、默认 600 秒上限），与 PIT 车道同时开始，自带 junit 证据。验证见票面 local-166。

### 2026-12-11 Phase 0 CI 瘦身与按栈隔离基线（`local-179` Batch 0A/0B/0C）

Batch 0A–0C 对本地与远端 CI 执行了五项结构提速与隔离修复（代码事实见 `setup-toolchain/action.yml`、`ci.yml`、`deep-ci.yml`、`security.yml` 与 `deploy/docker/Dockerfile`）：

- **按 Workspace 隔离运行时**：`tooling/dev/toolchain.py --workspace python|web|both` + `setup-toolchain` 条件安装，Python-only job 跳过 Node/Bun，Web job 跳过 `uv`/`.venv`。
- **消除重复构建与全史克隆**：纯后端快速门移除无消费者的 `web-build`；`deep-ci.yml` 新增单次 `deep-web-build` 共享 `apps/web/dist` 给 `system-e2e` 与 `container-smoke`（后者切为 `workspace: python`）；`architecture-harness` 回归浅克隆；PR 快速门 `gitleaks` 改扫 `base..head` 增量（全史保留在 `push`/`schedule`/`full-analysis`）。
- **消除 5× pytest 重复收集**：`slow_test_gate.py --markers build/marker-dump/markers.json` 直接复用同 run 的 `marker-dump` 工件。
- **macOS `platform-smoke` 缓存与零争用**：按月槽缓存 Homebrew `libomp`；原并行执行 `check-backend & check-web` 在 3 vCPU `macos-15` runner 上与 `scripts/type.py --all` 并发双跑 `basedpyright` 产生严重 CPU 争用（导致 Vitest 5s 交互测试超时、单次膨胀至 20–24 分钟），改为顺序先 `task check-web` 后 `task check-backend`。
- **容器构建分层缓存**：`deploy/docker/Dockerfile` 统一 Debian 13 (`slim-trixie` + `distroless/*-debian13`) 并拆分 `--no-install-workspace` 第三方依赖层，接入 BuildKit GHA cache（`--buildx-cache-scope`）。

### 2026-12-14 Phase 5B 原生极速静态工具链切换（`local-180`）

完成三轨静态工具链向 Go/Rust 原生工具的正式切换并退役 Phase 5A 影子套件与陈旧 `win32/AMD64` 锁标记（主机与 `uv` 支持平台收敛为 `Linux x86_64` + `macOS ARM64`，OCI 容器维持单架构 `linux/amd64`，`linux/arm64` 显式延后）：

- **Web（Batch 5B-1，PR #41 `741b9251d`）**：`typescript==7.0.2`（`tsgo`）+ `dependency-cruiser==18.9.1`（`@swc/core`）+ `@typescript/typescript6` 离线 OpenAPI codegen 隔离桥接；`task web-type` 实测 `~3.1s`（热跑，较 TS 6 ~30s 提速 ~9.6×）。
- **Python 架构边界（Batch 5B-2，PR #42 `30891924b`）**：`tach==0.35.3` + 声明式 `tach.toml`（175 模块 + 13 条接口）+ 统一 12 包硬链接与全 1,076 文件/全深度兄弟 SCC 运行器 `tooling/quality/tach_check.py` + 单遍 `tooling/quality/package_hygiene.py`；退役 `.importlinter` 并将 `check_architecture_smells.py` 从 1,945 行压至 **297 行**；并行 `task arch-check` 中位 `1.90s`（较 ~37–40s 提速 ~20×）。
- **Python 类型检查（Batch 5B-3 收官）**：Astral `ty==1.4.0` 取代 `basedpyright`（移除 `nodejs-wheel-binaries`、`pyright.tests.json`、9 份陈旧 `typings/` stub 与 `scripts/type.py` macOS 5GB V8 堆补丁）；Ruff 精准开启 `ISC001`/`ISC002`；退役 `.github/workflows/toolchain-shadow.yml` 与 `tooling/quality/shadow/`，常驻 `tooling/quality/tests/test_static_gate_probes.py` 守护故障拦截力。
- **同机实测（macOS ARM64，2026-12-14）**：Python 全仓静态门（`lint 0.09–0.16s` + `fmt-check 0.09s` + `type-all 1.66–1.70s` + `arch-check 1.90–2.04s`）串行合计 **`3.93–3.94s`**（旧基线 ~75–95s，提速 ~20×）；Web 核心静态门（`web-lint 0.75s` + `web-type 3.13s` + `web-architecture 2.13s`）热跑 **`6.01s`**（完整 `web-static` 含 4 项 token 门与 16 路由门 `10.34s`），双栈并发核心静态门墙钟 **`~6.0s`**；受影响阶梯 `verify-push` 叶子改动（含 import 变动，19 测试文件）静态门并行 `2.1s`、全阶梯 **`28.87s`**（高影响 84–93 测试含 PIT 改动静态门 `1.4–2.4s`、全阶梯 `81.6–82.5s`，较旧基线 `219–323s` 提速 ~3–4×）。

### 2026-12-14 工程收口 Batch 2：Python 单包化 + 原生 `tach` + Node 24 / pnpm 10（`local-183` / ADR 0022）

收束双栈工具链与 `tooling/` 复杂度（零放松任何边界与覆盖率红线）：

- **Python 单包工程（T2.1）**：删除全部 12 份子包 `pyproject.toml`，统一至根 `pyproject.toml`（`name = "ditto"`，`hatchling` 后端装配 12 个逻辑能力目录），`package_hygiene.py` 精简为纯 AST 守卫（`ditto_kernel` 零第三方依赖、`cvxpy` 仅限 `ditto_portfolio`、零跨包公开 re-export）。
- **原生 `tach` 与统一影响图（T2.2）**：退役 `.tach/stage-*` 硬链接暂存目录，`tach_check.py` 与 `impact_scope.py` 直接消费原生 Rust `tach`（`tach.extension.DependentMap`）；`ci.py`/`main_evidence.py` 归位 `tooling/ci/`；`runner.py` 统一调用 `task type-all`。（注：当时设定的 `tooling/ ≤ 15,000 LOC` 硬行号红线已按 [ADR 0023](../adr/0023-delivery-reliability-closure-and-merge-freeze-retirement.md) 正式废除，改以防绕过、零误杀、反馈速度与证据完整性治理。）
- **Web 全面迁至 Node 24 + pnpm 10（T2.3）**：退出 Bun，删除 `bun.lock`、`bunfig.toml`、`.github/actions/setup-bun/` 与 5 份双运行时/覆盖率/SWC 胶水脚本；启用根 `pnpm-workspace.yaml`（`onlyBuiltDependencies: []` + 严格隔离）与 `pnpm-lock.yaml`，采用原生 `@vitest/coverage-v8`、原生 `dependency-cruiser` CLI、Node 24 原生 TS 执行（`export-tokens.ts`）与 `node --test`；仅保留带 TS7 退役条件的 `tooling/contracts/openapi-typescript-compat-loader.mjs`。

### 2026-12-15 工程收口 Batch 4：双端同构交付与 CI 精准分层降本（`local-185` / ADR 0022）

- **原生单进程工作站（T4.1）**：新增 `ditto serve` 与可选 `DITTO_WEB_DIST_DIR` 同源静态 Web 托管（SPA 回退、同源 `/ditto-runtime-config.json` 与同源 loopback CORS 放行）、`deploy/macos/org.ditto.workstation.plist.template` 与根 `mise.toml`；移除 dead CLI（`init dq`、`ops factor-ic`）与 `Taskfile.yml` Windows 死分支，修复 `ditto version` 动态版本与 `ditto init db`。
- **单镜像双架构 GHCR 发布（T4.2）**：`pyproject.toml`/`uv.lock` 补齐 `linux/aarch64` 并移除 `[tool.commitizen]`；`deploy/docker/Dockerfile` 与 `docker-compose.yml` 收敛为内嵌静态 Web 的单服务双架构（`linux/amd64` + `linux/arm64`）distroless 镜像并消除 `/var/lib/ditto/state/state/` 双重嵌套；`artifact_gate.py` 支持本机架构检测、非 root Trivy `:ro` 挂载、三清单版本一致性校验、PR 只读 BuildKit 缓存与静态 Web 烟测；`release.yml` 推送 `ghcr.io/chevy7/ditto` 并对 OCI index digest 签发 attestation + `--generate-notes`。
- **CI 精准分层与供应链加固（T4.3）**：`tooling/ci/ci.py` 拆分 `backend-high-risk` 与 `fullstack-high-risk`；`macos-15` `platform-smoke` 收敛至 `main` push/周度/dispatch 且仅跑平台敏感子集（含按版本钉死的 Playwright 缓存）；`@pytest.mark.capacity` 并入 `deep-ci.yml` `system-e2e` 并退役独立 `backend-capacity` job；拆分无写权限 `security-quick.yml`，移除废弃 Codecov 上传/`id-token: write`/`slow_test_gate --report`/`web-dist-*` 上传；`.pre-commit-config.yaml` 外部钩子全部钉死 40 位 commit SHA，`gitleaks` 切至 `ghcr.io/gitleaks/gitleaks`。

### 2026-12-15 工程收口 Batch 5 与交付可靠性收口（`local-186` / `local-189` / ADR 0023）

- **Batch 5 本地极速闭环实测（`local-186`，macOS ARM64）**：拆分重型包级 `conftest.py` 与高扇入测试、并行化安全 PIT 套件后，单次常规改动经原生 `tach map` 中位选测比例降至 **9.59%**（85.0/886 全测；非 tooling 9.70%），高风险 `task verify-push` 实测 **43.42s**（`< 45s`），本地 `task pit` 全量 **32.50s**（367 并行 20.06s + 19 串行 12.44s，386 passed / 0 skipped）；新增 4 套量化域 Hypothesis 属性测试、结构化失败摘要（`--format json`）、纯本地脱敏遥测与 3 项按需项目 Skill。
- **ADR 0023 治理收口（`local-189`）**：正式废除诱发代码与测试过度压缩的 `tooling/ ≤ 15,000 LOC`（生产 `≤ 8,500 LOC`）硬行号红线，改以真实工程效果指标（0 已知 PreToolUse 绕过、0 误杀、本地与远端统一 JUnit 执行证明、只读 `routes:check` 确定性比对、`AGENTS.md` 纳入 `harness-validate` 门禁）治理；同步退役全局 `DEEP_LAYER_MERGE_FREEZE`，转为 PR 并行等待 `CI gate` + `Deep CI gate` 与 GitHub 服务端 `ditto-main` Ruleset 强门禁，纯文档/纯技能主干推送跳过 `macos-15` 并清除废弃 `libomp` 步骤。

## 本次本机证据

2026-09-07 在同一 macOS ARM64 主机上比较迁移前后 Bun 效率。两侧均为独立临时 worktree、Bun 1.3.14、独立空安装缓存；冷安装执行一次 `bun ci --frozen-lockfile`，热安装立即用同一缓存重复执行。常用根检查在已准备环境上分别执行各自的 `web-type` 入口。

| 快照 | Bun 冷安装 | Bun 热安装 | 常用根检查 |
| --- | ---: | ---: | ---: |
| Pixi 基线 `2e8b8818` | 5.50 秒 | 0.02 秒 | `pixi run -e dev web-type` 20.96 秒 |
| uv/Task 迁移分支 | 9.91 秒 | 0.03 秒 | `task web-type` 21.47 秒 |

基线 Web 检查使用宿主 Node 24.18.0，迁移分支使用固定 Node 24.20.0。冷安装受网络波动影响明显，以上数字仅定位异常退化，不设任意性能门槛。Web 构建、208 文件/1757 项覆盖率测试、719 项原型测试、真实 API smoke 和 22 项优化器测试已通过。最终平台/整仓结果以本次实施记录及 CI 为准，不能由本页推断未运行的平台通过。

## 本地工具的独立路径

工具归档可解压到当前 checkout 的 `.cache/toolchains/`，入口放到其中的 `bin/`；
入口应解析到本 checkout 内的固定版本工具，不能指向已合并分支的其他 worktree。
从根目录设置 `export PATH="$PWD/.cache/toolchains/bin:$PATH"` 后运行 `task toolchain-check`。
这只影响当前 shell，不改写全局 Node/pnpm/uv 设置。旧 Pixi 环境的处置依据见
[本地处置规则](knowledge-lifecycle.md#本地处置)；安装依赖不是删除真实状态的理由。
