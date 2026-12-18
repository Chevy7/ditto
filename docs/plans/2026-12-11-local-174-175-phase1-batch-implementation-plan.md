# Phase 1（`local-174` + `local-175`）四批次细化实施落地计划（含全站 UI/UX 严格设计规约）

- **日期**：2026-12-11
- **基线提交**：`main@916168adb`（Phase 0 Batch 0A `#24` / Batch 0B `#25` 已合入；Batch 0C 待合入；所有源码路径与行号均按当前仓内实盘核验）
- **对应票据**：[local-174](../evidence/734-local-handoff/local-tickets/local-174.md)（Phase 1A） · [local-175](../evidence/734-local-handoff/local-tickets/local-175.md)（Phase 1B） · 父票 [local-173](../evidence/734-local-handoff/local-tickets/local-173.md) · 联动缺陷票 [local-129](../evidence/734-local-handoff/local-tickets/local-129.md) / [local-133](../evidence/734-local-handoff/local-tickets/local-133.md) / [local-154](../evidence/734-local-handoff/local-tickets/local-154.md) / [local-161](../evidence/734-local-handoff/local-tickets/local-161.md) / [local-162](../evidence/734-local-handoff/local-tickets/local-162.md)
- **设计权威依据**：
  - [Workstation UI/UX v2 架构与交互蓝图](../design/2026-12-10-ditto-workstation-ui-v2-blueprint.md) · [Graphite G Token 视觉审查](../design/2026-12-03-graphite-token-change-review.md) · [设计 Token 与成稿差距](../design/2026-12-03-workstation-design-token-assessment.md)
  - [数据层 v2 完整架构与运行规格](../design/2026-12-10-ditto-data-layer-v2-architecture.md) · [四层评审与瘦身蓝图](../design/2026-12-10-ditto-quant-platform-simplification-blueprint.md) · [ADR 0021](../adr/0021-lean-two-tier-data-lake-and-quant-platform-simplification.md)
  - [工程底座、AI Coding Harness、CI/CD 与测试体系现代化蓝图](../design/2026-12-11-ditto-engineering-devops-blueprint.md)
- **文档定位**：本文件将 Phase 1 拆分为 **Batch 1A-1 / 1A-2 / 1B-1 / 1B-2** 四个独立可审可合 PR 的精确施工蓝本，并将 UI/UX v2 蓝图的视觉令牌、对比度红线、四套金融语义色、壳层拓扑、快捷键注册表与逐页面交互契约固化为可执行验收清单。遵循 [plans README](README.md)，本文件不复制票据状态，认领、SHA 证据与交接记录写回 `local-174.md` / `local-175.md`。

---

## 0. 四批次编排总览、前置授权点与全站 UI/UX 铁律

### 0.1 批次依赖拓扑与切分原则

按根 `AGENTS.md`（跨栈契约、生成物与消费者同批验收；大型迭代使用独立分支与 worktree；契约/锁文件/迁移/生成器由 integrator 单写），每个 Phase 按“先后端/数据/契约 → 再前端/UI/CI 收口”切为 2 个高内聚 PR，共 4 个批次：

```text
Phase 0 (local-179 Batch 0A/0B/0C 全部合入 main)
   │
   ▼
Batch 1A-1 [local-174 后端/数据地基 + 退役幽灵 Turbo]
   │  代理探针 · Tier 1 Parquet 黄金湖 · Tier 2 SQLite 8 控制表 · QueryClock 双时相
   │  数据源补漏 · 4 波次调度/doctor/热备 · System v2 / QueryClock / Watchlist HTTP 契约
   ▼
Batch 1A-2 [local-174 前端切片 1A + 拆除原型剧院/车道 + WCAG 静态门]
   │  拆 ~128K LOC 原型/页面合同/假按钮/AI-Vibe · 上线 Graphite G 日夜双主题与 4 语义色
   │  48px 单行五域新壳 + 36px 二级导航 · ⌘K + 快捷键 + QueryClock 时间机器 + 联动 K 线分屏
   │  System v2 真运维 · 关闭 local-129 混合日期/共同日 · 删 web-prototype 车道 & 接 WCAG 门
   ▼
Batch 1B-1 [local-175 后端 PIT TTM + 因子 13 处数学止血 + 旧 4 层大拆除 + 工程底座 1B]
   │  financial_ttm PIT · 结构化事件 · adj_factor 自动隔离 · 10 条静默 L2 DQ 规则修复
   │  全量切 QueryClock + 删 6 万→1.5 万行历史包袱 · 因子/评价 13 项数学修复
   │  .importlinter/smells 零闲置门 · conftest 减负 · PIT 并行化 · Hypothesis 模糊测试
   │  Today v2 / Markets v2 / Instrument v2 OpenAPI 契约
   ▼
Batch 1B-2 [local-175 前端切片 1B · Today v2 + Markets v2 三视角 + DittoTable + 标的排雷]
      Today A 连续画布（双 24px 读数 + 定向贡献条 + 390/1390 对账 + 宏观脉冲条）
      Markets v2（宏观四象限 + 申万行业→成分热力图 + ETF 全景轮动矩阵）
      DittoTable 底座 + 4 套任务预设列视图 · /instruments/$id 排雷胶囊/隔离披露/Tab 修复
```

| 批次 | 推荐分支 / Worktree | 对应票据项 | 需 `integrator-lease`? | 合并前依赖 |
|---|---|---|---|---|
| **Batch 1A-1** | `codex/local-174-batch-1a1-data-lake-v2-foundation` | `local-174` #1–#5、#7（退 Turbo） | **是**（SQLite schema + OpenAPI 契约 + 删 `turbo` 锁文件） | Phase 0 完成 |
| **Batch 1A-2** | `codex/local-174-batch-1a2-ui-v2-shell-graphite-system` | `local-174` #6、#7（退 `web-prototype` & 接 WCAG 门） | **是**（删 `ag-grid-*` 刷新 `bun.lock` + `routeTree.gen.ts` + `build:tokens`） | Batch 1A-1 合入 |
| **Batch 1B-1** | `codex/local-175-batch-1b1-pit-ttm-factors-cleanup` | `local-175` #1–#4、#6 | **是**（大规模 schema 精简 51→8 表 + OpenAPI 契约更新） | Batch 1A-2 合入 |
| **Batch 1B-2** | `codex/local-175-batch-1b2-today-markets-v2-ui` | `local-175` #5 | **是**（`routeTree.gen.ts` 变更；若 Treemap 改 `d3-hierarchy` 替换 `recharts` 需同步锁文件） | Batch 1B-1 合入 |

### 0.2 维护者开工前需确认的高风险授权点（依根 `AGENTS.md`）

1. **数据库 Schema 与存储架构切换**（Batch 1A-1 & 1B-1）：新建 `data/lake/` 年分区 Parquet + `data/state/ditto.sqlite` 8 张控制表，并在 Batch 1B-1 不可逆删除旧 4 层存储、51→8 表中的 43 张旧时序/Blob 表、221 份源码内嵌 PDF（~44MB）、6 份手工裁决 JSON、83KB `.env` 裁决块、89.7KB `etf_reference.json`、184 个薄存储类及 `sources/sina/`。
2. **大规模前端源码与依赖清理**（Batch 1A-2 & 1B-2）：删除 `apps/web/prototype/`（~99.9K LOC）、`apps/web/contracts/pages/`（35 份 JSON + 3,152 行生成物）、43+ 份原型脚本/测试及死路由；卸载根 `turbo` 与 Web 0 消费的 `ag-grid-community` / `ag-grid-react`（**现网实盘核验注意**：`@radix-ui/react-dialog` 在仓内已不存在，当前使用的是合并包 `radix-ui@1.4.3` 且被 `button/badge/dialog/sheet/tabs` 活跃消费，**严禁误删 `radix-ui`**）。
3. **CI 工作流与架构边界门禁改动**（Batch 1A-1/1A-2/1B-1）：修改 `AGENTS.md`、`.github/workflows/README.md`、`.github/workflows/deep-ci.yml`（移除 `web-prototype` 车道）、`Taskfile.yml`（接入 `audit:tokens:contrast` + `build:tokens:check` + 并行 `task pit`）、`.importlinter`（24 处 `warn -> error`）与 `check_architecture_smells.py`（新增白名单零闲置强断言）。
4. **隔离真源实跑与全史灌库**（Batch 1A-1 & 1B-1 接缝 4）：仅在独立隔离目录执行真实 Tushare/FRED/中债登只读拉取与灌库演练，**绝不覆盖维护者本地真实生产数据目录**。

### 0.3 全站 UI/UX 不可妥协的硬性设计铁律（Batch 1A-2 与 1B-2 所有页面强制遵循）

下列规范逐条来自 [Workstation UI/UX v2 蓝图](../design/2026-12-10-ditto-workstation-ui-v2-blueprint.md) 与 [Graphite G 审查](../design/2026-12-03-graphite-token-change-review.md)，任何新页面或改版页面违背任意一条即视为阻断缺陷：

1. **Graphite G（矿蓝 × 中性灰）日夜双主题精确 OKLCH 令牌**：
   - **Dark（默认）**：`--surface-app: oklch(0.22354 0.01233 248.378)`（`#171C21`）、`--surface-panel-base: oklch(0.26114 0.01044 242.105)`、`--surface-panel-elevated: oklch(0.27405 0.00801 240.149)`、`--surface-strip: oklch(0.24063 0.01211 248.330)`、`--surface-overlay: oklch(0.31686 0.01444 244.092)`、`--surface-modal: oklch(0.35111 0.01499 240.352)`、`--surface-muted: oklch(0.23166 0.01074 242.198)`、`--text-primary: oklch(0.94664 0.00507 228.820)`、`--text-secondary: oklch(0.82434 0.00979 222.078)`、`--text-tertiary: oklch(0.72764 0.01442 226.637)`、`--border-subtle: oklch(0.37574 0.01874 235.937)`、`--border-default: oklch(0.48403 0.02252 236.155)`、`--border-strong: oklch(0.64913 0.02019 237.946)`、`--brand-accent: oklch(0.78081 0.06101 242.522)`（`#96BDDC`）、`--brand-accent-hover: oklch(0.86567 0.04744 238.522)`、`--brand-accent-fg: oklch(0.24907 0.03666 246.533)`。
   - **Light**：`--surface-app: oklch(0.94724 0.00542 117.926)`（`#EDEEEA`）、`--surface-panel-base: oklch(0.98427 0.00395 106.472)`、`--surface-panel-elevated: oklch(0.99890 0.00525 106.494)`、`--surface-strip: oklch(0.95955 0.00411 121.562)`、`--surface-overlay / --surface-modal: oklch(0.99945 0.00263 106.447)`、`--surface-muted: oklch(0.93391 0.00512 145.534)`、`--text-primary: oklch(0.28187 0.01993 236.341)`、`--text-secondary: oklch(0.43725 0.02304 236.266)`、`--text-tertiary: oklch(0.51850 0.02308 234.240)`、`--border-subtle: oklch(0.88087 0.00606 170.426)`、`--border-default: oklch(0.76432 0.01371 208.757)`、`--border-strong: oklch(0.61053 0.02408 235.262)`、`--brand-accent: oklch(0.47290 0.08099 248.293)`（`#345F87`）、`--brand-accent-hover: oklch(0.39296 0.06596 245.708)`、`--brand-accent-fg: oklch(0.98351 0.00408 121.559)`。
   - **机器门协同注意**：`apps/web/scripts/audit-wcag-contrast.mjs` 仅解析 `oklch(...)` 与 `var(...)`（不解析 `color-mix()`），所有被对比度门扫描的基础面/文字/按钮令牌必须保持纯 `oklch(...)`；改动暗色图表令牌时**必须同提交同步更新** `apps/web/src/lib/oklch.ts:107-116` 的 `CHART_FALLBACK_COLORS`（否则 `chart-fallback-sync.test.mjs` 红灯）。
