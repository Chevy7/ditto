# 开发与发布工具链

Task（`Taskfile.yml`）是唯一跨栈任务图；`uv` 管理单包 Python 工程（根 `pyproject.toml` + `hatchling`，统一装配 12 个逻辑能力目录，模块边界由原生 Rust `tach` 守卫，类型检查由 Astral `ty` 执行）；`Node 24 + pnpm 10` 统一管理 Web 依赖、构建、TypeScript 7.0（`tsgo`）类型检查与全部前端校验脚本。

版本声明分别位于 `.task-version`、`pyproject.toml`（`tool.uv.required-version`）、`.python-version`、`package.json`（`packageManager`）和 `.node-version`；根 `mise.toml` 同步声明这组版本，供本机 `mise install` 一键拉齐（由 `test_repository_policy.py` 强制一致性校验）。`uv` 采用范围声明 `>=0.12.7,<0.13`：下界由 Renovate 自动跟进，主版本上界由人工评估抬升；Docker 构建镜像继续按 digest 固定。

## 准备与只读校验

工具官方归档来源：[uv release](https://github.com/astral-sh/uv/releases/tag/0.12.7)、[Task release](https://github.com/go-task/task/releases/tag/v3.53.1)、[Node 官方归档](https://nodejs.org/dist/v24.20.0/) 与 [pnpm release](https://github.com/pnpm/pnpm/releases/tag/v10.34.10)。CI 的 `.github/actions/setup-toolchain` 从同一组版本文件按需安装，并通过纯标准库 `tooling/dev/toolchain.py --workspace python|web|both` 做按栈隔离校验（Python-only job 不装 Node/pnpm，Web-only job 不装 `uv`/`.venv`）。

```bash
task bootstrap                 # uv locked sync、pnpm frozen install、oasdiff 准备
task browser-install           # 安装 Playwright Chromium 与 WebKit
task dev                       # 受监督启动隔离 API + Web 开发对
task check                     # 跨栈快速门（并行静态门 + fast tests）
task type-all                  # Astral ty 生产源码 + ty.tests.toml 测试全量类型检查
task arch-check                # 原生 tach 边界 + package_hygiene + 架构异味检查
task test -- --fast            # 快车道测试
task verify-macos              # 本机切版候选 SHA 隔离执行四项 macOS 原生/环回/WebKit 专项验收
```

常规检查始终以只读离线锁校验（`uv lock --check --offline`、`uv sync --check --locked --offline`、`uv run --no-sync`）运行：缺环境、锁漂移或缺包均直接失败，绝不在检查任务中暗自联网安装或改写锁文件。Web 依赖由根 `pnpm-lock.yaml` 与 `pnpm-workspace.yaml`（`onlyBuiltDependencies: []` 零 postinstall 脚本、严格隔离禁止幽灵依赖）锁定；Node 24 直接执行 Vite、Vitest、Playwright、契约 CLI 与 `apps/web/scripts/*`，禁止 `npx` / `pnpm dlx` 在线拉包回退。

## 提交前整理

先用 `git status --short`、`git diff`、`git diff --cached` 区分本批、混合与无关改动，另看未跟踪文件。编辑中按需运行测试。仅对本批独占文件定向处理，例如在根执行 `uv run --no-sync ruff check --fix -- <文件>` 和 `uv run --no-sync ruff format -- <文件>`，在 `apps/web` 执行 `./node_modules/.bin/biome format --write -- <文件>`。混合文件仅处理本批片段。复核实际差异后手动选择暂存范围，不默认全仓改写或追加暂存。

沿用 `task pre-commit-install` 安装 Git 三阶段。提交时 pre-commit 暂存未入索引的补丁，并按暂存版本运行以下检查。

- `ruff-lint` 运行 `ruff check --no-fix`，`ruff-format-check` 运行 `ruff format --check`，`biome-check` 保持只读。检查失败时定向修复并复查索引和工作区。基础文件、主干、ty、gitleaks 与 commit-msg 检查保留。
- 末尾空白和文件末换行仍可改写文件。末换行整理继续排除 `docs/evidence/` 内 JSON。复核并重新暂存所需片段。
- 推送前先确认 `git status --short` 为空。pre-push 的 `push-identity-scope` 核对 HEAD、检查时可见的工作树和范围，展示待执行计划。留意 [pre-commit 暂存未提交差异的限制](agent-harness.md#推送范围验证)。未知范围按原规则扩大。送审前显式运行 `task verify-push`，高风险范围按[交付约定](development-workflow.md)跑完整阶梯。

## Python 运行时与双架构容器构建

- **受管解释器与三平台锁**：开发态统一使用 `uv` 托管的 CPython `3.13.x`（`requires-python = ">=3.13,<3.14"`）。`uv.lock` 锁定 **Linux x86_64**、**Linux ARM64 (`aarch64`)** 与 **macOS ARM64** 三平台且强制零跨平台版本分裂（由策略测试守卫），完整覆盖双架构容器与 macOS 原生 `ditto serve` 交付。
- **独立非编辑态生产环境**：
  ```bash
  UV_PROJECT_ENVIRONMENT="$PWD/.cache/production-venv" \
    uv sync --locked --no-dev --no-editable
  ```
- **单镜像双架构容器（`deploy/docker/Dockerfile`）**：在固定 digest 的 Debian 13 构建阶段离线构建单包 `ditto` wheel，最终阶段采用无 shell 的 Debian 13 distroless 基础镜像，仅复制非 editable Python 运行环境、预构建静态前端（`/opt/ditto/web`，由 `DITTO_WEB_DIST_DIR` 同源托管）与必要配置，以非 root 用户通过 `ditto serve --workers 1` 启动，完全排除 `uv`、`pnpm` 与源码树。
- **SLSA 单次构建发布门禁**：[.github/workflows/release.yml](../../.github/workflows/release.yml) 与 [artifact_gate.py](../../tooling/release/artifact_gate.py) 对 `linux/amd64` 与 `linux/arm64` 各自单次构建不可变 digest，核验三清单版本一致性、[环境锁身份](../../tooling/release/environment_identity.py)、非 root Trivy `:ro` 扫描、双架构 SPDX SBOM、实机 `/readyz` + 静态 Web 烟测、`SHA256SUMS` 与 GitHub OCI attestation 后合并推送至 `ghcr.io/chevy7/ditto`。Web/API 兼容继续遵守 [精确身份策略](../../contracts/openapi/README.md)。

## CI 时长基线

经过 2026-12 原生工具链切换、工程封板（[ADR 0022](../adr/0022-engineering-sealoff-single-package-pnpm-and-embedded-scheduler.md) / [ADR 0023](../adr/0023-delivery-reliability-closure-and-merge-freeze-retirement.md)）、全栈验证/双层 CI 提效（`local-229` `V0 → V5`）与验证完整性及配对基准复核（`local-230` `B1 → B4`），8 核 / 16 GB macOS ARM64 开发机（`LocalConcurrencyBudget: pytest=4, vitest=2, system=2`）与 GitHub Actions 远端双门实测基线如下：

| 检查阶段 | 命令 / 远端路径 | 实测量级（同机 ABBA / 遥测） | 关键机制与边界说明 |
| --- | --- | ---: | --- |
| Python 全仓静态门与首错屏障 | `task lint` + `task fmt-check` + `task type-all` + `task arch-check` / `task check-static` | `~2.0s`（并行 Python）/ **`~1.4s–2.6s`**（静态故障注入首错反馈） | Ruff + Astral `ty`（`~1.4s–1.7s`）+ 原生 Rust `tach`（`~1.9s`）；静态失败在阶段一即时阻断，零测试/浏览器子进程启动 |
| Web 全仓静态门与构建复用 | `task web-static-check` / `system_tests.web_build_reusable` | `~6.0s–10.3s`（静态）/ **`0.11s–0.17s`**（`dist` v2 全树复用校验，冷构建 `~9.2s`） | Biome + TypeScript 7.0 (`tsgo`) + `dependency-cruiser`；`apps/web/dist` 全树不可变清单 SHA-256 校验（约 `64×` 快于重编） |
| 影响图选测规划 | `impact_scope.load_module_graph`（`2,092` 个 Python 文件 ABBA 配对） | **`0.18s–0.19s`**（同机冷建 `10.28s–11.00s`，约 **`58×`**） | v3 全文件内容/模式/未跟踪 SHA-256 + `payload_sha256` + 全集引用封闭校验 + macOS APFS 大小写别名 inode 归一化 |
| Web 定向/全量单测 | `task web-test [-- <files>]` | `~2s`（`unit-node` 纯逻辑）/ `~93.7s`（全量，原 `130.3s`） | opt-in `setup-msw.ts` + `unit-node` / `unit` 互斥分流 + `@testing-library/dom` `asyncUtilTimeout=2500ms`（严守 `5000ms` 单测预算） |
| PIT 哨兵套件与差集去重 | 独立 `task pit` vs `full_check` JUnit `nodeid` 差集（ABBA 配对） | 独立 `27.8s–53.7s`（均值 `40.8s`）/ 差集补跑 **`11.7s–12.0s`**（`3.45×`） | `386` 个 PIT 节点中 `373` 个已在快车道并行验证，差集阶段仅串行补跑剩余 `13` 个节点并做组合 JUnit 恰一次证明 |
| 常规增量门禁 | `task check-changed` / `task verify-push` | `~29s`（叶子改动）– `~43s`（高危改动） | 原生 `tach.extension.DependentMap` 模块级闭包 + 组合式义务单调并集 + 补丁覆盖率早报 |
| 本机原生平台专项 | `task verify-macos`（切版候选 SHA 验收） | **`63.0s–81.5s`**（`4/4` 项） | 离线锁校验 + 单线程数值库 + 独立临时目录隔离，顺序执行 `37` 原生、`123` 后端核心单测、`platform-api-smoke` 与 `4/4` WebKit `today-markets-v2` |
| 本机完整三阶段阶梯 | `task verify-push -- --full`（无后台并发争用） | **`502.9s–572.7s`**（`8m23s–9m33s`） | `check-static` `18.2s–19.5s` + `check-tests -- --include-pit` `281.4s–338.9s` + `test-system` 9 车道 `202.7s–214.5s`（`system_workers=2`） |
| 远端全栈 PR 双门 | `CI gate` + `Deep CI gate`（PR #145 / #149 / #151 单轮双绿） | **`4m33s–4m58s`**（`273s–298s`，历史 P50 `502.5s`） | 6 后端分片 + 3 前端分片（失败直出摘要 + `-a<run_attempt>` 隔离）+ 4 组 System E2E 并行 + 按栈生产范围 CodeQL |

**基线边界与未达成项如实说明（`local-230` `B4`）**：
- 本机 `task verify-push -- --full` 当前在 8 核 / 16 GB 工作站上的无争用实测为 `503s–573s`（若同机叠加重度后台任务可升至 `661s–866s`），**并未进入 `180s–260s` 区间**；主要耗时来自 9,910 项跨栈测试 + 507 项契约一致性 + 386 项 PIT 完整证据以及 16 GB 内存防抖动上限 `system_workers=2` 下的 9 条真浏览器系统车道。
- 远端全栈 PR 双门在热缓存且零重跑时稳定在 `273s–298s`（较原 `502.5s–660s` 提速约 `1.69×–1.84×`），但遇 Playwright 浏览器冷缓存（如 PR #148 `Deep CI` `8m13s`）或业务失败重跑时仍会抬升耗时，**长期 P50 目前处于 `~285s–300s` 附近，尚不能宣称长期稳定 `< 280s`**。
- 本地影子验证收据（`shadow_receipt.py`）全程维持 `EXECUTION_SKIP_ENABLED = False`（零跳测）；在计入全部 `miss` 与 `hit` 轮次哈希成本后，单次提交推进型工作流（如 `local-230` 连续 7 次 `--full` 实跑：`0` 命中、`7` 未命中、累计哈希开销 `10.58s`、净省时 `-10.58s`）净收益为负，暂不满足放行条件。

远端 CI 采用 PR 并行触发 `ci.yml`（6 个按 `shard_durations.json` LPT 均衡分配的后端分片 + 并行 `golden-snapshot` + 独立 `marker-dump` + 本地权威 `coverage_gate` + 3 契约文件一致性 + 3 分片 `web-shards` / `web-quality` 原生 V8 合并 + 快速安全门）与适用 `deep-ci.yml`（共享单次 `deep-web-build` 的 4 组并行 `system-e2e` + `system-e2e-verify` + 独立并行 `backend-capacity` + `container-smoke` + 按变更栈收敛生产范围的 CodeQL），由服务端 `ditto-main` Ruleset 统一守门；普通 `main` push 不再默认排队 `macos-15`，托管 macOS 验证收敛至 `platform-macos.yml`（活跃日增量巡检 + 手动按需 + `release.yml` 同精确 SHA 发行硬门禁）与 `deep-ci.yml` 每周一定时全量巡检。

## 本地工具的独立路径

如需在不修改宿主机全局环境的前提下固定本工作区工具版本，可将归档解压至 `.cache/toolchains/`（可执行入口置于 `.cache/toolchains/bin/`），从仓库根执行：

```bash
export PATH="$PWD/.cache/toolchains/bin:$PATH"
task toolchain-check
```

清理本地缓存与旧环境时严格遵守 [本地处置规则](knowledge-lifecycle.md#本地处置)，绝不触碰 `data/workstation/` 与 `data/reference/` 等 RPO=0 用户状态。
