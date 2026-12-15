# local-188 · 收尾 1（P0）：账本恢复防覆盖回滚、单一备份真相源、macOS `spawn` 密钥透传与运行时补洞

- 本地 ID：`local-188`
- 状态：已完成待合入（分支 `codex/local-188-runtime-backup-ledger-closure` 全部 T1.1–T1.4、三轴审查复审与接缝 1 验证通过，待 PR CI 全绿合入 `main`）
- 标签：`ready-for-review`
- 负责人：antigravity
- 父票：[local-187](local-187.md)
- 关联：[ADR 0023](../../../adr/0023-delivery-reliability-closure-and-merge-freeze-retirement.md) · [local-184](local-184.md) · [local-189](local-189.md)（下游）
- Blocked by：无
- 创建：2026-12-15 · 更新：2026-12-15
- GitHub 同步：未同步；URL：无

## 目标与范围

优先消除全仓最危险的实盘数据损坏风险与单机运行时活雷：确保工作站恢复在任何失败窗口下绝不覆盖原有 `trading.sqlite` 账本、备份/恢复不受容器 256 MiB `/tmp` 限制、全站所有备份与健康检查接口收口到单一 `WorkstationBackupService`、macOS `spawn` 子进程可靠继承预加载密钥，并彻底堵死旧版 `metadata.sqlite` 升级、URI 路径截断、JSON 日志丢记录、入口崩溃与休眠唤醒漏跑等运行时缺陷。

## 细化任务清单

### T1.1 · 修复账本恢复失败覆盖原库（P0-2 最高危数据漏洞）与锁/暂存加固
- [x] **修复数据库替换回滚漏登记**：在 `packages/platform/src/ditto_platform/foundation/storage/workstation_backup.py` `_replace_all_sqlite_atomically`（`L1105-L1120`）中，**在调用 `_atomic_replace_sqlite(...)` 之前**即登记当前数据库回滚条目（或由 `_atomic_replace_sqlite` 在首次触碰目标文件前就保证回滚）；确保一旦替换后 `PRAGMA integrity_check` 或逻辑 SHA-256 校验失败，当前数据库与前序已替换数据库 100% 全部回滚回原快照。
- [x] **补齐附件/产物失败连带回滚**：在 `restore()`（`L599-L624`）中，当 `_restore_extra_tree`（`state/attachments/` 或 `strategy-artifacts/`）发生异常（含 `BaseException`/`KeyboardInterrupt`）时，同步回滚已替换的全部 SQLite 数据库与附加目录，杜绝半截恢复状态。
- [x] **暂存目录迁至目标卷内（彻底修复 Docker 256 MiB `/tmp` 雷）**：将 `backup()`（`L462`）与 `restore()`（`L581`）的临时暂存目录从系统 `tempfile.TemporaryDirectory()`（容器内 `/tmp` tmpfs）迁至目标目录/状态根下的隐藏同卷暂存目录（如 `<target_dir>/.staging-*` 或 `<state_root>/backups/.restore-staging-*`），使暂存空间自动受 `2 GiB` 剩余空间熔断保护且保证同卷原子替换（复检扣除同卷暂存已占空间不双计），同时在 `finally` 中可靠清理。
- [x] **闭合恢复活跃锁盲区与句柄泄露**：
  - 修复 `workstation_backup.py:1064` TOCTOU：始终确保创建并持有 `lake/.writer.lock` 排他非阻塞锁，不再仅在文件已存在时加锁；
  - 补充服务端运行锁（`state/.server.lock` `LOCK_SH`，在 FastAPI `lifespan` 启动初始化前持有、容器关闭后释放）与备份/恢复互斥锁（`backups/workstation_backup.lock`），解决无常驻连接池的 `ditto.sqlite` 在 `ditto-api` 空闲运行时被绕过覆盖以及并发备份与恢复互撞的盲区；
  - 在 `_atomic_replace_sqlite` 替换前关闭对应旧连接句柄避免操作已 unlink inode；将 `workstation_backup.py:1154,1432`、`sqlite_backup.py:33,78-79` 与 `fresh_runtime.py:55` 的 `with sqlite3.connect(...)` 改为 `contextlib.closing(...)` 确保立即关闭句柄；`verify_archive()` 与 `restore()` 统一收敛损坏 SQLite / 缺失 manifest 字段异常为 `False` / `WorkstationBackupError`。

