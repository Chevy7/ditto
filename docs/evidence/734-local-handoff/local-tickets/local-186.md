# local-186 · Batch 5：AI Agent 极速闭环（`conftest`/PIT 提速 · 结构化反馈 · 2 新 Skill · 轨迹 Eval）与 A+ 全量封板验收

- 本地 ID：`local-186`
- 状态：开放（等待 Batch 4 合并后解锁 — 最终封板批次）
- 标签：`ready-for-agent`
- 负责人：未认领
- 父票：[local-181](local-181.md)
- 关联：[ADR 0022](../../../adr/0022-engineering-sealoff-single-package-pnpm-and-embedded-scheduler.md) · [local-185](local-185.md)
- Blocked by：[local-185](local-185.md)
- 创建：2026-12-14 · 更新：2026-12-14
- GitHub 同步：未同步；URL：无

## 目标与范围

完成本次 A+ 工程封板的“收官乘数”：把 AI 编程代理的日常验证延迟压到极限（中位选测 `< 10%`、`verify-push < 45s`、`task pit < 45s`），升级面向 Agent 的结构化错误协议、轻量遥测、文档引用保活门禁与高价值按需 Skill，并落地 5–8 条基于真实历史缺陷的本地轨迹级 Agent Eval 回归集，最后对照 [local-181](local-181.md#2-a-封板可量化验收红线exit-criteria) 全部硬红线完成总验收并正式工程封板。

## 细化任务清单

### T5.1 · 压降测试延迟：`conftest.py` 解耦、PIT 并行化与量化属性测试补强
- [ ] **拆分重型包级 `conftest.py`**：审计全仓各包 `conftest.py` 顶层生产模块导入，将非通用夹具改为函数内按需导入或下沉至测试子目录，使单次常规改动经原生 `tach map` 选出的中位测试文件数从 ~37%（531/1,432）降至 **< 10%**，本地高影响 `task verify-push` 降至 **< 45 秒**。
- [ ] **并行化安全 PIT 套件**：对全部 `@pytest.mark.pit` 测试文件完成进程隔离审计（纯内存 Polars / 独立 `tmp_path` SQLite 释放为 `-n auto` 并行，仅确有进程级全局状态的保留 `@pytest.mark.serial`），将本地 `task pit` 全量耗时压降至 **< 45 秒**。
- [ ] **补齐关键量化域属性测试**：在 `portfolio`（Brinson 闭合与 1R 分母守恒）、`risk`（风控限额边界）与 `features`（表达式横截面/时序边界）补齐高杠杆 Hypothesis 属性测试，消除当前属性测试过度集中于 `backtest` 的偏科。

### T5.2 · 面向 AI Agent 的结构化反馈、本地遥测与多宿主一致化
- [ ] **结构化紧凑失败摘要**：改造 `tooling/agent_harness/runner.py` 失败输出，取代粗暴截断最后 120 行原始日志，提供结构化紧凑摘要（支持 `--format json` 与终端精简视图：失败测试 nodeid / 静态门违规文件:行号 + 首条根因异常 + 最小定向复现命令）。
- [ ] **轻量本地 Harness 遥测**：在 `interactive.py` 与 `runner.py` 增加纯本地 JSONL 轻量遥测（记录至 `.cache/ditto-agent-harness/telemetry.jsonl`，自动截断上限，仅记时间戳、事件类型、命中规则、选测比例与耗时，零敏感信息与零外传），为周期性摩擦复盘提供实证依据。
- [ ] **多宿主一致性修补**：统一 `.zcode/config.json` 改用 `/usr/bin/env python3`（与 `.codex/hooks.json` 对齐，修复未装 `.venv` 的新 worktree 崩溃）并补齐 `apply_patch` matcher；清理 `interactive.py` 中未使用的 `--host` 死参数或真实路由宿主差异，并在 `docs/engineering/agent-harness.md` 明确通用跨宿主（含 Antigravity/Gemini/Codex/ZCode）底线策略。

### T5.3 · 自动化文档保活门禁与新增 2 项高价值按需 Skill
- [ ] **落地文档引用与锚点保活校验**：在 `tooling/agent_harness/validate.py` 中新增轻量校验器（≤80 LOC），自动核查 `AGENTS.md`、`.agents/skills/**/SKILL.md` 与 `policy.py` 高风险路径列表中引用的仓内文件路径与本地 Markdown 章节锚点均真实存在，永久根治上下文腐烂。
- [ ] **沉淀 2 项高复用按需项目 Skill**（均严守 `agentskills.io` 规范、精简渐进披露并接入 `validate.py`）：
  1. `.agents/skills/ditto-contract-pipeline/`：沉淀跨栈 OpenAPI 无副作用导出 → Redocly/`oasdiff` → `openapi-typescript` → typed transport/adapter → integrator 单写租约协奏的精确步骤与防踩坑清单；
  2. `.agents/skills/ditto-data-lake-v2/`：沉淀两层数据湖四波次摄取、分级 DQ 隔离、`QueryClock` 水位补跑与三账户单事件溯源账本不变量。

### T5.4 · 落地 5–8 条真实历史任务轨迹级 Agent Eval 回归集与 A+ 全量封板验收
- [ ] **构建轻量本地轨迹级 Agent Eval 套件**：从 Ditto 真实历史提交/缺陷中精选 **5–8 条高代表性任务**（覆盖：① PIT 未来数据泄漏修复；② 跨栈 OpenAPI 契约增量与前端适配；③ `Manual` 事件账本守恒与冲正；④ 数据湖异常行 L2 隔离；⑤ `tach` 跨能力域架构越界修复；⑥ 定时波次休眠补跑边界），每条任务包含固定起始 commit、任务提示词、只读机器验收脚本（复用仓库真实测试与门禁）及基线指标（Pass@1、回合数、验证耗时、Token 成本，可本地一键运行与汇总 Markdown/JSON 报告，绝不入阻断 CI、不引入重型云平台）。
- [ ] **执行 A+ 封板全量验收清单**：逐项核验并向 [local-181](local-181.md) 写入实测证据：
  - `tooling/` 总行数 ≤ 15,000 LOC（prod ≤ 8,500 LOC）；
  - `uv.lock` ≤ 260 包、0 条死依赖 OSV 豁免；
  - `verify-push` < 45s（中位选测 < 10%）、`task pit` < 45s、历史提交 `replay` 100% 覆盖；
  - 本机 `ditto serve` 与 `v0.1.0` 双架构 GHCR 镜像实测通过、核心账本每日自动热备（含哈希去重与空间熔断）与恢复演练通过；
  - 3 个零冲突 Skill + 文档保活绿灯 + 5–8 条轨迹 Eval 首轮基线归档；
  - 关闭 `local-182`–`local-186` 与总纲 `local-181`，正式进入量化策略、因子与交易复盘主业！

## 授权边界与验证接缝

- **授权说明**：本批全部为测试提速、Harness 体验优化、项目 Skill 与本地非阻断 Eval 套件，不引入新生产依赖或破坏性外部变更；新增 Skill 与规则按 `validate.py` 机器验收。
- **对应验收接缝**：
  - **接缝 4（核心主接缝）**：
    1. 同机实测 `verify-push`（中位选测 `< 10%`，耗时 `< 45s`）、`task pit`（`< 45s`）与 `replay`（100% 覆盖历史合并提交测试集）；
    2. 注入故障验证结构化失败摘要、本地遥测写入与文档死路径/断链锚点 100% 检出；
    3. 本地跑通全部 5–8 条真实历史任务轨迹 Eval 并留存首轮基线证据。
  - **接缝 1–3 总复验**：封板前执行一次全仓 `task ci` 复核无任何退化。
- **退出标准**：全部任务与 A+ 封板红线实测达标、PR `CI gate` 全绿合入 `main` 后，关闭本票与总纲 [local-181](local-181.md)。
