# local-177 · Phase 3：策略 5 积木 Studio、信号否决、单账本与量化×PA/ICT/威科夫复盘驾驶舱（含全站 15 路由终审）

- 本地 ID：`local-177`
- 状态：Batch 3A–3C 已合入 `main`，Batch 3D 收官分支待评审合并
- 标签：`ready-for-review`
- 负责人：codex / antigravity
- 父票：[local-173](local-173.md)
- 关联：[ADR 0021](../../../adr/0021-lean-two-tier-data-lake-and-quant-platform-simplification.md) · [四层评审与瘦身蓝图](../../../design/2026-12-10-ditto-quant-platform-simplification-blueprint.md) · [Workstation UI/UX v2 蓝图](../../../design/2026-12-10-ditto-workstation-ui-v2-blueprint.md) · [工程底座与 DevOps 蓝图](../../../design/2026-12-11-ditto-engineering-devops-blueprint.md)
- Blocked by：[local-176](local-176.md)
- 创建：2026-12-10 · 更新：2026-12-14
- GitHub 同步：PR `#37`（3A）、`#38`（3B）、`#39`（3C）已合入 `main`；Batch 3D 本地分支就绪待建 PR

## 目标与范围

收敛策略与账本碎片化，打通“盘后筛选变化与次日计划 → 5 积木策略激活 → 自动 Paper 跟跑 → 今日信号执行/主动否决 → 单一手工实盘账本 → 量化×PA/ICT/威科夫/聪明钱深度复盘驾驶舱”完整全栈闭环，打造 Ditto 核心护城河并完成全站 15 路由的日夜视觉一致性终审。

## 核心交付项

1. **6 套并行策略抽象收敛为单一 5 积木 `StrategySpec`**：
   - 统一 5 积木可组合模型：`Universe & Mask` → `Alpha/Ranking` → `Regime & Exit Overlay`（接入全球宏观与市场宽度、移动止损、四月小市值空仓规则）→ `Allocation & Rebalance`（含等权/波动率倒数/风险平价与 **Buffer 阈值缓冲换仓**）→ `Execution Assumptions`；
   - 吸收退役 `SelectionPipeline`、`IndustryRotationService`（去掉硬编码权重）、`ETFAllocationCommand`、`StrategySpec` v1 与 7/8 垫片节点的旧 `StrategySpecV2`；
   - Web 选股器 `/markets/screener` 直接复用前两积木，支持一键无损转为策略草稿（消灭 `HandoffGap`）。
2. **极简 3 态治理、Paper 自动跟跑与单手工账本**：
   - 15+ 步多角色审批流压缩为 `Draft / Active / Archived` 三态；删除多角色确认短语与滥用 `strategy_artifact` 存储授权/分配记录的逻辑；
   - `Active` 策略每晚 Wave 2 后自动生成次日信号包，Paper 账户支持按 `next_open`/`next_vwap` 自动机械跟跑（保留人工干预覆盖口）；
   - Manual 全面统一至事件溯源单账本（`account_journal_*`，支持交割单导入、精准分红/税费、银证转账与冲正更正），在计划与成交事件扩展可选风控字段 `{ planned_entry, planned_stop, planned_target, risk_1r }` 与 `data/state/attachments/` 本地轻快照相对路径引用（SQLite 严禁存 Blob），彻底退役重叠的 `trade_intents`/`execution_fills` 平行栈。
3. **量化 × PA/ICT/威科夫/聪明钱复盘驾驶舱**：
   - **自动化组合归因**：Brinson–Fachler 归因（行业配置 + 个股选择 + 交互收益 vs 全收益/ETF 基准）、Top-10 盈亏贡献榜、市值/风格暴露与宏观状态分段收益、实盘激活因子的滚动 IC 衰减健康灯；
   - **Model → Paper → Manual 四腿执行 Alpha 瀑布**：任意复盘周期（周/月/季/年）自动拆解为：执行摩擦 + PA/ICT/威科夫择时价差 Alpha（Timing）+ 否决信号事后表现 Alpha（Veto）+ 主观覆盖与提前止盈止损 Alpha（Override & Exit），保证收益恒等式对平；
   - **日/周 K 线交易回放 + 聪明钱/威科夫副图**：自动标注模型信号日与实际买卖加减仓点、单笔交易 MAE（最大不利偏移）/ MFE（最大有利偏移）及占 `1R` 比例、主力大单净流 / ETF 份额流 / 相对强弱线与关键量价/高低点结构标记；
   - **结构化交易标签统计学与月度日历**：每笔 Manual 成交与周期复盘支持勾选预设与自定义标签（`ICT_FVG`、`ICT_LiquiditySweep`、`Wyckoff_Spring`、`Wyckoff_UTAD`、`PA_BOS_Retest`、`违纪_追高` 等），自动统计笔数、胜率、盈亏比、**基于 `risk_1r` 精确分母的期望 R 倍数**与平均 `MAE/MFE`；新增按自然日聚合的月度盈亏与纪律日历接口。
