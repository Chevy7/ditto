# 本地票与规划归整（2026-11-17）

审查基线：`e244e3810`。按用户要求，仅本地处理新数据架构引起的关闭、改写和依赖调整；未访问 GitHub、修改产品代码、写真实数据或重跑产品验收。核查票内交付附录、关键源码、提交祖先及持久证据，区分历史交付与本轮验证。

本文件是本次处置快照；持续状态只维护在[本地票入口](README.md)及票面，不另立台账。数据主线唯一实施合同为 [local-050](local-tickets/local-050.md)，仍是待实施，从迭代 0 开始。

## 处置结论

- **两张转交关闭**：local-042 的未修复估值差异并入阶段 2；local-043 的未完成全窗终验转阶段 4，旧执行票替代关闭。两者均不是验收通过。
- **六张旧票头纠正**：local-001/002/003/040/041/044 按既有交付和历史验收记完成。重复旧 checklist 亦按证据归整，未重新宣称当前测试通过。
- **六张本地票继续开放或待条件**：local-020、035、037、039、045、050。#779/#780 的本地副本继续开放；774–778 保留旧实现完成，新消费者回归归 050。
- **旧方向停止排期**：逐 run 冻结收官、等扫参再做 pin、随机抽查完整性、最近 N 版源观察 GC、独立血统索引和 feature store 不再沿旧建议立票。构建/读取优化、分区布局与校验成本由 050 的基准决定。
- 已拒绝/有条件关闭的事项不重开；未消除的源冲突、覆盖缺口、连续运行、真人签收与发布限制继续保留。

执行顺序：050 阶段 0 → 阶段 1（与 045 历史补数入口一起验收）→ 阶段 2（含 042，结果查询与 035 一起验收）→ 阶段 3 → 阶段 4（含 043）。035/045 可先行独立修复；037 展示收敛与 020 连续观察可独立推进。新架构候选经适用技术验收后进入 779/780，050 不反向依赖真人签收。039 仍在二者之后。

## 全部现存本地票

49 个票面：001–045、047–050；046 只有历史提交摘要提及，没有票面，保留编号、不猜内容。下表“保留完成”只承认历史证据；“保留关闭”包含用户已决定不做或触发后重开，并不等于实现。

