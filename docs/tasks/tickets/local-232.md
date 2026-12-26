# local-232 · Pre-`v0.1.0` 跟跑前终审闭环与深水区包袱清零：闭合 `C1–C3` 七项跨接缝正确性缺陷、清剿 Barrel/MSW 最后 `~3.2K` 隐蔽遗产与同步 `workstation v9` 权威规范

- 本地 ID：`local-232`
- 状态：`in-progress`（`F1` 已由 PR #166 合并至 `main@8641f4811`；当前 `F2` 实施中，分支 `codex/local-232-f2-factor-study-and-etf-nav`）
- 标签：`ready-for-agent`
- 负责人：antigravity-local-232-f2
- 父票：无（基于 2026-12-26 `main@56e14836c` / 实盘 `releases/78caa5f52` 完成 `local-228..231` 与 [`local-227`](local-227.md) `C1–C5` 全量改造后的三轴终审与第三轮 Barrel/MSW 深水区穿透审计立项；并吸收合并 [`local-231`](local-231.md) 剩余的 `S2` 轻量封口项，避免重复拆发碎片 PR）
- 权威规范：[领域词汇表](../../../CONTEXT.md) · [分层、模块化、命名与抽象层级规范](../../architecture/boundaries-and-abstraction-standards.md) · [全栈命名、Schema、API 与深模块规范](../../architecture/naming-schema-and-api-standards.md) · [架构快速参考](../../architecture/agent-context-pack.md) · [ADR 0020](../../adr/0020-point-in-time-by-business-time-only.md) · [ADR 0021](../../adr/0021-lean-two-tier-data-lake-and-quant-platform-simplification.md) · [ADR 0024](../../adr/0024-five-domain-storage-layout-three-sqlite-and-metadata-retirement.md)
- 关联：[`local-227`](local-227.md)（`C1–C5` 工程已合入并切版 `:8100`，本票在正式启动 `5 + 20` 交易日自然跟跑前扫清首日建账、次日盘前核单与因子三轴验证的最后 7 项边界缺陷） · [`local-231`](local-231.md)（`S1` 已由 PR #157 合入，剩余 `S2` 4 文件清理并入本票 `F3` 一并核销）
- Blocked by：无（`G1` 与 3 处公开测试接缝均已于 2026-12-26 拍板锁定，全票零未决灰区；待维护者下达开工指令后即可基于 `main` 拉取独立 `codex/local-232-f1-*` 工作树按序执行）。
- 创建于 2026-12-26，更新于 2026-12-26。
- GitHub 同步：无

---

## Problem Statement

在 `local-228..231` 与 `local-227`（`C1 → C5`）累计合入 27 个 PR（全仓净减 `65,004` 行代码）并完成常开 Mac mini `:8100` `workstation v9` 实盘切版后，系统整体架构健康度已达 `96.10 / 100 (A+)`，历史包袱清剿度已达 `~99.3%`。但在正式开启 `5 + 20` 个自然交易日的实盘手工对账跟跑前，独立三轴终审与第三轮深水区穿透扫描暴露出以下三组直接影响实盘日用准确性与代码库终局纯净度的残余问题：

1. **次日信号核单与 Day-0 建账核心工作流存在 5 项跨接缝时点/税基同步缺陷（跟跑首日即会触发）**：
   - **早盘前（`PRE_OPEN`）T+1 正常可卖持仓被误拒**：前一日买入、按 A 股 T+1 规则已在今日盘前完成交收的持仓，在次日早盘前执行批量资金试算或否决预览时，因后端将账本重放的交收判定日误退回前一日而被算成“可卖 `0` 股”，直接触发 `409` 持仓不足错误；
   - **真实盘后信号包分笔登记后批量试算现金失步**：真实盘后信号包的信号生成日为 `D`、实际成交登记日为 `D + 1`。用户在 `D + 1` 分笔登记成交后，前端仍以信号日 `D` 请求批量试算；后端按 `<= D` 过滤账本事件丢弃了 `D + 1` 已入账的成交资金，却读取了未按时点裁剪的计划已登记股数，导致卖单回笼款在试算中凭空消失、买单已花资金被漏扣而掩盖真实缺口；
   - **Day-0 存量建账向导缺失累计应税红利输入且静默吞没未核实红利税提醒**：用户在三步建账向导粘贴带真实取得日的存量持仓时，前端默认将分红税基状态写死为“未知”且未提供“每股累计应税红利”输入列，导致建账后除权并在持股一年内卖出时，待办公司行为列表静默丢弃红利税核对卡片；而若用户手动切换为“已核实”，前后端又允许在缺失真实取得日或累计应税红利时直接入账并静默按 `0` 元历史税基少算税额；
   - **组合风险页与手工记账面板的局部状态粘连**：组合风险页路由参数校验函数读取尚未更新的浏览器地址栏覆盖新传入的情景切换参数，导致页内切换“单笔/整批”情景无法同步至 URL；三账户手工记账面板在全局业务时钟从“历史只读快照”切回“实时时钟”时未切换草稿作用域，导致成交/交收日期仍卡在历史日期。

2. **因子实验室三轴验证面板存在枚举词表错位与首月分组收益不一致**：
   - 前端因子研究问题面板的“轴一”环境高亮按钮误从日频宏观四象限结果提取标签，与月度观察序列使用的独立市场环境四态标签完全不匹配，导致点击轴一无法高亮对应月份、保存草稿后环境标签失效归入未判定；同时“环境未判定”文案匹配不一致导致“待判 X 月”徽标永不出现，且“全部目标环境月”比例误显示为 `E/N` 而非规格要求的 `K/E`；
   - 后端因子评估接口与收益集中度消融接口各自手写了月度分组收益计算逻辑：评估接口无条件跳过了首个自然月的分组收益，且写死了第 4、5 分组键名，在单月评估或非 5 分组设置下与消融接口产生结果分叉；标的详情风险剖面的零滞后 ETF 当日净值兜底分支亦未同步按净值日期精确匹配的修复。