4. **前端切片 3 · 选股转策略 + 5 积木 Studio + 今日信号/`1R` 试算/否决 + 单页三账户 + 复盘驾驶舱 + 全站终审**：
   - **选股器 v2（`/markets/screener`）**：直接复刻 5 积木前两块，落地每日收盘自动固定筛选的**新增/退出变化清单**（多筛选按标的一行聚合、行内近 10 日缩略图与命中值/阈值、`J/K` 分屏快查）、**一键无损“转为策略草稿”**、以及**“记入次日计划”**（支持纯观察或显式选账户、手写或一键沿用筛选条件、保存后严格回到原行/原排序/原滚动与展开态）；
   - **5 积木 Strategy Studio（`/research/strategies` + `/$id`）**：5 段清晰可视化积木编辑 + 自动高亮相对父版差异 + 3 态胶囊 + 内置“3 秒快测 / 20 秒终验 / 一键激活并开启 Paper 自动跟跑”；删除旧双轨编辑器、多角色短语审批弹窗与 `/research/strategies/$id` 冗余中间页；
   - **今日信号与统一三账户（`/portfolio/signals` + `/portfolio/accounts`）**：`/portfolio/signals` 展示激活策略目标 vs 持仓差异、一字板/解禁排雷，内嵌**事前 `1R` 仓位与风险计算器**（按总资金、单笔风险 %、入场价与结构止损价自动按 100/200 股取整算股数与买入后行业集中度），提供一键“记入实盘成交”（自动带入 `1R` 参数）或**“放弃信号并选 PA/ICT/威科夫否决理由”**；`/portfolio/accounts` 页首无刷新切换 `Model / Paper / Manual`（统一账户专色：矿蓝/灰紫/暖琥珀），Manual 录入改用代码/中文名联想（彻底消灭数字 ID）+ 内联 `1R` 止损目标与 PA/ICT/威科夫结构/纪律标签芯片 + 1–3 张本地轻快照图片与 Markdown 笔记附件 + 冲正前后现金对比；彻底删除 `/portfolio/transactions`、旧 `FillLedgerList`/`OrdersPage`、假 Mock 工作区 `portfolio-workspace`/`risk-workspace` 及 1,434 行冗余手写 `runtime-validation.ts`；
   - **深度复盘驾驶舱（`/portfolio/review`）与 K 线图层（`/instruments/$id`）**：整合 12 月 3 日 Weekly Review B（左栏带符号资金恒等式 `期初 + 净入金 + 扣费后损益 = 期末`、点分项直达账本）+ 右栏**交互式四腿执行 Alpha 瀑布桥图**（点击柱子联动筛选对应成交）+ **Brinson 归因与 Top-10 贡献** + **精确 `1R` 分母的 PA/ICT/威科夫标签胜率期望矩阵** + **月度盈亏与纪律日历热力格**（点击日期展开当日成交/计划/笔记）+ 偏差优先的计划/附注对照 + 原位滑出 **Chart Cockpit K 线交易回放与 `[`/`]` 逐根推演（Bar Replay）**（模型信号日、买卖箭头、MAE/MFE 价位带、ICT FVG 价区 Primitive、Swing H/L、相对成交量与主力大单/ETF 份额流副图）+ **一键导出带 PIT 口径的高清 PNG / Markdown 复盘备忘录 / CSV**；
   - **风险中心（`/portfolio/risk`）与全站终审**：落地集中度/行业/市值暴露与实盘激活因子滚动 IC 衰减健康灯；对全部 15 核心路由执行一次完整的 `impeccable audit` + `polish` 日夜跨页一致性终审，同步更新 `docs/architecture/capability-maturity.md`、`CONTEXT.md`、`apps/web/DESIGN.md` 与 `apps/web/PRODUCT.md`。
