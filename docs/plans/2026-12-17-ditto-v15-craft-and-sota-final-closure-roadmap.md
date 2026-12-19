# Ditto 全量问题清零：V15 真实视觉工艺重构与量化 SOTA 终局收口总纲蓝图（详细执行手册）

- **日期**：2026-12-17（2026-12-19 整合全栈表字段/API/架构设计规范宪章、业界十大标杆架构对标与 `Phase G1–G4` / `Stage S2–S5` 终局排期）
- **基线提交**：`main@c2f957582`（含 PR #63–#68、Data Lake v2、V15 令牌底座、`local-178`、Stage N1–N4 与 Apex SOTA Stage A1–A4；`Stage S1` 已由 PR #69 `2f6b55ece` 合入，五域三纯净 SQLite 已由 PR #72/#73 [ADR 0024](../adr/0024-five-domain-storage-layout-three-sqlite-and-metadata-retirement.md) 合入；横向权威规范见 [全栈命名、Schema、API 与深模块规范](../architecture/naming-schema-and-api-standards.md)）
- **状态**：`ready-for-agent`
- **量化与视觉目标水位**：
  - 后端与量化平台：**79 / 100 → 96+ / 100**（29 张 100% 金融英文列黄金湖 + OpenBB 式 `LakeFieldContract` Arrow 血缘 + `scan_parquet` 双层下推 + LEAN 双价模态 `raw_close` & 五段式 `StrategyDecisionCore` + Nautilus 式 `InstrumentMicrostructure` + Beancount/PP 式 `PositionLot` 批次账与 TWR/XIRR + 7 项资金守恒 + SQLite `v6` `STRICT` + Google AIP-140 / RFC 9457 零版本套娃 `/api/v1` 契约）
  - UI/UX V15 六维还原度：**54.70 / 100 → 96+ / 100**（对齐并超越 V15 参照原型 **95.95**，配合 FSD `src/entities/` + TanStack Query `queryOptions/select` ViewModel 解耦）
  - UI/UX Nielsen 10 启发式：**17 / 40 → 36+ / 40**（核心页 0 嵌套圆角卡、0 双滚动条、0 低对比度占位、0 重复/跳级 `<h1>`、0 实时 4xx、0 裸 Unicode UI 控件图标、0 裸英文 `error.message`）
- **前置架构/契约治理与五阶段终局票据（仓内 Tracker [`docs/tasks/`](../tasks/README.md)）**：
  - **前置底座主线（Phase G1–G3）**：[local-212..215](../tasks/tickets/local-212.md)（数据湖三批止血、`scan_parquet` 下推与 `raw_close` 双价模态）→ [local-217](../tasks/tickets/local-217.md)（27 表 + 全湖 50+ 列英文规范化与 `LakeFieldContract` Arrow 血缘）→ [local-218](../tasks/tickets/local-218.md)（五域接缝拆分、`InstrumentMicrostructure` 与 `workstation.sqlite` `v6` `STRICT` 净化）→ [local-219](../tasks/tickets/local-219.md)（Pre-`v0.1.0` `/api/v1` 契约一次性净化）
  - Stage S1：`local-201`（`S1A → S1B → S1C` · **已于 PR #69 `2f6b55ece` 合入收官**）
  - Stage S2：[local-202](../tasks/tickets/local-202.md)（`S2A → S2B → S2C`，融入 FSD `src/entities/`、`queryOptions+select` ViewModel 与 `local-206` `B8/B10/B11` · Blocked by `local-219`）
  - Stage S3：[local-203](../tasks/tickets/local-203.md)（`S3A → S3B → S3C`，融入全站 ViewModel 收口、冲刺测试正名与 `local-206` `B7/B9` · Blocked by `local-202`）
  - Stage S4：[local-204](../tasks/tickets/local-204.md)（`S4A → S4B → S4C`，LEAN 五段式 `StrategyDecisionCore`、`PositionLot` 批次账与交割单行指纹去重、`cb_bars_daily` + `rate_exchange_repo_daily` 29 表，已吸收 `local-155` & `local-150` · Blocked by `local-218`, `local-219`）
  - Stage S5：[local-216](../tasks/tickets/local-216.md)（个人实盘决策信任闭环、TWR+XIRR 双收益与 7 项资金守恒收官，已吸收 `local-206` `B2` · Blocked by `local-203`, `local-204`）

---

## 0. 全局执行架构与 PR 切分原则

```text
Phase G1 数据湖治理 (local-213 → 214 → 215 → 217 27表+全英文列封板) ──▶ [独立窗口: 2010–2026 16年全史回补]
                                  │
                                  ▼
Phase G2 后端深模块 & SQLite v6 STRICT 净化 (local-218: 拆StateControlStore / InstrumentMicrostructure / 去v2,v3)
                                  │
                                  ▼
Phase G3 Pre-v0.1.0 API 契约一次性净化 (local-219: 删44僵尸端点 / AIP-140清_pct / 正交URL / RFC9457 / Idempotency-Key)
                                  │
                 ┌────────────────┴────────────────┐
                 ▼                                 ▼
Stage S2 (local-202) ──▶ Stage S3 (local-203)   Stage S4 (local-204, 与 S2/S3 前后端零冲突)
  S2A 四大底座/FSD entities/去v2,v3                S4A LEAN五段式DecisionCore + PositionLot + 执行器(150/155)
  S2B 今日/信号/风险 + queryOptions ViewModel      S4B 真联合资金池Track2 + Web批量冷启动
  S2C 复盘/因子/选股 + d3几何                      S4C 29表(cb_bars + rate_exchange_repo) + 指纹去重 + SDK安全
  S3A–C 其余11页 + LWC5.3+ + 17路由像素门           │
                 └────────────────┬────────────────┘
                                  ▼
                 Stage S5 (local-216: 可信度胶囊 / 财税101号红利税 / TWR+XIRR & 7项资金守恒 / 09:20竞价复核 / 信号Diff)
                                  │
                                  ▼
                            Tag v0.1.0
```

- **单写与契约纪律**：凡修改 FastAPI DTO / 路由（`S1A`、`S1C`、`S3B`、`S4B`、`S4C`），同一批次内必须完整走完 `FastAPI → OpenAPI snapshot → Redocly/oasdiff → Web generated types/contracts → typed transport → adapter → UI`，禁止手工编辑生成产物。
- **零规避门禁**：每批提交均须保证 `backend-line >= 90%`、`backend-branch >= baseline`、`backend-critical >= 90%`、`backend-patch >= 90%`、`web-patch >= 90%`，以及 `CI gate` + `Deep CI gate` 全绿。
- **视觉实屏强核验**：`S2B`、`S2C`、`S3A`、`S3B`、`S3C` 每完成一页，必须在 `1366×768`（Mist & Carbon）截取真实生产渲染屏，与 `docs/design/2026-12-16-ditto-workstation-v15/screens/1366-{mist,carbon}-view-*.png` 并排核验通过后方可收口。

### 0.1 2026-12-19 零切换成本前端技术栈与 V15 SOTA 量化 UI/UX 升级裁决（并入 `S2` / `S3`）

在 `S2` / `S3` 全面重构 17 条路由前，归零历史切换成本约束，一次性升级前端薄弱基础设施并植入 7 项顶尖量化工作站交互机制（授权生产依赖调整纳入 `local-202` `S2A` 单写者统一变更 `package.json` + `pnpm-lock.yaml`）：

