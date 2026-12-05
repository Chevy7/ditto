# Ditto 设计文档索引

当前已实施架构以各包 `AGENTS.md`、机器边界和[架构文档](../architecture/README.md)为准。
目标设计不等于实现完成；任务状态在[本地记录](../evidence/734-local-handoff/README.md)，旧架构材料在 `archive/`。

## 当前设计

| 文档 | 用途 |
|------|------|
| [Graphite 全站 Design Token 调整建议](2026-12-03-graphite-token-change-review.md) | 新版已选 G「矿蓝 × 中性灰」，含日夜参考色、图标与选中行实测，以及其他 Token 调整建议 |
| [当前设计 Token 与工作站成稿差距](2026-12-03-workstation-design-token-assessment.md) | 三稿同视口、官方竞品证据、实际字体与对比度、跨零资金图及分步对照 |
| [全站产品设计与功能评估](2026-12-03-workstation-product-assessment.md) | 39 个业务入口、五域功能取舍、五项产品机会与日用验收顺序 |
| [个人量化工作站设计复评](2026-12-03-personal-quant-workstation-review.md) | 五域 UI/UX、ChartingLens 与 Vela、回测比较首屏图稿，以及正式入口发现和逐批验法 |
| [2026-11-17-personal-quant-data-architecture.md](2026-11-17-personal-quant-data-architecture.md) | 数据架构设计依据；纯 A 股普通研究已实施，当前范围和验收进度见 [local-050](../evidence/734-local-handoff/local-tickets/local-050.md) |
| [2026-08-31-ditto-personal-quant-workstation-system-design.md](2026-08-31-ditto-personal-quant-workstation-system-design.md) | 历史产品/系统设计来源；旧绿地重建和 Agent 排期不覆盖后续已确认边界 |
| [unified-feature-factor-engine/](../../packages/features/docs/design/unified-feature-factor-engine/README.md) | 统一因子/特征引擎设计（表达式编译、物化、IC、PIT 一致性） |
| [2026-09-17-design-queue-decisions.md](2026-09-17-design-queue-decisions.md) | 2026-09 全景评审设计队列裁决（图表/交互/Screener/D17 会话/ML/文本因子，跟踪 epic #192） |

## 归档设计（旧架构时期）

以下文档撰写于旧 engine/analytics/infra/interfaces 架构时期，已于 2026-07-15 归档至 [`archive/`](archive/)，仅作历史参考：

| 文档 | 主题 |
|------|------|
| [archive/PRD.md](archive/PRD.md) | 产品需求文档（产品路线已被 [母版路线图](../roadmaps/ditto-development-roadmap.md) 取代） |
| [archive/01_system_design.md](archive/01_system_design.md) | 旧系统架构（分层、目录、领域模型） |
| [archive/02_data_design.md](archive/02_data_design.md) | 旧数据层（存储、PIT、复权、DQ） |
| [archive/03_engine_design.md](archive/03_engine_design.md) | 旧引擎层（Regime/Factor/Backtest/Risk） |
| [archive/04_deployment_topology.md](archive/04_deployment_topology.md) | 旧部署拓扑 |
| [archive/05_observability.md](archive/05_observability.md) | 旧可观测性方案 |
| [archive/06_roadmap.md](archive/06_roadmap.md) | 旧路线图（Phase 0-3） |
| [archive/07_research_playground.md](archive/07_research_playground.md) | 旧研究环境 |
| [archive/08_risk_constitution.md](archive/08_risk_constitution.md) | 风险宪法 |
| [archive/09_data_quality_design.md](archive/09_data_quality_design.md) | 旧 DQ 设计 |
| [archive/10_data_ingestion_scheduler_design.md](archive/10_data_ingestion_scheduler_design.md) | 旧摄取调度 |
| [archive/11_interfaces_architecture.md](archive/11_interfaces_architecture.md) | 旧 Port 层架构 |
| [archive/12_quant_architecture_alignment.md](archive/12_quant_architecture_alignment.md) | 行业架构对标（LEAN/Zipline/Qlib） |
| [archive/13_golden_dataset_design.md](archive/13_golden_dataset_design.md) | 黄金数据集设计 |

## 相关文档

- [架构规范](../architecture/README.md) — 当前架构权威来源
- [ADR](../adr/README.md) — 架构决策记录
- [计划文档](../plans/README.md) — 实施计划
