# local-184 · Batch 3：单进程运行时闭环（去 Prefect 换 APScheduler 3.11 · `--workers 1` · SQLite 迁移 · 分级核心热备 · `/system` 闭环）

- 本地 ID：`local-184`
- 状态：已完成（已合入 `main`：PR #51 / `dac51705a`，分级备份规格修订见 PR #48 / `6729d0a8d`）
- 标签：`done`
- 负责人：codex / antigravity
- 父票：[local-181](local-181.md)
- 关联：[ADR 0022](../../../adr/0022-engineering-sealoff-single-package-pnpm-and-embedded-scheduler.md) · [local-183](local-183.md) · [local-185](local-185.md)（下游已解锁）
- Blocked by：[local-183](local-183.md)（已完成）
- 创建：2026-12-14 · 更新：2026-12-15
- GitHub 同步：未同步；URL：无

## 目标与范围

彻底摘除全栈最大依赖负资产 Prefect 3.x（释放 ~20% `uv.lock` 依赖并解锁 FastAPI/`orjson`），落地面向个人 macOS/Linux 单机工作站的高可靠单进程运行时闭环：嵌入式 APScheduler 3.11 调度器（支持 A 股交易日历与休眠唤醒按水位自动补跑）、`--workers 1` 消除多进程并发碰撞、`PRAGMA user_version` 顺序 SQLite 迁移器、兼顾本机有限磁盘成本的分级在线热备/恢复能力（默认仅自动热备核心 `trading.sqlite`，可选开启 `ditto.sqlite` 及按需全量导出），以及 `/system` UI + 即时失败通知的原生可观测性闭环。

## 细化任务清单

### T3.1 · 卸载 Prefect 3.x 与 `lupa`，收口回测执行与恢复
- [x] **卸载依赖并解绑上游约束**：从根 `pyproject.toml` 移除 `prefect` 与 `lupa`，放开被迫锁死的 `fastapi>=0.139,<0.140` 窄窗口并评估是否可直接升级或解绑含 3 条临时 OSV 豁免的 `orjson`（上游 `orjson` 3.13.0 仍未修复该 3 项公告，按 30 天有界豁免追踪至 `2027-01-10`，死依赖豁免清零）；刷新 `uv.lock`（实测 **245 包**，满足 **≤ 260 包**）。
- [x] **清除全部 Prefect 遗留物**：删除 4 个 0 生产调用的旧文件（`jobs/flows/materialization.py`、`jobs/flows/research.py`、`jobs/tasks/dq_batch.py`、`jobs/tasks/monitoring.py` 及对应孤立单测）、脆弱的 `prefect_mock.py`、`jobs/container_runner.py`、`jobs/context.py`，以及 `scripts/start-prefect-server.sh` / `scripts/start-prefect-worker.sh`（同步消除三处冲突的 work pool 名与不安全 `. "$repo/.env"` 载入）。
- [x] **迁移工作台回测执行与启动恢复**：将 `backtest_run_routes.py` 与 `main.py` 依赖的 `execute_workbench_backtest` / `recover_workbench_backtests` 收口为干净的本地执行服务（基于 `metadata.sqlite` 持久状态 + 有界子进程池隔离执行 + 启动期原子恢复中断运行），彻底移除 `prefect.context`/`SyncPrefectClient` 依赖。

### T3.2 · 落地嵌入式 APScheduler 3.11（交易日历 + 休眠唤醒水位补跑 + 子进程隔离）
- [x] **引入并嵌入 `AsyncIOScheduler`**：引入 `APScheduler>=3.11,<4`（纯内存 JobStore，零额外数据库与零 SQLAlchemy/Alembic 依赖），挂载至 FastAPI `lifespan` 随单进程启停。
- [x] **实现 4 波次交易日历感知与休眠补跑协调器**：
  - 按 `Asia/Shanghai` 与 `trading_calendar` 自动跳过周末与 A 股节假日；
  - 定时触发 4 个每日业务波次（`08:45` / `17:30` / `20:15` / `22:15`）；
  - 在**进程启动时**以及**周期性唤醒巡检（如每 60s 检测系统时钟跃迁或未达水位）**时，比对当前时间与 `dataset_watermarks` / `ingestion_runs`，自动按波次顺序幂等补跑当日已过窗口但尚未成功完成的波次（彻底解决 Mac 合盖休眠漏跑问题且绝不重复触发）。
