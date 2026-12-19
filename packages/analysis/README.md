# `packages/analysis`（`ditto_analysis`）

纯研究与复盘统计平面（严禁被生产领域包反向依赖）：负责零 I/O 防过拟合统计检验（Walk-Forward、DSR、CSCV PBO）、四腿执行 Alpha 瀑布与 Brinson–Fachler Carino 复盘核心（`review_cockpit`）及研究判断/次日计划/复盘记录。

本目录作为根单包 Python 工程（[`pyproject.toml`](../../pyproject.toml) `hatchling`）的逻辑能力平面之一，模块依赖方向与公开接口由根 [`tach.toml`](../../tach.toml) 机器强制。

## 规范与验证

- 局部约束与不变量：[AGENTS.md](AGENTS.md)
- 根包公共 API 清单：[public-api.md](../../docs/architecture/public-api.md)
- 跨包放置与边界：[架构快速参考](../../docs/architecture/agent-context-pack.md)
- 定向测试：`uv run --no-sync pytest packages/analysis/tests` · 边界检查：`task arch-check`
