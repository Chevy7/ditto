# local-220 · 16 年全史回补「单页优先」分片加固、长区间故障自愈与 CLI 限流档位透传

- 本地 ID：`local-220`
- 状态：`ready-for-agent`
- 标签：`ready-for-agent`
- 负责人：未认领
- 父票：无（数据湖 2010–2026 16 年全史回补实机阻塞修复与吞吐治理，独立并行于主线 Stage S2/S4）
- 权威规范：[数据平台权威手册 v3.1](../../../packages/data/docs/data-manual.md) · [全栈命名、Schema、API 与深模块规范](../../architecture/naming-schema-and-api-standards.md)
- 关联：[ADR 0020](../../adr/0020-point-in-time-by-business-time-only.md) · [ADR 0021](../../adr/0021-lean-two-tier-data-lake-and-quant-platform-simplification.md) · [ADR 0024](../../adr/0024-five-domain-storage-layout-three-sqlite-and-metadata-retirement.md) · `local-215`（已核销） · `local-217`（已核销） · `local-218`（已核销） · [local-221](local-221.md)（在 `G5D` 离线切库后一并核销退出工作树）
- Blocked by：无（PR #88/#89/#92/#94/#95 已全部合入 `main`；本机 `2010–2026` 27/27 全史回补已于 `2026-12-22 10:43 CST` 以 `exit code: 0`、`231` 个 Parquet 文件、`2.3 GB`、`ditto data doctor ok: true` 圆满收官，待 `local-221 G5D` 离线切表后正式核销关闭）
- 创建：2026-12-21 · 更新：2026-12-22
- GitHub 同步：无

## Problem Statement

在完成 Phase G1–G3 底座升级并实机启动 `2010–2026` 16 年 27 表全史冷启动回补时，系统在顺利写完前 9 张表 / 75 个分区后，于第 10 张表 `fin_earnings_events` 的 `forecast_vip` 拉取处以 `SourceFetchError: 参数校验失败, offset` 异常退出。随后对剩余 18 张表开展源码与实机探针审计，暴露出五类系统性长区间回补隐患：

1. **未文档化的服务端 `offset <= 100,000` 硬红线与缺失自动二分兜底**：Tushare Pro 官网仅标注各接口单次返回上限（`limit`），未公开服务端网关对 `offset` 的最大允许值；实测超过 `100,000` 即直接拒收并返回 `参数校验失败, offset`。当前长区间辅助函数直接将 16 年整段交给 `TushareClient` 自动翻页，且仅在 `PaginationCorruptionError` 下回退日期二分，遇到 `offset` 校验失败或大区间查询超时（`SOURCE_TIMEOUT` / `NetworkError(timeout=True)`）即直接崩溃中断回补。
2. **多页深分页触发排序不稳定、跨页重拉与静默跳行风险**：实测 `stk_holdernumber`、`stk_holdertrade`、`repurchase` 即使切到按年或按季窗口，只要超过单页上限进入 `offset > 0` 翻页，就因服务端无稳定排序频繁触发跨页重复（强制换页宽从头重拉 2× 请求量，并暴露 `offset` 翻页静默跳行盲区）；其中 `stk_holdernumber` 单年即达 7 万+ 行、16 年数十万行，`stk_holdertrade` 16 年整段在 `offset=10,000` 即卡死超过 30 秒 HTTP 超时，`repurchase` 单年 1.3 万+ 行翻页重拉耗时近 47 秒。此外，`stk_holdernumber` 与 `stk_holdertrade` 在分页契约表中缺失官方 `3,000` 行定档，默认退化为 `2,000` 行进一步加剧翻页次数。
3. **`fina_audit_vip` 存在静默丢数风险**：`fin_earnings_events` 中的审计意见抓取当前走容错静默封装 `_safe_query`，在 16 年区间已超 5 万行且逼近 10 万红线的情况下，一旦发生 `offset` 超限、超时或分页错误，会被静默吞掉并返回空帧，导致历史审计意见整段丢失而不触发任何告警或失败。
4. **`corp_share_unlock_events` 历史回补粒度失配且 30 天切片存在翻页损坏陷阱**：限售股解禁引导对未来 365 天已采用 30 天窗口配合递归二分，但 16 年历史段遗漏分窗参数退化为按单自然日请求（6,198 次调用，空耗约 1.5 小时）；同时由于 `share_float` 属于无安全 `offset` 端点且单次上限为 `6,000–10,000` 行，若直接切 30 天窗口而不切为显式单页 `limit` 模式，会在默认 `2,000` 行自动翻页时于 `offset=3,000` 直接触发 `PaginationCorruptionError`。
5. **早期年份 `namechange` 重复拉取与 CLI 限流档位无法配置**：`eq_bars_daily` 在 `2010–2015` 每年触发 Tier-3 ST 回退时都会重复拉取整张 `namechange` 全表（共 6 遍）；同时标准 `ditto data bootstrap` 与 `ditto data wave` CLI 未透传 `rate_limit_profile`，始终锁死在 `"free"` 档（`SPECIAL = 20 次/分钟`），迫使长周期回补耗时从半天膨胀至两天或依赖临时外部包装脚本。

