# local-206 · local-201 评审留档收口：待裁决项与未修工程项

- 本地 ID：`local-206`
- 状态：`needs-triage`
- 标签：`needs-triage`
- 负责人：未认领
- 父票：无（[local-201](local-201.md) S1A/S1B 三轴评审的留档，按「留档必须立票」单列）
- 关联：[local-201](local-201.md) · [local-205](local-205.md)
- Blocked by：A 组各项等维护者裁决；B 组可按项认领
- 创建：2026-12-18 · 更新：2026-12-18
- GitHub 同步：无

## 背景

local-201 的 S1A 走完三轴评审（两轴 + 对抗性正确性），S1B 走完两轴、第三轴进行中。修掉的已提交；下面是没有在本票修的项。A 组是口径或授权问题，需要维护者裁决后才能动；B 组是已定位、未排期的工程项。

## A. 待维护者裁决

### A1. `ref_dividend` 取数失败是否应当挡住当晚的 EOD 信号与 Paper 跟跑

- 现状：日常补拉改为 fail-closed 后，`ref_dividend` 窗口内任一自然日取数抛错，数据集被标记失败；Wave 2 调度器只在「没有任何数据集失败」时触发 EOD 信号，于是当晚的信号生成与 Paper 自动跟跑都不跑。Wave 3、Wave 4 会重试该数据集，但不会重新触发信号。
- 不一致之处：权限类失败被归为 `optional_skip`，信号照常；瞬时网络错误却挡住信号。基线行为是吞错放行（以不完整的分红数据跑信号）。
- 位置：`packages/data/src/ditto_data/services/_lake_v2_fetchers.py` 的 `fetch_ref_dividend_range`（`fail_closed=True`），`packages/application/src/ditto_application/processes/ingestion/wave_scheduler.py` 的 `triggers_eod_signal and not failed`。
- 待裁决：分红数据不完整时信号应当 (a) 照常跑（恢复放行，接受 Track 2 当晚缺分红），(b) 继续阻断并把 Wave 3/4 的成功重试补接到信号触发，还是 (c) 只对窗口内的旧日期放行、当天阻断。
- 现在按 (b) 的前半截运行：阻断，不补发。

### A2. 是否对正式库执行 `ditto ops compact-legacy-metadata`

- 前置条件已齐：2026-12-18 只读核对正式 `metadata.sqlite`，触发器 0 个、视图 0 个、保留表外键指向 16 张退役表 0 条，新加的守卫不会拦住。
- 仍需确认：归档需要约 12 GB 空闲磁盘（归档 + `VACUUM`），整库归档耗时数分钟以上，服务必须已停止。16 张表约 8.8 GiB，瘦身后整库约 1 GiB。
- 未入单的孤儿表是否扩入白名单，一并裁决（名单见 [local-201](local-201.md) 的 S1A 实施记录）。

### A3. `core` 热备档位

- 沿自 local-201：`core` 是否回到 ADR 0022（只备 `trading` 与 `ditto`），还是维持三库。瘦身后 `metadata.sqlite` 约 1 GiB，热备熔断要求空闲不低于其 2 倍。定下来后同步 `docs/runbooks/backup-restore.md`。

## B. 已定位、未排期

### B1. 瘦身工具的两条 info

- 压缩后校验失败（表已删、`VACUUM` 已做）再重跑时，因空闲页为 0 直接返回 `nothing_to_compact`，不再跑 `integrity_check`，也不给出上一次失败的归档位置。位置：`sqlite_table_compaction.py` 的 `_finish_vacuum`。
- 中断（归档之后、加锁之前）会留下整份归档与 `.sha256`，`SIGKILL` 会留下 `.partial`；重跑既不复用也不清理，却按「再归档一份」预检空间。`--archive-dir` 在另一个卷时，预检不查数据库所在卷，而 `VACUUM` 会让 WAL 涨到约等于瘦身后库的大小。

### B2. Paper 账本不入账公司行为，回撤扫描只能近似

- Paper 引擎不写 `SPLIT`/`MERGE`/`DIVIDEND` 事件，账本里的股数与现金始终是原始口径。回撤扫描按账本回放估值，用原始收盘会在除权日读出假暴跌（10 送 10 即 −50%，足以触发清仓档）；现在改用锚定扫描末日的复权价，代价是公司行为之前的持仓市值相对现金被缩放，现金占比高的账户在「峰值早于最近一次除权」时回撤读数偏小。
- 根治：Paper 引擎在公司行为发生时写入账本事件，届时回撤扫描改回原始价。位置：`wave2_signal_automation.py` 的 `_compute_strategy_drawdown` 与 `_load_daily_closes_by_date`。

### B3. 回撤扫描在行情查询异常时静默跳过

- `_load_daily_closes_by_date` 对 `lake_query.query` 抛出的任何异常只打 DEBUG 日志并跳过该数据集；两个数据集都跳过时，回放按成本估值，回撤返回 0.0，熔断开关看不到回撤。这是基线行为，本票只把「缺复权因子」这一条从整集失败改成按根跳过。

### B4. 盘中脉冲没有接腾讯兜底

- `LivePulseQueryService` 在主源失败时已返回全 `None` 并给出降级原因，没有伪造数值。腾讯源没有全市场涨跌统计口径，补不了脉冲，保持现状。票面 S1B 第 4 项的「盘中脉冲」按此项了结。

### B5. 降级标记的数据形状

- `degraded_source` 与 `degraded_reason` 成对出现在两个 finding 和两个告警候选 dataclass 上；`fallback_quote_source=None` 的默认值等于静默关闭兜底（生产装配始终注入）。两轴评审记为基线味道、判断项，本票未重构：`processes` 不能依赖 `queries` 的类型，共享类型要落到根模块，留到下次动这片代码时一并做。

### B6. 瘦身工具的引用扫描会误认同名列

- `sqlite_table_compaction._retained_references` 用词边界正则在保留的视图与触发器 SQL 里找被删表名，SQL 里出现同名的**列**（如 `dividend`、`pledge_ratio`、`index_weight`）也会被报成悬空引用，瘦身随之被挡住。方向是 fail-closed，只会挡、不会误删；正式库上是否真有这种视图/触发器未核对（A2 执行前盘点时会暴露）。修法：按 `FROM`/`JOIN`/`UPDATE`/`INTO` 后的表名匹配，或改成解析后的引用集合。来源：[local-201](local-201.md) S1B 第三轴提示。

## 退场门

- A 组逐项有裁决并记在本票；A2 执行前仍需当次确认。
- B 组各项或修掉、或由维护者裁定不做，并在本票记录。
