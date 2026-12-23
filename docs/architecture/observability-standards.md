# Ditto 可观测性（Log · Metric · Trace）架构与工程规范

> **状态**：Accepted（2026-12-21 立宪定案）
> **定位**：与 [`boundaries-and-abstraction-standards.md`](boundaries-and-abstraction-standards.md)、[`naming-schema-and-api-standards.md`](naming-schema-and-api-standards.md) 互补的全栈横向规范，定义本地优先单机量化工作站在移除外部监控栈（[ADR 0022](../adr/0022-engineering-sealoff-single-package-pnpm-and-embedded-scheduler.md)）与确立五域存储（[ADR 0024](../adr/0024-five-domain-storage-layout-three-sqlite-and-metadata-retirement.md)）后的 **Log、Metric、Trace** 设计边界、编码契约与安全脱敏红线。
> **适用范围**：Python 12 逻辑能力目录（`apps/backend` + 11 个 `packages/*`）、嵌入式 APScheduler 作业、`BoundedSubprocessExecutor`（`spawn` 子进程池）、CLI 以及 `apps/web` 前端传输层。

---

## 1. 架构裁决：三层内聚可观测模型（Zero External Telemetry Daemon）

Ditto 运行于 `127.0.0.1` 单进程 ASGI（`Granian --workers 1`）+ 本地受控 `spawn` 子进程池架构，无微服务网络扇出，不部署 Prometheus / VictoriaMetrics / Grafana / Jaeger / Vector 等外部常驻守护进程。传统面向高并发微服务集群的“进程内 TSDB 计数器 + 函数级分布式 Span 树”在本架构下既无消费端，又在回测与序列化热路径上制造无效开销。

全栈统一采用**轻量原生三层内聚可观测模型**：

| 维度 | Ditto 权威形态 | 解决的核心问题 | 明确不做的反模式 |
| --- | --- | --- | --- |
| **Log**<br>日志 | **宽事件结构化日志**<br>（Canonical Wide-Event JSONL，基于标准库 `json` + Loguru） | 单次 HTTP 请求、波次摄取、回测、迁移与外部源异常的确定性留证与事后 `jq` / Polars / DuckDB 秒级排障 | ❌ 成对 `start` + `end` 双倍 `INFO` 刷屏；<br>❌ 混用未桥接的标准库 `logging`；<br>❌ 热循环逐行打日志 |
| **Metric**<br>指标 | **SQLite 持久运行台账 + 内存有界状态快照 + 离线 P95 基准** | 跨重启留存波次水位/DQ/空洞/漂移，向 `/readyz`、`/api/v1/system/data-health`（`/system` 面板）与分级告警提供实时决策输入 | ❌ 无 Reader / 无消费端的 OpenTelemetry `MeterProvider` 内存计数器与热路径直方图采样 |
| **Trace**<br>追踪 | **跨边界单层因果关联 ID**<br>（`request_id` / `run_id` / `provider_request_id`） | 串联 `Web UI ↔ FastAPI ↔ APScheduler/CLI ↔ Spawn 子进程 ↔ 上游数据源` 的跨边界日志与错误回执 | ❌ 在业务/存储函数上铺设无人消费的 `@traced` / `span()` 分布式 Span 树；<br>❌ 同一请求生成两个无关随机 UUID |

### 1.1 存量 OpenTelemetry SDK 遗产处置状态（已于 `local-223` 彻底清退）

