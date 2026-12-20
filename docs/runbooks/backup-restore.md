# 工作站分级热备与恢复 Runbook

> 适用范围：Ditto 单机工作站全部 3 套纯净 SQLite 数据库（`workstation.sqlite`、`reference.sqlite`、`lake_catalog.sqlite`）与附件/产物的在线热备、校验、迁移和安全恢复。详细策略与存储边界参见 [ADR 0024](../adr/0024-five-domain-storage-layout-three-sqlite-and-metadata-retirement.md) 与 [运维总手册](ops-manual.md)。

## 1. 五域目录与恢复单元

Ditto 运行时状态统一位于 `DITTO_STATE_ROOT` 下（原 `state/` 与 `metadata/metadata.sqlite` 已按 ADR 0024 彻底退役）；Parquet 黄金数据湖位于 `DITTO_DATA_ROOT/lake/`（默认等于 `DITTO_STATE_ROOT`，支持独立外置大容量盘挂载）：

| 逻辑名 | 相对路径 | 数据性质 | `--profile core` 默认 | `--profile full` |
|---|---|---|---|---|
| `workstation` | `workstation/workstation.sqlite` | 个人资产、三账户账本、Paper 会话、策略/组合、EOD 信号、回测运行、自选、笔记、自定义因子、外部信号、否决、复盘与风控（**RPO=0 不可重拉**） | **开启（必选）** | 开启 |
| `reference` | `reference/reference.sqlite` | 证券主表 `instrument_master`、别名映射 `instrument_alias` 与交易日历 `trading_calendar`（**RPO=0，保护账本 `instrument_id` 不漂移**） | **开启（必选）** | 开启 |
| `lake_catalog` | `catalog/lake_catalog.sqlite` | 数据湖编目、分区代际、水位、入湖审计、DQ 异常与漂移日志（**可随数据湖重建**） | 关闭（可按需 opt-in） | 开启 |
| 附件树 | `workstation/attachments/` | 手工账本交割单/截图等轻量附件 | 关闭 | 开启 |
| 产物树 | `strategy-artifacts/` | 大体积回测产物（可选） | 关闭 | 需显式 `--include-artifacts` |
| 运行态目录 | `runtime/` | `.server.lock`、`wave_*.lock`、`scheduler_state.json`、`fallback_source_state.json` | 绝不备份 | 绝不备份 |

- 默认每日自动热备在 **22:15 盘后末波（`wave3`）** 末尾触发 `backup-workstation --profile core`，自动备份 **`workstation` + `reference`** 两个 RPO=0 数据库（压缩后通常 <10 MiB、约 1–2 秒），绝不把可重建的 `lake_catalog` 混入每日热备，避免恢复后水位与磁盘 Parquet 失步。
- 如需按需追加 `lake_catalog`，设置 `DITTO_BACKUP_ENABLED_DBS=workstation,reference,lake_catalog` 或传 `--dbs`；若环境变量拼写错误，命令会写失败回执并触发告警。
- 所有归档统一采用 SQLite Online Backup API 逐库快照 + `PRAGMA integrity_check` + 逻辑内容 SHA-256 + 标准库 `gzip`（`.tar.gz` + `.sha256` 校验文件），不依赖宿主机 `zstd` 二进制，可在无 shell 的 distroless 容器内直接恢复。

## 2. 四道本地存储成本防线

1. **内容哈希去重（Skip-if-Unchanged）**：逻辑 SHA-256 与当前目录最新有效归档完全一致时（周末、节假日或无变更日）跳过落盘，仅更新 `latest-receipt.json` 的 `checked_at`（0 字节增量）。加 `--force` 可强制写入。
2. **GFS 精简轮转**：每个档位仅保留最近 **7 份日备 + 4 份周备（最多 11 份）**。
3. **目录硬空间上限**：默认上限 **500 MiB**（`DITTO_BACKUP_MAX_DIR_BYTES` 或 `--max-dir-bytes`），超限时自动淘汰最旧归档，且始终至少保留最新 **2 份**有效归档。
4. **剩余空间前置熔断**：写入前检查目标卷剩余空间；低于 **2 GiB**（`DITTO_BACKUP_MIN_FREE_BYTES` 或 `--min-free-bytes`）或低于 `2 × 预估包体` 时 **fail-closed 拒绝写入并触发失败告警通知**，严禁写满系统盘。

## 3. 在线热备命令

### 3.1 每日核心热备（`core` 档位）

```bash
# 默认热备 workstation.sqlite + reference.sqlite（支持在活跃读连接下在线执行）
uv run --no-sync ditto ops backup-workstation --profile core

# 按需额外纳入 lake_catalog.sqlite
DITTO_BACKUP_ENABLED_DBS=workstation,reference,lake_catalog \
  uv run --no-sync ditto ops backup-workstation --profile core

# 或通过 CLI 显式指定状态根与库列表
uv run --no-sync ditto ops backup-workstation \
  --state-root /ABSOLUTE/PATH/ditto-state \
  --profile core \
  --dbs workstation,reference
```

### 3.2 按需全量导出至外置盘（`full` 档位）

