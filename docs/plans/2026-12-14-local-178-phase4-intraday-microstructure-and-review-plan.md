# Phase 4（`local-178`）全栈微观结构、盘中执行预检与日内 TCA 复盘深度架构及四批次实施方案

- **日期**：2026-12-14
- **基线提交**：`main@a3362b351`（Phase 0 `local-179`、Phase 1A/1B `local-174`/`local-175`、Phase 2 `local-176`、Phase 3 `local-177` `#30–#40`、Phase 5B `local-180` `#41–#43` `tsgo` / `tach 0.35.3` / `ty 1.4.0` 与 `#44` 均已合入；12 个 Python workspace 包均使用 `uv_build`，根 `tach.toml` 已正式上线取代 `.importlinter` 并在第 8–10 行预留 `ditto_data.intraday_cache` 隔离位，Web 收口至 16 条权威产品路由与 Graphite G v2.0 设计体系，`RuntimePaths.cache_root` 已在启动期创建并就绪检查但尚未被数据面消费）
- **对应票据**：[local-178](../evidence/734-local-handoff/local-tickets/local-178.md)（Phase 4，P0 + P1 完整闭环扩展） · 父票 [local-173](../evidence/734-local-handoff/local-tickets/local-173.md)
- **设计权威依据**：
  - [ADR 0021 - 极简两层数据湖与个人量化平台四层瘦身架构](../adr/0021-lean-two-tier-data-lake-and-quant-platform-simplification.md) · [数据层 v2 架构规格](../design/2026-12-10-ditto-data-layer-v2-architecture.md)
  - [Workstation UI/UX v2 蓝图](../design/2026-12-10-ditto-workstation-ui-v2-blueprint.md) · [PRODUCT.md](../../apps/web/PRODUCT.md) · [DESIGN.md](../../apps/web/DESIGN.md)
  - [架构快速参考](../architecture/agent-context-pack.md) · [边界与抽象规范](../architecture/boundaries-and-abstraction-standards.md) · [契约指南](../../contracts/AGENTS.md) · [ditto-pit-safety](../../.agents/skills/ditto-pit-safety/SKILL.md)
- **文档定位**：本文件从**首席交易员（Chief Trader）· 量化研究员（Quant Researcher）· 量化产品负责人（Quant Product）· 系统架构师（Systems Architect）**四重视角，定义 Ditto Phase 4 的完整方法论、数据契约、系统架构与 **Batch 4A / 4B / 4C / 4D** 四个零断裂可审可合 PR 的施工蓝本。遵循 [plans README](README.md)，本文件只承载架构与实施规格，不复制执行进度；认领与验收 SHA 写回 `local-178.md`。

---

## 0. 四批次编排总览、实盘实测基线与维护者授权点

### 0.1 四批次零断裂交付拓扑（`4A -> 4B -> 4C -> 4D`）

```text
main@a3362b351 (Data Lake v2 / Factor Lab v2 / 双速回测 / 5 积木 Studio / 4 腿复盘 / 16 路由 Graphite G / tsgo + tach + ty 均已就位)
   │
   ▼
Batch 4A [微观数据底座 + eltdx 适配器 + 5m 原子缓存 + 逐笔不可变缓存 + 瞬态实时层 + Manual executed_at 零迁移扩展 + 静态隔离锁死]
   │  1. 新增 eltdx>=3.3.8,<4 (0 传递依赖, 全平台 abi3 wheel) + 腾讯 ifzq 轻量零依赖降级适配器
   │  2. EldtxMicrostructureAdapter：受管连接池 + 断路器 + L1 ETF 10x 自校准守卫 + status_5 剔除 + 在途 Bar 分离 + 物理单位归一
   │  3. Tier-2.5 Cache (cache_root/intraday)：5m 单一原子层(Polars <1ms 无损聚合 15m/60m/30m/120m) + 成交日逐笔不可变缓存 + 512MiB LRU
   │  4. Tier-3 Ephemeral Live (纯内存 TTL 3–30s, 零落盘)：轻量多标批量快照(get_snapshots, 80只~45ms) / 5档盘口 / 集合竞价 / 全市场脉冲 / 实时量比 / 停牌 ST
   │  5. Manual 单账本可选 executed_at (Asia/Shanghai HH:MM:SS)，沿用 absent-when-unset 哈希契约（零 SQLite DDL 迁移，旧哈希 100% 不变）
   │  6. tach.toml 声明式白名单(exact=true) 锁死 backtest / features / strategy / lake / state / factor_engine / dual_speed_backtest 零导入 intraday_cache/eltdx
   ▼
Batch 4B [前沿微观结构与 A 股 T+1 执行 TCA 数学引擎 + 7 个增量 OpenAPI 端点 + 全栈生成物同步]
   │  1. ditto_analysis.intraday_microstructure (纯零 I/O)：非重绘 PDH/PDL、ORB-15/30、Day VWAP±1σ/2σ、真实逐笔 Session VPOC/VAH/VAL、
   │     FVG(含回补状态)/Sweep/威科夫 Effort-vs-Result
   │  2. A 股 T+1 执行 TCA 引擎：隔夜跳空 vs 相对开盘/相对真实 VWAP 执行 Alpha、T+0 锁仓期 5m MAE/MFE、成交时段归因矩阵、Bootstrap CI 守卫
   │  3. 盘前竞价与盘中流动性预检引擎：Gap_ATR / 竞价量比 / 09:20→09:25 趋势 / 点差 bps / 5 档深度 / OBI / 1R 下单额深度占比四档红绿灯
   │  4. 7 个增量非 PIT OpenAPI 端点(含 120 标轻量批量实时快照 live/quotes) + system/data-health 扩展 + executed_at 透传 + task check-contract 全绿
   ▼
Batch 4C [Workstation v2 前端切片 4 · 0 新增路由、严格 Graphite G / WCAG 2.2 AA / 零 style={{ 违规]
   │  1. ChartCockpit 升级：HH:mm Data Window、参考线层(VWAP/ORB/PDH·PDL)、VolumeProfileOverlay Canvas Primitive、分钟级 [ / ] 推演
   │  2. 4 个纯 React SVG / CSS Grid 语义组件：OrderBookDepthLadder / AuctionPrecheckBadge / IntradayTcaCard / LiveMarketPulseBar
   │  3. /instruments/$id + 全局 45% LinkedQuickChartWorkflow 升级为 5 档黄金阶梯(周/日/60m/15m/5m) + 按需微观执行条 + 优雅降级日线
   │  4. /markets/watchlist · / (Today 持仓/自选) · /portfolio/accounts 接入盘中多标实时报价与浮动盈亏叠加(每 5s 静默更新, 后台页签自动暂停)
   │  5. /portfolio/review TradeReplayDrawer 分钟下钻 + 精确成交时刻锚点 + 日内 TCA 面板；/portfolio/signals 盘前竞价与 1R 流动性联动预检 + 录单时间戳
   │  6. Today & Markets 交易时段克制实时脉冲（历史时间机器自动隐退）；/system 缓存观测与清理
   ▼
Batch 4D [PIT 反例哨兵 + eltdx 实测契约回归 + Playwright E2E / Axe / Impeccable 终审 + 权威文档收官]
      1. @pytest.mark.pit 隔离反例证明（零污染 lake_generation_id、未收盘 Bar 零落盘、回测/因子零泄漏）+ ETF 10x 自校准双模单测
      2. Playwright 生产模式 E2E 旅程（下钻/降级/竞价预检/TCA 复盘/录单时间戳）+ 暗/亮双主题 @axe-core/playwright 0 违规
      3. Impeccable audit + polish（覆盖全部 5 个改动路由）+ ≤300 KiB gzip 包体与 60Hz 帧率复验 + PRODUCT.md / DESIGN.md / local-178 收官
```

| 批次 | 推荐分支 / Worktree | 覆盖范围 | 需 `integrator-lease`? | 合并前依赖 |
|---|---|---|---|---|
| **Batch 4A** | `codex/local-178-batch-4a-intraday-cache-and-eltdx` | `eltdx` 依赖与适配器、`intraday_cache`、瞬态层、Manual `executed_at`、`tach.toml` | **是**（`pyproject.toml` + `uv.lock` + `tach.toml`） | `main@a3362b351`（Phase 5B 全量已合入，立即可开） |
| **Batch 4B** | `codex/local-178-batch-4b-microstructure-tca-api` | `ditto_analysis` 微观结构与 TCA 数学层、`application` 查询服务、7 个增量 OpenAPI 端点（含多标批量实时快照） | **是**（`contracts/openapi/v1.json` + Web 生成物） | Batch 4A 合入 |
| **Batch 4C** | `codex/local-178-batch-4c-intraday-cockpit-ui` | `ChartCockpit` 升级、4 个语义原语、6 个既有路由前端切片（含自选/持仓多标实时刷新，零新增路由） | 否（无锁文件/契约改写） | Batch 4B 合入 |
| **Batch 4D** | `codex/local-178-batch-4d-e2e-pit-audit-closure` | PIT/实测回归测试、Playwright E2E + Axe + Impeccable 终审、权威文档更新 | 否 | Batch 4C 合入 |

