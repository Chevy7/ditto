# Phase 5B（`local-180`）四批次细化实施落地计划：原生极速静态工具链（`tsgo` / `tach` / `ty`）与多架构容器跃迁

- **日期**：2026-12-14
- **基线提交**：`main@648f58771`（Phase 0 `local-179`、Phase 1A/1B `local-174`/`local-175` `#30–#33`、Phase 2 `local-176` `#34–#36`、Phase 3 `local-177` `#37–#40` 及 Phase 5A 影子套件 `#27` 均已合入；当前为 **12 个** `uv_build` Python workspace 包、6 个均衡后端 CI 分片、16 权威产品路由与 11 条全栈 Playwright 旅程）
- **对应票据**：[local-180](../evidence/734-local-handoff/local-tickets/local-180.md)（Phase 5B） · 总纲父票 [local-173](../evidence/734-local-handoff/local-tickets/local-173.md) · 前置影子规划 [Phase 5A 计划](2026-12-11-local-180-phase5a-shadow-evaluation-plan.md) · 后续可选切片 [local-178](../evidence/734-local-handoff/local-tickets/local-178.md)（Phase 4 盘中分钟缓存，无阻断依赖，5B 先行可加速 Phase 4 迭代）
- **设计权威依据**：
  - [工程底座、AI Coding Harness、CI/CD 与测试体系现代化蓝图](../design/2026-12-11-ditto-engineering-devops-blueprint.md)（§3.5 / §4 / §6） · [ADR 0010](../adr/0010-polyglot-monorepo.md) · [ADR 0011](../adr/0011-ci-verification-scope.md) · [ADR 0021](../adr/0021-lean-two-tier-data-lake-and-quant-platform-simplification.md)
  - [Workstation UI/UX v2 蓝图](../design/2026-12-10-ditto-workstation-ui-v2-blueprint.md) · [Graphite G v2 设计系统规范](../../apps/web/DESIGN.md) · [Actions 治理](../../.github/workflows/README.md)
- **文档定位**：本文件是 `local-180` 正式切换阶段 **Batch 5B** 的细化施工蓝本，按 **Batch 5B-1 / 5B-2 / 5B-3 / 5B-4** 四个可独立审查、可独立回滚、风险物理隔离的 PR 切分落地，并严格锚定 2026-12-13 `main@648f58771` 实盘影子跑测数据（CI run `49147568941`）与全站 16 路由 UI/UX 静态/视觉零退化签收红线。遵循 [plans README](README.md)，不在此复制票据进度台账，认领与实测证据写回 `local-180.md`。

---

## 0. 四批次编排总览、Phase 5A 实盘基准核验与前置授权点

### 0.1 为什么切分为 `5B-1 -> 5B-2 -> 5B-3 -> 5B-4`（单轴隔离、零跨栈混扰）

将 TypeScript 7.0（`tsgo`）、Rust 模块边界（`tach`）、Rust 类型检查（`ty`）与多架构容器（`linux/arm64`）塞进单一 PR 会同时改写 `bun.lock`、`uv.lock`、`.pre-commit-config.yaml`、`Taskfile.yml`、`runner.py`、`Dockerfile`、`release.yml` 与 15+ 策略/架构测试，一旦回归难以归因。拆分为 4 个单轴可独立合入的批次：

```text
main@648f58771 (Phase 0–3 全部合入：12 包 uv_build / 6 后端分片 / 16 权威 Web 路由 / 11 条全栈 E2E 已就位)
   │
   ▼
Batch 5B-1 [Web 静态门跃迁：TypeScript 7.0 (`tsgo`) + dependency-cruiser SWC 解耦 + 16 路由 UI/UX 零退化签收]
   │  1. 升级 typescript@7.0.2（实测 24.56s → 4.64s, 5.29×, +0/-0 诊断漂移, 5/5 探针全过）
   │  2. 解决隐藏阻断点：openapi-typescript@7.13.0 TS 6 JS API 隔离桥接 + dependency-cruiser@18.9.1 & @swc/core (TSX + import type)
   │  3. 重写 tsconfig-project-coverage.test.ts 改用 tsc --showConfig（实测 400/181/16/21 文件 100% 精确对等）
   │  4. 全套 16 路由 UI/UX 静态门 + 170.88 KiB 包体预算 + 11 条 @axe-core Playwright 零退化签收
   ▼
Batch 5B-2 [Python 架构边界跃迁：声明式 tach.toml + 退役 .importlinter + check_architecture_smells.py 瘦身 <300 行]
   │  1. 将现存 34 条 .importlinter 契约（含 19 条子包契约 + 2 处传递桥闭合）与 27 条文件白名单 100% 无损迁入根 tach.toml
   │  2. 启用 ignore_type_checking_imports=false、forbid_circular_dependencies=true、exact=true（Rust 原生零闲置白名单）
   │  3. check_architecture_smells.py（1,945 行）删除 ~818 行物理导包白名单/死代码，纯语义检查收缩至 <300 行；
   │     评估 tach check-external 并无损承接 12 包依赖元数据与纯 re-export shim 检查（零丢门禁）
   │  4. 替换 Taskfile / runner.py / policy.py / 15 份架构与治理测试，卸载 import-linter 并删除 .importlinter
   ▼
Batch 5B-3 [Python 类型门跃迁：Astral ty 1.4.0 正式切换 + 清陈旧 typings/ + 退役 basedpyright 与 Phase 5A 影子套件]
   │  1. 移除遮蔽上游 py.typed 的陈旧 typings/{dishka,opentelemetry,annotationlib}（即刻消除 12 处 stub 报错）
   │  2. 清零全部 27 处生产源码 ty 诊断（含 broker_events.py:144 / factor_bridge.py:355 等真类型缺陷）并清理 2 处 # pyright: ignore
   │  3. 落地 ty.tests.toml（锁定 18 个字面测试目录 == 磁盘现实，零通配符、零 baseline）并完成测试层清零与 Ruff ISC001/ISC002 补齐
   │  4. 切换 pyproject.toml / scripts/type.py（删除 macOS 5GB V8 补丁）/ Taskfile / pre-commit / runner.py；
   │     全部三轨收官后退役 toolchain-shadow.yml 与 tooling/quality/shadow/（净减 ~2.5K LOC 迁移代码）
   ▼
Batch 5B-4 [`win32/AMD64` 锁标记清理 + 接缝 4 全仓 SLO 实测验收 + 权威文档同步（`linux/arm64` 2026-12-14 裁定延后）]
      1. pyproject.toml [tool.uv] 移除已退役 win32/AMD64，收敛为 linux/x86_64 + darwin/arm64（或并入 5B-3 一次刷 uv.lock）
      2. 保持容器与发布链路单架构 linux/amd64 零回归（Dockerfile 基础镜像已原生多架构，留双向门按需开启）
      3. 运行接缝 4 全套故障探针与同机耗时对比（全仓静态门 <5–8s、verify-push <45s），同步更新 6 处工程文档与 local-180.md
```

