# Ditto 配置系统操作手册

**最后更新：2026-12-23**（对齐 [ADR 0022](../../../docs/adr/0022-engineering-sealoff-single-package-pnpm-and-embedded-scheduler.md) / [ADR 0024](../../../docs/adr/0024-five-domain-storage-layout-three-sqlite-and-metadata-retirement.md) 单进程运行时、五域存储布局与 `local-223` 单栈日志可观测性闭环）

## 1. 概述与显式根目录边界

Ditto 配置系统采用分层 `.env` 文件 + 环境变量覆盖 + 系统 Keychain/keyring 密钥注入设计，全部在唯一 composition root（`apps/backend/src/ditto_apps/registry/infra/config.py`）一次性解析并通过 Dishka DI 注入各能力包。

生产进程不探测 Git checkout、`.git`、`Taskfile.yml` 或当前工作目录来推断路径；以下三个根目录必须为显式绝对路径（开发默认使用 XDG 用户目录或 `task dev` 隔离目录，测试默认使用临时目录）：

| 核心根变量 | 职责 |
|---|---|
| `DITTO_CONFIG_ROOT` | 只读配置根（其下包含 `config/{default,development,testing,production}/`） |
| `DITTO_STATE_ROOT` | 五域持久状态与数据湖根（`workstation/`、`reference/`、`catalog/`、`lake/`、`runtime/`） |
| `DITTO_CACHE_ROOT` | 可随时安全清空的缓存根（如 `intraday/` 分钟/逐笔按需缓存） |

`uv.lock` 统一锁定 **Linux x86_64**、**Linux ARM64 (`aarch64`)** 与 **macOS ARM64** 三平台，严禁用 `pip` / `conda` / `poetry` 绕过锁文件修改环境。

---

## 2. 凭证与密钥管理（严禁明文落盘）

上游数据源凭证与通知密钥加载优先级为：**环境变量 > 系统 Keychain/keyring > 空默认值**，严禁写入 `config/**/*.env` 并提交入库：

```bash
# 使用系统 keyring 安全写入凭证（macOS Keychain / Linux SecretService）
uv run --no-sync python -c "
import keyring
keyring.set_password('tushare', 'token', '<YOUR_TUSHARE_TOKEN>')
keyring.set_password('fred', 'api_key', '<YOUR_FRED_API_KEY>')
keyring.set_password('twelvedata', 'api_key', '<YOUR_TWELVEDATA_API_KEY>')  # 可选
"

# 核验凭证是否可读（不打印明文）
uv run --no-sync python -c "
import keyring
print('Tushare:', bool(keyring.get_password('tushare', 'token')))
print('FRED:', bool(keyring.get_password('fred', 'api_key')))
"
```

在 macOS `launchd` 常驻场景下，`ditto serve` 启动阶段通过 `preload_runtime_secrets` 从 Keychain 预加载密钥并在 `BoundedSubprocessExecutor`（`spawn`）子进程间内存透传，无需在 plist 中明文落盘。

---

## 3. 五域存储派生布局（ADR 0024）

所有持久路径均由 `DITTO_STATE_ROOT` 派生（原 `state/ditto.sqlite`、`trading/trading.sqlite` 与 `metadata/metadata.sqlite` 已彻底退役）：

| 物理子路径 | RPO 等级 | 职责与内容 |
|---|---|---|
| `{DITTO_STATE_ROOT}/workstation/workstation.sqlite` | **RPO=0（每日 `core` 热备必选）** | Paper/Manual 单事件账本（`account_journal_*`）、信号否决、次日计划、周期复盘、保存因子/策略/多策略组合、外部信号注册、告警规则与试验计数 |
| `{DITTO_STATE_ROOT}/workstation/attachments/` | **RPO=0（`full` 热备包含）** | 手工账本交割单与轻量图表快照附件（SQLite 内只存安全相对引用，零 Blob） |
| `{DITTO_STATE_ROOT}/reference/reference.sqlite` | **RPO=0（每日 `core` 热备必选）** | `instrument_master`、`instrument_alias`（含北交所老代码映射）与 `trading_calendar` |
| `{DITTO_STATE_ROOT}/catalog/lake_catalog.sqlite` | 可随湖重建 | `lake_generations`、`dataset_watermarks`、`ingestion_runs`、`dq_anomalies`、`historical_drift_log`、`alert_dispatch_log` |
| `{DITTO_STATE_ROOT}/lake/` | 可重拉重建 | Data Lake v2 Zstd Parquet 黄金表分区（权威目录见 [数据手册 v3.0](../../../packages/data/docs/data-manual.md)） |
| `{DITTO_STATE_ROOT}/runtime/` | 瞬态可丢弃 | `.server.lock`、`wave_*.lock`、`scheduler_state.json`、`fallback_source_state.json`（永不进入备份） |
| `{DITTO_STATE_ROOT}/backups/workstation/` | 本地热备归档 | `.tar.gz` + `.sha256` 分级热备包与 `latest-receipt.json` |

---

## 4. `config/` 目录与域配置文件详解

