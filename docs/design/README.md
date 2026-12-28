# Ditto 设计文档索引

当前已实施架构以根/包级 `AGENTS.md`、机器依赖边界（`tach.toml`）和 [架构文档](../architecture/README.md) 为准；Web 产品与设计规范权威为 [`apps/web/PRODUCT.md`](../../apps/web/PRODUCT.md) 与 [`apps/web/DESIGN.md`](../../apps/web/DESIGN.md)；数据湖权威规范为 [`packages/data/docs/data-manual.md`](../../packages/data/docs/data-manual.md)（v3.0）。当前开发任务状态见 [`docs/tasks/`](../tasks/README.md)。

> **大体积视觉二进制分离约定**：交互稿的截图、录像和字体（合计约 73 MB）不进入 Git 仓库，存放在维护者本机 `~/.local/share/ditto/design/` 下与仓库同名的相对路径；仓内仅保留现行 [V15 交互稿](2026-12-16-ditto-workstation-v15/index.html) 轻量源码与 2026-12 核心架构蓝图。早于 2026-12-10 的旧架构设计稿已退出当前工作树（可通过 `git show 782f3a22c:docs/design/<path>` 回溯）。

## V15 工作站交互参照源

- [Ditto V15 工作站交互稿](2026-12-16-ditto-workstation-v15/index.html) · [实屏对照页](2026-12-16-ditto-workstation-v15/review.html) · [V15 复验说明](2026-12-16-ditto-workstation-v15/README.md) · [V15 UI/UX 最终修改计划](2026-12-16-ditto-workstation-v15-design-plan.md)
- [2026-12-15 日用能力与界面设计评审](../research/workstation-ux-2026-12-15/README.md)
- 正式 React 空间建筑与排印实装规格见 [V15 视觉工艺重构与 SOTA 终局收口总纲](../plans/2026-12-17-ditto-v15-craft-and-sota-final-closure-roadmap.md) 及 `local-202`（Stage S2，已核销） / [`local-203`（Stage S3，已核销）](https://github.com/Chevy7/ditto/pull/91)。

## 2026-12 全栈瘦身与现代化设计蓝图

| 文档 | 用途与演进关系 |
|---|---|
| [Ditto 个人量化平台四层评审与瘦身重塑蓝图](2026-12-10-ditto-quant-platform-simplification-blueprint.md) | 四层（数据 / 因子 / 双速回测 / 5 积木策略与四腿复盘）目标架构蓝图，对应 [ADR 0021](../adr/0021-lean-two-tier-data-lake-and-quant-platform-simplification.md) |
| [Ditto 数据层 v2 完整架构与运行规格](2026-12-10-ditto-data-layer-v2-architecture.md) | 五域存储（[ADR 0024](../adr/0024-five-domain-storage-layout-three-sqlite-and-metadata-retirement.md)）、双时相 `QueryClock` PIT、26+ 表黄金湖、4 波次调度与分级 DQ 架构（字段与 SLA 最新权威见 [数据手册 v3.0](../../packages/data/docs/data-manual.md)） |
| [Ditto Workstation UI/UX v2 架构与交互蓝图](2026-12-10-ditto-workstation-ui-v2-blueprint.md) | 前后端融合单轨工作台过渡基线（后已升级演进为 V15 银雾/纯炭 17 路由体系） |
| [Ditto 工程底座、AI Coding Harness、CI/CD 与测试体系现代化蓝图](2026-12-11-ditto-engineering-devops-blueprint.md) | 单一控制面、双栈 AI Harness、本地覆盖率门禁与原生极速工具链（后经 [ADR 0022](../adr/0022-engineering-sealoff-single-package-pnpm-and-embedded-scheduler.md) / [ADR 0023](../adr/0023-delivery-reliability-closure-and-merge-freeze-retirement.md) 封板） |