| 批次 | 推荐分支 / Worktree | 对应 `local-180` 交付项 | 需 `integrator-lease`? | 合并前依赖 |
|---|---|---|---|---|
| **Batch 5B-1** | `codex/local-180-batch-5b1-web-tsgo-cutover` | 交付项 1（TypeScript 7.0 `tsgo` + JS API 解耦） | **是**（升级 `typescript`/`dependency-cruiser`/添加兼容包刷新 `bun.lock`） | `main@648f58771`（立即可开） |
| **Batch 5B-2** | `codex/local-180-batch-5b2-python-tach-arch` | 交付项 3（`tach` 接管边界 + 瘦身 `check_architecture_smells.py` `<300` 行） | **是**（`pyproject.toml` 换 `tach` 删 `import-linter` 刷新 `uv.lock`） | `main@648f58771`（可与 5B-1 串行或独立并行） |
| **Batch 5B-3** | `codex/local-180-batch-5b3-python-ty-cutover` | 交付项 2（Astral `ty` 正式切换 + 退役影子套件） | **是**（`pyproject.toml` 换 `ty` 删 `basedpyright` 刷新 `uv.lock`） | 5B-1 & 5B-2 合入（便于同步退役 `toolchain-shadow.yml`） |
| **Batch 5B-4** | `codex/local-180-batch-5b4-seam4-slo-and-docs-closure` | 接缝 4 全仓 SLO 验收 + `win32/AMD64` 清理 + 文档收官（`linux/arm64` 已延后） | 视是否与 5B-3 拆分刷 `uv.lock` 而定 | 5B-3 合入（实测最终全仓静态门 `<5–8s` SLO） |

### 0.2 Phase 5A 实盘观测事实核验（`main@648f58771` · CI run `49147568941`）

截至 2026-12-14，`.github/workflows/toolchain-shadow.yml` 已在 `main` 连续成功执行 **16 次**、覆盖 **14 个不同 `main` SHA**（超过 `local-180.md` 要求的 ≥10 个 SHA），最新一次于 `main@648f58771`（Phase 3 全量瘦身收官基线）实测数据如下：

| Track | 钉死版本（`pins.json` / 最新源） | 基线耗时（CI Linux） | 候选耗时（CI Linux） | 实测加速 | 诊断差异（Extra / Missed） | 合成故障探针 | 关键实证发现 |
|---|---|---:|---:|---:|---|---|---|
| **`tsgo`** | `typescript==7.0.2`（npm 最新） | `24,562 ms` | `4,641 ms` | **5.29×** | **`+0 / -0`（`pass`）** | **5/5** | 4 子项目 `--showConfig` 文件数（400/181/16/21）100% 精确对等；`lib/typescript.js` 已移除；**新发现第 4 处隐藏消费方 `openapi-typescript@7.13.0`** |
| **`tach`** | `tach==0.35.3`（PyPI 最新） | `10,582 ms`（`lint-imports` 4,404 + `smells` 6,178） | `1,405 ms`（含 `uvx` 拉包） | **7.53×** | **`+0 / -0`（`pass`）** | **4/4** | 34 条 `.importlinter` 契约中 13 条已在影子图验证、19 条子包契约待迁、2 处传递桥缺口已精确定位 |
| **`ty`** | `ty==1.4.0`（PyPI 最新） | `55,361 ms`（Prod 25,932 + Tests 29,429） | `2,907 ms`（Prod 1,604 + Tests 1,303） | **19.04×** | Prod `+27 / -0`<br>Tests `+619 / -0` | **6/6** | **零漏报（`-0 missed`）**；Prod 仅 27 条诊断（含多处真类型缺陷 + 1 处陈旧 `typings/opentelemetry` 遮蔽）；Tests 含 11 处陈旧 `typings/{dishka,opentelemetry}` 遮蔽；`ty` 不检查隐式字符串拼接需 Ruff 补位 |

**多架构容器实盘额外核验（`main@648f58771`）**：
- `deploy/docker/Dockerfile` 4 个基础镜像（`uv:0.12.7`、`python:3.13.14-slim-trixie`、`distroless/python3-debian13`、`distroless/base-debian13`）与 `artifact_gate.py` 2 个扫描镜像（`syft:v1.51.1`、`trivy:0.74.0`）**全部 6/6 已是原生多架构 OCI Image Index（含 `linux/amd64` + `linux/arm64`）**，无需更换基础镜像或重钉 digest；
- **真正卡点在 `pyproject.toml:82-91` 与 `uv.lock`**：`[tool.uv]` 的 `environments`/`required-environments` 缺少 `linux/aarch64`，导致 `uv.lock` 中含 **0** 个 `linux_aarch64` wheel（34 个带原生扩展的包在 `no-build = true` 下必挂）；且 `artifact_gate.py:312,324` 与 `environment_identity.py:14` 硬编码 `linux/amd64`。

### 0.3 维护者高风险授权点与裁决状态（2026-12-14，依根 `AGENTS.md`）

1. **Phase 5A 两周日历观察窗口 Go/No-Go 裁决（整体启动时机）—— 已定案：选项 A**：
   - 截至 2026-12-14 已满 **16 次成功运行 / 14 个不同 `main` SHA**（超过 ≥10 SHA 门槛）、已覆盖 Phase 3 终态代码库、15/15 合成探针连续 100% 检出且 0 漏报。豁免剩余日历等待期，批准按 `5B-1 → 5B-2 → 5B-3 → 5B-4` 有序实施切换。
2. **Web TypeScript 7.0 依赖升级与 `openapi-typescript@7.13.0` / `dependency-cruiser` 解耦（Batch 5B-1）—— 已授权定案：选项 A**：
   - 根与 `apps/web` 统一升级 `"typescript": "7.0.2"`；`dependency-cruiser` 升级 `18.2.0 → 18.9.1`（修复 SWC TSX 解析）并新增 `@swc/core` 替代 `typescript.js` 解析器，刷新 `bun.lock`；
   - 仅在根 `package.json` `devDependencies` 增加微软官方 `"@typescript/typescript6": "6.0.2"`，并仅在 `tooling/contracts/generate_web_schema.py:915` 离线代码生成子进程中注入 12 行 `--import` 重定向钩子专供 `openapi-typescript@7.13.0`（待其支持 TS 7 后一键移除）。
3. **Python `tach` + `ty` 依赖切换、单轨切 CI 与影子套件退役（Batch 5B-2 & 5B-3）—— 已授权定案：选项 A**：
   - `pyproject.toml` `[dependency-groups].dev` 新增 `tach==0.35.3` 与 `ty==1.4.0`，移除 `import-linter` 与 `basedpyright`，删除 `.importlinter`、`pyright.tests.json` 与遮蔽上游 `py.typed` 的陈旧 `typings/` stub；
   - 本地 + `pre-commit` + CI 一次性单轨切换至 `ty` 并退役 `basedpyright`；三轨全部收官后退役 `.github/workflows/toolchain-shadow.yml` 与 `tooling/quality/shadow/`（净减 ~2.5K LOC），保留精简常驻接缝 4 故障探针单测。
