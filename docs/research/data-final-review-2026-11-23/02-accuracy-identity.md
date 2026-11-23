# 终审研究② · 准确性与证券身份：公司行为、对账与值正确性（local-084）

- 评估时点：2026-11-23（上海时间）
- 对标锚：机构级方法论 × 个人级资源（local-082 裁决 2026-11-23）；公司行为会计与身份链按机构级从严（钱算错=不可接受缺陷）；源端数据本身的瑕疵如实记录为源约束而非平台缺陷。
- 评估方式：全新独立重评。不沿用 2026-11-20 两份评估（`2026-11-20-ditto-data-platform-assessment.md` / `2026-11-20-ditto-data-maturity-assessment.md`）的评分结论，但其票面留证、local-074/076~081 修复链留证、本轮源码通读与只读验证探针是本报告证据输入。
- 三级判定口径：**达标** = 机构级方法论下机制与实证均充分；**条件达标** = 机制充分、实证存在但有已点名的补验条件（不改变机制结论）；**未达标** = 机制或实证存在会算错钱的缺口。

## 一、子面评分表

| 子面 | 判定 | 一句话论据 |
| --- | --- | --- |
| 1. 值正确性（价格/财务值与官方及多源一致） | **条件达标** | 三日留存快照离线复算 23/23 可比对全在 0.5% 容差内 + 四例只读探针（分红值/除权参考价/因子跳变/ETF 折算价）与 Wind 逐值吻合；条件=正式夜链首个自然对账样本（local-073 T7 / local-081 C3，11-23 夜链）落地补验。 |
| 2. 证券身份（instrument_id/alias/迁码/退市/ETF 折算身份链） | **达标** | 段位身份 + asof 解析 + 证据锚定映射 + 歧义/迁码/代码重用一律响亮拒绝 + out-of-range 身份不回落今日注册表 + ETF venue alias 决策绑定当前源证据（9a8b45e3/297d34de4/d9a0d7fe8），B4 两日市场补偿后 0 缺份额——是「拒绝而非猜测」的机构级身份链。 |
| 3. 公司行为会计（分红/送转/配股/折算，税会分离与公告变体选晚） | **达标** | Distribution 不变量族（含 2015-09-08 税制断代、深市同日语义）+ FIFO 日历周年精确持有期税 + fail-closed 门链（占位/净额视图剔除→ex 门→null≡0 变体级归一→撤回门→分解和校验）+ 同登记日多笔 PIT 合并 + 逐事件裁决带公告 PDF SHA-256 留证；唯一空缺（股票配股缴款会计）以 `unverified_corporate_action` fail-closed 兜底，阻断而非错算。 |
| 4. 跨源对账（Tushare vs Fuyao vs 官方披露，零事件口径） | **条件达标** | 同基准比例比较（不比绝对值）+ vintage guard（同日冲突观察响亮失败）+ cutoff/行级 knowledge_date 可见性 + 候选/配对/可比/容差四段计数 + 零事件须双侧覆盖证明否则 `FUYAO_COVERAGE_UNVERIFIED` + hk_hold 官方披露锚根治跨日重放漂移；条件同子面 1——正式自然样本未落地。 |

**总建议判定：条件达标。** 机制层面（身份链、公司行为会计、对账方法论）在机构级从严线下无会算错钱的缺口；两个「条件」均指向同一件事：生产夜链上的自然对账样本（11-23 21:55 链 + 11-24 02:00/07:30 补偿 + Fuyao 首个自然样本）尚未发生，属取证补验而非机制补救。按 local-082 的裁决约束，该项作为「临时评分 + 显式挂起」，落地后补裁决记录翻转为正式结论，不重开整票。

## 二、论证

### 2.1 值正确性

**机制与实证。** 值正确性的主证据链有三层。

第一层是 Fuyao 辅源对账的留存快照离线复算：11 月 18/19/20 日分别为 6/6、5/5、12/12 项在 0.5% 相对容差内，11 月 17 日 10/11 可比且单边可定位（`920892.BJ` 仅主源记录因子变化，已按「公司行为未核实」排除该证券日执行行）；local-078 第 13 项（配股价值域）用 11-20 留存原件（SHA-256 `3cbd371c…`）重算，12 变化/12 事件/12 配对/12 可比全在容差内、冲突 0（`docs/evidence/734-local-handoff/local-078-evidence.md:86`）。

