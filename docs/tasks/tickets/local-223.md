# local-223 · Phase G7：可观测性闭环治理（Log 单栈宽事件 / 子进程闭环 / 脱敏加固、无出口 OpenTelemetry 骨架清退）与 Python 技术栈现代化纯化（`pyrate-limiter` · `python-calamine` · `scipy` · Ruff `ASYNC`）

- 本地 ID：`local-223`
- 状态：`ready-for-agent`
- 标签：`ready-for-agent`
- 负责人：未认领
- 父票：无（衔接 [可观测性规范](../../architecture/observability-standards.md) 与 [ADR 0022](../../adr/0022-engineering-sealoff-single-package-pnpm-and-embedded-scheduler.md) 工程封板的 Pre-`v0.1.0` 运行时卫生与 Python 依赖纯化收口票）
- 权威规范：[可观测性规范（Log · Metric · Trace）](../../architecture/observability-standards.md) · [全栈命名、Schema、API 与深模块规范](../../architecture/naming-schema-and-api-standards.md) · [分层与抽象标准](../../architecture/boundaries-and-abstraction-standards.md)
- 关联：[local-221](local-221.md)（Phase G5 数据层 34 表分品类三层正交与 64 单数 `STRICT` 表） · [local-222](local-222.md)（Phase G6 摄取 AIMD/熔断、DAG 与 `/system` 五维 SLO 遥测） · [local-224](local-224.md)（Phase G8 直接复用本票落地的 `pyrate-limiter` 驱动跨市场精简客户端与实时看板） · [local-204](local-204.md)（Stage S4 多资产与 `StrategyDecisionCore`） · [local-216](local-216.md)（Stage S5 个人实盘信任闭环） · [ADR 0022](../../adr/0022-engineering-sealoff-single-package-pnpm-and-embedded-scheduler.md) · [ADR 0024](../../adr/0024-five-domain-storage-layout-three-sqlite-and-metadata-retirement.md)
- Blocked by：[local-221](local-221.md)、[local-222](local-222.md)（排在 `local-222` 完成 `TushareClient` AIMD 与 `EmbeddedWaveScheduler` 升级后紧接执行，避免在 `client.py` / `scheduler.py` 产生并发合并冲突，并为后续 `local-224` / `local-204` / `local-216` 提供零死遥测、`pyrate-limiter` 统一限流与干净单栈日志的轻量底座）
- 创建：2026-12-21 · 更新：2026-12-22
- GitHub 同步：无

---

## Problem Statement

在 [ADR 0022](../../adr/0022-engineering-sealoff-single-package-pnpm-and-embedded-scheduler.md) 下线外部 Grafana / VictoriaMetrics / Vector 与 OTLP HTTP Exporter 并确立 [可观测性规范](../../architecture/observability-standards.md) 后，对全仓 **12 个 Python 逻辑包、29 项直接生产依赖、18 项构建/开发依赖（`uv.lock` 共 126 个锁包）** 进行 AST 级真实导入审计与逐行日志/遥测审查，识别出 **三大类运行时与技术栈结构性问题**：

### 1. OpenTelemetry SDK 处于“半退役空转态”（零业务出口 + 热路径损耗 + 冗余依赖）
- **Tracing 100% 生产空操作与双随机 UUID 割裂**：`packages/platform/src/ditto_platform/foundation/observability/tracing.py:162-171` 在非 `pytest` 环境下直接置 `_state.tracer = None`，全仓 **90+ 处 `@traced`、`span()` 与 `ObservabilityProvider._make_kernel_bridge`** 在开发/生产态零产出（仅服务于自测）；且 `apps/backend/src/ditto_apps/middleware.py:294` 因 `get_trace_id()` 恒返 `""` 回退 `str(uuid.uuid4())`，导致单次 HTTP 请求生成 `request_id` 与 `trace_id` **两个互不关联的随机 UUID**。
- **Metrics 无 Reader 黑洞与热路径开销**：`metrics_exporter` 已锁死为 `"none"`，`/system` 健康面板与告警引擎完全不消费 OTel `Metrics`；全仓注册 **47 项** `METRIC_DEFINITIONS` 中 **37 项零生产写入**，而 `metrics/_binding.py:222` 在开发/生产态仍实例化无 `MetricReader` 的真实 `MeterProvider`，导致 `ORJSONResponse.render`（每次 JSON 响应序列化）、`HTTPObservabilityMiddleware`、`DataCache` 与 Tushare Adapter 每次调用都在做无效计时、属性字典构造与 SDK 聚合锁竞争。
- **历史孤儿模块残留**：`apps/backend/src/ditto_apps/operations/workstation_trace.py`（仍残留已退役的 `"agent"` 阶段字面量）与 `workstation_metrics.py` 在生产代码中 **0 处调用**。

