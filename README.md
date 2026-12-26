# Ditto

Ditto 是面向个人全栈量化投资者的本地优先 A 股个股与 ETF 决策工作站，
覆盖研究、回测、Paper Trading 与手工账户管理；系统不连接券商自动下单。

本仓库是联邦式 polyglot monorepo：Python 后端与 TypeScript Web 保留各自原生
生态，由根 Task 任务图、同一 OpenAPI 契约、同一 Git 提交和单提交精确制品身份
统一治理。

## 技术栈

Python 依赖由 [pyproject.toml](pyproject.toml) 与 [uv.lock](uv.lock) 固定；
解释器、Node 和 Task 的版本分别见 `.python-version`、`.node-version`、`.task-version`。
pnpm 由根 [package.json](package.json) 的 `packageManager` 固定。

根 [Taskfile.yml](Taskfile.yml) 是唯一跨栈任务图。uv 管理单包 Python 工程；
pnpm 管理 Web 依赖和叶子脚本，固定 Node 24 执行 Vite、Vitest、Playwright、契约 CLI 与前端脚本。

## 仓库地图

```text
ditto/
├── apps/
│   ├── backend/                 # FastAPI / CLI / Jobs / composition root
│   └── web/                     # React SPA
├── packages/
│   ├── kernel/                  # 零第三方依赖共享原语和 Protocol
│   ├── platform/                # 横切技术基础设施
│   ├── data/                    # 数据源、存储、质量和 PIT 查询
│   ├── features/                # 表达式、因子、物化与评估
│   ├── strategy/                # 策略、Alpha pipeline 与信号
│   ├── portfolio/               # 会计、持仓、现金与调仓
│   ├── risk/                    # 盘前/盘后风控
│   ├── execution/               # OMS、成交、审计与对账
│   ├── backtest/                # 回放、模拟、统计与报告
│   ├── analysis/                # 研究 control-plane
│   └── application/             # CQRS 与跨能力编排
├── contracts/openapi/v1.json   # 跨语言 API 语义快照
├── tests/system/                # production Web + real API E2E
├── tooling/                     # contracts / ci / harness / quality / dev / release
├── deploy/                      # 独立制品定义
└── docs/                        # 当前架构、ADR、runbook 与迁移证据
```

Python 以单一根 `pyproject.toml`（`name = "ditto"`，`hatchling` 后端）装配全部 12 个
逻辑能力目录（`apps/backend` + 11 个 `packages/*`）。模块依赖方向与公开接口由原生
`tach`（`tach.toml` 经 `tooling/quality/tach_check.py` 校验）机器强制；
单包合并没有放宽 `kernel`、`platform`、`application` 或 composition root 的边界。

根级配置文件速查（完整作用与引用关系见 [仓库文件地图](docs/engineering/repository-map.md)）：

| 文件 | 作用 |
| --- | --- |
| `pyproject.toml` + `uv.lock` | Python 单包工程（`hatchling`，`Linux x86_64` / `Linux ARM64` / `macOS ARM64`）、Ruff / Astral `ty` / pytest 配置与环境锁 |
| `package.json` + `pnpm-workspace.yaml` + `pnpm-lock.yaml` | pnpm 10 workspace（严格隔离 + `onlyBuiltDependencies: []`）、TypeScript 7.0 (`tsgo`)、版本钉死与安装策略 |
| `Taskfile.yml` / `mise.toml` | 唯一跨栈任务 DAG / 本地多工具声明式版本清单 |
| `.github/codecov.yml` | 覆盖率忽略同源配置（权威门禁在 `tooling/quality/coverage_gate.py`，Codecov SaaS 上传已退役） |
| `.github/codeql/codeql-config.yml` | PR / push 阶段生产与工具链范围 CodeQL 配置（周度定时保留全树扫描） |
| `tach.toml` / `.pre-commit-config.yaml` | Rust 依赖边界契约 / 提交前质量钩子（Ruff / `ty` / Biome / gitleaks） |
| `.gitleaks.toml` + `.gitleaksignore` | 秘密扫描配置与已审计误报指纹 |
| `.knowledge-policy.toml` / `.redocly.yaml` | 机器输入位置哨兵 / OpenAPI lint |
| `osv-scanner.toml` / `.trivyignore` | OSV 锁文件豁免与到期控制 / 容器漏洞扫描豁免 |
| `NOTICE` | 第三方开源归属声明（TradingView Lightweight Charts™） |
| `.python-version` / `.node-version` / `.task-version` | 解释器与工具版本钉死 |
| `ty.tests.toml` | 测试代码独立 Astral `ty` 类型检查配置（19 个字面目录，零 baseline） |
| `.agents` | 仓内技能与注册表。Git 三阶段和显式检查见 [Harness](docs/engineering/agent-harness.md) |

