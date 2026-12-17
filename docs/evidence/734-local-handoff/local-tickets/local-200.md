# local-200 · Stage A4：开放研究生态、多资产 SOTA 纵深与肥尾风控/架构瘦身

- 本地 ID：`local-200`
- 状态：`ready-for-agent`
- 标签：`ready-for-agent`
- 负责人：antigravity
- 父票：无（Apex SOTA 总纲 Stage A4，见 [总纲蓝图](../../../plans/2026-12-17-ditto-apex-sota-closure-roadmap.md)）
- 关联：[local-199](local-199.md)
- Blocked by：[local-199](local-199.md)
- 创建：2026-12-17 · 更新：2026-12-17
- GitHub 同步：无

## Problem Statement

个人全栈量化研究员需要跳出纯 Web DSL 上限：在后端不引入 LightGBM/PyTorch 重依赖前提下，缺乏面向 Jupyter 的薄 Python SDK 门面、外部 Alpha 信号表（Parquet/CSV）直连回测与实盘、持久化 SQLite 自定义因子库、多策略联合资金池 Track 2 真实轧差回测、可转债/GC001 逆回购/股指期货 Beta 中性对冲、CVaR/肥尾 VaR 与因子拥挤度衰减预警，以及消除零消费生产 OTel 热路径和更新过期产品文档。

## Solution & Acceptance

分 3 批原子提交（`A4A` `ditto.research` + 外部 Alpha 信号协议 + SQLite 因子库 → `A4B` 联合资金池 Track 2 轧差 + 可转债/GC001/期指对冲 → `A4C` 肥尾风控/拥挤度 + 架构瘦身 + 文档同步），通过全量后端/前端/契约/PIT/系统 E2E 与对抗审查验收。
