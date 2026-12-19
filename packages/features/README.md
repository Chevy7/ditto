# `packages/features`（`ditto_features`）

因子与特征计算平面：负责 Factor Lab v2 跨表 Polars 内存表达式 DSL（含 `ext.<name>` 外部信号协议）、可交易/排雷掩码、MAD/行业/CNE6-Lite 6 风格正交化及 IC/分组/衰减统计诊断。

本目录作为根单包 Python 工程（[`pyproject.toml`](../../pyproject.toml) `hatchling`）的逻辑能力平面之一，模块依赖方向与公开接口由根 [`tach.toml`](../../tach.toml) 机器强制。

## 规范与验证

- 局部约束与不变量：[AGENTS.md](AGENTS.md)
- 根包公共 API 清单：[public-api.md](../../docs/architecture/public-api.md)
- 跨包放置与边界：[架构快速参考](../../docs/architecture/agent-context-pack.md)
- 定向测试：`uv run --no-sync pytest packages/features/tests` · `task pit` · 边界检查：`task arch-check`