---

### 0.2 基线实盘与上游实测核验事实（`main@a3362b351` · 2026-12-14 盘中实测）

所有架构设计均建立在**代码仓静态审计 + `eltdx==3.3.8` 实盘节点实测**的第一手证据之上，零纸面假设：

1. **`eltdx==3.3.8` 跨平台分发与零依赖核验**：
   - PyPI 发布 5 个 `cp310-abi3` 预编译 Rust wheel，完整覆盖 `macosx_11_0_arm64`、`macosx_10_12_x86_64`、`manylinux2014_x86_64`、`manylinux2014_aarch64`（`linux/arm64`）、`win_amd64`，**0 强制运行时依赖**（不拉入 `pandas`，100% 满足根 `pyproject.toml` 的 `no-build = true`、3 平台 `required-environments`、Phase 5B 多架构容器与 Ruff `TID251`）。
2. **`5m` 单一原子层无损聚合数学实证**：
   - 在已收盘交易日（`2026-12-11`）实测跨板块 3 只代表标的（ETF `sh510300`、深主板 `sz000001`、北交所 `bj920002`）：`5m`（48 根/日）按 A 股时段聚合至 `15m`（16 根/日）与 `60m`（4 根/日），**OHLC 误差均为 `0/16` 与 `0/4`，`vol_ratio = 1.000000`，`amt_ratio = 1.000000`**；且 `5m/15m/30m/60m/120m` 历史起点严格对齐（均为完整 2 年，`2024-11-22` 至今），`1m` 仅 5 个月。
3. **实盘捕获的 3 个上游 `eltdx==3.3.8` 关键数据陷阱（必须在适配器层根治）**：
   - **陷阱 A · ETF 10× 价格缩放缺陷**：实测 `trades.all_history_batch` 与 `helpers.auction_data` 对沪深 3 位小数 ETF（`sh510300`、`sz159915`、`sh518880`）均返回**精确 10 倍价格**（如 `510300` 收 `4.067` 但 `tick_median=40.53`、`au.open_price=40.6`、`open_change_pct=+891.9%`），而 `bars.get` 与 `helpers.full_quotes` 价格正常；个股（`sz000001`、`bj920002`）正常。→ **必须内建 L1 价格缩放自校准守卫**（见 §3.3）。
   - **陷阱 B · 盘后 `15:05–15:06` `status_5` 尾盘脏记录**：实测 `TradeBatch` 末尾含 44–110 笔 `side="status_5"` 的 `15:05+` 盘后定价/申赎记录，导致原始 `tick_vol / day_lots ≈ 1.015`。过滤 `time_label <= "15:00"` 且 `side != "status_5"` 后，连续+集合竞价 `tick_vwap` 与当日 `amount / volume` 偏差收敛至 **`< 1 bps`**（`sz000001: +0.58 bps`、`bj920002: -0.44 bps`）。
   - **陷阱 C · 盘中在途未收盘 Bar**：交易时段（实测 `10:04`）拉取 `60m`/`15m`/`5m` 会返回未来收盘时间戳（`10:30`/`10:15`/`10:05`）的半根在途 K 线；盘前偶发 `volume_wire_value == 0` 占位柱。→ **强制分离已收盘持久化流与内存叠加在途流**。
   - **陷阱 D · 批量快照遇退市/无效代码触发二分重试预算耗尽**：实测 `quotes.get_snapshots` 热连接下 **80 只在市股/ETF 仅耗时 `44.7 ms`**（`full_quotes(80)` 仅 `123.6 ms`），但若批量中混入多只已退市代码，`eltdx` 内部 `recover_batch` 会递归二分并触发 `budget exhausted (32)`。→ **批量调用前必须先按 `instrument_master` 过滤 `list_status == "L"` 并按 ≤50 只分片 + `on_missing="skip"`**。
4. **物理单位核验**：`eltdx` `KlineBar` 的 `volume_wire_value` 为**股/份**、`volume_lots` 为**手（100 股/份）**、`amount` 为**人民币元**（实测 `sh510300`: `1,101,970,432 / 269,722,400 = 4.0856 ≈ close 4.083`）；`TradeBatch.volume` 与 `FullQuote.buy_levels/sell_levels.volume` 为**手（100 股/份）**。
5. **仓库现行关键接缝核验**：
   - `Manual` 账本（`packages/portfolio/src/ditto_portfolio/account_ledger.py:221,256`）当前仅存 `trade_date` / `settlement_date` / 宿主 `recorded_at(UTC)`，**尚无交易执行时刻字段**；但 `SqliteAccountEventJournal` 将业务字段存于 `payload_json`，且 `_attach_optional_phase3_fields()`（`account_ledger.py:364–406`）已确立“未填则省略”哈希规范，新增可选 `executed_at` **零 SQLite DDL 迁移、旧事件哈希 100% 字节不变**。
   - `RuntimePaths.cache_root`（`apps/backend/src/ditto_apps/config/runtime.py` & `main.py:167`）已在启动期建目录并纳入健康探针，目前 0 消费者，是 `intraday_cache` 最干净的物理宿主。
   - 架构边界已在 `main@30891924b`（PR `#42`）全面切换至根 **`tach.toml`**（`tach 0.35.3`，`exact = true`、`ignore_type_checking_imports = false`、`forbid_circular_dependencies = true`、`[[interfaces]]` 阻断跨包私有符号导入，且第 8–10 行已显式写明 Phase 4 `ditto_data.intraday_cache` 隔离预留；旧 `.importlinter` 已退役）。在 `tach.toml` 白名单模型下将 `ditto_data.intraday_cache` 与 `ditto_data.sources.{eltdx,tencent}` 声明为独立子模块后，凡未显式声明 `depends_on` 的模块（含 `ditto_backtest` / `ditto_features` / `ditto_strategy` / `ditto_data.lake` / `ditto_data.state` / `ditto_application.factor_engine` / `dual_speed_backtest`）均由 `task arch-check`（`tach check` `<1s`）在静态阶段强制阻断导入。
   - 前端 `ChartCockpit`（`apps/web/src/components/chart/cockpit/chart-cockpit.tsx`）已内建 `timeVisible`、`PriceZones`（ICT FVG 与 MAE/MFE 带）、`AsOfWatermark`（已含 `+08:00` 偏移）、`useBarReplay` 与 OKLCH 主题桥；`FEATURE_INLINE_STYLE_ALLOWLIST` 为空（`features/**/*.tsx` 严禁 `style={{`），所有动态图元必须沉淀到 `apps/web/src/components/`。

---

### 0.3 维护者高风险授权点与裁决状态（2026-12-14 已定案，依根 `AGENTS.md`）

以下 4 项均已获维护者明确批准（**全部采用推荐选项 A，并将 D4 全面对齐 Phase 5B 的 `tach.toml` 声明式架构门**）：

| 序号 | 决策项 | 已定案方案（选项 A） | 裁决状态 |
|---|---|---|---|
| **D1** | **新增生产依赖与锁文件刷新** | 将 `eltdx>=3.3.8,<4` 加入 `packages/data/pyproject.toml` 生产依赖并刷新 `uv.lock`（0 传递依赖、5 平台 abi3 预编译 wheel 覆盖 `linux/amd64` + `linux/arm64` + `darwin/arm64` + `win32/AMD64`，完全满足 `no-build = true` 与 `TID251`）；腾讯 `ifzq` 兜底复用既有 `httpx` | **已授权** |
| **D2** | **`intraday_cache` 物理存储根** | 挂载至 **`RuntimePaths.cache_root / "intraday"`**（独立于 `state_root` 的 Tier-1 黄金湖与 SQLite 备份，天然表征可淘汰 LRU 缓存；默认软上限 `512 MiB`） | **已授权** |
| **D3** | **Manual 成交时刻 `executed_at` 口径** | 新增可选字段 `executed_at: str | None`（Asia/Shanghai `HH:MM:SS`，沿用 `_attach_optional_phase3_fields()` 未填省略哈希规则，零 SQLite DDL 迁移、旧哈希 100% 不变；缺省时 TCA 自动降级为全天 VWAP/VPOC） | **已授权** |
| **D4** | **架构边界强化范围（`tach.toml`）** | 在根 **`tach.toml`**（Phase 5B-2 取代 `.importlinter`，启用 `exact = true`、`ignore_type_checking_imports = false`、`forbid_circular_dependencies = true`）中将 `ditto_data.intraday_cache`、`ditto_data.sources.{eltdx,tencent}`、`ditto_analysis.intraday_microstructure` 与 `ditto_application.queries.intraday*` 声明为独立受控模块，白名单天然锁死 `backtest` / `features` / `strategy` / `lake` / `state` / `factor_engine` / `dual_speed_backtest` 零导入，并配合成 `tach` 违规探针单测 | **已授权** |