第二层是本轮独立只读探针（2026-11-23，本地 payload/规范库只读 + Wind 终端比对）：

| 探针 | 本地值 | 外部口径 | 结果 |
| --- | --- | --- | --- |
| 603444.SH 2026-11-13 分红 | ex 11-13、record 11-12、每股 6.0 元（`provider_payloads/tushare/dividend`） | Wind 分红事件：税前 6 元/股、登记 11-12、除息 11-13 | 逐字段一致；除权参考价 339.45−6.0=333.45 vs 当日开盘 333.00（Wind 未复权）吻合 |
| 600188.SH 2023-07-17 复合事件 | 3.07+1.23=4.30 元现金 + 0.5 送股（local-033 裁决，payload 双腿俱在） | Wind 未复权：7-14 收盘 33.87、7-17 开盘 19.69 | 参考价公式 (33.87−4.30)/(1+0.5)=19.713 与开盘吻合；本地 adj_factor 跳变 6.497/3.781=1.71832 vs 公式 1.71803，差 1.7bp 在因子三位小数舍入量子内 |
| 159941.SZ 2022-07-05 ETF 拆分 | fund_adj 1.0→4.0 精确 ×4；声明源含发行人公告 URL+份额 353705.2541→1414821.0164 万份精确 ×4 | Wind 未复权：7-04 收盘 2.384、7-05 开盘 0.601（2.384/4=0.596） | 折算比例、价格连续性、份额连续性三线一致 |
| 601939.SH 2008-11-17 双公告变体 | payload 留存同 ex 双实施行（gross 0.1105/net 0.09945，仅 imp_ann_date 异） | local-028 真实 payload 重放 22 事件全通过、选晚保留 2008-11-11 | 双变体选晚语义与源数据形态互证 |

第三层是源码通读确认的口径纪律：价格对账用主源（Tushare）同基准前收而非辅源自身价格（`adjustment_events.py` 模块注释与公式）；对账输入按 cutoff 观察时间与行级 knowledge_date 过滤（`adjustment_reconciliation.py:76-193`）；财务三表对账（#473/#476）经 #481 口径核验修复（同科目比较、权益口径移除）。

**未闭合项（构成「条件」）。** 正式 11-19/20 日对账回执当时为空、生产链上的例行对账尚未自然跑通一次（`2026-11-22-ditto-data-release-review.md:44`）；local-073 T7 与 local-081 C1/C3 全部指向 11-23 夜链四段自然窗口。此外严格历史的财务字段级逐月公告原值/修订证据受源版本覆盖限制（F2 按用途触发，属时点维度交叉项）。这些是取证条件，不是口径或实现缺口——机制已在留存快照上反复复算通过。

### 2.2 证券身份

**分层身份模型。** 身份链的权威是 instrument_id + 段位映射（`instrument_mapping` 带 effective_from/effective_to），解析一律 asof 化：`resolve_instrument_id(s)` 按 asof 日期落在映射区间内命中（`storage/metadata/instrument/instrument_reader.py:218-337`）。fuyao 辅源身份按 #395 规则：先读既有映射，未命中按裸码唯一匹配且后缀推导交易所与注册交易所一致才复用，多命中/未命中/交易所不一致全部保持未解析（`services/metadata/instrument.py:303-376`）；摄取路径登记新映射必须携带日期证据（`effective_from` + `observed_at`），同键重叠区间指向不同 instrument_id 时拒绝。关键守卫：「A known but out-of-range identity must never fall back to today's registry」（同文件 329 行）——历史 ingested 代码不会误配到现役同名证券。

**迁码与退市。** 历史单票摄取按完整日期窗解析、允许退市标的；窗口内迁码、代码重用、映射缺口一律响亮拒绝而非猜测（local-045，`6a0fb4ec4`）。退市后持仓与退出事实在回测中可追溯（#763/#802：历史放行、live 路径维持拒绝）。全市场 2014 起十年回放中 456 只池内后入证券的成交均落在各自有效成员区间（`2026-11-20-ditto-data-maturity-assessment.md:35`）——身份区间语义有整池级实证。

