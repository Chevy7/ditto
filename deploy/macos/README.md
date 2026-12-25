# Ditto macOS 原生常驻部署（`launchd`）

本目录提供单条 `LaunchAgent` 模板，通过单一 `ditto serve` 进程在本机 `127.0.0.1:8100` 同时托管 FastAPI 后端、嵌入式 APScheduler 3.11 调度器与预构建的静态前端产物（零独立前端进程、零 CORS 跨域；默认端口 `8100` 避让同机 `8000` 端口，可通过 `--port` 或 `DITTO_PORT` 覆写）。

## 前置准备

1. 使用根 `mise.toml` 对齐精确工具链，并构建锁定环境与前端静态产物：
   ```bash
   mise install
   task bootstrap
   task web-build
   # 在游离发布检出（detached HEAD，零 diff）上显式执行完整分阶段验收阶梯（默认系统浏览器为 Chromium）：
   # 不可只看退出码 0，须核对输出中实际打印并执行了 `$ task check-static`、`$ task check-tests -- --include-pit`、`$ task test-system`
   task verify-push -- --full
   # 本机切版候选 SHA 原生平台专项验收（单线程数值库 + 独立临时隔离目录，绝不触碰 ~/.local/state/ditto，
   # 统一顺序实跑 platform-native-test、platform-backend-unit、platform-api-smoke 与 WebKit today-markets-v2 并落盘回执）：
   task verify-macos -- --receipt build/platform-macos/receipt.json
   ```
2. 准备独立于仓库 checkout 的持久化目录：
   ```bash
   mkdir -p ~/.config/ditto/config/production \
            ~/.local/state/ditto \
            ~/.cache/ditto \
            ~/.local/state/ditto/logs
   cp -R config/default config/production ~/.config/ditto/config/
   ```
3. 密钥约定：**严禁将 `TUSHARE_TOKEN`、`FRED_API_KEY`、`FUYAO_API_KEY` 或通知密钥提交进仓库**。推荐将三组密钥存入 macOS Keychain（由父进程 `preload_runtime_secrets()` 在启动时预加载并透传给 `spawn` 子进程，本地 plist 零明文密钥），或在仅限本人可读（`chmod 600`）的本地 `~/Library/LaunchAgents/org.ditto.workstation.plist` 副本中注入环境变量。
4. 模板默认配置 `ProcessType=Interactive`（避免 macOS 后台 QoS 节流 SQLite/Parquet I/O）、`SoftResourceLimits.NumberOfFiles=4096`（高于 launchd 默认 256）与 `LOG_TO_CONSOLE=false`（停止向无轮转 `launchd-stdout.log` 双写日志，保留 Loguru 轮转压缩的 `ditto.jsonl` / `ditto_error.log`）。发布目录推荐使用独立稳定路径（如 `~/.local/share/ditto/releases/<sha>`），避免指向易被清理的临时代理工作树。

## 自动化可验证切版与防盲退回滚（推荐）

从 `local-225` H3 起，推荐使用单一命令 `ditto ops deploy-macos`（或根 `task deploy-macos`）替代手工 `sed` / `launchctl` 切版。该工具按以下闭环执行：

- **`precheck`（只读预检）**：校验 `pyproject.toml` / `package.json` / `apps/web/package.json` 三方版本号一致与 `contracts/openapi/v1.json` 存在性，检查 `lake_catalog.sqlite` 39 表水位（缺失任意 `C0`/`C1` 核心表直接阻断 `MACOS_CORE_WATERMARK_MISSING`），运行 `DataLakeDoctor`（支持解耦的 `DITTO_DATA_ROOT`），并 fail-closed 核对三套 SQLite `PRAGMA user_version` 均在目标发布支持上限内。
- **`cutover`（原子切版，须 `--yes`）**：先执行严格 `precheck` → 触发切版前 `core` 热备 → 落盘包含产品版本、Git SHA、OpenAPI SHA-256、环境锁哈希与 `max_supported_sqlite_versions` 的 `release-manifest.json` 及 `runtime/macos_active_release.json` → 渲染 plist（自动保留既有 `org.ditto.workstation.plist` 中非模板托管的自定义环境变量如 `TUSHARE_HTTP_BASE_URL` / `HTTP_BASE_URL` / `DITTO_PUBLISH_A_SHARE_HISTORY`，XML 转义后先写入 `0600` 临时文件经 `plutil -lint` 校验通过再原子替换）→ `launchctl bootout` 后轮询 `launchctl print` 等待异步卸载完成再 `bootstrap` / `kickstart -k` → 轮询验证 `/readyz`（200）与 `/api/v1/system/status`（`git_sha` 匹配且 `scheduler.alive == true`），输出结构化 JSON 回执。
- **`rollback`（防盲退回滚，须 `--yes`）**：读取上一版目录的 `release-manifest.json` 并与磁盘现行 SQLite `PRAGMA user_version` 比对。若磁盘库已完成不可逆升版（如 `workstation v8` 回退至仅支持 `v7` 的旧版，或旧版清单缺少现行库声明），工具会**硬阻断**（`MACOS_ROLLBACK_SCHEMA_INCOMPATIBLE`）并依据 `runtime/macos_active_release.json` 输出对应升版前热备的 `ditto ops restore-workstation` 恢复命令，严禁盲退旧二进制。

