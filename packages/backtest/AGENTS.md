# Backtest 包指南

## 定位与依赖

回测模拟运行时，负责主循环、step chain、数据回放、模拟成交、统计与报告。允许依赖 kernel/data/strategy/portfolio/risk/execution；禁止依赖 features/analysis/application/apps/platform。

## 关键不变量

- 双速回测架构：Track 1（全内存 Polars 向量化初筛与二维参数热图）与 Track 2（逐日模拟 A 股 T+1、板块涨跌停、停牌、分段费率/印花税、股票分红与 ETF 拆合的事件驱动终验）共享策略规范输入，只使用模拟执行，禁止导入真实券商 gateway。
- step chain 各阶段职责单一、可替换、可独立测试。
- 统计计算独立于主循环，不从报告层反向影响执行语义。
- 回放、窗口和数据可见性改动必须使用 `ditto-pit-safety` 与未来哨兵测试。
- 引擎版本到执行口径的映射只在 `ditto_backtest.config`（`sizing_price_field_for`、`funded_buys_only_for`、`same_batch_proceeds_for`）。步骤收引擎版本（`PreTradeStep`，必填）或由它推出的字段（`PlanningStep`、`ExecutionStep`）。新运行默认 0.3.0；重放、续跑与接管沿用清单里的版本。

## 验证与参考

- `uv run --no-sync pytest packages/backtest/tests`
- `uv run --no-sync pytest -m pit`
- [架构快速参考](../../docs/architecture/agent-context-pack.md) · [测试指南](../../docs/engineering/testing.md)