1. **彻底清退与静态封口（已完成）**：`local-223`（`G7A` PR #109 `fe72a26e0` / `G7B` PR #110 `57f14e290`）已从 `pyproject.toml` 与 `uv.lock` 彻底卸载 `opentelemetry-api`、`opentelemetry-sdk`（及 `opentelemetry-semantic-conventions`），删除 `ditto_kernel.tracing`、`ditto_platform` OTel `tracing.py`/`testing.py`/`metrics/*`、7 个能力包 `observability/metrics.py`、`workstation_trace.py` / `workstation_metrics.py`、`backtest_metrics.py` 以及全仓热路径 `@traced`/`span()`/`Metrics.*` 调用；Ruff `TID251` 与 `tooling/quality/package_hygiene.py` AST 门禁永久阻止回潮。
2. **跨栈契约兼容**：清退内部 OTel SDK 后，HTTP 协议层声明的 `X-Request-ID`、`X-Trace-ID` 响应头与 `ErrorResponse` 中的 `request_id`、`trace_id` 字段**保持 100% 向后兼容**（`trace_id = request_id`）；`ObservabilityConfig` 与 `ObservabilitySettings` 保留 `ConfigDict(extra="ignore")`，平滑忽略存量本地 `.env` 旧 `TRACING_*`/`METRICS_*` 键。

---

## 2. Logging 规范：宽事件、单栈统一、跨进程与脱敏红线

### 2.1 唯一日志入口与分层边界

1. **`kernel` 零日志铁律**：`ditto_kernel` 保持纯计算、零 I/O、零日志调用；错误与边界条件一律通过返回值或 `DittoError` 子类表达。
2. **唯一导入路径**：`platform`、各业务能力包、`application` 与 `apps/backend` 统一通过以下入口导入日志器：
   ```python
   from ditto_platform.foundation import logger
   ```
   禁止在业务模块新建 `logging.getLogger(__name__)`，也不跨过 `ditto_platform.foundation` 直接散写 `from loguru import logger`（`tooling/quality/package_hygiene.py` AST 门禁强制执行；仅豁免 `ditto_platform.foundation.observability.logging` 桥接器、`ditto_platform.foundation._loguru_facade`、`ditto_data.sources.fred.client` 的 `httpx` URL 脱敏过滤器、`ditto_apps.scripts.bounded_output` 离线脚本包装器，以及受 Bridge #2 禁止依赖 `ditto_platform` 约束的 `ditto_backtest`）。
3. **标准库 `logging` 强制桥接（`InterceptHandler`）**：`configure_logging()` 初始化时必须在标准库 `logging.root` 安装向 Loguru 转发的 `InterceptHandler`（保持调用栈深度 `depth` 穿透还原真实模块与行号），将 `apscheduler`、`granian`、`httpx` 等第三方库日志统一收口至同一结构化管道与轮转策略。

### 2.2 Loguru 调用语法与字段量纲契约

1. **静态消息 + 结构化关键字参数**：
   - 首参 `message` 保持为**低基数静态短句**，动态排障维度全部通过关键字参数传入，确保 JSONL 字段可直接按列过滤聚合：
     ```python
     # 推荐：静态 message + 稳定 event + 量纲化结构字段
     logger.info(
         "Dataset wave task completed",
         event="wave_dataset_completed",
         wave=wave,
         dataset_key=dataset_key,
         target_date=target_date.isoformat(),
         row_count=rows_written,
         duration_ms=round(elapsed_ms, 2),
     )
     ```
   - 若确需在消息模板中内插少量标识，必须使用 Loguru 原生 `{}` 占位符，**严禁使用标准库 `%s` / `%d` 语法**（Loguru 不会解析 `%s`，位置参数将被丢弃）。
2. **异常堆栈记录语法**：
   - 在 `except` 块内需要附带完整多帧堆栈时，使用 `logger.exception("...", event="...", ...)` 或 `logger.opt(exception=True).warning("...", event="...", ...)`。
   - **严禁向 Loguru 方法传 `exc_info=True`**（Loguru 会将其当作普通布尔字段写入 `extra["exc_info"]`，导致真实 traceback 完全丢失）。
