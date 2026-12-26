# 0023 - 交付可靠性收口、退役全局 Merge Freeze、服务端 Ruleset 加固与废除 15K 硬行号卡线

**状态**：Accepted（2026-12-26 局部修订第 2 节）

**日期**：2026-12-15

## 背景

在 [ADR 0022](0022-engineering-sealoff-single-package-pnpm-and-embedded-scheduler.md)（`local-181`–`local-186`，PR #47–#53）完成 Python 单包、原生 `tach`、单一 `Node 24 + pnpm 10` 运行时、嵌入式 APScheduler 3.11、分级核心热备与测试金字塔提速后，2026-12-15 由两组独立复审（四维全景复审 + 独立实测复评）对照 `main@4072d906c` 与线上 GitHub/本机运行实况得出高度一致结论：

- **技术架构与核心选型已稳定过关**，不再启动任何大规模换栈或工具链重构；
- **实际交付保证仍存在必须立即封堵的硬伤**，暂不提前签发 A+ 封板：
  1. **账本恢复失败回滚漏洞与运行时接缝错位**：隔离实验已复现，当 SQLite 替换后校验抛错或附件恢复抛错时，回滚清单尚未登记当前数据库，导致真实账本被静默覆盖；同时存在 macOS `spawn` 子进程丢失内存态 Keychain 预加载缓存、Docker 256 MiB `/tmp` 绕过热备空间熔断、`/system` 按钮/`doctor`/Wave 3 备份两套服务脑裂、`python -m ditto_apps.main` 必崩、旧版 `metadata.sqlite` 升级双陷阱及休眠唤醒首次失败当日永不重试。
  2. **GitHub 服务端保护缺失与 Merge Freeze 状态机过度复杂且存在并发竞态**：线上 `ditto-main` Ruleset 当前仅生效禁止删除与禁止强推，未启用强制 PR 与强制 `CI gate`；而 `#538` 引入的全局仓库变量 `DEEP_LAYER_MERGE_FREEZE` 不仅在隔离复现中存在双主干并发写入丢车道竞态、强绑定具备写权限的 `DITTO_AGENT_PAT`，且最新两次 PR 实测完整 Deep CI 只比 Fast CI 多等 **64–70 秒**，继续维护复杂全局冻结状态机得不偿失。
  3. **硬性 15,000 LOC 红线触发古德哈特定律反噬**：为将 `tooling/` 硬卡进 `≤15,000`（实测 `14,997`，仅余 3 行），工具单测函数被压缩 83%（535 → 90 个巨型函数），连带删去关键安全与跨工作树回归测试并压缩 `policy.py`，直接导致 11 处已复现的 PreToolUse 绕过回退与 1 处误杀。
  4. **本机实盘代差、端口冲突与跨架构发布闭环未验证**：本机实际运行服务仍停在 `7f221adc9`（落后主干 38 笔提交），且新版默认 8000 端口已被同机 GoalX 占用；`uv.lock` 存在 47 个包跨 `linux/amd64` 与 `arm64` 版本分裂；`release.yml` 存在“扫描/冒烟后再二次重建推送”的制品摘要漂移并丢弃了 `linux/arm64` SBOM；Agent 轨迹 Eval 存在未提交补丁导致 `git diff` 泄题、基线缺少两个新 Skill 及零真实模型盲测。

维护者于 2026-12-15 拍板：保持现有技术栈不动，暂停一切大规模工具链折腾，正式**退役 `DEEP_LAYER_MERGE_FREEZE`**、**开启 GitHub 服务端规则集**、**废除硬性 15K LOC 指标**，集中通过四批精准收尾（`local-187`–`local-191`）彻底闭环交付可靠性后，全面回归数据、因子、策略与实盘交易主业。

## 决策

### 1. 退役 `DEEP_LAYER_MERGE_FREEZE`，转为“PR 并行等待适用深度门 + GitHub 服务端 Ruleset”

