# local-180 · Phase 5：2026 原生极速静态工具链（tsgo / ty / tach）与多架构容器跃迁

- 本地 ID：`local-180`
- 状态：开放（可于 `local-179` 完成后先行开展只读影子基准评测；正式切换等待 `local-177` 瘦身收官后落地）
- 标签：`ready-for-agent`
- 负责人：未认领
- 父票：[local-173](local-173.md)
- 关联：[ADR 0021](../../../adr/0021-lean-two-tier-data-lake-and-quant-platform-simplification.md) · [工程底座与 DevOps 蓝图](../../../design/2026-12-11-ditto-engineering-devops-blueprint.md) · [local-179](local-179.md) · [local-177](local-177.md)
- Blocked by：[local-179](local-179.md), [local-177](local-177.md)（影子基准可于 `local-179` 后提前并行）
- 创建：2026-12-11 · 更新：2026-12-11
- GitHub 同步：未同步；URL：无

## 目标与范围

在 `local-174`–`local-177` 完成全栈瘦身与包结构收口后，将双栈静态类型检查与 Python 模块架构边界全面迁入 2026 原生 Go/Rust 极速工具链，并补齐面向维护者 macOS ARM64 本机环境的容器多架构能力，把全仓静态门固定耗时从 ~75–105 秒压至 **<5 秒**，同时将手写架构治理代码瘦身 ~80%。

## 核心交付项

1. **Web 类型检查跃迁至 TypeScript 7.0（`tsgo` 原生 Go 编译器）**：
   - 经维护者依赖升级授权后，将根与 Web 统一升级至 TypeScript 7.0 原生编译链路，验证全部 4 个 tsconfig 子项目（browser / unit / playwright / tooling）及 `tsconfig-project-coverage.test.ts` 严格标志零降级；
   - 实测 `task web-type` 耗时由 ~30s 压降至 ~3s 级别，并清理旧版增量缓存失效的折中处理。
2. **Python 类型检查影子评测与切换 Astral `ty` 1.0（Rust）**：
   - 在 CI 新增非阻断影子步骤运行 `ty` 与 `basedpyright`（`packages/**/src` strict + `apps/backend/src` + `tooling/` + `tests`），按诊断覆盖表逐项核对差异（特别核验未注解 `Any`、泛型协变/逆变、Protocol 匹配与 `type: ignore` 校验）；
   - 影子比对达标并获维护者批准后，将本地 `pre-commit` 与 `task verify-push` 切换至 `ty`（预计全仓 40.6s → ~1–2s），CI 按等价度结论决定单轨切换 `ty` 或短期双轨过渡。
3. **Python 架构边界迁至 `tach`（Rust）并大幅瘦身手写嗅探脚本**：
   - 配合瘦身后的 13 包结构建立声明式 `tach.toml` 接管包级/子包级物理导入边界、循环检测与公有接口约束；
   - 退役 `.importlinter` 中被 `tach` 完全等价覆盖的物理边界契约及 `scripts/architecture/check_architecture_smells.py` 中 1,729 行手写导入白名单，将 `check_architecture_smells.py` 收缩至 <300 行纯 Ditto 领域语义检查，使 `task arch-check` 由 ~37s 压降至 **<2s**。
4. **容器多架构支持（`linux/amd64` + `linux/arm64`）**：
   - 升级 `deploy/docker/Dockerfile`、`tooling/release/artifact_gate.py` 与 `release.yml`，支持在维护者 macOS ARM64 主机原生无转译构建并运行 `linux/arm64` 镜像，发布流程按需支持双架构或保持 amd64 发布 + arm64 本地零转译验证。

## 验收与测试边界

- **接缝 4（静态门等价性与性能实测）**：
  - 构造一组故意注入的类型违例（含 Protocol 不匹配、严格空值、非法 `Any`、`tooling/` 错误）与架构越界导入（跨能力平面直导、`kernel` 反向导入、私有子模块越权导入），证明 `tsgo`、`ty` 与 `tach` 100% 检出无漏报；
  - 同机实测对比切换前后耗时：全仓静态门（`lint` + `fmt-check` + `type-all` + `arch-check` + `web-static`）合计 **<5–8s**，本地 `task verify-push` 中位耗时 **<45s**；
  - `task artifact-gate` 在 `linux/arm64`（macOS ARM64 本机）与 `linux/amd64`（CI）双平台均通过 `/readyz`、身份回读、SBOM 与 Trivy 门禁。
