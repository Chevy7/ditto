# Ditto Web（`apps/web`）

Ditto Workstation V15 的 React 单页应用。作为根 monorepo 的 pnpm workspace 成员，由根 `Taskfile.yml` 统一编排，通过提交入库的 OpenAPI 3.1 快照（`contracts/openapi/v1.json`）与本地 FastAPI 后端类型安全协作（亦可由 `ditto serve --web-dist apps/web/dist` 单进程同源托管）。

## 技术栈与边界

- React 19、TypeScript 7 (`tsgo`)、Vite 8、Tailwind CSS v4、TradingView Lightweight Charts 5.x。
- TanStack Router / TanStack Query、Zustand、Vitest、Playwright、Biome。
- `openapi-fetch` 绑定 `src/api/generated/schema.d.ts` 中的编译期 `paths`，结合精简后的 `src/api/generated/operation-contracts.ts` 在运行时核验声明的 2xx 成功状态与 JSON 响应边界；传输 DTO 封装在各自 feature 内部，跨 feature 公开契约与派生/聚合视图使用 `camelCase` view model。
- `Node 24 + pnpm 10` 是唯一前端运行时与包管理器；唯一锁文件位于仓库根 `pnpm-lock.yaml`（`onlyBuiltDependencies: []` 严格隔离）。
- 正式构建产物通过无秘密的 `ditto-runtime-config.json` 获取 API origin，严禁编译期硬编码 `VITE_API_BASE_URL` 或在生产包启用 mock。

依赖方向由 `dependency-cruiser` 机器强制：

```text
routes → workflows → feature public APIs → shared domain/chart components → components/ui + lib
feature api adapters → typed src/api → contracts/openapi/v1.json
```

## 开发与验证

从仓库根目录执行跨栈权威入口：

```bash
task bootstrap
task dev
task check-web
task check-contract
task test-system
```

仅调试前端叶子脚本时，可在本目录执行：

```bash
pnpm run lint
pnpm run type
pnpm run arch:check
pnpm run audit:routes
pnpm run audit:tokens
pnpm run test:unit
pnpm run test:scripts
pnpm run build
```

## 目录结构

```text
src/
├── api/             # typed transport、runtime-config、generated OpenAPI schema/contracts
├── workflows/       # 跨 feature 用例编排
├── features/        # feature public API、adapter、组件与局部状态
├── routes/          # TanStack Router 17 条权威产品路由装配
├── components/      # 共享 UI 原语、ChartCockpit 与数据可视化组件
├── lib/             # 零业务依赖工具函数与 OKLCH 辅助
└── styles/          # V15 Mist/Carbon 8 层 OKLCH 设计令牌与主题
scripts/             # 路由树生成、依赖图选测、4 向对比度与包体预算校验脚本
public/              # runtime-config 模板、MSW worker（仅开发态）与静态资源
```

修改前请先阅读 [AGENTS.md](AGENTS.md)、[PRODUCT.md](PRODUCT.md) 与 [DESIGN.md](DESIGN.md)；跨栈契约变更同时遵守 [`contracts/AGENTS.md`](../../contracts/AGENTS.md)。