---

## 1. 四重视角融合：前沿、科学、高价值的产品与方法论设计

### 1.1 首席交易员视角（Chief Trader · PA / ICT / 威科夫 / 实盘微观执行）

A 股交易者面临两项区别于美股/加密市场的独特结构约束：**① `240 = 120 + 120` 午休割裂交易时段；② 严格 `T+1` 买入当日锁仓不可止损**。Phase 4 所有盘中与复盘功能必须直击这两大真实痛点：

1. **五档黄金多周期阶梯（遵守 120 分钟整除律与 4× 缩放律）**：
   - **`周线 (1W)` → `日线 (1D)`**（Tier-1 Tushare 主湖，大结构、策略信号、宏观 Regime）
   - **`60m`**（4 根/日，`10:30/11:30/14:00/15:00`）：盘中大结构（HTF），识别 BOS/CHoCH 结构破坏、威科夫吸筹/派发箱体与上下午强弱切换；
   - **`15m`**（16 根/日，首根 `09:45` 即标准 **ORB-15 开盘区间**）：PA/ICT/威科夫甜点主档，清晰观测 FVG 公允价值缺口、Order Block、PDH/PDL 扫流动性（Liquidity Sweep）与威科夫次级测试（ST）；
   - **`5m`**（48 根/日，同样完整 2 年深度）：精细入场/成交复盘档（LTF），看清买点是否追在 15m 实体上沿还是回踩 5m FVG/Pin Bar 确认。
   - **刻意克制**：不把 `1m`（仅 5 个月深度、T+1 下高噪音）与 `30m`/`120m`（2× 冗余夹层）塞进主工具条，防“切周期找理由”的确认偏差。
2. **盘前 `09:20–09:29` 集合竞价执行预检（攻克 A 股隔夜跳空与追高陷阱）**：
   - Ditto 策略在 `POST_CLOSE(D)` 生成信号、`D+1` 执行。`09:20` 后进入**不可撤单阶段**，此时拉取待执行信号清单（通常 3–20 只）的 `auction_data` + `latest_suspended/st`，直接算出：
     - **标准化跳空幅度** $\text{Gap\_ATR} = \frac{\text{Open}_{09:25} - \text{PreClose}_D}{\text{ATR}_{20}}$（区分“温和承接”与“跳空透支 > 1.5 ATR 追高陷阱”）；
     - **竞价量比** $\text{Auction\_Vol\_Ratio} = \frac{\text{Vol}_{09:25}}{\text{ADV}_{20}}$（识别异常爆量抢筹或核按钮抛压）；
     - **`09:20→09:25` 匹配价与未匹配量方向**：透视不可撤单期资金真实承接方向；
     - **一字板 / 逼近涨跌停 / 隔夜临时停牌与 ST 拦截**：在 09:30 开盘前给出透明四档信号灯（`可执行` / `追高警示` / `流动性偏紧` / `停牌或一字拦截`）。
3. **下单前 5 档微观流动性与冲击成本风控（保护小市值与冷门 ETF 执行）**：
   - 联动既有 `PreTrade1RCalculator`（`1R` 计划下单金额），通过 `full_quotes`（5 档盘口）即时计算：
     - **买卖点差（bps）**：$\text{Spread}_{\text{bps}} = \frac{\text{Ask}_1 - \text{Bid}_1}{\text{Mid}} \times 10^4$；
     - **同侧 5 档累计挂单金额（元）**与**下单额深度占比** $\text{OrderToDepth} = \frac{\text{PlannedOrderCNY}}{\sum_{i=1}^{5} P_i \cdot V_i \cdot 100}$；
     - **多档盘口失衡（OBI，Cont–Kukanov–Stoikov 2014）**：$\text{OBI}_5 = \frac{\sum_{i=1}^5 w_i V^{\text{bid}}_i - \sum_{i=1}^5 w_i V^{\text{ask}}_i}{\sum_{i=1}^5 w_i (V^{\text{bid}}_i + V^{\text{ask}}_i)}$（衰减权重 $w_i = e^{-0.5(i-1)}$）；
     - **当日实时量能节奏（`minutes.volume_comparison`）**：判断盘中突破是否有真实放量配合（威科夫 Effort-vs-Result）。
   - 当 `OrderToDepth > 25%` 或 `Spread > 30 bps` 时显式亮黄警示“建议拆单或挂限价等待回踩，禁止市价扫单”。
4. **透明、非重绘的确定性日内结构图层（零黑盒“买卖箭头”）**：
   - **关键流动性参考线**：前日高低收（`PDH / PDL / PDC`）、开盘 15 分钟区间（`ORB-15 H/L`）、当日 **VWAP + ±1σ / ±2σ 标准差带**；
   - **真实逐笔 Session Volume Profile（`VPOC / VAH / VAL` 70% 价值区）**：基于真实 `TradeBatch` `price × volume` 精确统计，而非拿 K 线收盘价粗略拟合；
   - **非重绘结构事件**：严格带 `confirmedTime`（保证 `[` / `]` 推演零泄密）的 Swing Liquidity Sweep（刺破前高低点并收回）、ICT FVG（带后续回补状态 `unmitigated / partial / mitigated`）与威科夫异常量柱（`RelVol ≥ 2.0×` 且按实体振幅区分“放量突破 SOS/SOW”与“放量滞涨/吸筹 Absorption”）。

---

### 1.2 量化研究员视角（Quant Researcher · 机构级 TCA、T+1 分离与科学防自欺）

1. **A 股 T+1 专属执行 TCA 拆解框架**（综合 **Perold 1988** Implementation Shortfall、**Kissell–Glantz** VWAP Benchmark 与 **Qiao & Dam 2020** *Journal of Financial Markets* 关于 A 股 T+1 诱导隔夜折价的实证结论）：
   - A 股 T+1 制度天然将隔夜收益与日内执行割裂。若把 `Fill - PreClose_D` 混为一谈，会把不可控的隔夜新闻/T+1 折价错误归罪（或归功）于盘中 PA/ICT 择时技巧。
   - 对每一笔有成交记录的 Manual 交易（方向 $s \in \{+1\text{ 买}, -1\text{ 卖}\}$），按真实 `TradeBatch` 逐笔数据严格拆解为 4 个正交指标：
     - **隔夜跳空成本（Overnight Gap，bps）**：$s \cdot \frac{\text{Open}_{09:25} - \text{PreClose}_D}{\text{PreClose}_D} \times 10^4$（评估信号隔夜拥挤度与竞价过滤价值）；
     - **相对开盘择时超额（Timing vs Open，bps）**：$s \cdot \frac{\text{Open}_{09:25} - P_{\text{fill}}}{\text{Open}_{09:25}} \times 10^4$；
     - **相对当日真实 VWAP 执行超额（Timing vs VWAP，bps）**：$s \cdot \frac{\text{VWAP}_{\text{day}} - P_{\text{fill}}}{\text{VWAP}_{\text{day}}} \times 10^4$（正值表示买在当日均价下方 / 卖在当日均价上方，直接衡量主观执行相对被动均价的真实 Alpha）；
     - **A 股特有 T+0 锁仓期承压（`T0_LockIn_MAE` / `T0_LockIn_MFE`，仅买入且含 `executed_at` 时计算）**：在 $[t_{\text{fill}}, 15:00]$ 的 `5m` 区间内计算 $\min\frac{L_t - P_{\text{fill}}}{P_{\text{fill}}}$ 与 $\max\frac{H_t - P_{\text{fill}}}{P_{\text{fill}}}$（并折算为 `1R` 倍数），直观暴露“买入当日无法止损期间究竟承受了多少日内回撤”。
2. **成交时段归因矩阵（Entry Time-of-Day Attribution）**：
   - 将所有含 `executed_at` 的交易按 A 股微观结构切为 5 个行为桶：`09:25 竞价` · `09:30–10:00 开盘冲动期` · `10:00–11:30 上午盘` · `13:00–14:30 午盘` · `14:30–15:00 尾盘确认期`，自动统计每桶的笔数、胜率、均值 VWAP Alpha（bps）、均值 `T0_LockIn_MAE(R)` 与最终期望 R——用冷冰冰的统计数据检验你“早盘冲动追高是不是在亏钱、尾盘确认是不是在赚钱”。
