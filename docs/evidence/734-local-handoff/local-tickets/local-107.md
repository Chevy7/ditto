# Ditto 数据全链路修复与日用验收统一规格

- 本地 ID：local-107
- 标签：ready-for-agent
- 状态：实施中。正式 Web/API 与首个自然样本读回 `23df29a03`。后复权、普通回测规则及两处历史估值通过隔离验证。修正后的同窗比较触及配股会计，正式切换、连续自然证据和本人签收待验
- 负责人：Codex 认领首批实施整合。发布运维、量化研究和产品验收按下表分工
- 父票：[数据侧终审评估地图](local-082.md)
- 关联：[终审判决](local-092.md) · [原收口规格与实施回执](local-095.md) · [分用途验收规格](local-081.md) · [日用任务与签收](local-074.md)
- Blocked by：起始核证和正式入口修复无前置任务。后续按批次依赖及用途、权限、自然窗口条件进入
- 创建：2026-11-28 · 更新：2026-12-01
- GitHub 同步：未同步，URL 无
- 本轮执行入口：[个人工作站日用可信状态与首个策略比较](local-116.md) · [长窗结果与复算](../../../research/2026-12-01-ditto-momentum-long-window.md)。
- 回测覆盖与周频改造　[回测业务日期窗、缺口披露和周频数据时点](local-135.md)已登记待认领，沿已确认的研究验收路径与现有分用途规则。
- 待实施计划：[两融 09:50 与数据基座稳定性](#2026-11-30-两融-0950-与数据基座稳定性计划)

## Problem Statement

我需要每天在正式工作台判断哪一天的 A 股和 ETF 数据可以用于研究、回测、次日建议和账户对账。今天有价格与执行版，四条种子策略也有短窗预检资格，但正式 Web 指向开发 API。11 月 23–27 日的首份 22:45 回执为 0/5，次晨 07:30 为 1/5，五个业务日最终均由人工补发。首次失约与后来恢复也不易在同一页面看清。

我需要相信因子排序、收益标签和成交结果。2:1 拆分能将默认因子标签算成 −50%，缺报价的成员还可能被计入已标注分母。两融空响应能得到完成凭据，缺日期的日历载荷能通过当前检查。当前规范版虽已有两张财务表，严格历史仍缺值级可知证据。这些问题会直接影响样本、版本或交易条件的选择。 [终审复评及反例](../../../research/2026-11-28-ditto-data-platform-final-assessment.md)

## Solution

沿现有数据架构把来源观察、实际质量检查、规范数据版本和用途资格接到同一条可读、可回放的工作流。先恢复正式入口和首次截止留证，再修因子和质量门，随后完成股票和 ETF 的实际研究及账户旅程。在首页看数据截至、原截止、适用用途和下一步，在研究页选合格版本，提交后按固定身份重开、对账与导出。

已有实现、自然运行、用途验收和本人签收各自立证。迟发、窄池、尚未配置和受限历史可以成为明确的产品状态，适用范围和影响始终可查。维护投入优先用于已复现的错误和日用瓶颈。

## User Stories

1. 作为日用用户，我希望正式 Web 启动时连接指定的生产 API，以便直接进入工作台。
2. 作为值守人，我希望看到 Web、API、调度和实际工作进程身份，以便定位契约、状态根或部署漂移。
3. 作为值守人，我希望部署前后读回同一对规范版本，以便确认工作台读取的是适用的正式数据。
4. 作为研究者，我希望发布失败或对象损坏时仍能识别上一可用版本，以便继续固定版本研究。
5. 作为研究者，我希望旧运行的输入、报告和撤销原因可重开，以便复盘跨版本变更。
6. 作为值守人，我希望 21:55 收盘链按配置自动处理适用市场范围，以便正常交易日无需手工补发。
7. 作为值守人，我希望看见 22:45 与次晨 07:30 各自首次实测的结果，以便判断交付是否按时。
8. 作为值守人，我希望首试失败、失约、重试、资格形成与恢复分别留证，以便定位供应商和本地故障。
9. 作为值守人，我希望限流时查清是进程内并发还是跨进程重叠，以便修复实际瓶颈。
10. 作为值守人，我希望修补只处理近窗适用缺口并在预算内退出，以便晨窗和日用研究保有资源。
11. 作为值守人，我希望单个业务日恢复异常后仍有其他日期的诊断和汇总，以便继续定位可恢复项。
12. 作为使用两融的研究者，我希望周五数据按下一交易日 09:15 判定，以便周末和节假日口径准确。
13. 作为值守人，我希望到期失败能经已配置通道到达，补齐后可查看恢复，以便及时处置。
14. 作为验收人，我希望按用途和硬截止核算连续五个交易日，以便每一日有可核对的原件。
15. 作为数据消费者，我希望应到却为空的市场帧保持待补，以便次日任务得到正确资格。
16. 作为数据工程师，我希望实际执行的规则、无规则和等效约束有独立证据，以便知道质量标签证明了什么。
17. 作为数据工程师，我希望坏规则、漏必需列、空或重复日历键能响亮失败，以便定位异常。
18. 作为值守人，我希望缺口能区分未尝试、获取失败、已存待验、部分市场和合法空，以便采取对应行动。
19. 作为 ETF 研究者，我希望份额的证券身份和分母与同日行情可核对，以便识别漏页或范围变化。
20. 作为 ETF 研究者，我希望看到首个完整观察、单位和下次核查窗口，以便正确使用晚发布份额。
21. 作为数据工程师，我希望新 ETF 上市字段晚于行情时记录具体标的和证据，以便定点重取。
22. 作为数据工程师，我希望发布前看到复权突变涉及的分区及持仓影响，以便避免源口径改动造成错算。
23. 作为值守人，我希望 Fuyao 原件、可比分母、前收和差异可下钻，以便判断复权一致性和降级范围。
24. 作为数据工程师，我希望新规则的存量影响和数据集接入条件可检查，以便小改动减少同族复发。
25. 作为因子研究者，我希望收盘诊断与可执行标签各有明确时点，以便正确解释其收益区间。
26. 作为因子研究者，我希望拆分、现金股息和每股口径有手算标准，以便验证收益的经济含义。
27. 作为因子研究者，我希望停牌、退市和标签未成熟逐行归因，以便知道哪些样本真正参与计算。
28. 作为因子研究者，我希望并列值取平均秩、非有限值退出排序，以便输入顺序不改变结果。
29. 作为因子研究者，我希望按需、物化、评价和导出使用同一因子定义，以便同一版本截面数值一致。
30. 作为因子研究者，我希望看到每个决策日的有效样本和最小截面要求，以便识别过窄或集中剔除。
31. 作为因子研究者，我希望显著性与持有期、样本量和时序假设一致，以便正确解读统计证据。
32. 作为因子研究者，我希望已存报告和 CSV 保存收益口径、样本身份与来源，以便重开和比较。
33. 作为策略研究者，我希望换池、输入换版和迟到修订触发资格重验，以便新运行使用合格截面。
34. 作为策略研究者，我希望有实际用途的自动因子验证目标日和同版数值，以便识别前日遗留产物。
35. 作为日用用户，我希望首页同时显示当前发布、原截止、后补与用途资格，以便决定下一步。
36. 作为值守人，我希望系统页默认最近适用交易日并显示分母和原因，以便准确判断休市和缺证。
37. 作为因子研究者，我希望从回测或研究上下文选择合格发布，以便无需手填快照 ID 或哈希。
38. 作为策略研究者，我希望预检和提交判断同一明确版本，以便发生撤销时得到正确拒绝。
39. 作为策略研究者，我希望一条实际 A 股价格策略在正式界面运行、重开和恢复，以便验证价格与执行链。
40. 作为策略研究者，我希望现有两张财务表按决策时点显示共同覆盖、候选分母和首个缺口，以便选近期窗口。
41. 作为 ETF 研究者，我希望用真实事件验证停牌、折算、碎份、现金和可交易区间，以便理解可回放范围。
42. 作为次日建议使用者，我希望建议绑定业务日、版本、可知风险和执行日历，以便缺输入时有明确处理。
43. 作为 Paper 用户，我希望先验当前交易日锚与模拟账户，再核订单、拒绝、EOD 与重启，以便模拟结果可信。
44. 作为手工账户用户，我希望账本和规范估值分别对账，以便真实现金、份额与费用保持准确。
45. 作为验收人，我希望保留 47 项、四场景及旧结果的证据去向，以便知道局部通过后的剩余限制。
46. 作为研究者，我希望长窗资格优先告诉我首个失败日及分子分母，以便及时选择可行区间。
47. 作为值守人，我希望性能复测区分冷绑定、热装载、构建和写入重叠，以便定位实际耗时。
48. 作为值守人，我希望临时空间、峰值和可用回退版可见，以便在当前单机资源内稳定操作。
49. 作为研究者，我希望历史信息重建、本地快照重放和最新观察分别标明，以便选择合适证据。
50. 作为研究者，我希望低频、宏观、NAV 和持仓披露带适用范围和时钟，以便理解披露子集和延迟。
51. 作为整合负责人，我希望正式切换和契约变更单人整合，以便各批能独立落地及回退。
52. 作为验收人，我希望技术结果、正式自然结果、用途资格和本人签收分列，以便据实决定放行。
53. 作为研究者，我希望源许可、导出边界和不可替代的来源原件可追溯，以便在本地复核结果。
54. 作为维护者，我希望增购来源、扩容或启用新数据面有触发与停止条件，以便让投入随实际用途增长。

## Implementation Decisions

### 总体规则与责任

- 保持 SQLite 元数据、不可变规范 Parquet、Polars、单发布者与 Prefect。数据能力拥有来源、覆盖、质量与发布事实，因子能力拥有定义和标签，Application 编排用途资格，FastAPI 和 Web 投影同一结果。兼容字段沿现有 OpenAPI 生成流程更新。
- 区分业务日期窗、knowledge date、公开和首见时间、publication cutoff、source snapshot、生效区间和执行时点。时序窗口保留既有左闭语义，成员与修订按带时区的决策截止选择。缓存、物化、回测及导出固定相应可见性身份。缺必需证据按用途拒绝。当前指针变化、旧版重放、撤销、修正重算各有可见结果。
- 实施整合负责人负责跨栈契约、发布身份和单写材料，运维负责正式取证，量化与产品分别对数值、旅程和缺证负责。同一正式状态根的变更串行。不同隔离状态根上的实现、只读证据整理与金标准备可并行。
- 复评基线为源码 5855290b1、正式 Web/API 自报 5d9bfc04f。每批按实际版本、发布对象和工作进程核对。保留既有规则日期、旧结果和用户裁决。生产或真实数据写入、schema 迁移、发布配置、外部通知及人工签收沿现行授权管理。

### P0 与 P1 批次

P0 估算 **4.5–9 人日**，P1 **5–9 人日**。人日含开发和技术验证，实际交易日等待、外部条件与触发事项另计。正式入口先恢复。原收口规格的因子、DQ、通知启用顺序继续适用。自然取证按开市日历进行。

| 顺序与任务 | 开始条件与主责 | 工作范围及估算 | 出批验收 |
| --- | --- | --- | --- |
| 基线与影响盘点 | 可立即做，只读。整合、运维、研究 | 随各批计入。记录实际 API origin、制品、状态根、部署定义和 worker、现行双范围及规则摘要。盘点已解决和仍可达路线，保留旧候选 C2、对账和旧结果证据。 | 基线可复核。两范围实际版本、来源及截止明确。上一可用版本及其对象可读。 |
| P0 · 正式入口与发布身份 | 基线可对照。发布整合、Web、API | 0.5–1 人日。复用运行地址注入路径。启动核实际环境、版本、契约和 CORS。发布核状态根、规则、实际受领 worker 和代码环境。 | 全新 Chromium 从正式 URL 读首页、系统页和固定版本资格。错配 origin 或版本阻断且可定位。既有版和旧运行可读。 |
| P0 · 自然交付、修补与告警 | 可先读回原件。正式验依可用入口及目标候选。摄取、运维 | 1–2 人日。沿限流、单日恢复和告警票。首试、原截止、后补与读回独立保留。09:15 与通知启用接入质量修复后的版本。 | 首个带修复常规夜验证实际身份及首试限流，自动发布三日、分用途五日、晨窗三日分别取证。单日异常仍留下其他日及汇总。已配置通知实际到件且去重。 |
| P0 · 因子评价正确性 | 可先备隔离发布与手算金标。正式候选使用固定版本。因子、Application、研究 | 2–4 人日。明确两种标签时点，统一同因子复权声明与证据，合入原 T2 与必要 T12。 | 数值反例通过。用真实来源做一次代表性全市场窗口，保存、重开、比较和导出一致。自动因子按实际用途另验。 |
| P0 · DQ 与完成凭据 | 反例可并行准备。正式部署接续因子批。数据、Application、运维 | 1–2 人日。收紧规则装配、证明和空载荷分类。复用写时与发布层等效约束。 | 全目录有规则或有据豁免。坏帧、合法空事件与不完整市场各有正确结果。完成凭据、拒绝码与正式读侧一致。 |
| P1 · 日用、覆盖与性能 | 所用语义和资格稳定。产品、Web、策略、回测和账户 | 3–5 人日。实跑普通价格、适格财务短窗和 ETF 各一条。接入数据状态和版本选择，测冷暖读及自然写入重叠。 | 所选用途可从正式界面提交、查看、故障恢复、重开与导出。财务、ETF 事件及账户分别按声明对账。本人签收单列。 |
| P1 · 复发治理与有界修补 | 使用已证明的通过及失败原因。数据、发布运维、性能 | 2–4 人日。收敛 ETF 市场分母、首试与完成读侧、未尝试探测、历史债和长窗首个缺口。覆盖变更附影响数。 | 原件同族反例通过。五日就绪能解释各缺况，轻量诊断满足交互预算。台账迁移与存储变更按触发转专项。 |

### 正式运行与恢复

- 正式 Web 使用部署的实际 API 地址。准备、文件校验、规范版本登记和指针切换沿现有原子发布。重试幂等，终止或损坏可定位。核验和恢复复用登记批次、各范围原始版本及首份回执。需要成对发布的批次维持原子边界，前一合格版本及独立有效范围按现行规则展示。核实可回退版本的对象及引用，回退和重开按批准范围验证。
- 21:55 摄取与发布、22:45 原截止、02:00 修补和次晨 07:30 分阶段实证。部署声明和实际领取版本分别留存。使用进程内 8 槽及已确认的跨进程错峰。限流复发先核时间戳和实际重叠。首次结论保持原样，人工补发和后来核验归恢复。修补沿近五交易日窗口及默认 30 分钟预算。
- 22:45 归该业务日，07:30 按既有自然日复查。两融 09:15 归下一开市日，早于截止启动须保留起跑证据并在适用截止留终态。周五 11 月 27 日对应 11 月 28 日 07:30 复查和 11 月 30 日 09:15 两融。收盘继续用固定自然日偏移的五日核算。晨窗按固定日历和实际截止沿用原专项，若接入同一核算器，仅扩展显式交易日政策并兼容原口径。
- 每个适用用途和硬截止使用自己的连续五交易日台账，记录业务日、日历、候选有效起点、首次来源、原截止、实跑身份、首次资格和下游读回。失败、未知、待截止和后补按实际时间保留。行为变更只重起受影响用途。11 月 30 日 21:55 为下一排程样本。若它是候选首个合格夜且随后均合格，收盘的五日窗口最早于 12 月 4 日夜间和 12 月 5 日 07:30 集齐。
- 保留首次获取、写入或核验失败及最后状态。单日恢复异常留日期、阶段和原因，继续检查其他日并出汇总，发布连续性依原规则。已存待验优先核证，近窗缺口和从未尝试按适用规则进入待办，历史债分列。先从现有观察、检查点和回执投影状态。确有未表达事实时才提交迁移规格、兼容映射及影响证明。
- 通知沿现有预检和回执。用项目认可且已授权的凭据注入方式，记录实际到件、去重和恢复。未配置、SMTP 接受、到件和传输失败分别显示。人工值守及宿主中断沿既有裁决，失效观测指向按实际消费者处置。

### 摄取、覆盖、DQ 与来源口径

- 已登记数据集声明写时规则或可追溯的等效约束，豁免记录所在层、理由和复核触发。完成凭据记录实际执行的校验。坏文件、未知规则、缺必需列及空日历键明确失败。复用现有表约束和发布检查，日历补最小规则，实验集继续受成熟度限制。
- 市场型完成依声明来源、请求范围、身份、适用分母和已验证有效行。两融应到帧的零行是空观察，具备该日覆盖证明的零事件仍可合法完成。核对关键参考表的空载荷声明。适配器丢弃和合并行有原因及计数，ETF 名册过滤后全空、行业空代码和分页不齐明确留证。并核迟发、错标、错日、错范围、缺键、重复、重试和冲突修订。
- ETF 使用同一权威判定处理交易所、场外、旧码、子份额和上市退市，市场完成凭据与单证券修订分别固定。用同日行情分母核份额及沪深分页齐页。保留万份、源观察和首次 COMPLETE，内部 T+1 知识日与实际可见截止共同约束使用。现有年龄分桶服务补采分诊。核 2027-01-01 ETF 规则声明边界，在下一开市前按实际日历留证。
- 复权批量变动先用现有对账与发布 QC 核相邻日比率、归属、受影响证券日及实际选中、持仓和成交。保留旧版与已裁隔离。Fuyao 披露原件摘要、观察和适用覆盖、有效原始前收、配对、可比、冲突及降级。全球指数展示继续按同日首见策略验证首试，修订保留观察语义。定点补采和旧证据升级按明确范围及授权处理。
- 收紧覆盖前对照新旧分母、翻为缺口的日期、消费者和处置。来源总览 48 项与整版 47 项分别核对。静态测量日期、实际来源健康和用途资格各有时间与证据。低频、宏观和公募持仓按实际披露子集、持有人、报告期、单位和首发/修订解释。新数据集走现有接入清单，有可查的用例和边界守卫。

### 因子、回测与产品消费

- 因子诊断使用决策时可知的 D 收盘到 D+H 收盘复权价隐含收益，声明 H 个交易会话、端点、成熟和收益口径。ML 现用 D+1 开盘至 D+5 收盘并带买卖可成交条件，按独立执行研究标签表示。共用会话、复权端点、缺失状态与 PIT 可见性。同因子价格模式、股本单位及定义按用途版本化，E/P 的估值量纲单独验证。
- 按日先确定适用成员，记录候选、特征有效、未成熟、不可交易、不可定价和统计有效数。可归因的缺价逐样本剔除。有限值按平均秩；截面不足或分箱不可计算时标明原因。两成员样本仍可保存覆盖与收益诊断，Rank IC 标为不可评估。正式消费者沿声明覆盖门，在首次启用前披露逐日覆盖、原因聚集和实际阈值。35% 作为 Alphalens 清洗分箱对照，具体门由用途证据确定。
- 保存、列表、比较、重开和导出沿实际定义、版本、窗口、分母以及撤销规则。旧 CLI 输出读同一有据诊断或显示不可评估。先停未经校正的显著性、误导性复利和未经核实净收益。确有推断需要时按实际交易会话间隔做 HAC 或分块验证及非重叠敏感性对比。可交易净值、费用和现金由回测与账本验证，样本外窗口复用已有试验台账。
- 使用现有两张财务表逐决策日验 EPS 独立修订、ROE 最新可知同报告期、E/P 股本单位、交集分母与最早缺证日。对拍近期通过与 2018/2024 缺证的相邻时点。严格历史沿 37/96 月、实际字段、成员、源修订和原用途资格。提交与预检复用同一资格判断，提交再核显式版本及撤销。预热、日周月调仓及延迟、原价/复权、涨跌停、停复牌、退市、费用与基准沿原规格验证。
- 首页并列当前发布、原截止、后补和具体用途。股票、ETF 和因子分别指明业务日、有效范围和旧可用版。系统页默认最近适用交易日，并使分类合计对应报告分母。分别显示有效行、单主源及需行动的缺况，长名单下钻。研究及回测随上下文选择有名称的合格发布，精确身份在详情可查。错误、加载、未知、休市、等待和恢复均有可访问状态和可操作提示。
- 首批股票用实际价格版走正常与缺证回测。ETF 先验 13 只窄池与明确执行期，再按原长窗和真实事件要求核消费。159917 取原定真实持仓窗口，510210/512100 继续沿折算冲突裁决。次日建议绑定原业务日、版本和必要风险事实。Paper 先验当前交易日锚、策略、授权账户及 EOD，再核模拟成交、拒绝和恢复。Manual 按实际事件核现金、数量、费税与分红，估值固定股票与 ETF 版本并声明事后信息截止。
- 旧结果以原错配和证据不足清单为起点，只读盘点实际版本、策略、原因和是否还被引用。原样复现沿原件，修正重算产生新身份并关联。导出使用实际保存结果、稳定来源清单、授权和逐输入绑定。无消费者时保留按需因子；预留 Agent 因子证据启用前，独立核实际计算版、信息截止、封装和迟到哨兵。

### 首批用途与整版门

| 用途 | 开始与通过条件 |
| --- | --- |
| 股票/ETF 行情与研究展示 | 正式工作台可读适格版本。抽查原价/复权和日周月图表，按同次 API 核证券、时点、来源和 CSV。普通历史研究随后用固定版本完成提交、报告和恢复。 |
| 资金画像 latest | 按市场交易日验资金流、两融和龙虎榜，口径包含合法零事件与原始迟发。两融优先完成原 09:15 三交易日专项，按原适用硬截止继续整版连续证据。 |
| 严格历史研究 | 按所选策略的字段、时点、成员、期间和固定来源证明资格。缺证保留受限历史，依原门明确阻断。 |
| Paper 账本/EOD | 有适格当前交易日及授权的模拟账户，同版完成可成交与拒绝、EOD 对账、重启接管。自然证据与历史加速分别登记。 |
| 次日建议和 Manual | 按自身输入、执行日历和账户事件验。只基于资格允许的交易日与范围，记录延迟、拒绝和估值截止。手工记录、事后估值、事前建议分别核销。 |

原四场景与 47 项仍用于整版放行。适用自然窗口、技术证据、用途和本人签收须结合同一候选；当前阶段可先推进价格研究、行情 UI 及需要的真实对账，各自保留结论。

### 性能、容量和停止条件

| 项目 | 验证口径与停止条件 |
| --- | --- |
| 固定版本与回测 | 同机、同窗、同池、同列、同策略、同输入与结果可读性。绑定 p95 ≤1 秒。热装载中位 ≤直接装载的 1.2 倍或加 1 秒两者较大值，冷装载含校验用 1.5 倍或加 2 秒，整程用 1.1 倍或加 3 秒。分记读取、校验、PIT、模拟、落盘与重开。 |
| 日更和构建 | 单日准备发布 5 分钟、同规模冷构建 15 分钟作为既有建议对照。上游等待单列，纯价格与含财务分开。轻基准至少 5 次、完整重建至少 3 次。实际样本不足时报告区间和负载。 |
| 工作台 | 系统页 p95 ≤3 秒，保留 10 秒交互预算。分清冷、热和自然写入重叠。长窗优先呈现首个不合格日及分子分母，明细固定同窗口和版本。实测响应体造成超线才安排服务端分页。 |
| 资源与恢复 | 记录空间、临时工作集、峰值 RSS、SQLite 持锁及旧版读回。沿用开发期恢复裁决与版本化回退。验证需要临时恢复点时同时最多一个，验证完成按原裁决清理，整树拷贝留给另行批准的方案。整盘故障及不可替代账本和首见证据的风险单列。既有方案达到预算即结束优化。反复复现且定位到事务、容量或读写瓶颈再评估调整。 |
| 扩展与来源 | 同族故障先检查现有权威判定和存量影响数。替代源按已声明用途做同日、同字段、同池、同截止对拍。时效、覆盖、许可、费用和运维具备实际增益才提采购裁决。 |

### 按用途触发的工作

| 触发事项 | 启动条件 | 完成证据或使用边界 |
| --- | --- | --- |
| 首条正式自动因子 | 确定具体消费者、已修因子语义、固定版本和有效分母门 | 核全空、前日残留、缺分母、旧物化与真实当日有效。与同版按需逐证券逐值对拍，并经正式消费读回。 |
| 严格历史、NAV 和价格量级因子 | 确定字段、证券池、窗口和实际消费 | 小于 37 月缺资格，37–95 月仅研究，达到 96 月还须字段、修订、成员、时点和实际严格运行。NAV 验相邻公告截止和冲突。量级因子验逐决策复权基准。 |
| 历史 ETF 事件、配股与数据广度 | 实际策略或持仓遇到该事件，或已声明必需字段有缺口 | 优先验证当事证券日。账本以发行人事实、原价和可执行条件对拍。低频、跨境或宏观补源按目标用途核史与许可。 |
| 修补台账迁移和历史债升级 | 现有回执无法表达仍须消费的事实，或历史限制直接阻断已声明用途 | 各自单列必要范围、旧键兼容、去重和读回。先有授权和实际影响证据。陈年已存历史债保留审计分层。 |
| 完整故障域恢复、扩容或平台变化 | 换机、扩容、实际账户依赖唯一账本、现有预算反复失约或出现实际并行写入 | 带旧版本、首见证据、账本及实测收益提出专项。保留现行受限能力和原裁决。 |
| 本人签收与整版放行 | 适用技术、正式自然、用途与整版证据齐备，本人恢复签收 | 沿原四场景，在正式 UI 完成实际任务和一次错误恢复，留签收人和版本。 |

## Testing Decisions

复用现有最高业务入口。用会改变结果的输入复现问题，断言使用者可见的版本、资格、输出、错误和恢复行为。仅影响算法数值的变化用最小手算样本补充。同一业务行为复用既有回归，隔离运行、正式自然运行及本人操作各自立证。

| 接缝 | 先例与核验 |
| --- | --- |
| 正式启动、HTTP 契约和页面旅程 | 复用正式构建 Chromium 启动核验、来源健康和回测旅程。验证错误 origin、身份错配、休市、迟发、撤销、同日正常与长窗受限。正常路径使用部署原配置，按同一输入核 API、页面及导出。 |
| 摄取、规范发布、收盘和恢复 | 复用收盘会话、修补终态、源载荷完成凭据和双范围恢复用例。以原始帧重现两融零帧、ETF 缺上市日、限流、坏规则、部分写入和崩溃。核原截止与后补，覆盖 09:14:59、周五至周一、跨节假日、单日异常及预算耗尽。正式才按原件和 C2 核算。 |
| 固定发布后的评价、预检、提交和读回 | 复用规范行情输入、评价保存、治理成员和冻结回测集成。用会翻转排名的晚到财报、除权、成员变更及尾窗做相邻可见边界。核旧版不变、新版可见、CSV 同版同值和撤销拒绝。因子算子和收益基准用独立手算。 |
| Paper、Manual 及性能 | 复用规范发布账户估值、成交规则集成和直接 Parquet 配对基准。先在隔离环境核现金、数量、费税、停牌和股息，再按实际用途核正式原件。分清冷暖和自然重叠，核预检、提交、落盘及重开闭环。 |

- 行为变化按范围运行现有测试。时间语义、包边界和公共契约分别执行适用的 PIT、架构及契约门。现有代表性金标先行，长窗真跑按影响做一次有界终验。发生超预算先定位、保留反例并复验最小改动。
- 每项验收在现有台账登记工作包、状态和卡点、实际提交/环境/时钟、数据版本、范围与截止、分子分母、原失败/后补、证据入口与下一步。CODE、TEST、CONTRACT、LIVE、用途资格和 DOGFOOD 分列。隔离、手动和加速样本各自标注实际模式。

### 判别性反例与通过条件

| 反例 | 通过条件 |
| --- | --- |
| 原 Web 指向开发 API | 隔离候选能复现阻断，正确部署的 Chromium 拿到同候选生产身份及对应数据。 |
| 11 月 27 日为空的两融、合法零事件和缺键日历 | 应到两融留下空观察且保持待补，合法零事件有实际覆盖证据才完成。缺日期、坏规则和缺列产生可追溯失败。 |
| 周五业务日的两个跨日截止 | 11 月 28 日 07:30 与 11 月 30 日 09:15 分别对应各自用途。尚未到期从已失约中分出，逾期补齐保留两次事实。 |
| 拆分、缺端点、标签时点与并列秩 | 2:1 拆分测试在复权定义下期望 0%。同一路径收盘诊断与 D+1 开盘标签可分别是 +20% 和 0%。缺端点样本仍留在候选分母，只有成熟且可定价的样本计入已标注，统计只使用相应有效样本；有限并列平均秩，乱序不变，非有限值单列。 |
| 晚到成员、迟修财务和复权尺度变化 | 15:00:01 才可知的退出在 15:00 决策仍保留。600753 迟修 EPS 依相邻事实截止读到旧值与修订值。同报告期、每股单位和旧运行数值分别核对。 |
| 版本登记后退出、部分写入及撤销 | 现有恢复入口在真实登记前后故障仍维持可见性边界。重复核验、接管与保存无重复业务事实。受撤销结果的详情、比较及导出按原规则拒绝。 |

## Out of Scope

- 券商实盘连接、全站视觉与导航改版、产品 Agent 启用、分钟级研究、全场景双源与在线特征平台。
- 重复实施已完成的修补预算改造、复权回补和财务两表入版。后续按实际版本补齐尚缺的运行与使用证据。
- 以历史全量重拉、补写原截止、覆盖冻结结果、缩证券池或填造状态取得通过。
- 本轮为规格交付。采购、迁移、清理、正式写入、发布和签署的执行沿现行权限及各批触发条件办理。

## Further Notes

### 已有工作逐项承接

下表对应原 34 项及原收口规格已有编号。已有实现与实跑回执由原票保留，剩余证据按本规格排期与验收。相关票继续作为执行入口及结果归档。

| 原工作 | 本规格的承接与证据 |
| --- | --- |
| A1、A2、A3、A4、A5 | 因子资格、标签时钟、成员时点、物化与按需同版以及分母容量。用原反例与容量基准，补本轮评价、并列秩和缺端点。 |
| B1、B2、B3、B4、B5、B6 | 冻结 47 项核销、摄取及修订、A 股真实回测、ETF 份额、公司行为、财务值级资格。旧份额补偿证据保留，新目标按实际业务日。当前财务两表已发布，后续验逐决策分母与实跑。 |
| C1、C2、C3、C4、C5、C6、C7 | 旧自然窗口留档、最终候选五日、当次 Fuyao、双范围恢复、回测接管、逻辑回退与批准范围内恢复、通知。保留已实证 Fuyao 和修补预算。C6 故障域及开发期缩减沿后续用户裁决。 |
| D1、D2、D3 | 直接 Parquet 配对、分阶段日更/构建、正式交互及自然重叠。使用原对照和预算。 |
| E1、E2、E3、E4、E5、E6、E7 | 正式股票旅程、旧结果台账、ETF 回放、资金画像与两融、次日建议、Paper、Manual 各按用途核销。 |
| F1、F2、F3、F4、F5、F6 | 自动因子、严格历史、严格 NAV、逐决策复权量级、低频与补源、本人及整版签收保留原触发和证据。 |
| T1、T2、T3、T4、T12、T13 | T1 近窗有界已有实现及实跑，继续核近窗解决状态。因子与金标、DQ、告警及晨窗进入 P0。原 T2 的标签复用与 35% 参考沿本规格的新口径核对。 |
| T5、T6、T7、T8、T9、T10 | 修补状态与从未尝试优先复用原件，迁移仍有触发条件。ETF 分类、来源新鲜度和读侧证据用同一分母，核心参考空载荷并入 DQ。 |
| T11、T14、T16、T17、T18、T19 | 财务改做值级实跑，复发治理与接入、文档和成本归 P1。历史债升级按需。长窗首诊优先，汇总显示随实际受影响入口。 |

- [终审复评与改进路线](../../../research/2026-11-28-ditto-data-platform-final-assessment.md) · [正式运行原件](../../../research/data-final-review-2026-11-28/operations.md) · [因子及固定版本实测](../../../research/data-final-review-2026-11-28/quant-methods.md)
- [原 34 项及五日核算契约](local-080.md#34-项逐项验收) · [分用途验收与性能预算](local-081.md) · [原收口任务状态与实施证据](local-095.md)
- [自动发布与运行身份](local-096.md) · [收盘恢复按业务日隔离](local-098.md) · [Tushare 并发修复自然验收](local-102.md) · [两融晨窗原专项](local-020.md)
- [当前四场景与冻结分母](../../../data/readiness-711-2026-11.md) · [数据存储与发布 ADR](../../../adr/0003-data-storage-strategy.md) · [ETF 折算冲突裁决](../../../adr/0016-etf-conversion-source-conflict-adjudication.md) · [测试与门禁](../../../engineering/testing.md)

## 2026-11-28 实施回执

### 正式证据与旧版读回

- **LIVE 正式入口**。运行配置原先令正式 Vite 预览从 `127.0.0.1:8000` 请求状态，Chromium 遇到 `BACKEND_UNREACHABLE`。原子更新现有 Web 运行地址至 `127.0.0.1:18059`。错址预检拒绝且原配置字节一致。新 Chromium 从 `127.0.0.1:5173` 实际读取首页、系统页和 48 项来源健康，当次分别耗时 813、768 ms。API 状态为 production，Web/API 代码身份为 `5d9bfc04f5a034395b2a6e6c403d885046066640`，契约为 `f0a6f1fdbe0f20b605fadf769c75a8a98578dce4552ef7d7e761d4c2ac16ea7e`，就绪检查及该 origin 的 CORS 通过，正式状态根为本检出的 `data`。 [Chromium 取证](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/worktrees/ditto-local-107/.cache/local-107/formal-chromium.jsonl)
- **LIVE 发布连续性**。11 月 27 日正式 A 股 `61b9f67e…` 和 ETF `a93ae50b…` 的来源均为 Tushare，信息截止分别为 23:08 和 23:18（北京时间），发布时间为 23:18:35。11 月 26 日上一组为 `c3c8a692…` 和 `f0e6f1c0…`。四版全部对象通过 SHA-256 与字节数核验，每组分别为 143 个股票对象和 16 个 ETF 对象。 [对象核验](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/worktrees/ditto-local-107/.cache/local-107/canonical-object-verification.log)
- **用途资格**。固定两日版本的 A 股价格动量和 ETF 趋势短窗预检从正式 Web origin 读回 4/4，返回身份与请求一致。一份旧的失败回测可从正式读侧重开。正式成功回测、撤销恢复、财务值级资格和账户验收待后续批次。 [浏览器证据](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/worktrees/ditto-local-107/.cache/local-107/formal-chromium.jsonl)
- **LIVE 自然交付**。11 月 23–27 日首份 22:45 为 0/5，次日 07:30 为 1/5，五日均有后补。11 月 27 日后补版的 Fuyao 当次对拍有 20 个可比样本。已读调度声明 13 条为 `5d9bfc04f…`，11 月 27 日夜间与次晨日志的实际领取身份分别为 `035e0100d…`、`104cc35f3…`。11 月 27 日两融 22:05:35 来源空观察在正式元数据留 0 行，业务日截止是 11 月 30 日 09:15。等待候选实际领取后，按自动发布三日、晨窗三日和分用途五日分别取证。若首个合格夜为 11 月 30 日 21:55 且后续连续达标，收盘五日最早为 12 月 4 日夜间和 12 月 5 日 07:30。 [正式原件及读回入口](../../../research/data-final-review-2026-11-28/operations.md)
- **LIVE worker**。22:05 复查时，`ditto-data-1` 为 `OFFLINE`，最后心跳 19:07:13。按用户当次授权，22:22:28 从独立检出的正式版本 `5d9bfc04f…` 恢复原池 worker。八个不同的部署入口均从该检出的解释器导入，环境锁身份为 `91380144…`，继续使用原正式配置与状态根。22:23:01 和 22:23:31 取得新心跳，worker `ONLINE`，池和 13 条原部署均 `READY`，恢复当次无已到期任务。按 Prefect UTC 原件换算，下一次修补为 11 月 29 日 02:00，两融收口为 11 月 30 日 09:15，下一开市日收盘链为 11 月 30 日 21:55。实际任务领取及取数仍待排程取证。 [启动回执](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/worktrees/ditto-local-107/.cache/local-107/worker-restore-launch.json) · [正式读回](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/worktrees/ditto-local-107/.cache/local-107/worker-restore-verify.jsonl)

### 首批技术结果

- **CODE**。分支 `codex/local-107` 在隔离检出交付正式 Web origin 与身份预检、按业务日期隔离收盘恢复异常和汇总、下一开市日 09:15 晨窗、有限值平均秩、固定发布的后复权收盘诊断、保存证据的 PIT 读回。逐日覆盖和逐行排除进入保存报告与 CSV。历史报告仍按原身份重开。新版诊断拒绝为单日或恒定 IC 填写显著性，整窗均未成熟时返回 `EVALUATION_WINDOW_EMPTY`。
- **真实数据隔离验收**。使用正式 A 股固定快照 `61b9f67e…`、11 月 2–27 日、动量 v2、5 个交易会话。5,578 只证券和 20 个决策日内，105,861 个候选、105,707 个有限值、72,259 条成熟可定价、27,836 条未成熟、5,612 条成熟但未标注。后者有 10 条入场停牌、34 条出场停牌、5 条出场退市以及 5,563 条出场缺价。固定状态原件复核找回证券 `1000819` 的两条停牌。两份报告重启容器后数值一致，均纳入同口径比较，真实 Web CSV 所列逐日数和 33,448 条排除记录对账。 [固定快照复算](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/worktrees/ditto-local-107/.cache/local-107/real-factor-final.log) · [导出对账](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/worktrees/ditto-local-107/.cache/local-107/real-factor-final-export.log)

### 批次依赖与签收

- **T3 DQ 反例已就绪**。正式 11 月 27 日两融 0 行观察尾 `8a877f05ae` 直接关联 `COMPLETE` 检查点。隔离复现默认 29 个有规则的数据集，日历缺键、空键、重复键均得到通过且零问题；坏 YAML 被跳过、拼错规则被放行，三种缺列的 L1 检查均通过。T3 依 local-095 在 T2 验收后进入实施。 [正式元数据摘录](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/worktrees/ditto-local-107/.cache/local-107/dq-formal-margin.json) · [隔离反例](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/worktrees/ditto-local-107/.cache/local-107/dq-isolated-repro.json) · [批次条件](local-095.md#工作顺序与验收归属)
- **正式候选验收**。正式 Web/API 仍运行 `5d9bfc04f…`，当前写入限于恢复已部署 Web 的 API 地址。T2 正式保存需正式状态根授权及同制品候选切换。T4 另需受控 SMTP 凭据与一次可确认到件。自动因子正式消费、P1 日用旅程、连续自然窗口与 47 项核销各自待验。
- **DOGFOOD**。本人签收等待同一候选的技术、自然与用途证据，按原四场景办理。

## 2026-11-29 正式切换与 T2 报告回执

- **CODE**。原候选 `87f2ea424` 将评估日总数标作到期日。修正后的 `6ced83306336d403b985a005c0a6c8cc00288194` 分别显示评估日、到期日和有可定价标签的交易日，获用户当次授权切换。动量 v2 与新版 CSV 的两个旧断言在测试专用提交 `31c772f27` 更新，正式制品使用 `6ced83306`。 [候选检出](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/worktrees/ditto-local-107) · [验收测试检出](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/worktrees/ditto-local-107-review)
- **TEST / CONTRACT**。后端全量运行 18,882 通过、71 跳过，唯一失败为注册快照仍期待 `momentum_1m@1`，更新断言后其所在文件 35 项全过。使用正式候选构建的隔离 Chromium 7 项通过，Web 全量 2,288 项通过。架构、OpenAPI 严格 lint、合并基线兼容、生成物零差异、契约一致性 4 项及 cohort 策略检查通过。仓库无可达发布标签，发布标签基线本次标为无基线。 [后端全量](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/worktrees/ditto-local-107/.cache/local-107/1129-delivery-backend.log) · [后端复验](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/worktrees/ditto-local-107/.cache/local-107/1129-corrected-backend-recheck.log) · [隔离浏览器](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/worktrees/ditto-local-107/.cache/local-107/1129-corrected-chromium-recheck.log) · [Web 全量](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/worktrees/ditto-local-107/.cache/local-107/1129-corrected-web-test.log) · [契约验证](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/worktrees/ditto-local-107/.cache/local-107/1129-delivery-contract.log)
- **LIVE 正式入口**。北京时间 17:37:08，正式 API `127.0.0.1:18059` 和 Web `127.0.0.1:5173` 从无监听状态启动。API 报 production，就绪检查、CORS 和 Web/API 精确身份通过，契约 SHA-256 为 `29d90091f0c496f62a12c808d7681eda6088dac84e0f9c00675b45678c77c03b`。继续使用原正式配置和状态根。 [上线回执](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/worktrees/ditto-local-107/.cache/local-107/1129-formal-cutover.json)
- **LIVE 物化与报告**。固定 A 股快照 `61b9f67e1e1208f6b5c9a8f46937f92c73764cd5f05f09ea16de50441d1bdd42`（11 月 27 日业务日，信息截止北京时间 23:08:00.261072），物化 `momentum_1m` v2，工件 `drv-dc5ff645ba76` 写入 105,881 行。北京时间 17:38:34 保存唯一报告 `factor-evaluation:sha256:b1608d5fc5a9f9191fa0e30459d68b3642534238b9028970ebcedd6524f841fe`，窗口 11 月 2–27 日、持有 5 个交易会话、后复权。正式报告数从 0 到 1，幂等凭据 1 条。 [物化回执](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/worktrees/ditto-local-107/.cache/local-107/1129-formal-materialization-receipt.log) · [报告回执](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/worktrees/ditto-local-107/.cache/local-107/1129-formal-factor-receipt.json)
- **用途资格与读回**。正式 Chromium 从原 Web URL 重开精确报告，展示 19 个评估日、14 个标签已到期交易日、13 个有可定价标签的交易日。5,578 只证券、105,861 个候选、72,259 条已标注，样本身份、逐日分母、分位收益、Rank IC 序列和统计与隔离复算一致。浏览器导出的 CSV 核对 14 行观察、20 行逐日覆盖及 33,448 行排除。 [正式浏览器回执](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/worktrees/ditto-local-107/.cache/local-107/1129-formal-browser-receipt.json) · [正式 CSV](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/worktrees/ditto-local-107/.cache/local-107/1129-formal-factor.csv) · [导出对账](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/worktrees/ditto-local-107/.cache/local-107/1129-formal-csv-verification.json)
- **正式状态与后续验收**。A 股、ETF 两条规范指针与切换前一致。Prefect 保持当日接手时的状态，4200 无监听，库中 13 条部署仍为 `5d9bfc04f`，最后一条 worker 心跳仍为 11 月 28 日 22:28:01。T3 DQ、后续自然窗口、分用途和本人签收仍待各自验收。 [正式状态前后核对](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/worktrees/ditto-local-107/.cache/local-107/1129-formal-state-readback.json)


## 2026-11-29 T3 DQ 首批隔离回归

- **CODE**。隔离工作树分支 `codex/local-107-t3-dq`，起点 `31c772f27`，实现提交 `2ed3510871b14e32ff4c86a156cd7c4080a30144`，分支 HEAD `4968626f5a85b9289873c9fa83d1d803a396ed95` 仅更新旧巡检断言。交付两融空响应、日历键校验和无规则状态三个切片。 [隔离工作树](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/worktrees/ditto-local-107-review)
- **两融**。11 月 27 日隔离样本通过实际适配器和临时 SQLite 复验。全市场零行保留供应商观察，日级账本记 `EMPTY_DATA_UNEXPECTED`。晨窗读回以首次持久化观察时刻为界。日更和跨日分块均曾出现空日并保持待补，数据到齐后完成，日级写回的可知日期为下一开市日 11 月 30 日。同一轮还复验了旧纯零行凭据和缺少逐日证据的旧多日分块均会进入回补计划，旧块的缺行日也不生成晨窗完成凭据。新市场分块把供应商帧的实际行日期绑定到凭据身份。合法零事件 `top_list` 用独立的零行观察完成，质量状态为无新增行。 [两融端到端复验](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/worktrees/ditto-local-107-review/.cache/local-107-t3/empty-readback-final.log)
- **日历与 DQ**。交易日历校验交易所、交易日期和开市标记的存在性、非空及类型，并按交易所与日期检查唯一性。通用非空、唯一和类型检查对缺少声明列报错。未配置或没有启用规则时，报告、独立巡检批次和 CLI 显示未配置。要求质量凭据的非空写入在落盘前返回 `DQ_NOT_CONFIGURED`。有效的 L1 单层凭据可进入批次，逐日和稀疏增量回执核对实际持久化的检查层级。
- **TEST**。改前样本 7 项失败、4 项通过。最终提交的定向回归 1,196 项通过，覆盖规则、适配、摄取和重复回补、来源新鲜度、历史凭据、稀疏组件、DQ 批次及 CLI。 [改前复现](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/worktrees/ditto-local-107-review/.cache/local-107-t3/red.log) · [最终定向回归](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/worktrees/ditto-local-107-review/.cache/local-107-t3/final-targeted.log)
- **PIT 与静态门禁**。实现提交的受影响 PIT 用例 63 项通过，源码与测试类型检查均为 0 错误、0 警告，架构检查通过，43 项依赖契约保留。 [PIT](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/worktrees/ditto-local-107-review/.cache/local-107-t3/pit-2ed351087.log) · [类型](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/worktrees/ditto-local-107-review/.cache/local-107-t3/type-2ed351087.log) · [架构](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/worktrees/ditto-local-107-review/.cache/local-107-t3/architecture-2ed351087.log)
- **后端全量**。实现提交隔离运行 18,901 项通过、71 项跳过、1 项失败。唯一失败仍期待无 L3 规则时返回通过。更新为未配置后，巡检文件 12 项全部复验通过。 [全量原件](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/worktrees/ditto-local-107-review/.cache/local-107-t3/backend-2ed351087.log) · [巡检复验](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/worktrees/ditto-local-107-review/.cache/local-107-t3/patrol-expectation-recheck.log)
- **标准审查**。复审通过零行观察与完成凭据的分离、L1 单层凭据消费、无配置批次输出，以及稀疏增量的同日来源、checksum、行数和层级核对。
- **规格审查**。复审通过日更和分块待补、无逐日凭据的旧块复查、晨窗截止前后可见性，以及日历和无规则消费者。空观察由收口原始证据和供应商观察账本保留。
- **后续及正式状态**。默认规则覆盖 48 个登记数据集中的 30 个。其余数据集的实际规则或等效约束、坏 YAML 和未知规则的严格加载、写后逐日有效行与适用分母仍待后续 T3。正式合入前的旧块覆盖影响数及处置仍待核对。正式 Web/API 仍在 `6ced83306`，本批的摄取和回归均在隔离环境，Prefect 与正式数据保持现状。

## 2026-11-29 T3 DQ 严格加载与登记覆盖

- **CODE**。隔离分支 `codex/local-107-t3-dq`，基线 `4968626f5`，规则与登记提交 `afada408b9aa987366713fab74753a755ebf9a96`，审查修补暨验收候选 `c68ccabf28f5358e5e421124e798e00dfab0da68`。 [隔离工作树](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/worktrees/ditto-local-107-review)
- **规则加载**。默认配置及本地覆盖共用严格入口。坏 YAML、重复键、重复数据集、未知数据集、未知或放错层级的规则及非法参数均在加载时带文件路径和原因失败。合法 `.yml` 和 `.yaml` 覆盖通过。移除 `stock_daily` 中尚未接入统计执行器的 `stale_price` 声明。 [加载入口](/Users/chevy/Desktop/code/ditto/packages/data/src/ditto_data/di/quality.py:48) · [改前反例](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/worktrees/ditto-local-107-review/.cache/local-107-t3-coverage/load-red.log)
- **数据集覆盖**。新增 `futures_basic`、`futures_daily`、`earnings_forecast` 和 `earnings_express` 的 L1 身份键、非空、唯一及类型校验。其余 14 项在目录质量档位登记既有覆盖层、残余缺口和复核触发。其中 ETF 分红、指数估值及两张股东榜仍是实验态，晋级须有实际写时规则。穷举守卫从 `Dataset` 枚举核出 48 项，34 项有启用的写时规则，14 项有等效约束，未覆盖为 0。 [目录登记](/Users/chevy/Desktop/code/ditto/packages/data/src/ditto_data/catalog/metadata.py:809) · [48 项覆盖核查](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/worktrees/ditto-local-107-review/.cache/local-107-t3-coverage/coverage-register.log)
- **完成凭据**。等效约束使用独立快照身份和 `equivalent_constraints` 凭据，检查层级为空，旧快照保持原身份。隔离 Tushare 样本从 SQLite 写入、重复请求、DQ 批次到 EOD 完成核对，旧快照附加等效结果不能通过持久证据核验。两张股东榜跨日核验相同披露时按已验证行记账。合法零披露保留提交时的校验和，同日跳过可还原零增量凭据，无规则执行时 `passed=null`。仅返回场外 ETF 的名册经适配过滤为 0 行后报 `EMPTY_DATA_UNEXPECTED`，没有完成检查点。行业分类的空值、空串及纯空白代码在首次登记前被拒绝。 [零增量反例](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/worktrees/ditto-local-107-review/.cache/local-107-t3-coverage/sparse-zero-red.log) · [两榜重试反例](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/worktrees/ditto-local-107-review/.cache/local-107-t3-coverage/holder-overlap-red.log) · [最终定向回归](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/worktrees/ditto-local-107-review/.cache/local-107-t3-coverage/final-targeted.log)
- **隔离回归**。候选定向 911 项通过、3 项因缺少 PIT 快照样本跳过。PIT 定向 68 项通过。后端 `task test` 默认集合 18,926 项通过、71 项跳过、0 失败。源码及测试类型检查均为 0 错误、0 警告，43 项导入契约及架构检查通过。首轮全量暴露的旧规则夹具缺字段和运行中代码改名造成的导入失败，均经固定候选复验消除。 [全量](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/worktrees/ditto-local-107-review/.cache/local-107-t3-coverage/backend-c68ccabf2.log) · [PIT](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/worktrees/ditto-local-107-review/.cache/local-107-t3-coverage/pit-c68ccabf2.log) · [类型](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/worktrees/ditto-local-107-review/.cache/local-107-t3-coverage/final-type.log) · [架构](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/worktrees/ditto-local-107-review/.cache/local-107-t3-coverage/final-architecture.log)
- **标准复审**。零增量凭据持久化及读回、两张股东榜相同披露重试、未知数据集名三个发现均在固定候选复验通过。
- **规格复审**。无规则的稀疏零增量状态、ETF 名册过滤全空、行业空代码三个发现均在固定候选复验通过。
- **正式边界**。本轮采集与测试使用隔离状态根和模拟供应商响应，正式 Web/API、Prefect 和正式数据保持现状。写后逐日有效行、适用分母及正式历史覆盖影响仍按票面后续验收。

## 2026-11-29 本地合并与当前进度

本地 `main` 从 `5855290b1` 快进到代码候选 `c68ccabf2`，纳入 local-107 的正式入口、修补异常隔离与晨窗日期、T2 因子链和 T3 DQ 机制。合并时 15 份既有未提交文档字节一致，`origin/main` 仍为 `5855290b1`。同一代码候选补跑 Web 质量门，2,288 项通过，行覆盖率 89.18%。OpenAPI 严格检查、合并基线兼容、4 项一致性用例及 cohort 策略通过，发布标签基线因无可达发布标签标为无基线。 [合并核验](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/worktrees/ditto-local-107-review/.cache/local-107-merge/code-merge-verification.json) · [Web](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/worktrees/ditto-local-107-review/.cache/local-107-merge/web-quality-c68ccabf2.log) · [契约](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/worktrees/ditto-local-107-review/.cache/local-107-merge/contract-c68ccabf2.log)

### T3 存量覆盖与处置

2026-11-29 20:07（北京时间）的正式元数据通过单次只读事务冻结。`5855290b1` 与 `c68ccabf2` 在同一份数据上运行 `completed_covering_snapshot`，按 Tushare 市场请求区间逐日核对。日历行用于区分开市与休市。 [输入清单](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/worktrees/ditto-local-107-review/.cache/local-107-merge/coverage-input-manifest.json) · [逐日影响及处置](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/worktrees/ditto-local-107-review/.cache/local-107-merge/coverage-impact.json)

| 数据集 | 旧覆盖日 | 新覆盖日 | 失去完成判定 |
| --- | ---: | ---: | --- |
| `calendar` | 5,539 | 5,539 | 0 |
| `etf_basic` | 27 | 27 | 0 |
| `margin_trading` | 4,139 | 2,369 | 1,770 个日历日，其中 1,249 个开市日、521 个休市日 |

近五个开市日只影响 11 月 27 日的零行记录。保留供应商原观察及原截止，未来经授权按近窗定点重取并读回同日完成凭据。历史 1,248 个开市日在 65 份校验和、行数及 schema 均核验通过的原件中都有当日行，归为旧区间凭据待逐日核验。实际用途需要时，逐日核有效行、适用分母和规范写入绑定；经授权再追加新凭据，保留原观察时刻及原截止。仍缺证明的日期单独列为审计缺口，521 个休市日退出必需交易日范围，历史债留在夜链近窗之外。 [保留载荷核验](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/worktrees/ditto-local-107-review/.cache/local-107-merge/margin-range-payload-audit.json)

合并后正式 Web/API 仍自报 `6ced83306` 且契约身份相同，Prefect 的 `4200` 仍无监听。本轮正式数据访问为只读取证。正式 API 的配置根仍为主检出，默认 DQ 规则文件已随本地源码合并更新。正式摄取验收须核实际领取版本和加载的规则。

### 待办与验收条件

| 工作 | 当前进度与完成条件 |
| --- | --- |
| P0 · T3 DQ 正式验证 | 代码、隔离回归和存量影响核对完成。待授权候选进入正式摄取并实际领取，核逐日有效行与适用分母、两融原观察与完成凭据、合法空事件以及 DQ 状态的正式读回。参考表空载荷声明及适配过滤计数补齐沿 T10。 |
| P0 · 自然发布、修补与 T13 晨窗 | 单日异常隔离、近窗预算及下一开市日归属已有实现或隔离证据。待新候选自然跑出自动发布连续 3 个交易日、晨窗 3 个交易日及按用途和硬截止独立的 5 个交易日，核实际领取、原截止、限流、后补及下游读回。收口提前启动和 FRED 次晨故障按专项证据核销。 |
| P0 · T4 告警 | 待通知预检、传输与幂等回执验证，并在获准的 SMTP 凭据和收件人下确认一次真实到件和恢复。T3 正式验收仍是启用前置。 |
| P1 · 覆盖和复发治理 | 待按 T5、T7–T10、T14 完成已存待验和未尝试分诊、缺口普查、ETF 身份及份额分母与分页、参考表空载荷、复权及 Fuyao 下钻、来源总览归因与接入守卫。台账迁移和历史证据升级保留 T6、T16 的触发及授权。 |
| P1 · 实际用途与性能 | 已有短窗预检、正式 T2 保存读回和样本对账。待正式 UI 完成成功的 A 股价格回测、两财务表值级资格与适格短窗回放、ETF 事件回放及错误恢复。首页和系统页连到同版资格，补长窗首个缺口、冷暖装载及自然写入重叠实测。按各自前置条件验收资金画像、次日建议、Paper EOD 和 Manual 对账。 |
| 按用途触发及整版签收 | 因子门补齐 T12 剩余金标与截面限制，有实际消费者再验自动因子同版对拍。严格历史、NAV、替代来源和故障域恢复沿原触发。待候选的正式自然与用途证据齐备后核销 47 项、四场景和本人签收。 |

## 2026-11-29 T3 两融逐日完成凭据

- **代码候选**为 `61019c4a0724fe153a4c8b5349155b6e76da392c`，在 `af511bd0d` 上从隔离分支 `codex/local-107-next` 续做。日更和分块共用市场完成规则。凭据绑定实际请求、逐日写入行数和沪深两市覆盖，北交所有记录时一并披露。逐证券完整率等待具备日期效力的两融名册，实际规模仍按晨窗专项逐日核验。
- **拒绝与恢复**覆盖供应商零行、沪市单边、无法解析的深市身份、供应商重复行和同键异值。批次部分应答留存供应商载荷并维持原规范值。确定性身份和行级校验先于写入意图，未知写入结果维持阻断。单日补齐可以取得新完成凭据，09:16 恢复继续保留 09:15 的判定。首页对旧晨窗证据显示待核验，既有原截止回执按原件追溯。 [定向回归](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/worktrees/ditto-local-107-review/.cache/local-107-next/prewrite-recheck.log) · [候选 PIT 回归](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/worktrees/ditto-local-107-review/.cache/local-107-next/pit-reviewed.log)
- **双轴复审**在固定提交上复验。标准轴闭合部分应答覆盖规范值、分块阻挡单日恢复、写前校验留下意图和混合快照身份问题。规格轴闭合分块吞重复行和旧晨窗显示问题。
- **验证**在固定候选上运行后端 `task test`，18,934 通过、71 跳过。此前首轮出现一次 Typer `I/O operation on closed file`，基线和候选的该文件各 5 项复验通过。Web 质量门 2,289 项通过，行覆盖率 89.19%。本批契约无生成差异，严格检查和预期的 4 项一致性用例通过。 [后端全量](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/worktrees/ditto-local-107-review/.cache/local-107-next/backend-reviewed-full.log) · [Web 质量门](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/worktrees/ditto-local-107-review/.cache/local-107-next/web-quality-final.log) · [契约](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/worktrees/ditto-local-107-review/.cache/local-107-next/contract-final.log)
- **系统回归**在固定候选上通过全部 121 项隔离 Chromium 用例。最后一次源码和测试类型检查均为 0 错误、0 警告，架构保留 43 项导入契约。 [Chromium 全量](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/worktrees/ditto-local-107-live/.cache/local-107-live/system-e2e.log) · [类型](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/worktrees/ditto-local-107-review/.cache/local-107-next/type-final-61019c4.log) · [架构](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/worktrees/ditto-local-107-live/.cache/local-107-live/architecture-final.log)

### 旧回执影响与处置

同一份北京时间 20:07 冻结的正式元数据上，日历 5,539 日、ETF 名册 27 日的覆盖计数一致。两融旧判定覆盖 2,369 个开市日，均缺新版逐日写入及市场范围凭据。最近五个开市日中，11 月 23–26 日原凭据受到影响，11 月 27 日仍只有零行观察。逐证券核对 11 月 23–26 日，每日 4,492 条留存应答均与实际规范值及下一开市日可知日期相符，其中沪市 2,019、深市 2,119、北交所 354 条。该轮为只读核验。 [覆盖差异](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/worktrees/ditto-local-107-review/.cache/local-107-next/coverage-impact.json) · [近窗规范行对账](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/worktrees/ditto-local-107-review/.cache/local-107-next/near-window-canonical-audit.json)

近窗保留原回执，按恢复后的既定范围再核当日完成。11 月 27 日的原晨窗仍归 11 月 30 日 09:15。其余 2,365 个开市日的旧原件保持可审计，存在实际用途时沿 T16 核证或追加凭据，夜链沿原近五交易日预算运行。

使用 11 月 26 日留存原件在候选的隔离 SQLite 和实际摄取入口复放，写入 4,492 行并取得新版逐日凭据，来源健康为 `fresh`。可知日为 11 月 27 日，重复摄取跳过。 [真实原件隔离复放](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/worktrees/ditto-local-107-live/.cache/local-107-live/isolated-real-margin.json)

### 正式切换与排程恢复

- **正式 Web/API**按用户当次授权于北京时间 21:09:31 完成切换。旧 API 关闭时遥测重试超过首轮 30 秒等待，原监听退出后启动新候选。正式 `127.0.0.1:5173` 指向 `127.0.0.1:18059`，CORS、就绪和同制品身份读回通过。API 与 worker 使用正式 `data` 状态根，从固定候选加载配置及规则，A 股和 ETF 规范指针及版本原件通过核对。 [切换回执](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/worktrees/ditto-local-107-live/.cache/local-107-live/formal-web-api.json) · [状态根及规范版本读回](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/worktrees/ditto-local-107-live/.cache/local-107-live/formal-state-readback.json)
- **正式浏览器**从原 URL 读回 11 月 29 日首页、系统页 48 项来源健康及原动量 v2 报告 `b1608d5f…`，报告身份与原保存回执相符。 [浏览器读回](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/worktrees/ditto-local-107-live/.cache/local-107-live/formal-chromium.json)
- **正式 Prefect**用原数据库恢复 `4200`，13 条部署显式绑定 `61019c4a0`，10 条原 cron 的参数、时区和启用状态逐项对账。11 月 29 日 02:00 修补及 07:30 的两条逾期排程保留原 ID，状态记为 `Cancelled` 并附停机错过说明。Worker `ditto-data-1` 发出新心跳，池为 `READY`，实际领取的休市探针在 21:10:37 完成。 [部署读回](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/worktrees/ditto-local-107-live/.cache/local-107-live/prefect-deployments.json) · [错过的原排程](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/worktrees/ditto-local-107-live/.cache/local-107-live/prefect-missed-schedules.json) · [实际领取](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/worktrees/ditto-local-107-live/.cache/local-107-live/prefect-smoke.json)
- **后续硬截止**均为北京时间。11 月 30 日首个 02:00 修补、07:30 复查、08:35 起两融和 09:15 收口、21:55 夜链及 22:45 截止均已按候选排队。需按实际领取和正式源应答完成开市 DQ、三日自然发布及晨窗、分用途五日验收。若从 11 月 30 日起连续达标，收盘五日最早于 12 月 4 日 22:45 和 12 月 5 日 07:30 各自集齐。T4 告警、P1 日用旅程、47 项及本人签收沿原条件推进。 [下一轮自然排程](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/worktrees/ditto-local-107-live/.cache/local-107-live/prefect-next-runs.json)


## 2026-11-29 全票开发复核与隔离补数

### 代码与复核

- T5–T10 增加必需日期未尝试探测、指定键恢复、只读普查和来源缺况展示。写前明确拒绝关闭对应意图。写后凭据缺失时暂停取信旧回执，停滞超过 24 小时的写入须由更新且通过该业务日市场范围校验的完成凭据解除。复核在规范价格写入后、回执登记前中断，旧回执与重试入口均按未完成处理。
- T4 实施凭据读取、21:45 排程预检和夜链终态告警。预检校验工作池心跳、部署轮询、21:55 排队状态及正式 API 版本。失败通知按被通知任务的业务日落证。真实 SMTP 凭据尚缺，仍以 T3 开市验收、587 STARTTLS 和实际到件为启用条件。
- T12 按日保留标注样本数，Rank IC 需要至少三个有限配对。两成员用例继续核对成员、标签、分母和缺行。T18 长窗先验证较短的决策前缀。T19 新的北向响应写入收敛前后及移除行数，多持有者原件仍可读；因子评价复用既有台账的总数，即使列表只显示最近 20 份也可核对保存次数。
- 只读空洞普查在隔离数据上核对 11 月 19、20 日的 ETF 行情及份额，各 2/2 无空洞；空状态根验证拒绝且未新建数据库。固定两日原件的行情均为 1,721 行，份额分别为 1,722、1,723 行。 [定点普查](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/tmp/ditto-107-audit-present.log) · [缺失根反例](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/tmp/ditto-107-audit-missing.log)

### 真实来源隔离证据

| 范围 | 实际结果 |
| --- | --- |
| 11 月 20 日九个原未尝试键 | 商品日线 34、行业映射 7,927、改名 37、ST 历史 6、宏观指标 0 行，均保有真实返回。宏观是合法空观察。期货基础、行业分类、指数权重、北向持股分别按原周期或制度判为该日不适用。 |
| 10 月 13–23 日九个开市日及 11 月 20 日 ETF 复权因子 | 10/10 独立完成，10 月样本 1,695–1,713 行，11 月 20 日 1,722 行。换版保留旧快照及实际旧写入量。 |
| 10 月 28 日 ETF NAV 与 11 月 11 日全球指数 | 2/2，分别取得 10,120 和 125 行。 |
| 9 月 30 日北向持股 | 实际来源归一后候选 5,423 行，同键收敛为 5,422 行，收敛数 1 写入响应凭据。当前证券身份匹配后规范写入 3,952 行。 |
| 11 月 23–27 日两融 | 23–26 日各 4,492 行，4/4 取得市场完成凭据。27 日原观察为零，应等 11 月 30 日 09:15 的原排程收口。 |
| 隔离补采的原始缺口 | 10 月 23 日 ETF 份额在 `fund_share` 原端点为 1,712/1,713。11 月 20 日质押比例原件为空，重取由来源拒绝该端点请求。四个历史公募持仓公告日复采失败。7 月 21 日同批分页收到 `offset` 参数拒绝，后续定点在 10,001 仍有一行，所以未证取尽或统一上限。 |

隔离状态根来自本机正式数据的独立文件副本。补数保留业务日和本次取得时间。原首试、22:45、次晨 07:30 与 09:15 各自按原件核算。 [主批回执](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/worktrees/ditto-local-107-review/.cache/local-107-repair/gateway-rehearsal.jsonl) · [额外缺口](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/worktrees/ditto-local-107-review/.cache/local-107-repair/extra-gaps.jsonl) · [定点份额](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/worktrees/ditto-local-107-review/.cache/local-107-repair/target-share.log)

### 用途资格和性能

- A 股固定版 `61b9f67e…` 上，财务轮动的 2014–2026 年长窗首次阻断为 2014 年 1 月 2 日，信息截止为 1 月 1 日。可参与分母 2,225，财务共同覆盖 0。隔离首次 5.318 秒、同进程热读 4.970 秒。10 月 27 日至 11 月 26 日短窗通过，首日 5,520/5,530，首次 1.763 秒、热读 1.706 秒。同窗价格动量首次 1.055 秒、热读 0.879 秒。 [固定版本原测](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/worktrees/ditto-local-107-review/.cache/local-107-repair/qualification-benchmark.jsonl)
- 构建对照沿已有同机测量。纯价格 12 表的三次冷构建中位 443.97 秒，单日扩窗 351.68–432.86 秒；含财务 14 表全量测得 488–962.16 秒。上游等待、正式自然写入重叠和真实回测旅程另有各自的证据要求。 [性能与资源实测](../../../research/data-final-review-2026-11-23/08-performance-resource.md)

### 追加隔离复核

- 10 月 23 日 `159902.SZ` 在 Tushare `etf_share_size` 取得精确同日的 7,346.0849 万份。10 月 26 日与 `fund_share` 同证券、同业务日、同单位及同值。隔离状态分别完成单证券追加和市场范围重验。已存 1,714 只，其中行情分母 1,713/1,713；原市场首试时间保留。两个端点的原始观察链接可由相应快照读回。 [同日取数对照](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/tmp/ditto-107-etf-share-size-probe.jsonl) · [隔离回执](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/worktrees/ditto-local-107-next-live/.cache/local-107-live/rehearsal-etf-share.json) · [Tushare ETF 份额契约](https://tushare.pro/document/2?doc_id=408)
- 完整后端回归拦下 2024 年 1 月 2 日 `fund_adj` 的 `161022!1.SZ` 和 `501049!1.SH`。用实际取数和发行人资料确认两个定点别名对应已知非 ETF。其余未辨识证券继续留待核实。同日真实端点、三个分类反例及历史摄取合计 78 项通过。 [富国创业板指数 LOF 公告](https://static.cninfo.com.cn/finalpage/2024-01-22/1218960527.PDF) · [东方红睿玺上交所公告](https://www.sse.com.cn/disclosure/fund/announcement/c/new/2024-06-13/501049_20240613_NHYS.pdf) · [回归记录](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/tmp/ditto-107-etf-real-alias-tests.log)
- 公募持仓 7 月 21 日、8 月 28 日和 8 月 29 日的已留存 `offset=100000` 页各有 2,000 行。7 月 21 日在继续翻页时触发来源参数拒绝，三个日期均未取得完整市场覆盖。保留页原件，实际使用时可按明确基金和报告期另取窄范围。 [最后留存页](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/tmp/ditto-107-portfolio-last-retained-pages.json) · [Tushare 公募持仓契约](https://tushare.pro/document/2?doc_id=121)
- 全量和串行回归用 2,000 行默认页宽读取股票名册时，同口径先后分别相差 27 和 33 行。按 `stock_basic` 公开的 6,000 行上限重新读取，两次均为 5,925 个不同代码且逐行相同，包含 5,581 个上市和 344 个退市代码。页宽变更沿现有分页契约，保留短页续探和重叠校验。 [真实对拍](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/tmp/ditto-107-stock-basic-page-probe.log) · [Tushare 股票名册契约](https://tushare.pro/document/1?doc_id=25)
- 正式 11 月 24 日原名册快照只归一了 5,898 行。校验原快照关联的 13 个同日响应后找回完整 5,925 个键，同键无冲突，证券集合与 11 月 23、25 日相符。重建文件逐行保留首次原始取得时间和观察 ID，保存本次重建时间及校验和。与 11 月 27 日相比有 114 个名称不同，因此旧版历史重建使用独立文件，现行证券主数据沿最新版本提供。 [历史名册重建](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/worktrees/ditto-local-107-next-live/.cache/local-107-live/stock-basic-2026-11-24-raw-reconstruction.parquet) · [来源与校验回执](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/worktrees/ditto-local-107-next-live/.cache/local-107-live/stock-basic-2026-11-24-raw-reconstruction.json)

## 2026-11-30 全票候选正式切换

### 技术验收

- 正式候选 `7e23d54d800a68a05dbb881028c1197f8fa0c293` 后端 18,994 项通过、59 项跳过，Web 同提交制品构建和跨栈契约通过。依赖 OrbStack 的单项实机测试因本机 Docker daemon 不可用单列，前一轮记录保留。 [后端回归](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/tmp/ditto-107-release-7e-backend.log) · [契约](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/tmp/ditto-107-release-7e-contract.log) · [Web 构建](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/tmp/ditto-107-release-7e-web-build.log)
- 前一验证点 `5f1496b69` 的隔离 Chromium 系统旅程 121 项通过，PIT 1,062 项通过，架构约束 43 项通过。两轴复核通过 ETF 分类与证据。至正式提交的源码变化为 Tushare `stock_basic` 页宽及相应测试。 [浏览器系统旅程](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/tmp/ditto-107-final53-system-serial.log) · [PIT](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/tmp/ditto-107-final53-pit.log) · [架构](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/tmp/ditto-107-final53-arch.log)

### 正式运行身份

- 北京时间 00:31:46，正式 Web/API 报同一候选与契约。正式状态根仍读取工作站 `data`，读回 A 股与 ETF 规范指针与切换前一致。上一候选及其制品可供回退。 [切换回执](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/worktrees/ditto-local-107-next-live/.cache/local-107-live/formal-web-api.json) · [状态根与指针](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/worktrees/ditto-local-107-next-live/.cache/local-107-live/formal-state-readback.json)
- Prefect 13 条部署绑定完整提交，按原参数、时区和启用状态逐项核对 10 条 cron。`ditto-data-1` 的新心跳通过，工作池 `READY`。11 月 30 日 02:00、07:30、08:35 至 09:15 和 21:55、22:45 原排程已生成准确版本的候选运行。 [部署读回](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/worktrees/ditto-local-107-next-live/.cache/local-107-live/prefect-deployments.json) · [排程与心跳](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/worktrees/ditto-local-107-next-live/.cache/local-107-live/prefect-next-runs.json)
- 正式 Chromium 读回首页 11 月 27 日及系统页默认业务日。来源报告共 48 项，43 项新鲜、2 项过期、2 项缺失、1 项不适用。系统页首读 1.356 秒，五次重载 p95 为 0.353 秒，旧因子报告 `b1608d5f…` 重开通过。 [正式浏览器回执](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/worktrees/ditto-local-107-next-live/.cache/local-107-live/formal-chromium.json)

### 正式定点补数与读回

- 北京时间 00:32 至 00:44 串行补齐 22 个业务键。10 个 ETF 复权日期、4 个两融日、11 月 20 日的 5 个待观察键、10 月 28 日 ETF 净值、11 月 11 日全球指数及 10 月 23 日 ETF 份额均已核证。已有首试时间逐项保持。11 月 20 日四个不适用键由正式读侧给出周期或制度依据。 [21 键回执](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/worktrees/ditto-local-107-next-live/.cache/local-107-live/formal-recovery.jsonl) · [11 月 20 日正式读侧](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/worktrees/ditto-local-107-next-live/.cache/local-107-live/formal-source-health-1120.json)
- 正式 `159902.SZ` 定点追加 7,346.0849 万份。市场补数先逐一校验 1,713 个行情标的的身份，再经摄取流水线提交。已存 1,714 只，实际报价分母为 1,713/1,713。单证券与市场快照分别关联原始端点响应，原市场首试仍为 `2026-10-31T21:31:45.797111`。正式来源总览的同日 ETF 行情、复权和份额均为新鲜。 [份额原件与完成凭据](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/worktrees/ditto-local-107-next-live/.cache/local-107-live/formal-etf-share.json) · [正式总览读回](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/worktrees/ditto-local-107-next-live/.cache/local-107-live/formal-source-health-1023.json)
- 只读普查确认 10 月 23 日的三个 ETF 业务键无空洞，11 月 19–20 日各 2/2。11 月 23–27 日两融覆盖 4/5，只余 11 月 27 日，按 11 月 30 日 09:15 原计划收口。两条规范发布指针仍与切换时一致。质押比例和历史公募持仓保留来源缺证。 [正式空洞普查](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/worktrees/ditto-local-107-next-live/.cache/local-107-live/formal-repair-census.json)
- 11 月 24 日股票名册的旧规范化原件有 5,898 个代码。同日 13 份留存供应商原件可以逐行重建 5,925 个代码。重建保留首次观察标识及时间，用于核对历史差额。11 月 27 日有 114 个名称与该日不同，历史重建单独保存，现有写入口继续用于刷新当前名册。 [重建回执](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/worktrees/ditto-local-107-next-live/.cache/local-107-live/stock-basic-2026-11-24-raw-reconstruction.json) · [逐行重建](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/worktrees/ditto-local-107-next-live/.cache/local-107-live/stock-basic-2026-11-24-raw-reconstruction.parquet)

## 2026-11-30 正式行情及研究预检追查

- 北京时间 01:14:36 切换至 `c8846dc29`。日历只校验和查询时间窗相交的原件，仍拒绝窗内错误。ETF 复权先分开核对 v1、v2 的快照身份和载荷，再考虑缺行及修订。其他不兼容版本、不同字段类型，以及更新覆盖却遗漏标的仍拒绝。正式数据只读完成 3 个标的的原价、日周月复权共 12 次查询。 [切换回执](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/worktrees/ditto-local-107-calendar-live/.cache/local-107-live/formal-web-api.json) · [实际行情查询](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/tmp/ditto-107-chart-readonly-candidate.log)
- 同批正式 Chromium 在并行行情读取时测得系统页首读 13.214 秒，五次重载 p95 为 0.397 秒，48 项来源报告和旧因子报告读回正确。全年行情的时间解析、来源范围校验及证券映射随后改为按唯一值处理。用同一固定信息时点，分别从 `c8846dc29` 和 `0581825e4` 只读正式数据，贵州茅台全年请求为 26.429 秒和 3.464 秒，241 根 K 线、日历、来源和完整返回哈希相同。 [浏览器原始测量](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/worktrees/ditto-local-107-calendar-live/.cache/local-107-live/formal-chromium.json) · [性能剖析](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/tmp/ditto-107-chart-profile-before.log) · [同口径对拍](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/tmp/ditto-107-chart-vectorized-paired.log)
- 研究表单曾在日期未填写时查询整段财务历史，实际同时发出的查询使指定区间请求触及浏览器 10 秒超时。表单现在以已填且有序的起止日核资格，按该次返回展示具名发布和分母，提交固定同一版本。正式只读预查中，财务长窗首个缺证日为 2014-01-02，财务共同覆盖 0/2,225；10 月 27 日的适格短窗首日为 5,520/5,530。ETF 趋势策略自 11 月 16 日至 27 日通过当前窄池执行资格。三条策略各自仍需实际提交、重开和导出。

### 最终候选与开市前读回

- 北京时间 01:45:46，正式 Web 与 API 读回完整提交 `4aaa81dd777ca8db25baf44b9da94424a95c5d6e` 和完全相同的 OpenAPI 指纹。A 股及 ETF 的两条规范指针、正式数据根及两融 DQ 规则读回通过。第一次切换发现 Web 静态制品尚未复制至发布目录，原 API 继续服务，原 Prefect worker 恢复。补齐制品并将校验移到停 worker 之前后，重试成功。 [首次切换原件](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/worktrees/ditto-local-107-final-live/.cache/local-107-live/cohort-cutover.log) · [正式身份及状态根](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/worktrees/ditto-local-107-final-live/.cache/local-107-live/formal-state-readback.json)
- Prefect 的 13 条部署和 10 条启用排程逐项读回，worker `ditto-data-1` 有新心跳，工作池为 READY。第一轮 02:00、07:30、08:35 至 09:15、21:55 及 22:45 继续按原计划，领取和终态采集沿该版本。 [部署读回](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/worktrees/ditto-local-107-final-live/.cache/local-107-live/prefect-deployments.json) · [排程与心跳](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/worktrees/ditto-local-107-final-live/.cache/local-107-live/prefect-next-runs.json)
- 正式候选后端全量 19,001 项通过、59 项跳过。OrbStack 实机项因本机 Docker daemon 不可用单列。Web 2,289 项通过，正式候选跨栈契约、制品构建和 43 项架构约束通过，实际运行同候选的 5 条隔离历史回测与财务披露旅程。补充回归验证旧表单会发送无日期查询，新表单的 6 项定向测试通过。 [后端](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/tmp/ditto-107-release-4aaa-backend.log) · [Web](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/tmp/ditto-107-research-form-focused.log) · [契约](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/tmp/ditto-107-release-4aaa-contract.log) · [架构](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/tmp/ditto-107-release-4aaa-arch.log) · [制品](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/tmp/ditto-107-release-4aaa-web-build.log) · [隔离 Chromium](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/tmp/ditto-107-release-4aaa-system-research.log) · [定向回归](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/tmp/ditto-107-research-form-strong-green.log)
- 正式系统页读取 11 月 27 日的全部 48 项来源报告，首读 1.796 秒，五次重载 p95 为 0.528 秒。旧 T2 因子报告可重开。贵州茅台与沪深 300 ETF 的默认一年窗口分别在 4.256 秒和 3.301 秒取得响应。固定 10 月 27 日至 11 月 27 日的窗口均为原始日频 24 根、前复权日频 24 根、周频 5 根、月频 2 根。前复权与原始末日收盘一致，两个正式 CSV 已对拍来源及截止。 [工作台 Chromium](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/worktrees/ditto-local-107-final-live/.cache/local-107-live/formal-chromium.json) · [正式行情和 CSV 回执](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/worktrees/ditto-local-107-final-live/.cache/local-107-live/formal-fixed-chart.json)
- 正式 Chromium 预检合格的三条策略为 A 股价格动量、A 股选股轮动财务短窗和 ETF 趋势追踪。回测表单于 5.021 秒呈现 2014-01-02 的财务缺证分母，修正为合格短窗后可提交。三条仍等实跑的保存、读回及导出；告警启用仍须 T3 正式验证及受控 SMTP 凭据真实到件。 [正式回测预检](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/worktrees/ditto-local-107-final-live/.cache/local-107-live/first-research-preflight.jsonl) · [SMTP 前置](local-092.md)
- 11 月 27 日公募持仓原为未尝试。隔离取数和正式重取均得到该公告日的合法空观察。正式首次观察时间为北京时间 01:53:31，原始来源和逐日回执可查。已核证正式补采累计 23 个业务键。11 月 27 日来源总览更新为 44 项新鲜、2 项过期、1 项缺失、1 项不适用。过期项为份额和两融，缺失项为质押比例。历史持仓的分页缺证继续沿用途窗口核验。 [当日公募持仓补证](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/worktrees/ditto-local-107-final-live/.cache/local-107-live/portfolio-2026-11-27-formal.json)

### 02:00 原排程与恢复范围

- 原排程 `daily-repair-prod` 在北京时间 02:00:04 启动、02:01:54 结束。实际解释器、Prefect 部署及任务事件均为 `4aaa81dd7`。重试、迟发刷新和空洞三阶段各自落证，退出前写出汇总。64 次 Tushare 请求有完整调用区间，记录为零次限流和超时，本次实测峰值并发为一。 [自然任务终态和阶段原件](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/worktrees/ditto-local-107-final-live/.cache/local-107-live/natural-0200-terminal.json) · [实际进程](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/worktrees/ditto-local-107-final-live/.cache/local-107-live/natural-0200-process-identity.json)
- 同次自然运行写齐 11 月 27 日 ETF 份额 1,744 行，保留 11 月 27 日 21:55:41 原首试。11 月 27 日两融再次留空观察，待 09:15 原排程。11 月 27 日两个已有发布实际复核通过，原发布时间及两条当前指针读回一致。修补运行中的正式 Chromium 首读 0.448 秒，五次重载 p95 为 0.312 秒。 [11 月 27 日发布和原截止读回](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/worktrees/ditto-local-107-final-live/.cache/local-107-live/natural-0200-readiness-2026-11-27.json) · [重叠计时](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/worktrees/ditto-local-107-final-live/.cache/local-107-live/formal-chromium-during-repair.json) · [重叠任务区间](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/worktrees/ditto-local-107-final-live/.cache/local-107-live/formal-chromium-during-repair-window.json)
- 原任务终态为 FAILED，阻断对象为 11 月 19 日旧会话，原因是 ETF 范围缺同日发布回执。该日只有已登记的 A 股制品，11 月 20 日和现行 ETF 版本的通过日期各自保留。11 月 19 日的真实行情及份额此前已齐，历史回执保持可查。近五日问题由修补任务的实际窗口裁决，独立核验和原截止沿现有入口。 [11 月 19 日原件及历史](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/worktrees/ditto-local-107-final-live/.cache/local-107-live/natural-0200-readiness-2026-11-19.json) · [既有缺回执记录](local-078.md#11-月-22-日正式切换与回退基线)
- `8940a628c` 令 02:00 批次的旧发布复核、未完成回执及缺文件登记复用已算出的五日窗口起点。真实证据副本重放的窗口是 11 月 23–27 日，旧候选将 19 日及 27 日排入队列，新候选处理 27 日，19 日回执哈希一致。范围回归先复现窗外日期使真实修补流程报错，再通过。近窗单日异常继续落证并在汇总后影响任务终态。定向后端 109 项通过。 [实际原件隔离重放](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/tmp/ditto-107-night-window-after.json) · [修复前重放](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/tmp/ditto-107-night-window-before.json) · [定向回归](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/tmp/ditto-107-repair-scope-green.log)

### 近五日数据补证及修补窗口候选切换

- 02:00 的真实摄取另外恢复了 11 月 27 日质押比例 2,267 行。该自然任务结束后的正式定点补采，确认 11 月 23–25 日公募持仓为有原件的合法空观察，11 月 26 日取到 10 条。定点重取 11 月 20 日质押比例 2,266 行，原首试时间保留。11 月 19、20 日两融各 4,491 行，重取后按两市场完成门取得逐日凭据。前后累计定点补证 30 个业务键。 [原排程后的五日数据](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/worktrees/ditto-local-107-final-live/.cache/local-107-live/formal-five-day-gaps-after-0200.json) · [公募持仓和质押原件](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/worktrees/ditto-local-107-final-live/.cache/local-107-live/portfolio-close-window-and-pledge-1120-formal.json) · [两融逐日凭据](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/worktrees/ditto-local-107-final-live/.cache/local-107-live/margin-1119-1120-formal-recovery.json)
- 11 月 23–26 日各 48 项报告无缺失或过期。11 月 27 日为 46 项新鲜、1 项过期、1 项不适用，过期的是仍待晨窗的两融。11 月 20 日的 ETF 参考配置最近留存于 11 月 12 日，超出当时 168 小时 SLA，保留当时的过期状态。早期公募持仓供应商分页未取尽和 11 月 19 日 ETF 历史发布缺回执仍登记。 [近窗读回](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/worktrees/ditto-local-107-final-live/.cache/local-107-live/formal-recent-gaps-after-portfolio-recovery.json)
- 北京时间 02:21:11，正式 Web/API 切到 `8940a628c909573e381dc090e8501f505ba8f105`，13 条 Prefect 部署和 10 条原排程读回通过，双范围规范指针读回相同。该候选后端全量 19,002 项通过、59 项跳过，跨栈契约、Web 构建和 43 项架构约束通过。当天 07:30、08:35 至 09:15、21:55 与 22:45 按原时钟，修补变更对应的下一次 02:00 原排程为 12 月 1 日。 [正式身份与指针](/Users/chevy/Desktop/code/ditto-local-107-repair-live/.cache/local-107-live/formal-state-readback.json) · [原排程读回](/Users/chevy/Desktop/code/ditto-local-107-repair-live/.cache/local-107-live/prefect-next-runs.json) · [全量回归](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/tmp/ditto-107-release-8940-backend.log) · [契约](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/tmp/ditto-107-release-8940-contract.log) · [Web](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/tmp/ditto-107-release-8940-web-build.log) · [架构](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/tmp/ditto-107-release-8940-arch.log)
- 同一候选正式 Chromium 再验首页、48 项来源报告、旧因子、A 股与 ETF 原始及复权图表和两个 CSV。系统页首读 0.901 秒、五次重载 p95 为 0.262 秒。三条正式研究预检再次通过，其中历史财务缺证在 3.521 秒内显示原分母并可恢复到合格短窗。 [工作台](/Users/chevy/Desktop/code/ditto-local-107-repair-live/.cache/local-107-live/formal-chromium.json) · [行情和 CSV](/Users/chevy/Desktop/code/ditto-local-107-repair-live/.cache/local-107-live/formal-fixed-chart.json) · [研究预检](/Users/chevy/Desktop/code/ditto-local-107-repair-live/.cache/local-107-live/first-research-preflight.jsonl)
- 北京时间 05:58，11 月 19 日正式补得质押比例 2,263 行，并留存公募持仓的合法空观察。质押比例保留原来的零行首试及首次时间。该日来源报告现为 46 项新鲜、1 项过期、1 项不适用，过期项为 ETF 参考配置。核到配置原件相邻两次真实观察是 11 月 12 日和 21 日，19、20 日仍按当时最近观察记录。定点补证累计 32 个业务键。 [11 月 19 日正式回执](/Users/chevy/Desktop/code/ditto-local-107-repair-live/.cache/local-107-live/nov19-extra-formal.json)
- 北京时间 06:03，工作站至 QQ SMTP 的 587 端口握手通过，协商 TLS 1.3。06:31，正式配置组合从 macOS 钥匙串读到凭据。正式收件人依票面在 T3 正式验证和实际送达后启用。此处记录传输握手和凭据读取。 [SMTP 传输预检](/Users/chevy/Desktop/code/ditto-local-107-repair-live/.cache/local-107-live/smtp-587-transport-preflight.json) · [钥匙串读回状态](/Users/chevy/Desktop/code/ditto-local-107-repair-live/.cache/local-107-live/smtp-keychain-config-preflight.json)
## 2026-11-30 遗留数据根因与补写

- **11 月 19 日 ETF 发布。** 当日行情 1,721 行及份额 1,722 行有原件。当时只有 A 股精确版，后续常规发布只前推，无法给旧日追加 ETF。候选 `dee4d2424` 用 11 月 2 日起的现行 ETF 执行范围重建到 11 月 19 日，经正式 ETF 策略预检及对象核验，07:19:10 登记 ETF 版 `a7a3097e5f6ec2ca43873d613616a45becb453a9d1c166629352d6050a1a2942`。原 A 股精确版与发布时间保留，正式两条当前指针及七份历史截止文件逐字节对照一致。隔离重放还覆盖资格失败回滚、旧代码身份拒绝、重试和原回执读回。 [正式登记及前后对拍](/Users/chevy/Desktop/code/ditto-local-107-repair-live/.cache/local-107-live/archive-etf-1119-formal.json) · [正式读回](/Users/chevy/Desktop/code/ditto-local-107-repair-live/.cache/local-107-live/formal-archive-and-config-readback.json)
- **ETF 参考声明。** 维护者配置只支持 `config` 源。此前夜链把统一的 Tushare 来源传给这项，按旧设计跳过，11 月 12 日至 21 日之间没有新观察。11 月 19 日和 20 日的历史报表保留过期。11 月 30 日 07:02 正式重读 123 条声明，当日来源总览读回新鲜。后续沿原 T0 排程按 `config` 路由，ETF 名册任务完成后读取声明，旧业务日补跑不附加今天的观察。 [正式配置快照](/Users/chevy/Desktop/code/ditto-local-107-repair-live/.cache/local-107-live/nov19-av-archive-inputs-after.json) · [Prefect 任务依赖文档](https://www.prefect.io/docs/v3/how-to-guides/workflows/run-work-concurrently)
- **公募持仓的 35 个历史公告日。** 台账中 9 个源请求失败，26 个是分块失败后的待修补日。真实网关接受 `offset=100000` 的完整 2,000 行，`100001` 和 `102000` 返回 50101。7 月 21 日已存前 102,000 个不同值全在 65 组隔离重取中，按现取名册共核到 145,915 行和 13,301 个持有人，找回 43,915 行。正式回补使用场内外、三种存续状态的现取名册与本机留存旧基金名册的并集。每组核完末页、持有人、公告日以及原来已经读到的值，再提交完成证据。Tushare 专页公布公告日、报告期、基金及持仓证券筛选，未声明这个偏移上限和逗号组合行为。社区项目逐基金拆请求，官方仓库也有其他接口在全局分页遗漏的实报。512 码组大小来自本机正式网关的三页对拍。 [真实大页探测](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/tmp/ditto-107-provider-root-probe.log) · [整日隔离对照](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/tmp/ditto-107-portfolio-whole-date.log) · [官方持仓接口](https://tushare.pro/document/2?doc_id=121) · [官方基金名册](https://tushare.pro/document/1?doc_id=19) · [社区基金接口实现](https://github.com/buuzzy/tushare_MCP) · [社区分页问题实报](https://github.com/waditu/tushare/issues/1901)
- **严格长窗财务。** 首个决策日 2014-01-02 的共同覆盖为 0/2,225。正式版本的利润表可用证据始于 2025-08-24，资产负债表始于 2026-10-20。官方 `income` 将报告期与实际公告日分开，`income_vip` 可按季度取全市场。历史严格资格仍需逐证券核首次公告、修订链、会计单位和当时成员，并以原件集合重新算共同覆盖。已找到贵州茅台 2013 年三季报原件，可用于先校验单证券字段、公告时点与报告版本。11 月 19 日自由流通股本原为不含该字段的 v1 快照，07:02 真实重取 5,573 行取得 v2。该次观察按新时间登记。 [官方利润表接口](https://tushare.pro/document/2?doc_id=33) · [官方资产负债表接口](https://tushare.pro/document/2?doc_id=36) · [贵州茅台 2013 年三季报原件](https://static.cninfo.com.cn/finalpage/2013-10-16/63160113.PDF) · [正式补写前后](/Users/chevy/Desktop/code/ditto-local-107-repair-live/.cache/local-107-live/nov19-av-archive-inputs-after.json)
- **510210、512100 历史折算。** 07:01 重新请求了两标的的事件前后 `fund_adj`。其变化率仍为 5.024 和 0.3622，符合除权参考价的价格口径。公告及份额序列分别证明 5.0 和 0.36555 的持有人份额比例。现行执行约束要求对拍两者，继续沿 ADR 0016 等供应商更正并复核净值锚和碎份处理。 [本次复查](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/tmp/ditto-107-provider-root-probe.log) · [公告、份额和除权裁决](../../../adr/0016-etf-conversion-source-conflict-adjudication.md)
- **持仓证据范围。** 本方案登记已核验的持有人名册及日期，范围回执含代码数和名册 SHA-256。原始分组请求及偏移拒绝诊断可追溯。现取名册 32,888 个，本机留存 33,099 个，历史全市场分母仍需独立证据。追加的名册回执拥有独立身份，市场完成日志及游标保持原结果。
- **7 月 21 日正式持仓补证。** `028b68c3d` 在 11 月 30 日 08:00:25 用 33,099 个名册身份提交分区 COMPLETE，登记 145,915 行、251 份源观察。原市场首试为 10 月 6 日 14:05:43，本次前后账本均为 FAIL、6 次。以基金 023407.OF 读回，当日公告在 7 月 20 日截止为 0 行，7 月 21 日截止为 15 行。本次分区提交后的全市场 PIT 重算遇到磁盘空间不足。空间恢复后单独读回已完成的分区，新增回归核实名册补采无须进入这一步全市场重算。 [正式快照与相邻截止读回](/Users/chevy/Desktop/code/ditto-local-107-repair-live/.cache/local-107-live/portfolio-formal-pit-readback.json)
- **剩余 34 个公告日的同口径对照。** 逐日请求 `ann_date`，33 个公告日在偏移 100,000 返回完整的 2,000 行，100,001 返回 50101。4 月 1 日在首项和高偏移均成功返回空，先前留存的当季 42,280 行中最早公告日也为 4 月 9 日。08:44 该日按正常摄取入口完成正式空观察并留原尚未完成的首试时点，市场日志转为 SUCCESS、0 行。33 个受偏移限制的日期继续按名册范围补采。 [34 日实际请求与响应摘要](/Users/chevy/Desktop/code/ditto-local-107-repair-live/.cache/local-107-live/portfolio-gap-source-census.jsonl) · [4 月 1 日正式补证](/Users/chevy/Desktop/code/ditto-local-107-repair-live/.cache/local-107-live/portfolio-formal-historical-repair.jsonl)
- **半年报页宽。** 8 月 31 日的补采在 09:30 已取 32 组、301 个名册页面。加大页宽的实际请求分别返回 4,000 与 6,000 行。两个 6,000 行连续页在市场和 512 码名册范围各核 12,000 行，和既有 2,000 行分页逐行与顺序一致。公募持仓默认页宽采用本次实测值 6,000，继续用已有短页探针处理源端低上限，偏移拒绝仍走名册范围。 [实际页宽请求](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/worktrees/ditto-local-107-scoped-live/.cache/local-107-live/portfolio-page-size-probe.jsonl) · [市场与名册逐行对拍](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/worktrees/ditto-local-107-scoped-live/.cache/local-107-live/portfolio-page-size-parity.json) · [官方持仓调用](https://tushare.pro/document/2?doc_id=121)
- **旧财报单证券对拍。** 对 `income` 和 `balancesheet` 各请求 `ts_code=600519.SH, period=20130930`，均返回实际公告日 2013-10-16、报告类型 1 和 `update_flag=0`。合并净利润 11,662,175,309.98 元、归母净利润 11,070,194,524.15 元、基本每股收益 10.66 元和归母净资产 38,550,771,227.61 元与发行人原件一致。该对拍证明了选定报告的字段与公开时点。本机是否于 2013 年取得该版，仍按入库原件分别判断。 [源接口对拍](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/tmp/ditto-107-2013-disclosure-sample.log) · [发行人原件](https://static.cninfo.com.cn/finalpage/2013-10-16/63160113.PDF) · [社区报表重复案例](https://github.com/waditu/tushare/issues/1692)
- **旧财报首日源覆盖。** 按相同报告期取 `income_vip` 和 `balancesheet_vip` 的原始分页，分别返回 2,768 和 2,614 行。依据正式候选的当时证券身份、实际公告日、合并报告类型和初始标志过滤，2,225 个候选中两表各有 2,210 个，交集为 2,207 个。上述一只发行人原件已独立对拍。该首日报告期样本用于查找缺口和来源版本，正式长窗共同覆盖仍为 0/2,225。 [首日来源与候选对拍](/Users/chevy/Desktop/code/ditto-local-107-repair-live/.cache/local-107-live/strict-finance-sample/first-decision-census.json)
- **首日剩余 18 只的接口复查。** 38 次单证券及报告期请求均成功。两表各有 3 只旧代码无行，新代码均返回两表；利润表另有 12 只、资产负债表另有 10 只的实际公告日在截止之后，资产负债表另有 2 只只有最新标志。000043 的 2013 年三季报和新代码 001914 的利润、EPS、净资产一致。601628 只返回最新标志，净资产与当年原件逐值一致。600315 的次年 `f_ann_date` 对应会计差错更正，有相邻两份原件，所需利润与 EPS 可从 2013 年报告核出。后续补证沿生效日期绑定证券、逐字段留原报告和修订，取回时间记录为本次。 [接口和原件对拍](/Users/chevy/Desktop/code/ditto-local-107-repair-live/.cache/local-107-live/strict-finance-sample/first-decision-source-root-causes.json) · [旧代码历史的社区实报](https://github.com/waditu/tushare/issues/1117) · [中航地产原件](https://static.cninfo.com.cn/finalpage/2013-10-30/63213956.PDF) · [上海家化更正原件](https://vip.stock.finance.sina.com.cn/corp/view/vCB_AllBulletinDetail.php?id=1543066&stockid=600315)
- **调整前版本的调用。** 对上海家化和迪马股份按单证券、`period=20130930` 显式请求 `report_type=5`，分别取得 2013-10-31 和 2013-10-25 的原始合并报表。迪马股份原 EPS 为 0.043，默认类型 1 的报告实际发布于 2014-10-28，EPS 为 0.11。类型 1 与 5 的 `update_flag` 均为 0。仅传原日 `f_ann_date` 给默认利润表请求仍为空。资产负债表对两个样本传入 1990 年的 `f_ann_date` 时仍返回 2013 年行。因此补证按报告期和所需报告类型请求，在本地按实际公告日、来源和原件比对，保留原版与修订的不同可见时点。 [固定字段和参数实测](/Users/chevy/Desktop/code/ditto-local-107-repair-live/.cache/local-107-live/strict-finance-sample/financial-vintage-call-contract.json) · [官方利润表参数与类型](https://tushare.pro/document/2?doc_id=33) · [官方资产负债表](https://tushare.pro/document/2?doc_id=36)
- **首日已找回缺项对应的 30 份报表。** 用 `income_vip` 和 `balancesheet_vip` 按 2013 年三季度及类型 5 取市场样本，分别读到 28 和 24 行，覆盖原先晚于截止的 12 和 10 项。其余六项经三个证券的日期化代码映射找到，两项最新标志用发行人当年净资产原件对照。首日 2,225 名参与候选对应的该季值现均可定位到来源。用 600565 的两份真实返回做隔离读回，原公告前无值，2014-01-01 读 0.043，到更正公告才读 0.11。正式长窗仍需逐期留存、成员与字段对拍以及实际同版运行。 [逐证券补证及原始请求绑定](/Users/chevy/Desktop/code/ditto-local-107-repair-live/.cache/local-107-live/strict-finance-sample/first-decision-resolved-source-versions.json) · [相邻截止隔离读回](/Users/chevy/Desktop/code/ditto-local-107-repair-live/.cache/local-107-live/strict-finance-sample/original-vs-revision-pit-readback.json)
- **两融调用及晨窗。** `margin_detail(trade_date="20261127")` 按交易日请求，官方单页上限 6,000 行，通常在次日约 08:30 更新，并明确深市和北市周五数据在周一上午更新。由实际行身份和沪深覆盖确认完成，02:00 的零行保持原观察。 [官方两融明细说明](https://tushare.pro/document/2?doc_id=59)

## 2026-11-30 07:30 原排程实跑

- `8940a628c` 的正式 worker 领取收盘复查与 FRED。收盘复查 07:32:20 起跑，07:34:38 完成，适用业务日 11 月 27 日，07:34:28 实际核到双范围已在截止前就绪。11 月 27 日原 22:45 仍为未就绪，11 月 28 日原 07:30 为截止前就绪，本次为后一份复查。FRED 07:32:11 起跑，07:33:20 完成，商品 8 行和宏观合法空观察已落账。 [排程原件、三份收盘回执及 FRED 账本](/Users/chevy/Desktop/code/ditto-local-107-repair-live/.cache/local-107-live/natural-0730-observed.json)
- 08:14 正式进程因实施会话中止而停机。08:20 恢复同一版本的正式 API、Web、Prefect 和单 worker。清理恢复时重复启动的空闲进程前，确认没有运行中或待执行的已领取任务。工作池恢复 READY，13 条部署、10 条有效排程均读回，08:35 至 09:15 四个原任务仍处于 SCHEDULED。 [同版本恢复凭据](/Users/chevy/Desktop/code/ditto-local-107-repair-live/.cache/local-107-live/formal-runtime-resume.json)

## 2026-11-30 两融晨窗

- 正式 `8940a628c` 领取原 08:35 任务，08:35:07 账本仍为待发布。Tushare 留存 2,019 行，全部为沪市，证券集合与 08:33 上交所原件逐一相同。08:34 深交所 11 月 27 日明细只有表头，同一接口 11 月 26 日对照有 2,119 行。正式留存原始部分观察，完成凭据仍待沪深齐到。原夜间和 02:01 的两次零观察及 02:01 的部分市场观察继续可查。 [真实任务及同日逐证券对拍](/Users/chevy/Desktop/code/ditto-local-107-repair-live/.cache/local-107-live/natural-margin-0835-readback.json) · [上交所明细](https://www.sse.com.cn/market/othersdata/margin/detail/) · [深交所明细](https://www.szse.cn/disclosure/margin/margin/index.html) · [社区深交所接口实现](https://github.com/akfamily/akshare/blob/main/akshare/stock/flow/stock_margin_szse.py)
- 08:42 正式 Web/API 切到 `462e00972fb77c2b8b1bd04ae9ae418ae5252851`。两条规范指针及契约指纹逐项读回，13 条部署和 10 条原排程保持原参数和时区。08:50、09:05、09:15 候选以原时刻排队。后端 18,992 项通过、71 项跳过，本机 OrbStack 专项排除，契约、Web 和 43 项架构约束通过。新候选 Chromium 工作台和三条正式研究预检通过。 [候选身份和指针](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/worktrees/ditto-local-107-scoped-live/.cache/local-107-live/formal-state-readback.json) · [部署及原排程](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/worktrees/ditto-local-107-scoped-live/.cache/local-107-live/prefect-next-runs.json) · [后端回归](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/tmp/ditto-107-release-462e-backend.log) · [三条研究预检](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/worktrees/ditto-local-107-scoped-live/.cache/local-107-live/first-research-preflight.jsonl)
- 新候选 `task pit` 通过 1,071 项。正式 Chromium 系统页首读 1.611 秒，五次重载 p95 为 0.215 秒，读回来源健康报告 48 项。08:50 正式排程由新候选解释器实际领取，08:50:08 出具市场未齐回执，同分钟深交所第二次核查仍只有表头。 [PIT 验证](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/tmp/ditto-107-release-462e-pit.log) · [正式 Chromium 读回](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/worktrees/ditto-local-107-scoped-live/.cache/local-107-live/formal-chromium.json) · [08:50 实际受领及终态](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/worktrees/ditto-local-107-scoped-live/.cache/local-107-live/natural-margin-attempts.jsonl) · [深交所时序实测](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/worktrees/ditto-local-107-scoped-live/.cache/local-107-live/szse-margin-timeline.jsonl)
- 09:04:20 深交所官网已返回 11 月 27 日明细 2,119 行。09:05 实际任务和随后真实参数探测的日期请求及同日区间均只有沪市 2,019 行，深市单证券及四个证券组合均返回空，同日沪市证券对照有行。近五个开市日 240 项来源报告只有 11 月 27 日两融仍过期。深交所 11 月 26 日全量 2,119 个代码及现有四字段与正式留存值逐一相同。上交所同口径三字段逐一相同，公开请求的融券余额列为空。若启用官源补充深市，需要独立记录来源和观察时刻，再核多日可靠性和下游用途。 [09:05 实跑](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/worktrees/ditto-local-107-scoped-live/.cache/local-107-live/natural-margin-latest-predeadline.json) · [Tushare 真实传参对照](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/worktrees/ditto-local-107-scoped-live/.cache/local-107-live/margin-provider-call-variants.jsonl) · [交易所字段逐值对拍](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/worktrees/ditto-local-107-scoped-live/.cache/local-107-live/margin-exchange-field-parity.json) · [近五日读回](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/worktrees/ditto-local-107-scoped-live/.cache/local-107-live/five-day-source-health-0908.json)
- Tushare 日期接口于 09:14:40 复查仍只有沪市 2,019 行。09:15 原截止任务由 `462e00972` 实际领取，09:15:05 落 `pending_or_late` 原回执，随后 Prefect 按原规则判失败。该业务日未取得晨窗准时资格，原回执和 08:35、08:50、09:05 的部分市场观察都可读。 [09:15 原排程、状态转换、逐次市场和正式 API 读回](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/worktrees/ditto-local-107-scoped-live/.cache/local-107-live/natural-margin-0915-readback.json)
- 09:20 配置的供应商网关继续只返回沪市，资金画像因此仍显示部分市场。深交所 09:04 的 2,119 行已独立整理为 Parquet，四字段齐全，保留原件哈希及真实观察时刻。正式 Tushare 完成仍依其后续到齐的同日凭据。 [独立官源明细](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/worktrees/ditto-local-107-scoped-live/.cache/local-107-live/szse-margin-2026-11-27-0904-evidence.parquet) · [原件绑定](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/worktrees/ditto-local-107-scoped-live/.cache/local-107-live/szse-margin-2026-11-27-0904-evidence.json)
- 09:44:38 同一 Tushare 日期请求首次读到沪深京共 4,492 行，分别为 2,019、2,119 和 354 行。09:47:54 正式摄取完成全部 4,492 行，原 09:15 回执的哈希和首次观察时间核对一致。正式首页同时读到 09:15 `pending_or_late` 和当前 `late_complete`。11 月 23–27 日来源总览 240 项中，234 项新鲜，6 项不适用。 [正式补写和原回执校验](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/worktrees/ditto-local-107-scoped-live/.cache/local-107-live/late-margin-formal-20261127.json) · [近五日正式读回](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/worktrees/ditto-local-107-scoped-live/.cache/local-107-live/five-day-source-health-after-late-margin.json) · [首页数据读回](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/worktrees/ditto-local-107-holdings-writer/.cache/local-107-live/monday-am-close-readiness.json)
- 复查 11 月 20 日质押比例，正式来源为新鲜，已存 2,266 行。前一次隔离复采按 `SOURCE_AUTH_ERROR` 留证。同口径正式重取已通过，原首试时间仍为 11 月 21 日 10:16:37。按官方 `pledge_stat` 契约用截止日期和 1,000 行页宽；社区的比例与数量对拍问题另属字段口径，当前修复以该日实际快照为准。 [11 月 20 日正式读回](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/worktrees/ditto-local-107-holdings-writer/.cache/local-107-live/pledge-1120-formal-readback.json) · [Tushare 质押接口](https://tushare.pro/document/2?doc_id=110) · [同接口社区实报](https://github.com/waditu/tushare/issues/1241)

## 2026-11-30 公募持仓正式补采与原排程

- 8 月 31 日的名册范围在 09:47:01 完成，已存 1,195,951 行及 786 份原始观察。原市场首试保留 `FAIL`、3 次及原首次时刻。7 月 21 日的 145,915 行与 4 月 1 日的合法零行分别可按原日期读回。截至本次切换，35 个原缺口中 3 个已有正式证据。 [分区与原市场回执](/Users/chevy/Desktop/code/ditto-local-107-repair-live/.cache/local-107-live/portfolio-formal-batch.jsonl) · [逐日回执](/Users/chevy/Desktop/code/ditto-local-107-repair-live/.cache/local-107-live/portfolio-formal-historical-repair.jsonl)
- `ee1591fd2e2a9e3192a7cddd0762986caf45e0a1` 于 09:54 切到正式 Web、API 和 Prefect。后端同提交 18,992 项通过、71 项跳过，OrbStack 实机专项因 Docker daemon 不可用单列。跨栈契约、Web 构建和 43 项架构约束通过。两条规范指针与切换前一致；13 条部署逐一核对，原 10 条排程保留原参数与时区。09:55 的正式 Chromium 系统页首读 1.226 秒，五次重载 p95 为 0.209 秒。 [后端回归](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/tmp/ditto-107-release-ee15-backend.log) · [契约](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/tmp/ditto-107-release-ee15-contract.log) · [正式身份](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/worktrees/ditto-local-107-holdings-writer/.cache/local-107-live/formal-state-readback.json) · [排程与工作池](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/worktrees/ditto-local-107-holdings-writer/.cache/local-107-live/prefect-next-runs.json) · [浏览器](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/worktrees/ditto-local-107-holdings-writer/.cache/local-107-live/formal-chromium.json)
- 09:55 按原摄取入口启动剩余 32 个日期，从 8 月 29 日开始串行写入。先核定该日期的完整名册分区，再依次处理后续日期。运行逐日记录生产提交、原市场状态、完成行数和原始观察数量。 [批量任务启动](/Users/chevy/Desktop/code/ditto-local-107-repair-live/.cache/local-107-live/portfolio-formal-batch-ee15-launchd.log)
- 10:02:31，8 月 29 日的名册范围完成，取到 321,284 行和 194 份原始观察，首试 11 月 2 日 04:33:19 与原市场三次失败均可查。正式取数、校验和落盘合计约 7 分钟。 [该日正式批次回执](/Users/chevy/Desktop/code/ditto-local-107-repair-live/.cache/local-107-live/portfolio-formal-batch.jsonl)
- 8 月 28 日首次重跑保留 11 组成功观察，第 12 组前出现通用 `FETCH_ERROR`。用同一组 512 个代码及公告日复查，获取 2,015 行。4 月 22 日先完成 140,622 行，随后 8 月 28 日以相同名册规则重跑，于 10:21 取得 336,620 行并完成。后续单日实际失败返回非零退出状态，具体取数错误经脱敏留证。8 月 29 日的 `000017.OF` 用相邻截止读回，公告前 0 行、公告日 57 行。 [第 12 组调用](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/worktrees/ditto-local-107-holdings-writer/.cache/local-107-live/portfolio-0828-next-group-probe.jsonl) · [逐日正式回执](/Users/chevy/Desktop/code/ditto-local-107-repair-live/.cache/local-107-live/portfolio-formal-historical-repair.jsonl) · [8 月 29 日 PIT 读回](/Users/chevy/Desktop/code/ditto-local-107-repair-live/.cache/local-107-live/portfolio-0829-formal-pit-readback.json)

## 2026-11-30 正式研究实跑与 ETF 折算接口对拍

- 09:47 在正式 Chromium 提交 A 股价格动量、A 股选股轮动财务短窗和 ETF 趋势追踪。财务长窗先在同一表单拦下 2014-01-02 共同覆盖 `0/2,225`，改回 10 月 27 日至 11 月 26 日的具名合格版本后提交成功。三笔净值序列分别为 23、23、10 行，当时的成交列表首屏分别显示 20、19、4 行。11 月 30 日晚补核完整分页，三笔运行的已平仓交易分别为 65、19、4 笔，逐笔模拟成交为 107、40、7 笔。[分页和报告复核](../../../research/data-review-2026-11-30/investment-check.json)。使用原运行 ID 在提交候选和现行候选重开，逐项比较请求、净值、成交、报告和导出内容，未重复提交。首次脚本将 JSON 对象字段顺序差异计作两个失败，改用结构比较后两候选读回一致，序列顺序也逐项相同。 [原提交与验证记录](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/worktrees/ditto-local-107-scoped-live/.cache/local-107-live/first-research-journeys.jsonl) · [同版重开](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/worktrees/ditto-local-107-scoped-live/.cache/local-107-live/formal-p1-readback.json) · [现行版读回与导出指纹](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/worktrees/ditto-local-107-holdings-writer/.cache/local-107-live/formal-p1-readback.json) · [JSON 对象与数组规范](https://www.rfc-editor.org/rfc/rfc8259.html#section-1)
- 以单证券及日期区间实际取 `fund_nav`、`fund_share`、`fund_daily` 和 `fund_adj`，两个窗口共 8 次调用均返回范围内数据。以折算前后 `adj_nav / unit_nav` 的变化复算出 510210 的 5.0 及 512100 的 0.36555，和公告及份额快照相符；前一交易日收盘价除以复牌参考价分别为 5.02402 和 0.36223，与 `fund_adj` 的 5.024 和 0.3622 相符。复牌参考价 0.999 和 2.711 也分别和公告的折算日净值 0.999、2.7109 按报价精度一致。复牌前收所涉日期、折算净值日、净值公告日及复牌日均单列。可按公告和份额验数量，按独立净值锚验复牌参考价，价格复权继续用价格因子。落地跨事件账本需要先更新 ADR 0016 的验收规则，并实现和验证 512100 的公告上进位。当前长窗执行仍按原裁决阻断。 [八次调用及原件](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/worktrees/ditto-local-107-holdings-writer/.cache/local-107-live/etf-event-source-inputs.json) · [逐项计算与发行人链接](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/worktrees/ditto-local-107-holdings-writer/.cache/local-107-live/etf-event-basis-parity.json) · [官方净值接口](https://tushare.pro/document/2?doc_id=119) · [官方价格复权接口](https://tushare.pro/document/2?doc_id=199) · [512100 上进位公告](https://www.sse.com.cn/disclosure/fund/announcement/c/new/2022-08-24/512100_20220824_1_x5QccCZk.pdf) · [社区价格与总回报口径](https://github.com/rootSunc/CNEquity/blob/main/docs/zh/datasets/query-guide.md)
- `159917.SZ` 用 `fund_basic(ts_code, market="E", status="D")` 取得 2015-08-27 退市日。8 月 24 日到 9 月 1 日的行情、复权、单位净值和份额均只返回 8 月 24、25、26 日，最后收盘 1.770，最后单位净值 1.868，公告日 8 月 27 日。发行人确认 26 日收盘登记、27 日终止上市，符合条件的持有人转入新能源分级基金。9 月 29 日份额以 1.528420590 折算，场内份额再按 1:1 分离为 150357 和 150358。两条原策略的正式跨事件持仓与账户核销仍依实际策略和持仓触发。 [实际五种请求](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/worktrees/ditto-local-107-holdings-writer/.cache/local-107-live/etf-delisting-source-inputs.json) · [官方基金名册参数](https://tushare.pro/document/1?doc_id=19) · [退市与转换公告](https://static.cninfo.com.cn/finalpage/2015-08-26/1201492549.PDF) · [发行人转换结果](https://epaper.stcn.com/paper/zqsb/page/1/2015-09/30/B094/20150930B094_pdf.pdf)
- 在正式固定版对拍 2018-01-02、2018-01-03、2024-01-02 和 2024-01-03，两个年份相邻判断分别是 0/3,097 和 0/5,283，首缺证日与截止按各次请求移动。单请求 4.1–5.2 秒，四个同时开始的压力样本为 18.95–19.33 秒；本次记录并行负载，正式自然写入期间的尾延迟由原排程另取证。 [2018 样本](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/worktrees/ditto-local-107-holdings-writer/.cache/local-107-live/finance-adjacent-2018-01-02.json) · [2024 样本](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/worktrees/ditto-local-107-holdings-writer/.cache/local-107-live/finance-adjacent-2024-01-02.json)

### ETF 退市日期刷新

- `etf_basic(list_status="D")` 有 130 条正式主数据对应行缺退市日期。以 `fund_basic(market="E",status="D")` 的 681 条场内终止记录做精确代码、上市日期和状态关联，129 条有通过校验的生效日。563280 两个源均标记 `D`，退市日期仍为空。发行人确认 11 月 24 日决议生效并自 25 日进入清算，交易所正式摘牌日仍缺证。 [真实对拍](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/worktrees/ditto-local-107-holdings-writer/.cache/local-107-live/etf-exit-sources-census.json) · [官方 ETF 名册](https://tushare.pro/document/2?doc_id=385) · [官方基金名册](https://tushare.pro/document/1?doc_id=19) · [563280 发行人公告](https://wap.fullgoal.com.cn/noticedetails/1106934/index.html)
- 隔离原型将确认日期写入全局主数据后，旧快照的候选结果受到后来退市字段的影响。修正后，常规 ETF 基础名册把日期保存在来源快照。固定候选只用同一选定快照且在查询截止前完成的退市事实，新冻结构建按代码、上市日和输入截止读取原件。份额写入和覆盖核验使用同日行情回执观察截止。报价路径继续加载轻量 ETF 名册。 [原型回执](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/worktrees/ditto-local-107-holdings-writer/.cache/local-107-live/etf-exits-isolated-ingestion.json) · [最终测试](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/tmp/ditto-107-etf-exit-pit-focused.log)
- 10:52 的真实源隔离运行取回 1,873 条 ETF 名册行，关联两种接口的 4 份原始观察，读出 129 个生效日期。使用该份 COMPLETE，159917 在 2015-08-26 可见，2015-08-27 起退出，冻结输入记录同一快照。563280 仍等待摘牌原件。 [正常摄取及两个历史消费入口](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/worktrees/ditto-local-107-holdings-writer/.cache/local-107-live/etf-exits-verified-source-ingestion.json)

- 复审补齐了日期回退的来源记录。最新已完成名册即使缺所有退市日期，仍决定哪些标的可用旧日期，发布记录同时留存这份名册和实际提供日期的旧快照。准备历史时先校验池成员与代码映射，再读取退市日期。第一次候选全量发现两条身份错误优先顺序回归和三个 API 测试替身的完成时间签名差异。最终候选 `c5296667deb1a7dc87d9973c8824e857d2350b2c` 的 55 条定向测试和后端全量 18,996 条均通过，71 条按测试环境条件跳过。OrbStack 专项仍因 Docker daemon 不可用单列。跨栈契约、Web 构建、类型检查、43 项架构约束和隔离 Chromium 的两条退市旅程均通过。 [失败原件](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/tmp/ditto-107-release-etf-exits-backend.log) · [定向复验](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/tmp/ditto-107-etf-exits-legacy-cutoff-green.log) · [最终全量](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/tmp/ditto-107-release-c529-backend.log) · [契约](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/tmp/ditto-107-release-c529-contract.log) · [架构](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/tmp/ditto-107-release-c529-arch.log) · [隔离 Chromium](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/tmp/ditto-107-release-c529-etf-delisting-system.log)

### 159917 真实持有窗口的缺口

- 固定原样例预热起点 2015-06-01、可执行起点 08-20 及终点 08-28，按 `ts_code,start_date,end_date` 逐接口取原件。退市前 62 个深交所开市日，复权与净值各 62 条，行情 61 条。单日行情和 `suspend_d` 在 07-29 均为空，发行人公告确认当日开市起停牌。最后收盘和单位净值分别为 1.770 元和 1.868 元。用 `fund_div(ts_code="159917.SZ")` 获取全部分红公告返回零行，2015 年年度报告确认自成立至终止上市前无分红。 [全窗口原始调用](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/worktrees/ditto-local-107-etf-exit-live/.cache/local-107-live/etf-delisting-holding-window-inputs.json) · [停牌公告](https://epaper.stcn.com/paper/zqsb/page/1/2015-07/29/B050/20150729B050_pdf.pdf) · [官方分红接口](https://tushare.pro/document/2?doc_id=120) · [发行人年度报告](https://static.cninfo.com.cn/finalpage/2016-03-28/1202085488.PDF)
- 6 月 2–5、9、15–19、24、26 日份额无原值。12 次 `fund_share(ts_code,trade_date)` 均无当日行，`etf_share_size` 全窗口为相同的 50 个日期。净值接口 6 月有 21 行，仅 06-30 提供资产净额。按 AKShare 的 `scsj_fund_jjgm` 及首尾日期请求深交所，11 月 27 日对照有 781 行，2015-06-01 和 06-02 的查询均无记录。该公开查询无法补这批 2015 年份额。恢复精确值需逐日的基金管理人或登记结算原始份额档，核对交易日和份单位。 [逐日及替代接口结果](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/worktrees/ditto-local-107-etf-exit-live/.cache/local-107-live/etf-delisting-holding-window-gap-probes.json) · [净资产字段实测](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/worktrees/ditto-local-107-etf-exit-live/.cache/local-107-live/etf-159917-share-and-successor-checks.json) · [深交所原件摘要](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/worktrees/ditto-local-107-etf-exit-live/.cache/local-107-live/szse-etf-shares-historical-pilot.json) · [官方规模接口](https://tushare.pro/document/2?doc_id=408) · [AKShare 调用实现](https://github.com/akfamily/akshare/blob/main/akshare/fund/fund_scale_szse.py)
- 对后继代码单独查询。两个分级份额在 `fund_basic` 中有身份，上市日均为空，2015-09-29 至 10-30 行情也为空。160225 的 LOF 上市日由 `fund_basic` 和深交所披露互证为 2016-07-20。现有隔离退市旅程核持仓保留、按 1.770 元锚估值及无虚构卖出。原定义的实跑仍须验证实际策略持仓、转型份额在各阶段的可处分状态及后续估值。 [后继身份和上市查询](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/worktrees/ditto-local-107-etf-exit-live/.cache/local-107-live/etf-159917-share-and-successor-checks.json) · [份额折算公告](https://epaper.stcn.com/paper/zqsb/page/1/2015-09/30/B094/20150930B094_pdf.pdf) · [深交所 LOF 披露](https://disc.static.szse.cn/disc/disk03/finalpage/2026-08-31/00f676c5-f0c2-4c2e-8d32-e9fc56a9e8fb.PDF)

### 2027 年 ETF 规则边界

- 现行 123 条声明中，13 只 ETF 合计 73 条必需字段在 2027-01-01 到期。生产留存日历把 01-04 记为边界后首个开市日。按现配置和该日历，12-31 有 13/13 只具备全部六字段，01-04 为 0/13。上交所公开休市列表当前仍为 2026 年安排。待实际公告、现行交易规则及声明续期核对后验下一开市边界。 [日历及逐日声明读回](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/worktrees/ditto-local-107-etf-exit-live/.cache/local-107-live/etf-reference-2027-boundary.json) · [上交所休市公告](https://www.sse.com.cn/disclosure/dealinstruc/closed/list/)

### ETF 候选切换及补采续跑

- 11:26 按同一正式数据根部署 `c5296667deb1a7dc87d9973c8824e857d2350b2c`。Web/API 契约指纹、A 股与 ETF 两条规范指针逐项读回。13 条 Prefect 部署绑定该发布，原 10 条排程的参数、时区和启用状态一致，worker ONLINE、工作池 READY。正式 Chromium 读到 11 月 27 日报告 48 项，47 项新鲜、1 项不适用，系统页首读 1.273 秒，五次重载 p95 为 0.524 秒。同版分别重开三笔原运行、读回并重新导出，净值和成交逐值对拍。 [正式身份及指针](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/worktrees/ditto-local-107-etf-exit-live/.cache/local-107-live/formal-state-readback.json) · [排程与心跳](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/worktrees/ditto-local-107-etf-exit-live/.cache/local-107-live/prefect-next-runs.json) · [工作台](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/worktrees/ditto-local-107-etf-exit-live/.cache/local-107-live/formal-chromium.json) · [三笔运行与导出](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/worktrees/ditto-local-107-etf-exit-live/.cache/local-107-live/formal-p1-readback.json)
- 最终提交再次隔离调用真实来源，得到相同的 1,873 条名册、4 份源观察与 129 个退市日。正式 API 以旧快照和同一截止读回 159917，两次结果逐字段一致。正式 11 月 30 日 ETF 名册在切换时尚未摄取，首个观察安排在 21:55 原任务。观察进程跟踪该任务实际版本及名册完成凭据，沿原时钟继续记录 22:45、次日 02:00、07:30 和 09:15。 [最终提交隔离真源](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/worktrees/ditto-local-107-etf-exit-live/.cache/local-107-live/etf-exits-verified-source-ingestion.json) · [旧快照正式对拍](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/worktrees/ditto-local-107-etf-exit-live/.cache/local-107-live/etf-exit-pinned-after-cutover.json) · [原任务观察](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/worktrees/ditto-local-107-etf-exit-live/.cache/local-107-live/first-window-events.jsonl)
- 11:27 正式摄取 159917 的 2004-01-01 至 2015-08-28 分红范围。零行与发行人历史披露相符，取得带 3 份原始观察的单证券 COMPLETE。 [正式分红回执](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/worktrees/ditto-local-107-etf-exit-live/.cache/local-107-live/etf-159917-formal-dividend-coverage.json)
- 切换前完成 2025-08-30、08-29、08-28 公募持仓，分别为 614,709、704,566、183,330 行。8 月 28 日最后在途写入完整结束后换版，原市场首试及三次失败证据保留。11:28 正式批次由新候选继续，35 个原缺口中已有 13 个取得有界名册完整证据，余 22 个从 2025-03-31 继续。 [逐日完成回执](/Users/chevy/Desktop/code/ditto-local-107-repair-live/.cache/local-107-live/portfolio-formal-historical-repair.jsonl) · [续跑](/Users/chevy/Desktop/code/ditto-local-107-repair-live/.cache/local-107-live/portfolio-formal-batch-c529-launchd.log)
- QQ SMTP 已能由正式配置层从钥匙串读取授权码并验证 587 的 STARTTLS 连通。当前配置仍缺与授权码对应的邮箱账号及受控收件人。真实验证由 T3 正式取证后进入。 [配置读回](/Users/chevy/Desktop/code/ditto-local-107-repair-live/.cache/local-107-live/smtp-keychain-config-preflight.json) · [当晚验收顺序](local-095.md#工作顺序与验收归属)

### 159917 停牌修复与同窗口实跑

- 将真实的 61 条行情、62 条复权、交易所日历和已核证的退市日期送入正常历史准备入口。配置原先缺 159917 的六项二级市场规则。补齐后，准备流程仍错误地要求 2015-07-29 的停牌日成交价。现将六项规则限定于 2014-01-01 至 2015-08-27 退市边界，并留存 7 月 29 日全天停牌声明。冻结覆盖只允许有上述凭据的预热缺价。执行种子日及之后无独立估值凭据时，缺价和零量占位同样阻断；有正成交报价时报告源冲突。初版停牌凭据未通过规范时间轴验证，随后按其执行日归档并保留原配置快照。 [首次准备失败](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/tmp/ditto-107-159917-native-prep.log) · [补规则后的缺价](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/tmp/ditto-107-159917-native-issuer-rules.log) · [时间轴校验失败原件](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/tmp/ditto-107-159917-native-final-prep.log) · [深交所交易规则](https://docs.static.szse.cn/www/disclosure/notice/W020180328432928783546.pdf) · [回转规则修订](https://www.szse.cn/disclosure/notice/general/t20150109_501348.html)
- 最终提交 `4ec6df292109628b3e5a78982316a28fd0cb93ae` 正常生成 `a3763bb45…`。读回精确版本，7 月 29 日只有停牌凭据，行情仍为原始 61 条。用单标的隔离策略在原 8 月 20–28 日运行，有 7 条净值、11 笔模拟成交，成交日期最晚 8 月 26 日，退市后仍持有 92,020 份，按最后收盘 1.770 元估值为 162,875.40 元。本例核了原可交易窗口和退市边界，使用真实市场原件与隔离策略持仓。 [规范准备](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/worktrees/ditto-local-107-etf-exit-live/.cache/local-107-live/etf-159917-actual-window-preparation-final.json) · [固定版本持仓与成交](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/worktrees/ditto-local-107-etf-history-live/.cache/local-107-live/etf-159917-actual-window-backtest.json)
- 原基金转型的两个登记事件已定位。2015-09-29 先按 1.528420590 折算并分离；2016-06-30 终止分级再将 A、B 按 0.930660593、1.069339406 折为场内 160225，2016-07-01 完成折算，07-05 起办 LOF 申赎，07-20 上市。每账户碎份须以中国结算规则与最终确认数量对账。该模拟窗口结束于 2015-08-28，后续登记仍需以实际跨期持仓、权利状态和净值原件核销。 [第一次折算](https://epaper.stcn.com/paper/zqsb/page/1/2015-09/30/B094/20150930B094_pdf.pdf) · [第二次折算及申赎](https://static.cninfo.com.cn/finalpage/2016-07-02/1202446076.PDF) · [深交所 LOF 披露](https://disc.static.szse.cn/disc/disk03/finalpage/2026-08-31/00f676c5-f0c2-4c2e-8d32-e9fc56a9e8fb.PDF)

### 159917 正式发布与后续取证

- `4ec6df292` 的后端全量 18,997 项通过、71 项跳过，本机 OrbStack 专项因 Docker daemon 未开另列。类型检查、4 条契约测试、43 条架构约束、Web 构建及 Chromium 两条退市旅程通过。11:55 正式 Web、API、Prefect 切到同版，双范围规范指针逐项读回一致。13 条部署和 10 条原排程读回，工作池 READY、worker ONLINE。 [后端](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/tmp/ditto-107-release-4ec6-backend.log) · [契约](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/tmp/ditto-107-release-4ec6-contract.log) · [架构](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/tmp/ditto-107-release-4ec6-arch.log) · [Chromium 退市旅程](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/tmp/ditto-107-release-4ec6-etf-delisting-system.log) · [正式版本](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/worktrees/ditto-local-107-etf-history-live/.cache/local-107-live/formal-state-readback.json) · [排程](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/worktrees/ditto-local-107-etf-history-live/.cache/local-107-live/prefect-next-runs.json)
- 正式 Chromium 工作台读回 11 月 27 日 48 项来源健康，47 项新鲜、1 项不适用，系统页首读 1.849 秒、五次重载 p95 为 0.655 秒。三笔已存研究用同一固定发布重开及导出，净值、成交和前次读回一致。159917 在旧名册快照及原截止的查询也逐字段不变。 [正式工作台](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/worktrees/ditto-local-107-etf-history-live/.cache/local-107-live/formal-chromium.json) · [三笔已存运行](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/worktrees/ditto-local-107-etf-history-live/.cache/local-107-live/formal-p1-readback.json) · [旧名册查询](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/worktrees/ditto-local-107-etf-history-live/.cache/local-107-live/etf-exit-pinned-after-cutover.json)
- 11:55:41 通过正式摄取入口刷新已于当天成功的 `etf_reference`，读回 130 条及 159917 的 7 条规则，原首次观察时间保留。当天 `etf_basic` 的首次摄取留给 21:55 原排程。正式观察进程已按新版本及 10 条具体运行 ID 启动，采集夜链质量结果、名册日及原 22:45、次日 02:00、07:30、09:15。 [正式参考快照](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/worktrees/ditto-local-107-etf-history-live/.cache/local-107-live/formal-etf-config-159917.json) · [正式排程观察](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/worktrees/ditto-local-107-etf-history-live/.cache/local-107-live/first-window-events.jsonl)
- 2025-03-31 和 2025-03-29 的正式持仓分区分别取得 718,216 行和 198,803 行，原市场首试保持原结果。35 个历史缺口中已补证 15 个，11:56 本版批次从余下 20 个中的 2025-03-28 继续。 [正式逐日回执](/Users/chevy/Desktop/code/ditto-local-107-repair-live/.cache/local-107-live/portfolio-formal-historical-repair.jsonl) · [本版批次](/Users/chevy/Desktop/code/ditto-local-107-repair-live/.cache/local-107-live/portfolio-formal-batch-4ec6-launchd.log)
- 11:51 已用用户提供账号与钥匙串授权码在 QQ 587 STARTTLS 实际登录，TLSv1.3，服务端 AUTH 235。受控实发和实际收件确认在正式 T3 通过后进行，然后才启用正式通知收件。 [SMTP 登录回执](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/worktrees/ditto-local-107-etf-history-live/.cache/local-107-live/smtp-qq-auth-preflight.json) · [T3 和 T4 顺序](local-095.md#工作顺序与验收归属)

### 公开接口复核与原件追索

| 待核事实 | 核对结果 |
| --- | --- |
| 563280 终止上市生效日 | 上交所基金公告与 ETF 公告的公开查询分别以 `563280` 和 2026-10-24 至 11-30 取齐各 7 条。最新一条为 11 月 25 日决议及进入清算公告，正文仍说明将向上交所申请终止上市。上交所基金上市规则第三十四条要求管理人收到交易所决定后两个交易日内另行披露公告，列明代码和终止上市日期。精确生效日继续留空，待该公告原件。 [上交所基金公告](https://www.sse.com.cn/disclosure/fund/announcement/index.shtml) · [发行人决议原件](https://www.fullgoal.com.cn/wbs-file/fund_report/20261125/CN_50100000_563280_FC020010_20260002.pdf) · [上交所上市规则](https://etf.sse.com.cn/ruleguide/business/c/5287852.shtml) |
| 159917 的 12 个逐日份额缺口 | 深交所 `scsj_fund_jjgm` JSON 报表按 `txtDm` 定向查询。159917 和存续对照 159919 的 2015 年 6 月均为 HTTP 200、零行，159919 同一路径在 2026-11-27 返回 1 行。Tushare `fund_share.fd_share` 和 `etf_share_size.total_share` 都以万份计。覆盖到 2008 年的两个深市 PCF 接口分别提供篮子成分和最小申赎单位，字段表均无基金总份额。 [深交所规模报表](https://www.szse.cn/market/fund/volume/etf/index.html) · [逐代码查询实现](https://github.com/zxtcc/szse-etf-share/blob/main/src/szse_client.py) · [基金份额](https://tushare.pro/document/2?doc_id=207) · [ETF 份额规模](https://tushare.pro/document/2?doc_id=408) · [PCF 成分](https://tushare.pro/document/2?doc_id=472) · [PCF 清单](https://tushare.pro/document/2?doc_id=536) |
| 159917 可追索的登记档案 | 中国结算深圳的历史接口规范第 4 节注明，交收后份额文件 `GLRMX.dbf` 由深圳分公司发给基金管理人。可以由国泰基金按 `MXZQDM=159917` 汇总 `MXZFES`，依据交收档案核实业务日，留存基金级份额合计和日期。`MXFSRQ` 是发送日。2015-06-30 二季报的 11,132,924 份可校验口径。目标日期档案是否仍可取得待管理人确认。 [中国结算深圳接口规范](https://www.szse.cn/www/marketServices/technicalservice/history/P020180328468156690628.pdf) · [发行人二季报](https://static.cninfo.com.cn/finalpage/2015-07-21/1201324771.PDF) |
| `fund_portfolio` 日期与分页 | 官方示例同一 `end_date=20180630` 对应多个 `ann_date`。`start_date` 和 `end_date` 按报告期筛选，公告日回补用 `ann_date`。原始客户端实现将逗号代码拆成逐基金请求，逐个透传 `limit/offset`，拼接后另有展示截断。`offset=100000` 可取和随后 50101 拒绝、6,000 页宽及 512 码组合均为本机对配置网关的观测值，公开契约未给出这些边界。 [官方持仓契约](https://tushare.pro/wctapi/documents/121.md) · [客户端调用和展示实现](https://github.com/buuzzy/tushare_MCP/blob/5ff3b882c9453f8769a5520b8e15eacb546319ee/tools/fund/fund_portfolio.py#L26-L95) |

### 两条原 ETF 十年策略的预热与执行期数据

- 向正式预检传入原池、两条策略 v1 和原 2014-01-01 至 2026-11-11 请求，现行 ETF 发布日历最早 2025-10-15，两个请求均因缺预热被拒绝。从正式策略 v1 编译获得 21 和 27 个预热交易日，所需起点为 2013-12-03 和 2013-11-25。隔离构建共同采用 2013-11-25，原执行起终点和 13 名池成员用于同口径复查。 [正式预检](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/worktrees/ditto-local-107-etf-history-live/.cache/local-107-live/formal-original-etf-coverage.json) · [实际预热起点](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/worktrees/ditto-local-107-etf-history-live/.cache/local-107-live/etf-original-exact-warmup.json)
- 510180 在 2013-12-19 和 12-20 因基金份额合并全天停牌，12-23 复牌，两家行情源均缺当天成交。补入停牌原件，核 2006-05-18 上市的同一身份。隔离首次摄取表明旧 config 映射从 2014-01-01 起算，原路径拒绝历史声明。修复后的实际隔离摄取成功保留 131 条，映射和首次观察未变。复核继续补相邻退市截止及上市身份校验，快照保留明确上市日。 [华安停牌公告](https://www.huaan.com.cn/news/2013-12-12/176880_1.shtml) · [合并与复牌原件](https://wap.huaan.com.cn/news/2013-12-23/177011_1.shtml) · [正常隔离摄取读回](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/worktrees/ditto-local-107-etf-history-live/.cache/local-107-live/isolated-huaan-etf-root-fixed.json)
- 原池准备复跑越过上述两日，下一批缺价为 510210 的 2014-01-29、03-31、04-03、04-15、04-18。该证券全年有 245 日复权、230 日 Tushare 不复权成交行情及 229 日腾讯行情，两行情源共同缺 15 日且含前述全部 5 日。重发前 3 个精确 `ts_code,trade_date` 仍零行，`suspend_d` 是股票停复牌接口。尚缺交易所逐日成交量、交易状态及原始价。若有成交，用有时间戳的交易所报价原件补采并逐值对拍。若确认全天停牌或零成交，用可核定的估值锚验执行期无成交及持仓估值。 [2014 年实际调用及日期差集](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/worktrees/ditto-local-107-etf-history-live/.cache/local-107-live/etf-510210-unadjusted-2014-source-census.json) · [官方基金行情](https://tushare.pro/document/2?doc_id=127) · [官方股票停复牌](https://tushare.pro/document/2?doc_id=214) · [社区腾讯调用实现](https://github.com/zhangxiangliang/stock-api/blob/main/src/stocks/tencent/index.ts) · [上交所行情档案范围](https://www.sseinfo.com/services/assortment/historical/)
- `4ec6df292` 的独立 PIT 套件 1,073 项通过。11:58 用正式配置加载器确认钥匙串可读、QQ 发件设置可解析且正式收件仍待 T3。 [PIT](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/tmp/ditto-107-release-4ec6-pit.log) · [通知原生配置预检](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/worktrees/ditto-local-107-etf-history-live/.cache/local-107-live/smtp-native-settings-preflight.json)
- 最终候选 `86f291939` 用已完成 ETF 名册的同截止退市事实校验历史停牌。涵盖到退市日前一日的事实可摄取，跨过退市日或上市身份不匹配时拒绝。两份停牌声明的上市日已随来源帧留存，冻结时按实际名册上市日读取。104 条定向测试通过，两轴复核无阻断。12:41 在同一份真实数据副本生成 159917 新固定版 `f7fc43e66…`，仍为 61 条原价和一条全天停牌凭据，原固定版清单指纹可重读。随后用原 13 只池重建，仍精确阻断于 510210 的前述成交行情缺口。 [定向回归](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/tmp/ditto-107-archive-boundaries-final-focused.log) · [159917 固定版重建](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/worktrees/ditto-local-107-etf-history-live/.cache/local-107-live/actual-159917-listing-86f2.json) · [原池固定日期复跑](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/worktrees/ditto-local-107-etf-history-live/.cache/local-107-live/isolated-huaan-etf-final-86f2.json)

### 归档规则正式接续

- 最终候选后端全量 18,999 项通过、按环境条件跳过 71 项，另有 1,075 项 PIT 通过。源码及测试类型检查、4 项契约、43 项架构检查、工作台制品和两个 Chromium 车道各两条旅程通过。OrbStack 专项所需 Docker daemon 已单列。 [全量](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/tmp/ditto-107-release-86f2-backend.log) · [PIT](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/tmp/ditto-107-release-86f2-pit.log) · [工作台 Chromium](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/tmp/ditto-107-release-86f2-workstation-web.log) · [ETF Chromium 重跑](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/tmp/ditto-107-release-86f2-etf-system-retry.log)
- 12:56 首次切换退出后两端未恢复监听。已排空旧进程并延长冷启动预算，13:02:59 正式 Web/API 恢复 `86f291939`，两条规范版本指针逐项一致。13:03 读回 13 条同版部署与 10 条原 cron、worker ONLINE、工作池 READY，13:04 用 10 个具体运行 ID 启动首窗口观察。11 月 30 日 ETF 名册留待 21:55 首次摄取。 [恢复日志](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/worktrees/ditto-local-107-etf-archive-live/.cache/local-107-live/cohort-cutover-recovery.log) · [规范指针](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/worktrees/ditto-local-107-etf-archive-live/.cache/local-107-live/formal-state-readback.json) · [排程](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/worktrees/ditto-local-107-etf-archive-live/.cache/local-107-live/prefect-next-runs.json) · [原窗口观察](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/worktrees/ditto-local-107-etf-archive-live/.cache/local-107-live/first-window-events.jsonl)
- 13:03:32 通过正式入口刷新此前已成功的 `etf_reference`，读取 131 条事实，含 159917 的 7 条和 510180 两个全天停牌日。保留原首次观察时刻。用旧快照与原截止读回 159917 的结果逐字段一致。 [正式参考配置](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/worktrees/ditto-local-107-etf-archive-live/.cache/local-107-live/formal-etf-config-halts.json) · [原快照读回](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/worktrees/ditto-local-107-etf-archive-live/.cache/local-107-live/etf-exit-pinned-after-cutover.json)
- 正式 Chromium 分别重开并导出三笔既有运行，净值、成交与前次逐值一致。并行重开研究时系统页首次 5.958 秒，五次重载 p95 为 2.318 秒，来源健康仍为 47 项新鲜、1 项不适用。自然夜间写入重叠取证单列。 [工作台](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/worktrees/ditto-local-107-etf-archive-live/.cache/local-107-live/formal-chromium.json) · [三笔已存研究](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/worktrees/ditto-local-107-etf-archive-live/.cache/local-107-live/formal-p1-readback.json)
- 成功写完 2024-03-28 的 289,121 行后停旧批次。35 个历史缺口已核 22 个，其中 21 个完成并写入，2026-04-01 取得原生空结果。13:04 同版批次从余下 13 个的 2023-08-31 继续，保留首试和迟发事实。 [逐日回执](/Users/chevy/Desktop/code/ditto-local-107-repair-live/.cache/local-107-live/portfolio-formal-historical-repair.jsonl) · [正式续跑](/Users/chevy/Desktop/code/ditto-local-107-repair-live/.cache/local-107-live/portfolio-formal-batch-86f2-launchd.log)

### 510210 零成交档案对拍

- 按 AKShare 原作者实现读取新浪原始日线，2014 年 230 条，仍缺相同的 15 天。Tushare 的 `fund_factor_pro` 也返回 230 条，分钟接口探针为 403。通达信官网下载的 11 月 27 日个人日线包中，定点提取的 `sh510210.day` 含 245 条，15 个缺口均有零量、零额行。其余 230 天的四价与成交量逐日对拍，确认 ETF 原始价格整数除以 1,000、成交量为份。15 天四价都与最近真实成交收盘价一致，当日与锚日的 `fund_adj` 相同。归因到成交日线不输出零成交；通达信价格只能作为已有原价的估值对拍。 [新浪原件与覆盖](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/worktrees/ditto-local-107-etf-archive-live/.cache/local-107-live/etf-510210-sina/coverage.json) · [AKShare 客户端](https://github.com/akfamily/akshare/blob/main/akshare/fund/fund_etf_sina.py) · [通达信个人下载](https://www.tdx.com.cn/article/vipdata.html) · [档案校验值](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/worktrees/ditto-local-107-etf-archive-live/.cache/local-107-live/etf-510210-tdx/coverage.json) · [逐日成交量、原价与复权对拍](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/worktrees/ditto-local-107-etf-archive-live/.cache/local-107-live/etf-510210-tdx/native-parity.json)

### 原池非成交估值与份额变更日

- 用原定 13 只宽基 ETF、2013-11-25 预热起点和 2014-01-01 至 2026-11-11 执行窗口核对源密度。共 47 个证券交易日缺原始成交行情。42 个在通达信档案有零量、零额条目，四价与最近真实成交收盘一致，原生复权对拍一致。另 5 个无档案行情的日期均可由发行人通知解释。全程仅提取 13 个目标证券文件。 [逐证券逐日对拍](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/worktrees/ditto-local-107-etf-archive-live/.cache/local-107-live/etf-510210-tdx/original-pool-census.json) · [通达信个人日线包](https://www.tdx.com.cn/article/vipdata.html) · [社区日线解析](https://github.com/swrains/tdx_api)
- 候选 `623b77d6a` 仅在执行种子日及以后生成估值行。先核已完成来源和真实上市日、前收、同日可知原生因子、因子连续性及估值锚区间公司行动。早于种子的零成交及公告停牌只核缺价，真实行情与信号输入保留原件。正成交、因子晚到、缺历史锚或折算日误补旧价均明确拒绝。真实数据副本的正常入口取得 179 条参考事实，原 13 只与原日期验证 41 条估值，其中 3 条为发行人证实的停牌。暂未生成同窗规范发布。 [精确候选真实重跑](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/worktrees/ditto-local-107-etf-archive-live/.cache/local-107-live/etf-510210-tdx/isolated-valuation-candidate.json) · [同候选 82 笔买卖全部拒绝](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/worktrees/ditto-local-107-etf-archive-live/.cache/local-107-live/etf-510210-tdx/candidate-execution-model-readback.json)
- 余下 4 个交易窗缺价是 159901（2014-08-29）、510500（2015-04-14）、510210（2021-01-22）、512100（2022-09-02）的实际份额变更日。159901 停牌当天 `fund_adj` 已从 5.1536 变为 1.0307，原 0.566 元收盘与之后的 2.830 元除权参考对应 0.2 合并率。510500 停牌折算日仍留旧因子，复牌报价参考、公告份额与碎份处理已能分别对拍。510210/512100 的价格因子、实际份额比与登记生效分别沿 ADR 0016。四日全部标为份额变更停牌，当前以取得可复核的同日持仓数量、估值单位、碎份和复牌参考价为放行条件。 [159901 公告](https://epaper.cs.com.cn/zgzqb/html/2014-08/30/nw.D110000zgzqb_20140830_3-A16.htm?div=-1) · [510500 公告](https://www.sse.com.cn/disclosure/fund/announcement/c/2015-04-15/510500_20150415_2.pdf) · [510210 公告](https://static.cninfo.com.cn/finalpage/2021-01-18/1209125467.PDF) · [512100 公告](https://static.cninfo.com.cn/finalpage/2022-09-01/1214507899.PDF) · [价格与份额裁决](../../../adr/0016-etf-conversion-source-conflict-adjudication.md)
- 对 159901、510500 的日期区间分别调用 `fund_daily`、`fund_adj`、`fund_share` 和 `fund_nav`，8 次均返回可读数据。159901 在 8 月 29 日已经是 2.8508 元的新单位净值、356,556.7465 万份，净值 8 月 30 日披露。510500 在 4 月 14 日已经是 8.1198 元的新单位净值、83,146.7244 万份，与发行人披露的 831,467,244 份一致，净值 4 月 15 日披露。后续需将公告份额生效、当天可知估值和复牌报价三个时点分别绑定，直接回填次日公布的净值会越过原截止。 [四接口原件](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/worktrees/ditto-local-107-etf-archive-live/.cache/local-107-live/etf-510210-tdx/issuer-settlement-anchors.json) · [Tushare 净值](https://tushare.pro/document/2?doc_id=119) · [Tushare 份额](https://tushare.pro/document/2?doc_id=207)
- `623b77d6a` 的最终后端全量 19,000 项通过、71 项按环境跳过。PIT 专项并跑时 1,075 项通过，有一条旧恢复用例遇到 30 秒冷启动超时，单独复跑通过。两轮类型检查、43 项架构约束、4 条 HTTP 契约、Web 构建预算和两条 Chromium 车道各两项通过。份额变更日与预热首日反例已复审。 [后端全量](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/tmp/ditto-107-release-623b-backend.log) · [PIT](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/tmp/ditto-107-release-623b-pit.log) · [冷启动复跑](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/tmp/ditto-107-release-623b-pit-timeout-retry.log) · [契约](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/tmp/ditto-107-release-623b-contract.log) · [Chromium](/Users/chevy/Desktop/code/ditto/.cache/local-107-evidence/tmp/ditto-107-release-623b-etf-system.log)

### 估值候选正式发布

- 13:57:53，正式 Web/API 读回同一 `623b77d6a` 制品和原双范围规范指针。13:58 读回 13 条同版 Prefect 部署、10 条原排程和 ONLINE/READY 心跳。13:58:31 的观察以实际 10 个运行 ID 记录 11 月 30 日 21:55 首次ETF名册摄取、22:45 回执、次日 02:00 修补、07:30 截止与 FRED、08:35–09:15 两融。 [制品和规范指针](/Users/chevy/Desktop/code/ditto/.cache/cleanup-20261209/worktrees/ditto-local-107-etf-valuation-live/.cache/local-107-live/formal-state-readback.json) · [夜链和晨窗](/Users/chevy/Desktop/code/ditto/.cache/cleanup-20261209/worktrees/ditto-local-107-etf-valuation-live/.cache/local-107-live/prefect-next-runs.json) · [窗口观察](/Users/chevy/Desktop/code/ditto/.cache/cleanup-20261209/worktrees/ditto-local-107-etf-valuation-live/.cache/local-107-live/first-window-events.jsonl)
- 13:58:18，正式配置参考事实快照读回 179 条，含 41 条只估值声明与 4 条真实份额变更日停牌。当天该数据集首次观察时间保留，159917 旧名册快照同截止读回一致。正式 Chromium 查看 11 月 27 日的 48 项源健康，47 项新鲜、1 项不适用。系统页首读 0.612 秒，五次重载 p95 0.981 秒。三次已保存短窗研究均用本版重开、读回并重导出，净值与成交逐值一致。 [正式参考事实](/Users/chevy/Desktop/code/ditto/.cache/cleanup-20261209/worktrees/ditto-local-107-etf-valuation-live/.cache/local-107-live/formal-etf-config-halts.json) · [旧名册](/Users/chevy/Desktop/code/ditto/.cache/cleanup-20261209/worktrees/ditto-local-107-etf-valuation-live/.cache/local-107-live/etf-exit-pinned-after-cutover.json) · [Chromium](/Users/chevy/Desktop/code/ditto/.cache/cleanup-20261209/worktrees/ditto-local-107-etf-valuation-live/.cache/local-107-live/formal-chromium.json) · [研究与导出](/Users/chevy/Desktop/code/ditto/.cache/cleanup-20261209/worktrees/ditto-local-107-etf-valuation-live/.cache/local-107-live/formal-p1-readback.json)
- 切换前的三日持仓正式补采为 2023-08-31 的 572,945 行、2023-08-30 的 572,649 行与 2023-03-31 的 470,333 行。35 个原缺口核证 25 个，含 24 个写入和 1 个原生空结果，从余下 10 个中的 2023-03-30 接续。 [3 月 31 日完成件](/Users/chevy/Desktop/code/ditto-local-107-repair-live/.cache/local-107-live/portfolio-formal-2023-03-31.log) · [批次续跑](/Users/chevy/Desktop/code/ditto-local-107-repair-live/.cache/local-107-live/portfolio-formal-batch-623b-launchd.log)

## 2026-11-30 两融 09:50 与数据基座稳定性计划

### 已选时间，待实施

- 用户选定北京时间下一开市日 **09:50** 为上一交易日两融的首个定时抓取，21:55 保留为兜底，后续近窗补采沿现有任务。首抓时已有持久化市场完成凭据则跳过，否则只发起一次适用日期的摄取。周末与节假日从交易日历解析。前三次盘前探测合并至 09:50，实施时一并调整流程允许抓取的窗口、排程以及首页和资金画像的显示。
- 生效后的资金画像按真实覆盖显示已齐、部分市场待补或待发布。09:50 是抓取时点，齐套和写入分别记录实际时刻。前向计划停止 09:15 的日常失败告警。生效日以前的回执和 PIT 截止继续按原口径读取，原验收线保留到正式变更生效时。
- 11 月 9 日至 30 日的留存记录中，45 次盘前抓取均未齐，13 份 09:15 原终态均未就绪。11 月 30 日配置网关于 09:44 首次见到沪深京齐，09:47 正式写完。正式启用后先核五个开市日的首抓命中、晚间收敛和人工介入次数。验证部分市场、已齐跳过、晚间补齐和历史首份回执。 [晨窗正式样本](#2026-11-30-两融晨窗) · [原专项](local-020.md)

### 稳定性验收建议

11 月 23–27 日的旧候选在 22:45 为 0/5，次晨 07:30 为 1/5，五日最终均有后补。原件含供应商取数失败、worker 缺发布身份以及 ETF 报价缺失。现行 `623b77d6a` 已在正式入口重开并导出三条短窗研究。11 月 30 日 17:32 的正式读回确认 API 和 worker 在线，11 月 27 日收盘基础 5/5、双范围已发布，两融保留原失约和当前补齐。当前候选的连续自然交付及中断后接续仍需按各自条件取得证据。 [旧窗口](#正式证据与旧版读回) · [现行候选](#估值候选正式发布)

| 建议顺序 | 后续完善 | 最小验收 |
| --- | --- | --- |
| 1 | 让夜链能自动接续，并保留供应商最后的可分类错误 | 用现有启动、预检、回执与修补。中断一次 worker 后自动接续有效日期，按原业务日去重，保留漏跑时间。在共用 Tushare 调用边界保留脱敏的原错误，普通未发布走补采，权限或契约故障归因可行动。真实到件沿 T3、T4。 |
| 2 | A 股与 ETF 日常发布按用途独立交付 | 沿现有两条指针和发布时间。注入 ETF 缺证时，合格的 A 股按自身证据前进。ETF 补齐时保留先发版本的首次时间。组合用途仍核所需范围和版本。 |
| 3 | 历史补证按真实请求排优先级 | 复用固定版本、实际公告和公司行动原件。有明确消费者才处理对应日期、证券和字段。长期缺证按范围登记。磁盘余量继续记录，大规模存储、跨源与恢复专项按既定触发条件重开。 |

日常交付分别看数据截至、按时通过、恢复耗时和人工介入。22:45、07:30 原窗口分别留证；使用哪个做硬门按用途声明。版本身份、PIT、价格与交易资格、实际持仓事件和账本一致性继续严格校验。迟发增强数据用待补状态和独立窗口。严格历史按策略请求验，47 项与四场景用于整版放行。连续开市样本用于新候选初验，稳定性还看后续运行及一次真实中断恢复。 [原分用途门](#首批用途与整版门) · [性能与停止条件](#性能容量和停止条件)

## 2026-12-01 日用可信状态与具名策略比较实施回执

实施分支为 `codex/local-107`，基线 `23df29a03`，代码候选 `403b80ffb`。本批按 local-116 的工作台状态和首个研究口径执行。实施检出为 `/Users/chevy/Desktop/code/ditto-local-107`。

### 工作台候选

- Daily Decision 数据评估明确区分未评估、无适用输入、必需输入缺证、已核验和质量失败。首页按服务端当前收盘业务日请求决策，信号复核和风险下钻沿同一策略、日期和账户。刷新拒绝旧回包时撤下缓存待办和已打开的交接入口。证据缺失保留原阻断，矛盾对账证据仍阻断，对账明细支持的差异才进入账差告警。
- 首页首层按 A 股和 ETF 各列可用日期、发布与核验时间、当前原因、首次截止和恢复。系统页将来源说明、待补和待办按实际证据呈现，持续到次晨的缺口、永久源端失败、夜链暂停或规范归档失效均可下钻。份额缺失与冲突名单分别显示数量、样例及全量明细。
- 因子图标明分位按有未来收益标签的可配对样本事后分组。两日及以下有效 IC 保留描述统计，图表、对比和导出的推断值为空。后续改变分组算法仍按首次用于选因子的触发条件。

### 技术验证

- `21a788e86` 通过后端全量 19,042 项，71 项按环境条件跳过。PIT 通过 1,090 项，类型、43 项依赖约束、OpenAPI 再生成和合约验收通过。其后的提交只修改了 Web 首页和浏览器测试。 [后端及契约门回执](/Users/chevy/Desktop/code/ditto-local-107/.cache/local-107/final-validation.json)
- `7bf092e5c` 的 `task test-system` 通过 121 项，含使用实时隔离 API 的研究比较、费用、因子及账户场景。最新候选 `403b80ffb` 的 Web 全量为 2,300 项，含刷新失证后撤下旧待办和已打开交接的反例。 [Chromium 全量](/Users/chevy/Desktop/code/ditto-local-107/.cache/local-107/system-7bf092e5c.log) · [最终 Web 全量](/Users/chevy/Desktop/code/ditto-local-107/.cache/local-107/web-403b80ffb.log)
- `403b80ffb` 重建同版 Web/API 后，Chromium 主旅程 14 项通过。用 11 月 27 日正式来源目录和收盘回执回放，候选系统页为 46 条来源说明、0 条待办。首页两范围均显示可用至该业务日。实际隔离 API 缺包样本在首页显示未评估，按同日下钻到风险页显示尚未对账，仍阻断执行。 [最终同版主旅程](/Users/chevy/Desktop/code/ditto-local-107/.cache/local-107/chromium-403b80ffb.log) · [固定日回放](/Users/chevy/Desktop/code/ditto-local-107/.cache/local-107/day-use-chromium.json)
- 独立规范复核确认 Home 在映射及跳转前拒绝错业务日、错策略和错账户，来源永久失败沿既有分类。独立规格复核确认跳转范围、规范版失效待办、恢复凭据和已打开交接均覆盖。两项复核聚焦候选工作台，研究与正式状态分见下文。
- 整合候选 `96b5779dd` 通过本地 `task verify-push`，执行 `task check`、Chromium 系统测试 121 项和 PIT 1,090 项。后续审查补记只更新文档。 [完整门禁日志](/Users/chevy/Desktop/code/ditto-local-107/.cache/local-107/verify-push-96b5779dd.log)

### 正式只读证据

11 月 30 日 23:14 读回正式 API `23df29a03`。同一夜链实际领取该版本，A 股于 22:09:29 发布，ETF 于 22:10:12 发布。22:45 首份回执的两范围均为 `ready_by_deadline`。11 月 27 日固定样本为 47 项新鲜、1 项不适用，其中 46 条来源说明、0 条 critical、0 条 warning。连续自动发布三日、分用途五日、次晨与 09:50 仍按原排程累计原件。 [正式截止](/Users/chevy/Desktop/code/ditto-local-107/.cache/local-107/formal-cutoff-readback.json) · [11 月 27 日来源报告](/Users/chevy/Desktop/code/ditto-local-107/.cache/local-107/source-health-20261127-18059.json)

串行读取上述日期的来源摘要与收盘回执，首对 HTTP 请求合计 1.624 秒，五次热读 0.133–0.140 秒。记录来自现行 API，候选界面及自然写入重叠各有独立验收。 [配对取时](/Users/chevy/Desktop/code/ditto-local-107/.cache/local-107/system-read-path.json)

### 策略比较进度

- 开跑前固定普通历史重建窗口 2014-01-01 至 2026-11-11、2022 年起比较段、A 股池、100 万元、沪深 300 基准与种子执行成本。规范版固定为 `c3cf79a27a6fb704955ac04772c78938317a2515be8fe831271d5d0611558f0e`。正式只读再验同窗财务轮动 2014-01-02 的共同覆盖为 0/2,225，两条 ETF 策略均缺预热日历。 [比较口径](/Users/chevy/Desktop/code/ditto-local-107/.cache/local-107/research-protocol.md) · [同窗反例](/Users/chevy/Desktop/code/ditto-local-107/.cache/local-107/formal-coverage-readback.json)
- 同一隔离状态根中，基线 `seed_stock_price_momentum` v1 与前 10 名 v2 草稿均通过该长窗预检。v2 仅修改选入数量，活动版本仍为 v1。基线提交 ID 为 `1d71d7cf3113c7ba763eb99e3962e19624ee36d4a43548cc3be9282e0c31702a`。23:33 可用空间约 1.9 GiB，通过隔离 API 取消该次运行。终态显示 1,279／3,125 日，最后落盘的检查点为 1,280 日，续跑始于 2019-04-03。前 10 名未提交。留出收益、相对基准、费用、滑点敏感性和比较导出均待两笔完结。 [运行终态](/Users/chevy/Desktop/code/ditto-local-107/.cache/local-107/momentum-top20-stopped.json) · [v2 预检](/Users/chevy/Desktop/code/ditto-local-107/.cache/local-107/momentum-top10-preflight.json)
- 原隔离 SQLite 已无进程持有，关闭 WAL 后压缩并按解压字节 SHA-256 验证，保留了上述检查点与草稿。原件 5,475,454,976 字节，压缩件 1,037,093,136 字节。归档后实测共享卷 6.9 GiB 可用，展开即重新逼近停跑时的可用空间。后续从冻结证据恢复同版本窗口。 [归档及摘要](/Users/chevy/Desktop/code/ditto-local-107/.cache/local-107/research-archive-receipt.json)

### 2026-12-01 长窗完成与问题分流

两笔隔离普通回测均于最终冻结版完成 3,125 个实际交易日，原停跑检查点与完整结果按原身份保留。完成 Top 20／Top 10 的收益、基准、费用、滑点和比较段读回，也完成实际成交、持仓、复权与公司行为账本复算。Top 10 未达到本轮预先登记的变体采用条件。 [成绩、运行口径与原件](../../../research/2026-12-01-ditto-momentum-long-window.md)

| 工作 | 截至 2026-12-01 |
| --- | --- |
| 日用可信状态首批 | 已完成候选实现、独立复核与隔离浏览器验证。正式入口验证与本人使用单列。 |
| 具名股票动量研究 | 两笔隔离回放、API 读回和账本复算完成。保存旧实现回归基线。具名浏览器比较、刷新与导出待验，新效果比较依赖 [收益窗口与组合约束](local-118.md) 验收。 |
| 新发现的资料与口径问题 | [冻结历史后复权](local-117.md) 可独立修复，[退市余额估值](local-119.md) 待裁决。[原版历史估值阻断](local-120.md) 待从正常冻结链验证正式候选。 |

### 2026-12-01 开发续票与首个自然样本

- `codex/local-107-followups` 从本地整合基线 `5c28e3a11` 开工。后复权读回、普通回测动量和组合约束、续跑身份及风险状态各已复验。仍按同一固定版本核对历史输入，候选仅在隔离运行。 [后复权](local-117.md) · [回测规则](local-118.md) · [历史估值](local-120.md)
- 原始两笔具名长窗在隔离 Chromium 中重新打开、添加至对比，刷新后保留集合。成交页显示当前分页及全量，实际下载的两份 CSV 分别有 3,690 与 2,076 条已平仓交易，逐行对回归档。修正后的两笔各完成 196 日，在航天科技 2014-10-24 出现已存付费配股会计缺口，该条件已登记为 [local-121](local-121.md)。 [浏览器回执](/Users/chevy/Desktop/code/ditto-local-107/.cache/local-107-followups/archived-browser-export-receipt.json) · [共同前缀](../../../research/2026-12-01-ditto-momentum-long-window.md#修正后的同窗重跑)
- 11 月 30 日的首份 22:45 及 12 月 1 日 07:30 读回均达标。02:00 修补因 3 项必需输入未解决而失败，首项为公司行动源鉴权。09:50 两融首抓沪深京齐套，4,492 行。连续三／五日证据与 T4 实际通知仍待相应窗口。 [正式自然样本](local-112.md#2026-12-01-首个正式自然样本)
- 本批后端全量 19,059 通过、71 按条件跳过，PIT 1,097 通过，Web 单测 2,301 通过。Python 与 Web 类型检查、43 条后端依赖约束、Web 架构及构建预算通过。候选 `ddf8e2da6` 的长窗、成交下钻、对比及费用四条 Chromium 路线共 12 项通过。曾在仓内指定 `pytest` 临时目录，三项夹具因此误识别检出边界，恢复默认临时目录后全量通过。 [后端全量](/Users/chevy/Desktop/code/ditto-local-107/.cache/local-107-followups/backend-full-final.log) · [PIT](/Users/chevy/Desktop/code/ditto-local-107/.cache/local-107-followups/pit-ddf8e2da6.log) · [Web 单测](/Users/chevy/Desktop/code/ditto-local-107/.cache/local-107-followups/web-full-ddf8e2da6.log) · [同版制品构建](/Users/chevy/Desktop/code/ditto-local-107/.cache/local-107-followups/web-build-ddf8e2da6.log) · [长窗 Chromium](/Users/chevy/Desktop/code/ditto-local-107/.cache/local-107-followups/chromium-fixtures.log) · [其余三条路线](/Users/chevy/Desktop/code/ditto-local-107/.cache/local-107-followups/chromium-fixtures-rest.log)
| 正式交付与本人验收 | 正式切换、T4 到件、连续自然运行、适用账户业务及本人签收继续沿原票分别取证。 |

### 2026-12-02 修正后同口径长窗

Top 20 和 Top 10 均在同一隔离发布版和运行代码下完成原窗 3,125 日。已核对 API 与归档的逐日净值、基准、模拟成交及费用。退市余额继续按末次核证报价留账，并给出期末零残值情形。两组使用显式放弃付费配股的口径。最新候选相关回放、账本、行情及报告测试 1,195 项通过。 [同窗结果](../../../research/2026-12-01-ditto-momentum-long-window.md#2026-12-02-同口径账户长窗) · [退市估值](local-119.md) · [付费配股](local-121.md) · [测试回执](/Users/chevy/Desktop/code/ditto/.cache/cleanup-20261209/worktrees/ditto-local-107/.cache/local-119-121/matched-current-account/final-replay-tests.log)
