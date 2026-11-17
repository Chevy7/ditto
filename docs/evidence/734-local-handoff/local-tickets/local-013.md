# 本地票 local-013：#766 dividend 申报史整池补证

> 2026-11-17 归整：重复验收勾选与已有覆盖门证据统一；后续 dividend 链由 [local-033](local-033.md) 收口，完整运行责任见 [local-050](local-050.md)，阶段通过不等于全窗通过。

状态：**✅ 已收官**（2026-11-14/15 用户授权实施；代码批 736e3d2b 已合并+DQ 键补 implementation_date 由后续会话落 main；运行证据补录见下与 real-runs.json）｜来源：local-002 第五次运行 3f7d56ab 终态 + real-runs.json blockers.stock_dividend_coverage｜原优先级：高（本覆盖阻断已解除）

## 验收判定（2026-11-15 收口）

- [x] **全池 dividend 申报史留存覆盖 1990-12-01..运行终点，冻结逐格校验通过**：5,846 成员整池重采落库（首轮 5,763+重试 82+601939 三轮），`coverage_gaps=0`（冻结门谓词复验）；33 只真空态成员双次确认（均为近年新股，无老上市可疑成员）。
- [x] **#766 新建运行越过 dividend 覆盖网格门**：run `bfbb6b626e63`（local-026c+local-027 后，约 50 分钟完整冻结）**dividend 覆盖网格首次完整通过**，终态推进到事实层 `implemented dividend lacks ex date`。注：票面预期的「下一阻断=pre-2016 stock_status」已被 local-014 提前清偿；当时后续阻断链=56 笔送转缺除息日（local-027 溯源回填）→ 601939.SH 实施公告日双版本（local-028，后续引擎裁决已完成）。
- [x] **补证经正式生产路径（COMPLETE 生命周期证据）**：CLIExecutor.ingest_by_instrument 全链（R2 evidence committer），非手动留存路径。

运行链（详 real-runs.json）：d8215a1b（operator 误判财务安静期取消）/48866dde（用户资源让位暂停）/f0b25801（为 local-026 性能根修让路）/79ca191a→9fb9b9f6（spill 排序轴 bug 实测复现）→ **bfbb6b626e63 越过覆盖门**。

## 交付记录（2026-11-14 代码批）

1. 空申报史保留链：`ANNOUNCEMENT_PAYLOAD_DATASETS` 补 dividend（零分红成员的全历史空响应是「从未分红」证据，零行观察不可消费会让冻结门误判缺证）+ transformer 空帧计算列类型推断修复（无根名类型化字面量回落 String 被 DQ type_check 误拒，实跑 001246.SZ 复现）。
2. 重复行根因：DQ unique 键补 report_date——全字段（含隐藏列 base_date/base_share）实测三例（000033/000035/000155）同公告行仅分红年度一列分歧、金额/日期/进度全同；canonical 事实键与消费端 facts 双收敛不双记；同族勘误 #561「字段全同」记载疑为未拉隐藏字段的误读。
3. 补证脚本 `research_2014_stock_dividend_backfill.py`：冻结车道同源 roster（5,846 与票面吻合）逐成员唯一窗起点（快照身份无 ticker 维度，同窗空载荷去重为一份）、journal 断点续跑（指纹+端点匹配+记录窗沿用）、空载荷同窗二次复核（代理瞬时空自愈）与 `--recheck-empty` 后置模式、冻结门谓词收尾复验。
4. 对抗轴两轮七项全闭（F1 空载荷固化/身份窗复用/端点漂移/scope 守卫/local-021 立票 + 复审 R1/R2），血统语义三钉+脚本助手三钉回归测试在位。
5. 横向审计（用户指令：官方文档+社区优先）：40+ 接口全档 docs/data/tushare-interface-field-audit-2026-11-14.md，fund_div/share_float/namechange 立票 local-022/023/024。

验证：7,217 单测全绿；类型门 58 错与 main 基线逐字相同（既有、分支零新增）；真实根冒烟（000001 111 行 / 001232 4 行 / 001246 空载荷保留+DQ 修复后过门）。


## What to build

csi_a_share 股票池（5,846 有效成员）的 dividend 申报史从未做过等价于票 767 ETF 分红补证的整池重采。冻结层以全池最早上市日 1990-12-01 为下界逐格校验留存申报史，当前覆盖不全，运行以 `incomplete retained dividend coverage: 1990-12-01..2026-11-11` 结构化失败。

补证执行：

1. 经生产摄取路径（`CLIExecutor.ingest_by_instrument`，参照 scripts/evidence/research_2014_etf_dividend_backfill.py 形态）对全池成员以**早于 1990-12-01 的统一起点**整只重采 dividend 申报史。
2. 规模预估：5,846 只 × 1 次全历史请求（dividend 接口按标的整段返回）；tushare 代理 t.xiaodefa.top 15000 分额度内，注意限流与断点续跑。
3. 补证后 #766 沿原配置新建运行，越过 dividend 冻结门。

## Acceptance criteria

- [x] 全池 dividend 申报史留存覆盖 1990-12-01..运行终点，冻结逐格校验通过。
- [x] #766 新建运行越过 dividend 覆盖网格门；完整 dividend 阶段通过由后续 [local-033](local-033.md) 的 `8e85b434…` 证明，不能归给 bfbb6b626e63。
- [x] 补证经正式生产路径（有 COMPLETE 生命周期证据），不走 local-012 的缺证据手动留存路径。
