# 本地票 local-043：2013 段 bars/adj 有快照而 status/limit 零快照（#766 第三层阻断）

状态：旧执行票替代关闭（superseded；转交的纯 A 股普通全窗验收已完成）｜来源：真跑 `751a24fa…`
（2026-11-15，real-runs.json；跨数据集留存窗审计）｜优先级：高

2026-11-17 归整：旧逐 run 冻结路线停止排期。保留七层修复、真实数据和事故记录，全市场回放责任转入 [local-050](local-050.md) 阶段 4，保留 2013 warmup、必要更早锚和实际成交账户验收。

2026-11-19 核对：原股票策略已在 `7077fb7e` 完成 2014-01-02 至 2026-11-06 的 3,122 个交易日，32,242 笔成交逐笔通过有效成员区间核对。11 月 18 日发布新增八日做了独立回放。证据对应普通研究用途与各自发布身份。[完整运行和恢复记录](../../local-050-baseline/full-window-progress-2026-11-19.json)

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

## 裁决与实施（2026-11-16，用户裁定 A+B 合体）

**裁决**：回补到 2013（补齐 status/limit 半套）+ 冻结窗起点钳到数据基线
`BACKTEST_DATA_BASELINE=2013-01-01`；**交易基线维持 2014，2013 纯 lookback，
此后不再外扩数据**。实施三件：

1. **基线夹钳**（`640aeb6b`）：`_data_window_start` 在两个 data_start 生产点
   （lookback 回推/prepare_calendar）取 `max(computed, 基线)`。当前库
   2013-01-04 前无留存 → 夹钳行为中性纯护栏；participation warmup 计数被
   `apply_market_participation` 用真实 bars 观测覆盖，不受日历窗影响。
2. **数据回补（真实根，已授权）**：`backfill market status` 2013 全年
   **597,826 行/13 chunk**（10 月 6 个交易日瞬时 FETCH_ERROR 重跑归零）；
   `backfill market limit` 全年落齐 **0 失败**。源端 bak_basic/stk_limit
   2013 均有覆盖（1 月探针先行验证）。
3. **lookback 段涨跌停容忍**（`98da0163`）：离线探针发现 2014+ 交易窗两轴
   全零（unknown_status/invalid_limits），唯一残留=2013 lookback 段 278 格
   ——`001914.SZ`（招商积余，000043 迁码，源端按当时码回 limit 行而
   instrument_mapping 迁码未归一）×238 + BJ 四只 NEEQ 史 ×40，源端无解。
   涨跌停是执行日事实（下游消费全带 is-not-None 守卫）：`stock_execution_bars`
   增加 `limits_required_from`，冻结车道注入策略 start_date，交易窗保持
   fail-closed；ServiceBacked 活体车道缺省不变。

## 第四层：跨年停牌无锚族（真跑 c5d60c63 揭示）

- 真跑 `c5d60c63…`（~75 分钟）**越过 joined 检查（unknown status/missing
  limits 两门）**，死于第四层=`missing prior suspension valuation:
  1000012@2013-12-03…`（1000012=000017 深中华A）。
- 离线族谱复刻（复刻引擎锚语义：suspended∧无当日 bar∧全库无更早 bar）：
  **宇宙内 47 只**「带着停牌进入 2013」的股票（000017×237、000035×169、
  万科A B转H 停牌 ×11 等，共 ~1,900 格；宇宙外 136 格不管）——锚在基线前，
  库中无留存。万科A 事实核对：2013-01-04..18 真停牌（B 转 H 事项），
  01-21 复牌，status 数据正确。
- **回补（local-041 通道）**：43 只单票 2012 全年窗（`ingest market stock
  --ticker 裸码`）；000035 补 2010-2011 窗 440 行；两只退市股（600247
  *ST成城/000760 斯太退，单票通道滤 is_active 解析不到）走按日全市场通道
  ——补 calendar 2012-11..12 分片开规划器 + `backfill market stock
  -s 2012-11-20 -e 2012-12-31`；600247 全 2012 无行（6-15 起停牌），单日
  二分探到末次交易日 **2012-11-15**，锚落库。**复扫归零：47→0**。

## 第五层：status 2016-01..07 空窗覆盖洞（真跑 4b901108 揭示）

- 真跑 `4b901108…`（~105 分钟）**越过前四层全部门**（含 2013 无锚族回补），
  死于交易窗 `unknown stock status: 1000001@2016-01-04…`。
