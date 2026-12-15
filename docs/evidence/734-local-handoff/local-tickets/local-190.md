# local-190 · 收尾 3（P0）：专属端口避让、跨平台 `uv.lock` 统一瘦身与本机真机平稳升级演练

- 本地 ID：`local-190`
- 状态：T3.1–T3.2 已完成待合入；T3.3 真机切换演练待维护者当次确认停机窗口后执行
- 标签：`ready-for-review`
- 负责人：antigravity
- 父票：[local-187](local-187.md)
- 关联：[ADR 0023](../../../adr/0023-delivery-reliability-closure-and-merge-freeze-retirement.md) · [local-189](local-189.md) · [local-191](local-191.md)（下游）
- Blocked by：[local-189](local-189.md)（已通过 PR #56 合入 `main` 并完成远端 Ruleset/Code Scanning 验真）
- 创建：2026-12-15 · 更新：2026-12-15
- GitHub 同步：未同步；URL：无

## 目标与范围

消除代码库与本机真实日常运行环境之间长达 38 笔提交的代差，并彻底清除依赖锁跨架构分裂与无用开发包：在代码层先完成 Ditto 专属本地端口隔离（避开已被 GoalX 占用的 `127.0.0.1:8000`）、统一 `uv.lock` 三平台 47 包版本分裂、移出零使用的 74 包 `jupyter`/`ipykernel` 并清零死依赖、为 `ditto_kernel` 加装零 I/O 机器门；再经维护者确认后，在本机完整走通一次“停旧版 → 留快照 → 升级迁移 → 新端口启动 → 核心热备 → 独立沙箱恢复 → 回退预案”的真实工作站切换验收。

## 细化任务清单

### T3.1 · 统一 `uv.lock` 跨架构版本分裂与清理无用依赖
- [x] **拉齐 `uv.lock` 47 个跨平台分裂包**：通过定向 `uv lock -P <pkg>==<arm64_ver>` 统一全部 30 个活跃跨平台分裂包至已测试版本（保持 `orjson==3.11.9` 零新增 OSV 告警），并新增 `test_uv_lock_has_no_cross_platform_version_splits` 机器防回退校验（实测 `uv.lock` 从 245 条目 / 198 唯一包 / 47 分裂降至 **122 条目 / 122 唯一包 / 0 分裂**）。
- [x] **移除零使用的 `jupyter`/`ipykernel`**：直接从 `pyproject.toml` 移除零使用的 `ipykernel`、`jupyter`（避免保留在可选组中仍被 `uv lock` 全量锁定并进入 OSV 扫描面），同步瘦身 76 个无用开发包。
- [x] **清除全部残留死依赖与小尾巴**：
  - 删除 `pyproject.toml` 的 `types-python-dateutil`、`keyrings.alt`、失效 `"__init__.py" = ["D104"]` 规则与陈旧 `test_prefect_mock_bracket.py` 注释及过时 `filterwarnings`，为 `socksio` 补充 1 行用途说明；
  - 删除 `apps/web/package.json` 的 `ajv` 与重复 `playwright`、以及 `pnpm-workspace.yaml` 的孤立 `qs` 与随之孤立的 `fast-uri` override，刷新 `pnpm-lock.yaml`；
  - 删除 `scripts/architecture/check_architecture_smells.py` 失效的 `[tool.commitizen]` 检查及未使用 `tomllib`；清理 `close-readiness.ts` `PREFECT_UNREACHABLE`、`convert-hex-to-oklch.mts` `bun` 注释、`docs/onboarding/project-guide.html` 与 `docs/operations/*` 残留的 Prefect/Bun 过时叙述；
  - 修复 `apps/backend/src/ditto_apps/api/static_web.py`：补入 `/docs/oauth2-redirect` 保留路径，显式对 `/healthz/...` 与 `/readyz/...`（含大小写与 `//`/`/./` 非规范路径）返回 `404`（规避 FastAPI `307` 与 SPA HTML），并对 `ditto-runtime-config.json` 补齐大小写无关与 `samefile` 防泄漏守卫；
  - 在 `tooling/quality/package_hygiene.py` 将 `ditto_kernel` 升级为 fail-closed 纯标准库白名单 + `open()`/`__import__()` AST 阻断，并补齐完整合成探针单测。

### T3.2 · 解决 8000 端口冲突并对齐本机 `pnpm` 工具链
- [x] **为 Ditto 分配独立专属本机工作站端口（`8100`）**：在 `apps/backend/src/ditto_apps/config/runtime.py` 新增单源 `DEFAULT_WORKSTATION_PORT = 8100` 与 `resolve_workstation_port()`，`ditto serve`、`main.py`、`deploy/macos/org.ditto.workstation.plist.template`、`deploy/macos/README.md`、`Taskfile.yml`、`apps/web/vite.config.ts`、`apps/web/public/ditto-runtime-config.json`、`tooling/release/artifact_gate.py` 与运维文档统一收敛到 `8100`（支持 `--port` 与 `DITTO_PORT` 覆写）；`deploy/docker/docker-compose.yml` 保持容器内 `8000`，宿主机映射为 `"127.0.0.1:${DITTO_HOST_PORT:-8100}:8000"` 且 `DITTO_CORS_ORIGINS` 动态联动 `DITTO_HOST_PORT`。
- [x] **确认本机工具链对齐**：启用 Node `v24.20.0` Corepack `pnpm` shim（`10.34.10`），验证 `task toolchain-check` 在正常 shell 环境下无需手工临时改 `PATH` 开箱全绿（`node=v24.20.0, pnpm=10.34.10, python=3.13.14, task=3.53.1, uv=0.12.13`）。

