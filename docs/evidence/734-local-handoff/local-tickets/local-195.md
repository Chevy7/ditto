# local-195 · Stage N3：V15 深度决策状态机、`/markets/calendar` 事件日历与 SQLite 研究态持久化

- 本地 ID：`local-195`
- 状态：已完成（经 [PR #64](https://github.com/Chevy7/ditto/pull/64) 合入 `main` `75bdaeec8`）
- 标签：`done`
- 负责人：antigravity
- 父票：无（下一阶段总纲 Stage N3，见 [下一阶段总纲蓝图](../../../plans/2026-12-16-ditto-v15-and-sota-next-phase-roadmap.md)）
- 关联：[local-194](local-194.md) · [local-196](local-196.md) · [V15 最终修改计划](../../../design/2026-12-16-ditto-workstation-v15-design-plan.md) · [V15 交互工作站设计候选](../../../design/2026-12-16-ditto-workstation-v15/README.md) · [ADR 0021](../../../adr/0021-lean-two-tier-data-lake-and-quant-platform-simplification.md)
- Blocked by：[local-194](local-194.md)（已解除）
- 创建：2026-12-16 · 更新：2026-12-17
- GitHub 同步：PR #64 已合入；URL：https://github.com/Chevy7/ditto/pull/64

## Problem Statement

完成 Stage N2（V15 壳层视觉底座 + `local-178` 盘中微结构与告警）后，工作站已具备高辨识度终端视觉与实时行情洞察，但距离 V15 设计所追求的**“中途离开、回来只看当前屏幕仍能零误判下一步会改变什么”**的终极决策体验，仍缺少三类核心业务状态机、一处关键独立视图与可靠的持久化底盘：

1. **现实分批成交与批量现金试算无状态机承接（V15 §02）**：实盘大单或盘中分批建/减仓极为普遍（如 700 股退出计划先成交 300 股、再成交 200 股、余 200 股观望），但当前次日信号页仅支持一次记完，无法把已登记数量、已成交待登记数量与未确认余量严格分开，无法区分“撤回尚未入账的确认”与“撤销最后一笔已入账登记”，也无法在固定已确认回笼的前提下逐笔试算移除未确认余量对批量现金与行业敞口的影响；手工账本也缺少买入/卖出/转入/转出四方向独立草稿。
2. **同标的跨日任务混淆、缺独立事件日历且个人研究态易失（V15 §03）**：同一只股票在盘中可能同时存在“依据昨日收盘的今日既有计划”与“待今日收盘确认的明日新增候选”，目前选股器与看图页无法清晰分流，也无法在不挪动图表周期/缩放/十字线的前提下原地切换对象；市场域缺少跨全市场与持仓联动的一等**事件日历**；自选池（入场/止损/目标位、依据与失效条件）与因子研究草稿仍散落在浏览器 `localStorage`，一旦清缓存或换浏览器即永久丢失，脱离 Tier-1 SQLite 热备保护。
3. **因子研究、回测对比与复盘盲测缺少端到端可重开溯源（V15 §04–§05）**：因子实验室无法把环境高亮、观察月份、验证范围（如全部急跌月 `3/3` vs 仅验证失效月 `2/3` 并保留正例对照）与收益集中度 Top-2 剔除消融解耦并持久化为可跨日按月重开的研究草稿；缺少证伪假设档案库；回测对比缺少自动首分歧日识别（严格区分当日收益差与后续 5 日影响）与可重读的比较证据留痕；复盘缺少全画布反偷看、记录已揭露高水位的**独立盲测训练营**，以及单焦点键盘归因切换与无损回程。

## Solution

以“零模拟状态、100% 后端领域模型 + SQLite 持久化 + Tier-1 热备”为准则，分三个垂直切片将 V15 全部深度交互与业务状态机彻底打通：

1. **落地一计划多笔分批成交状态机、批量固定/余量现金试算与四方向账本草稿（切片 3A）**：在 `trading.sqlite` 建计划与分笔关联持久化模型，严守数量守恒，区分草稿态“撤回确认”与基于不可变事件溯源 `reversal` 冲正的“撤销末笔登记”；升级组合试算服务实现固定已确认量下的同一起点单笔/整笔对比、N 次逐笔留一现金比较与三态否决前预览；全站 7 个视图统一同步分笔进度简写，手工账本支持四方向独立草稿与跨页预填防覆盖。
2. **落地同标的双时态对象、独立事件日历（第 17 条权威生产路由）与自选/观察入库热备（切片 3B）**：统一选股器与信号的观察日/依据收盘日/最早可执行日三元组；在市场域正式新增 **`/markets/calendar`**（聚合数据湖个股事件 + 仓库轻量年度宏观日程 + 个人自定义事件，实时联动持仓与退出进度）；将自选池与独立观察全面迁入 SQLite 并提供 `localStorage` 一次性无损迁移；升级选股器固定坐标 `K₁/K₂` 穿越图与看图页无位移双对象切换 + 专注模式 `F`。
3. **落地研究溯源、回测首分歧日、历史手记与反偷看独立盲测（切片 3C）**：在 SQLite 持久化因子研究草稿、证伪假设库、回测比较证据、快照绑定私人研究手记与盲测训练会话；补齐收益集中度消融、Q4/Q5 倒挂检测、回测首分歧日分离归因与 4 项成本单；前端落地因子实验室 3 问题就地交互、策略库按课题/月份重开与 `⌘K` 按月搜索、回测历日真缺数断线与双图联动、复盘单焦点键盘瀑布、以及严格遮蔽未来且追踪偷看水位的全画布独立盲测。

## User Stories

### A. 一计划多笔分批成交、批量试算与四方向账本草稿（V15 §02）
1. 作为实盘交易者，我希望针对一笔 700 股的退出计划先输入并确认本笔 300 股成交（核对成交价与成交时刻），系统严格遵守“计划总量 = 累计已登记 + 已成交待登记 + 尚未确认余量”，在登记前既锁定已发生的 300 股又不把它们伪装成已入账。
2. 作为实盘交易者，我希望在勾选“已成交”确认本笔后，整笔否决与改量按钮立即退出以免误操作，按 1 次 `Tab` 直达成交时刻框、再按 1 次 `Tab` 直达“登记本笔卖出 300 股”主按钮，以便高频键盘操作形成稳定肌肉记忆。
3. 作为实盘交易者，我希望把“撤回本笔确认”（仅针对尚未登记的草稿，不碰账本）与“撤销第 N 笔登记”（仅针对最后一条已登记记录，自动在账本写入不可变 `reversal` 冲正事件并把该笔退回可核对草稿）彻底区分命名与操作，且在已有下一笔待登记确认时锁定撤销旧笔，以便既保账本审计链完整又绝不误删历史分笔。
4. 作为实盘交易者，我希望在登记 400 股后再拟填第二笔 200 股时，标题清晰显示“当前剩余 300 股”、输入区显示“登记后还剩 100 股”，撤销第二笔后精确回到累计 400 股且保留第一笔 10:15 的原记录。
5. 作为实盘交易者，我希望在今日页、选股退出筛选、事件日历、看图页头、信号队列、组合风险与三账户账本 7 个视图中看到同一份实时同步的进度简写（如 `已登记 400 / 700 股 · 余 300 股` 或优先提示 `待登记 200 股`），绝不退回笼统的“待退出”。
6. 作为实盘交易者，我希望从本笔 300 股切入组合风险页时，同列并排看到基于同一登记前现金起点的“本笔 300 股”与“整笔 700 股（含本笔）”两个互斥情景，明示不可相加；已登记后起点清晰署名“含已登记”防止重复计算回笼现金。
7. 作为实盘交易者，我希望在信号页批量试算并点击“逐笔比较”时，所有已确认成交部分始终固定计入，仅允许假设暂不执行“尚未确认的余量”（例如 700 股未确认移除显缺口 ¥2,310，已确认 300 股后仅移除余下 400 股显可用 ¥29,760，全部 700 股确认后收起移除动作），所有比较行共用同一个零点现金标尺。
8. 作为实盘交易者，我希望在审阅买入信号时同屏并排看到单票 `1R` 风险占比（临界 1.00% 附近保留 4 位小数避免 1.0012% 被圆整为 1.00%）与申万一级行业集中度结论，修改成交价跨越预算线时输入框坐标稳定不跳动。
9. 作为实盘交易者，我希望在否决任意信号前预览否决对现金、行业占比与冲突数的影响，严格区分“单笔视角”“已入选批量”与“未入选批量（批量现金变化为 ¥0）”，且撤销否决能恢复原批量勾选（若期间未改批量）。
10. 作为手工账本用户，我希望在三账户账本页的 `买入`、`卖出`、`转入`、`转出` 四个方向各自保留独立草稿，切换方向不丢输入；当从看图页点“建计划草稿”带入新标的且原草稿已有内容时，明确询问“替换为新标的”或“保留原稿”，绝不静默覆盖我的草稿。

### B. 同标的双时态对象、混合自选与 `/markets/calendar` 事件日历（V15 §03）
11. 作为盘中选股者，我希望在选股器中看到固定横坐标的买入线（`#10`）与退出线（`#30`），仅对新进或退出穿越阈值的标的绘制带清晰方向微箭头与起止标记的连线（并附简洁表头图例“○ 昨日 → ● 今日 · 右移升名”消除原型初次理解成本），普通在榜行保持视觉安静；选股与信号严格区分“观察中 · 待今日收盘确认 · 最早明日开盘”与“今日计划 · 依据昨日收盘”。
12. 作为盘中看图交易者，我希望从选股器按 `Enter` 看图时默认落在“明日候选（主按钮保存观察）”，仅当同标的确实已有今日计划时才展示“查看今日已有计划”切换入口；显式切换对象时只更新计划依据、参考图层与右栏行动，**图表周期、时间窗口与十字线位置纹丝不动**。
13. 作为盘中看图交易者，我希望按 `F` 进入专注看图模式收起右栏扩展可视 K 线根数，且停牌状态在专注模式与所有周期下始终清晰可见；按 `Esc` 先退出专注模式、再退回上一视图并精准还原原选股行或信号行。
14. 作为个人投资者，我希望访问全新的一等路由 **`/markets/calendar`（事件日历）**，在左侧按剩余天数浏览即将到来的宏观事件（FOMC/LPR/CPI/PMI）、持仓分红（含按当前股数估算的预计派息额）、限售股解禁（占比与金额）与业绩预告窗，右侧以月历格联动显示持仓受影响详情与分批退出进度；当该持仓全部退出完成后，事件保留但自动解除持仓警示。
15. 作为个人投资者，我希望能在事件日历手动添加并编辑个人备忘事件（如调研纪要、调仓复查日），与数据湖个股事件及年度宏观日程同历展示并持久化。
16. 作为混合自选用户，我希望在混合自选页一键切换“各看最新日”与“最近共同交易日”（保留跨境 QDII `T+1` 净值滞后标注不伪造日期），为每只自选标的维护入场价/止损价/目标价价位标尺、关注依据与失效条件，并直接看到同股关联的今日计划进度。
17. 作为本地单机用户，我希望自选列表、独立观察记录以及所有研究草稿、比较证据、历史手记与盲测记录全部持久化在本地 SQLite 并随 Tier-1 自动热备保存（升级后自动无损迁移原有浏览器自选），彻底告别清理浏览器缓存导致的数据丢失。

### C. 严谨研究溯源、回测首分歧日与反偷看独立盲测（V15 §04–§05）
18. 作为量化研究员，我希望在因子实验室把“环境高亮（图表色带）”“观察月份（游标与摘要）”和“验证纳入范围（样本表）”彻底解耦：切换观察月不改验证样本，切换验证范围不抹掉当前观察月，且切换长短公式时右上主行动按钮与图表基线坐标保持稳定。
19. 作为量化研究员，我希望在因子实验室直接围绕 3 条核心研究问题就地检验：① 急跌失效月专项定位；② Q4/Q5 倒挂局部放大图与差额括号；③ **收益集中度检验**（就地一键“剔除表现最好的两个月”叠加压力 Q5 曲线与收益缩水百分点，或“恢复全样本”），并维护一份已证伪假设档案库避免半年后重复研究。
20. 作为量化研究员，我希望在因子实验室直接用键盘聚焦月度 IC 图，以单一停靠点通过 `←`/`→`/`Home`/`End` 逐月切换观察，按 `Tab` 离开图表不再拦截方向键；从今日页的研究问题卡片可一步直达目标反例月并自动聚焦该月；中途用 `⌘K` 搜索后按 `Esc` 取消，焦点精准回到原月且再按一次方向键可继续浏览。
21. 作为量化研究员，我希望将因子问题转为研究草稿进入策略工作室时，能在“全部急跌月 `3 / 3`”与“仅验证失效月 `2 / 3`”之间切换验证范围：切为 `2 / 3` 时正例月（如 `2026-09 +0.10`）仍留在原行并标明“本次未纳入 · 原读数为正”，同时收窄结论范围并生成独立可区分的研究草稿身份；缺失过滤后 IC 的单元格诚实显示“待对照”而绝不填零。
22. 作为量化研究员，我希望策略库按原因子课题聚合展示多份研究草稿，同题存在歧义时显式标注纳入范围、剔除条件与全部已存观察月书签；并支持在全局 `⌘K` 中直接输入月份（如 `2026-09` 或 `26-03`）命中对应研究草稿并精准定位到该观察月。
23. 作为量化研究员，我希望回测对比页的双图（全期概览 + 固定局部缩放窗）采用真实历日坐标且在基准缺失日期真正断线加斜纹标注；默认首句展示重合结论或自动定位**首个分歧日**，严格将“分歧当日收益差”与“分歧后 5 日持仓影响”分开展示防止误求和，同屏提供 4 项成本对照单；点击保存比较证据后给出就地可读回执，重开时精准还原当时的游标日、缩放窗与子标签。
24. 作为复盘者，我希望在深度复盘页通过单一键盘停靠点用 `←`/`→` 切换 8 步归因瀑布并实时同步右栏证据，按 `Tab` 进入个案证据链接直达成交日 K 线回看，按 `Esc` 精准返回原归因与原行；纪律标签页与日内 TCA 页双向联动并记住最近读过的行。
25. 作为追求执行纪律的交易员，我希望在复盘页进入**全画布独立盲测训练营**（彻底隐藏顶栏警告铃、时钟与未来日历/收益摘要），用 `[`/`]` 在 5 分钟 K 线上逐根揭示行情、为每个时点记录独立草稿并锁定“继续持有 / 减仓一半 / 全部退出”决策；系统严格追踪我已看过的最高 K 线水位（`replay_seen`），一旦回退看旧柱再作答自动标注“回看”，重试练习标注“再次练习”，绝不把事后诸葛亮算成首次盲测成绩，且回退时单选钮位置稳固不跳动。
26. 作为历史回看用户，我希望在 `QueryClock` 处于历史快照模式时，回测页清晰分层展示“快照日 / 末样本日 / 游标读数日”，市场页将非同窗阶段条移出横轴标为“独立示例”并把单点铜金比移至原始读数区；在历史态下对选股、看图与回测记入的私人研究手记明确关联当前快照日与私人范围，而自带独立区间的复盘/因子/日历等页显式提示“独立时段 · 账本与计划只读”。

## Implementation Decisions

### 1. 一计划多笔分批成交与批量试算状态机（`ditto_portfolio` · `ditto_risk` · `ditto_application` · `trading.sqlite`）
- **核心持久化 Schema（通过 `PRAGMA user_version` 迁移至 `trading.sqlite`，随 Tier-1 热备）**：
  - `signal_execution_plans`：`plan_id`、`account_id`、`signal_date`、`basis_close_date`、`earliest_executable_date`、`instrument_id`、`side`、`planned_shares`、`plan_price`、`stop_price`、`target_price`、`risk_1r`、`plan_version`、`status`（`pending | partially_booked | fully_booked | vetoed | blocked`）、`confirmed_pending_json`（nullable，仅保存尚未入账的当前确认腿 `{shares, price, executed_at, confirmed_at}`）。
  - `signal_plan_fill_legs`：`leg_id`、`plan_id`、`leg_seq`（从 1 递增）、`manual_entry_id`（关联不可变手工账本事件 ID）、`shares`、`price`、`executed_at`、`status`（`active | reversed`）、`reversal_entry_id`（nullable）。
  - `order_draft_batches`：持久化非账本的批量待核对草稿回执（含各单拟填量/价/时间戳与当时现金测算摘要）。
- **核心守恒与撤销状态机（源自 V15 原型状态契约）**：
  ```ts
  // 源自 V15 原型分笔执行守恒与撤销状态契约（决策摘要）
  // 1) 数量守恒不变量：
  //    planned_shares === sum(active_legs.shares) + (confirmed_pending?.shares ?? 0) + remaining_unconfirmed_shares
  // 2) 确认隔离：
  //    confirmed_pending != null 时 -> 禁止整笔否决、禁止 1R 改量、禁止撤销过往已登记腿
  // 3) 两类撤销语义严格分离：
  //    - withdraw_confirmation(): 仅清空 confirmed_pending（零账本写入）
  //    - undo_last_booked_leg(): 仅当 confirmed_pending == null 且存在 active leg 时允许；
  //      自动向 Manual 不可变账本追加一条关联 reversal 冲正事件，标记该 leg 为 reversed，
  //      并将该 leg 的 (shares, price, executed_at) 返回前端作为可编辑草稿，绝不物理删行。
  ```
- **批量 What-If 与逐笔留一现金计算服务**：在应用层与风险/组合纯数学平面新增确定性批量试算接口 `POST /api/v1/portfolio/signals/batch-simulate` 与 `POST /api/v1/portfolio/signals/veto-preview`。固定规则：任何处于 `confirmed_pending` 的成交腿**始终计入**现金回笼/占用与行业敞口，逐笔留一比较（`leave_one_out_cash_options`）仅允许移除各标的的 `remaining_unconfirmed_shares`；对未入选批量队列的标的预览否决时，显式返回 `batch_cash_delta = 0` 并单独返回独立假设现金变化；单票 `1R` 占比返回 4 位小数精度（如 `0.010012`）与精确超额人民币金额；自定义草稿未重算 VaR/压力测试时显式返回 `var_status="uncomputed"` 与 `stress_status="uncomputed"`。

### 2. 双时态对象、SQLite 持久化迁移与事件日历（`ditto_data` · `ditto_analysis` · `ditto_application` · `ditto_apps`）
- **新增 SQLite 业务表（通过 `PRAGMA user_version` 迁移并纳入 Tier-1 自动热备）**：
  - `watchlist_items`：替代浏览器 `localStorage`，存 `instrument_id`、排序位、`planned_entry`、`planned_stop`、`planned_target`、`thesis`、`invalidation_condition`、`created_at`、`updated_at`；提供幂等 `POST /api/v1/market/watchlist/import-legacy` 供前端首次升级无损迁入原本地自选。
  - `instrument_observations`：独立于账户与信号计划，存 `observation_id`、`instrument_id`、`observation_ts`、`basis_close_date`、`earliest_executable_date`、`source_view`、`thesis`、`invalidation_condition`。
  - `calendar_custom_events`：存用户手工添加的个人事件（`event_id`、`event_date`、`title`、`category`、`instrument_id?`、`notes`）。
- **双时态契约与选股器历史排名**：Screener 变化与运行结果增补 `prev_rank`、`stay_days`、`entry_rank_threshold`、`exit_rank_threshold` 与三时态时间戳对象；看图上下文查询接口返回同标的现存的 `candidate_object?` 与 `today_plan_object?`，使前端仅在两者并存时渲染切换器。
- **事件日历聚合 API（`/api/v1/markets/calendar`）**：三源合一聚合——① 数据湖 `ref_dividend`、`smart_share_float`、`equity_earnings_events`、`smart_repurchase`、`smart_holder_trade` 按日期窗口提取，并与当前实盘持仓及 `signal_execution_plans` 分批退出进度实时联算（持仓清零自动标 `exited` 并解除持仓警示，分红自动按当前股数算预计派息额）；② 仓库配置目录维护轻量年度确定性宏观日程表（FOMC、LPR、CPI/PPI/PMI 窗口）；③ `calendar_custom_events` 个人事件。

### 3. 研究溯源、回测首分歧日与反偷看盲测引擎（`ditto_analysis` · `ditto_application` · `ditto_apps`）
- **新增研究持久化表（纳入 Tier-1 热备）**：
  - `research_study_drafts`：`study_id`、`preset_key`、`formula`、`universe_scope`、`date_start`、`date_end`、`cost_bps`、`question_type`（`crash_breadth | holding_inversion | concentration | custom`）、`regime_highlight`、`validation_scope`（`all_crash_3of3 | failed_only_2of3 | inversion_pair | full`）、`ablated_months_json`、`observation_months_json`、`active_month`、`trial_max_weight`、`checked_at`、`origin_snapshot_json`。
  - `falsified_hypotheses`：存已证伪因子表达式、宇宙、证伪证据摘要与归档日期。
  - `saved_comparison_evidences`：关联多运行对比的 `baseline_run_id`、`variant_run_id`、`active_tab`、`cursor_date`、`zoom_start`、`zoom_end`、`snapshot_readings_json`、`user_judgment`。
  - `private_research_notes`：绑定 `snapshot_as_of_date`、`subject_type`、`subject_id`、`content`、`updated_at`（历史模式唯一允许写入的私人记录）。
  - `blind_replay_sessions`：`session_id`、`account_id`、`trade_ref`、`instrument_id`、`entry_bar_index`、`replay_seen_watermark`（单调递增高水位）、`step_drafts_json`、`locked_decision_json`、`judgment_caliber`（`first_observation | rewind_review | retry_practice`）、`revealed_outcome_json`。
- **关键算法与防偷看契约（源自 V15 原型状态契约）**：
  - **因子实验室多轴计算**：新增月度收益 Top-K 剔除消融计算器（返回全样本与剔除后 Q5 曲线及百分点差值）与 Q4/Q5 倒挂区间检测器；策略工作室在切换 `3/3` 与 `2/3` 验证范围时保持正例月原行位、返回显式 `included: false` 与 `exclusion_reason`，对尚未运行过滤对照的月份返回 `post_filter_ic: null`（前端显示 `待对照`）。
  - **回测首分歧日归因**：多运行对比服务自动扫描两版净值首次产生显著偏离的交易日，返回 `first_divergence_date`、`same_day_return_diff_pp`、以及严格剔除分歧当日后的 `post_5d_impact_contributors`（防止用户把当日差与后 5 日贡献直接求和），同时返回 4 项费用逐项对照单（佣金、印花税、过户费、滑点）。
  - **盲测反偷看水位机**：盲测查询接口严格只向客户端返回 `bar_index <= current_step` 的 K 线与事件（锁盘前绝不下发未来柱数据与未来结果摘要）；后端持久化递增 `replay_seen_watermark`：若锁定决策时 `current_step < replay_seen_watermark` 自动标 `rewind_review`，若开启同一片段重练则预设水位至末端标 `retry_practice`。

### 4. 前端 17 条权威生产路由、像素级 V15 图形原语与原型缺陷修正（`apps/web`）
- **权威路由扩至 17 条**：在市场域新增 **`/markets/calendar`**，同步更新路由覆盖检查门禁与系统 E2E 路由清单；保持 `tokens` 设计规范为开发态/设置折叠内检页。
- **V15 像素级核心共享视觉原语（全部沉淀在共享组件层、100% 消费三层 OKLCH 令牌、`features/` 保持零 `style={{`）**：
  - `ShareConservationScale`（100 股分段刻度条，严格区隔深色已登记 / 钢蓝已确认 / 空心拟填 / 浅灰余量）；
  - `SharedZeroCashAxis`（多行逐笔比较共用精确零点与等比像素刻度尺）；
  - `RankCrossingPlot`（固定 `K₁/K₂` 坐标穿越图，**修正 V15 原型初次理解成本缺陷**：为跨线起止段增加明确方向微箭头、表头微图例 `○ 昨日 → ● 今日 · 右移升名` 与完整无障碍 `aria-label`，常态在榜行保持安静，所有筛选态横坐标与行高严格锁定不漂移）；
  - `PriceRuler`（止损/入场/现价/目标比例标尺）、`TriStateDecisionGlyph`（`○` 计划 / `◇` 试算 / `●` 已成事实）、`HoldingDecayZeroBars`（共用零基线按精确高度比例绘制衰减柱，标签置于柱区外不压柱高）；
  - **像素与坐标稳定性约束**：中芯改价跨 1.00% 预算线时价格输入框坐标 0 像素漂移；因子实验室切换短公式与长公式时右上主按钮与 IC 图基线坐标 0 像素漂移；盲测回退 `[` 时单选钮坐标 0 像素漂移；所有关键行首状态以语义左轨令牌 + 底色 + 文字双编码实现，零 Impeccable 静态扫描告警。
- **全站键盘、状态架构与三层历史时钟守卫**：严格延续 N2 确立的四层状态归属（TanStack Query v5 + TanStack Router `validateSearch` + Zustand 壳层/草稿态 + `radix-ui` 无头无障碍原语）与 Q10 三层历史时钟规则；全局 `⌘K` 增加按月份正则检索研究草稿（如 `2026-09` 命中对应草稿并直达该观察月）；因子月度 IC 图与复盘 8 步瀑布均实现单停靠点 ARIA `slider` / `roving tabindex` 键盘导航；独立盲测模式全画布渲染并彻底隐藏全局警告铃与时钟切换器；重型盲测/日历/对比视图按需懒分包守住 `≤ 300 KiB` 初始 JS gzip 与 `≤ 500 KiB` 单 chunk 预算。

## Testing Decisions

### 测试哲学
严格测试外部可观测行为、跨表状态守恒、不可变账本审计链、SQLite 迁移与热备恢复、未来信息零泄露与完整用户端到端键盘/交互流程，绝不断言私有内部状态结构。

### 2 条已确认高层测试接缝与代码库先例
1. **接缝 A · 隔离单进程 FastAPI ASGI + 真实 SQLite 迁移/热备/账本集成接缝**
   - **覆盖模块**：`ditto_portfolio`、`ditto_risk`、`ditto_analysis`、`ditto_application`、`ditto_apps` API、`trading.sqlite` / `ditto.sqlite` 迁移与工作站热备恢复服务。
   - **代码库先例**：复用既有手工账本重建与 Hypothesis 属性测试套件、组合场景预览测试、工作站备份/恢复测试及 `@pytest.mark.pit` 反例套件。
   - **必验外部断言**：
     - Hypothesis 状态机属性测试：对任意合法的分批确认、撤回确认、登记、撤销末笔冲正序列，断言 `planned = booked + confirmed_pending + remaining` 恒成立、Manual 账本现金非负且哈希链完好、存在待登记新笔时拒绝撤销旧笔、撤销末笔后账本新增关联 `reversal` 事件且绝无行删除；
     - 批量试算断言已确认 300 股固定计入时移除余下 400 股得出正确可用现金，与未确认移除 700 股得出缺口结果精确区分；自定义草稿未重算时返回 `uncomputed` 而非旧 VaR；
     - SQLite `PRAGMA user_version` 升级测试 + `localStorage` 自选无损迁移测试 + 完整 Tier-1 热备与沙箱恢复测试，断言全部 8 张新建表（计划/分笔/草稿批/自选/观察/日历/研究草稿/盲测等）恢复后字节/语义一致；
     - 盲测反例测试断言锁盘前 API 响应体绝不含任何 `bar_index > current_step` 的未来行情或收益摘要，回退再锁定自动标 `rewind_review`；
     - 事件日历聚合断言持仓清零后事件保留但持仓警示转为 `exited`，分红派息额随最新持仓股数重算；
     - `task check-contract`、`task pit`、`task arch-check` 全绿。
2. **接缝 B · 生产构建 Web + 隔离真实后端全栈 Playwright E2E（V15 T01–T12 & F01–F16 全量化）**
   - **覆盖模块**：`apps/web` 全站 **17 条权威生产路由** 与 `tests/system/`。
   - **代码库先例**：复用既有系统 E2E 套件、重启恢复测试（`restart.spec.ts`）、`axe-helper` 与 `audit-route-coverage`；将 [V15 交接验收表](../../../design/2026-12-16-ditto-workstation-v15-design-plan.md) 的 T01–T12 与 F01–F16 完整转写为真实后端端到端断言。
   - **必验外部断言**：
     - **T01–T03**：700 股退出计划拟填 300 → 确认 → 切组合风险看同一起点本笔/整笔 → 切逐笔比较仅移除余 400 → 登记 400 后填 200 再登记并撤销第 2 笔回到 400 → 改中芯临界价 95.64 显示 1.0012% 且输入框不跳位；
     - **T04–T05**：同标的分别从选股器与信号队列进图验证默认动作、显式切换双对象图表周期/位置不变、停牌/盘后/历史只读/专注模式 `F` 全通过；
     - **T06–T07**：因子实验室定位 2026-09 → 转草稿切换 `3/3` 与 `2/3` 验证正例原位保留标“本次未纳入”与“待对照” → 切换 Top-2 剔除消融 → 从策略库与 `⌘K` 按月份重开完整还原观察月与验证范围；
     - **T08–T10**：月度 IC → `⌘K` → `Esc` → 方向键继续；纯键盘切复盘 8 步瀑布进入个案并返回原行；独立盲测逐根 `[`/`]` 推演、回退按钮坐标不动且标记“回看”、锁盘揭晓；历史快照分层读数、私人手记与回测保存回执重读；
     - **像素与几何精度回归（V15 T11–T12 强化）**：通过 Playwright 边界框几何断言验证：① 改价跨预算线输入框 `x/y` 坐标不变；② 长短公式切换主按钮与 IC 图基线不变；③ 选股器筛选前后 `K₁/K₂` 虚线像素坐标与行高不变且方向箭头/图例清晰可读；④ 盲测回退单选钮位置不变；⑤ 银雾/纯炭双主题与模拟去色（`grayscale(1)`）下三态符号、选行对比度与正负号零语义损失；
     - **持久与重启**：新建自选、观察、个人日历事件、研究草稿与盲测记录后重启隔离后端与刷新浏览器，断言 100% 从 SQLite 完整读回；
     - 全站 17 路由双主题双尺寸 `@axe-core/playwright` 0 serious/critical 违规、`impeccable audit/polish` 0 违规、路由覆盖门 17/17 绿、初始包体 `≤ 300 KiB` gzip。

## Out of Scope
- 本票**不**实现 Barra-Lite 6 风格风险剥离/归因、120d 相关性矩阵或自定义情景实时协方差 VaR 重算（归入 `local-196`，本票在自定义情景未重算时诚实标 `未重算`）；
- 本票**不**实现多策略组合层（`StrategyPortfolio`）、高水位/ATR 止损或避险 ETF 切换（归入 `local-196`）；
- 本票**不**实现同花顺交割单自动解析（归入 `local-196` 末尾后置项）。

## Further Notes

### 推荐分批 PR 拓扑（3 个清晰垂直切片）
| 批次 | 推荐分支 | 核心交付范围 | 需单写租约？ | 合并顺序 |
|---|---|---|---|---|
| **Batch N3A** | `codex/local-195-n3a-multifill-batch-sim-and-drafts` | `signal_execution_plans` / `fill_legs` / `order_draft_batches` 迁移与不可变 `reversal` 撤销、批量固定/余量与留一现金计算、Signals 三布局 + Accounts 四独立草稿 + 全站 7 处分笔进度同步 + T01–T03 E2E | **是**（SQLite 迁移 + OpenAPI + Web 生成物） | `local-194` 合入后首开 |
| **Batch N3B** | `codex/local-195-n3b-dual-temporal-watchlist-calendar` | `watchlist_items` / `observations` / `calendar_custom_events` 入库与迁移、Screener 历史排名穿越与双时态三元组、`/api/v1/markets/calendar`、第 17 条权威路由 `/markets/calendar` + 看图无位移切换与专注模式 `F` + T04–T05 E2E | **是**（SQLite 迁移 + OpenAPI + 路由门禁） | N3A 合入后 |
| **Batch N3C** | `codex/local-195-n3c-study-drafts-divergence-blind-replay` | `research_study_drafts` / `falsified_hypotheses` / `saved_comparison_evidences` / `private_research_notes` / `blind_replay_sessions` 入库、Top-2 消融/倒挂/首分歧日归因、因子 3 问题与 `3/3` vs `2/3`、回测历日断线与证据、单焦点瀑布与全画布反偷看盲测 + T06–T12 & F01–F16 全量 E2E | **是**（SQLite 迁移 + OpenAPI + Web 生成物） | N3B 合入后收官 |

全票合入后，V15 17 视图与核心决策状态机全部真数据闭环，随即解锁 [local-196](local-196.md)。

## 2026-12-17 验收与关票记录

- **交付 PR 与合入提交**：[PR #64](https://github.com/Chevy7/ditto/pull/64)（分支 `codex/v15-sota-next-phase-roadmap`，终版 `ef86c2445`，2026-12-17T00:56:07Z squash 合入 `main` 为 `75bdaeec8`）。
- **核心落地核验（N3A–N3C）**：
  - `trading.sqlite` `PRAGMA user_version` 迁移至 v2+v3（11 张新建持久表，全部纳入 Tier-1 热备与沙箱恢复）：覆盖一计划多笔分批成交与 `reversal` 不可变撤销（`signal_execution_plans` / `signal_plan_fill_legs` / `order_draft_batches`）、SQLite 自选与 `localStorage` 无损迁移/观察/个人日历事件（`watchlist_items` / `instrument_observations` / `calendar_custom_events`）、以及研究溯源与盲测会话（`research_study_drafts` / `falsified_hypotheses` / `saved_comparison_evidences` / `private_research_notes` / `blind_replay_sessions`）；
  - 落地固定已确认量的批量 What-If / 逐笔留一现金比较、4 位小数 `1R` 占比、三态否决预览与四方向账本草稿；落地第 17 条权威生产路由 **`/markets/calendar`**（三源合一事件日历与持仓退出联算）、双时态看图无位移切换与专注模式 `F`、因子 3 问题 / Top-2 消融 / `3/3` vs `2/3` / `⌘K` 按月重开、回测首分歧日归因与 4 项成本单、单焦点键盘瀑布及全画布反偷看水位盲测训练营；
  - 沉淀 V15 核心共享视觉原语（`ShareConservationScale`、`SharedZeroCashAxis`、`RankCrossingPlot`、`PriceRuler`、`TriStateDecisionGlyph`、`HoldingDecayZeroBars`）。
- **三轴审查与远端门禁**：三轴独立审查（[审查汇总评论](https://github.com/Chevy7/ditto/pull/64#issuecomment-7790158075)）阻断与警告项全部收口；远端 CI（`49944851514`）与 Deep CI（`49944851531`）**29/29 全绿**——含 17/17 路由覆盖门、34/34 全路由 Mist+Carbon 双主题 Axe 0 违规、Granian 重启 SQLite 持久化读回与全量 47/47 Playwright 系统 E2E 通过。本票正式关闭。
