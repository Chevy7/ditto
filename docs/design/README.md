# Ditto 设计文档索引

当前已实施架构以各包 `AGENTS.md`、机器边界和[架构文档](../architecture/README.md)为准。
目标设计不等于实现完成；任务状态在[本地记录](../evidence/734-local-handoff/README.md)，旧架构材料在 `archive/`。

交互稿的截图、录像和字体不入库（合计约 73 MB），2026-12-18 起放在维护者本机 `~/.local/share/ditto/design/` 下与仓库同名的相对路径里；仓库里的 `review.html`、`first-look.html` 等对照页引用的 `screens/` 目录因此只在本机存在。交互稿的源文件和文字说明在仓库里；`2026-12-15-ditto-workstation-final/` 整个目录，以及调研目录的 `ditto-review.html`、`ditto-evidence.json` 也只在本机（敏感信息扫描对后两个文件报了 `generic-api-key` 误报，没有入库）。

## 评审与探索（未定稿）

- [Ditto V15 工作站交互稿](2026-12-16-ditto-workstation-v15/index.html) · [V14 与 V15 实屏对照](2026-12-16-ditto-workstation-v15/review.html) · [复验记录](2026-12-16-ditto-workstation-v15/README.md) · [最终修改计划](2026-12-16-ditto-workstation-v15-design-plan.md)　可演练分笔退出、候选与已有计划、急跌样本切换。桌面模拟稿，待五人首见和负责人确认。
- [Ditto V14 工作站交互稿](2026-12-16-ditto-workstation-v14/index.html) · [16 项复验与实屏](2026-12-16-ditto-workstation-v14/README.md)　成交确认后切换到登记，买卖草稿分开保存，历史判断关联快照。按比例绘制持有期衰减，局部回测点选保持取景。仅用模拟数据。
- [Ditto V13 工作站交互稿](2026-12-16-ditto-workstation-v13/index.html) · [12 项复验与实屏](2026-12-16-ditto-workstation-v13/README.md)　同批四笔共用资金刻度，全期回测与局部图按日期联动，专注看图常驻停牌状态，同一研究下保留多个观察月。仅用模拟数据。
- [Ditto V12 工作站交互稿](2026-12-16-ditto-workstation-v12/index.html) · [14 项复验与实屏](2026-12-16-ditto-workstation-v12/README.md)　否决前预览组合，区分立即撤销与后续改量，盲测回退保持手位，跨日接续同题不同样本。保留 V11 双主题与 17 个视图。仅用模拟数据。
- [Ditto V11 工作站交互稿](2026-12-16-ditto-workstation-v11/index.html) · [十项复验与实屏](2026-12-16-ditto-workstation-v11/README.md)　从四笔核对、回放判断到隔日接续研究，核对操作对象、比较基准与证据时刻。保留 V10 双主题与 17 个视图。仅用模拟数据。
- [Ditto V10 工作站交互稿](2026-12-16-ditto-workstation-v10/index.html) · [三条复审路径与实屏](2026-12-16-ditto-workstation-v10/README.md)　并列单笔与合计试算，保护图表价签，区分成交日决策和周归因，保留因子研究来源。仅用模拟数据。
- [Ditto V9 工作站交互稿](2026-12-16-ditto-workstation-v9/index.html) · [复审清单与实屏](2026-12-16-ditto-workstation-v9/README.md)　V8 的 17 个视图与 18 项复审建议，覆盖持仓快览、信号核对、因子压力检验与成交日回看。仅用模拟数据。
- [Ditto 盘后研究交互样稿与设计取舍](2026-12-15-ditto-visual-directions/README.md)　市场全景、行业轮动与逐股看图，含浏览器录像和过往对标复查。仅用于选择方向。
- [日用能力与界面设计评审](../research/workstation-ux-2026-12-15/README.md)　2026-12-15 的实屏、验证范围、49 项问题和建议，注明正式入口与隔离构建的差异。

## 当前设计

