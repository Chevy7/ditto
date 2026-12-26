# 跨阶段实施蓝图（`docs/plans/`）

当前单票实施规格、活跃 Frontier、排期依赖与交接统一维护在 [`docs/tasks/`](../tasks/README.md)，遵循 [任务记录约定](../agents/issue-tracker.md) 与 [交付约定](../engineering/development-workflow.md)。数据湖权威规范见 [数据平台权威手册 v3.7](../../packages/data/docs/data-manual.md)。

本目录仅保留**尚未全部完结的跨阶段总纲蓝图**与任务撰写提纲：

| 文档 | 状态 | 说明 |
| --- | --- | --- |
| [2026-12-17-ditto-v15-craft-and-sota-final-closure-roadmap.md](2026-12-17-ditto-v15-craft-and-sota-final-closure-roadmap.md) | Completed (`Engineering Merged & :8100 v9 Cutover Done; Pre-Shadow-Run Closure in local-232`) | V15 真实视觉工艺重构、全栈命名/Schema/API/架构规范治理、39 表多资产量化 SOTA、个人实盘信任闭环、Pre-`v0.1.0` 工程封板硬化与产品可信度收口总纲（前期 27 批次、`local-228..230` 及 [`local-227`](../tasks/tickets/local-227.md) `C1 → C5` 全部工程交付已于 2026-12-26 合入 `main@78caa5f52` 并完成本机 Mac mini `:8100` `workstation v9` 实盘切版与 39/39 `doctor` 签收；跟跑前终审闭环由唯一工程 Frontier [`local-232`](../tasks/tickets/local-232.md) `F1 → F3` 承接，完成后经 [`local-227`](../tasks/tickets/local-227.md) `5 + 20` 交易日自然跟跑、跟跑期恢复与 5 人冷读首见终验裁决是否签发 `v0.1.0` Tag） |
| [task-template.md](task-template.md) | Active | 新建复杂任务票面时的结构提纲参考 |

已 100% 合入主干或已被现行架构取代的历史计划均已按 [知识生命周期](../engineering/knowledge-lifecycle.md) 退出当前工作树（可通过 `git show 782f3a22c:docs/plans/<filename>` 查阅），长期架构结论均已沉淀入 [`docs/adr/`](../adr/README.md)。
