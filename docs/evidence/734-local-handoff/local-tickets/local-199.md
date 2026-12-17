# local-199 · Stage A3：实盘最后一公里、冷启动闭环与 4K 高频多窗格

- 本地 ID：`local-199`
- 状态：`ready-for-agent`
- 标签：`ready-for-agent`
- 负责人：antigravity
- 父票：无（Apex SOTA 总纲 Stage A3，见 [总纲蓝图](../../../plans/2026-12-17-ditto-apex-sota-closure-roadmap.md)）
- 关联：[local-198](local-198.md) · [local-200](local-200.md)
- Blocked by：[local-198](local-198.md)
- 创建：2026-12-17 · 更新：2026-12-17
- GitHub 同步：无

## Problem Statement

在坚守不直连券商下单红线的前提下，真实个人 A 股/ETF 实盘工作流仍缺：指令篮子半自动导出、券商持仓与资金快照差异对账、真实二进制 `.xlsx`/`.xls` 多券商交割单解析、`ditto setup` 冷启动引导与后台回补进度、`eltdx` 断流实时报价降级、`StrategyPortfolio` 信号过滤与 Paper 绑定、剩余 3 处裸数字 ID 消除、`InstrumentCapitalView` 时点/ETF 修复、全站 CRUD 删除/归档、以及 `ultra-compact` 26–28px 与 2×2 多窗格联动大屏布局。

## Solution & Acceptance

分 3 批原子提交（`A3A` 篮子导出/持仓对账/真 Excel 交割单 → `A3B` 冷启动/备源/多策略接缝/CRUD → `A3C` 26–28px 密度与 2×2 多窗格图表网格），同步更新 OpenAPI 契约与 Web 生成物并通过 `task check-contract` 与 `task test-system`。