2. **WCAG 2.2 AA、实体焦点、选中行与图标光学字重**：
   - 正文与操作文本对比度 **≥ 4.5:1**；组件边框/焦点/非文本图标 **≥ 3:1**；暗色主按钮（`--brand-accent-fg` on `--brand-accent`）由当前 `3.20:1` 提升至 **≥ 5.8:1**；
   - **2px 实体键盘焦点框**：彻底废除 `tokens-interaction.css:8-9` 的半透明焦点环（当前 `2.30:1 / 1.94:1`），改用 `--border-focus: var(--brand-accent)` + `:focus-visible { outline: 2px solid var(--border-focus); outline-offset: 2px; }`；
   - **表格选中行**：废除 11–12% 高浓度染色，统一为 **2% 混色底 + 左侧 2px 矿蓝竖条**（`box-shadow: inset 2px 0 var(--brand-accent)`），确保选中行内涨跌小字对比度 **≥ 4.6:1**（亮 `4.84:1` / 暗 `4.60:1`）；
   - **图标光学字重**：主导航 `18px / stroke-width: 1.75`（激活 `2` + 2px 矿蓝底条）、区块标题 `16px / stroke-width: 2`、操作箭头 `14px / stroke-width: 2.25`，消灭任何 `opacity-10` 隐身按钮。
3. **四套严格物理隔离的金融语义色**：
   - ① **市场涨跌色（`Market`）**：A 股默认红涨绿跌、`[data-market-region="intl"]` 切绿涨红跌，平盘中性灰 `—`；**仅用于**行情涨跌、持仓盈亏、买卖方向与行业热力图收益；必须配显式 `+/−`（`U+2212`）符号与方向箭头做色盲双编码；
   - ② **统计发散色（`Statistics`）**：深蓝（负）— 中性灰（严格 `0`）— 暖橙琥珀（正），缺失值留空加斜线纹理与图例说明；**与涨跌色彻底物理隔离**，切换 A 股/国际模式**绝不翻转**统计热力图；修复 `globals.css:830-855` `.heat-cell` 与 `factor-series-mapping.ts:115-119` 把 `0` 归入 `up-1` 的缺陷；
   - ③ **三账户身份色（`Accounts`）**：全站锁死 `Model = 矿蓝 (--chart-combo-model)`、`Paper = 灰紫 (--chart-combo-paper)`、`Manual = 暖琥珀 (--chart-combo-manual)`，清除 `history-comparison-panel.tsx:24-36` 的硬编码 Tailwind 颜色；
   - ④ **研究 Run 对比色（`Runs`）**：`--chart-run-1..8` 固定槽位色 + **强制线型区分（实线/虚线/点线）** + 曲线右端直接标注名称与终值；市场基准恒用中性细灰线 `--chart-series-neutral`（`--chart-run-1` 与 `--chart-run-2` 灰度亮度比 dark `1.71:1` / light `1.66:1`）。
4. **排印、密度与零“AI 感”动效宪法**：
   - 中文正文 **13–14px**、表格数据 **12–13px**、Today 双主读数 **24px Medium（窄屏 20px）**、数字严格 `JetBrains Mono` + `tabular-nums slashed-zero` 右对齐；`10px` 仅限极少数微标签；删除 `globals.css:371-384` 硬编码 px 覆盖以恢复 `rem` 根字号缩放；
   - 统一全站密度令牌表：`dense`（紧凑 `34px`）/ `compact`（标准 `36px`，默认）/ `comfortable`（宽松 `42px`），兼容迁移旧 `localStorage` 中 `"default"`；
   - **纯平面 + 1px 细描边**：彻底删除 `NoiseLayer`、`useAtmosphere`、`tokens-atmosphere.css`、45s `panel-breathe`、60s html 背景渐变、首页径向光晕、顶栏 5 段渐变、`backdrop-blur` 毛玻璃发光与数字滚动动画；仅保留 150–200ms 状态反馈并尊重 `prefers-reduced-motion`。
5. **仓内现有前端静态门红线（改动不得绕过）**：
   - `tooling/quality/frontend_gates.mjs:96-101`：**禁止**在 `src/styles/design-tokens/*` 与 `src/lib/oklch.ts` 外出现任何硬编码 hex/oklch/rgb 字面量；
   - `apps/web/dependency-cruiser.config.mjs:60,99`：`features/shell` 与 `features/navigation` **不得**直接导入业务 feature，`src/components/` **不得**导入 `src/features/` → `⌘K` 命令面板、`QueryClock` 4 波次健康胶囊与 `LinkedQuickChartSplit` 的数据装配必须放在 `apps/web/src/workflows/app-shell/` 通过槽位 props 注入 `WorkspaceShell`；
   - `apps/web/src/features/shell/design-system-compliance.test.ts:123`：**禁止**在 `src/features/**/*.tsx` 使用 `style={{`、负字距 `tracking-tight` 与任意字号 `text-[13px]` → 数据驱动宽度条（贡献条/热力图/Treemap/可拖宽分屏）封装为 `src/components/` 下的受控原语并登记白名单；
   - `apps/web/scripts/check-build-budget.mjs`：首屏 JS gzip ≤ `300 KiB`、首屏 CSS gzip ≤ `120 KiB`、单 chunk 原始 ≤ `500 KiB`、核心字体 ≤ `300 KiB`（重视图/图表/Treemap 必须懒加载拆包）。

---

## 1. Batch 1A-1 · 数据层 v2 地基、双时相 `QueryClock`、4 波次调度与退役幽灵 Turbo

- **对应票据**：`local-174` 交付项 1、2、3、4、5、7（退 Turbo 部分）
- **核心目标**：在不破坏现有生产业务读取的前提下并行落地数据层 v2（Tier 1 Parquet + Tier 2 SQLite 8 控制表 + `QueryClock` + 新源接入 + 4 波次调度），暴露前端切片 1A 所需的 System v2 / `QueryClock` / Watchlist HTTP 契约，并退役幽灵 `turbo` 控制面。

### 1.1 逐模块精确改动清单

#### M1. 前置只读代理探针（开工第一步）
| 目标文件 | 精确改动内容 |
|---|---|
| **新增** `packages/data/src/ditto_data/sources/tushare/proxy_probe.py` + CLI 子命令 | 1. 隔离只读探测当前 Tushare 代理对 5 个新增接口的真实可用性：`stk_holdernumber`、`stk_holdertrade`、`moneyflow_ind_ths`、`moneyflow_dc`、中金所 `IF/IC/IM/IH` `fut_daily`。<br>2. 输出结构化通/不通清单写入 `local-174` 交接记录；不可用接口在调度配置中自动标记 `optional_skip = true`，不阻断 Wave 1/2。 |

#### M2. Tier 1 Parquet 黄金湖与 Tier 2 轻量控制库
| 目标文件 | 精确改动内容 |
|---|---|
| **新增** `packages/data/src/ditto_data/lake/`（`layout.py`、`writer.py`、`reader.py`、`schemas.py`、`cache.py`） | 1. **统一物理单位与排序不变量**：金额/市值统一为人民币**元**（`Float64`）、股数/份额统一为**股/份**（`Float64`）、比例/收益率/换手/利率统一为**小数**（`Float64`）；统一稳定主键 `instrument_id: Int64` + `ts_code: Utf8`；按年分区 **Zstd level 3**、`row_group_size = 131_072`，按 `(trade_date, instrument_id)` 排序（`financial_ttm` 按 `(instrument_id, available_date, end_date)`）。<br>2. **完整 18 类数据湖目录骨架**（26 条物理路径）：`equity/{daily,daily_basic,moneyflow,cyq_perf,financial_raw}/{year}.parquet`、`equity/{financial_ttm,earnings_events}.parquet`、`smart_money_events/{limit_list,top_list_inst,industry_flow,pledge_margin}/{year}.parquet`、`smart_money_events/{share_float,repurchase,holder_number,holder_trade}.parquet`、`etf/daily/{year}.parquet`、`etf/dividend.parquet`、`index/{daily,weights}/{year}.parquet`、`index/{valuation,futures_basis}.parquet`、`macro/{us_fred,cn_macro,fx_commodity}.parquet`、`reference/{dividend,industry_member}.parquet`。<br>3. **单写者原子切换协议**：`fcntl` 单写者锁 → 写临时 Parquet + `fsync` + Schema/DQ 预检 → POSIX `os.replace()` 原子替换分区（保障并发只读持旧 inode 零报错）→ 单笔 SQLite WAL 事务同时推进 `dataset_watermarks` 与递增 `lake_generations.lake_generation_id`。<br>4. **进程内 Arrow/Polars 热缓存**：以 `lake_generation_id` 为版本锚，变更时仅增量重读当年分区（目标 ~50ms 刷新、常驻内存 ~500–700MB）。 |
| **新增** `packages/data/src/ditto_data/state/`（`schema_v2.sql`、`control_store.py`、`backup.py`） | 1. 落地 `data/state/ditto.sqlite`（WAL 模式，硬约束 `<50MB`，严禁写行情与大 Blob）**8 张控制表**：`instrument_master`、`instrument_alias`、`trading_calendar`（预计算 `session_ordinal`/`prev_open_date`/`next_open_date`）、`lake_generations`、`dataset_watermarks`、`ingestion_runs`、`dq_anomalies`、`historical_drift_log`。<br>2. 封装 SQLite Online Backup API 热备（Zstd 压缩 `<10MB`，30 天滚动保留）与只读完整性核验。 |