## Solution

以**「单页优先切片（Single-Page-First）+ 异常自动二分兜底 + 官方页宽定档 + CLI 限流档位透传」**统一加固长区间历史拉取与运维入口，在不改动已落盘 Parquet schema、OpenAPI 契约与 SQLite 表结构的前提下，确保 `2010–2026` 16 年 27 表回补稳定、高速、零静默截断且可由标准 CLI 无缝断点续跑：

1. **统一长区间查询与故障自愈能力**：升级公共日期区间拉取通道，支持按调用方声明的 `max_window_days` 主动切分连续不重叠子窗口，并在运行时捕获 `PaginationCorruptionError`、`offset` 校验失败的 `SourceFetchError` 及 `SOURCE_TIMEOUT` / `NetworkError(timeout=True)` 超时异常自动执行日期二分重拉与去重合并；同时补齐 `stk_holdernumber`、`stk_holdertrade`、`repurchase` 的官方页宽契约。
2. **按各接口实测数据密度匹配最优“单页优先”采集策略**：
   - `fin_earnings_events`：`forecast_vip` 按 180 天切片，`express_vip` 与 `fina_audit_vip` 按 365 天切片；将 `fina_audit_vip` 移出静默吞错路径，仅在明确权限不足时降级为空，其余故障严格 fail-closed 并可触发自动二分；
   - `corp_holder_count_events`（`stk_holdernumber`）：长跨度历史回补（超过 30 天）采用 15 只股票为一组的逗号拼接批量 `ts_code` 单页拉取（覆盖主档全量股票及北交所历史别名，超阈值时自动二分股票列表），日常短窗维持日期区间单页；
   - `corp_insider_trade_events`（`stk_holdertrade`）：按 30 天（月度）窗口切片拉取并保留异常自动二分；
   - `corp_repurchase_events`（`repurchase`）：按 90 天（季度）窗口切片拉取；
   - `corp_share_unlock_events`（`share_float`）：窗内二分函数改用显式单页 `limit=6000` 跳过自动 `offset` 翻页，并将历史引导分窗升级为 30 天（复用现有 `>= 5,500` 行递归二分护栏）；
   - `eq_bars_daily`（`namechange`）：在同一 `TushareClient` 生命周期内缓存一次全表结果，消除 2010–2015 重复拉取。
3. **标准 CLI 限流档位配置化**：在数据湖 CLI 凭据装配与 `ditto data bootstrap` 命令中支持环境变量 `TUSHARE_RATE_LIMIT_PROFILE` 与可选 `--rate-limit-profile` 参数透传，默认保持 `"free"` 不变，用户可直接通过标准 CLI 以 `paid` 档断点续跑全史回补。

## User Stories

