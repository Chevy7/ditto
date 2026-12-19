# Ditto Web Agent Guide

React SPA 消费同仓 FastAPI 的本地 OpenAPI 契约。Web 依赖和叶子任务由 pnpm 10（Node 24）管理，跨栈验证从根 `Taskfile.yml` 入口执行。

## 按任务读取

- 产品方向、范围与 17 条权威路由：读 [PRODUCT.md](PRODUCT.md)；待实施任务见 [`docs/tasks/`](../../docs/tasks/README.md)。
- 视觉系统、OKLCH 银雾/纯炭令牌与 V15 桌面壳层：读 [DESIGN.md](DESIGN.md) 与 [V15 交互参照说明](../../docs/design/README.md)。
- 路由覆盖与令牌门禁：`pnpm run audit:routes`、`pnpm run audit:tokens:dead-links --ci`、`pnpm run audit:tokens:contrast` 与 `pnpm run build:tokens:check`。
- 组件归属与依赖方向：[前端架构](docs/engineering/frontend-architecture.md)。
- 行为、类型与系统 E2E 验证：[Web 测试说明](docs/engineering/testing.md)；跨栈/API 变化另读 [契约指南](../../contracts/AGENTS.md) 并加载 `ditto-contract-pipeline` 技能。
- 宿主配置与增量选测：[根 Harness](../../docs/engineering/agent-harness.md)。

## 不变量

- 当前源码、TypeScript 7 (`tsgo`) 类型与 `dependency-cruiser` 依赖图定义行为；历史原型或旧文档不覆盖现行实现。
- 生产 TypeScript strict；API path/method/params/body/response 由 generated `paths` 推导，generated DTO 经 feature adapter 转为 view model。
- 服务端状态用 TanStack Query，跨页面客户端偏好用 Zustand，局部 UI 状态保持局部。
- 跨 feature 工作流归 `src/workflows`，只消费 feature public API；`components/ui` 与 `lib` 不反向依赖 feature。
- 静态视觉值唯一来自 `src/styles/design-tokens/*.css`；inline style 仅限数据驱动运行时几何。
- 数据界面完整覆盖 loading、empty、error、stale；键盘操作、高对比度实线 focus、四向 WCAG 2.2 AA 对比度与破坏性操作确认必须有效。
- `routeTree.gen.ts`、设计令牌导出与 OpenAPI 生成物均通过既有 generator 更新（受 integrator 单写 lease 保护），严禁手改或扩大 lint/type ignore 绕过失败。