#### M3. 统一双时相 `QueryClock` 与 `LakeQueryService`（严格遵循 `ditto-pit-safety`）
| 目标文件 | 精确改动内容 |
|---|---|
| **新增** `packages/kernel/src/ditto_kernel/query_clock.py`<br>**新增** `packages/data/src/ditto_data/lake/query_service.py` | 1. 在 `kernel`（零三方依赖、零 I/O）定义不可变值对象 `QueryClock(as_of_date: date, phase: Literal["PRE_OPEN", "POST_CLOSE"])` 与全序比较（`PRE_OPEN(D) < POST_CLOSE(D) < PRE_OPEN(D+1)`），缺省或非法参数 fail-closed，严禁以本机 `date.today()` 兜底。<br>2. 在 `LakeQueryService` 固化全部 18 类数据湖表的精确可见性截断规则：<br>   - A 股日线/复权/涨跌停/停牌/ST/`daily_basic`/资金流/筹码/龙虎榜/涨停池/行业流/ETF 日线/A 股与申万指数/中债曲线/CFFEX 贴水：`POST_CLOSE(D)`；<br>   - 融资融券 `margin_detail` 与 ETF 份额 `fund_share`：**`PRE_OPEN(D+1)`**（`POST_CLOSE(D)` 严格不可见）；<br>   - ETF 净值：境内 `POST_CLOSE(D)`；跨境 QDII `POST_CLOSE(D + nav_lag_days)`（保守默认 `D+2`），保留 `nav_as_of_date` 与 `lagged_premium_rate`；<br>   - 财务三表与 `financial_ttm`：`POST_CLOSE(f_ann_date)`（非交易日顺延 `PRE_OPEN(next_trading_day)`，空 `f_ann_date` 回退 `ann_date`，皆空丢弃）；<br>   - 事件披露（`forecast`/`express`/`share_float`/`repurchase`/`holder_number`/`holder_trade`/`dividend`）：`POST_CLOSE(ann_date)`（非交易日顺延下一交易日 `PRE_OPEN`）；<br>   - `index_weight`：`PRE_OPEN(next_trading_day(obs_date))` 前向填充；`industry_member`：半开区间 `effective_from <= D < effective_to`；<br>   - 全球指数与 FRED 日频市场序列：**`PRE_OPEN(first_cn_trading_day > U)`**；<br>   - FRED 9 个修订宏观序列（ALFRED）：存全史 `realtime_start = R`，按 `PRE_OPEN(first_cn_trading_day > R)` 做向后 `join_asof` 取当时最新修订；<br>   - 中国宏观（按 `period_end` 加显式经验滞后）：**PMI `+1d`、CPI/PPI `+12d`、M2/社融 `+15d`、GDP `+20d`、LPR/SHIBOR `+0d`**。 |

#### M4. 数据源补漏、ETF 自动规则引擎与防坑守卫
| 目标文件 | 精确改动内容 |
|---|---|
| `packages/data/src/ditto_data/sources/tushare/adapters/capital_market.py:96` | `daily_basic` 字段列表补齐 6 列：`pe_ttm,ps_ttm,dv_ttm,circ_mv,turnover_rate_f,volume_ratio`，写入前统一完成万元→元、万股→股、%→小数换算。 |
| **新增** `packages/data/src/ditto_data/sources/bond/cn_bond_yield.py` | 实现 `CnBondYieldProvider`：主接中债登/中国货币网或东财免费日频收盘收益率曲线（输出 `CN_BOND_YIELD_{1Y,2Y,5Y,10Y,30Y}` 小数化）；保留既有 `BondYieldTushareAdapter`（`yc_cb`）为可配置切换源；FRED `IRLTLT01CNM156N` 仅作月频极值交叉校验；缺失或越界 `(0.5%, 8.0%)` 沿用 T-1 最多 5 个交易日并挂 L3 健康告警。 |
| `packages/data/src/ditto_data/sources/fred/indicators.py`<br>`packages/data/src/ditto_data/sources/fred/adapters/macro.py:102-126` | 1. 新增 6 个全球流动性与实际利率序列：`WALCL`、`WTREGEN`、`RRPONTSYD`、`DFII10`、`NFCI`、`ICSA`（其中 `ICSA` 标记 `need_pit=True`，与既有 8 个共 **9 个 ALFRED vintage 序列**）。<br>2. 打通全史 ALFRED vintage 拉取（`realtime_start="1776-07-04"` 且写入时保留全历史修订行，不再被拉取日覆盖）。 |
| `packages/data/src/ditto_data/sources/tushare/adapters/macro.py:153,209` | 废弃 `knowledge_date = observed_on or date.today()`，改为基于 `period_end` 套用显式经验发布滞后表（`+1/+12/+15/+20/+0`）。 |
| **新增** `packages/data/src/ditto_data/sources/tushare/adapters/smart_money_v2.py`<br>`packages/data/src/ditto_data/sources/tushare/adapters/futures_basis.py` | 接入 `stk_holdernumber`、`stk_holdertrade`、中金所 `IF/IC/IM/IH` 4 品种主力贴水率，以及前置探针确认可用的 `moneyflow_ind_ths` / `moneyflow_dc`（不可用则按配置显式跳过并记状态）。 |
| **新增** `packages/data/src/ditto_data/lake/etf_rules.py` | 基于 `etf_basic` 构建自动化 ETF 分类规则引擎，自动推导全市场 ETF 的 `etf_category`、`settlement_cycle`（债券/黄金/跨境/货币/港股 `0`，A 股股票型 `1`）、`limit_pct`（创业板/科创板 `0.20`，常规 `0.10`）与 `nav_lag_days`（QDII 默认 `2`），过滤 LOF。 |
| **新增** `packages/data/src/ditto_data/sources/throttle.py`<br>`packages/data/src/ditto_data/ingestion/guards.py` | 1. 唯一线程安全 `MinIntervalThrottle` + `429 Retry-After` 退避；<br>2. 满页截断二分防漏（自动识别 9,000 / 6,000 / 1,000 行上限并二分日期重试）；<br>3. `EMPTY_SUSPECT` 毒化防线：开市日高基数表 0 行或骤降 >30% → **拒绝推进水位、拒绝覆盖 Parquet**，重试 3 次未果转入 Wave 3/4；<br>4. 显式校验 `DITTO_DATA_ROOT` / `DITTO_STATE_ROOT`（绝不隐式用 `workspace_root`）；<br>5. 打通 `fuyao` 按需应急切源开关（写入标 `source='fuyao_fallback'`，UI 透出降级标记，恢复后周度回补覆盖）。 |

#### M5. 4 波次调度器、运维工具与前端切片 1A HTTP/OpenAPI 契约
| 目标文件 | 精确改动内容 |
|---|---|
| **新增** `packages/application/src/ditto_application/processes/ingestion/wave_scheduler.py`<br>**新增** `packages/application/src/ditto_application/processes/ingestion/{bootstrap_v2.py,doctor_v2.py}`<br>`apps/backend/src/ditto_apps/jobs/workstation_schedule.py` | 1. 落地 **4 波次解耦调度**：Wave 4 (`08:45` 盘前补全) · Wave 1 (`17:30` 盘后速报 45–90s) · Wave 2 (`20:15` 决策全集 60–120s + `20:20` 触发盘后信号/Paper) · Wave 3 (`22:15` 夜间审计 + 历史漂移记录 + SQLite 在线热备)；单表失败互不阻塞。<br>2. 落地冷启动 `ditto data bootstrap`（可断点续跑，按年回填）与 30 秒体检工具 `ditto data doctor`（Schema/水位/`dq_anomalies`/`historical_drift_log`/SQLite 完整性与热备核验），及周度（周六 `03:00`）/月度（首周末，含 >2 年财务重述重扫）维护入口。 |
| `apps/backend/src/ditto_apps/api/routes/{system.py,ingestion.py,market.py,metadata.py}`<br>`packages/application/src/ditto_application/queries/{ingestion_status.py,market_context.py,metadata.py}`<br>`contracts/openapi/openapi.json` & `apps/web/src/api/generated/` | 1. 暴露 **System v2 + 顶栏胶囊契约**：`GET /api/v1/system/data-health`（返回受影响用途、当前 `QueryClock` 边界、4 波次时间轴状态、18 表 `dataset_watermarks` 矩阵、`dq_anomalies` 隔离列表、`historical_drift_log`、上游源只读状态）；<br>2. 暴露 **真实运维执行动作契约**（返回真实执行回执与耗时，消灭假按钮）：`POST /api/v1/system/actions/refetch`（单表/日期范围定点重拉）、`POST /api/v1/system/actions/doctor`、`POST /api/v1/system/actions/backup-sqlite`、`POST /api/v1/system/actions/fallback-source`（`fuyao` 切源开关）；<br>3. 在 `/api/v1/market/{chart,bars,context,etf-nav}` 与自选查询接口显式接受 `as_of_date` + `phase`（`PRE_OPEN`/`POST_CLOSE`）并严格透传至 `QueryClock`；<br>4. **支撑 `local-129` 与目录分母修复**：Watchlist 报价查询返回各标的**实际行情日**、资产类别最新可发布日（A 股 vs ETF 独立返回，彻底消除 `stock === etf ? stock : null` 阻塞）与**共同交易日模式**（指定共同日缺报价标的显式返回 `missing_reason: "NO_QUOTE_ON_DATE"` 而非填 0 或回退旧价）；A 股目录接口返回服务端聚合交易所计数，修复前 100 条分页分母错配；<br>5. 持 `integrator-lease` 重新生成 `contracts/openapi/openapi.json` 与 `apps/web/src/api/generated/*`。 |

#### M6. 工程底座切片 1A（后端部分）：正式退役幽灵 Turbo 控制面
| 目标文件 | 精确改动内容 |
|---|---|
| **删除** `turbo.json`<br>**修改** `pyproject.toml:531-533`<br>`package.json:31` + `bun.lock`<br>`tooling/agent_harness/impact_scope.py:362-505`（及对应单测）<br>`AGENTS.md:20` · `.github/workflows/README.md:78-90` | 删除 `turbo.json`、`[tool.turbo]`、根 `"turbo": "2.11.7"` 依赖与 `impact_scope.py` 中 `turbo_scope_verdict`/`turbo_compare`/`turbo-compare` 子命令；更新 `AGENTS.md` 与 `.github/workflows/README.md` 确立 `Taskfile.yml + uv + bun + module_graph/dependency-cruiser` 唯一控制面；核验 `tooling/release/tests/test_repository_policy.py` 中对 Turbo 的相关断言并同步更新。 |