**ETF 折算与市场名单身份。** ETF 份额折算走维护者声明源（`config/default/etf_share_conversions.json`）：ratio>0 且 ≠1、公告先于生效、同 (ticker, effective_date) 二次声明拒绝、发行人公告 URL+SHA-256+生产库四线交叉核验入 basis；声明不含全域完整性——未声明折算日由执行层因子跳变守卫 fail-closed 拦截。venue alias（`.OF` 场外码 ↔ 交易所码）三连修：别名身份须与当次参考清单逐列一致才折叠、alias 决策绑定当前源证据、歧义对手方拒绝（9a8b45e3/297d34de4/d9a0d7fe8，`sources/tushare/adapters/etf.py:96-132、302-401`）——`158008.OF/SZ` 同价同量双行的真实原件按发行人公告裁定场内身份为 `158008.SZ` 并核销（`local-081-validation.md:94-112`）。B4 两日市场补偿后 1,721 报价对 1,722/1,723 份额，有报价而缺份额为 0（同文件 162-175）。

**机构级从严下为什么判达标。** 身份链的失败模式全部是「响亮拒绝」：迁码歧义拒绝、代码重用拒绝、映射区间外不回落、ETF 名单外标的拒绝、未解析 fuyao 行不进对账。没有任何路径会把两个不同证券的行情/事件合并记账，也没有任何路径静默丢行（ETF 市场响应的 unresolved 行会失败并丢弃名单缓存强制重取）。这等价于 LEAN 用 map files + SymbolChangedEvent 保证历史身份的机构级做法，且更保守（LEAN 自动跟映射，Ditto 对歧义拒绝并要求证据）。

### 2.3 公司行为会计

**会计引擎（钱这一侧）。** `Distribution` 不变量族（`portfolio/accounting/dividends.py:39-80`）：announcement < record（PIT 先验性）、record < ex 或（record==ex 且 etf，深市基金真实语义 local-001）、pay ≥ ex、listing ≥ ex、送转分解和校验（bonus+cap≈ratio）、2013-01-01 纪元下限、gross/ratio 非负且不全零、碎股 fail-closed（账户不能推断全网碎股抽签）。持有期个税按日历周年精确计算（`dividend_tax_rate`：1/12 月边界、2015-09-08 税制断代），不做 30/365 近似；除息应收与现金运动分离入账；同登记日多笔分项申报（年报+特别分红）按 (instrument, record, ex) 合并且公告轴取最晚腿（PIT——合计应付仅在最后一腿宣告后可知，对抗轴 E1 修复）。ETF 份额折算（#762/#798）：生效日开盘前份额×ratio、可卖同乘、总成本不变重摊、无现金无税、事件只消耗一次、非整数份额 fail-closed。

**数据门链（事实这一侧）。** `implemented_cash_dividends`（`data/services/cash_dividends.py:715-919`）是全池规模验证过的 fail-closed 门链：占位行（事实字段全空）与净额视图伴随行剔除并留证 → 缺 ex fail-closed（除非裁决回填）→ 送转比 gross null≡0 变体级归一（防现金腿静默零化，对抗轴 F2 精确化）→ 「变体缺席最新公告」=公告撤回 fail-closed（`_reject_retired_variants`）→ 税会分离（local-029 裁决 A：ratio/listing 永远强制，税务证据按组供给、半截证据 fail-closed，回测账本默认无税假设）→ 同登记日合并。源端冲突的治理范式是**逐事件裁决而非通用规则**：60 组金额/分布裁决（含 600025/689009「最新公告是错的」实证——选晚不可通用）、18 组重整族裁决（调整公式除权参考价与 adj 跳变逐位吻合）、发行人公告 PDF 以 SHA-256 摘要打包进仓并在线校验（`config/data_source.py:96-130` `IssuerNotice.verify_notice`）。