| 层次 | 现网状态与短板 | **终局选型与架构裁决（`S2` / `S3` 落地）** |
|---|---|---|
| **无头 UI 基础原语** | `radix-ui ^1.4.3`，`components/ui` 仅 6 个基础壳，缺 `Popover`/`Menu`/`Tooltip`/`NumberField`/`Combobox` | **切换至 `@base-ui/react`**：在 `S2A` 建齐 12 个 `2/3/4px` 精密控件（`Button`、`SegmentedControl`、`QuantNumberField` 整手/最小价位步进、`Combobox`、`Checkbox`、`Popover`、`Menu`、`Tooltip` 共享延迟组、`Dialog`、`Drawer`、`Accordion`、`Tabs`），利用独立 `Positioner` 彻底逃逸 `overflow: hidden` 分屏裁剪与 React 19 `Slot` 焦点逃逸 |
| **图标与金融符号库** | 零图标库；~30 处手写 `<svg>`（含 `20→18px` 非整数缩放）+ 裸 Unicode `▾/↗/○/◇/●` 跨平台基线漂移 | **引入 `@phosphor-icons/react`（单一 `<DittoIcon />` 静态白名单导出 60–80 枚图标）+ 12 枚 `16×16`/`18×18` 整数像素对齐专有量化 SVG**：常规工具栏 `16px Regular`、`13–14px` 紧凑位 `Bold`、导轨激活/星标/锁轴切 `Fill`；三态决策符（`○/◇/●`）、涨跌双编码三角、`VWAP/VPOC/括弧/同步锁` 全部收敛为像素对齐 SVG，禁用裸 Unicode 充当 UI 控件图标；标题与普通表头严禁装饰图标 |
| **行情时序画布** | `lightweight-charts ^5.1`（`ChartCockpit` 单引擎承担一切） | **升至 `lightweight-charts ^5.3` 并专职时间轴金融画布**：不引 Vela/KLineChart/ECharts；补齐 ① 右侧 17%–25% **决策留白槽（Decision Margin）** 接管默认杂乱 Y 轴叠签；② A 股日内 `09:30/13:00` 接缝微虚线及**停牌空槽 vs 休市折叠**双语义 `IPanePrimitive`；③ 距涨跌停 `2.5%` 内自动显影天花板/地板线；④ **图上拖拽 `◇` 试算止损/入场线（60fps 联动 `1R`）** 与 **Hover 临时游标 vs `Click` 锚定日期 `📌 MM-DD` 区间测算 `Δ`**；⑤ 多图分屏在 `单图 / 双屏 / 2×2` 外增补 **`1+2` 非对称主从布局** 与 `[◉ 时间] [○ 标的] [○ 区间]` 显式同步胶囊 |
| **量化统计与非时序图** | 卸载 Recharts 后靠 25+ 手写裸 SVG 像素算术（引发命中错位与混轴，且 LWC 画不了非时间横轴） | **引入轻量纯函数几何微内核 `d3-scale` + `d3-shape` + `d3-array` + `d3-hierarchy`（`< 16 KiB` gz）驱动语义 `<svg>`/`<canvas>`**：统一坐标与键盘单点漫游焦点（`<rect>` 自身即命中与 `tabIndex` 目标），并补齐非时间横轴专业图表（**MAE/MFE 盘中偏移散点图**、**AUM 容量衰减曲线**、**120 日 Cornish-Fisher/CVaR 肥尾分布直方图**） |
| **高密度数据表格** | `DittoTable` 手写 `540px` 定高二分虚拟滚动 | **保留 `<DittoTable>` 视觉与 `J/K + Space + Enter` 外壳，底层换装 `@tanstack/react-table` + `@tanstack/react-virtual`**：`ResizeObserver` 动态测高适配 `100vh` 弹性分屏与行内展开证据、强制 `nullsLast` 量化确定性多列排序、首列粘性冻结阴影与列宽拖拽持久化；标准化表格内 **4 大同列共尺度微原语**（`ZeroAxisContributionBar`、`RankTrajectoryCell` 修正 `○前 → ●今 │ 越右越前` 方向楔形与 `Top K1` 底纹、`StopDistanceBullet`、`ShareConservationBar`） |
| **状态、路由、FSD `entities` 与定点算术** | `src/api/` 塞入 5 个业务模块绕过隔离；巨型页面内联 `useQuery` 直读 `snake_case`；JS 浮点试算 | **FSD 五层单向拓扑 + `queryOptions/select` + 定点十进制**：① 引入 `src/entities/{instrument,account,query-clock}/` 封堵 `src/api/*` 后门并收紧 `dependency-cruiser`（禁 `src/components/**` 直调 `useQuery`），对齐 `features/{today,screener,strategies}` 并清除全部 `-v2`/`-v3` 后缀；② `TanStack Query v5` `queryOptions()` 工厂保留缓存 Wire DTO，经 `select: mapDtoToViewModel` 输出 `camelCase` ViewModel；③ `@tanstack/react-router` `validateSearch` 托管视图深链，`Zustand` 统一归位 `<feature>/stores/*-store.ts`；④ `src/lib/quant-decimal.ts` 定点十进制消除浮点尾差 |
| **构建、字体、水合与测试** | `index.html` 漏 `ultra-compact` 首屏水合；静态 3 份 Mono 字体；`Vitest` 仅 `jsdom`（`0×0` 无真实几何） | ① 修复 `index.html` 首屏同步注入 `data-density="ultra-compact"` 防跳动；② 数字排印光学分流：**大数字（`.ditto-figure`）与密集收益/金额列用 `Inter` / `Geist Sans` `tabular-nums lining-nums`（省 ~20% 横向列宽且小数点对齐）**，`@fontsource-variable/geist-mono`（单可变 WOFF2 替代 3 静态文件 + `index.html` 预加载核心 Latin WOFF2）专用于证券代码、时间戳、DSL 公式与整手输入；收窄 `design-system-compliance.test.ts` 负字距禁令，仅对 `>= 22px` `.ditto-figure`/`.ditto-verdict` 放行光学字距；③ 保持 Vite 8 纯 Oxc `@vitejs/plugin-react`（不回引 Babel），更新 Rolldown `codeSplitting.groups`（`vendor-ui`/`vendor-viz`/`vendor-tanstack`/`vendor-lwc`/`vendor-codemirror`）；④ 在 `vitest.config.ts` 增设基于现有 Playwright Chromium 的 **`browser-ui` 真实几何单测工程**（`< 3s` 实测 Canvas 图层、虚拟行高、SVG 避让与 `Positioner` 边缘翻转） |
| **全局时空框线、大屏与时相** | `QueryClock` 仅右上角小胶囊；宽屏与 `1366` 共用二栏；快捷键作用域隐式 | ① **Temporal Framing**：`QueryClock != latest` 或盲测态下，在 `44px` 顶栏下沿拉通 `2px` `--temporal-historical-rule` 琥珀视界线 + 只读锁定横条（附 `⇧⌘0` 回最新）；② **跨分辨率编排**：`1366–1600px` 严守二栏（`Space` 快览原地 `55/45` 替换右检视栏），`>= 1800px / 4K` 支持一键钉住 **三栏主从台（`42% 表 │ 36% 联动 K 线 │ 22% 1R 核对单`）**；③ **三时相感知与三区焦点指示**：早盘 `09:15–09:25` 顶栏自动聚合竞价异常快捷过滤；获焦分屏顶部点亮 `1px` `--brand-accent` 线并在 `28px` 状态栏实时提示当前面板快捷键 |

- **已批准 `apps/web/package.json` 精确依赖变更清单（`S2A` 单写者执行）**：
  - **新增生产依赖（`dependencies`）**：`@base-ui/react`、`@phosphor-icons/react`、`@tanstack/react-table`、`@tanstack/react-virtual`、`d3-scale`、`d3-shape`、`d3-array`、`d3-hierarchy`、`@fontsource-variable/geist-mono`，并将 `lightweight-charts` 升级至 `^5.3.0`。
  - **新增开发依赖（`devDependencies`）**：`@vitest/browser`（复用根 Playwright Chromium，零额外浏览器二进制）、`@types/d3-scale`、`@types/d3-shape`、`@types/d3-array`、`@types/d3-hierarchy`。
  - **卸载替换（移除）**：`radix-ui`、`@fontsource/geist-mono`（3 份静态权重由单可变字体包替代）。
  - **明确锁死不动与严禁引入边界**：
    - **锁死现有前沿底座**：`Node 24` + `pnpm 10.34`（`onlyBuiltDependencies: []`）+ `Vite 8.3`（原生 Rust Rolldown/Oxc）+ `TypeScript 7.0.2` + `Tailwind CSS 4.2`（`@layer base` / `@theme inline` 零特异性冲突）+ `Biome 2.5` + `dependency-cruiser 18.9`（跨业务 feature 历史豁免保持 `0`）+ `openapi-typescript` / `openapi-fetch`。
    - **严禁引入**：`@babel/core` / `babel-plugin-react-compiler`（在 Oxc 原生支持 React Compiler 前禁止回引 Babel 拖慢构建）、`react-hook-form` / `zod`（OpenAPI 强类型 + `QuantNumberField` + `quant-decimal.ts` 已闭合金融小票据，拒绝 55 KiB 冗余）、`@luxalgo/vela`、`klinecharts`、`echarts`、`ag-grid-*`、`@finos/perspective`、`lucide-react`。

---

## 1. Stage S1（`local-201`）逐批细化执行清单

> **目标**：彻底清除全部影响实盘信任的 P0 漏洞、PIT/定量失真、本机 9.7 GiB 旧库热备隐患与前端开屏 4xx/死控件/语言黑话；预计 1 个独立 worktree 分 3 个原子提交交付。

### Batch `S1A`：后端 P0 信任止血、旧库 9.7 GiB 安全归档瘦身与运行时口径统一

1. **Wave 2 Paper 跟跑涨跌停列名修复（清零 `B1`）**
   - 修正 Wave 2 撮合柱加载逻辑：从 `equity_daily` 读取真实 Lake v2 列名 `up_limit`、`down_limit`（不再读恒空的 `limit_up`/`limit_down`）。
   - 对 `etf_daily`（无直接 `up_limit`/`down_limit` 列时）按 `pre_close * (1 ± limit_pct)` 结合 3 位小数最小价位（`0.001`）推导涨跌停边界；若 `pre_close` 或 `limit_pct` 缺失则按 A 股 ETF 默认 10%（跨境/科创/创业板按 `instrument_master.limit_pct`）显式推导并记录。
   - 端到端验证：一字涨停买单在 `ASharePaperReality` 下状态为 `deferred/blocked`，一字跌停卖单被真实阻断。
2. **`ref_dividend` 全区间冷启动与跨周末公告补拉（清零 `B2`）**
   - 修改冷启动 `ref_dividend` 摄取：不再只传单日 `target_date=full_end`，改为按年度/分批区间遍历抓取 `[full_start, full_end]` 全部除权除息记录并去重落盘。
   - 调整冷启动执行拓扑：`ref_dividend` 与 `ref_adj_factor` 必须在 `equity_daily` 复权连续性 DQ 校验前完成，向 DQ 门禁传入真实的 `dividend_ex_dates` 集合，消除除权日误隔离。
   - 修改日常 Wave 2 `ref_dividend` 抓手：窗口改为 `(last_success_date, target_date]` 全自然日扫描（或至少回溯 5 个自然日去重合并），防止周五晚/周末/长假发布的分红公告永久漏抓。
3. **旧版 `metadata.sqlite` 9.7 GiB 安全归档瘦身 CLI（解决本机实测磁盘熔断）**
   - 新增 CLI 命令 `ditto ops compact-legacy-metadata --state-root <dir> [--archive-dir <dir>] [--dry-run] [--yes]`：
     - **显式退役白名单**（严格限定为 ADR 0021 已迁入 Parquet 黄金湖的 v1 历史行情/财务/两融/质押/旧摄取日志表：`valuation_metrics`、`margin_trading`、`etf_reference_observation`、`index_weight`、`pledge_ratio`、`balance_sheet`、`cash_flow`、`income_statement`、`income_statement_receipts`、`dividend`、`corporate_actions`、`fund_holder`、`macro_indicator_data`、`provider_snapshot_raw_observations`、`provider_snapshot_observation_events`、`provider_snapshots`、`ingestion_partition_events`、`ingestion_partition_checkpoints`、`ingestion_log`）；**绝不触碰** `strategy_*`、`backtest_*`、`risk_*`、`instrument` 等现存有效表。
     - **`--dry-run` 模式**：纯只读扫描表行数、估算回收页数与字节数，输出 JSON/可读清单，零写盘。
     - **执行模式（要求显式 `--yes`）**：先检查无活跃写连接 → 对原 `metadata.sqlite` 做在线一致性备份归档至 `--archive-dir` 并写入 SHA-256 校验文件 → 校验归档完整性通过后，单事务 `DROP TABLE IF EXISTS` 白名单表 → `PRAGMA wal_checkpoint(TRUNCATE)` → `VACUUM` → `PRAGMA integrity_check` → 输出前后体积对照。
     - **安全红线**：本批次仅在临时目录夹具验收；对真实本机 `data/metadata/metadata.sqlite` 执行必须另行获得维护者明确确认。