### 2. 全仓日志打印存在 7 项真实缺陷与最佳实践差距
1. **Webhook 凭证泄露风险（高危）**：`packages/platform/src/ditto_platform/services/notification/channels/webhook.py:75,83,90,99` 捕获 `httpx.HTTPError` 时直接打印 `error=str(e)`（含完整请求 URL），会将企业微信 `?key=`、钉钉 `?access_token=` 或飞书/Slack 路径嵌入式密钥明文写入日志文件；且现有 `failure_detail()` 仅擦除 `?query` 与 `userinfo@`，尚未掩码 `/bot<token>`、`/services/<id>/<id>/<secret>` 等路径型密钥。
2. **`spawn` 子进程池日志黑洞（高危）**：`BoundedSubprocessExecutor` 使用 `multiprocessing` `spawn` 上下文，`apps/backend/src/ditto_apps/jobs/scheduler.py:164`（`execute_wave_in_subprocess`）与工作台子进程回测未初始化子进程日志 Sink，导致波次摄取在子进程内的 Loguru 日志全部退化至默认 `stderr` 而未落盘 JSONL，且缺少跨进程 `run_id` / `request_id` 因果绑定。
3. **双日志栈分裂（13 处标准库 `logging` 未桥接 + 12 处裸导入）**：`lake_runtime.py`、`dividends.py`、`fetchers/_common.py`、`fred/client.py`、`golden.py`、`dual_source_audit.py`、`eltdx_market_sample_audit.py`、`system_data_health.py`、`portfolio_risk.py`、`backtest_divergence.py`、`alert_evaluators.py`、`wave2_signal_automation.py` 等使用 `logging.getLogger(__name__)`，而 `configure_logging()` 未安装标准库 `InterceptHandler`，导致其 `INFO` 日志被标准库默认阈值静默丢弃、`WARNING+` 绕过 JSONL 且无关联 ID；另有 12 处跨过 `ditto_platform.foundation` 直接 `from loguru import logger`。
4. **Loguru 语法误用真实 Bug（5 处）**：`derived_artifact_writer.py:397,411` 与 `golden.py:109` 使用 `%s` 占位符（Loguru 仅支持 `{}`，导致路径参数被丢弃、字面输出 `%s`）；`derived_artifact_writer.py:397`、`evaluation/evaluator/_helpers.py:102,245`、`registry/infra/notification.py:36`、`webhook.py:100` 向 Loguru 误传 `exc_info=True`（仅写入 `extra["exc_info"] = True`，真实异常堆栈完全丢失）。
5. **开发态 `console` 格式失明**：`logging.py:128-140` 的 `console_format` 未渲染 `{extra}`，导致 `LOG_FORMAT=console` 下终端与 `ditto.log` 完全看不到 `route`、`status_code`、`duration_ms`、`error` 等结构化字段。
6. **成对 Start/End `INFO` 刷屏、入站 `request_id` 被覆盖与量纲违规**：`http_evidence.py:17-59` 对每次上游 HTTP 请求打 `start` + `end` 两条 `INFO`（长回补产生十余万行刷屏），用 `request_id = uuid4().hex` **覆盖了入站 `request_id`**，且耗时用了 `duration_seconds`（违反 `*_ms` 规范）；`middleware.py` 同样打两条 `INFO` 且包裹 `/healthz`、`/readyz` 与 `StaticWebMiddleware`（静态资源刷 `route="unmatched"`）；`routes/system.py:160` 重复打无 `event` 的 `INFO`。
7. **标准流与错误文件后缀偏差**：控制台日志写向 `sys.stdout`（易污染 CLI `--format json` 管道输出，应归位 `sys.stderr`）；JSONL 模式下错误日志文件仍硬编码为 `ditto_error.log` 而非 `ditto_error.jsonl`。

### 3. 全量 Python 技术栈审计：核心栈优秀，但存在 4 项冗余直接生产依赖与 1 处重试异常越界

对 `pyproject.toml` 全部 **29 项直接生产依赖 + 18 项构建/开发依赖** 的逐项评估结论：

