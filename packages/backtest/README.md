# `packages/backtest`（`ditto_backtest`）

双速回测模拟平面：提供 Track 1 全内存 Polars 向量化快速初筛（支撑二维参数热图）与 Track 2 逐日模拟 A 股 T+1/涨跌停/停牌/分红拆合的写实事件驱动终验及绩效统计。

本目录作为根单包 Python 工程（[`pyproject.toml`](../../pyproject.toml) `hatchling`）的逻辑能力平面之一，模块依赖方向与公开接口由根 [`tach.toml`](../../tach.toml) 机器强制。

## 规范与验证

- 局部约束与不变量：[AGENTS.md](AGENTS.md)
- 根包公共 API 清单：[public-api.md](../../docs/architecture/public-api.md)
- 跨包放置与边界：[架构快速参考](../../docs/architecture/agent-context-pack.md)
- 定向测试：`uv run --no-sync pytest packages/backtest/tests` · `task pit` · 边界检查：`task arch-check`