### 1.2 Batch 1A-1 验收门
- `task pit`：覆盖全部 18 类表的 `PRE_OPEN`/`POST_CLOSE` 成对未来哨兵（含两融/份额 `D+1`、跨境 QDII NAV 滞后、ALFRED vintage、美股跨日、中国宏观滞后）+ `EMPTY_SUSPECT` 0 行不推进水位 + 并发读写 `os.replace` 原子切换 + 满页二分翻页 + `fuyao` 降级来源标注；
- `task check-contract`、`task arch-check`、`task harness-check`、`task type-all`、`task verify-push --full` 全绿；
- 独立隔离目录真实源冷启动回填（含最近完整一年 + 多年抽样），实测 Wave 1/2 耗时（1–2 分钟）、`CN_10Y` 与 FRED ALFRED 可读、`ditto data doctor` 30s 内全绿。

---

## 2. Batch 1A-2 · 前端切片 1A：大拆除、Graphite G 新壳、终端交互底座、System v2 与 `local-129` 闭环

- **对应票据**：`local-174` 交付项 6、7（退 `web-prototype` 车道 & 接 WCAG 门）
- **核心目标**：以零兼容妥协彻底拆除 ~128K LOC 原型/页面合同剧院，上线符合 §0.3 铁律的 Graphite G 日夜双主题、48px+36px 新壳、可执行 `⌘K` / 快捷键 / `QueryClock` 历史时间机器 / 联动 K 线分屏、真运维 System v2 与 `local-129` 混合日期自选闭环，同步清理 CI 原型车道并接入 WCAG 静态门。

### 2.1 逐模块精确改动清单

#### W1. 大拆除（~128K LOC 清理，绝不留死代码或假按钮）
| 删除 / 清理范围 | 实盘核验路径与注意事项 |
|---|---|
| **原型剧院（~99.9K LOC）** | 删除整个 `apps/web/prototype/`（53 文件）；同步清理 `apps/web/scripts/audit-token-dead-links.mjs:310-350` 对 `prototype/` 的扫描块。 |
| **页面合同 JSON 与生成物（~10.5K LOC）** | 删除 `apps/web/contracts/`（35 份 `pages/*.contract.json` + `README.md` + `prototype-chart-interactions.md`，**保留仓库根 `contracts/openapi/`！**）、`apps/web/src/features/shell/page-contracts.generated.ts`（3,152 行）、`page-contracts.test.ts`、`overlay-contracts.ts`，并从 `src/features/shell/index.ts:23,29-37` 移除导出。 |
| **原型脚本与测试（~18K LOC）** | 删除 `apps/web/scripts/page-contract/`（7）、`scripts/prototype/`（3）、`scripts/page-*-prototype.test.ts` + `page-primary-answer-actions.test.ts`（26）、`scripts/prototype-*.test.ts`（12）、`capture-prototype-baseline.mjs`、`prototype-color-audit.ts`、`run-prototype-gates.ts`、`product-completion-board.mjs`、`product-recovery-core*.mjs`、`q2/q3-live-ui-acceptance.ts`、`r1/r3-*-acceptance*.ts`；从 `apps/web/package.json:22-30,37-38`、`vitest.config.ts:52`、`tsconfig.playwright.json:12`、`tsconfig.tooling.json:11` 移除对应引用；重构 `audit-route-coverage.mjs` 仅核验权威 v2 路由清单。 |
| **16+ 假“暂不可用”Overlay** | 删除 `market-page-overlays.tsx`（17 假项）、`system-overlays.tsx`（6 假项）、`instrument-page-overlays.tsx` 中假 `news/announcement/halt/chart-toolbar` 项，以及 `header-utility-bar.tsx:41-74` 全部 disabled 假按钮（保留真正工作的 `WatchlistOverlay`、`BacktestCompareOverlay` 等业务弹窗）。 |
| **装饰性 AI-Vibe 与大气层** | 删除 `noise-layer.tsx`（+ 测试）、`use-atmosphere.ts`、`tokens-atmosphere.css`，从 `scripts/export-tokens/types.ts`（`TOKEN_LAYERS`）、`audit-wcag-contrast.mjs:184`、`chart-fallback-sync.test.mjs:17`、`design-system-compliance.test.ts:18`、`app-shell.test.tsx:45` 移除 atmosphere 引用；清除 `globals.css:417,488-498,625-634,688-696,763-796,818-828` 与 `themes/light.css:18-33` 全部光晕/渐变/45s 呼吸/60s 背景过渡。 |
| **全局已暂停 Agent 入口、重复/死路由与死依赖** | 1. 从 `workflows/app-shell/app-shell.tsx` 移除 `AgentLauncherSidecar` 与 `ContextActionsProvider`，从 `header-utility-bar.tsx` 移除 `utility="agent"`；<br>2. 删除路由 `routes/system/{jobs,audit,agent,approvals}.tsx`（及对应单测）与 `routes/showcase.tsx`，重跑 `bun run routes:generate`；同步调整 `tests/system/{agent-approval,chart-cockpit}.spec.ts`；<br>3. 卸载 0 消费的 `ag-grid-community` 与 `ag-grid-react`（删除 `src/components/data/dittogrid/` 与 `src/types/ag-grid-react.d.ts`；**保留正在使用的 `radix-ui`**）；<br>4. 基于 `src/main.tsx` + `src/routes/**` 静态导入图清理 43 个不可达死文件，并同步 `dependency-cruiser.config.mjs:11-35` 的 `approvedPeerFeatureDependencies`。 |

#### W2. Graphite G 日夜令牌、四套语义色、排印与密度收口
| 目标文件 | 精确改动内容 |
|---|---|
| `apps/web/src/styles/design-tokens/{tokens-base,tokens-semantic,tokens-interaction,tokens-density,tokens-charts}.css`<br>`apps/web/src/styles/themes/{dark,light}.css`<br>`apps/web/src/styles/globals.css`<br>`apps/web/src/lib/oklch.ts:107-116` | 1. 写入 §0.3.1 完整 Graphite G 日夜精确 OKLCH 令牌，清除 `[data-domain="ai"]` 及分域彩虹色覆盖；同步更新 `oklch.ts` 中 `CHART_FALLBACK_COLORS` 保证 `chart-fallback-sync.test.mjs` 100% 匹配。<br>2. 按 §0.3.2 落地 `--brand-accent-fg`（修复暗色主按钮 `3.20:1 -> ≥5.8:1`）、2px 实体 `--border-focus` 焦点框、表格选中行 `2%` 混色底 + 左侧 `2px` 矿蓝竖条、以及图标三档光学字重变量。<br>3. 按 §0.3.3 建立四套严格物理隔离的语义令牌：新增 `--stat-neg-*` / `--stat-zero` / `--stat-pos-*`（深蓝—中性灰—暖橙琥珀）与缺失值斜线样式，重构 `globals.css:830-855` `.heat-cell` 彻底脱离 `--chart-series-up/down`；锁死 `--chart-combo-{model,paper,manual}`；补齐 `--chart-run-1..8`。<br>4. 按 §0.3.4 删除 `globals.css:371-384` 硬编码 px 覆盖、统一 `--text-2xl: var(--font-size-24)`、收紧 `10px` 仅用于微标签；在 `use-ui-preferences.ts`、`view-preferences-menu.tsx` 与 `tokens-density.css` 统一密度枚举为 `dense` (`34px`) / `compact` (`36px`, 默认) / `comfortable` (`42px`)，含 `"default" -> "compact"` 旧缓存兼容迁移，并在设置与偏好菜单补齐 A 股/国际涨跌色切换（`[data-market-region="intl"]`）。<br>5. 持 `integrator-lease` 重跑 `bun run build:tokens` 刷新 DTCG 令牌产物，并确保 `bun run audit:tokens:contrast` 日夜 447+ 组合全绿。 |

#### W3. 单行 48px 五域新壳 + 36px 常驻二级导航 + 滚裁与 390px 修复
| 目标文件 | 精确改动内容 |
|---|---|
| `apps/web/src/features/shell/components/workspace-shell.tsx`<br>`apps/web/src/features/navigation/types.ts`<br>**删除** `apps/web/src/features/shell/components/rail.tsx`<br>`apps/web/src/routes/research.tsx:11-23`<br>`apps/web/src/features/portfolio/components/{portfolio-page.tsx:138,manual-account-workspace.tsx:445,815,927,paper-account-workspace.tsx:642,1561,1596,account-review-workspace.tsx:425}`<br>`apps/web/src/features/shell/layouts/command-center.layout.tsx:23` | 1. **删除 56px 左侧 `Rail`**；将 `WorkspaceShell` 重构为纵向弹性骨架：`48px` 单行顶栏（品牌标 + 五域主导航 `今日 · 市场 · 研究 · 组合 · 系统` + 右侧 3 项真能力控件：`⌘K`、`QueryClock` 4 波次胶囊、工作台偏好菜单）→ 条件渲染的 `QueryClock` 亮琥珀历史提示带 → `36px` 常驻域内二级 Tab 栏（在市场/研究/组合/系统常驻展示全部二级页面，Today `/` 不显示）→ 主工作区容器。<br>2. 修复 `routes/research.tsx:11-23` 隐藏二级导航的逻辑，保证每个域内核心页 1–2 次点击直达、零孤儿路由。<br>3. **彻底根治 Portfolio 视口滚动裁切**：将 `WorkspaceShell` 主工作区改为 `min-h-0 flex-1 overflow-y-auto`（全画布分屏页可声明内部滚动），并同步核查 `portfolio-page.tsx` 与三个账户工作区容器高度/滚动，确保长页在 `1366×768` / `1536×900` 流畅到底。<br>4. **彻底根治 390px 窄屏挤压**：重构 `command-center.layout.tsx:23` 写死的 `grid-cols-[1fr_var(--sidebar-width)]`（此前在 390px 下把主栏压成 14px），在 `<1024px` 与 `390px` 下自动折行/折叠右栏、允许顶栏与工具栏优雅换行，主画布始终保持完整可读宽度。 |