- [x] **计算与写入安全隔离**：
  - 波次摄取与 Track 2 回测在有界子进程池内执行，绝不阻塞主进程 API 响应与 `/readyz`；
  - 将 `packages/data/src/ditto_data/lake/writer.py` 无超时的裸 `fcntl.flock` 替换为带超时的 `FileLockManager`（并为 `FileLockManager` 补齐锁名称路径穿越校验与清掉残留 `pixi` 报错文案）。
- [x] **全链路收敛至 `--workers 1`**：将 `Taskfile.yml` `server`、`deploy/docker/Dockerfile` 与 `docker-compose.yml` 统一收敛为 `--workers 1`，从根源消除多进程定时重复触发、启动期并发初始化 SQLite 与日志轮转竞争。

### T3.3 · 轻量 `PRAGMA user_version` 顺序 SQLite 迁移器
- [x] **实现零外部依赖顺序迁移器**：在基础存储层实现轻量迁移运行器，按递增版本号（`PRAGMA user_version`）在事务内顺序执行编号 SQL 迁移脚本，支持幂等重入、启动前自动校验与失败原子回滚（fail-closed，阻止残缺表结构启动）。
- [x] **纳管全部 3 套活跃 SQLite 库**：将 `ditto.sqlite`（数据湖控制面）、`metadata.sqlite`（策略/回测/风控）与 `trading.sqlite`（`Manual` + `Paper` 事件溯源账本）的基线 Schema 登记为 `v1` 初始迁移，并补齐后续演进测试（替代“遇 DDL 漂移即拒启手工重建”或“无版本追踪”现状）。

### T3.4 · 分级存储预算感知热备/恢复 CLI（默认仅开核心 `trading.sqlite`）与盘后自动备份
- [x] **交付单一权威分级备份与恢复命令**：实现 `ditto ops backup-workstation` 与 `ditto ops restore-workstation`：
  - **两档 Profile 与显式库开关**：
    - `--profile core`（Wave 4 每日自动热备默认档）：**默认仅开启核心不可重拉的 `trading.sqlite`（`Manual` + `Paper` 事件账本）**；支持通过显式配置（如 `DITTO_BACKUP_ENABLED_DBS=trading` 或 `trading,ditto`）按需启用 `ditto.sqlite`（及瘦身后可选的 `metadata.sqlite`），默认关闭大体积 `metadata.sqlite` 与产物日备以保护本机有限存储；
    - `--profile full`（默认关闭，仅手动按需触发）：支持全量在线备份全部 3 库（`trading.sqlite`、`ditto.sqlite`、`metadata.sqlite`）+ `state/attachments/` + 可选 `--include-artifacts`（`strategy-artifacts/`），并支持 `--dest <外部路径>` 输出至外置盘/网络盘；
  - **在线一致性与跨平台格式**：对选定 SQLite 库使用 SQLite Online Backup API 逐库快照、执行 `PRAGMA integrity_check` 与逻辑内容 SHA-256 摘要，统一使用标准库 **`gzip`** 压缩（消除宿主机 `.zst` 在无 shell 容器内无法恢复的断层），写入清单与校验和；
  - **四道本地存储成本防线**：
    1. **内容哈希去重（Skip-if-Unchanged）**：逻辑 SHA-256 与最新一份有效归档完全一致时（周末/节假日/无变更日）跳过落盘，仅更新巡检时间戳（0 增量）；
    2. **GFS 精简轮转**：保留最近 **7 份日备 + 4 份周备（最多 11 份）**，替代 30 份无差别全留；
    3. **备份目录硬空间上限**：默认上限 **`500 MiB`**（可配置），超限时自动淘汰最旧副本且至少保留最新 2 份有效归档；
    4. **磁盘剩余空间前置熔断**：写入前检测目标卷剩余空间，低于 **`2 GiB`** 或 `< 预估包体 × 2` 时 **fail-closed 拒绝写入并触发告警通知**，严禁写满系统盘；
  - **安全恢复门禁**：`restore-workstation` 恢复前强制核验归档完整性/校验和，并通过锁探测确认目标状态根**无活跃写入锁**（存在活跃写入连接时 fail-closed 拒绝覆写，严禁暴力删 `-wal/-shm` 覆写活库）。
