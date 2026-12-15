# 工作站备份配方

单用户本地工作站的唯一权威备份与恢复配方（按 [ADR 0022](../adr/0022-engineering-sealoff-single-package-pnpm-and-embedded-scheduler.md) 收敛）。本配方替代所有历史多脚本备份工具，统一收口到单一 CLI：`ditto ops backup-workstation` 与 `ditto ops restore-workstation`。

操作步骤见 [工作站分级热备与恢复 Runbook](../runbooks/backup-restore.md)。

## 1. 恢复边界与分级策略

个人 macOS/Linux 工作站同时面对**不可丢失的本地人工账本**与**有限的本机 SSD 空间**。因此备份分为两档：

1. **每日自动核心热备（`--profile core`，默认开启）**：
   - 挂接在每日 **22:15 盘后末波（`wave3`）** 末尾自动执行；
   - 默认**仅备份 `trading/trading.sqlite`**（`Manual` + `Paper` 事件溯源账本），因其完全不可从上游行情重拉；
   - 可通过环境变量 `DITTO_BACKUP_ENABLED_DBS=trading,ditto`（或 `trading,ditto,metadata`）按需扩展每日核心热备范围；
   - 默认不自动日备大体积 `metadata.sqlite` 与 `strategy-artifacts/`。
2. **手动按需全量导出（`--profile full`，默认关闭）**：
   - 用于版本升级前、硬件迁移前或周期性异地冷备；
   - 在线快照全部 3 套活跃 SQLite 库（`trading.sqlite`、`ditto.sqlite`、`metadata.sqlite`）+ `state/attachments/`；
   - 传入 `--include-artifacts` 可一并打包 `strategy-artifacts/`；
   - 传入 `--dest <外部路径>` 可直接落盘到外置 SSD / NAS，不占用本机系统盘配额。

Tier 1 Parquet 行情湖（`<state_root>/lake/`）属于可从上游按覆盖合同重拉的大体积历史数据，不纳入每日 SQLite 热备。

## 2. 精确备份清单（相对 `DITTO_STATE_ROOT`）

| 路径 | 内容 | `core` | `full` |
|---|---|---|---|
| `trading/trading.sqlite` | Manual/Paper 事件账本与会话（`PRAGMA user_version` 顺序迁移纳管） | 默认包含 | 包含 |
| `state/ditto.sqlite` | 数据湖控制面（日历、主表、水位、DQ、历史漂移、策略试次） | 环境变量/参数启用 | 包含 |
| `metadata/metadata.sqlite` | 策略治理、回测任务与风控状态 | 环境变量/参数启用 | 包含 |
| `state/attachments/**` | 手工账本附件原件 | 不含 | 包含 |
| `strategy-artifacts/**` | 回测/研究产物文件 | 不含 | 仅 `--include-artifacts` |

归档默认存放在 `<DITTO_STATE_ROOT>/backups/workstation/`：

- 归档命名：`ditto-<profile>-<YYYYMMDDTHHMMSSffffffZ>.tar.gz`（纯 Python 标准库 `tarfile` + `gzip`）
- 校验侧车：`ditto-<profile>-<YYYYMMDDTHHMMSSffffffZ>.tar.gz.sha256`
- 最新状态回执：`latest-receipt.json`（供 `/healthz`、`/api/v1/status` 与 `/system` 页面实时读取）

## 3. 四道本地存储防线

| 防线 | 默认阈值 | 环境变量 / CLI 覆盖 | 行为 |
|---|---|---|---|
| 内容哈希去重 | 开启 | `--force` 跳过 | 逻辑 SHA-256 未变时返回 `skipped_unchanged`，0 字节新增 |
| GFS 精简轮转 | 7 日 + 4 周（最多 11 份） | 内置策略 | 自动淘汰超出窗口的旧归档及 `.sha256` |
| 目录硬空间上限 | `500 MiB` | `DITTO_BACKUP_MAX_DIR_BYTES` / `--max-dir-bytes` | 超限时按最旧优先淘汰，始终保留 ≥ 2 份有效归档 |
| 磁盘剩余空间熔断 | `max(2 GiB, 2 × 预估包体)` | `DITTO_BACKUP_MIN_FREE_BYTES` / `--min-free-bytes` | 空间不足时 fail-closed 拒写，记录失败回执并推送告警 |

## 4. 一致性与恢复安全保证

- **在线热备一致性**：每库使用只读 URI 连接 + SQLite Online Backup API 生成快照，支持在活跃 WAL 读连接下安全备份，随后校验 `PRAGMA integrity_check == ok` 并计算基于 Schema + 有序表数据的逻辑 SHA-256。
- **跨平台无 shell 恢复**：归档格式固定为 `gzip`，不依赖宿主机 `zstd` 或 shell 工具，可在 distroless 容器内直接执行 `ditto ops restore-workstation`。
- **安全恢复写锁门禁**：恢复前强制校验 `.sha256`、manifest、逐库文件 SHA-256、完整性与逻辑摘要；替换前对所有目标 SQLite 库执行非阻塞 `BEGIN IMMEDIATE` 写锁探测并检查 `lake/.writer.lock`，检测到活跃写锁立即 fail-closed 拒写，绝不暴力删除正在使用的 `-wal`/`-shm`。

## 5. 标准命令速查

```bash
# 日常核心热备（默认 trading.sqlite）
uv run --no-sync ditto ops backup-workstation --profile core

# 开启 ditto.sqlite 一起纳入核心热备
DITTO_BACKUP_ENABLED_DBS=trading,ditto \
  uv run --no-sync ditto ops backup-workstation --profile core

# 导出全量备份到外置盘（含附件；可追加 --include-artifacts）
uv run --no-sync ditto ops backup-workstation \
  --profile full \
  --dest /Volumes/BackupDrive/ditto

# 停写后恢复到目标状态根
uv run --no-sync ditto ops restore-workstation \
  --archive /Volumes/BackupDrive/ditto/ditto-full-YYYYMMDDTHHMMSSffffffZ.tar.gz \
  --state-root /ABSOLUTE/PATH/ditto-state
```

## 6. 关联文档

- [工作站分级热备与恢复 Runbook](../runbooks/backup-restore.md)
- [R1 日常运营手册](../runbooks/r1-daily-operations.md)
- [Ditto 项目运维手册](../ops-manual.md)
- [ADR 0022：工程收口与单进程运行时](../adr/0022-engineering-sealoff-single-package-pnpm-and-embedded-scheduler.md)