**为什么机构级从严下仍判达标。** 本票裁决线是「钱算错=不可接受」。该链条上所有已知失败模式（源双变体、重整转增非持有人分配、净负腿、精度对、公告修订、同日多笔）都有定性处置且处置在真实全池 42,096 条实施行重放与 #766 真跑 `8e85b434…` dividend 冻结完整通过中兑现（local-033）。对抗轴（fresh subagent correctness review）在每个票上执行且发现真实缺陷（Kleene null 蒸发、双计、容差互叠、PIT 前视）并修复钉测试。唯一建模空缺是**股票配股的账本缴款会计**：`corporate_actions` 复合数据集已摄取 rights（`dataset_spec.py:356`），对账公式涵盖配股价，但账本无配股认购事件——跨配股除权日的回测会触发 `unverified_corporate_action` 拒绝（`execution/reality/ordinary_equity.py:789-817`）。这是「诚实阻断」而非错算；且业界锚（LEAN corporate actions 文档）亦未将 rights issues 列入建模事件集。A股语境下送转已覆盖 LEAN split 的对等物，ETF 折算覆盖基金侧拆并。故记入差距清单而不降级判定。

### 2.4 跨源对账

**方法论（机构级要素齐备）。**

1. **同基准比较**：主源侧 `F(D)/F(D−1)` vs 事件侧 `前收/除权参考价`，前收取主源同基准收盘——不比较两个源不同基期的绝对因子（#438 裁决）。
2. **vintage guard**：同日多个快照观察时间冲突时响亮失败（`_select_primary_days` 的 ambiguous 检测）；空响应须有 attested empty 证据才允许该日落空；行级 knowledge_date 进一步约束可见性。
3. **计数口径**：候选（两侧各自计数）→ 配对（身份交集）→ 可比较（有限值对）→ 容差内/超差，四段分开报告；单边、重复键、未映射、不可推导各单列——零交集显式 `not_comparable` 不算通过。
4. **零事件口径**：只有两侧都证明覆盖目标日且双方均无待对事件才可确认无事件；否则 `pending(FUYAO_COVERAGE_UNVERIFIED)`——零匹配不会被误报为一致（local-073 裁决、`adjustment_reconciliation.py:465-480`）。
5. **不可推导单列**：缺前收/缺配股价/无效配股价（≤0 或非有限，local-078#13）/非正参考价/非有限比例各有 underivable_reason，不伪造匹配；前收有效性要求「从最近有效收盘到目标日之间每个跳过日都有日历或整日停牌证据」。
6. **官方披露锚**：hk_hold 季度段知识日锚定 HKEX 官方发布日历（#693/#698），跨日重放恒等，根治 SNAPSHOT_CANONICAL_DRIFT——官方披露优先于 run_date 回退，表外季维持 fail-safe+响亮提示。
7. **车道族**：adj_factor（#438）、财务三表（#473/#476，含 #481 口径核验修复）、指数（#474）、ETF NAV（#475）四条按需对账 + EOD 例行 A 股复权车道；EOD 链尾对账解耦（local-031：单数据集失败不剥夺 reconcile，且失败状态保持响亮）。

**实证边界。** 留存快照离线复算与 11-20 重算（12 对 0 冲突）是回归基线；生产夜链的自然执行与页面读回（T7/C3）按排程等 11-23 21:55 起。正式对账回执读回、辅源慢下载现场降级、真实零事件样本均待该窗口——这是子面判「条件达标」的唯一原因。

### 2.5 与 2026-11-20 评估结论的差异说明

两份前评估分别给出「机制强，来源证据仍决定资格」（maturity 行 16）与「来源准确性……具备高标准的可追溯和逐证券隔离能力」（platform 行 16）的定性。本轮独立重评不沿用其评分，但结论方向一致且证据基础显著加强：前评估后新增了 alias 三连修（11-22）、B4 两日补偿核销（11-23 凌晨）、local-078#13 配股价值域落地（11-22）、以及本轮四例只读探针的外部逐值比对——其中 603444/600188 是前评估未覆盖的「本地值 vs 官方口径」直接值级比对。

## 三、差距清单