Web 依赖方向由 alias-aware dependency graph 强制：

```text
app/routes → workflows → feature public APIs → shared → ui/lib
feature api adapters → typed src/api → contracts/openapi/v1.json
```

## 快速开始

先安装上述声明版本的 uv、Task、Node 24 和 pnpm 10（来源与迁移映射见
[工具链说明](docs/engineering/toolchain.md)）。`task bootstrap` 显式安装锁定依赖，
`task browser-install` 显式准备 Playwright Chromium 与 WebKit。普通检查不会安装依赖或修改锁。

```bash
task bootstrap
task browser-install
task dev
```

`dev` 会为当前 worktree 分配隔离端口、state/cache/log 目录，等待 API/Web
readiness，并在 Ctrl-C、异常退出或超时后回收子进程。默认 profile 不读取真实用户
数据库、市场数据或凭证。

如需以原生单进程工作站模式启动（内置 FastAPI + 静态 Web + 嵌入式 APScheduler，零 CORS 配置）：

```bash
task web-build
uv run --no-sync ditto serve --web-dist apps/web/dist
```

macOS 常驻守护模板见 [deploy/macos/README.md](deploy/macos/README.md)；Docker 单服务双架构部署见 [deploy/docker/README.md](deploy/docker/README.md)。

## 根任务接口

| 命令 | 作用 |
| --- | --- |
| `task bootstrap` | 校验工具链并执行冻结锁文件安装 |
| `task dev` | 受监督地启动 API 与 Web |
| `task backend-static` | Python lint、format、type、architecture（不含测试） |
| `task check-backend` | `backend-static` 之后跑 fast tests |
| `task check-web` | Web lint、全部 TS project、unit、graph 与产品合同 |
| `task check-contract` | OpenAPI export/lint/`oasdiff` 差异审阅/codegen zero-diff |
| `task test-system` | production Web + 隔离真实 API 的 Playwright（支持 `-- --lane` 与 `-- --group`） |
| `task verify-macos` | 本机切版候选 SHA 隔离执行四项 macOS 原生/环回/WebKit 专项验收 |
| `task harness-check` | 根 Agent/Skill/hook、平台测试清单预检与工具回归 |
| `task check-static` | 十秒级跨栈纯静态 Fail-Fast 屏障（格式/Lint/类型/边界/契约静态/平台清单） |
| `task check-tests` | 统一并发预算的跨栈测试池（含精确 `nodeid` 证据去重） |
| `task check` | 唯一跨栈快速门；依次执行 `check-static` 与 `check-tests` |
| `task ci` | 覆盖率、PIT、全栈 E2E、安全与双架构发布制品全门 |
| `task check-changed` | Agent 本地反馈；按模块级影响范围选测试，未知路径 fail closed |
| `task verify-push` | 送审前对提交范围显式验证；默认按影响范围，`--full` 跑完整阶梯 |

Web 目录中的 pnpm scripts 是叶子开发入口，不定义另一套跨栈 `check/ci` DAG。
完整 `ci` 还会通过固定 digest 的 scanner image 构建、扫描并 smoke 后端容器，
因此本地执行需要可用的 Docker daemon；daemon 不可用时任务会 fail closed。

## API 契约

FastAPI 的 side-effect-free app factory 是 API 语义源，提交后的唯一跨语言契约为
`contracts/openapi/v1.json`。流水线执行：

1. 规范化导出并做字节比较；
2. Redocly `recommended-strict` lint；
3. oasdiff 对 merge base 与最新 `v*` tag 做差异审阅；
4. 离线 `openapi-typescript` 生成并 zero-diff；
5. Web 通过 `openapi-fetch` 的 `paths` 类型消费，feature adapter 再映射为 view model。

