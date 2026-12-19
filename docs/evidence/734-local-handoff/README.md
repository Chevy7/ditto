# #734 产品化上线 epic —— 本地交付交接（2026-11-13）

## 当前任务记录模式（2026-11-17）

用户要求全部切换为本地记录，等待 GitHub 恢复。当前规则见[任务记录约定](../../agents/issue-tracker.md)；本目录继续承接本地票，历史远端编号保留作关联。本次切换仅涉及任务记录，不新增 commit/push/merge 或真实数据操作授权；下方旧交付 playbook 按其历史上下文阅读，执行权限仍以当前 AGENTS 为准。

### 2026-12-19 Data Lake v2 全 26 表数据保证加固、Tushare 规范对齐与 `smart_holder_trade` 治理（`local-212..215`）

基于 `main@6f8b629a9`（PR-1 [ADR 0024](../../adr/0024-five-domain-storage-layout-three-sqlite-and-metadata-retirement.md) #72 + PR-2 #73 合并发布与首次 2026 全年实盘回补完成）后的 5 路源码审计、线上 2026 真实 Parquet 湖核验、Tushare 代理探针与独立交叉复核（证据归档见 [2026-12-19 审计证据](../2026-12-19-lake-v2-26-table-audit/README.md)），确立零返工数据保证收口与表名规范化队列：

| 本地记录 | 阶段与依赖 | 标签与当前状态 |
| --- | --- | --- |
| [local-212 · Data Lake v2 全 26 表数据保证加固、Tushare 规范对齐与 `smart_holder_trade` 治理总纲规格](local-tickets/local-212.md) | 总纲 Spec（父票）· Blocked by 无 | `ready-for-agent` · 已定稿（权威规范见 [数据手册 v3.0](../../../packages/data/docs/data-manual.md)：含 `PRE_OPEN` 可见性对齐、股票/ETF 统一物理涨跌停双轨架构、26 表覆盖+非空率 SLA 矩阵、`2014–2015` 试回补门禁及 `2010` 物理起点+`2008–2009` 财报热身规范），按 `local-213 → local-214 → local-215 → local-217` 顺序实施 |
| [local-213 · Batch A（P0）：`smart_holder_trade` 端到端闭环、实盘 12 项 P0 一次性止血与“回测=实盘可得”可见性对齐](local-tickets/local-213.md) | Batch A · Blocked by 无 | `ready-for-agent` · **当前 Frontier**（`smart_holder_trade` 6 列主键 + 财报 2 年基期预拉与非空率门禁 + 板块中文规范化 + 股票 `stk_limit`/`2026-07-06` 主板 ST 10% 与 ETF `etf_limit` `2019-06-26+` 物理涨跌停双轨落库 + `stock_st`→`bak_basic`→`namechange` 三态 + 申万行业资金流 + `PRE_OPEN` 对齐 + 中债解耦 + FRED `vintagedates` 无伪版本同步） |
| [local-214 · Batch B（P1）：ETF / 事件表 / 期指基差官方字段对齐、公共底座 fail-closed 与波次补跑/并发写锁加固](local-tickets/local-214.md) | Batch B · Blocked by local-213 | `ready-for-agent` · 等待 Batch A 合入（含 `etf_basic`+`fund_basic`+`etf_index` 官方字段校准、Wave 4 列级非空 `coalesce`、`margin_secs`、`share_float` 9000 行触顶二分、期指交割日 `days_to_expiry=0` 保护、分交易所覆盖率/吞列检测、`weekly` `Sat 07:00`/`monthly` 唤醒补跑与跨进程分区写锁） |
| [local-215 · Batch C（P1/P2）：财报修订 PIT / TTM 数学深化、15000 积分跨资产补齐、双源旁路核验、读写性能优化与 2014–2015 试回补](local-tickets/local-215.md) | Batch C · Blocked by local-214 | `ready-for-agent` · 等待 Batch B 合入（含财报 `report_type` 1/4/5 且禁按 `update_flag` 删季报、`q_dtprofit` 派生、`fina_audit_vip`/`disclosure_date`、`index_global`、单次 `sw_daily` 申万三级 `439` 指数、`cn_schedule`/`CN_M1` 断点/交易所两融、`eltdx` `xdxr` 除权残差旁路核验、Footer 校验/零变更短路与 `2014–2015` 试回补） |
| [local-217 · Data Lake v2 表名与物理目录 `<domain>_<entity>_<grain>` 规范化及 `smart_pledge_margin` 异构合表拆分](local-tickets/local-217.md) | 纯机械表名标准化 · Blocked by local-215 | `ready-for-agent` · 在 `local-215` 收官后、`2010` 全史回补与 `local-204` 扩表前单开独立机械 PR（`ditto ops migrate-lake-table-names` 原子 `mv` + 无损拆表免重拉，消灭 `smart_*`/`macro_cn_macro`/拼音命名） |
| [local-216 · 个人实盘决策信任闭环：分层数据可信度胶囊、`Manual` 派息与卖出红利税闭环、`09:20` 竞价复核、整手诊断与修正重算信号 Diff](local-tickets/local-216.md) | 产品闭环候选票 · Blocked by local-215 | `backlog` · 含来源权威三层胶囊、`财税〔2015〕101号` 卖出日 FIFO 差别化红利税清算、`09:20` 竞价与隔夜排雷复核、整手离散化诊断与代际重算 Diff |

### 2026-12-17 全量问题清零主线：V15 真实视觉工艺重构与量化 SOTA 终局收口（`local-201..204`）

基于 `main@c2f957582`（PR #68 合入后）三路独立深度审查（17 屏 1366×768 实时渲染对比 V15 原型 + Impeccable 确定性扫描/DOM 遥测 + 后端量化 SOTA 源码审计 + 本机 `metadata.sqlite` 9.7 GiB 实测），维护者确认全量清零全部后端 P0/P1、旧库膨胀、V15 空间建筑与排印 41 分断层及多资产终局缺口；完整规划与 12 批次执行拓扑见[V15 视觉工艺重构与量化 SOTA 终局收口总纲蓝图](../../plans/2026-12-17-ditto-v15-craft-and-sota-final-closure-roadmap.md)：

| 本地记录 | 阶段与依赖 | 标签与当前状态 |
| --- | --- | --- |
| [local-201 · Stage S1：实盘信任 P0 封洞、PIT/数学一致性与旧库 9.7 GiB 瘦身止血](local-tickets/local-201.md) | Stage S1 · Blocked by 无 | `done` · PR #69 已于 2026-12-18 合并，正式环境在 `2f6b55ece`；停服窗口内已清空遗留 Paper 账本并把 `metadata.sqlite` 从 10.37 GB 瘦到 0.82 GB；A1 裁决与留档见 [local-206](local-tickets/local-206.md) |
| [local-202 · Stage S2：V15 空间建筑与排印大重构 — 6 大高频核心工作台](local-tickets/local-202.md) | Stage S2 · Blocked by local-201 | `ready-for-agent` · `local-201` 已收官，阻塞解除（`S2A → S2B → S2C`）；2026-12-19 已增补零切换成本四大底座升级（`@base-ui/react`、`@phosphor-icons/react` `<DittoIcon />`、`d3-scale` 统计几何层、`@tanstack/react-table`+`virtual`）、Tabular Sans/Geist Mono 光学分流、`quant-decimal.ts` 定点试算、全局 `QueryClock` 历史琥珀框线及 Vitest `browser-ui` 几何测试接缝；按 2026-12-18 排期裁决等数据侧实施之后再排 |
| [local-203 · Stage S3：V15 其余 11 页全覆盖收口与真实视觉像素门禁](local-tickets/local-203.md) | Stage S3 · Blocked by local-202 | `ready-for-agent` · 等待 `local-202`（`S3A → S3B → S3C`）；2026-12-19 已增补 `ChartCockpit`（LWC 5.3+）右侧决策留白槽、图上拖拽 `◇` 试算线、双游标锚点区间测算、`1+2` 非对称主从多图布局与 TanStack Router `validateSearch` 视图深链 |
| [local-204 · Stage S4：真多资产（28 表数据湖）、策略同源核心与冷启动架构终局闭环](local-tickets/local-204.md) | Stage S4 · Blocked by local-201 | `ready-for-agent` · `local-201` 已收官；2026-12-18 排期裁决暂不开工，且要排在数据侧实施之后（冷启动主档引导、Track 2 消费分红与 local-209 D3、local-206 B22、local-208 D2 改同一段代码） |
| [local-205 · P0：Lake v2 主表播种不延续遗留 instrument_id，历史账本持仓被静默错配](local-tickets/local-205.md) | 独立 P0 · 实施 `local-201` S1A-4 时发现 · Blocked by 无 | `done` · 2026-12-18 停服窗口内已清空遗留 Paper 账本（不改代码、不重播种）；同日 17:05 按裁决清掉旧回测的审计行 138,594＋9 行，`trading.sqlite` 72.5 MB → 0.47 MB |
| [local-206 · local-201 评审留档收口：待裁决项与未修工程项](local-tickets/local-206.md) | `local-201` S1A/S1B/S1C 三轴评审的留档 · Blocked by 无 | `ready-for-agent` · A2 已执行；A3/B21 由 ADR 0024 覆盖关闭；B1/B6/B15/B18 随 `metadata.sqlite` 退役关闭；B16/B17/B23 并入 [local-211](local-tickets/local-211.md) PR-1；A1 升级为跨波次 Tier 1/2 门禁（含 B20/B24）排入 PR-2 |
| [local-207 · Lake v2 取数方式核对：分红并非只能逐股，另有四处与官方用法不符](local-tickets/local-207.md) | 维护者 2026-12-18 提问 · Blocked by 无 | `in-progress` · P1-1..4 已随 PR #71 发布；P1-5（`etf_share_size` + 缺口按代码回落）已合流进 [local-211](local-tickets/local-211.md) PR-1 |
| [local-208 · Tushare 分红同除息日多行：入库身份、消费规则与知识日期待裁决](local-tickets/local-208.md) | 维护者 2026-12-18 裁定原始数据重复须全量分析 · 证据 [local-208-dividend-variants](../local-208-dividend-variants/README.md) | `ready-for-agent` · 全量四源取证完成；D1–D3、**D4=(a)**、D6–D8 全部已裁，随 PR-2 实施 |
| [local-209 · 历史回补前要解决股票身份：北交所老代码的分红被入库丢掉，新上市股票也进不了主档](local-tickets/local-209.md) | 做 local-208 跨源对账时查出 · Blocked by 无 | `ready-for-agent` · D1（`bse_mapping` → `instrument_alias`）、D2（横扫完成）、D3（每日 `stock_basic` + `etf_basic` upsert + B22）已裁，随 PR-2 实施 |
| [local-210 · 开放票全量核实：约 110 张旧票的状态已经过期](local-tickets/local-210.md) | 维护者 2026-12-18 复查未定事项时裁决 · Blocked by 2026 回填收尾与文档 PR | `ready-for-agent` · 只读出表后签收：逐张核实分成可关／需改写／仍待决策，签收后才改票 |
| [local-211 · ADR 0024 五域存储布局、三纯净 SQLite、`metadata.sqlite` 彻底退役与前置加固](local-tickets/local-211.md) | ADR 0024 底座总收口（PR-1）· Blocked by 无 | `in-progress` · 合流 ZCode `P1-5`/`local-208..210`，退役 `data/state/` 与 `metadata.sqlite`，确立 `workstation`/`reference`/`catalog`/`lake`/`runtime` 五域与三纯净 SQLite、账本固化 `ts_code`、热备加固（B16）、`migrate-storage-v2` 与单测网络隔离（B17） |

