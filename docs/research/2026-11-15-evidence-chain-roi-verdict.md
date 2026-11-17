# 证据链投入产出比裁决记录（2026-11-15）

> 2026-11-17 后继裁决：[local-050](../evidence/734-local-handoff/local-tickets/local-050.md) 已替代本文数据架构的实施建议。“存量机制不动”仅保留 PIT、观察史、身份、裁决、审批和账本保障，不保留逐 run 重建与独立 latest-wins 消费路径。local-036/038 保持完成，037 独立 UI 收敛且默认不加 DTO 摘要，039 仍待真人/发布门。行业泛化以[后续一手研究](2026-11-17-personal-data-storage-evidence.md)纠偏，本文保留当时决议。

> 背景：grill-me 会话评估「系统各类证据链建设是否过度设计、对个人量化工作站是否必要、UI 是否暴露唯一码等技术细节」。三轮九问全部由用户裁定（Q1–Q4、Q5–Q8、Q9a–e，两轮「按推荐」收官）。
> 事实基线：三路只读调研（业界对照、UI 暴露审计、机制盘点），结论固化于本文；调研执行于本日，代表当日仓库状态。
> 后续：GitHub 恢复后按 §6 清单补票；跨会话指针见 memory `ditto-evidence-roi-verdict`。

## 1. 问题与标尺

**问题**：证据链体系的投入产出比、复杂度必要性、业界对照、UI 技术细节暴露。

**裁决标尺（用户裁定）**：中间档——个人系统、但管理真实资金（paper/手工账本）、且 A 股数据被实证弄脏过数十次。不以个人开源栈（默认数据干净）为标尺会误判「严重过度」；不以机构合规审计为标尺（无界升级）。

## 2. 事实基线

### 2.1 业界对照

个人级开源框架（backtrader/vectorbt/zipline）全部或明或暗假设数据干净；qlib 是唯一做 PIT 的且仅覆盖季频/年频基本面；**无任何个人级框架提供数据版本快照、修订审计或供应商 diff 检测**。社区从真实事故（Yahoo 复权全历史改写、Tushare 官方承认前复权基准漂移、JoinQuant《你的回测结果可能都是错的》）沉淀出的最小必要集五条：

1. 原始价与公司行动事件分离，复权自算，永不存供应商前复权；
2. 每次拉取不可变快照 + diff 检测供应商修订，保留新旧值；
3. PIT 纪律落在决策输入（公告时间戳强制传播、缺失 fail-closed）；
4. 每次运行轻量 provenance（快照 id + 代码版本 + 参数）；
5. 常态化数据体检（因子与事件对齐抽查）。

属机构级冗余、个人不采信的：bitemporal 查询引擎、SEC 17a-4 式 WORM 审计留存、SR 11-7 式独立验证组织、列级自动血缘平台、tick 级实时血缘。

### 2.2 机制盘点（要点）

11 类机制**全部有真实消费者**（产品面 API/回测链/CLI/UI，或 EOD 运维面每日 DQ 对账流），无完全死码机制。（初判「manifest_hash 留而未用」系仅凭 ADR 文本、未核代码——local-036 专项追查推翻：计算与写时/读时校验均在位，ADR 文本过时已修订；**无「留而未用」机制**。）

真 bug 捕获三富矿（证据链已兑现的回报）：

- **消费端 PIT 批（#628）**：financials 响应恒空、dividend amount 恒 0.0、修订双开区间漏出、NULL 误并事实——生产静默丢失，无证据链则永远不可见；
- **dividend 裁决链（local-013/027/028/030/033）**：56 行假送转三源定性、601939 公告双版本、~1.1k 孪生+53 真冲突、18 组重整裁决，终局 42,096 行离线重放零失败；
- **DQ/运维线**：死配置规则（#529 规则从未生效）、月块日级丢失（#640）、margin 结构性恒空被 SUCCESS 固化。

体量（真实成本）：证据链机制合计约 4 万行 + 102 个 `pytest.mark.pit` 测试文件 + docs/evidence 30+ 归档目录。

### 2.3 UI 暴露审计（要点）

约 12 处全长 `:sha256:` 64 位标识渲染在正文（清单见 §7），集中在证据/研究语义页与首页/portfolio/screener；房内已有正确缓解模式（`shortIdentity` 12 位摘要、`HashRow` 12…8 截断+tooltip、抽屉次级面板）但两套风格并存。系统性根因：OpenAPI 响应 DTO 只返回全长 hash 无摘要字段，前端只能各自截断。契约与 UI 均无 `freeze_id/doc_id/ruling_id` 类内部概念标识——用户不会被要求理解裁决号。

## 3. 总判定

**机制层不是过度设计**：实现的正是业界事故沉淀的五条最小集，全部有消费者、抓 bug 记录密集。「过度」的体感来自两处：呈现层裸 ID（机构审计风直接端给个人用户）与边际扩张惯性（向机构形态继续加留痕）。**裁决：存量机制不动、呈现层收敛、边际加门槛。**

## 4. 逐块判定表