5. **工程底座同频切片 3 · 账本属性测试、精炼 E2E 金字塔、`uv_build` 与均衡分片收口**：
   - 新增基于 `Hypothesis` 的 **Manual/Paper 事件溯源账本现金/持仓守恒、负余额拒绝与冲正重放幂等性属性测试**；
   - 围绕 15 核心路由将 `tests/system/` 精炼收口为 **8–12 条高杠杆全栈 Playwright 旅程**（100% 覆盖 `@axe-core/playwright` 无障碍审计，macOS 深度层加跑 WebKit 烟测，全量 `task test-system` 耗时压至 **<2 分钟**）；随单组件迁移移除 334 KiB `recharts` 依赖；
   - 将 13 个 Python workspace 包的构建后端由 `setuptools/wheel` 统一迁移至 Astral 原生 Rust 构建后端 **`uv_build`**，并统一 `requires-python = ">=3.13,<3.14"`；
   - 依据全栈瘦身后的真实测试体量将 CI 后端分片重校为 **4–6 个均衡分片**（PR 快速门 p50 **≤3–4 分钟**），建立周度自动刷新 `tooling/quality/shard_durations.json` 的机制，并清理 `scripts/acceptance/` 与 `scripts/evidence/` 中已无消费的历史旧层脚本。

## 验收与测试边界

- **接缝 2（FastAPI 公共契约 + `task check-contract`）**：
  - 选股器转策略零损耗、策略 3 态流转、Buffer 换仓降低换手边界、Paper 自动跟跑生成确定性模拟成交、单手工账本冲正重建恒等；
  - 事前 `1R` 仓位试算按主板 100 股/科创 200 股精确取整、附件路径安全隔离且 SQLite 零 Blob 写入；
  - Brinson 三项之和严格等于超额收益、四腿执行 Alpha 瀑布之和严格等于 Manual 相对 Model 收益差、MAE/MFE 与基于 `risk_1r` 的期望 R 倍数通过手算样本精确对账。
- **接缝 3（Playwright `task test-system` + Impeccable 全站终审）**：完整走通纯 Web 端到端闭环（多筛选变化清单 `J/K` 分屏快查并写计划原行返回 → 一键转 5 积木策略并激活 → 今日信号用 `1R` 试算执行一条、主动否决一条 → Manual 代码联想录单、打 PA/ICT/威科夫标签并挂盘面快照 → 复盘页核对 `240k + 10k - 2k = 248k` 资金恒等式、四腿执行 Alpha 瀑布、Brinson、月度盈亏日历、K 线买卖点/MAE·MFE/FVG 回放与 `[`/`]` 推演、精确 R 倍数标签表及 Markdown/PNG 导出）；15 核心路由全数通过日夜 WCAG AA、键盘回程与 60Hz 验收。
- **接缝 4（架构门）**：`task arch-check` / `task verify-push` 全绿，验证旧并行抽象、旧手工栈、假 Mock 与废弃路由已无残留调用方。

## Phase 3 分批交付与验收证据（2026-12-13 – 2026-12-14）

### Batch 3A · 策略 5 积木 v3、单账本 v2、Wave 2 自动跟跑与复盘驾驶舱后端（已合入 `main@8ae520c54`，PR `#37`）

- **A1 统一 5 积木策略与选股器 v2**：落地 `StrategySpecV3`（5 积木 + Buffer `K1/K2` 阈值缓冲换仓 + `RiskParityAllocator` Spinu/CCD ERC）、`Draft / Active / Archived` 3 态治理（`BEGIN IMMEDIATE` 原子态迁移与 CAS 防覆盖）及复用前两积木的选股器 v2（盘后新增/退出变化清单与无损转草稿）。
- **A2 Wave 2 自动跟跑、单账本 v2 与 `1R` / 否决**：落地 Wave 2 `on_eod_signal_ready` 信号自动化与 Paper `auto_follow`（`next_open`/`next_vwap`，含完整 Block 3/4 与买方费滑预留）、事件溯源单手工账本非负现金/冲正不变量、事前 `1R` 仓位试算（主板/ETF 100 股、科创板 200 股）、`SafeAttachmentStore` 相对路径轻快照附件（SQLite 零 Blob）与 `signal_vetoes` 表。
- **A3 复盘驾驶舱零 I/O 数学内核与契约**：在 `ditto_analysis.review_cockpit` 落地 Brinson–Fachler + Carino 链接、Model→Paper→Manual 四腿执行 Alpha 瀑布、MAE/MFE + 精确 `1R` 交易回放与 PIT-safe Swing/FVG/RVOL、严格限定 `risk_1r > 0` 分母的标签胜率期望、月度盈亏日历与实盘因子滚动 IC 健康灯；完成 Dishka DI、向后兼容 FastAPI 路由与 OpenAPI/Web 契约更新。
- **A4 属性测试与集成回归**：新增 Hypothesis 单账本资金/持仓守恒与冲正幂等属性测试、附件安全测试、Wave 2/Paper 自动跟跑与 PIT 未来哨兵测试及全量 ASGI 路由集成测试。

