# Ditto 项目运维手册

**最后更新：2026-12-15**

> 本文档覆盖单进程本地优先架构（[ADR 0022](adr/0022-engineering-sealoff-single-package-pnpm-and-embedded-scheduler.md)）：`uv` + `pnpm 10` + `Node 24` 工具链、Granian `--workers 1` 单进程服务、嵌入式 APScheduler 3.11 调度器、`PRAGMA user_version` 顺序 SQLite 迁移器，以及分级存储预算感知热备与 `/system` 原生可观测性闭环。

---

## 目录

1. [第一部分：环境初始化与常用开发命令](#第一部分环境初始化与常用开发命令)
2. [第二部分：单进程容器部署（Docker）](#第二部分单进程容器部署docker)
3. [第三部分：单进程运行时运维指南](#第三部分单进程运行时运维指南)
   - [3.1 服务架构与端口](#31-服务架构与端口)
   - [3.2 配置与密钥管理](#32-配置与密钥管理)
   - [3.3 SQLite 顺序迁移（3 套活跃库）](#33-sqlite-顺序迁移3-套活跃库)
   - [3.4 健康探针、日志与失败告警](#34-健康探针日志与失败告警)
   - [3.5 嵌入式调度器与休眠唤醒补跑](#35-嵌入式调度器与休眠唤醒补跑)
   - [3.6 分级热备与安全恢复](#36-分级热备与安全恢复)
   - [3.7 故障排查速查](#37-故障排查速查)
4. [第四部分：关联文档](#第四部分关联文档)

---

## 第一部分：环境初始化与常用开发命令

### 1.1 系统与工具链要求

| 组件 | 要求 / 版本声明来源 |
|---|---|
| 操作系统 | Linux x86_64、macOS ARM64 |
| Python | 根 `.python-version`（由 `uv` 管理） |
| uv | 根 `pyproject.toml` 的 `tool.uv.required-version` |
| Task | 根 `.task-version` |
| Node / pnpm | 根 `.node-version`（Node 24）与 `package.json` 的 `packageManager`（pnpm 10） |
| 磁盘 | 推荐 ≥ 20 GB 可用空间（备份前置熔断阈值 2 GiB） |

工具链安装细节见 [工具链说明](engineering/toolchain.md)。

### 1.2 初始化与验证

```bash
# 在仓库根目录初始化 Python (.venv) 与 Web (pnpm) 锁定环境
task bootstrap

# 安装 pre-commit hooks
task pre-commit-install

# 快速全栈质量门禁（lint + fmt-check + ty + tach arch-check + web + contract + harness + fast tests）
task check

# 完整后端测试与前端质量/覆盖率门禁
task test
task web-quality
```

### 1.3 常用开发与运行命令

| 命令 | 说明 |
|---|---|
| `task dev` | 受监督启动隔离后端 API（Granian 无热重载）+ Vite Web（HMR）开发对，自动分配隔离端口与临时状态目录 |
| `ditto serve` | 单进程启动工作台（Granian `--workers 1` + 嵌入式调度器；传入 `--web-dist` 时同源托管静态前端） |
| `task server` | 单进程启动后端 API（Granian `--workers 1`，`127.0.0.1:8100`） |
| `task check` | 全栈快速检查门禁 |
| `task check-contract` | 跨栈 OpenAPI + Web TypeScript 契约一致性检查 |
| `task arch-check` | `tach` 模块边界 + 包卫生 + 架构异味检查 |
| `task pit` | Point-in-Time 防前视测试集 |
| `task clean` | 清理本地测试/构建缓存 |

---

## 第二部分：单进程容器部署（Docker）

容器部署收敛为单一服务 `ditto`（支持 `linux/amd64` + `linux/arm64` 双架构，推送至 `ghcr.io/chevy7/ditto`），单进程内嵌静态前端产物（`DITTO_WEB_DIST_DIR=/opt/ditto/web`）、APScheduler 3.11 调度器与有界子进程池，不再部署外部 Prefect Server/Worker 或独立监控栈。详见 [容器部署说明](../deploy/docker/README.md)。

### 2.1 准备持久目录

```bash
sudo install -d -o 65532 -g 65532 \
  /opt/ditto/state \
  /opt/ditto/cache \
  /opt/ditto/logs
```

### 2.2 构建与启动

```bash
# 本地构建单镜像（需先编译 apps/web/dist）
task web-build
docker build --pull -f deploy/docker/Dockerfile -t ditto:dev .

# 使用 GHCR 发布镜像启动单进程全栈服务（宿主端口仅绑定 127.0.0.1）
DITTO_IMAGE='ghcr.io/chevy7/ditto:v0.1.0@sha256:<digest>' \
  TUSHARE_TOKEN='<runtime-token>' \
  docker compose -f deploy/docker/docker-compose.yml up -d
```

### 2.3 验证与日常管理

```bash
curl --fail http://127.0.0.1:8100/healthz
curl --fail http://127.0.0.1:8100/readyz
curl --fail http://127.0.0.1:8100/
docker compose -f deploy/docker/docker-compose.yml logs -f ditto
docker compose -f deploy/docker/docker-compose.yml restart ditto
docker compose -f deploy/docker/docker-compose.yml down
```

---

## 第三部分：单进程运行时运维指南

### 3.1 服务架构与端口

```text
┌────────────────────────────────────────────────────────────────────┐
│  ditto-api (Granian ASGI, --workers 1, 127.0.0.1:8100)             │
│  ├── FastAPI REST API + /healthz + /readyz + /api/v1/system/*      │
│  ├── Embedded APScheduler 3.11 (纯内存 JobStore, Asia/Shanghai)     │
│  └── BoundedSubprocessExecutor (spawn 进程池, 隔离回测与波次摄取)   │
└───────────────────────────────┬────────────────────────────────────┘
                                ▼
┌────────────────────────────────────────────────────────────────────┐
│  DITTO_STATE_ROOT                                                  │
│  ├── lake/                 (Tier 1 Parquet 分区 + FileLockManager) │
│  ├── state/ditto.sqlite    (Tier 2 数据湖控制面, WAL + v1 迁移)    │
│  ├── metadata/metadata.sqlite (策略/回测/风控, WAL + v1 迁移)      │
│  ├── trading/trading.sqlite   (Manual+Paper 事件账本, WAL + v1 迁移)│
│  ├── state/attachments/    (手工账本附件)                           │
│  └── backups/workstation/  (Gzip 分级热备归档 + latest-receipt.json)│
└────────────────────────────────────────────────────────────────────┘
```

| 端口 | 绑定地址 | 用途 |
|---|---|---|
| `8100` | `127.0.0.1` | FastAPI API 与 `/readyz` / `/healthz`（可通过 `--port` / `DITTO_PORT` 覆写；Docker 宿主机默认通过 `DITTO_HOST_PORT:-8100` 映射至容器内 `8000`） |

### 3.2 配置与密钥管理

配置文件按 `config/<environment>/` 管理（`system.env`、`observability.env`、`data_store.env`、`data_source.env`、`dq.env`、`notification.env`）。敏感凭证仅通过环境变量或系统 keyring 注入，严禁明文入库：

| 环境变量 | 说明 |
|---|---|
| `DITTO_CONFIG_ROOT` / `DITTO_STATE_ROOT` / `DITTO_CACHE_ROOT` | 显式配置、状态与缓存根目录 |
| `DITTO_PORT` / `DITTO_HOST_PORT` | 本机默认监听端口（默认 `8100`，`ditto serve` 与 `main.py` 生效）与 Docker Compose 宿主机映射端口（默认 `8100` → 容器内 `8000`） |
| `TUSHARE_TOKEN` / `FRED_API_KEY` / `FUYAO_API_KEY` | 上游数据源凭证 |
| `DITTO_WEBHOOK_URL`（或 `WEBHOOK_URL`） | 失败告警通用 HTTP Webhook |
| `DITTO_TELEGRAM_BOT_TOKEN` + `DITTO_TELEGRAM_CHAT_ID` | Telegram 失败通知 |
| `DITTO_BACKUP_ENABLED_DBS` | `core` 档热备库列表，默认 `trading`，可设 `trading,ditto` |
| `DITTO_BACKUP_MAX_DIR_BYTES` | 备份目录硬空间上限，默认 `524288000`（500 MiB） |
| `DITTO_BACKUP_MIN_FREE_BYTES` | 剩余空间前置熔断阈值，默认 `2147483648`（2 GiB） |
| `DITTO_SUBPROCESS_MAX_WORKERS` | 子进程池上限（1–4，默认 2） |
| `DITTO_SCHEDULER_AUTO_CATCHUP` | 启动期自动补跑开关（生产/开发默认 `true`） |

更多配置说明见 [后端配置文档](../apps/backend/docs/configuration.md)。

### 3.3 SQLite 顺序迁移（3 套活跃库）

全部 3 套活跃 SQLite 库（`ditto.sqlite`、`metadata.sqlite`、`trading.sqlite`）均由零依赖 `PRAGMA user_version` 顺序迁移器（`ditto_platform.foundation.db.sqlite_migrator`）在事务内管理：

- 启动时自动按递增版本号执行尚未应用的迁移，并做 `PRAGMA quick_check`；
- 任一迁移失败会原子 `ROLLBACK` 并阻止服务以残缺表结构启动；
- 检测到数据库版本高于当前程序支持版本时 fail-closed 拒绝降级启动。

### 3.4 健康探针、日志与失败告警

#### 探针端点

| 端点 | 含义 |
|---|---|
| `GET /healthz` | 进程存活与真实运行特性（`scheduler`、`backup`） |
| `GET /readyz` | 真实就绪探针：配置/状态/缓存目录 + 3 套 SQLite 连通性（`metadata_db`、`trading_db`、`state_db`）+ APScheduler 存活心跳（任一项失败返回 HTTP `503`） |
| `GET /api/v1/status` | 系统状态、真实 `scheduler` / `backup` 摘要与版本号 |
| `GET /api/v1/system/data-health` | 工作台 `/system` 完整健康视图（调度器心跳、各波次下次计划时间、3 库状态、最近热备回执、26 数据集水位、DQ 异常与漂移） |

#### 结构化日志

- 原独立 Grafana / VictoriaMetrics / VictoriaLogs / Vector 栈已按 ADR 0022 下线；
- 日志由 Loguru 以 JSONL 格式输出至 `DITTO_LOG_DIR`（默认 `<state_root>/logs/ditto.jsonl`）：
  ```bash
  tail -f "${DITTO_STATE_ROOT}/logs/ditto.jsonl"
  jq 'select(.level == "ERROR")' "${DITTO_STATE_ROOT}/logs/ditto.jsonl"
  ```

#### 失败通知闭环

波次执行失败（`wave_failure`）、新增 L1/L2 严重 DQ 异常（`dq_severe_anomaly`）或每日热备失败/空间熔断（`backup_failure`）会通过 `AlertManager`（模板 `system_ops_alert`）向已配置的 Webhook / Telegram 通道推送精简故障摘要。

### 3.5 嵌入式调度器与休眠唤醒补跑

- 4 个交易日波次：`wave4`（08:45）、`wave1`（17:30）、`wave2`（20:15，触发 EOD 信号/Paper）、`wave3`（22:15，触发每日核心热备）；另含 `weekly`（周六 03:00）与 `monthly`（每月首个周六 04:00）；
- 自动按 `trading_calendar` 跳过周末和节假日；
- 启动时与每 60 秒巡检检测休眠唤醒时钟跃迁，按波次顺序幂等补跑当日遗漏波次；
- 人工即时触发可通过工作台 `/system` 页面或调用 `POST /api/v1/system/actions/trigger-wave`。

### 3.6 分级热备与安全恢复

完整命令、四道存储防线与锁探测安全恢复规程见：

- [工作站分级热备与恢复 Runbook](runbooks/backup-restore.md)
- [工作站备份配方](operations/workstation-backup-recipe.md)

### 3.7 故障排查速查

| 现象 | 排查步骤 |
|---|---|
| `/readyz` 返回 `503` | 查看返回体 `checks` 项定位是哪个 SQLite 库或 `scheduler` 心跳失败，结合 `ditto.jsonl` 排查 |
| 休眠唤醒后波次未跑 | 在 `/system` 检查 `trading_calendar` 是否已初始化及当日是否交易日；查看 `state/scheduler_state.json` 是否有失败标记，必要时在 `/system` 手动触发 |
| 热备报 `WORKSTATION_BACKUP_LOW_DISK_SPACE` | 目标卷剩余空间 `< 2 GiB` 或 `< 2 × 预估包体`，释放磁盘空间或使用 `--dest` 导出至外置盘 |
| 恢复报 `WORKSTATION_RESTORE_ACTIVE_LOCK` | 目标 SQLite 存在活跃写锁；先停止 `ditto-api` 及其他写进程后再运行 `ditto ops restore-workstation` |
| 数据源偶发失败 | 在 `/system` 检查 `upstream_sources` 与失败波次，待源恢复后对受影响数据集执行定向 `refetch` |

---

## 第四部分：关联文档

- [R1 日常运营手册](runbooks/r1-daily-operations.md)
- [工作站分级热备与恢复 Runbook](runbooks/backup-restore.md)
- [工作站备份配方](operations/workstation-backup-recipe.md)
- [容器部署说明](../deploy/docker/README.md)
- [后端配置文档](../apps/backend/docs/configuration.md)
- [数据层手册](../packages/data/docs/data-manual.md)
- [ADR 0022：工程收口与单进程运行时](adr/0022-engineering-sealoff-single-package-pnpm-and-embedded-scheduler.md)