4. **多架构容器发布形态与 `uv.lock` 平台标记（Batch 5B-4）—— 2026-12-14 维护者复裁定案：延后 `linux/arm64`，主机收敛为 `Linux x86_64` + `macOS ARM64`（容器维持 OCI `linux/amd64`）**：
   - 经复核：本机 Apple Silicon 原生运行 `uv` + `bun`（无本地容器运行时），未来容器部署大概率仅面向 `Linux x86_64`（OCI `linux/amd64`），当前无 `linux/arm64` 真实消费者；且 `Dockerfile` 全部 4 个基础镜像及 `syft`/`trivy` 已是原生多架构 OCI Index，延后无不可逆债务；
   - 因此**取消 Batch 5B-4 的 `linux/aarch64` 锁标记与双架构 CI/Release 改造**，仅移除 `pyproject.toml` `[tool.uv]` 中已于 2026-12 退役的 `win32/AMD64`（统一为 `linux/x86_64` + `darwin/arm64`），并保持单架构 OCI `linux/amd64` 容器烟测与发布链路不变；Batch 5B-4 专注接缝 4 全仓 SLO 实测验收与权威文档收官。

---

## 1. Workstation UI/UX v2 全站 16 路由设计规约与零退化签收红线（贯穿 Batch 5B-1..5B-4）

> [!IMPORTANT]
> **范围澄清**：Phase 5B 属于工程静态工具链与容器底座跃迁，**不新增或改写任何前端业务页面交互与视觉布局**（CI run `49147568941` 已实证 `apps/web/src/**`、`routeTree.gen.ts` 与 33,627 行 `schema.d.ts` 在 `typescript@7.0.2` 下 **0 错误 0 警告**，且 Vite 8.3.4 / Rolldown 打包产物字节不变）。但 Batch 5B **严禁以任何形式放宽、绕过或弱化任何一项 Workstation UI/UX v2 静态与视觉门禁**；以下全部规约在每个涉及 Web 的批次均须 100% 绿灯签收：

1. **16 权威产品路由完整锁死（`apps/web/scripts/audit-route-coverage.mjs`）**：
   - `task web-product-check`（`bun run audit:routes`）必须精确验过全部 **16 条产品路由**（15 核心路由 + `/research/backtests/$id`：`/`、`/markets`、`/markets/screener`、`/markets/watchlist`、`/instruments/$id`、`/research/factors`、`/research/strategies`、`/research/strategies/$id`、`/research/backtests`、`/research/backtests/$id`、`/portfolio/signals`、`/portfolio/accounts`、`/portfolio/review`、`/portfolio/risk`、`/system`、`/system/settings`）、3 条重定向壳（`/instruments`、`/portfolio`、`/research`）及 24 条永久禁用退役路由零回潮。
2. **Graphite G v2 日夜双主题与 WCAG 2.2 AA 零退化（`task web-token-check` + 合规单测）**：
   - [DESIGN.md](../../apps/web/DESIGN.md) 与 `apps/web/src/styles/design-tokens/tokens-*.css` 保持唯一权威源；
   - `bun run audit:tokens:dead-links --ci`、`bun run audit:tokens:contrast`（暗/亮双主题 WCAG AA，暗色主按钮 ≥`5.8:1`、四套物理隔离金融语义色零串色）、`bun run build:tokens:check`、`scripts/chart-fallback-sync.test.mjs` 全绿；
   - `design-system-compliance.test.ts`（`FEATURE_INLINE_STYLE_ALLOWLIST` 保持空集、零旧 token、零任意字号/负字距、密度 padding/gap 守恒）、`v3-compliance.test.tsx` 与 `token-compliance.test.tsx` 全绿。
3. **`frontend_gates` 与 `dependency-cruiser` 零降级（特别是 `import type` 边界！）**：
   - `tooling/quality/frontend_gates.mjs` 持续 0 违规（禁 `@ts-ignore`/`@ts-expect-error`——当前全站 `apps/web/src/` 实测 **0 处**；禁非 token 原始颜色；禁越界 `fetch`/`WebSocket`/`sendBeacon`；禁 `VITE_API_BASE_URL`）；
   - `dependency-cruiser` 切换至 `18.9.1` + `@swc/core` 后，必须实测拦截全部 15+ 条模块边界规则（包括 **40/40 个全部采用 `import type` 导入 `src/api/generated/schema` 的文件** 仍受 `generated-schema-imports-stay-in-transport-zones` 保护，绝不因去 `typescript.js` 而丢失类型导入图边！）。
4. **首屏包体预算与全栈无障碍 E2E 零退化**：
   - `bun run build:budget` 保持零膨胀（实盘基线：首屏 JS gzip **`170.88 KiB / 300.00 KiB`**、首屏 CSS gzip `21.81 KiB / 120.00 KiB`、最大单 chunk `252.06 KiB / 500.00 KiB`、25 个动态懒加载入口）；
   - Batch 5B-1 合入前及 Batch 5B-4 终验时确认 11 条全栈 Playwright 旅程（100% `@axe-core/playwright` 暗/亮双主题零 serious/critical 违规）及 `macos-15` WebKit 烟测全绿。

---

## 2. Batch 5B-1 · Web TypeScript 7.0（`tsgo`）正式切换与 JS Compiler API 解耦

- **对应票据**：`local-180` 交付项 1（`tsgo` 原生 Go 编译器切换）
- **前置事实**：`apps/web/tsconfig.base.json` 已无废弃 `baseUrl`，且 `apps/web/src/`、`scripts/`、`tests/system/` 中 **0 处** `enum` / `namespace` / 参数属性 / `@ts-ignore`，`typescript@7.0.2` 保留 `node_modules/typescript/bin/tsc`（在 Node 24.20.0 上通过 `process.execve` 原地拉起平台原生 Go 二进制 `@typescript/typescript-<os>-<arch>/lib/tsc`，且 `tooling/dev/bun-workspace.mjs:20-25` 已原生兼容 `os`/`cpu` `optionalDependencies`）。

### 2.1 逐文件精确改动清单