3. **子包 `__init__.py` 重导出层与前端测试 Mock 层仍藏有最后 `~3,180` 行前代架构遗产及 3 处 `v8` 文档滞后**：
   - 策略包内的旧版命令式内置阶段算子库（13 个文件）及应用层、执行层、特征层的 3 个旧适配/薄转发模块虽在全仓生产业务中已 **0 调用**，但因被所在子包的 `__init__.py` 重导出而留存；前端全局 MSW Mock 注册表中仍挂载着早期已彻底砍掉的 AI Copilot、Agent 巡检、券商订单与旧首页脉冲拦截器；
   - `local-231` `S2` 遗留的一次性旧回测清理命令尚未移除，且 3 份权威架构文档仍停留在 `workstation v8`（`8 / 3 / 2`）描述，尚未同步至实盘已切版的 `v9`（`9 / 3 / 2`）。

---

## Solution

在**零新增第三方依赖、严守 `tooling/` 功能冻结、保留跟跑窗口 `workstation v8 → v9` 热备恢复能力**的前提下，按业务域与风险优先级划分为 **`F1 → F2 → F3` 三个正交串行原子 PR 批次**，在开启 `5 + 20` 交易日自然跟跑前一次性彻底封口：

1. **批次 `F1`（次日信号核单、跨页路由同步与 Day-0 建账核心正确性闭环）**：
   - 校准批量试算与否决预览在 `PRE_OPEN(D)` 下的账本交收重放时点（排除 `>= D` 交易事件，但按 `D` 日判定隔夜已交收的 T+1 可卖股数）；
   - 打通次日信号工作台活跃业务时钟透传与后端“账本现金/持仓快照 ↔ 计划分笔进度”同一截止线守恒；
   - 补齐 Day-0 建账向导第 2 步每股累计应税红利（及档位观察日）录入与粘贴解析，收紧“已核实”税基的前后端必填校验，并为卖出含未核实税基批次的交易生成显式的待人工核实红利税提示项；
   - 修复组合风险页路由 `validateSearch` 自覆盖缺陷与手工记账面板跨 `QueryClock` 切换时的草稿/日期作用域同步。

2. **批次 `F2`（因子研究三轴验证口径、动态顶部分位数首月收益单源化与 ETF 净值配对对齐）**：
   - 将因子实验室三轴面板的轴一按钮统一绑定至 `regime_rule_v1` 标准月度环境词表，修复“环境未判定”计数与 `all_target_regime` 的 `K/E` 比例展示，并将系统级研究范围诚实性审计扩展覆盖至因子实验室页面与混合环境样本；
   - 将因子评估与集中度消融的月度分组收益计算收敛为单一权威纯函数（首月自初始净值基数 `1.0` 起算，顶部分组按 `n_quantiles - 1` 与 `n_quantiles` 动态解析），并按 `G1` 裁决统一倒挂范围对未完结残月的准入判定；同步对齐标的详情风险查询中零滞后 ETF 当日 `unit_nav` 的按日精确匹配。

3. **批次 `F3`（Barrel/MSW 深水区最后 `~3.2K` 遗产清零、吸收核销 `local-231` `S2`、`workstation v9` 规范同步与 `:8100` 热切版）**：
   - 移除已完成 `G2` 使命的一次性旧回测清理 CLI 命令与存储方法（闭合 `local-231` `S2`）；
   - 将少量回测烟雾/黄金快照测试中仅作管道驱动夹具的命令式算子替换为测试侧极简确定性夹具（保持黄金回测快照零漂移），整块删除生产包内零消费的旧 v1 命令式策略算子子包、3 个孤立适配/二次转发文件与空壳基准脚本目录；
   - 彻底删除前端 MSW Mock 层中面向已消亡 AI Copilot、券商交易订单、旧交易风控及旧首页脉冲的拦截器与夹具文件，正名画布工具文件；
   - 将全仓权威架构指南同步刷新至 `workstation v9`（`9 / 3 / 2`）并擦净旧 `"Markets v2"` 文档字符串，将已完结的 `local-231` 与本票核销归档后执行 Mac mini `:8100` 跟跑前热切版。

---

## User Stories

1. 作为在早盘前（`09:00–09:25`，`PRE_OPEN`）核对次日卖出计划的 A 股交易者，我希望昨日买入、今日已满 T+1 交收的持仓在批量资金试算与否决预览中被准确识别为可卖持仓，以便早盘核单不再遭遇虚假的持仓不足报错。
2. 作为在交易日当天（`D + 1`）分多笔执行并登记前一晚（`signal_date = D`）收盘信号计划的投资者，我希望每登记完一笔成交后，右侧与风险比较中的本笔/整批预计现金立即基于包含该笔成交的最新账本余额与剩余未执行股数精确守恒，且页面刷新前后结果分毫不差。
3. 作为回看历史某日收盘信号快照（`QueryClock` 处于历史只读时点 `D`）的复盘者，我希望系统在历史时点 `D` 试算该计划时不会把 `D + 1` 才发生的成交错标为“已在 `D` 日起点现金中包含”，以便历史快照与实时核账各自保持严格因果自洽。
4. 作为通过 Day-0 三步向导迁入真实券商存量持仓的投资者，我希望在粘贴或编辑持仓批次时能够录入“每股累计应税红利”（无未结分红填 `0`）或选择“仅期限档位 + 观察日”，且当我误选“已核实”却漏填真实取得日或累计应税红利时立即获得精确到行的校验提示，以便绝不把缺失税基静默当作零税基入账。
5. 作为持有“税基未核实 / 仅期限档位”期初存量批次并在后续除权派息后卖出的手工账用户，我希望在账户待办公司行为中看到明确的“红利税基待人工按交割单核实”提醒，而不是没有任何提示地被静默忽略，以便确保七项资金守恒与券商交割单严格对平。
6. 作为在组合风险页对比“仅当前单笔”与“整批待执行计划”情景的交易者，我希望点击切换情景开关后浏览器地址栏参数同步更新，以便刷新页面或从看图页返回时仍停留在刚才选定的情景。
7. 作为在三账户账本页先切到历史日期查看旧持仓、再按提示切回实时时钟准备记账的用户，我希望切回实时时钟后右侧手工记账表单自动恢复实时日期下的草稿并将默认成交/交收日期更新为当前实时业务日，以免误把新流水记到刚才查看的历史日期上。
8. 作为在因子实验室使用三轴验证面板评估因子的研究员，我希望“轴一”环境高亮按钮直接列出 `regime_rule_v1` 标准月度环境（急跌/修复/上行/震荡），有未判定月时明确显示“待判 X 月”徽标，“全部目标环境月”准确显示 `K/E` 纳入比例，且保存为研究草稿后重开结果完全一致。
9. 作为评估单月窗口或使用自定义分组数（如 3 分组或 10 分组）检验高分组倒挂的研究员，我希望因子评估接口首月即从初始净值基数 `1.0` 产出有效的顶部分组月收益，并动态提取最高两组（`N-1` 与 `N` 组）与集中度消融接口保持 100% 同源一致。
10. 作为维护极简个人量化底座的架构师，我希望彻底清退被子包 `__init__.py` 重导出遮蔽的旧 v1 命令式策略算子库、前端测试中残留的 AI Copilot / 券商订单 MSW 死 Mock 以及已完成使命的一次性旧回测清理命令，并将架构文档统一刷新至 `workstation v9`，让代码、测试与文档在进入 25 个交易日自然跟跑前达到零历史包袱状态。

