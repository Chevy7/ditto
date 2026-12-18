# Phase 2（`local-176`）三批次细化实施落地计划（含研究/回测页面 UI/UX 严格设计规约）

- **日期**：2026-12-12
- **基线提交**：`main@d962559e7`（Phase 0 `local-179`、Phase 1A `local-174` `#30/#31` 与 Phase 1B `local-175` `#32/#33` 均已合入；所有路径、行号与已完成项均按当前仓内实盘核验）
- **对应票据**：[local-176](../evidence/734-local-handoff/local-tickets/local-176.md)（Phase 2） · 父票 [local-173](../evidence/734-local-handoff/local-tickets/local-173.md) · 衔接下期 [local-177](../evidence/734-local-handoff/local-tickets/local-177.md)（Phase 3） · 12-03 对比验收规格 [local-058](../evidence/734-local-handoff/local-tickets/local-058.md)
- **设计权威依据**：
  - [Workstation UI/UX v2 架构与交互蓝图](../design/2026-12-10-ditto-workstation-ui-v2-blueprint.md) · [12-03 个人量化工作站设计复评](../design/2026-12-03-personal-quant-workstation-review.md) · [设计 Token 与成稿差距](../design/2026-12-03-workstation-design-token-assessment.md)
  - [四层评审与瘦身重塑蓝图](../design/2026-12-10-ditto-quant-platform-simplification-blueprint.md) · [ADR 0009（冲击模型治理）](../adr/0009-impact-model-governance.md) · [ADR 0021（极简双层数据湖与平台瘦身）](../adr/0021-lean-two-tier-data-lake-and-quant-platform-simplification.md)
  - [工程底座、AI Coding Harness、CI/CD 与测试体系现代化蓝图](../design/2026-12-11-ditto-engineering-devops-blueprint.md)
- **文档定位**：本文件将 Phase 2（`local-176`）拆分为 **Batch 2A / 2B / 2C** 三个独立可审可合 PR 的细化施工蓝本，按“先增量新引擎与向后兼容契约 → 再前端 UI/UX v2 切换与旧研究页面退场 → 最后后端 6.3 万行实验治理大拆除与测试金字塔收口”严格排序，消除跨栈中间态断裂。遵循 [plans README](README.md)，不在此复制票据状态或进度表，认领、SHA 证据与交接记录写回 `local-176.md`。

---

## 0. 三批次编排总览、Phase 1B 已完成基线差值与前置授权点

### 0.1 为什么切分为 `2A -> 2B -> 2C` 三批次（零跨栈断裂拓扑）

若先在后端删除 20+ 条旧 `/api/v1/research/{experiments,reviews,node-descriptors}` 接口，而前端仍保留对应页面与生成物引用，将立刻导致 `task check-contract` 与 `task web-type` 断裂；同时将 ~6K 行核心量化新引擎与 ~100K 行历史实验代码删除混入同一 PR 会严重稀释审查信噪比。因此采用严格单向三批收敛：

```text
main@d962559e7 (Phase 1 全部合入：Data Lake v2 / Graphite G / 48px+36px 新壳 / DittoTable / QueryClock 已就位)
   │
   ▼
Batch 2A [后端新引擎 + 增量兼容 OpenAPI + 双速 Oracle 属性测试]
   │  1. 统一 Polars 内存因子引擎 + 新 DSL 算子 + 可交易池掩码/预处理 + A 股纯多头诊断/多因子合成器
   │  2. Track 1 向量化极速初筛(<3s) & 2D 参数高原热图(<5s) + Track 2 加速写实事件引擎(<20s, √冲击+ADV上限)
   │  3. 灵活 Walk-Forward + 自动试验计数 + DSR/CSCV PBO + 研究判断(区间+固定日)契约升级
   │  4. 零前端破坏：仅删 0 消费死代码，全部新契约增量发布；同步落地 Hypothesis Track 1↔2 Oracle 与回测不变量测试
   ▼
Batch 2B [前端切片 2 · Factor Lab v2 + 双速回测/2D 热图/12-03 多运行对比 + DittoTable 统一 + 旧研究路由大清理]
   │  1. ChartCockpit 3 项升级(右端直标/受控 pinnedTime/拖拽选区与缩放解耦) + transport 长任务进度/取消 + Today 续研保留 query
   │  2. Factor Lab v2 (/research/factors) 全量按 UI/UX v2 落地
   │  3. 双速回测与 12-03 多运行对比台 (/research/backtests + /$id) 全量落地（还出 75%+ 首屏主图）
   │  4. 全站散乱 <table> 收敛为 DittoTable；彻底删除 14+ 废弃研究路由与 9 处跨应用悬空链接（前端对旧实验 API 消费归零）
   ▼
Batch 2C [后端 6.3 万行实验治理大拆除 + 16 项回测 E2E 下沉 + 全量 Schemathesis 模糊契约门]
      1. 整批拆除 ditto_analysis/ditto_application/apps/backend 中 ~63K LOC 机构级实验治理与 20+ 废弃 API
      2. 清理 check_architecture_smells.py ~100+ 条对应白名单（满足零闲置强断言）与 119 份慢实验测试(含 905s 巨型单测)
      3. 将 tests/system/ 中 14–16 份纯后端回测会计口径 E2E 下沉为亚秒级 FastAPI ASGI 集成测试
      4. 将 task contract-conformance 的 Schemathesis 从 3 路由扩展至全量只读 GET + 422 校验路由
```

| 批次 | 推荐分支 / Worktree | 对应 `local-176` 交付项 | 需 `integrator-lease`? | 合并前依赖 |
|---|---|---|---|---|
| **Batch 2A** | `codex/local-176-batch-2a-factor-dual-speed-engine` | 交付项 1、2、3、4（保留 4 利器 + 研究判断升级）、6（Hypothesis Oracle） | **是**（新增 Tier 2 试验计数表 + 增量 OpenAPI 契约与生成物） | `main@d962559e7`（立即可开） |
| **Batch 2B** | `codex/local-176-batch-2b-factor-lab-backtest-compare-ui` | 交付项 5（Factor Lab v2 + 双速回测/12-03 对比 + `DittoTable` 统一 + 删旧研究路由） | **是**（`routeTree.gen.ts` 大幅精简） | Batch 2A 合入 |
| **Batch 2C** | `codex/local-176-batch-2c-governance-demolition-and-testing` | 交付项 4（63K LOC 大拆除）、6（回测 E2E 下沉 + 退 905s 慢测 + Schemathesis 全量扩展） | **是**（删除废弃 OpenAPI 路由 + `approved-breaks.yaml` + 生成物刷新） | Batch 2B 合入 |

### 0.2 实盘基线核验：Phase 1B 已完成项 vs 严格归属 Phase 3（`local-177`）边界

- **已在 `main@d962559e7`（Phase 1B-1 `#32`）完成、Phase 2 无需重复实现**：
  - `packages/features` 11/13 项数学修复已落地（含真实 `estimate_avg_turnover`、`net_return_after_cost`、$H > 1$ 重叠持有期规范化、超额峰度、`orthogonalize` SVD/QR、浮点 `cs_winsorize`）；
  - 表达式编译器上限已放宽（`compiler.py:47-50`：长度 `2000` / 深度 `24` / 节点 `300` / 回看 `504`）；
  - 滚动算子隐式 `shift(1)` 已移除（`_builders.py:41-112`），`ts_argmax`/`ts_argmin`/`ts_decay_linear` 已原生向量化（`_ts_operators.py:62-161`），`ColumnRefNode` 已保留 `dataset.column` 命名空间（`_visitor.py:136-137`）；
  - `test_validation_error_compatibility.py` 已接入 `task contract-conformance`（`Taskfile.yml:222`）；
  - `LakeHotCache` + `LakeQueryService` + 42 列 `equity_financial_ttm` + `smart_{share_float,holder_trade}` + `etf_daily`（含 `settlement_cycle`/`limit_pct`/`nav_premium_rate`）均已在线可读；
  - 前端 Graphite G 日夜双主题、`tokens-data-viz.css` 四套金融语义色、48px+36px 新壳、`⌘K`、`QueryClock`、`LinkedQuickChartSplit`/`LinkedQuickChartWorkflow`、`DittoTable` 与 4 套预设列视图均已在线。