| 模块 / 文件 | 精确改动内容 |
|---|---|
| `package.json:31`<br>`apps/web/package.json:64,70`<br>`bun.lock` | 1. 持 `integrator-lease` 按 §0.3.2 已定案方案 A 将根 `package.json:31` 与 `apps/web/package.json:70` 统一升级至 `"typescript": "7.0.2"`，并在根 `devDependencies` 新增微软官方 `"@typescript/typescript6": "6.0.2"`（专供 `openapi-typescript` 离线代码生成桥接）。<br>2. 将 `apps/web/package.json:64` `dependency-cruiser` 由 `18.2.0` 升级至 **`18.9.1`**（修复 `src/extract/swc/parse.mjs` 遗漏 `tsx: true` 导致无法解析 286 个 `.tsx` 文件的缺陷），并新增 `"@swc/core"` 精确版本（`1.16.x`，Rust 原生解析器）。<br>3. 运行 `bun install` 刷新根 `bun.lock` 并以 `task web-environment-check` 核验 `bun-workspace.mjs` 零漂移。 |
| `apps/web/dependency-cruiser.config.mjs:157-169`<br>`apps/web/scripts/run-dependency-cruise.mjs:10-11,30,53-58`<br>**删除** `apps/web/scripts/dependency-cruiser-typescript-loader.mjs`<br>`apps/web/scripts/dependency-cruiser-typescript-loader.test.mjs` → **重命名** `apps/web/scripts/dependency-cruiser-boundary.test.mjs`<br>`apps/web/biome.json:157` | 1. 在 `dependency-cruiser.config.mjs` `options` 中新增 `parser: "swc"`（保留 `tsConfig: { fileName: "tsconfig.browser.json" }`——已实证 `TsConfigPathsPlugin` 纯经 `tsconfig-paths` 解析 `@/* -> ./src/*`，零依赖 `typescript.js`）。<br>2. 更新 `run-dependency-cruise.mjs`：<br>   - L10 将入口路径由 `bin/dependency-cruise.mjs` 更新为 `18.9.1` 的 **`bin/dependency-cruiser.mjs`**；<br>   - 删除 L11/L30 的 `typescriptLoader` 与 `NODE_OPTIONS=--import=...`；<br>   - 将 L53–58 的解析器加载断言改为校验 `transpilersFound.find(t => t.name === "swc")?.available`（fail-closed，防止静默退回 Acorn 导致 `totalCruised === 0`）。<br>3. 删除 `dependency-cruiser-typescript-loader.mjs` 并清理 `apps/web/biome.json:157` 对应条目。<br>4. 将 `dependency-cruiser-typescript-loader.test.mjs` 重命名为 `dependency-cruiser-boundary.test.mjs`：保留 transport 边界回归测试（L20–70），删除旧 TS 6 loader 测试，并**新增 2 条硬断言**：① 非法 `import type { paths } from "@/api/generated/schema"` 被 `generated-schema-imports-stay-in-transport-zones` 拦截；② `run-dependency-cruise.mjs --related` 在 `.tsx` 与 `@/*` 别名下仍准确返回受影响单测列表（与 `runner.py` 选测联动零退化）。 |
| `apps/web/scripts/tsconfig-project-coverage.test.ts:1-93` | 彻底移除 `import ts from "typescript"`：<br>1. `readConfig()` 改用 `JSON.parse(readFileSync(..., "utf8"))`（`tsconfig.json` 与 `tsconfig.base.json` 均为严格无注释 JSON）；<br>2. `referencedProjectFiles()` 改用 `spawnSync(tscBin, ["-p", configPath, "--showConfig"])` 解析 JSON `{ compilerOptions, files }`（**严禁使用 `--listFilesOnly`**，实测其会混入 264 个 `node_modules/@types` 与 `lib.*.d.ts`，而 `--showConfig` 已在 CI 实证 400/181/16/21 文件 100% 精确一致且仅耗时 32–35ms/子工程）；<br>3. `ts.sys.readDirectory` 改用 Node 24 原生 `readdirSync(systemRoot, { recursive: true, withFileTypes: true })`；<br>4. 强化严格标志断言：同时核验 4 个解析后子工程的 `strict`、`exactOptionalPropertyTypes`、`noUncheckedIndexedAccess`、`noPropertyAccessFromIndexSignature`、`erasableSyntaxOnly` 均未降级。 |
| `tooling/contracts/generate_web_schema.py:911-922`<br>**新增** `tooling/contracts/openapi-typescript-compat-loader.mjs`<br>`tooling/contracts/tests/test_generate_web_schema.py` | 按 §0.3.2 已定案方案 A 落地：新增 12 行 ESM `registerHooks` 钩子将 `specifier === "typescript"` 重定向至根 `node_modules/@typescript/typescript6/lib/typescript.js`，并在 `generate_web_schema.py:915` 仅为 `openapi-typescript` 子进程传 `--import`，保证 `task check-contract` 与 `bun run gen:api` 生成逐字节相同的 `schema.d.ts`（并加单测覆盖）。 |
| `apps/web/package.json:8,13`<br>`tooling/agent_harness/runner.py:634-644`<br>`tooling/quality/shadow/tsgo_shadow.py` & `.github/workflows/toolchain-shadow.yml` | 1. 核验 `apps/web/package.json:8,13` 与 `runner.py:640` 在 `typescript@7.0.2` 下冷/热增量 `.tsbuildinfo` 行为（TS 7.0 原生 `tsc -b` 直接高速执行，检查 `git status` 零脏文件，并核验是否需清理任何旧 TS 6 缓存兼容逻辑）。<br>2. 因 `apps/web` 已正式切换至 TS 7.0，`tsgo_shadow.py:287`（原基线为 TS 6 JS API）将不再适用：在 Batch 5B-1 中同步将 `.github/workflows/toolchain-shadow.yml` 的 `web-shadow` job 下线并清理 `tsgo_shadow.py`（保留 `python-shadow` 直到 Batch 5B-3 完成后整体退役 `toolchain-shadow.yml`）。<br>3. 更新 `apps/web/README.md:8`（`"TypeScript 6"` → `"TypeScript 7"`）。 |

### 2.2 Batch 5B-1 验收门
- **静态与 UI/UX 门全绿**：`task web-ci`（完整覆盖 `web-environment-check`、`web-lint`、`web-type`、`audit:routes` 16 路由、`audit:tokens:contrast`、`build:tokens:check`、`chart-fallback-sync`、`deps:check` SWC、`frontend_gates`、`web-coverage`、`web-build` + `build:budget`）与 `bun run test:scripts` 全绿；
- **跨栈契约门全绿**：`task check-contract`（验证 `openapi-typescript@7.13.0` 生成 `schema.d.ts` 零报错零漂移）；
- **接缝 4 Web 故障探针 + 耗时实测**：验证 5 类严格语义注入探针（`exactOptionalPropertyTypes`、`noUncheckedIndexedAccess`、`noPropertyAccessFromIndexSignature`、`erasableSyntaxOnly`、泛型不匹配）100% 检出；实测 `task web-type` 耗时压降至 **~2–5s 级别**；
- **端到端验证**：`task harness-check`、`task test-system`（11 条全栈 `@axe-core/playwright` 旅程）与 `task verify-push --full` 全绿。

---

## 3. Batch 5B-2 · Python 架构边界迁至 `tach`（Rust）与 `check_architecture_smells.py` 瘦身（`<300` 行）

- **对应票据**：`local-180` 交付项 3（`tach` 接管物理边界 + 瘦身 `check_architecture_smells.py` `<300` 行）
- **基线核验**：现存 `.importlinter`（568 行、34 条契约）、`scripts/architecture/check_architecture_smells.py`（1,945 行）、15 份架构与治理测试（11 份在 `apps/backend/tests/unit/architecture/` + 4 份在 `tooling/`）。

### 3.1 全部 34 条 `.importlinter` 契约 + 27 条文件白名单向 `tach.toml` 的 100% 无损映射

在仓库根目录新增单一权威配置文件 **`tach.toml`**，全局红线参数锁死：
- `exact = true`（Rust 原生强校验未使用的 `depends_on` 声明，**彻底取代 120 行手写 `check_stale_architecture_allowlists`**！）；
- `ignore_type_checking_imports = false`（硬红线：严禁 `if TYPE_CHECKING:` 掩盖循环或越界依赖，镜像原 `.importlinter:29`）；
- `forbid_circular_dependencies = true`（替代 `acyclic-packages`，覆盖 12 包及全部子模块）；
- `root_module = "ignore"`；`source_roots` = 12 个工作区 `src` 根；`exclude = ["**/tests/**", "**/__pycache__/**"]`。

