# local-182 · Batch 1：安全止血、零成本减法前置与质量门加固

- 本地 ID：`local-182`
- 状态：已完成（已合入 `main`：PR #47 / `639e8de99`，后续 `.gitleaksignore` 清理见 PR #50 / `c3156b265`）
- 标签：`done`
- 负责人：codex / antigravity
- 父票：[local-181](local-181.md)
- 关联：[ADR 0022](../../../adr/0022-engineering-sealoff-single-package-pnpm-and-embedded-scheduler.md) · [local-183](local-183.md)（下游已解锁）
- Blocked by：无
- 创建：2026-12-14 · 更新：2026-12-15
- GitHub 同步：未同步；URL：无

## 目标与范围

在展开任何包结构收口或运行时重构之前，先用高 ROI 的“止血 + 减法”清零全部已实证的安全漏洞、运行时活雷、静默门禁盲区、死依赖豁免与上下文矛盾，为后续 Batch 2–5 扫清噪声与干扰。

## 细化任务清单

### T1.1 · 清理死依赖、孤儿沙箱与失效独立监控栈（减法止血）
- [x] **卸载前端死依赖 `style-dictionary`**：删除 `apps/web/package.json` 中的 `style-dictionary` 依赖、未调用的 `apps/web/sd.config.ts` 与 `apps/web/scripts/export-tokens/sd-oklch-transform.ts`；刷新锁文件，同步移除 `osv-scanner.toml` 中对应的 5 条 `glob`/`minimatch` dev-only 漏洞豁免。
- [x] **归档孤儿研究沙箱**：移除或归档仓内不再消费的 `deploy/agent-sandbox/`（含其 `osv-scanner.toml` 4 条 Debian 豁免、静态 SBOM 与 `requirements.lock`），同步将 `docs/security/r5-agent-security-boundary.md` 标为已暂停/归档并修正 `README.md` 过时引用。
- [x] **下线失效独立 Grafana 监控套件与闲置 OTLP exporter**：移除 `deploy/observability/` 独立 Docker Compose 与失效仪表盘，从依赖清单移除闲置的 `opentelemetry-exporter-otlp-proto-http`（保留 `ditto_kernel.tracing` 零依赖抽象与最小进程内日志/tracing 桥接），更新相关配置注释与测试。
- [x] **清理仓库卫生残留**：移除 `.import_linter_cache/`、`apps/web/src/stores/` 空目录（将 `stores.test.ts` 移回对应 feature 目录）、`packages/data/src/ditto_data/storage/` 空目录、`components.json` 中未安装的 `lucide` 声明、`fresh_bootstrap.py` 残留的 `ditto.duckdb` 目标项，以及历史删档残留的孤儿 `__pycache__/*.pyc`（含 `tooling/quality/shadow/__pycache__` 与已删脚本字节码）。

### T1.2 · 修复 P0 生产安全与运行时活雷
- [x] **生产主源切 HTTPS**：将 `config/production/data_source.env` 中的 `HTTP_BASE_URL=http://api.tushare.pro` 修正为 `https://api.tushare.pro`，并移除配置文件中的多余 UTF-8 BOM。
- [x] **修复密钥预加载双 Bug**：在 `apps/backend/src/ditto_apps/registry/infra/config.py` 的 `_RUNTIME_SECRET_REFS` 中补入 `("fuyao", "api_key")`，并修改 `preload_runtime_secrets()` 在访问系统 Keychain 前优先检查对应环境变量（环境变量已设置时直接跳过 Keychain，根除无 GUI macOS 最长 90s 启动卡死）。
- [x] **修复结构化日志三大缺陷**：在 `packages/platform/src/ditto_platform/foundation/observability/logging.py` 中：
  1. 将 `"traceback": str(exc.traceback)` 修复为完整多帧格式化堆栈文本；
  2. 将朴素本地时间戳改为显式 UTC ISO-8601 时间戳；
  3. 隔离或保护核心保留字段（`timestamp`/`level`/`logger`/`message`），防止 `extra` 覆盖核心键。
- [x] **修复 SQLite 连接泄漏、绕过池化与日志目录死变量**：
  - 将 `packages/data/src/ditto_data/di/runtime.py` 退出清理从 `pool.close()` 修正为 `pool.close_all()`，并修正 `SQLitePool.close()` 摘除 `_all_connections` 泄漏引用；
  - 将 `risk_persistence.py` 与 `orders/sqlite_journal.py` 绕过连接池的裸 `sqlite3.connect` 统一接入标准连接池/WAL/FK/`busy_timeout` 策略；
  - 统一 `DITTO_LOG_DIR` 与 `LOG_DIR` 环境变量读取，消除 `supervisor.py`/`system_tests.py` 与后端配置错位。
- [x] **加固容器构建上下文**：在 `.dockerignore` 中补充忽略 `state/` 与 `.zcode/`，杜绝本地实盘账本与代理状态进入构建上下文。

