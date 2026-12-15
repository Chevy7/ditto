# local-186 · Batch 5：AI Agent 极速闭环（`conftest`/PIT 提速 · 结构化反馈 · 2 新 Skill · 轨迹 Eval）与 A+ 全量封板验收

- 本地 ID：`local-186`
- 状态：已完成待合入（分支 `codex/local-186-batch5-agent-loop-and-sealoff` 全部任务与本地硬红线实测达标，待 PR 审查合入 `main` 与维护者确认触发 `v0.1.0` tag）
- 标签：`ready-for-review`
- 负责人：antigravity
- 父票：[local-181](local-181.md)
- 关联：[ADR 0022](../../../adr/0022-engineering-sealoff-single-package-pnpm-and-embedded-scheduler.md) · [local-185](local-185.md)
- Blocked by：[local-185](local-185.md)（主体已合入 `main`；待 `v0.1.0` tag 实发验真）
- 创建：2026-12-14 · 更新：2026-12-15
- GitHub 同步：未同步；URL：无

## 目标与范围

完成本次 A+ 工程封板的“收官乘数”：把 AI 编程代理的日常验证延迟压到极限（中位选测 `< 10%`、`verify-push < 45s`、`task pit < 45s`），升级面向 Agent 的结构化错误协议、轻量遥测、文档引用保活门禁与高价值按需 Skill，并落地 5–8 条基于真实历史缺陷的本地轨迹级 Agent Eval 回归集，最后对照 [local-181](local-181.md#2-a-封板可量化验收红线exit-criteria) 全部硬红线完成总验收并正式工程封板。

## 细化任务清单

### T5.1 · 压降测试延迟：`conftest.py` 解耦、PIT 并行化与量化属性测试补强
- [x] **拆分重型包级 `conftest.py`**：审计全仓各包 `conftest.py` 顶层生产模块导入，将非通用夹具改为函数内按需导入或下沉至测试子目录，并解耦高扇入 CLI/基准单测、`impact_scope.py` 与 `runner.py` 重复建图/`--dist=worksteal` 调度，使单次常规改动经原生 `tach map` 选出的中位测试文件数降至 **9.59%（85.0/886 全部测试；非 tooling 为 9.70%，83.0/856，均 `< 10%`）**，高风险 `task verify-push` 端到端实测 **43.42s（`< 45s`）**。
- [x] **并行化安全 PIT 套件**：对全部 `@pytest.mark.pit` 测试文件完成 fail-closed AST 并发安全分流（`scripts/test.py` 识别 `@pytest.mark.serial`/别名/`getattr`/`conftest.py` 动态钩子文件串行，其余纯内存/隔离 `tmp_path` 用例 `-n auto` 并行，并补单测回归），将本地 `task pit` 全量耗时压降至 **32.50s（367 并行 20.06s + 19 串行 12.44s，0 skipped，`< 45s`）**。
- [x] **补齐关键量化域属性测试**：新增 4 套 Hypothesis 属性测试套件覆盖 `portfolio`（`test_position_sizing_properties.py`）、`analysis`（`test_brinson_and_1r_properties.py`，Brinson 闭合与 1R 分母守恒）、`risk`（`test_risk_limits_properties.py`）与 `features`（`test_expression_properties.py`）。

### T5.2 · 面向 AI Agent 的结构化反馈、本地遥测与多宿主一致化
- [x] **结构化紧凑失败摘要**：改造 `tooling/agent_harness/runner.py` 失败输出，提供 `summarize_failure`/`format_failure_summary` 与 `--format json` 精简结构化摘要（精确失败测试 nodeid / 静态门违规 `file:line` + 首条根因异常 + 最小定向复现命令）。
- [x] **轻量本地 Harness 遥测**：在 `interactive.py` 与 `runner.py` 增加纯本地 JSONL 轻量遥测（写入 `.cache/ditto-agent-harness/telemetry.jsonl`，有界截断、零敏感字段、`DITTO_HARNESS_TELEMETRY=0` 可关闭）。
- [x] **多宿主一致性修补**：统一 `.zcode/config.json` 改用 `/usr/bin/env python3 "${ZCODE_PROJECT_DIR}/tooling/agent_harness/interactive.py"` 并补齐 `apply_patch` matcher；让 `interactive.py` `--host` 真实记入遥测并与 `docs/engineering/agent-harness.md` 跨宿主底线策略对齐。

### T5.3 · 自动化文档保活门禁与新增 2 项高价值按需 Skill
- [x] **落地文档引用与锚点保活校验**：在 `tooling/agent_harness/validate.py` 中新增 `_md_heading_slugs` / `_validate_doc_and_policy_refs`，自动校验 `AGENTS.md`、`.agents/skills/**/SKILL.md` 仓内文件路径与 GFM 章节锚点及 `policy.py` 高风险路径列表，并顺手修复 `.agents/skills/ditto-pit-safety/references/pit-contract.md` 断链。
- [x] **沉淀 2 项高复用按需项目 Skill**（严守 `agentskills.io` 规范并登记至 `.agents/skills/registry.toml`、接入 `validate.py` 与 `AGENTS.md`）：
  1. `.agents/skills/ditto-contract-pipeline/`（含 `references/pipeline-checklist.md`）；
  2. `.agents/skills/ditto-data-lake-v2/`（含 `references/lake-and-ledger-invariants.md`）。

### T5.4 · 落地 5–8 条真实历史任务轨迹级 Agent Eval 回归集与 A+ 全量封板验收
- [x] **构建轻量本地轨迹级 Agent Eval 套件**：落地 `scripts/evals/{tasks.json,agent_trajectory_eval.py,README.md,patches/eval-01..06.patch}`（纯标准库、独立 `git worktree` + `sitecustomize.py` 清除主仓 editable `.pth` 泄漏 + 验收测试与 `tooling.*` 判分模块防篡改还原，不入阻断 CI），涵盖全部 6 类真实历史缺陷复现任务（`eval-02` 同时校验 OpenAPI snapshot、Web schema 与 `pnpm --dir apps/web run type`）；首轮套件完备性基线实测 **Suite Integrity 6/6（`faulty_fail=6/6`，`gold_pass=6/6`，总耗时 65.81s；防篡改探针 `0/1`；Live Agent `Pass@1` 由 `--run-cmd` 接入外部模型实跑产出）**，已归档至 [local-186-trajectory-eval-baseline.md](../local-186-trajectory-eval-baseline.md) 与 [local-186-trajectory-eval-baseline.json](../local-186-trajectory-eval-baseline.json)。
- [x] **执行 A+ 封板全量验收清单**（已回填实测证据至 [local-181](local-181.md)；其余 2 项人工门禁明确留待维护者执行）：
  - `tooling/` 总行数历史记录为 **14,997 LOC**（prod **8,491** / test **6,506**；退役被取代的 `tooling/dev/workstation_web.py`、`tooling/quality/slow_test_gate.py` 与 `tooling/quality/pytest_layering.py` 废弃 Prefect 挂钩）。**ADR 0023 修订注记（2026-12-15，`local-189`）**：原 `≤ 15,000 / ≤ 8,500` 硬行号红线已正式废除，不再作为验收卡线，改以防绕过、零误杀、测试可读性与证据完整性为准；
  - `uv.lock` **245 包**（≤ 260）、**0 条**死依赖 OSV 豁免（仅 3 条上游 `orjson` 30 天有界豁免至 `2027-01-10`）；
  - `verify-push` **43.42s**（中位选测 **9.59%**）、`task pit` **32.50s**（386 passed，0 skipped）、历史提交 `replay --since 639e8de99~10` **0/298 unreached（100% 覆盖）**；
  - 单进程 Seam 2 + `ditto serve` 集成套件 **9/9 通过（24.10s）**；`task check && task harness-check`（4m15s）与 `task web-ci`（1m43s，纯 Node 24 + pnpm 10）全绿；当前 macOS 宿主机无 `docker` CLI，`task artifact-gate` 与 `v0.1.0` GHCR 双架构实发待 PR CI 及维护者确认推送 `v0.1.0` tag 完成；
  - 3 个零冲突 Skill + 文档/锚点/策略保活门绿灯 + 6 条轨迹 Eval 基线归档，并同步清理 `repository-map.md`、`testing.md` 与 `product-beta-runbook.md` 过时引用；
  - 待维护者审查合入本分支 PR 并确认触发 `v0.1.0` tag 后正式关闭 `local-185`/`local-186` 与总纲 `local-181`。

## 授权边界与验证接缝

- **授权说明**：本批全部为测试提速、Harness 体验优化、项目 Skill 与本地非阻断 Eval 套件，不引入新生产依赖或破坏性外部变更；新增 Skill 与规则按 `validate.py` 机器验收。
- **对应验收接缝**：
  - **接缝 4（核心主接缝）**：
    1. 同机实测 `verify-push`（中位选测 `< 10%`，耗时 `< 45s`）、`task pit`（`< 45s`）与 `replay`（100% 覆盖历史合并提交测试集）；
    2. 注入故障验证结构化失败摘要、本地遥测写入与文档死路径/断链锚点 100% 检出；
    3. 本地跑通全部 5–8 条真实历史任务轨迹 Eval 并留存首轮基线证据。
  - **接缝 1–3 总复验**：封板前执行一次全仓 `task ci` 复核无任何退化。
- **退出标准**：全部任务与 A+ 封板红线实测达标、PR `CI gate` 全绿合入 `main` 后，关闭本票与总纲 [local-181](local-181.md)。