| 契约分组（共 34 条） | `tach.toml` 精确建模方案（闭合全部 19 条延迟契约 + 2 处传递桥） |
|---|---|
| **基础层 & 传递桥 #1 闭合**（`layered-architecture`、`kernel-isolation`、`platform-isolation`、`platform-storage-no-business`） | `ditto_kernel`（`depends_on = []`）；拆分 **`ditto_kernel.exceptions`** 与 **`ditto_platform.exceptions`**（仅 `ditto_platform.exceptions -> ditto_kernel.exceptions`），其余 `ditto_platform`（含独立声明 `ditto_platform.foundation.storage`）`depends_on = []`，100% 闭合 `platform-isolation` 传递桥与 `ignore_imports` 精确语义。 |
| **能力包平行隔离 & 传递桥 #2 闭合**（`data`/`features`/`strategy`/`portfolio`/`risk`/`execution`/`backtest`/`analysis` 全部边界 + `production-no-analysis` + `analysis-no-production-dependency` + `features-expression-no-materialization` + `strategy-storage-no-execution`） | 保留 Phase 5A 已验证的 12 包与 `ditto_features.{errors,derived_types,validation,expression,materialization}` 细分子模块；新增 **`ditto_strategy.storage`**（零依赖 `ditto_execution`）与 **`ditto_execution.broker.gateways`**（被 `ditto_backtest` 排除）；精确拆分 `ditto_backtest` 依赖的纯子模块（如 `ditto_data.services.market_status`、`ditto_strategy.alpha` 等），**彻底闭合 `backtest-boundary` 经 `data`/`strategy`/`execution` 到 `ditto_platform` 的粗粒度传递桥**。 |
| **Data 内部 7 条隔离契约**（`data-{lake,state,sources}-*` 3 条 + `data-sources-{tushare,fred,fuyao,bond}-isolation` 4 条） | 将 `ditto_data` 细分为 `ditto_data.lake`、`ditto_data.state`、`ditto_data.sources.{tushare,fred,fuyao,bond}` 及公共模型/协议子模块：`lake`/`state` 零依赖 `sources.*`，`sources.*` 零依赖 `lake`/`state` 且四个数据源彼此完全互斥。*(同时在文档注释中预留 Phase 4 `local-178` 约定：未来 `ditto_data.intraday_cache` 亦不得进入 `ditto_features`/`ditto_backtest` 的 `depends_on`。)* |
| **Application 边界、R8 CQRS 6 条 & `application-no-concrete-infra` + 5 条 analysis 白名单** | 拆分 **`ditto_platform.config`**（排除出 `ditto_application` 全部 `depends_on`）；拆分 `ditto_application.{queries,commands,builders,processes}` 实现 R8 完整互斥矩阵（`queries` 禁 `processes`/`builders`/`commands`，`builders` 禁 `queries`，`commands` 禁 `queries`/`builders`）；将 `ditto_data.sources.{tushare,fred,fuyao}` 排除出 `ditto_application` 全部模块；**用 5 条文件级模块声明**（`providers_market`、`providers_process`、`processes.research_dataset`、`processes.research_dataset_helpers`、`queries.research`）精准替代 `APPLICATION_ANALYSIS_WIRING_ALLOWANCES`。 |
| **Apps 组合根隔离（`apps-boundary` + `apps-service-isolation` + 22 条 host/registry 能力白名单）** | 拆分 `ditto_apps.registry`（及 20 个 registry 文件模块）、`ditto_apps.jobs.tasks.monitoring`（仅依赖 `ditto_data.quality.quality_types`）、2 个 host 模块与其余 `ditto_apps` 非 registry 模块（严禁直导 `ditto_data.{lake,state,services,models,errors,quality,config}` 及能力包内部），彻底取代 `APPS_HOST_COMPOSITION_ALLOWANCES` 与 `APPS_REGISTRY_COMPOSITION_ALLOWANCES`（~460 行）。 |
| **公有接口封装（`[[interfaces]]`）** | 为 12 个包配置 `[[interfaces]]`，统一禁止跨包导入任何下划线私有符号/子模块（`^[A-Za-z][A-Za-z0-9_]*...`），固化根 `AGENTS.md` 边界不变量。 |

### 3.2 `scripts/architecture/check_architecture_smells.py`（1,945 行 → `<300` 行）精确拆解与零门禁丢失

| 原有检查项（实盘行号与体量） | Batch 5B-2 去向 | 理由与零丢失保障 |
|---|---|---|
| `check_apps_non_registry_capability_imports`（~460L）<br>`check_application_analysis_import_allowlist`（~70L）<br>`check_stale_architecture_allowlists`（~120L） | **永久删除，100% 移交 `tach.toml`** | 物理导包边界由 `tach check`（Rust）全量覆盖；星号导入由 Ruff `F403` 覆盖；陈旧白名单由 `tach.toml` `exact = true` 原生报错拦截。 |
| `check_experiment_source_no_type_checking`（93L）<br>死常量 + 不可达 `_check_version_mismatch`（~75L） | **永久删除** | 11 条目标路径已于 Batch 2C `f703c0306` 全部删除（0 文件存在），且 `tach` 全局 `ignore_type_checking_imports = false` 更强；`_version.py` 已全局禁存。 |
| 7 项纯 Ditto 领域语义/包结构检查：<br>• `check_missing_init_py`（28L）<br>• `check_missing_dunder_all`（50L）<br>• `check_execution_no_simulation_ownership`（20L）<br>• `check_execution_sqlite_legacy_not_extension_point`（11L）<br>• `check_application_provider_no_environment_reads`（压缩至 ~45L）<br>• `check_process_provider_wiring_only`（27L）<br>• `check_runtime_package_versions_removed`（41L） | **保留在 `scripts/architecture/check_architecture_smells.py`（总计 ~250–280 行，严守 `<300` 行 SLO！）** | 均为非 import 拓扑的 Ditto 领域语义/AST 约束，`tach` 无法替代，保留为简洁单文件检查器。 |
| `check_external_package_metadata`（289L）<br>`check_package_metadata`（65L）<br>`check_cross_package_exports`（191L） | **优先实测 `tach check-external` 承接外部依赖校验；未被 `tach` 原生覆盖的双向 12 包 `pyproject.toml` 同步与纯 re-export shim 检查独立迁入 `tooling/quality/package_hygiene.py`**（由 `task arch-check` 并行调用） | 严防“为了压行数而静默丢弃既有单测保护”：`tach 0.35.3 check-external` 先实测对 12 包 monorepo 冗余依赖、`try/except ImportError` 可选守卫、`opentelemetry.*` 前缀的等价度；未覆盖部分以清晰独立模块落在 `tooling/quality/`（自带严格类型保护），`check_architecture_smells.py` 聚焦纯领域语义 `<300` 行。 |

### 3.3 配置、任务与测试全量切换清单

