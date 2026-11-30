# Ditto 行情图表引擎选型地图

- 本地 ID：local-108
- 状态：调研已完成（初步选型建议待采纳）
- 标签：wayfinder:map
- 负责人：chevy（当前会话代办）
- 父票：无；关联 [全站体验迭代与逐批验收规格](local-058.md)
- Blocked by：无
- 创建／更新：2026-11-29
- GitHub 同步：未同步；URL：无

## Destination

为 Ditto 的标的日线和研究复盘给出单引擎、替换或按工作面混用的选型建议，说明触发改选的产品能力、正确性与运行证据。

## Notes

以 [Ditto 产品范围](../../../../apps/web/PRODUCT.md)、当前 Chart Cockpit 消费者及 [个股图层计划](../../../design/2026-11-19-ditto-workstation-ux-plan.md#统一迭代计划) 为基准。外部能力按官方源码、发布包、文档和许可核实。PIT、复权、来源证据与存量研究的重开要求沿用 Ditto 现有语义。[选型报告与同输入验证](../../../research/2026-11-29-ditto-chart-engine-selection.md)

同日收录[从零建设复评与初步决策建议](../../../research/2026-11-29-ditto-chart-engine-selection.md#从零建设复评与初步决策建议)，含设计与日用任务、公开混用案例及采纳条件。

## Decisions so far

- [核实 Lightweight Charts 的现有能力和扩展上限](local-110.md) · 现有底座适合已确认的标的与研究任务。
- [核实 LuxAlgo Vela 的开源接入边界](local-109.md) · OSS 的完整绘图工作区具有条件性价值。
- [核实 KLineChart Pro 的工作台能力和维护链](local-111.md) · 发布包与当前核心不相容，旧核心组合仅作交互参考。

## Not yet specified

待维护者采纳初步选型建议，并按报告中的日用场景裁定是否启动 Vela 工作区试用。

## Out of scope

生产依赖增改、整站图表迁移、盘中行情与订单流扩展归后续实施决策。
