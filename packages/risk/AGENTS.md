# Risk 包指南

## 定位与依赖

盘前/盘后风控、约束、暴露与回撤能力。允许依赖 kernel、portfolio 和 import-linter 明确的 execution order 窄合同；禁止依赖其他业务平面或 platform。

## 关键不变量

- 风控是安全网，不承担策略或交易决策。
- 正常 risk finding 用返回值表达；仅配置失败和契约误用抛异常。
- 约束可组合、可配置，并对边界值提供测试证据。
- `PreTradeContext.sell_proceeds_available` 打开时，同批次已通过的卖单款项立即可用于买单验资，由回测引擎按版本设置。`BUYING_POWER_CHECK` 是跨包的行为键，回测引擎据此缩量，不只是审计标签。
- 估值价缺失、非有限或非正都算不可用（`PreTradeContext.usable_valuation_price`）：卖出款与按资金缩量只按可用的估值价计算，不可用时不计款、不缩量。

## 验证与参考

- `uv run --no-sync pytest packages/risk/tests`
- `task arch-check`
- [架构快速参考](../../docs/architecture/agent-context-pack.md) · [测试指南](../../docs/engineering/testing.md)