| 目标文件 | 精确改动内容 |
|---|---|
| `pyproject.toml:74` & `uv.lock`<br>**删除** `.importlinter`<br>`.gitignore:54-55` | 持 `integrator-lease` 从 `[dependency-groups].dev` 移除 `"import-linter>=2.6,<3"`、新增 `"tach==0.35.3"` 并刷新 `uv.lock`；删除 `.importlinter`；`.gitignore` 将 `.grimp_cache/`、`.import_linter_cache/` 替换为 `.tach/`。 |
| `Taskfile.yml:14-19,44-53`<br>`tooling/agent_harness/policy.py:1188`<br>`tooling/agent_harness/runner.py:445-451` | 1. `Taskfile.yml`：新增 `tach-check`（`uv run --no-sync tach check`）、`arch-check` 编排为 `tach-check` + `arch-smells`（+ `package-hygiene` 若拆出），保留 `lint-imports` 作为废弃别名或移除并同步更新引用（推荐直接改名 `arch-imports` / `tach-check` 并清零 `lint-imports` 残留）。<br>2. `policy.py:1188`：`_ROOT_GATE_PATHS` 用 `"tach.toml"` 替代 `".importlinter"`。<br>3. `runner.py:445-451`：将受影响阶梯中的 `["task", "lint-imports"]` 切换为 `["task", "tach-check"]`（因 `tach check` `<1s`，生产源码改动直接运行几乎零成本）。 |
| 15 份架构与治理测试（`apps/backend/tests/unit/architecture/` 11 份 + `tooling/` 4 份） | 1. `test_ai_rule_references_unit.py`：由读 `.importlinter` 切为校验 `tach.toml` 关键不变量（`ignore_type_checking_imports = false`、`forbid_circular_dependencies = true`、`exact = true`、12 `source_roots`）；<br>2. `test_apps_capability_boundary_unit.py`、`test_capability_semantic_ownership_unit.py`、`test_comment_policy_unit.py`：将物理导包白名单单测升级为 **`tach` 合成违规探针单测**（隔离临时目录验证跨能力平面直导、`kernel` 反向导入、`if TYPE_CHECKING:` 隐藏循环、`apps` 非 registry 直导能力包、私有 `_symbol` 越权导入、`exact = true` 闲置依赖 100% 检出），清理已死 `check_experiment_source_no_type_checking` 断言；<br>3. 其余 7 份语义/依赖单测对齐新函数归属（零削弱断言）；<br>4. 同步更新 `test_affected_ladder.py:474`、`test_type_gate_coverage.py:36`、`test_hook.py` 与 `tach_shadow.py`（从 `toolchain-shadow.yml` 撤下 `tach` 影子步）。 |

### 3.4 Batch 5B-2 验收门
- `wc -l scripts/architecture/check_architecture_smells.py` **严格 `< 300` 行**；
- `task arch-check` 全绿且同机实测耗时压降至 **`< 2s`**（`tach check` `< 1s`）；
- 全部合成架构违规探针（跨平面、`kernel` 反向、`TYPE_CHECKING` 循环、私有子模块、未用声明依赖）100% 拦截；
- `task harness-check`、`task type-all`、`task verify-push --full` 全绿；`git grep "import-linter\|\.importlinter"` 在生产代码与配置中为 0。

---

## 4. Batch 5B-3 · Python 类型检查切换 Astral `ty`（Rust）与退役影子套件

- **对应票据**：`local-180` 交付项 2（Astral `ty` 正式切换）
- **实证基线**：`run 49147568941` 已验证 `ty==1.4.0` 全仓 Prod+Tests 耗时 `55.36s → 2.91s`（**19.04× 加速**），**0 漏报**，6/6 合成故障探针全过，生产源码仅 27 条可精准修复诊断。

### 4.1 四步无损切换路径（先清零，再切门，最后退旧）

#### Step 1 · 清理遮蔽上游 `py.typed` 的陈旧 `typings/` 残缺 Stub（立即消 12 条诊断）
- 实盘已核验 `.venv/lib/python3.13/site-packages/dishka/py.typed` 与 `opentelemetry/py.typed`（含 `opentelemetry/trace/status.py`）均已随安装依赖完整提供 inline 类型；`typings/annotationlib.pyi` 是 conda-forge 3.13.12 历史补丁（现由 `uv` 托管 CPython 3.13.14）。
- 实测移除全部 9 个历史 `.pyi` 文件（`typings/dishka/**` 3 文件、`typings/opentelemetry/**` 5 文件、`typings/annotationlib.pyi` 1 文件），并同步移除 `pyproject.toml:221` 的 `"typings/**/*.pyi" = ["ANN401"]`；若个别三方子模块在 `ty` 下仍需定向补充类型，仅以精确最小范围保留，绝不整包遮蔽 `py.typed`。

#### Step 2 · 逐条清零生产源码全部 27 处 `ty` 诊断 + 2 处 `# pyright: ignore`
按 `run 49147568941` 全量清单逐一精准修复（全部为正规类型改进，**严禁新增 `# type: ignore` 绕过**）：

| 诊断归类（共 27 条） | 精确文件与行号 | 修复方案 |
|---|---|---|
| **真实类型/注解缺陷（8 条）** | `packages/execution/src/ditto_execution/storage/sqlite/broker_events.py:144`（类内 `def list` 遮蔽返回注解 `list[...]`）<br>`packages/application/src/ditto_application/processes/execution/factor_bridge.py:355`（`float` 含 `int` 无 `.hex()`）<br>`packages/data/src/ditto_data/models/metadata.py:85,94,105`（只读 `@property` 覆写可写字段）<br>`packages/backtest/src/ditto_backtest/data_feed.py:969-970`（`_ensure_prev_close` 泛型返回）<br>`packages/platform/src/ditto_platform/foundation/observability/tracing.py:234`（`Callable` 无 `__name__`） | 分别采用 `builtins.list[...]`（或顶层类型别名）、`float(val).hex()`、对齐基类只读属性/协议、收窄泛型返回、以及 `getattr(func, "__name__", "<callable>")`。 |
| **Dataclass/Pydantic/Tooling 精确标注（10 条）** | `apps/backend/src/ditto_apps/models/{backtest_dual_speed.py:308,paper.py:165}`（`field(default_factory=...)` 推断过窄）<br>`apps/backend/src/ditto_apps/prefect_mock.py:107-108`（测试桩 monkey-patch `prefect.flow`/`task`）<br>`tooling/agent_harness/lease.py:247,262,270,377` & `tooling/contracts/oasdiff.py:326`（`TypedDict` 规范化字典项 + `@contextmanager` 改 `-> Generator[...]`）<br>`tooling/agent_harness/validate.py:17`（显式包路径导入 `repository_policy`） | 为 `default_factory` 补齐显式类型函数、`TypedDict` 精确声明注册表、`@contextmanager` 返回注解升级为 `Generator`、采用规范模块导入与干净 mock 协议类型。 |
| **冗余 `cast` 与已消 stub 报错（9 条）** | `apps/backend/src/ditto_apps/cli/commands/data.py:169`、`backtest_serialization.py:500`、`json_types.py:73`、`sqlite_client.py:202,220`、`parameters.py:402`、`spec_v3/diff.py:71`（7 处 `redundant-cast`）<br>`tracing.py:23`（随清理 `typings/opentelemetry` 自动消失）<br>`packages/application/src/ditto_application/processes/execution/backtest_process.py:277-278`（仅存 2 处 `# pyright: ignore[reportGeneralTypeIssues]`） | 删除 7 处多余 `cast(...)`；核验 `backtest_process.py:277-278` 在 `ty` 下消除 `# pyright: ignore`。 |

