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

### A4. Web 覆盖率阈值是否提高

- [local-201](local-201.md) 票面写 S1C 的退场门是「全 4 项 90% 覆盖率」，仓库 `apps/web/vitest.config.ts` 的阈值是语句 82%、分支 80%、函数 82%、行 85%；当前实测 90.31% / 80.54% / 88.74% / 92.18%。两条路：把阈值提到票面数字（要补约 10 个百分点的分支用例），或把票面改成仓库口径。默认按不动处理。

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

## 退场门

- A 组逐项有裁决并记在本票；A2 执行前仍需当次确认。
- B 组各项或修掉、或由维护者裁定不做，并在本票记录。