- 正式**退役全局仓库变量 `DEEP_LAYER_MERGE_FREEZE`、`freeze-manager` 作业及 `ci-gate`/`release.yml` 中的冻结状态查询逻辑**，消除并发更新丢车道竞态，并彻底解除常规 CI 对具备仓库变量写权限的 `DITTO_AGENT_PAT` 强依赖（`notify.yml` 如保留 dispatch 仅作可选低权通知）。
- PR 阶段由 `ci.yml`（快速门）与 `deep-ci.yml`（适用 PR 深度门，含 `system-e2e` / `container-smoke` / `security-full`）**并行运行**，合并前同时等待 `CI gate` 与 `Deep CI gate` 绿灯（实测仅比快门多等 ~65 秒）；`macos-15` 与周度全量扫描继续留在主干 `push` / `schedule` 上控制正式发布资格，且纯文档/纯技能主干推送跳过 `macos-15`。
- 在 GitHub 服务端 `ditto-main` Ruleset 启用单人仓库适用的硬约束：**禁止删除、禁止强推、强制通过 PR（0 人工审批要求）、强制必需状态检查（`CI gate` 与 `Deep CI gate`）、强制线性历史**，并明确记录紧急故障修复通道与规则变更审计。

### 2. 废除 `tooling/ ≤ 15,000 LOC` 硬卡线，改以防线完备度与效果指标治理

- 停止把 `tooling/` 行数（15,000 / 8,500）作为硬性验收红线，严禁为凑行号牺牲代码可读性、压缩巨型单测函数或删减安全回归用例。
- 改用真实工程效果指标持续度量 Harness 与工具链健康度：**零重复规则源、本地与 CI 反馈耗时、PreToolUse 零已证实绕过与零误杀、本地与远端统一 JUnit 执行证明、真实增量选测准确率与真实模型盲测 Pass@1**。

