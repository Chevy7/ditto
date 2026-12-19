# Data 包指南

## 定位与依赖

数据平台，负责外部数据源、摄取、存储、查询、质量与 PIT 可见性。允许依赖 `kernel` 和获准的 `platform.foundation`；禁止依赖上层能力包、application 或 apps。

## 关键不变量

- 外部消费者通过 domain service 访问数据，不直接实例化 storage reader/writer。
- 查询严格按业务时间 `QueryClock(as_of_date, phase)` 与半开版本区间 fail closed，并传播数据湖代际身份。
- rolling/shift/as-of join 与因子输入改动必须使用 `ditto-pit-safety`；五域存储（`workstation`/`reference`/`catalog`/`lake`/`runtime`）、四波次摄取与分级 DQ 改动必须使用 `ditto-data-lake-v2`。
- 摄入保留水位、代际与质量证据；写入不可绕过 L0/L1/L2 DQ 门禁与核心列非空率 SLA。

## 验证与参考

- `uv run --no-sync pytest packages/data/tests`
- `task pit`
- [架构快速参考](../../docs/architecture/agent-context-pack.md) · [PIT skill](../../.agents/skills/ditto-pit-safety/SKILL.md) · [Data Lake v2 skill](../../.agents/skills/ditto-data-lake-v2/SKILL.md)
- 权威规范：[数据平台权威手册 v3.0](docs/data-manual.md)