| 子系统 | 判定 | 依据 |
|---|---|---|
| PIT 语义（knowledge date/cutoff/fail-closed） | 保留 | 最小集第 3 条；全链产品消费；#628 批抓 5 个生产静默丢失 |
| freeze/lineage（冻结、分块血缘、快照指纹） | 保留 | 最小集第 2+4 条；快照指纹跟物理字节抓过必炸雷 |
| 数据裁决记录（dividend ruling/公告变体/税会分离） | 保留 | 最小集第 1+5 条的 A 股特化；连续五张 local 票全抓真数据错误 |
| 身份指纹（run/evidence/canonical sha256） | 保留机制 + 收敛呈现 | 机制=轻量 provenance；呈现层 12 处收敛（§7） |
| HITL 承诺/审批留痕 | 保留最小版 + 冻结扩张 | 唯一不在个人最小集的子系统；资金安全最小版受根 AGENTS.md 保护且抓过双记/unledgered 真 bug；不再新增留痕机制 |

R3/R5 认证车道（横跨身份指纹与 HITL 两行）：验收完成后按 §6-④ 裁退役范围。

## 5. 生效规则与精简裁决

**门槛规则（Q5 裁定）**：证据链类机制（新门、新哈希、新档案表、新留痕）同样受根 AGENTS.md「简洁与必要性」管辖——新增前须具名当前消费者（产品或可验证研究/排障问题）并说明收益与维护成本；**不新增第二份权威文本**。

**精简裁决（Q9，全部采纳）**：

- Q9a manifest_hash：~~立票裁决，倾向 ADR 改记「有意惰性」并停写字段~~ **已裁决收官（2026-11-15 local-036）：零读者前提不成立**——写时自校验/读时校验/CLI export/r3-live 逐读校验均在位，ADR 文本过时；裁决=停写否决，仅更新 ADR（Proposed→Accepted+勘误）与本文更正；
- Q9b 前端四个截断工具（shortRunId/shortIdentity/compactIdentity/shortCaseId）合一，随 UI 收敛票做；
- Q9c 哈希家族盘点：只立调研票（13+ 命名族语义重叠排查），有重叠才设计收敛，不预支重构；
- Q9d R3/R5 一次性验收脚手架（acceptance_driver 类）待 #779/#780 收官后裁退役，r5.x 常驻回归保留；
- Q9e 契约层 short 摘要字段：随 UI 收敛票走 contract 流程。

**明确不砍**：HITL 审批复杂度（根 AGENTS.md 明文保护）、102 个 PIT 标记测试（正确性骨干，时长治理另有 #328 线）、docs/evidence 归档目录（零维护成本的留档纪律本体）。

**节奏（Q7）**：继续收完 #766/#768 冻结晋级（正确性地基最后一段），每条裁决按「影响×成本」过滤；local-034/035 为现行队列尾部。

## 6. 立票清单（已落 local-036..039，2026-11-15）

1. **[local-036](../evidence/734-local-handoff/local-tickets/local-036.md) manifest_hash 惰性裁决** · **✅ 已裁决关闭**（2026-11-15：零读者前提被专项追查推翻，停写否决，ADR 修订 Accepted+勘误）；
2. **[local-037](../evidence/734-local-handoff/local-tickets/local-037.md) UI 收敛**：§7 清单 12 处迁 shortIdentity/HashRow 模式 + 截断工具合一 + 契约层 short 摘要字段（走 contract 流程；个别点位可标注例外，如 Agent 控制台排障正文）；
3. **[local-038](../evidence/734-local-handoff/local-tickets/local-038.md) 哈希家族盘点调研** · **✅ 已收官**（2026-11-15：报告 [2026-11-15-hash-family-inventory.md](2026-11-15-hash-family-inventory.md)——六条独立身份轴，重叠仅别名级 5 组+工具层平行 3 处，裁定别名不施工、canonical 编解码三套记技术债带触发条件）；
4. **[local-039](../evidence/734-local-handoff/local-tickets/local-039.md) R3/R5 验收脚手架退役**（条件票，待 #779/#780 收官）。

（local-034/035 已在 734-local-handoff 队列；GitHub 恢复后如需远端票面，四票迁移关联。）

## 7. UI 收敛点位清单（A 类裸全长标识）

| 点位 | 文件 |
|---|---|
| 首页 findings evidence refs 全长 | `apps/web/src/features/home/components/agent-findings-section.tsx` |
| 复盘 evidence id 连接串 | `apps/web/src/features/portfolio/components/account-review-workspace.tsx`、`account-review-return-strip.tsx` |
| Agent 控制台 run_id/证据全长（收敛时评估排障例外） | `apps/web/src/features/agent/components/agent-console-page.tsx`、`agent-author-preview.tsx` |
| 实验 artifact_id+content_hash 全长 | `apps/web/src/features/research/components/experiment-evidence-view.tsx`、`candidate-evidence-drilldown.tsx` |
| 因子诊断 EvidenceRow 全长 | `apps/web/src/features/research/components/factor-diagnostics-view.tsx` |
| Selection LINEAGE 快照 ID 列表 | `apps/web/src/features/selection/components/selection-run-detail.tsx` |
| 研究用例 case_id/selection_run_id/来源快照 | `apps/web/src/features/research/components/research-case-pages.tsx` |
| 组合页 dataset snapshotIds 全长 | `apps/web/src/features/portfolio/components/daily-decision-v3-workspace.tsx` |
| 决策报告 batch_key/artifact_id/checksum | `apps/web/src/features/portfolio/components/daily-decision-workspace.tsx` |
| 图表回测下钻 run_id 标注 | `apps/web/src/features/instruments/components/instrument-chart-view.tsx` |

收敛目标模式（房内已建成）：`shortIdentity` 12 位摘要、`HashRow` 12…8 截断+title tooltip、抽屉/次级面板。