| 票 | 本次处置 | 保留的责任或边界 |
| --- | --- | --- |
| [001](local-tickets/local-001.md) 同日登记除息 | 纠正为完成关闭 | 原语义阻断解除；ETF 全窗未因此通过 |
| [002](local-tickets/local-002.md) 冻结内存 | 纠正为完成关闭，调整目标 | grid 内存问题已有证据；旧 scratch 实现不约束新版，RSS/等价经验进入 050 |
| [003](local-tickets/local-003.md) 四项数据缺口 | 纠正为调查/裁决/实现完成 | 修正坏链接；“裁决忽略”改为调查结案但运行拒绝，012/014 后续已交付 |
| [004](local-tickets/local-004.md) 再冲正 UI | 保留完成，校正旧 AC | 理由、幂等和更正链保障不动 |
| [005](local-tickets/local-005.md) Paper 逐单来源 | 保留完成 | 数据版本不能替代回执逐单来源 |
| [006](local-tickets/local-006.md) 信号建议面板 | 保留完成 | 人工逐笔确认不变；旧 README 待实施仅历史 |
| [007](local-tickets/local-007.md) 拒绝证据持久化 | 保留裁决关闭 | 不借新目录扩建拒绝事件平台 |
| [008](local-tickets/local-008.md) 部分快照端点 | 保留裁决关闭 | 客户端目录推导不代替服务端消费资格门 |
| [009](local-tickets/local-009.md) 复盘计划引用 | 保留完成，校正旧 AC | 持久引用和幽灵引用拒绝不变 |
| [010](local-tickets/local-010.md) 身份格式 | 保留完成 | 格式校验不等于引用存在性校验 |
| [011](local-tickets/local-011.md) 波动率 Decimal | 保留裁决关闭 | 统计权威和重开条件不变 |
| [012](local-tickets/local-012.md) 完成证据 | 保留完成，历史化单消费者说明 | 完成证据/幂等迁入发布；旧坏快照不可恢复 |
| [013](local-tickets/local-013.md) dividend 补证 | 保留完成，校正旧 AC/阻断描述 | 覆盖通过不等于整个回放完成 |
| [014](local-tickets/local-014.md) pre-2016 status | 保留完成 | 489 日回补为历史证据，非源端天然不可服务 |
| [015](local-tickets/local-015.md) 上进位碎份 | 保留条件关闭 | 源冲突更正才重开，拒绝边界仍在 |
| [016](local-tickets/local-016.md) cycle≥2 | 保留条件关闭 | tripwire 与触发后重开继续有效 |
| [017](local-tickets/local-017.md) 集成测试 token | 保留完成，校正重复 AC | 有 token 真调用、无 token 明确 skip |
| [018](local-tickets/local-018.md) DTO 格式不对称 | 保留条件关闭 | 直写新消费者出现才重开 |
| [019](local-tickets/local-019.md) 慢任务超时 | 保留完成，补尾巴关联 | 对账解耦已由 031 完成 |
| [020](local-tickets/local-020.md) margin 晚间刷新 | 保留开放，纠正 AC | 代码完成，3 交易日证据待验；晨窗真迟到仍报警 |
| [021](local-tickets/local-021.md) 空载荷 schema | 保留完成，校正旧 AC | 同窗多标的空观察身份问题未由旧修复消除；050 区分观察与内容 |
| [022](local-tickets/local-022.md) fund_div 字段 | 保留完成，校正旧 AC | 050 必须在有损折叠前留源值，既有折叠有版本 |
| [023](local-tickets/local-023.md) share_float 字段 | 保留完成 | 持有人身份与修订保留，不顺带扩建消费者 |
| [024](local-tickets/local-024.md) namechange 窗口 | 明确调查完成、缺口保留 | 迟补旧公告/NULL 公告未修复，发布不可掩盖 |
| [025](local-tickets/local-025.md) 类型门 | 保留完成 | 历史 91→0 不当本轮 HEAD 检查结果 |
| [026](local-tickets/local-026.md) lineage 优化 | 保留完成，校正 AC/标题 | cap 已否决；日期轴、有界内存和等价反例保留 |
| [027](local-tickets/local-027.md) 缺除息日 | 保留完成 | 事件裁决及原观察不变；解释版本固定 |
| [028](local-tickets/local-028.md) 双公告 | 保留完成，纠正待源方标题 | 源方答复是未来复核触发，不再阻塞当前关闭 |
| [029](local-tickets/local-029.md) 税会分离 | 保留完成，补后续阶段验收 | 033 已越过本门；不改变资金/税务政策 |
| [030](local-tickets/local-030.md) dividend 冲突 | 保留完成，校正旧 AC/残留 | 后续残留已由 033 收口，选版与裁决继续版本化 |
| [031](local-tickets/local-031.md) EOD 解耦 | 保留完成，校正旧 AC | 单任务失败隔离、对账执行与失败可见性保留 |
| [032](local-tickets/local-032.md) naive 时间排序 | 保留关闭，删矛盾 open 句 | aware 防线放宽才重开 |
| [033](local-tickets/local-033.md) 18 组裁决 | 保留完成 | 人工依据、合并公告与防双计不丢；既有建模边界不自动消失 |
| [034](local-tickets/local-034.md) 大证据文件化 | 保留完成 | 持久化通过；查询超载仍归 035 |
| [035](local-tickets/local-035.md) 查询超载 | 独立开放、细化验收 | 阶段 2 依赖；有界摘要/稳定分页、完整性及真实内存/响应成本 |
| [036](local-tickets/local-036.md) manifest_hash | 保留裁决关闭 | 零读者前提已推翻，不删有效完整性校验 |
| [037](local-tickets/local-037.md) UI 标识 | 独立开放、缩小方案 | 统一已有前端格式，保留完整值；默认不加 DTO 派生字段 |
| [038](local-tickets/local-038.md) 哈希盘点 | 保留研究完成 | 不顺带统一账本/策略/Agent 独立身份 |
| [039](local-tickets/local-039.md) 脚手架退役 | 保留条件票 | 779/780 后核查新旧消费者与独有保障 |
| [040](local-tickets/local-040.md) 停牌编码 | 纠正为完成关闭 | 归一/重复键/无锚拒绝作为共享消费回归 |
| [041](local-tickets/local-041.md) 停牌锚回补 | 纠正为完成关闭 | 实际锚为 2010 年，历史补数不重新执行 |
| [042](local-tickets/local-042.md) 活体估值差异 | 并入关闭，未修复 | 050 阶段 2 必测跨除息估值、锚与现金一致性 |
| [043](local-tickets/local-043.md) 七层链终验 | 旧执行票替代关闭 | 代码/数据完成；未完成全窗责任转 050 阶段 4 |
| [044](local-tickets/local-044.md) 三轴预检 | 纠正为完成关闭 | 仍是近似诊断，不能直接作发布 QC |
| [045](local-tickets/local-045.md) 退市单票摄取 | 独立开放、细化身份 | 阶段 1 依赖；按历史身份/日期解析，歧义拒绝、幂等与 DQ 不降级 |
| [047](local-tickets/local-047.md) 架构地图 | 保留已转规格 | 不重建第二份实施状态 |
| [048](local-tickets/local-048.md) 存储研究 | 保留研究完成 | 一手研究完成不等于性能实测 |
| [049](local-tickets/local-049.md) PIT 研究 | 保留研究完成 | 时间/重放边界与实际验证分开 |
| [050](local-tickets/local-050.md) 架构规格 | 更新责任、保持待实施 | 吸收 042/043，关联 035/045，旧消费者合同与限制继续测试 |