3. **统计诚实度与防叙事偏差守卫**：
   - 每项聚合 TCA 均值与分时段/标签期望必须附带**样本量 `N`**、**非参数 Bootstrap 95% 置信区间**（1,000 次确定性种子重采样，纯 NumPy/Python 毫秒完成）以及硬阈值提示：`N < 20` 显式标 `样本不足（N<20），暂不具统计显著性`，严禁拿 3 笔盈利交易美化成“稳定 Alpha”。
   - 缺失 `executed_at` 的历史手工单**绝不伪造时间**（绝不用录入时间 `recorded_at` 冒充成交时间！），仅输出不依赖分钟时刻的**当日全天 VWAP Alpha / 相对开盘超额 / 日内价格分位（`Fill` 落在当日 `Low–High` 及 `VAL–VAH` 的百分位）**，并在 UI 明确标出已含时刻样本占比（如 `18/25 笔含精确成交时刻`）。
4. **严格物理与逻辑 PIT 边界**：
   - `intraday_cache` 永远只是 **Tier-2.5 复盘与微观观测缓存**，严禁进入 `ditto_features`、`ditto_backtest`、`ditto_strategy` 与 `data/lake/`，绝不修改 `lake_generation_id`；
   - 所有日内/实时端点显式声明非 PIT 语义（`freshness_semantics ∈ {"intraday_cached_closed", "intraday_live_overlay", "ephemeral_live", "degraded_daily_fallback"}`），杜绝与 `QueryClock` 的 `pit_asof` 语义混淆。

---

### 1.3 量化产品负责人视角（Quant Product · 0 新增路由、工作流无缝嵌合、克制高密）

严格遵守 [PRODUCT.md](../../apps/web/PRODUCT.md) 与 [DESIGN.md](../../apps/web/DESIGN.md) 的 **16 权威路由收口**与**反过度设计红线**（绝不建全市场逐笔盯盘大屏、绝不引入自由画线或浮动多窗）：

| 既有路由 | Phase 4 融入的真实闭环 | 休市 / 历史时间机器态行为 |
|---|---|---|
| **`/instruments/$id`** + **全局 45% 右侧联动分屏** | 主周期切为 `周 \| 日 \| 60m \| 15m \| 5m`；按需开关 `VWAP` / `ORB-15` / `PDH·PDL` / `VPOC` / `FVG·Sweep` / `复权(原始/前复权)`；紧凑微观执行条（5 档深度 + 点差 + 竞价缺口 + 实时量比） | 历史时间机器自动隐藏实时 5 档盘口与竞价脉冲；分钟 K 线严格截断至 `QueryClock.as_of_date 15:00` |
| **`/portfolio/review`** | `TradeReplayDrawer` 支持 `周 \| 日 \| 60m \| 15m \| 5m` 无缝下钻 + 精确 `executed_at` 买/卖锚点 + 当日 VWAP / VPOC·VAH·VAL / ORB-15 / T+0 锁仓 MAE·MFE 带 + `[`/`]` 分钟推演；四腿瀑布下挂可展开**日内执行 TCA 与时段归因面板** | 100% 基于历史不可变缓存，随时可复盘 |
| **`/portfolio/signals`** | 新增 **`盘前竞价 / 流动性预检`** 触发条（只查当前信号+计划清单 ≤50 标的）；行内显式展示 `Gap_ATR` / 竞价量比 / 四档可执行灯；联动 `PreTrade1RCalculator` 警示 `OrderToDepth > 25%` 冲击风险；内联 `ManualFillDraft` 增加可选 `成交时刻 (HH:mm:ss)` | 休市时显示“盘后静态模式”，不发起无效实时轮询 |
| **`/portfolio/accounts`** | `ManualAccountEventComposer` 与交割单 CSV 导入增加可选 `executed_at`（支持常见券商导出列名 `成交时间` / `委托成交时间` 自动识别）；**交易时段持仓表叠加热态现价、今日实时涨跌、实时浮动盈亏与距 `1R` 计划止损缓冲距离**（零跳转即可总览全部持仓风险） | 常规账本录入与闭市净值口径，向后完全兼容旧数据 |
| **`/markets/watchlist`** | **交易时段多标自选池实时监控**（每 5s 走 `live/quotes` 单包刷新 ≤120 只自选股/ETF，实测 80 只 ~45ms、零落盘）：实时现价、涨跌幅、日内振幅、实时成交额、以及相对次日计划 `入场/止损/目标位` 的实时距离与越线标示（零闪烁、纯 `tabular-nums` 静默更新） | 休市与历史时间机器恢复既有混合日/共同日静态口径，零发网 |
| **`/`（Today）** & **`/markets`** | 交易时段（`09:15–15:05` 且 `QueryClock.mode == "live"`）：① 顶部嵌入单行 `LiveMarketPulseBar`（实时涨跌家数、涨跌停、总成交额与量能节奏）；② **Today 持仓贡献表与自选越线区同步叠加 `live/quotes` 实时现价与当日盘中浮动盈亏估算**，显式标明 `盘中实时估算 · 盘后以账本与 Tushare 收盘为准` | 休市或历史时间机器模式下完全隐藏实时层，零干扰、零串台 |
| **`/system`** | 运维台新增 `Intraday Cache & Live Source` 状态卡：展示 `eltdx` / `tencent` 探活状态、已缓存标的数量、Parquet 占用 / `512 MiB` 上限、命中率、以及真实的 `清理过期/超限缓存` 按钮 | 始终可用 |

---

### 1.4 系统架构师视角（Systems Architect · 四层隔离、原子化缓存、韧性退化）

```mermaid
flowchart TB
    subgraph External["外部免付费日内源（只读、小池按需）"]
        E1["eltdx 3.3.8 (Rust abi3 7709 TCP Pool)"]
        E2["Tencent ifzq.gtimg.cn (httpx 轻量降级兜底)"]
    end

    subgraph DataPlane["packages/data · 物理与模块严格隔离"]
        direction TB
        subgraph Sources["ditto_data.sources (互相隔离)"]
            S_TDX["sources/eltdx/\n连接池+断路器+L1自校准守卫"]
            S_TX["sources/tencent/\n15m/60m 轻量降级源"]
            S_TS["sources/tushare + fred + bond"]
        end
        subgraph Tier1["Tier 1 黄金日频湖 (state_root/lake)"]
            L_PARQ["年分区 Parquet (PIT 唯一真相)"]
            L_SQL["Tier 2 ditto.sqlite (<50MiB)"]
        end
        subgraph Tier25["Tier 2.5 微观缓存 (cache_root/intraday, ≤512MiB LRU)"]
            IC_5M["bars_5m/{instrument_id}.parquet\n(单标独立锁 + os.replace 原子写)"]
            IC_TK["ticks/{instrument_id}/{date}.parquet\n(不可变单日文件, 零写竞争)"]
            IC_PRUNE["非阻塞 prune.lock 惰性扫描淘汰\n(零全局热索引文件)"]
        end
        subgraph Tier3["Tier 3 瞬态实时层 (纯内存 TTL 5-30s, 零落盘)"]
            LIVE_MEM["5档盘口 / 集合竞价 / 全市场脉冲 / 实时量比"]
        end
        E1 --> S_TDX
        E2 --> S_TX
        S_TDX --> Tier25
        S_TX --> IC_5M
        S_TDX --> Tier3
        S_TS --> Tier1
    end

    subgraph PurePlanes["纯能力平面（零 I/O，tach.toml exact=true 静态锁死隔离）"]
        AN["ditto_analysis.intraday_microstructure\nVWAP/VPOC/FVG/Sweep/T+1 TCA/Bootstrap CI/竞价与盘口评估"]
        PORT["ditto_portfolio.account_ledger\n可选 executed_at (absent-when-unset 哈希)"]
        GUARD["ditto_features / ditto_backtest / ditto_strategy\n[tach.toml 白名单不含 intraday_cache 与 eltdx]"]
    end

    subgraph AppLayer["ditto_application (仅依赖 Protocol，严禁直连具体源)"]
        Q_IN["queries/intraday_market.py\nPolars <1ms 5m→15m/60m 聚合 + 主湖 adj_factor 联读"]
        Q_TCA["queries/intraday_tca.py\nManual 账本 × 逐笔缓存 × 主湖前收 → TCA & 时段归因"]
        Q_PRE["queries/pre_open_check.py\nSignals/Plans × 瞬态竞价/5档 × 1R 仓位 → 预检红绿灯"]
        Q_PULSE["queries/live_pulse.py\n交易时段实时市场脉冲 (非交易/历史态短路)"]
    end

    subgraph AppsWeb["apps/backend (FastAPI + DI Composition Root) → OpenAPI → apps/web"]
        API["6 个增量 /api/v1 端点 + system/data-health 扩展"]
        WEB["16 权威路由 (0 新增) · Graphite G · ChartCockpit + 4 语义原语"]
    end

    Tier25 --> Q_IN
    Tier1 -.只读 adj_factor / pre_close / ATR20.-> Q_IN
    Tier1 -.只读 pre_close / ATR20 / ADV20.-> Q_PRE
    Tier25 --> Q_TCA
    PORT --> Q_TCA
    Tier3 --> Q_PRE
    Tier3 --> Q_PULSE
    AN --> Q_IN
    AN --> Q_TCA
    AN --> Q_PRE
    Q_IN --> API
    Q_TCA --> API
    Q_PRE --> API
    Q_PULSE --> API
    API --> WEB
```