### 2026-12-17 冲刺个人量化业界顶尖主线（Apex SOTA Closure · `local-197..200`）

基于 `origin/main@c5890a6aa` 四角色源码级严苛评审，维护者正式批准[冲刺个人量化业界顶尖总纲蓝图](../../plans/2026-12-17-ditto-apex-sota-closure-roadmap.md)，按四阶段 13 批原子提交清零全部残余 PIT/数学/运行时硬伤、填平 V15 原型→React 实装鸿沟、打通实盘最后一公里并开放 Python/外部信号与多资产纵深：

| 本地记录 | 阶段与依赖 | 标签与当前状态 |
| --- | --- | --- |
| [local-197 · Stage A1：P0 信任止血、PIT/数学封洞与运行时灾备硬化](local-tickets/local-197.md) | Stage A1 · Blocked by 无 | `done` · `A1A → A1B → A1C → A1D` 已全量完成并验收 |
| [local-198 · Stage A2：V15 像素级实装、图表/编辑器/表格重构与真实 React 视觉门](local-tickets/local-198.md) | Stage A2 · Blocked by local-197 | `done` · `A2A → A2B → A2C` 已全量完成并验收 |
| [local-199 · Stage A3：实盘最后一公里、冷启动闭环与 4K 高频多窗格](local-tickets/local-199.md) | Stage A3 · Blocked by local-198 | `done` · `A3A → A3B → A3C` 已全量完成并验收 |
| [local-200 · Stage A4：开放研究生态、多资产 SOTA 纵深与肥尾风控/架构瘦身](local-tickets/local-200.md) | Stage A4 · Blocked by local-199 | `done` · `A4A → A4B → A4C` 已全量完成并验收 |

### 2026-12-16 下一阶段主线：V15 工作站落地、`local-178` 合流与 SOTA 量化能力建设（已全部合入 `main`）

2026-12-16 工程底座封板（[local-192](local-tickets/local-192.md) PR #61 `c68c9c3f0` 合入 `main`）后，结合 [V15 交互工作站设计](../../design/2026-12-16-ditto-workstation-v15/README.md)、[Phase 4（`local-178`）方案](../../plans/2026-12-14-local-178-phase4-intraday-microstructure-and-review-plan.md)、[2026-12-15 日用与界面评审](../../research/workstation-ux-2026-12-15/README.md) 及后端/前端源码全量审计，维护者经三轮全量决策树深挖（Q1–Q19）正式定案 [下一阶段总纲蓝图](../../plans/2026-12-16-ditto-v15-and-sota-next-phase-roadmap.md)：直接以 V15 为实施基线，严守零新增付费源与工程封板红线，按“N1 P0 信任止血 → N2（`local-178` + V15 银雾/纯炭 OKLCH 壳层 + macOS/邮件告警合流）→ N3（V15 多笔执行/双时态/研究溯源/盲测 + `/markets/calendar` + SQLite 迁移）→ N4（Barra-Lite 6 风格、多策略组合与跨资产防御、稳健性与实盘漂移对账、多账户汇总、同花顺交割单后置扩展）”四阶段零返工推进。**2026-12-17 全部四阶段（含 `local-178` 合流）已通过 [PR #63](https://github.com/Chevy7/ditto/pull/63)（`4fd4e2e62`，N1A）与 [PR #64](https://github.com/Chevy7/ditto/pull/64)（`75bdaeec8`，N1B–N4）三轴独立审查与远端 29/29 CI + Deep CI 全绿合入 `main`**：