### T1.2 · 彻底消除备份脑裂（单一 `WorkstationBackupService` 真相源）
- [x] **补传自定义交易库路径**：在 `packages/application/src/ditto_application/providers_lake_v2.py:171-177` 构造 `WorkstationBackupService` 时，显式传入 `"trading"` 路径（尊重 `DITTO_TRADING_SQLITE_PATH` 解析结果，与 `TradingStorageProvider`、`ops.py` 保持单一真相源）。
- [x] **统一全部 4 处备份与健康消费面**：
  - 将 `DataLakeDoctorV2`（`doctor_v2.py:101-125`）切换为读取 `WorkstationBackupService` 归档目录与 `latest-receipt.json`，消除 `/system/actions/doctor` 永久误报 `"No SQLite hot backups recorded yet"`；
  - 将 `SystemV2OperatorActions` / `POST /api/v1/system/actions/backup-sqlite`（`/system` UI 备份按钮）切换为调用 `WorkstationBackupService.backup(profile="core")`（遵守默认核心 `trading.sqlite`、4 道存储防线并刷新 `latest-receipt.json`）；
  - 将 `v2_cli_facade.py:102-127`（`ditto data wave --wave wave3` 与 `ditto data backup`）统一收口至 `WorkstationBackupService`（配置解析保持在 `apps` 层，显式配置但缺失 `DITTO_TRADING_SQLITE_PATH` 时 fail-closed）；
  - 退役不再被主路径使用的旧 `packages/data/src/ditto_data/state/backup.py` 重复逻辑并同步收口 `tach.toml`。

### T1.3 · 修复 macOS `spawn` 密钥预加载丢失、入口单 worker 与 JSON 日志缺陷
- [x] **修复 macOS `spawn` 子进程丢密钥**：改造 `apps/backend/src/ditto_apps/registry/infra/config.py:192-199` 的 `preload_runtime_secrets()`，在读取到 Keychain 密钥后同步写入受控 `os.environ[env_var]` 并通过 `DITTO_KEYRING_PRELOADED` 标记已探测空键，确保 macOS 上 Granian `MPServer` worker 与 `BoundedSubprocessExecutor`（均使用 `spawn`）无需再触达无头 Keychain 且保留 `env > keyring > file` 优先级。
- [x] **修复 `main.py` 崩溃与 `server.py` 单 worker 强制校验**：
  - 修复 `apps/backend/src/ditto_apps/main.py:329` 为 `address="127.0.0.1", port=8000, workers=1`（并同步修正 `test_loopback_binding_unit.py:25` 断言）；
  - 在 `apps/backend/src/ditto_apps/server.py` 增加与 `ditto serve` 一致的 `--workers 1` 强制校验（传入 `--workers > 1` 时 fail-closed 报错退出）；在 `tooling/dev/supervisor.py:42` 显式传入 `--workers 1`。
- [x] **修复 JSONL 日志非原生类型崩溃**：在 `packages/platform/src/ditto_platform/foundation/observability/logging.py:90-93` 为 `orjson.dumps(log_entry, default=str)` 补齐兜底转换，避免 `Path`/`Decimal` 等 `extra` 字段触发 `TypeError` 丢弃生产日志。
- [x] **修复只读 SQLite URI 路径截断**：将 `packages/data/src/ditto_data/state/control_store.py:354`、`apps/backend/src/ditto_apps/registry/fresh_runtime.py:55`（以及保留的任何只读连接处）从 `f"file:{path.as_posix()}?mode=ro"` 统一改为 `f"{path.as_uri()}?mode=ro"`，杜绝含 `#`/`?` 路径时静默创建空文件。

### T1.4 · 修复旧版 `metadata.sqlite` 升级陷阱、连接池与调度/回测边界
- [x] **修复存量 `metadata.sqlite`（`user_version == 0`）升级双陷阱**：
  - 在 `metadata.sqlite` 的 `v1` 迁移（`RuntimeProvider` 与 `MetadataDbInitProvider` 共享 `metadata_sqlite_migrations()`）中纳入 `strategy_run` 与 `strategy_run_checkpoint` 的幂等缺列补全及索引；
  - 在 `sqlite_migrator.py` 新增显式 `disable_foreign_keys` 开关（配合提交前 `PRAGMA foreign_key_check` 与 `finally` 恢复 `ON`），并在 `fresh_runtime.py` 补齐 `state/ditto.sqlite` 初始化；
  - 修复 `SQLitePool.get_connection()` 锁不一致（`_count_lock`）、`SQLiteRiskPersistence.append_daily_report`/`append_event` 并发重放 `IntegrityError` 守卫，以及移除 `trading.sqlite` 初始化后重复执行的 `executescript()` DDL。