| 类别 | 依赖清单 | 审计结论与业界最佳实践裁决 |
| --- | --- | --- |
| **核心计算、存储与优化栈**<br>（锁死保留） | `polars` (283 文件)、`numpy` (31 文件)、`cvxpy` (含 `clarabel`/`osqp`/`highspy`)、标准库 `sqlite3` (`STRICT` + `PRAGMA user_version`) | **业界 SOTA 组合，锁死不动**。Rust 列式懒执行 + 锥规划凸优化 + 零 ORM 纯净 SQLite 完美匹配单机量化工作站。 |
| **Web、契约、DI 与调度栈**<br>（锁死保留） | `granian` (Rust ASGI)、`fastapi`、`starlette`、`pydantic`、`orjson` (118 文件)、`dishka` (零传递依赖 DI，81 文件)、`apscheduler` (`>=3.11,<4` 纯内存，仅 `tzlocal`) | **高性能极简组合，锁死不动**。`starlette` 被中间件直接导入 ASGI 原语，显式声明符合规范；`apscheduler` 严守 `<4` 避免 4.x alpha 重型存储税。 |
| **日志、网络、凭证、并发与 CLI 栈**<br>（保留并收敛用法） | `loguru` (零传递依赖)、`httpx` + `socksio`、`tenacity` (零传递依赖)、`eltdx`、`keyring`、`filelock`、`cachebox` (Rust TTL/LRU)、`typer` + `rich`、`jinja2`、`pyyaml`、`python-dotenv` | **选型合理，保留**。`loguru + orjson` 零传递依赖且自带 `.gz` 轮转与 `contextvars`，**不折腾换 `structlog`**，重点是补 `InterceptHandler` 消灭与 `stdlib logging` 的双栈分裂；修复 `tushare/adapters/etf.py:10` 越层直接捕获 `tenacity.RetryError` 的抽象泄漏。 |
| **构建、静态门禁、测试与可选本地研究组**<br>（锁死保留 + 增强） | `hatchling`、`ruff`（**新增启用 `ASYNC` 与扩展 `TID251`**）、`ty`、`tach`、`pytest` 全家桶、`hypothesis`、`schemathesis`、`respx`、`time-machine`、`inline-snapshot`；**新增独立按需 `[dependency-groups].research = ["duckdb>=1.2,<2"]`** | **全 Rust 静态三角 + 高价值属性/契约测试，锁死保留**；启用 Ruff `ASYNC` 静态拦截 `--workers 1` 单事件循环协程内的同步阻塞调用；新增独立 `research` 依赖组（不进生产容器与默认 CI `dev` 同步，供本地 `uv sync --group research` 一句 SQL 跨 `lake/*.parquet` + `ATTACH workstation.sqlite` 即席联查）。 |
| **冗余清退与现代化升级项**<br>（**本票卸载 6 项、升级/显式声明 3 项**） | 1. 卸载 `opentelemetry-sdk>=1.28,<2` & `opentelemetry-api>=1.28,<2`<br>2. 卸载 `xxhash>=3.5,<4`<br>3. **`limits>=3.5,<6` → 切换为 `pyrate-limiter>=4.5,<5`**<br>4. **`openpyxl>=3.1,<4` + `xlrd>=2.0,<3` → 统一切换为 Rust `python-calamine>=0.3,<1`**<br>5. **显式声明并受控开放 `scipy>=1.14,<2`**（限定 `ditto_portfolio` & `ditto_analysis`） | **直接生产依赖由 29 项收敛为 26 项，生产镜像锁包净减 8 个（清退 `opentelemetry-sdk`、`opentelemetry-semantic-conventions`、`xxhash`、`limits`、`deprecated`、`wrapt`、`openpyxl`、`et-xmlfile`、`xlrd`，仅新增 1 个零依赖 Rust Wheel `python-calamine`）**：<br>- `opentelemetry-*`：无出口死骨架；<br>- `xxhash`：仅 `ChecksumCompute` (`platform/.../checksum.py`) 1 处导入，且与 `dataset_checksum.py` 均为 **0 生产调用孤儿**；<br>- `limits` → **`pyrate-limiter`**：已在 `uv.lock` 且 0 传递依赖，原生提供整数微秒 `GCRA` 突发平滑、`MonotonicClock`、复合多窗口、请求权重 `weight`、精确阻塞/异步 `try_acquire` 与跨进程 `SQLiteBucket`，一并收口 `TushareRateLimiter` 与 `sources/throttle.py`（`MinIntervalThrottle`）；<br>- `openpyxl` + 2020 年停更 `xlrd` → **`python-calamine`**：Polars 官方底层 Rust Excel 引擎（`cp313` 三平台预编译 Wheel、0 传递依赖），1 个包 10–20× 高速统一解析 `.xlsx`/`.xls`/`.xlsb`，消除两套解码分支与未配 `defusedxml` 的 Python XML 实体膨胀风险；<br>- **`scipy`**：已因 `cvxpy` 存在于生产环境中（零新增锁包），显式声明并在 `package_hygiene.py` 严格限定仅允许 `ditto_portfolio`（供 [local-216](local-216.md) `mwr_xirr_rate` 使用 `scipy.optimize.brentq` 保底求根）与 `ditto_analysis`（统计检验分布）导入。 |

---

## Solution

严格对照 [可观测性规范](../../architecture/observability-standards.md)，在不改动任何 HTTP `/api/v1` 公开业务 Schema 与 SQLite 表结构的前提下，拆分为 **2 个正交原子 PR 批次（`G7A → G7B`）** 完成日志质量闭环与 Python 生产依赖瘦身：

1. **批次 `G7A`（日志单栈收口、`spawn` 子进程闭环、凭证脱敏加固、`xxhash` 卸载、`limits → pyrate-limiter` 全源限流统一、`openpyxl+xlrd → python-calamine` Rust 交割单解码升级与 `scipy`/`duckdb` 分组治理）**：
   - 加固 `failure_detail()` 支持路径型密钥掩码（Telegram `/bot<token>`、Slack `/services/...`、飞书/钉钉 webhook 路径 token），修复 `WebhookSender` 裸打 `str(e)` 漏洞；
   - 修复全仓 5 处 Loguru `%s` / `exc_info=True` 误用 Bug；在 `configure_logging()` 落地标准库 `InterceptHandler`、切换控制台流至 `sys.stderr`、补齐 `console` 模式紧凑 `{extra}` 渲染、对齐 `ditto_error.jsonl` 命名，并将 13 个 `logging.getLogger` 模块与 12 处裸 `from loguru import logger` 统一收口至 `from ditto_platform.foundation import logger`；
   - 打通 `BoundedSubprocessExecutor`（`spawn`）子进程日志初始化与独立轮转文件 `ditto_worker.jsonl`（`enqueue=True`），显式透传绑定 `(run_id, request_id)`；
   - 收敛 `HTTPObservabilityMiddleware` 与 `observe_provider_request` 为单条终态宽事件（探针/静态资源/上游 2xx 降为 `DEBUG`，出站改名 `provider_request_id` + `duration_ms`，HTTP 无外部网关时令 `trace_id = request_id`）；修复 `etf.py` `tenacity.RetryError` 越层泄漏；
   - **Python 依赖现代化首批替换**：① 卸载零调用孤儿 `xxhash`（删除 `checksum.py` 与 `dataset_checksum.py`）；② `limits` 切换为 **`pyrate-limiter>=4.5,<5`**（统一驱动 `TushareRateLimiter` 与 `sources/throttle.py` `MinIntervalThrottle`）；③ `openpyxl` + `xlrd` 统一替换为零依赖 Rust **`python-calamine>=0.3,<1`**（合并 `statements/parsers.py` `.xlsx`/`.xls` 双分支并升级单测为无 Mock 真实工作簿验证）；④ 在 `[project].dependencies` 显式声明已存在于锁文件中的 `scipy>=1.14,<2`（受 `package_hygiene.py` 限定于 `ditto_portfolio` & `ditto_analysis`），并在 `[dependency-groups]` 新增独立按需 `research = ["duckdb>=1.2,<2"]`。