---

## 2. 不可妥协的 UI/UX 与工程质量铁律（对齐 `DESIGN.md` & `PRODUCT.md`）

1. **Graphite G 日夜双主题与四套金融语义色零串色**：
   - 纯平面 OKLCH 表面 + `1px` 细描边，严禁毛玻璃、呼吸光晕、数字滚动动画与原始 `#hex`/`rgb()`/`hsl()`；
   - **语义色严格边界**：
     - 买卖方向、盈亏、涨跌幅、盘口红绿柱与 VWAP 执行 Alpha 正负值：使用**市场方向色**（随 CN/Intl 切换，且必须带 `+`/`−` 或 `▲`/`▼` 色盲双编码）；
     - Volume Profile（`VPOC / VAH / VAL`）与 `ORB-15` / `PDH·PDL` / `VWAP` 辅助线：使用**中性灰 + 矿蓝高亮**，不与红绿 K 线实体争抢视觉重心；
     - 成交时段归因统计置信度、小样本警示灯：使用**统计中性/琥珀警示语义**，不随 CN/Intl 翻色；
     - `Model / Paper / Manual` 账户身份锁死矿蓝 / 灰紫 / 暖琥珀。
2. **前端静态门零妥协**：
   - `apps/web/src/features/**/*.tsx` **严禁出现任何 `style={{`**（`FEATURE_INLINE_STYLE_ALLOWLIST` 保持空）；动态坐标/高度/宽度渲染（`VolumeProfileOverlay`、`OrderBookDepthLadder`、`IntradayTcaCard` 等）全部收敛至 `apps/web/src/components/` 并使用纯 SVG 属性或 OKLCH CSS 变量；
   - 兄弟 `features/*` 之间零横向导入（`dependency-cruiser.config.mjs`），跨 feature 复用放 `src/workflows/`；
   - 严禁新增第 17 条产品路由（`audit-route-coverage.mjs` 锁死 16 权威路由）；
   - 全站初始生产包体保持 **`≤ 300 KiB` gzip**，WCAG 2.2 AA 暗/亮双主题 `@axe-core/playwright` **0 serious/critical 违规**，60Hz 滚动缩放帧间隔 `p95 ≤ 33ms`。
3. **诚实降级与时钟隔离铁律**：
   - 任何日内/实时请求必须携带显式 `freshness_semantics`、`fetched_at` 与 `degraded_reason`；上游超时或不可用时，图表**必须保留可用日线视图**并以克制单行提示条告知原因与重试动作，绝不白屏、绝不无限 Loading、绝不静默伪造数据；
   - 当顶栏 `QueryClock` 处于历史时间机器模式（`mode === "historical"`）时，**所有瞬态实时盘口、竞价与市场脉冲一律短路不发网、不渲染**，分钟历史 K 线严格硬截断至 `as_of_date 15:00+08:00`。

---

## 3. 分批次详细实施规格

### Batch 4A · 微观数据底座、隔离缓存、瞬态层与 Manual `executed_at`

- **分支**：`codex/local-178-batch-4a-intraday-cache-and-eltdx`
- **依赖与配置变更**：
  1. `packages/data/pyproject.toml` 新增 `eltdx>=3.3.8,<4`（确认 `uv lock` 在 `no-build = true` 与 3 平台 `required-environments` + `linux/arm64` 下零源码编译通过）；
  2. `packages/data/src/ditto_data/config/data_source.py` 在 `DataSourceSettings` 增加可选配置组（全部有安全默认值，未配置也能零报错启动）：
     - `eltdx_enabled: bool = True`、`eltdx_hosts: tuple[str, ...] = ()`（空时使用内建探活节点）、`eltdx_timeout_seconds: float = 5.0`、`eltdx_pool_size: int = 2`、`eltdx_circuit_breaker_threshold: int = 3`、`eltdx_circuit_breaker_cooldown_seconds: float = 60.0`；
     - `tencent_intraday_fallback_enabled: bool = True`；
  3. 新增 `packages/data/src/ditto_data/config/intraday_cache.py`：`IntradayCacheSettings(cache_dir: Path, max_total_bytes: int = 512 * 1024 * 1024, bars_ttl_days: int = 180, ticks_ttl_days: int = 365, max_batch_symbols: int = 50, live_quote_ttl_seconds: float = 5.0, live_pulse_ttl_seconds: float = 10.0)`，由 `apps/backend/src/ditto_apps/registry/infra/config.py` 默认绑定至 `runtime_paths.cache_root / "intraday"`。

- **适配器与数据清洗合同（`packages/data/src/ditto_data/sources/eltdx/` & `sources/tencent/`）**：
  1. **协议层抽象**：在 `packages/data/src/ditto_data/intraday_cache/protocols.py` 定义 `IntradayBarSourcePort`、`IntradayTickSourcePort`、`EphemeralLiveSourcePort`（`ditto_application` 仅依赖这些 Protocol，不接触 `eltdx` 具体类型）；
  2. **`EldtxClientPool`（`sources/eltdx/client_pool.py`）**：受管进程级单例池，惰性建连（不在应用启动期阻塞网络）、线程安全锁/池化借用、3 次连续失败熔断 60s、应用关闭时优雅 `close()`；
  3. **核心数据守卫（`sources/eltdx/guards.py`，全部落地单测）**：
     - **A 股代码双向转换**：`000001.SZ ↔ sz000001`、`510300.SH ↔ sh510300`、`920002.BJ ↔ bj920002`、`000300.SH ↔ sh000300`；
     - **L1 价格缩放自校准守卫（根治 `eltdx==3.3.8` ETF 10× Bug 并前向兼容未来上游修复）**：
       ```python
       # 对 ticks / auction_data 载荷执行校准：传入主湖 pre_close 或同日 5m 锚定参考价 ref_price
       # 1) 若 asset_class == "etf" 且 8.0 <= median_price / ref_price <= 12.5 -> 统一乘以 0.1 并记 scale_normalized=0.1
       # 2) 校准后校验 0.5 <= median_price / ref_price <= 2.0（防停牌/极端错误），越界则 fail-closed 拒收并上报 L1 异常
       ```
     - **`status_5` 盘后噪声过滤**：`TradeBatch` 转 Polars 后严格过滤 `side != "status_5"` 且 `time_label <= "15:00"`，并规范单位 `volume_shares = volume_lots * 100.0`、`amount = price * volume_shares`；
     - **在途未收盘 Bar 分离与占位柱清洗**：
       - `bar_time="start"`（默认，返回标准 A 股 Bar 结束时间 `+08:00`）；
       - 剔除开盘前 `volume_wire_value == 0` 占位柱；
       - 按当前北京时间 `now_cst` 切分：`closed_bars = df.filter(pl.col("bar_end") <= now_cst)`（可持久化），`in_progress_bar = df.filter(pl.col("bar_end") > now_cst)`（仅标 `is_complete=False` 内存透传，**永不写盘**）；
  4. **腾讯 `ifzq` 轻量降级适配器（`sources/tencent/intraday_fallback.py`）**：当 `eltdx` 熔断或单标的拉取失败时，复用既有 `httpx` 拉取 `ifzq.gtimg.cn` 最近 320 根 `15m`/`60m`（覆盖最近 20/80 个交易日）作为应急回退，响应体显式标 `source="tencent_fallback"` 与 `is_partial_depth=True`；仍失败时回退日线。

