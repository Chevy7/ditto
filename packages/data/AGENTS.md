# Data 包指南

## 定位与依赖

数据平台，负责外部数据源、摄取、存储、查询、质量与 PIT 可见性。允许依赖 `kernel` 和获准的 `platform.foundation`；禁止依赖上层能力包、application 或 apps。

## 关键不变量

- 外部消费者通过 domain service 访问数据，不直接实例化 storage reader/writer。
- 查询严格按业务时间 `QueryClock(as_of_date, phase)` 与半开版本区间 fail closed，并传播数据湖代际身份。
- rolling/shift/as-of join 与因子输入改动必须使用 `ditto-pit-safety`；五域存储（`workstation`/`reference`/`catalog`/`lake`/`runtime`）、四波次摄取与分级 DQ 改动必须使用 `ditto-data-lake`。
- 摄入保留水位、代际与质量证据；写入不可绕过 L0/L1/L2 DQ 门禁与核心列非空率 SLA。
- Polars 行列表/外部 JSON 构帧禁止裸用默认 100 行推断：写湖表一律传显式 `schema=get_lake_schema(...)`，其余行列表传 `schema=` 或 `infer_schema_length=None`，列字典解析外部 JSON 传 `strict=False`（由架构单测 `test_polars_dataframe_constructors_avoid_truncated_schema_inference` 机审门禁）。
- 上游错误先按[响应解析](src/ditto_data/sources/tushare/transport/gateway_response.py)区分业务码与消息，再按[端点拒绝判定](src/ditto_data/sources/tushare/proxy_probe.py)和数据集降级资格处理。不得按单个错误码统一跳过。全局鉴权失败、限流和参数错误不得降级为可选缺失。
- `topology="grid"` 且 `auxiliary_permission_degradable=True` 的可选辅助表不得设为 `C0`/`C1`（避免上游偶发单日缺口硬阻断 `calendar_hole_audit`）。

## 验证与参考

- `uv run --no-sync pytest packages/data/tests`
- `task pit`
- [架构快速参考](../../docs/architecture/agent-context-pack.md) · [PIT skill](../../.agents/skills/ditto-pit-safety/SKILL.md) · [Data Lake skill](../../.agents/skills/ditto-data-lake/SKILL.md)
- 权威规范：[数据平台权威手册 v3.0](docs/data-manual.md)