4. **系统三库存储遥测口径统一与遗留持仓元数据回退**
   - 扩展 `SystemV2HealthResponse` / `SystemV2StatusResponse`：明晰字段 `control_db_size_bytes`（`ditto.sqlite`）与 `control_db_budget_bytes`（50 MiB），保留 `sqlite_size_bytes`/`sqlite_budget_bytes` 向后兼容，新增 `core_backup_estimated_bytes`（三库总和）与 `disk_free_bytes`，消除 `/system` 顶栏 `0.8 MiB` 与下方 `9891.5 MiB` 自相矛盾。
   - 在标的元数据查询与今日持仓投影服务中，当 Lake v2 `ditto.sqlite` 的 `instrument_master` 尚未冷启动（0 行）但历史 `trading.sqlite` 已有遗留 ID 持仓时，优先尝试从 `metadata.sqlite` 遗留 `instrument` 表只读回退解析 `ts_code`/`name`，彻底消灭无谓的 `#1000588` 裸编号与 404 风暴。
5. **零开销 `@traced` 默认开启与 `Asia/Shanghai` 时区统一（清零 `B9`）**
   - 在平台默认配置中，当 `tracing_exporter == "none"` 且未显式设置 `DITTO_TRACING_ENABLED=1` 时默认 `tracing_enabled = False`，避免分配 `TracerProvider` 拖累热路径。
   - 将 `lake_v2_runtime` 与 `ditto setup` 残留的 `date.today()` 全部替换为 `Asia/Shanghai` 时钟。
- **验收标准（`S1A`）**：
  - 新增并运行单元测试与集成测试：Wave 2 真实 Parquet 列名涨跌停拦截、`ref_dividend` 多年冷启动 + 周末公告补拉、`compact-legacy-metadata` 模拟 91 表压降体积 ≥ 90% 且核心表 100% 保留、`@traced` 默认零分配断言。
  - `uv run pytest` 定向全绿、`task check-contract`（OpenAPI 同步）全绿。

### Batch `S1B`：PIT / 因子 / 组合数学补洞与腾讯实时兜底全覆盖

1. **Factor Lab 接入因果标签 `research_labels`（清零 `B3`）**
   - 将已实现的因果前瞻标签生成器接入因子实用诊断管线。
   - `entry_price_mode="next_open"` 严格按次日开盘价与涨停价比较判定一字涨停不可买（`open[t+1] < up_limit[t+1]`），彻底移除对 `t+1` 收盘涨停标记 `_is_lu` 的前视依赖。
   - `holding_period=1` 在 `next_open` 模式下严格执行 A 股 T+1 出场（`open[t+1] → close[t+2]` 或显式标注 `T+1` 最小持仓周期），绝不产出同日开盘买、同日收盘卖的非法 T+0 收益。
2. **QDII 因果折溢价与净申赎遮罩修复（清零 `B4`）**
   - 将已由抓手按因果滞后计算完成的 `lagged_premium_rate` 与 `est_net_flow_cny` 从 `LakeQueryService._ETF_NAV_COLUMNS`（按当日净值公布日遮罩的列集）移出；`lagged_premium_rate` 与 `est_net_flow_cny` 改按各自真实的 `share_available_date` / 上期已知净值可见性门控，确保交易日 `D` 可正常读取而不被清空。
3. **Wave 2 策略组合复权代理收益（清零 `B5`）**
   - 修复 Wave 2 `_load_pivoted_daily_returns`：股票强制使用 `close * adj_factor`、ETF 强制使用 `close * fund_adj`（缺失或 `<= 0` fail-closed），确保高送转/分红除权日不再对 `inverse_vol` 与 `risk_parity` 注入 −30%~−50% 伪暴跌。
4. **腾讯实时行情兜底全链路补齐（清零 `B10` 盘中侧）**
   - 将腾讯 `ifzq` 实时报价兜底经统一 `LiveQuoteFallbackAdapter` 注入 `PreOpenCheckQueryService`、`LivePulseQueryService`、`/market/live/microstructure` 摘要降级（缺 5 档盘口时显式标 `depth_unavailable_degraded`，不伪造买一卖五）及 `SchedulerAlertEvaluators`（盘中 1R 止损突破与自选价位突破检查）。
- **验收标准（`S1B`）**：
  - `@pytest.mark.pit` 未来哨兵测试：篡改 `t+1` 午后收盘涨停不改变 `next_open` 入场集合；`h=1` 验证严格 T+1 收益；QDII `D` 日可见 `lagged_premium_rate` 但屏蔽 `D` 日未知 `unit_nav`；除权日 10 送 10 场景下 Wave 2 代理收益误差 `< 1e-6`；`eltdx` 熔断场景下盘前预检与盘中止损告警仍正常触发。
  - `task pit` 全绿。

### Batch `S1C`：前端 P0 实时信任修复、中文语言卫生、WCAG 对比度与图表避让

1. **44px 顶栏清理（清零 `F1`、`F22` 顶栏部分）**
   - 删除 `HeaderUtilityBar` 中全仓 0 消费的 4 按钮 `shell-account-switcher`（`全部 | 模型 | Paper | 手工`）及与主题切换重叠的 `偏好` 下拉按钮。
   - 顶栏右侧精简还原为 V15 四元素：`搜索标的、策略或操作 ⌘K` · `N 条警示`（实时联动系统/风控/DQ 异常数，点击直达对应处；0 异常时静默收起） · `市场时钟胶囊` · `银雾 | 纯炭` 主题分段切换。
2. **事件日历倒计时与分类全面修复（清零 `F2`）**
   - 后端日历服务缺省 `as_of_date` 改用上海当前日期（不再回落为 `start_date`）；前端 `MarketsCalendarPage` 在实时与历史两种模式下均显式传入 `asOfDate: anchorDate`。
   - 补全分类标签映射表：`cpi_ppi → 通胀 CPI/PPI`、`fomc → 美联储议息`、`lpr → LPR 报价`、`pmi → 制造业 PMI`、`share_unlock → 限售解禁`、`dividend → 分红除权`、`earnings → 财报披露`、`personal → 个人备忘`、`research → 研究计划`、`rebalance → 调仓检查`。
   - 过去日期显示 `N 天前`（中性灰），当日显示 `今天`（钢蓝高亮并在月历格加边框/圆点标记），未来日期显示 `N 天后`。
3. **开屏 404 与双红错彻底收口（清零 `F3`、`F23`）**
   - 标的页在元数据查询返回 404 时立即短路后续 `/market/chart` 与 `/risk-profile` 请求，渲染单一清晰的中文可恢复空态卡片（说明原因 + `返回上一页 (Esc)` + `前往数据初始化`），禁用失效图表控制条。
   - 深度复盘页加载时核验持久化默认策略是否存在于后端活跃/已有策略列表，失效时静默清除旧缓存并提示用户绑定，彻底消灭开屏 `404 strategy v3 not found: stock-core`。
   - TanStack Router 增加 `/settings` → `/system/settings` 的声明式重定向，消除裸 `"Not Found"` 页。
4. **语言卫生、唯一 `<h1>`、WCAG AA 对比度、Q4 避让与 `ext.` 高亮（清零 `F4`、`F10` 标签、`F20`、`F24`、`B10` 高亮）**
   - 隐藏 `CreateAccountForm` 的只读系统 UUID 输入框；持仓/归因表若无名称仅展示一次代码不重复渲染 `#id #id`；将 `no_pit_visible_index_weights`、`not_initialized`、`Blocked`、`REGIME: No conclusion`、`Scale 2 OKLCH`、`System Ops`、`System Settings` 等全部替换为专业中文表达。
   - 移除 `ShellHeader` 隐形 `sr-only <h1>`，统一全站 17 条路由有且仅有一个可见 `<h1>` 且禁止 `h1 → h4` 跳级或 `h2 > h1` 字号倒挂。
   - `globals.css` 将 `--color-foreground-muted` 映射上调至 `--text-tertiary`（确保 Mist/Carbon 全部输入占位符与弱辅助字 ≥ 4.5:1）。
   - `MacroMiniChart` 右侧端点标签实现 `minGap = 13px` 迭代分离求解器（夹紧在绘图区 `[top+8, bottom-8]` 内），彻底消除 `IC/IM/IF` 重影；在 `ditto-dsl-codemirror` 词法正则中补入 `ext.` 前缀高亮。
- **验收标准（`S1C`）**：
  - `task web-ci` 全绿（Biome 0 警告、4 向 WCAG 0 失败、Vitest 100% 通过、`web-patch >= 90%`）。
  - Playwright 实屏检查：全站 0 个 HTTP ≥400 控制台错误、`/settings` 正确跳 `/system/settings`、日历 `12-09` 显示 `N 天前`、市场 Q4 标签最小间距 `>= 13px`、全站无重复 `<h1>`。

---

## 2. Stage S2（`local-202`）逐批细化执行清单

> **目标**：完成前端无头 UI / 图标 / 统计几何 / 动态表格四大轻量底座换装，并把 V15 参照原型（95.95 分）真正的灵魂——**0 卡片全幅 `100vh` 极细线分屏 + `34px/22–28px` 瑞士光学数字字阶 + 渐进披露 + 全局时空框线**——正式植入架构底层与 6 大高频核心工作台，把 UI/UX 评分从 **54.70 拉升至 86+ / 100**。

### Batch `S2A`：前端四大轻量底座换装、V15 光学排印原语、极细线分屏基座与几何测试接缝