**2026-12-26 修订 · local-235**　保留以上原始度量及历史绕过、误拦的记录。随着 Ditto 的 PreToolUse、PostToolUse 与 Stop 注册和程序一起退役，停止以 PreToolUse 绕过数和误杀数衡量当前保障。其余指标不变。后续核对仓库交付物与新会话的实际来源，记录保留门禁的正反例及人工操作风险。危险命令、环境改动和未授权写入失去本项事前拦截。持有人写前核对授权，待提交差异由 `check-changed` 校验。Git 与远端保护不能撤销本机损失。具体边界见[安全说明](../../SECURITY.md)和[单写者流程](../engineering/agent-harness.md#integrator-单写者-lease)。

### 3. 账本零覆盖底线、单一备份真相源与同机端口隔离

- 修复恢复事务回滚时序缺陷：任何数据库替换前先登记回滚快照，且附件/产物恢复失败必须同步回滚已替换的 SQLite 文件；全部暂存目录迁至目标卷内受 `2 GiB` 剩余空间熔断管辖，摆脱容器 `/tmp` 256 MiB 限制。
- 将定时波次、`doctor`、`/system` UI 备份接口与 CLI 全部统一收口至单一 `WorkstationBackupService`（并透传 `DITTO_TRADING_SQLITE_PATH`），彻底消除新旧两套备份服务脑裂；同步修复 macOS `spawn` 子进程密钥透传、旧版 `metadata.sqlite` 平滑升 `v1`、SQLite `as_uri()` 转义、JSON 日志 `default=str`、单 worker 入口守卫及休眠唤醒短退避重试与前一日收盘回看。
- 为避免与本机常驻 GoalX 冲突（已占 `127.0.0.1:8000`），将 Ditto 本机 macOS 生产工作站模板默认端口调整为独立专属端口（支持环境变量覆盖），并在切换前执行完整实盘升级、迁移、重启、核心热备与沙箱恢复演练。

### 4. SLSA 一次构建同 Digest CD 闭环与零泄题真实盲测 Eval

- 统一 `uv.lock` 跨 `linux/x86_64`、`linux/aarch64`、`darwin/arm64` 47 处包版本分裂，并将零使用的 `jupyter`/`ipykernel` 移出默认 `dev` 组。
- 重构 `release.yml` 为**每架构仅构建一次获得不可变 digest → 按同一 digest 执行 Trivy / Syft SBOM / 冒烟 → 合并 OCI Index → 同时为 Index 与双架构 manifest digest 签名并发布双份 SBOM**，消除扫/推二次构建摘要漂移，实打 `v0.1.0` 完成首次分发验真（如近期仅本机原生使用，可按需排在本地实盘切换验收之后执行）。
- 升级 `scripts/evals/` 至包含全部 3 个项目 Skill 的主干基线，将故障注入改为无父历史提交彻底杜绝 `git diff` / `git checkout` 泄题，补全防篡改文件恢复与超时控制，并修正 `replay.py` 分母口径。
  - **2026-12-16 定性补充**：上述 `scripts/evals/` 零泄题加固与 `replay.py` 口径修正已完成并冻结为**按需诊断工具**（不再把实跑 LLM 榜单或扩充评测框架列为待办债务；仅在换模型、比对 Agent CLI 或大改 `AGENTS.md`/Skills 时按需运行），治理细则见 [Ditto Agent Harness](../engineering/agent-harness.md)。

## 后果

### 积极面

- 实盘手工账本彻底杜绝“恢复失败反而覆盖原库”的最高危数据事故，macOS 无头 `launchd` 彻底告别 `spawn` 丢密钥与端口冲突。
- GitHub 主干合并从“口头自律”升级为“服务端强制门禁”，同时彻底移除有并发竞态的 `DEEP_LAYER_MERGE_FREEZE` 与高权限 PAT 变量强耦合，CI 治理面更简单可靠。
- 彻底终止“为凑 15K 行数删测试”的扭曲激励，回补全部已复现 PreToolUse 绕过与本地/远端统一 JUnit 证据证明。
- 正式分发制品真正满足 SLSA 单次构建同 digest 闭环，三平台锁文件零版本分裂。

### 消极面与已接受的权衡

- 涉及后端或全栈改动的 PR 合并等待时间增加约 60–75 秒（等待适用 PR 深度门并行结束），换取彻底消灭全局冻结状态机、并发竞态与合后故障扩散。
- `tooling/` 代码量在回补可读性、安全回归测试与统一 JUnit 校验后预计略高于 15,000 行（约 16K–17K 区间），属于良性防线回归而非过度设计。
- 更改默认本机端口后，现有已收藏书签或本地脚本需一次性更新端口指向（保留显式环境变量覆写）。

## 考虑的替代方案

### 方案 A：保留 `DEEP_LAYER_MERGE_FREEZE` 并用乐观锁/Compare-and-Swap 修补并发竞态
- **拒绝理由**：GitHub Actions Variables API 本身不提供原生 ETag/CAS 原子更新；为个人单维护者仓库省 ~65 秒 PR 等待而维护复杂的分布式锁状态机、专属 PAT 与 `--admin` 解冻流程，明显违背“不过度设计”。

### 方案 B：维持 `tooling/ ≤ 15,000 LOC` 硬红线，同时靠进一步代码压缩塞回安全测试
- **拒绝理由**：已实证 14,997 行逼近极限导致测试被迫合并为巨无霸函数、可读性下降且引入 11 处安全绕过，继续硬卡行数只会强化古德哈特定律。

## 取代与修订的既有 ADR

| 既有 ADR | 本 ADR 处置 | 说明 |
|---|---|---|
| [ADR 0022 - A+ 个人量化工程封板](0022-engineering-sealoff-single-package-pnpm-and-embedded-scheduler.md) | **部分修订** | 保留单包原生 `tach`、`Node 24 + pnpm 10`、嵌入式 APScheduler 3.11、分级核心热备与单镜像双架构方向；废除 `tooling/ ≤15K` 硬卡线，退役全局 `DEEP_LAYER_MERGE_FREEZE`，将 CD 升级为一次构建同 digest，补齐服务端 Ruleset 与本机端口隔离 |
| [ADR 0011 - 分层验证与 CI 证明范围](0011-ci-verification-scope.md) | **修订** | PR 阶段并行等待 `CI gate` 与适用 `Deep CI gate`，取消依赖主干冻结变量兜底的异步放行模式 |

## 相关决策与执行规格

- 总纲执行规格：`local-187`
- 四批次细化子票：`local-188`（收尾 1） · `local-189`（收尾 2） · `local-190`（收尾 3） · `local-191`（收尾 4）
- 前置架构决策：[ADR 0022](0022-engineering-sealoff-single-package-pnpm-and-embedded-scheduler.md) · [ADR 0021](0021-lean-two-tier-data-lake-and-quant-platform-simplification.md)
