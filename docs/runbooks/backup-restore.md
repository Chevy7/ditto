# 工作站分级热备与恢复 Runbook

> 适用范围：Ditto 单机工作站全部 3 套活跃 SQLite 数据库（`trading.sqlite`、`ditto.sqlite`、`metadata.sqlite`）与附件/产物的在线热备、校验和安全恢复。详细策略与磁盘预算参见 [工作站备份配方](../operations/workstation-backup-recipe.md) 与 [ADR 0022](../adr/0022-engineering-sealoff-single-package-pnpm-and-embedded-scheduler.md)。

## 1. 恢复单元与默认档位

Ditto 运行时状态统一位于 `DITTO_STATE_ROOT` 下：

| 逻辑名 | 相对路径 | 数据性质 | `--profile core` 默认 | `--profile full` |
|---|---|---|---|---|
| `trading` | `trading/trading.sqlite` | `Manual` + `Paper` 事件溯源账本（**不可重拉**） | **开启** | 开启 |
| `ditto` | `state/ditto.sqlite` | 数据湖控制面（交易日历、证券主表、水位、DQ、策略试次） | 关闭（可按需开启） | 开启 |
| `metadata` | `metadata/metadata.sqlite` | 策略治理、回测运行与风控状态 | 关闭（可按需开启） | 开启 |
| 附件树 | `state/attachments/` | 手工账本交割单等本地附件 | 关闭 | 开启 |
| 产物树 | `strategy-artifacts/` | 大体积回测产物（可选） | 关闭 | 需显式 `--include-artifacts` |

- 默认每日自动热备在 **22:15 盘后末波（`wave3`）** 末尾触发 `backup-workstation --profile core`，仅备份不可重拉的 `trading.sqlite`，保护个人工作站有限磁盘。
- 若需将 `ditto.sqlite` 纳入每日自动热备，在环境中设置 `DITTO_BACKUP_ENABLED_DBS=trading,ditto`。
- 所有归档统一采用 SQLite Online Backup API 逐库快照 + `PRAGMA integrity_check` + 逻辑内容 SHA-256 + 标准库 `gzip`（`.tar.gz` + `.sha256` 校验文件），不依赖宿主机 `zstd` 二进制，可在无 shell 的 distroless 容器内直接恢复。

## 2. 四道本地存储成本防线

1. **内容哈希去重（Skip-if-Unchanged）**：逻辑 SHA-256 与当前目录最新有效归档完全一致时（周末、节假日或无变更日）跳过落盘，仅更新 `latest-receipt.json` 的 `checked_at`（0 字节增量）。加 `--force` 可强制写入。
2. **GFS 精简轮转**：每个档位仅保留最近 **7 份日备 + 4 份周备（最多 11 份）**。
3. **目录硬空间上限**：默认上限 **500 MiB**（`DITTO_BACKUP_MAX_DIR_BYTES` 或 `--max-dir-bytes`），超限时自动淘汰最旧归档，且始终至少保留最新 **2 份**有效归档。
4. **剩余空间前置熔断**：写入前检查目标卷剩余空间；低于 **2 GiB**（`DITTO_BACKUP_MIN_FREE_BYTES` 或 `--min-free-bytes`）或低于 `2 × 预估包体` 时 **fail-closed 拒绝写入并触发失败告警通知**，严禁写满系统盘。

## 3. 在线热备命令

### 3.1 每日核心热备（`core` 档位）

```bash
# 默认仅热备 trading.sqlite（支持在活跃读连接下在线执行）
uv run --no-sync ditto ops backup-workstation --profile core

# 按需同时热备 trading.sqlite + ditto.sqlite
DITTO_BACKUP_ENABLED_DBS=trading,ditto \
  uv run --no-sync ditto ops backup-workstation --profile core

# 或通过 CLI 显式指定状态根与库列表
uv run --no-sync ditto ops backup-workstation \
  --state-root /ABSOLUTE/PATH/ditto-state \
  --profile core \
  --dbs trading,ditto
```

### 3.2 按需全量导出至外置盘（`full` 档位）

```bash
# 导出全部 3 库 + state/attachments/ 至外置盘或网络盘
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
uv run --no-sync ditto ops verify-sqlite --database /ABSOLUTE/PATH/trading.sqlite
uv run --no-sync ditto ops backup-sqlite \
  --source /ABSOLUTE/PATH/trading.sqlite \
  --destination /ABSOLUTE/PATH/trading-snapshot.sqlite
```

### 3.4 旧版 `metadata.sqlite` 归档瘦身

ADR 0021 之前升级而来的工作站，`metadata.sqlite` 里仍留着已迁到 Parquet 湖的 v1 行情/财务表（`valuation_metrics`、`margin_trading`、`etf_reference_observation`、`fund_report_evidence` 等 16 张，白名单见 `RETIRED_V1_TABLES`）。它们已没有任何读写方，只占磁盘体积（本机实测约 8.9 GiB）；把 `metadata` 加进每日热备时，还会把热备预估顶过熔断线。