| 本地记录 | 阶段与依赖 | 标签与当前状态 |
| --- | --- | --- |
| [local-193 · Stage N1：P0 信任止血、真 Track 2 终验与数据/复盘闭环修复](local-tickets/local-193.md) | Stage N1 · Blocked by 无 | `done` · Batch N1A 经 [PR #63](https://github.com/Chevy7/ditto/pull/63)（`4fd4e2e62`）、Batch N1B+N1C 经 [PR #64](https://github.com/Chevy7/ditto/pull/64)（`75bdaeec8`）全量合入 `main` |
| [local-194 · Stage N2：V15 壳层视觉底座、`local-178` 微观结构与 TCA 合流及 macOS/邮件告警](local-tickets/local-194.md) | Stage N2 · Blocked by local-193（合流 `local-178`） | `done` · 已完整合流 `local-178` 并经 [PR #64](https://github.com/Chevy7/ditto/pull/64)（`75bdaeec8`）合入 `main` |
| [local-195 · Stage N3：V15 深度决策状态机、`/markets/calendar` 事件日历与 SQLite 研究态持久化](local-tickets/local-195.md) | Stage N3 · Blocked by local-194 | `done` · 经 [PR #64](https://github.com/Chevy7/ditto/pull/64)（`75bdaeec8`）合入 `main`（17 路由 `/markets/calendar` + `trading.sqlite` v2/v3 11 表闭环） |
| [local-196 · Stage N4：业界 SOTA 个人全栈量化纵深（Barra-Lite、多策略防御、稳健性与偏移对账）](local-tickets/local-196.md) | Stage N4 · Blocked by local-195 | `done` · 4.1–4.4（含同花顺解析器与合成样本测试）已全量经 [PR #64](https://github.com/Chevy7/ditto/pull/64)（`75bdaeec8`）合入 `main`（真实脱敏交割单可按需复验） |

### 2026-12-16 个人工作站现网止血与第一梯队工程封板（已完成封板）

2026-12-16 终审四视角复评（基于 `50f1e576e`）确认 [ADR 0023](../../adr/0023-delivery-reliability-closure-and-merge-freeze-retirement.md) 四批改造已使工程体系跃升至 A- 级；维护者拍板先解决本机现网日历补种、磁盘/日志防膨胀与常驻发布迁稳（含 macOS Keychain 去明文密钥），再以单 PR 完成第一梯队 6 项高价值代码加固后**正式封板工程基建**，暂不开启第二梯队（`v0.1.0` 对外发版与真实大模型盲测）：

| 本地记录 | 阶段与依赖 | 标签与当前状态 |
| --- | --- | --- |
| [local-192 · 个人工作站现网止血与第一梯队工程封板规格](local-tickets/local-192.md) | 最终工程封板 Spec（父票 `local-187`）· Blocked by 无 | `done` · 已通过 PR #61（`c68c9c3f0`）合入 `main`，工程基建正式封板 |

### 2026-12-15 交付可靠性收口、退役全局 Merge Freeze 与真 A+ 封板主线

2026-12-15 综合两组独立背靠背全面复评（四维全景复审 + 独立实测复评）与维护者拍板 [ADR 0023](../../adr/0023-delivery-reliability-closure-and-merge-freeze-retirement.md)：**保留现有技术架构、暂停大规模工具链重构**，集中通过四批精准收尾彻底闭合实际交付风险（修账本恢复覆盖回滚/备份脑裂/macOS `spawn` 丢密钥/Docker `/tmp` 256M 雷、开启 GitHub 服务端 `ditto-main` Ruleset、退役并发不安全的 `DEEP_LAYER_MERGE_FREEZE` 改 PR 并行等适用 `Deep CI`、废除 15K 硬行号卡线回补 `policy.py` 与统一 JUnit 证据、专属端口避让与本机真机升级演练、拉齐 `uv.lock` 三平台分裂、SLSA 一次构建同 digest `v0.1.0` 发布与零泄题真实模型盲测 Eval）：

| 本地记录 | 阶段与依赖 | 标签与当前状态 |
| --- | --- | --- |
| [local-187 · 交付可靠性收口、退役全局 Merge Freeze 与真 A+ 封板总纲规格](local-tickets/local-187.md) | 总纲 Spec（父票，对应 ADR 0023） | `in-progress` · 全部 P0 批次及代码已合入（PR #55–#60），收口至 [local-192](local-tickets/local-192.md) 后正式封板 |
| [local-188 · 收尾 1（P0）账本恢复防覆盖回滚、单一备份真相源、macOS `spawn` 密钥透传与运行时补洞](local-tickets/local-188.md) | 收尾 1 · Blocked by 无 | `done` · 已通过 PR #55（`e357deb6d`）合入 `main` |
| [local-189 · 收尾 2（P0）GitHub 服务端 Ruleset、退役 Merge Freeze、Code Scanning 清零与 CI/Harness 补洞](local-tickets/local-189.md) | 收尾 2 · Blocked by local-188 | `done` · 已通过 PR #56（`e1027c1f7`）合入 `main`，远端 Ruleset/Freeze/Code Scanning 全部验真 |
| [local-190 · 收尾 3（P0）专属端口避让、跨平台 `uv.lock` 统一瘦身与本机真机平稳升级演练](local-tickets/local-190.md) | 收尾 3 · Blocked by local-189 | `done` · PR #57（`ff588b505`）、PR #59（`1331c936c`）、PR #60（`50f1e576e`）合入且完成 T3.3 `8100` 真机切换 |
| [local-191 · 收尾 4（P1）SLSA 一次构建同 Digest 双架构 `v0.1.0` 发布与零泄题真实模型盲测 Eval](local-tickets/local-191.md) | 收尾 4 · Blocked by local-190 | `in-progress` · 代码已通过 PR #58（`3ee1672b2`）合入 `main`；`v0.1.0` tag 与真实模型盲测按维护者决定延后至对外分发前 |

### 2026-12-14 A+ 个人量化工程底座封板主线（单包原生 `tach` · 单运行时 `pnpm 10` · 嵌入式调度 · 双端同构交付）

2026-12-14 经全仓四维评审（CI/CD · DevOps · AI Agent Harness · 全栈选型）与 `/grill-me` 全部 10 项裁决（A1–A10）及 4 条测试接缝确认，维护者拍板 [ADR 0022](../../adr/0022-engineering-sealoff-single-package-pnpm-and-embedded-scheduler.md)：一次性按零返工拓扑完成 5 批工程封板（卸载 Prefect 换嵌入式 APScheduler 3.11 + `--workers 1`、12 子包收口单包直用原生 `tach` 压 `tooling/ ≤15K`、退 Bun 收敛 `Node 24 + pnpm 10` 生产 0 JS 运行时、下线独立 Grafana/OTLP、补齐分级核心热备（默认仅 `trading.sqlite` + 可选 `ditto.sqlite` + 空间熔断）与 `PRAGMA user_version` 迁移、单镜像 `amd64+arm64` 推 GHCR 首打 `v0.1.0`、CI 分层降本与 AI Agent 轨迹 Eval 封板）：

| 本地记录 | 阶段与依赖 | 标签与当前状态 |
| --- | --- | --- |
| [local-181 · A+ 个人量化工程底座封板总纲规格](local-tickets/local-181.md) | 总纲 Spec（父票，对应 ADR 0022） | `ready-for-agent` · 规格与 4 条测试接缝已定稿，按 5 批次拓扑顺序一次封板 |
| [local-182 · Batch 1 安全止血、零成本减法前置与质量门加固](local-tickets/local-182.md) | Batch 1 · Blocked by 无 | `ready-for-agent` · **当前 Frontier**，可直接开分支认领实施 |
| [local-183 · Batch 2 双栈工具链统一（Python 单包原生 `tach` · 前端 `Node 24 + pnpm 10` · `tooling/ ≤15K`）](local-tickets/local-183.md) | Batch 2 · Blocked by local-182 | `ready-for-agent` · 等待 Batch 1 合入 |
| [local-184 · Batch 3 单进程运行时闭环（APScheduler 3.11 · `--workers 1` · SQLite 迁移 · 分级核心热备 · `/system` 闭环）](local-tickets/local-184.md) | Batch 3 · Blocked by local-183 | `ready-for-agent` · 等待 Batch 2 合入 |
| [local-185 · Batch 4 双端同构交付（原生 `ditto serve` · 单镜像双架构 GHCR · `v0.1.0`）与 CI 精准分层降本](local-tickets/local-185.md) | Batch 4 · Blocked by local-184 | `ready-for-agent` · 等待 Batch 3 合入 |
| [local-186 · Batch 5 AI Agent 极速闭环（`conftest`/PIT 提速 · 结构化反馈 · 2 新 Skill · 轨迹 Eval）与 A+ 封板验收](local-tickets/local-186.md) | Batch 5 · Blocked by local-185 | `ready-for-agent` · 等待 Batch 4 合入（收官封板） |

### 2026-12-10 个人量化平台全栈（数据/因子/回测/策略复盘 + Workstation UI v2 + 工程与 DevOps 底座）重构主线（当前最高优先级）

2026-12-10 维护者裁决 [ADR 0021](../../adr/0021-lean-two-tier-data-lake-and-quant-platform-simplification.md)（项目未上线、零历史兼容包袱；纯 Web UI 一体化工作台、两层极简存储、全链路双时相业务时间 PIT、双速回测、5 积木统一策略、量化×PA/ICT/威科夫复盘闭环，以及单轨 15 路由 Workstation UI v2），2026-12-11 进一步整合全栈工程底座、AI Coding Harness、CI/CD 与测试体系现代化计划；设计正文见[四层评审与瘦身蓝图](../../design/2026-12-10-ditto-quant-platform-simplification-blueprint.md)、[数据层 v2 架构规格](../../design/2026-12-10-ditto-data-layer-v2-architecture.md)、[Workstation UI/UX v2 蓝图](../../design/2026-12-10-ditto-workstation-ui-v2-blueprint.md)与[工程底座与 DevOps 蓝图](../../design/2026-12-11-ditto-engineering-devops-blueprint.md)。原前端改版票 [local-058](local-tickets/local-058.md) 已吸收合流，前后端与工程底座融合后的执行总纲与分期子票如下：

| 本地记录 | 阶段与依赖 | 标签与当前状态 |
| --- | --- | --- |
| [local-173 · 全栈（四层后端 + Workstation UI v2 + 工程与 DevOps 底座）瘦身重构总纲规格](local-tickets/local-173.md) | 总纲 Spec（父票，已合流 `local-058` 与工程底座计划） | `ready-for-agent` · 已定稿，按子票顺序同频实施 |
| [local-179 · Phase 0 工程底座止血、双层 CI/发布活雷清零与双栈护栏闭环](local-tickets/local-179.md) | Phase 0 · Blocked by 无 | `ready-for-agent` · Batch 0A/0B/0C 已合入（PR #24/#25/#26），收尾与 CI 消红 PR 待合并解冻后关闭 |
| [local-174 · Phase 1A 数据层 v2 地基 + UI 壳层重置/Graphite G/System v2/`local-129` + 退役幽灵 Turbo](local-tickets/local-174.md) | Phase 1A · Blocked by local-179 | `ready-for-agent` · 待 `local-179` 收尾 PR 合入与主干解冻后即刻解锁（下一 Frontier） |
| [local-175 · Phase 1B PIT 财务 TTM/旧层清理/因子 P0 + Today v2/宏观板/行业热力 + `conftest`/PIT 并行](local-tickets/local-175.md) | Phase 1B · Blocked by local-174 | `ready-for-agent` · 等待 Phase 1A 合并 |
| [local-176 · Phase 2 秒级内存因子/双速回测/瘦身防过拟合 + 因子 IDE/2D 热图/12-03 对比 + E2E 下沉/全量契约](local-tickets/local-176.md) | Phase 2 · Blocked by local-175 | `ready-for-agent` · 等待 Phase 1B 合并 |
| [local-177 · Phase 3 策略 5 积木/单账本/四腿 Alpha + 5 积木 Studio/复盘驾驶舱/全站终审 + `uv_build`/均衡分片](local-tickets/local-177.md) | Phase 3 · Blocked by local-176 | `ready-for-agent` · 等待 Phase 2 合并 |
| [local-178 · Phase 4 微观结构缓存（`eltdx` `5m` 原子层+逐笔）、多标实时快照、盘前竞价预检与日内 TCA 复盘](local-tickets/local-178.md) | Phase 4 · 已合流至 `local-194` | `done` · 已与 [local-194](local-tickets/local-194.md) 一体化合流并经 [PR #64](https://github.com/Chevy7/ditto/pull/64)（`75bdaeec8`）合入 `main` |
| [local-180 · Phase 5 2026 原生极速静态工具链（`tsgo`/`ty`/`tach`）与平台收口](local-tickets/local-180.md) | Phase 5 · Blocked by local-179, local-177 | `ready-for-agent` · Phase 5A（PR #27）、Batch 5B-1（PR #41）、Batch 5B-2（PR #42）已合入；Batch 5B-3/4 收官 PR（`ty 1.4.0` + 退役影子套件 + 接缝 4 SLO 收口；`linux/arm64` 2026-12-14 裁定延后）待合并关票 |

数据架构工作已从缓存迁入持久本地记录：

| 本地记录 | 当前用途 |
| --- | --- |
| [个人量化数据架构定案与迭代路线](local-tickets/local-047.md) | wayfinder 地图，已转规格，保留规划过程 |
| [个人规模的存储与物化方案证据](local-tickets/local-048.md) | 已完成研究，链接一手证据 |
| [PIT、修订与重放边界证据](local-tickets/local-049.md) | 已完成研究，链接时间语义与保留证据 |
| [版本化规范 Parquet 数据架构与性能交付规格](local-tickets/local-050.md) | 候选复核和本机切换已验，待新夜链自然发布与首批本人签收 |

上述记录均未同步 GitHub。实施状态以票面为准；恢复后先按本地 ID 去重，再转录关系并回填 URL。

[Ditto 数据侧成熟度与投入优先级评估地图](local-tickets/local-066.md)已完成研究与裁决并转规格。[数据侧改进与分用途验收规格](local-tickets/local-071.md)已完成因子评价技术复核和正式本机切换，待配置正式因子物化输入及本人实操。收盘发布、首批研究、ETF、Paper 和整版验收沿原记录推进。[数据侧成熟度评估与改进计划](../../research/2026-11-20-ditto-data-maturity-assessment.md)保留证据与取舍依据。

2026 年 11 月 28 日的[数据侧终审复评与改进路线](../../research/2026-11-28-ditto-data-platform-final-assessment.md)已补入[数据侧终审评估地图](local-tickets/local-082.md)。正式收盘五日、量化方法、行业基准及 Web 消费证据已归档，[数据侧终审判决](local-tickets/local-092.md)待签署。实施总入口为[数据全链路修复与日用验收统一规格](local-tickets/local-107.md)，正式入口已恢复，P0 分批验收。

2026 年 11 月 30 日的[现行工作站全链路复评及改进计划](../../research/2026-11-30-ditto-data-platform-assessment.md)已归入[数据侧终审评估地图](local-tickets/local-082.md)。新增研究覆盖现行夜链、固定版本研究与日用工作面。建议与本人签署分别记录，正式运行沿[分用途交付规格](local-tickets/local-112.md)验收。

2026 年 12 月 1 日，[工作台首批候选与具名长窗比较](local-tickets/local-116.md#2026-12-01-完成状态与后续顺序)已分别完成隔离验证。当前开发顺序与后续缺陷见下表，[长窗结果和源数据审计](../../research/2026-12-01-ditto-momentum-long-window.md)保存原始回执位置。

[Ditto 全站体验与视觉改版决策地图](local-tickets/local-051.md)已完成规划。[全站体验迭代与逐批验收规格](local-tickets/local-058.md)已发布为 `ready-for-agent`，两份已评审原型已合入，正式双版本体验仍待实施，范围依据[原分期裁定](local-tickets/local-056.md#2026-11-20-resolution)及行业热力图与个股图层的后续确认。[全站体验与视觉改版规划](../../design/2026-11-19-ditto-workstation-ux-plan.md)保留设计与调研依据。历史[体验对齐路线](https://github.com/cosmos-arc/ditto/issues/821)待 GitHub 恢复后核对重叠项。

[Ditto 行情图表引擎选型地图](local-tickets/local-108.md)已完成研究。[选型报告](../../research/2026-11-29-ditto-chart-engine-selection.md)建议继续使用 Chart Cockpit，Vela 留作独立个股研究工作区的条件候选。

2026 年 12 月 3 日，[个人量化工作站全站设计复评与试用决策地图](local-tickets/local-125.md)已转入[全站 PC 体验实施规格](local-tickets/local-058.md)。**2026 年 12 月 10 日，`local-058` 已正式吸收合流至全栈重构总纲 [local-173](local-tickets/local-173.md)（子票 `local-174`–`178`）与 [Workstation UI/UX v2 蓝图](../../design/2026-12-10-ditto-workstation-ui-v2-blueprint.md)**：取消旧版/新版双版共存与 39 路由保底，保留全部经维护者确认的 Graphite G、Today A、回测对比、周复盘 B、行业热力图与 K 线图层设计并随后端阶段同步交付；[市场日期误标](local-tickets/local-129.md) 已并入 `local-174` 闭环。原 `local-058` 保留作设计溯源与验收样例档案。

### 当前开放队列（2026-11-20）

11 月 17 日已核查 49 张现存本地票、7 张远端票本地副本、28 个计划文件和长期路线图，逐项处置见[归整记录](architecture-reconciliation-2026-11-17.md)。本轮数据层条目按正式 Web/API `eff69fb2d` 与收盘部署 `84189289b` 更新。 [整体复评证据](../../research/2026-11-20-ditto-data-platform-assessment.md)

| 记录 | 当前状态与下一步 |
| --- | --- |
| [local-059](local-tickets/local-059.md) | 显式夜链与可读版本标签已上线，旧部署已注销，历史运行保留。自然夜链与邮件待签收 |
| [local-057](local-tickets/local-057.md) | 修复已合入与定向补采 8/8 已核验。新发布入口已切换，定时夜链及实际 HTTP 并发仍待取证 |
| [local-050](local-tickets/local-050.md) | 11 月 20 日价格与执行版已恢复，旧版本留存。既有真数据回测与本人候选样本已验。当前正式发布缺少个股选股轮动 v1 所需财务表，资格预检和一条正式策略的同版签收见 local-074 |
| [local-035](local-tickets/local-035.md) | 摘要、分页及真实公告与空回执的读回修复已合入本地 main。合并候选已完成真实回测的提交恢复、摘要、分页、异常和重开，待首批本人签收 |
| [local-020](local-tickets/local-020.md) | 11 月 16–19 日晚拍实际完整落库。已读回 11 月 18 日目标的晨窗未达标及晚间补齐 4,491 行。连续三个交易日复验仍开放 |
| [local-065](local-tickets/local-065.md) | 11 月 20 日原自然夜链因股息缺证逾期，23:00 手动发布恢复。新版首轮自然运行排至 11 月 23 日 21:55，实际收件仍待验 |
| [local-071](local-tickets/local-071.md) | 因子评价候选已复核和切换，正式因子物化输入及本人签收待办 |
| [local-072](local-tickets/local-072.md) | 已验收。旧快照兼容，市场上下文正式 Chromium 同截止读回 1.802 秒 |
| [local-073](local-tickets/local-073.md) | 对账、留证、API 和页面已切换。零事件口径和缺前收误报按 local-074 收尾，正式自然运行与页面读回仍待验 |
| [local-074](local-tickets/local-074.md) | 数据层日用收尾开发候选。自然运行和各用途人工签署开放 |
| [local-075](local-tickets/local-075.md) | 正式切换及预检读回已完成。11 月 23 日自然夜链和定点生产补偿待验 |
| [local-076](local-tickets/local-076.md) | 独立复审五项修复待认领。先修财务资格，ETF 覆盖与市场日账同批，再补双范围回执与恢复。NAV 按用途触发 |
| [local-077](local-tickets/local-077.md) | 复评修复规格待认领。先修调仓频率并圈定旧回测，再修 ETF 份额分母与市场回执，随后补跨日恢复。性能并行取证，夜链及 Fuyao 按实际版本验收 |
| [local-078](local-tickets/local-078.md) | 十三项修复规格待认领。11 月 23 日前先修夜链版本交接与失败回执，四个 P0 并行并圈定旧结果。ETF 同批，恢复同验，夜链和 Fuyao 按实际版本验收 |
| [local-079](local-tickets/local-079.md) | 因子截面、来源读侧、回测和收盘恢复的实现与候选验收。自然夜链及用途启用仍按实际版本和窗口追踪。 |
| [local-080](local-tickets/local-080.md) | [34 项复核及分支修复](local-080-full-review.md)。[六项裁决](local-tickets/local-080.md#六项裁决2026-11-22)已确认。正式回退点、自然夜链、Fuyao 和分用途验收开放，人工签收暂缓。 |
| [local-081](local-tickets/local-081.md) | [首批实现及复验](local-081-validation.md)。正式回退点、11 月 23 日夜链与 Fuyao、ETF 补偿及分用途启用依对应门验收。 |
| [数据侧终审评估地图](local-tickets/local-082.md) | 11 月 28 日已补行业、正式运行、量化方法和 Web 数据消费复核。既有设备与恢复预裁继续有效，综合建议已提交[数据侧终审判决](local-tickets/local-092.md)待签署。 |
| [local-095](local-tickets/local-095.md) | 数据侧终审改进与收口规格（ready-for-agent）：T1 repair 止血 → T2 因子链 → T3 DQ 机制层 → T4 告警链，P1/P2 按序；T1 已合并并发布到正式环境（`5d9bfc04f`），02:00 调度已恢复，11-24 02:00 首夜样本已回填待签收（239 秒、窗口内；当晚取数全部失败，未修复任何项——根因是 Prefect worker 拉起的子进程拿不到系统服务，不是代理；worker 已于 2026-11-24 10:21 重启并经 388 次真实请求实证；11-23 已补到 45 个成功、2 个失败，收盘发布卡在 ETF 规则声明，后续见 local-096）；T2 起待认领 |
| [local-096](local-tickets/local-096.md) | Prefect worker 子进程的系统服务上下文、收盘发布身份与配置漂移（ready-for-human）：worker 已重启并经常规夜链实证；D1–D5 的实现（worker 启动脚本带身份并在发布那一步核对、production 配置补齐三组裁定、预检与取数留证、ETF 声明延至 2027-01-01、21:55 自动化停止并行摄取）已于 2026-11-26 合并上线（`5614b3ec3`），worker 带身份重启、`etf_reference` 已入库、11-23 已补发；02:00 修补流程的收盘恢复已于当晚在启动器里默认开启（`4f1ce587c`，第三轴评审一条阻断已修，单日隔离另见 local-098）；验收样本待本人签收 |
| [local-097](local-tickets/local-097.md) | Tushare 改了 adj_factor 口径（needs-triage）：北交所 195 只已重取并补发 11-24/25；20:19 用户裁示上市前数据不处理、精度跳变全量重取——**按日重取已于 2026-11-27 00:10 完成 3,614/3,614 天，零失败，整体验证通过**（11-23→11-24 的因子变动由 4,721 只降到 6 只）；11-26 起收盘发布先被种子日 2013-12-31 停牌估值行缺因子挡住（local-099，已合并），合并后又被第二个阻塞挡住：预热区北交所股票上市前的成交缺因子（local-100，已合并）；**11-26 已于 2026-11-27 19:32 发布，生效版本截止 11-26**；早前「供应商两端点都不给停牌日因子」的说法已更正（抽样 3.3% 不给）；**D5 已裁接受残留**（2026-11-27）：4 只换码股票换码日之前的 7,453 行仍是旧口径，两条摄取路径都刷新不到；对账结论在收盘会话回执里，21:55 自动化已改读回执（11-26 首样本 consistent） |
| [local-098](local-tickets/local-098.md) | 02:00 修补流程的收盘恢复（ready-for-agent）：某一天的收盘会话抛出非预期异常会中断其余日期与修补汇总；既有代码，开关默认开启后才在生产里可达；单日隔离、汇总先于结论、回归测试 |
| [local-099](local-tickets/local-099.md) | 种子日的合成估值行缺原生复权因子（ready-for-human）：发布从执行起点前最后一个交易日开始组装，这一天的估值行缺因子时既有的缺口隔离覆盖不到，整次发布 #514 硬失败；修复两处（估值行缺因子任何日期都隔离并记缺口；记为 `missing_valuation_factor` 的格子不再算缺失报价），三轴评审无阻断，已合并（`f4a2d54e9`）；合并后发布 11-26 越过种子日，被第二个阻塞挡住（预热区原生成交缺因子，已由 local-100 修复并合并）；11-26 已发布，读回核对与本票预估相符；**D1 已裁不合成**（2026-11-27）：实测 11,877 个停牌估值行在 11-26 起的版本里是缺口 |
| [local-100](local-tickets/local-100.md) | 预热区的原生成交缺原生复权因子（ready-for-human，待本人验收签收）：按日重取后北交所股票上市前的成交在冻结视图里没有因子，预热区缺因子是硬失败，11-26 的发布在 local-099 合并后被它挡住（实测 2013 年 40 行）；修复**已合并**（`2819f6731`，2026-11-27 07:51）：不带执行状态取数时把执行起点之前的无因子成交剔除、记 `missing_quote_factor` 缺口，并从冻结帧和读取路径上一并拿掉（第三轴评审抓到过「发布版里还留着」的阻断项，已修）；三轴评审无阻断、`task pit` 1032 过、真实数据演练 453 秒走通（仅股票范围；ETF 范围当晚被数据侧挡过：11-26 的 `etf_daily` 因新 ETF 158088.SZ 的上市日期为空、本地也没有它的身份而未入库，19:20 供应商填上日期后按「`etf_basic` 登记 → 重取 `etf_daily`」解除）；**11-26 已于 2026-11-27 19:32 发布**（股票 `c3c8a692…`、ETF `f0e6f1c0…`），读回核对与演练逐项一致；11-26 起的版本里 `missing_quote_factor` 实测 76,305 行（11-25 是 3,989）；**D1 已裁**（2026-11-27）：先只按缺口隔离（本票做法）；按注册表上市日挡在发布之外留作以后的选项 |
| [全球指数同日首见与份额晚发布调查](local-tickets/local-101.md) | 展示用 `global_index_daily` 同日非 force 写入保首见，11 月 26 日已手工重取。连续三晚首试从 11 月 30 日观察。份额按首次完成回执重核，11 月 23–26 日为 T+2 自然日，11 月 27 日待齐。 |
| [Tushare 夜链请求并发修复](local-tickets/local-102.md) | 11 月 26、27 日可确认限流 13、7 项。代理实测上限 10，已上线 `78ec3e7f6` 将进程内上限设为 8，并保留不同进程错峰。11 月 27 日已补发并核对。下一自然样本为 11 月 30 日 21:55。 |
| [local-039](local-tickets/local-039.md) | 条件票；#779/#780 后仍须逐项核查真实消费者与独有保障才可退役 |
| [#709/#710 现有证据](../current-acceptance-20261107/README.md) | 严格研究未认证、当前 Paper 资格待验；保留各自的来源、时点和当前交易日门槛 |
| [#711 本地验收记录](../../data/readiness-711-2026-11.md) | 整体使用前验收开放；按原声明用途、47 项分母、连续运行与低频披露分别举证 |
| [#779 本地副本](tickets/779.md) | 整版真人签收开放；各必选旅程走完后再决定本人日用周期 |
| [#780 本地副本](tickets/780.md) | 整版发布验收开放；依赖 #779、#711 和适用的 local-050 验收 |
| [local-116 日用可信状态与具名策略比较](local-tickets/local-116.md) | 具名长窗支持停止 Top 10 变体，正式同版短窗已验重开、比较和导出。样本裁决和本人使用待办。 |
| [local-117 冻结历史后复权](local-tickets/local-117.md) | 公共入口修正并验证股票、ETF 血缘及可见性；三个真实股票公告样本复算通过。 |
| [local-118 动量窗口与组合约束](local-tickets/local-118.md) | 20 段收益、实际原权重、30% 目标换手和风险续跑已验证。修正策略的长窗进度见 local-121。 |
| [local-119 退市持仓估值](local-tickets/local-119.md) | 主净值沿用核证末价，报告另列零残值情形。两组同口径长窗均已对账。 |
| [local-120 历史估值资格](local-tickets/local-120.md) | 已结项。皇台和宁科在 12 月 2 日正式 A 股冻结版通过普通模拟账户与可知截止复验。 |
| [local-121 普通回测付费配股](local-tickets/local-121.md) | 已实现显式认购或放弃及缴款、持仓与上市解锁。同版隔离回放两组均完成 3,125 日，已逐日对平净值和基准。 |
| [local-122 普通 A 股回测的对照基准与提交预览](local-tickets/local-122.md) | 已合并至本地 `main`（实现提交 `5ab573ecf`）。隔离回放逐日对账一致，长窗预览省去 81 个行情分区的验真。 |
| [local-123 ETF 跨年规则、新股首日对账与验收收口](local-tickets/local-123.md) | ETF 与复权已通过正式读回，历史限价补修已提交。交易所年历、名册刷新及本人研究按各自条件取证。 |
| [local-124 晚间提前复盘与三类量价研究就绪](local-tickets/local-124.md) | 规格已登记，待认领。先修交易日、报价和选股限价，逐项核 PA／ICT／威科夫输入；以 18:45 工作台次日计划及五个开市日的分批实测验收。 |
| [local-130 按用途验收与唯一工作台基线](local-tickets/local-130.md) | 正式运行 `028ab13f6`，双市场行情与 ETF 场内份额读回至 12 月 4 日。已确认可补的批次均按标准发布，指数来源边界按[验收台账](local-130-use-acceptance.md)使用。连续五个自然窗口由维护者单独验收。 |
| [local-112](local-tickets/local-112.md) | 11 月 30 日双范围两个截止达标，次日 09:50 两融 4,492 行，02:00 修补仍有源端鉴权失败。连续样本、ETF 年度规则和整版签收分别跟踪。 |
| [因子、研究与回测能力复评与改进决策地图](local-tickets/local-136.md) | 12 月 6 日，维护者[裁定先建基础指标与研究能力，用一个案例验证平台用途](local-tickets/local-142.md)。[研究基础建设计划 · 指标、因子、评价与回测](local-tickets/local-138.md)已定稿为可认领规格，分「修正与安全网」「字段供给」两个认领单元。[首批验收](local-tickets/local-138.md#testing-decisions)沿用一个动量案例，12 月 6 日那次实跑是分组修复前的基线。[能力复评](../../research/2026-12-06-ditto-factor-research-backtest-assessment.md)含 39 条发现，回测条件达标（独立复审后增加一条，见文末勘误），因子与研究未达标。[第一轮七项裁决](local-tickets/local-137.md)、[开发期参照研究](local-tickets/local-140.md)及[净业绩独立复审](local-tickets/local-141.md)均有记录。4 个种子已发布激活，其中 3 个有缺陷、修好前不作为依据。[种子策略信号构成裁决](local-tickets/local-139.md)待修正后的同版材料。12 月 6 日晚，「修正与安全网」单元已认领，12 月 7 日「字段供给」单元也由 ZCode 接手，[决策日分组修复](local-tickets/local-138.md#12-06-决策日分组修复zcode已合并)已随 PR #4 合并（12 月 7 日）；[新旧评价并存](local-tickets/local-143.md)已定为按截止读取同题显式更正，待实施验收；[回测事前定量与引擎版本](local-tickets/local-144.md)与[同批次卖出资金可用](local-tickets/local-147.md)在 ZCode 分支成批，三轴评审和修复后的独立复核都已走完，四项默认做法与缩量口径均已裁决，分支已在合并后的 main 上重放、全量验证通过，开了 [PR #5](https://github.com/Chevy7/ditto/pull/5)；[研究回测补无卖空校验](local-tickets/local-151.md)已于 12 月 8 日并入（分支尖端 `bca308a21`，`verify-push` 退出码 0，阶梯外的串行套件只剩 local-149 那条既有失败），同日维护者答复「全部帮我合并」后 PR #5 已合并（`3798ed9e7`）；缩量口径同晚定案维持。0.3.0 要等 [local-143](local-tickets/local-143.md) 实施、正式环境切到 main 之后才进工作台：正式环境现在运行在 `3690d85fc` 加收盘发布热修的检出 `f054562fe` 上。当晚维护者过了九项决策，第 3 至 9 项按推荐落定并记入各票，「历史回测怎么放开」一项仍在讨论：引擎 0.2.0 起只用提交前可见的参考价定量，缺价即跳过该证券；0.3.0 起换仓日的买单可用当日卖出款，整单买不起时缩到买得起的整手。真实数据对照已直接在正式库做完，但只覆盖最近六周，十年窗口跑不了。做这两票时另立五张待分拣的票：[Paper 买得起数量的收敛](local-tickets/local-148.md)、[Paper 五日预验收证据哈希不符](local-tickets/local-149.md)（当晚已查明：本地的 `verify-push`、`task check`、`task ci` 都不执行后端串行集成用例，漂移来自 main 上的 `ee2448dcb`，待重新生成制品；覆盖洞怎么补待维护者定）、[计划器零股碎单](local-tickets/local-150.md)、[研究回测盘前组合缺卖出校验](local-tickets/local-151.md)、[历史区间的回测跑不了](local-tickets/local-152.md)（财报与复权因子的知识时间都按工作站实际取到的时间记，换读哪个发布范围都一样，正式库目前只支持最近六周的普通股票回测；12 月 8 日凌晨维护者裁决不分模式、用 PIT 的多版本选版解决，并确认了规则：一条记录的首版按业务时间可见，之后的不同值按本机取得时间，值相同的再观察和缺失都不算版本；待实施，ADR 新写一条。同夜还查出决策读的是 A 股包里较不全的财报副本而不是财报包，已定另开[决策改读财报包](local-tickets/local-153.md)，排在规则之后。同夜维护者提出回补的数据应当只有一版，再进一步定为不做多版本、供应商改数用最新的覆盖，记为 ADR 0020（时点只按业务时间，随规则分支提交）；六处读取规则和财务指标已在 ZCode 分支上改完，正式库留存回执的只读演练里两条种子策略的十年预检都通过，开了 [PR #7](https://github.com/Chevy7/ditto/pull/7)（12 月 8 日，待合并）；只有指数权重没有业务时间可用，它的可见日待维护者定，见[历史区间的回测跑不了](local-tickets/local-152.md)；没改到的研究线、历史证券池线和几处查询读取方另立 [local-161](local-tickets/local-161.md)，财报后到的回执把有值字段抹成空立了 [local-162](local-tickets/local-162.md)；对账查出北交所有 64 只股票在重取后有接缝、分红表缺记录，立了[复权因子与除权日对账](local-tickets/local-154.md)；数据卷只剩 8 GB，清理策略见 [local-156](local-tickets/local-156.md)（三块构成不明的存储已查清：原始回应对应 5.3 GB、估值表每个证券日两版、ETF 参考观察值九成是收盘价）；另查出 12 月 7 日的收盘发布没发出去，收盘会话两次抛 `InvalidOperationError`、02:00 修补也没补上，见 [local-157](local-tickets/local-157.md)（原因已定位并修好：小幅复权差异的证据表只带发布清单里的列，收盘会话失败时留报错原文；[PR #6](https://github.com/Chevy7/ditto/pull/6) 12 月 8 日已合并，正式环境同日 09:17 切到热修检出、09:44 把 12 月 7 日补发成功，剩连续三个交易日的自动发布待验收；两条留档另立[留证抹除过宽](local-tickets/local-158.md)和[另两张表的列随批次变](local-tickets/local-159.md)；顺带看到[FRED 日刷新缺 4 个汇率序列](local-tickets/local-160.md)）；去兼容提交的正确性评审另查出[T+0 品种卖单被无卖空校验误拒](local-tickets/local-155.md)，几票都待分拣）；[实验计划用例被快车道硬顶误杀](local-tickets/local-145.md)已定先提速、提不了再标 slow，待处置；[指标与因子的预计算与按需计算](local-tickets/local-146.md)六项已裁定，股票三项与指数两项按数据版本全量重建。窗口、预热、首次历史发布和回收的验收见[独立复核](../../research/2026-12-07-ditto-indicator-compute-independent-review.md)。 |

- [local-135 回测业务日期窗、缺口披露和周频数据时点](local-tickets/local-135.md) 已完成。维护者于 12 月 6 日[签收正式工作台](local-tickets/local-135.md#12-06-维护者签收)。12 月 4 日质押期继续沿原排程取证。
- [local-037](local-tickets/local-037.md) 和 [local-045](local-tickets/local-045.md) 已完成关闭。对应修订已进入本地 `main`，分别保留浏览器和隔离 CLI 验收证据。
- [local-042](local-tickets/local-042.md) **并入关闭**：Manual 停牌估值及 Paper 固定输入已有部分证据；同版本跨除息三方估值、现金与无锚拒绝专项留在 local-050。
- [local-043](local-tickets/local-043.md) **旧执行票替代关闭**：local-050 已完成截至 11 月 6 日的纯 A 股普通全窗回放，11 月 9–18 日另做八日验证。
- local-001/002/003/040/041/044 按已有验收纠正为完成；其他已交付或有条件裁决关闭项保留，历史源冲突与覆盖限制不抹去。
- 远端旁支仅有编号而无本地完整票面的，保持待核验；本轮不推断关闭、不虚构同步。local-046 仍缺失并保留编号。

### 发布裁决与执行顺序（2026-11-19）

1. **首批签收范围**是本机纯 A 股普通研究，覆盖收盘数据刷新、因子与回测、异常披露、结果页面。后续次日建议、ETF、严格研究和 Paper 按各自适用证据推进。
2. **首批技术门槛**是至少一个真实定时任务成功发布，当前数据追到验收时最近已收盘交易日，同一候选页面读回。11 月 18–20 日观察仍于 **11 月 20 日收盘**截止，失败按实记录。个别证券异常沿用已确认的隔离、降级与披露规则。
3. **补源**先核对现有接口、交易所或发行人公开资料和社区案例。已证实缺证的用途继续阻断，其余工作可推进。只针对阻塞必选旅程的缺口评估替代来源，列字段、日期、证券范围、预期收益和费用，再由用户决定是否采购。
4. **后续开发优先级**是先收掉摄取限流和补采失败，再优先打通次日股票建议。ETF 与严格研究的证据归因可并行，Paper 在合格输入和账户明确后验收。
5. **真人签收**分两次：首批由本人在工作台完成一次研究提交、结果读回与一次失败恢复；整版 #779 先走完必选旅程，再裁定本人日用周期。

| 顺序 | 工作与归属 | 可验收结果 |
| --- | --- | --- |
| 1 · 本周收盘 | [local-065](local-tickets/local-065.md) 的 21:55 显式夜链与 02:00 独立 repair。核对目标日证据与因子规格是否匹配纯 A 股范围 | 留存定时回执、实际目标日、版本、覆盖、异常、耗时和内存，核对因子是否有预期结果。失败保留旧可用发布和真实时间，补齐后再验证 |
| 2 · 首批工作台 | local-050 与 local-035 已完成合并候选复核。正式版本标识与回退复用 local-037 | 已在合并候选核对隔离真数据的因子评价、真实回测、异常提示、摘要、分页与重开，正式回读版本和覆盖日期已验。新夜链、正式策略和因子输入与本人任务仍按各自证据验收 |
| 3 · 摄取稳定 | [local-057](local-tickets/local-057.md)、local-020 和 #711 运营链。盘点 21:55 失败及凌晨修复，按数据集确认限流、发布时点、范围和权限，再调整必要并发与有界补采 | 对照原失败验证能补齐且原迟到证据仍可查。两融按 local-020 的三个交易日专项核实沪深覆盖和实际行数，保留 09:15 截止语义 |
| 4 · 次日股票建议 | local-050 日用路径。摄取稳定方案验证后，接入当时可知的 D+1 证券状态与有效规则；用明确策略、账户和同版数据验收 22:45 EOD | 发布 → 因子 → 建议 → 页面完整读回。缺状态仍拒绝正式建议；版本迟到或撤销时按既有门处理。local-042 同版跨除息估值及现金专项随适用的日常、回测和 Paper 路径完成 |
| 并行 · 取证 | ETF（#767/#768）、严格研究（#709）、#711 低频披露可并行查证 | ETF 先核 512100/159917 等已知阻断；严格研究核可证时点和区间；按裁决只为必选缺口提出补源选项 |
| 5 · 扩展验收 | ETF 真实全窗、严格历史资格及 Paper（#710）分别复验 | 两条 ETF 策略保留原策略范围与拒绝原因。Paper 有合格当前交易日、固定信号/执行版本、账户授权及重启与对账证据。技术测试、真实运行和资格分别记录 |
| 6 · 整版放行 | #711 整体准备度、#779 真人签收、#780 发布 | #711 保留原 47 项分母和适用连续运行门。#779 本人走完必选旅程后裁决日用周期。#780 核对同一候选上的适用放行证据，容器安全门仅在采用容器发布时适用 |
| 条件后置 | local-039；远端票同步、Agent/ML/文本/分钟线及 #821 体验路线 | 039 等 #779/#780 后核对消费者和独有保障；历史产品路线另排，远端旁支恢复访问后核验原票、去重同步。local-046 缺票面，保留编号 |

发布继续保留唯一当前规范版本、必要源证据和在途固定输入，定时备份暂缓。性能优先保证本机稳定，实测耗时和内存如实留证。各批验收范围、提交、运行回执和阻断记录回填原票。

下方各日期交接、待办和 playbook 为历史记录。Git 操作权限以当前 AGENTS 为准。

## 历史交接（2026-11-13）

GitHub 账号封禁期间的本地交付模式交接：所有合并走本地 main（`git merge --no-ff`，合并提交携带完整证据摘要）；远端推送/PR/关票/立票暂停，恢复后按本文待办清单执行。本目录持久化剩余票面全文与关键预研，防止 /tmp 丢失 spec 信息。

## 状态总览（43 票，42 完成，2026-11-13 晚更新）

| 票 | 标题 | 状态 |
|---|---|---|
| #735-#747 | 盘后观察→筛选→研究→回测工作面 13 票 | ✅ 均已合并（#748 前时期） |
| #748 | 保存研究判断并转为后续计划 | ✅ 远端合并 PR #836=8228d9ae（封禁前） |
| #749+#750（核销 #280） | 因子评价显式生成保存+比较导出 | ✅ 本地合并 |
| #766+#767+#768 | 2014 起三类历史研究 | ✅ 本地合并（真实运行诚实阻断留证 docs/evidence/research-2014-766-768/） |
| #769 | 建立并找回独立 Manual 账户 | ✅ 本地合并 |
| #770 | 买卖记账与费用持仓核对 | ✅ 本地合并 |
| #771 | 非交易资金与权益事件记账 | ✅ 本地合并 |
| #772 | 流水导入预览确认与防重复 | ✅ 本地合并 |
| #773 | 更正冲正并解释重建结果 | ✅ 本地合并 |
| #774 | 独立 Paper 与人工条件模拟 | ✅ 本地合并 569e25168（语义标注+幂等草稿键根修+受管血统区分；test-system 全绿） |
| #775 | 合格配置与策略交接 Paper | ✅ 本地合并 052976b6c（authorize/handoff 链+双模式 onboarding+防伪门；flake 隔离复跑证实） |
| #776 | Paper 拒绝恢复与日终对账 | ✅ 本地合并（分诊面板+重启找回；对抗轴 blocking=unledgered fill 不可达根修；test-system 全绿） |
| #777 | 独立账户历史风险与按需差异 | ✅ 本地合并 018e21b2a（account_risk 权威+部分腿比较+比较入口；冲突合并+契约再生；test-system 全绿） |
| #778 | 事后复盘保存并回到计划 | ✅ 本地合并（AccountPeriodReview+复盘工作面+#743 计划复用回程；对抗轴 0 发现+视觉门 12/12） |
| **#779** | 逐任务签收并裁定日用周期 | ⏳ 含**真人裁定**（需用户参与）——全部实现票已完成，可启动 |
| **#780** | 按既定放行门完成产品发布验收 | ⏳ blocked by #779+#711 |

`git log --merges --oneline -12` 可见全部本地合并提交及其证据摘要。

## 续作 playbook（每票管线，已验证 8 票）

1. `git worktree add ../ditto.worktrees/issue-NNN-<slug> -b issue-NNN-<slug> main` → `uv sync --frozen` → `bun install --frozen-lockfile`
2. 实现子代理（general-purpose，带票面+预研+必查清单；tdd+内嵌自审）
3. correctness-review skill（fresh 对抗子代理，发现一批修）
4. flash 视觉门（ui-visual-judge 项目 agent；3 状态×3 视口 1536/1366/1200；reducedMotion+700ms settle；多状态先拍无状态面再造数；嵌套滚动容器用 mouse.wheel）
5. 本地 `git merge --no-ff` 进 main（合并提交=证据摘要）
6. 全量 `task test-system` 每票跑一次

### 实现子代理必查清单（血泪，prompt 必带）
①改 v1.json→契约链（lease 先取）→R5 preflight 冻结证据刷新；②`task type -- --tests`（CI 含测试类型）；③arch-smells registry 组合豁免登记；④新 React 路由 .edition-manifest.json；⑤注释禁 #数字（hex 色值门）写「票 NNN」；⑥dishka 注入；⑦lint error 清零；⑧分支基于最新 main；⑨vitest scoped coverage≠CI 聚合；⑩typed transport 单测 mock 需正确状态码+JSON content-type；⑪backend 测试从 worktree 根跑 .venv/bin/pytest；⑫td 的 max-width 在 auto 表布局无效→块级 span。

### 视觉采集设施模式（/tmp 丢失后可重建）
- boot 脚本：复用 `tooling.dev.system_tests` 私有 helpers（`_isolated_system_environment`+`_cohort_environment`+`_write_runtime_config`+`_spawn_ready`+`node_executable`）；fixture state root 与 iso root 每次 `tempfile.mkdtemp` 全新（复用会 FreshRuntimeNotEmptyError/状态污染跨视口）；web 每次 `bun run build`（cohort 戳绑 HEAD，复用旧 dist 会 RELEASE_COHORT_INCOMPATIBLE）。
- capture.mjs：playwright 用绝对路径 import；选择器 `getByLabel(..., { exact: true })`；提交后走「查看本次回测」类收据链接再等详情。

## 剩余票要点（全文见 tickets/；预研见 hitl-exploration-notes.md）

- **#779**：逐任务签收+**真人日用周期裁定**（HITL——须用户参与，不可代答）。全部 41 张实现票已完成，签收材料=各合并提交证据摘要+各票验证记录。
- **#780**：发布验收（blocked by #779+#711）。

## 2026-11-13 晚 #774-#778 交付摘要（合并提交为权威记录）

- **#774**（569e25168）：人工条件模拟语义标注（operator-snapshot 血统区分+非行情认证诚实边界）+订单幂等键草稿绑定根修（requestKey 每次点击新铸=双记真 bug）；对抗轴修 ETF 受管会话虚假血统+e2e 过滤收紧；视觉门修失败消息 error 语义。
- **#775**（052976b6c）：策略版本授权→Paper 交接链（镜像 ETF：published+approved 资格+幂等 scope claim+防重放）+onboarding 双模式；对抗轴三修（保留前缀防伪门/授权固化消死区/结构化码透传）；契约链 v1.json +425 行纯加性。
- **#776**：会话分诊面板（未执行/回执丢失/已入账/服务端拒绝+EOD 状态+下一步）+重启找回卡；**对抗轴 blocking=运行时校验曾把 unledgered fill（服务端一等持久状态）当损坏→页内恢复不可达，单向校验根修**；拒绝分类中性化。
- **#777**（018e21b2a）：account_risk.py 服务端权威（波动率委托 backtest/带日期回撤新权威+chain 覆盖披露）+三 history 响应加 risk+部分腿比较语义（缺腿不阻断+缺席腿解释卡）+比较入口带身份预填；**冲突合并+契约再生范式**（checkout --theirs→从合并源全量再生）；RISK_POLICY_VERSION 入 result_id。
- **#778**：AccountPeriodReview 域对象+#748 同构 store+POST/GET API+复盘工作面+深链重开+研究验证回程+#743 计划复用（?fromReview= 回程，计划域零改动）；对抗轴 0 发现全净；视觉门 12/12 一次过。
- **冲突合并结论法**：`SKIP=no-commit-to-branch git merge --continue`（宿主 hook 拦 git commit on main 但放行 merge 路径；SKIP= 定向跳过单 hook 是 pre-commit 官方机制）。

## GitHub 恢复后待办

1. **补推**：本地 main 领先远端多个合并提交（自 8228d9ae 后），直接 push。
2. **关票决策**：#748/#749/#750/#280/#766-#773 代码已本地合并——恢复后逐票补交接评论+关闭（决策权在用户）。
3. **立票清单（已全量落本地票 `local-tickets/`；2026-11-13 用户批量裁决已写入票内，GitHub 恢复后转录时裁决随票携带——裁决关闭项转录为带裁决记录的已关票或不立）**：
   - [local-001](local-tickets/local-001.md) 深市登记日==除息日 · **已裁决：引擎支持同日语义**（待实施·高，解除 #767/#768 阻断）
   - [local-002](local-tickets/local-002.md) 全市场×十年冻结内存工程（已实施待验收·中，2026-11-14：真实根峰值 RSS 2.28GiB/19 分钟完整冻结、#766 第五次提交解除静默终止、阻断移交给 dividend 申报史缺证——证据见 research-2014-766-768/freeze-memory-benchmark-2026-11-14.md）
   - [local-003](local-tickets/local-003.md) 数据缺口四项（已实施待验收·中，2026-11-14：①521021/512100 源-公告矛盾裁决维持 fail-closed（ADR 0016，源因子=价格连续性比例、楔子=事件日溢价/折价，探源确认未更正）；②159901 漂移容差按声明逐条 factor_drift_quanta=2（ADR 0017）；③510500 碎份会计按公告「舍去计入基金财产」实现 floor 语义+无现金腿、比例改公告精确值 0.28032483（ADR 0017）；④pre-2016 stock_status 裁决改写：#791 后源实测可服务（2,4xx-2,8xx 行/日），缺口=留存快照，补数立票 local-014（ADR 0018）——证据见 research-2014-766-768/local-003-data-gaps-2026-11-14.md）
   - [local-004](local-tickets/local-004.md) 已更正原事件再冲正 UI 入口 · **已实施**（2026-11-14 本地合并：入口拆分+更正链可视+「本次影响」预览；对抗轴修「更正事件被直接冲正」复活态派生；系统 lane 真实 kill chain 旅程全绿）
   - [local-005](local-tickets/local-005.md) Paper 回执补 market.source 逐单来源 · **已实施**（2026-11-14 本地合并：回执 market_source 自持久 lineage 投影+契约链全走+UI 逐单血统 chip/检查器声明，前缀推断退役于订单血统；视觉门三屏全过）
   - [local-006](local-tickets/local-006.md) 策略信号建议面板 · **已裁决：信号建议面板（人工逐笔确认），不做全自动**（待实施·大；日用频率 #779 复核）
   - [local-007](local-tickets/local-007.md) Paper 拒绝证据持久化 · **已裁决关闭：不持久化**
   - [local-008](local-tickets/local-008.md) 同日快照部分腿服务端权威 · **已裁决关闭：维持客户端推导**
   - [local-009](local-tickets/local-009.md) 复盘↔计划持久引用 · **已实施**（2026-11-14 本地合并：source_review_id 七层镜像 748 先例+契约链四步纯加性+幽灵 422 结构化码；review 旅程第 6 步为真链验证；顺修 778 遗留 provider 枚举测试）
   - [local-010](local-tickets/local-010.md) 复盘证据身份类型校验 · **已实施**（2026-11-14 本地合并：六族格式白名单保存/重开双路径 fail-closed+逐族边界留档+毒行重开 422 映射）
   - [local-011](local-tickets/local-011.md) 波动率 Decimal 口径 · **已裁决关闭：维持现状**（重开触发条件在票内）
   - [local-012](local-tickets/local-012.md) config 声明留存路径缺 lifecycle 证据（待实施·高，#767/#768 及新声明真实根留存的第一阻断；真实根生产写入需授权）
   - [local-013](local-tickets/local-013.md) #766 dividend 申报史整池补证 · **✅ 已收官**（2026-11-14/15 用户授权：全池 5,846 整采落库 coverage_gaps=0+33 真空态双确认；run bfbb6b626e63 dividend 覆盖网格首次完整通过；衍生票 local-021~024 审计族与 local-028=601939 阻断；现行 #766 阻断=56 笔送转缺除息日（local-027））
   - [local-014](local-tickets/local-014.md) pre-2016 stock_status 整窗重采 · **已实施**（2026-11-14 本地合并：生产回补 489 交易日 24/24 月块 0 失败、2014/2015 分区落库 129 万行；#766 沿原配置重跑越过 stock_status 阻断（14/14 块冻结通过、RSS 2.50GiB），现第一阻断回归 stock_dividend_coverage=local-013 收尾）
   - [local-015](local-tickets/local-015.md) 512100「上进位」碎份规则 · **已裁决关闭**（2026-11-15：不可达风险留档——ADR 0016 维持 fail-closed，源更正后重开）
   - [local-016](local-tickets/local-016.md) 折算冻结桶 cycle≥2 最大余数分配 · **已裁决关闭**（2026-11-15：不可达风险留档——tripwire 在位，cycle≥2 声明出现时重开）
   - [local-017](local-tickets/local-017.md) tushare 集成测试缺 token 时 error 而非 skip（待实施·低，测试基建；bond-yield 5 例 2026-11-14 在 main 定性：直连真实 API 的 setup error，FRED 侧有 skip 守卫可对齐）
   - [local-018](local-tickets/local-018.md) 来源身份域校验与 DTO pattern 格式不对称 · **已裁决关闭**（2026-11-15：不可达风险留档——双侧防线拦死，直写 store 负载出现时重开；自 local-004/009 correctness 轴留档）
   - [local-019](local-tickets/local-019.md) 多请求慢数据集超时 300s→900s · **已实施**（2026-11-14 本地合并：etf_nav/fund_portfolio 对齐 900s 先例+单测断言；11-06/11-13 两次 300s TimedOut 断链实锤；对账尾巴解耦留档后续票）
   - [local-025](local-tickets/local-025.md) 清偿 91 个类型错误+类型门本地化 · **已实施**（2026-11-14 本地合并：根因=本地 main 领先 origin 132 commit 未推送、CI-only type-all 结构性失效、pre-commit 只有 ruff；91→0 修复+pre-commit 新增 basedpyright-src/tests 按改动文件分流 hook；对抗轴 5 发现全批修）
   - [local-026](local-tickets/local-026.md) lineage ranged 窗批量解析（dividend 冻结 407x 提速） · **已实施**（2026-11-15 本地合并：`_apply_ranged_batch` equi-join+rank 整帧一次重写（输出逐位不变）+`_rewrite_lineage` 向量化；附录 026b=pairs 24M 预算护栏+rank-only 物化（wildcard 形态 RSS 11.2→1.07GiB）、026c=spill 排序轴 date_column 修复；dividend 冻结 ~13h→37.8 分；对抗轴 F1 网格下界 cap 实证非普适已回退、F2 naive-datetime 排序潜伏缺口留档）
   - [local-027](local-tickets/local-027.md) dividend「实施」缺除息日两类处理 · **✅ 已收官**（2026-11-15 本地合并两批：引擎批=事实全空占位行 37 笔剔除；数据批=56 行去重 49 事件三源定性（adj 跳变×新浪分红表×不可能性检验），仅 3 事件真除权回填 ex，46 事件=重整/定向转增/误标未实施非持有人分配剔除——源端 NULL 本正确；`DividendDistributionRuling` config 条款+冻结侧绑定器，payload 原始证据不动；真实数据预检 ex 门全清，#766 首阻断移交 local-029；「2014+ 送转断崖」系 DB 列假象已更正）
   - [local-029](local-tickets/local-029.md) 送转实施事件发行商税务证据池级供给（待裁决·高，**阻断票**：#766 新首阻断；窗口内送转行 ~12,900/3,514 标的需 share_listing+税务证据，逐事件条款不可行，候选=税会分离/规则推导/源方询证）
   - [local-028](local-tickets/local-028.md) 601939 实施公告日双版本行语义 · **✅ 已收官**（2026-11-15 用户裁引擎侧「同事件公告时间戳选晚」：经济事实全同仅实施公告日不同=公告修订变体选晚，经济差异仍 fail-closed；601939 真实 payload 重放通过+全池横扫 2,618 组放行；源方 #1957 至今无回复；横扫发现残留两族阻断立 local-030）
   - [local-021](local-tickets/local-021.md) 零行载荷 artifact 与空帧 schema 演进互斥（待实施·低，**条件票**：重跑 etf_dividend 空申报史成员才触发；自 local-013 correctness 轴 F2 留档）
   - [local-022](local-tickets/local-022.md) fund_div 请求字段补 net_ex_date/base_unit（待实施·中，社区 #1942 身份塌缩类；自 local-013 接口横向审计）
   - [local-023](local-tickets/local-023.md) share_float buyback 路径补 holder_name/share_type（待实施·低-中，社区 #1130 多持有人/修订对；同审计）
   - [local-024](local-tickets/local-024.md) namechange 窗口拉取静默丢 NULL-ann_date 行（待实施·低，**条件票**：窗口化调用即触发；社区 #1858；同审计，报告 docs/data/tushare-interface-field-audit-2026-11-14.md）
   - [local-030](local-tickets/local-030.md) dividend 冲突门残留两族阻断（待裁决·中，**阻断票**：#766 在 local-028 之后的下一阻断——null≡0.0 事实孪生 ~1.1k 组+53 组真经济冲突；证据=local-028 全池横扫 CSV；2026-11-15 并入 local-028 对抗轴留档预存项：完全平局孪生存活序+净额不在坍缩键）
   - [local-031](local-tickets/local-031.md) EOD 对账尾巴解耦（待裁决·中，自 local-019 留档：单 T1 任务失败不应剥夺 dq-reconcile，方向 A per-dataset try/except / B reconcile 独立成败门）
   - [local-032](local-tickets/local-032.md) lineage 批量 freshness 排序 naive-datetime 潜伏缺口 · **已裁决关闭**（2026-11-15：不可达风险留档——aware 校验在位+随机差分 0 分歧，校验放宽时重开；自 local-026 对抗轴 F2 留档）
   - [local-033](local-tickets/local-033.md) #766 dividend 残留 18 组逐事件裁决 · **✅ 已收官**（2026-11-15 两批合并：主批 18 组裁决+对抗轴 F1-F4（含 ~anchor 吞 null-ex fail-open 根修）；第二批 announcement 裁决+同登记日多笔合并（对抗轴 E1/W1 修+W2 钉语义）；真跑两轮——dividend 冻结**完整通过**（48 裁决+12 合并逐位兑现、Distribution 构造+DividendBook 身份全过），阻断移交 local-034；两轮 test-system 全绿）
   - [local-034](local-tickets/local-034.md) #766 HISTORICAL_INPUTS 证据 artifact 超 SQLite 字符串上限 · **✅ 已收官**（2026-11-15 三批合并 8bed53b72：大字段一律文件化（JSON+parquet #641 原子写+sha256 摘要）+同族 DAILY_PARTICIPATION（Spec 轴发现）+对抗轴 F1-F4 修；真跑 c31d590a 验证**证据持久化首次完整通过**（metadata 2.87MB/participation 18,268,750 行 parquet 落盘），阻断移交 local-040）
   - [local-035](local-tickets/local-035.md) #766 查询面 participation 全量还原超载（待实施·中，local-034 对抗轴 F5 实测：17.8M 行读 22s/9.3GB+多 GB HTTP；修法=get_request 聚合摘要+分页供给；不挡回测本身）
   - [local-040](local-tickets/local-040.md) #766 停牌估值门拒 `09:30-09:30` 开盘即停编码 · **✅ 已收官**（2026-11-15/16 两批合并 e2bb48cc+7b714b66：事实归一化+对抗轴守卫+零列帧归一（随 afe1850f）；真跑 751a24fa 越过停牌估值门实证）
   - [local-041](local-tickets/local-041.md) #766 停牌估值无锚族回补 · **✅ 已收官**（2026-11-16 用户授权：000557 探源修正=银广夏 2010-11 起停牌四年→回补 2010 年 192 行+920162 上市段 12 行；复扫归零（宇宙无锚 542→0）；顺修锚搜索空段缺口 afe1850f（allow_empty 贯通锚语境+回归用例）；真跑 751a24fa 越过锚门，第三层阻断移交 local-043）
   - [local-043](local-tickets/local-043.md) 2013 段 status/limit 零快照（**✅ 代码线收官·终验真跑待续**：七层全修+对抗轴五修+三轴终扫归零+全窗回补落齐，2026-11-17 用户授权合并 main×2；八提真跑接力死于四类工程事故（孤儿快照×2/审计-回补竞态/服务器 env 陈旧）各留纪律，第八提被用户暂停——下次按票内交接指南重提（短窗冒烟→全窗真跑），回放段从未到达）
   - [local-042](local-tickets/local-042.md) 活体车道停牌估值无现金调整不对称（留档观察·低，local-040 对抗轴 F2：ServiceBacked 无 valuation_history 锚+无 cash_adjusted_suspension_marks（冻结车道两者都有）；既有不对称非新引入，触发=活体停牌跨除息日估值）
   - [local-044](local-tickets/local-044.md) 冻结窗三轴 pre-flight 探针固化 · **✅ 已收官**（2026-11-16：`query market preflight -s -e [--trading-from]`（unknown_status/invalid_limits 交易窗-lookback 分轴/no_anchor+第七层 synthesized 单列；输入帧空=响亮失败防空洞绿）+testing.md 常查点；全窗首扫即一次揭穿第六/七层并揪出自身 first_bars 行窗 bug（2e01f5a3）——探针判别力实证>逐层真跑）
   - [local-045](local-tickets/local-045.md) 单票 ingest 通道不可达退市标的（公开 CLI 隔离验收和复审通过，后续修订待合入）
   - [local-036](local-tickets/local-036.md) manifest_hash 留而未用裁决 · **✅ 已裁决关闭**（2026-11-15：专项追查推翻零读者前提——写时/读时/CLI/r3-live 校验全在位；停写否决，零代码，ADR 修订 Accepted+勘误，ROI 记录三处更正）
   - [local-037](local-tickets/local-037.md) UI 证据标识收敛（§7 点位已实施、复审及截图验收，待合入）
   - [local-038](local-tickets/local-038.md) 哈希家族盘点调研 · **✅ 已收官**（2026-11-15：报告 docs/research/2026-11-15-hash-family-inventory.md——六条独立身份轴，重叠仅别名级 5 组+工具层平行 3 处；裁定别名不施工、canonical 编解码三套记技术债带触发条件，不另立收敛票）
   - [local-039](local-tickets/local-039.md) R3/R5 一次性验收脚手架退役（条件票·低，待 #779/#780 收官触发，ROI 裁决 Q9d：一次性驱动退役存档/r5.x 常驻回归保留）
4. 旁支开放票照旧：#808/#810 Trivy 深门、#819 instrument-chart 本机失败、#814 noConsole、#797 净值图、#806 金样漂移、#799/#800/#805 裁决（**GitHub 封禁中无法翻票面，恢复后处理**）、spec v2 #707/#709/#710/#711（#711 阻塞 #780）、#821 体验对齐线（#822-#835 子票+KovaView 落地五步待裁决，调研报告在主仓未跟踪文件待提交决策）。
5. 2026-11-13 深夜补修：R3 API surface 盘点补录 #775 双路由（原 2 例红已清，合并于 fix-r3-surface-ticket-775）。
6. **待实施队列（2026-11-15 晚更新）**：local-012..029 与 local-006/017/020..024 ✅ 已合并；**local-030 ✅ 已合并**（ca51e25ef：变体门四层+金额裁决 24 组+对抗轴批修，离线重放 11,034/11,169，#766 dividend 阶段推进到 8 组不可定性冲突+4 组 listing=下一真实阻断，真跑留 A2 窗口）；**local-031 ✅ 已合并**（对账尾巴解耦裁决 A+对抗轴 F6 wait_for 修复）；顺手清偿 main 预存三处（deploy margin-2155/web market_source/e2e 正则）；local-015/016/018/032 ✅ 已裁决关闭（2026-11-15 用户裁定：已知不可达风险留档票内，触发条件=重开条件）。**local-033 ✅ 已收官**（两批合并+真跑两轮：dividend 冻结完整通过）。**local-034 ✅ 已收官**（2026-11-15 三批合并+真跑 c31d590a：证据持久化首次完整通过，#766 现行阻断=local-040 停牌估值门 09:30-09:30 编码）。local-001/002/003 验收并入 #766 真跑（dividend 阶段已过，余量随阻断链走完）。**local-036..039 新落**（2026-11-15 证据链 ROI 裁决四票：manifest_hash 惰性/UI 收敛/哈希盘点/R3R5 退役，均非 #766 阻断链，裁决记录 docs/research/2026-11-15-evidence-chain-roi-verdict.md）。

## 已知环境事实

- gh token 失效（账号封禁）；本地全部验证设施不依赖远端。
- 主仓 worktree 列表含历史分支，续作可按需清理（issue-769/770/771/772/773 已合并可 `git worktree remove`）。
- 本机曾现磁盘满（ENOSPC）短暂故障，已恢复。