### T1.3 · 封堵静默安全与测试门禁漏洞
- [x] **治理 `.gitleaksignore` 漂移并加存活机器门**：清理全部 17 条孤儿提交指纹、4 条已删文件树级条目与 6 条行号漂移条目；升级 `test_repository_policy.py`，机器断言每条提交级指纹的 commit 在 git 历史可达、每条树级指纹对应文件存在且目标行在有效范围内（拒绝空洞/失活条目）。
- [x] **修补证据门 `skipped == 0` 盲区与契约漏检**：在 `tooling/quality/required_suite_evidence.py` 中强制断言 JUnit `skipped == 0` 与 `failures == 0`；扩展 `--path` 支持多路径并将 `test_validation_error_compatibility.py` 纳入 `ci.yml` 的契约证据校验。
- [x] **修复 Harness 越权写盘与门禁绕过**：
  - 修复 `tooling/agent_harness/runner.py`，禁止只读 `check-changed`/`verify-push` 自动执行 `routes:generate` 写入受租约保护的 `routeTree.gen.ts`（改为只检过期并 fail-closed 报错提示）；
  - 修复 `tooling/agent_harness/policy.py` `_material_category` 顺序（先判 `_is_harness` 再判 `.md`），并清理 `_HIGH_RISK_*` 中已删文件、补全 v2/v3 核心路由与命令；
  - 清理 `validate.py` 重复解析 `package.json` 与死函数 `_event_matchers`。

### T1.4 · 收紧静态质量门与修复上下文冲突
- [x] **收紧双栈静态规则**：
  - 前端 `biome check` 启用 `--error-on-warnings` 并消除现有警告，收拢 `apps/web/scripts/**` 豁免面；
  - 后端 `pyproject.toml` 清理 5 条零匹配的死 Ruff `per-file-ignores`、启用 `T10`（`flake8-debugger` 拦截 `pdb`/`breakpoint()`）；收窄 `pytest` `filterwarnings`，将全局忽略 `DeprecationWarning`/`UserWarning` 替换为按模块精准豁免；
  - 修复 `scripts/test.py`（`--integration` 排除 `capacity`/`sandbox_live`）与 `scripts/analyze_slow_tests.py`（`-n auto` 排除 `serial`/`snapshot`）；
  - 对齐 `Taskfile.yml` `browser-install` 同时安装 `chromium` 与 `webkit`。
- [x] **消除上下文与技能冲突**：
  - 修复 `.agents/skills/ditto-pit-safety/SKILL.md` 的断链锚点（`#scope`）及与 `references/pit-contract.md` 关于 `retained release` 和 `shift(1)` 的语义矛盾；
  - 调整 `.ignore`，放开当前本地工单目录 `docs/evidence/734-local-handoff/local-tickets/` 使其可被 `rg`/`fd` 正常检索；
  - 清理架构上下文文档中残留的 `.importlinter` 过时引用，统一仓库 URL 指向 `Chevy7/ditto`。

## 授权边界与验证接缝

- **已授权高敏项**：删除 `style-dictionary` 与闲置 `opentelemetry-exporter-otlp-proto-http`、归档 `deploy/agent-sandbox/` 与 `deploy/observability/`、清理 `.gitleaksignore` 与 `osv-scanner.toml`（均已于 ADR 0022 拍板）。
- **对应验收接缝**：
  - **接缝 1**：运行 `task check`、`task harness-check`、本地 `osv-scanner` 与 `gitleaks` 扫描，验证 5 条 `style-dictionary` OSV 豁免清零、`.gitleaksignore` 零漂移条目、Biome `--error-on-warnings` 绿灯；新增/更新单测验证 `required_suite_evidence` 遇到 `skipped > 0` 时 fail-closed、`check-changed` 绝不修改 `routeTree.gen.ts`、`.zcode/**/*.md` 命中 `harness` 分类。
  - **接缝 2（局部）**：单测验证异常 JSONL 含多帧堆栈与 UTC 时间、环境变量存在时不调用 Keychain、`fuyao` 纳入预加载、`pool.close_all()` 释放全部线程连接。
- **退出标准**：全部任务勾选完成、适用门与 PR `CI gate` 全绿并合入 `main` 后解锁 [local-183](local-183.md)。

## 封板复核记录（2026-12-15）

- 合入记录：`639e8de99`（PR #47）与 `c3156b265`（PR #50）。
- 2026-12-15 封板复验：`osv-scanner.toml` 0 条死依赖豁免（仅保留 3 条上游 `orjson` 30 天临时豁免至 `2027-01-10`）；`test_security_gitleaksignore_liveness_and_incremental_guard`、`test_run_checks_mutations_skips_and_multi_path_cli`、`biome check --error-on-warnings .`、`task check` 与 `task harness-check` 全绿。
