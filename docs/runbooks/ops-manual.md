# Ditto 项目运维手册

**最后更新：2026-12-25**

> 本文档覆盖单进程本地优先架构与五域存储布局（[ADR 0022](../adr/0022-engineering-sealoff-single-package-pnpm-and-embedded-scheduler.md) / [ADR 0023](../adr/0023-delivery-reliability-closure-and-merge-freeze-retirement.md) / [ADR 0024](../adr/0024-five-domain-storage-layout-three-sqlite-and-metadata-retirement.md)）：`uv` + `pnpm 10` + `Node 24` 工具链、Granian `--workers 1` 单进程服务（`ditto serve`）、嵌入式 APScheduler 3.11 调度器、五域三纯净 SQLite `PRAGMA user_version` 顺序迁移器，以及分级核心热备与 `/system` 原生可观测性闭环。

---

## 第一部分：环境初始化与常用命令

### 1.1 系统与工具链要求

| 组件 | 要求 / 版本声明来源 |
|---|---|
| 操作系统 | Linux x86_64、Linux ARM64 (`aarch64`)、macOS ARM64 |
| Python | 根 `.python-version`（由 `uv` 托管，CPython 3.13） |
| uv / Task | 根 `pyproject.toml`（`tool.uv.required-version`）与 `.task-version` |
| Node / pnpm | 根 `.node-version`（Node 24）与 `package.json`（`packageManager` pnpm 10） |
| 磁盘 | 推荐 ≥ 20 GB 可用空间（热备前置熔断阈值 2 GiB） |

工具链安装细节见 [开发工具链](../engineering/toolchain.md)。

### 1.2 初始化与验证

```bash
task bootstrap                 # 初始化 Python (.venv) 与 Web (pnpm) 冻结锁环境
task browser-install           # 安装 Playwright Chromium 与 WebKit
task pre-commit-install        # 安装本地提交钩子
task check                     # 全栈快速质量门禁
```

### 1.3 常用运行与门禁命令

| 命令 | 说明 |
|---|---|
| `task dev` | 受监督启动隔离后端 API + Vite Web 开发对（自动分配隔离端口与临时状态根） |
| `uv run --no-sync ditto serve --web-dist apps/web/dist` | 单进程工作站模式（FastAPI + 同源静态前端 + 嵌入式调度器，监听 `127.0.0.1:8100`） |
| `task server` | 单进程启动后端 API（Granian `--workers 1`，`127.0.0.1:8100`） |
| `task check-contract` | 跨栈 OpenAPI + Web TypeScript 契约零漂移检查 |
| `task arch-check` | 原生 `tach` 模块边界 + 包卫生 + 架构异味检查 |
| `task pit` | Point-in-Time 防前视哨兵测试集 |
| `task deploy-macos -- --mode precheck --release-dir <dir>` | Mac mini 常驻部署只读预检、可验证切版（`cutover --yes`）与防盲退回滚（`rollback --yes`） |
| `task verify-macos [-- --receipt <path>]` | 本机切版候选 SHA 原生平台专项验收（单线程数值库 + 独立临时隔离目录，顺序实跑 `platform-native-test`、`platform-backend-unit`、`platform-api-smoke` 与 WebKit `today-markets-v2` 并落盘回执） |
| `uv run --no-sync ditto ops reset-trial-counters --yes` | 封板/发版前显式归零开发期 DSR 试验计数与去重表（自动留存归零前 `core` 热备快照与审计日志） |
| `task verify-push -- --full` | 发布前/游离发布检出完整三阶段验收阶梯（须核对输出实际执行 `$ task check-static`、`$ task check-tests -- --include-pit`、`$ task test-system`，不可只看退出码 0；空 diff 不带 `-- --full` 时会提示 `no checks were run`） |
| `task clean` | 清理本地测试与构建缓存 |

---

## 第二部分：单进程部署（macOS 原生守护 & Docker）

- **macOS 原生常驻守护（推荐个人本机）**：使用 `deploy/macos/org.ditto.workstation.plist.template` 配合 macOS Keychain 密钥预加载运行 `ditto serve --web-dist ...`，详见 [macOS 常驻指南](../../deploy/macos/README.md)。
- **Docker 单镜像双架构部署**：单一服务 `ditto`（`linux/amd64` + `linux/arm64`，`ghcr.io/chevy7/ditto`），单进程内嵌静态前端（`DITTO_WEB_DIST_DIR=/opt/ditto/web`）与 APScheduler 3.11 调度器，详见 [容器部署说明](../../deploy/docker/README.md)。

```bash
# 容器健康与页面核验（宿主端口仅绑定 127.0.0.1:8100）
curl --fail http://127.0.0.1:8100/healthz
curl --fail http://127.0.0.1:8100/readyz
curl --fail http://127.0.0.1:8100/
```

