# local-219 · Phase G3：Pre-`v0.1.0` `/api/v1` 接口契约一次性净化（44 个零消费端点清退、Google AIP-140 量纲统一、URL 资源树去版本化、RFC 9457 错误明细与统一 `Idempotency-Key`）

- 本地 ID：`local-219`
- 状态：`in-review`（G3A/G3B/G3C 及三轴评审修复已全部完成，准备合入 `main`；待维护者最终确认后统一执行本机服务发布与升级）
- 标签：`in-review`
- 负责人：Antigravity（`feat/local-219-phase-g3`）
- 父票：无（全栈命名、Schema、API 与架构治理 Phase G3，卡在 `v0.1.0` 首次打 Tag 与 [local-202](local-202.md) `Stage S2` 前端大重构之前）
- 权威规范：[全栈命名、Schema、API 与深模块规范](../../architecture/naming-schema-and-api-standards.md) · [OpenAPI 契约与兼容性](../../../contracts/openapi/README.md)
- 关联：[contracts/AGENTS.md](../../../contracts/AGENTS.md) · [local-218](local-218.md)（上游，已于 PR #85 `f720cbe7a` 合入） · [local-202](local-202.md)（下游 `Stage S2`） · [local-203](local-203.md) · [local-204](local-204.md)
- Blocked by：无（前置 [local-218](local-218.md) 代码已于 PR #85 `f720cbe7a` 合入 `main`）
- 创建：2026-12-19 · 更新：2026-12-21（G3A/G3B/G3C 实现、永久守门测试与三轴评审修复完成，准备合入）
- GitHub 同步：无

## Problem Statement

在 `v0.1.0` 首个外部版本尚未打 Tag（`compatibility-policy.json` 中 `"previous": []`）的最后上线前演进窗口内，对 `contracts/openapi/v1.json` 全部 217 条路径、255 个操作与 901 个 Schema 的逐项源码审计揭示了六类严重违背 REST / Google AIP / RFC 9457 最佳实践的契约缺陷。若不在 `Stage S2/S3` 重写全站 17 个前端页面之前先行定型，前端重构将不得不适配一套混乱的旧接口并在未来面临高昂的 `/api/v2` 兼容包袱：

