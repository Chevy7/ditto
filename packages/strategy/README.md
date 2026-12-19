# `packages/strategy`（`ditto_strategy`）

策略与选股定义平面：负责不可变 5 积木策略规范（`StrategySpecV3`）、3 态生命周期（`Draft / Active / Archived`）、Block 1+2 选股器（Screener v2）与多策略组合配置模型。

本目录作为根单包 Python 工程（[`pyproject.toml`](../../pyproject.toml) `hatchling`）的逻辑能力平面之一，模块依赖方向与公开接口由根 [`tach.toml`](../../tach.toml) 机器强制。

## 规范与验证

- 局部约束与不变量：[AGENTS.md](AGENTS.md)
- 根包公共 API 清单：[public-api.md](../../docs/architecture/public-api.md)
- 跨包放置与边界：[架构快速参考](../../docs/architecture/agent-context-pack.md)
- 定向测试：`uv run --no-sync pytest packages/strategy/tests` · 边界检查：`task arch-check`