#### Step 3 · 落地 `[tool.ty]`（生产）与 `ty.tests.toml`（18 字面测试目录）+ Ruff `ISC001`/`ISC002`
- **生产配置（`pyproject.toml [tool.ty]`）**：
  - `[tool.ty.environment]`：`python-version = "3.13"`、`python-platform = "all"`、`extra-paths` = 12 个 `src` 根（与 `pyproject.toml:394-407` 完全一致，不再把 `typings` 顶在最前遮蔽 site-packages）；
  - `[tool.ty.src]`：`include` 显式列出 12 个 `packages/<pkg>/src` 字面路径 + `apps/backend/src` + 5 个 `tooling/*` + `scripts/architecture` + `scripts/{type,test,analyze_slow_tests}.py`（消除 `ty.shadow.toml:25` 用粗粒度 `"packages"` 可能漏扫未来根目录 `.py` 的隐患）；
  - `[tool.ty.rules]`：`unused-ignore-comment = "error"`、`unused-type-ignore-comment = "error"`；
  - `[[tool.ty.overrides]]`（`include = ["packages/*/src/**"]`）：开启 strict 等价规则（`possibly-unresolved-reference = "error"`、`redundant-cast = "error"`、`missing-type-argument = "error"` 等，逐条对照 `ty==1.4.0` 规则表锁定零降级）。
- **测试层配置（根目录 `ty.tests.toml`）**：
  - 精确列出与当前磁盘一致的 **18 个字面测试目录**（严禁通配符、严禁 baselineFile）；
  - 清理 `typings/` 遮蔽后，先全量跑一遍 `ty check --config-file ty.tests.toml` 归类剩余测试层诊断（原 619 条中大量来自 `dishka`/`opentelemetry` 遮蔽与动态 `Mock`/`monkeypatch` 属性访问）：修净真实测试类型缺陷，仅对测试文件动态 mock 合理语义（与原 `pyright.tests.json` `basic` 对等，如 `unused-ignore-comment = "ignore"`）做最小规则校准，并清理测试中过时的 10 处 `# pyright:` 注释。
- **Ruff 隐式字符串拼接补位（`pyproject.toml [tool.ruff.lint].select`）**：
  - 实测已证明：不可盲目选 `"ISC"`（会触发 285 处合法 `+` 拼接 `ISC003` 报错），不可设 `allow-multiline = false`（会触发 1,023 处多行括号字符串报错且与 `ruff format` 官方冲突）；
  - 精准追加 **`"ISC001", "ISC002"`**（保持默认 `allow-multiline = true`，实盘 0 报错且与 `ruff format` 100% 兼容）。

#### Step 4 · 全面切换执行面、退役 `basedpyright` 与 Phase 5A 影子套件
| 目标文件 | 精确改动内容 |
|---|---|
| `pyproject.toml:71,311-407` & `uv.lock`<br>**删除** `pyright.tests.json`<br>`.gitignore:52-53` | 持 `integrator-lease` 按 §0.3.3 已定案单轨方案将 `basedpyright>=1.29,<2` 替换为 **`ty==1.4.0`**，删除 `[tool.basedpyright]` 段与 `pyright.tests.json`，刷新 `uv.lock`；清理 `.gitignore` 中 `.pyright_cache/`、`.basedpyright/`。 |
| `scripts/type.py:1-147`<br>`Taskfile.yml:32-43,106-111`<br>`.pre-commit-config.yaml:69-84`<br>`tooling/agent_harness/runner.py:398-426`<br>`tooling/agent_harness/policy.py:1186-1199` | 1. **`scripts/type.py` 大幅简化**：切至 `ty check`（`--python .venv`）与 `ty check --config-file ty.tests.toml --python .venv`；保留 `--clean`/`--tests`/`--all` 与位置路径参数 CLI 兼容，**彻底删除 `_MACOS_GHA_NODE_MAX_OLD_SPACE_MB = 5120` V8 堆补丁、macOS 串行回退及 `.pyright_cache` 逻辑**；<br>2. **`Taskfile.yml:111`**（`harness-type`）：改为 `uv run --no-sync ty check tooling/agent_harness tooling/contracts tooling/dev tooling/quality tooling/release {{.CLI_ARGS}}`；<br>3. **`.pre-commit-config.yaml:69-84`**：`basedpyright-src`/`basedpyright-tests` 切换为 `ty-src`/`ty-tests`（毫秒级本地提交拦截）；<br>4. **`tooling/agent_harness/runner.py:398-426`**：`_type_steps` 改调 `ty check` 与 `ty check --config-file ty.tests.toml`（因全仓 `ty` 仅 ~1.5–3s，可安全放宽或直接走受影响快速路径）；<br>5. **`tooling/agent_harness/policy.py`**：`_ROOT_GATE_PATHS` 新增 `"ty.tests.toml"`。 |
| `tooling/quality/tests/test_type_gate_coverage.py`<br>`tooling/dev/tests/test_type_command.py`<br>**退役** `.github/workflows/toolchain-shadow.yml`、`tooling/quality/shadow/`、`tooling/quality/tests/test_toolchain_shadow.py` | 1. 更新 `test_type_gate_coverage.py` 锚定 `[tool.ty]` 与 `ty.tests.toml`（维持同样 4 条硬不变量：18 字面测试目录 == 磁盘现实、无通配符、无 baseline、覆盖全部 12 包 `src` + `apps/backend/src` + `tooling/` + `scripts/`）；<br>2. 更新 `test_type_command.py` 断言 `ty check` 参数与并发行为，移除旧 V8 内存补丁单测；<br>3. 方案 A 三轨全部切换收官后，**完整退役** `.github/workflows/toolchain-shadow.yml` 与 `tooling/quality/shadow/`（净删 ~2.5K LOC 迁移脚手架），并保留一套精简常驻的 **接缝 4 故障探针单测**（`tooling/quality/tests/test_static_gate_probes.py`）持续守护 `ty` / `tach` / `tsgo` 防静默退化。 |

### 4.2 Batch 5B-3 验收门
- `task type-all`（Prod + 18 测试目录）、`task harness-type`、`task lint`（含 `ISC001`/`ISC002`）、`task fmt-check`、`task pre-commit-run` 全绿；
- 实测全仓 `task type-all` 耗时压降至 **`< 3s`**；5 类 `ty` 故障探针（`protocol_mismatch`、`strict_none_narrowing`、`strict_generic_invariance`、`tooling_type_error`、`unused_type_ignore`）+ Ruff `ISC001`/`ISC002` 探针 100% 检出；
- `task harness-check`、`task verify-push --full` 与 `macos-15` `platform-smoke`（不再受 7GB RAM V8 OOM 威胁）全绿。

