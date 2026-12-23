# Apps 包指南

## 定位与依赖

HTTP API、CLI、嵌入式调度 Jobs 与 DI composition root。常规入口依赖 `application` 和 `platform`；只有 `registry` 可直接装配 data、features、strategy、portfolio、risk、execution、backtest、analysis 实现。

## 关键不变量

- API/CLI/Job 不承载业务逻辑，只做适配和调用应用用例。
- `registry` 是能力实现与外部 adapter 的唯一组装边界。
- API 使用显式 Pydantic 模型和完整类型；嵌入式调度作业的业务编排一律下沉到 `application`。
- 运行时配置只在本包加载，再经 DI 传入其他包。
- `reference.instrument` 新增任何 `asset_class` 时，必须在 [models/metadata.py](src/ditto_apps/models/metadata.py) 的 `_REF_TO_HTTP_ASSET_CLASS` 或 `_NON_HTTP_REFERENCE_ASSET_CLASSES` 中显式登记，避免无过滤 `GET /api/v1/instruments` 500（由架构单测 `test_reference_v3_asset_classes_exhaustively_mapped_in_http_metadata` 机审门禁）。

## 验证与参考

- `uv run --no-sync pytest apps/backend/tests`
- `task arch-check`
- [配置指南](docs/configuration.md) · [架构快速参考](../../docs/architecture/agent-context-pack.md) · [可观测性规范](../../docs/architecture/observability-standards.md)
