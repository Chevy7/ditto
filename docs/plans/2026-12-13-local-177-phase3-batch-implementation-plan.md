# Phase 3（`local-177`）四批次细化实施落地计划（含全站 15 路由 UI/UX 严格设计规约）

- **日期**：2026-12-13
- **基线提交**：`main@f703c0306`（Phase 0 `local-179`、Phase 1A/1B `local-174`/`local-175` `#30–#33`、Phase 2 `local-176` `#34–#36` 及 `packages/agent` 全栈清理均已合入；当前为 **12 个** Python workspace 包、171 个 `/api/v1` 端点、全站功能页零残留手写 `<table>`、`recharts` 仅剩 1 处消费点）
- **对应票据**：[local-177](../evidence/734-local-handoff/local-tickets/local-177.md)（Phase 3） · 父票 [local-173](../evidence/734-local-handoff/local-tickets/local-173.md) · 12-03 周复盘与次日计划验收规格 [local-058](../evidence/734-local-handoff/local-tickets/local-058.md) / [local-134](../evidence/734-local-handoff/local-tickets/local-134.md)
- **设计权威依据**：
  - [Workstation UI/UX v2 架构与交互蓝图](../design/2026-12-10-ditto-workstation-ui-v2-blueprint.md) · [Graphite G 视觉审查](../design/2026-12-03-graphite-token-change-review.md) · [设计 Token 与成稿差距（周复盘 B）](../design/2026-12-03-workstation-design-token-assessment.md)
  - [四层评审与瘦身重塑蓝图](../design/2026-12-10-ditto-quant-platform-simplification-blueprint.md) · [ADR 0021](../adr/0021-lean-two-tier-data-lake-and-quant-platform-simplification.md)
  - [工程底座、AI Coding Harness、CI/CD 与测试体系现代化蓝图](../design/2026-12-11-ditto-engineering-devops-blueprint.md)
- **文档定位**：本文件将 Phase 3（`local-177`）拆分为 **Batch 3A / 3B / 3C / 3D** 四个独立可审可合 PR 的细化施工蓝本，按“后端增量新能力 → 前端 Slice 3 全量落地与 15 路由收口 → 后端旧栈大拆除与 E2E/15 路由视觉终审 → `uv_build`/CI 分片/历史脚本与文档收官”严格排序，消除跨栈中间态断裂并确保 CI 分片基于真实瘦身后体量校准。遵循 [plans README](README.md)，不在此复制票据进度，认领与 SHA 证据写回 `local-177.md`。

---

## 0. 四批次编排总览、基线实盘核验与前置授权点

### 0.1 四批次零断裂拓扑（`3A -> 3B -> 3C -> 3D`）

```text
main@f703c0306 (Phase 0/1/2 全部合入：Data Lake v2 / Factor Lab v2 / 双速回测 / 12-03 对比 / DittoTable 已就位)
   │
   ▼
Batch 3A [后端核心闭环与增量兼容 API + 账本 Hypothesis 属性测试]
   │  1. 统一 5 积木 StrategySpec + Buffer 缓冲换仓 + 3 态生命周期 + 选股器 Block 1+2 复用与无损转草稿
   │  2. Wave 2 Active 自动出信号 + Paper 机械自动跟跑 + Manual 单账本扩展(1R/PA标签/安全本地附件) + 修负现金缺口
   │  3. 事前 1R 计算器 + 信号否决(signal_vetoes) + 复盘驾驶舱数学引擎(Brinson/4腿瀑布/MAE·MFE/R期望/月历/活跃因子IC衰减)
   │  4. 100% 增量 OpenAPI + Hypothesis 账本守恒/拒负现金/冲正幂等属性测试（零破坏旧前端）
   ▼
Batch 3B [前端切片 3 · 6 大工作面严格按 UI/UX v2 落地 + 22→15 路由收口 + 卸载 recharts + 删旧 UI]
   │  1. ChartCockpit 扩展 signal/swing 标记 + 通用 [ / ] Bar Replay Hook + 5 个语义轻量 SVG/Grid 组件
   │  2. /markets/screener v2 · /research/strategies(& /$id) 5 积木 Studio · /portfolio/signals (1R+否决)
   │  3. /portfolio/accounts 单页三账户(代码联想/1R/标签/轻快照/冲正对比/替换唯一 recharts 消费点并卸载 recharts)
   │  4. /portfolio/review 深度复盘驾驶舱(周复盘 B 240k+10k-2k=248k + 4 腿瀑布 + Brinson + 月历 + K 线回放)
   │  5. /portfolio/risk 实盘风控与活跃因子 IC 衰减灯 + /instruments/$id PA/ICT/聪明钱图层
   │  6. 删除 6 条旧路由 + 假 Mock 工作区 + OrdersPage/FillLedger + 1,434 行 runtime-validation.ts + 旧双轨编辑器/审批弹窗
   ▼
Batch 3C [后端旧并行栈大拆除 + Playwright E2E 金字塔收口(8–12 旅程/100% axe/WebKit) + 全站 15 路由 Impeccable 终审]
   │  1. 删除 6 套旧策略抽象、平行手工旧栈(trade_intents/execution_fills)、36+ 废弃 OpenAPI 路由(登记 approved-breaks.yaml)
   │  2. tests/system/ 从 25 份精炼为 8–12 条高杠杆全栈旅程(<2 min, 100% @axe-core/playwright) + macOS WebKit 烟测
   │  3. 全部 15 核心路由执行完整 impeccable audit + polish 日夜跨页一致性终审
   ▼
Batch 3D [工程收官 · 12 包迁移 uv_build + CI 后端分片重校(10→5/6) + 历史脚本清理 + 权威文档同步]
      1. 12 个 Python workspace 包由 setuptools/wheel 迁至 Astral uv_build + 统一 requires-python=">=3.13,<3.14"
      2. 按 3C 后实测耗时重校 ci.yml 为 5–6 均衡分片 + 周度自动刷新 shard_durations.json
      3. 删除 scripts/acceptance/(7 文件) 与 scripts/evidence/ 11 个死脚本(7 个活跃测试夹具干净迁入测试辅助)
      4. 重写严重过时的 capability-maturity.md、CONTEXT.md、apps/web/DESIGN.md、apps/web/PRODUCT.md、repository-map.md
```

