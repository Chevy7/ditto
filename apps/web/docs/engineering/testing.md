# Web 测试

风险和证据原则见 [根测试指南](../../../../docs/engineering/testing.md)。React Testing Library 通过角色、标签、可见文案与用户事件观察行为；MSW 表达单元测试网络边界，避免仅断言内部调用细节。

## 入口与环境

- 从 Web 目录（`apps/web`）执行：
  - `pnpm run test:unit`：运行 `src` 组件与逻辑单元测试；
  - `pnpm run test:coverage`：生成原生 `@vitest/coverage-v8` 覆盖率报告（阈值见 [`vitest.config.ts`](../../vitest.config.ts)，并由根 `coverage_gate.py` 校验 PR Patch ≥ 90%）；
  - `pnpm run test:scripts`：运行 `scripts/*.test.mjs` 工具与令牌/路由门禁脚本测试。
- **纯逻辑测试按真实依赖声明 Node 环境**：不触碰 DOM、组件渲染或 MSW 的纯函数测试在首行标注 `// @vitest-environment node`，消除每文件 jsdom 启动开销；用到 `document`/`window`、Testing Library 或 DOM 匹配器的文件保持默认 jsdom。
- 从仓库根执行跨栈标准入口：
  - `task check-web`：日常 Web 静态检查 + 单元测试 + 架构/令牌/路由审计；
  - `task web-ci` / `task web-quality`：完整 Web 质量与覆盖率门禁；
  - `task test-system`：生产构建 Web + 隔离真实 FastAPI 后端的全栈无 mock Playwright 系统测试（11 条旅程，覆盖全部 17 路由与 4 向 `@axe-core/playwright` 无障碍扫描）。

首次运行浏览器测试前从仓库根执行 `task browser-install` 准备锁定的 Chromium 与 WebKit。`routeTree.gen.ts` 与令牌产物通过既有生成脚本校验（`routes:check` / `build:tokens:check`），严禁手改生成物。

## 视觉、无障碍与契约核验

跨栈契约变更遵守 [契约指南](../../../../contracts/AGENTS.md)。UI 变更按实际影响在 `1366×768` 等目标视口及 `Mist`（银雾）/ `Carbon`（纯炭）× `CN` / `Intl` 四向组合下验证布局、对比度、键盘焦点与空/错/陈旧态；遇到测试超时先排查端口/CPU 争用或真实异常，不盲目放大 timeout 或重试次数。