1. **同一契约内 `*_pct` `0..1` vs `0..100` 100 倍量纲碰撞（高危正确性陷阱）**：策略配置 DTO 在相邻两行同时定义 `0..100` 的 `breadth_min_pct` 与 `0..1` 的 `trailing_stop_pct`；实时行情接口 `change_pct` 返回 `0..100` 而自选行情接口同名 `change_pct` 返回 `0..1`（迫使前端同一组件内相隔 20 行一处直出、一处乘 100，或手动除 100 防炸仓）；单仓风控响应甚至同时返回 `risk_1r_pct`（`0..1`）和 `risk_1r_percent`（`0..100`）。
2. **44 个零消费僵尸/旧代端点（占全量 API 的 17.3%）与前端 2,590 行僵尸类型树**：OpenAPI 快照中仍暴露着全栈零消费的旧 v1 策略接口、大宗商品/外汇单表接口、旧数据编目/血缘接口、旧回测重放证明接口与旧因子评估运行接口，甚至导致组合对比适配器误调旧 `/api/v1/strategies` 与已废除的 `canonical:` 快照号；同时前端残留 2,590 行无人引用的 `src/types/*` 以及未使用的 `preserveExactJson` 和 0 端点的 SSE 传输生成物。
3. **单进程根路径 `GET /` 违反自身契约与 422 字段级报错丢失**：`GET /` 在 OpenAPI 中声明返回 `200 application/json`，但单进程生产模式下被静态 Web 中间件拦截返回 `text/html`；后端参数校验异常处理器构造了字段级错误却在响应中丢弃，恒返回笼统 `"Invalid request parameters"`，导致前端校验错误解析成死代码；中间件每响应注入的 `X-Request-ID` / `X-Trace-ID` 亦未在 OpenAPI 声明。
4. **URL 版本套娃、单复数资源树分裂与动作/状态码失范**：`/api/v1` 内部嵌套 `/api/v1/strategies/v3/specs/*` 与 `STRATEGY_V3_*` 错误码；`/api/v1/market/*`（单数 22 操作）与 `/api/v1/markets/*`（复数 13 操作）并存；手工账户在同一个路由文件内分裂成 `/manual/accounts`、`/portfolio/manual-accounts`、`/portfolio/accounts` 三套前缀；`/portfolio/review` 与 `/portfolio/reviews` 单复数并存；非写入预演动作存在 `:preview`、`/preview`、`-preview`、`-previews` 四种不同 URL 写法；简单单标的读取滥用 `POST`，15 个 `DELETE` 返回 6 种不同包装体，异步冷启动返回 `200` 而非 `202`，写幂等键分裂在 5 个 HTTP Header 与 7 个 JSON Body 字段之间。
5. **9 种证券/基准标识符混乱与供应商 `ts_code` 外泄**：请求与响应混用 `instrument_id`、`ts_code`（泄漏进 31 个 HTTP DTO）、`ticker`、`standard_ticker`、`symbol`、`instrument_code`、`symbol_or_id`，以及类型互相冲突的 5 种基准字段名（`benchmark_id` 在一处为 `string`、另一处为 `integer`）。
6. **6 种分裂的 PIT 时钟传参与 DTO 命名噪音**：全站 255 个操作中仅 13 个完整接收 `QueryClock(as_of_date, phase)`，30 个 PIT 敏感接口漏掉 `phase`，2 个拼错为 `asof`，8 个仍传旧 `knowledge_cutoff` 三元组，多处指标/复盘接口完全漏掉信息截止参数，83.5% 的响应未填充 `read_semantics`；请求 DTO 混用 5 种后缀（`*Body`/`*Request`/`*RequestBody`/`*Query`/`*QueryBody`），8 个 `APIResponse[tuple[...]]` 生成了 10 连下划线的 `APIResponse_tuple_*__________` 畸形 Schema 名。

## Solution

