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

经过 2026-12 原生工具链切换、工程封板（[ADR 0022](../adr/0022-engineering-sealoff-single-package-pnpm-and-embedded-scheduler.md) / [ADR 0023](../adr/0023-delivery-reliability-closure-and-merge-freeze-retirement.md)）与全栈验证/双层 CI 提效（`local-229` `V0 → V5`），macOS ARM64 开发机与 GitHub Actions 远端双门实测基线如下：

| 检查阶段 | 命令 / 远端路径 | 实测量级（热缓存） | 关键机制 |
| --- | --- | ---: | --- |
| Python 全仓静态门 | `task lint` + `task fmt-check` + `task type-all` + `task arch-check` | `~3.9s`（串行）/ `~2.0s`（并行） | Ruff + Astral `ty`（`~1.7s`）+ 原生 Rust `tach`（`~1.9s`） |
| Web 全仓静态门 | `task web-lint` + `task web-type` + `task web-architecture` + Token/路由审计 | `~6.0s`（核心）/ `~10.3s`（含 4 向对比度与 17 路由审计） | Biome + TypeScript 7.0 (`tsgo`, `~3.1s`) + 原生 `dependency-cruiser` |
| 影响图选测规划 | `impact_scope.load_module_graph` | `~0.14s–0.20s`（原冷建 `10.43s`） | 全文件内容/模式/未跟踪 SHA-256 校验本地图缓存（52–72× 提速） |
| Web 定向/全量单测 | `task web-test [-- <files>]` | `~2s`（`unit-node` 纯逻辑）/ `~93.7s`（全量，原 `130.3s`） | 剥离全局 MSW 税至 opt-in `setup-msw.ts` + `unit-node` / `unit` 互斥分流 + 位置参数透传 |
| PIT 全量哨兵套件 | `task pit` | `~32.5s` | 单次收集后安全套件 `-n auto` 并行 + 少量串行用例 `-n 0`；完整阶梯内按 JUnit `nodeid` 差集零重复 |
| 常规增量门禁 | `task check-changed` / `task verify-push` | `~29s`（叶子改动）– `~43s`（高危改动） | 原生 `tach.extension.DependentMap` 模块级闭包 + 组合式义务单调并集 + 补丁覆盖率早报 |
| 远端全栈 PR 双门 | `CI gate` + `Deep CI gate`（PR #145 实测） | **`~4m29s`**（原全栈 PR `~11m00s`） | Web 3 分片合并 `3m34s`（原 `7m05s`）、System E2E 4 组并行 `2m49s`（原 `9m18s`，缓存浏览器准备 `~3.3s`）、CodeQL Python `2m37s`（原 `4m51s`）、Backend 合并 `37s`（原 `1m36s`） |

远端 CI 采用 PR 并行触发 `ci.yml`（6 个按 `shard_durations.json` LPT 均衡分配的后端分片 + 并行 `golden-snapshot` + 独立 `marker-dump` + 本地权威 `coverage_gate` + 契约 + 3 分片 `web-shards` / `web-quality` 原生 V8 合并 + 快速安全门）与适用 `deep-ci.yml`（共享单次 `deep-web-build` 的 4 组并行 `system-e2e` + `system-e2e-verify` + 独立并行 `backend-capacity` + `container-smoke` + 按变更栈收敛生产范围的 CodeQL），由服务端 `ditto-main` Ruleset 统一守门。

## 本地工具的独立路径

如需在不修改宿主机全局环境的前提下固定本工作区工具版本，可将归档解压至 `.cache/toolchains/`（可执行入口置于 `.cache/toolchains/bin/`），从仓库根执行：

```bash
export PATH="$PWD/.cache/toolchains/bin:$PATH"
task toolchain-check
```

清理本地缓存与旧环境时严格遵守 [本地处置规则](knowledge-lifecycle.md#本地处置)，绝不触碰 `data/workstation/` 与 `data/reference/` 等 RPO=0 用户状态。