| # | 差距 | 严重度 × 修复成本 | 建议处置 |
| --- | --- | --- | --- |
| G1 | 股票配股（rights）无账本缴款会计：数据已摄取（`corporate_actions` 含 rights）、对账公式已涵盖配股价，但账本无认购事件，跨配股除权日回测 fail-closed 阻断 | 中 × 中 | 不默认实施。当真实策略窗口跨越配股事件时按需建 ShareConversion 同构的配股事件（认购价/比例/缴款现金流）；在此之前维持拒绝语义（阻断优于错算）。触发即立实施票毕业自 local-092。 |
| G2 | 正式夜链 Fuyao 对账自然样本未落地（local-073 T7 / local-081 C1+C3，正式 19/20 回执当时为空） | 低 × 低 | 无需修复动作，等 11-23 21:55/22:45 与 11-24 02:00/07:30 四段自然执行 + Fuyao 首个自然样本；落地后本票补裁决记录翻转 G 条件。若夜链对账环节执行失败则按 local-073 现场降级路径留证并重开。 |
| G3 | `920892.BJ` 型单边因子差异未定性（主源有因子变化、Fuyao 无事件记录；北交所覆盖差异） | 低 × 低 | **源约束**记录：按既有证券日资格规则排除执行行（已生效）。持续观测同类北交所证券；若 Fuyao 后补事件则自动消解，若 Tushare 侧误报则由对账冲突路径暴露。 |
| G4 | 严格历史财务字段级证据（逐月公告原值/修订链，F2）受源版本覆盖限制 | 中 × 高 | 属时点正确性维度交叉项（终审研究③范围），本票只登记其对值正确性的边界效应：严格用途按声明长度档位受限，普通研究不受影响。按 F2 触发条件推进。 |
| G5 | 送转个税推导通道未建（local-029 裁决 B 未选，留 C 通道） | 低 × 中 | 已有政策裁决记录（A=税会分离）。真实 Paper/手工账户跨送转事件且需补税会计时，经 `StockDistributionTerms` 逐事件供给或 tushare 送转个税接口询证（issue 通道留档）启用；无消费者前不建。 |
| G6 | ETF reference 名单 stale 期间 venue alias 决策依赖的参考清单可能滞后（alias 代码路径已实现，正式核销随 B1/C1） | 低 × 低 | 随完备性维度（终审研究①）处置；本票确认名单陈旧不会导致错误折叠（折叠要求逐列一致+唯一命中，坏名单只会导致 unresolved 拒绝而非错配）。 |

## 四、候选可接受缺陷

| # | 缺陷 | 触发条件 | 复核时点 |
| --- | --- | --- | --- |
| A1 | Fuyao 辅源短时不可用/慢下载：例行对账降级，主源发布继续，涉事件证券执行资格按证券日规则控制 | 辅源下载失败、stale、SHA-256 失配 | 每次夜链对账回执；local-073 T7 首个自然样本 |
| A2 | 北交所个别证券辅源无事件记录（920892.BJ 型单边）：对账单边、执行行排除 | 对账出现 primary_only 且定位到 BSE 覆盖差 | Fuyao 自然样本落地时统计同类占比 |
| A3 | 历史源端瑕疵依赖裁决清单固化（缺 ex、双公告变体、精度对等 ~60+48 组裁决；tushare issue 1957 无回复） | 源方答复修复或新重采观察出现时 | 任一成员 dividend 重采后重放裁决清单核对咬合（local-033 已有一次旧裁决失咬合复活的先例与收口） |
| A4 | 公告原文未获得事件的选晚坍缩有界迟解锁（300059 型：上市日取 04-16 vs 深市惯例 03-20，影响=1 个月流通性×0.4/股单标的单日） | 获得实施公告原文证伪时 | 一行 share_listing_date 裁决覆盖即可；随 A3 复核 |
| A5 | 合法零事件与覆盖未证在回执中共存为 pending 状态（不算通过、不阻塞主链） | Fuyao 公开下载契约不提供事件覆盖截止（源约束） | 若 Fuyao 契约升级提供覆盖证明，升级为可确认零事件 |
| A6 | ETF 名单外品种（LOF/REIT/场外）在市场响应中出现时被解释性排除而非成交（unresolved 时失败重取） | 交易所品种规则变动（如新 REIT 号段） | `_non_etf_quotes`/`_reit_codes` 的交易所规则引用更新时 |

