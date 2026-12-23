# 跨阶段实施蓝图（`docs/plans/`）

当前单票实施规格、活跃 Frontier、排期依赖与交接统一维护在 [`docs/tasks/`](../tasks/README.md)，遵循 [任务记录约定](../agents/issue-tracker.md) 与 [交付约定](../engineering/development-workflow.md)。数据湖权威规范见 [数据平台权威手册 v3.7](../../packages/data/docs/data-manual.md)。

本目录仅保留**尚未全部完结的跨阶段总纲蓝图**与任务撰写提纲：

| 文档 | 状态 | 说明 |
| --- | --- | --- |
| [2026-12-17-ditto-v15-craft-and-sota-final-closure-roadmap.md](2026-12-17-ditto-v15-craft-and-sota-final-closure-roadmap.md) | Active (`Pre-v0.1.0 Seal-Off`) | V15 真实视觉工艺重构、全栈命名/Schema/API/架构规范治理、39 表多资产量化 SOTA 与个人实盘信任闭环总纲（前置底座 Phase G1–G8 `local-212..215`、`local-217..224` 及 Stage S2–S5 `local-202`/`203`/`204`/`216` 均已合入核销；当前唯一无阻塞终局封板 Frontier 为 [`local-225`](../tasks/tickets/local-225.md)） |
| [task-template.md](task-template.md) | Active | 新建复杂任务票面时的结构提纲参考 |

已 100% 合入主干或已被现行架构取代的历史计划均已按 [知识生命周期](../engineering/knowledge-lifecycle.md) 退出当前工作树（可通过 `git show 782f3a22c:docs/plans/<filename>` 查阅），长期架构结论均已沉淀入 [`docs/adr/`](../adr/README.md)。
