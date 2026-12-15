# local-190 · 收尾 3（P0）：专属端口避让、跨平台 `uv.lock` 统一瘦身与本机真机平稳升级演练

- 本地 ID：`local-190`
- 状态：已完成（T3.1–T3.2 已通过 PR #57 合入 `main`；升级过程中发现并修复的两处真实生产问题已通过 PR #59 合入 `main`；T3.3 本机真机工作站切换、迁移、热备与独立沙箱恢复验收已全部通过）
- 标签：`done`
- 负责人：antigravity
- 父票：[local-187](local-187.md)
- 关联：[ADR 0023](../../../adr/0023-delivery-reliability-closure-and-merge-freeze-retirement.md) · [local-189](local-189.md) · [local-191](local-191.md)（下游）
- Blocked by：[local-189](local-189.md)（已通过 PR #56 合入 `main` 并完成远端 Ruleset/Code Scanning 验真）
- 创建：2026-12-15 · 更新：2026-12-16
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

### T3.3 · 本机真机工作站切换、迁移、热备与沙箱恢复演练（已由维护者授权并完成验收）
> [!IMPORTANT]
> 本子任务涉及操作本机真实运行服务与读取真实状态目录，执行前已由维护者当次明确确认；恢复演练严格在**独立临时沙箱目录**进行，未覆写真实在线目录。
- [x] **停旧留底（可一键回退基线）**：归档旧版 `7f221adc9` 两份 LaunchAgent 配置（`org.ditto.workstation.web.plist`、`org.ditto.workstation.close-watchdog.plist`）至 `.cache/local-190-switchover/rollback-7f221adc9/`，执行 `launchctl bootout` 并终止全部 `ditto-release-7f221adc9` 进程（零触摸同机 GoalX `127.0.0.1:8000`）；使用 SQLite Online Backup API 制作停机前冷快照 `trading-pre-cutover-7f221adc9.sqlite`（`72,310,784` 字节，`PRAGMA integrity_check = ["ok"]`，SHA-256 `067863fac6c0c21ed38c7bab66b99623d9042b66eebefbcfad8442f7508aab76`，含 `pre-cutover-baseline.json` 全部 15 张表精确行数基线）并保留旧版工作树 `ditto-release-7f221adc9`。
- [x] **部署新版单进程工作站**：在首次真机试启中捕获并经 PR #59（`1331c936c`）修复两处真实生产升级缺陷（10.37 GiB 旧 `metadata.sqlite` `universe_constituent` 遗留 `FK(instrument_id)->instrument` 迁入不可变 `v2` 迁移并收紧 `schema_drift_allowlist`；Loguru JSON 格式化器遇 `<get_SQLitePool_async>` 等尖括号帧触发 Colorizer 崩溃）；随后基于 `main@1331c936ccc47b2d421ffdd0e045b9ed18f9d3bb` 创建独立发布工作树，完成 `uv sync --frozen --no-dev`、`pnpm install --frozen-lockfile` 与 `task web-build`，渲染 `0600` 权限 `~/Library/LaunchAgents/org.ditto.workstation.plist`（`ProcessType=Interactive` 避免 macOS 后台 I/O 节流），在 `127.0.0.1:8100` 拉起单进程 `ditto serve --workers 1`。
- [x] **端到端实盘健康与恢复验收**：
  1. `GET http://127.0.0.1:8100/readyz` 返回 `HTTP 200`（全部 8 项检查 `ok: true`：`metadata_db: ok (v2)`、`trading_db: ok (v1)`、`state_db: ok (v1)`、内嵌 APScheduler 3.11 心跳活跃）；
  2. `GET /`（`200` SPA HTML）、`GET /ditto-runtime-config.json`（`apiOrigin: ""` 同源）、`GET /ditto-build-metadata.json` 与 `GET /api/v1/status` 4 字段身份严格一致（`0.1.0` / `1331c936ccc47b2d421ffdd0e045b9ed18f9d3bb` / `v1` / `e61716cfae7281bc51b1045499b0a522e0453c997aee4c4b70da48fbd4ddfe02`），零 CORS 报错；
  3. 线上热跑 `ditto ops backup-workstation --profile core`（耗时 `2.57s`）产出 `ditto-core-20261215T175857444040Z.tar.gz`（原始 `72,323,072` B → `gzip` `7,766,931` B，SHA-256 `b71bf2e4404e7b618d0424798be6ad440a3af418da49a1b7c8327ec90ccc38eb`）与 `latest-receipt.json`；`GET /api/v1/status` 回报 `backup.status = "completed"`，`POST /api/v1/system/actions/doctor` 返回 `ok: true`、`latest_backup_valid: true` 全部 5 项 `pass`；
  4. 在独立临时沙箱 `/tmp/ditto-t33-sandbox-restore-5lCvMD` 执行 `ditto ops restore-workstation`（耗时 `1.66s`），核对恢复库 `PRAGMA user_version = 1`、`PRAGMA integrity_check = ["ok"]`，全部 16 张表行数与线上库 100% 一致、全部 15 张停机前基线表与 `pre-cutover-baseline.json` 100% 一致（`account_journal_accounts=1`、`account_journal_events=10` 逐行字节相等，`execution_audit=138,594`），验完后彻底清理临时沙箱目录；
  5. 核实同机 GoalX（`127.0.0.1:8000`）零干扰、`launchctl list | grep -i ditto` 仅存在单服务 `org.ditto.workstation`，并在下方归档切换日期、生效 SHA、端口与回退步骤。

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
- 本地验证（`5ee37064e`）：`uv lock --check --offline && uv sync --check --locked --offline`（122 唯一包 / 0 分裂）、`pnpm install --frozen-lockfile`、`task toolchain-check`、`task web-quality`（179 files / 1466 tests）、`task check-contract`（384 passed）、`task pit`（386 passed）、`task verify-push -- --base main`（`10601 passed, 17 skipped`）全绿，PR #57（`ff588b505`）双门绿灯合入 `main`。