1. **前端核心组件底座一次性换装与构建分包更新**
   - 依赖演进（单写者同步更新 `apps/web/package.json`、`pnpm-lock.yaml` 与 `vite.config.ts` Rolldown `codeSplitting.groups`）：
     - 以 `@base-ui/react` 替换 `radix-ui`，在 `src/components/ui/` 建齐 12 个 V15 精密原语：`Button`、`SegmentedControl`、`QuantNumberField`（支持 `100` 股整手、股票 `0.01` / ETF `0.001` 步进、`Shift+↑/↓` 10 倍调节与越限琥珀态）、`Combobox`（承接 `⌘K` 与标的联想，确保活动项自动滚入视口与严格焦点环，并在 `useInstrumentSearchOptions` 中将种子 ID 向主表解析真实名称以消除 `#id` 占位，`local-206` B10）、`DittoCheckbox`（`14×14px`、`2px` 圆角、`1px` `--border-strong`）、`DittoDateInput`（强制 `YYYY-MM-DD`）、`Popover`、`Menu`、`Tooltip`（共享延迟组，独立 `Positioner` 逃逸 `overflow: hidden`）、`Dialog`、`Drawer`、`Tabs`。
     - 引入 `@phosphor-icons/react`，封装受控 `<DittoIcon />` 静态白名单（`16px Regular` 常规、`13–14px Bold` 紧凑防断线、`Fill` 激活态）+ 12 枚 `16×16` / `18×18` 整数 `viewBox` 专有量化 SVG（修复 `domain-icon.tsx` `20→18px` 亚像素缩放，全面替换 UI 控件内的裸 Unicode `▾/↗/←/→/○/◇/●`）。
     - 引入 `d3-scale` + `d3-shape` + `d3-array` + `d3-hierarchy` 构建 `src/components/data/vis-primitives/`（统一比例尺、零轴对齐、将三份末端标签防碰撞求解器 `right-end-labels.ts` / `collision-price-labels-overlay.ts` / `spreadEndLabels` 合一为单一共享纯函数 `local-206` B8，以及 `<rect>` 原生键盘漫游焦点），并新增零依赖 `src/lib/quant-decimal.ts` 定点十进制算术工具（消除前端 `◇ 试算` IEEE-754 浮点尾差）。
     - 将 `<DittoTable>` 内部状态与定高 `540px` 虚拟化重构至 `@tanstack/react-table` + `@tanstack/react-virtual`（`ResizeObserver` 动态行高测量、强制 `nullsLast` 确定性多列排序、首列粘性阴影与列宽持久化，完整保留 `J/K + Space + Enter` 与 `sessionStorage` 原行恢复），并封装 **4 大同列共尺度表格微原语**（`ZeroAxisContributionBar`、`RankTrajectoryCell`、`StopDistanceBullet`、`ShareConservationBar`）。
   - 修复 `apps/web/index.html` 首屏水合脚本遗漏 `ultra-compact`（`28px`）分支导致的首次绘制行高跳变；将 `@fontsource/geist-mono` 3 个静态权重收敛为单可变 `@fontsource-variable/geist-mono` 并在 `index.html` 预加载主 Latin WOFF2；升级 `QueryProvider` 分层 `staleTime`（历史 `QueryClock` 与收盘 PIT 查询长缓存 + 确定性失效，盘中 ephemeral 仅开盘轮询，并在顶栏健康胶囊透出 `dataUpdatedAt`「上次核对时间」及标的页 `isError && data` 陈旧提示，`local-206` B11）。
2. **V15 光学数字排印系统重建（精准对齐 `v15/tokens.css` & `ui.css`）**
   - 建立并统一启用以下 5 个语义排印类（严禁各页面散写 `text-sm`/`text-xs` 压扁层级），并实施**数字字体光学分流**：
     - `.ditto-figure`（主数字）：`font-family: var(--font-heading)`（Tabular Sans，非全宽等宽）、`font-size: 34px`（`2.125rem`）、`font-weight: 600`、`line-height: 1.02`、`letter-spacing: -0.028em`（仅限 ≥22px 数字展示位）、`font-variant-numeric: tabular-nums lining-nums`；内部 `.num-currency` `0.54em` (`font-weight: 500`, `vertical-align: 0.12em`, `color: var(--text-tertiary)`)、`.num-decimal` `0.56em` (`font-weight: 400`, `color: var(--text-tertiary)`)。
     - `.ditto-figure-md`（次级大数，如 `¥1,316,840.00` / `¥62,482`）：`24px–26px`、同退让比例。
     - `.ditto-verdict`（页面结论标题）：`22px–28px`、`font-weight: 600`、`line-height: 1.22`、`letter-spacing: -0.015em`。
     - `.ditto-sec-title`（区块标题）：`14.5px`、`font-weight: 600`；密集表格金额/百分比列使用 `Inter`/`Geist Sans` `500` + `tabular-nums lining-nums`（节省 ~20% 横向列宽且小数点严格对齐，与 `400` 字重中文简称达成光学平衡）；`Geist Mono`（`tabular-nums slashed-zero`）专用于 6 位证券代码、时间戳、DSL 公式、快照哈希与整手输入；次级元数据 `12px`。
   - 修正 Tailwind `@theme` 映射（不再把 `--text-2xl` 压扁到 `20px`），并精细调整 `design-system-compliance.test.ts` 负字距规则：仅允许 `globals.css` 内 `>= 22px` 的 `.ditto-figure`/`.ditto-figure-md`/`.ditto-verdict` 使用光学负字距，继续严禁 `< 20px` 正文与组件使用负字距。
3. **全幅 `100vh` 极细线分屏组件家族、全局时空框线与大屏三栏适配**
   - 抽离零圆角/零外边距结构原语：
     - `WorkspaceSplitLayout`：`grid h-full min-h-0 overflow-hidden`，左主面 `bg-(--surface-panel-base) overflow-y-auto`，右副面 `bg-(--surface-canvas) border-l border-(--border-subtle) overflow-y-auto`；在 `1366–1600px` 严守二栏（`Space` 呼出联动 K 线时原地 `55/45` 替换右检视栏，零三栏挤压），在 `>= 1800px / 4K` 支持可选钉住**三栏主从台（`42% 主表 │ 36% 联动 K 线 │ 22% 检视核对单`）**；获焦分屏面板顶部点亮 `1px` `--brand-accent` 焦点域线并在 `28px` 状态栏实时提示当前面板可用快捷键。
     - **全局历史视界物理框线（Temporal Framing）**：当 `QueryClock != latest` 或处于独立盲测态时，`44px` 顶栏下沿自动渲染 `2px` `--temporal-historical-rule` 琥珀视界线与紧凑只读锁定条（`⏱ 历史视界：YYYY-MM-DD 收盘可见 · 账本只读 [回到最新 ⇧⌘0]`）。
     - `HairlineBand` & `HairlineBandCell`、`AlertRibbon`、`FilterDrawerTrigger`。
4. **Carbon 纯炭三阶黑曜石校准、工艺守护门与 Vitest Browser 几何测试工程**
   - 校准 `[data-theme="carbon"]` 中性表面至更净的黑曜石梯级（参照 V15 `#0d0d0f / #121214 / #17171a`：`chrome L≈0.155 / canvas L≈0.180 / panel L≈0.205, C≤0.003`），运行 `pnpm run audit:tokens:contrast` 确保 1,020+ 四向 WCAG AA 0 失败。
   - 更新 `apps/web/scripts/` 工艺检查脚本：新增静态扫描阻断 `nested-card-pattern`（`features/` 页面内禁止卡片嵌套圆角卡片与 `max-w-* mx-auto` 居中套盒）与 UI 控件裸 Unicode 箭头扫描；在 `vitest.config.ts` 新增基于现有 Playwright Chromium 的 `browser-ui` 几何组件测试工程（实测虚拟滚动动态行高、`Positioner` 边界翻转与 SVG/Canvas 坐标命中）。
- **验收标准（`S2A`）**：`pnpm run build:tokens:check` + `audit:tokens` + `task web-build`（首屏 JS `<= 300 KiB` gz、字体 `<= 300 KiB`）+ `task web-ci`（含 `browser-ui` 几何套件）全绿。

### Batch `S2B`：三大交易核心页 V15 像素级重构（`/` · `/portfolio/signals` · `/portfolio/risk`）

1. **今日驾驶舱 `/`（逐像素对照 `1366-mist-view-today.png` & `1366-carbon-view-today.png`）**
   - 外壳内采用 `WorkspaceSplitLayout(rightWidth="300px")`：
     - **左主工作面（`--surface-panel-base`）**：
       1. `HairlineBand`（`min-h-[102px]`，4 格：`1.25fr 1.15fr 1fr 0.7fr`）：格 1「今日估算浮动盈亏 · 口径/账户」+ `34px .ditto-figure` + 涨跌% 与基准对照；格 2「账户总权益」+ `26px .ditto-figure-md` + 可用现金与占比；格 3「组合 1R 止损敞口」+ `26px .ditto-figure-md` + 占净资产与最高行业占比；格 4 两个紧凑文字链接（`查看 N 条待办` → `/portfolio/signals`、`资金核对` → `/portfolio/accounts`）。
       2. 条件式 `AlertRibbon`（`min-h-[76px]`，仅当存在最高优先级退出/止损/超预算冲突时渲染）：`20px .ditto-verdict` 单句结论（如 `XX 跌出缓冲带，距止损 2.7%`）+ 副行持仓/事件要点 + 右侧唯一深色主按钮（`核对退出信号 →`）。
       3. 持仓主表区：表头左侧 `实盘/模拟持仓 (N 只)`，右侧 3 态紧凑分段 `按风险优先 | 按盈亏贡献 | 快览 (Space)`（排序与视图同步至 URL `validateSearch`）；5 列数据（`标的 + 冲突徽标` | `现价 / 涨跌` | `今日盈亏贡献 + ZeroAxisContributionBar 共用零轴贡献条` | `市值 / 仓位%` | `距止损 + StopDistanceBullet 子弹尺`），盘中实时参考价静默附 `盘中 HH:mm · 非PIT` 标签（早盘 `09:15–09:29` 自动提示竞价异动，休市与历史 `QueryClock` 零轮询），严格支持 `J/K` 上下切换、`Space` 原地 `55/45` 替换右栏快览（`>= 1800px` 可钉住三栏同屏）、`Enter` 跳转看图；1366×768 内不发生底部截断。
     - **右副栏（`300px`, `--surface-canvas`）**：顶部 3 个 `hair-b` 极细线分区——`风险提醒`（带 `核对 →`）· `待复查的研究`（恢复上次因子/策略观察月，带 `查看反证月份 →`）· `近期持仓事件`（未来 14 天分红/解禁/议息，带 `日历 →`）；底部 `mt-auto hair-t` 锚定波次状态条（`Wave X 已完 · 下次 HH:MM` + `运维` 链接）。