2. **批次 `G7B`（OpenTelemetry SDK 与全仓死 Metrics/Tracing 骨架彻底退役 + 架构卫生门禁封口）**：
   - 从 `pyproject.toml` 移除 `opentelemetry-api` 与 `opentelemetry-sdk` 并更新 `uv.lock`；
   - 移除 `ditto_kernel.tracing`、`ditto_platform` OTel tracing/metrics 模块、7 个能力包悬空的 `observability/metrics.py`、零调用的 `workstation_trace.py` / `workstation_metrics.py`、`ObservabilityProvider` 中的指标注册与 kernel bridge，以及全仓 90+ 处 no-op `@traced` / `span()` / `Metrics.*` 调用（净化 `ORJSONResponse.render`、`DataCache`、`HTTPObservabilityMiddleware` 热路径）；
   - 精简 `ObservabilityConfig` / `ObservabilitySettings` 与 `config/*/observability.env`（保留 `ConfigDict(extra="ignore")` 兼容存量本地 `.env` 旧键不崩），清理 `pyproject.toml` 中专为 `tracing.py`/`observability.py` 开设的 `ANN401` 豁免，同步刷新 `tach.toml`、`docs/architecture/public-api.md`，并在 `tooling/quality/package_hygiene.py` 新增 AST 硬门禁永久封堵回潮。

---

## User Stories

1. 作为配置了企业微信/钉钉/Slack Webhook 告警的实盘用户，我希望当通知发送遇到超时或网关报错时，落盘日志经过 `failure_detail()` 自动抹除 URL 查询串与路径中的密钥片段，绝不在 `ditto.jsonl` 或 `ditto_error.jsonl` 中泄露任何凭证。
2. 作为排查晚间波次摄取或长回测异常的开发者，我希望 `BoundedSubprocessExecutor`（`spawn`）子进程内的所有结构化日志均携带父进程分配的 `run_id`（及触发侧 `request_id`）可靠落盘至独立轮转的 `ditto_worker.jsonl`，不再掉入无文件记录的子进程黑洞。
3. 作为在本地 `LOG_FORMAT=console` 开发调试的工程师，我希望终端输出直接附带紧凑可读的结构化字段（如 `route=/api/v1/today/summary status_code=200 duration_ms=12.4`），且第三方库（`apscheduler`、`granian`、`httpx`）与全仓 12 个逻辑包 100% 经同一 Loguru 管道输出，不再出现 `%s` 未格式化或 `exc_info=True` 丢堆栈。
4. 作为使用 `ditto ... --format json | jq` 管道的 CLI 用户与 Agent，我希望诊断日志统一走 `sys.stderr`，永远不污染 `sys.stdout` 的机器可读 JSON 输出。
5. 作为运行 16 年全史回补或日常四波次的用户，我希望正常 2xx 上游分页请求与 `/healthz`、`/readyz`、静态资源请求不再在 `INFO` 级别成对刷屏（降级为 `DEBUG`），出站 `provider_request_id` 不再覆盖入站 `request_id`，且同一 HTTP 请求的 `X-Request-ID` 与 `X-Trace-ID` 共享同一个权威关联 UUID。
6. **作为导入同花顺/华泰/中信 `.xlsx` 与 `.xls` 交割单的实盘用户**，我希望底层由单一零依赖 Rust `python-calamine` 引擎高速安全解码双格式工作簿，彻底摆脱停更的 `xlrd` 与纯 Python `openpyxl` XML 解析风险。
7. **作为追求稳健可演进与供应链精简的维护者**，我希望彻底卸载无消费端的 `opentelemetry-api`、`opentelemetry-sdk` 与零调用 C 扩展 `xxhash`，将 `limits` 统一升级为工业级出站限流引擎 `pyrate-limiter`，在架构边界受控的前提下激活现成 `scipy` 科学计算底座并提供独立按需 `duckdb` 研究依赖组，同时用 Ruff `TID251` / `ASYNC` 与 `package_hygiene.py` 门禁永久防止死遥测、事件循环同步阻塞与双日志栈回潮。

---

## Implementation Decisions（详细技术规格）

### 1. 日志单栈收口、子进程闭环与脱敏加固规格（`G7A`）