## 远端票的七份本地副本

| 副本 | 本次处理 |
| --- | --- |
| [774](tickets/774.md) | 保留旧实现完成；人工条件模拟非行情认证，不新增数据发布硬依赖 |
| [775](tickets/775.md) | 保留完成；新数据身份、用途与授权回归归 050 阶段 2 |
| [776](tickets/776.md) | 保留完成；固定输入恢复、不重复记账归阶段 2/4 |
| [777](tickets/777.md) | 保留完成；估值版本、缺腿比较与旧账本不变归阶段 2 |
| [778](tickets/778.md) | 保留完成；复盘旧证据重开与修正关联归阶段 2/4 |
| [779](tickets/779.md) | 保持开放；新候选等待适用技术证据，真人签收/日用周期不可代答 |
| [780](tickets/780.md) | 保持开放；保留 779/711，增加新架构候选的 050 完成依赖 |

[HITL 预研](hitl-exploration-notes.md) 标为实施前历史，不能凭旧 PARTIAL/MISSING 重新开启 774–778。仅有远端编号而缺本地完整正文的 #711、#808/#810、#819、#821 等旁支，本轮保留待恢复核验，不推断已完成或关闭。

## 计划与设计全量适用性

盘点非 archive 的 `docs/plans/` 全部 28 文件；相关数据、版本、恢复段落深读，未重新审计所有历史实现。历史分类只表示不据旧状态重新排期，仍生效的业务不变量和独有保障不能删除。统一索引已改为当前本地 tracker，不批量重写历史正文或创建新票。