- [x] **加固休眠唤醒补跑与回测提交/停机边界**：
  - 在 `apps/backend/src/ditto_apps/jobs/scheduler.py` 与 `wave_catchup.py` 中，为唤醒后短暂断网失败增加有界退避重试（默认最多 2 次自动退避重试，120s/300s，耗尽后标记失败并推告警），并扩展 `plan_catchup` 支持 14 天窗口内精确回看“最近一个已收盘交易日”未完成的收盘波次（不被当日新水位掩盖）；
  - 为 `apps/backend/src/ditto_apps/api/routes/backtest_run_routes.py` 的 `retry_run` 与 `resume_run` 补齐与 `trigger_backtest` 一致的提交失败回写保护；
  - 以 `ContextVar`（`override_state_root()`）替代 `scheduler.py` 进程内模式修改全局 `os.environ` 的线程安全隐患；改进 `main.py` 与 `BoundedSubprocessExecutor.shutdown(timeout=5.0)` 优雅停机，按有界超时等待在途子进程收尾并在异常下仍保证容器关闭与锁释放。

## 授权边界与验证接缝

- **授权说明**：本批全部为运行时缺陷修复与既有热备/迁移/调度能力加固，不新增生产依赖、不触碰线上真实账本或 GitHub 远端配置。
- **对应验收接缝（接缝 1）**：
  - **故障注入回滚测试**：复现原实验（备份 `100` → 写入 `777` → 注入替换后校验失败与附件恢复失败），硬断言失败后原账本仍为 `777` 零覆盖；
  - **同卷暂存 & 备份单源测试**：验证暂存不落系统 `/tmp`、Wave 3/`doctor`/`/system` 按钮/`ditto data wave` 共享 `WorkstationBackupService` 并遵守 `DITTO_TRADING_SQLITE_PATH`；
  - **真实 `spawn` 子进程密钥测试**：在独立 `spawn` 子进程内读取预加载凭据且 mock 断言子进程内 `keyring.get_password` 0 次调用；
  - **旧库升级 & 边界测试**：合成旧版 `metadata.sqlite`（`user_version = 0` 且缺 `strategy_run`/`strategy_run_checkpoint` 新列）验证平滑升 `v1` 后全部列齐全；含 `#` 路径只读探针不建空文件；`Path` 入 JSONL 成功落盘；`main.py` 参数构造与 `server.py --workers 2` 拒绝；休眠唤醒短暂断网自动退避重试成功与隔夜补跑前一日收盘波次；
  - 全量 `task check`、`task check-contract` 与 `test_local_184_single_process_runtime_seam2.py`（顺手修 `L679` 传目录而非文件路径的笔误）全绿。
- **退出标准**：全部任务与接缝 1 通过、PR CI 全绿合入 `main` 后解锁 [local-189](local-189.md)。

## 交付与验证记录（2026-12-15）

- 分支：`codex/local-188-runtime-backup-ledger-closure`（基线 `e0cb40bf7`，实现提交 `dbc85f8fe` + 三轴审查修复 `b8b8839af`）。
- 三轴审查：Standards / Spec / Correctness 首审共检出 13 项有效发现（含 5 项阻断正确性缺陷：`override_state_root()` 穿透、前日收盘水位掩盖、启动前服务端锁顺序、`verify_archive()` 异常收敛、`spawn` 可选空密钥标记），全部在 `b8b8839af` 闭合且补齐回归测试；复审结论 **PASS（0 blocking）**。
- 本地验证（`b8b8839af`）：`task verify-push -- --base main` 全绿（`task check` + `task pit`：Python fast `10598 passed, 17 skipped`、PIT `367 + 19 passed`、OpenAPI contract conformance `384 passed`、Web `179 files / 1466 tests passed`、Harness/Tooling `24 + 77 + 2 passed`、`tach` / `ruff` / `ty` 全绿）。