- **严格留给 Phase 3（`local-177`）、Phase 2 不越界改动**：
  - `/markets/screener` v2（复用 5 积木前两块 + 每日变化清单 + 次日计划闭环）、`/research/strategies` + `/$id` 5 积木统一 Studio（含删除 `/strategies/$id/studio` 与多角色短语审批）、`packages/strategy/` 6 套策略收敛、`packages/portfolio/` & `packages/execution/` 单手工账本与复盘驾驶舱、以及 `recharts` 卸载均归 `local-177`；Phase 2 的 Factor Lab 多因子合成器仅定义前向兼容的路由状态/草稿交接出口（`送入策略打分 Block 2`），不提前拆改旧 `StrategySpec`。

### 0.3 维护者高风险授权点与裁决状态（2026-12-12，依根 `AGENTS.md`）

1. **回测冲击模型与除权分红口径修订（Batch 2A，涉及 ADR 0009 / 0021）—— 已授权**：
   - 在 `ImpactModel` 新增校准后的平方根冲击模型（$\text{base\_bps} + Y \cdot \sigma_{20d,\text{bps}} \cdot \sqrt{Q / \text{ADV}_{20d}}$，默认 `base_bps = 2`、$Y = 0.25$）与单日最大 ADV 参与率上限（默认 `5%`，可配置关闭）；
   - 将 A 股年化交易日数在 `backtest` / `features` / `analysis` 统一为单一常数 **`244`**（与现有 `ditto_features` 对齐，取代 `backtest` 与 `analysis` 遗留的 `252`）；
   - 从回测引擎移除 FIFO 持仓期分红税档账本与 PDF/争议阻断，改用复权总收益或简化除息现金入账（**Manual 实盘账本的分红/税费精准核算原样保留不动**）。
2. **Tier 2 SQLite 新增轻量表 & `ResearchJudgment` 契约扩展（Batch 2A）—— 已授权**：
   - 在 `data/state/ditto.sqlite` 新增轻量 `strategy_trial_counter` 表（自动累计每策略族试验次数与 Sharpe 样本供 DSR/PBO 风险灯使用）；
   - 升级 `research_judgments` 存储与 OpenAPI 契约，持久化 `baseline_run_id`、`variant_run_id`、`selected_start_date`、`selected_end_date`、`pinned_date`。
3. **完全清理现有 `agent` 前后端包与代码，后续按需重建（Batch 2B & 2C）—— 已授权定案**：
   - 经实盘核验，前端当前零有效业务页面依赖 Agent。按维护者裁决**彻底清理**现有 `agent` 全栈遗产（共约 **50K+ LOC**），不再保留降级 Stub：
     - **Batch 2B（前端）**：删除 `apps/web/src/features/agent/`（19 文件）、`routes/research/agent.tsx`、`workflows/portfolio-decision/decision-briefing.*`、`workflows/system-agent-ops/`、`mocks/{fixtures,handlers}/agent*`、以及 `dependency-cruiser.config.mjs` 的 `agent` 条目；
     - **Batch 2C（后端 + 工程护栏）**：删除整个 `packages/agent/`（88 源码 22,145 行 + 59 测试 14,877 行）、`apps/backend/src/ditto_apps/` 下 29 个 agent 路由/模型/CLI/注册表/OCI 沙箱/发布评测脚本（~11K 行）、`packages/application/src/ditto_application/` 下 agent 契约/命令/流程（~2.5K 行）；同步更新 `pyproject.toml`（workspace 13→12 包 + 清理无其他消费的 `openai`/`openai-agents`/`mcp` 依赖并刷新 `uv.lock`）、`pyright.tests.json`、`.importlinter`（移去 `ditto_agent` 及 6 条 agent 契约）、`tooling/agent_harness/validate.py`（`EXPECTED_CAPABILITIES` 移去 `"agent"`）、`tooling/quality/tests/test_type_gate_coverage.py:101-103`、`tooling/quality/shadow/{ty,tach}.shadow.toml`（若已合入）、`AGENTS.md` 与 `docs/architecture/agent-context-pack.md`。
4. **不可逆大拆除与 OpenAPI 预期破坏登记（Batch 2B & 2C）—— 已授权**：
   - Batch 2B 永久删除 14+ 废弃前端 `/research/*` 路由及对应 feature/workflow；
   - Batch 2C 永久删除 ~63K LOC 后端机构级实验治理源码、~50K LOC 旧 `agent` 栈、~178 份废弃实验/agent 测试（含 905.61s `test_planning_process_unit.py`）、废弃 OpenAPI 路由（实验/审查/节点描述 + `/api/v1/agent/*`，按 `contracts/openapi/README.md` 写入 `contracts/openapi/approved-breaks.yaml`）以及 14 份已下沉的 `tests/system/backtest-*.spec.ts` 浏览器用例。

---

## 1. 全站 Phase 2 页面不可妥协的 UI/UX 设计铁律（Batch 2B 逐项签收）

所有 Phase 2 新增与重构页面（`/research/factors`、`/research/backtests`、`/research/backtests/$id` 及全站迁移至 `DittoTable` 的视图）**必须 100% 遵循**以下来自 [Workstation UI/UX v2 蓝图](../design/2026-12-10-ditto-workstation-ui-v2-blueprint.md) 与 [12-03 设计复评](../design/2026-12-03-personal-quant-workstation-review.md) 的硬性条款：

1. **视觉与对比度红线（Graphite G 日夜双主题 + WCAG 2.2 AA）**：
   - 纯平面 + `1px` 细边框（`--border-subtle` / `--border-default`），零毛玻璃、零呼吸光晕、零数字滚动动画；状态切换动效 `150–200ms` 并尊重 `prefers-reduced-motion`；
   - 正文与操作文本（含基准缺口、对比口径脚注）严禁使用 `--color-foreground-muted` / `--text-quaternary`（暗 `4.38:1` / 亮 `3.47:1` 不达 AA），**一律使用 `--color-foreground-secondary`**（顺手修复 `backtest-overview.tsx:107,186,192,233` 与 `backtest-trades.tsx:259`）；
   - 键盘焦点恒为 **2px 实体 `--border-focus`**（≥ 3:1）；表格选中行恒为 **2% 混色底 + 左侧 2px 矿蓝竖条**；中文正文 `13–14px`、表格数字 `12–13px` `JetBrains Mono` `tabular-nums slashed-zero` 右对齐；严禁 `text-[10px]`/`text-[13px]`/`text-[24px]` 与负字距 `tracking-tight`；`*-page.tsx` 强制使用 `--density-panel-padding` 与 `--density-gutter`。
2. **四套金融语义色严格物理隔离（绝不串色）**：
   - **统计发散色（`Statistics`）**：月度 IC 热图、宏观 Regime IC 热图、**2D 参数高原热图**、因子相关性矩阵**一律**使用深蓝（`--stat-neg-5..1`）↔ 中性灰（`--stat-zero`，严格 `0.000`）↔ 暖橙琥珀（`--stat-pos-1..5`），缺失值留空加 `-45deg` 斜线纹理（`.heat-cell[data-heat="none"]`）；**严禁使用市场红绿，切换 A 股/国际涨跌色绝不翻转**；同步修正 `factor-series-charts.tsx:225` 过时的“红正绿负”无障碍标题；
   - **市场涨跌色（`Market`）**：仅用于单笔成交盈亏、标的涨跌与多头收益方向（配显式 `+/−` 符号双编码）；**强制修复 `backtest-trades.tsx:174` 误用 `--color-system-healthy` / `--color-system-down` 系统健康色的缺陷**；
   - **研究多运行对比色（`Runs`）**：最多 8 条运行绑定槽位色 `--chart-run-1..8`（隐藏某条不改其他运行槽位色）+ **强制实线/虚线/点线区分**（槽位 0 `solid` / 1 `dashed` / 2 `dotted` 循环，`ChartLegend` 与 `ChartCockpit` 强同步）+ **曲线右端直接标注名称与终值**；市场基准恒用中性细灰线 `--chart-series-neutral`（`lineWidth: 1`）；分位曲线用 `--chart-quantile-1..5` + 暖琥珀 `--chart-ls-spread`。