1. **统一脱敏函数 `failure_detail()` 增强与全通道强制接入**：
   - 在 `packages/platform/src/ditto_platform/foundation/observability/logging.py` 扩展 `failure_detail(error, *, limit=300)`：在保留 `_LONE_SURROGATE`、`_QUERY_STRING`（`?<redacted>`）与 `_URL_USERINFO`（`//<redacted>@`）基础上，增加路径型常见凭证正则掩码：
     - Telegram Bot 路径：`/bot[^/\s'\"<>]+` → `/bot<redacted>`；
     - Slack / 飞书 / 钉钉类 Webhook 路径尾段密钥：`/(services|hooks|webhook/v2|robot/send)/[^\s'\"<>?]+` → `/\1/<redacted>`；
   - 修改 `packages/platform/src/ditto_platform/services/notification/channels/webhook.py` 全部异常日志（`TimeoutException`、`HTTPStatusError`、`NetworkError`、通用 `Exception`）：统一改用 `error=failure_detail(e)`，并将第 95–101 行的 `logger.error(..., exc_info=True)` 修正为 `logger.exception(...)`。
2. **标准库 `InterceptHandler` 与全仓日志导入唯一化**：
   - 在 `logging.py` 实现标准 Loguru `InterceptHandler(logging.Handler)`，于 `configure_logging()` 中设置 `logging.basicConfig(handlers=[InterceptHandler()], level=0, force=True)`，并对高频啰嗦的底层第三方 logger（`httpx`、`httpcore`）默认钳制在 `WARNING`（除非 `effective.log_level == "DEBUG"`），保留 `fred/client.py` 的 `_FREDHTTPLogFilter` 双重保险；
   - 将全仓 13 个自有生产模块的 `import logging` / `logging.getLogger(__name__)`（注：`apps/backend/src/ditto_apps/scripts/bounded_output.py` 若为独立离线脚本工具核对后按需保留或收口）及 12 处裸 `from loguru import logger` 全部统一为 `from ditto_platform.foundation import logger`；
   - 修复全部 5 处语法误用：
     - `derived_artifact_writer.py:397` → `logger.opt(exception=True).warning("Failed to clean up temp file", event="derived_temp_cleanup_failed", path=str(path))`；
     - `derived_artifact_writer.py:411` → `logger.debug("Kept non-empty version directory", path=str(directory))`；
     - `golden.py:109` → `logger.debug("Ignored invalid TickerSpec", item=repr(item))`；
     - `evaluation/evaluator/_helpers.py:102,245` 与 `registry/infra/notification.py:36` → 去掉 `exc_info=True`，改用 `logger.opt(exception=True).debug(...)`。
3. **Sink 流向、`console` `{extra}` 渲染与错误日志文件命名**：
   - `configure_logging()` 控制台 Sink 改绑 `sys.stderr`；
   - `console` 格式采用动态格式化函数：在原 `{time} | {level} | {name}:{function}:{line} | {message}` 后，若存在业务 `extra` 键值（排除内部键），以 `key=value` 紧凑追加并在末尾保留异常堆栈渲染；
   - 错误日志文件按格式动态命名：`ditto_error.jsonl`（JSON 模式）与 `ditto_error.log`（文本模式）。
4. **`spawn` 子进程日志与关联上下文闭环**：
   - 新增轻量幂等入口 `configure_worker_logging(log_dir: Path, *, environment: Environment, log_level: str | None = None)`：在 `spawn` 子进程内初始化 `stderr` + `<log_dir>/ditto_worker.jsonl`（启用 `enqueue=True`、同样的 `20 MiB × 5` `.gz` 轮转）；
   - 在 `execute_wave_in_subprocess(wave, target_date_iso, state_root, *, run_id: str = ..., request_id: str | None = None)` 与 `apps/backend/src/ditto_apps/jobs/flows/backtest.py` 子进程入口显式调用 `configure_worker_logging` 并包裹 `with logger.contextualize(entrypoint="subprocess", run_id=run_id, request_id=request_id, worker_pid=os.getpid()):`。
5. **宽事件去噪与关联键正交化**：
   - `HTTPObservabilityMiddleware`：
     - 移除 `INFO` 级 `http_request_started`（降为 `DEBUG` 或仅保留单条终态宽事件 `http_request_completed`）；
     - 无外部追踪头时令 `trace_id = request_id`（保持 `X-Request-ID` 与 `X-Trace-ID` 响应头及 `ErrorResponse` 100% 契约兼容，同时单键闭合）；
     - 对 `/healthz`、`/readyz` 的 `200` 响应以及 `StaticWebMiddleware` 命中的静态文件请求，将终态完成日志降为 `DEBUG`（非 `200`/`5xx` 仍按 `WARNING`/`ERROR` 输出）；终态日志级别按状态码分级（`<400 -> INFO`、`400..499 -> WARNING`、`>=500 -> ERROR`）；删除 `routes/system.py:160` 冗余的 `logger.info("Status endpoint accessed")`。
   - `observe_provider_request`（`packages/data/src/ditto_data/sources/http_evidence.py`）：
     - 移除 `provider_request_start` `INFO` 日志；单次出站标识改名为 `provider_request_id = uuid4().hex`（严禁覆盖 `request_id`）；耗时字段统一为 `duration_ms = round((perf_counter() - clock) * 1000.0, 2)`；正常 `2xx` 完成态降为 `DEBUG`，`http_error` / `timeout` / `request_error` 升为 `WARNING` 并保留 `failure_detail(error)`。