```bash
# 1. 只读盘点（服务运行中也可执行）：列出命中的退役表、行数与可释放空间
uv run --no-sync ditto ops compact-legacy-metadata \
  --state-root "${DITTO_STATE_ROOT}" --dry-run

# 2. 停止单进程服务后执行：先把整库归档到
#    <state-root>/backups/legacy-metadata/ 并校验 SHA-256，
#    再在独占锁内按白名单删表、VACUUM 并跑 PRAGMA integrity_check
uv run --no-sync ditto ops compact-legacy-metadata \
  --state-root "${DITTO_STATE_ROOT}" --yes
```

- 不带 `--dry-run` 也不带 `--yes` 时只打印盘点并以退出码 2 结束，不改动任何文件。
- 空闲磁盘须同时容纳整库归档和随后的 `VACUUM`（约「整库体积 + 瘦身后余量」，正式库约 12 GB），不足时命令拒绝执行。归档包与 `.sha256` 校验文件在确认无误前不要删除；需要取回被剥离的表时用 `restore-sqlite --backup <归档> --destination <新路径>` 恢复到独立路径。
- `VACUUM` 中途失败时退役表已删除、归档保留；重跑同一条命令会续做 `VACUUM`，不需要重新归档。
- 白名单之外的表（策略、回测运行、风险快照、血缘、`instrument` 主表等）一律不动；若有保留表的外键指向退役表，命令拒绝执行并列出冲突。

## 4. 安全恢复流程（Fail-Closed 写锁门禁）

`restore-workstation` 在修改任何目标文件前依次执行：

1. 核验 `.tar.gz.sha256` 校验文件与归档完整性（拒绝软链接、绝对路径与 `..` 路径穿越）；
2. 解包至临时目录，逐库复验文件 SHA-256、`PRAGMA integrity_check == ok`、单库逻辑 SHA-256 与整包 `combined_logical_sha256`；
3. 探测目标状态根下所有待覆盖 SQLite 库是否存在活跃写入锁（`BEGIN IMMEDIATE` 非阻塞探测）及数据湖写锁（`.writer.lock`）；**只要存在活跃写入锁，立即以 `WORKSTATION_RESTORE_ACTIVE_LOCK` fail-closed 拒写，严禁暴力删 `-wal/-shm` 覆写活库**；
4. 原子替换并在落盘后再次校验 `PRAGMA integrity_check` 与逻辑 SHA-256。

### 4.1 恢复演练（推荐先恢复至独立临时根）

```bash
# 1. 确认目标目录无运行中的写入进程
# 2. 恢复到全新演练状态根
uv run --no-sync ditto ops restore-workstation \
  --archive /ABSOLUTE/PATH/ditto-core-YYYYMMDDTHHMMSSffffffZ.tar.gz \
  --state-root /ABSOLUTE/PATH/restore-drill-state

# 3. 验证单进程服务以演练状态根启动并就绪
DITTO_STATE_ROOT=/ABSOLUTE/PATH/restore-drill-state \
  uv run --no-sync ditto ops verify-sqlite \
  --database /ABSOLUTE/PATH/restore-drill-state/trading/trading.sqlite
```

### 4.2 原地恢复（先停服务）

```bash
# 1. 停止单进程 API/调度服务（或 docker compose down）
# 2. 执行安全恢复（若忘记停写，命令会自动检测写锁并拒绝覆写）
uv run --no-sync ditto ops restore-workstation \
  --archive /ABSOLUTE/PATH/ditto-full-YYYYMMDDTHHMMSSffffffZ.tar.gz \
  --state-root "${DITTO_STATE_ROOT}"

# 3. 重启服务并检查 /readyz 与 /system 页面回执
curl --fail http://127.0.0.1:8100/readyz
```

## 5. 失败处置

- **`WORKSTATION_BACKUP_LOW_DISK_SPACE`**：目标卷剩余空间不足 2 GiB 或小于 2 倍预估包体。先释放磁盘空间或改用 `--dest` 指向外置盘后重试。
- **`WORKSTATION_RESTORE_ACTIVE_LOCK`**：仍有服务或 CLI 持有目标 SQLite 写锁。彻底停止 Ditto 服务进程确认无写锁后重新执行 `restore-workstation`。
- **`WORKSTATION_RESTORE_FAILED`（checksum / integrity mismatch）**：归档或 `.sha256` 已损坏，改选上一份有效归档恢复，保留损坏样本用于排查。
- **`LEGACY_METADATA_ACTIVE_LOCK`**：Ditto 服务仍在运行，或有其他进程持有 `metadata.sqlite`。停止服务与占用进程后重跑；此时尚未改动数据库，也不会留下归档。
- **`LEGACY_METADATA_COMPACTION_FAILED`**：磁盘不足以先归档、归档校验不符、归档期间数据库被写入或存在保留表外键冲突，按 `detail` 处理后重跑。若提示退役表已删除但压缩失败，归档包保留在原处可供恢复。