1. 作为运行 `2010–2026` 16 年全史回补的个人量化工作站用户，我希望 `fin_earnings_events` 的业绩预告（`forecast_vip`）和业绩快报（`express_vip`）在超长区间下主动按半年/按年分片拉取，以便永不撞上 Tushare 未文档化的 `offset > 100,000` 网关校验红线。
2. 作为依赖历史审计意见识别财务排雷信号的量化研究者，我希望 `fina_audit_vip` 脱离静默吞错封装并纳入区间分片与自动二分，以便在权限不足之外遇到超时或分页异常时能自动自愈或显式报错，绝不静默丢失整段历史审计意见。
3. 作为使用股东户数筹码因子的研究者，我希望 `corp_holder_count_events` 在拉取 16 年历史时按 15 只股票批量 `ts_code` 单页提取（含退市股与北交所历史老代码别名），以便将全史采集时间压缩至数分钟并彻底消除多页 `offset` 乱序跳行风险。
4. 作为运行每日晚间/盘前增量波次的工作站用户，我希望 `corp_holder_count_events` 在日常短回看窗口（不超过 30 天）继续走全市场日期区间单页查询，以便保持极低请求数而不退化为全市场股票遍历。
5. 作为在极端高频披露股票批次上拉取 `stk_holdernumber` 的系统，我希望当单批 15 只股票的返回行数接近官方 `3,000` 行单页上限时自动二分股票列表重拉，以便保证零截断且单只股票仍保留 fail-closed 保护。
6. 作为使用重要股东增减持事件因子的研究者，我希望 `corp_insider_trade_events`（`stk_holdertrade`）按 30 天月度窗口切片并在异常时自动二分，以便单次请求控制在单页内完成、避免 16 年整段触发 30 秒服务端超时或跨页重复重拉。
7. 作为回测回购事件驱动策略的研究者，我希望 `corp_repurchase_events`（`repurchase`）按 90 天季度窗口切片并声明官方 `2,000` 行页宽，以便消除单年 1.3 万行反复换档重拉带来的数十分钟浪费。
8. 作为使用限售股解禁压力因子的研究者，我希望 `corp_share_unlock_events`（`share_float`）在 16 年历史冷启动时以 30 天窗口配合显式单页 `limit=6000` 和递归二分运行，以便请求数从 6,198 次降至约 220 次且绝不触发 `offset=3,000` 翻页损坏错误。
9. 作为未来继续跨年累积历史数据的长期用户，我希望公共区间拉取通道在任何接口遇到 `offset` 校验失败、`PaginationCorruptionError` 或 `SOURCE_TIMEOUT` / `NetworkError(timeout=True)` 超时时自动把当前区间一分为二递归重拉，以便即便未来某单年事件量暴涨也能自动自愈。
10. 作为保障数据湖完整性的开发者，我希望自动二分退化到单日窗口仍失败时严格 fail-closed 向上抛错，以便绝不掩盖真实的服务端宕机、鉴权失效或单日数据损坏。
11. 作为回补 `2010–2015` 早期 A 股日线行情的用户，我希望 `eq_bars_daily` 在同一次引导会话中仅拉取一次 `namechange` 全表并在内存复用，以便避免连续 6 个历史年份重复请求全量更名记录。
12. 作为拥有代理付费档（或官方高积分档）权限的工作站用户，我希望通过 `TUSHARE_RATE_LIMIT_PROFILE` 环境变量或 `ditto data bootstrap --rate-limit-profile paid` 直接在标准 CLI 中启用付费限流档位，以便淘汰临时脚本并将全史回补耗时从两天缩短至半天内。
13. 作为未设置任何额外限流参数的默认用户，我希望 `ditto data bootstrap` 与 `ditto data wave` 默认沿用 `"free"` 限流档位且命令行参数优先级高于环境变量，以便现有运维脚本与自动化测试零破坏兼容。
14. 作为已经完成前 9 张表 / 75 个分区全史落盘的本机操作者，我希望本次修复上线后重新执行标准 `ditto data bootstrap --start-year 2010 --end-year 2026 --rate-limit-profile paid` 时能直接读取既有断点跳过已完成分区，无缝续跑剩余 18 张表并通过最终 `ditto data doctor` 校验。