6. **Python 技术栈首批现代化替换（`xxhash` 卸载、`pyrate-limiter` 全源限流统一、`python-calamine` Excel 2 合 1、`scipy` 显式授权与 `duckdb` 独立研究组）**：
   - **卸载 `xxhash`**：核实全仓零生产引用后删除 `packages/platform/src/ditto_platform/foundation/util/checksum.py`、`packages/data/src/ditto_data/config/dataset_checksum.py` 及其自测文件与 `__init__.py` 导出，从 `pyproject.toml` 移除 `xxhash>=3.5,<4`；
   - **`limits → pyrate-limiter>=4.5,<5`**：从 `pyproject.toml` 移除 `"limits>=3.5,<6"` 并声明 `"pyrate-limiter>=4.5,<5"`（0 传递依赖）；基于 `pyrate_limiter`（`MonotonicClock`、`GCRA` / `SlidingWindowLog`、`Limiter.try_acquire(..., blocking=True)`）统一重构 `packages/data/src/ditto_data/sources/tushare/utils/rate_limiter.py` 与 `packages/data/src/ditto_data/sources/throttle.py`（`MinIntervalThrottle`，保持运行时动态调整 `min_interval` 的 `fuyao` 退避契约兼容），消除 `0.1s` 盲轮询并为跨进程 `SQLiteBucket` 留出标准接缝；同步修复 `tushare/adapters/etf.py:10` 直接捕获 `tenacity.RetryError` 的泄漏；
   - **`openpyxl + xlrd → python-calamine>=0.3,<1`**：从 `pyproject.toml` 移除 `"openpyxl>=3.1,<4"` 与 `"xlrd>=2.0,<3"`，新增 `"python-calamine>=0.3,<1"`（预编译 `cp313` 三平台 Rust Wheel，0 传递依赖）；在 `packages/execution/src/ditto_execution/statements/parsers.py` 用 `python_calamine.CalamineWorkbook.from_filelike(io.BytesIO(raw))` 统一 `_decode_xlsx_bytes` 与 `_decode_xls_bytes`（保持 `("xlsx" | "xls")` 编码标签、日期/数值/空单元格格式化与 `StatementParseValidationError` 异常语义 100% 一致），并将 `packages/application/tests/unit/commands/test_a3a_excel_and_reconciliation_unit.py` 中的 `openpyxl.Workbook` / `_FakeBook` Mock 升级为标准库 `zipfile` 最小 OOXML `.xlsx` + 真实最小 BIFF8 `.xls` 字节夹具端到端解码测试；
   - **显式声明并隔离 `scipy` + 新增可选 `research` 依赖组**：在 `[project].dependencies` 显式声明 `"scipy>=1.14,<2"`（已由 `cvxpy` 锁定在 `uv.lock`，零新增生产包），在 `tooling/quality/package_hygiene.py` 增加 `scipy` 仅允许 `ditto_portfolio` 与 `ditto_analysis` 导入的边界规则（对标 `cvxpy` 隔离）；在 `[dependency-groups]` 新增独立 `research = ["duckdb>=1.2,<2"]`（不并入 `dev`/`build`，保持生产容器与常规 CI 零膨胀）。

### 2. OpenTelemetry SDK 与死遥测骨架彻底清退规格（`G7B`）

1. **移除 OTel 生产依赖与内部死模块**：
   - 从 `pyproject.toml` `[project].dependencies` 移除 `"opentelemetry-api>=1.28,<2"` 与 `"opentelemetry-sdk>=1.28,<2"`，运行 `uv lock` 与 `uv sync --locked` 验证 `opentelemetry-sdk` 与 `opentelemetry-semantic-conventions` 彻底退出 `uv.lock`；
   - 删除以下零生产价值模块及对应纯自测文件：
     - `packages/kernel/src/ditto_kernel/tracing.py`（及 `pyproject.toml` 第 242 行 `ANN401` 豁免）；
     - `packages/platform/src/ditto_platform/foundation/observability/tracing.py`、`metrics/`、`testing.py`（保留精简后的 `config.py`、`logging.py`、`_lifecycle.py`、`_registry.py` 专职管理结构化日志生命周期）；
     - `packages/{data,features,strategy,portfolio,risk,execution,backtest}/src/*/observability/` 下悬空的 `metrics.py`；
     - `apps/backend/src/ditto_apps/operations/workstation_metrics.py` 与 `workstation_trace.py`（保留零 OTel 的 `workstation_performance.py`）。
2. **全仓热路径与调用点净化**：
   - 清理全仓生产源码与测试中残留的 `@traced(...)`、`with span(...):`、`Metrics.*` 调用（含 `main.py` `ORJSONResponse.render`、`middleware.py`、`platform/foundation/cache/core.py` `DataCache`、`tushare/adapters/*`、`application/processes/execution/backtest_process.py` & `backtest_metrics.py`）；
   - 简化 `apps/backend/src/ditto_apps/registry/infra/observability.py`（`ObservabilityProvider` 仅初始化/关闭日志系统，移除 `pyproject.toml` 第 244 行 `ANN401` 豁免）；
   - 清理 `config/{development,testing,production}/observability.env` 中已失效的 `TRACING_*` / `METRICS_*` 键（`ObservabilityConfig` 与 `ObservabilitySettings` 保持 `ConfigDict(extra="ignore")`，确保用户本机已有 `.env` 携带旧键时平滑兼容零报错）。
