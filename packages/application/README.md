# `packages/application`（`ditto_application`）

跨能力 CQRS 应用编排平面：通过 `commands`、`queries`、`processes` 与 `providers` 编排并列领域能力包（四波次摄取、分层信号门、因子/双速回测、三账户对比、五域热备恢复），自身不承载传输协议细节。

本目录作为根单包 Python 工程（[`pyproject.toml`](../../pyproject.toml) `hatchling`）的逻辑能力平面之一，模块依赖方向与公开接口由根 [`tach.toml`](../../tach.toml) 机器强制。

## 规范与验证

- 局部约束与不变量：[AGENTS.md](AGENTS.md)
- 根包公共 API 清单：[public-api.md](../../docs/architecture/public-api.md)
- 跨包放置与边界：[架构快速参考](../../docs/architecture/agent-context-pack.md)
- 定向测试：`uv run --no-sync pytest packages/application/tests` · 边界检查：`task arch-check`