#### W4. 顶栏常驻真能力与全站终端交互底座
| 目标文件 | 精确改动内容 |
|---|---|
| **新增** `apps/web/src/lib/keyboard-registry.ts`<br>**新增** `apps/web/src/features/shell/stores/query-clock-store.ts`<br>**新增** `apps/web/src/components/shell/{command-palette.tsx,shortcut-cheatsheet-dialog.tsx,linked-quick-chart-split.tsx}`<br>**新增** `apps/web/src/workflows/app-shell/{command-palette-workflow.tsx,query-clock-pill-workflow.tsx,linked-quick-chart-workflow.tsx}`<br>`apps/web/src/components/chart/cockpit/{chart-cockpit.tsx,chart-legend.tsx}` | 1. **可执行 `⌘K` 命令面板（双模）**：默认跳转模式（模糊检索代码/中文名/拼音首字母/五域路由/最近访问对象，`↑/↓` 导航、`Enter` 跳转、`Esc` 关闭并还焦）；`>` 动作模式（支持 `> 录一笔手工成交`、`> 切换历史时点`、`> 触发 Wave 1 补数`、`> 新建因子表达式`、`> 切换红绿/暗亮`）。数据装配放在 `workflows/app-shell/` 以严守 `dependency-cruiser` 边界。<br>2. **全站统一快捷键注册表 + `?` 速查浮层**：输入控件聚焦时自动抑制单键（保留 `⌘K` / `⌘Enter` / `Esc`）；完整注册 `⌘K`、`?`、`G+T/M/F/S/B/P/R`、`J`/`K`、`Space`、`Enter`、`Esc`（关闭并严格还焦）、`W`、`P`、`[`/`]`、`⌘Enter`。<br>3. **`QueryClock` 历史时间机器 + 4 波次健康胶囊**：<br>   - 默认实时模式显示当前业务时点与 4 波次健康状态（全健康静默中性灰，延迟/隔离/切源降级显克制琥珀点）；点击弹出 4 波次水位卡（直链 `/system`）+ 历史交易日与 `PRE_OPEN`/`POST_CLOSE` 选择器（支持 `[`/`]` 步进）；<br>   - 历史模式下在顶栏下方展示亮琥珀色横幅 `历史时点视图 · {asOfDate} {phase} · 严禁剧透未来` + **`一键返回今日`**；全站 TanStack Query key 统一注入 `{ asOfDate, phase }`，确保 K 线与行情严密截断零未来剧透。<br>4. **全站复用右侧联动 K 线快查分屏（`LinkedQuickChartSplit`）**：默认宽 **45%**，支持鼠标/键盘拖宽（30%–65%，`localStorage` 持久化）；挂载至列表页支持 `J`/`K` 秒切、`Space` 开关、`Enter` 展开至 `/instruments/$id`（携带观测日与返回上下文）、`Esc` 收起并严格还焦原行。<br>5. **`ChartCockpit` 升级与 TradingView 署名合规**：<br>   - 左上角固定单行等宽 **Data Window**（`日期 · O H L C · 涨跌幅 · 成交额 · 相对量 · 主力净流`，零换行抖动不遮挡 K 线）；<br>   - 分离“悬停预览”与“点击/Enter 钉住交易日”（移出悬停回到钉住日读数，保留竖虚线）；<br>   - `CockpitSeriesSpec` 与 `ChartLegend` 支持 `lineStyle: "solid" | "dashed" | "dotted"` 与价格区间矩形 Primitive；<br>   - 补齐 TradingView Apache 2.0 署名（图表底注 + `/system/settings` 链接 + 仓库根 `NOTICE` 确认）。 |

#### W5. System v2（`/system` + `/system/settings`）与 Watchlist `local-129` 闭环
| 目标文件 | 精确改动内容 |
|---|---|
| `apps/web/src/features/system/components/{system-page.tsx,settings-page.tsx}`<br>`apps/web/src/features/system/adapters/` | 1. **`/system`（数据湖与 4 波次运维台）**：严格按五层信息层级呈现：① **受影响用途优先横幅** → ② **4 波次调度时间轴**（Wave 1/2/3/4 最近运行回执与耗时）→ ③ **18 张黄金湖表水位矩阵**（表名、波次、最新日期、行数、generation、状态及**真·定点重拉按钮**）→ ④ **`dq_anomalies` 隔离表**（标的、级别、原因、处置状态）→ ⑤ **`historical_drift_log` 面板**；顶部操作区提供真实回执按钮：定点重拉、`ditto data doctor`、`fuyao` 应急切源开关、SQLite 立即热备。<br>2. **`/system/settings`**：工作台偏好（Graphite G 暗/亮、A 股/国际涨跌色、三档密度、首页默认账户）、上游数据源只读状态（Tushare/FRED/中债登/`fuyao`，绝不泄露密钥）、TradingView Apache 2.0 署名/`NOTICE` 链接；彻底移除 `AgentPanel` 与 3 个假设置弹窗。 |
| `apps/web/src/workflows/market-pages/market-pages.tsx:46-57`<br>`apps/web/src/features/markets/components/{watchlist-page.tsx,markets-page.tsx:21-25,359-394}` | 1. **彻底关闭 `local-129`**：删除任何读取 `calendar` 2027 覆盖尾日作行情锚点的逻辑，严禁用浏览器当前时间截断；分别读取 A 股与 ETF 各自最新可发布日。<br>2. **`/markets/watchlist` 双模式切换**：<br>   - 默认 **`各看最新`**：逐行展示自身最新收盘价、带符号涨跌幅与**实际行情日**；落后于市场最新日的资产类别显式标注 **`周三待更新`**（或 `{targetDate} 待更新`），区别于已确认停牌；<br>   - 切换 **`最近共同交易日`**：表头钉住共同日（如 `共同交易日 · 周二 YYYY-MM-DD`），全部行拉取该共同日报价；针对“周三股票甲 / 周二 ETF 乙 / 仅周一有价且无停牌证据的 ETF 丙”三标的场景，丙**明确显示 `缺周二报价`**（绝不填 0、绝不拿周一价充数、绝不臆测停牌），切回 `各看最新` 恢复原值；<br>   - 接入 `J`/`K` 选行 + `Space` 联动 K 线快查分屏，跳转 `/instruments/$id` 返回后保留行位与观测日。<br>3. **修复 A 股目录计数与分页分母错配**：消费服务端交易所聚合计数，消除前 100 条抽样求和与总 `total` 矛盾。 |

#### W6. 工程底座切片 1A（前端/CI 部分）：退役 `web-prototype` 车道 & 接入 WCAG 静态门
| 目标文件 | 精确改动内容 |
|---|---|
| `.github/workflows/deep-ci.yml:264-287,310,361`<br>`tooling/agent_harness/ci.py:46,52`<br>`tooling/agent_harness/runner.py:113-114,306,689-690`<br>`tooling/agent_harness/lease.py:49-57,110-120`<br>`Taskfile.yml:172-212`<br>联动单测（`test_ci.py`、`test_hook.py`、`test_lease.py`、`test_page_contract_skill.py`、`test_repository_policy.py`） | 1. 从 `deep-ci.yml`（含 `deep-gate.needs` 与 `freeze-manager.needs`）、`ci.py`、`runner.py`、`Taskfile.yml`（`web-prototype` 及 `web-ci`）移除 `web-prototype` 车道；从 `lease.py` 移除旧 `page-contract` 租约保护项（保留 `build:tokens` 保护项）。<br>2. 将 `bun run audit:tokens:contrast`（686 行日夜双主题 WCAG AA 矩阵门）与 `bun run build:tokens:check` 正式接入 `Taskfile.yml` 的 `web-token-check` / `web-static`（自动随 `ci.yml` `web-quality` 阻断 PR）。 |

### 2.2 Batch 1A-2 验收门
- 静态与构建：`task web-static`（含 Biome、TypeScript strict、`dependency-cruiser`、`frontend_gates`、`chart-fallback-sync`、`audit:tokens:contrast`、`build:tokens:check`）、`task web-quality`、`task web-build`（核验包体积预算 ≤ 300 KiB gzip）、`task harness-check`、`task verify-push --full`；
- Playwright（`task test-system`）+ Impeccable `audit`：核验 1536×900 / 1366×768 / 1200×800 / 390px 零滚裁零挤压、Graphite G 日夜双主题 WCAG AA 与 2px 实体焦点、可执行 `⌘K` 与 `?` 速查、`QueryClock` 历史时间机器严密截断未来 K 线并一键回今日、联动分屏 `J`/`K`/`Space`/`Esc` 保焦点、System v2 真运维回执、以及“周三股 / 周二 ETF / 周一缺报价”三标的混合自选共同日切换；LCP ≤ `2.5s`、INP ≤ `200ms`、CLS ≤ `0.05`。

---

## 3. Batch 1B-1 · PIT 财务 TTM、因子 13 处数学止血、旧 4 层大拆除与工程底座 1B

- **对应票据**：`local-175` 交付项 1、2、3、4、6
- **核心目标**：建成 PIT 单季/TTM 财务表与 3 级 DQ 隔离体系，将所有遗留消费方切换至 `QueryClock`，把 `packages/data` 从 60,205 行压降至 ~15,000 行，清零因子/评价层全部 13 处已核实数学缺陷，并完成工程底座测试提速与架构零闲置门禁。

### 3.1 逐模块精确改动清单

#### B1. A 股 PIT 财务单季与 TTM 构建器（关闭 `local-162` & `local-152`）
| 目标文件 | 精确改动内容 |
|---|---|
| **新增** `packages/data/src/ditto_data/lake/financial_ttm.py` | 1. **字段级非空回填去重（根治 `local-162`）**：按披露键 `(instrument_id, end_date, f_ann_date)` 优先选 `(report_type=1, update_flag=1)`，对三表全部数值列执行字段级 `coalesce(new, previous_non_null)`，彻底阻止晚到残缺报文把已有 24 个核心字段抹成 `NULL`，并将擦除告警计数写入 `dq_anomalies`。<br>2. **严格因果单季拆解与 TTM**：严格限定仅读取同一标的 `f_ann_date <= A` 的历史披露，计算单季流量 $Q(q) = \text{YTD}(q) - \text{YTD}(q-1)$ 与滚动 $\text{TTM}(q) = \text{YTD}(q) + \text{FY}_{\text{prev}} - \text{YTD}_{\text{prev\_same\_q}}$ 及单季同比增速，并拼入 `fina_indicator` ~15 个核心列（`profit_dedt`、单季 ROE、单季扣非净利同比、`fcff` 等）。<br>3. **单一业务时间锚（消除 `local-152` 双重滞后）**：`available_date` 按 `POST_CLOSE(f_ann_date)`（非交易日顺延下一交易日 `PRE_OPEN`）生效，落盘 `equity/financial_ttm.parquet`（排序 `(instrument_id, available_date, end_date)`）。 |