- **Tier-2.5 按需磁盘缓存与 Tier-3 瞬态内存层（`packages/data/src/ditto_data/intraday_cache/`）**：
  1. **`IntradayBarCacheStore`（`bars_5m/{instrument_id}.parquet`，Zstd level 3）**：
     - 统一 Schema：`bar_end: Datetime("us", "Asia/Shanghai")`、`trade_date: Date`、`open/high/low/close: Float64`（**严格原始未复权价**）、`volume: Float64`（股/份）、`amount: Float64`（人民币元）；
     - **多窗口 / 多标的并发安全三层防线**：
       - **按标的 Singleflight（进程内单飞去重）**：多窗口同时刷新同一标的仅放行 1 次上游拉取与写盘，其余请求直接复用该次结果；
       - **按标的细粒度文件锁（`locks/bars_{instrument_id}.lock`）+ 唯一临时文件 + POSIX `os.replace()`**：同标的读-合并-原子替换串行化（旧 reader 读完旧 inode 绝不读到半截坏文件），**不同标的之间 100% 并行无锁竞争**；
       - **取消全局热写 `lru_index.json` 瓶颈**：改为读命中节流更新文件 `mtime`（距上次 >1h 才 `os.utime`）+ 每 N 次写入由单个非阻塞 `locks/prune.lock` 惰性扫描目录 `stat()`，超 `512 MiB` 优先淘汰最久未访问的非持仓/非成交标的；**全过程零接触 `data/lake/` 与 `data/state/ditto.sqlite`**；
     - **增量续拉策略**：本地命中且最新 `trade_date` 落后于最近已收盘交易日时，仅按差值页数拉取增量 `5m` 页合并去重；
     - **Polars `<1ms` 无损重采样器（`resampler.py`）**：严格按 A 股上下午 120 分钟固定桶（`09:30–11:30` / `13:00–15:00`）将 `5m` 精确聚合为 `15m`（每 3 根）/ `30m`（每 6 根）/ `60m`（每 12 根）/ `120m`（每 24 根），含与原生 `eltdx` 对比 `0` 误差单测；
     - **安全准入**：接收调用方声明的准入上下文（`watchlist / holding / traded / next_day_plan / instrument_inspect`），结合 `EldtxClientPool` 有界并发信号量防止多标签页突刺打爆节点；前端配套 `AbortSignal`（`J/K` 快切取消在途旧请求）与 `refetchIntervalInBackground: false`（后台非激活标签页自动暂停盘中轮询）。
  2. **`IntradayTickCacheStore`（`ticks/{instrument_id}/{trade_date}.parquet`）**：
     - 仅允许写入**已收盘历史交易日**（`trade_date < today_cst` 或当日 `now_cst >= 15:05`），当日盘中逐笔仅放内存 TTL；
     - 通过 `TradeBatch.to_columns()` 零对象转换直接写入 Polars Parquet（单日 ~4,500 笔仅 ~60KB），同受 `512 MiB` LRU 预算统一管控。
  3. **`EphemeralLiveStore`（`ephemeral_live.py`，纯内存 TTL + 单飞去重 `singleflight`，零磁盘写入）**：
     - `batch_quotes`（走 `quotes.get_snapshots`，预过滤 `list_status == "L"` + ≤50 只分片 + `on_missing="skip"`，TTL `3s`，实测 80 只 ~45ms，专供自选/持仓/信号多标列表实时刷新）、`full_quotes`（TTL `5s`）、`auction_data`（`09:15–09:29` TTL `3s`，`09:30+` 当日不可变缓存至收盘）、`market_stat`（TTL `10s`）、`volume_comparison`（TTL `15s`）、`latest_suspended / latest_st`（TTL `300s`）。

- **Manual 账本可选 `executed_at` 扩展（零 SQLite 迁移）**：
  - 修改 `packages/portfolio/src/ditto_portfolio/account_ledger.py`：`AccountEventDraft`、`AccountEvent` 增加 `executed_at: str | None = None`（格式校验 `HH:MM:SS`，允许 `09:15:00`–`15:00:00` 或常规有效时间字符串）；`_attach_optional_phase3_fields()` 在 `executed_at is None` 时**严禁写入键**，确保既有事件 `event_hash` 字节 100% 恒定；
  - 修改 `packages/execution/src/ditto_execution/storage/sqlite/account_journal.py` 序列化/反序列化透传；
  - 修改 `packages/application/src/ditto_application/commands/account_ledger.py`：`ManualEventInput`、`_event_draft()` 及 `_parse_csv_event_row()`（自动识别 `executed_at` / `成交时间` / `成交时刻` CSV 列并归一至 `HH:MM:SS`）。

- **`tach.toml` 声明式防泄漏模块边界加固（取代旧 `.importlinter` 黑名单）**：
  - 在根 `tach.toml`（`exact = true`、`ignore_type_checking_imports = false`、`forbid_circular_dependencies = true`）新增以下显式模块声明，利用白名单机制从结构上彻底锁死隔离：
    1. **`ditto_data.intraday_cache`**：`depends_on` 仅限 `["ditto_kernel", "ditto_platform.foundation", "ditto_data.config", "ditto_data.models", "ditto_data.errors"]`——**绝不包含 `ditto_data.lake` 或 `ditto_data.state`**（结构上杜绝写主湖或改 SQLite 水位）；
    2. **`ditto_data.sources.eltdx` 与 `ditto_data.sources.tencent`**：`depends_on` 仅限 `["ditto_kernel", "ditto_platform.foundation", "ditto_data.config", "ditto_data.models", "ditto_data.errors", "ditto_data.intraday_cache.protocols"]`——与 `tushare` / `fred` / `fuyao` / `bond` 天然互不依赖，且零接触 `lake` / `state`；
    3. **`ditto_analysis.intraday_microstructure`**：`depends_on` 仅限 `["ditto_kernel"]`（纯零 I/O 数学平面，零生产依赖）；
    4. **`ditto_application.queries.{intraday_market,intraday_tca,pre_open_check,live_pulse}`**：`depends_on` 仅依赖 `ditto_data.intraday_cache` 门面/协议与只读主湖查询端口，**绝不声明 `ditto_data.sources.eltdx` 或 `ditto_data.sources.tencent`**；
    5. **回测/因子/主湖零泄漏保证**：`ditto_backtest`、`ditto_features`、`ditto_strategy`、`ditto_data.lake`、`ditto_data.state`、`ditto_application.factor_engine`、`ditto_application.processes.execution.dual_speed_backtest` 的 `depends_on` 中**严禁出现 `ditto_data.intraday_cache`、`ditto_data.sources.eltdx`、`ditto_data.sources.tencent` 或 `ditto_application.queries.intraday*`**；任何直导或 `if TYPE_CHECKING:` 导包都会被 `task arch-check`（`tach check` `<1s`）立即拦截；
    6. **组合根精确授权**：仅 `ditto_apps.registry` 声明对 `ditto_data.sources.{eltdx,tencent}`、`ditto_data.intraday_cache` 与 `ditto_analysis.intraday_microstructure` 的装配依赖，路由层 `ditto_apps.api.routes` 严禁直连底层源与缓存实现。

---

### Batch 4B · 微观结构与 A 股 T+1 执行 TCA 数学引擎 + 6 个增量 OpenAPI 端点

- **分支**：`codex/local-178-batch-4b-microstructure-tca-and-openapi`
- **纯数学模块（`packages/analysis/src/ditto_analysis/intraday_microstructure/`，零 I/O、零生产包依赖，通过 `ditto_apps/registry/` 适配器桥接）**：
  1. **`structure.py`（非重绘日内 PA/ICT/威科夫计算器）**：
     - `compute_session_reference_levels(bars_5m, prev_day_ohlc)` → `PDH / PDL / PDC`、`ORB-15`（`09:30–09:45` H/L）与 `ORB-30`（`09:30–10:00` H/L）；
     - `compute_intraday_vwap_bands(bars_or_ticks)` → 逐日重置的 `vwap`, `upper_1s`, `lower_1s`, `upper_2s`, `lower_2s` 及标注 `caliber: Literal["tick_exact", "bar_5m_typical"]`；
     - `compute_session_volume_profile(ticks_df, num_bins=32)` → 精确价位直方图（`price_low`, `price_high`, `total_volume`, `buy_volume_est`, `sell_volume_est`）、`vpoc_price`、`vah_price`、`val_price`（标准 70% Value Area，从 VPOC 向两侧按双档更大成交量贪心扩展）；
     - `detect_non_repainting_intraday_events(bars)` → 严格带 `confirmed_time` 的 `LiquiditySweep`、`FairValueGap`（含 `mitigation_status` 与 `mitigated_at`）与 `WyckoffVolumeEvent`（`rel_vol >= 2.0` + 振幅比区分 `climax_expansion` / `absorption_narrow`）。
  2. **`tca.py`（A 股 T+1 执行 TCA 与时段归因数学引擎）**：
     - `compute_trade_intraday_tca(trade, day_ticks, day_bars_5m, prev_close)`：输出 `overnight_gap_bps`、`timing_vs_open_bps`、`timing_vs_vwap_bps`、`fill_day_range_pct`、`fill_va_position`（`below_val | inside_va | above_vah`）、`t0_lockin_mae_pct` / `t0_lockin_mae_r` / `t0_lockin_mfe_pct`（仅买入且有 `executed_at`）、`has_exact_timestamp: bool`；
     - `aggregate_period_tca(trade_tcas, *, bootstrap_iters=1000, seed=42)`：输出整体均值/中位数 + **Bootstrap 95% CI** + `insufficient_sample_warning = (n < 20)`，以及 5 个 A 股成交时段桶（`auction_0925`、`open_0930_1000`、`morning_1000_1130`、`afternoon_1300_1430`、`close_1430_1500`）的统计归因表。
  3. **`precheck.py`（竞价与 5 档流动性评估器）**：
     - `evaluate_pre_open_and_liquidity(auction, depth_quote, prev_close, atr_20, adv_20, planned_order_cny, is_suspended, is_st)`：输出 `gap_pct`、`gap_atr`、`auction_vol_ratio`、`spread_bps`、`same_side_depth_5_cny`、`order_to_depth_ratio`、`obi_5`、四档 verdict（`executable | chase_risk | thin_liquidity | blocked_limit_or_halt`）与可解释原因数组 `reasons: list[str]`。