## 五、业界锚引用

- [LEAN Corporate Actions（QuantConnect 官方文档）](https://www.quantconnect.com/docs/v2/writing-algorithms/securities/asset-classes/us-equity/corporate-actions)：四类事件（splits/dividends/symbol changes/delistings），raw vs adjusted 双模式防双计、map files 管历史代码、退市前警告日。本轮取证（2026-11-23 WebFetch）确认其文档未将 rights issues 纳入建模事件集——Ditto 事件覆盖（现金分红/送转/ETF 折算/退市/迁码拒绝式）在 A 股语境下与其对等，配股缺口处业界同构。
- [上交所交易规则（除权日行情显示的前收为除权参考价、公告可调整参考价公式）](https://www.sse.com.cn/lawandrules/sselawsrules2025/stocks/exchange/c/c_20260424_10816482.shtml)：Ditto 事件侧公式 `(前收−分红+配股比×配股价)/(1+送转+配股比)` 的规则出处，探针 600188 逐位吻合。
- [Tushare 日线接口文档（close 与除权口径 pre_close 分列）](https://tushare.pro/document/2?doc_id=27)：主源原始价+复权因子分列消费的供应商语义。
- [Qlib PIT 文档](https://qlib.readthedocs.io/en/stable/advanced/PIT.html)：报告期/发布时间/数值独立存放、同期多版本保留——Ditto 行级 knowledge_date+快照版本+as-of 解析与之同构。
- 供应商对账惯例（[Gresham 企业公司行为处理生命周期](https://www.greshamtech.com)、[Monte Carlo Data 对账实践](https://www.montecarlo.ai/blog-data-reconciliation)）：跨商复权因子无公开统一容差标准、容差企业自定、差异走例外管理——Ditto 0.5% 相对容差 + 四段计数 + 单边/不可推导单列属常规偏严做法。学术文献亦记录股息调整的跨商差异是已知痛点（[True Returns: Adjusting Stock Prices for Cash Dividends, 2019](https://papers.ssrn.com/)）。

## 六、证据引用

**票面与评审（`docs/evidence/734-local-handoff/`）**

- local-001（深市同日语义）：`local-tickets/local-001.md:9,29-41` — record==ex 引擎不变量与记账语义。
- local-013（整池补质）：`local-tickets/local-013.md:9-23` — 5,846 成员整池 dividend 申报史覆盖、DQ 键补 implementation_date。
- local-027（占位行/缺 ex 裁决）：`local-tickets/local-027.md:5-33,38-47` — 93 笔缺 ex 三源交叉定性、裁决载体与匹配锚。
- local-028（公告变体选晚）：`local-tickets/local-028.md:16-41` — 601939 裁决、全池 2,618 组横扫放行。
- local-029（税会分离）：`local-tickets/local-029.md:7-18` — 裁决 A 三层语义与 Web 镜像修复。
- local-030（变体门/裁决通道）：`local-tickets/local-030.md:9-48` — 四层门 + 24 组裁定 + 「选晚不可通用」实证。
- local-031（对账解耦）：`local-tickets/local-031.md:3-15` — 链尾 reconcile 恒跑与失败可见性。
- local-033（18 组裁决清偿）：`local-tickets/local-033.md:11-49,63-89,91-109` — 重整族/公告权威/第二批公告日与同登记日合并；run `8e85b434…` dividend 冻结完整通过。
- local-045（退市/迁码解析）：`local-tickets/local-045.md:26-40` — 历史窗口解析、迁码/重用拒绝。
- local-073（Fuyao 对账规格）：`local-tickets/local-073.md:7,30-46` — 同基准比例、零事件口径、留证与重试；T7 待自然运行。
- local-078（13 项修复）：`local-tickets/local-078.md:66-78`（13 项验收表，含 #13 配股价值域）；`local-078-evidence.md:86`（#13 用 11-20 留存原件重算 12 对 0 冲突）。
- local-080（34 项规格与六项裁决）：`local-tickets/local-080.md:62-67,196-199` — 裁决 1（零事件须完成证据）、B4 台账。
- local-081（复评收口）：`local-tickets/local-081.md:98-100`（B4/B5/B6）；`local-081-validation.md:94-112`（B4 实源复验、158008 裁定）、`:147-175`（本地切换与 B4 补偿 0 缺份额）。
- local-082（终审地图/对标锚）：`local-tickets/local-082.md:18-24`。

**研究与审计（`docs/research/`）**

- `2026-11-20-ditto-data-platform-assessment.md:16,43` — 来源准确性定性、LEAN/SSE/Tushare 锚（本报告证据输入，评分结论未沿用）。
- `2026-11-20-ditto-data-maturity-assessment.md:16,35-38` — 准确性维度行、600753 迟修链、ETF 分用途边界。
- `2026-11-22-ditto-data-release-review.md:34-35,44,47` — ETF 错标/份额修订反例与修复验收条件、Fuyao 12 对重算、NAV 修订保留语义。
- `2026-11-21-ditto-data-boundary-audit.md:19,34` — free_share 单位换算、ETF 份额完整性反例。

**源码（`packages/`）**

- `data/src/ditto_data/services/cash_dividends.py:243-368`（分布裁决）、`:520-625`（金额裁决+窗口裁剪）、`:628-680`（撤回门）、`:715-919`（门链主序+同登记日合并）、`:922-984`（税会分离）。
- `portfolio/src/ditto_portfolio/accounting/dividends.py:22-135`（Distribution 不变量与持有期税）。
- `data/src/ditto_data/quality/checkers/cross_source.py:90-187,316-370`（结构化对比与 not_comparable）。
- `application/src/ditto_application/processes/quality/adjustment_reconciliation.py:76-141`（vintage guard）、`:335-492`（比较与状态语义）。
- `data/src/ditto_data/quality/checkers/adjustment_events.py:133-220`（事件比例推导与不可推导原因）。
- `data/src/ditto_data/services/metadata/instrument.py:227-376`（fuyao 身份解析/登记/歧义拒绝）。
- `data/src/ditto_data/storage/metadata/instrument/instrument_reader.py:218-337`（asof 段位解析）。
- `data/src/ditto_data/sources/tushare/adapters/etf.py:96-132`（venue alias）、`:302-401`（市场响应解释与 unresolved 失败）、`:403-472`（fund_div 身份/日期守卫）。
- `execution/src/ditto_execution/reality/ordinary_equity.py:789-817`（无事件解释的因子跳变 fail-closed）。
- `data/src/ditto_data/config/data_source.py:28-46,60-75,96-130`（裁决/税务/发行人公告 SHA-256 模型）。
- `config/default/etf_share_conversions.json`（折算声明源与 basis 全文）。

**Git 提交**

- `9a8b45e3`（ETF 市场别名排除前核验）、`297d34de4`（alias 决策绑定当前源证据）、`d9a0d7fe8`（歧义 alias 对手方拒绝）、`6a0fb4ec4`（跨段位身份历史摄取）、`a74fcadcf`（#763/#802 退市持仓可追溯）、`a56dfc592`（#762/#798 ETF 折算进入份额与停复牌）、`65a31e70c`（#693/#698 hk_hold 官方披露锚）、`2f4b04654/04acad03f/17e4ffe76/40cf9ec63`（#438/#473/#474/#475 对账车道）、`2ae3e6249`（#481 口径核验修复）。

**只读验证探针（本轮 2026-11-23 执行）**

- 本地数据：`data/provider_payloads/tushare/dividend`（601939.SH 2008-11-17 双实施行 gross 0.1105/net 0.09945；600188.SH 2023-07-17 双腿 3.07+0.5 股与 1.23；603444.SH 2026-11-13 6.0 元/股）、`data/provider_payloads/tushare/adj_factor`（600188 3.781→6.497）、`data/provider_payloads/tushare/fund_adj`（159941.SZ 1.0→4.0）。
- 外部口径：Wind 终端（603444 分红事件与未复权 K 线、600188 未复权 K 线、159941 未复权 K 线）——比对结果见 §2.1 表。