#### B2. 结构化事件表、`adj_factor` 自动隔离（`local-154`）与 10 条静默 L2 DQ 规则修复
| 目标文件 | 精确改动内容 |
|---|---|
| `packages/data/src/ditto_data/sources/tushare/adapters/capital_corporate.py:62-118`<br>`packages/data/src/ditto_data/sources/tushare/adapters/fundamental.py:477,553` | 1. 拆解 `share_float`（`float_date`/`float_share`/`float_ratio`/`holder_name`/`share_type`）与 `repurchase`（`proc`/`vol`/`amount`/`ann_date`/`end_date`/`exp_date`）为独立结构化数值 Parquet 表，彻底淘汰分号拼接 `description` 字符串。<br>2. 修复 `fundamental.py:477,553` 将 `earnings_forecast` / `earnings_express` 的 `knowledge_date` 错误写成 `pl.lit(_today())` 的严重泄漏，改为以 `ann_date` 为业务时间锚（`POST_CLOSE(ann_date)`）。 |
| **新增** `packages/data/src/ditto_data/quality/adj_quarantine.py`<br>`packages/data/src/ditto_data/quality/checkers/business.py:122-169` | 1. **`adj_factor` 无除权跳变自动隔离（根治 `local-154`）**：裸 OHLC 与 `adj_factor` 分列存储；写前逐股扫描相邻交易日比值 $r_t = \text{adj}_t / \text{adj}_{t-1}$，非除权日若 $|r_t - 1| > 0.005$ 或连续反向跳变（如北交所交替基准/重置 1.0），自动单股重拉全史一次；复检仍异常则打 `adj_status = 'SUSPECT_JUMP'` 写入 `dq_anomalies` 隔离，默认查询剔除并由 UI 披露，**绝不阻断全市场入库**。<br>2. **落地 3 级 DQ 处置 + 历史漂移审计**：`L1 REJECT_WRITE` / `L2 QUARANTINE_ROW` / `L3 DEGRADE_WITH_BADGE`；写入前对历史分区执行差值比对并将静默篡改计数写入 `historical_drift_log`。<br>3. **修活全部 10 条静默空转的 L2 规则**（实盘核验于 `config/default/dq_rules/*.yml`）：<br>   - 修复 `business.py:122-150` 仅识别 `ohlc` 名称导致静默跳过的 **5 条 `expression` 规则**：`balance_sheet.yml` (`asset_liability_relation`)、`corporate_actions.yml` (`valid_action_type`)、`macro_indicators.yml` (`valid_frequency`)、`pledge_ratio.yml` (`pledge_ratio_range`)、`stock_daily.yml` (`amount_volume_consistency`)；<br>   - 修复 `business.py:159-169` `_check_range` 忽略 `min_ratio`/`max_ratio` 导致静默跳过的 **5 条 `range_check` 规则**：`commodity_daily.yml`、`etf_daily.yml`、`fx_daily.yml`、`index_daily.yml`、`stock_daily.yml` 的 `close` 涨跌比范围校验。 |

#### B3. 全链路切入 `QueryClock`（关闭 `local-161`）与 60K → ~15K LOC 历史包袱大拆除
| 目标范围 | 精确切换 / 删除路径清单（实盘核验） |
|---|---|
| **全量切换至 `QueryClock`** | 切换历史证券池（`ditto_data/services/historical_universe.py:86-87,149-159`、`ditto_application/queries/historical_universe.py:323-358,411-422`、`research_dataset.py:161-164,343-349`）、研究数据流（`ditto_apps/registry/live/r3_live_snapshot_frames.py:80-104,158-289`、`ditto_application/processes/experiments/research_data_feed.py:414-422,616-624,744-748`）及 5 处遗留查询读口（`queries/{index_weights,pledge_history,etf_nav,published_etf_listings,market_context_source}.py`），彻底删除 `released=True` 特例，同步精简 `.agents/skills/ditto-pit-safety/references/pit-contract.md` 遗留列表。 |
| **整批删除旧 4 层与手工裁决包袱** | 1. **Tier 0/1/3 与 28 发布包**：删除 `ditto_data/catalog/{source_observation,provider_payload,source_snapshot,source_snapshot_store,snapshot_completion,snapshot_reader,workstation_baseline,exchange_fund_share,issuer_notice,statement_coverage}.py`、`ditto_data/services/canonical_data.py`（1,534 行）、`ditto_application/canonical_market.py` 及 `processes/ingestion/` 下 13 个旧 `prepare_*` / `published_refresh` / `advance_history` 编排文件；<br>2. **SQLite 51→8 表瘦身**：从 `ditto_data/scripts/schema.sql` 删除所有时序、财务、估值、融资、质押、宏观、指数权重、基金持仓与证据 Blob 表；<br>3. **221 份内嵌 PDF + 6 份裁决 JSON + 83KB `.env` + 88KB ETF 白名单**：删除 `ditto_data/services/issuer_notices/*.pdf`（221 文件 ~44MB）、`services/{paid_rights,nonholder_distributions,suspension_valuation_*,warmup_suspensions_2013,issuer_suspensions}.json`（及 4 个对应 `.py`）、`config/{development,production}/data_source.env` 中 `DIVIDEND_DISTRIBUTION_RULINGS` / `DIVIDEND_AMOUNT_RULINGS` / `STOCK_STATUS_COVERAGE_RULINGS` 裁决块、`config/default/etf_reference.json`（89.7KB）与 `etf_reference_writer.py`；<br>4. **184 个薄存储封装类**：删除 `ditto_data/storage/{market,capital,fundamental,macro,metadata,runtime,base,schemas}/`（184 `.py`），统一走 Tier 1 `lake/` + Tier 2 `state/`；<br>5. **低 ROI 数据集与匿名爬虫**：删除 `ditto_data/sources/sina/`、全商品 `futures_*`（保留 CFFEX 4 品种贴水）、`fund_portfolio`（含 `TusharePortfolioOffsetLimit`）、`top10_*`（含对应 API 路由）、日频北向 `hk_hold`/`hsgt_top10`（含路由）与空 `etf_limit` 配置。 |

#### B4. 因子层与评价层 13 项数学缺陷全量清零（附手算基准真值单测）
| # | 精确文件与行号 | 实盘缺陷与精确修复 |
|---|---|---|
| 1 | `packages/features/src/ditto_features/factors/{volatility.py:44-55,technical.py:107-115,factor_registry.py:63-76}` | `vol_ratio` 口径错配（`volatility_60` 被覆盖为年化 `* sqrt(252)` 导致缩小 **15.87×**）→ 统一无年化口径 `ts_std(returns_1, 20) / ts_std(returns_1, 60)`。 |
| 2 | `factors/technical.py:43-53` | `rsi_6`/`rsi_14` 误用均值比均值导致负数/除零 `±inf` → 改为标准 `avg_gain = ts_mean(max2(returns_1, 0), n)` / `avg_loss = ts_mean(max2(-returns_1, 0), n)` 含零损保护，值域严格 `[0, 100]`。 |
| 3 | `factors/volatility.py:76-81` | `overnight_vol` 误用 `open / close - 1`（日内）→ 改为 `open / ts_delay(close, 1) - 1`（或 `pre_close`）。 |
| 4 | `factors/{quality.py:28-39,52-65,growth.py:10-33,fundamental.py:52-57}` | 9 个成长/质量因子在日频面板误用 4/8 交易日滞后代替 4/8 季度 → 改从 `financial_ttm.parquet` 真单季同比与多季统计字段读取。 |
| 5 | `factors/value.py:10-41,72-87` | `value_ps`、`value_pcf`、`value_evebitda` 与 `ev_to_sales` 未取倒数导致方向与 `bp_ratio`/`ep_ttm` 相反 → 全部取倒数，统一“越高越便宜”。 |
| 6 | `evaluation/evaluator/_helpers.py:124-146` | `estimate_avg_turnover` 误算日均收益差分 → 改用 `evaluation/metrics/portfolio.py:271` 真实分组持仓权重换手 $0.5 \sum \|w_t - w_{t-1}\|$。 |
| 7 | `evaluation/evaluator/_orchestrator.py:435-438` | `net_return_after_cost` 把已是小数的 `annual_return` 误除 `100.0`（缩小 **100×**）→ 去掉 `/ 100.0`。 |
| 8 | `evaluation/metrics/portfolio.py:96-217` · `_helpers.py:105-121` · `evaluation/series.py:135-185` · `_orchestrator.py:236,425-434` | $H > 1$ 重叠持有期日频复利叠加 `244` 年化放大 **~H×** → 在全部组合收益、分组年化与净值曲线上统一采用重叠分层组合日收益 / `244 / H` 规范化。 |
| 9 | `evaluation/metrics/tail_risk.py:60` & `ic_report.py:96-168` | (a) Polars `kurtosis()` 默认 `fisher=True` 已为超额峰度，删去重复 `- 3.0`；(b) `regime_adjusted_ic` 改按真实外部市场/宏观 Regime 切分（不再按 `abs(ic) <= median` 切分）。 |
| 10 | `evaluation/metrics/orthogonalization.py:93-150` | `_orthogonalize_sequential` 在 $K \ge 2$ 控制因子时 `N×K` 与 `N` 行形状错位并输出重复行 → 控制因子转宽表或按 `(date, entity)` 精确回拼，严格输出每标的 1 行。 |
| 11 | `expression/{analyzer.py:46-76,275-296,compiler.py:47-50,225-231}` · `codegen/{_builders.py:115,_ts_operators.py:19-195,_visitor.py:136-137}` | 消除 rolling 隐式 `shift(1)` 与 `ts_delay`/`ts_delta` 的不对称语义（由 `QueryClock` 统一把关输入截断）；放宽长度/深度/252 回看上限（修复 `ts_mean(close, 252)` 误报 `E044`）；保留 `dataset.column` 命名空间前缀；原生 Polars 向量化 `ts_argmax`/`ts_argmin`/`ts_decay_linear` 替代慢 Python UDF `rolling_map`。 |
| 12 | `evaluation/metrics/tail_risk.py:79-126` & `_orchestrator.py:374-382` | `grinold_kahn_ir` 广度误用多年总交易日、公式误用 ICIR 且忽略 `rebalance_freq` → 修正为年化独立决策广度 + `mean_ic` + 含 `rebalance_freq` 的自相关修正。 |
| 13 | `expression/registry.py:126-131` & `codegen/_cs_operators.py:56-78` | `cs_winsorize` 强制整数参数截断小数西格玛（如 `2.5`）并拒收分位小数（`0.01, 0.99`）→ 改为 `read_float_literal` 并移除 `int_literal_positions`。 |

