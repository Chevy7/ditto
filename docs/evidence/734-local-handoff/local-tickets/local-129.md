# 纠正市场与自选使用的收盘观察日期

- 本地 ID　local-129
- 状态　已修复待合入（随 [local-174](local-174.md) Batch 1A-2 在 `codex/local-174-batch-1a2-ui-v2-shell-graphite-system` 闭环）
- 标签　`bug`、`in-review`
- 负责人　Antigravity
- 父票　[local-174](local-174.md)；关联[个人量化工作站全站设计复评](local-125.md)、[日用可信状态与具名研究](local-116.md)
- Blocked by　无
- 创建／更新　2026-12-03／2026-12-12
- GitHub 同步　未同步，URL 无

## 复现与影响

2026-12-03，打开本机正式 `/markets`，1280×720 与 390×844 均把 **2027-12-31** 显示为「最近完整交易日」。Web / API `a4f6c8133`，同一契约。只读 `GET /api/v1/ingestion/status` 中 calendar 的 `latest_date=2027-12-31`, `latest_status=success`；同服务 `GET /api/v1/ingestion/close-readiness?view=receipt` 的默认 `trade_date=2026-12-02`、`status=ready`。该回执中 A 股的 `last_available_release.through` 与 ETF 的 `last_available_etf_release.through` 均为 **2026-12-02**。两项日期来自各自发布记录。仅记聚合状态，无个人数据。[现场记录](../../../research/workstation-ux-2026-12-03/browser-evidence.md)

市场页将日历数据集投影为观察锚，格式化只处理失败、未报告和周末。自选工作流还直接用该日期计算报价起止窗口。总览错误标签已经实见；自选消费者由源码确认，本次没有向正式自选写入标的，也没有逐行验证其后果。[数据读取](../../../../apps/web/src/features/markets/api/market-evidence.ts) · [标签](../../../../apps/web/src/features/markets/components/market-view-contracts.ts) · [工作流](../../../../apps/web/src/workflows/market-pages/market-pages.tsx)

## 修复与验收建议

1. 明确 A 股和 ETF 观察用途、发布身份与实际可用交易日。日历覆盖止日可单独展示在 System。使用已有发布证据，缺失则显示未确认或最后可用发布及其日期；不能用客户端当前日期截断未来日历值来充当行情证据。
2. 对照市场总览与自选的标签、报价窗口和返回对象。用同一日历止于明年、两范围最近发布日不同、某范围当前发布失败三例核对。可用结果按自身日期标注，缺证范围不发伪日期的行情请求。
3. 在同身份 Web/API 上复核标签和网络请求范围。若历史回测或固定筛选从详情返回，应恢复原观察日。此票完成前，未来的日历范围不能作为市场首屏正确性的验收依据。

维护者已裁定[PC 混合自选的行情日期](local-058.md#2026-12-03-pc-混合自选的行情日期)。复验第 2 项时，分别核对默认逐行日期，以及切到共同交易日后实际读取的行情与标签。当前票仍待修复及正式验证。

复验补用[共同交易日有单只证券缺报价](local-058.md#共同交易日有单只证券缺报价)的三标的样例，检查目标日有报价与仅有更早报价的行在同一张表中分别读回。

## 闭环修复与实测记录（2026-12-12 · Batch 1A-2）

1. **移除假锚点与跨资产阻断**：删除日历覆盖止日投影（`fetchCalendarStatus`）与 `stock === etf ? stock : null` 阻断；`/markets` 与 `/markets/watchlist` 改为读取独立 `csi_a_share` / `csi_etf_broad` 最新可发布日期与 `POST /api/v1/market/watchlist-quotes` 服务端逐行实际行情日，绝不把 `2027-12-31` 日历尾日当作行情观察日。
2. **后端表图同口径与 PIT 安全**：`WatchlistQuotesQueryService` 接入 `CanonicalDataService` 优先读取发布版 `CanonicalMarket`（与 `MarketChartQueryFacade` 同源，非 legacy ID 范围同样生效，历史 `QueryClock` 严格 fail-closed 绝不回退泄露）；单测与 PIT 未来哨兵（`test_watchlist_quotes_unit.py` + `task pit`）全部通过。
3. **三标的混合自选与共同交易日切换**：`/markets/watchlist` 默认「各看最新」逐行展示实际行情日，落后于市场最新日的资产显式标示「周X待更新」；切换「最近共同交易日」后锁死共同交易日表头，当日缺报价标的显式展示「缺周X报价 (YYYY-MM-DD)」且绝不填 0、绝不拿前一日价格充数、绝不臆测停牌（覆盖 `markets-components.test.tsx` 三标的样例及真实 Chromium E2E `market-workspace.spec.ts` 7/7）。
4. **A 股目录总数分母修复**：`/markets` 接入 `GET /api/v1/metadata/instruments/summary` 服务端真实交易所聚合计数，不再拿前端首屏分页样本冒充全市场总数。