## T3.3 本机真机切换验收记录（2026-12-16）

- **切换日期**：2026-12-16 01:58 +08:00（UTC `2026-12-15T17:58Z`）
- **生效主干 SHA**：`1331c936ccc47b2d421ffdd0e045b9ed18f9d3bb`（含 PR #59 生产升级修复）
- **4 字段制品身份**：产品版本 `0.1.0` · Git SHA `1331c936ccc47b2d421ffdd0e045b9ed18f9d3bb` · 契约版本 `v1` · OpenAPI 契约摘要 `e61716cfae7281bc51b1045499b0a522e0453c997aee4c4b70da48fbd4ddfe02`
- **监听端点与服务**：`http://127.0.0.1:8100`（单进程 LaunchAgent `org.ditto.workstation`，`--workers 1`，`ProcessType=Interactive`，同机 GoalX `127.0.0.1:8000` 零冲突）
- **三库迁移与一致性**：
  - `data/metadata/metadata.sqlite`（10.37 GiB）：`PRAGMA user_version = 2`（`universe_constituent` 11,862 行完整保留，外键收敛为仅引用 `universe`，移除了死表 `instrument` 外键）
  - `data/trading/trading.sqlite`（72.3 MiB）：`PRAGMA user_version = 1`，`PRAGMA integrity_check = ["ok"]`，15 张停机前基线表 100% 零损耗（`account_journal_accounts=1`、`account_journal_events=10`、`execution_audit=138,594`、`paper_sessions=1`、`paper_executions=10`、`backtest_audit_batch=9`），新增 `paper_auto_follow_bindings`
  - `data/state/ditto.sqlite`：`PRAGMA user_version = 1`，`PRAGMA integrity_check = ["ok"]`
- **停机前冷快照（回退基线）**：`.cache/local-190-switchover/rollback-7f221adc9/trading-pre-cutover-7f221adc9.sqlite`（SHA-256 `067863fac6c0c21ed38c7bab66b99623d9042b66eebefbcfad8442f7508aab76`）+ 旧版两份 plist 备份 + 完整 `ditto-release-7f221adc9` 工作树保留未删。
- **线上核心热备与独立沙箱恢复**：
  - 核心热备：`data/backups/workstation/ditto-core-20261215T175857444040Z.tar.gz`（`72,323,072` B → `7,766,931` B gzip，`2.57s`，SHA-256 `b71bf2e4404e7b618d0424798be6ad440a3af418da49a1b7c8327ec90ccc38eb`）；`POST /api/v1/system/actions/doctor` 全部 5 项 `pass`（`latest_backup_valid: true`）。
  - 独立沙箱恢复：在临时目录恢复核心归档（`1.66s`），验证 `user_version = 1`、`integrity_check = ["ok"]`，全部 16 张表与线上 `trading.sqlite`、全部 15 张基线表与停机前快照、`account_journal_accounts` 与 `account_journal_events` 逐行完全一致，验后清理沙箱。
- **回退至 `7f221adc9` 预案**：
  1. `launchctl bootout "gui/$(id -u)/org.ditto.workstation"` 并移出 `~/Library/LaunchAgents/org.ditto.workstation.plist`；
  2. 若需还原停机前 `trading.sqlite`（先确认未产生需保留的新实盘记账）：校验 `.cache/local-190-switchover/rollback-7f221adc9/trading-pre-cutover-7f221adc9.sqlite.sha256` 后复制覆盖 `data/trading/trading.sqlite` 并清理 `-wal`/`-shm`；
  3. 将 `.cache/local-190-switchover/rollback-7f221adc9/org.ditto.workstation.{web,close-watchdog}.plist` 拷回 `~/Library/LaunchAgents/` 并 `launchctl bootstrap "gui/$(id -u)"` 恢复旧版 `7f221adc9`。