禁止手改 canonical snapshot 或 generated schema。API 变更请先阅读
[`contracts/AGENTS.md`](contracts/AGENTS.md)。

## 运行时与本地优先边界

生产进程不依赖 Git checkout、`.git`、`Taskfile.yml` 或 `parents[n]` 推断路径：

- `DITTO_CONFIG_ROOT`：显式配置；
- `DITTO_STATE_ROOT`：五域状态与数据根（`workstation/` RPO=0 用户账本与研究态、`reference/` RPO=0 标的主档与日历、`catalog/` 数据湖编目、`lake/` Zstd Parquet 黄金湖、`runtime/` 瞬态锁与调度水位，详见 [ADR 0024](docs/adr/0024-five-domain-storage-layout-three-sqlite-and-metadata-retirement.md)）；
- `DITTO_CACHE_ROOT`：可删除缓存。

API 默认只监听 loopback，CORS 使用精确 allowlist。Web 正式制品通过无秘密的
`ditto-runtime-config.json` 获得 API origin；正式构建不得启用 mock。Cloudflare 或
其他公网部署不属于默认架构，必须另立 ADR 与威胁模型。

## 正确性不变量

- 数据帧与表计算只使用 Polars，不引入 pandas。
- PIT 查询 fail closed；knowledge date、publication cutoff 和 source snapshot 必须传播。
- rolling 窗口左闭；因子、回测和信号必须有 future-sentinel 证据。
- 订单 FSM、账本、恢复、幂等、审计与重放语义不得被 UI 或 adapter 重定义。
- 禁止用 `TYPE_CHECKING`、延迟 import、re-export、`type: ignore` 或宽泛 `noqa`
  隐藏边界/类型问题。

## 发布

正式发布以同一 `vX.Y.Z` tag 校验三清单版本一致性（`pyproject.toml`、`package.json`、`apps/web/package.json`），要求发布提交具备成功的 `ci.yml`、`deep-ci.yml` 及同一精确 `GITHUB_SHA` 的实跑通过 macOS 平台证明（`platform-proof` 调用 `platform-macos.yml`，未命中时内联实跑阻断发版），交付推送至 GHCR 的单镜像双架构容器（`ghcr.io/chevy7/ditto`，`linux/amd64` + `linux/arm64`，内嵌预构建静态 Web、FastAPI 与嵌入式调度器）以及独立 Web 静态包、SPDX SBOM、`SHA256SUMS` 与 GitHub 原生 attestation。manifest 的 `release` 记录 `product_version`、`git_sha`、`api_contract_version` 与 `api_contract_sha256`，顶层 `backend_artifact` / `web_artifact` 记录两项制品 digest，运行时与前端按[单提交精确身份策略](contracts/openapi/README.md)校验契约与版本一致性。

## 协作入口

- Agent 规则：[`AGENTS.md`](AGENTS.md)
- 架构快速参考：[`docs/architecture/agent-context-pack.md`](docs/architecture/agent-context-pack.md)
- 边界标准：[`docs/architecture/boundaries-and-abstraction-standards.md`](docs/architecture/boundaries-and-abstraction-standards.md)
- 关键架构 ADR：[`docs/adr/README.md`](docs/adr/README.md)（[ADR 0021](docs/adr/0021-lean-two-tier-data-lake-and-quant-platform-simplification.md) / [0022](docs/adr/0022-engineering-sealoff-single-package-pnpm-and-embedded-scheduler.md) / [0023](docs/adr/0023-delivery-reliability-closure-and-merge-freeze-retirement.md) / [0024](docs/adr/0024-five-domain-storage-layout-three-sqlite-and-metadata-retirement.md)）
- 任务台账：[`docs/tasks/README.md`](docs/tasks/README.md)
- 测试指南：[`docs/engineering/testing.md`](docs/engineering/testing.md)
- Harness：[`docs/engineering/agent-harness.md`](docs/engineering/agent-harness.md)

变更前读取根到目标目录的全部 `AGENTS.md`。一项任务使用一个分支和一个 worktree；
contract、lockfile、migration 与 generator 配置由单一 integrator 写入。