---

## Implementation Decisions

### 1. 次日信号批量试算与否决预览的 `PRE_OPEN` T+1 交收及跨日分笔守恒契约（`F1`）

- **交易事件可见性与交收生效日双轴分离**：
  - 在按指定业务时钟 `(as_of_date, phase)` 构建账户试算起点快照时，必须区分**交易发生截止线**与**交收结算判定日**：
    - 当 `phase == PRE_OPEN` 时，仅纳入 `trade_date < as_of_date` 的已发生账本事件（严禁泄漏 `as_of_date` 当天尚未发生的盘中成交），但账本重放器的交收判定基准日必须传入 **`as_of_date`**（而非 `as_of_date - 1`），确保 `trade_date <= D - 1` 且 `settlement_date <= D` 的 A 股 T+1 买入持仓在 `D` 日盘前准确计为可卖股数；
    - 当 `phase == POST_CLOSE` 时，纳入 `trade_date <= as_of_date` 的账本事件，交收判定基准日同样为 `as_of_date`。
- **账本现金起点与计划已登记分笔的同一截止线绑定**：
  - 次日信号工作台在发起批量篮子试算与否决影响预览时，必须携带工作台当前生效的 `QueryClock(as_of_date, phase)`（实时核账态下即为当前实时交易时钟，自然覆盖 `D + 1` 执行日已登记的成交事件；历史回看态下为所选历史快照时钟），不再硬编码传入信号生成日 `signal_date`；
  - 服务端在组装每个关联计划项的 `booked_shares` 与未执行余量时，必须与账本快照采用**同一事件可见性截止线**：仅将已落入当前账本快照事件集内的关联成交计入“起点已含分笔（`booked_shares`）”；凡晚于所传历史 `as_of_date` 才登记的未来成交，在该历史时点回放时不得标记为已包含在起点现金中，从根源上杜绝“账本未加钱、计划已扣股”或“账本未扣钱、计划少算买单”的跨日失步。
- **实例化验收规范（`spec-by-example` · 规则 E1）**：
  - **主实例（`PRE_OPEN` T+1 可卖与 `D+1` 分笔现金守恒）**：
    1. 账户在 `2026-12-14`（周一）买入 `700` 股某主板股票（`settlement_date = 2026-12-15`），当晚生成卖出 `700` 股计划（`signal_date = 2026-12-14`，`earliest_executable_date = 2026-12-15`）。在 `QueryClock(2026-12-15, PRE_OPEN)` 下发起批量试算：返回 HTTP `200`，该持仓可卖股数为 `700` 股，预计回笼金额准确计入试算后余额；
    2. 起点现金 `208,000` 元，执行日 `2026-12-15` 按 `60` 元依次登记 `300` 股与 `200` 股两笔卖出（账本成交日均为 `2026-12-15`，账本现金升至 `238,000` 元，计划余量 `200` 股）。工作台立即触发批量试算与刷新后重新试算，均返回起点现金 `238,000` 元、整批执行后现金 `250,000` 元（零蒸发、零重算）。
  - **相邻边界**：
    1. 同一笔 `2026-12-14` 买入、`settlement_date = 2026-12-15` 的持仓，若在 `QueryClock(2026-12-14, POST_CLOSE)` 当晚针对要求当日即刻卖出的非法同日指令做可卖校验：`available_quantity` 仍为 `0`（T+1 未交收）；若针对 `earliest_executable_date = 2026-12-15` 的次日计划做盘后预演，则允许按预计次日可卖总量预演；
    2. 在 `2026-12-15` 已登记 `500` 股后，将全局 `QueryClock` 主动切回历史只读快照 `(2026-12-14, POST_CLOSE)` 查看当时的计划试算：起点现金为 `208,000` 元，整批 `700` 股试算后仍为 `250,000` 元（绝不出现 `220,000` 元的撕裂值）。
  - **不变量**：对任意账户、任意分笔成交序列与任意查询时钟，恒有 `起点账本现金 + 截止该时钟尚未入账的可执行分笔净现金流 == 整批完成目标现金`。

### 2. Day-0 存量建账红利税基完备性与未核实税基显式告警契约（`F1`）

- **期初批次税基状态三态自洽约束**：
  - **`verified`（已核实）**：必须同时具备合法的真实取得日（`acquired_date <= cutoff_date`）与显式非负的每股累计应税红利（`cum_taxable_div_per_share >= 0`，建账前持股期内未发生分红送股时显式填 `0`）；任一缺失时，前端失焦校验与后端建账预览/提交均必须拒绝并定位到对应批次行，严禁将空值默认折算为 `0`；
  - **`tier_only`（仅期限档位）**：具备明确的持股期限档位与档位观察日（缺省对齐建账截止日），不伪造精确取得日；
  - **`unknown`（税基待补）**：未提供完整税基依据时的诚实兜底态；前端粘贴含真实取得日（及可选第 5 列每股累计应税红利）的文本时，若同时给出第 5 列非负累计应税红利则自动设为 `verified`，仅给取得日未给累计红利时在表格行内清晰显示每股累计应税红利输入框（支持一键填 `0` 确认无历史未结分红），不把状态藏在黑盒默认值中。