## Implementation Decisions

### 1. 公共区间分片与故障自动二分底座（`ditto_data.ingestion.fetchers` 与 `ditto_data.sources.tushare.utils.pagination`）

- **补齐官方页宽契约**：在分页契约注册表中补全 `stk_holdernumber`（`3000`，doc_id=166）、`stk_holdertrade`（`3000`，doc_id=175）与 `repurchase`（`2000`，doc_id=124），确保 `resolve_page_size` 不再对这三个接口回落到未定档默认值，并继续保留 `share_float` 在 `NO_OFFSET_ENDPOINTS` 中。
- **升级统一区间查询函数 `_query_range_with_bisection`**：
  - 增加可选参数 `max_window_days: int | None = None`；当传入且请求日期跨度超过该阈值时，先按连续不重叠子窗口 `[cur, min(cur + max_window_days - 1, end_date)]` 顺序切片，每个子窗口独立执行拉取与故障二分，最后纵向合并；当请求跨度不超过 `max_window_days`（例如日常 7 天波次）时直接单窗执行，零额外调用。
  - 在单个子窗口的拉取路径上，将自动二分触发异常从单一 `PaginationCorruptionError` 扩展为三类可切片自愈故障：
    1. `PaginationCorruptionError`（跨页重复或回显）；
    2. `SourceFetchError` 且错误消息明确指向 `offset` 参数校验失败（如包含 `offset` 与 `参数校验失败` 特征）；
    3. 上游查询超时（`SourceFetchError(failure_code="SOURCE_TIMEOUT")`、`NetworkError(timeout=True)` 或 `TimeoutError`，超宽区间引发的服务端扫描超时）。
  - 鉴权错误（`SourceAuthenticationError`）、权限拒绝（`is_permission_denied_error`）与限流错误（`SourceRateLimitError`）绝不触发无效二分，严格按既有 fail-closed / 权限传播策略直接上抛。
  - 当子窗口已收缩至单日（`win_start >= win_end`）仍失败时不再二分，严格向上抛错。

### 2. 八个目标接口的「单页优先」定向策略（`ditto_data.ingestion.fetchers` 与 `ditto_data.services.lake_runtime`）

- **`fin_earnings_events`（业绩预告 / 快报 / 审计意见）**：
  - `forecast_vip` 调用 `_query_range_with_bisection(..., max_window_days=180)`（实测半年约 2,500 行，低于 `3,500` 单页上限）；
  - `express_vip` 调用 `_query_range_with_bisection(..., max_window_days=365)`；
  - `fina_audit_vip` 脱离 `_safe_query` 改走 `_query_range_with_bisection(..., max_window_days=365)`；仅当捕获到 `is_permission_denied_error` 时按 15000 积分辅助字段口径降级返回空结果（记录告警），其他网络/分页/超时故障严格走自动二分与 fail-closed，彻底消除静默丢数。
- **`corp_holder_count_events`（`stk_holdernumber`）**：
  - 在 `fetch_smart_holder_window` 中按回看跨度自动分流：
    - **短窗（`lookback_days <= 30`，覆盖日常波次与补跑）**：沿用日期区间拉取，并叠加 `offset`/超时自动二分；
    - **长窗（`lookback_days > 30`，覆盖多月/16 年全史引导）**：从 `ReferenceReaderPort` 收集全量股票 `ts_code`（含退市股）并合并 `list_alias_map(source="tushare")` 中指向有效股票的历史老代码别名（确保北交所更名前历史不漏），按每批 `15` 个代码逗号拼接调用单页 `limit=3000` 查询；若某批返回行数 `>= 2800`（接近单页上限）且批次代码数 `> 1`，递归将代码列表一分为二重拉；若单只股票仍达上限则回退到该单股的日期区间二分，最终统一经既有别名归一化、主键清洗与去重落盘。