3. **标准字段命名与量纲后缀（对齐 [`naming-schema-and-api-standards.md`](naming-schema-and-api-standards.md) Section 1.3）**：
   - **系统保留顶层键**（业务关键字避免同名冲突）：`timestamp`（UTC ISO-8601）、`level`、`logger`、`function`、`line`、`message`、`exception`。
   - **事件标识键**：凡用于机器检索、告警关联或生命周期审计的日志，均应携带小写 `snake_case` 的 `event` 字段（命名采用 `<domain>_<noun>_<past_verb>`，如 `http_request_completed`、`scheduler_wakeup_detected`、`sqlite_migration_applied`、`backup_created`）。
   - **物理量纲后缀**：
     - 耗时统一使用毫秒 **`*_ms`**（如 `duration_ms`，淘汰 `duration_seconds`）；
     - 容量与大小统一使用字节 **`*_bytes`**（整数）；
     - 计数统一使用 **`*_count`**（整数，如 `row_count`、`retry_count`）；
     - 比率统一使用 **`0..1` 小数 `*_rate` / `*_ratio`**。

### 2.3 宽事件（Canonical Log Line）与级别纪律

1. **单条终态宽事件原则（拒绝 Start/End 成对 `INFO` 刷屏）**：
   - **短生命周期操作**（入站 HTTP 请求、单次上游 API 请求、单表查询）：不在 `INFO` 打印 `*_started`，仅在操作结束时打印 **1 条**包含方法、模板路由/端点、状态码、耗时与结果的完成态宽事件。
   - **长生命周期作业**（服务进程启停、定时波次执行、全湖冷启动 `bootstrap`、Track 2 长回测、离线迁移）：允许在启动与结束各打 1 条 `INFO` 里程碑日志，便于定位卡死或中断位置。
2. **五级日志判定标准**：

   | 级别 | 精确适用场景 | 典型反模式 |
   | --- | --- | --- |
   | **`DEBUG`** | 单次上游 2xx HTTP 往返明细、SQL/缓存命中细节、`/healthz` 与 `/readyz` 正常（200）探针、同源静态资源（`/assets/*`）请求、非交易日巡检跳过 | 在 `Polars` / 回测逐日逐标的循环内逐行输出 `DEBUG` |
   | **`INFO`** | 服务/调度器启停、业务 API 2xx/3xx 终态宽事件、波次/冷启动/回测/迁移/热备完成摘要、人工运维动作（`trigger-wave`、`refetch`、`heal-holes`、`backup-sqlite`、`fallback-source`）审计 | 把高频探针、静态文件或每次上游分页 `200` 请求打在 `INFO` |
   | **`WARNING`** | 客户端 4xx 校验或领域前置拒绝、上游瞬态 `429`/超时触发退避重试或 AIMD 降并发、`C2/C3` 可降级表跳过、`.bootstrap.lock` 礼让延后、幂等重复请求拦截 | 吞掉非预期异常只打 `WARNING` 而不向上层返回失败状态 |
   | **`ERROR`** | 服务端 5xx 未处理异常、`C0/C1` 核心表重试耗尽、L1 严重 DQ / 已封账历史篡改熔断、SQLite 迁移或热备失败、上游熔断器打开（`OPEN`）、告警通道发送失败 | 把用户参数输错（400/422）打成 `ERROR` 污染错误日志 |
   | **`CRITICAL`** | RPO=0 数据库（`workstation.sqlite` / `reference.sqlite`）完整性损坏、启动期致命环境/锁冲突导致进程终止（`SystemExit`） | 普通单次请求失败使用 `CRITICAL` |

3. **避免异常重复打印（Log-Once-At-Boundary）**：
   - 领域层与 `application` 层抛出类型化 `DittoError`（携带结构化 `details`）时不提前打 `ERROR` 日志；统一由最高传输边界（FastAPI Exception Handler、APScheduler 波次边界、CLI 顶层入口）捕获并记录一次结构化宽事件，防止同一异常在调用栈逐层重复打印 3–4 次堆栈。
4. **计算热循环零日志红线**：
   - 因子面板求值、回测逐交易日/逐笔撮合循环、Tushare/FRED 分页解析循环内部严禁输出逐行/逐页 `INFO` 日志；分页进度或慢步骤统计在循环结束后聚合为单条摘要输出。