2. **次日信号 `/portfolio/signals`（逐像素对照 `1366-mist-view-signals.png` & `1366-carbon-view-signals.png`）**
   - 彻底删除 `62/38 48/52 59/41` 按钮与冗余 4 零 KPI 卡行。
   - 顶部紧凑标题栏（`h-[48px]` 极细线底边）：左侧 `次日信号`（`20px`）+ 单行计数摘要 `待复核 X · 已录 Y · 否决 Z` + 账户/日期/策略紧凑选择器（早盘 `09:15–09:29` 自动浮现 `竞价跳空/撤单异常 (N)` 快捷过滤胶囊，不改变页面骨架位置）；右侧 `浏览 | 核对 | 批量` 三态任务模式 `SegmentedControl`（接入 URL `validateSearch`）+ `导出指令篮子 ▾` `@base-ui/react` Menu（合并 QMT/PTrade/同花顺/东财导出）。
   - 主体区域：
     - **有信号且 `核对` 模式**：`WorkspaceSplitLayout(left="48fr", right="52fr")`（`>= 1800px` 可钉住 `左队列 │ 中联动 K 线（支持拖拽 ◇ 试算线） │ 右核对单` 三栏）——左栏高密度信号表（`DittoCheckbox` · `标的/实盘→目标 + ShareConservationBar 股数守恒条` · `建议徽标` · `现价/跳空 ATR`）；右栏为聚焦标的完整核对单（`标的名 + 方向 + 看图` → 三栏对照表 `原计划 | 同价原量 | 当前试算 | 较原计划 | 本次调整`（全部试算经 `quant-decimal.ts` 定点十进制运算，零浮点尾差）→ 单行风控约束条 `单票 X% / 1% · 行业 Y% / 30%` → 唯一深色主 CTA `试算缩至 N 股` + `查看单笔对组合的影响` → `QuantNumberField` 分笔整手/价位输入 + `DittoCheckbox` 勾选确认/`否决计划 (V)`/`登记买入 N 股` → 默认折叠的 `竞价与盘口` 手风琴）。
     - **`浏览` 模式**：全幅宽表展示全列与 `J/K + Space` 速览。
     - **`批量` 模式**：左侧支持多选，右侧呈现批量组合试算与统一指令篮子导出。
     - **空队列态**：全幅居中空态提示 + 可选展开的独立 `1R` 试算器，绝不保留右侧 38% 空白断崖。
   - 组合域二级导航 `次日信号` 挂接实时待复核数字徽标（`> 0` 时显示）。
3. **组合风险 `/portfolio/risk`（逐像素对照 `1366-mist-view-risk.png`）**
   - 彻底拆除 20 张嵌套卡片，重构为 `WorkspaceSplitLayout(left="62fr", right="38fr")`：
     - **左主栏（`--surface-panel-base`）**：
       1. 顶部 `48px` 极细线头：`组合风险与增量约束`（`20px`）+ 情景分段切换（`当前实盘` | 已保存/待核对试算情景，同步至 URL `validateSearch`）+ `高级尾险与情景试算 ▾` 抽屉触发器（收纳原 7 字段按需协方差 VaR 重算表单、**120 日 Cornish-Fisher / 99% CVaR 肥尾收益分布直方图**及尾险明细，默认收起不占首屏）。
       2. 4 行紧凑约束核对表（`申万一级最高行业暴露`、`可用现金储备`、`最高单笔风险`、`120 日情景 95% VaR / CVaR`：四列 `● 当前 | ◇ 情景 | 约束 | 结论`，样本为 0 时该行清晰显示 `样本不足 (0/120 日)` 而不铺 6 个空卡）。
       3. `行业暴露标尺 (0% – 50%)`：5–8 条水平标尺条（叠加原有占用、新增试算、超限琥珀段与 `30%` 垂直上限刻度线，右侧附百分比与 `10% ADV` 退清天数；支持点击展开某行业持仓构成）。
       4. 底部 3 格 `HairlineBand` 压力条（`压力 · 沪深300 −5%` | `压力 · 主仓行业 −10%` | `外盘跌 + 黄金 +3%`）。
     - **右副栏（`--surface-canvas`）**：3 个极细线分区——`相关性最高的三组 (120 日)` · `持仓两两相关性矩阵`（纯发散色阶矩阵，去掉 `Scale 2 OKLCH` 开发黑话）· `激活因子健康`（清晰展示 `有效样本 / 252` 与状态）。
- **验收标准（`S2B`）**：
  - 3 页在 `1366×768` Mist & Carbon 实屏满足：`nested_cards == 0`、`double_scroll == 0`、`scroll_ratio <= 1.15`、主数字 `>= 28px`、`above_fold_controls <= 36`，与 `1366-mist-view-{today,signals,risk}.png` 视觉骨架一致。

### Batch `S2C`：三大研究与复盘页 V15 像素级重构（`/portfolio/review` · `/research/factors` · `/markets/screener`）

1. **深度复盘 `/portfolio/review`（逐像素对照 `1366-mist-view-review.png`）**
   - 顶部结论头（极细线底边）：
     - 左侧：`28px .ditto-verdict` 结论大标题（有完整三轨对照时直出 `本期盈利 +X.XX%，领先/落后模型 Y.YY 个百分点`；无三轨时直出 `本期扣费后投资收益 ±X.XX%（±¥N）`）+ 1 行核心归因摘要 + 防折行（`whitespace-nowrap`）的 `日期区间 · 实盘收益 · 外部净入金（绩效中性）`。
     - 右侧：账户/周期/三轨对照紧凑选择器（唯一入口，删掉瀑布空态卡内重复下拉框）+ V15 4-Tab 分段 `三账户归因 | 日内成本 TCA | 纪律标签 | 独立盲测` + 唯一 `导出 ▾` 下拉菜单（整合周期复盘报告 MD / 原始 MD / CSV / PNG）。
   - 主体采用 `WorkspaceSplitLayout(left="58fr", right="42fr")` 按 4-Tab（接入 URL `validateSearch`）互斥呈现单屏内容（告别 2.63× 堆叠）：
     - `三账户归因`：左栏基于 `d3-scale` 几何层渲染的 **8 步闭合执行 Alpha 瀑布**（每个 `<rect>` 自身即为点击命中区与单一停靠点 `roving tabindex` 键盘 `←/→` 焦点，根治正负柱错选与中文轴重叠；底部单行算术对平公式 + Brinson/风格归因轻量切换）+ 核账恒等式折叠条；右栏选中归因柱的逐笔成交证据卡片（带 `ZeroAxisContributionBar`、`回看 MM-DD` 与 `下周复查` 提示 + `独立样本盲测` 按钮）。
     - `日内成本 TCA`：左栏 5 时段执行质量与滑点/VWAP 对比表；右栏基于 `d3-scale` 非时间轴原语渲染的 **T+0 5m MAE/MFE 盘中偏移散点图**（横轴 `MAE %`、纵轴 `MFE %`、按 `1R` 着色）与极端滑点个案证据。
     - `纪律标签`：左栏 PA/ICT/威科夫行为标签胜率与 1R 期望矩阵；右栏按标签过滤的成交回放清单。
     - `独立盲测`：直入反偷看盲测训练营列表与全画布入口（自动点亮顶栏下沿 `2px` `--temporal-historical-rule` 琥珀视界线并隐藏实时时钟/告警）。
2. **因子实验室 `/research/factors`（逐像素对照 `1366-mist-view-factors.png`）**
   - 顶部紧凑 `56px` 公式与操作条（极细线底边）：左侧 `因子实验室` + 当前单行可展开表达式胶囊（点击/聚焦展开完整懒加载 CodeMirror 6 多行编辑器，含字段 PIT `available_at` 补全徽标、`ext.*` 外部信号高亮与经典配方速选）+ 资产池/区间摘要；右侧 3 个 `@base-ui/react` Popover/Drawer 紧凑胶囊触发器——`字典与因子库`（合并原 `收起字段字典` + `因子库/外部信号` + `因子库浏览` 三个重复入口）、`掩码(N) · 预处理`（收纳原 18 个掩码与预处理芯片 + `QuantNumberField` 次新/ADV 输入）、`全部急跌月 X/Y` 验证范围标 + 唯一深色主按钮 `转为新策略草稿`。
   - 下方 `WorkspaceSplitLayout(left="62fr", right="38fr")` 占满剩余 ≥ 85% 高度（观察月份与研究问题同步至 URL `validateSearch`，保证 `⌘K → Esc` 无损恢复原月焦点）：
     - **左主栏**：上方 `分组净值 · Q1 至 Q5`（带费后超额与等权基准）；下方 50/50 并排基于 `d3-scale` 渲染的 `月度 Rank IC`（键盘 `←/→` 单停靠点选月聚焦）与 `持有期衰减` 柱图（含 Newey-West 误差线）。进入页面自动恢复上次已评估结果（或无记录时一键运行默认配方），告别空框。
     - **右副栏（`--surface-canvas`）**：`选择研究问题`（全期 / 急跌失效 / Q4-Q5 倒挂 / Top-2 收益集中度）· `环境高亮` 4 格（扩张/震荡/急跌/复苏月均 IC）· `已证伪假设归档`（防重复研究）。
3. **选股器 `/markets/screener`（逐像素对照 `1366-mist-view-screener.png`）**
   - 顶部紧凑 `48px` 控制条：`选股器`（`20px`）+ `全部 | 新增 | 退出` 分段 + 方案选择器 + `编辑筛选条件 (N) ▾` 抽屉触发按钮 + `保存方案` / `另存为策略`。原 Block 1 + Block 2 表单完全移入按需打开的抽屉/面板（默认收起，全部复选框采用 `DittoCheckbox`）。
   - 下方 `WorkspaceSplitLayout(rightWidth="340px")`：
     - **左主栏**：全幅高密度排名穿越表（`标的与行业 | 变化 | 排名变化 | 排名轨迹（○前 → ●今 │ 越右越前） | 主打分因子 | 决定性条件`——采用升级版 `RankTrajectoryCell`，右侧 `Top K1` 入选区铺 4% 钢蓝底纹、`○ → ●` 采用渐粗方向楔形线消除 V15 复评方向歧义），列预设切换（默认/动量/估值/流动性）收纳为紧凑分段并通过 TanStack Router `validateSearch` 同步筛选/模式状态，支持 `J/K` 移动与 `Space` 快览。
     - **右副栏（`340px`, `--surface-canvas`）**：聚焦标的详情检视器（名称/代码/行业/当前状态 + 历史排名轨迹 `#14 → #10 → #1` + 各过滤/打分条件逐项命中情况 + `保存观察` / `打开图表` 主副按钮）。
- **验收标准（`S2C`）**：
  - 3 页在 `1366×768` Mist & Carbon 实屏满足：`nested_cards == 0`、`double_scroll == 0`、`scroll_ratio <= 1.20`；因子实验室首屏控件 `<= 32` 且首屏图表区占比 `>= 65%`；选股器表格首行 `y <= 145px` 且右检视栏实时随 `J/K` 联动；复盘页仅 1 个导出菜单且 4-Tab 互斥无长滚动。

---

## 3. Stage S3（`local-203`）逐批细化执行清单

> **目标**：把剩余全部 11 个工作台路由统一升级到 V15 零卡片 100vh 工艺标准，落地 `ChartCockpit`（Lightweight Charts `5.3+`）直接操纵画布/双游标/`1+2` 多图布局与非时间轴容量图，并建立覆盖全部 17 条路由的刚性视觉、真实几何与 DOM 自动化回归门，使 UI/UX 站上 **96+ / 100（Nielsen 36+ / 40）**。

