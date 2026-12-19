# `packages/kernel`（`ditto_kernel`）

共享领域核心原语平面（零第三方依赖、零 I/O）：提供跨能力包共享的不可变值对象（如 `QueryClock`、标识符、金额/数量类型）、抽象 `Protocol`、追踪钩子与基础异常层次。

本目录作为根单包 Python 工程（[`pyproject.toml`](../../pyproject.toml) `hatchling`）的逻辑能力平面之一，模块依赖方向与公开接口由根 [`tach.toml`](../../tach.toml) 机器强制。

## 规范与验证

- 局部约束与不变量：[AGENTS.md](AGENTS.md)
- 根包公共 API 清单：[public-api.md](../../docs/architecture/public-api.md)
- 跨包放置与边界：[架构快速参考](../../docs/architecture/agent-context-pack.md)
- 定向测试：`uv run --no-sync pytest packages/kernel/tests` · 边界检查：`task arch-check`
