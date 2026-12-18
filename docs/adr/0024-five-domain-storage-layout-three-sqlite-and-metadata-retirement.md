# 0024 - 五域存储布局、三纯净 SQLite 边界与 `metadata.sqlite` 彻底退役

**状态**：Accepted

**日期**：2026-12-18

**修订**：部分取代 [ADR 0021](0021-lean-two-tier-data-lake-and-quant-platform-simplification.md)（Tier 2 单一控制库边界）、[ADR 0022](0022-engineering-sealoff-single-package-pnpm-and-embedded-scheduler.md)（三库命名、默认仅备 `trading` 与 `state/` 目录布局）

## 背景

2026-12-18 在完成 Stage S1（PR #69）、`local-205` 账本错配调查、`local-207` 取数核对与 2026 年历史回补演练后，原有三库 + `data/state/` 目录结构暴露出四类结构性失配：

1. **命名与边界错配（`data/state/ditto.sqlite`）**：
   - `ditto.sqlite` 混放了三类生命周期与 RPO 完全相反的数据：**RPO=0 主数据**（`instrument_master`、`instrument_alias`、`trading_calendar`）、**可重建数据湖编目/水位**（`lake_generations`、`dataset_watermarks`、`ingestion_runs`、`dq_anomalies`、`historical_drift_log`、`alert_dispatch_log`）、以及 **RPO=0 用户自建资产**（`custom_factors`、`external_alpha_signals`、`signal_vetoes`、`strategy_trial_counter`）。
   - 如果把 `ditto.sqlite` 纳入每日热备，恢复时可能把 `dataset_watermarks` / `lake_generations` 回滚到旧状态并与磁盘 Parquet 湖失步；如果不纳入热备，磁盘损毁重建主表后 `instrument_id` 重新按序分配会导致账本持仓静默错配（`local-205`），且 4 张用户研究表一并丢失。
2. **目录套娃与生命周期大杂烩（`data/state/`）**：
   - 根路径本身已是 `DITTO_STATE_ROOT`（XDG 下为 `~/.local/state/ditto/`），子目录再叫 `state/` 形成 `state/state/` 套娃；且把 RPO=0 附件（`attachments/`）、RPO=0 主表、可重建编目断点（`bootstrap_v2_checkpoint.json`）和纯临时进程锁/调度防抖（`.server.lock`、`wave_*.lock`、`scheduler_state.json`、`fallback_source_state.json`）混在一起。
3. **`trading.sqlite` 命名窄于实际职责**：
   - `trading.sqlite` 实际已承接三账户账本、Paper 会话、策略/组合、自选/日历、研究草稿/笔记/盲测和告警偏好，远超“交易账本”本身；按用户拍板收口为 `data/workstation/workstation.sqlite`，保留独立子目录并收编 `attachments/`。
4. **遗留 `data/metadata/metadata.sqlite` 长期背负 820 MB v1 僵尸表**：
   - 实盘核查确认 `metadata.sqlite` 经 `compact-legacy-metadata` 瘦身后仍占 820 MB、74 张表，其中 ~99% 体积（~110 万行）是零消费的 v1 遗留表（`ingestion_log`、`ingestion_partition_*`、`provider_snapshots*`、v1 `instrument*`/`trading_calendar` 拷贝等）；仍活跃的 v2 表仅约 ~200 行（`eod_signals_v3`、`screener_saved_runs`、`strategy_spec/run/artifact`、`next_day_plan`、`research_judgment`、`account_period_review`、`risk_*`、`derived_*`、`factor_evaluation_run` 与 4 个 `universe` 池）。

## 决策

按业界“**同备份策略、同销毁半径同域存放，不同 RPO 物理隔离**”原则，确立 **1 个 Parquet 数据湖 + 3 个纯净轻量 SQLite + 五域根目录布局**，并**彻底退役 `data/metadata/metadata.sqlite` 与 `data/state/`**：

### 1. 五域目录布局（位于 `DITTO_STATE_ROOT` 下）

```text
<state_root>/
├── workstation/                  # 【RPO=0 · 进每日 core 热备】个人资产、账本与活跃运行态
│   ├── workstation.sqlite        #   三账户账本、Paper、策略/组合、EOD 信号、回测运行、自选、笔记、
│   │                             #   复盘、判断、风控快照、自定义因子、外部信号、否决、试次、告警偏好
│   └── attachments/              #   手工账户交割单/截图轻量附件（原 state/attachments/）
├── reference/                    # 【RPO=0 · 进每日 core 热备】金融主数据与交易日历
│   └── reference.sqlite          #   instrument_master、instrument_alias、trading_calendar
├── catalog/                      # 【可重建 · 不进 core 热备】数据湖编目、水位、DQ 与回填断点
│   ├── lake_catalog.sqlite       #   lake_generations、dataset_watermarks、ingestion_runs、
│   │                             #   dq_anomalies、historical_drift_log、alert_dispatch_log
│   └── bootstrap_v2_checkpoint.json
├── lake/                         # 【可重建 · 不进 core 热备】Tier 1 Parquet 黄金数据湖
│   └── equity/ etf/ index/ reference/ smart/ macro/
├── runtime/                      # 【纯临时运行态 · 绝不备份】停服可安全清空
│   ├── .server.lock
│   ├── wave_*.lock
│   ├── scheduler_state.json
│   └── fallback_source_state.json
├── backups/                      # 工作站分级热备归档与 latest-receipt.json
├── logs/                         # 运行日志
└── strategy-artifacts/           # 回测大体积产物（full 档位按需 --include-artifacts）
```