3. **首屏空间、单位显式化与交互保位宪法**：
   - 回测页首屏 **≥ 75%** 空间归主图与核心差值，将现行 5 层旧横幅 + 7 枚顶栏按钮压成 **单行口径摘要条**（原始 run ID 与费用/估值/退市敏感性/数据版本明细放进摘要旁可展开弹层并可复制）；
   - **缩放 ≠ 显式选区**：滚轮缩放只改可视窗；仅显式图上拖拽选区或起止日期输入才改变区间收益统计；主图共同起点归一 `100`，下窗差值单位为 **归一净值点**，右侧区间差值 `变体 − 基线` 单位为 **百分点（`pp`）**，固定日成交与费用只属当日（写明“含佣金、卖出印花税与过户费，滑点另计”）；
   - **悬停预览 ≠ 固定交易日**：悬停仅临时预览十字线；点击/触碰/日期表按 `Enter` 才固定日期（同步固定竖线与日期框，移至下方费用表不漂移；焦点在日期检查区时左右方向键逐交易日步进）；真零成交显 `0 笔`，取数失败显 `未取得` + 重试，绝不混淆；
   - **零越界与零白名单违规**：`src/features/**/*.tsx` **零 `style={{` 许可**（`FEATURE_INLINE_STYLE_ALLOWLIST` 为空）且 10 个业务 feature 间零横向导入（`dependency-cruiser.config.mjs`）→ 跨 feature 联动（Factor Lab / Backtest 成交接入 `LinkedQuickChartWorkflow`、多因子合成器送入策略草稿）放 `apps/web/src/workflows/`；2D 热图/相关性矩阵/月度收益矩阵/行业市值偏离条/进度条用 `.heat-cell[data-heat]` 或纯 SVG 属性组件放 `src/components/data/`；
   - **禁止过度工程**：不引 GoldenLayout、不建拖拽连线 DAG 画布、不引 Monaco 超预算重型编辑器（严守首屏 JS gzip ≤ `300 KiB`、单 chunk ≤ `500 KiB`、60Hz 帧间隔 p95 ≤ `33ms`、LCP ≤ `2.5s`、INP ≤ `200ms`）。

---

## 2. Batch 2A · 统一内存 Polars 因子引擎、双速回测引擎、增量契约与 Oracle 属性测试

- **对应票据**：`local-176` 交付项 1、2、3、4（4 件防过拟合利器 + 研究判断升级）、6（Hypothesis Oracle）
- **设计约束**：OpenAPI 100% 向后兼容增量发布，不删任何前端仍在调用的旧路由；所有跨表查询严格经 `QueryClock(as_of_date, phase)` 截断，遵循 `ditto-pit-safety`。

### 2.1 逐模块精确改动清单

