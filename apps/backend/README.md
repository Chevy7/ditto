# `apps/backend`（`ditto_apps`）

> 局部约束见 [AGENTS.md](AGENTS.md)；跨包边界见 [架构快速参考](../../docs/architecture/agent-context-pack.md)。

Ditto 后端唯一 Python composition root（由根 `pyproject.toml` `hatchling` 统一装配），负责 FastAPI HTTP 接口、Typer CLI（`ditto serve / setup / init / ingest / backfill / query / ops`）、嵌入式 APScheduler 3.11 四波次调度与 Dishka DI 容器组装，自身不承载领域计算逻辑。

## 常用入口

```bash
# 受监督启动隔离 API + Vite Web 开发对
task dev

# 单进程启动完整工作站（同源托管静态前端 + FastAPI + 嵌入式调度器）
uv run --no-sync ditto serve --web-dist apps/web/dist --host 127.0.0.1 --port 8100

# 仅启动单进程后端 API
task server
```

## 关联文档

- [局部架构指南](AGENTS.md) · [应用编排层指南](../../packages/application/AGENTS.md)
- [配置系统手册](docs/configuration.md) · [运维总手册](../../docs/runbooks/ops-manual.md)
