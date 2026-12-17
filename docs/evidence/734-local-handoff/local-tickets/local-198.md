# local-198 · Stage A2：V15 像素级实装、图表/编辑器/表格重构与真实 React 视觉门

- 本地 ID：`local-198`
- 状态：`ready-for-agent`
- 标签：`ready-for-agent`
- 负责人：antigravity
- 父票：无（Apex SOTA 总纲 Stage A2，见 [总纲蓝图](../../../plans/2026-12-17-ditto-apex-sota-closure-roadmap.md)）
- 关联：[local-197](local-197.md) · [local-199](local-199.md) · [DESIGN.md](../../../../apps/web/DESIGN.md)
- Blocked by：[local-197](local-197.md)
- 创建：2026-12-17 · 更新：2026-12-17
- GitHub 同步：无

## Problem Statement

当前生产 React 应用存在显著的“V15 原型→实装鸿沟”：4 级表面 Token 同值导致 35 个二级按钮隐形、圆角 218 处 8/12px 与 144 处 3/4px 分裂、Geist Mono 缺 600 字重且 50 处 `font-mono` 回退系统字体、统计热图色阶非单调、Manual 色撞 Warning 色、`?` 弹窗纯色遮屏、`/instruments/$id` 图头占 500px 且缺价格/涨跌、`ChartCockpit` 切主题/指标毁缩放与三图层撞车、Factor IDE 原生 `<textarea>` 抖页 160px、`DittoTable` 5000 股虚拟滚动行高漂移且展开 1 行卡死、`.hairline-band`/`.num-currency` 零业务使用、缺少真实 React 生产截图与 Token 工艺门禁。

## Solution & Acceptance

分 3 批原子提交（`A2A` Token/排印/壳层 → `A2B` ChartCockpit/CodeMirror 6/DittoTable → `A2C` 五大高频页 V15 对齐与真实 React 视觉回归门），确保 `task web-ci`（初始 JS `<= 300 KiB` gzip）、4 向 WCAG 对比度、Token 工艺检查门与双主题 Axe 0 违规全部通过。
