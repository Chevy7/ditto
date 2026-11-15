# 本地票 local-040：#766 停牌估值门拒 `09:30-09:30` 开盘即停编码

状态：待实施·**阻断票**（#766 现行第一阻断——local-034 证据持久化已越过）｜来源：真跑
`c31d590a…`（2026-11-15，real-runs.json；探源见下）｜优先级：高

## 事实

- local-034 后重提（main=8bed53b72，~51 分钟冻结+构建）：**证据持久化首次完整
  通过**（HISTORICAL_INPUTS metadata 2.87MB；roster/intervals 5,846 行 JSON +
  participation 18,268,750 行 parquet 落 `data/strategy-artifacts/`）。
- 构建期数据通道校验 `stock_execution_bars`
  （`ditto_data/services/market_status.py:42`）fail-closed：
  `missing intraday suspension quote: 1003673@2026-01-16, 1004389@2025-11-26`。
- 探源（2026-11-15，真实根 provider_payloads+tushare bars 双库核对）：
  - 688005.SH 2026-01-16 / 688766.SH 2025-11-26：stock_status
    `is_suspended=true, suspend_timing=09:30-09:30`；daily bars **当日无行**
    （688005 停牌段至 01-19 恢复、688766 自 11-25 起停）。
  - 即两格都是**事实全天停牌**（开盘即停、零成交），但源端 Tushare 编码
    `09:30-09:30`（09:30 起停牌）不在引擎全天白名单
    `{"", "全天", "09:30-15:00"}` → 被当作「盘中停牌需当日 bar」拒绝。
- 同一 status 格存在双行（suspended=true timing=09:30-09:30 + suspended=false
  timing 空）——多行/重复行形态与 hk_hold 教训同族，合并语义随票核对。

## What to build

按外部接口核验纪律先查 Tushare `suspend_timing` 官方词表（`09:30-09:30` 的
官方语义与出现频率全池横扫），再裁决：纳入白名单（开盘即停=当日无成交=可
按停牌前收盘估值）或按「当日无 bar」事实归一化 timing。修 `market_status`
白名单+全池横扫同编码格数+引擎侧单测（含双行合并语义）。

## 验收

- [ ] #766 真跑越过停牌估值门，推进到回放或下一真实阻断。
- [ ] 全池 `09:30-09:30`（及其他非白名单编码）横扫清单留证；裁决记录在票。
