# Analysis 包指南

## 定位与依赖

研究分析平面，负责研究数据集契约、防过拟合统计验证（`validation/`：Walk-Forward、DSR、CSCV PBO）、研究记录（`research/{judgments,plans,reviews}` 与不可变 artifact 服务）及独立研究存储。允许依赖 `kernel`、`platform`；禁止依赖 data/features/strategy/portfolio/risk/execution/backtest，生产能力包也不得依赖 analysis。

## 关键不变量

- 研究 SQLite 与生产存储隔离。
- `validation/` 与 `review_cockpit/` 仅包含零 I/O 纯函数统计与归因计算（Brinson-Fachler/Carino、4 腿执行 Alpha 瀑布、MAE/MFE + 1R 交易回放与 PIT-safe PA/ICT 指标、标签期望值、复盘日历热力图、活跃因子滚动 IC 健康灯）；`application` 通过隔离的 `ReviewCockpitMathPort` 消费，`apps/backend/registry/review_cockpit.py` 是唯一绑定点。
- storage adapter 留在 `storage/sqlite/*` 叶模块。
- `reports`、`diagnostics`、`screeners` 是 reserved namespace，不得作为现有行为依赖。

## 验证与参考

- `uv run --no-sync pytest packages/analysis/tests`
- `task arch-check`
- [架构快速参考](../../docs/architecture/agent-context-pack.md) · [边界标准](../../docs/architecture/boundaries-and-abstraction-standards.md)