```text
config/
├── default/
│   ├── dq_rules/                     # 数据集 DQ 声明规则
│   ├── etf_share_conversions.json    # ETF 公告份额折算核定事实
│   └── golden_dataset.yml            # 黄金基准测试标的配置
└── {development,testing,production}/
    ├── system.env                    # 环境、时区（Asia/Shanghai）、调试开关
    ├── data_store.env                # 存储覆盖选项
    ├── data_source.env               # Tushare HTTPS 基础地址、超时、重试与限流档位
    ├── observability.env             # Loguru 单栈日志级别/格式/控制台与文件输出配置（JSONL/text，stderr 诊断流）
    ├── dq.env                        # L0/L1/L2 DQ 门禁与隔离启用配置
    └── notification.env              # SMTP / Webhook / Telegram 告警通道参数
```

### 关键配置项速查

- **`data_source.env`**：
  - `HTTP_BASE_URL`：默认 `https://api.tushare.pro`（强制 HTTPS）；
  - `HTTP_TIMEOUT` / `RETRY_MAX_ATTEMPTS`：默认 `30.0s` / `3` 次；
  - `RATE_LIMIT_PROFILE`：`free`、`paid`（兼容别名 `premium`）或 `conservative`，非法值初始化即 fail-closed。
- **`observability.env`**：
  - `LOG_LEVEL`（生产与开发配置默认 `INFO`、测试默认 `WARNING`）、`LOG_FORMAT`（生产 `json` 输出 `ditto.jsonl` / `ditto_error.jsonl`；开发 `console` 输出带紧凑 `{extra}` 的文本流至 `sys.stderr` 与 `ditto.log` / `ditto_error.log`）、`LOG_TO_CONSOLE`、`LOG_TO_FILE`；
  - `spawn` 子进程通过 `configure_worker_logging` 独立写入 `{DITTO_LOG_DIR}/ditto_worker.jsonl`（多 worker 回测按 PID 写入 `ditto_worker_backtest_<pid>.jsonl`）并透传 `(run_id, request_id)`；
  - 原 `TRACING_*` / `METRICS_*` 键已随 `local-223` 彻底退役；`ObservabilitySettings` 与 `ObservabilityConfig` 保持 `ConfigDict(extra="ignore")`，存量本机 `.env` 含旧键时平滑忽略不报错（详见 [可观测性规范](../../../docs/architecture/observability-standards.md)）。

---

## 5. 常用运行时环境变量参考

| 环境变量 | 作用 | 默认值 / 示例 |
|---|---|---|
| `ENVIRONMENT` | 运行环境选择 | `development` / `testing` / `production` |
| `DITTO_CONFIG_ROOT` / `DITTO_STATE_ROOT` / `DITTO_CACHE_ROOT` | 配置、五域状态与缓存根目录 | 生产必填绝对路径 |
| `DITTO_PORT` | `ditto serve` 与 `main.py` 默认监听端口 | `8100`（仅绑定 `127.0.0.1`） |
| `DITTO_WEB_DIST_DIR` | 单进程同源静态前端产物目录 | `apps/web/dist`（容器内 `/opt/ditto/web`） |
| `DITTO_WORKSTATION_SQLITE_PATH` | 显式覆盖 `workstation.sqlite` 路径（兼容旧别名 `DITTO_TRADING_SQLITE_PATH`） | `{DITTO_STATE_ROOT}/workstation/workstation.sqlite` |
| `DITTO_LOG_DIR` | 日志输出目录 | `{DITTO_STATE_ROOT}/logs` |
| `DITTO_BACKUP_ENABLED_DBS` | `core` 档热备库集合 | `workstation,reference` |
| `DITTO_BACKUP_MAX_DIR_BYTES` / `DITTO_BACKUP_MIN_FREE_BYTES` | 热备目录空间硬上限 / 剩余空间熔断阈值 | `524288000` (500 MiB) / `2147483648` (2 GiB) |
| `DITTO_SUBPROCESS_MAX_WORKERS` | 有界子进程池并发上限 | `2`（范围 `1..4`） |
| `DITTO_SCHEDULER_AUTO_CATCHUP` | 启动与唤醒自动补跑遗漏波次 | `true` |
| `TUSHARE_TOKEN` / `FRED_API_KEY` / `FUYAO_API_KEY` | 数据源凭证覆盖 | 优先于 keyring |
| `DITTO_DATA_TWELVEDATA_API_KEY` / `TWELVEDATA_API_KEY` | Twelve Data Free REST 可选凭证（外汇/现货金银 16y OHLC 主源，未配置自动降级） | 优先于 keyring `('twelvedata', 'api_key')` |
| `DITTO_WEBHOOK_URL` / `DITTO_TELEGRAM_BOT_TOKEN` + `DITTO_TELEGRAM_CHAT_ID` | 系统异常告警通知目标 | 按需配置 |

## 6. 新增配置项规范

1. 在所属包的 `config/` 模型（Pydantic `BaseSettings`/`BaseModel`）声明强类型字段与默认值；
2. 在 `config/{development,testing,production}/*.env` 补充默认键值（敏感密钥除外）；
3. 在 `apps/backend/src/ditto_apps/registry/infra/config.py`（`ConfigProvider`）完成注入装配并补充单测；
4. 同步更新本手册。

## 相关文档

- [架构规范索引](../../../docs/architecture/README.md) · [根 AGENTS 指南](../../../AGENTS.md) · [后端局部指南](../AGENTS.md)
- [运维总手册](../../../docs/runbooks/ops-manual.md) · [分级热备与恢复 Runbook](../../../docs/runbooks/backup-restore.md)
