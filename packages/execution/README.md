# `packages/execution`（`ditto_execution`）

交易执行与账本持久化平面：负责目标差量执行计划（`ExecutionPlanner`）、`affordable_buy_quantity` 资金闸、A 股交易现实规则（T+1/涨跌停/分段费率）、Paper 模拟会话及 `workstation.sqlite` 单事件账本与交割单导入对账。

本目录作为根单包 Python 工程（[`pyproject.toml`](../../pyproject.toml) `hatchling`）的逻辑能力平面之一，模块依赖方向与公开接口由根 [`tach.toml`](../../tach.toml) 机器强制。

## 规范与验证

- 局部约束与不变量：[AGENTS.md](AGENTS.md)
- 根包公共 API 清单：[public-api.md](../../docs/architecture/public-api.md)
- 跨包放置与边界：[架构快速参考](../../docs/architecture/agent-context-pack.md)
- 定向测试：`uv run --no-sync pytest packages/execution/tests` · 边界检查：`task arch-check`