| 文档 | 用途 |
|------|------|
| [Ditto 个人量化平台四层评审与瘦身重塑蓝图](2026-12-10-ditto-quant-platform-simplification-blueprint.md) | 2026-12-10 四层（数据/因子/回测/策略复盘）深度评审与目标架构蓝图，对应 [ADR 0021](../adr/0021-lean-two-tier-data-lake-and-quant-platform-simplification.md) 与 [local-173](../evidence/734-local-handoff/local-tickets/local-173.md) |
| [Ditto 数据层 v2 完整架构与运行规格](2026-12-10-ditto-data-layer-v2-architecture.md) | 两层极简存储、双时相业务时间 PIT、18 张黄金湖表 Schema、4 波次调度、8 类降级手册与性能预算，对应 [local-174](../evidence/734-local-handoff/local-tickets/local-174.md)–[local-175](../evidence/734-local-handoff/local-tickets/local-175.md) |
| [Ditto Workstation UI/UX v2 架构与交互蓝图](2026-12-10-ditto-workstation-ui-v2-blueprint.md) | 2026-12-10 前后端融合版 UI/UX 规格：单轨 15 路由收口、Graphite G 日夜双主题、四套金融语义色、六大核心工作面与 5 阶段前端垂直切片（吸收并升级 12 月 3 日改版成果） |
| [Ditto 工程底座、AI Coding Harness、CI/CD 与测试体系现代化蓝图](2026-12-11-ditto-engineering-devops-blueprint.md) | 2026-12-11 工程底座与 DevOps 蓝图：14 项 P0/P1 活雷清零、单一控制面、双栈 AI Harness、本地权威覆盖率与量化属性测试金字塔、双层 CI/单源发布与 `tsgo`/`ty`/`tach`/`uv_build` 路线，对应 [local-179](../evidence/734-local-handoff/local-tickets/local-179.md)、[local-174](../evidence/734-local-handoff/local-tickets/local-174.md)–[local-177](../evidence/734-local-handoff/local-tickets/local-177.md) 与 [local-180](../evidence/734-local-handoff/local-tickets/local-180.md) |
| [Graphite 全站 Design Token 调整建议](2026-12-03-graphite-token-change-review.md) | 2026-12-03 视觉证据与实测：G「矿蓝 × 中性灰」日夜色值、图标与选中行对比度（设计方向已并入 2026-12-10 UI v2 蓝图） |
| [当前设计 Token 与工作站成稿差距](2026-12-03-workstation-design-token-assessment.md) | 2026-12-03 竞品与原型实测：Today A、研究比较、周复盘 B 跨零资金图与排印对比（已并入 2026-12-10 UI v2 蓝图） |
| [全站产品设计与功能评估](2026-12-03-workstation-product-assessment.md) | 2026-12-03 基线评估：旧 39 业务入口与五域现场问题（双版与旧路由保留策略已由 2026-12-10 UI v2 蓝图取代） |
| [个人量化工作站设计复评](2026-12-03-personal-quant-workstation-review.md) | 2026-12-03 交互评审：ChartingLens/Vela 范式、回测比较首屏图稿与启发式基线（已并入 2026-12-10 UI v2 蓝图） |
| [2026-11-17-personal-quant-data-architecture.md](2026-11-17-personal-quant-data-architecture.md) | 数据架构设计依据；纯 A 股普通研究已实施，当前范围和验收进度见 [local-050](../evidence/734-local-handoff/local-tickets/local-050.md) |
| [2026-08-31-ditto-personal-quant-workstation-system-design.md](2026-08-31-ditto-personal-quant-workstation-system-design.md) | 历史产品/系统设计来源；旧绿地重建和 Agent 排期不覆盖后续已确认边界 |
| [unified-feature-factor-engine/](../../packages/features/docs/design/unified-feature-factor-engine/README.md) | 统一因子/特征引擎设计（表达式编译、物化、IC、PIT 一致性） |
| [2026-09-17-design-queue-decisions.md](2026-09-17-design-queue-decisions.md) | 2026-09 全景评审设计队列裁决（图表/交互/Screener/D17 会话/ML/文本因子，跟踪 epic #192） |

## 归档设计（旧架构时期）

以下文档撰写于旧 engine/analytics/infra/interfaces 架构时期，已于 2026-07-15 归档至 [`archive/`](archive/)，仅作历史参考：

| 文档 | 主题 |
|------|------|
| [archive/PRD.md](archive/PRD.md) | 产品需求文档（产品路线已被 [母版路线图](../roadmaps/ditto-development-roadmap.md) 取代） |
| [archive/01_system_design.md](archive/01_system_design.md) | 旧系统架构（分层、目录、领域模型） |
| [archive/02_data_design.md](archive/02_data_design.md) | 旧数据层（存储、PIT、复权、DQ） |
| [archive/03_engine_design.md](archive/03_engine_design.md) | 旧引擎层（Regime/Factor/Backtest/Risk） |
| [archive/04_deployment_topology.md](archive/04_deployment_topology.md) | 旧部署拓扑 |
| [archive/05_observability.md](archive/05_observability.md) | 旧可观测性方案 |
| [archive/06_roadmap.md](archive/06_roadmap.md) | 旧路线图（Phase 0-3） |
| [archive/07_research_playground.md](archive/07_research_playground.md) | 旧研究环境 |
| [archive/08_risk_constitution.md](archive/08_risk_constitution.md) | 风险宪法 |
| [archive/09_data_quality_design.md](archive/09_data_quality_design.md) | 旧 DQ 设计 |
| [archive/10_data_ingestion_scheduler_design.md](archive/10_data_ingestion_scheduler_design.md) | 旧摄取调度 |
| [archive/11_interfaces_architecture.md](archive/11_interfaces_architecture.md) | 旧 Port 层架构 |
| [archive/12_quant_architecture_alignment.md](archive/12_quant_architecture_alignment.md) | 行业架构对标（LEAN/Zipline/Qlib） |
| [archive/13_golden_dataset_design.md](archive/13_golden_dataset_design.md) | 黄金数据集设计 |

## 相关文档

- [架构规范](../architecture/README.md) — 当前架构权威来源
- [ADR](../adr/README.md) — 架构决策记录
- [计划文档](../plans/README.md) — 实施计划