---

## 5. Batch 5B-4 · `win32/AMD64` 锁标记清理、接缝 4 SLO 终验与权威文档收官（2026-12-14 裁定延后 `linux/arm64`）

- **对应票据**：`local-180` 接缝 4 端到端性能与等价性验收及文档收官（原交付项 4 的 `linux/arm64` 多架构容器经 2026-12-14 维护者复裁显式延后，待出现真实 ARM64 Linux 部署目标后再按需启用）

### 5.1 逐文件精确改动清单

| 目标文件 | 精确改动内容 |
|---|---|
| `pyproject.toml:82-91`<br>`uv.lock` | 持 `integrator-lease` 从 `[tool.uv].environments` 与 `required-environments` 移除已于 2026-12 退役的 `win32/AMD64` 标记，统一收敛为 `linux/x86_64` + `darwin/arm64`（也可顺手并入 Batch 5B-3 一次刷新 `uv.lock`）；核验 `uv lock --check --offline` 与 `uv sync --check --locked --offline --all-packages` 零漂移。 |
| 容器与发布链路（保持不变） | `deploy/docker/Dockerfile`、`tooling/release/{environment_identity,artifact_gate}.py`、`.github/workflows/{deep-ci,release}.yml` 保持单架构 `linux/amd64` 构建、烟测、SPDX SBOM、Trivy 与 Sigstore attestation 零回归（`Dockerfile` 基础镜像已原生多架构，保留未来按需扩展的双向门）。 |
| 权威文档与票据收口（6 处） | 同步更新：<br>1. `README.md:54,62`（`basedpyright`/`import-linter` → `ty`/`tach` + `tsgo`）；<br>2. `AGENTS.md`（核对已同步 `tach.toml` 与工具链口径）；<br>3. `.github/workflows/README.md`（移除已退役的 `toolchain-shadow.yml` 节）；<br>4. `docs/engineering/{agent-harness,repository-map,toolchain}.md` 与 `docs/ops-manual.md`（更新 `ty`、`tach`、`tsgo`、`tach.toml`、`ty.tests.toml` 及平台支持口径 `linux/x86_64` + `darwin/arm64`）；<br>5. 实施完成后将接缝 4 实测对比表、全部 PR/SHA 证据与“延后 `linux/arm64`”裁决写回 `local-180.md` 与 `local-173.md`。 |

### 5.2 Batch 5B-4 与 Phase 5B 整体验收门（接缝 4 签收）
1. **单架构容器门禁零回归**：
   - 远端 `deep-ci.yml` `container-smoke`（`linux/amd64`）继续通过非 root `65532:65532`、`/readyz` 200、四字段身份回读、Syft SPDX SBOM 与 Trivy HIGH/CRITICAL 门禁。
2. **接缝 4 全套性能与等价性 SLO 实测**：
   - 同机（macOS ARM64 原生）冷/热实测 `task lint` + `task fmt-check` + `task type-all` + `task arch-check` + `task web-static` 合计压入 **`< 5–8s`**（较 Phase 0 前 ~75–105s 提速 ≥10×）；
   - 本地 `task verify-push` 中位耗时压入 **`< 45s`**；
   - 常驻故障探针单测（`tsgo` 5 探针 + `ty` 5 探针 + Ruff `ISC` + `tach` 5 探针）100% 检出；
   - `task harness-check`、`task check-contract`、`task web-ci`（16 路由 + UI/UX 全部门禁）、`task test-system`（11 条 `@axe-core/playwright` 旅程）与 `task verify-push --full` 全绿。

---

## 6. 跨批次核心风险与前置防踩坑清单

| 风险点 | 实盘核验触发机制 | 前置缓解方案 |
|---|---|---|
| **升级根 `typescript` 至 `7.0.2` 导致 `openapi-typescript@7.13.0` 运行时崩溃** | `openapi-typescript@7.13.0`（npm 最新版）硬导入 `typescript` 的 `ts.factory.*` / `ts.SyntaxKind`，而 `typescript@7.0.2` 无 `lib/typescript.js` | Batch 5B-1 按 §0.3.2 已定案方案在根加 `@typescript/typescript6@6.0.2` + 12 行子进程 `--import` 重定向，并用 `task check-contract` 实证零差异 |
| **`dependency-cruiser@18.2.0` 切 SWC 解析 286 个 `.tsx` 失败或静默丢失 40 个 `import type` 规则** | `18.2.0` 的 `swc/parse.mjs` 漏设 `tsx: true`；`18.9.1` 亦拒绝 `typescript@7.0.x` 且将 CLI 改名为 `bin/dependency-cruiser.mjs` | Batch 5B-1 升级至 `dependency-cruiser@18.9.1` + `@swc/core`，显式断言 `swc?.available`（fail-closed）并加单测验证 `import type` 越界与 `--related` 选测 |
| **`tsconfig-project-coverage.test.ts` 误用 `--listFilesOnly` 导致假失败** | `--listFilesOnly` 输出 264 个含 `node_modules/@types` 的文件，而非项目源码集 | Batch 5B-1 严格使用已在 CI 验证 100% 对等的 `tsc -p <config> --showConfig`（400/181/16/21 文件） |
| **`check_architecture_smells.py` 强压 `<300` 行误删双向依赖或 re-export 防线** | `check_external_package_metadata`（289L）+ `check_package_metadata`（65L）+ `check_cross_package_exports`（191L）非 `tach check` 覆盖 | Batch 5B-2 先实测 `tach check-external`，未完全等价部分迁入独立 `tooling/quality/package_hygiene.py` 纳入 `task arch-check`，`check_architecture_smells.py` 专注纯领域语义 `<300` 行且零删测试保障 |
| **`tach.toml` 遗漏 `ignore_type_checking_imports = false` 或 2 处传递桥退化** | `tach` 默认忽略 `TYPE_CHECKING` 导入；粗粒度模块图会放行 `platform -> kernel` 与 `backtest -> platform` | Batch 5B-2 在 `tach.toml` 锁死 `ignore_type_checking_imports = false`、`forbid_circular_dependencies = true`、`exact = true`，细拆 `exceptions`/`broker.gateways`/子模块并以合成探针单测永久回归 |
| **盲目开启 Ruff `"ISC"` 或 `allow-multiline = false` 引爆上千条误报** | 实测 `ISC003` 触发 285 错、`allow-multiline = false` 触发 1,023 错且与 `ruff format` 冲突 | Batch 5B-3 仅精准开启 `"ISC001", "ISC002"`（默认 `allow-multiline = true`，实测 0 错零冲突） |
| **未来若需启用 `linux/arm64` 容器时忽略 `[tool.uv].environments`（当前已延后）** | `uv.lock` 仅锁 `linux/x86_64` + `darwin/arm64`，`Dockerfile` 启用 `no-build = true` | 2026-12-14 裁定延后 `linux/arm64`；未来如出现真实 ARM64 Linux 部署目标，再补齐 `linux/aarch64` 锁环境、`TARGETARCH` cache 与 `artifact_gate.py --platform` |
