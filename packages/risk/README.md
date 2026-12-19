# `packages/risk`（`ditto_risk`）

事前与盘后风险管理平面：负责 `1R` 整手仓位与盘前约束校验（无卖空、单票/申万行业上限）、CNE6-Lite 因子暴露、压力情景及 120 日 Cornish-Fisher/CVaR 肥尾风险度量。

本目录作为根单包 Python 工程（[`pyproject.toml`](../../pyproject.toml) `hatchling`）的逻辑能力平面之一，模块依赖方向与公开接口由根 [`tach.toml`](../../tach.toml) 机器强制。

## 规范与验证

- 局部约束与不变量：[AGENTS.md](AGENTS.md)
- 根包公共 API 清单：[public-api.md](../../docs/architecture/public-api.md)
- 跨包放置与边界：[架构快速参考](../../docs/architecture/agent-context-pack.md)
- 定向测试：`uv run --no-sync pytest packages/risk/tests` · 边界检查：`task arch-check`