- **`corp_insider_trade_events`（`stk_holdertrade`）**：
  - 在 `fetch_smart_holder_window` 中接入 30 天（月度）主动日期切片，并在每个月度窗口内叠加 `offset` 超限 / 超时 / `PaginationCorruptionError` 自动二分，同时保留既有的 `DEFAULT_PROVIDER_PAGE_CAPS` 满页二分守卫与完整主键清洗逻辑。
- **`corp_repurchase_events`（`repurchase`）**：
  - `fetch_smart_repurchase_range` 调用 `_query_range_with_bisection(..., max_window_days=90)`，将每次查询压回季度级别，消除按年 7 页换档重拉。
- **`corp_share_unlock_events`（`share_float`）**：
  - `_fetch_share_float_window_bisect` 向 `TushareClient.query` 显式传入单页参数 `limit=6000`（触发 `TushareClient` 的单页直通语义，完全绕过 `offset` 翻页循环），保留既有 `>= 5500` 行递归二分与单日 `>= 8800` 行 L3 告警不变；
  - `_fetch_share_float_bootstrap` 的历史段 `hist` 统一传入 `ShareFloatFetchOptions(chunk_days=30, max_ann_date=full_end)`，与 `upcoming` 保持一致的 30 天切片 + 递归二分策略。
- **`eq_bars_daily`（`namechange` Tier-3 ST 缓存）**：
  - 在 `ditto_data.ingestion.fetchers` 的 ST 回退模块中增加以 `TushareClient` 实例为键的线程安全 `WeakKeyDictionary` 缓存（与同层 `sw_daily` 缓存生命周期完全一致），非空查询结果在同一次引导或波次客户端内复用；仅缓存非空帧以免将偶发失败固化。

### 3. CLI 限流档位配置透传（`ditto_application.processes.ingestion` 与 `ditto_apps.cli.commands.data`）

- 在 `LakeCliCredentials` 数据类中新增可选字段 `rate_limit_profile: str | None = None`，由 `_build_source_settings` 在非空时透传给 `DataSourceSettings(rate_limit_profile=...)`（为空时保持 `DataSourceSettings` 默认值 `"free"`）。
- 在数据湖 CLI 凭据解析函数中默认读取环境变量 `TUSHARE_RATE_LIMIT_PROFILE`（去首尾空白，空串视为 `None`），同时为 `ditto data bootstrap` 与 `ditto data wave` 增加可选选项 `--rate-limit-profile`（命令行显式传参优先于环境变量）；非法档位值沿用 `TushareClient` 既有的 `SourceConfigurationError` fail-closed 拦截。

## Testing Decisions

- **好测试的标准**：只通过模块公开契约与高层入口断言外部可观测行为（实际发出的请求窗口/批量参数、单页 `limit` 语义、异常注入后的自愈结果与行数守恒、fail-closed 边界与 CLI 装配结果），不绑死私有辅助函数名或内部调用顺序。
- **复用既有 2 处最高层接缝（零新增接缝）**：
  1. **接缝 1：数据湖引导与域采集器公开入口（`ditto_data`）**
     - 通过 `build_lake_bootstrap_fetchers`、域采集器公开函数（`fetch_equity_earnings_events_range`、`fetch_smart_holder_window`、`fetch_smart_repurchase_range`、`fetch_smart_share_float_range`、`fetch_equity_daily_dates`）及 `resolve_page_size`，配合真实临时 `ReferenceStore` / `LakeCatalogStore` 和可录参/注错的 `TushareClient` 测试替身（覆盖 `isinstance(client, TushareClient)` 真实分支）：
       - 断言 16 年跨度下各接口实际窗口跨度与批量参数完全符合“单页优先”契约（`forecast_vip` ≤180 天、`express_vip`/`fina_audit_vip` ≤365 天、`repurchase` ≤90 天、`stk_holdertrade` ≤30 天、`stk_holdernumber` 长窗按 15 股批量 `ts_code` 含别名且短窗 ≤30 天走日期窗、`share_float` 历史引导 `chunk_days=30` 且传 `limit=6000` 单页）；
       - 注入 `SourceFetchError("参数校验失败, offset")`、`SourceFetchError(failure_code="SOURCE_TIMEOUT")` / `NetworkError(timeout=True)`、`PaginationCorruptionError` 与满页响应（`share_float >= 5500`、`stk_holdernumber >= 2800`），断言自动二分后结果无损合并去重、单日/单股极限仍 fail-closed，且 `fina_audit_vip` 非权限错误不再静默返空；
       - 断言 `eq_bars_daily` 跨多个 `<2016` 年份拉取时 `namechange` 仅调用 1 次，且 `resolve_page_size` 对 `stk_holdernumber`/`stk_holdertrade`/`repurchase` 返回官方上限。
  2. **接缝 2：CLI 命令入口装配（`ditto_apps`）**
     - 通过 Typer `CliRunner` 调用 `ditto data bootstrap` 与 `ditto data wave`，验证 `TUSHARE_RATE_LIMIT_PROFILE` 环境变量、`--rate-limit-profile` 命令行选项以及两者同时设置时的优先级（CLI > 环境变量 > 默认 `"free"`），确认最终装配出的 `DataSourceSettings.rate_limit_profile` 精确匹配。