| 文件（`docs/plans/`） | 分类/处理 |
| --- | --- |
| [2026-06-02-software-quality-evaluation-framework.md](../../plans/2026-06-02-software-quality-evaluation-framework.md) | 自评参考，非数据架构施工计划；保留，不由旧分数证明新架构 |
| [2026-07-10-capability-benchmark-design.md](../../plans/2026-07-10-capability-benchmark-design.md) | 旧能力与全品类目标快照；在 plans 索引标明历史基线，正文保留，不重启全球化/10分路线 |
| [2026-07-10-phase-a-implementation-plan.md](../../plans/2026-07-10-phase-a-implementation-plan.md) | 已明确 DEPRECATED；保持历史迁移索引 |
| [2026-07-10-r1-implementation-plan.md](../../plans/2026-07-10-r1-implementation-plan.md) | 旧任务 COMPLETED；保留证据来源，不重开任务 |
| [2026-07-15-docs-archive-cleanup-design.md](../../plans/2026-07-15-docs-archive-cleanup-design.md) | 旧文档归档设计；与现 repository lifecycle 不同，不因“待执行”开启清理；与本轮无关 |
| [2026-07-17-r2-data-product-design.md](../../plans/2026-07-17-r2-data-product-design.md) | 旧数据设计来源，实际身份/PIT/许可保证可复用；旧实现结构与当前部署状态不支配新规格；索引标用途 |
| [2026-07-18-r2-data-product-implementation-plan.md](../../plans/2026-07-18-r2-data-product-implementation-plan.md) | 16项旧实现完成记录；release 证据记录保留，迁移/重构不照旧任务再做 |
| [2026-07-19-r3-a-share-research-strategy-governance-design.md](../../plans/2026-07-19-r3-a-share-research-strategy-governance-design.md) | 策略资格/治理合同来源仍可复用；新的数据 release 不代替 certified_snapshot、PIT、holdout |
| [2026-07-19-r3-a-share-research-strategy-governance-implementation-plan.md](../../plans/2026-07-19-r3-a-share-research-strategy-governance-implementation-plan.md) | 旧实施/审计反转记录；只保留历史，不重算它的旧 G2 状态作为本次工作 |
| [2026-07-19-r3-task7-schema-approval.md](../../plans/2026-07-19-r3-task7-schema-approval.md) | 历史专项授权证据；不得外推本次真实迁移授权 |
| [2026-07-24-r3-task16b-17-wiring-design.md](../../plans/2026-07-24-r3-task16b-17-wiring-design.md) | 旧接线交付来源；本轮不重开 |
| [2026-07-27-r3-evidence-collection-closure-design.md](../../plans/2026-07-27-r3-evidence-collection-closure-design.md) | 旧 evidence 装配设计，虽写 READY 也不成为活跃施工；现有治理合同复用 |
| [2026-07-27-r3-evidence-collection-closure-plan.md](../../plans/2026-07-27-r3-evidence-collection-closure-plan.md) | 旧工程完成/live 状态反转记录；历史保留 |
| [2026-07-28-r3-w5-frontend-wiring-design.md](../../plans/2026-07-28-r3-w5-frontend-wiring-design.md) | 旧跨仓接线/验收历史；本轮无新增前端平台 |
| [2026-07-30-r3-completion-and-g2-closure-implementation-plan.md](../../plans/2026-07-30-r3-completion-and-g2-closure-implementation-plan.md) | 旧 G2 收口计划；顶部 READY 为当时状态，不当新 backlog |
| [2026-08-04-r4-portfolio-risk-design.md](../../plans/2026-08-04-r4-portfolio-risk-design.md) | 已明确被 08-10 取代；不动 |
| [2026-08-04-r4a-cvxpy-portfolio-optimization-plan.md](../../plans/2026-08-04-r4a-cvxpy-portfolio-optimization-plan.md) | 同上；不新增 solver/依赖 |
| [2026-08-10-r4-portfolio-risk-g3-execution-plan.md](../../plans/2026-08-10-r4-portfolio-risk-g3-execution-plan.md) | 风险/优化合同设计来源；与新数据版有关的只有输入绑定，不改变数值、账户与风险业务规则 |
| [2026-08-12-r5-governed-quant-research-agent-design.md](../../plans/2026-08-12-r5-governed-quant-research-agent-design.md) | 保留 Agent 安全/审批设计；不将 Agent 放回当前数据重构必做范围 |
| [2026-08-12-r5-governed-quant-research-agent-implementation-plan.md](../../plans/2026-08-12-r5-governed-quant-research-agent-implementation-plan.md) | 明确 38/38 完成的历史来源；不重启实施/验收脚手架 |
| [2026-08-18-agent-presentation-projection-architecture.md](../../plans/2026-08-18-agent-presentation-projection-architecture.md) | 旧 Agent 展示设计来源；与数据性能架构无关，保留，不因 approved 标记自动排期 |
| [2026-08-25-integrated-product-roadmap.md](../../plans/2026-08-25-integrated-product-roadmap.md) | 明确历史路线；仅修当前入口链接，正文保留 |
| [2026-08-31-ditto-personal-quant-workstation-implementation-plan.md](../../plans/2026-08-31-ditto-personal-quant-workstation-implementation-plan.md) | 明确历史工作站完成记录；仅修当前入口，新架构验收另算 |
| [2026-09-08-ci-optimization-plan.md](../../plans/2026-09-08-ci-optimization-plan.md) | 旧 CI 方案/实测快照；现行 CI 以 workflows/governance 为准，本次数据架构不改 CI |
| [2026-09-08-harness-and-repository-governance.md](../../plans/2026-09-08-harness-and-repository-governance.md) | 设计访谈来源；GitHub 常态约定由当前 issue-tracker 离线例外解释，不重写用户过去决定 |
| [2026-09-27-experiment-read-path-trust-model.md](../../plans/2026-09-27-experiment-read-path-trust-model.md) | 已实施的已验证冻结对象缓存先例，与 local-050 完整性复用方向一致；保留并可引用，无需重构 |
| [README.md](../../plans/README.md) | 当前入口，已改离线权威与历史适用性说明 |
| [task-template.md](../../plans/task-template.md) | 当前提纲，已使“权威记录位置”支持现行本地模式 |

