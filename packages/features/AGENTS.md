# Features 包指南

## 定位与依赖

因子、表达式、衍生数据、物化与评估平面。允许依赖 kernel/platform；禁止直接依赖 data 或 strategy/portfolio/risk/execution/backtest/analysis/application/apps。

## 关键不变量

- Factor Lab 跨表内存面板引擎（`ditto_features.panel`，含 `ext.<name>` 外部信号协议、可交易/排雷掩码、MAD/行业/CNE6-Lite 6 风格正交化、面板构建与组合器）与统计诊断（Rank IC/IR、Newey-West HAC、分组单调性、衰减）保持纯 Polars 向量化与零隐式外部 I/O；通过消费者窄端口 `FactorLakePort`、`FactorCatalogPort` 与 `ReferenceReaderPort` 接收数据湖输入。
- expression 不依赖 materialization；因子定义依赖 expression/spec，不依赖编排层。
- 市场与财务输入由 `application`/`backtest` 按 `QueryClock` 注入，不直接依赖 `data`。
- rolling（左闭）、shift、join 与因子可见性改动必须使用 `ditto-pit-safety` 并附未来哨兵测试。

## 验证与参考

- `uv run --no-sync pytest packages/features/tests`
- `task pit`
- [架构快速参考](../../docs/architecture/agent-context-pack.md) · [PIT skill](../../.agents/skills/ditto-pit-safety/SKILL.md) · [因子评估最佳实践](../../docs/research/quantitative-factor-evaluation-best-practices.md)
