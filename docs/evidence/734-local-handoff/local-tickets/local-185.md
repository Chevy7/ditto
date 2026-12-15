# local-185 · Batch 4：双端同构交付（原生 `ditto serve` · 单镜像双架构 GHCR · `v0.1.0` 首版）与 CI 精准分层降本

- 本地 ID：`local-185`
- 状态：主体已完成并合入 `main`（PR #52 / `2f080f483`；唯一待办：维护者确认触发首个 `v0.1.0` Git tag 实发 GHCR 验真）
- 标签：`awaiting-maintainer-release-tag`
- 负责人：codex / antigravity
- 父票：[local-181](local-181.md)
- 关联：[ADR 0022](../../../adr/0022-engineering-sealoff-single-package-pnpm-and-embedded-scheduler.md) · [local-184](local-184.md) · [local-186](local-186.md)（下游已解锁）
- Blocked by：[local-184](local-184.md)（已完成）
- 创建：2026-12-14 · 更新：2026-12-15
- GitHub 同步：未同步；URL：无

## 目标与范围

完成 Ditto “最后一公里”交付闭环并重构 CI 成本热点：一方面让本机 macOS 原生常驻与容器部署完全收敛为**同构单进程架构**（`ditto serve` 直接托管编译好的静态 Web 产物，容器收敛为单一 `linux/amd64 + linux/arm64` distroless 镜像推上 GHCR 并完成首个 `v0.1.0` 正式发版验真）；另一方面按真实改动风险精准拆分 CI 触发面，把 10× 计费的 `macos-15` 账单压降 ≥70% 并清除全部历史死步骤、悬空工件与权限超发。

## 细化任务清单

### T4.1 · 本机 macOS 原生一条龙常驻体验
- [x] **注册全局 `ditto` CLI 入口**：在根 `pyproject.toml [project.scripts]` 正式注册 `ditto = "ditto_apps.cli.main:app"`（同步修正 `cli/main.py` 硬编码版本号与空转/必败子命令如 `init dq`/`factor-ic`）。
- [x] **实现 `ditto serve` 单进程可选托管静态 Web**：为后端 ASGI 应用增加可选配置 `DITTO_WEB_DIST_DIR`（挂载构建产物、支持 SPA 前端路由回退至 `index.html`、按同源策略提供 `ditto-runtime-config.json` 零 CORS 跨域），并通过 `ditto serve` 一条命令启动完整工作台（API + 嵌入式 APScheduler + 静态前端）；保持生产态 0 JS 运行时。
- [x] **提供受控 `launchd` 模板与 `mise.toml` 工具链对齐**：
  - 新增 `deploy/macos/org.ditto.workstation.plist.template`（单条 `KeepAlive` 保活 `ditto serve`，含标准日志重定向与安全环境变量约定）及简洁启用文档；
  - 仓库根目录新增 `mise.toml`，声明式对齐精确 `python`、`uv`、`task`、`node`、`pnpm` 版本，彻底消除新机器手工下载核验多枚二进制的摩擦；同步清理 `Taskfile.yml` 与 `supervisor.py` 残留的 Windows 死分支，并修复 `supervisor.py` 与文档关于后端热重载的说明偏差。

### T4.2 · 单一双架构（`linux/amd64 + linux/arm64`）Distroless 镜像、GHCR 推送与首个 `v0.1.0` 发版
- [x] **精简并修复单镜像 `Dockerfile` 与 `docker-compose.yml`**：
  - 重写 `deploy/docker/Dockerfile`：基于单根 `pyproject.toml` 去掉 12 行子包 COPY；删除 Debian 13 usrmerge 重复拷贝 `/lib`（`L73-74`）；修复默认开发构建参数在 `ENVIRONMENT=production` 下必崩问题（使 `deploy/docker/README.md` 快速构建命令真正可用）；内嵌构建好的 `apps/web/dist` 至镜像内受控静态目录并设置 `DITTO_WEB_DIST_DIR`；默认 `--workers 1`；消除 `/var/lib/ditto/state/state/` 双重嵌套路径；
  - 将 `deploy/docker/docker-compose.yml` 收敛为**单一服务 `ditto`**（删除已退役的 `ditto-job` Prefect 服务，保留 `read_only: true`、`no-new-privileges:true`、`init: true`、127.0.0.1 回环绑定与 `/readyz` 健康检查）。
- [x] **升级 `artifact_gate.py` 与 `release.yml` 支持双架构与 GHCR 发布**：
  - 扩展 `tooling/release/artifact_gate.py` 与 `environment_identity.py` 支持 `linux/amd64` + `linux/arm64` 双架构构建与本机 ARM64 零转译冒烟（同时冒烟 `/readyz`、`/api/v1/status` 4 字段身份与 `/` 静态前端首页）；
  - 修复 Trivy 扫描容器以非 root 用户（`--user $(id -u):$(id -g)`）与只读镜像挂载运行；
  - 升级 `.github/workflows/release.yml`：构建并推送多架构 OCI Index 至 `ghcr.io/chevy7/ditto:vX.Y.Z`（含 digest 输出与 Sigstore attestation 验真）；前置门联动校验根 `pyproject.toml`、根 `package.json` 与 `apps/web/package.json` 版本号 100% 一致（移除孤立的 `[tool.commitizen]` 死配置）；从提交历史自动生成 Release Notes 替代单句占位文案。