非 archive 的 `docs/design/` 4 份 Markdown 和唯一长期路线图也已核对；另有一份历史 DOCX 文件登记保留：

| 文件 | 处理 |
| --- | --- |
| [设计索引](../../design/README.md) | 修正“全目录旧架构归档”的失效说明，加入当前设计与 050，区分目标与已实施 |
| [08-31 系统设计](../../design/2026-08-31-ditto-personal-quant-workstation-system-design.md) | 加适用性；旧绿地清空/重拉假设不适用于本次保留承诺，旧授权不外推 |
| [09-17 设计队列](../../design/2026-09-17-design-queue-decisions.md) | 保留业务决定；旧 ML/文本/Agent 队列不自动并入新架构，不猜远端状态 |
| [11-17 数据架构](../../design/2026-11-17-personal-quant-data-architecture.md) | 已明确设计理由与 050 实施权威，无需复制本轮票状态；仍未实施 |
| [08-30 系统设计 DOCX](../../design/2026-08-30-ditto-personal-quant-workstation-system-design.docx) | 历史文档保留、不作当前任务状态权威；本轮未重审或修改二进制正文 |
| [长期路线图](../../roadmaps/ditto-development-roadmap.md) | 补当前本地入口和数据方向，旧 R0–R6/评分/PASS 按历史保留 |

## 研究与现行合同的衔接

| 来源 | 处理与保留边界 |
| --- | --- |
| [11-15 ROI 裁决](../../research/2026-11-15-evidence-chain-roi-verdict.md) | 顶部限定“存量机制不动”的适用范围；正确性保障保留，逐 run 实现形式被替代，036–039 独立归属不变 |
| [11-17 架构简报](../../research/2026-11-17-architecture-verdict-brief.md) | 旧候选/待裁决清单停止作为施工计划，真跑状态转 043/050；不删当时讨论 |
| [11-17 冻结研究](../../research/2026-11-17-freeze-architecture-research.md) | 补 checksum/frozen_at 与性能方向勘误指针，旧 pin 不再等待触发 |
| [11-17 回测路径研究](../../research/2026-11-17-backtest-data-path-research.md) | 指向后续一手证据，替代三层/抽查/feature store 等原建议；版本回溯与 PIT 分开 |
| [存储证据](../../research/2026-11-17-personal-data-storage-evidence.md)、[PIT 证据](../../research/2026-11-17-pit-release-semantics-evidence.md) | 保留已完成研究，不冒充实测或实施完成 |
| [测试指南](../../engineering/testing.md) | 明确旧“不做 pin”已被目标规格替代；当前源码仍旧路径，实施批同步合同；变输入禁续跑继续保留 |
| [三类历史运行证据](../research-2014-766-768/README.md) | 增最新接手指针，旧阻断史保留；未改 real-runs JSON，ETF 源冲突及退出日期缺证仍真实存在 |
| [47 项就绪基线](../../data/readiness-freeze-2026-11.md) | 保留范围/身份/用途/新鲜度及未认证限制，发布性能不证明 47 项全就绪；不隐式扩范围或缩分母 |
| [源接口坑清单](../../data/tushare-interface-pitfalls.md) | 保留源事实；成功空/部分响应不等于覆盖完成的责任明确进入 050 测试 17；不猜其旧“立票”是否就是缺失 046 |

本轮没有退役任何历史文件或有效保障，也没有把源端纠错、数据准备完成、CODE/TEST/CONTRACT、LIVE、DOGFOOD 混为同一完成状态。未来仍由对应验收证据决定关闭，不能沿用本次文档归整结果充数。


## 本轮验证

- 三路只读复核覆盖本地票两组与规划/副本，发现的状态矛盾和验收措辞已修正：040 原阻断状态、021 物理 schema、022 DQ 未扩展、013 覆盖门与完整阶段的区别。
- 49/49 现存本地票与 28/28 计划 Markdown 均有逐项处置；046 保留缺失编号，转交/开放状态无误。
- 本轮修改的 Markdown 本地链接与 `git diff --check` 已检查；顺修历史研究 README 的 5 处 ADR 相对路径。
- 未执行产品测试、性能基准、真实全窗或连续运行；未修改远端记录、提交或推送。