- [x] **接入 Wave 4 每日自动核心热备**：在 22:15 盘后末波末尾自动触发 `backup-workstation --profile core` 并记录最近备份时间、命中/跳过状态、体积与校验摘要。
- [x] **同步修复运维 Runbook 与断链保护**：彻底重写过时的 `docs/runbooks/backup-restore.md`、`docs/operations/workstation-backup-recipe.md`、`docs/runbooks/r1-daily-operations.md` 与 `docs/ops-manual.md`（删除全部已删脚本引用），并将 `docs/runbooks/`、`docs/operations/`、`docs/ops-manual.md` 与 `deploy/` 纳入周度 `lychee` 链接扫描范围。

### T3.5 · 原生 `/system` UI、真实就绪探针与失败通知闭环
- [x] **真实健康/就绪探针**：`/readyz` 接入 `SQLitePool.ping()`（3 库连通性）与 APScheduler 存活心跳；`/healthz` 与 `/api/v1/status` 移除硬编码 `"prefect": True` / `"observability": True`，如实反映 `scheduler` 与 `backup` 运行状态（如涉及 OpenAPI 契约变化则同步走全链路契约生成物更新）。
- [x] **工作台 `/system` 状态面板与即时告警**：在 `/system` 健康视图展示调度器心跳、4 波次上次运行/下次计划时间、一键手动触发波次与最近自动备份回执；当波次摄取失败、出现 L1/L2 严重 DQ 异常或每日热备失败时，通过既有平台通知通道（Telegram / Webhook）主动推送精简故障摘要。

## 授权边界与验证接缝

- **已授权高敏项**：卸载 `prefect`/`lupa`、引入 `APScheduler>=3.11,<4`、实施 `PRAGMA user_version` 迁移器、调整 OpenAPI 契约（如扩展 `/system/data-health` 与 `/api/v1/status` 状态字段）与单进程配置（均已于 ADR 0022 拍板）。
- **对应验收接缝**：
  - **接缝 2（核心主接缝）**：在隔离临时 `state_root` 启动真实单进程服务与 `ditto ops` CLI（不 mock SQLite 与文件锁）：
    1. 时钟注入验证“交易日休眠错过 17:30/20:15 后唤醒自动按序幂等补跑”“节假日跳过”“重任务在子进程执行不阻塞 `/readyz`”“失败触发通知回执”；
    2. 验证旧版 `user_version` 数据库自动按序升级与异常回滚；
    3. 验证在活跃读连接下执行 `backup-workstation --profile core` 默认仅热备 `trading.sqlite`（以及显式开启 `ditto.sqlite` 和 `--profile full --dest` 全量导出的正确行为）、重复无变更时哈希去重跳过落盘、GFS（7 日 + 4 周）与 `500 MiB` 目录上限淘汰、剩余空间 `< 2 GiB` 模拟时 fail-closed 拒写并告警；清空后 `restore-workstation` 恢复并启动服务读回一致，且存在活跃写锁时恢复 fail-closed 拒写。
  - **接缝 1**：`task check`、`task check-contract` 全绿，验证 `uv.lock` ≤ 260 包且零 `prefect`/`lupa` 残留。
- **退出标准**：全部任务与接缝 2 实测通过、PR `CI gate` 全绿并合入 `main` 后解锁 [local-185](local-185.md)。

## 封板复核记录（2026-12-15）

- 合入记录：`dac51705a`（PR #51），规格细化：`6729d0a8d`（PR #48）。
- 2026-12-15 封板实测：`uv.lock` 共 **245 包**（≤ 260），零 `prefect`/`lupa` 残留；`apps/backend/tests/integration/{test_local_184_single_process_runtime_seam2,test_ditto_serve_integration,test_main_lifespan_integration}.py` 与 `api/test_system_v2_and_watchlist_api.py` 共 **9/9 通过（24.10s）**，实证单进程 `--workers 1`、APScheduler 3.11 休眠唤醒补跑、顺序 SQLite 迁移与核心 `trading.sqlite` 热备防线/带锁恢复演练全绿。
- 活跃文档同步清理：Batch 5 顺带清除 `docs/engineering/testing.md` 与 `docs/engineering/repository-map.md` 中残留的 Prefect 测试/脚本旧引用。
