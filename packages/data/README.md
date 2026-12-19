# `packages/data`（`ditto_data`）

数据平台能力平面：负责外部数据源适配（Tushare 15000 积分、FRED ALFRED、`eltdx`）、五域存储中的 `reference`/`catalog`/`lake` 读写、L0/L1/L2 分级 DQ 隔离及 `QueryClock` 业务时间 PIT 查询。

本目录作为根单包 Python 工程（[`pyproject.toml`](../../pyproject.toml) `hatchling`）的逻辑能力平面之一，模块依赖方向与公开接口由根 [`tach.toml`](../../tach.toml) 机器强制。

## 规范与验证

- 局部约束与不变量：[AGENTS.md](AGENTS.md)
- 根包公共 API 清单：[public-api.md](../../docs/architecture/public-api.md)
- 跨包放置与边界：[架构快速参考](../../docs/architecture/agent-context-pack.md)
- 权威数据手册：[docs/data-manual.md](docs/data-manual.md)
- 定向测试：`uv run --no-sync pytest packages/data/tests` · `task pit` · 边界检查：`task arch-check`
