# 核实 KLineChart Pro 的工作台能力和维护链

- 本地 ID：local-111
- 状态：已完成（研究）
- 标签：wayfinder:research
- 负责人：chevy（KLineChart Pro 研究代理代办）
- 父票：[Ditto 行情图表引擎选型地图](local-108.md)
- Blocked by：无
- 创建／更新：2026-11-29
- GitHub 同步：未同步；URL：无

## Question

核实 KLineChart Pro 与 KLineChart 核心的版本相容性、现成工作台能力、数据源与依赖、许可，以及 React、中文、复权和离线使用的接入成本。

## 2026-11-29 Resolution

隔离发布包实测，Pro `0.1.1` 配核心 `10.1.1` 不能完成模块导入，锁 `9.8.12` 可加载自供日线，但重现切标的时行情身份错误且公开 API 缺销毁。该壳适合作为中文证券工具栏参考。[KLineChart Pro 与 Ditto 的接入边界](../../../research/chart-engines-2026-11-29/klinechart-pro.md)
