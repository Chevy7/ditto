# local-190 · 收尾 3（P0）：专属端口避让、跨平台 `uv.lock` 统一瘦身与本机真机平稳升级演练

- 本地 ID：`local-190`
- 状态：开放（等待收尾 2 合并后解锁）
- 标签：`ready-for-agent`
- 负责人：未认领
- 父票：[local-187](local-187.md)
- 关联：[ADR 0023](../../../adr/0023-delivery-reliability-closure-and-merge-freeze-retirement.md) · [local-189](local-189.md) · [local-191](local-191.md)（下游）
- Blocked by：[local-189](local-189.md)
- 创建：2026-12-15 · 更新：2026-12-15
- GitHub 同步：未同步；URL：无

## 目标与范围

消除代码库与本机真实日常运行环境之间长达 38 笔提交的代差，并彻底清除依赖锁跨架构分裂与无用开发包：在代码层先完成 Ditto 专属本地端口隔离（避开已被 GoalX 占用的 `127.0.0.1:8000`）、统一 `uv.lock` 三平台 47 包版本分裂、移出零使用的 74 包 `jupyter`/`ipykernel` 并清零死依赖、为 `ditto_kernel` 加装零 I/O 机器门；再经维护者确认后，在本机完整走通一次“停旧版 → 留快照 → 升级迁移 → 新端口启动 → 核心热备 → 独立沙箱恢复 → 回退预案”的真实工作站切换验收。

## 细化任务清单

### T3.1 · 统一 `uv.lock` 跨架构版本分裂与清理无用依赖
- [ ] **拉齐 `uv.lock` 47 个跨平台分裂包**：针对当前 `uv.lock` 在 `linux/x86_64` 与 `linux/aarch64`/`darwin/arm64` 间分裂的 47 个包（含 `polars` `1.40.0` vs `1.43.2`、`numpy` `2.4.3` vs `2.5.1`、`granian` `2.7.4` vs `2.8.1`、`orjson` `3.11.8` vs `3.11.9`、`pydantic` `2.13.3` vs `2.13.4`、`hypothesis`、`coverage` 等），执行统一锁定并新增单测/策略校验防止核心生产与测试依赖再次出现跨架构双版本分裂。
- [ ] **将零使用的 `jupyter`/`ipykernel` 移出默认 `dev` 组**：将 `pyproject.toml:84-85` 的 `ipykernel` 与 `jupyter`（全仓 0 `.ipynb` / 0 导入，占默认开发树 56.5% / 74 个独占包）移至按需可选 `[dependency-groups] notebook` 或直接移除，大幅压缩 `uv.lock` 唯一包数（预计 198 → ~124）与 CI/本地安装耗时。
- [ ] **清除全部残留死依赖与小尾巴**：
  - 删除 `pyproject.toml:83,86` 的 `types-python-dateutil` 与 `keyrings.alt`（全仓 0 导入）；删除 `pyproject.toml:242` 失效规则 `"__init__.py" = ["D104"]` 与 `L401-402` 陈旧 `test_prefect_mock_bracket.py` 注释及确认移除对应过时 `filterwarnings`；为 `socksio` 补 1 行用途说明；
  - 删除 `apps/web/package.json:63` 零使用的 `ajv`、`apps/web/package.json:68` 重复声明的 `playwright` 与 `pnpm-workspace.yaml:17` 孤立 `qs` override，刷新 `pnpm-lock.yaml`；
  - 删除 `scripts/architecture/check_architecture_smells.py:242-251` 已失效的 `[tool.commitizen]` 检查；清理 `apps/web/src/features/home/api/close-readiness.ts:35` 残留的 `PREFECT_UNREACHABLE`、`apps/web/scripts/convert-hex-to-oklch.mts:4` 残留的 `bun` 注释、`docs/onboarding/project-guide.html` 与 `docs/operations/*` 残留的 Prefect/Bun 过时叙述；
  - 修复 `apps/backend/src/ditto_apps/api/static_web.py:19-21` 补入 `/docs/oauth2-redirect` 保留路径并让 `/healthz/`、`/readyz/` 返回 404 而非 SPA HTML；
  - 在 `tooling/quality/package_hygiene.py` 为 `ditto_kernel` 增加标准库 I/O 黑名单（`os`/`pathlib`/`sqlite3`/`socket`/`subprocess`/`urllib`/`http`），把“内核零 I/O”升级为机器强约束。

### T3.2 · 解决 8000 端口冲突并对齐本机 `pnpm` 工具链
- [ ] **为 Ditto 分配独立专属本机工作站端口**：鉴于 `127.0.0.1:8000` 已被本机 GoalX 常驻占用（实测 PID `85449`/`85451`），将 `deploy/macos/org.ditto.workstation.plist.template`、`deploy/macos/README.md`、`ditto serve` 默认端口（或环境变量 `DITTO_PORT`，如默认 `8100`，并保持 `--port` 与 `DITTO_PORT` 随时覆写）以及相关运维文档统一收敛到专属无冲突端口，避免与同机服务争抢（`docker-compose.yml` 宿主机映射同步支持 `${DITTO_HOST_PORT:-8100}:8000`）。
- [ ] **确认本机 `mise.toml` 工具链对齐**：核实本机默认全局 `pnpm` 为 `11.25.0` 与仓内声明 `10.34.10` 的版本差，通过 `mise install` / 目录级 shim 验证 `task toolchain-check` 在正常 shell 环境下无需手工临时改 `PATH` 即可开箱全绿。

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
