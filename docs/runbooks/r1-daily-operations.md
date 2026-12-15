# R1 日常运营手册

本手册面向个人单机工作站的日常 A 股 / ETF 量化决策、Paper Trading 与手工账户管理闭环。所有本地服务只监听 `127.0.0.1`（容器通过 loopback host port 发布）；命令输出与日志中不得泄露数据源 Token、真实账户号或敏感路径。

## 1. 每日启动前检查（Preflight）

1. 确认仅运行单进程服务（`--workers 1`），监听地址为 `http://127.0.0.1:8000`：
   ```bash
   task server
   ```
2. 检查探针与运行时状态：
   ```bash
   curl --fail http://127.0.0.1:8000/healthz
   curl --fail http://127.0.0.1:8000/readyz
   curl --fail http://127.0.0.1:8000/api/v1/status
   ```
   `/readyz` 会真实核验 3 套 SQLite 数据库（`metadata.sqlite`、`trading.sqlite`、`ditto.sqlite`）连通性与嵌入式 APScheduler 心跳，任一项异常返回 HTTP `503`。
3. 核对磁盘剩余空间充足（`≥ 2 GiB`，低于阈值将触发每日核心热备前置熔断并推送告警）。
4. 在工作台 `/system` 页面确认：
   - 调度器处于运行状态且心跳时间新鲜；
   - 数据源凭证（`TUSHARE_TOKEN` / `FRED_API_KEY`）已通过环境变量或系统 keyring 注入；
   - 昨日自动核心热备回执为 `completed` 或 `skipped_unchanged`。

## 2. 四波次自动调度与休眠唤醒补跑

Ditto 已按 [ADR 0022](../adr/0022-engineering-sealoff-single-package-pnpm-and-embedded-scheduler.md) 移除外部 Prefect Server/Worker，改为在 FastAPI `lifespan` 内嵌纯内存 APScheduler 3.11 调度器（时区固定 `Asia/Shanghai`），重计算与摄取隔离在有界子进程池内执行，不阻塞 `/readyz` 与工作台查询。

| 波次 | 触发时间（上海） | 职责 |
|---|---|---|
| `wave4` | 交易日 `08:45` | 盘前海外宏观、两融份额与失败表补拉 |
| `wave1` | 交易日 `17:30` | 盘后核心日线行情、估值与国债利率基差 |
| `wave2` | 交易日 `20:15` | 资金流、财报事件、复权因子与 **EOD 信号 / Paper 自动跟单触发** |
| `wave3` | 交易日 `22:15` | 夜间稽核、失败表补拉与 **每日核心热备（`backup-workstation --profile core`）** |
| `weekly` | 周六 `03:00` | 周末股东户数与参考表更新 |
| `monthly` | 每月首个周六 `04:00` | 历史财报重述与指数权重更新 |

### 交易日历与休眠补跑语义

- 调度器通过 `ditto.sqlite` 的 `trading_calendar` 自动跳过周末与 A 股法定节假日；
- **进程启动时**以及**每 60 秒唤醒巡检**时，若检测到系统从合盖休眠唤醒或当日已过窗口但尚未完成某些波次，自动按 `wave4 -> wave1 -> wave2 -> wave3` 顺序幂等补跑，绝不重复触发已完成波次，也不对已失败波次制造 60 秒重试风暴。

## 3. 工作台 `/system` 日常巡检与人工干预

打开工作台 `/system` 页面（对应接口 `GET /api/v1/system/data-health`）：

1. **查看调度器与 3 库状态**：确认调度器心跳、`metadata`/`trading`/`ditto` 各自 Schema 版本（`PRAGMA user_version`）与体积在预算内；
2. **手动触发单波次**：如需立即补跑或重跑某一波次，点击对应波次的手动触发按钮（调用 `POST /api/v1/system/actions/trigger-wave`）；
3. **定向补拉单表**：对异常或缺失的 Tier 1 数据集执行定向重拉（`POST /api/v1/system/actions/refetch`）；
4. **运行健康体检**：点击 Doctor 检查 Parquet 与 SQLite 完整性（`POST /api/v1/system/actions/doctor`）；
5. **应急切换备用源**：仅在主源 Tushare 长时间不可用时显式开启 `fuyao_fallback` 开关，并在主源恢复后及时关闭。

## 4. 即时失败通知处置

配置 `DITTO_WEBHOOK_URL`（或 `DITTO_TELEGRAM_BOT_TOKEN` + `DITTO_TELEGRAM_CHAT_ID`）后，以下事件会自动推送 `system_ops_alert` 精简故障摘要：

| 告警类别 | 触发条件 | 处置动作 |
|---|---|---|
| `wave_failure` | 波次摄取异常或存在失败数据集 | 在 `/system` 查看失败数据集与日志 `data/logs/ditto.jsonl`，修复网络/配额后在 `/system` 手动触发对应波次 |
| `dq_severe_anomaly` | 出现新的 `L1_REJECT_WRITE` 或 `L2_QUARANTINE_ROW` 严重 DQ 异常 | 在 `/system` 核查异常明细与受影响标的，确认上游源恢复后定向 `refetch` |
| `backup_failure` | 22:15 盘后热备失败或磁盘剩余空间低于 2 GiB 触发熔断 | 检查目标盘剩余空间与权限，清理后手工执行 `uv run --no-sync ditto ops backup-workstation --profile core` |

通知发送失败不改变主业务结果。所有 Webhook URL 与 Token 仅通过环境变量或 keyring 注入，严禁写入仓库或日志。

## 5. Daily Decision、Paper 与手工成交核对

1. `wave2` 完成后，进入工作台核对当日信号、1R 仓位建议与前置风控状态；
2. 人工成交必须按真实成交事实录入 `Manual` 账本，保存附件原件至 `state/attachments/`；
3. 交易日结束后核对账本现金、持仓与净值一致性。

## 6. 备份与恢复演练

- 每日自动核心热备与手动全量导出/恢复流程见 [工作站分级热备与恢复 Runbook](backup-restore.md) 与 [工作站备份配方](../operations/workstation-backup-recipe.md)。
- 建议每次升级版本前执行一次外置盘全量导出：
  ```bash
  uv run --no-sync ditto ops backup-workstation \
    --profile full \
    --dest /Volumes/ExternalBackup/ditto
  ```

## 7. 常用 CLI 与校验命令

```bash
# 查看数据集摄取状态
uv run --no-sync ditto ops status --json

# 运行核心数据集 DQ 检查
uv run --no-sync ditto ops dq YYYY-MM-DD --json

# 核验指定交易日发布门禁
uv run --no-sync ditto ops verify-publications --date YYYY-MM-DD

# 校验工作站 SQLite 备份与完整性
uv run --no-sync ditto ops backup-workstation --profile core
uv run --no-sync ditto ops verify-sqlite --database "${DITTO_STATE_ROOT}/trading/trading.sqlite"
```