### Batch `S3A`：市场与看图域全对齐（`/markets` · `/markets/watchlist` · `/instruments/$id` · `/markets/calendar`）

1. **市场全景 `/markets`（对照 `1366-mist-view-markets.png`）**
   - 默认视角重构为 V15 一屏总览（无外框嵌套卡）：
     - 顶段 `HairlineBand`（`100px`）：左半宽 `22px .ditto-verdict` 市场宽度结论（如 `市场宽度 68.4%，高于策略门槛 23.4 个百分点` + 持仓行业关联提示），右 3 格 `CSI300 股债 ERP` · `中美 10Y 利差` · `策略环境匹配度`。
     - 中段 `58fr / 42fr` 极细线分栏：左 `跨资产归一走势（基期=100）` + 单点铜金比条 + 同窗阶段条；右 `核心 ETF 轮动` 精简表（标的 · 20 日斜率 R² · 份额净流 · 折溢价，右上 `混合自选 →`）。
     - 底段全幅 `申万一级行业 10 日动量扩散` 热力矩阵（带领涨成分与“我的持仓关联”列，点击行业带条件跳选股器）。
   - 保留原有 `宏观四象限深度`、`申万树图下钻`、`完整 ETF 矩阵` 作为顶栏右侧紧凑视图切换（`全景 | 四象限 | 行业树图 | ETF 矩阵`），全部状态标签 100% 中文。
2. **混合自选 `/markets/watchlist`（对照 `1366-mist-view-watchlist.png`）**
   - 彻底删除右侧 300px 静态 SQLite 文档说明与底部常驻截断表单。
   - 采用 `WorkspaceSplitLayout(rightWidth="340px")`：左栏为全幅混合自选表（支持最新日/共同交易日切换、QDII `T+1` 标记、`StopDistanceBullet` 距止损尺、`ShareConservationBar` 计划进度条、`+ 添加自选` `Combobox` 快捷搜索）；右栏为聚焦标的交互检视器——展示可视化 `PriceRuler`（止损—入场—现价—目标标尺）、关注依据、失效条件、`编辑次日计划` 抽屉触发钮与 `核对计划 | 看最新 5 分钟图` 入口。
3. **标的看图 `/instruments/$id`（对照 `1366-mist-view-chart.png` + 清零 `B10` 基准叠加 + `ChartCockpit` LWC 5.3+ 量化交互升级）**
   - 将原 5 层工具栏（~190px / 31 控件）压缩为 **2 行紧凑栏（合计 ≤ 80px）**，周期/视角/对比状态接入 TanStack Router `validateSearch`：
     - 第 1 行（`44px`）：标的名 + 代码 + 现价/涨跌% + 候选/计划双时态切换胶囊（`12-16 候选 | 12-15 计划`）+ 轻量视图切换（`K 线 | 资金流 | 财务/事件`）+ 多图布局切换（`单图 | 双屏 | 1+2 主从 | 2×2`，附显式 `[◉ 时间] [○ 标的] [○ 区间]` 同步胶囊）+ 退出专注/返回栈。
     - 第 2 行（`36px`）：5 周期分段（`周线 日线 60m 15m 5m`）| 核心三键（`计划线` · `VWAP` · `VPOC`）| `叠加基准 ▾`（真实接通 `ChartCockpit.comparisonSeries`，支持沪深 300 / 中证 500 / 中证 1000 / 任意对比标的归一叠加）| `指标 (N) ▾`（收纳 MA/DON/MACD/RSI/ATR/Swing/FVG/RVOL/主力净流 9 项）| `区间与复权 ▾`（收纳前/后/不复权 + 起止日期）| `画线 ▾`（趋势线/水平线/通道按 `instrument_id` 持久化至本地存储）| `专注 (F)`。
   - **`ChartCockpit` 四项量化画布进化**：① 右侧 `17%–25%` **决策留白槽（Decision Margin）** 配合折线引线接管默认 Y 轴杂乱 `lastValueVisible`；② A 股分时 `09:30/13:00` 休市接缝微虚线、停牌空槽（禁伪连线）与距涨跌停 `2.5%` 内天花板/地板线；③ **图上直接拖拽 `◇` 试算止损/入场线**（吸附 `0.01/0.001` 价位，60fps 联动 `1R` 股数与风险占比）；④ **双游标机制**（鼠标悬停临时读数 vs `Click` 钉住锚点日期 `📌 MM-DD` 锁定右栏证据并实时测算悬停区间 `Δ` 收益/超额）。
   - 右侧保留紧凑 `280px` 盘口/计划/同列表速切栏，专注模式一键隐藏释放全幅画布。
4. **事件日历 `/markets/calendar`（对照 `1366-mist-view-calendar.png`）**
   - 重构为 `WorkspaceSplitLayout(left="62fr", right="38fr")`：顶部 `44px` 栏（月份切换 · 分类筛选 `全部 | 持仓相关 | 宏观 | 分红 | 解禁 | 个人` · `+ 新增个人事件` 抽屉钮）；左栏完整月历网格（高亮今天 + 紧凑 2–4 字中文短事件胶囊）；右栏展示当前选中日或全部即将到来事件的明细清单与持仓退出联动进度，零截断。
- **验收标准（`S3A`）**：4 页均无嵌套卡片与底部截断；`/instruments/$id` 工具栏高度 `<= 88px` 且真实渲染基准对比曲线与刷新后保留画线；`/markets/watchlist` 右栏渲染真实 `PriceRuler`。

### Batch `S3B`：研究与账本域全对齐（`/research/backtests` · `/portfolio/accounts` · `/research/strategies` 与子导航对齐）

1. **回测记录 `/research/backtests`（对照 `1366-mist-view-backtests.png`）**
   - **后端轻量向后兼容契约扩展**：在 `RunResponse` 增补可选摘要字段 `strategy_name`、`start_date`、`end_date`、`annual_return_pct`、`sharpe_ratio`、`max_drawdown_pct`、`annual_turnover_pct`、`total_cost_bps`（由回测报告与策略目录投影填充），完整走完 OpenAPI 与 Web 生成类型管线。
   - **前端重构**：全面中文化（告别 `Backtest Runs`/`Current step`），采用 `WorkspaceSplitLayout(left="62fr", right="38fr")`——左上为绩效对比表（选框 · `策略版本` · `引擎 Track1/2` · `可比区间` · `年化/夏普/最大回撤` · `换手/成本` · 紧凑状态），左下为勾选 2 条及以上运行时原地联动展示的**双缩放净值对比图（全期 + 局部窗口，支持 `Click` 锁定分歧锚点日测算区间 `Δ`）**，单运行详情内采用 `d3-scale` 非时间轴原语准确渲染 **AUM 资金容量衰减曲线**；右栏展示单选运行的中文核心摘要或双选运行的**首分歧日期 + 后 5 日归因 + 四项成本对照**。
2. **三账户账本 `/portfolio/accounts`（对照 `1366-mist-view-accounts.png`）**
   - 废除 `max-w-5xl` 居中 SaaS 卡片、3 张巨型多行切换卡片、静态“边界确认”框与默认空 Manual 误落位。
   - 顶部紧凑头部（极细线底边）：左侧 `34px .ditto-figure` 当前账户总权益 + 近 1 年 TWR 与可用现金占比；右侧紧凑 3 态分段 `Model 目标 | Paper 模拟 | Manual 实盘`（+ `全部实盘汇总` 开关，初始化默认选中首个有数据的真实账户）+ `快照对账` / `导入交割单` 抽屉触发钮。
   - 下方 `WorkspaceSplitLayout(rightWidth="348px")`：左主栏上方三账户锁色 TWR 曲线（Model 矿蓝 / Paper 灰紫 / Manual 暖铜），下方 `当前持仓 | 成交与现金流水 | 调仓记录` 紧凑 Tab 表（账户类型与子 Tab 同步至 URL `validateSearch`）；右副栏（`--surface-canvas`）常驻 V15 6 字段实盘登记单（方向/标的 `Combobox` / `QuantNumberField` 整手数量 / `QuantNumberField` 价格 / 时刻 / 费用，经 `quant-decimal.ts` 定点校验 + 草稿按账户严格隔离 + 提交回执）；无手工账户时在右栏提供简洁内联开户（零可见 UUID）。
3. **策略库、策略工作室与五域子导航对齐**
   - 清理 `/research/strategies` 及策略工作室（含多策略组合面板）内的嵌套圆角卡片，统一接入 `WorkspaceSplitLayout` 与 `.ditto-verdict` / `.ditto-figure-md` 字阶。
   - 对齐 `DOMAINS` 二级导航标签与顺序至 V15 规范（不改变 17 条生产路由总数）：
     - 市场域：`市场全景 | 选股器 | 混合自选 | 标的看图（直达最近/默认标的） | 事件日历`
     - 研究域：`因子实验室 | 策略库 | 策略工作室 | 回测记录`
     - 组合域：`次日信号 [N] | 三账户账本 | 组合风险 | 深度复盘`
     - 系统域：`数据与调度 | 偏好设置`
- **验收标准（`S3B`）**：`task check-contract` 全绿；回测列表实屏 0 英文表头、0 哈希截断、真实显示年化/夏普/回撤；账户页默认落位有数据账户、0 静态免责盒与 0 UUID 框。

### Batch `S3C`：系统运维、偏好设置与 17 路由像素级自动化视觉守护门

1. **数据与调度 `/system`（对照 `1366-mist-view-system.png`）**
   - 彻底消灭 `6017px (7.83×)` 纵滚、嵌套双滚动条、26 卡/16 嵌套与 67 徽章倾泻。
   - 顶部简洁二级 Tab：`运行总览 | 27 表水位 (→29) | DQ 隔离 | 漂移日志` + 右侧紧凑动作条（`体检` · `立即热备` · `一键初始化` · `应急切源`）。
   - 默认 `运行总览` Tab 采用 `WorkspaceSplitLayout(left="58fr", right="42fr")` 全一屏（`scroll_ratio <= 1.15`）：
     - **左栏**：`22px .ditto-verdict` 业务就绪人话结论（如 `可看盘，也可核对信号` 或 `数据湖尚未初始化，点击右侧一键拉取`）+ 5 业务用途单行紧凑状态条（`看盘 · 选股 · 因子 · 信号 · 复盘`，按钮文案统一，彻底移除 15 行 snake_case 枚举列表）+ 水平 4 波次时间轴（`08:45 · 17:30 · 20:15 · 22:15`）+ 4 行波次表。
     - **右栏（`--surface-canvas`）**：当前选中波次详情 + **清晰 ADR 0024 三库存储与热备回执**（分别列出 `workstation.sqlite`、`reference.sqlite`、`lake_catalog.sqlite` 真实体积与最近热备归档状态）+ 日内主/备行情源与缓存占用（含 `清理过期缓存`）。