#### A1. 统一内存 Polars 因子引擎、DSL 升级与可交易池/诊断体系
| 目标文件 | 精确改动内容 |
|---|---|
| **删除** 0 外部消费者死代码：<br>`packages/features/src/ditto_features/compile_cache.py`（199 行，改在 `ExpressionCompiler` 用 `cachebox.LRUCache`）<br>`ditto_features/storage/parquet/factors/`（4 文件 729 行 + 2 单测）<br>`ditto_features/factors/{core_daily_contracts,core_daily_availability,core_daily_catalog,core_daily_validation,core_daily,production_guard}.py`（1,913 行，同步清理 `research_catalog.py`/`providers_research_execution.py`/`ditto_strategy/alpha/specs.py` 引用）<br>`ditto_features/services/derived/concurrent_materializer.py`、`risk_estimation/factor_risk.py`、`expression/hypothesis.py` | 移除负收益 SQLite L2 编译缓存、无消费者死代码与只锁哈希不执行的 R3 声明合同；目录查询直接面向 `ALL_FACTOR_SPECS` + 实时 Lake v2 Schema 可用性；同步移除 `check_architecture_smells.py:407` 对 `compile_cache` 的陈旧白名单。 |
| `packages/features/src/ditto_features/expression/{lexer.py,parser.py,ast.py,registry.py,analyzer.py,codegen/_ts_operators.py,codegen/_cs_operators.py,codegen/_visitor.py}` | 1. **语法增强**：词法与解析器新增右结合幂运算符 `^`（编译至 `.pow()`）及局部中间变量绑定（如 `ret = ts_pct_change(eq.close, 20); ret / ts_std(eq.close, 20)`，经 `_CodegenContext.steps` 分步物化）；所有语法/语义错误携带精确行列 `Span` 供前端行内定位。<br>2. **补齐 6 个向量化算子**（纯 Polars，零 Python UDF）：<br>   - `ts_slope(x, w)`（固定线性权重 `rolling_mean(..., weights=...)` 滚动 OLS 斜率）+ `ts_r2(x, w)`（支撑 ETF 斜率×$R^2$ 动量）；<br>   - `ts_skew(x, w)`（原生 `rolling_skew`）；<br>   - `ts_zscore(x, w)`（零标准差安全保护）；<br>   - `cs_winsorize_mad(x, n=3.0)`（$m \pm n \cdot 1.4826 \cdot \text{MAD}$）；<br>   - `cs_fill_industry_median(x, industry)`（先按 `(trade_date, industry)` 中位数、再回退全市场当日中位数）；<br>   - `cs_neutralize(x, industry, log_mcap)`（复用 `orthogonalization.py` QR/SVD 核心实现每日申万一级行业哑变量 + `log(circ_mv)` 向量化 OLS 残差）。<br>3. **补齐 ETF 专属内置因子**（`factors/`）：`etf_slope_r2_momentum_{20d,60d}`、`etf_inv_vol_20d`、`etf_premium_discount`、`etf_share_flow_accel_5d`、`industry_flow_strength_5d`。 |
| **新增** `packages/application/src/ditto_application/factor_engine/`（`panel_builder.py`、`tradable_mask.py`、`pipeline.py`、`combiner.py`、`schema_dictionary.py`）<br>`packages/features/src/ditto_features/evaluation/` | 1. **跨表内存宽表面板**（严守 `.importlinter`，由 `application` 组装 `LakeHotCache` + `LakeQueryService` 面板后传入 `ditto_features` 执行）：按 `QueryClock(as_of_date, POST_CLOSE)` 零物化拼装 `eq.*`（日线+`daily_basic`+资金流+筹码+申万行业+两融）、`fin.*`（`financial_ttm` 向后 `join_asof` on `available_date <= trade_date`）、`etf.*`（`etf_daily` 全列）、`macro.*`（中债/FRED ALFRED/ERP/期货贴水，按交易日广播且严格先 PIT 截断再关联）；合并回测 `FactorBridge`、选股组装与技术分析核心执行路径（保持既有 `technical_analysis` 门面接口兼容）。<br>2. **原生可交易池掩码 + 预处理流水线**：可配置排除 ST/*ST、停牌、次新（`days_since_list < N`）、一字涨跌停、板块开关（主板/创业/科创/北交所）、最低 20 日日均成交额 `adv_20d`、近 30 日解禁/大股东减持/业绩预亏排雷；串联 `MAD 去极值 -> 行业中位数填充 -> 申万一级+log(circ_mv) OLS 中性化 -> 标准化`。<br>3. **A 股实战诊断（10 年全市场 `<2s`）**：新增纯多头 Top 组超额收益（vs 全收益指数/ETF/等权均值）、Q1–Q5 单调性、真实分组换手 + 扣费净超额曲线、信号秩自相关衰减（Lag 1/5/10/20）与多期 IC 衰减、真实市场/宏观 Regime 分段 IC、多因子 Spearman 相关性矩阵、今日截面 Top 20 / Bottom 20 实票及行业/市值偏离条。<br>4. **轻量多因子合成器**：支持 2–6 个因子 `equal_weight` / `icir_weighted` / `sequential_orthogonalize` 合成，精确计算各因子 **Drop-One 边际贡献**（$\Delta\text{IC}$ / $\Delta\text{IR}$ / $\Delta\text{LongOnlyExcess}$）并产出可直传策略 Block 2 的复合配置。 |

#### A2. Track 1 向量化极速初筛 + 2D 参数高原热图
| 目标文件 | 精确改动内容 |
|---|---|
| **新增** `packages/backtest/src/ditto_backtest/vectorized/`（`engine.py`、`parameter_sweep.py`、`models.py`） | 1. **Track 1 向量化引擎（10 年全市场 `<3s`、ETF `<0.5s`）**：从 `LakeHotCache` 一次性提取 `[T × N]` Polars/NumPy 矩阵（复权 `open`/`close`/`vwap`、`is_suspended`/`is_one_word_limit`/`is_limit_up`/`is_limit_down`、`adv_20d`、`vol_20d` 与预计算信号矩阵 `S[t, i]`），支持 `daily`/`weekly`/`monthly` 调仓与 `next_open`/`next_vwap`/`close` 价格模式；买单遇停牌/一字涨停不成交、卖单遇停牌/一字跌停顺延持有原权重；计入佣金、卖出印花税、过户费与校准后的平方根滑点估算。<br>2. **2D 参数邻域稳健性热图（5×5 网格 `<5s`）**：25 组参数复用同一份预加载内存矩阵并行/循环向量化求解，返回每格 Sharpe / 年化收益 / 最大回撤 / Calmar / 换手与紧凑净值预览曲线、高原平滑度得分，并把 25 次网格试验自动汇入 DSR / CSCV PBO 检验。 |

#### A3. Track 2 加速写实日频事件引擎与 Tearsheet 全面升级
| 目标文件 | 精确改动内容 |
|---|---|
| `packages/kernel/src/ditto_kernel/{strategy.py:16-20,trading.py:52-72}`<br>`packages/backtest/src/ditto_backtest/simulation/{slippage.py:54-104,fill.py:199-289}`<br>`packages/application/src/ditto_application/processes/execution/fee_override.py:96-100` | 1. 扩展 `ImpactModel` 新增 `SQUARE_ROOT = "square_root"`；扩展 `MarketSnapshot` 增加 `vwap`、`volatility_20d`、`adv_20d`、`is_one_word_limit`。<br>2. **修订 100× 滑点量级缺陷**：实现校准平方根冲击模型 $\text{slippage\_bps} = \text{base\_bps} + Y \cdot \sigma_{20d,\text{bps}} \cdot \sqrt{Q / \text{ADV}_{20d}}$（默认 $Y = 0.25$，基于实际执行价 `next_open`/`next_vwap`/`close` 计算，按最小变动价位取整并钳位至 `[down_limit, up_limit]`，不再硬编码 `market.close`）；同步校准 `fee_override.py:96-100`。<br>3. **成交模式与微观结构**：补齐 `next_open` 与 `next_vwap`（`amount/volume`，异常回退 `close` 并钳位 `[low, high]`）；区分一字涨跌停与盘中涨跌停，一字板拦截并顺延；增加单日最大 `ADV_20d` 参与率上限（默认 `5%` / `10%`，按主板 100 / 科创 200 股取整，记录未成交缺口）；完整保留现有 A 股历史费率阶梯、ETF 零印花税/过户费、手数取整与 T+1/T+0 交收规则。 |
| `packages/backtest/src/ditto_backtest/{engine.py,engine_steps.py:108,data_feed.py:936-945,brokerage.py:234-360,paid_rights.py,_dividend_checkpoint.py}`<br>`packages/application/src/ditto_application/processes/execution/{backtest_process.py:327,factor_bridge.py,_lake_backtest_provider.py}` | 1. **10 年全市场 `<20s`、ETF `<2s` 加速**：支持直接消费预计算信号矩阵（不再每调仓日重算因子）；以预索引数组切片替代每日 `day_df.to_dicts()` 与每日全市场 `orjson.dumps` SHA-256；交互模式默认 `checkpoint_interval_days = 0`（关闭每日 Checkpoint，仅长批作业显式开启）；暴露协作取消（`should_stop`）与分阶段真实进度回调（`loading_data` → `computing_signals` → `simulating_days` → `computing_tearsheet`）。<br>2. **简化回测内公司行动**：移除回测引擎中的 FIFO 持仓期分红税档账本（`_dividend_checkpoint.py`、`brokerage.py` 复杂税档分支）、`paid_rights.py` 与 `unverified_corporate_action` PDF 阻断，统一使用复权价总收益或简化除息现金入账（**不改动 Manual 实盘账本**）。 |
| `packages/backtest/src/ditto_backtest/{statistics_returns.py:29,statistics_alpha.py:83,statistics_trades.py:98-146,210-211,report_renderer.py:68,108}`<br>**新增** `packages/backtest/src/ditto_backtest/tearsheet_analytics.py` | 1. **修复 5 项统计缺陷**：统一 A 股年化交易日数 `TRADING_DAYS_PER_YEAR = 244`；`sharpe` 改为算术超额 Sharpe $\sqrt{244} \cdot \bar{r}_e / \sigma(r_e)$；交易胜率/盈亏比/连胜连亏改用 `t.net_pnl`；`cost_drag` 计入总滑点 `(total_fees + total_slippage) / initial_nav * 100` 并单独暴露 `total_slippage`；修复 `report_renderer.py` 将换手倍数误渲染为 `%`。<br>2. **新增 5 项 Tearsheet 分析结构**：Top-N 回撤解剖表（峰/谷/恢复日/回撤深/水下天数/最大拖累标的）、日历月度收益矩阵（含 YTD）、滚动 60d/120d Sharpe/Beta/超额序列、资金容量曲线（50万 / 500万 / 2,000万）、宏观/市场 Regime 分段绩效表；基准优先全收益指数或复权 ETF。 |

#### A4. 防过拟合 4 利器独立抽离 + 研究判断区间契约 + 增量 OpenAPI v1
| 目标文件 | 精确改动内容 |
|---|---|
| `packages/analysis/src/ditto_analysis/validation/`（新建精简模块，从旧 `experiments/{trial_adjustments,trial_statistics,pbo_plan}.py` 剥离官僚依赖）<br>`packages/data/src/ditto_data/state/schema_v2.sql` | 1. 抽离零仪式纯函数：`build_walk_forward_splits`（灵活窗口 Purge/Embargo，彻底取消 96/37 个月硬门禁，适配近 2–3 年新 ETF/科创/北交所）、`compute_deflated_sharpe`（`periods_per_year=244`）、`compute_cscv_pbo`。<br>2. 在 `ditto.sqlite` 新增 `strategy_trial_counter` 表，每次快测/回测/参数扫描自动递增策略族试验计数，零手填驱动 DSR / CSCV PBO 风险灯。 |
| `packages/analysis/src/ditto_analysis/research/judgments.py`<br>`packages/analysis/src/ditto_analysis/storage/sqlite/research/judgment_store.py`<br>`apps/backend/src/ditto_apps/api/routes/research_judgment_routes.py` | 扩展 `ResearchJudgment` 与 `POST/GET /api/v1/research/judgments`：新增 `baseline_run_id`、`variant_run_id`、`selected_start_date`、`selected_end_date`、`pinned_date` 并纳入 `canonical_payload` 身份哈希，确保**相同运行集合在不同对比区间可分别保存并原样重开**（满足 `local-058` 任务 04 与 `local-176` 验收）。 |
| **新增/升级路由**：<br>`apps/backend/src/ditto_apps/api/routes/{factor_lab_routes.py,backtest_dual_speed_routes.py,backtest_run_routes.py,backtest_query_routes.py}`<br>`contracts/openapi/v1.json` & `apps/web/src/api/generated/` | 1. **Factor Lab v2 增量契约**：`GET /api/v1/research/factors/schema-dictionary`、`POST /api/v1/research/factors/evaluate`（同步 `<2s`，支持 `QueryClock`）、`POST /api/v1/research/factors/correlation-matrix`、`POST /api/v1/research/factors/combine`（含 Drop-One）、`GET /api/v1/research/factors/presets`。<br>2. **双速回测增量契约**：`POST /api/v1/backtests/fast-screen`（Track 1 `<3s`）、`POST /api/v1/backtests/parameter-sweep`（5×5 `<5s`）、`POST /api/v1/backtests/walk-forward`、`POST /api/v1/backtests/capacity-curve`、`GET /api/v1/backtests/recipes`；升级 `CreateBacktestRunRequest`/`CostConfigRequest`/`RunResponse`/`BacktestReport` 与 `GET /api/v1/backtests/runs/{run_id}/trades?trade_date=YYYY-MM-DD`（固定日按标的精确返还成交与分项费用：佣金/印花税/过户费/滑点）。<br>3. 持 `integrator-lease` 刷新 OpenAPI snapshot 与 Web generated schema（零删除旧路由，零 breaking 变更）。 |

#### A5. Hypothesis 双速等价 Oracle 与回测微观结构属性测试
| 目标文件 | 精确改动内容 |
|---|---|
| **新增** `packages/backtest/tests/property/test_dual_speed_oracle_hypothesis.py`<br>**新增** `packages/backtest/tests/property/test_backtest_invariants_hypothesis.py`<br>**新增** `packages/features/tests/unit/test_dsl_v2_and_combiner.py` | 1. **Track 1 vs Track 2 零摩擦数值等价 Oracle**：随机生成正有限 OHLCV 面板、信号矩阵、调仓频率与 `close`/`next_open`/`next_vwap`，零摩擦同口径下断言逐日收益与净值误差 `<= 1e-8`；<br>2. **6 项回测不变量属性测试**：现金+持仓逐日守恒且拒绝负现金、A 股 T+1 vs ETF T+0 交收强制执行、费率/冲击系数/资金规模单调递增拖累、ADV 参与率硬上限截断、停牌与一字板拒单顺延、复权拆股/分红净值连续无跳变；<br>3. **跨表未来哨兵（`@pytest.mark.pit`）**：覆盖任意 `eq.*`/`fin.*`/`etf.*`/`macro.*` 跨表表达式与 Drop-One 多因子合成手算真值回归。 |

### 2.2 Batch 2A 验收门
- `task pit` + 新增 Hypothesis 属性与手算单测全绿；
- `task check-contract`、`task arch-check`、`task type-all`、`task verify-push --full` 全绿；
- 独立隔离真源（10 年全市场）实测达标：因子评估 `<2s`、Track 1 快测 `<3s`（ETF `<0.5s`）、5×5 参数热图 `<5s`、Track 2 写实终验 `<20s`（ETF `<2s`）。

---

## 3. Batch 2B · 前端切片 2：Factor Lab v2、双速回测与 12-03 多运行对比台、`DittoTable` 统一与旧研究路由清理

- **对应票据**：`local-176` 交付项 5（全部 UI 变更严格遵循第 1 节 UI/UX 铁律）
- **核心目标**：完整交付纯 Web 2 秒级 Factor Lab IDE 与双速回测/2D 热图/12-03 定案多运行对比台，统一全站散乱手写 `<table>` 为 `DittoTable`，并彻底拆除 14+ 废弃 `/research/*` 路由，为 Batch 2C 后端大拆除清零全部前端依赖。

### 3.1 逐模块精确改动清单

#### B1. 图表引擎、传输层与跨页续研底座升级（支撑 Factor Lab 与 12-03 对比）
| 目标文件 | 精确改动内容 |
|---|---|
| `apps/web/src/components/chart/cockpit/chart-cockpit.tsx`（及新增 `right-end-labels.ts` Primitive） | 在 Phase 1 已就位的 `lineStyle`、`priceZones`、`markers`、`onPinTimeChange` 与单行 Data Window 基础上，精准补齐 3 项 Phase 2 能力：<br>1. **曲线右端直接标注名称与终值**（自定义 `IPanePrimitive` 避碰防重叠，PNG 导出同步保留）；<br>2. **受控 `pinnedTime?: number | null` 属性**（支持外部日期检查区方向键逐日步进与 Today 一键续研 URL 精准恢复固定竖线）；<br>3. **缩放与显式区间选择解耦**：新增 `selectedRange?: { from: number; to: number } | null`（半透明选中窗带）与 `onRangeSelect` 回调，多运行对比模式下拖拽框选仅更新对比统计区间而不改写缩放视窗。 |
| `apps/web/src/workflows/quick-chart/linked-quick-chart-workflow.tsx` | 扩展 `LinkedQuickChartTarget` 支持可选 `markers?: CockpitMarker[]`、`priceZones?: CockpitPriceZone[]`、`initialFocusTime?: number | null`、`extraPanels?: ReactNode`，供回测逐笔成交（买卖箭头 + MAE/MFE 价区 + 量价/主力副图）与 Factor Lab 截面 Top/Bottom 20（排雷胶囊）复用，严格遵守 `features/*` 零横向导入边界。 |
| `apps/web/src/api/transport.ts:120`<br>`apps/web/src/features/home/components/today-continue-rail.tsx:24-34` | 1. **修复 `DEFAULT_API_TIMEOUT_MS = 10_000` 误杀 15–20s Track 2 回测**：为回测/参数扫描接入异步提交 + 真实阶段进度轮询/SSE 订阅 + `AbortController` 立即取消（同时允许显式长超时选项）；<br>2. **修复 `today-continue-rail.tsx:28` 截断 query 参数缺陷**：移除 `/research/reviews`，保留并恢复 `?tab=compare&runs=...&from=...&to=...&pinnedDate=...` 完整上下文，实现 Today `"一键续研 →"` 原位直达比较区间与固定日；同步落实 `local-058.md:381` 主工作标签 vs 独立对照标签语义（仅主工作标签回写 Today 续做记录，多标签互不干扰）。 |
| **新增** `apps/web/src/components/data/{stat-heatmap-grid.tsx,correlation-matrix-grid.tsx,monthly-return-matrix.tsx,deviation-bar.tsx,stage-progress-bar.tsx}` | 基于 `.heat-cell[data-heat="none|zero|neg-1..5|pos-1..5"]`（`globals.css:517-561` 统计发散色阶）与纯 SVG 属性实现可复用的语义量化小组件：全键盘单元格焦点导航、精确数值悬浮与固定提示、缺失斜线图例、零 `features/` 内联 `style={{`。 |

#### B2. Factor Lab v2（`/research/factors`）— 零物化 `<2s` 内存因子 IDE
| 目标文件 | 精确 UI/UX 规格与改动内容 |
|---|---|
| `apps/web/src/routes/research/factors/index.tsx`<br>`apps/web/src/features/research/`（新 `factor-lab/` 模块，替换旧 `factor-page.tsx` / `factor-page-overlays.tsx` / `factor-diagnostics-view.tsx` / `factor-list-page.tsx`）<br>**新增** `apps/web/src/workflows/factor-lab/factor-lab-workflow.tsx` | 1. **顶栏与 DSL 编辑器**：彻底删除 `Snapshot ID` / `Registry Hash` 手填区与 `AI 解读`/`加入实验` 按钮；内置 3 套冷启动经典配方一键体验（30 秒出真图）；轻量化语法高亮与跨表自动补全（`eq.*`/`fin.*`/`etf.*`/`macro.*` + 全算子，严守包体预算不引 Monaco）；**左侧可折叠字段字典与算子速查栏**（悬停看单位/波次/PIT 口径，点击直接插入光标处）；行内精确行列报错定位；`⌘Enter` 瞬时评估；右上角内嵌 **资产池选择抽屉**（替代已删 `/research/universes`）与因子库浏览/筛选/派生；严格透传全局 `QueryClock` 历史时点。<br>2. **可视化可交易池掩码与预处理芯片条**：一键开关 ST/停牌/次新/一字板/板块/最低成交额/财报与解禁减持排雷 + `MAD 去极值 -> 行业中位数填充 -> 申万一级+log(circ_mv) OLS 中性化 -> 标准化`。<br>3. **四象限诊断主工作区**：<br>   - ① **IC / 滚动 IR 双轴图 + 多期秩衰减图 + 月度 IC 热图**：点击多期秩衰减任意持有期 $H$ 即时联动刷新分位图；月度 IC 热图用 `StatHeatmapGrid`（蓝-灰-琥珀，0 落中性、缺失斜线，**修正 `factor-series-charts.tsx:225` 过时标题**，切红绿不翻色）；<br>   - ② **A 股纯多头 Top 组超额 + 扣费净超额曲线 + Q1–Q5 单调性条**（共享零线，标注有效样本量与单位）；<br>   - ③ **真实换手率 + 宏观 Regime IC 热图（独立统计发散色阶）+ 多因子相关性矩阵**；<br>   - ④ **3 项高频嵌入式 Tab（不增路由）**：**最近 20 次 Scratchpad 会话历史**（自动记录公式/IC/IR/纯多头超额/换手/耗时，一键对比与回退）、**今日截面 Top 20 / Bottom 20 实票透视**（`DittoTable` + 行业/市值偏离条 + 经 `factor-lab-workflow.tsx` 接入 `J/K` 与 `Space` 联动 K 线快查分屏）、**轻量多因子合成器**（选 2–6 因子，切等权/ICIR/顺序正交化，实时展示 Drop-One 边际贡献表 + 一键“送入策略打分 Block 2”交接按钮）。 |

#### B3. 双速回测、2D 参数高原热图与 12-03 多运行对比台（`/research/backtests` + `/$id`）
| 目标文件 | 精确 UI/UX 规格与改动内容 |
|---|---|
| `apps/web/src/routes/research/backtests.index.tsx`<br>`apps/web/src/routes/research/backtests.$id.tsx`<br>`apps/web/src/features/backtest/`（重构 `backtest-list-page.tsx`、`backtest-page.tsx`、`backtest-overview.tsx`、`backtest-trades.tsx`、`backtest-multi-run-compare.tsx`、`multi-run-mapping.ts`、`backtest-judgment-section.tsx`、`backtest-overlays.tsx`）<br>**新增** `apps/web/src/workflows/backtest-detail/backtest-detail-workflow.tsx` | 1. **压缩首屏头部（还出 ≥75% 空间给主图）**：拆除 `backtest-page.tsx:165-182` 堆叠的 5 层旧横幅 + `<ContextActions />` 假 Agent 按钮 + 固定 92px 栅格，替换为**单行口径摘要条**（策略/版本、期间、执行价、基准、费用/滑点、退市估值敏感性假设提示与隔离标的标注；原始 run ID 与完整明细在摘要旁弹层展开并支持一键复制）。<br>2. **双速启动与可取消进度条（`/research/backtests`）**：运行目录升级为 `DittoTable`（取代 `backtest-list-page.tsx:181-266` CSS Grid 假表，支持勾选最多 8 笔运行直入对比 Tab）；支持 `⚡ Track 1 极速初筛` vs `🎯 Track 2 写实终验`、执行价（`next_open`/`next_vwap`/`close`）、平方根冲击与 ADV 上限配置、**3 套冷启动经典配方**、以及 10–20s 真实分阶段进度条 + `AbortController` 立即取消按钮；窄屏 390px 下“新建回测”按钮自动换行/进可见菜单，彻底杜绝裁剪。<br>3. **单运行 Tearsheet（`/research/backtests/$id`）**：主图归一净值（实线）+ 中性细灰基准 + 右端直标与终值 + 同步超额收益/水下回撤（`%` 纵轴与 KPI 最大回撤一致）/滚动 Sharpe 副图 + Walk-Forward OOS 切分标记；新增 **Top-N 回撤解剖表**（`DittoTable`）、**日历月度收益矩阵**、**50万/500万/2,000万资金容量曲线**、**Walk-Forward / 自动试验计数 / DSR / CSCV PBO 风险灯**与宏观分段绩效表；修复 `backtest-overview.tsx` 4 处 AA 对比度违规与 `backtest-trades.tsx:174` 误用系统健康色，逐笔成交迁至 `DittoTable` 并经 `backtest-detail-workflow.tsx` 接入 `J/K` + `Space` 联动 K 线快查分屏（叠加买卖箭头、MAE/MFE 价区与量价副图，`Esc` 严格还焦原行）；移除 `backtest-overlays.tsx:64` 死 `/research/reviews` 链接，改为一键推送策略/Paper。<br>4. **2D 参数高原热图 Tab**：5×5 参数网格触发 + 进度/取消；使用 `StatHeatmapGrid`（**严格统计发散色阶，绝不用市场红绿**），键盘可游走单元格，**点击任意格右侧即时联动更新该格净值曲线与稳健性指标**。<br>5. **完整 12-03 定案多运行对比 Tab（从隐藏抽屉升级为主 Tab）**：<br>   - 升级 `multi-run-mapping.ts` 按槽位锁定 `lineStyle`（`solid`/`dashed`/`dotted`）并同步 `ChartLegend`，曲线右端直标名称与终值，叠加中性细灰市场基准，同步下窗 **归一净值点差（`变体 − 基线`）** 与可选回撤副图；<br>   - 显式框选/日期区间与滚轮缩放严格解耦；曲线终点右侧并列区间统计表，精确输出 **`变体 − 基线` 百分点差（如 `−0.5702%` vs `−0.7844%` → `−0.2142 pp`）**，缺端点显式说明不填零；<br>   - 悬停预览 ≠ 点击/`Enter` 固定日（日期检查区支持方向键逐日移动）；图下按证券并排展开**差异优先**的固定日逐笔成交与实际入账费用对比（如 `35.06 元` vs `40.06 元`，差 `+5.00 元`，注明含佣金/印花税/过户费、滑点另计；真零笔显 `0 笔`，失败显 `未取得` + 重试）；<br>   - 主动保存**研究判断**完整持久化有序运行集合 + 所选对比区间 + 固定日 + 理由（改区间再存可分别独立重开），支持 Today 一键续做与从单运行报告返回恢复全套上下文与焦点；导出 PNG/Markdown/CSV 保持同序槽位与 PIT 脚注。 |

#### B4. 全站 `DittoTable` 统一收口与 14+ 废弃研究路由大拆除
| 目标范围 | 精确改动内容（全量实盘路径核验） |
|---|---|
| **删除 14+ 废弃 `/research/*` 路由、前端 `agent` 与死代码** | 1. 删除路由文件：`routes/research/{factors.$id,universes,experiments,experiments/index,experiments/new,experiments.$id,reviews,reviews/index,reviews.$id,cases.index,cases.$id,cases.$id.test,agent,node-descriptors}.tsx`；将 `routes/research/index.tsx` 改为纯 `beforeLoad` 重定向至 `/research/factors`（保持顶栏 `研究` 点击与 `useActiveDomain()` 激活态零异常）；更新 `-research-nested-routes.test.tsx`；<br>2. 删除前端全部 `agent` 遗产：`apps/web/src/features/agent/`（19 文件）、`workflows/portfolio-decision/decision-briefing.*`、`workflows/system-agent-ops/`、`mocks/{fixtures,handlers}/agent*`，同步从 `dependency-cruiser.config.mjs:11-22` 移除 `agent` 条目；<br>3. 删除死 feature/workflow：`features/research/` 下全部 `experiment-*` / `candidate-*` / `holdout-evaluation-panel` / `review-*` / `research-case-*` / `regime-*` / `research-{page,activity-rail,analysis-band,factor-monitor,overlays,sub-nav}` / `universe-list-page`（保留并适配 `api/universes.ts` 与 `hooks/use-universes.ts` 供抽屉使用），以及 `workflows/review-detail/`、`workflows/strategy-handoff/`、`features/selection/research-case.ts`；<br>4. **同步清理全站跨应用悬空引用**：`navigation/types.ts:47-59`（研究二级 Tab 收口为 `因子实验室 /research/factors` · `策略库 /research/strategies` · `回测对比 /research/backtests`）、`command-palette-workflow.tsx:23,27-29`、`today-continue-rail.tsx:24,34`、`backtest-overlays.tsx:64`、`backtest-page.tsx:11,165,330`、`strategy-studio-overlays.tsx:159`（删 `/research/experiments/new` 死链）、`instrument-page-overlays.tsx:52`（删 `/research/agent` 死链）、`shell/layouts/studio.layout.tsx`、`workflows/app-shell/app-shell.tsx`、`scripts/audit-route-coverage.mjs:15-60`（退役路由移入 `RETIRED_ROUTES`），持 `integrator-lease` 重跑 `bun run routes:generate`。 |
| **全站 42 张散乱手写 `<table>` 收敛为 `DittoTable`** | 1. 随上述删除自动消除 **10 张** 旧研究表；<br>2. 本批全量迁入 `DittoTable`（或语义 SVG/Grid 热图）：`backtest` 7 张（`dividends` 精简/迁移、`fee-statement`、`multi-run-compare` ×2、`request-panel`、`yearly-table`、`trades` 假 Grid 表）、`research` 2 张（`factor-series-charts`）、`home` 2 张（`home-page:404`、`today-account-section:181`）、`instruments` 4 张（`capital` ×2、`fundamentals`、`technical`）、`markets` 1 张（`h10-rates-panel`）、`system` 3 张（`system-page:448,536,598`）；<br>3. 剩余 Phase 3 活页（`selection-workspace-page`、`strategy` 3 张、`portfolio` 活跃账本表）统一切换至轻量 `DittoTable`（待 Phase 3 删除的 `orders-list`/`portfolio-workspace`/`risk-decision-center`/`agent-author-preview` 视测试影响最小迁移或标记退役清单），同时清点并退役旧 `components/data/data-table/data-table.tsx`。 |

### 3.2 Batch 2B 验收门
- 静态与构建门：`task web-static`（含 Biome、TypeScript strict、`dependency-cruiser`、`frontend_gates`、`design-system-compliance`、`audit:routes`、`audit:tokens:contrast`、`build:tokens:check`、`chart-fallback-sync`）、`task web-quality`、`task web-build`（严格核验首屏 JS gzip ≤ `300 KiB`、单 chunk ≤ `500 KiB`）、`task verify-push --full`；
- Playwright（`task test-system`）+ Impeccable `audit` 视觉复核：
  - Factor Lab v2：字段字典点击插入、语法错误行内定位、`⌘Enter` `<2s` 出图、点击秩衰减联动分位图、统计热图切换红绿不翻色、20 次 Scratchpad 回退、截面 Top/Bottom 20 `J/K` + `Space` 分屏、多因子合成 + Drop-One 推送；
  - 双速回测与 12-03 完整 PC 旅程：3 套冷启动经典配方、Track 2 真实进度条 + `AbortController` 取消、2D 参数热图点击联动曲线、50万/500万/2,000万容量曲线，以及 **“Today 一键续做 → 对比区间 `−0.2142 pp` → 固定日 11-09 费用差 `+5.00 元` → 图下展开逐笔并保持焦点 → 保存研究判断（不同区间分别独立重开）隔日重开”** 全链路实测；
  - 视口与性能：`1536×900` / `1366×768` / `1200×800` / `390px` 零裁剪零挤压、LCP ≤ `2.5s`、INP ≤ `200ms`、60Hz 帧间隔 p95 ≤ `33ms`。

---

## 4. Batch 2C · 实验治理 6.3 万行大拆除、回测 E2E 下沉与全量 Schemathesis 契约门

- **对应票据**：`local-176` 交付项 4（后端大拆除）、6（回测 E2E 下沉 + 退 905s 慢测 + Schemathesis 全量扩展）
- **前置前提**：Batch 2B 已合入，前端对旧实验/审查/Holdout/案例/节点描述 API 的消费已归零。

### 4.1 逐模块精确改动清单

#### C1. 后端 6.3 万行机构级实验治理大拆除与架构白名单零闲置收口
| 目标范围 | 精确删除与收口路径清单（实盘核验） |
|---|---|
| **`packages/analysis/`（~23K LOC 拆除 → ~2–3K LOC）** | 整批删除 `storage/sqlite/experiments/`（全部 24 `.py` + `schema_v1.sql` 1,416 行 + `migration_v1_to_v2.sql` 474 行，含分布式 Worker 租约、DDL SHA-256 指纹锁、6 文件 Holdout 锁、payload 哈希表）；删除 `experiments/` 下 25+ 官僚治理文件（`preflight_authority.py`、`holdout.py`、`hard_gate_collector.py` 96 个月硬门、`campaign*.py`、`research_memory.py`、`search_ledger*.py`、`promotion_*.py`、`enqueue_fence.py`、`generated_code.py` 等）；删除 `research/experience.py` 与废弃 `cases.py`/`case_store.py`（核实无 Screener 遗留消费）；核查 `research/artifact_*` 仅保留仍在使用的文件并同步更新 `Taskfile.yml:257`。**保留** `validation/`（Walk-Forward/DSR/PBO）与 `research/{judgments,plans,reviews}.py` 及其 store。 |
| **`packages/application/`、`packages/agent/` & `apps/backend/`（~85K+ LOC 拆除）** | 1. **实验治理拆除**：删除 `application/processes/experiments/`（116 文件 42,223 行）、`research_validation_{calendar,contracts,eligibility,protocol,windows}.py` + `research_certification_contracts.py`（2,862 行）、`commands/{experiments,campaign_manifest,research_memory,research_dataset_export}.py`、`queries/{experiments,_experiment_review_read_models,research_certification,research_memory}.py`、`builders/` 下 13 份 R3 实验构建器与 provider；删除 `apps/backend/src/ditto_apps/registry/live/r3_*`（10 文件 4,461 行）、`registry/contexts/r3_recovery.py`、`registry/model/model_fold_input_materializer.py`、`cli/commands/experiments.py`。<br>2. **完整清理 `agent` 后端栈（按 §0.3.3 定案）**：删除整个 `packages/agent/`（88 源码 22,145 行 + 59 测试 14,877 行）、`apps/backend/src/ditto_apps/` 29 个 agent 文件（`api/routes/agent_{routes,presenters}.py`、`models/agent.py`、`cli/commands/agent*.py`、`registry/agent/*`、`scripts/{_r5_agent*,q5_live_agent*,r5_agent*}.py`）、`packages/application/src/ditto_application/` 下 agent 契约/命令/流程（`agent_*`、`commands/agent_authoring.py`、`processes/risk/agent_decision_briefing.py`、`queries/{authoring_preview,decision_briefing,research_memory}_contracts.py` 等无剩余消费者模块）；同步从 `pyproject.toml`（members/extraPaths/pythonpath/coverage，13→12 包）、`apps/backend/pyproject.toml`（移除 `ditto-agent` 与零外部消费者的 `openai`/`openai-agents`/`mcp` 并持 `integrator-lease` 刷新 `uv.lock`）、`pyright.tests.json`、`.importlinter`（删除 `ditto_agent` 与 6 条 agent 契约）、`tooling/agent_harness/validate.py`（`EXPECTED_CAPABILITIES` 移去 `"agent"`）、`tooling/quality/tests/test_type_gate_coverage.py:101-103`、`tooling/quality/shadow/{ty,tach}.shadow.toml`（若已合入）、`AGENTS.md` 与 `docs/architecture/agent-context-pack.md` 同步清理。 |
| **废弃 OpenAPI 路由清理 & 架构白名单零闲置** | 1. 删除 `research_experiment_routes.py`（14 ops）、`research_selection_routes.py`（2 ops）、`research_candidate_routes.py`（3 ops）、`research_review_routes.py`（1 op，**保留 `/api/v1/portfolio/reviews`**）、`research_catalog_routes.py` 中 `node-descriptors` 与旧 `factors/{id}/diagnostics`（2 ops）、`agent_routes.py`（20 ops）以及已无消费的 `research-cases`（4 ops）；更新 `openapi_contract.py` `_V1_ROUTERS`，按 `contracts/openapi/README.md` 在 `contracts/openapi/approved-breaks.yaml` 登记预期移除项，持 `integrator-lease` 刷新 OpenAPI 与 Web 生成物。<br>2. 同步从 `scripts/architecture/check_architecture_smells.py`（L108–1604、L2266–2290）删除对应已删实验与 agent 模块的全部过时白名单，确保白名单零闲置强断言全绿。<br>3. 退役 ~178 份废弃实验与 agent 测试（含 `905.61s` 巨型 `test_planning_process_unit.py`），并同步修剪 `tooling/quality/shard_durations.json` 中已删除条目。 |

#### C2. 14–16 份回测 E2E 下沉为亚秒级 ASGI 集成测试 + 全量 Schemathesis 模糊契约门
| 目标文件 | 精确改动内容 |
|---|---|
| `tests/system/backtest-*.spec.ts` → **新增** `apps/backend/tests/integration/backtest/` | 1. 将 14 份纯后端回测会计口径浏览器用例（`chinext`、`star`、`decade`、`delisting`、`etf-delisting`、`etf-history`、`distributions`、`dividends`、`share-conversions`、`financial-factors`、`historical-fees`、`historical-request`、`status`、`nav`）及其 14 份 `tests/system/fixtures/*_backtest_app.py` 全部下沉为无 Chromium 的 FastAPI ASGI 集成测试（`httpx.AsyncClient` / `ASGITransport`，其中 `distributions`/`dividends`/`share-conversions` 同步按 ADR 0021 复权/简化除息语义更新），运行耗时从分钟级压至亚秒级；<br>2. 删除 `tests/system/research-governance.spec.ts` + `fixtures/governed_research_app.py`；保留并精炼 `tests/system/` 中高杠杆全栈 UI 旅程（Factor Lab v2 + 双速回测/2D 热图/12-03 多运行对比）。 |
| `apps/backend/tests/contract/test_openapi_conformance.py`（现 54 行，仅 3–4 路由） | 1. 构造轻量只读隔离夹具 ASGI 应用（注入极小 `tmp_path` Tier 1 Parquet + Tier 2 SQLite 种子数据与假只读 provider，零触碰外网与生产目录）；<br>2. 移除 L37–40 的 `path_regex=r"^/(?:healthz|readyz|api/v1/status)?$"` 狭窄白名单，将 Schemathesis 模糊契约测试扩展至**全部只读 `GET` 路由**（验证状态码与响应 Schema 严格匹配 OpenAPI，零未捕获 `500`）+ **全部 `POST`/`PUT`/`PATCH` 非法入参 `422` 校验路由**（利用 `test_validation_error_compatibility.py` 统一校验错误信封，且仅对显式白名单内的副作用写操作做负例/契约隔离，避免写入污染夹具）。 |

### 4.2 Batch 2C 验收门
- `task arch-check`（`.importlinter` + `check_architecture_smells.py` 白名单零闲置全绿）、`task check-contract`（含全量 Schemathesis GET + 422 模糊测试与 `test_validation_error_compatibility.py`）、`task harness-check`、`task type-all`、`task verify-push --full` 全绿；
- `task test-system` 剩余高杠杆旅程全绿，确认 14 份下沉回测 ASGI 集成测试全部秒级通过且无死导入/孤儿夹具。

---

## 5. 跨批次核心风险与前置防踩坑清单

| 风险点 | 触发机制（实盘核验） | 前置缓解方案 |
|---|---|---|
| **10 秒默认 HTTP 超时误杀 Track 2 回测** | `apps/web/src/api/transport.ts:120` 写死 `DEFAULT_API_TIMEOUT_MS = 10_000`，10 年写实回测耗时 10–20s | Batch 2B 统一走异步提交 + 真实分阶段进度轮询/SSE + `AbortController` 取消，并支持显式长超时参数 |
| **Today `"一键续研 →"` 丢失对比区间与固定日** | `today-continue-rail.tsx:28` 当前用 `href.split("?")[0]` 剥离了全部 query 参数 | Batch 2B 放行白名单路由上的结构化查询参数，并在 Playwright 中走通“保存判断 → Today 续研 → 精确还原区间与固定日” |
| **跨栈契约中途断裂** | 若在删除前端 `/research/experiments/*` 前先删后端路由，`task check-contract` 与 `web-type` 立红 | 严格按 `Batch 2A（增量新契约）-> Batch 2B（新 UI + 删旧 UI）-> Batch 2C（删旧后端与 API）` 顺序合并 |
| **完全删除 `packages/agent` 触发多处全局硬编码守卫** | `validate.py`（`EXPECTED_CAPABILITIES`）、`test_type_gate_coverage.py:101-103`、`.importlinter`、`pyright.tests.json`、`pyproject.toml`、`dependency-cruiser.config.mjs` 均显式枚举了 `agent` | Batch 2B/2C 按 §0.3.3 完整清单同步更新所有守卫与依赖锁文件，并通过 `task harness-check`、`task arch-check`、`task type-all` 逐项锁绿 |
| **统计热图与成交盈亏串色或违背 WCAG AA** | 现网 `backtest-trades.tsx:174` 误用 `--color-system-healthy`、`backtest-overview.tsx` 4 处用 `--color-foreground-muted`、`factor-series-charts.tsx:225` 残留“红正绿负”文案 | Batch 2B 将四套金融语义色与 AA 对比度列入逐项清零表，由 `audit:tokens:contrast` + `design-system-compliance` + Playwright 切换 CN/Intl 断言锁死 |
| **`features/` 内联 `style={{` 或跨 feature 导入触碰机器门** | `FEATURE_INLINE_STYLE_ALLOWLIST` 为空、`approvedPeerFeatureDependencies` 全为 `[]` | 所有跨 feature 联动放 `src/workflows/`；所有动态热图/矩阵/偏离条/进度条放 `src/components/data/` 并使用 `.heat-cell[data-heat]` 或纯 SVG 属性 |
| **Schemathesis 全量扩展误触副作用写接口或因空库 500 抖动** | 直接对所有 POST/DELETE 模糊测试会触发真实写入或因缺少种子数据触发 500 | Batch 2C 为 Schemathesis 挂载独立隔离只读种子夹具 ASGI app，全量覆盖只读 `GET` + 非法入参 `422`，写路径严格负例隔离 |
