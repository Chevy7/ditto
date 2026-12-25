# 跨阶段实施蓝图（`docs/plans/`）

当前单票实施规格、活跃 Frontier、排期依赖与交接统一维护在 [`docs/tasks/`](../tasks/README.md)，遵循 [任务记录约定](../agents/issue-tracker.md) 与 [交付约定](../engineering/development-workflow.md)。数据湖权威规范见 [数据平台权威手册 v3.7](../../packages/data/docs/data-manual.md)。

本目录仅保留**尚未全部完结的跨阶段总纲蓝图**与任务撰写提纲：

| 文档 | 状态 | 说明 |
| --- | --- | --- |
| [2026-12-17-ditto-v15-craft-and-sota-final-closure-roadmap.md](2026-12-17-ditto-v15-craft-and-sota-final-closure-roadmap.md) | Completed (`Baseline Batches Merged; Post-Audit Closure in local-227`) | V15 真实视觉工艺重构、全栈命名/Schema/API/架构规范治理、39 表多资产量化 SOTA、个人实盘信任闭环与 Pre-`v0.1.0` 工程封板硬化总纲（前期 22 批次已于 2026-12-24 完成本机 Mac mini `:8100` `workstation v8` 切版与 39/39 `doctor` 签收；基于同日正式制品全量产品与 V15 UI/UX 独立复评，后续产品可信度止血与“3+1”招牌工作台视觉工艺终局收口统一由 [`local-227`](../tasks/tickets/local-227.md) `C1 → C5` 承接，完成后经 `5 + 20` 交易日影子跟跑与冷读首见终验签发 `v0.1.0` Tag） |
| [task-template.md](task-template.md) | Active | 新建复杂任务票面时的结构提纲参考 |

已 100% 合入主干或已被现行架构取代的历史计划均已按 [知识生命周期](../engineering/knowledge-lifecycle.md) 退出当前工作树（可通过 `git show 782f3a22c:docs/plans/<filename>` 查阅），长期架构结论均已沉淀入 [`docs/adr/`](../adr/README.md)。