2. **偏好设置 `/system/settings`（对照 `1366-mist-view-settings.png`）**
   - 重构为 `WorkspaceSplitLayout(left="50fr", right="50fr")`：
     - **左栏**：主题（`冰川银雾 / 纯炭`）、市场配色（`中国红涨绿跌 / 国际绿涨红跌`）、信息密度（`超紧凑 28px / 紧凑 35px / 标准 42px / 舒展 50px`）、默认首页账户；下方将 7 行×3 开关的告警规则矩阵与测试通知收进默认折叠的手风琴（`告警通道与规则偏好 (7) ▾`）及开发诊断入口（`设计令牌规范 ↗`），零底部截断。
     - **右栏（`--surface-canvas`）**：常驻实时活体预览（`+¥8,530.00` `34px` 主数字样板 + 随密度档位实时变行高的 5 行持仓预览表 + 停牌/近零缺口/超限临界态样板），切主题/切密度/切配色即时所见即所得。
3. **全站 API 中文报错收口（`B7`）、17 路由清单单源化（`B9`）与全 17 路由真实 React 视觉工艺回归门禁**
   - 将全站剩余约 30 处直接渲染 `String(error)` / `error.message` 英文原文的页面统一接入 `describeApiError` / `apiErrorDetail`（`lib/api-error-text.ts`）加中文兜底（`local-206` B7）；将 `audit-route-coverage.mjs`、`n3-v15-decision-workbench.spec.ts` 与 `-heading-structure.test.tsx` 三处独立维护的 17 路由清单收敛至单一权威路由清单模块（`local-206` B9）。
   - 升级 `tests/system/v15-visual-craft.spec.ts` 为覆盖全部 **17 条权威生产路由** 的刚性守护套件（`1366×768` Mist & Carbon）：
     - **运行态零容忍**：0 `console.error`、0 `pageerror`、0 HTTP ≥ 400。
     - **零卡片套娃与零双滚**：`<main>` 内嵌套圆角边框容器 `== 0`；嵌套双垂直滚动容器 `== 0`；水平溢出 `== 0`。
     - **排版与语义**：每页可见 `<h1>` 数量 `== 1`、无 `h1 → h4` 跳级、无 `h2 > h1` 字号倒挂；含主数字页面最大数字字号 `>= 28px`；核心 8 大高频工作台有效高度 `<= 1.25× 视口`。
     - **对比度、控件与语言卫生**：4 向 `@axe-core/playwright` 0 serious/critical；UI 交互控件内 **0 裸 Unicode 箭头/几何符号**（统一 `<DittoIcon />` 与 12 枚像素对齐专有 SVG）、**0 原生亮蓝复选框与美式日期框**；`QueryClock != latest` 时顶栏下沿 `2px` `--temporal-historical-rule` 琥珀视界线可见；`ultra-compact`（28px）刷新首帧 0 行高跳变；扫描可见文本禁止出现 `Backtest Runs`、`System Ops`、`System Settings`、`Scale 2 OKLCH`、`no_pit_visible_`、UUID 模式或重复 `#\d+ #\d+`。
     - **可选本地 CI 脚本接入**：提供 `pnpm --dir apps/web run audit:v15:live` 复验脚本输出与 V15 原型同口径的 DOM 指标对照表。
- **验收标准（`S3C`）**：`task web-ci`（含 `browser-ui` 真实几何组件测试）+ `task test-system` 全通道绿灯；同步刷新 `apps/web/DESIGN.md` 与 `apps/web/PRODUCT.md`（写入 `@base-ui/react`、`@phosphor-icons/react` `<DittoIcon />`、`@tanstack/react-table`+`virtual`、`d3-scale` 统计几何层、Tabular Sans/Geist Mono 光学分流及 `1+2` 多图规范）；复跑 Impeccable 双路评估确认 UI/UX 六维达 **96+ / 100**、Nielsen **36+ / 40**、Impeccable URL 扫描真缺陷为 **0**。

---

## 4. Stage S4（`local-204`）逐批细化执行清单

> **目标**：补齐共享策略决策核心、真联合资金池 Track 2 轧差回测、Web 批量冷启动与 29 表多资产数据湖（在 `local-217` 27 张单域表基础上新增 `cb_bars_daily` + `rate_repo_gc001_daily`），将后端与量化平台推升至 **93+ / 100**。排在 `local-212..215` + `local-217` 收官后实施。

### Batch `S4A`：共享 `StrategyDecisionCore`、配股事件与真宏观 Regime 滤网

1. **落地单一权威 `StrategyDecisionCore`**
   - 在 `packages/strategy`（或 `packages/portfolio` 无循环依赖位置，严守 `tach.toml`）建立纯函数、零 I/O 的 `StrategyDecisionCore`：
     - **权重后处理统一管线**：输入原始目标权重 + `AllocationRebalanceBlock` + 行业映射 → 确定性执行（1）`min_weight` 过滤、（2）`max_single_weight` 迭代裁剪并将余量按策略配置再分配至未触顶合格标的或留现金、（3）`max_industry_weight` 申万一级行业裁剪、（4）`cash_target` 资金边界守恒。
     - **滚动风险平价窗口统一**：严格对齐 60 个交易日（`.tail(60)`）因果协方差，消除 Wave 2 漏裁窗漂移。
     - **费率与板块规则统一**：根据 `spec.execution` + 历史分段印花税/过户费时间表 + 真实板块（`MAIN`/`CHINEXT`/`STAR`/`BSE`/`ETF`）输出权威交易成本与涨跌停幅度，移除 Paper 自动跟跑硬编码费率与简化 `star/main` 分支。
   - Track 1 向量化引擎、Track 2 事件回测适配层、Wave 2 日终信号与 Paper 自动跟跑四处统一切入 `StrategyDecisionCore`。
   - **执行计划器边界收敛（并入 `local-155` & `local-150`）**：`target_diff.py` 对包含 T+0 在内的所有品种统一按早盘可用数量 `available_quantity` 限制计划卖出并显式递延未成交隔夜买单余量（消除 `NoShortSellCheck` 盘前整笔误拒）；支持可选最小调仓金额/权重门槛、将同一标的同日整手与零股合并为单笔卖单（消除双倍 ¥5 最低佣金）并拦截低现金碎单负现金。
2. **Track 2 配股（Rights Issue）事件闭环**
   - 从 `ref_dividend` / 公司行动数据提取配股比例与配股价，接入 Track 2 撮合引擎除权日生命周期：按登记日实持仓扣减现金（现金不足时按可配整股参与并记录未认购部分，绝不产出负现金）、增加对应股本并更新持仓成本基准。
3. **真宏观 Regime 滤网（`MacroRegimeEvaluator`）**
   - 替代 `risk_on_only` 单一池均价近似与 `defensive_cash` 恒空仓逻辑：从数据湖读取中国宏观 `CSI300 ERP 历史分位`、`中美 10Y 利差` 与 `全市场 MA20 市场宽度`，构建纯因果 `MacroRegimeEvaluator`（严格 `available_date <= signal_date`），输出 `risk_on | neutral | risk_off` 及可解释因子明细；宏观数据缺窗时显式降级为 `breadth_only_fallback` 并在报告中披露。
- **验收标准（`S4A`）**：三端一致性测试（相同输入下 Track 1、Track 2、Wave 2 权重偏差 `< 1e-9`、行业裁剪与费率 100% 匹配）；Track 2 配股现金与股本守恒测试；宏观滤网 `@pytest.mark.pit` 未来哨兵测试（篡改未来宏观发布值不影响历史切换日）。

### Batch `S4B`：真多策略联合资金池 Track 2 轧差回测与 Web 批量冷启动引擎

1. **真多策略联合资金池 Track 2 轧差回测升级（清零 `B6`）**
   - **自动生成成员历史 PIT 目标权重**：当组合在 `[start_date, end_date]` 内缺少已持久化 `eod_signal_packages` 时，直接为每个启用成员调用 `StrategyV3` + `StrategyDecisionCore` 生成历史逐日目标权重（不再报 422），同时兼容已有信号包区间。
   - **真实滚动成员配权**：计算各成员在 `[t-60, t-1]` 窗口内的因果日收益序列传入 `compute_strategy_member_weights`，使 `inverse_vol` 与 `risk_parity` 真正生效（不再传 `return_series=None` 退化等权），并严格按 `rebalance_sync_mode`（`unified` / `independent`）执行错峰权重结转。
   - **未复权实价写实撮合**：组合撮合层统一加载**未复权**开/收盘价执行 100 股整手取整（彻底解决高复权因子标的如茅台每手超百万被静默跳过的问题），并完整接入 A 股 T+1 卖出冻结、涨跌停拦截、停牌顺延、现金分红与送转股本、以及 ETF 豁免卖出印花税。
   - **股指期货 Beta 中性对冲真实保证金与展期**：读取 `FuturesHedgeConfig.margin_ratio`（如 15%）从单一现金池真实锁定保证金余额（减少可用于股票买盘与 GC001 生息的自由现金）；每日按未实现盈亏盯市、触发维持保证金线时记录追保/减仓事件；展期日计入真实主力与次主力合约基差损耗，停止用现货收益替代展期收益。
2. **Web `/system` 批量历史冷启动与 CLI 全表对齐（清零 `B7`）**
   - 将 `SystemV2OperatorActions._execute_bootstrap` 从逐表逐日 `run_date_range` 循环重构为调用 `LakeV2Runtime.bootstrap` 批量按年摄取流水线：
     - 自动前置执行交易日历（`_bootstrap_calendar`）与全市场证券主表（`_bootstrap_instruments`）引导，保证全新空库一键成功；
     - 通过线程安全回调实时更新每张表状态（`pending / running / completed / degraded_l3 / failed`、已拉年份/行数、耗时），支持安全取消与断点续拉。
   - 将 CLI `_DEFAULT_BOOTSTRAP_DATASETS` 同步扩展覆盖全量黄金表（经 `local-217` 拆表后 27→29 表），彻底统一 CLI 与 Web 冷启动范围。
