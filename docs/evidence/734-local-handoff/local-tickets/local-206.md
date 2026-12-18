# local-206 · local-201 评审留档收口：待裁决项与未修工程项

- 本地 ID：`local-206`
- 状态：`ready-for-human`
- 标签：`ready-for-human`
- 负责人：zcode
- 父票：无（[local-201](local-201.md) S1A/S1B 三轴评审的留档，按「留档必须立票」单列）
- 关联：[local-201](local-201.md) · [local-205](local-205.md) · [local-207](local-207.md) · [local-208](local-208.md)
- Blocked by：无待裁决项（A1 于 2026-12-18 裁 (b)，实施等维护者指示开工）；A2 已于 2026-12-18 执行；B 组可按项认领（B19 已随 local-207 修掉）
- 创建：2026-12-18 · 更新：2026-12-18
- GitHub 同步：无

## 背景

local-201 的 S1A、S1B、S1C 都走完三轴评审（两轴 + 对抗性正确性，新增 delta 另有一轮复评）。修掉的已提交；下面是没有在本票修的项。A 组是口径或授权问题，需要维护者裁决后才能动；B 组是已定位、未排期的工程项。

## A. 待维护者裁决

### A1. `ref_dividend` 取数失败是否应当挡住当晚的 EOD 信号与 Paper 跟跑

- 现状：日常补拉改为 fail-closed 后，`ref_dividend` 窗口内任一个交易日取数抛错，数据集被标记失败；Wave 2 调度器只在「没有任何数据集失败」时触发 EOD 信号，于是当晚的信号生成与 Paper 自动跟跑都不跑。Wave 3、Wave 4 会重试该数据集，但不会重新触发信号。
- 不一致之处：权限类失败被归为 `optional_skip`，信号照常；瞬时网络错误却挡住信号。基线行为是吞错放行（以不完整的分红数据跑信号）。
- 位置：`packages/data/src/ditto_data/services/_lake_v2_fetchers.py` 的 `fetch_ref_dividend_range`（`fail_closed=True`），`packages/application/src/ditto_application/processes/ingestion/wave_scheduler.py` 的 `triggers_eod_signal and not failed`。
- 待裁决：分红数据不完整时信号应当 (a) 照常跑（恢复放行，接受 Track 2 当晚缺分红），(b) 继续阻断并把 Wave 3/4 的成功重试补接到信号触发，还是 (c) 只对窗口内的旧日期放行、当天阻断。
- 现在按 (b) 的前半截运行：阻断，不补发。
- 2026-12-18 维护者要求先给出说明、推荐与业界做法再裁决；结论见本票末尾「A1 说明与推荐」。
- **裁决（2026-12-18）：(b) 的完整版**——分红补拉失败继续阻断当晚信号，把 Wave 3 / Wave 4 重试成功的结果接回信号触发，并与权限类失败统一成同一条规则（必需数据集缺失一律阻断；分红公告失败即阻断加补发）。ZCode 实施。

### A2. 是否对正式库执行 `ditto ops compact-legacy-metadata`

- 前置条件已齐：2026-12-18 只读核对正式 `metadata.sqlite`，触发器 0 个、视图 0 个、保留表外键指向 16 张退役表 0 条，新加的守卫不会拦住。
- 仍需确认：归档需要约 12 GB 空闲磁盘（归档 + `VACUUM`），整库归档耗时数分钟以上，服务必须已停止。16 张表约 8.8 GiB，瘦身后整库约 1 GiB。
- 未入单的孤儿表是否扩入白名单，一并裁决（名单见 [local-201](local-201.md) 的 S1A 实施记录）。

### A3. `core` 热备档位

