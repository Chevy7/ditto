# local-178 · Phase 4：全栈微观结构、盘中执行预检、多标实时报价与日内 TCA 复盘

- 本地 ID：`local-178`
- 状态：已完成（已按 [下一阶段总纲蓝图](../../../plans/2026-12-16-ditto-v15-and-sota-next-phase-roadmap.md) 与 [local-194](local-194.md) 一体化合流实施，经 [PR #64](https://github.com/Chevy7/ditto/pull/64) 合入 `main` `75bdaeec8`）
- 标签：`done`
- 负责人：antigravity
- 父票：[local-173](local-173.md)（并合流至 [local-194](local-194.md)）
- 实施蓝本：[Phase 4 四批次细化架构与实施方案](../../../plans/2026-12-14-local-178-phase4-intraday-microstructure-and-review-plan.md) · [下一阶段总纲蓝图](../../../plans/2026-12-16-ditto-v15-and-sota-next-phase-roadmap.md)（维护者裁决 `D1–D4` 与 `Q1–Q19` 已全部授权）
- 关联：[ADR 0021](../../../adr/0021-lean-two-tier-data-lake-and-quant-platform-simplification.md) · [数据层 v2 架构规格](../../../design/2026-12-10-ditto-data-layer-v2-architecture.md) · [V15 最终修改计划](../../../design/2026-12-16-ditto-workstation-v15-design-plan.md) · [local-193](local-193.md) · [local-194](local-194.md)
- Blocked by：[local-193](local-193.md)（已解除）
- 创建：2026-12-10 · 更新：2026-12-17
- GitHub 同步：PR #64 已合入；URL：https://github.com/Chevy7/ditto/pull/64

## 目标与范围

在不引入全市场 5,000 股分钟/逐笔仓库、绝不污染 Tier-1 `state_root/lake/` 日频研究湖与日频回测/因子引擎的前提下，基于免付费跨平台 `eltdx>=3.3.8,<4`（+ 腾讯 `ifzq` 零依赖降级兜底），构建**三层隔离的日内微观数据面**（Tier-2.5 `cache_root/intraday` 按需磁盘缓存 + Tier-3 纯内存瞬态实时层）与 **A 股 T+1 专属执行预检及日内 TCA 复盘闭环**，并在不突破既有 16 条权威产品路由与 Graphite G 视觉纪律的前提下全栈落地。

## 核心交付项（对应 `Batch 4A -> 4D`）

1. **微观数据底座、并发安全按需缓存与 `tach.toml` 隔离（Batch 4A）**：
   - 接入 `eltdx>=3.3.8,<4`（0 传递依赖、全 5 平台 `abi3` wheel 满足 `no-build = true` 与 `TID251`）及腾讯 `ifzq` 轻量降级源；实现 `EldtxClientPool` 熔断连接池、**L1 ETF 10× 价格缩放自校准守卫**、`status_5` 盘后噪声过滤、在途未收盘 Bar 分离、以及退市代码预过滤防 `recover_batch` 预算耗尽；
   - **Tier-2.5 `RuntimePaths.cache_root / "intraday"`（默认 `512 MiB` LRU，零接触 `data/lake/` 与 `ditto.sqlite`）**：
     - `bars_5m/{instrument_id}.parquet`：**单一已收盘未复权 `5m` 原子层**（Polars `<1ms` 按 A 股 `120+120` 时段无损聚出 `5m / 15m / 60m` 与可选 `30m / 120m`，读出时按主湖 `adj_factor`/`fund_adj` 支持原始/前复权双模）；
     - `ticks/{instrument_id}/{trade_date}.parquet`：仅按需持久化已收盘成交/复盘日不可变逐笔（`TradeBatch.to_columns()` 零对象转换）；
     - 并发防线：按标的 Singleflight + 按标的细粒度文件锁 + POSIX `os.replace()` 原子替换 + 零全局热写索引（节流 `utime` + 非阻塞 `prune.lock` 惰性扫描淘汰）；
   - **Tier-3 纯内存瞬态实时层（零写盘，TTL `3–30s` + Singleflight）**：轻量多标批量快照（`get_snapshots`，实测 80 标的 `~45ms`）、5 档盘口深度、09:15–09:25 集合竞价、全市场实时脉冲（`market_stat`）、实时量比与当日停牌/ST 二次排雷；
   - **Manual 单账本可选 `executed_at` 零迁移扩展**：沿用 `_attach_optional_phase3_fields()` 未填省略哈希规范（零 SQLite DDL 迁移、旧事件哈希 100% 字节不变），支持录单与交割单 CSV 自动导入成交时刻；
   - **`tach.toml` 声明式静态锁死**：将 `ditto_data.intraday_cache`、`ditto_data.sources.{eltdx,tencent}`、`ditto_analysis.intraday_microstructure`、`ditto_application.queries.intraday*` 纳入白名单受控模块（`exact = true`、`ignore_type_checking_imports = false`），彻底阻断 `backtest` / `features` / `strategy` / `lake` / `state` / `factor_engine` / `dual_speed_backtest` 导入。
2. **前沿微观结构、A 股 T+1 执行 TCA 数学引擎与 7 个增量 OpenAPI 端点（Batch 4B）**：
   - `ditto_analysis.intraday_microstructure`（纯零 I/O）：非重绘 `PDH/PDL`、`ORB-15/30`、`Day VWAP ±1σ/2σ`、真实逐笔 `Session Volume Profile (VPOC/VAH/VAL 70% 价值区)`、带回补状态 ICT FVG / Sweep / 威科夫异动量柱；
   - A 股 T+1 执行 TCA（Perold 1988 + Qiao & Dam 2020）：正交拆解隔夜跳空 vs 相对开盘 vs 相对当日真实逐笔 VWAP 执行 Alpha、买入 T+0 锁仓期 `5m` MAE/MFE、5 时段归因矩阵，并强制输出样本量 `N`、Bootstrap 95% CI 与 `N < 20` 样本不足警示；
   - 盘前竞价与盘中 5 档流动性评估（`Gap_ATR` / 竞价量比 / `09:20→09:25` 趋势 / 点差 bps / `OBI_5` / `1R` 计划下单额同侧深度占比四档红绿灯）；
   - 暴露 7 个增量非 PIT OpenAPI 端点（`live/quotes`、`intraday/bars`、`intraday/volume-profile`、`live/microstructure`、`review/intraday-tca`、`signals/pre-open-check`、`today/live-pulse`）及 `system/data-health` 扩展与缓存清理动作，`task check-contract` 全绿。
3. **前端切片 4 · 0 新增路由、严格 Graphite G / WCAG 2.2 AA（Batch 4C）**：
   - 升级 `ChartCockpit`（`HH:mm` Data Window、参考线层、`VolumeProfileOverlay` 原生 Canvas Primitive、分钟级 `[`/`]` 推演）并沉淀 4 个纯 SVG/CSS Grid 语义原语（严守 `features/` 零 `style={{`）；
   - `/instruments/$id` + 全局 45% `LinkedQuickChartWorkflow` 升级为 **5 档黄金阶梯（`周 | 日 | 60m | 15m | 5m`）** + 按需结构叠加 + 紧凑 5 档微观执行条 + 源故障优雅回落日线；
   - `/`（Today 持仓/自选）、`/markets/watchlist`、`/portfolio/accounts`、`/portfolio/signals` 接入 `live/quotes` 交易时段多标实时刷新（每 5s 活跃标签页静默更新、后台页签暂停、零写盘、休市与历史时间机器自动隐退）；
   - `/portfolio/review` `TradeReplayDrawer` 支持分钟下钻 + `executed_at` 精确落锚 + 日内 TCA 时段归因面板；`/portfolio/signals` 接入盘前竞价/流动性预检并与 `PreTrade1RCalculator` 联动冲击成本提示；`/system` 展示日内缓存与实时源健康态。
4. **对抗测试、全栈 E2E / Axe / Impeccable 终审与文档收官（Batch 4D）**：
   - `@pytest.mark.pit` 隔离反例证明、`tach` 合成违规探针、`eltdx` 实测缺陷回归单测（`5m` 无损聚合、ETF `10×` 自校准、`status_5` 剔除、断路器降级、LRU 驱逐、Manual 哈希不变 Hypothesis 属性测试）；
   - Playwright 生产模式 E2E + 暗/亮双主题 `@axe-core/playwright` 0 违规 + `impeccable audit/polish` + `≤300 KiB` gzip 包体与 60Hz 帧率复验；同步收官 `PRODUCT.md`、`DESIGN.md`、`capability-maturity.md`、`agent-context-pack.md` 与 `repository-map.md`。

## 验收与测试边界

- **接缝 1（隔离存储 + 并发 + `tach.toml` 边界测试）**：验证 `intraday_cache` 命中零重复网络请求、并发多标/多窗口无锁冲突与坏文件、未收盘在途 Bar 不落盘、超容量自动清理、上游故障优雅降级、`data/lake/` 与 `lake_generation_id` 零变化，且 `task arch-check`（`tach check`）100% 拦截回测/因子/主湖越权导入。
- **接缝 2 & 3（FastAPI + `task check-contract` + Playwright `task test-system`）**：验证多标实时报价、盘前竞价预检、复盘分钟下钻与 `executed_at` 锚点、日内 TCA 展示、历史时间机器自动屏蔽实时态及源缺失优雅回退日线；`task verify-push` 全绿。

## 2026-12-17 验收与关票记录

- **交付 PR 与合入提交**：[PR #64](https://github.com/Chevy7/ditto/pull/64)（分支 `codex/v15-sota-next-phase-roadmap`，终版 `ef86c2445`，2026-12-17T00:56:07Z squash 合入 `main` 为 `75bdaeec8`）；与 [local-194](local-194.md) 一次性合流交付全部 `Batch 4A–4D` 能力。
- **核心落地核验**：
  - `eltdx>=3.3.8,<4` + 腾讯 `ifzq` 降级源、Tier-2.5 `cache_root/intraday`（`5m` 原子层 + 已收盘逐笔 + `512 MiB` 惰性 LRU + 并发 Singleflight/原子替换）、Tier-3 纯内存实时快照与 `tach.toml` 白名单锁死全部落地并通过合成越权探针与 PIT 隔离测试；
  - Manual 单账本零迁移可选 `executed_at`（含未来时刻拒收与历史事件哈希不变 Hypothesis 验证）、纯零 I/O 微结构（`PDH/PDL`/`ORB`/`VWAP`/`VPOC`/ICT/Wyckoff）与双口径 A 股 T+1 TCA 引擎及 7+3 增量 OpenAPI 端点全部上线；
  - 前端在 V15 银雾/纯炭 OKLCH 壳层上完成 5 档阶梯看图、4 个 LWC `ISeriesPrimitive`、4 个纯 SVG/CSS 微结构原语、活跃页签 5s 实时刷新、盘前竞价预检、分钟复盘下钻与日内源健康/缓存清理。
- **三轴审查与远端门禁**：三轴独立审查（[审查汇总评论](https://github.com/Chevy7/ditto/pull/64#issuecomment-7790158075)）阻断项清零；远端 CI（`49944851514`）与 Deep CI（`49944851531`）**29/29 全绿**（含 OpenAPI 558/558、Web 静态/1,020 4-way WCAG/1,612 Vitest/172.34 KiB gzip、8/8 监督系统 E2E 47/47 Playwright 用例、后端覆盖率 `line 93.55%` / `branch 82.13%` / `patch 92.63%`）。本票正式关闭。
