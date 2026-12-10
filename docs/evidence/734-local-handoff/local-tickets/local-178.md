# local-178 · Phase 4：按需盘中分钟缓存与日内 PA/ICT 结构复盘下钻

- 本地 ID：`local-178`
- 状态：开放，等待前置 `local-174` 与 `local-177` 完成
- 标签：`ready-for-agent`
- 负责人：未认领
- 父票：[local-173](local-173.md)
- 关联：[ADR 0021](../../../adr/0021-lean-two-tier-data-lake-and-quant-platform-simplification.md) · [数据层 v2 架构规格](../../../design/2026-12-10-ditto-data-layer-v2-architecture.md) · [Workstation UI/UX v2 蓝图](../../../design/2026-12-10-ditto-workstation-ui-v2-blueprint.md) · [local-174](local-174.md) · [local-177](local-177.md)
- Blocked by：[local-174](local-174.md), [local-177](local-177.md)
- 创建：2026-12-10 · 更新：2026-12-10
- GitHub 同步：未同步；URL：无

## 目标与范围

在不引入全市场分钟线仓库、绝不污染 `data/lake/` 日频研究湖与日频回测引擎的前提下，为盘中只读执行参考与已成交标的精细复盘提供**小范围按需 `15m`/`60m` 分钟线缓存与下钻视图**。

## 核心交付项

1. **独立按需分钟缓存服务（`data/intraday_cache/`）**：
   - 实现 `IntradaySliceProvider`，严格限定仅对**自选观察池、当前持仓或已发生交易标的**（围绕成交窗口前后或近 1–2 年）按需拉取并缓存 `{instrument_id}_{freq}.parquet`（总体积软上限控制，配 LRU/TTL 清理策略）；
   - 源端按可用权限适配（优先现有可用日内源，单标的拉取失败时优雅降级提示并回落至日线视图，绝不阻塞复盘页）；
   - 在架构边界中明确隔离：`intraday_cache` 不得被因子评估或日频回测引擎导入消费。
2. **前端切片 4 · 复盘与标的驾驶舱无缝分钟下钻（`/instruments/$id` + `/portfolio/review` 回放抽屉）**：
   - 在 Chart Cockpit 工具条支持一键在 `周线 / 日线 / 60m / 15m` 之间切换（保持观察日与缩放焦点上下文），精确将带成交时间戳的 Manual 成交点锚定到对应分钟 K 线上；
   - 叠加日内关键高低点、成交量异动与可选开盘区间标记，辅助核对 ICT OB/FVG/扫流动性及威科夫次级测试入场质量，并直接关联到成交复盘标签；源端暂不可用时以温和降级徽标回落日线视图而不中断复盘。

## 验收与测试边界

- **接缝 1（隔离存储 + 边界测试）**：验证 `intraday_cache` 命中缓存零重复网络请求、超容量自动清理、上游不可用时优雅回退日线，且不修改 `data/lake/` 或 `lake_generation_id`。
- **接缝 2 & 3（FastAPI + Playwright `task test-system`）**：验证复盘页从日线无缝下钻至 `60m`/`15m` 视图并准确落位成交锚点、缺分钟源时显示明确降级提示；`task arch-check` / `task verify-push` 全绿。
