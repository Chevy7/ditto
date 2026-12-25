# Web 测试

风险和证据原则见 [根测试指南](../../../../docs/engineering/testing.md)。React Testing Library 通过角色、标签、可见文案与用户事件观察行为；MSW 表达单元测试网络边界，避免仅断言内部调用细节。

## 入口与环境

- 从 Web 目录（`apps/web`）执行：
  - `pnpm run test:unit [files...]`：运行 `unit`（jsdom）与 `unit-node`（node）两个互斥单测项目；支持直接传入目标文件或名称过滤参数定向复测（如 `pnpm run test:unit src/lib/quant-decimal.test.ts`），无参运行全量单测；
  - `pnpm run test:coverage`：生成原生 `@vitest/coverage-v8` 覆盖率报告（范围单源定义于 [`vitest-coverage-scope.mjs`](../../vitest-coverage-scope.mjs)，阈值见 [`vitest.config.ts`](../../vitest.config.ts)，并由根 `coverage_gate.py` 校验 PR Patch ≥ 90%）；远端 CI 通过 `test:coverage:shard`（3 分片 `--reporter=default --reporter=blob`，按最高 `run_attempt` 隔离制品并在失败时向 `$GITHUB_STEP_SUMMARY` 直出定位摘要）+ `scripts/verify-web-shards.mjs`（含非零执行用例数校验）+ `test:coverage:merge` 合并原始 V8 计数并核验全部未触及源文件留在分母内；
  - `pnpm run test:scripts [files...]`：运行 `scripts/*.test.{ts,mjs}` 工具与令牌/路由/分片门禁脚本测试（同样支持定向传参）。
- **测试初始化分层与按需 MSW**：[`vitest.config.ts`](../../vitest.config.ts) 将不依赖 DOM 或网络拦截的纯逻辑/模型/契约单测划入 `unit-node`（`environment: "node"`，仅加载 `src/test/setup-base.ts`），需要 DOM 的组件测试留在 `unit`（`environment: "jsdom"`，加载 `src/test/setup-dom.ts`，在保持 `5s` 单测硬超时不变的前提下将 Testing Library `asyncUtilTimeout` 设为 `2500ms` 以覆盖 `React.lazy` 冷分块编译）。MSW 服务器剥离至按需引入的 `@/test/setup-msw`（由 `dependency-cruiser` 规则 `msw-node-server-only-through-setup-msw` 禁止绕过直引 `src/mocks/server.ts`），非网络测试零 MSW 启动与夹具加载税。
- 从仓库根执行跨栈标准入口：
  - `task web-test [-- <files...>]` / `task web-scripts-test [-- <files...>]`：带位置参数透传的前端单测/脚本定向或全量入口；
  - `task check-web`：日常 Web 静态检查 + 单元测试 + 脚本测试 + 架构/令牌/路由审计；
  - `task web-ci` / `task web-quality`：完整 Web 质量与覆盖率门禁；
  - `task test-system [-- --lane <lane> | --group <group>]`：生产构建 Web + 隔离真实 FastAPI 后端的全栈无 mock Playwright 系统测试（9 条隔离车道，CI 按 `tooling/ci/system_e2e_groups.py` 拆为 `primary` / `decision-factors` / `visual-backtest` / `markets-perf` 4 组并行，覆盖全部 17 路由与 4 向 `@axe-core/playwright` 无障碍扫描）。

首次运行浏览器测试前从仓库根执行 `task browser-install` 准备锁定的 Chromium 与 WebKit。`routeTree.gen.ts` 与令牌产物通过既有生成脚本校验（`routes:check` / `build:tokens:check`），严禁手改生成物。

## 视觉、无障碍与契约核验

跨栈契约变更遵守 [契约指南](../../../../contracts/AGENTS.md)。UI 变更按实际影响在 `1366×768` 等目标视口及 `Mist`（银雾）/ `Carbon`（纯炭）× `CN` / `Intl` 四向组合下验证布局、对比度、键盘焦点与空/错/陈旧态；遇到测试超时先排查端口/CPU 争用或真实异常，不盲目放大 timeout 或重试次数。
