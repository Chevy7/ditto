# Platform 包指南

## 定位与依赖

缓存、并发、配置工具、数据库、存储基类、可观测性与通知等横切基础设施。除获准的 kernel 异常原语外，不依赖业务包。

## 关键不变量

- 零业务逻辑、零领域概念，保持可独立提取。
- 消费者从明确的 `foundation` 或 `services` 叶边界导入。
- 本包只提供配置工具；环境配置加载发生在 apps。
- 通用存储与数据库抽象不得吸收 data/execution/analysis 的领域 schema。

## 公共入口

- `foundation.observability.logging`：`configure_logging`、`logger`，以及 `failure_detail`（抹掉查询串和用户信息的异常原文，供可导出的留证使用）。
- `foundation.primitives`：业务无关的日期规范化（`dates`）、原子写盘与校验和（`io`）、JSON 编解码（`json_codec`）。
- `foundation.storage.row_codec`：面向 SQLite `STRICT` 行映射的强类型解码原语（`row_str`、`row_opt_str`、`row_int`、`row_opt_int`、`row_float`、`row_opt_float`），供 `ditto_analysis`、`ditto_execution` 等领域 SQLite Store 统一解析边界输入。

## 验证与参考

- `uv run --no-sync pytest packages/platform/tests`
- `task arch-check`
- [架构快速参考](../../docs/architecture/agent-context-pack.md) · [边界标准](../../docs/architecture/boundaries-and-abstraction-standards.md) · [可观测性规范](../../docs/architecture/observability-standards.md)
