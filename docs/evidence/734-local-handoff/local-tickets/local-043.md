# 本地票 local-043：2013 段 bars/adj 有快照而 status/limit 零快照（#766 第三层阻断）

状态：待裁决·**阻断票**（#766 现行第一阻断）｜来源：真跑 `751a24fa…`
（2026-11-15，real-runs.json；跨数据集留存窗审计）｜优先级：高

## 事实

- 真跑 751a24fa（~49 分钟）**越过停牌估值门（local-040 归一化生效）+锚搜索
  扩窗（local-041 生效）**，死于 execution 通道 joined 检查：
  `unknown stock status: 1000001@2013-12-03…`（bars 有行、status 无行）。
- 跨数据集 pre-2014 快照留存审计（provider_snapshots）：
  - `stock_daily`：**241 个**（2013-01-04..2013-12-31 逐日，~2,350 行/日，
    2026-10-25 建立于 #196 回补；+local-041 的 2010 回补 1 个）；
  - `adj_factor`：**238 个**（2013 全年逐日）；
  - `stock_status` / `stock_limit`：**0 个**（留存自 2014-01-02 起）。
- 即 2013 段 bars+adj_factor 有快照、status/limit 无——冻结窗
  data_start（lookback 回推至 2012-07）覆盖 2013 段，execution 通道
  join 时 2013-12-03 起的行缺 status → fail-closed。
- c31d590a 及更早真跑死于更早的门（partial 停牌门），从未到达此层——
  非本线修复引入的回归，是逐层解阻后的既有留存缺口暴露。

## What to build（二选一裁决）

- **A（倾向）**：回补 2013 段 `stock_status`+`stock_limit` 快照
  （`ingest market status/limit --ticker/-s -e` 逐窗或按日批量，~240 请求×2
  数据集，走既有 ingest 通道落账）——留存窗对齐，语义最正。
- **B**：裁决冻结窗起点钳到 status 留存窗（2014-01-02）——改变 lookback
  语义（2013 段 bars/adj 白留），须先过引擎语义裁决。

## 验收

- [ ] 2013 段四数据集快照留存窗一致（或 B 裁决落档）。
- [ ] #766 真跑越过 joined 检查，推进到回放或下一真实阻断（与
  local-040/041 收官共用一次真跑）。