- 沿自 local-201：`core` 是否回到 ADR 0022（只备 `trading` 与 `ditto`），还是维持三库。瘦身后 `metadata.sqlite` 约 1 GiB，热备熔断要求空闲不低于其 2 倍。定下来后同步 `docs/runbooks/backup-restore.md`。
- 2026-12-18 追问是否把控制库加回 core 热备（`DITTO_BACKUP_ENABLED_DBS=trading,ditto`）：理由是 `instrument_id` 按资产类别顺序分配、不从代码推导，只恢复 `trading` 而控制库重新播种时账本可能指错标的。**裁决：维持只备 `trading`**，plist 不加该变量。恢复手册没写「只恢复 `trading` 时账本的 `instrument_id` 依赖当时的主档」，记在 B21。

### A4. Web 覆盖率阈值是否提高

- [local-201](local-201.md) 票面写 S1C 的退场门是「全 4 项 90% 覆盖率」，仓库 `apps/web/vitest.config.ts` 的阈值是语句 82%、分支 80%、函数 82%、行 85%；当前实测 90.31% / 80.54% / 88.74% / 92.18%。两条路：把阈值提到票面数字（要补约 10 个百分点的分支用例），或把票面改成仓库口径。默认按不动处理。

## 2026-12-18 裁决（A2–A4）

- **A2**：「也是不需要兼容的，没上线，你看怎么处理好。」处置＝不扩范围、不留兼容路径：PR #69 合并并切换发布检出后，在同一个停服窗口用已发布的 `ditto ops compact-legacy-metadata` 按 16 张白名单执行一次；归档只当临时恢复点，`integrity_check` 与启动核对通过后即删。孤儿表不扩入白名单（见 [B15](#b15-v1-孤儿表与只被-v1-脚本引用的三张表)）。执行记录见下一节。

## 2026-12-18 A2 执行记录

