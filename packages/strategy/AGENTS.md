# Strategy 包指南

## 定位与依赖

策略规格、Alpha pipeline、运行与信号能力。允许依赖 kernel/platform；禁止直接依赖 data/features/portfolio/risk/execution/backtest/analysis/application/apps。

## 关键不变量

- 市场输入由 application/backtest 通过 `StrategyInputBundle` 注入。
- 信号持久化通过 `SignalStore` Protocol 注入，不持有具体 adapter。
- 策略只产出信号和规格；组合、风控与执行由编排层负责。
- `spec_v3/` 提供统一 5 积木 `StrategySpecV3`、排名阈值缓冲换仓（`buffer.py`）、3 态生命周期（`lifecycle.py`）、字段级差异（`diff.py`）、复用的 Block 1+2 `ScreenerBlockRunner`（`screener.py`）与持久化 Protocol/SQLite 存储（`store.py`）；跨包消费者应直接从叶模块导入。
- DecisionFrame 列契约变化属于公共行为变化，先 RED 并检查 PIT 安全。

## 验证与参考

- `uv run --no-sync pytest packages/strategy/tests`
- `task arch-check`
- [架构快速参考](../../docs/architecture/agent-context-pack.md) · [PIT skill](../../.agents/skills/ditto-pit-safety/SKILL.md)