充分利用 [contracts/openapi/README.md](../../../contracts/openapi/README.md#prelaunch-workstation-api-changes) 已批准的 **`v0.1.0` 发版前跨栈同提交原地契约演进权限**，在 `integrator-lease` 单写者保护下分 **3 个原子契约子批次（`G3A → G3B → G3C`）** 一次性将 `/api/v1` 打磨至 Google AIP + RFC 9457 工业级水准，为下游 `Stage S2/S3` 前端重构提供干净稳定的终局契约：

1. **清退 44 个零消费端点、前端僵尸类型树与死传输代码，修复 `GET /` 契约冲突（`G3A`）**：修复组合对比误调旧策略接口后，一次性下线全部 44 个零消费 `/api/v1/*` 路由及对应孤儿 DTO（契约表面精简 ~17%），同步删除前端 2,590 行僵尸 `src/types/*`、旧 v1 策略前端适配器及零消费者的 `preserveExactJson`/SSE 传输桩；从公开 OpenAPI 移除根 `GET /`（状态元数据统一归入 `/api/v1/system/status`），消除单进程静态托管媒体类型冲突。
2. **Google AIP-140/141 全接口量纲后缀统一、证券/基准身份归一与 DTO 命名清洗（`G3B`）**：全契约彻底消灭 `*_pct` `0..1` vs `0..100` 混用——所有金融比例/涨跌幅/费率/权重一律按 `0..1` 小数传输并命名为 `*_rate` / `*_ratio` / `*_weight` / `*_yield` / `*_margin`（基点 `*_bps`、百分点差 `*_pp`、`progress_pct` 仅限 `0..100` 任务进度）；全接口淘汰 `ts_code` / `standard_ticker` / `instrument_code` 外泄，统一为 `instrument_id: int` + `ticker: str` 与 `benchmark_code: str`；请求体 DTO 统一为 `*Request`、响应体统一为 `*Response`（清除全部 `V2`/`V3` 后缀与 `APIResponse[tuple[...]]` 十连下划线泛型名）。
3. **URL 资源树正交去版本化、统一 `QueryClock`、RFC 9457 `422` 错误明细与 HTTP `Idempotency-Key` 头（`G3C`）**：将 `/api/v1/strategies/v3/specs/*` 折叠正名为 `/api/v1/strategies/*`、策略组合正名为 `/api/v1/strategy-portfolios/*`；合并 `/market` + `/markets` 为 `/markets/*`，合并手工账户三前缀与复盘单复数路径；统一预演动作为 `/.../preview`、简单单标的读取改 `GET`、创建返 `201`、异步冷启动返 `202`、删除统一 `APIResponse[DeleteReceipt]`；为全部 PIT 敏感读取补齐 `QueryClockParams(as_of_date, phase)` 与非空 `read_semantics`；将写幂等统一收敛至 HTTP `Idempotency-Key` 请求头；升级 `ErrorResponse` 兼容 **RFC 9457** `422` JSON Pointer `errors: [{pointer, code, detail}]` 列表并声明 `X-Request-ID` / `X-Trace-ID` 响应头，打通前端表单/API 字段级精确中文错误提示。

## User Stories

1. 作为消费 API 的前端开发者与外部研究脚本作者，我希望看到任何以 `_rate`、`_ratio`、`_weight`、`_yield` 结尾的字段都 100% 确定它是 `0..1` 小数（看到 `_bps` 确定是万分之一、看到 `_pp` 确定是百分点差），再也不会在同一 DTO 或相邻行情接口踩中 `0..1` vs `0..100` 的 100 倍炸仓陷阱。
2. 作为在单进程 `ditto serve` 模式下运行工作站的用户，我希望访问根路径 `/` 渲染 Web 应用首页、访问 `/api/v1/system/status`、`/healthz`、`/readyz` 获取结构化 JSON 状态，OpenAPI 声明与真实运行响应媒体类型 100% 一致，零 `API_CONTRACT_MISMATCH`。
3. 作为浏览 OpenAPI 文档与生成前端 Schema 的开发者，我希望契约中只保留真实在用的活跃端点与类型（清退 44 个零消费历史残留端点与 2,590 行前端僵尸类型），使生成类型体积更小、语义唯一且组合对比等页面不再误调废弃的 v1 策略接口。
4. 作为调用 REST 接口的开发者，我希望 URL 树遵循单一顶层 `/api/v1` 与直观的 9 大正交资源域（`/today`、`/markets`、`/instruments`、`/research`、`/strategies`、`/strategy-portfolios`、`/backtests`、`/portfolio`、`/system`），不再猜测某个市场接口究竟在 `/market` 还是 `/markets`、手工账户接口究竟在 `/manual/accounts` 还是 `/portfolio/manual-accounts`、策略接口为什么要写 `/api/v1/strategies/v3/specs`。
5. 作为传递或读取证券标的与基准指数的调用方，我希望全站所有接口统一使用 `instrument_id: int` + `ticker: str`（如 `"600519.SH"`）和 `benchmark_code: str`（如 `"000300.SH"`），不再面对 9 种不同参数名或上游供应商专有列名 `ts_code`。
6. 作为使用全局 `QueryClock` 进行历史时间旅行与盲测复盘的用户，我希望所有历史行情、技术指标、资金画像、基本面、组合风险、信号模拟与复盘接口都统一接收 `(as_of_date, phase)` 并在响应信封中标明 `read_semantics`，彻底杜绝切换历史时钟后部分子面板遗漏 `phase` 或截止日造成的界面信息越界。
7. 作为在策略工作室、手工记账或选股器提交表单参数出错的用户，我希望后端 `422` 响应在 `ErrorResponse.errors` 中返回遵循 RFC 9457 JSON Pointer（如 `#/allocation/max_single_weight`）的逐字段错误码与说明，使前端传输层直接定位并高亮具体出错字段而非仅弹出“请求参数无效”。
8. 作为执行手工账本记账、交割单导入、信号分笔确认、Paper 下单或回测触发的用户，我希望所有写操作统一通过标准 HTTP `Idempotency-Key` 请求头保障网络重试幂等，不再混用请求头与五花八门的请求体幂等字段。
9. 作为调用资源创建、异步任务与删除接口的前端适配器，我希望同步创建统一返回 `201`、异步后台任务（含全量历史冷启动与回测）统一返回 `202`、删除操作统一返回 `200 APIResponse[DeleteReceipt]`，消除 6 套重复的删除包装 DTO。
10. 作为排查跨栈请求故障的运维者，我希望每个 HTTP 响应（含错误响应）声明并透传 `X-Request-ID` 与 `X-Trace-ID`，且前端 `ApiError` 自动捕获该追踪号供界面错误提示一键复制排障。

## Implementation Decisions

### 1. 44 个零消费端点与跨栈僵尸代码清退清单（`G3A`）

- **先修活消费者再删旧路由**：将前端组合对比与策略下拉选择器中仅存的 2 处旧 `/api/v1/strategies` / `/versions` 调用切换至 5 积木策略列表接口（绑定 `lake_generation_id` 替代废弃的 `canonical:` 快照前缀），随后整文件下线旧 `routes/strategy.py`（9 个操作）。
- **清退零消费路由与死模块**：
  - 整文件移除：`commodity.py`（`/commodity/bars`）、`fx.py`（`/fx/bars`）、`datasets.py`（`/datasets/coverage`）、`source.py`（`/source/{source}/{dataset}`）、`research_factor_evaluation_routes.py`（3 个未接线的旧因子评估运行路由）；
  - 精简局部未接线端点：`backtest_query_routes.py` 中 8 个零消费 `lineage/*` 与 `replay/*` 端点及 `backtest_run_routes.py` 中零消费 `/resume`；`ingestion.py` 中被 `/system/data-health` 取代的 7 个旧 `catalog/*`/`dq-summary`/`history`/`status` 端点（保留活跃的 `close-readiness`）；`capital.py` 中 4 个被 `/capital/profile` 取代的单表 GET 端点；`fundamental.py` 中 5 个零消费单表端点（保留活跃的 `indicators`）；`market.py` 中被 `/chart` 取代的 `POST /market/bars`；`metadata.py` 中零消费 `/metadata/industries`；`universe.py` 中零消费单条详情与历史解析端点；
  - 同步清理孤儿 MSW mock handler、删除前端 `apps/web/src/types/`（10 个僵尸文件 2,590 行）与旧 v1 `features/strategy/{api/strategies.ts, api/mappers.ts, hooks/use-strategies.ts, hooks/use-strategy-versions.ts}`，以及 `transport.ts` / `generate_web_schema.py` / `redocly-sse.cjs` 中零消费者的 `preserveExactJson` 与 SSE 生成桩；
  - 将 `GET /` 移出公开 OpenAPI（仅保留静态 SPA 入口回退；API 状态信息统一由 `GET /api/v1/system/status` 提供，`/healthz` 与 `/readyz` 补打 `tags=["system"]`，非调试导出时隐藏空 `"debug"` tag）。

### 2. Google AIP-140 量纲后缀、身份字段与 DTO 命名契约（`G3B`）

- **比例与金融数值 Wire 契约**：
  - 统一将 `LiveQuoteItemResponse.change_pct`（原 `0..100`）与 `WatchlistQuoteItemResponse.change_pct`（原 `0..1`）及各处 `pct_change` 收敛为 **`change_rate: float`**（**统一 `0..1` 小数**）；
  - 统一将 `RegimeExitBlock` 中的 `breadth_min_pct`（原 `0..100`）改为 **`breadth_min_ratio: float | None`**（**`0..1` 小数**，`ge=0.0, le=1.0`），`trailing_stop_pct` 改为 **`trailing_stop_rate: float | None`**（`0..1`）；
  - 将 `limit_pct` / `price_limit_pct` 改为 `price_limit_rate`（`0..1`）；`risk_pct` / `single_risk_1r_budget_pct` / `risk_1r_pct` 统一为 `*_rate` / `*_ratio`（`0..1`），删除重复的 `risk_1r_percent`；回测、风险与归因响应中的年化收益、最大回撤、换手率、权重、胜率等全部统一为 `0..1` 小数（`annual_return_rate`、`max_drawdown_rate`、`annual_turnover_rate`、`*_weight`），仅 `progress_pct` 保留 `0..100` 进度值；
  - `SignalPlan` 与单仓 `1R` 风控请求/响应中的委托价、止损价、目标价与 `1R` 金额统一采用定点十进制字符串（消除同一模块内 `string` 与 `float` 混用），并禁止在严格 DTO 中残留无类型 `dict[str, object]`（为 `OrderDraftBatch` 补齐强类型子 Schema）。
- **证券与基准身份统一**：
  - 将 31 个响应/请求 DTO 中的 `ts_code` 以及 `standard_ticker`、`instrument_code`、`symbol_or_id` 统一规范化为 **`instrument_id: int`** + **`ticker: str`**（批量请求统一 `instrument_ids: list[int]` 或 `tickers: list[str]`）；
  - 将 5 种分裂的基准字段（含类型冲突的 `benchmark_id`）统一为 **`benchmark_code: str`**（可选附加 `benchmark_instrument_id: int | None`）；日期区间参数统一为 `start_date` / `end_date`（修正 `start`/`end` 与 `date_start`/`date_end` 倒装）。
- **DTO 与泛型容器命名统一**：
  - 请求体模型统一将 `*Body` / `*RequestBody` / `*QueryBody` 重命名为 **`*Request`**（去 `V2`/`V3` 后缀，如 `CreateStrategyV3Body -> CreateStrategyRequest`、`RunScreenerV2Body -> RunScreenerRequest`）；
  - 响应模型统一为 **`*Response`**（`StrategyV3Response -> StrategySpecResponse`，枚举去除 `*DTO` 后缀）；将 8 处 `APIResponse[tuple[T, ...]]` 全部改为 `APIResponse[list[T]]`，彻底消灭 `APIResponse_tuple_*__________`。

### 3. 正交 URL 资源树、`QueryClock`、RFC 9457 错误信封与统一 `Idempotency-Key`（`G3C`）

- **正交 URL 资源树映射**：
  - `/api/v1/strategies/v3/specs/*` → **`/api/v1/strategies/*`**（`operationId`: `strategies_*`；错误码 `STRATEGY_V3_* -> STRATEGY_*`、`SCREENER_V2_* -> SCREENER_*`、`SIGNALS_V2_* -> SIGNALS_*`）；
  - `/api/v1/strategies/v3/portfolios/*` → **`/api/v1/strategy-portfolios/*`**（`operationId`: `strategy_portfolios_*`）；
  - `/api/v1/market/*` + `/api/v1/markets/*` 合并收敛：市场全景/行业/ETF/选股/自选/日历/实时脉冲统一归入 **`/api/v1/markets/*`**（如 `/api/v1/markets/watchlist/{items,quotes}`），单标的详情/K线/指标/风险画像/双时态上下文统一归入 **`/api/v1/instruments/{instrument_id}/*`**（同时涵盖原 `/metadata/instruments/*` 与 `/technical-analysis/*`）；
  - 手工与模拟账户统一层级：手工账户三套分裂前缀统一收敛至 **`/api/v1/portfolio/accounts/{account_id}/*`**（冲正预演 `reversals:preview` 统一为 `POST .../reversals/preview`，交割单预演 `POST .../statement-imports/preview`，快照对账 `POST .../snapshot-reconciliations`）；`/portfolio/review/*` 与 `/portfolio/reviews` 统一收敛至 **`/api/v1/portfolio/reviews/*`**；`/api/v1/status` 归位 **`/api/v1/system/status`**，系统动作统一归入 **`/api/v1/system/actions/*`**（含 `bootstrap` 返回 `202 Accepted`）；
  - 有界单标的读取（如单标的 K 线、ETF 净值、指标序列、资金画像）改为标准 `GET` 查询参数接口；所有 `DELETE` 路由统一返回 `200` + `APIResponse[DeleteReceipt]`（删除 6 套一次性 Delete 包装类）；全部 `operationId` 对齐 `<tag>_<verb>_<resource>`。
- **全量 PIT `QueryClock` 覆盖**：
  - 淘汰 `asof` 与旧三元组 `as_of + knowledge_cutoff + publication_cutoff`，统一注入 `QueryClockParams(as_of_date: date, phase: QueryPhase = "POST_CLOSE")`，为此前遗漏 `phase` 或 `as_of_date` 的 30+ 个指标、风险、信号试算、基本面、资金与复盘端点补齐双时相时钟，并强制所有只读路由显式填写 `APIResponse.read_semantics`。
- **RFC 9457 兼容 `ErrorResponse` 与统一 HTTP `Idempotency-Key`**：

  ```python
  # Decision contract shape for RFC-9457-compatible structured validation & domain errors
  class ValidationFieldError(BaseModel):
      pointer: str   # RFC 6901 JSON Pointer, e.g. "#/allocation/max_single_weight" or "query.as_of_date"
      code: str      # e.g. "OUT_OF_RANGE", "MISSING_FIELD", "INVALID_FORMAT"
      detail: str    # Human-readable message

  class ErrorResponse(BaseModel):
      success: Literal[False] = False
      status_code: int
      error: str
      error_code: str                                # Always populated SCREAMING_SNAKE_CASE
      detail: str
      errors: list[ValidationFieldError] = ()        # Populated on 422 validation failures
      details: dict[str, JsonValue] | None = None
      request_id: str | None = None
      trace_id: str | None = None
      timestamp: datetime
  ```

  - 修复中间件 5 个异常处理器的不一致性：确保 `DataError`、`DittoError`、`HTTPException`、`RequestValidationError` 100% 产出 `SCREAMING_SNAKE_CASE` `error_code`、保留结构化 `details` 与 `422` `errors` JSON Pointer 列表，`RateLimitError(429)` 真实写入 `Retry-After` 头；在 OpenAPI 标准响应头声明 `X-Request-ID` 与 `X-Trace-ID`，并在前端 `transport.ts` 解析 `errors` 与追踪头；
  - 将手工账本记账/冲正/导入、信号分笔确认/撤回、Paper 订单与回测运行触发的幂等键统一收敛至标准 HTTP 请求头 **`Idempotency-Key`**（移除散落在各请求体 JSON 内的 `idempotency_key` 字段）。

### 4. 单写者契约流水线与 `approved-breaks.yaml` 核销纪律

每个子批次均须在持有 `integrator-lease` 下严格按 `ditto-contract-pipeline` 顺序同提交交付：修改 FastAPI 路由与 DTO → 无副作用导出 `contracts/openapi/v1.json` → 登记当批精确 `(rule_id, fingerprint)` 至 `contracts/openapi/approved-breaks.yaml`（并在下一紧随批次清空已消费条目）→ 生成 `schema.d.ts` 与 `operation-contracts.ts` → 同批更新 `apps/web` 传输层、适配器、MSW 桩与视图调用方。

## Testing Decisions

- **好测试的标准**：在真实生成的 OpenAPI 快照、运行时契约校验传输层与全栈生产构建进程上验证跨栈一致性、量纲精确性与错误恢复，禁止用脱离 `v1.json` 的手工假 JSON 掩盖契约漂移。
- **复用高层验收接缝**：
  - **接缝 2（跨栈 OpenAPI 契约与一致性接缝 — 本票核心接缝）**：
    - `task check-contract` 全套门禁（导出字节级零 diff、Redocly `recommended-strict` 0 error、`oasdiff` 与 `approved-breaks.yaml` 100% 精确配对核销、`test_openapi_conformance.py`、`test_validation_error_compatibility.py`、`cohort-compatibility-check`）；
    - 新增静态契约不变量单测 `test_openapi_naming_and_aip140_standards.py`：机器扫描 `contracts/openapi/v1.json` 断言 ① 0 条路径含 `/v2/` 或 `/v3/`；② 0 个 Schema 名含 `V2`/`V3`、`Body`、`APIResponse_tuple_` 或泄露 `ts_code`；③ 除 `progress_pct` 外 0 个字段以 `_pct` 结尾；④ 全部操作均携带合法 `<tag>_*` `operationId` 与非空 `tags`；⑤ `422` 响应真实返回非空 `errors[{pointer, code, detail}]` 且响应头携带 `X-Request-ID`/`X-Trace-ID`。
  - **接缝 3（监督式 Playwright 全栈 17 路由 E2E 接缝）**：在单进程静态 Web 托管模式（`ditto serve --web-dist`）下验证 `/` 返回 HTML、全站 17 条路由在新 `/api/v1` 路径与 `0..1` `*_rate` 量纲下 `0` `API_CONTRACT_MISMATCH`、`0` HTTP $\ge 400$、自选与看图页涨跌幅数值无 100 倍缩放错误、账本与信号确认经 `Idempotency-Key` 头重试幂等生效。
  - **接缝 4（Web 类型测试与 Vitest 套件）**：验证 `transport.ts` 准确提取 `ErrorResponse.errors` 字段级报错与 `X-Request-ID`，且生成类型对错误路径/方法/量纲字段在编译期即报错拒绝。
- **先例参考**：复用 `apps/backend/tests/unit/api/test_openapi_conformance.py`、`apps/web/src/api/transport.test.ts` 与 `tests/system/cohort.spec.ts`。

## Out of Scope

- 不在本票内开展前端页面视觉布局重构或组件拆分（本票前端改动严格限定于适配新 OpenAPI 生成路径/字段名并删除僵尸 `src/types/*`；前端 FSD `entities/`、`queryOptions/select` ViewModel 拆解与 V15 视觉重构归属紧随其后的 [local-202](local-202.md) 与 [local-203](local-203.md)）。
- 不新增任何新业务功能端点（多资产新接口与实盘信任闭环接口分别在 [local-204](local-204.md) 与 [local-216](local-216.md) 中直接按本票确立的新契约规范新增）。

## Further Notes

### 逐子批次原子执行计划与量化退场门

| 子批次 | 核心执行步骤 | 量化退场门（Exit Criteria） |
| --- | --- | --- |
| **`G3A` · 44 个零消费端点、僵尸 `src/types` 清退与 `GET /` 修复** | 1. 修复 `portfolio-comparison.ts` 切向 5 积木策略接口；下线 `routes/strategy.py` 及全部 44 个零消费 `/api/v1/*` 端点与孤儿 DTO<br>2. 删除 `apps/web/src/types/`（2,590 行）、旧 v1 策略前端文件以及零消费的 `preserveExactJson` 与 SSE 传输/生成桩<br>3. 从 OpenAPI 移除 `GET /`（保留静态 SPA 托管），为 `/healthz`、`/readyz` 补 `"system"` tag 并隐藏空 `"debug"` tag | - `contracts/openapi/v1.json` 操作数由 255 精简至 ~210 个 100% 活跃操作<br>- `apps/web/src/types/` 彻底清空；单进程 `ditto serve` 访问 `/` 与 `/api/v1/system/status` 零契约冲突<br>- `task check-contract` + `task web-ci` 全绿 |
| **`G3B` · AIP-140 量纲后缀、身份 `(instrument_id, ticker)` 与 DTO 命名统一** | 1. 清空紧随前批已消费的 `approved-breaks.yaml`；将全契约金融比例字段统一为 `0..1` 小数 `*_rate`/`*_ratio`/`*_weight`/`*_yield`（消除 `change_pct` 与 `breadth_min_pct` 100× 碰撞），信号计划与 `1R` 金额统一为 `Decimal` 字符串<br>2. 全接口将 `ts_code`/`standard_ticker`/`instrument_code` 统一为 `instrument_id` + `ticker`，基准统一为 `benchmark_code`<br>3. 请求/响应 DTO 统一正名为 `*Request`/`*Response`（去 `V2`/`V3`、`tuple` 改 `list`）并同步前端适配器 | - `v1.json` 中 `ts_code`、`*Body`、`*V2*`/`*V3*`、`APIResponse_tuple_*` 出现次数全部 `== 0`；除 `progress_pct` 外 `*_pct` 出现次数 `== 0`<br>- 自选、实时盘口、策略配置与风险页比例数值端到端核验零 100× 偏差 |
| **`G3C` · URL 资源树正交去版本化、`QueryClock`、RFC 9457 `422` 与 `Idempotency-Key` 收口** | 1. 折叠 `/strategies/v3/specs -> /strategies`、`/strategies/v3/portfolios -> /strategy-portfolios`；合并 `/market`+`/markets -> /markets` 与 `/instruments/{id}/*`；合并手工账户三前缀至 `/portfolio/accounts/{id}/*` 与 `/portfolio/reviews/*`；统一 `/preview`、`GET` 单读、`201`/`202`/`DeleteReceipt` 与 `<tag>_*` `operationId`<br>2. 为全部 PIT 读取端点补齐 `QueryClockParams(as_of_date, phase)` 与非空 `read_semantics`<br>3. 升级 `ErrorResponse` 输出 RFC 9457 `422` `errors[{pointer, code, detail}]`、全分支 `SCREAMING_SNAKE_CASE` `error_code`、声明 `X-Request-ID`/`X-Trace-ID`；写幂等统一至 HTTP `Idempotency-Key` Header；上线 `test_openapi_naming_and_aip140_standards.py` 永久契约守门测试 | - `test_openapi_naming_and_aip140_standards.py` 100% 绿灯锁死契约规范<br>- `422` 请求实测返回精确 JSON Pointer `errors` 且前端 `ApiError` 捕获字段明细与 `requestId`<br>- `task check-contract`、`task test-system`、`task verify-push -- --full` 全绿，正式解锁 [local-202](local-202.md) `Stage S2` |

### 实施与交接记录（2026-12-21）

- **分支与基线**：`feat/local-219-phase-g3`（基于 `origin/main` `f720cbe7a`）
- **契约量化收敛结果**：
  - `contracts/openapi/v1.json`：路径 **217 → 174**（-43）、操作 **255 → 208**（-47，清退 46 个零消费端点 + 移除 `GET /` 公开契约）、Schema **901 → 768**（-133）。
  - 永久守门测试 `apps/backend/tests/contract/test_openapi_naming_and_aip140_standards.py` 已接入 `Taskfile.yml` `contract-conformance`：`v1.json` 中 `/v2/`/`/v3/`、`ts_code`、`*Body`/`*V2*`/`*V3*`、`APIResponse_tuple_*` 及除 `progress_pct` 外的 `*_pct` 均为 `0`，RFC 9457 `422` `errors[{pointer, code, detail}]`、`Retry-After` 与 `X-Request-ID`/`X-Trace-ID` 响应头运行时核验通过。
  - `contracts/openapi/approved-breaks.yaml` 已精确核销相对 `origin/main` 的全部 1,131 条 `oasdiff` breaking 变更（0 漏登、0 过期；下个落地 PR 需按 `contracts/openapi/README.md` 规则清空）。
- **三轴预审（Standards / Spec / Adversarial Correctness）修复**：
  - 修正实时盘口竞价 `open_change_rate` 遗漏 `pct_to_rate` 缩放、`PRE_OPEN` `phase` 在 8 条路由未生效、`strategy_portfolios` 缺省 `read_semantics`、Paper `POST_CLOSE` 15:00 CST 收盘截止语义（拆出 `clock_to_close_cutoff`）、`capital-profile` 366 天窗口与 `PRE_OPEN` 倒挂窗口 fail-closed、Paper 历史 `PRE_OPEN` 截止透传、指标/ETF 净值 `start_date > end_date` 校验、`PledgeProfileRow.pledge_ratio` 0..1 收紧、`benchmark_return` 0..1 归一化、`import-csv` 可选 `Idempotency-Key` Header、`unit_normalization.py` 公开模块命名与去重，并补齐 7 项专项回归单测（`test_local_219_correctness_regressions_unit.py`）。
- **后续动作**：合入 `main` 后，等待维护者最终确认再统一执行本机 `org.ditto.workstation` 升级、`workstation.sqlite` `v6` 迁移签收及 `local-218`/`local-219` 票据归档核销。