- **验收标准（`S4B`）**：新建无历史信号包的 2 策略组合可成功跑通联合回测；验证 `risk_parity` 与等权产生显著可复核权重差异；验证 `adj_factor=15` 高价股正常建仓、ETF 印花税为 0、期指保证金真实缩减自由现金与 GC001 计息基数；在空白临时目录验证 Web 批量冷启动自动种日历与主表并完成全表进度回读。

### Batch `S4C`：29 表数据湖扩展（`cb_bars_daily` + `rate_exchange_repo_daily`）、`PositionLot` 转债对账/指纹去重与 SDK/安全收口

1. **数据湖扩至 29 张标准英文黄金表（遵循 [全栈命名规范](../architecture/naming-schema-and-api-standards.md) 与 `LakeFieldContract`）**
   - **第 28 表 `cb_bars_daily`**：在 Data Lake v2 Schema、分区布局、Arrow Metadata、DQ 规则、波次调度与 `LakeQueryService` 中注册 `cb_bars_daily`（显式请求 Tushare `cb_daily` 隐藏估值列并标准化为 `conversion_value,conversion_premium_rate,pure_bond_value,pure_bond_premium_rate`，合并 `cb_basic`/`cb_call`/`cb_share` 的 `convert_start_date` 与 `call_waiver_until`，并在 DSL 暴露 `cb.raw_close`）；同步将可转债注册进 `instrument_master`（`asset_class="cb"`）。
   - **第 29 表 `rate_exchange_repo_daily`**：注册 `rate_exchange_repo_daily`（经 Tushare `repo_daily` 同时提取上交所 `204001.SH` `GC001` 与深交所 `131810.SZ` `R-001` 的真实加权收益率 `weighted_avg_rate` `0..1` 小数口径），纳入日常波次与冷启动。
2. **可转债强赎修正、逆回购真实日利率注入与交割单行指纹去重/`PositionLot` 债转股闭环（清零 `B8`）**
   - 修正可转债强赎预警 30 日窗口计数：严格门控 `trade_date >= convert_start_date`，且凡落在发行人不强赎承诺期（`trade_date <= call_waiver_until`）内的交易日自动归零不计数；通过只读 API 与策略/组合详情展示转债双低与强赎风险态。
   - 联合资金池与策略回测中的闲置现金逆回购生息优先读取 `rate_exchange_repo_daily` 真实加权收益率（沿用上交所 T+1 周四 3 天/周五 1 天占款规则），仅在缺数日回退至默认 1.8% 并显式在回测报告标注真实覆盖率。
   - 同花顺及通用交割单解析器：引入确定性行内容指纹幂等去重与 Dry-Run 差异预演（重叠区间二次导入零重复入账）；对“债转股”业务类型同时生成配对的 `TRANSFER_OUT`（转债扣减）与 `TRANSFER_IN`（正股转入，共享 `transfer_pair_id` 并通过 `PositionLot` 精确结转转债账面成本），继续严拒普通买卖零价异常。
3. **顶层 `ditto.research` SDK 入口与外部信号路径白名单安全加固**
   - 在顶层包暴露 `ditto.research` 简洁导入入口（封装零 DI 的数据湖读取、因子评估、双速回测与外部信号注册），遵守 `tach.toml` 单向依赖边界。
   - 外部 Alpha 信号注册服务（`ExternalSignalRegistryService`）对 `file_path` 强制解析规范路径（`resolve()`）并校验落在允许目录白名单内（默认 `state_root/external_signals`，支持 `DITTO_EXTERNAL_SIGNAL_ALLOWED_DIRS` 显式追加），拒绝 `..` 遍历与越界读取；在系统热备提示中标明外部信号文件目录位于用户自管区。
   - 刷新 `apps/web/PRODUCT.md` 与 `apps/web/DESIGN.md`（同步 29 表、V15 排印原语与 17 路由视觉回归门现状）。
- **验收标准（`S4C`）**：
  - `cb_bars_daily` 与 `rate_exchange_repo_daily` 完整纳入 29 表 Schema/Arrow Metadata/布局/DQ/波次/冷启动测试；强赎计数在转股期前与不强赎期内恒为 0；联合回测验证逆回购使用真实历史日利率；同花顺含转债买卖 + 债转股双腿 Excel 样本端到端导入及重叠二次导入幂等守恒；`import ditto.research` 冒烟与路径遍历拒绝测试全绿；`task pit`、`task arch-check`、`task check-contract`、`task backend-static`、`task web-ci`、`task test-system` 全量通过。

---

## 4.5 Stage S5（[`local-216`](../tasks/tickets/local-216.md)）：个人实盘决策信任闭环收官

> **目标**：在数据湖（`local-212..217`）、架构契约净化（`local-218..219`）与 V15/多资产终局（`local-202..204`）全部收口后，围绕个人投资者每晚 `20:30` 审阅次日计划、早盘 `09:20` 券商挂单前复核及日常手工交割对账工作流，补齐最后一公里信任闭环（完整技术规格见 [`local-216`](../tasks/tickets/local-216.md)）：
> 1. **D1 · 分层数据可信度与溯源胶囊**：在 `EodSignalPackage` 与次日计划 DTO 透出 `SourceAuthorityTier`（`statutory_exchange` / `official_macro` / `vendor_modeled`）及顺延/降级摘要。
> 2. **D2 · `Manual`/`Paper` 双阶段派息、`财税〔2015〕101号` FIFO 差别化红利税、Portfolio Performance 式 TWR+XIRR 双收益与 7 项资金守恒及 `Paper` 原始价精确回撤重放（清零 `local-206` B2）**：基于 `PositionLot` 批次重放完成派息日税前全额入账 + 卖出转让日按 FIFO 持股期限（$\le 1\text{m}$ $20\%$、$1\text{m}..1\text{y}$ $10\%$、$>1\text{y}$ 免税；转增与公募 ETF 免税）补扣红利税；在账户/复盘页输出 `twr_rate` + `mwr_xirr_rate` 与 7 项净值守恒等式；将 `wave2_signal_automation.py` 回撤扫描切回未复权真实收盘价 + 完整账本重放。
> 3. **D3 · `09:20–09:25` 盘前集合竞价与隔夜排雷复核**：融合 Wave 4 `PRE_OPEN(D)` 新增公告/净值与 `eltdx` 竞价快照预警逼近涨停、溢价越界或跌破 `1R` 止损。
> 4. **D4 · 个人账户真实资金规模下的整手离散化可买性诊断**：按 `100` 股与科创板 `200+1` 股规则输出单手超限排除数、L1 截断跟踪误差与现金拖累率。
> 5. **D5 · 数据治理/重述后的 Active 策略代际重算 Diff**：一键对比原 `lake_generation_id` 持久化信号包与最新代际同 `QueryClock` 无副作用重算差异。

---

## 5. 全阶段定量验收对照表（Definition of Done）

| 验收维度 | 当前基线 (`c2f957582`) | 完成后刚性门槛 | 验证方式 |
|---|---|---|---|
| 后端 P0 缺陷数 | 2（Wave 2 涨跌停 + 分红单日冷启动） | **0** | 接缝 1 定向回归 + `task pit` |
| 本机 `metadata.sqlite` 瘦身能力 | 9.7 GiB 致热备失败 | 归档瘦身 CLI 压降 ≥ 90% 且三库热备通过（真机执行另行确认） | 接缝 1 临时 91 表压测 + `seam2` |
| Track 1 / Track 2 / Wave 2 口径一致 | 缺共享核心、存在漂移 | `StrategyDecisionCore` 权重偏差 `< 1e-9` | 接缝 1 三端属性测试 |
| 数据湖黄金表覆盖 | 26 表（混入拼音列与异构合表） | **29 张 100% 标准金融英文列黄金表**（含 `LakeFieldContract` Arrow 血缘、`scan_parquet` 下推、`raw_close` 双价模态、`cb_bars_daily`、`rate_exchange_repo_daily`） | 接缝 1 + 接缝 2 |
| 全站 17 路由运行态错误 | 实时 404（复盘/持仓/`/settings`） | **0 控制台错 · 0 HTTP ≥ 400** | 接缝 3 Playwright 17 路由 |
| `<main>` 嵌套圆角卡片 & 双滚动条 | 34+ 嵌套卡 · 2 页双滚 | **0 嵌套卡 · 0 双滚动条** | 接缝 3 DOM + Impeccable URL |
| 排版字阶 & `<h1>` 语义 | 0 处 34px · 10 页双 `<h1>` | 主数字 `>= 28px` · **17 页唯一 `<h1>`** | 接缝 3 DOM 断言 |
| 输入占位符 WCAG AA 对比度 | 6 路由 `3.3:1–3.5:1` | **全站 ≥ 4.5:1** · 4 向 Axe 0 严重违规 | 接缝 4 + 接缝 3 |
| 6 大高频页首屏纵高与控件数 | 最高 `2.69×` / 79 控件 | 纵高 `<= 1.20×` · 因子 `<= 32` / 选股 `<= 30` | 接缝 3 1366×768 实测 |
| 前端四大底座、图标与定点精度 | 6 个残缺 UI 壳 · 零图标库 · 裸 SVG 算术 · JS 浮点试算 | `@base-ui/react` 12 原语 · `<DittoIcon />` **0 裸 Unicode UI 箭头** · `d3-scale` 非时间轴 3 图 · `TanStack Table/Virtual` `nullsLast` · `quant-decimal.ts` **0 浮点尾差** | 接缝 4 `unit` + 静态工艺门 |
| 构建包体、可变字体与首屏水合 | 3 静态 Mono 字体 · `index.html` 漏 `ultra-compact` | 首屏 `JS <= 300 KiB` gz · 单 chunk `<= 500 KiB` · 字体 `<= 300 KiB` raw · `ultra-compact` 首帧 **0 跳变** | `task web-build` (`check-build-budget.mjs`) + E2E |
| 真实像素几何与高级量化画布交互 | 仅 `jsdom` (`0×0`) · 被动只读 K 线 | Vitest **`browser-ui` Chromium 套件 100% 绿灯** · LWC `5.3+` 右留白槽/拖拽 `◇` 试算/双游标 `Δ`/`1+2` 多图 · `QueryClock` `2px` 琥珀视界线 | 接缝 4 `browser-ui` + 接缝 3 E2E |
| 最终综合目标评分 | 后端 79 · UI 54.7 (17/40) | **后端 ≥ 93 · UI ≥ 96 (36+/40)** | 完结后全量双路复评 |
