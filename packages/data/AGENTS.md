# Data 包指南

## 定位与依赖

数据平台，负责外部数据源、摄取、存储、查询、质量与 PIT 可见性。允许依赖 `kernel` 和获准的 `platform.foundation`；禁止依赖上层能力包、application 或 apps。

## 关键不变量

- 外部消费者通过 domain service 访问数据，不直接实例化 storage reader/writer。
- 查询严格按业务时间 `QueryClock(as_of_date, phase)` 与半开版本区间 fail closed，并传播数据湖代际身份。
- rolling/shift/as-of join 与因子输入改动必须使用 `ditto-pit-safety`；五域存储（`workstation`/`reference`/`catalog`/`lake`/`runtime`）、四波次摄取与分级 DQ 改动必须使用 `ditto-data-lake-v2`。
- 摄入保留水位、代际与质量证据；写入不可绕过 L0/L1/L2 DQ 门禁与核心列非空率 SLA。
- Polars 行列表/外部 JSON 构帧禁止裸用默认 100 行推断：写湖表一律传显式 `schema=get_lake_schema(...)`，其余行列表传 `schema=` 或 `infer_schema_length=None`，列字典解析外部 JSON 传 `strict=False`（由架构单测 `test_polars_dataframe_constructors_avoid_truncated_schema_inference` 机审门禁）。
- 新增或修改上游网关/代理错误码映射时，将端点级无权限响应（含 HTTP 200 包装的业务 `code=403` / `50101` / `2002`）归类为不可重试 `SOURCE_PERMISSION_DENIED`；严禁把全局鉴权（`401`/`40101`）或限流（`429`/`40203`）误判为可选降级。
- `topology="grid"` 且 `auxiliary_permission_degradable=True` 的可选辅助表不得设为 `C0`/`C1`（避免上游偶发单日缺口硬阻断 `calendar_hole_audit`）。

## 验证与参考

- `uv run --no-sync pytest packages/data/tests`
- `task pit`
- [架构快速参考](../../docs/architecture/agent-context-pack.md) · [PIT skill](../../.agents/skills/ditto-pit-safety/SKILL.md) · [Data Lake v2 skill](../../.agents/skills/ditto-data-lake-v2/SKILL.md)
- 权威规范：[数据平台权威手册 v3.0](docs/data-manual.md)