---

## 第三部分：单进程运行时与五域存储运维指南

### 3.1 服务架构与五域存储布局（ADR 0024）

```text
┌──────────────────────────────────────────────────────────────────────┐
│  ditto serve (Granian ASGI, --workers 1, 127.0.0.1:8100)             │
│  ├── FastAPI REST API + 同源静态 Web + /healthz + /readyz            │
│  ├── Embedded APScheduler 3.11 (纯内存 JobStore, Asia/Shanghai)       │
│  └── BoundedSubprocessExecutor (spawn 进程池, 隔离回测与波次摄取)     │
└─────────────────────────────────┬────────────────────────────────────┘
                                  ▼
┌──────────────────────────────────────────────────────────────────────┐
│  DITTO_STATE_ROOT（五域正交分离）                                      │
│  ├── workstation/workstation.sqlite  (RPO=0 账本/计划/复盘/研究状态)  │
│  │   └── workstation/attachments/    (RPO=0 手工交割单与轻量快照附件) │
│  ├── reference/reference.sqlite      (RPO=0 标的主档/别名/交易日历)   │
│  ├── catalog/lake_catalog.sqlite     (可重建 数据湖代际/水位/DQ/漂移) │
│  ├── lake/                           (可重拉 Zstd Parquet 黄金湖表)   │
│  ├── runtime/                        (瞬态 .server.lock/.bootstrap.lock/调度) │
│  └── backups/workstation/            (Gzip 分级热备归档 + 回执)       │
└──────────────────────────────────────────────────────────────────────┘
```

### 3.2 核心环境变量与凭证管理

配置文件按 `config/<environment>/` 管理。敏感凭证仅通过系统 Keychain/keyring 或环境变量注入，严禁写入仓库：

| 环境变量 | 说明 |
|---|---|
| `DITTO_CONFIG_ROOT` / `DITTO_STATE_ROOT` / `DITTO_CACHE_ROOT` | 显式配置、五域状态与可删缓存根目录 |
| `DITTO_PORT` / `DITTO_HOST_PORT` | 本机默认监听端口（`8100`）与 Docker 宿主机映射端口（`8100` → 容器内 `8000`） |
| `DITTO_WEB_DIST_DIR` | 同源托管静态前端产物目录（如 `apps/web/dist`） |
| `TUSHARE_TOKEN` / `FRED_API_KEY` / `FUYAO_API_KEY` | 上游数据源凭证 |
| `DITTO_WEBHOOK_URL` / `DITTO_TELEGRAM_BOT_TOKEN` + `DITTO_TELEGRAM_CHAT_ID` | 失败告警通知凭证 |
| `DITTO_BACKUP_ENABLED_DBS` | `core` 档热备库列表，默认 `workstation,reference`，可按需设 `workstation,reference,lake_catalog` |
| `DITTO_BACKUP_MAX_DIR_BYTES` / `DITTO_BACKUP_MIN_FREE_BYTES` | 备份目录硬上限（默认 500 MiB）与剩余空间前置熔断阈值（默认 2 GiB） |
| `DITTO_SUBPROCESS_MAX_WORKERS` / `DITTO_SCHEDULER_AUTO_CATCHUP` | 子进程池上限（1–4，默认 2）与启动期自动补跑开关（默认 `true`） |

完整配置项见 [后端配置文档](../../apps/backend/docs/configuration.md)。

### 3.3 三套纯净 SQLite 顺序迁移与写入耐久策略

全部 3 套 SQLite 库（`workstation.sqlite` `v8`、`reference.sqlite` `v3`、`lake_catalog.sqlite` `v2`）均由零依赖 `PRAGMA user_version` 顺序迁移器（`ditto_platform.foundation.db.sqlite_migrator`）在事务内管理：启动时自动推进未应用迁移并执行 `PRAGMA quick_check`；迁移失败原子回滚并阻止启动；遇更高版本数据库 fail-closed 拒绝降级启动。

写入耐久按 RPO 属性分级强制执行：RPO=0 核心库 `workstation.sqlite` 与 `reference.sqlite` 的每条可写连接均显式设置 `PRAGMA synchronous = FULL`（回读值为 `2`），防止主机掉电或内核异常导致已确认交易/主档/试验计数回滚；可重建的 `lake_catalog.sqlite` 保持 `PRAGMA synchronous = NORMAL`（回读值为 `1`）以兼顾批量波次吞吐。短命工作线程退出时，连接池通过弱引用终结器确定性关闭并回收对应 SQLite 句柄。

### 3.4 健康探针、日志与失败告警