- **Application 查询编排层（`packages/application/src/ditto_application/queries/`）与 7 个增量 OpenAPI 端点（`apps/backend/src/ditto_apps/api/routes/`）**：
  - 所有新端点保持独立命名、稳定 `operationId`、显式 `freshness_semantics`（严禁混用 `pit_asof`），零改动既有日频 PIT 端点语义：

| Method & Path | `operationId` | 核心职责与容错策略 |
|---|---|---|
| `POST /api/v1/market/live/quotes` | `market_post_live_quotes` | **多标轻量实时批量快照**（上限 `120` 只在市标的，自动剔除退市代码并按 ≤50 分片，走内存 TTL `3s` 零落盘，实测 80 只 `~45ms`）；返回 `last_price / pre_close / open / high / low / change_pct / volume / amount / inside_outer_ratio / is_limit_up / is_limit_down`，专供 `/` Today 持仓、`/markets/watchlist` 自选、`/portfolio/accounts` 持仓与 `/portfolio/signals` 多标实时刷新；休市/历史态直接短路 |
| `POST /api/v1/market/intraday/bars` | `market_post_intraday_bars` | 请求 `(instrument_id, period: "5m"\|"15m"\|"60m"\|"30m"\|"120m", adjustment: "none"\|"qfq", as_of_date?, lookback_days?, overlays[])`；从 `5m` 原子缓存聚合、按 `trade_date` 联读主湖 `adj_factor`/`fund_adj`（`qfq` 时锚定截止日因子）、`QueryClock` 历史态截断至 `as_of_date 15:00`；源失败返回 `degraded_daily_fallback` + 明确原因 |
| `POST /api/v1/market/intraday/volume-profile` | `market_post_intraday_volume_profile` | 请求 `(instrument_id, trade_date)`；按需拉/读不可变逐笔缓存，返回 32 档 Volume Profile（`VPOC / VAH / VAL` + L1 买卖估计）与当日逐笔精确 VWAP 曲线 |
| `POST /api/v1/market/live/microstructure` | `market_post_live_microstructure` | 请求 `(instrument_ids: list[int] (<=30), planned_order_cny_by_id?)`；纯瞬态返回 5 档盘口、点差 bps、深度元、`OBI_5`、实时量比曲线与当日竞价摘要；非交易时段或上游不可用优雅返回降级态 |
| `GET /api/v1/portfolio/review/intraday-tca` | `portfolio_review_get_intraday_tca` | 请求 `(account_id, start_date, end_date)`；联动 Manual 账本 + 逐笔/5m 缓存 + 主湖前收，返回周期 TCA 汇总（隔夜跳空 vs VWAP Alpha、T+0 锁仓 MAE、Bootstrap 95% CI、样本数警告）与 5 时段归因矩阵 |
| `POST /api/v1/portfolio/signals/pre-open-check` | `portfolio_signals_pre_open_check` | 请求 `(as_of_date, account_id?, items[{instrument_id, side, planned_order_cny?}])`（上限 50 标的）；批量拉取竞价 + 5 档盘口 + 当日停牌/ST，与主湖 `ATR_20`/`ADV_20` 结合返回四档可执行预检清单 |
| `GET /api/v1/today/live-pulse` | `today_get_live_pulse` | 交易时段（`09:15–15:05` 且前端传 `clock_mode="live"`）返回 `market_stat()` 实时涨跌家数/涨跌停/总成交额与相对昨日同期量能比；休市或历史时间机器模式立即短路返回 `market_session="CLOSED"` 零发网 |
| *(扩展)* `POST /api/v1/manual/accounts/{account_id}/events` & `GET /api/v1/system/data-health` & `POST /api/v1/system/intraday-cache/prune` | 沿用既有 + `system_post_intraday_cache_prune` | Manual 录单与响应新增可选 `executed_at`；System 健康页暴露 `eltdx`/`tencent` 连通态与 `intraday_cache` 磁盘/LRU 指标及显式清理动作 |

- **契约门验收**：完成后端路由与 DTO 后，执行 `task check-contract` 生成并锁死 `contracts/openapi/v1.json`、`apps/web/src/api/generated/schema.d.ts` 与 `operation-contracts.ts`（`oasdiff` 零破坏性变更）。

---

### Batch 4C · Workstation v2 前端切片 4（16 路由零扩张，严格 Graphite G 工艺）

- **分支**：`codex/local-178-batch-4c-intraday-cockpit-ui`
- **共享图表与语义组件升级（`apps/web/src/components/`，严守零 `style={{` 于 `features/`）**：
  1. **`ChartCockpit` 升级（`components/chart/cockpit/`）**：
     - `formatBarTimestamp(unixSeconds, timeVisible)`：当 `timeVisible=true` 时，按 Asia/Shanghai 偏移输出 `MM-DD HH:mm` 于固定左上角 Data Window 与十字线浮标；
     - 新增 **`ReferenceLinesOverlay`（`reference-lines.ts`）**：渲染 `PDH / PDL`（中性虚线）、`ORB-15 H/L`（矿蓝细点线）与 `Day VWAP ±1σ`（实线 + 轻虚带），右侧直标文字防重叠；
     - 新增 **`VolumeProfileOverlay`（`volume-profile.ts`，LWC `ISeriesPrimitive` Canvas 渲染）**：锚定主图右侧 14% 宽度、水平对齐价格轴，半透明中性灰分桶 + 矿蓝高亮 `VPOC` 线 + `VAH/VAL` 细虚边界，**随价格缩放自动重算且自动包含在 PNG 导出中**；
     - 升级 `useBarReplay`（`hooks/use-bar-replay.ts`）：兼容分钟 Unix 秒时间戳，支持 `[` / `]` 在 `60m / 15m / 5m` 上零泄密逐根推演（未来 FVG/Sweep/成交离场点严格按 `confirmedTime <= cutoffTime` 隐藏）。
  2. **4 个轻量纯 React SVG / CSS Grid 语义原语（`components/data/`）**：
     - **`OrderBookDepthLadder`**：紧凑 5 档买卖挂单水平条（卖 5→卖 1 / 买 1→买 5，右对齐 `JetBrains Mono` 价/手/万元）+ 底部一行 `点差 bps · OBI · 1R 深度占比`；
     - **`AuctionPrecheckBadge`**：四档色盲双编码徽章（图标 + 文字 + 语义边），点击/悬停展开 `Gap_ATR / 竞价量比 / 09:20→09:25 趋势 / 拦截理由`；
     - **`IntradayTcaCard`**：清晰对照“隔夜跳空 vs 相对开盘 vs 相对真实 VWAP Alpha vs T+0 锁仓 MAE”+ Bootstrap 95% CI 区间条 + `N < 20` 诚实警示标 + 5 时段归因 `DittoTable`；
     - **`LiveMarketPulseBar`**：单行 36px 紧凑盘中温度计（涨/平/跌 `FlowBar` + 涨跌停比 + 实时成交额与量能节奏 + `盘中实时参考` 胶囊）。