- 09:24–10:15（51 分钟），PR #69 合并后用已发布的 `2f6b55ece` 跑 `ditto ops compact-legacy-metadata --state-root <状态根> --yes`；服务 09:16 停、10:15 随新发布启动。
- 先 `--dry-run`：91 张表，整库 10,371,891,200 字节，16 张退役表可释放 9,527,197,696 字节，悬空引用 0；空闲 17.1 GB，高于工具要求的 11.2 GB（整库归档 + `VACUUM` 余量）。
- 执行结果：先写整库归档并校验 SHA-256（`sha256:9472e831f7623c00ce3a671eca8c04122f87c913365335ab0cfff12add441ad5`），删 16 张表，`VACUUM` 后 820,219,904 字节（约 0.82 GB），`integrity_check: ok`；保留的 75 张表行数与删表前一致（工具内断言）。
- 启动核对：`/readyz`、`/api/v1/status`（`git_sha` 与契约哈希都是新值）、`/api/v1/metadata/instruments/summary`（8268 行）、Paper 账户空列表、Web 首页 200。10:16 用已发布代码实跑一次核心热备（A3）：只备 `trading`，72.5 MB 压到 7.8 MB，1.5 秒。
- 10:17 删除归档与边车、账本恢复副本和旧发布检出 `c2f957582`；磁盘空闲从执行中的 13 GiB 回到 31 GiB。
- 耗时去向（实测）：盘点约 8 分钟，整库归档加校验约 30 分钟，正式库完整性核对、删表、`VACUUM` 与复核约 13 分钟。归档校验慢的原因见 [B18](#b18-瘦身归档的校验对大库过慢)。
- **A3**：「之前规划过，只热备份 `trading`。」`core` 默认回到 ADR 0022 与 runbook 的口径：只备 `trading.sqlite`；`ditto` / `metadata` 经 `DITTO_BACKUP_ENABLED_DBS` 按需加入。同时修掉 CI 抓到的测试缺陷（热备预估用例两次读真实磁盘空闲做精确相等）。备查：`instrument_master` 在 `ditto.sqlite` 里，账本的 `instrument_id` 靠它解析；只备 `trading` 时若 `ditto.sqlite` 丢失而重新播种，账本会再次错配——要覆盖这一点，在环境里设 `DITTO_BACKUP_ENABLED_DBS=trading,ditto`（runbook 已写）。
- **A4**：「按业界最佳实践来，可以提高。」按棘轮做法把阈值设在略低于实测值的位置，之后只升不降：语句 90%、分支 80%、函数 88%、行 92%（实测 90.32 / 80.58 / 88.74 / 92.18）。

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

### B7. 页面直接渲染后端英文报错

- S1C 把回测模块的 API 报错统一成 `describeApiError`（`lib/api-error-text.ts`），其余约 30 处页面仍直接渲染 `String(error)` 或 `error.message`，用户看到的是后端英文原文（如 `markets-calendar-page.tsx`、`account-review-return-strip.tsx`、`factor-falsified-archive.tsx`）。修法：逐处换成 `apiErrorDetail` / `describeApiError`，并补中文兜底。

### B8. 三份末端标签防碰撞求解器

- 图表驾驶舱的 `resolveLabelPositions`（`components/chart/cockpit/right-end-labels.ts`）、`collision-price-labels-overlay.ts` 的同类求解器、宏观迷你图的 `spreadEndLabels` 是同一规则的三份实现（排序、钳位、前向推开、溢出回推），边界与「放不下」时的处理各不相同。修法：抽一个纯函数（传入上下边界与最小间距）给三处共用。

### B9. 17 路由清单三份

- `apps/web/scripts/audit-route-coverage.mjs`（路由模式）、`tests/system/n3-v15-decision-workbench.spec.ts` 与 `apps/web/src/routes/-heading-structure.test.tsx`（各带自己环境里的 id 参数）各维护一份 17 路由清单。新增路由时要三处同步；目前靠脚本审计与两套实屏 / jsdom 门各自保证。
### B10. 选择器的种子标签不经标的主表解析

- `useInstrumentSearchOptions`（`hooks/use-instrument-search.ts`）里调用方传入的种子优先于目录搜索结果。策略工作台的防御资产、风险情景的默认标的、日历事件编辑与手工账户事件起草都只拿 id 当种子，所以已登记的标的也要等搜索命中才显示真实名称；没有代码列时现在显示中性的「标的 #id」（第三轴修掉了「未登记标的」的误断言）。修法：种子按 id 向主表取一次标签（`fetchReviewInstrumentLabels` 或 `useInstrumentDetail` 可复用），或让目录搜索结果覆盖同 id 的种子。来源：[local-201](local-201.md) S1C 第三轴警告。

### B11. 两处「缓存数据仍在显示」没有陈旧标记

- 顶栏警示胶囊所在的数据健康查询改为 60 秒轮询（窗口隐藏时暂停，TanStack 默认），轮询失败时显示「系统状态读取失败」；但成功之后没有「上次核对时间」。标的页的身份查询在后台刷新失败时同样继续显示缓存身份而不作提示（此前会把可用页面整页换成错误态）。修法：胶囊的 `title` / 描述里带上 `dataUpdatedAt`；标的页在 `isError && data` 时给一行「身份信息可能已过期」。来源：[local-201](local-201.md) S1C 第三轴警告、新增 delta 复评的规格轴。

### B12. n3 夹具的日内时钟与数据健康时钟不同源

- `n3_v15_workbench_app` 用 `install_fixture_intraday_provider(now_cst=2026-06-05 15:00)` 冻结日内「现在」（为的是生成确定的 bars 与 ticks），而 `/api/v1/system/data-health` 的 `current_clock` 是夹具进程的真实时钟。日内报价已改为跟随 `default_price_by_symbol` 的量级（不再是全体 102.50）；两套时钟目前没有 spec 同时断言，需要时再统一。来源：[local-201](local-201.md) S1C 第三轴提示。

### B13. `X-Request-ID` / `X-Trace-ID` 不在 OpenAPI 契约快照里

- 中间件给每个响应带这两个关联头（`apps/backend/src/ditto_apps/middleware.py`），`tests/system/cohort.spec.ts` 断言它们，但 `contracts/openapi/v1.json` 没有声明；改契约要经 integrator lease 并重新生成，本次没动。来源：[local-201](local-201.md) 新增 delta 复评的标准轴（非阻断）。

### B14. 三处页面把实时边界日期用作日期输入框的默认值

- `risk-page.tsx`、`signals-page.tsx`、`review-cockpit-page.tsx` 用 `(clockLiveDate ?? shanghaiTodayIso())` 作日期输入框的默认值。这些是用户可改的查询日期（默认落在最新可得数据日），不是固定查询时钟，已核对不属于日历那一类问题；记在这里备查。来源：[local-201](local-201.md) 新增 delta 复评的标准轴（需核实项，核实后不改）。

### B15. v1 孤儿表与只被 v1 脚本引用的三张表

- `metadata.sqlite` 里生产源码零 SQL 引用的 v1 孤儿表（`ingestion_cursor`、`ingestion_partition_events`、`provider_snapshot_*` 三张、`quarantine_failed_data`、`price_limit_config`、`industry_rotation_snapshot`、`research_case`、`selection_policy_snapshot`、`selection_run`、`strategy_activation_event`、`strategy_decision_event`、`strategy_version`、`instrument_etf` / `instrument_index` / `instrument_stock` / `instrument_mapping` / `instrument_name_history`），以及只被 `apps/backend/src/ditto_apps/scripts/data_live_gate.py` 引用的 `ingestion_log`、`ingestion_partition_checkpoints`、`provider_snapshots`。A2 按 16 张白名单执行时不扩入；等 v1 脚本一并退役时再清（名单与体积见 [local-201](local-201.md) S1A 实施记录）。

### B16. 热备的四处既有缺口（A3 复评的提示级发现）

都是 ADR 0022 落地时就有的行为，A3 让其中两处更容易被走到；本票不修，各附应补的回归测试。

- **预估与执行不一致**：`core_backup_outlook` 静默跳过不存在的库，`backup` 对显式选中的缺失库 fail-closed。环境设了 `trading,ditto` 而 `ditto.sqlite` 不存在时，系统页显示余量充足，每晚热备却都失败。测试：只建 `trading`、设环境变量，预估应报错或点名缺失的库。
- **环境变量拼错不走失败回执**：`resolve_enabled_dbs` 在拿锁和所有 `_record_failure` 之前抛错，`trading,dito` 这种拼写错误不写失败回执、不触发告警回调，`doctor` 与系统页继续显示上一次成功。测试：拼错后断言最近回执为 failed 且有一次告警。
- **只备账本的归档恢复后只报 completed**：没有字段说明哪些库未动或缺失，清单记 `missing_databases: []`。若增加字段，测试断言 `untouched_dbs == ("ditto", "metadata")`。
- **`full` 档继承了环境变量的严格性**：环境设 `trading,ditto` 且没有 `metadata.sqlite` 时，`full` 抛错（方向是 fail-closed，但两库工作站的手工完整导出因此不可用）。测试：该配置下 `full` 应得到 `("trading", "ditto")`。
- **无账本的数据根**：`run_v2_cli_core_backup` 在没有账本、没有显式交易库路径、也没有环境变量时退化为只备 `ditto`——这是 local-184 的设计（数据根每晚不必因缺账本而红），本票只记录，待确认是否保留。

### B17. 单测套件的不可抛异常抖动

- **现象**：2026-12-18 本地全量 `python scripts/test.py`（101 秒）10623 通过、9 跳过、1 error。报错的是 `packages/data/tests/unit/reference/test_macro_calendar_unit.py::test_macro_calendar_filters_by_date_window_and_category` 的 setup 阶段，异常组来自 `_pytest/unraisableexception.py` 的 `collect_unraisable`，根是 `ResourceWarning: unclosed <ssl.SSLSocket … raddr=('127.0.0.1', 7897)>`，两条，是连到本机代理的真实 TLS 连接。
- **定性**：同一个 xdist worker 上更早的某个测试留下没关的 SSL 连接，GC 回收它的时刻落在无关测试的 setup 里，pytest 把这条不可抛异常警告升级成错误并记到当前测试头上。与当次改动（热备模块、CLI 入口、前端）无关。
- **证据**：单独重跑该文件 2 通过；第二次全量（带 `PYTHONTRACEMALLOC=15`，慢约 20 倍）没有复现、零条 `ResourceWarning`，另有 8 个超时类失败（子进程超时、Hypothesis 生成过慢、worker 没就绪），正常速度下抽查的 `test_config_data_unit.py` 20 通过；Linux CI 全绿。
- **没查到的**：是哪个测试漏关连接（没复现，tracemalloc 没抓到分配点）。线索是本机 shell 有代理环境变量，而单测里有测试真的往外网发了请求，这本身是测试隔离问题。排查方向：在清掉代理变量的环境里跑全量，看哪个测试变慢或失败；或给 `httpx` 客户端加统一关闭的夹具。

### B18. 瘦身归档的校验对大库过慢

- **原因**：`sqlite_backup.py` 的 `_copy_database` 拷贝后对目标副本跑 `_integrity_and_row_counts` 和 `_logical_sha256`。后者对每张表 `SELECT * … ORDER BY <全部列>`，没有可用索引，SQLite 走外部排序，2,491 万行的 `valuation_metrics` 这类大表被整表排序落盘。
- **实测**：10.37 GB 的库，归档拷贝 09:32–09:41，校验到 10:02（约 20 分钟）；加上源库与目标库各一轮完整性核对，整个瘦身 51 分钟（见上文 A2 执行记录）。
- **影响**：只在热备与瘦身工具里。日常热备的两个库很小（账本 72 MB、控制库几 MB），感觉不到；对 GB 级库做手工 `full` 导出或再次瘦身时会很明显。
- **修法方向（未做）**：逻辑哈希不排序（按主键或 `rowid` 顺序流式读取），或把全列排序限定在没有 `rowid` 的表；或把逻辑哈希限定在小库。动手前先量基线。

### B19. 冷启动的分红数据集逐股串行取数，约 5 小时（已修）

- **现象**：2026-12-18 续跑 2026 回填，`ref_dividend` 稳定在每分钟 20 次请求（约 3 秒一次），股票 5929 只、每只一次请求（Tushare `dividend` 不支持日期区间，S1A-2 改成按 `ts_code` 取全史），单这一个数据集就要约 5 小时，后面的数据集全排在它后面。
- **放大点**：`fetch_ref_dividend_history` 用列表推导串行请求，没有并发；代理的上限是 10 并发（进程内已有信号量兜底 8），并发 8 的话约 40 分钟。另外任一只股票请求抛错就整条中断，这个数据集没有部分断点，重跑从零开始。
- **没做的原因**：要改已发布的取数代码并走三轴评审，不属于本票；10 年冷启动（`--start-year 2014`）时同样逐股一次，耗时与 2026 一年相同，所以这一步的成本是一次性的。
- **修法方向（未做）**：用进程内已有的并发闸并行请求（保留「任一失败整体不落断点」的语义），或把分红挪到行情类数据集之后，先让看盘与信号能用。
- **2026-12-18 已修**：随 [local-207](local-207.md)（PR #71）改成按 `ex_date` 逐交易日取、两路并发，2026 年 12 分钟；官方接口本来就支持按单日取，「只能逐股」是没查文档的结论。

### B20. 取数为空时记成功

- **现象**：Wave 2 里标的主表为空时，六个数据集各用 15 毫秒记了 `success`、0 行（没有发请求）；wave4 的 `margin_detail` 用当天日期取、恒为空，也记 `success`。后者的取数方式已随 local-207 修掉，「空结果记成功」的记账口径没改。
- **来源**：[local-207](local-207.md) P2-4，2026-12-18 核对取数方式时发现；PR #71 修的是四个 P1 与并发、质押两项，这一项没有做。
- **与 A1 的关系**：A1 管的是「失败时挡不挡信号」，B20 管的是「空结果算不算失败」，两条要一起定口径：标的主表为空、或请求的日期数据尚未发布，不应记 `success`。
- **B 组怎么过（2026-12-18 裁决）**：另起一轮逐项过，先出清单（问题、影响、建议处置是修、并进哪张实施票还是不修）；B20 并入 A1 的实施一起定口径，B22 并入 [local-209](local-209.md) D3。

### B21. 恢复手册没写账本 id 依赖主档

- **现象**：`docs/runbooks/backup-restore.md` 写了 `DITTO_BACKUP_ENABLED_DBS=trading,ditto` 的开法，但没写只恢复 `trading.sqlite` 时的前提：账本行的 `instrument_id` 是按资产类别顺序分配的号，解析它的 `instrument_master` 在 `ditto.sqlite`；控制库若重新播种，同一个号可能分给别的股票。
- **来源**：2026-12-18 追问 A3 时发现；当天裁决维持只备 `trading`，所以这个前提要写进手册的恢复步骤。
- **未排期**：文档改动，一处段落。

### B22. 冷启动播种主档时吞掉取数错误

- **现象**：`lake_v2_runtime.py` 的 `_query_bootstrap_catalog_frames` 对 `stock_basic` 的在市、退市、暂停三段各取一次，任何一段抛错都被 `except Exception` 吞成空帧继续。新机器上主表为空时取数失败，会静默播出空的或不完整的主档，后面每个数据集都是「成功、0 行」（与 B20 同类）；主档已有的机器上危害小，空集 upsert 不改动任何行。
- **来源**：2026-12-18 复查遗漏项时读码发现。
- **裁决（2026-12-18）：随 [local-209](local-209.md) D3（每日刷新主档）实施时一并修**——任一段失败就抛错，不播种。未排期。

### B23. 设计稿入库后的收尾

- **现状（2026-12-18 按裁决执行）**：主检出里 71 MB 未跟踪的设计稿，文字部分（V9–V15 交互稿源文件、六份 12-11～12-14 的实施计划、调研笔记，124 个文件）已提交到文档分支 `local-208-dividend-variant-records`；截图、录像、字体共 367 个文件（72.6 MB）挪到本机 `~/.local/share/ditto/design/` 下与仓库同名的相对路径，`docs/design/README.md` 写了位置。
- **留档三项**：
  1. 敏感信息扫描（gitleaks v8.30.1）对 `docs/research/workstation-ux-2026-12-15/ditto-evidence.json` 第 4 行（`apiContractSha256`）和 `docs/design/2026-12-15-ditto-workstation-final/index.html` 第 1325 行（`storageKey`）报 `generic-api-key`，看着是误报；没有改 `.gitleaksignore`，两个文件留在仓库外。要不要按「逐条指纹」的方式加进白名单，等维护者定。
  2. 主检出里仍有这些文字文件的未跟踪原件（其中 `views-portfolio.js` 与已提交的格式化版本差一行）；文档 PR 合并后、拉取 main 之前要先删，否则会和新入库的文件冲突。
  3. 被 V15 取代的 V9–V14 没有删，同样挪到了仓库外；删不删等维护者定。

### B24. 空湖的第一晚 `macro_cn_macro` 在 wave1 必然失败

- **现象**：2026-12-18 的 wave1（17:30）及两次有界重试（17:35、17:43）都因 `macro_cn_macro` 失败而整体标失败，数据健康变成 `critical`，建议动作是 `refetch:macro_cn_macro`。报错是「CN bond yield unavailable and no prior_frame to carry forward: Provider 'chinabond' returned zero rows」。12-16、12-17 的 wave1 也是同一项失败。
- **原因（2026-12-18 17:55 核对）**：不是外部源故障——17:55 从本机直接探，东财与中债都有数据，中债 2026-12-18 的曲线 19 行齐全。是时点问题：wave1 在 17:30 跑，中债当天的曲线还没出；取数器在「当天取不到」时用湖里的上一帧顶替，而湖里还没有宏观历史（2026 回填的宏观表排在最后），没有可顶替的帧就抛错。22:15 的 wave3 也在跑这张表，那时曲线已出。
- **处置**：不改代码。回填走到宏观表之后，wave1 这一项有上一帧可顶替，不再红；今晚 wave3 会把 12-18 的宏观行取进来。若要让空湖第一晚就不红，可以把 wave1 里 `macro_cn_macro` 的「无上一帧」降级为 `optional_skip`，等维护者定，未排期。

## 退场门

- A 组逐项有裁决并记在本票 ✓；A2 已于 2026-12-18 执行（见「A2 执行记录」），A1 于 2026-12-18 裁 (b)。
- B 组各项或修掉、或由维护者裁定不做，并在本票记录。

### A1 说明与推荐（2026-12-18，同日裁决 (b)）

- **问题是什么**：`ref_dividend` 补拉是 Wave 2 的一步。现在它 fail-closed——窗口内任一个交易日取数抛错，这一步标失败；调度器规定「没有任何数据集失败」才触发 EOD 信号，于是当晚信号与 Paper 跟跑都不跑。Wave 3、Wave 4 会重试分红，但不会补发信号。
- **分红数据对当晚信号到底多重要**（按代码核对）：Wave 2 的 EOD 信号自动化不读 `ref_dividend`，撮合柱与信号算术用 `adj_factor` 复权价；读 `ref_dividend` 的是回测取数（`_lake_backtest_provider`，公司行为现金流）、告警评估器、质量检查与日历事件。也就是说，缺一晚分红公告并不改变当晚选出来的信号，阻断它保护的是「同一条链路里会用分红的那部分」。这正说明一刀切的阻断范围过宽。
- **真正的不一致**：权限类失败被归为 `optional_skip`，信号照常；瞬时网络错误却挡住全部信号。同一个数据集，两种失败一个放行一个阻断，而放行的那种反而更持久。
- **业界做法**：把「上游失败」按输入对下游的必要性分级，而不是一刀切。编排器与测试框架都把它做成显式声明——Airflow 的默认规则是「所有上游成功才跑」，上游失败时下游进 `upstream_failed`；要让下游容忍某个上游失败，得单独给它一条触发规则（官方文档：[Tasks · Trigger Rules](https://airflow.apache.org/docs/apache-airflow/stable/core-concepts/tasks.html)）。dbt 的数据测试逐条声明 `severity: error | warn`，`warn` 只记警告不阻断（官方文档：[severity, error_if, warn_if](https://docs.getdbt.com/reference/resource-configs/severity)）。共同的形状是：必需输入缺失就阻断下游并告警，非必需输入缺失则带标记继续、事后补数；「必需」必须逐项声明，下游要能看出自己用的是不完整数据。另一条共识是阻断之后要有补发路径，否则一次瞬时故障等于永久丢掉一晚的信号。（检索工具额度 12-30 才重置，这两处是直接抓官方文档页核对的；「共识」部分来自通用实践，没有另行取证。）
- **推荐**：(b) 的完整版——分红补拉失败继续阻断当晚信号，但把 Wave 3 / Wave 4 里重试成功的结果接回信号触发（补发），并且和权限类失败统一成同一条规则：凡影响复权与可成交性的数据集（行情、复权因子、涨跌停、交易日历）缺失一律阻断；分红公告单独归一类，失败即阻断加补发，不允许静默放行。理由：现在没有「带标记继续」的下游表达——信号和回测看不出自己缺了分红；在没有这个标记之前放行，等于用不完整数据出信号而无人知道。等有了「输入不完整」的标记，再考虑把分红降级为非必需。(a) 不推荐，它回到基线的吞错放行；(c) 只对旧日期放行，判断成本高且仍缺补发。
