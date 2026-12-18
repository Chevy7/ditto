# local-211 · ADR 0024 五域存储布局、三纯净 SQLite、`metadata.sqlite` 彻底退役与前置加固

- 本地 ID：`local-211`
- 状态：`in-progress`
- 标签：`in-progress`
- 负责人：antigravity
- 父票：无（对应 [ADR 0024](../../../adr/0024-five-domain-storage-layout-three-sqlite-and-metadata-retirement.md)）
- 关联：[local-205](local-205.md) · [local-206](local-206.md)（A1/A3/B1/B6/B15–B18/B21/B23/B24）· [local-207](local-207.md)（P1-5 合流）· [local-208](local-208.md) · [local-209](local-209.md) · [local-202](local-202.md)–[local-204](local-204.md)
- Blocked by：无
- 创建：2026-12-18 · 更新：2026-12-18
- GitHub 同步：无

## 背景与整合裁决（2026-12-18）

2026-12-18 完成全仓架构复审、19 端点代理只读探针、ZCode 分支评估（`local-207-etf-share-size` 与 `local-208-dividend-variant-records`）以及 `data/metadata/metadata.sqlite` 活跃消费者核查后，维护者拍板将两条并行线合流为两张有序 PR，再完成停服迁移与 2026 回补验证，随后单线推进 Stage S2 → Stage S3 → Stage S4：

### PR-1（本票，底座与架构总收口）
1. **合流 ZCode 成果**：吸收 `local-207 P1-5`（`etf_share_size` + 缺口按代码批量回落 + 单测）与 `local-208`/`local-209`/`local-210` 全部证据和票面；清理废弃的 V9–V14 原型文本（仅保留 V15 + 12 月计划 + UX 评审，见 B23）；删除旧 worktree 与旧分支。
2. **ADR 0024 五域目录与三纯净 SQLite**：
   - 彻底退役 `data/state/` 套娃目录，确立 `workstation/`（含 `attachments/`）+ `reference/` + `catalog/` + `lake/` + `runtime/` 五域布局。
   - 原 `ditto.sqlite` 拆为 `reference/reference.sqlite`（RPO=0 主数据：`instrument_master`、`instrument_alias`、`trading_calendar`）与 `catalog/lake_catalog.sqlite`（可重建编目：`lake_generations`、`dataset_watermarks`、`ingestion_runs`、`dq_anomalies`、`historical_drift_log`、`alert_dispatch_log`）；移除 `lake_catalog.sqlite` 中闲置的 `alert_preferences` 空壳。
   - 原 `trading/trading.sqlite` 迁为 `workstation/workstation.sqlite`，迁回原 `ditto.sqlite` 里的 4 张用户表（`custom_factors`、`external_alpha_signals`、`signal_vetoes`、`strategy_trial_counter`）及原 `metadata.sqlite` 中仅有的活跃运行表（`eod_signals_v3`、`screener_saved_runs`、`strategy_spec/run/artifact`、`next_day_plan`、`research_judgment`、`account_period_review`、`risk_*`、`derived_*`、`factor_evaluation_*`、`universe*`、`data_catalog_entries`/`data_lineage_*`），**零 v1 僵尸表**。
3. **彻底退役 `metadata.sqlite` 与旧瘦身工具**：移除 `MetadataDbInitProvider`、`ditto ops compact-legacy-metadata`、`RETIRED_V1_TABLES` 与 `sqlite_table_compaction.py`，关闭 `local-206` B1/B6/B15/B18。
4. **停服迁移命令 `ditto ops migrate-storage-v2`**：支持 `--dry-run` / `--yes`，活锁门禁（含旧 `state/.server.lock`）+ SQLite Online Backup API + 行数与 `integrity_check` 校验，安全完成旧三库 → 新三库迁移并保留旧目录供只读回滚。
5. **账本事件固化不可变 `ts_code`**：`AccountEvent` / `account_journal_events` 增加可选 `ts_code` 字段（未设置时保持旧事件哈希 100% 字节稳定；新事件自动解析写入并纳入事件哈希）。
6. **分级热备加固（覆盖 A3/B21，修复 B16 #1–#4）**：`ALL_WORKSTATION_DBS = ("workstation", "reference", "lake_catalog")`，`DEFAULT_CORE_DBS = ("workstation", "reference")`，修齐 `core_backup_outlook` 缺失库 fail-closed、拼错 `DITTO_BACKUP_ENABLED_DBS` 写失败回执并告警、`WorkstationRestoreReceipt.untouched_dbs` 与 `full` 档位解耦环境变量严格性。
7. **跨栈契约与 System UI 更新**：`/readyz`、`/api/v1/system/data-health` 严格探针新三库（`workstation`、`reference`、`lake_catalog`），按 `ditto-contract-pipeline` 刷新 OpenAPI 与 Web 生成物，更新 System 页卡片与单测。
8. **单测网络隔离（关闭 `local-206` B17）**：根 `conftest.py` 注册网络隔离插件，在非 `live`/`system` 单测中剥离代理环境变量并拦截外部真实套接字连接，定位并修复任何隐式连外网的单测。

### PR-2（紧随 PR-1 的数据采集与信号门总收口队列）
- `local-209` D1/D3（每日 `stock_basic` + `etf_basic` upsert 刷新主档、`B22` 播种不吞错、`bse_mapping` → `instrument_alias`）
- `local-208` D1–D8（分红全留 10 列主键 + 规则与裁决表含 3 处上游错数与 21 笔送转重整 + `imp_ann_date` PIT 可见 + **D4 升级为 (a) 日常按 `imp_ann_date` 拉取并支持改期替换** + `D7` 消费统一 + `D6` 周度 `eltdx` 对账）
- 实测 6 项增量修复 + B24：`smart_share_float` Wave 2 日常按 `ann_date` 拉取、`ref_dividend_window_start` 游标解耦、`equity_daily` 改用 `stock_st` 替代全表 `namechange`、`income_vip`/`balancesheet_vip`/`cashflow_vip` 加 `report_type="1"`（并在 `financial_ttm.py` 丢弃非合并行）、`available_from` 历史起点下界 + `smart_industry_flow`/`pledge_stat` 2 路扇出、`etf_daily` Wave 4 3 交易日重读、`macro_cn_macro` 空湖首晚 Wave 1 降级 `optional_skip`（B24）
- 跨波次 Tier 1 / Tier 2 信号门禁（`local-206` A1 升级版 + B20 空结果不记成功：Wave 1 核心行情 + Wave 2 `smart_limit_list` + 活跃策略依赖为 Tier 1 硬阻断，仅 Wave 3 幂等补发，Wave 4 盘前永不静默触发 Paper；Tier 2 非阻断并将 `degraded_datasets` 显式写入 `EodSignalPackageV3` + 告警）

## 退场门（PR-1）

- ADR 0024 与相关票据/手册/Skill 同步落地，零死链。
- `data/state/` 与 `data/metadata/metadata.sqlite` 在新架构运行期彻底消失，全系统严格为三纯净 SQLite + Parquet 数据湖。
- `ditto ops migrate-storage-v2` 与 `WorkstationBackupService`（含 B16 #1–#4）全量单测/集成测试通过。
- `task arch-check`、`task check-contract`、`task pit`、`task backend-static`、`task web-ci`、`task test -- --fast` 与对抗性正确性审查全部通过。