- [ ] **首次真实 `v0.1.0` 发版演练**：代码与工作流均已合入 `main`（PR #52 / `2f080f483`），待维护者当次明确确认后推送 `v0.1.0` Git tag 完成端到端 GHCR 推送、双架构拉取实测、SPDX SBOM、Trivy 与 `gh attestation verify` 验真。

### T4.3 · CI 成本热点重构与安全/权限收口
- [x] **精准拆分高风险选择层（省 ≥70% macOS 账单）**：
  - 在 `tooling/ci/ci.py`（由 Batch 2 归位）中拆分 `backend-high-risk` 与 `fullstack-high-risk`：纯后端量化改动触发全量后端 + PIT + 契约 + `system-e2e`，**跳过无消费者的 `web-build`、`web-quality` 与 `skill-validation`**；
  - 将 `macos-15` `platform-smoke` 收敛至 **`main` push 与周度定时任务**，且仅运行平台敏感验证（`platform-native-test`、后端快速单测与 Playwright WebKit 烟测），不再重复运行 Linux 已通过的静态门禁。
- [x] **清除 CI 关键路径冗余与死步骤**：
  - 删除 `deep-ci.yml:145-150` 条件永假的两条不可达死步骤；
  - 将 `backend-tests` 关键路径中的非阻断 `slow_test_gate --report`（每遇生产 `.py` 改动就建 git worktree 全仓重采 pytest）移出 `ci-gate` 阻断路径；
  - 删除 `ci.yml` 中无人消费的 `web-dist-*` 工件上传（避免与 `deep-web-build` 双次冗余）；
  - 收紧 `backend-capacity`（避免仅 1 个 22s 测试空占整机 Runner 并丢弃 `.coverage.capacity`，并入合适深度车道或统一合并覆盖率）；
  - BuildKit 缓存改为 **PR 仅 `--cache-from` 只读、仅 `main` push 写 `mode=max`**，并让 `release.yml` 复用 `ditto-ci` 缓存域；Playwright 缓存键由锁文件整体哈希改为精确 Playwright 版本号，命中时跳过冗余安装。
- [x] **权限最小化、超时与供应链尾项**：
  - 拆分 `security-quick` 与 `codeql` 调用边界，消除快门多余的 `security-events: write`；移除因 Codecov 未注册而永远失败的 `id-token: write` 权限；
  - 为 `ci-gate` 与 `security-gate` 补齐 `timeout-minutes: 5`，为 `ci-gate` `curl` 补齐 `--connect-timeout 10 --max-time 20`；
  - 修复 `web-quality` depth-2 浅克隆在多提交 PR 下的 patch coverage diff 回退风险；
  - 将 `.pre-commit-config.yaml` 全部外部 hook `rev` 钉死为 40 位 SHA；将可能触碰 Docker Hub 限流的扫描器镜像优先切至 GHCR 官方源。

## 授权边界与验证接缝

- **已授权高敏项**：修改 `Dockerfile`、`docker-compose.yml`、`.github/workflows/{ci,deep-ci,security,release}.yml`（含新增 GHCR 推送与多架构构建）、注册 `ditto` CLI 与 `mise.toml`（均已于 ADR 0022 拍板；实际打 `v0.1.0` tag 与合并 PR 仍按当次用户确认执行）。
- **对应验收接缝**：
  - **接缝 3（核心主接缝）**：
    1. 启动本机 `ditto serve` 挂载本地 `apps/web/dist`，真实 HTTP 验 `/`、任意前端子路由 SPA 回退、`/readyz` 与 `/api/v1/status`（同源零 CORS、4 字段一致）；
    2. 在 macOS ARM64 本机与 Linux CI 跑通 `task artifact-gate`（`linux/arm64` + `linux/amd64` 单一镜像，含非 root Trivy、SBOM、首页与 `/readyz` 冒烟、版本一致校验）；
    3. CI 选择器单测矩阵回放纯后端高风险 / 纯 Web / 文档 / 混合 diff，验证选定 job 集合精确无冗余、零死步骤、权限与超时断言全绿；
    4. `v0.1.0` 发布演练通过 GHCR 拉取与 `gh attestation verify`。
- **退出标准**：全部任务与接缝 3 实测通过、PR `CI gate` 全绿并合入 `main`（完成 `v0.1.0` 验真）后解锁 [local-186](local-186.md)。

## 封板复核记录（2026-12-15）

- 合入记录：`2f080f483`（PR #52）。
- 2026-12-15 封板复验：`test_ditto_serve_integration.py`、`test_artifact_gate.py`、`test_repository_policy.py` 与 `test_ci.py` 全部通过（当前 macOS 宿主机未安装 `docker` CLI，多架构容器构建由 PR/Release Linux CI 执行）。
- 唯一人工门禁尾项：待维护者在 Batch 5 合入 `main` 后确认推送 `v0.1.0` Git tag，完成首次真实 GHCR 双架构发布与 `gh attestation verify` 实发验真。