#### B5. 工程底座切片 1B + 前端切片 1B 所需的 HTTP/OpenAPI 契约
| 目标文件 | 精确改动内容 |
|---|---|
| `.importlinter`（695 行）<br>`scripts/architecture/check_architecture_smells.py`（3,050 行） | 1. `.importlinter`：在 `platform-isolation` 补齐缺失的 `ditto_portfolio.**`；随旧 184 个存储类与 `sources/sina/` 删除重构 `ditto_data` 契约并覆盖 `lake`/`state`/`macro`；将**全部 24 处** `unmatched_ignore_imports_alerting = warn` 统一收紧为 **`error`** 并清空过时豁免。<br>2. `check_architecture_smells.py`：为 `check_missing_dunder_all`（L1968）、`check_cross_package_exports`（L2524/2654/2659）、`check_runtime_package_versions_removed`（L2891）、`check_package_metadata`（L2936）、`check_external_package_metadata`（L2839）补齐 `apps/backend` 覆盖（5 项盲区全闭合）；升级 `check_external_package_metadata` 为双向检查（同时拦截缺声明与过时未用依赖）；删除全部过期白名单并新增**白名单零闲置强断言**。 |
| 13 个重型 `conftest.py`（首推 `packages/backtest/tests/{integration,unit}/conftest.py`、`packages/strategy/tests/integration/alpha/conftest.py`、`apps/backend/tests/{e2e,conftest,unit/conftest}.py`、`packages/features/tests/unit/conftest.py`、`packages/data/tests/conftest.py` 等） | 将顶层 `ditto_*` 生产模块导入下沉至 fixture 函数体内或子目录局部 `conftest.py`，切断 `module_graph.py` 级联扩散，将 `task verify-push` 中位选测文件数从 ~531（37%）压降至 **`<100`（`<10%`）**。 |
| `Taskfile.yml:79` + 154 个 `@pytest.mark.pit` 测试<br>**新增** `packages/data/tests/unit/test_query_clock_hypothesis_pit.py` | 1. 审计全部 154 个 PIT 测试文件的全局状态依赖，仅对真实有共享状态的用例标 `@pytest.mark.serial`，将 `task pit` 拆分为 `pytest -m "pit and not serial" -n auto` + `pytest -m "pit and serial" -n0`（目标耗时 `287s -> <45s`）。<br>2. 落地基于 `Hypothesis` 的 `QueryClock(as_of_date, PRE_OPEN\|POST_CLOSE)` 随机未来哨兵属性模糊测试，验证全 18 类数据零泄漏与严格单调性 $\text{visible}(\text{PRE\_OPEN}(D)) \subseteq \text{visible}(\text{POST\_CLOSE}(D)) \subseteq \text{visible}(\text{PRE\_OPEN}(D+1))$。 |
| 测试目录纠正与全局状态清理 | 1. 将 `apps/backend/tests/integration/api/test_{capital,datasets,fundamental,macro,market,metadata}_router_unit.py`（6 个纯 mock 单测）迁回 `apps/backend/tests/unit/api/`；<br>2. 将 `packages/application/tests/unit/process/execution/test_factor_backtest_integration.py` 迁回 `packages/application/tests/integration/`；<br>3. 删除 `apps/backend/tests/integration/conftest.py:78-88` 与 `packages/data/tests/integration/conftest.py:31-41` 遗留的 Windows 每测试 `gc.collect()`；<br>4. 修复 `apps/backend/tests/integration/conftest.py:110-134` 与 `apps/backend/tests/conftest.py:154-190` observability 全局状态缺少 `yield` + `reset_for_testing()` 的泄漏。 |
| **新增/升级 HTTP 契约**（`apps/backend/src/ditto_apps/api/routes/` + `contracts/openapi/openapi.json` + `apps/web/src/api/generated/`） | 1. **Today v2 统一读模型**（`GET /api/v1/today/summary`）：返回市场上涨占比（`up/valid` + 涨跌平家数 + 核心指数）、用户指定首页账户当日扣费后持仓损益（精确拆解已卖+留仓贡献、交易费用税费、净外部入金与权益增量，回归通过 `+390 元` 损益 vs `+1,390 元` 权益增量样例）、紧凑全球宏观与情绪脉冲（中债 10Y/美债 10Y/ERP/美联储净流动性/成交额/涨跌停比）、自选越线与活跃策略新信号；<br>2. **Markets v2 三视角读模型**：① 宏观四象限（CSI300 ERP 10 年分位带、中美 10Y 利差 vs 汇率、美联储净流动性 `WALCL-WTREGEN-RRPONTSYD` + `DFII10` vs 黄金/纳指、`IM/IC/IF/IH` 贴水 + 小盘成交占比 + ALFRED 修正注记，全量响应 `QueryClock`）；② 申万一级行业→成分股热力图（同时返回 `amount` 与 `circ_mv` 面积字段、当日涨跌与行业主力净流着色字段、停牌/未归类/缺值/零涨跌显式状态枚举）；③ ETF 全景轮动矩阵（按 6 资产大类分组，含 `5D/20D/60D/YTD` 动量、斜率 $R^2$、波动率、近 5 日份额净申赎、折溢价、QDII 净值滞后）；<br>3. **标的排雷与隔离接口**：`/api/v1/metadata/instruments/{id}` 或聚合接口返回近 30 日结构化 `share_float`/`stk_holdertrade`/`repurchase`/`earnings_forecast`/`express` 排雷列表、`adj_status` 隔离说明与 QDII `nav_as_of_date`；移除已退役的北向日频、`top10_*`、全商品期货与 28 发布包路由，持 `integrator-lease` 刷新 OpenAPI 与前端生成物。 |

### 3.2 Batch 1B-1 验收门
- `task pit`（耗时 `<45s`）+ Hypothesis 属性模糊测试全绿；
- 13 处因子/评价数学修复全部通过独立手算真值单元测试；Today 损益 API 通过 `+390 元` vs `+1,390 元` 对账用例；
- `task arch-check`（含 24 处 `error` 与白名单零闲置断言）、`task check-contract`、`task harness-check`、`task verify-push --full` 全绿，验证中位选测 `<100` 文件；
- 独立隔离目录执行 **2014–今 10 年全市场 A 股 + 全市场 ETF + 中美宏观全量灌库演练**：实测 `data/lake/` ~2.5–3.5GB、`ditto.sqlite < 50MB`、`ditto data doctor` 30 秒内全绿。

---

## 4. Batch 1B-2 · 前端切片 1B：Today v2、Markets v2 三视角、`DittoTable` 与标的排雷

- **对应票据**：`local-175` 交付项 5
- **核心目标**：全面按 [Workstation UI/UX v2 蓝图](../design/2026-12-10-ditto-workstation-ui-v2-blueprint.md) 交付 Today A 连续画布、Markets v2 同页三视角（宏观四象限 / 申万行业→成分股热力图 / ETF 轮动矩阵）、`DittoTable` 底座 + 4 套任务预设列视图、以及 `/instruments/$id` 排雷与 Tab 缺陷修复。

### 4.1 逐页面 UI/UX 精确规格与改动清单

#### P1. Today v2（`/`）— Today A 连续工作面
| 设计与实现维度 | 精确 UI/UX 规格与代码落点（`apps/web/src/features/home/`） |
|---|---|
| **画布骨架（Today A）** | 左侧单张连续画布（`.day-sheet`），各区块之间仅以 `1px` 细横线（`--border-subtle`）分隔，**严禁堆砌独立卡片盒墙**；右侧常驻续做栏（`clamp(244px, 23vw, 308px)`）保留独立左边界。窄屏 `<900px` 下右侧栏自动折叠为顶部单行紧缩条（绝不挤压主栏）。画布内每个区块采用双栏 `clamp(156px, 16vw, 216px) minmax(0, 1fr)`（`<600px` 自动纵排）：左栏为 `16px` 图标 + 标题 + 主读数 + 上下文说明 + 详情入口，右栏为证据图/表。 |
| **顶栏日线与全球宏观情绪脉冲条** | 画布顶部单行展示业务日期与时点（`POST_CLOSE` / `PRE_OPEN · 较前收`）+ 紧凑**全球宏观与情绪脉冲条**：`中债10Y` · `美债10Y` · `CSI300 ERP` · `美联储净流动性` · `A股成交额` · `涨跌停比`（`tabular-nums`，点击直跳 `/markets` 宏观视角）。 |
| **双 `24px` 主读数（`local-133`）** | 1. **市场广度主读数**：`上涨家数 / 有效家数`（如 `60.0%`），`24px`（`--font-size-24`，`font-weight: 500`，`JetBrains Mono`，窄屏 `20px`），右侧配涨/平/跌比例色带 + 精确家数图例 + 核心指数（沪深300/中证500/中证1000/创业板指）；<br>2. **首页默认账户当日扣费后持仓损益主读数**：绑定用户在偏好设置中指定的**首页默认账户**（独立于组合页上次浏览账户！读数旁显式标注账户名与估值日），`24px` `JetBrains Mono Medium`，单位 `元` 用 `12px` 正文字体。 |
| **定向零线贡献条 + 对账展开（`+390 / +1,390`）** | 1. 持仓贡献表三列 `[标的 \| 贡献图(居中 0 轴, 40% 宽) \| 当日损益]`：封装在 `src/components/` 受控可视化原语中；正贡献从中心 `0` 轴向右延展用低饱和 **Market Up 色**、负贡献向左延展用低饱和 **Market Down 色**（彻底修正 12-03 原型误用蓝色条的缺陷），右列配显式带 `+/−` 符号金额；<br>2. **行内对账展开**：点击展开后逐行展示已卖+留仓税前贡献（如甲 `+300 元`、乙 `+100 元`）、已记录费用税费（`−10 元`，每笔只计一次）、**当日扣费后持仓损益（`+390 元`）**，并与**权益增量（`+1,390 元` = 净外部入金 `+1,000 元` + 扣费后损益 `+390 元`）**严格并列对账，直链账户账本，绝不把权益增量或未实现浮盈伪装成当日损益。 |
| **自选越线、策略新信号与右栏一键续做** | 1. 第三区块展示触发条件数（`20px`）+ 越线表（前值 → 阈值 → 当前值）与活跃策略新信号，支持 `J`/`K` + `Space` 打开联动 K 线快查分屏；<br>2. 右栏 `继续上次研究` 展示最近因子/回测对比对象、迷你双曲线预览（实线+虚线+右端终值）、已保存日期区间与钉住日，一键续研；无历史时提供清晰冷启动入口。<br>3. **彻底删除**：`agent-findings-section.tsx`、假北向 `market-pulse-section.tsx`、597 行 `close-data-health.tsx`、`HomeCollapsedSidebar`、`HomeDecisionEvidenceDrawer`、`home-page.tsx:82,101` `opacity-10` 按钮及全部死“查看全部 →”链接。 |