### 2.4 Sink 流向、开发态可读性与 `spawn` 子进程隔离

1. **`stderr` 诊断流与 `stdout` 数据流严格分离**：
   - 控制台日志 Sink 统一绑定 **`sys.stderr`**。`sys.stdout` 严格保留给 CLI 命令的业务输出（如 `--format json` 机读载荷），避免诊断日志混入管道破坏 JSON 解析；容器与 `launchd` 同时收集 `stderr`。
2. **开发态 `console` 格式必须展示结构化上下文**：
   - `LOG_FORMAT=console` 时，格式化器须在 `{message}` 后追加紧凑渲染的非空 `extra` 键值对（过滤内部临时键），保证本地开发终端与 `ditto.log` 直接可见 `event`、`route`、`status_code`、`duration_ms`、`error_code` 等排障字段。
3. **文件后缀与有界轮转**：
   - JSONL 模式统一落盘 `<log_dir>/ditto.jsonl` 与仅收 `ERROR+` 的 `<log_dir>/ditto_error.jsonl`（纯文本模式对应 `.log`）；默认启用单文件 `20 MiB` 轮转、保留最近 `5` 份并 `gz` 压缩，严格控制本机磁盘占用。
4. **`BoundedSubprocessExecutor`（`spawn`）子进程日志闭环**：
   - `spawn` 子进程不继承父进程内存中的 Loguru Sink。所有在子进程池执行的作业入口（如 `execute_wave_in_subprocess`、工作台子进程回测）启动时必须显式初始化子进程日志配置，绑定父进程传入的关联上下文（`run_id`、触发源 `request_id`、`entrypoint="subprocess"`、`worker_pid`）。
   - **单文件单写者纪律**：子进程不得与主进程无锁直写并轮转同一个 `ditto.jsonl`；子进程通过 `configure_worker_logging`（`enqueue=True`、`watch=True`、`20 MiB × 5` `.gz`）写入隔离轮转文件（单 worker 波次写 `ditto_worker.jsonl`，多 worker 工作台回测按 PID 写 `ditto_worker_backtest_<pid>.jsonl`），并在作业完成回执中将结构化摘要返回主进程统一记账。

### 2.5 敏感信息与凭证脱敏硬红线

1. **绝对禁入日志的敏感数据清单**：
   - 数据源与外部服务密钥：`TUSHARE_TOKEN`、`FRED_API_KEY`、`FUYAO_API_KEY`、`DITTO_DATA_TWELVEDATA_API_KEY`（兼容 `TWELVEDATA_API_KEY`）、`DITTO_TELEGRAM_BOT_TOKEN`、`DITTO_WEBHOOK_URL`（含企微 `?key=`、钉钉 `?access_token=`、飞书/Slack 路径嵌入式 Hook Secret）、SMTP 密码、HTTP/SOCKS 代理 `userinfo` 账密；
   - 浏览器/会话敏感头：`Authorization`、`Cookie`、`Set-Cookie`、`X-Api-Key`；
   - 大体积原始隐私载荷：手工导入的完整原始券商交割单文件内容（仅允许记录脱敏后的统计行数、哈希指纹与证券代码级错误定位）。
2. **第三方网络异常强制经 `failure_detail()` 脱敏**：
   - `httpx.HTTPError`（`TimeoutException`、`HTTPStatusError`、`NetworkError` 等）的 `str(exc)` 默认包含完整请求 URL（可能内嵌 `?api_key=`、`?key=`、`/bot<token>` 或 `/services/<secret>`）。
   - 任何记录外部 HTTP、代理或通知通道异常的代码，**必须使用 `ditto_platform.foundation.observability.logging.failure_detail(exc)`**（并确保路径型 Webhook/Bot Token 掩码生效）提取安全摘要，**严禁直接传入 `error=str(exc)`**。

---

## 3. Metrics 规范：有状态领域健康模型与离线性能预算

