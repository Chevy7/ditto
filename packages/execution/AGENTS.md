# Execution 包指南

## 定位与依赖

交易执行平面，负责 OMS、券商 gateway、成交、A 股执行现实、审计与对账。允许依赖 kernel/platform/portfolio；禁止依赖 data/features/strategy/risk/backtest/analysis/application/apps。

## 关键不变量

- Broker Gateway 只表达 Paper 模拟与 recording wrapper；本产品不实现或装配真实券商 adapter。
- 订单、成交和审计状态变化必须可追踪，不允许静默吞错。
- A 股 T+1、涨跌停、费用与滑点语义集中在 execution reality。
- `ExecutionPlanner.plan(target, account_view, trade_date, context)` 的输入由 `ditto_execution.planner.PlanContext` 收拢；回测引擎自 0.2.0 起传 `sizing_price_field="sizing_reference"`。
- `ditto_execution.quantity_rounding.affordable_buy_quantity`（基于 `ditto_kernel.microstructure.round_order_quantity`）是「可用资金含费用买得起的最大数量」的权威实现，回测的盘前缩量与成交资金闸共用它。最低申报量（`truncated_minimum`）只约束资金截断出的量，不约束买得起的量，也由它处理，调用方不要再对返回值套一次下限。
- `Paper` 与 `Manual` 均持久化于 RPO=0 的 `workstation/workstation.sqlite`（`v6` `STRICT`）单事件溯源账本（`ledger_accounts` / `ledger_events`，固化不可变 `(instrument_id, ticker)` 双锚点与生成索引列），强制非负现金、持仓守恒与冲正幂等（改动账本语义须加载 `ditto-data-lake-v2`）。
- 券商交割单解析器归位于 `ditto_execution.statements`；所有私有 SQLite adapter 封装于 `storage/sqlite/*`（`tach.toml` 限制仅包内可见）。

## 验证与参考

- `uv run --no-sync pytest packages/execution/tests`
- `task arch-check`
- [架构快速参考](../../docs/architecture/agent-context-pack.md) · [测试指南](../../docs/engineering/testing.md)