- **未核实税基批次卖出时的显式待办提醒**：
  - 当股票持仓批次在建账后经历了除权派息（或携带历史未核实税基）并在应税期限可能命中的情形下发生卖出交割，若 FIFO 消耗的批次中存在 `dividend_basis_status != "verified"`，系统不得因无法自动算出精确税额就静默隐藏待办事项，而必须在待处理公司行为列表中生成一条明确标注“红利税基未核实 · 请按券商交割单实际代扣税额人工核对登记（系统不自动猜算 `0` 元）”的待确认项（支持用户填入交割单实扣金额入账，或确认实扣为 `0` 后核销闭环）。
- **实例化验收规范（`spec-by-example` · 规则 E2）**：
  - **主实例**：在 Day-0 向导（截止日 `2026-11-30`）粘贴 `600519.SH,200,9.50,2026-11-20,0`（确认建账前无未结应税红利）：解析为 `dividend_basis_status = "verified"`、`cum_taxable_div_per_share = 0` 并原子建账成功；随后 `2026-12-05` 除权派息每股 `1.00` 元、`2026-12-10` 卖出 `200` 股（持股 `<= 1` 个月，税率 `20%`），待处理公司行为卡片准确弹出应补红利税 `40.00` 元。
  - **相邻边界**：
    1. 用户在向导将某批次状态选为“已核实”，但留空真实取得日或留空每股累计应税红利：预览与提交均返回明确行级字段错误，数据库零写入；
    2. 用户粘贴 `600519.SH,200,9.50,2026-11-20` 并保持税基状态为 `unknown` 建账，经历 `2026-12-05` 派息后于 `2026-12-10` 卖出：待处理公司行为列表出现明确的“红利税基待人工核实”条目（不伪造自动金额，也不静默返回空列表）。
  - **不变量**：公募 ETF 等法定免征红利税品种无论期初税基状态为何，卖出时均不产生虚假的红利税待核实告警。

### 3. 风险页 URL 搜索参数纯函数校验与记账草稿跨时钟隔离（`F1`）

- **路由 `validateSearch` 纯输入原则**：组合风险路由的 `validateSearch` 只能基于路由器传入的待校验 `search` 参数解析 `DecisionContext` 与情景模式，严禁读取全局 `window.location.search` 反向覆盖新导航参数。
- **手工记账表单按 `(accountId, correctionTargetId, effectiveAsOf)` 完整作用域化**：当全局 `QueryClock` 在历史只读日期与实时日期之间切换、或跨开市日推进时，手工记账表单必须同步切换至目标 `(accountId, direction, effectiveAsOf)` 对应的草稿槽位，未保存草稿的空表单自动将默认成交日与交收日对齐至新的 `effectiveAsOf`。
- **实例化验收规范（`spec-by-example` · 规则 E3）**：
  - **主实例**：打开 `/portfolio/risk?account_id=manual-1&plan_id=plan-1&scenario=single`，在页内将情景切换为“整批待执行（`all_pending`）”：浏览器 URL 查询串立即更新为 `scenario=all_pending`，刷新页面后保持整批情景；在 `/portfolio/accounts` 先以历史时钟 `2026-06-05` 浏览只读快照，再切回实时时钟 `2026-12-26`：记账表单解锁并恢复 `2026-12-26` 草稿（无草稿时成交日与交收日均为 `2026-12-26`）。
  - **相邻边界**：在实时时钟 `2026-12-26` 录入半张未提交买单草稿后切到历史快照 `2026-06-05`，再切回 `2026-12-26`：原 `2026-12-26` 半张买单草稿无损恢复，且未污染 `2026-06-05` 状态。
  - **不变量**：通过 URL 传入重复冲突参数（如两个不同的 `account_id`）或非法日期（如 `2026-13-70`）时，路由器默认数组解析配合 `DecisionContext` 异常检测依然 100% 拦截告警。

### 4. 因子三轴验证面板词表对齐、首月动态顶部分组收益单源化与 ETF 同日净值统一（`F2`）

- **三轴面板与 `regime_rule_v1` 严格同构**：
  - 因子研究问题面板的轴一环境选项固定采用 `regime_rule_v1` 规范四态中文标签（`急跌`、`修复`、`上行`、`震荡`），与月度 IC 滑块及后端研究草稿存储共享唯一词表；
  - 未判定月计数统一按规范化状态识别（匹配 `"环境未判定"` / `"undetermined"`），大于 `0` 时稳定渲染 `待判 X 月` 徽标，且全期范围标签如实区分已判定月与待判月；
  - 轴三范围按钮比例严格遵循 `C2.2` 定义：环境覆盖展示 `E/N`，`all_target_regime` 展示 **`K/E`**（纳入目标月 / 符合目标环境总月数，随消融剔除动态变化），`failed_only` 展示 `K_failed/E`（按因子期望方向校正后严格小于零计为失效）。
- **月度顶部分组收益单源计算与 ETF 零滞后净值按日匹配**：
  - 提取单一共享纯函数从分组净值序列推导逐月次高组与最高组收益率：首个观测自然月以初始基数 `1.0` 起算当月收益率（不再因无上月净值而无条件丢弃为 `None`），分组键动态取 `(n_quantiles - 1, n_quantiles)`（当 `n_quantiles == 5` 时对应 `Q4` 与 `Q5`），同时服务因子评估接口与集中度消融接口；
  - 标的详情风险剖面在 `nav_lag_days == 0` 下的当日净值读取统一复用按 `nav_as_of_date` 精确查找可见最新 `unit_nav` 的规则，不再直接取列表末尾元素。
- **已确认裁决 `G1`（`inversion_pair` 高分组倒挂范围对未完结与不足日残月的资格规则，2026-12-26 维护者拍板锁定）**：
  - 保持“基准指数行情缺失、但因子截面本身满 `10` 个有效交易日且已完结的完整月份仍可参与 `inversion_pair`（不依赖基准指数）”的独立资格原则；同时**将当月未完结或有效截面交易日 `< 10` 日的残月排除出 `inversion_pair` 资格集（不计入分母 `E`）**，并标注明确未纳入原因 `"本次未纳入 · 当月未完结或有效交易日不足 10 日"`，防止月初 1–2 天的偶然波动污染倒挂研究结论。