3. **架构边界与防回潮静态门禁**：
   - 同步更新 `tach.toml` 模块清单与接口导出、`docs/architecture/public-api.md`、`docs/architecture/boundaries-and-abstraction-standards.md` 末尾过时的 `@traced` 检查说明及 `apps/backend/docs/configuration.md`；
   - 在 `pyproject.toml` Ruff 配置与 `tooling/quality/package_hygiene.py` 建立双重静态守卫：
     1. 扩展 Ruff `[tool.ruff.lint.flake8-tidy-imports.banned-api]` 封禁 `opentelemetry`、`openpyxl`、`xlrd`、`limits`、`xxhash` 回潮，并启用 Ruff `ASYNC`（`flake8-async`）拦截 `--workers 1` 单事件循环 `async def` 内的同步阻塞调用；
     2. 在 `package_hygiene.py` 限定 `scipy` 仅允许 `ditto_portfolio` / `ditto_analysis` 导入，并禁止除 `ditto_platform.foundation.observability.logging` 外的业务生产模块导入标准库 `logging` 或直接 `from loguru import logger`（强制统一走 `ditto_platform.foundation`）。

---

## 逐批次原子执行计划与量化退场门（Step-by-Step Execution Plan）

| 批次 | 主要触达模块 / 文件范围 | 有序执行步骤 | 验证命令与量化退场门（Exit Criteria） |
| --- | --- | --- | --- |
| **`G7A`**<br>日志单栈/子进程/脱敏闭环 + `pyrate-limiter` / `python-calamine` / `scipy` / `duckdb` 栈升级 | - `pyproject.toml` & `uv.lock`<br>- `packages/platform/src/ditto_platform/{foundation/observability/logging.py,foundation/util/checksum.py,services/notification/channels/webhook.py}`<br>- `packages/data/src/ditto_data/{sources/http_evidence.py,sources/throttle.py,sources/tushare/utils/rate_limiter.py,config/dataset_checksum.py}`<br>- `packages/execution/src/ditto_execution/statements/parsers.py`<br>- 13 个 `import logging` 模块 & 5 个语法误用模块<br>- `apps/backend/src/ditto_apps/{middleware.py,jobs/scheduler.py,jobs/flows/backtest.py,api/routes/system.py}` | 1. 增强 `failure_detail()` 路径密钥掩码并修复 `WebhookSender` 裸 `str(e)` 与 `exc_info=True`<br>2. 在 `configure_logging()` 落地 `InterceptHandler`、`sys.stderr` 输出、`console` `{extra}` 紧凑渲染与 `ditto_error.jsonl` 命名；收口 13 处 `logging.getLogger`、12 处裸 `from loguru` 及 5 处 `%s`/`exc_info=True` Bug<br>3. 落地 `configure_worker_logging` 打通 `spawn` 子进程 `ditto_worker.jsonl` + `(run_id, request_id)` 透传<br>4. 收敛 `HTTPObservabilityMiddleware`（单条宽事件、`trace_id = request_id`、探针/静态资源降 `DEBUG`）与 `observe_provider_request`（`provider_request_id`、`duration_ms`、2xx 降 `DEBUG`）<br>5. 卸载 `xxhash`、`limits`、`openpyxl`、`xlrd`，切换 `pyrate-limiter`（收口 `TushareRateLimiter` + `MinIntervalThrottle`）与 Rust `python-calamine`（统一 `.xlsx`/`.xls` 交割单解码），显式声明受控 `scipy` 并添加独立 `[dependency-groups].research`（`duckdb`） | - `uv run --no-sync pytest packages/platform/tests packages/data/tests packages/execution/tests packages/application/tests/unit/commands apps/backend/tests -q`<br>- `task check`<br>- **退场门**：<br>  1. 模拟含 `?key=SECRET` 与 `/services/T1/B2/SECRET` 的 Webhook 异常，落盘日志 100% `<redacted>` 零明文泄露<br>  2. 真实 `spawn` 子进程执行波次任务后，`<log_dir>/ditto_worker.jsonl` 含带 `run_id` 的有效 JSONL 记录<br>  3. CLI `--format json` 命令下 `stdout` 为纯净可解析 JSON，日志全部位于 `stderr`<br>  4. `python-calamine` 端到端真实解码 `.xlsx` 与 BIFF8 `.xls` 交割单（含日期序列号、金额、空行与损坏文件报错）100% 通过<br>  5. 生产环境已清退 `xxhash`、`limits`、`deprecated`、`wrapt`、`openpyxl`、`et-xmlfile`、`xlrd`，且三平台 `uv lock --check` 全绿 |
| **`G7B`**<br>OpenTelemetry SDK 与全仓死遥测骨架彻底清退 + Ruff `ASYNC`/`TID251` & `package_hygiene` 门禁 | - `pyproject.toml`、`uv.lock`、`tach.toml`<br>- `packages/kernel/src/ditto_kernel/tracing.py`<br>- `packages/platform/src/ditto_platform/foundation/{observability/*,cache/core.py}`<br>- 7 个能力包 `observability/metrics.py` 及 90+ 处 `@traced`/`span`/`Metrics.*` 调用文件<br>- `apps/backend/src/ditto_apps/{main.py,middleware.py,registry/infra/observability.py,operations/workstation_*}`<br>- `tooling/quality/package_hygiene.py` & `docs/architecture/public-api.md` | 1. 从 `pyproject.toml` 卸载 `opentelemetry-api` 与 `opentelemetry-sdk` 并更新 `uv.lock`<br>2. 删除 `kernel.tracing`、`platform` OTel tracing/metrics/testing 模块、7 个能力包 `observability/metrics.py` 及 `workstation_trace.py`/`workstation_metrics.py`<br>3. 清空全仓 `@traced`、`span()`、`Metrics.*` 热路径调用（`ORJSONResponse.render`、`DataCache`、`middleware.py` 等）与 `pyproject.toml` 对应 `ANN401` 豁免<br>4. 清理 `config/*/observability.env` 废弃键（保留模型 `extra="ignore"` 兼容），同步 `tach.toml` 与 `public-api.md`<br>5. 启用 Ruff `TID251`（封禁 `opentelemetry`/`openpyxl`/`xlrd`/`limits`/`xxhash`）与 `ASYNC` 规则，并在 `package_hygiene.py` 增加 `scipy` 包级白名单及禁业务模块散引 `logging`/裸 `loguru` 的 AST 门禁与单测 | - `task arch-check`<br>- `task check-contract`<br>- `task verify-push -- --full`<br>- **退场门**：<br>  1. `pyproject.toml` 直接生产依赖收敛至 **26 项**，生产安装环境锁包净减 **8 个**，零 `opentelemetry-sdk` / `opentelemetry-semantic-conventions`<br>  2. 全仓生产源码 `rg "opentelemetry|@traced|METRIC_DEFINITIONS"` 为 **0 命中**<br>  3. OpenAPI `/api/v1` 契约零破坏（`X-Request-ID`、`X-Trace-ID`、`ErrorResponse` 100% 兼容，`task check-contract` 全绿）<br>  4. Ruff `ASYNC`/`TID251` 与 `package_hygiene.py`（含 `scipy` 越界导入拦截与 `logging` 散引拦截）100% 通过 |