### T3.3 · 本机真机工作站切换、迁移、热备与沙箱恢复演练（需维护者确认执行）
> [!IMPORTANT]
> 本子任务涉及操作本机真实运行服务与读取真实状态目录，执行前必须由维护者当次明确确认目标目录与停机窗口；恢复演练一律在**独立临时沙箱目录**进行，严禁直接覆写真实在线目录。
- [ ] **停旧留底（可一键回退基线）**：记录当前线上运行版 `7f221adc9` 的 LaunchAgent / 进程配置与数据根路径；停止旧服务并退出遗留 Prefect 调度进程；对现有真实 `trading.sqlite` 制作带 SHA-256 的独立停机前冷快照作为回退底牌。
- [ ] **部署新版单进程工作站**：在目标运行检出拉取合入收尾 1–2 后的最新 `main`，构建最新 `apps/web/dist`，用新专属端口与 `launchd` 模板启动单进程 `ditto serve`（内嵌 APScheduler 3.11 + 静态前端 + `--workers 1`）。
- [ ] **端到端实盘健康与恢复验收**：
  1. 核验 `GET /readyz` 返回 `200`（全部 3 库连通 + `PRAGMA user_version >= 1` + 调度器心跳正常）；
  2. 核验 `GET /` 与 `/api/v1/status` 同源读回最新主干 4 字段身份一致、零 CORS 报错；
  3. 验证 `ditto ops backup-workstation --profile core` 成功生成核心 `trading.sqlite` `gzip` 归档与 `latest-receipt.json`（核对 4 道存储防线与 `doctor` 状态一致）；
  4. 在**独立临时沙箱目录**执行 `ditto ops restore-workstation` 恢复刚生成的核心归档并核对恢复后实盘账本事件数与净值一致；
  5. 确认旧 `7f221adc9` 回退步骤清晰可用，并在本票留存切换日期、生效 SHA、端口与验真摘要。

## 授权边界与验证接缝

- **高敏授权项**：调整 `pyproject.toml`/`uv.lock`（移出 `jupyter`/`ipykernel`、清 4 个死依赖、重锁 47 包）、调整 `pnpm-lock.yaml`、更改本机默认监听端口（ADR 0023 已拍板）；T3.3 真实停机切换与真实状态目录操作需执行前由维护者当次确认。
- **对应验收接缝（接缝 3）**：
  - 机器校验 `uv.lock` 跨 `linux/x86_64`、`linux/aarch64`、`darwin/arm64` 核心包 0 分裂，唯一包数显著下降；合成探针验证 `ditto_kernel` 导入 `os`/`sqlite3` 被 `package_hygiene.py` 拦截；
  - `task toolchain-check`、`task check`、`task check-contract` 全绿；
  - 本机专属端口实盘升级 + `/readyz` + 首页同源读回 + 核心热备 + 独立沙箱恢复演练全部通过并归档实测证据。
- **退出标准**：T3.1–T3.2 PR 双门绿灯合入 `main` 且 T3.3 真机切换验收通过后，本机日常使用即全面进入高可靠状态，并解锁 [local-191](local-191.md)。

## 交付与验证记录（2026-12-15）

- 分支：`codex/local-190-lock-deps-port-isolation`（基线 `e1027c1f7`，实现提交 `89c92bb3e` + 三轴审查修复 `5ee37064e`）。
- 三轴审查与复审：首审闭合 6 项发现（macOS APFS 大小写绕过与非规范 `//healthz/` 探针路径、`ditto serve` 空白 `DITTO_PORT` 分叉、`docker-compose.yml` `DITTO_HOST_PORT`/`DITTO_CORS_ORIGINS` 联动、随 `ajv` 孤立的 `fast-uri` override、`project-guide.html` `jobs/` 路径笔误、`ditto_kernel` 纯标准库白名单 + `open`/`__import__` AST 守卫）；复审结论 **PASS（0 blocking）**。
- 本地验证（`5ee37064e`）：`uv lock --check --offline && uv sync --check --locked --offline`（122 唯一包 / 0 分裂）、`pnpm install --frozen-lockfile`、`task toolchain-check`、`task web-quality`（179 files / 1466 tests）、`task check-contract`（384 passed）、`task pit`（386 passed）、`task verify-push -- --base main`（`10601 passed, 17 skipped`）全绿。
- 剩余人工确认项：T3.3（停旧版 `7f221adc9` LaunchAgents、实盘库冷快照与新端口切换演练）严格等待维护者当次明确确认停机窗口后执行。