- **实例化验收规范（`spec-by-example` · 规则 E4）**：
  - **主实例**：在 7 个月评估样本（含 2 个急跌月、1 个未判定月，且未启用消融）下渲染因子实验室三轴面板：轴一展示 `急跌 / 修复 / 上行 / 震荡` 四按钮，`待判 1 月` 徽标可见，`全部目标环境月` 显示 `(2/2)`，点击“保存为研究草稿”后在策略工作室重开，分母与纳入月份 100% 一致；首月（如 `2025-11-03..2025-11-28`）的 `q4Return` / `q5Return` 与集中度消融接口返回值精确相等。
  - **相邻边界**：将 `n_quantiles` 从 `5` 改为 `10` 执行评估：返回的顶部分组月度收益对应第 `9` 组与第 `10` 组而非第 `4`、`5` 组；对上述 2 个急跌月中的 1 个执行收益集中度消融剔除后，`全部目标环境月` 比例从 `(2/2)` 动态变为 `(1/2)`；对比 `inversion_pair` 下“满 10 个有效交易日但缺基准行情的已完结倒挂月”（纳入分母 `E`）与“当月仅 3 个有效交易日的未完结倒挂残月”（排除出分母 `E` 并显示 `"本次未纳入 · 当月未完结或有效交易日不足 10 日"`）。
  - **不变量**：在任意混合环境样本（`total_month_count > eligible_regime_month_count`）下，因子实验室页与策略工作室页均 100% 通过 `validateStudyScopeHonesty` 的 `0 <= L <= K <= E <= N` 跨 DOM/API 诚实性核验。

### 5. Barrel 遮蔽死模块、灭绝 MSW Mock、`local-231` `S2` 清零与 `workstation v9` 规范同步（`F3`）

- **移除 Barrel 遮蔽的零消费生产代码并保护黄金回测基线**：
  - 彻底删除策略包内零生产调用的旧 v1 命令式内置阶段算子子包、`StrategyTemplate` 旧模板模型、应用层旧连续风控回测适配器、执行层旧修复审计接收器、特征层重复二次重导出薄文件及空壳基准脚本目录；对少量仍引用旧内置算子充当合成管道输入的回测烟雾与黄金快照集成测试，在测试目录内提供最小确定性测试 `DecisionStage` 夹具替换，确保回测引擎核心管道与黄金快照输出 **0 行为变化**；
  - 删除已完成 `G2` 使命的一次性旧回测清理 CLI 命令与服务/存储层 `purge_legacy_runs` 方法。
- **前端测试 MSW Mock 契约对齐与架构文档 `v9` 同步**：
  - 删除前端 `mocks/` 中全部面向已消亡非 `/api/v1/` 接口（AI Copilot、Agent 巡检、券商交易订单、旧交易风控及旧 `/api/home/*` 脉冲）的 MSW 处理器与夹具数据，仅保留对应真实有效 `/api/v1/*` 契约的测试拦截器；正名画布渲染原语模块文件名；
  - 将根级与架构目录中残留的 `workstation v8` / `8 / 3 / 2` 描述同步更新为 `workstation v9` / `9 / 3 / 2`（明确注明全新库 `0 → v9` 一步直建、跟跑窗口保留 `v8 → v9` 单步热备升级），并擦净市场查询与路由模块的 `"Markets v2"` 旧文档字符串。
- **实例化验收规范（`spec-by-example` · 规则 E5）**：
  - **主实例**：执行全仓包卫生、依赖图、黄金回测快照与前后端全量测试：导入已删除的旧命令式内置算子模块立即抛 `ModuleNotFoundError`，`ditto ops --help` 不再包含 `purge-legacy-backtest-runs`，`golden-snapshot` 字节级通过，前端 MSW 注册表中不存在任何 `/api/ai/*`、`/api/trading/*` 或 `/api/home/*` 路由。
  - **相邻边界**：保留 `workstation_storage` 中的 `v8 → v9` 单步升级逻辑与在线备份校验——用存量 `v8` 备份库启动仍自动完成在线备份并无损升至 `v9`，而 `v1..v7` 古董版本依然 fail-closed 拒绝启动。
  - **不变量**：Python 直接生产依赖维持 `24` 项，Web 入口 JS gzip 维持 `< 300.00 KiB` 预算线以内，OpenAPI `183` 条路径零破坏。

---

## Testing Decisions

- **好测试的标准**：只通过用户或下游模块真实跨越的**最高层公开接缝**验证可观察输出、状态持久化与错误拒绝（HTTP 请求/响应、URL 地址栏状态、DOM 可见文字与徽标、SQLite 真实事务重开结果、回测黄金净值快照、静态 AST 门禁退出码），对照组每次只改变一个时间或输入条件，不绑死私有函数名，亦不用伪造后端非法枚举的失真 Mock 自证通过（如禁止在前端测试中向日频 `regimeIc` 塞入月频 `"急跌"` 掩盖词表错位）。
- **统一复用仓库已确认的 3 处最高层公开测试接缝（2026-12-26 维护者已确认，零新增测试框架）**：
  1. **接缝 ①：后端 ASGI `/api/v1` + 真实隔离 SQLite + `QueryClock` PIT 哨兵集成接缝**
     - **被测模块**：次日信号批量试算/否决预览（`PRE_OPEN` T+1 可卖与 `D+1` 分笔现金守恒）、Day-0 建账校验与未核实红利税待办查询、因子评估与集中度消融首月/多分组月度收益同源性、标的详情 ETF 零滞后同日净值匹配、已退役 CLI 子命令拒绝行为及 `golden-snapshot` 回测引擎快照。
     - **既有先例**：复用 `apps/backend/tests/integration/api/` 下的信号计划、账本建账、因子评估与黄金回测集成测试套件。
  2. **接缝 ②：前端 Vitest 真实路由/组件 + 契约对齐 MSW 接缝**
     - **被测模块**：`/portfolio/risk` `RouterProvider` 页内情景切换 URL 同步、`ManualAccountWorkspace` / `ManualAccountEventComposer` 跨历史/实时 `QueryClock` 切换草稿隔离、Day-0 向导第 2 步累计应税红利编辑/粘贴与失焦报错、`FactorResearchQuestionsPanel` 在**真实后端报文形态**（日频 `regimeIc: [{ regime: "erp_high" }]` + 月频 `monthlyIc` 含 `"crash"` 与 `"undetermined"`）下的三轴按钮、待判徽标与 `K/E` 比例，以及次日信号工作台在 `intended_trade_date = D + 1 > signal_date = D` 下的试算请求时钟。
     - **既有先例**：复用 `apps/web/src/features/portfolio/`、`apps/web/src/features/research/factor-lab/` 与 `apps/web/src/routes/` 下的组件与路由测试套件。
  3. **接缝 ③：根级 Playwright 单进程生产制品 E2E + 全栈静态架构门禁接缝（`task arch-check` + `task test-system`）**
     - **被测模块**：在 `tests/system/v15-visual-craft.spec.ts` 中对 `/research/factors` 及混合环境研究草稿执行跨 DOM/API 的 `validateStudyScopeHonesty` 校验，复跑 `n3-v15-decision-workbench`、`phase3-closed-loop`、`factor-charts` 与 7 道跨栈静态架构门禁，确认零裁剪、零黑话、零悬空依赖。
     - **既有先例**：复用 `tests/system/v15-visual-craft.spec.ts`、`tests/system/visual-craft-audit.ts` 及 `tooling/quality/` 门禁套件。

