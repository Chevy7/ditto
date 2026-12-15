# local-183 · Batch 2：双栈工具链统一（Python 单包原生 `tach` · 前端 `Node 24 + pnpm 10` · `tooling/ ≤ 15K LOC`）

- 本地 ID：`local-183`
- 状态：已完成（已合入 `main`：PR #49 / `49a421b36`；`tooling/` LOC 红线于 Batch 5 同步收口至 14,989 total / 8,498 prod）
- 标签：`done`
- 负责人：codex / antigravity
- 父票：[local-181](local-181.md)
- 关联：[ADR 0022](../../../adr/0022-engineering-sealoff-single-package-pnpm-and-embedded-scheduler.md) · [local-182](local-182.md) · [local-184](local-184.md)（下游已解锁）
- Blocked by：[local-182](local-182.md)（已完成）
- 创建：2026-12-14 · 更新：2026-12-15
- GitHub 同步：未同步；URL：无

## 目标与范围

根除全仓最大的两处治理膨胀源——**12 个永不独立发行的内部 Python 子包清单**与**双 JS 运行时（Bun + Node 24）互搏胶水**，在不削弱任何一条架构或供应链不变量的前提下，将后端统一为单一根 Python 包 + 原生 Rust `tach`，前端统一为单一 `Node 24 + pnpm 10` 运行时，并把 `tooling/` 总代码量强压回 **≤15,000 LOC**（生产代码 ≤8,500 LOC）。

## 细化任务清单

### T2.1 · Python 物理打包收口为单一根 `pyproject.toml`（逻辑 12 域边界完整保留）
- [x] **合并依赖与构建配置**：保留 `packages/*/src/ditto_*` 与 `apps/backend/src/ditto_apps` 全部 12 个源码目录、测试目录及近端 `AGENTS.md`；将 11 个 `packages/*/pyproject.toml` 与 `apps/backend/pyproject.toml` 收口至仓库根唯一 `pyproject.toml`（单包分发配置 + `src` 根映射），消除根与子包 7 处依赖脑裂（统一纳管 `cvxpy`/`jinja2`/`rich`/`starlette`/`keyring`/`socksio`）、消除无注释精确死钉的 `typer==0.27.1`，并刷新 `uv.lock`。
- [x] **守住关键依赖隔离不变量**：退役庞大的 `tooling/quality/package_hygiene.py`（815 LOC），用极简规则（≤80 LOC 静态 AST 检查或原生配置）持续硬锁两项核心不变量：
  1. `ditto_kernel` 零第三方依赖（只允许 Python 标准库）；
  2. `cvxpy` 仅允许 `ditto_portfolio` 导入；
  3. 禁止跨能力包 re-export 掩盖边界。
- [x] **对齐 Renovate 与仓库策略测试**：更新 `.github/renovate.json` 与 `test_repository_policy.py`，彻底移除写死的 12 子包 `uv_build>=0.12.7,<0.13` 硬编码断言，改为单包版本一致性核对。

### T2.2 · 解锁原生 Rust `tach check` 与 `tach map`，三套 Python 依赖图合一
- [x] **退役 `.tach/stage-*` 硬链接投影运行器**：因为已无嵌套子 `pyproject.toml`，直接验证原生 `tach check` 在真实工作树上完整执行 `tach.toml` 全部 175 模块边界、`exact = true`、13 组 `[[interfaces]]` 与循环检查；大幅收缩 `tooling/quality/tach_check.py`（837 LOC → 薄封装 ≤180 LOC，仅补原生未覆盖的文件级/全深度兄弟 SCC 与配置 fail-closed 兜底）。
- [x] **三图合一替代重叠受影响分析**：以原生 `tach map --direction dependents --closure`（Rust）作为统一第一方模块反向闭包引擎，合并 `tooling/agent_harness/impact_scope.py`（384 LOC）与 `tooling/agent_harness/module_graph.py`（1,058 LOC）为单一薄层（保留 `conftest.py` 链接、非 `.py` 资产归属、动态导入 fail-closed 哨兵与 `replay.py` 完备性回放验证）。
- [x] **治理代码专项瘦身达标（`tooling/ ≤ 15,000 LOC`，prod ≤ 8,500 LOC）**：
  - 删除 `runner.py` 中过时的按文件分片 `ty` 逻辑（直接调用 1.7s 全量 `task type-all`）；
  - 精简 `policy.py`（1,438 LOC）中与后验 `git status` 租约重复的手写 Bash 标志模拟逻辑，回归高信号窄策略拦截（兑现 `agent-harness.md` 原则）；
  - 将 `ci.py` 与 `main_evidence.py` 从 `tooling/agent_harness/` 移至 `tooling/ci/`，理清职责边界；
  - 精简 `shard_durations_refresh.py`（1,050 LOC）、`slow_test_gate.py`（820 LOC）与闲置的 `entry_consistency.py`（305 LOC）；清理死代码（如 `test_shards.py:_lane_wall`、`pytest_layering.py` 已删目录项）并把硬编码的分片数收敛为单一常量源。