在无外部时序数据库的单机架构下，**任何指标若无明确的本机持久化表、`/system` API 字段、告警评估器或基准断言消费者，即视为死代码不予引入**。所有运行指标按生命周期归入以下三类权威载体：

### 3.1 持久业务与运维指标（SQLite 台账 + 回执文件，抗重启）

日频/周频量化作业横跨进程重启与 macOS 休眠唤醒，关键运行指标直接作为结构化事实持久化，严禁依赖进程重启即归零的内存 Counter：

| 观测域 | 权威持久化载体 | 核心可观测维度 | 消费端 |
| --- | --- | --- | --- |
| 数据摄取与水位 | `lake_catalog.sqlite`<br>（`ingestion_run`、`dataset_watermark`、`lake_generation`） | 波次/数据集状态、抓取与写入行数、`duration_ms`、最新业务日、数据血统 `source` | `WaveCatchupProbe`、`/api/v1/system/data-health`、`ditto data doctor` |
| 数据质量、空洞与漂移 | `lake_catalog.sqlite`<br>（`dq_anomaly`、`historical_drift_log`）+ Parquet 单列扫描 | L0/L1/L2 异常计数、交易日历覆盖率与缺失会话数、历史增删改行数 | `LakeDQGateService`、`/system` 健康面板、分级告警 |
| 告警投递审计 | `lake_catalog.sqlite`<br>（`alert_dispatch_log`） | 告警规则码、级别、去重冷却窗口、各通道投递回执 | `TieredAlertService`、`/system` 告警历史 |
| 策略/回测与账本审计 | `workstation.sqlite`<br>（`strategy_run`、执行审计表、`ledger_event`） | 运行状态机、进度、耗时、风控拦截计数、三账户净值守恒 | 工作台回测/策略/组合页面 |
| 分级热备与存储预算 | `backups/workstation/latest-receipt.json` + `os.statvfs` | 备份包字节数、逻辑 SHA-256、目录占用、三库文件字节数、磁盘剩余字节 | `/healthz`、`/system` 存储展望、`2 GiB` 磁盘空间巡检熔断 |

### 3.2 进程内实时瞬态快照（纯 Python 有界值对象，零外部 SDK）

仅对**纯瞬态运行状态**维护进程内轻量线程安全计数/状态机，并通过不可变 `dataclass` 的 `.snapshot()` 直接暴露给 `/readyz` 与 `/api/v1/system/data-health`：

1. **嵌入式调度器存活快照（`EmbeddedWaveScheduler.snapshot()`）**：运行态、`heartbeat_at`（单调时钟校验防假活）、当前活跃波次、最近一次休眠唤醒时钟跳变秒数、各波次下次计划时间。
2. **盘中实时源与缓存健康（`IntradayOpsQueryService.get_health()`）**：主/备行情源连续失败次数、最近延迟 `last_latency_ms`、熔断器开关与剩余冷却秒数、`intraday` 缓存字节水位与命中率。
3. **上游摄取传输遥测（`ingestion_telemetry`）**：AIMD 当前生效并发车道 `effective_fetch_lanes` / 配置上限、三态熔断器状态（`closed | open | half_open`）、`.bootstrap.lock` 礼让状态与近 24 小时瞬态重试计数。

### 3.3 性能与延迟预算指标（离线确定性基准）

- 核心读路径与计算内核的延迟分位数（Median / P95 / Max）统一由 [`workstation_performance.py`](../../apps/backend/src/ditto_apps/operations/workstation_performance.py) 与 `scripts/benchmarks/` 基于 `time.perf_counter_ns` 在受控预热与迭代下测量并校验硬预算。
- **禁止**在生产态高频函数（如 `PydanticJSONResponse.render`、`SQLitePool.execute`、缓存 `get`）中逐次调用时钟采样写内存直方图。

---

## 4. Tracing 规范：跨边界轻量因果关联 ID 契约

### 4.1 关联标识体系与职责分离

Ditto 用 **3 个命名正交的关联键** 精确串联跨栈与跨进程调用链，严禁混用或相互覆盖：