- **先例参考**：复用 `test_lake_v2_fetch_windows_unit.py`、`test_lake_v2_fetchers_coverage_unit.py`、`test_holder_trade_stage_and_pk_unit.py`、`test_client_unit.py`、`test_cli_data_root.py` 与 `test_fresh_bootstrap_unit.py`。

## Out of Scope

- 不修改任何 Parquet 表名、列 schema、OpenAPI 契约、前端代码或 SQLite 迁移版本。
- 不新增生产第三方 Python 依赖包。
- 不重刷本机已完成并校验通过的前 9 张表 / 75 个全史分区（`idx_bars_daily`、`idx_valuation_daily`、`fut_index_basis_daily`、`idx_constituent_weights_monthly`、`ref_industry_membership_intervals`、`corp_dividend_events`、`etf_dividend_events`、`fin_statements_pit`、`fin_metrics_ttm`）。
- 不调整 Tushare 代理并发上限（保持既有进程级 8 并发与 2 通道约束，避免触碰代理 10 线程硬限）。

## Further Notes

- **2026-12-21 实机探针基准留证（`https://t.xiaodefa.top/`，`paid` 档）**：
  - `forecast_vip`：`offset=100,000` 正常、`offset=101,500` 返回 `SourceFetchError: 参数校验失败, offset`；单年（2024）仅 `5,176` 行 / `3.27s`。
  - `fina_audit_vip`：16 年 `offset=50,000` 有数据；单年（2024）`6,091` 行 / `3.82s`，显著快于 `period="20241231"`（`5,879` 行 / `16.32s`）。
  - `stk_holdernumber`：单月（2024-01）`2,887` 行 / `6.32s` 与单季（2024 Q1）`10,674` 行 / `25.59s` 均触发跨页重复重拉；15 股批量 `ts_code` 查 16 年全史仅 `2,189` 行（`15/15` 全中）/ `2.64s` / 单页零重复。
  - `stk_holdertrade`：16 年整段查 `offset=10,000` 超过 30 秒超时；单季（2024 Q1）`4,772` 行 / `15.01s` 触发跨页重复重拉；单月（2024-01）`1,317` 行 / `2.61s` 单页零重复。
  - `repurchase`：单年（2024）`13,410` 行耗时 `47.39s`（多页换档重拉）。
  - `share_float`：30 天（2024-01）不带 `limit` 在 `offset=3,000` 直接抛 `PaginationCorruptionError`；显式 `limit=6000` 单页仅 `0.66s` 返回 `6,000` 行干净触发二分。
- **上线与续跑衔接**：本票 PR 合并后刷新本机 release，直接用标准 `ditto data bootstrap --start-year 2010 --end-year 2026 --rate-limit-profile paid --data-root ... --state-root ...` 读取既有 `catalog/bootstrap_v2_checkpoint.json` 无缝续跑剩余 18 张表，并在全部完成后运行 `ditto data doctor` 终验核销。
