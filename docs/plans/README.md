# 跨阶段实施蓝图（`docs/plans/`）

当前单票实施规格、活跃 Frontier、排期依赖与交接统一维护在 [`docs/tasks/`](../tasks/README.md)，遵循 [任务记录约定](../agents/issue-tracker.md) 与 [交付约定](../engineering/development-workflow.md)。数据湖权威规范见 [数据平台权威手册 v3.0](../../packages/data/docs/data-manual.md)。

本目录仅保留**尚未全部完结的跨阶段总纲蓝图**与任务撰写提纲：

| 文档 | 状态 | 说明 |
| --- | --- | --- |
| [2026-12-17-ditto-v15-craft-and-sota-final-closure-roadmap.md](2026-12-17-ditto-v15-craft-and-sota-final-closure-roadmap.md) | Active (`Stage S2–S5`) | V15 真实视觉工艺重构、全栈命名/Schema/API/架构规范治理、29 表多资产量化 SOTA 与个人实盘信任闭环总纲（前置底座 Phase G1–G3 `local-212..215`、`local-217`、`local-218`、`local-219` 均已合入并完成本机实盘签收核销；当前双轨 Frontier 为 [`local-202`](../tasks/tickets/local-202.md) 与 [`local-204`](../tasks/tickets/local-204.md)，后续 [`local-203`](../tasks/tickets/local-203.md) 与 [`local-216`](../tasks/tickets/local-216.md)） |
| [task-template.md](task-template.md) | Active | 新建复杂任务票面时的结构提纲参考 |

已 100% 合入主干或已被现行架构取代的历史计划均已按 [知识生命周期](../engineering/knowledge-lifecycle.md) 退出当前工作树（可通过 `git show 782f3a22c:docs/plans/<filename>` 查阅），长期架构结论均已沉淀入 [`docs/adr/`](../adr/README.md)。
