# local-102 · 夜链扇出撞上 Tushare 代理的 10 并发硬上限：数据集首试即败，当晚收盘发布被挡

- 标签：`ready-for-human`（待本人验收签收；残留风险见「留档」）
- 状态：修复**已合并并上线**（`78ec3e7f6`，2026-11-27 23:0x；用户 22:5x 指示「深度排查问题并彻底解决」，按本会话既有先例将「彻底解决」理解为含合并生效）。当晚收尾完成：失败数据集已重取、11-27 已发布并核对通过。余一项验收等 11-28 夜链自然验证。
- 分支：`fix/local-102-tushare-concurrency-cap`（已合并并删除）· 工作树：`.worktrees/local-102`（已清理）· 比较基线：`main`（`035e0100d`）· 合并提交：`78ec3e7f6` · PR：无
- 负责人：zcode-agent
- 父票：[数据侧终审评估地图](local-082.md)
- 关联：[local-097](local-097.md)（11-26 夜 13 个限流失败的原始记录，当时「原因没有查实」——本票查实）· [local-100](local-100.md)（11-26/27 两晚发布被挡的直接后果链）· [local-101](local-101.md)
- Blocked by：无
- 创建：2026-11-27 · 更新：2026-11-27
- GitHub 同步：未同步；URL：无

## Problem Statement

2026-11-26 与 11-27 连续两晚，21:55 夜链的第一波摄取里各有 13 与 7 个数据集被供应商以 `RATE_LIMIT`（原文「请不要超过10个线程」）拒绝，全部一次尝试即失败；`etf_daily` 两次都在其中，导致当晚收盘发布被挡（11-26 拖到次日 19:32 才补发；11-27 在本票收尾时补发）。

## 事实（2026-11-27 22:43–23:5x 查证）

### 1. 扇出侧：并发连接数一直无上限

- `daily_ingestion_flow`（`apps/backend/src/ditto_apps/jobs/flows/daily.py`）把 T0/T1 数据集任务全部 `.submit()` 并行执行；无任何 task_runner 覆盖，Prefect 3.9.1 默认 `ThreadPoolTaskRunner`——**夜链与其子流程同进程、任务为该进程内的线程**（规格轴评审独立核实，`eod.py` 的 `_eod_daily_ingestion` 是进程内子流程）。
- 每个摄取任务各自构造 `TushareClient`（独立 `httpx.Client` + 独立的每分钟配额限流器 `TushareRateLimiter`，后者只约束单实例自己的速率）。跨任务的**并发在飞请求数没有任何约束**：第一波 ~20 个任务同时开连接。
- 失败形态佐证「并发上限」而非「频次上限」：11-27 晚 21:55:39 `etf_daily` 被拒的同秒 `earnings_express`、`top_list` 成功；21:55:41 `dividend` 成功的同秒 `fund_share`、`hk_hold`、`macro_indicators` 被拒——拿到槽的过、拿不到的被拒。

### 2. 代理侧：恰好 10 个并发，第 11 个立刻被拒（受控探针实测）

- 探针（`/tmp/proxy-concurrency-probe-1127.py`，每线程一个独立客户端、各发一个 `trade_cal` 轻量请求，模拟夜链形状）：
  - K=10：**10 全过**（耗时 3.7–5.5 秒）。
  - K=14：**恰好 10 过、4 拒**，被拒者 2.2–2.6 秒即返回 `SourceRateLimitError`（msg「请不要超过10个线程」）。
- 代理是 t.xiaodefa.top（转售 transport，见 `_rate_limit_config` 的档位说明）。

### 3. 失败即终：限流错误不在重试范围

- 拒绝在 `validate_tushare_response`（`http_utils.py`）按消息特征归为 `SourceRateLimitError`。
- `TushareClient._query` 的 tenacity 装饰器只重试 `SourceFetchError`（`SourceRateLimitError` 与之平级、非其子类，`errors/network.py`）——**限流被拒不重试，单次失败直接落账**（台账 attempts=1 吻合；`test_transport_quota_errors_do_not_use_network_retry` 钉的就是这个行为）。

### 4. 为什么 11-26 才开始

- 台账终态里 11-24、11-25 两晚没有可见的限流行；`git log` 证实 11-25 21:00 至 11-26 22:00 之间没有任何提交碰过流程或源代码。**2026-11-28 更正一处过度推断**：终态看不到被后续成功覆写的首试错误码，而 attempts 分布显示首试失败早已常态存在（11-23 全部 47 个数据集 ≥2 次尝试、11-24 有 15 个、11-25 有 18 个，多数在次日 02:00 修补后翻成功）。所以「代理从 11-26 才开始执行上限」不成立——更可能早已间歇执行；11-26/27 的区别只是失败留在了终态（`etf_daily` 那两晚另有根因，发布被挡后错误码没有再被覆写）。修复不受影响：实测的 10 并发上限与无上限扇出都是确凿的。我们的暴露是结构性的（扇出无上限）。

## 修复

`packages/data/src/ditto_data/sources/tushare/client.py`，净增约 10 行：

