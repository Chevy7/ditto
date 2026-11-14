# 本地票 local-014：pre-2016 stock_status 整窗重采

状态：**已实施**（2026-11-14，用户指示 $implement 014 即授权真实根生产写入）｜来源：ADR 0018 探源结论（local-003 第 4 项）+ real-runs.json blockers.stock_status_pre_2016 amended｜优先级：中（#766 在 local-013 之后的阻断）

## What to build

ADR 0018 探源推翻旧结论：#791（2026-11-09）客户端守卫扩至 2000-01-03 后，源端**能**返回 pre-2016 全市场 stock_status（5 个采样日实测 2,4xx-2,8xx 行/日）。缺口性质=留存快照缺覆盖（pre-2016 快照 0 个），非源端不覆盖。

补数执行：

1. 经生产摄取路径对 2014-01-01..2015-12-31 约 480 个交易日整窗重采 stock_status（参照既有 status 摄取链的按日全市场形态）。
2. 限流与断点续跑；失败日如实落账不跳过。
3. 补数后 #766 沿原配置新建运行，pre-2016 段状态证据齐备。

## Acceptance criteria

- [x] pre-2016 每个交易日全市场 status 留存（或源端真实空响应如实留空窗证据）。
- [x] #766 新建运行越过 2014-2016 段的 `unknown stock status` 诚实阻断。
- [x] 补数经正式生产路径（COMPLETE 生命周期证据）。

## 执行记录（2026-11-14）

- **补数**：`python -m ditto_apps.cli.main backfill market status --start 2014-01-01
  --end 2015-12-31 --parallel 1`（生产 BootstrapPlanner 路径，串行+月块 checkpoint，
  19:06–20:04 约 58 分钟）。终态：总日期数 489、24/24 月块 SUCCESS、0 跳过、0 失败；
  运行日志 `.cache/stock-status-backfill/run.log`。
- **落库**：`data/market/stock/status/2014.parquet`（245 日/621,170 行，2,471-2,597 行/日）
  + `2015.parquet`（244 日/670,947 行，2,597-2,857 行/日）；逐日行数落在 ADR 0018
  探源区间（2,4xx-2,8xx，对照日 2016-01-04=2,858）。489 日=规划器交易日历全集，无空窗。
- **#766 沿原配置新建运行**（run_id 042b7cd4…，Idempotency-Key zcode-766-768-local014-rerun-2，
  20:09–20:41）：冻结链 calendar→stock_daily→adj_factor→**stock_status 14/14 块全部通过**
  （covered_rows 1,755,873，含 pre-2016 段）→stock_limit→指数→停牌锚点，RSS 峰值
  2.50GiB（local-002 预算内）；随后按 fail-closed 落在 **`incomplete retained dividend
  coverage: 1990-12-01..2026-11-11`** ——即 stock_status 阻断解除、现第一阻断回归
  stock_dividend_coverage（local-013 主体已跑完 5,879 成功/84 失败待重试，其收尾含
  失败重跑与 #766 重提）。
- readiness 台账旧结论（「官方 2016 年前不覆盖」24 条拒绝记录）已由 ADR 0018 探源
  改判为客户端守卫产物；本票补数后 blockers.stock_status_pre_2016 可关闭。
