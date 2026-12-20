# Ditto macOS 原生常驻部署（`launchd`）

本目录提供单条 `LaunchAgent` 模板，通过单一 `ditto serve` 进程在本机 `127.0.0.1:8100` 同时托管 FastAPI 后端、嵌入式 APScheduler 3.11 调度器与预构建的静态前端产物（零独立前端进程、零 CORS 跨域；默认端口 `8100` 避让同机 `8000` 端口，可通过 `--port` 或 `DITTO_PORT` 覆写）。

## 前置准备

1. 使用根 `mise.toml` 对齐精确工具链，并构建锁定环境与前端静态产物：
   ```bash
   mise install
   task bootstrap
   task web-build
   # 在游离发布检出（detached HEAD，零 diff）上显式执行完整验收阶梯：
   # 不可只看退出码 0，须核对输出中实际打印并执行了 `$ task check`、`$ task test-system`、`$ task pit`
   task verify-push -- --full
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

## 渲染并启用 LaunchAgent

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
