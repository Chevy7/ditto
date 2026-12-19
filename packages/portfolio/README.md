# `packages/portfolio`（`ditto_portfolio`）

组合会计与调仓平面：负责三账户（`Model` / `Paper` / `Manual`）单事件账本投影估值、现金与持仓守恒、缓冲换仓与风险平价/波动率倒数/CVXPY 目标权重求解。

本目录作为根单包 Python 工程（[`pyproject.toml`](../../pyproject.toml) `hatchling`）的逻辑能力平面之一，模块依赖方向与公开接口由根 [`tach.toml`](../../tach.toml) 机器强制。

## 规范与验证

- 局部约束与不变量：[AGENTS.md](AGENTS.md)
- 根包公共 API 清单：[public-api.md](../../docs/architecture/public-api.md)
- 跨包放置与边界：[架构快速参考](../../docs/architecture/agent-context-pack.md)
- 定向测试：`uv run --no-sync pytest packages/portfolio/tests` · 边界检查：`task arch-check`