### T2.3 · 前端收敛为单一 `Node 24 + pnpm 10` 运行时（退出 Bun）
- [x] **切换包管理器与锁文件**：根 `package.json` 切换 `packageManager` 至精确 `pnpm@10.x`，配置 `pnpm-workspace.yaml`（`apps/web`）与 `onlyBuiltDependencies: []`（保持零第三方 `postinstall` 供应链安全与原生严格 isolated 隔离），生成唯一 `pnpm-lock.yaml` 并删除 `bun.lock` 与 `bunfig.toml`。
- [x] **删除 5 个双运行时/isolated 桥接胶水与 Bun 专用基建**：
  - 删除 `.github/actions/setup-bun/`、`tooling/dev/bun-workspace.mjs`、`tooling/dev/node-runtime.mjs`、`apps/web/scripts/vitest-coverage-provider.mjs`、`apps/web/scripts/dependency-cruiser-swc-loader.mjs`、`apps/web/scripts/run-dependency-cruise.mjs`；
  - 更新 `apps/web/package.json` 与 `apps/web/vitest.config.ts` 直调原生 `@vitest/coverage-v8` 与 `dependency-cruiser`；
  - 将 `apps/web/scripts/export-tokens.ts` 切至 Node 24 原生 TypeScript 执行，将原 3 个 `bun test` 工具单测迁至 Node 24 原生 `node --test` 或 Vitest；
  - 保留唯一一份 `tooling/contracts/openapi-typescript-compat-loader.mjs` + `@typescript/typescript6` 并在注释中登记明确上游 TS7 退役条件。
- [x] **全面同步控制面、CI 与文档**：更新 `Taskfile.yml`（`pnpm install --frozen-lockfile` + `pnpm-workspace` 校验）、`tooling/dev/toolchain.py`（仅校验 `uv`/`task`/`node`/`pnpm`）、`.github/actions/setup-toolchain/`、`tooling/agent_harness/repository_policy.py`（由 Bun-only 转为 pnpm-only 唯一锁文件策略）、`policy.py`、`.github/renovate.json` 与 `AGENTS.md` / `docs/engineering/toolchain.md`。

## 授权边界与验证接缝

- **已授权高敏项**：后端 12→1 单包打包边界重构、移除 Bun 并引入 `pnpm 10` 与新 `pnpm-lock.yaml`、调整 `setup-toolchain` 与仓库策略门（均已于 ADR 0022 拍板）。
- **对应验收接缝**：
  - **接缝 1**：`task check`、`task harness-check`、`task check-contract` 全绿；合成探针 100% 检出 `ditto_kernel` 三方导入、`cvxpy` 越界导入、模块循环与 Biome 错误；实测 `tooling/` 总行数 **≤ 15,000 LOC**（prod ≤ 8,500 LOC）；纯 `Node 24 + pnpm 10`（卸载/屏蔽 `bun` PATH 验证）跑通 `web-ci`、90% API 分支覆盖率与 `dependency-cruiser`。
  - **接缝 4（局部）**：运行 `replay` 回放近期历史后端合并提交，验证统一原生 `tach map` 影响图 100% 覆盖作者修改的测试文件，无遗漏。
- **退出标准**：全部任务验收通过、PR `CI gate` 全绿并合入 `main` 后解锁 [local-184](local-184.md)。

## 封板复核记录（2026-12-15）

- 合入记录：`49a421b36`（PR #49）；Batch 5 同步退役已取代的 `tooling/dev/workstation_web.py` 与 `tooling/quality/slow_test_gate.py`。
- 2026-12-15 封板实测：`tooling/` 总行数 **14,989 LOC**（prod **8,498** / test **6,491**，严格满足 ≤ 15,000 / ≤ 8,500）；`tach check`、`package_hygiene`、`task check`、`task harness-check`（23 harness + 77 tooling + `frontend_gates.test.mjs`）、`replay --since 639e8de99~10`（0/270 unreached）与纯 `Node 24 + pnpm 10` 全链路通过。