### Batch 3B · Workstation UI v2 业务页面、卸载 `recharts` 与 16 路由收口（已合入 `main@30304bfcb`，PR `#38`）

- **B1 轻量语义数据可视化与回放原语**：扩展 `ChartCockpit` 标记与确认时间，新增拼音联想匹配器、`useBarReplay`（`[`/`]` 局部键盘推演）、`ExecutionAlphaWaterfall`、`BrinsonAttributionChart`、`MonthlyPnlCalendarHeatmap`、`PreTrade1RCalculator` 与 `InstrumentAutocomplete`。
- **B2 全栈闭环页面落地**：交付选股器 v2（`/markets/screener`，新增/退出变化聚合、一键转策略草稿与次日计划保存保位）、5 积木 Strategy Studio（`/research/strategies/$id`）、今日信号与 `1R` 试算/否决（`/portfolio/signals`）、单页三账户与单手工账本（`/portfolio/accounts`，零刷新切 `Model/Paper/Manual`、冲正前后预览与本地轻快照附件）、量化×PA/ICT/威科夫深度复盘驾驶舱（`/portfolio/review`）、风险中心（`/portfolio/risk`）与标的驾驶舱可开关 PA/ICT/RVOL/聪明钱图层（`/instruments/$id`，默认关闭且严守 PIT）。
- **B3 16 权威路由收口与去重**：移除 `recharts` 依赖（零残留引用），拆除 `prototype-api`、`runtime-validation.ts` 与旧投资组合/选股遗留层，将全站活动路由收口至 16 条权威产品路由并完成三轴审查修复。

### Batch 3C · 后端并行旧栈大拆除、E2E 金字塔收口与 16 路由日夜终审（已合入 `main@6f409e3fa`，PR `#39`）

- **C1 后端并行旧栈拆除与契约重塑**：退役 `selection`/`industry_rotation`、多角色审批流、ETF/策略旧 Paper 路由、7/8 节点 `StrategySpecV2` 与平行手工成交栈（`trade_intents`/`execution_fills`），移除无消费依赖 `loguru`，刷新 `contracts/openapi/v1.json`（精准登记 46 项 `approved-breaks.yaml`）与 Web 生成契约。
- **C2a Playwright E2E 金字塔精炼**：将 `tests/system/` 由 25 规格 / 16 夹具收口至 **11 规格 / 6 夹具**（完整覆盖 16 权威路由、全栈 Phase 3 闭环交互、日夜双主题 WCAG 2.2 AA `@axe-core/playwright` 审计、WebKit 工程与 `--project` CLI 标志及 `deep-ci.yml` macOS WebKit 烟测），全量 `task test-system` 压至 `< 2` 分钟。
- **C2b 16 路由终审**：完成 16 路由 × Dark/Light × 4 视口 `impeccable` 审计与抛光（清零 `backdrop-blur`/无限脉冲、统一 `2px` 实体 `--border-focus` 焦点框、升级低对比度文本并修复 `/system` 嵌套滚动盒）及三轴审查修复。

### Batch 3D · `uv_build` 迁移、CI 6 分片重校、历史脚本清理与权威文档收官（分支 `codex/local-177-batch-3d-uv-build-shards-docs-closure`）

- **D1 12 包 `uv_build` 迁移与离线容器构建**：
  - 全部 12 个 Python workspace 包（11 个 `packages/*` + `apps/backend`）统一迁移至 `requires-python = ">=3.13,<3.14"` 与 Astral 原生 Rust 后端 `uv_build>=0.12.7,<0.13`，删除所有 `[tool.setuptools.*]` 区块；`uv lock --check --offline` 与 `uv sync --check --locked --offline --all-packages` 零差异通过。
  - 冷空缓存全离线构建全部 12 个 wheel 仅耗 `23ms`（`setuptools` 基线约 `2.52s`），验证全部 12 包保留 `py.typed`、`ditto_data` 保留 `schema.sql`/`schema_v2.sql`、`ditto_apps` 保留 10 份 `notification_templates/*.j2`，并模拟 `deploy/docker/Dockerfile` Stage 2 `uv sync --locked --no-dev --all-packages --no-editable --offline` 非可编辑安装通过。
  - 在 `tooling/release/tests/test_repository_policy.py` 新增 `test_workspace_packages_use_uv_build_and_preserve_package_data`，同时锁定 `Dockerfile` `ghcr.io/astral-sh/uv:<ver>` 满足根 `[tool.uv].required-version` 与 12 包 `uv_build` 版本范围。
  - *宿主机边界说明*：本地 macOS 未安装 Docker/Podman/Colima/Orb 运行时，故 `task artifact-gate` 容器实建由 PR 上的 `deep-ci.yml` `container-smoke` 作业执行；本地已通过 12 包全离线 wheel 构建、模拟非可编辑 venv 安装与 `task web-ci` 交叉验证。