- 取证：**stock_status 2016-01..07 七个月唯一覆盖快照=零行空窗**
  （2026-10-10 #196 期抓取，row_count=0/未留存）——血统覆盖机制把窗内日
  视为「已覆盖但无行」→ bars 行落 unknown；2016-08 起恢复。bars/limit/
  adj_factor 同查无洞。
- **源端有数据**：`ingest market status 2016-01-04 --force`=2,858 行——
  2026-10-10 的空窗是当时抓取异常非源洞；且回补规划器被空窗快照骗成
  「已覆盖」（总日期数 0），只能走按日 --force（141 交易日）。
- **探针 bug 自首**：此前「unknown_status 2014+=0」结论是**坏的**——
  payload_keys 复用 2013 全局 YEAR，bars 过滤后为空帧，unknown=0 空洞
  成立。本层本可由正确探针预揭（同 local-044 立票动机），教训入
  local-044：探针必须断言输入帧非空。

## 第六层收官实施（2026-11-16 晚，用户裁 A+B+C 全做）

- **A 引擎**（97de66f2+336dfddb）：joined 检查按 roster list_date 作
  per-instrument 下界（unknown/invalid_limits/lifecycle 三检查豁免上市前
  行，无 list_date 保持全窗 fail-closed）+ BJ 标的钳到北交所开市日
  2021-11-15（精选层史源端无 status/limits）；preflight 工具同语义。
- **B 数据**：2016-08..2021 盘点出 **31 个整日洞**（calendar 分片陷阱后再
  盘点；inventory 脚本自身踩空洞陷阱一次）按日 force 重采全落（~3-4k
  行/日）；`backfill market status` 增加 `--force`（通道同 #575 limit）。
- **C 迁码别名**（8507ac97）：源端实证 status 只回旧码（001914←000043、
  302132←**300114 中航电测**——外部核验推翻成飞集成假设）、limit 双码并存、
  bars relabel 现码。引擎：freeze(alias_ticker_ids) 只扩市场三数据集
  scope，_range/锚前史改 instrument_id 键，_dedup_alias 同日双码保现码；
  工具别名折叠。数据（真实根已授权，备份 data/backups/mapping-alias-
  20261116/，PIT 窗不重叠）：000043.SZ→1000031 [..,2019-12-15]、001914
  effective_from 2019-12-16；300114.SZ→1001791 [..,2025-02-16]、302132
  effective_from 2025-02-17。幻影 instrument 1005577/1005578 留档不清理。
- **C1 全窗 forced status 回补**（进行中）：~166 月 chunk 重拉替换
  2026-10-10 vintage（旧码键/BSE 缺行形态）；limit force 排队。

## 终验交接（2026-11-17，用户暂停第八提后收官代码线）

- **C1 全窗回补收官**：164/166 chunk+3 失败日重跑全愈；终版三轴归零
  （synthesized 47,581/豁免 78,316/unknown 0/invalid 0/no_anchor 0）。
- **八提真跑接力**（real-runs 23→29 条）：四~七提各死于七层链外的
  四类工程事故——半写孤儿快照×2（kill 回补残留，COMPLETE 门拒，删
  孤儿行修）；审计-回补竞态（清单生成时库未稳态）；服务器 env 陈旧
  （365 条清单在服务器 11-16 13:12 启动后才定稿——工具新进程归零而
  引擎旧清单拦截，002731 *ST萃华退市段为代表）；八提重启服务器后
  走行中被用户暂停。
- **八事故纪律**（每事一课入册）：空响应记 SUCCESS 毒化检查点／kill
  回补前等 chunk 边界＋孤儿例行扫描／审计必须库稳态后跑／**裁决类
  env 变更后必须重启服务器**（DataSourceSettings 无热加载）。
- **旧路线接手指南（现已被上述归整替代，不再默认重提）**：①起服务器（8765，`--interface asgi`）→②三轴
  探针对齐→③**短窗冒烟**（2014 单年跑 ~15-20 分钟过全门）→④全窗
  真跑终验。预期过七层后进回放段（`completed_days>0`，从未到达）。

## 验收

- [x] 2013 段四数据集快照留存窗一致（status 13+limit 12 chunk 补齐）。
- [x] 2013 段三轴归零（unknown=0/交易窗 invalid=0/无锚=0）。
- [x] status 2016-01..07 按日 force 重采落齐（141 日 0 失败）。
- [x] C1 全窗 forced status 回补落齐+终版三轴归零。
- [x] 代码/数据/工具/调研全部合并 main（2026-11-17 用户授权×2）。
- [ ] #766 真跑终验：转 [local-050](local-050.md) 阶段 4；第八提被暂停、旧链回放段从未到达，未验收事实保留，不勾选完成。
