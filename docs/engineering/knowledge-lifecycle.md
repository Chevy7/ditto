# 仓库知识归属与生命周期

[文档索引](../README.md)统一导航，跨项目规范在根 `docs/`，局部说明靠近所属模块 owner。
[ADR 0013](../adr/0013-repository-knowledge-lifecycle.md) 记录治理取舍；当前活跃开发任务规格、依赖和交接统一维护在 [`docs/tasks/`](../tasks/README.md)（见 [任务记录约定](../agents/issue-tracker.md)），长期架构、操作手册、核心设计蓝图与精简 ADR 留在仓库。
检索先从当前活跃入口和模块 `AGENTS.md` 开始；所有已淘汰历史材料退出当前工作树，不与现行规范混居。

## 按用途决定归属

| 材料 | 保留与处置依据 |
|---|---|
| 当前规范/手册 | 每条规则只保留一个权威事实源，索引仅链接；实现演进时同步刷新对应事实源 |
| ADR / 核心架构设计 | 保留决策背景与取舍于 `docs/adr/`，被后续决策覆盖时在顶部状态与索引显式标明 `Superseded` / `Amended` |
| 生成器输入 / 契约 / 测试金样 | 按真实消费者归属管理；移动或退役必须同步代码、脚本、测试与哨兵校验 |
| 代码直接引用的规则与审计证据 | 保存在 `docs/evidence/`（如 A 股板块交易规则、历史费率分段、Data Lake v2 26 表实盘 SLA 矩阵） |
| 完整发布证明 | 随 GitHub Release / GHCR OCI attestation 长期保存（SPDX SBOM、`SHA256SUMS`、Sigstore 证明） |
| 已被取代的普通历史文档与已结项旧票 | 确认零代码/测试消费者后通过 `git rm` 退出当前工作树，不再堆砌新的 `archive/`；需要回溯时经 Git 历史读取 |
| 本地环境 / 缓存 / 真实数据状态 | 严格区分可再生缓存（`build/`、`.cache/`、`__pycache__/`）与 **RPO=0 不可再生数据（`data/workstation/`、`data/reference/`）**、本地配置（`.env`）及个人研究草稿 |

> **2026-12-19 全仓清洗恢复基线**：早于 [ADR 0021](../adr/0021-lean-two-tier-data-lake-and-quant-platform-simplification.md)–[0024](../adr/0024-five-domain-storage-layout-three-sqlite-and-metadata-retirement.md) 的历史设计、旧 `archive/`、Data Lake v1 文档、根 `artifacts/acceptance/` 旧 R2/R3/RC1 报告及 `734-local-handoff/` 208 份已结项/已淘汰票据均已核实零运行时消费者并退出工作树；如需查阅原文，使用 `git show 782f3a22c:<old-path>`。

## 移动与退役核查纪律

批量移动或退役文档/制品前，必须使用 `rg` 全仓核查源码字符串引用、生成器、单元测试、`.knowledge-policy.toml`、`.gitleaksignore`、`.pre-commit-config.yaml`、`Taskfile.yml` 与 CI 工作流（如 `security-quick.yml` lychee 扫描列表），并在变更后运行真实门禁（`task harness-check`、`task arch-check` 等）验证零断链与零指纹漂移。

## 本地处置

清理本机未跟踪目录前，先核对是否存在运行中的服务或跨 worktree 引用，并严守 [ADR 0024](../adr/0024-five-domain-storage-layout-three-sqlite-and-metadata-retirement.md) 存储保护边界：

- **可随时安全清理的再生输出**：`build/`、`dist/`、`htmlcov/`、`coverage.*`、`.pytest_cache/`、`.ruff_cache/`、`.hypothesis/`、`.tach/`、`test-results/`、`playwright-report/`、`**/__pycache__/`、遗留 `*.egg-info`（由 `task clean` 覆盖主要项）。
- **严禁随手删除的保护项**：`data/workstation/`（含 `workstation.sqlite` 与 `attachments/`，RPO=0）、`data/reference/`（`reference.sqlite`，RPO=0）、`.env`、系统 Keychain/keyring 凭证及未提交的个人研究脚本。`data/lake/` 与 `data/catalog/` 虽可重拉重建，但全史回补耗时较长，未获明确指示不清理。

## 轻量防漂移

- **关键指令与核心工程文档链接保活**：`task harness-validate`（`tooling/agent_harness/validate.py`）在本地与每次相关 PR 中自动校验根/包级 `AGENTS.md`、`CONTEXT.md`、`docs/engineering/{agent-harness,toolchain,testing}.md` 与 `.agents/skills/**/*.md` 的全部仓内链接、章节锚点及 `policy.py` 高风险路径存活。
- **全仓活跃文档链接巡检**：`security-quick.yml` 的每周 `lychee` 作业扫描全部活跃文档域。
- **机器输入位置哨兵**：根 `.knowledge-policy.toml` 的 `machine_inputs` 守护跨栈契约与 Web 权威产品/设计规范文件不被误删或误移。