---

## Out of Scope

- **跟跑窗口内不提前拆除 `workstation v8 → v9` 单步升级代码**：因本机 `:8100` 滚动备份池内仍保留着 12-24 / 12-25 的 `v8` 热备归档，保留该单步迁移可确保 `5 + 20` 交易日跟跑期间具备 100% 灾难恢复能力；待 25 个交易日跟跑结束、滚动热备池全量更替为 `v9` 后，再于 `v0.1.0` 封板时将基线常量上调至 `9`。
- **不触碰有意保留的活跃架构资产**：严格保护进程外默认只读 `ResearchClient`、回测详情与标的中心在用的 `ObjectHubLayout`、单事件账本反序列化只读哈希兼容键及沙箱环境变量擦除黑名单。
- **严守反过度设计红线与自然验收纪律**：零新增第三方依赖（锁定 `24` 项），零扩建 `tooling/` 自研框架，不以自动化脚本伪造或替代 [`local-227`](local-227.md) 要求的 `5 + 20` 自然交易日实盘跟跑与 5 人真人首见盲测。

---

## Further Notes

### 1. 三批次原子 PR 详细执行计划（`F1 → F2 → F3`）

每批均基于前一批合入后的最新 `main` 拉取独立 `codex/local-232-f*` 分支与隔离 worktree，按仓库规范完成本地门禁、三轴独立审查与远端 `CI gate` + `Deep CI gate` 全绿后交维护者合并，合并后立即清理临时 worktree 与已合并分支。