- 模块级 `_MAX_INFLIGHT_REQUESTS = 8` 与 `_inflight_requests = BoundedSemaphore(...)`；`_query` 里的 HTTP POST（`observe_provider_request` 包裹的那一个 `self._client.post`——本客户端唯一的 HTTP 出口）用 `with _inflight_requests:` 围住。
- 进程内所有客户端共享：夜链扇出、02:00 修补的回填线程池（`BackfillManager` 的 `ThreadPoolExecutor`，规格轴核实）、`ingest_by_instrument`、API 的 debug 取数全部被覆盖。
- 8 < 10 留余量；官方直连档（`official_*`）不经此代理、本无此约束，统一限 8 是更简单的设计（注释已说明）。
- 回归测试 `test_concurrent_clients_never_exceed_the_inflight_cap`：14 个并发客户端，respx 副作用统计在飞峰值，断言 `2 <= peak <= _MAX_INFLIGHT_REQUESTS`（下界防空洞通过，规范轴建议）；已打 `slow` 标记（实测 ~1 秒）。

不做的部分（均有明确理由，见「留档」）：

- **不给 `SourceRateLimitError` 加重试。** 并发上限修掉的是根因；重试只会掩盖余量计算错误，且限流类错误不重试是被既有测试钉住的设计。
- **不做跨进程协调（文件锁等）。** 已知时间表内夜链（21:55）、修补（02:00）互不重叠；见留档 F2。
- **不改成可配置项。** 8 是代理契约的推导值，没有第二个合理取值的现实需求（简洁与必要性）。

## 留档（三轴评审的 info 级事项）

- **F1 队列等待占用 Prefect 任务超时预算。** 排队后，接近 `timeout_seconds`（默认 300 秒）的任务可能从「快速硬失败」变成「超时失败」；超时线程不可杀，其重试会重复取数。量化：第一波 ~20 任务 × 单请求 2–8 秒 / 8 槽 ≈ 最长排队 ~25 秒，远小于 300 秒预算，且有 `retry_limit=3` 与崩溃隔离兜底。接受不改。
- **F2 跨进程叠加。** 每进程各 8：夜链 worker + 手工 CLI 回填 + API debug 取数若同时运行，合计可超 10。运维口径维持「不与夜链并行摄取」（21:55 自动化已在执行此纪律）。接受不改。
- **F3 信号量非公平。** 理论上紧凑翻页循环可插队；`wait_if_needed` 每页重跑（free 档全局 200/分 ≈ 300 毫秒间隔）使单客户端每页让出槽位，饥饿无法持续。接受不改。

## 验证（工具：Python 3.13.14、pytest 9.1.1；命令在 `.worktrees/local-102` 下执行）

- 红灯→绿灯：未修复代码上 `ImportError`（上限不存在）→ 修复后通过。
- `packages/data/tests/unit/sources/tushare` 全目录：513 passed；`packages/data/tests/unit` 全量：2576 passed。
- 提交门（ruff、ruff format、basedpyright）：通过。
- 三轴评审：规范轴无硬性违反（判断项两条已采纳：补官方直连注释、测试加下界；导入位置统一）；规格轴「完全满足、无范围蔓延」，进程模型论断被独立核实；正确性轴「不会破坏」，七类探测全净，三条 info 见「留档」。
- 生产验证：见「验收」。

## 验收

- [x] 回归测试与相关套件通过，见「验证」。
- [x] 合并到 main、worker 以新 HEAD 重启（`78ec3e7f6`，23:0x）。
- [x] 今晚 7 个 RATE_LIMIT 失败数据集重取：`etf_daily`（1,741 行）、`commodity_daily`（32 行）、`index_weight`、`macro_indicators`、`hk_hold` 成功（后三者供应商当日确无数据，已验证空证据）；`fund_share` 仍失败但是**供应商未发布**（`EMPTY_DATA_UNEXPECTED`，非限流），02:00 近窗重取接手。
- [x] 11-27 收盘版本发布成功（23:18，636 秒，股票 `61b9f67e…`、ETF `a93ae50b…`）、核对通过：`verify-close-receipt` 两范围 verified；生效版本截止 11-27；缺口读回与 11-26 逐项一致（`missing_quote_factor` 76,305 与 `missing_valuation_factor` 11,877 完全相同，仅 `unverified_corporate_action` +19——11-27 当日没有新增无因子行，符合预期）；夜链两次被挡尝试留下的两个未登记清单（各 26.3MB）已按今早已获准的同类处置删除，无游离文件。
- [ ] 2026-11-30 21:55 常规夜链验证首试零 RATE_LIMIT 及实际领取修复身份。11-28 为周六，正式 cron `55 21 * * 1-5` 的下一样本为 11-30。 [调度复核](../../../research/data-final-review-2026-11-28/operations.md)

## 2026-11-27

- 22:43 起 deep-dive：台账逐秒重建扇出时间线（11-24/25 vs 11-26/27）→ 读流程与客户端代码 → 确认异常层级与重试缺口 → git 证实两晚间代码零改动 → 受控探针实测阈值=10 → 实施、测试、三轴评审。
- 23:0x 合并 `78ec3e7f6`，worker 带新身份重启；23:0x–23:1x 串行重取失败数据集；23:1x 发布 11-27 并核对、清理夜链留下的两个未登记清单。
