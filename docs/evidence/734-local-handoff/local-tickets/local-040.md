# 本地票 local-040：#766 停牌估值门拒 `09:30-09:30` 开盘即停编码

> 2026-11-17 归整：依据本票收官附录纠正旧票头；停牌归一、重复键和缺锚拒绝继续作为 [local-050](local-050.md) 共享消费回归。

状态：已完成关闭（原停牌编码阻断已解除，见收官附录）｜来源：真跑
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

## 全池横扫（2026-11-15 离线探针，~3 分钟，替代一次 ~51 分钟真跑）

对真实根复刻引擎门条件（suspended ∧ 非白名单 timing ∧ 当日无 bar anti-join，
stock_status 2,605,993 停牌行 × bars 13,079,136 行）：

- suspended 行 99.86%（2,602,415）timing 为空=白名单内全天语义。
- 非白名单编码 310 族/3,578 行（09:30-10:00 半日 1,841、13:00-15:00 午后
  554、多时段组合等）——**绝大多数当日有 bar**（盘中停牌仍有部分时段成交），
  不撞门。
- **会撞门的格全库仅 3 个**：
  1. `688766.SH 2025-11-26` timing=`09:30-09:30`（真跑已撞）
  2. `688005.SH 2026-01-16` timing=`09:30-09:30`（真跑已撞）
  3. `920162.BJ 2026-10-15` timing=`9:32-9:42`（**真跑未撞**——不在该策略
     宇宙；且是 BSE 供应商无前导零变体编码，白名单枚举=打地鼠的实证）。
- 裁决倾向（待官方词表核验后定）：按「当日无 bar」**事实归一化**优于枚举
  白名单——310 族编码形态开放（含 BSE 变体），事实轴（当日有无成交）唯一
  且可验证。

## 裁决与实施（2026-11-15）

**裁决：事实归一化**（agent 落裁，依据可推翻）：`missing`（suspended ∧ 当日
无 bar）一律按事实全天停牌走停牌前收盘估值，删除 `suspend_timing` 白名单
partial 分支。依据：(a) Tushare 官方无 `suspend_timing` 词表（doc_id=214 仅
「日内停牌时间段，否则为空」），社区实证自矛盾值（`13:00-9:30`）；(b)
「当日无 bar」=全天无成交的最强事实，编码不可信（BSE 无前导零变体已证
枚举不可持续）；(c) 无前值由既有 `missing prior suspension valuation`
fail-closed 兜底；(d) bar 缺口冒充全天停牌的静默风险由横扫探针复扫监控。
实施：`market_status.py` 删 partial 分支+首个直接单测 3 用例（估值/无前值
fail-closed/正常日回归锚）；data 包 2,488 绿+application 消费方 405 绿。

**复扫（新语义）**：suspended∧无 bar 全库 481,937 行（99.86% 空 timing=
既有行为不变）；无前值格 542，落 #766 宇宙 **245 格=2 标的**：
- `000557.SZ` 2014-01-02..2014-12-29 连续 243 停牌日——本地留存自
  2014-01-01 起（回补窗裁定），停牌前 2013 bar 不在库=**留存窗边界**；
- `920162.BJ` 2026-10-15 上市首日——上市段（10-15..10-23）bar 覆盖缺口。
两者均数据面回补可解（~260 行，写真实根需授权）=**local-041**。旧真跑
从未到达此层（partial 门先炸），横扫已预揭=验证成本分层首次实战。

**对抗轴（2026-11-15，修后补审）**：F1=双行 status 会炸裸 join
`ComputeError`（`except ValueError` 接不住）——**反驳**：真实双行跨快照
（688766 两行各在独立 part），冻结管线 covered 按日收敛保证单行；但错误
契约坑真实 → 入口加重复键命名守卫（`duplicate stock status rows` 等）+双行
单测。F2=活体车道（ServiceBacked）停牌估值无 valuation_history 锚+无
cash_adjusted_suspension_marks（冻结车道两者都有）——**既有不对称非本票
引入**（空 timing 行旧代码同路径），立 local-042 留档观察。join_asof 语义/
fill 模型/participation/空帧边界四类探针干净。

## 验收

- [x] 全池非白名单编码横扫清单留证（3 格撞门含真跑未揭示的 `920162.BJ`）；
  裁决记录在票（事实归一化）。
- [x] #766 真跑越过停牌估值门（2026-11-15 `751a24fa…`：归一化生效，越过
  partial 门与锚搜索门，死于其后 joined 检查=第三层留存缺口 **local-043**，
  非本票回归）。

## 收官（2026-11-16）

**✅ 已收官**：两批合并（e2bb48cc 归一化+7b714b66 对抗轴守卫）+真跑双轮
验证（c8a7fb4c/751a24fa 越过停牌估值门）；对抗轴补审后另修零列 bars 帧
归一（ServiceBacked 空窗形态落命名 fail-closed，随 local-041 afe1850f
合并）。#766 阻断链移交 **local-043**（2013 段 status/limit 快照缺口）。