- **6 个既有业务路由精准升级（0 新增路由）**：
  1. **`/instruments/$id` + 全局 `LinkedQuickChartWorkflow`（45% 右侧分屏）**：
     - `BAR_PERIOD_OPTIONS` 升级为 **`周 | 日 | 60m | 15m | 5m`**（`daily` 保持默认；切至 `60m/15m/5m` 调用 `POST /api/v1/market/intraday/bars`，保持焦点日与缩放锚点；上游失败以温和单行提示条回落日线，保留全部操作）；
     - 叠加开关新增 `VWAP`、`ORB-15`、`PDH/PDL`、`VPOC 分布`（仅分钟态亮起，默认关闭保持裸 K 干净）；复权选择器在分钟态提供 `原始价（默认，对齐实盘成交） / 前复权（主湖锚定）`；
     - 交易时段（或展开抽屉）渲染可折叠紧凑 `OrderBookDepthLadder` + 当日竞价与量比摘要；历史 `QueryClock` 态自动隐藏实时区。
  2. **`/markets/watchlist`（自选多标实时看盘）+ `/`（Today 持仓/自选）+ `/portfolio/accounts`（Manual/Paper 持仓）**：
     - 交易时段且 `QueryClock.mode === "live"` 时，前端以 **`5s` 间隔（`refetchIntervalInBackground: false`，仅活跃标签页轮询）**向 `POST /api/v1/market/live/quotes` 一次性批量拉取当前页面可见标的（最多 120 只），直接静默刷新表格内的 `现价 / 今日涨跌 / 实时成交额 / 当日盘中浮动盈亏 / 距计划入场与止损 1R 距离`，**全程零数字跳动动画、零写盘、无需逐只点进标的页**；
     - Today 与 Markets 顶栏同步挂载 `LiveMarketPulseBar`，显式标注 `盘中实时参考 · 盘后以 Tushare 与账本口径为准`；休市或历史时间机器态自动切回严谨 PIT 闭市数值。
  3. **`/portfolio/review`（复盘驾驶舱）**：
     - `TradeReplayDrawer` 顶栏新增 `周 | 日 | 60m | 15m | 5m` 切换与 `VPOC / VWAP / ORB-15` 开关；自动按成交 `trade_date + executed_at` 精确锚定买/卖箭头至对应 `5m/15m` Bar，无 `executed_at` 时温和提示“日级锚定，可于账本补录成交时刻”；并渲染 T+0 锁仓 MAE/MFE `CockpitPriceZone`；
     - 四腿执行 Alpha 瀑布下方增加可展开 **`日内执行 TCA & 时段归因`** 面板（`IntradayTcaCard`），支持一键导出进 Markdown/PNG 复盘归档。
  4. **`/portfolio/signals` & `/portfolio/accounts`（竞价预检与录单时间戳）**：
     - Signals 页顶栏增加 `盘前竞价 / 流动性预检` 按钮（交易时段支持可选 15s 自动刷新，休市自动静默），行内追加 `AuctionPrecheckBadge` 与 `live/quotes` 实时偏离度；点击行展开 `PreTrade1RCalculator` 时，自动传入 5 档深度，超 25% 深度占比显示冲击成本提示；
     - `ManualFillDraft` 与 `ManualAccountEventComposer` 新增可选 `成交时刻 (HH:mm:ss)` 输入与“当前时刻”快捷填按钮；CSV 导入预览表新增识别出的 `成交时刻` 列。
  5. **`/system`**：
     - 数据运维页追加 `Intraday Cache & Live Source` 状态卡片（含 `eltdx`/`tencent` 探活、缓存体积与 `live/quotes` 命中统计）及真可执行的 `清理缓存` 动作。

---

### Batch 4D · 对抗验证、Playwright E2E / WCAG / Impeccable 终审与文档收官

- **分支**：`codex/local-178-batch-4d-e2e-pit-audit-and-docs-closure`
- **三层验证矩阵**：
  1. **Backend 单元 + 隔离 + PIT 反例门（`task test-unit` / `task pit` / `task arch-check`）**：
     - **PIT 与零污染证明**：`intraday_cache` 连续读写后验证 `lake_generation_id` 与 `data/lake/` 文件 mtime/SHA-256 零变化；盘中未收盘 Bar（`bar_end > now_cst`）被拒写入 Parquet；`QueryClock` 历史日请求带未来哨兵分钟柱被严格截断；**`tach` 合成违规探针单测**（隔离临时模块验证 `backtest`/`features`/`strategy`/`factor_engine`/`lake` 导入 `intraday_cache` 或 `eltdx`——含 `if TYPE_CHECKING:` 形式——100% 被 `tach check` 拦截）；
     - **实盘缺陷回归单测**：覆盖 `5m→15m/60m` 无损聚合 `0` 误差、ETF `10×` 价格自校准守卫（分别测试 `eltdx==3.3.8` `10×` 载荷与未来上游修复后的 `1×` 载荷均得出正确价格、极端错价 fail-closed）、`status_5` 盘后剔除、`eltdx` 断路器切换腾讯 `ifzq` 与全断回退日线、LRU 超限驱逐、Manual `executed_at` 为 `None` 时旧哈希字节 100% 不变（Hypothesis 属性测试）；
     - **数学精度单测**：VWAP、70% Value Area（VPOC/VAH/VAL）、T+1 隔夜/日内 TCA 恒等式、T+0 锁仓 MAE、Bootstrap 95% CI 确定性可复现。
  2. **跨栈契约与前端质量门（`task check-contract` / `task check-web` / `task web-quality` / `task web-build`）**：
     - `FEATURE_INLINE_STYLE_ALLOWLIST` 保持空、`dependency-cruiser` 零水平依赖、16 路由零增删、`audit:tokens:contrast` 全绿、生产包体 `≤ 300 KiB` gzip。
  3. **生产模式全栈 E2E 与视觉终审（`task test-system` + `impeccable audit/polish`）**：
     - 新增 Playwright E2E 旅程（使用本地确定性录制夹具桩替代外网波动，同时提供手工可运行的实网 `eltdx` 烟测命令）：
       - 旅程 A：`/instruments/$id` 与 45% 右侧分屏 `日线 → 60m → 15m → 5m` 无缝切换 + `VPOC/VWAP/ORB` 叠加 + `[`/`]` 推演 + 源故障优雅降级日线；
       - 旅程 B：`/portfolio/signals` 盘前竞价与 5 档流动性预检 + 带 `executed_at` 录单 → `/portfolio/review` 分钟回放精准落锚 + 日内 TCA 时段归因展示；
       - 旅程 C：历史时间机器切换后验证实时盘口与脉冲条自动隐退、零泄漏；
     - 5 个变动路由（`/`、`/markets`、`/instruments/$id`、`/portfolio/signals`、`/portfolio/review`、`/system`）暗/亮双主题 `@axe-core/playwright` **0 serious/critical 违规** + `impeccable audit/polish` 终审。
  4. **权威文档收官**：同步刷新 [PRODUCT.md](../../apps/web/PRODUCT.md)（移除 Phase 4“未交付”标记，补齐分钟下钻/竞价预检/日内 TCA 能力口径）、[DESIGN.md](../../apps/web/DESIGN.md)（登记 4 个新共享原语与 `VolumeProfileOverlay`）、[agent-context-pack.md](../architecture/agent-context-pack.md)、[repository-map.md](../engineering/repository-map.md) 与 [local-178.md](../evidence/734-local-handoff/local-tickets/local-178.md)。

---

## 4. 风险矩阵与收敛防线

| 风险 | 概率 / 影响 | 架构防线 |
|---|---|---|
| **7709 免费节点偶发抖动或协议升级变更** | 中 / 中 | ① 受管连接池 + `probe_hosts` + 60s 熔断；② 腾讯 `ifzq` 轻量 15m/60m 降级源；③ 全断优雅回退 Tier-1 日线，绝不阻塞复盘；④ ETF 10× 缩放采用“比例自校准 + 范围断言”，兼容上游未来修复 |
| **用户长期探索导致本地分钟/逐笔缓存无限膨胀** | 中 / 低 | 独立落盘 `cache_root/intraday`，强制小池准入（自选/持仓/成交/计划/单查）+ 默认 `512 MiB` LRU 自动驱逐 + `/system` 一键清理 |
| **盘中实时数据污染回测或 PIT 时钟语义** | 低 / 极高 | ① 物理目录隔离（`cache_root` vs `state_root/lake`）；② `tach.toml`（`exact=true`）白名单静态封死 `backtest`/`features`/`strategy`/`factor_engine`/`lake` 零导入；③ 独立非 PIT 响应语义枚举；④ 历史时间机器前端+后端双重短路 |
| **小样本 TCA 诱导交易员过度拟合盘中择时规则** | 高 / 中 | 强制展示样本量 `N`、Bootstrap 95% CI 与 `N < 20` 显式警示标；严格分离隔夜跳空与日内 VWAP Alpha，防错误归因 |
| **新增微观组件导致前端超包体预算或界面噪杂** | 中 / 中 | 零新第三方图表库（Volume Profile 用 LWC 原生 Canvas Primitive，4 个组件全用轻量 SVG/CSS Grid）；所有日内图层默认关闭保持裸 K 极简；守死 `≤ 300 KiB` gzip 与零 `style={{` 门禁 |
