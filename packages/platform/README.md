# `packages/platform`（`ditto_platform`）

横切技术基础设施平面：提供业务无关的分层环境配置加载器、SQLite 连接池与 `PRAGMA user_version` 顺序迁移器、文件/跨进程锁、Loguru 结构化观测与分级告警通知适配。

本目录作为根单包 Python 工程（[`pyproject.toml`](../../pyproject.toml) `hatchling`）的逻辑能力平面之一，模块依赖方向与公开接口由根 [`tach.toml`](../../tach.toml) 机器强制。

## 规范与验证

- 局部约束与不变量：[AGENTS.md](AGENTS.md)
- 根包公共 API 清单：[public-api.md](../../docs/architecture/public-api.md)
- 跨包放置与边界：[架构快速参考](../../docs/architecture/agent-context-pack.md)
- 定向测试：`uv run --no-sync pytest packages/platform/tests` · 边界检查：`task arch-check`