| 批次 | 推荐分支 / Worktree | 对应 `local-177` 交付项 | 需 `integrator-lease`? | 合并前依赖 |
|---|---|---|---|---|
| **Batch 3A** | `codex/local-177-batch-3a-strategy-ledger-review-backend` | 交付项 1、2、3、5（Hypothesis 账本属性测试） | **是**（SQLite 轻量新表 + 增量 OpenAPI 契约与生成物） | `main@f703c0306`（立即可开） |
| **Batch 3B** | `codex/local-177-batch-3b-workstation-ui-v2-closure` | 交付项 4（全套前端切片 3）、5（卸载 `recharts`） | **是**（卸载 `recharts` 刷新 `bun.lock` + `routeTree.gen.ts`） | Batch 3A 合入 |
| **Batch 3C** | `codex/local-177-batch-3c-legacy-demolition-e2e-audit` | 交付项 1/2（后端大拆除）、4（15 路由终审）、5（精炼 E2E & WebKit） | **是**（删 36+ 废弃 OpenAPI 路由 + `approved-breaks.yaml`） | Batch 3B 合入 |
| **Batch 3D** | `codex/local-177-batch-3d-uv-build-shards-docs-closure` | 交付项 4（文档更新）、5（`uv_build`、4–6 分片、周度刷新、旧脚本清理） | **是**（12 包 `pyproject.toml` 切 `uv_build` + 刷新 `uv.lock`） | Batch 3C 合入 |

### 0.2 实盘基线关键核验事实（`main@f703c0306`）

- **`packages/agent` 已在 Phase 2 彻底清理**：当前为 **12 个** Python workspace 包（11 `packages/*` + `apps/backend`），`uv_build` 迁移清单按 12 包精确对齐。
- **`recharts` 仅剩 1 处生产消费点**：`apps/web/src/features/portfolio/components/account-history-panel.tsx:3,345`（`<LineChart>`）；`area-chart.tsx` 为 0 消费。替换该处即无损卸载 334 KiB `recharts`。
- **功能页已零残留手写 `<table>`**：全仓仅剩 3 个共享语义原语（`DittoTable`、`MonthlyReturnMatrix`、`StatHeatmapGrid`）内部使用 `<table>`。
- **单账本真实缺陷发现**：`packages/portfolio/src/ditto_portfolio/account_projection.py:314-317` 目前**未阻断负现金**（仅检查了持仓超卖 `event.quantity > state.available_quantity`），Batch 3A 必须先修复该缺口再立 Hypothesis 属性测试。
- **Wave 2 盘后钩子已就绪**：`packages/application/src/ditto_application/processes/ingestion/wave_scheduler.py:93,223-235` 已预留 `_on_eod_signal_ready` 回调，Batch 3A 直接接入 `Active` 策略出信号与 Paper 自动跟跑。

### 0.3 维护者高风险授权点与裁决状态（2026-12-13，依根 `AGENTS.md`）