#### P2. `DittoTable` 统一底座与 4 套任务预设列视图
| 目标文件 | 精确 UI/UX 规格与交互契约 |
|---|---|
| **新增** `apps/web/src/components/data/ditto-table/`（`ditto-table.tsx`、`presets.ts`、`use-table-column-prefs.ts`） | 1. **统一表格底座**：吸顶表头 + 吸顶首列、三态列排序（`asc -> desc -> none` + `aria-sort`）、全键盘行光标（`J`/`K` 与 `↑`/`↓`）、`Space` 切换联动 K 线快查分屏、`Enter` 行内展开；数值列严格 `tabular-nums slashed-zero` 右对齐；选中行遵循 §0.3.2 `2%` 混色底 + 左侧 `2px` 矿蓝竖条；行高绑定 `--density-row-height`（`34/36/42px`）；长列表内置轻量虚拟滚动。<br>2. **4 套内置任务预设列视图 + 本地自定义列集持久化（`localStorage`）**：① `基础行情`、② `小市值排雷`（总市值/流通市值/PE_TTM/近30日解禁/增减持/复权状态）、③ `ETF 动量与资金`（5D/20D/60D/YTD、斜率 $R^2$、波动率、近5日净申赎、折溢价、QDII滞后）、④ `PA 量价强弱`（相对量、换手率、主力净流、筹码胜率、涨跌停状态）。 |

#### P3. Markets v2（`/markets`）同页三视角 + 退役重复市场路由
| 视角 / 改动 | 精确 UI/UX 规格与代码落点（`apps/web/src/features/markets/`） |
|---|---|
| **视角 1 · 宏观四象限实战仪表** | 2×2 响应式网格（窄屏纵排），全量响应顶栏 `QueryClock` 历史时间机器，所有修订序列展示 ALFRED 初值/修正注记：① **CSI300 ERP 10 年历史分位带**（20%/50%/80% 分位区）；② **中美 10Y 利差 vs 人民币汇率**；③ **美联储净流动性（`WALCL − WTREGEN − RRPONTSYD`）+ 10Y TIPS（`DFII10`）vs 黄金/纳指**；④ **小盘拥挤度（`IM/IC/IF/IH` 贴水率 + 小盘成交占比 + 涨跌停温度）**。 |
| **视角 2 · 申万一级行业 → 成分股热力图** | 1. **面积双模**：默认 **`成交额`**，一键切换 **`流通市值`（`circ_mv`）**，切换时严格保持交易日、选中行业与着色标尺不变；行业块面积 = 有效成分股面积之和；<br>2. **着色双模**：**`当日涨跌`**（Market 语义色 + 明确图例）与 **`行业主力净流`**；<br>3. **下钻与返回保位**：点击任意申万一级行业放大查看成分股，同步给出行业广度指标（上涨/下跌家数与龙头集中度，一眼区分普涨与权重拉升），点击返回严格恢复原交易日、面积模式、着色模式与选中行业；<br>4. **等价可键盘排序表**：同页配 `DittoTable` 视图（保障键盘与色盲无障碍），对 **停牌 / 未归类 / 缺值 / `0.00%` 零涨跌** 采用四种截然不同的标签与视觉编码，绝不把缺值混作 0；<br>5. **60Hz 渲染性能硬门**：在 5,000 只全市场股票实测 `Recharts Treemap`，若 60Hz 帧间隔 p95 **`> 33ms`**，立即切换为轻量 `d3-hierarchy`（~4 KiB）+ 受控 SVG/Canvas 渲染原语并卸载不再使用的重型树图代码（并懒加载拆包满足构建预算）。 |
| **视角 3 · ETF 全景轮动矩阵** | 基于 `DittoTable` 按 **宽基 / 行业主题 / 红利 / 债券 / 黄金商品 / 跨境 QDII** 6 大类分组，默认启用 `ETF 动量与资金` 预设列视图，一屏扫读 `5D/20D/60D/YTD` 动量、斜率 $R^2$、波动率、近 5 日份额净申赎、折溢价与 **QDII 净值滞后徽标**（显式标 `T-1/T-2`），全键盘 `J`/`K` + `Space` 联动右侧 K 线分屏。 |
| **路由收口** | 删除 `apps/web/src/routes/markets/a-shares.tsx` 与 `routes/markets/industries.tsx`，移除旧 28 发布包与严格/普通历史模式 UI 残余，持 `integrator-lease` 重跑 `bun run routes:generate`。 |

#### P4. 标的详情页（`/instruments/$id`）排雷胶囊、隔离披露与 Tab 缺陷修复
| 目标文件 | 精确 UI/UX 规格与代码落点 |
|---|---|
| `apps/web/src/features/instruments/components/instrument-hub-page.tsx`（及子组件） | 1. **修复 `?tab=` 非受控缺陷（L54）**：将 `<Tabs defaultValue={search.tab ?? "overview"}>` 改为**完全受控** `<Tabs value={activeTab} onValueChange={handleTabChange}>` 并双向同步 TanStack Router `?tab=` 查询参数；<br>2. **修复 `overview` / `fundamentals` 重复渲染缺陷（L79–83, L109–113）**：合并/去重，裸 K 线图（含固定单行 Data Window 与钉住日）占主视觉首位，`fundamentals` Tab 真实渲染 PIT `financial_ttm` 单季/TTM 财务指标与结构化事件表；<br>3. **排雷胶囊（Risk-Minefield Pills）**：顶栏元信息条呈现近 30 日结构化**解禁（`share_float`）**、**大股东增减持（`stk_holdertrade`）/ 回购（`repurchase`）**、**业绩预告/快报（`earnings_forecast`/`express`）**胶囊（标精确数值与 `ann_date`，点击展开结构化明细）；<br>4. **复权异常隔离披露横幅与 QDII 滞后标注**：当标的存在 `adj_status='SUSPECT_JUMP'` 或 `dq_anomalies` 记录时，顶部展示非阻断告警横幅（异常日、原因、直链 `/system` 隔离表）；跨境 ETF 显式展示 NAV、折溢价与 QDII 滞后日；<br>5. 严格响应 `?observeDate=` 与全局 `QueryClock`，返回上页时恢复原列表排序、选中行与滚动位。 |

### 4.2 Batch 1B-2 验收门
- 静态与构建门：`task web-static`（含 WCAG 对比度门、token 构建检查、dependency-cruiser、design-system-compliance）、`task web-quality`、`task web-build`（验证包体预算）、`task verify-push --full`；
- Playwright（`task test-system`）+ Impeccable 视觉与交互复核：
  - Today v2：核验连续画布、双 `24px` 主读数、红绿定向零线贡献条、`+390 元` vs `+1,390 元` 展开对账、宏观脉冲条、右栏续做与 `<900px` 折行；
  - Markets v2：核验宏观四象限（切 `QueryClock` 历史日期读 ALFRED 初值）、申万行业热力图“成交额 ↔ 流通市值”切换 + 行业下钻返回保位 + 等价表四态区分 + 60Hz 帧间隔 p95 ≤ `33ms`、ETF 轮动矩阵 `J`/`K` 分屏联动；
  - `DittoTable`：4 套预设列视图切换与 `localStorage` 持久化；
  - `/instruments/$id`：排雷胶囊、复权隔离披露、QDII 滞后、`?tab=` 双向同步与去重、无 28 发布包残余。

---

## 5. 跨批次核心风险与防踩坑清单

| 风险点 | 触发原因 | 前置缓解方案 |
|---|---|---|
| **误删仍在使用的 `radix-ui`** | 票据提及卸载 `@radix-ui/react-dialog`，但实盘核验它已不存在，仓内用的是合并包 `radix-ui@1.4.3` | Batch 1A-2 仅卸载 `ag-grid-community` 与 `ag-grid-react`，明确保留 `radix-ui` |
| **`audit-wcag-contrast.mjs` 因 `color-mix()` 解析失败** | 对比度扫描脚本仅解析纯 `oklch(...)` / `var(...)` | Graphite G 所有被扫描的表面/文本/主按钮令牌保持纯 `oklch(...)`，仅在表格选中行非扫描交互令牌处使用 `color-mix()` |
| **`dependency-cruiser` 与 `design-system-compliance` 拦截新壳/可视化** | `features/shell` 禁导业务 feature；`features/**/*.tsx` 禁写 `style={{` | `⌘K` / `QueryClock` / 分屏的数据装配放 `workflows/app-shell/`；贡献条/热力图/Treemap/拖宽分屏封装到 `src/components/` 并显式登记白名单 |
| **`CHART_FALLBACK_COLORS` 漂移导致 `web-static` 红灯** | 修改暗色图表令牌未同步 `src/lib/oklch.ts:107-116` | Batch 1A-2 同提交同步更新 `oklch.ts` 并跑 `chart-fallback-sync.test.mjs` |
| **10 条 L2 DQ 规则修活后历史真源出现大批存量异常** | 既往 31.25% 规则静默未运行，启用后可能暴露历史脏行 | 先落 3 级处置（`L2 QUARANTINE_ROW` 隔离单行不阻断全库），在独立隔离目录 10 年全量演练中盘点异常基线并确认处置策略 |
| **Tushare 代理部分新增接口不可用（403 / 无权限）** | 免费/代理环境对 `stk_holdernumber`/`moneyflow_ind_ths`/`IF` 期货权限不一 | Batch 1A-1 第一步即执行只读代理探针，不可用项标记 `optional_skip`、优雅降级不阻断 Wave 1/2 |
| **因子 13 处修复改变既有快照测试数值** | 旧测试可能锁死了原先错误公式的数值（如 `vol_ratio` 缩小 15.87×） | Batch 1B-1 先用独立手算真值编写新单测验证数学正确性，再逐一甄别并更新受影响的旧数值断言，绝不弱化断言 |