---

## Testing Decisions

- **好测试的标准**：验证真实安全边界、跨进程 I/O 留证与协议契约，不测试已删除的内部空转包装器。
- **收敛至 3 处核心测试接缝**：
  1. **日志格式、脱敏与标准库桥接单测接缝（`packages/platform/tests/unit/observability/`）**：
     - 验证 JSONL 多帧异常堆栈、`console` `{extra}` 渲染、`stderr` 隔离、第三方标准库 `logging.getLogger("apscheduler")` 经 `InterceptHandler` 写入 JSONL，以及 `failure_detail()` + `WebhookSender` 对 Query/Userinfo/BotToken/SlackWebhook 路径密钥的全覆盖脱敏。
  2. **跨边界关联 ID、单调限流器与 `spawn` 子进程集成接缝（`apps/backend/tests/` & `packages/data/tests/`）**：
     - 验证 ASGI 请求仅输出 1 条终态宽事件、`X-Request-ID == X-Trace-ID`、`/healthz` 与静态资源在 `INFO` 级别零刷屏、出站 `observe_provider_request` 保留入站 `request_id` 并输出 `provider_request_id` + `duration_ms`；
     - 验证 `BoundedSubprocessExecutor` 真实 `spawn` 子进程落盘 `ditto_worker.jsonl` 且携带 `run_id`；
     - 验证基于 `pyrate-limiter`（`MonotonicClock` / `GCRA`）的 `TushareRateLimiter` 与 `MinIntervalThrottle` 在并发线程与注入时钟下的多级限流、动态间隔退避与日配额重置；验证 `python-calamine` 对真实 `.xlsx` 与 BIFF8 `.xls` 字节流（含日期单元格与损坏载荷）的无 Mock 解码。
  3. **包卫生与契约兼容门禁接缝（`tooling/quality/tests/test_package_hygiene.py` & `apps/backend/tests/contract/`）**：
     - 验证 AST 门禁拒绝 `import opentelemetry`、业务模块 `import logging` 与裸 `from loguru import logger`；验证 Schemathesis 全路由契约测试（含 `X-Request-ID` / `X-Trace-ID` 响应头一致性）100% 通过。

---

## Out of Scope

- 不更换 `loguru` 为 `structlog`（`loguru + orjson` 零传递依赖且已内置 `.gz` 压缩轮转与 `contextvars`，迁移 `structlog` 无净收益），不引入 `msgspec`、`stamina`、`numba` 或 `ta-lib`。
- 不卸载 `tenacity`、`cachebox`、`jinja2`、`dishka`、`apscheduler` 等经审计确认具备明确业务价值与极低传递依赖的成熟组件；`duckdb` 仅放入独立按需 `[dependency-groups].research`，不进入生产容器镜像与生产主查询链路（生产主链路坚持纯 `Polars Lazy` 单引擎）。
- 不修改 HTTP `/api/v1` 任何公开路由 URL、DTO 字段或 `X-Request-ID` / `X-Trace-ID` 响应头契约（确保前端生成的 `schema.d.ts` 与 `transport.ts` 零改动兼容）。
- 不在本票实现 `/api/v1/system/data-health` 的五维数据湖 SLO 与 AIMD 遥测字段扩展（该业务功能归属前置票 [local-222](local-222.md) `G6C`）。
