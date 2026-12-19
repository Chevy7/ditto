# 日常运行巡检手册

本手册面向个人单机工作站的日常 A 股 / ETF 量化决策、Paper Trading 与手工账户管理闭环。所有本地服务默认只监听 `127.0.0.1:8100`；命令输出与日志中不得泄露数据源 Token、真实账户号或敏感凭证。

## 1. 每日启动与就绪检查（Preflight）

1. 确认仅运行单进程服务（`--workers 1`），监听 `http://127.0.0.1:8100`（macOS `launchd` 常驻或 `ditto serve` / `task server`）。
2. 检查探针与运行时状态：
   ```bash
   curl --fail http://127.0.0.1:8100/healthz
   curl --fail http://127.0.0.1:8100/readyz
   curl --fail http://127.0.0.1:8100/api/v1/status
   ```
   `/readyz` 真实核验 [ADR 0024](../adr/0024-five-domain-storage-layout-three-sqlite-and-metadata-retirement.md) 三套纯净 SQLite 数据库（`workstation_db`、`reference_db`、`lake_catalog_db`）连通性与嵌入式 APScheduler 心跳，任一项异常返回 HTTP `503`。
3. 核对磁盘剩余空间充足（`≥ 2 GiB`，低于阈值将触发每日核心热备前置熔断并推送告警）。
4. 在工作台 `/system` 页面确认：
   - 调度器运行正常且心跳新鲜；
   - 数据源凭证（`TUSHARE_TOKEN` / `FRED_API_KEY`）已通过 Keychain/keyring 或环境变量注入；
   - 最近自动核心热备回执为 `completed` 或 `skipped_unchanged`。

## 2. 四波次自动调度与休眠唤醒补跑

Ditto 在 FastAPI `lifespan` 内嵌纯内存 APScheduler 3.11 调度器（时区固定 `Asia/Shanghai`），重计算与波次摄取隔离在有界子进程池内执行，不阻塞 `/readyz` 与工作台查询。

| 波次 | 触发时间（上海） | 职责 |
|---|---|---|
| `wave4` | 交易日 `08:45` | 盘前海外宏观、两融份额与失败表补拉（绝不静默触发 Paper 自动跟跑） |
| `wave1` | 交易日 `17:30` | 盘后核心日线行情、主档增量 upsert、估值与利率基差 |
| `wave2` | 交易日 `20:15` | 资金流、财报/公司事件、复权因子与 **跨波次 Tier 1/2 门控 EOD 信号 / Paper 自动跟跑** |
| `wave3` | 交易日 `22:15` | 夜间财务宏观稽核、Tier 1 恢复后幂等信号补发与 **每日核心热备（`backup-workstation --profile core`）** |
| `weekly` | 周末定检 | 股东户数、质押与双源除权/分红旁路对账 |
| `monthly` | 月初定检 | 最近报告期财报重述重扫与指数权重更新 |

- 调度器通过 `reference/reference.sqlite` 的 `trading_calendar` 自动跳过周末与法定节假日；
- **进程启动时**以及**每 60 秒唤醒巡检**时，若检测到合盖休眠唤醒或当日已过窗口未执行波次，自动按 `wave4 -> wave1 -> wave2 -> wave3` 顺序幂等补跑（状态记录于 `runtime/scheduler_state.json`）。

## 3. 工作台 `/system` 日常巡检与人工干预

打开工作台 `/system` 页面（对应 `GET /api/v1/system/data-health`）：

1. **查看调度器与三库状态**：确认调度器心跳、`workstation.sqlite` / `reference.sqlite` / `lake_catalog.sqlite` 各自 Schema 版本（`PRAGMA user_version`）与体积正常；
2. **手动触发单波次**：点击对应波次触发按钮（`POST /api/v1/system/actions/trigger-wave`）；
3. **定向补拉单表**：对异常或缺失数据集执行定向重拉（`POST /api/v1/system/actions/refetch`）；
4. **运行健康体检**：点击 Doctor 校验 Parquet 与 SQLite 完整性（`POST /api/v1/system/actions/doctor`）。

## 4. 次日信号、Paper 与手工成交核对

1. `wave2`（或 `wave3` 补发）完成后，进入 `/portfolio/signals` 核对当日信号（留意是否存在 Tier 2 辅助数据集降级提示）、`1R` 仓位建议与事前风控约束；
2. 人工实盘成交按真实交割事实录入或导入 `/portfolio/accounts` 的 `Manual` 账本（不可变事件落入 `workstation/workstation.sqlite`，轻量快照附件存至 `workstation/attachments/`）；
3. 周末在 `/portfolio/review` 完成三账户四腿执行 Alpha 与纪律标签复盘。

## 5. 常用 CLI 与备份校验命令

详细灾备流程见 [工作站分级热备与恢复 Runbook](backup-restore.md)。建议每次升级常驻版本前执行一次热备校验：

```bash
# 执行每日核心热备（默认备份 workstation.sqlite + reference.sqlite）
uv run --no-sync ditto ops backup-workstation --profile core

# 按需全量导出（三库 + workstation/attachments/）至外置盘
uv run --no-sync ditto ops backup-workstation \
  --profile full \
  --dest /Volumes/ExternalBackup/ditto

# 单独校验核心 SQLite 完整性
uv run --no-sync ditto ops verify-sqlite \
  --database "${DITTO_STATE_ROOT}/workstation/workstation.sqlite"
uv run --no-sync ditto ops verify-sqlite \
  --database "${DITTO_STATE_ROOT}/reference/reference.sqlite"
```