| 字段名 | 作用域与生成点 | 格式规范 | 传播路径 |
| --- | --- | --- | --- |
| **`request_id`** | 单次入站 HTTP 请求唯一标识（由 `HTTPObservabilityMiddleware` 校验或生成） | 规范小写 `UUIDv4`（`36` 字符）；入站 `X-Request-ID` 非合法 UUID 时一律服务端重生 | `Request.state.request_id` → `logger.contextualize` → `X-Request-ID` 响应头 & `ErrorResponse.request_id` → 触发的同步/异步后台任务上下文 → 前端 `APIError.requestId` |
| **`trace_id`** | 跨栈契约兼容追踪标识 | 无外部分布式网关注入时，**直接取 `trace_id = request_id`**（保持单一关联键，禁止额外生成第二个无关随机 UUID） | `Request.state.trace_id` → `X-Trace-ID` 响应头 & `ErrorResponse.trace_id` → 前端 `APIError.traceId` |
| **`run_id`** | 单次后台长作业（定时/手动波次、全湖 `bootstrap`、`heal-holes`、回测运行）唯一标识 | 与 `ingestion_run.run_id` / `strategy_run.run_id` 同源的稳定 ID | 调度器 / CLI / API 动作入口生成 → 跨 `BoundedSubprocessExecutor` 显式传参 → 子进程 `logger.contextualize(run_id=...)` → SQLite 运行台账与操作回执 |
| **`provider_request_id`** | 单次出站上游数据源 HTTP 尝试标识（`observe_provider_request`） | `uuid4().hex` | 仅附着于该次出站尝试的 `DEBUG`/`WARNING` 日志与异常留证，**绝不覆盖上下文中已绑定的入站 `request_id`** |

### 4.2 前端（`apps/web`）遥测与错误关联契约

1. **零无序控制台噪音**：`apps/web/src` 生产代码（测试夹具与顶层 React `ErrorBoundary` 兜底除外）严禁保留 `console.log`、`console.debug`、`console.info`。
2. **错误关联码闭环**：`apps/web/src/api/transport.ts` 统一从响应体 `ErrorResponse` 或响应头 `X-Request-ID` / `X-Trace-ID` 提取 `requestId` 与 `traceId` 注入类型化 `APIError`；UI 错误提示面展示友好中文归因（`describeApiError`）的同时，对服务端 `5xx` 或未知异常保留可复制的 `requestId`，供用户在 `<state_root>/logs/ditto.jsonl` 中一键检索定位。

---

## 5. 代码实现与审查自检清单（Observability Checklist）

在编写或审查涉及 I/O、后台作业、API 路由、外部数据源与通知渠道的代码时，逐项核对：

- [ ] **零死遥测**：未新增 `@traced`、`span()`、`Metrics.*` 或无消费者的 `METRIC_DEFINITIONS`。
- [ ] **日志单栈**：使用 `from ditto_platform.foundation import logger`（`kernel` 零日志），无新增 `logging.getLogger`。
- [ ] **语法正确**：Loguru 调用无 `%s`/`%d` 占位符，无 `exc_info=True`（异常堆栈统一用 `logger.exception` 或 `logger.opt(exception=True)`）。
- [ ] **宽事件与量纲**：携带稳定 `event="snake_case"`；短请求无成对 `start`+`end` `INFO` 刷屏；耗时、大小、计数统一使用 `*_ms`、`*_bytes`、`*_count`。
- [ ] **关联不丢失不覆盖**：出站调用使用 `provider_request_id` 而未覆盖 `request_id`；`spawn` 子进程任务显式透传并绑定 `run_id`（及触发源 `request_id`）。
- [ ] **标准流纯净**：CLI 机器输出走 `stdout`，日志走 `stderr`。
- [ ] **凭证零泄露**：外部 HTTP / Webhook / 数据源异常全部经 `failure_detail(exc)` 脱敏，无裸 `str(exc)` 暴露 URL Query/Path 密钥。