| 批次 | 优先级与定位 | 精确修改范围与逐步实施清单 | 必跑验证阶梯与量化退场门（Exit Criteria） |
| --- | :---: | --- | --- |
| **`F1`** | **P0 · 跟跑首日核心账本与核单闭环**<br>（零未决灰区，立即可启动） | **闭合 Finding 1、2、5、6、7（信号核单 + Day-0 建账 + 风险 URL + 记账时钟作用域）**：<br>① **盘前 T+1 交收时钟校准**：修改 `packages/application/src/ditto_application/processes/portfolio/signal_plans.py` `_hydrate_account_snapshot`，在 `PRE_OPEN(D)` 下保持 `e.trade_date < D` 过滤，同时将 `as_of = D.isoformat()` 传入 `AccountLedgerRebuilder.rebuild`；<br>② **跨日分笔现金与计划进度同截止线对齐**：更新前端 `use-signals-batch-basket.ts` 与 `use-signals-veto-controller.ts` 传递当前活跃有效业务时钟（`as_of_date` + `phase`），并在 `signal_plans.py` `_hydrate_item` 中按与账本快照一致的截止线核对已入账分笔，消除 `signal_date = D` 与 `booked trade_date = D + 1` 的 `30,000` 元试算偏差；<br>③ **Day-0 建账红利税基闭环**：在 `manual-account-onboarding-wizard.tsx` 第 2 步补齐 `cumTaxableDivPerShare`（及 `holdingTierAsOfDate`）输入列与第 5 列粘贴解析；在 `commands/account_ledger.py` `_validate_onboarding_lot` 中强制校验 `verified` 必填 `acquired_date` 与 `cum_taxable_div_per_share`；在 `queries/dividend_actions.py` 中对卖出含 `has_unverified_tax_basis` 股票批次生成显式“红利税基待人工核实”待办项（若有 DTO 枚举扩展则同 PR 原子重生成 OpenAPI 与 Web schema）；<br>④ **风险路由与记账草稿修复**：移除 `apps/web/src/routes/portfolio/risk.tsx` `validateSearch` 中的 `window.location.search` 反向覆盖；在 `manual-account-workspace.tsx` / `manual-account-event-composer.tsx` 中将 `effectiveAsOf` 纳入草稿作用域与默认日期重置。 | `task check-contract`（若触及 DTO）、`task pit`、`task web-test`、`task test-system -- --lane n3-v15-decision-workbench --lane phase3-closed-loop`、`task verify-push`。<br>**退场门**：<br>① `D-1` 买入持仓在 `PRE_OPEN(D)` 试算卖出返回 `200` 且 `sellable_shares` 正确；<br>② `signal_date=D, trade_date=D+1` 分笔登记后立即试算与刷新试算现金 `0` 误差；<br>③ 缺取得日或累计应税红利提交 `verified` 100% 行级拒错，未核实批次卖出显式提示人工核税；<br>④ `/portfolio/risk` 切情景 URL 实时更新，`/portfolio/accounts` 切时钟草稿零串台。 |
| **`F2`** | **P1 · 因子研究三轴口径与分组收益同源闭环**<br>（`F1` 合入后启动；`G1` 已拍板锁定，零未决灰区） | **闭合 Finding 3、4 + ETF 风险同日净值对齐 + `G1` 倒挂残月排除规则**：<br>① **因子实验室三轴面板修复**：修改 `apps/web/src/features/research/factor-lab/factor-research-questions-panel.tsx`，将轴一选项切至 `regime_rule_v1` 标准月频中文四态，将未判定月匹配改为 `"环境未判定"`，将 `all_target_regime` 按钮后缀修正为 `K/E`（纳入目标月 / 目标环境月），并修正 `factor-lab-study-axes.test.tsx` 中失真的 `regimeIc` Mock 为真实后端日频形态；<br>② **首月与多分组月度收益单源化**：将 `apps/backend/src/ditto_apps/api/routes/factor_lab_routes.py` `_compute_monthly_returns` 与 `processes/research/workspace.py` 月度分组收益提取合并为共享纯函数（首月自初始基数 `1.0` 起算，顶部分组键按 `n_quantiles - 1` 与 `n_quantiles` 动态读取）；按已确认的 `G1` 规则更新 `concentration_ablation.py`，将当月未完结或有效截面交易日 `< 10` 日的残月排除出 `inversion_pair` 分母 `E`；<br>③ **ETF 零滞后同日净值统一**：将 `packages/application/src/ditto_application/queries/instrument_risk_profile.py` `lag_days == 0` 下的 `nav_rows[-1]` 替换为按 `nav_as_of` 匹配可见最新 `unit_nav`；<br>④ **E2E 诚实性审计扩面**：在 `tests/system/v15-visual-craft.spec.ts` 中对 `/research/factors` 接入 `validateStudyScopeHonesty` 并修正混合环境样本的目标环境月 IC 过滤。 | `task pit`、`task web-test`、`task test-system -- --lane factor-charts --lane v15-visual-craft`、`task verify-push`。<br>**退场门**：<br>① `/research/factors` 轴一点击、待判月徽标、`K/E` 比例与保存草稿重开 100% 一致；<br>② `/factors/evaluate` 与 `/concentration-ablation` 在首月及 `n_quantiles=5/10` 下顶部分组月收益逐月 `0` 偏差，且 `< 10` 日未完残月不混入 `inversion_pair` 分母；<br>③ `v15-visual-craft` 含 `/research/factors` 与混合环境研究草稿全绿。 |
| **`F3`** | **P1 · 深水区最后 `~3.2K` 遗产清零、`v9` 文档同步与跟跑前切版**<br>（`F2` 合入后启动，同时核销 `local-231` 与 `local-232`） | **合并 `local-231` `S2` + 清剿 Barrel/MSW 残余 + 架构文档 `v9` 同步 + `:8100` 热切版**：<br>① **闭合 `local-231` `S2`（4 文件）**：从 `ops.py`、`commands/backtest.py`、`strategy_run_service.py`、`strategy_run_store.py` 删除 `purge-legacy-backtest-runs` / `purge_legacy_runs` 及对应旧测试；<br>② **拔除 16 个 Barrel 遮蔽 Python 死模块 + 空壳基准目录（`~1,961 LOC`）**：在 `tests/` 侧为 `test_golden_e2e.py`、`test_backtest_decade_and_nav_asgi.py`、`test_backtest_e2e_smoke.py`、`packages/backtest/tests/integration/_helpers.py`、`test_strategy_step.py` 提供最小确定性测试 `DecisionStage` 夹具（保证 `golden-snapshot` 零变化），从 `ditto_strategy/alpha/__init__.py` 移除 `RegimeStage` 重导出并从 `alpha/models.py` 移除死类 `StrategyTemplate`，整目录删除 `packages/strategy/src/ditto_strategy/alpha/builtins/`（13 文件）及 7 个专属旧单测；删除 `processes/risk/backtest_adapter.py`、`ditto_execution/audit/repair_execution_sink.py`、`evaluation/metrics/factor_analysis.py`（改由 `metrics/__init__.py` 直连源叶模块）及空壳 `scripts/benchmarks/`（同步修剪 `pyproject.toml`、`impact_scope.py`、`shard_durations.json`）；<br>③ **清退前端前 `/api/v1/` 灭绝 MSW Mock（`~1,065 LOC`）**：删除 `apps/web/src/mocks/handlers/{ai,orders,risk}.ts` 与 `mocks/fixtures/{ai,orders,risk}.ts`（更新 `handlers/index.ts` 与 `shell-compliance.test.tsx`），精简 `handlers/home.ts`、`fixtures/home.ts` 与 `home.test.ts` 仅保留 2 条有效 `/api/v1/today/*` 路由；将 `quant-canvas-utils.ts` 正名为 `quant-canvas-primitives.ts`；<br>④ **`workstation v9` 文档同步、票面核销与 `:8100` 切版**：将 `AGENTS.md`、`docs/architecture/agent-context-pack.md`、`docs/architecture/naming-schema-and-api-standards.md` 更新至 `workstation v9`（`9 / 3 / 2`），擦净 4 个市场文件的 `"Markets v2"` 旧 docstring；核销 `local-231` 与 `local-232`，使用 `task deploy-macos` 将 `:8100` 切换至最新纯净版本并启动 `local-227` `5 + 20` 交易日自然跟跑。 | `task arch-check`、`task check -- --include-pit`、`task test-system`（全 9 组）、`task verify-macos`、`task verify-push -- --full` + `task deploy-macos`。<br>**退场门**：<br>① Barrel 遮蔽死模块、前 `/api/v1/` 灭绝 MSW Mock 与 3 处 `Z3–Z5` 切版钩子 **100% 归零**；<br>② `golden-snapshot`、全 9 组系统 E2E 与 4/4 WebKit Mac 套件全绿；<br>③ `:8100` `/readyz`、`ditto data doctor` 39/39 与 17/17 权威路由 200 OK，正式交棒 `5 + 20` 日实盘影子跟跑。 |

---

## 交接记录

### 2026-12-26 · Batch `F1`（次日信号核单、Day-0 建账红利税基与风险/记账作用域闭环）

- **目标与已确认决定**：闭合 E1–E3 与 Finding 1、2、5、6、7（零未决灰区）；补充说明：实时核账态（`clockMode === "live"`）下若当日已存在真实成交事件（`buy`/`sell`）或当日已入账计划分笔，工作台将 `sizer`、`basket`、`veto` 统一升至 `POST_CLOSE` 以覆盖当日成交并避免仅因非交易资金变动（如 `deposit`）误升时相；历史只读态严格保留 `clockPhase`。
- **分支 / 工作树 / 基线**：
  - 分支：`codex/local-232-f1-ledger-and-signals-closure`
  - 工作树：`/Users/chevy/Desktop/code/ditto-wt-local-232`
  - 比较基线：`origin/main@56e14836cf3147e0193150802226a52d2c0777e2`
  - 实现首提：`3e8847f6ff25ce24f9b6f2ca12845346fdd21cb0`（随后附三轴审查根因修复提交）