```bash
# 1. 切版前只读预检
uv run --no-sync ditto ops deploy-macos \
  --mode precheck \
  --release-dir "$HOME/.local/share/ditto/releases/<sha>" \
  --state-root "$HOME/.local/state/ditto"

# 2. 执行可验证切版（自动先做 core 热备、写 release-manifest.json、校验 plist 并探活）
uv run --no-sync ditto ops deploy-macos \
  --mode cutover \
  --release-dir "$HOME/.local/share/ditto/releases/<sha>" \
  --state-root "$HOME/.local/state/ditto" \
  --git-sha "$(git rev-parse HEAD)" \
  --yes

# 3. 如需回滚到同 schema 兼容的上一版（跨 schema 升版会被自动阻断并给出 restore 命令）
uv run --no-sync ditto ops deploy-macos \
  --mode rollback \
  --release-dir "$HOME/.local/share/ditto/releases/<prev_sha>" \
  --state-root "$HOME/.local/state/ditto" \
  --yes
```

> 也可通过根 Taskfile 调用：`task deploy-macos -- --mode precheck --release-dir ...`。

## 手动渲染并启用 LaunchAgent（备用）

```bash
DITTO_BIN="$PWD/.venv/bin/ditto"
DITTO_WEB_DIST_DIR="$PWD/apps/web/dist"
DITTO_PRODUCT_VERSION="$(python3 -c 'import json; print(json.load(open("package.json"))["version"])')"
DITTO_GIT_SHA="$(git rev-parse HEAD)"
DITTO_API_CONTRACT_SHA256="$(shasum -a 256 contracts/openapi/v1.json | awk '{print $1}')"
DITTO_RESEARCH_ENVIRONMENT_LOCK_HASH="$(uv run --no-sync python -m tooling.release.environment_identity --host)"

sed \
  -e "s|__DITTO_BIN__|${DITTO_BIN}|g" \
  -e "s|__DITTO_WEB_DIST_DIR__|${DITTO_WEB_DIST_DIR}|g" \
  -e "s|__DITTO_CONFIG_ROOT__|${HOME}/.config/ditto|g" \
  -e "s|__DITTO_STATE_ROOT__|${HOME}/.local/state/ditto|g" \
  -e "s|__DITTO_CACHE_ROOT__|${HOME}/.cache/ditto|g" \
  -e "s|__DITTO_LOG_DIR__|${HOME}/.local/state/ditto/logs|g" \
  -e "s|__DITTO_PRODUCT_VERSION__|${DITTO_PRODUCT_VERSION}|g" \
  -e "s|__DITTO_GIT_SHA__|${DITTO_GIT_SHA}|g" \
  -e "s|__DITTO_API_CONTRACT_SHA256__|${DITTO_API_CONTRACT_SHA256}|g" \
  -e "s|__DITTO_RESEARCH_ENVIRONMENT_LOCK_HASH__|${DITTO_RESEARCH_ENVIRONMENT_LOCK_HASH}|g" \
  deploy/macos/org.ditto.workstation.plist.template \
  > ~/Library/LaunchAgents/org.ditto.workstation.plist

chmod 600 ~/Library/LaunchAgents/org.ditto.workstation.plist
plutil -lint ~/Library/LaunchAgents/org.ditto.workstation.plist
launchctl bootstrap "gui/$(id -u)" ~/Library/LaunchAgents/org.ditto.workstation.plist
```

## 验证与管理

```bash
# 验证后端就绪与同源工作台首页
curl --fail http://127.0.0.1:8100/readyz
curl --fail http://127.0.0.1:8100/api/v1/system/status
open http://127.0.0.1:8100

# 查看日志
tail -f ~/.local/state/ditto/logs/launchd-stderr.log

# 升级代码与前端后重启
launchctl kickstart -k "gui/$(id -u)/org.ditto.workstation"

# 停用并卸载
launchctl bootout "gui/$(id -u)/org.ditto.workstation"
```