| 端点 | 含义 |
|---|---|
| `GET /healthz` | 进程存活与运行特性（`scheduler`、`backup`） |
| `GET /readyz` | 真实就绪探针：配置/状态/缓存目录 + 3 套 SQLite 连通性（`workstation_db`、`reference_db`、`lake_catalog_db`）+ APScheduler 存活心跳（任一失败返回 HTTP `503`） |
| `GET /api/v1/system/status` | 系统状态、发布提交身份、`scheduler` / `backup` 摘要与版本号 |
| `GET /api/v1/system/data-health` | 工作台 `/system` 完整健康视图（调度心跳、四波次水位、三库状态、热备回执、39 表五维 SLO、AIMD/熔断/冷启动锁 `ingestion_telemetry`、单策略信号门 `strategy_gate_decisions`、DQ 异常与漂移） |
| `GET /api/v1/system/trading-calendar` | 返回 `reference.sqlite` 中指定交易所（默认 `SSE`）有序开市交易日列表，驱动前端 `QueryClock` 真实交易日历步进 |

日志由 Loguru 以 JSONL 输出至 `DITTO_LOG_DIR`（默认 `<state_root>/logs/ditto.jsonl`）。Q11 分级告警目录共 14 条规则（含波次失败 `wave_failure`、严重 DQ 异常 `dq_severe_anomaly`、热备失败 `backup_failure`、上游熔断 `ops_upstream_circuit_open`、日历空洞 `ops_calendar_hole_detected`、历史防篡改熔断 `ops_historical_tamper_blocked` 及单策略局部挂起 `decision_strategy_partial_hold`），自动通过 macOS 通知/邮件渠道去重分发（全部 `C3` 表静默不推送）。

### 3.5 嵌入式调度器、多日休眠补跑与空洞自愈

- 4 个交易日波次：`wave4`（08:45）、`wave1`（17:30）、`wave2`（20:15，按 `extract_strategy_ast_datasets` AST 依赖执行单策略零连坐信号门，满足条件的策略立即发包并驱动 `Paper` 自动跟跑）、`wave3`（22:15，对挂起策略幂等补发信号、校验 `C0/C1` 日历空洞并触发每日 `core` 热备）；另含周末 `weekly` 与月初 `monthly` 重扫；
- 按 `reference.sqlite` 中的 `trading_calendar` 自动跳过周末和法定节假日；若检测到活跃 `runtime/.bootstrap.lock`，自动礼让推迟波次并记录 `waves_deferred_by_bootstrap`，冷启动结束后立即补跑；
- 启动时与每 60 秒巡检检测休眠唤醒时钟跃迁，支持跨 30–90 天按序幂等补跑遗漏交易日与波次；状态持久化在 `runtime/scheduler_state.json`；
- 运维可随时运行 `ditto data doctor`（含亚秒级 `calendar_hole_audit`）或 `ditto data heal-holes [--dry-run | --yes]` 精准自愈缺失交易日空洞；历史数据合法大批量重刷须显式传 `--allow-historical-rewrite` 以放行 `L1_HISTORICAL_TAMPER_SUSPECT` 熔断器。

### 3.6 故障排查速查

| 现象 | 排查步骤 |
|---|---|
| `/readyz` 返回 `503` | 查看返回体 `checks` 项定位是 `workstation_db`、`reference_db`、`lake_catalog_db` 还是 `scheduler` 心跳失败，结合 `ditto.jsonl` 排查 |
| 休眠唤醒后波次未跑 | 在 `/system` 检查 `reference.sqlite` 的 `trading_calendar` 是否已播种、`runtime/.bootstrap.lock` 是否存在活跃冷启动，以及 `runtime/scheduler_state.json` 状态，必要时手动触发波次或运行 `ditto data heal-holes` |
| 写入报 `L1_HISTORICAL_TAMPER_SUSPECT` | 触发历史封账防篡改熔断（修改/删除 `>7` 天前历史超过阈值）；核对是否为上游异常截断，确认合法重刷时显式加 `--allow-historical-rewrite` |
| 热备报 `WORKSTATION_BACKUP_LOW_DISK_SPACE` | 目标卷剩余空间 `< 2 GiB` 或 `< 2 × 预估包体`，清理空间或用 `--dest` 导出至外置盘 |
| 恢复报 `WORKSTATION_RESTORE_ACTIVE_LOCK` | `runtime/.server.lock` 或目标 SQLite 存在活跃写锁；先停止 `ditto` 服务后再运行 `ditto ops restore-workstation` |

---

## 第四部分：关联运维文档

- [日常运行巡检手册](daily-operations.md)
- [工作站分级热备与恢复 Runbook](backup-restore.md)
- [旧 SHA 发布资格恢复](old-sha-release-recovery.md)
- [macOS 常驻守护说明](../../deploy/macos/README.md) · [容器部署说明](../../deploy/docker/README.md)
- [后端配置文档](../../apps/backend/docs/configuration.md) · [数据平台权威手册 v3.0](../../packages/data/docs/data-manual.md)