- **已完成与验证（首提 `3e8847f6f` + 三轴审查修复）**：
  - `task check-contract`：OpenAPI 规范化与 Web 生成物字节一致、Redocly recommended-strict 通过、524/524 契约一致性通过（`oasdiff` 2 条 advisory enum-addition warning：`dividend_tax_manual_verify`）。
  - `task pit` / `task web-quality` / `task test-system`（全 9 组 lane，231.0s，0 failed）/ `task verify-push -- --full`（exit 0，含 `golden-snapshot`、`arch-check`、`tooling-test`、`harness-test`、`contract` 与 `pit` 全量通过）。
  - **三轴独立审查（`56e14836c...3e8847f6f`）与集中根因修复**：
    - `Spec`：零阻断缺陷，指出实时成交升相说明与前端测试覆盖缺口 → 已在本文补充并在 `signals-execution-workbench.test.tsx` 补齐 `deposit` 保持 `PRE_OPEN`、`sell` 升至 `POST_CLOSE` 双用例。
    - `Standards`：提取共享常量 `DIVIDEND_TAX_IDEMPOTENCY_PREFIX` 至 `ditto_portfolio.account_ledger`；`signal_plans.py` 两处 5 元组改为 `_HydratedAccountSnapshot` / `_CutoffPlanShares` 具名 frozen dataclass；`dividend_actions.py` `divs_by_iid` 可变默认参数改为 `None`；`manual-account-event-composer.tsx` 复用导出 `buildManualClockBucketKey`。
    - `Correctness`：闭合 1 项 `error`（混合 `tier_only(gt_1y)` 豁免批次与 `verified` 应税批次卖出时静默吞掉 `verified` 应补税额 → 回落发出 `dividend_tax_withholding`，若同时存在暴露未核实批次则附保底税额说明）与 4 项 `warning`（`risk.tsx` 双次 `validateSearch` 保留 `as_of_date != observeDate` 冲突、补齐 `basis_close_date` 清除与拒绝非法 `plan_version` 回退；`manual-account-event-composer.tsx` 只读态 `incomingPlanDraft` 不覆写 `sessionStorage`；`use-signals-workbench.ts` 仅真实 `buy`/`sell` 成交或计划已入账分笔升相且与 `sizer` 统一；`pending-corporate-actions-card.tsx` 拦截 `< 0.005` 亚分输入误舍入为 `0.00`）。
  - 审查修复定向复测：后端 38/38 passed（6.56s），前端 42/42 passed（10.17s）。
- **待办与下一步**：提交审查修复并完成 `task verify-push -- --full` → 释放租约 → 推送并开 PR `F1` → 等待远端 `CI gate` / `Deep CI gate` 与自动评审落单清零 → squash 合并并清理 `F1` 工作树 → 基于最新 `origin/main` 启动 Batch `F2`。

### 2026-12-26 · Batch `F2`（因子研究三轴口径、首月/多分组月度收益单源化、`G1` 残月排除与 ETF 零滞后净值对齐）

- **目标与已确认决定**：闭合 E4、Finding 3/4、ETF 零滞后同日净值匹配、`G1`（`inversion_pair` 排除当月未完结或有效截面交易日 `< 10` 日的残月），并在 `tests/system/v15-visual-craft.spec.ts` 中对 `/research/factors` 与混合环境研究草稿接入 `validateStudyScopeHonesty`（零 OpenAPI / 路由变更）。
- **分支 / 工作树 / 基线**：
  - 分支：`codex/local-232-f2-factor-study-and-etf-nav`
  - 工作树：`/Users/chevy/Desktop/code/ditto-wt-local-232-f2`
  - 比较基线：`origin/main@8641f4811a76b8d0f3d82a5fe14e5aca2427c24c`（PR #166 `F1` squash 合并提交）
  - 实现首提：`a0dff758c1cf94836d11123fa0a9fa2eacc97aaf`（随后附三轴审查根因修复提交）
- **三轴独立审查（`8641f4811...a0dff758c`）与集中根因修复**：
  - `Spec`：指出 `is_unclosed` 缺生产写入路径、HTTP `/evaluate` vs `/concentration-ablation` 缺真实接口同源断言、以及 `factor-lab` 缺少 `trading_days=9/10` 边界断言 → 在 `workspace.py` 新增 `_apply_month_closure_to_observations`（月末未完结且 `undetermined` 的边界月自动标 `is_unclosed=True`，并校验 `is_unclosed` 为可选 `bool`），在 `test_factor_lab_and_dual_speed_api.py` 挂载 `research_workspace_router` 补齐真实 HTTP 8 位小数全等校验与月中残月排除测试，在 `test_concentration_ablation_unit.py` 补齐 `9/10` 交易日边界测试。
  - `Standards`：在 `concentration_ablation.py` 插值 `MIN_VALID_TRADING_DAYS`；在 `factor-monthly-ic-slider.tsx` 补齐中文四态恒等映射并简化 `factor-research-questions-panel.tsx` `crashMonths` 过滤；在 `v15-visual-craft.spec.ts` 收紧 `mean_ic` 类型校验、断言零未判定时无徽标并动态计算 `failed_only` 分子。
  - `Correctness`：恢复 `factor_lab.py` `compute_monthly_top_quantile_returns` 的 `len(nav_series) != len(dates)` 护栏、`_is_next_month` 缺月跳过与 `prev_nav <= 0` 省略（同时保留首月自 `1.0` 起算）；迁移 `test_workstation_v8_to_v9_migration_integration.py` 的缺月测试至新共享函数；修复 `workspace.py` `_derive_monthly_points_from_diagnostics` 改用 `max(q_nav.keys(), default=None)` 防止无 `quantiles` 属性或顶部空分组越界。
- **定向验证**：`ruff check` / `biome format` 全绿；后端定向 5 套件（31/31 passed，含 API 同源与残月用例 5.62s）、前端 `factor-lab-study-axes.test.tsx`（6/6 passed，842ms）。
- **待办与下一步**：提交审查修复 → 跑 `task verify-push && task test-system -- --lane v15-visual-craft` → 释放租约 → 推送并开 PR `F2` → 等待远端 `CI gate` / `Deep CI gate` 与自动评审落单清零 → squash 合并并清理 `F2` 工作树 → 启动 Batch `F3`。