- **D2 CI 6 分片实测重校与周度只读漂移刷新**：
  - 全量实测 Batch 3C 瘦身后后端测试套件（10,630 并行 + 222 串行 = 10,852 用例全绿），刷新并裁剪 `tooling/quality/shard_durations.json` 至 **842 条活条目、0 死条目**（总 CPU `350.8s`，`serial=144.5s`、`parallel=221.6s`）；模拟分片均衡 `count=6` 达成 `max_wall=34.9s / min_wall=34.9s`（比值 `1.00x`）。
  - 将 `.github/workflows/ci.yml` 与 `tooling/release/tests/test_repository_policy.py` 由 10 分片重校为 **6 分片**（`index: [0..5]`、`max-parallel: 6`、`--count 6`、`-ne 6`）。
  - 新增只读周度刷新工作流 `.github/workflows/shard-durations-refresh.yml`（`contents: read` / `actions: read` / `pull-requests: read`，零写权限、不触碰 `DEEP_LAYER_MERGE_FREEZE`）及核心脚本 `tooling/quality/shard_durations_refresh.py` 与回归测试 `tooling/quality/tests/test_shard_durations_refresh.py`。
- **D3 历史脚本清理、已落地断层清零与 6 份权威文档重写**：
  - 删除 `scripts/acceptance/`（7 文件）与 `scripts/evidence/` 中 12 份零引用历史脚本；将仍被活测试消费的 6 份夹具迁入 `packages/application/tests/fixtures/` 与 `apps/backend/tests/fixtures/` 并同步更新 16 份消费测试、移除 `pyproject.toml` / `ty.shadow.toml` / `test_toolchain_shadow.py` 过时排除项。
  - 清理 `contracts/openapi/approved-breaks.yaml` 中已于 Batch 3C 合入 `main` 的 46 条条目（归零为 `breaks: []`）。
  - 对齐 Phase 1–3 实盘架构重写 6 份权威文档：`CONTEXT.md`、`docs/architecture/capability-maturity.md`、`apps/web/DESIGN.md`、`apps/web/PRODUCT.md`、`docs/engineering/repository-map.md`、`.github/workflows/README.md`，保持全仓外链与锚点零断裂。
- **三轴独立评审修复闭环（Standards + Spec + Adversarial Correctness）**：
  - Standards：将 `packages/application/tests/_fixtures/` 重命名为 `fixtures/` 遵守跨包公共边界；在 `test_shards.py` 导出共享 `read_duration_manifest` 与 `toolchain.py` 导出 `uv_requirement_satisfied`；抽离 `_gh_api`（`shutil.which("gh")` 去除 `# noqa: S607`）与 `FileDurationDrift` / `_ShardRunCandidate` 强类型模型；剥离 `CONTEXT.md` 实现细节并恢复 `DESIGN.md` `#data-freshness` / `#typography` / `#interaction-states` 锚点。
  - Spec：恢复 `PRODUCT.md` `#本版任务与范围` / `#产品验收与放行` 锚点，修复 4 处历史文档对 `scripts/evidence/` 的相对路径断链（全仓断链归零），并回写 `local-177.md` Phase 3 全批次交付证据。
  - Adversarial Correctness：修复 `shard_durations_refresh.py` 全部 6 项 `ERROR` 与 2 项 `WARNING`（拒绝含 `index >= shard_count` 的旧 10 分片 run 并强制校验 `shard-{i}.json` `status=="passed"`/`count`/`index`/跨片一致 `commit`；重跑取最大 `artifact_id` 防覆盖；`main` 与已合 PR 候选按 `(created_at, run_id)` 新鲜度择新；过滤 fork `pull_request` 伪 `main` run 并确定性排序；显式 `--run-id` 强制 `completed`/`success`；数值参数有限正值守卫与全量 `allow_nan=False`；暂存区原子落盘与 `no_source_run` 清理陈旧输出、移除上传步骤 `if: always()`；流式分块解压上限守卫与同名嵌套 JUnit 去重）；新增 `Dockerfile` `uv` 版本与 `uv_build` 约束同步策略测试。