1. **科创板（`688*`）事前 `1R` 仓位计算器取整口径（Batch 3A）—— 已定案：选项 A**：
   - `local-177.md:35,48` 要求“按主板 100 股 / 科创 200 股取整”，而 [ordinary_equity.py](../../packages/execution/src/ditto_execution/reality/ordinary_equity.py#L332) 执行器按交易所现行规则为“最低 200 股、超出按 1 股递增”。
   - **已确认裁决（选项 A）**：事前 `1R` 仓位计算器统一按 `主板/创业板/ETF = floor(raw / 100) * 100`、`科创板 = floor(raw / 200) * 200`（不足 200 股归 `0`，仓位整洁可读、与票据验收口径一致）；下单执行器仍保持兼容交易所 1 股递增规则，不破坏实盘撮合。
2. **构建后端与依赖锁文件改动（Batch 3B & 3D）—— 已授权**：
   - Batch 3B 卸载 `apps/web` `recharts` 并刷新 `bun.lock`；
   - Batch 3D 将全部 **12 个** Python workspace 包的构建后端由 `setuptools/wheel` 迁移至 Astral 原生 **`uv_build>=0.12.7,<0.13`**，统一 `requires-python = ">=3.13,<3.14"`，刷新 `uv.lock` 并核验 `deploy/docker/Dockerfile` 及轮包内 `.sql`/`.j2` 数据文件完整保留。
3. **CI 工作流与测试金字塔改动（Batch 3C & 3D）—— 已授权**：
   - `.github/workflows/deep-ci.yml` 的 `platform-smoke`（`macos-15`）新增 Playwright WebKit 烟测；
   - `.github/workflows/ci.yml`（及 `test_repository_policy.py:648`）按 Batch 3C 瘦身后实测体量将后端分片由 `10` 调优为 **`5` 或 `6`** 个均衡分片（PR 快速门 p50 目标 `≤3–4 分钟`）；
   - 新增周度自动刷新 `tooling/quality/shard_durations.json` 的独立工作流（严格遵守 `permissions: contents: read`、40 位 SHA、无顶层 `paths`）。
4. **不可逆大拆除与 OpenAPI 预期移除（Batch 3B / 3C / 3D）—— 已授权**：
   - Batch 3B 永久删除 6 条旧路由（`/portfolio/{model,paper,manual,reviews,transactions}`、`/research/strategies/$id/studio`）、~10K LOC 假 Mock 工作区 / `OrdersPage` / `FillLedger` / `runtime-validation.ts` / 旧双轨编辑器与多角色审批弹窗；
   - Batch 3C 永久删除后端 6 套旧策略抽象、平行手工旧栈（`trade_intents`/`execution_fills`）、36+ 废弃 OpenAPI 路由（登记 `contracts/openapi/approved-breaks.yaml`）并精炼 `tests/system/`（25 → 8–12 旅程）；
   - Batch 3D 永久删除 `scripts/acceptance/`（7 文件，0 引用）与 `scripts/evidence/` 中 11 个无引用历史旧层脚本（其余 7 个被活测试引用的夹具干净迁入测试辅助目录）。

---

## 1. 全站 Phase 3 页面不可妥协的 UI/UX 设计铁律（Batch 3B & 3C 逐项签收）

所有 Phase 3 重构页面与 15 路由终审**必须 100% 严守** [Workstation UI/UX v2 蓝图](../design/2026-12-10-ditto-workstation-ui-v2-blueprint.md)、[Graphite G 视觉审查](../design/2026-12-03-graphite-token-change-review.md) 与 [local-058](../evidence/734-local-handoff/local-tickets/local-058.md) / [local-134](../evidence/734-local-handoff/local-tickets/local-134.md) 签收规约：

1. **Graphite G 日夜双主题与 WCAG 2.2 AA 铁律**：
   - 纯平面 + `1px` 细描边，零毛玻璃/呼吸光晕/数字滚动动画，仅保留 `150–200ms` 状态反馈并尊重 `prefers-reduced-motion`；
   - 暗色主按钮（`--brand-accent-fg` on `--brand-accent`）≥ `5.8:1`、正文与说明文字一律使用 `--color-foreground-secondary` 及以上（禁用不达 AA 的 `--color-foreground-muted`）；
   - **2px 实体 `--border-focus`** 键盘焦点框；表格选中行 **2% 混色底 + 左侧 2px 矿蓝竖条**；中文正文 `13–14px`、表格数字 `12–13px`、主资金/读数 `24px` `JetBrains Mono` `tabular-nums slashed-zero` 右对齐；零负字距 `tracking-tight` 与零 `text-[10px/13px/24px]`；三档密度 `dense (34px) / compact (36px) / comfortable (42px)`。
2. **四套物理隔离金融语义色（零串色）**：
   - **账户身份专色（全站锁死）**：`Model` = 矿蓝 `--chart-combo-model`、`Paper` = 灰紫 `--chart-combo-paper`、`Manual` = 暖琥珀 `--chart-combo-manual`，贯穿 `/portfolio/accounts`、`/portfolio/signals`、`/portfolio/review` 与对比曲线；
   - **市场涨跌色（`Market`）**：仅用于盈亏、涨跌、买卖方向、月度盈亏日历（必须配显式 `+/−` 与符号双编码）；**外部净入金为绩效中性，绝不上涨跌红绿色**；
   - **统计发散色（`Statistics`）**：深蓝—中性灰(`0`)—暖琥珀，缺失值斜线，**绝不随 A 股/国际涨跌色翻转**；
   - **周复盘计划三态色语义**：`已确认偏差` 用明确偏差标注；`按计划等待` 展示 **「未行动理由」**（中性稳态，**绝不铺成警示红/黄底**）；`未关联记录` 诚实提示缺流水，绝不把缺流水臆断为偏差。
3. **跨零资金图禁令与 12-03 周复盘 B 布局铁律（`local-134` / `local-058`）**：
   - **严禁** 使用 `分项 / 总资产变化` 的 100% 堆叠占比条（跨零场景如 `-2,000 / +8,000` 会产出 `-25%` 负宽度，净变动为 `0` 时除零崩溃）；
   - 左栏必须采用 **周复盘 B / 资金栏 A 带符号分项金额** + 显式恒等式 `期初 + 净入金 + 扣费后损益 = 期末`（兼顾净变动为 `0` 与「待解释差额」），点击分项直达核账分录并返回恢复同一账户、周期和计划；
   - 右栏首次打开**优先展开已确认有偏差的计划**（紧邻展示原计划量、实做量、偏差额与本人理由）。
4. **选股器 → 次日计划 → 复盘保位与纯净边界宪法（`local-058`）**：
   - 筛选变化清单按**单标的一行聚合**多个筛选器来源（如 `动量 · 新增` + `低波 · 退出`），行内直出近 10 日缩略图与命中值/阈值；
   - 写次日计划默认**仅勾选当前展开的那一条筛选依据**；账户归属默认留空（`纯观察计划`，**严禁**自动继承首页默认账户、上次浏览账户或因 Paper 模拟成交混入 Paper 周复盘）；“明天要验证什么”默认留空、支持手写或一键“沿用筛选条件”，**手写自由文本绝不自动解析为机器规则**；保存成功后**严格回到原观测日、原行、原排序、原 `scrollTop` 与原展开态**。
5. **仓内机器边界与防过度工程红线**：
   - `FEATURE_INLINE_STYLE_ALLOWLIST` 保持空集（`features/**/*.tsx` 零 `style={{`），9 个业务 feature 间零横向导入（`dependency-cruiser.config.mjs`）→ 跨 feature 编排统一归 `src/workflows/`；瀑布图/Brinson/日历热力图/`1R` 计算器/代码联想等纯可视化与控件落在 `src/components/` 并优先用 SVG 属性或语义类；
   - 坚守 §5.8 反过度工程红线（不引 GoldenLayout、不建拖拽连线 DAG、不做自由画线工具栏、不做全市场逐笔盘口）；严守首屏 JS gzip ≤ `300 KiB`、60Hz 帧间隔 p95 ≤ `33ms`、LCP ≤ `2.5s`、INP ≤ `200ms`。

---

## 2. Batch 3A · 后端核心闭环（5 积木策略、单账本 `1R`/附件、复盘驾驶舱数学引擎）与 Hypothesis 账本属性测试

- **对应票据**：`local-177` 交付项 1、2、3、5（Hypothesis 账本属性测试）
- **设计约束**：OpenAPI 100% 向后兼容增量发布，不删旧路由；全链路严守 `ditto-pit-safety` 与零 SQLite Blob。

### 2.1 逐模块精确改动清单

#### A1. 统一 5 积木 `StrategySpec`、Buffer 缓冲换仓、3 态生命周期与选股器 Block 1+2 复用
| 目标文件 | 精确改动内容 |
|---|---|
| **新增** `packages/strategy/src/ditto_strategy/spec_v3/`（`models.py`、`buffer.py`、`diff.py`、`lifecycle.py`、`screener.py`）<br>`packages/portfolio/src/ditto_portfolio/rebalancing/allocation.py` | 1. **统一 5 积木 `StrategySpec`**（不可变规范结构 + SHA-256 `spec_hash` + 相对父版本字段级 `compute_spec_diff`）：<br>   - `Block 1 · Universe & Mask`（资产池 + 可交易/小市值排雷掩码，直接复用 Phase 2 `tradable_mask`）；<br>   - `Block 2 · Alpha / Ranking`（多因子 DSL 打分/合成，直连 Factor Lab v2 Block 2 交接格式）；<br>   - `Block 3 · Regime & Exit Overlay`（全球宏观/市场宽度滤网、移动止损、四月小市值空仓规则）；<br>   - `Block 4 · Allocation & Rebalance`（补齐 `RiskParityAllocator` 与 **Buffer 阈值缓冲换仓** `enter_rank <= K_1` 买入、`rank > K_2` 卖出、`(K_1, K_2]` 持仓保留不换手，实证显著降低换手）；<br>   - `Block 5 · Execution Assumptions`（`next_open`/`next_vwap`/`close`、平方根冲击、ADV 上限、费率）。<br>2. **极简 3 态治理**：`StrategyLifecycleState = Literal["draft", "active", "archived"]`（`Draft -> Active -> Archived` + 任意态 `clone -> Draft`），彻底脱离多角色确认短语与 `strategy_artifact` 滥用。<br>3. **选股器 v2 直接复用 Block 1+2**：落地 `ScreenerBlockRunner` + 每日收盘固定快照存储（`screener_saved_runs` / `screener_watched_filters`），按最近同口径前日自动计算**新增/退出变化清单**（按标的聚合多筛选源与各自比较日/命中值/阈值）及 **100% 无损 `to_strategy_draft()`**（消灭 `HandoffGap`）。 |

#### A2. Wave 2 自动出信号、Paper 自动跟跑、单手工账本增强与安全本地附件
| 目标文件 | 精确改动内容 |
|---|---|
| `packages/application/src/ditto_application/processes/ingestion/wave_scheduler.py:93,223-235`<br>`packages/execution/src/ditto_execution/paper/{contracts.py,session.py,sqlite_store.py}`<br>`packages/application/src/ditto_application/processes/execution/{operate_paper_session.py,signal_package.py}` | 1. 接通 `WaveScheduler._on_eod_signal_ready`：每晚 Wave 2 完成后为所有 `Active` 策略自动生成次日目标信号包（标注一字板/停牌/近 30 日解禁排雷状态）。<br>2. Paper 账户新增 `auto_follow: bool` 与 `price_mode: Literal["next_open", "next_vwap"]` 绑定：自动按机械价格生成确定性模拟调仓成交（保留人工覆盖干预口）。 |
| `packages/portfolio/src/ditto_portfolio/account_ledger.py:231-262`<br>`packages/portfolio/src/ditto_portfolio/account_projection.py:314-317`<br>**新增** `packages/portfolio/src/ditto_portfolio/position_sizing.py`<br>**新增** `packages/execution/src/ditto_execution/storage/attachments.py`<br>`packages/data/src/ditto_data/state/schema_v2.sql` | 1. **修复实盘单账本负现金缺口（`account_projection.py:314-317`）**：在 `BUY` / `WITHDRAWAL` / `FEE` / `TAX` 投影与重放中强制校验 `available_cash >= 0`，越界即抛 `AccountLedgerError` fail-closed。<br>2. **扩展单账本事件与次日计划载荷**：在 `AccountEvent` 与 `NextDayPlan`（支持 `account_id: str | None` 区分纯观察计划 vs 账户计划、多筛选来源与各自日期、手写文本 vs 结构化条件）扩展可选 `{ planned_entry, planned_stop, planned_target, risk_1r }`、`tags: tuple[str, ...]`（预设 `ICT_FVG` / `ICT_LiquiditySweep` / `Wyckoff_Spring` / `Wyckoff_UTAD` / `PA_BOS_Retest` / `违纪_追高` + 自定义标签）、`signal_id: str | None`。<br>3. **事前 `1R` 仓位与风险计算器（`position_sizing.py`）**：输入总资金、单笔风险 %、入场/止损/目标价与当前持仓，按 §0.3.1 已定案的 A 股板块手数规则（`主板/创业板/ETF = floor(raw / 100) * 100`、`科创板 = floor(raw / 200) * 200`，不足 200 股归 `0`；下单执行器仍兼容交易所 1 股递增）向下取整输出建议股数、金额、仓位占比、`risk_1r`、盈亏比与**买入后申万一级行业集中度**。<br>4. **安全本地轻快照附件（零 SQLite Blob）**：落盘 `<state_root>/attachments/YYYY/MM/<uuid>.<ext>`，SQLite 仅存相对路径；严格拦截 `..`、绝对路径、越界 symlink、非白名单类型（仅 `png/jpg/jpeg/webp/md`）、超限体积（≤5MB）与单笔超过 3 张快照。<br>5. **新增 `signal_vetoes` 表**：持久化用户放弃信号时的 PA/ICT/威科夫否决理由、信号权重与参考价，为复盘瀑布 Veto Alpha 腿提供精确事实源。 |

#### A3. 量化 × PA/ICT/威科夫/聪明钱复盘驾驶舱数学引擎与增量 OpenAPI
| 目标文件 | 精确改动内容 |
|---|---|
| **新增** `packages/analysis/src/ditto_analysis/review_cockpit/`（`brinson.py`、`alpha_waterfall.py`、`trade_replay.py`、`tag_expectancy.py`、`calendar_heatmap.py`、`factor_health.py`）<br>`packages/application/src/ditto_application/queries/review_cockpit.py` | 1. **Brinson–Fachler 归因（`brinson.py`）**：按申万一级行业 + 显式 `Cash`/`Unclassified` 桶（确保 $\sum w_{p,i} = \sum w_{b,i} = 1$）计算配置 $A_i = (w_{p,i}-w_{b,i})(r_{b,i}-R_b)$、选股 $S_i = w_{b,i}(r_{p,i}-r_{b,i})$、交互 $I_i = (w_{p,i}-w_{b,i})(r_{p,i}-r_{b,i})$，多期采用 Carino 链接，**硬断言** $\sum(A+S+I) = R_p - R_b$（误差 $\le 10^{-10}$）；同步产出 Top-10 盈亏贡献榜与市值/风格/宏观状态分段收益。<br>2. **Model → Paper → Manual 四腿执行 Alpha 瀑布（`alpha_waterfall.py`）**：严格满足恒等式 $R_{\text{Manual}} - R_{\text{Model}} = \Delta_{\text{Friction}} + \Delta_{\text{Timing}} + \Delta_{\text{Veto}} + \Delta_{\text{Override\&Exit}}$（其中 $\Delta_{\text{Friction}} = R_{\text{Paper}} - R_{\text{Model}}$、$\Delta_{\text{Timing}}$ 量化匹配信号的 PA/ICT/威科夫入离场价差、$\Delta_{\text{Veto}}$ 量化被否决信号事后相对现金表现、$\Delta_{\text{Override\&Exit}}$ 严密闭合余项并拆出主观计划外交易与提前止盈止损明细），每条柱子携带关联 `trade_ids` / `veto_ids` 供前端点击联动过滤。<br>3. **交易级 MAE/MFE、PA/ICT 结构与精确 `1R` 标签统计（`trade_replay.py`、`tag_expectancy.py`）**：计算每笔交易的 `MAE_%`/`MFE_%`、`MAE_R`/`MFE_R`、实际 R 倍数（严格限定在 `risk_1r > 0` 样本分母上，单独输出 `r_sample_count` 绝不混入无 `1R` 交易）；按预设+自定义标签汇总笔数、胜率、盈亏比、期望 R 倍数与平均 `MAE_R`/`MFE_R`；计算 PIT 安全的 Swing H/L、3 根 K 线收盘后确认的 ICT FVG 价区及纯前序交易日基准的相对成交量。<br>4. **月度盈亏与纪律日历（`calendar_heatmap.py`）**：按自然日聚合当日已实现/总损益、成交笔数、结构/违纪标签计数、计划数与复盘笔记状态。<br>5. **实盘激活因子滚动 IC 衰减健康灯（`factor_health.py`）**：对所有 `Active` 策略 Block 2 因子计算滚动 20d/60d Rank IC、ICIR 与 60d vs 252d 衰减比，输出 `healthy / degrading / broken` 健康状态。 |
| **新增/升级增量路由**（`apps/backend/src/ditto_apps/api/routes/`）：<br>`screener_v2_routes.py`、`strategy_v3_routes.py`、`signals_v2_routes.py`、`account_ledger.py`、`paper.py`、`review_cockpit_routes.py`、`risk_v2_routes.py`<br>`contracts/openapi/v1.json` & `apps/web/src/api/generated/` | 增量发布全部 Phase 3 API（零删旧路由）：<br>• `/api/v1/markets/screener/{run,changes,to-strategy-draft}`<br>• `/api/v1/strategies/v3/*`（5 积木 CRUD + 父版 diff + `activate/archive/clone` + `fast-screen`/`full-backtest`）<br>• `/api/v1/portfolio/signals/{today,size-1r,veto,vetoes}`<br>• `/api/v1/manual/accounts/{id}/{import-csv,reversals:preview,attachments}` 与事件载荷扩展<br>• `/api/v1/paper/*` 自动跟跑绑定与状态<br>• `/api/v1/portfolio/review/{cockpit,trades,tag-stats,calendar}` & `/api/v1/portfolio/risk/overview`<br>持 `integrator-lease` 刷新 OpenAPI 与前端生成物。 |

#### A4. Hypothesis 单账本属性测试与手算基准回归
| 目标文件 | 精确改动内容 |
|---|---|
| **新增** `packages/portfolio/tests/unit/test_account_ledger_properties.py`<br>**新增** `packages/analysis/tests/unit/test_review_cockpit_math_unit.py`<br>**新增** `packages/strategy/tests/unit/test_strategy_v3_buffer_unit.py` | 1. **Hypothesis 账本属性测试**：随机事件流（`OPENING_CASH`/`DEPOSIT`/`WITHDRAWAL`/`BUY`/`SELL`/`FEE`/`TAX`/`DIVIDEND`/`SPLIT`/`MERGE`）断言现金+持仓恒等、`decompose_cash_flow().reconciles is True`、负现金与超卖必拒、`REVERSAL` 重放与未发生原事件逐位等价且二次冲正 fail-closed、SQLite 持久化重放 `ledger_hash` 一致；<br>2. **手算真值回归**：Brinson 三项精确等于超额收益、四腿瀑布精确等于 `Manual − Model`、MAE/MFE 与精确 `risk_1r` 期望 R 倍数、主板 100 / 科创 200 取整与附件路径穿越攻击拒绝测试、`Buffer(K_1 < K_2)` 换手严格低于无缓冲基线、Wave 2 Paper 自动跟跑确定性。 |

### 2.2 Batch 3A 验收门
- `task pit` + 新增 Hypothesis 账本属性与手算真值单测全绿；
- `task check-contract`、`task arch-check`、`task harness-check`、`task type-all`、`task verify-push --full` 全绿。

---

## 3. Batch 3B · 前端切片 3：6 大工作面 UI/UX v2 全量交付、22→15 路由收口与卸载 `recharts`

- **对应票据**：`local-177` 交付项 4（页面交付）、5（移除 `recharts`）；全部页面严守第 1 节 UI/UX 铁律。

### 3.1 逐模块精确改动清单

#### B1. 共享图表/可视化原语与交互底座扩展
| 目标文件 | 精确改动内容 |
|---|---|
| `apps/web/src/components/chart/cockpit/chart-cockpit.tsx:138-144,845-858`<br>**新增** `apps/web/src/hooks/use-bar-replay.ts`<br>`apps/web/src/features/instruments/lib/indicator-overlays.ts` | 1. 扩展 `CockpitMarker` 支持 `kind?: "buy" | "sell" | "signal" | "swing_high" | "swing_low"`（模型信号日采用 `--chart-combo-model` 方形/圆形标记，与真实买卖箭头清晰区分）。<br>2. 实现通用 `useBarReplay` Hook：管理 `replayActive`、`cutoffIndex`、`step(-1 \| +1)`，严格截断 `bars` / `overlays` / `subPanes` / `markers` / `priceZones` 至 `<= cutoffTime` 杜绝任何未来剧透，并在激活时经 `attachGlobalShortcuts({ onStepClock })` 接管 `[` / `]` 逐根推演、关闭时归还全局 `QueryClock`。<br>3. 补齐 PIT 安全的 `Swing H/L`、`ICT FVG -> CockpitPriceZone[]`（第 3 根收盘后可见）、相对成交量（纯前序均值基准）与主力大单/ETF 份额流副图映射。 |
| **新增** `apps/web/src/components/data/{execution-alpha-waterfall.tsx,brinson-attribution-chart.tsx,monthly-pnl-calendar-heatmap.tsx,pre-trade-1r-calculator.tsx,instrument-autocomplete.tsx}` | 纯语义轻量 React SVG / CSS Grid 组件（零 `recharts`、零 `features/` 反向导入、零 `features/` 内联 `style={{`）：<br>• `ExecutionAlphaWaterfall`：4 腿桥图，支持键盘聚焦、悬停精确数值与点击柱子回调交叉过滤成交表；<br>• `BrinsonAttributionChart`：配置/选股/交互水平条形图 + 严格合计数校验展示；<br>• `MonthlyPnlCalendarHeatmap`：自然日历格（涨跌色 + 纪律遵守/违纪双编码徽标 + 点击日期展开明细）；<br>• `PreTrade1RCalculator`：主板 100 / 科创 200 取整、建议股数、`risk_1r`、盈亏比、买入后申万一级集中度预览；<br>• `InstrumentAutocomplete`：代码/中文名/拼音首字母模糊联想（彻底消灭手工数字 ID）。 |

#### B2. 6 大目标页面逐页实施规格
| 页面与路由 | 精确 UI/UX 规格与代码落点 |
|---|---|
| **1. 选股器 v2**<br>`/markets/screener`（重构 `features/selection/` + `workflows/screener/`） | 复刻 5 积木前两块（宇宙/排雷 + 打分排序）；每日收盘固定筛选**新增/退出变化清单**（明确区分 `等待收盘数据` / `暂无可比结果` / `无新增无退出` / 跨日比较如 `较周二`；多筛选按单标的一行聚合，行内配 `MiniSparkline` 10 日缩略图与命中值/阈值）；`DittoTable` 全部 4 套任务预设列视图 + `J/K` + `Space` `LinkedQuickChartWorkflow`；一键无损 **“转为策略草稿”** 直跳 `/research/strategies/$id`；**“记入次日计划”** 弹窗严格执行第 1.4 节保位契约（默认仅勾当前依据、纯观察 vs 显式选账户、默认留空+一键“沿用筛选条件”、手写文本不机析、保存后严密恢复原观测日/行/排序/`scrollTop`/展开态）。同步删除 `industry-rotation-page.tsx` 与旧 `selection-run-input.tsx`。 |
| **2. 5 积木 Strategy Studio**<br>`/research/strategies` & `/research/strategies/$id`（重构 `features/strategy/`） | 策略库按 `Draft / Active / Archived` 3 态筛选 + Paper 自动跟跑开关 + 3 套经典配方模板；点击策略**直接进入 `/research/strategies/$id` 5 积木 Studio**（彻底删除中间页 `$id/index.tsx`、`$id/studio.tsx`、`workflows/strategy-governance/`、旧 Form/Pipeline 双轨切换、`node-library` 与 `governance-dialogs.tsx` 多角色短语确认弹窗）；5 段清晰积木编辑 + 自动高亮相对父版差异 + 3 态状态胶囊 + 顶栏 `⚡ 3 秒极速初筛` / `🎯 20 秒写实终验`（配 `StageProgressBar` 与 `AbortController` 取消）/ `一键激活并开启 Paper 自动跟跑`。 |
| **3. 今日执行与信号流**<br>**新增** `/portfolio/signals`（重构 `signals-page.tsx` + `workflows/portfolio-signals/`） | 展示 `Active` 策略目标 vs Paper/Manual 当前持仓差异 + 一字板/停牌/近 30 日解禁排雷胶囊；内嵌 `PreTrade1RCalculator`；单行提供两大主动作：① **“记入实盘成交”**（自动带入 `{ planned_entry, planned_stop, planned_target, risk_1r }` 直写单账本）；② **“放弃信号并选 PA/ICT/威科夫否决理由”**（写 `signal_vetoes`）；支持 `J/K` + `Space` 联动 K 线快查分屏。 |
| **4. 统一三账户与单手工账本**<br>**新增** `/portfolio/accounts`（合并 `portfolio/{index,model,paper,manual}`） | 页首零刷新切换 `Model`（矿蓝）/ `Paper`（灰紫）/ `Manual`（暖琥珀），支持 `?tab=model\|paper\|manual` 深链；`Manual` 录入全面改用 `InstrumentAutocomplete`（删除 `manual-account-event-composer.tsx` 数字 ID 输入）+ 内联 `1R` 止损目标 + PA/ICT/威科夫结构与纪律标签芯片 + 1–3 张本地轻快照图片与 Markdown 笔记 + 保留 `manual-statement-import-panel.tsx` 交割单导入 + 冲正前展示现金/持仓前后对比预览；**将 `account-history-panel.tsx:3,345` 唯一残留的 `recharts` `<LineChart>` 替换为 `ChartCockpit`**，随后删除 `components/chart/{area-chart,line-chart}.tsx` 与 `chart-components.test.tsx`，更新 `COMPONENT_INLINE_STYLE_ALLOWLIST`，**持 `integrator-lease` 从 `apps/web/package.json` 与 `bun.lock` 彻底卸载 `recharts`（~334 KiB）**！ |
| **5. 深度复盘驾驶舱 & 标的 K 线图层**<br>`/portfolio/review`（接管旧 `review.tsx`）+ `/instruments/$id` | 顶部固定 `账户(专色) + 期间(周/月/季/自定义)` + **一键导出高清 PNG / Markdown 复盘备忘录 / CSV（全带 PIT 口径）**；<br>• **上左（周复盘 B + 资金栏 A）**：`24px` 总资产变化 + 中性外部净入金 + 市场色扣费后损益 + 带符号资金恒等式（`期初 240,000 + 净入金 +10,000 + 扣费后损益 −2,000 = 期末 248,000`，兼顾净变 `0` 与待解释差额），点分项直达账本分录并返回保位；<br>• **上右（四腿执行 Alpha 瀑布）**：`ExecutionAlphaWaterfall` 点击柱子联动过滤下方成交表；<br>• **中段**：`BrinsonAttributionChart` + Top-10 贡献 `ContributionBar` + **PA/ICT/威科夫标签精确 `1R` 期望矩阵（`DittoTable`）**；<br>• **下段**：`MonthlyPnlCalendarHeatmap`（点日期展开当日成交/计划/快照/笔记）+ **偏差优先的计划/附注对照**（首次优先展开已确认偏差，如原计划 `4,000 份` vs 实做 `2,000 份` 与本人理由；按计划等待显「未行动理由」不铺警示底；缺流水显「未关联记录」）；<br>• **原位滑出 K 线交易回放**：复用 `ChartCockpit` + `useBarReplay`（`[`/`]` 逐根推演），展示模型信号日、买卖箭头、MAE/MFE 价位带、ICT FVG `priceZones`、Swing H/L、相对成交量与主力大单/ETF 份额流副图（同一套可开关图层同步挂载到 `/instruments/$id` `InstrumentChartView`，保持裸 K+量默认首位）。 |
| **6. 实盘风险中心**<br>`/portfolio/risk`（重构 `risk-page.tsx`） | 彻底删除假 Mock `risk-workspace.tsx`；展示实盘持仓集中度（Top-N/单票/HHI）、申万一级行业与市值暴露条、滚动回撤与尾险指标，以及 **实盘激活因子滚动 IC 衰减健康灯**（`--model-*` 语义色 + 文字双编码）。 |

#### B3. 22 → 15 核心路由收口、旧前端代码大清理与跨页链接刷新
| 清理 / 同步范围 | 精确文件清单（实盘核验） |
|---|---|
| **路由收口（锁定终版 15 路由）** | 删除 `routes/portfolio/{model,paper,manual,reviews,transactions}.tsx` 与 `routes/research/strategies/$id/{index,studio}.tsx`；将 `routes/portfolio/index.tsx` 改为 `beforeLoad` 重定向至 `/portfolio/accounts`；更新 `scripts/audit-route-coverage.mjs` 将全部 6 条废弃路由移入 `RETIRED_ROUTES`，锁死 15 核心路由（零孤儿）；持 `integrator-lease` 重跑 `bun run routes:generate`。 |
| **删除 ~10K LOC 废弃前端文件** | 删除 `features/portfolio/components/{portfolio-workspace.tsx,risk-workspace.tsx,orders-page.tsx,orders-list.tsx,orders-health-strip.tsx,order-detail-panel.tsx,fill-ledger-*,fill-correction-*,etf-allocation-review.tsx,portfolio-overview-*,daily-decision-v3-workspace.tsx,risk-decision-center.tsx}`、`features/portfolio/api/{runtime-validation.ts,runtime-validation.test.ts,runtime.ts,fill-ledger.ts,fills.ts,intents.ts,etf-allocations.ts,daily-decision.ts}`（简化 5 处调用方直连强类型 `apiClient`）、`mocks/prototype-api.ts`、14 个旧 prototype hooks、`workflows/market-pages/etf-allocation-editor.*`、`features/strategy/` 旧双轨编辑与多角色审批文件。 |
| **全站导航与跨页链接刷新** | 更新 `navigation/types.ts:56-70`（组合二级 Tab 收口为 4 项：`今日信号 /portfolio/signals` · `三账户账本 /portfolio/accounts` · `深度复盘 /portfolio/review` · `组合风险 /portfolio/risk`）、`keyboard-registry.ts:25-33`、`command-palette-workflow.tsx:27-33,231`、`home-page.tsx:363,504`、`today-account-section.tsx:58,132`、`backtest-overlays.tsx:70`、`strategy-list-page.tsx:335`、`strategy-list-overlays.tsx:151`、`dependency-cruiser.config.mjs`（若目录变动同步 `approvedPeerFeatureDependencies`）。 |

### 3.2 Batch 3B 验收门
- `task web-static`（含 Biome、TS strict、`dependency-cruiser`、`frontend_gates`、`design-system-compliance`、`audit:routes` 15 路由精确门、`audit:tokens:contrast`、`build:tokens:check`、`chart-fallback-sync`）、`task web-quality`、`task web-build`（验证移除 `recharts` 后包体更轻且严格满足 ≤`300 KiB` gzip）、`task verify-push --full` 全绿；
- 核验 `git grep "recharts" apps/web/` 为 0。

---

## 4. Batch 3C · 后端旧并行栈大拆除、精炼 E2E 金字塔（WebKit + 100% axe）与全站 15 路由 `impeccable` 终审

- **对应票据**：`local-177` 交付项 1/2（后端大拆除）、4（15 路由终审）、5（精炼 E2E 金字塔与 WebKit 烟测）
- **前置前提**：Batch 3B 已合入，前端对旧策略/选股/ETF 分配/平行手工旧栈 API 的消费全部归零。

### 4.1 逐模块精确改动清单

#### C1. 后端旧并行栈大拆除与 OpenAPI 预期移除收口（~18K+ LOC）
| 拆除范围 | 精确路径清单（实盘核验） |
|---|---|
| **6 套旧策略并行抽象拆除** | 删除 `packages/strategy/src/ditto_strategy/{industry_rotation/,selection/,alpha/nodes.py,alpha/node_registry.py,alpha/templates/,governance/,storage/sqlite/{industry_rotation_store,selection_policy_store,selection_run_store,strategy_governance_store,_governance_event_stream}.py}`；删除 `packages/application/src/ditto_application/{builders/node_pipeline_builder.py,strategy_spec_legacy_deserialization.py,strategy_spec_v2_deserialization.py,processes/portfolio/{etf_allocation,etf_paper_*}.py,queries/{etf_allocation_review,etf_paper_*}.py,processes/strategy/{promotion,template_handoff}.py,commands/strategy_governance*.py,strategy_paper_*.py}`；从 `ditto_strategy/models.py` 清除 `ArtifactKind.ETF_ALLOCATION_REVIEW`。 |
| **平行手工旧栈拆除（收敛至 `account_journal_*`）** | 删除 `packages/execution/src/ditto_execution/storage/sqlite/trade/{intents,fills,fill_adjustments,positions,accounts,service}.py`（核对并解耦 `broker_events.py` 若仅用于 broker 协议一致性测试则保留隔离适配器）；删除 `packages/application/src/ditto_application/{commands/trade.py,commands/account.py,queries/{trade,daily_decision,daily_decision_projection,daily_decision_v3,deviation,comparison,comparison_math}.py,processes/execution/{manual_tracker,manual_sizing,manual_sizing_context}.py}`（抽取可复用纯 A 股手数/日历工具前移至 `position_sizing.py`）。 |
| **删除 36+ 废弃 OpenAPI 路由 & 架构门零闲置** | 删除 `apps/backend/src/ditto_apps/api/routes/{trade.py,trade_command_routes.py,trade_query_routes.py,strategy_author_preview.py}`（20 ops）、`portfolio_comparison.py:81-327`（8 个 ETF 分配 ops）、`strategy.py:546-817`（8 个多角色审批/交接 ops）与旧 `selection.py` 路由；更新 `openapi_contract.py` `_V1_ROUTERS`，按 `contracts/openapi/README.md` 写入 `contracts/openapi/approved-breaks.yaml`，持 `integrator-lease` 刷新 OpenAPI 与 Web 生成物；同步清理 `.importlinter` 与 `check_architecture_smells.py` 中对应已删模块的过时白名单，确保零闲置门全绿。 |

#### C2. Playwright E2E 金字塔收口（25 → 8–12 旅程、`<2 min`、100% `@axe-core` + macOS WebKit）与全站 15 路由 `impeccable` 终审
| 目标文件 | 精确改动内容 |
|---|---|
| `tests/system/*.spec.ts`<br>`tests/system/playwright.config.ts`<br>`tooling/dev/system_tests.py`<br>`.github/workflows/deep-ci.yml:93-150` | 1. 将现有 25 份 `tests/system/*.spec.ts` 与 16 个旧夹具精炼收口为 **8–12 条高杠杆全栈 Playwright 旅程**（100% 覆盖全部 **15 核心路由**，全量 `task test-system` 耗时压至 **`<2 分钟`**），重点包含端到端主闭环旅程：**多筛选变化清单 `J/K` 分屏快查并写次日计划原行保位返回 → 一键转 5 积木策略并激活 → 今日信号 `1R` 取整试算执行一条、PA/ICT 理由主动否决一条 → Manual 代码联想录单/打标签/挂轻快照/验证冲正 → 复盘驾驶舱核对 `240k + 10k − 2k = 248k` 资金恒等式、四腿执行 Alpha 瀑布点击联动、Brinson、月度盈亏日历、偏差优先计划对照、K 线买卖点/MAE·MFE/FVG 回放与 `[`/`]` 推演、精确 `1R` 标签表及 PNG/Markdown 导出**。<br>2. **100% `@axe-core/playwright` 覆盖**：所有 8–12 份旅程在暗/亮双主题均执行无障碍扫描，零 serious/critical 违规。<br>3. **macOS WebKit 烟测**：在 `tests/system/playwright.config.ts` 增加 `webkit` project，并在 `.github/workflows/deep-ci.yml` `platform-smoke`（`macos-15`）新增精简 WebKit 冒烟步（带 Playwright WebKit 缓存）。 |
| 全站 15 路由视觉终审 | 按 `impeccable` 规范对全部 **15 核心路由** 在 Dark / Light 双主题与 `1536×900` / `1366×768` / `1200×800` / `390px` 四档视口执行一次完整 `audit` + `polish`：核验 WCAG 2.2 AA、2px 实体焦点、键盘全闭环、60Hz 帧间隔 p95 ≤ `33ms`、LCP ≤ `2.5s`、INP ≤ `200ms`，并将发现的细微视觉瑕疵在同批修复闭环。 |

### 4.2 Batch 3C 验收门
- `task arch-check`、`task check-contract`（含全量 Schemathesis 模糊门）、`task test-system`（`<2 min`、8–12 旅程 100% `@axe-core/playwright` 全绿）、`task harness-check`、`task verify-push --full` 全绿；
- 确认旧并行策略抽象、旧手工栈、假 Mock 与废弃路由已无残留引用。

---

## 5. Batch 3D · 工程收官：`uv_build` 迁移、CI 4–6 分片重校、历史脚本清理与权威文档同步

- **对应票据**：`local-177` 交付项 4（文档同步）、5（`uv_build`、分片重校、周度刷新、旧脚本清理）

### 5.1 逐模块精确改动清单

#### D1. 12 个 Python Workspace 包统一迁移至 Astral `uv_build` + 统一 `requires-python`
| 目标文件 | 精确改动内容 |
|---|---|
| 全部 12 份 `pyproject.toml`（11 个 `packages/*/pyproject.toml` + `apps/backend/pyproject.toml`）<br>`uv.lock`<br>`deploy/docker/Dockerfile:25-38` | 1. 全部 12 份 `pyproject.toml` 的 `[build-system]` 统一替换 `setuptools/wheel` 为：<br>   `requires = ["uv_build>=0.12.7,<0.13"]`<br>   `build-backend = "uv_build"`<br>   删除 `[tool.setuptools.*]` 段，统一 `requires-python = ">=3.13,<3.14"`（12 个模块名已 100% 符合 PEP 503，无需额外 `module-name` 覆写）。<br>2. 持 `integrator-lease` 运行 `uv lock` 刷新 `uv.lock`；对全部 12 包执行 `uv build --wheel` 并显式解包核验 `ditto-data` 含 `schema.sql`/`schema_v2.sql`、`ditto-apps` 含 `notification_templates/*.j2` 零丢失。<br>3. 更新 `deploy/docker/Dockerfile` 去除旧 `setuptools/wheel` 注释/残留并跑通 `task artifact-gate` 容器实建与 `/readyz` 烟测。 |

#### D2. CI 后端分片重校（10 → 5/6 分片）与周度 `shard_durations.json` 自动刷新
| 目标文件 | 精确改动内容 |
|---|---|
| `.github/workflows/ci.yml:168,181,339,353-354`<br>`tooling/release/tests/test_repository_policy.py:648`<br>`tooling/quality/shard_durations.json`<br>**新增** `.github/workflows/shard-durations-refresh.yml` | 1. 在 Batch 3C 瘦身后的真实测试集上运行 `tooling.quality.test_shards refresh-durations` + `prune-durations`，刷新 `tooling/quality/shard_durations.json`（消除 176 个缺失项与已删旧测试条目）。<br>2. 依据真实总 CPU 秒数将 `ci.yml` 与 `test_repository_policy.py:648` 的后端分片数由 `10` 同步重校为 **`5` 或 `6`**（实测每片 pytest ~30–40s、PR 快速门 p50 `≤3–4 分钟`）。<br>3. 新增周度定时工作流 `.github/workflows/shard-durations-refresh.yml`（顶层 `permissions: contents: read`、40 位 SHA、无顶层 `paths`）：每周收集近期 `main` CI 的 `junit-*.xml`、调用已有 `test_shards.py refresh-durations` 计算新清单并在漂移超阈值时产出更新 artifact / PR 建议（严守 `test_repository_policy.py` 全部全局不变量）。 |

#### D3. 历史旧层脚本清理与 6 份权威文档重写同步
| 目标范围 | 精确改动内容 |
|---|---|
| **`scripts/acceptance/` & `scripts/evidence/`** | 1. **删除整个 `scripts/acceptance/`**（7 文件，847 LOC，0 引用），同步清理 `pyproject.toml:350`、`tooling/quality/shadow/ty.shadow.toml`、`test_toolchain_shadow.py`、`docs/engineering/repository-map.md:68` 中的过时排除项；<br>2. **精准清理 `scripts/evidence/` 11 个无引用历史旧层脚本（3,024 LOC）**：`canonical_{read,run}_baseline.py`、`check_duckdb_parquet.py`、`dataset_consumers_708.py`、`participation_query_baseline.py`、`readiness_711_performance.py`、`research_2014_*`（4 文件）、`versioned_parquet_baseline.py`；<br>3. **妥善处置 7 个仍有活测试引用的夹具（2,168 LOC）**：`valuation_reader_fixture.py`、`published_valuation_fixture.py`、`portfolio_*_live_fixture.py`、`manual_account_rebuild.py`、`paper_five_day_preacceptance.py`、`close_five_day_readiness.py`——随 Batch 3C 已淘汰的旧集成测试一同退役，仍被活测试消费的干净迁入 `packages/*/tests/_fixtures/`，零破损测试。 |
| **6 份核心文档重写同步** | 重写并对齐 post-Phase-3 v2 实盘真相：<br>1. `docs/architecture/capability-maturity.md`（更新自 `2026-06-02` 起的全部能力成熟度）；<br>2. `CONTEXT.md`（更新术语表至 `QueryClock`、两层数据湖、5 积木 `StrategySpec`、单事件账本 `account_journal_*`、`1R` 与四腿执行 Alpha）；<br>3. `apps/web/DESIGN.md`（从旧 Lapis/56px Rail/45s 呼吸重写为 Graphite G / 48px+36px 壳层 / 四套金融语义色 / 15 路由 IA）；<br>4. `apps/web/PRODUCT.md`（对齐 Workstation v2 完整功能范围）；<br>5. `docs/engineering/repository-map.md` 与 `.github/workflows/README.md`（同步 12 包 `uv_build`、5–6 后端分片、macOS WebKit 烟测与周度分片刷新）。 |

### 5.2 Batch 3D 验收门
- 12 包 `uv build --wheel` 产物内容校验（`.sql`/`.j2` 完整）+ `task artifact-gate`（Docker 镜像真实构建与 `/readyz` 通过）；
- `task harness-check`、`task arch-check`、`task type-all`、`tooling/release/tests/test_repository_policy.py`、`task verify-push --full` 全绿；
- 校验 `docs/` 与根 `AGENTS.md` 链接与 `validate.py` 零报错。

---

## 6. 跨批次核心风险与前置防踩坑清单

| 风险点 | 触发机制（实盘核验） | 前置缓解方案 |
|---|---|---|
| **单账本允许负现金导致 Hypothesis 属性测试立即红灯** | `account_projection.py:314-317` 当前仅拦持仓超卖、未拦 `available_cash < 0` | Batch 3A 首要补齐非负现金守卫，并排查现有单测中是否有故意透支样本 |
| **跨零周复盘收益图出现负宽 SVG 或除零崩溃** | 按 `分项 / 总资产变化` 计算占比在 `−2,000 / +8,000` 或 `0` 净变时必然失效 | Batch 3B 严格采用周复盘 B / 资金栏 A 带符号金额分项与显式恒等式，零百分比堆叠条 |
| **`uv_build` 打包遗漏非 `.py` 数据文件** | `packages/data` 含 `.sql`、`apps/backend` 含 `.j2` 模板，切出 `setuptools` 须确认默认包含规则 | Batch 3D 对全部 12 个 wheel 解包断言 `.sql` 与 `.j2` 存在，并以 `task artifact-gate` 容器实跑验证 |
| **误删 `scripts/evidence/` 中 7 个活跃测试夹具** | 18 个脚本中仅 11 个无引用，其余 7 个被 25 处活测试导入 | Batch 3D 严格按实盘引用表分拣：只删 11 个死文件，7 个活夹具随测试迁入 `tests/_fixtures/` |
| **改 `ci.yml` 分片数漏改策略测试或破坏 `shard_durations.json`** | `test_repository_policy.py:648` 硬编码断言 `--count 10` | Batch 3D 在同一提交同步更新 `ci.yml`、`test_repository_policy.py` 与刷新后的 `shard_durations.json` |
| **前端卸载 `recharts` 遗留合规白名单或导出死链** | `components/chart/index.ts` 与 `design-system-compliance.test.ts:21,25` 仍引用 `area-chart`/`line-chart` | Batch 3B 替换 `account-history-panel.tsx:3,345` 后同步清理导出、单测、白名单、`package.json` 与 `bun.lock` |
| **Bar Replay `[`/`]` 与全局 `QueryClock` 快捷键打架** | `keyboard-registry.ts:266-282` 当前把 `[`/`]` 全局绑定到 `QueryClockStore` | Batch 3B 通过 `useBarReplay` 激活态局部作用域接管 `[`/`]`，退出回放自动归还全局 `QueryClock`，并加 Playwright 键盘回归 |