> **为何 `catalog/` 与 `lake/` 保持独立顶层目录**：Ditto CLI 显式支持 `--data-root`（Parquet 数据湖可挂载大容量外置盘）与 `--state-root`（SQLite WAL 必须留在本地 POSIX SSD，避免外置/网络盘锁异常）。分域独立同时保证清湖时只需清 `lake/` + `catalog/`，绝不误触 `workstation/` 与 `reference/`。

### 2. 三套纯净轻量 SQLite 的严格边界与迁移

| 逻辑名 | 路径 | 备份档位 | 表归属与独立 `PRAGMA user_version` |
|---|---|---|---|
| `workstation` | `workstation/workstation.sqlite` | **`core` 默认必选**（fail-closed） | 合并原 `trading.sqlite` 全部表 + 从 `ditto.sqlite` 迁回的 4 张用户表（`custom_factors`、`external_alpha_signals`、`signal_vetoes`、`strategy_trial_counter`）+ 从 `metadata.sqlite` 迁回的活跃运行/策略/信号/风控/复盘/研究池表；**零 v1 僵尸表** |
| `reference` | `reference/reference.sqlite` | **`core` 默认必选**（fail-closed） | 仅 `instrument_master`、`instrument_alias`、`trading_calendar`（~1.5 MB）；与数据湖物理隔离，清湖重补永不破坏账本 `instrument_id` |
| `lake_catalog` | `catalog/lake_catalog.sqlite` | 仅 `full` 或显式 opt-in | 仅 `lake_generations`、`dataset_watermarks`、`ingestion_runs`、`dq_anomalies`、`historical_drift_log`、`alert_dispatch_log`；彻底移除原 `ditto.sqlite` 中闲置的 `alert_preferences` 空壳 |

- **账本事件防漂移双保险**：`AccountEvent` / `account_journal_events` 新增可选字段 `ts_code`（未设置时不写入哈希与 JSON，保持历史事件哈希 100% 字节稳定；新写入的标的事件自动从主档解析并固化不可变 `ts_code`）。
- **彻底退役 `metadata.sqlite`**：删除 `MetadataDbInitProvider`、`ditto ops compact-legacy-metadata` 与 `RETIRED_V1_TABLES`（同步关闭 `local-206` B1/B6/B15/B18）。
- **停服迁移工具 `ditto ops migrate-storage-v2`**：支持 `--dry-run` / `--yes`，强制检查 `.server.lock`（兼容检查旧 `state/.server.lock`）与活跃 SQLite 写锁；通过 SQLite Online Backup API 迁移 `trading.sqlite` → `workstation.sqlite`，迁移 `ditto.sqlite` → `reference.sqlite` + `lake_catalog.sqlite` + 4 张用户表，仅迁移 `metadata.sqlite` 活跃表（跳过 ~110 万行 v1 僵尸表），并迁移附件与运行态文件；旧目录保留作只读回滚点直至验收后手动清理。

### 3. 分级热备与恢复加固（吸收 `local-206` A3/B16/B21）

- `ALL_WORKSTATION_DBS = ("workstation", "reference", "lake_catalog")`，`DEFAULT_CORE_DBS = ("workstation", "reference")`。
- 修复 B16 四处缺口：`core_backup_outlook` 对缺失必选库 fail-closed 报错；`DITTO_BACKUP_ENABLED_DBS` 拼写错误落盘失败回执并触发告警；`WorkstationRestoreReceipt` 显式输出 `untouched_dbs`；`full` 档位不再继承 `core` 环境变量严格性。
- 彻底取代原 `local-206` A3（单备 `trading`）与 B21（手册警告主档依赖）。

## 后果

**积极面**：
- 全系统收口为 **1 数据湖 + 3 纯净轻量 SQLite**，每日 `core` 热备仅备份 `workstation` + `reference`（压缩后 <10 MB、~2 秒），RPO=0 零遗漏且绝不回滚数据湖水位。
- 彻底清除 820 MB 历史 `metadata.sqlite` 与 `data/state/` 套娃目录，磁盘与心智负担大幅下降。
- `reference.sqlite` 与账本 `ts_code` 形成双保险，根除 `local-205` 类身份错配。

**消极面与约束**：
- 已有工作站升级至本版本时，需在停服窗口执行一次 `ditto ops migrate-storage-v2 --state-root <根> --yes` 完成原地迁移。
- 环境变量 `DITTO_TRADING_SQLITE_PATH` 演进为 `DITTO_WORKSTATION_SQLITE_PATH`（仍兼容读取旧变量名以平滑过渡）。

## 考虑的替代方案

### 方案 A：保留 `data/state/` 并仅拆分出 `control.sqlite`
拒绝：仍残留 `state/state/` 套娃、混放不同 RPO 的附件与临时锁，且 `control` 命名未能表达主数据 vs 编目的本质差异。

### 方案 B：将 `lake_catalog.sqlite` 放进 `data/lake/_catalog/`
拒绝：虽可实现 `rm -rf data/lake` 单目录清湖，但破坏 `--data-root`（可挂外置大盘）与 `--state-root`（SQLite WAL 须留本地 SSD）的分离保障。

### 方案 C：继续保留只读 `metadata.sqlite` 慢慢淘汰
拒绝：活跃表仅 ~200 行却要永久维护第 4 套数据库、初始化器、瘦身工具与 B1/B6/B15/B18 技术债，一次性收口收益远大于成本。

## 相关决策

- [ADR 0021 - 极简两层数据湖、双时相 PIT 与个人量化平台全栈瘦身架构](0021-lean-two-tier-data-lake-and-quant-platform-simplification.md)
- [ADR 0022 - A+ 个人量化工程封板：单包原生 tach、单运行时 pnpm 10、嵌入式调度与轻量同构交付](0022-engineering-sealoff-single-package-pnpm-and-embedded-scheduler.md)
- [local-211](../evidence/734-local-handoff/local-tickets/local-211.md)