```bash
# 导出全部 3 库 + workstation/attachments/ 至外置盘或网络盘
uv run --no-sync ditto ops backup-workstation \
  --profile full \
  --dest /Volumes/ExternalBackup/ditto

# 如需连同大体积 strategy-artifacts/ 一并导出
uv run --no-sync ditto ops backup-workstation \
  --profile full \
  --include-artifacts \
  --dest /Volumes/ExternalBackup/ditto
```

### 3.3 单库调试工具（低层原子检查）

```bash
uv run --no-sync ditto ops verify-sqlite --database /ABSOLUTE/PATH/workstation.sqlite
uv run --no-sync ditto ops backup-sqlite \
  --source /ABSOLUTE/PATH/workstation.sqlite \
  --destination /ABSOLUTE/PATH/workstation-snapshot.sqlite
```

### 3.4 从旧版三库（`trading.sqlite` / `ditto.sqlite` / `metadata.sqlite`）一次性迁移

ADR 0024 之前初始化的工作站，在停服窗口运行一次 `migrate-storage-v2` 完成原地切换（自动跳过 `metadata.sqlite` 内 ~110 万行 v1 僵尸表，且保留原 `trading/`、`state/`、`metadata/` 目录作为只读回滚点直至验收后手动清理）：

```bash
# 1. 只读盘点：核对源库行数与目标路径，不写盘
uv run --no-sync ditto ops migrate-storage-v2 \
  --state-root "${DITTO_STATE_ROOT}" --dry-run

# 2. 停止单进程服务后执行迁移与完整性复核
uv run --no-sync ditto ops migrate-storage-v2 \
  --state-root "${DITTO_STATE_ROOT}" --yes
```

## 4. 安全恢复流程（Fail-Closed 写锁门禁）

`restore-workstation` 在修改任何目标文件前依次执行：

1. 核验 `.tar.gz.sha256` 校验文件与归档完整性（拒绝软链接、绝对路径与 `..` 路径穿越）；
2. 解包至临时目录，逐库复验文件 SHA-256、`PRAGMA integrity_check == ok`、单库逻辑 SHA-256 与整包 `combined_logical_sha256`；
3. 探测服务运行锁（`runtime/.server.lock`）、目标 SQLite 活跃写锁（`BEGIN IMMEDIATE` 非阻塞探测）及数据湖写锁（`${DITTO_DATA_ROOT}/lake/.writer.lock`）；**只要存在活跃锁，立即以 `WORKSTATION_RESTORE_ACTIVE_LOCK` fail-closed 拒写，严禁暴力删 `-wal/-shm` 覆写活库**；
4. 原子替换并在落盘后再次校验 `PRAGMA integrity_check` 与逻辑 SHA-256；回执显式输出 `restored_dbs` 与 `untouched_dbs`。

### 4.1 恢复演练（推荐先恢复至独立临时根）

```bash
# 1. 恢复到全新演练状态根
uv run --no-sync ditto ops restore-workstation \
  --archive /ABSOLUTE/PATH/ditto-core-YYYYMMDDTHHMMSSffffffZ.tar.gz \
  --state-root /ABSOLUTE/PATH/restore-drill-state

# 2. 校验恢复后的 workstation.sqlite 与 reference.sqlite
uv run --no-sync ditto ops verify-sqlite \
  --database /ABSOLUTE/PATH/restore-drill-state/workstation/workstation.sqlite
uv run --no-sync ditto ops verify-sqlite \
  --database /ABSOLUTE/PATH/restore-drill-state/reference/reference.sqlite
```

### 4.2 原地恢复（先停服务）

```bash
# 1. 停止单进程 API/调度服务（或 docker compose down）
# 2. 执行安全恢复（若忘记停写，命令会自动检测写锁并拒绝覆写）
uv run --no-sync ditto ops restore-workstation \
  --archive /ABSOLUTE/PATH/ditto-core-YYYYMMDDTHHMMSSffffffZ.tar.gz \
  --state-root "${DITTO_STATE_ROOT}"

# 3. 重启服务并检查 /readyz 与 /system 页面回执
curl --fail http://127.0.0.1:8100/readyz
```

## 5. 失败处置

- **`WORKSTATION_BACKUP_LOW_DISK_SPACE`**：目标卷剩余空间不足 2 GiB 或小于 2 倍预估包体。先释放磁盘空间或改用 `--dest` 指向外置盘后重试。
- **`WORKSTATION_RESTORE_ACTIVE_LOCK`**：仍有服务或 CLI 持有服务锁或目标 SQLite 写锁。彻底停止 Ditto 服务进程确认无写锁后重新执行 `restore-workstation`。
- **`WORKSTATION_RESTORE_FAILED`（checksum / integrity mismatch）**：归档或 `.sha256` 已损坏，改选上一份有效归档恢复，保留损坏样本用于排查。
- **`STORAGE_MIGRATION_ACTIVE_LOCK` / `STORAGE_MIGRATION_TARGET_EXISTS`**：服务未停或目标库已存在；停止服务或核对目标状态后重跑 `migrate-storage-v2`。
