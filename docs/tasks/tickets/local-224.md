# local-224 · Phase G8：跨市场多品类正交历史数据湖（去 `cross` 分品类纯 `instrument_id` 37 表 + 精简五源 16 年 OHLC 补齐）与 Tier 2 实时全球宏观/加密六组看板闭环

- 本地 ID：`local-224`
- 状态：`ready-for-agent`
- 标签：`ready-for-agent`
- 负责人：未认领
- 父票：无（衔接 `local-221` 分品类纯 `instrument_id` 正交存储底座、`local-222` 摄取自愈与 `local-223` `pyrate-limiter` 限流底座的跨市场多品类历史与实时行情收口票，完成后直接赋能 [local-204](local-204.md) 多资产宏观状态机与期货/汇率联动研究）
- 权威规范：[全栈命名、Schema、API 与深模块规范](../../architecture/naming-schema-and-api-standards.md) · [数据平台权威手册](../../../packages/data/docs/data-manual.md) · [PIT 安全契约](../../../.agents/skills/ditto-pit-safety/references/pit-contract.md) · [契约指南](../../../contracts/AGENTS.md)
- 关联：`local-221`（已核销，Phase G5 彻底废除 `mkt_cross_asset_bar_daily`，离线拆出 `fx_bar_daily` / `commodity_spot_bar_daily` / `idx_global_bar_daily` / `rate_cn_yield_daily` / `rate_us_yield_daily` 等 34 张分品类纯 `instrument_id` 表与 `reference v3` 10 类 `asset_class`） · `local-222`（已核销，Phase G6 `C0–C3` 分级、DAG、空洞自愈与五维 SLO） · `local-223`（已核销，Phase G7 `pyrate-limiter` 出站限流统一、单栈日志与 Ruff `ASYNC`） · [local-204](local-204.md)（Stage S4 扩充 `cb_bar_daily` + `rate_exchange_repo_daily` 至 39 表及 `MacroRegimeEvaluator`） · [local-216](local-216.md)（Stage S5 盘前复核与信任闭环） · [ADR 0020](../../adr/0020-point-in-time-by-business-time-only.md) · [ADR 0021](../../adr/0021-lean-two-tier-data-lake-and-quant-platform-simplification.md)
- Blocked by：无（前置 `local-221` / `local-222` / `local-223` 均已核销；当前唯一无阻塞研发 Frontier，直接复用 `local-221` 定稿的 `reference v3` 10 类 `asset_class` 与 `AlignedLakeReader` 跨日历对齐代数、`local-222` 的熔断/空洞自愈框架以及 `local-223` 的 `pyrate-limiter` 零依赖限流器，零二次 SQLite DDL 重建）
- 创建：2026-12-22 · 更新：2026-12-23（`G8A` 已实施完成，进入 `G8B` 前置收口）
- GitHub 同步：无

---

## Problem Statement

通过对现有跨市场数据源（Tushare `fx_daily` / `index_global` / `sge_daily` / `fut_daily`、FRED、`eltdx`）与主流外部公开/免费数据源（Binance Vision、Yahoo Finance `v8`、Twelve Data Free、CNBC、华尔街见闻、腾讯、长桥、Stooq、Tiingo、EODHD、FMP、Finnhub）的逐一实机拨测与本地 `2010–2026` 回补分区核验，确认现行跨市场与实时行情层存在 **五大结构与数据源缺口**：

1. **大杂烩跨资产表设计与硬编码 ID 字典割裂，违背一等公民 `instrument_id` 正交原则**：
   - 旧表 `mkt_fx_commodity_bars_daily`（以及早期曾拟议的 `mkt_cross_asset_bar_daily`）将外汇、贵金属、原油甚至股指混塞进同一张杂烩表，以裸字符串 `symbol` / `category` 区分品种，既丢失专有品类度量列（如期货持仓量/结算价/主力合约号、加密货币成交额/笔数、债券收益率曲线期限），又导致 `packages/data/src/ditto_data/models/source_codes.py` 残留硬编码 `4_000_001` / `5_000_001` 字典及 `#451` “全球数据仅限展示、禁入决策”的历史妥协限制。
2. **核心跨市场历史品类与关键基准严重缺位，且存量外汇/贵金属仅有单边 `close`**：
   - **缺失美元指数 `DXY` 与在岸人民币 `USDCNY` 标准 OHLC**：现行 Tushare `fx_daily` 底层为单一零售外汇商 FXCM 报价，无美元指数 `DXY`、无在岸人民币 `USDCNY`（`USDCNH` 自 `2012-02` 起），且旧适配器仅抽取单列 `close`，丢弃了 `open / high / low` K 线形态并偶带周日开盘杂波；
   - **缺失全球核心期货与境内商品期货连续主力表**：无美股三大核心股指期货（`ES` 标普、`NQ` 纳指 100、`YM` 道指）、无 COMEX 黄金/白银/铜与原油连续期货（`GC / SI / HG / CL / BZ`），境内亦仅存中金所基差衍生表而未落盘境内期指（`IF / IH / IC / IM`）与大宗主力期货（`AU / AG / CU / SC / RB / I`）及上金所现货（`Au99.99`）标准日 K 线；
   - **缺失核心全球科技/恐慌指数与主流加密资产基准**：Tushare `index_global` 缺少 **`NDX`（纳斯达克 100）、`SOX`（费城半导体）、`VIX`（CBOE 恐慌指数）、`STOXX50E`（欧洲斯托克 50）**；全湖尚无主流加密流动性风向标 **`BTC`、`ETH`、`SOL`** 日线。
3. **缺少面向实盘盯市与盘前研判的六组全球实时行情看板（Tier 2 Live Dashboard）**：
   - `/markets` 尚无覆盖 **「3 加密（`BTC/ETH/SOL`）+ 3 美债收益率（`US2Y/US10Y/US30Y`）+ 黄金白银期货与现货 + 美元指数与核心外汇 + 全球各大核心指数 + 美股 3 核心指数期货（`ES/NQ/YM`）」** 的统一低延迟实时看板。
4. **外部免费/公开数据源质量参差不齐，若盲目堆砌多源爬虫极易引入静默坏死与高维护税**：
   - 实机拨测证实：**腾讯财经** `v_whDINIW`（美元指数）已静默冻结停更数月且缺 `USDCNH`；**华尔街见闻**虽现货外汇/金银为 0 延迟，但美股期指 `US500F.OTC` 滞后 18 小时、缺 `US2Y` 与期铜；**长桥与 Fuyao** 均无外汇、`DXY` 与商品期货；**Stooq** 全站已上线 SHA-256 Proof-of-Work 反爬挑战拦截（严禁触碰绕过）；**Tiingo / EODHD / FMP / Finnhub 免费层**分别存在历史仅到 2020 年、仅 1 年、仅 5 年或历史 K 线锁付费墙的硬伤；**Twelve Data 免费层**虽开放全部外汇与现货贵金属 19 年日线（`8/min, 800/day`），但其 `1,543` 个全球指数在免费层开放数为 **`0`**，且其 `8 WebSocket credits` 仅为受限 Demo 代码的 Trial 试用（不可用于生产实时流）。

---

## Solution

恪守 `AGENTS.md` **「简洁与必要性、零不必要付费源与零新增第三方生产依赖」** 铁律，**不引入 Databento、不引入 Twelve Data WebSocket、不引入脆弱网页爬虫**，将跨市场数据源极致收敛为 **「2 个已接入存量底座（`Tushare` + `FRED`）+ 3 个轻量 `httpx` HTTP JSON 适配器（`Binance Vision` + `Yahoo Finance v8` + 可选降级的 `Twelve Data Free REST`）+ 1 个实时看板批量网关（`CNBC Batch JSON` 配 `.venv` 内置 `eltdx` 零延迟增强热备）」**，按 **3 个正交原子 PR 批次（`G8A → G8B → G8C`）** 一次闭环：

1. **彻底去 `cross` 化与分品类纯 `instrument_id: Int64` 一等公民建模（衔接 `local-221` 34 表 → 扩充至 37 表）**：
   - 全生命周期零 `mkt_cross_asset_bar_daily` 表；所有跨市场与多资产标的统一注册入 `reference.instrument`（10 类正交 `asset_class`：`'stock' | 'etf' | 'index' | 'futures' | 'cb' | 'repo' | 'fx' | 'commodity' | 'crypto' | 'rate'`）分配全局唯一 `instrument_id: Int64`，多源原始代码（如 `.DXY`、`DX-Y.NYB`、`USD/CNH`、`USDCNH.FXCM`、`GC=F`、`@GC.1`、`GC00W`、`BTCUSDT`）全部归一化登记在 `reference.instrument_alias`，期货与对应现货基准通过 `reference.futures_product.spot_instrument_id` 强类型绑定，彻底清退 `source_codes.py` 硬编码整数区间字典。
2. **Tier 1 黄金数据湖 3 张新品类表落地 + 3 张存量跨市场表 16 年标准 OHLC 补齐（`34 → 37` 表，严格 PIT 跨日历 `available_date` 门控）**：
   - 新增 **`crypto_bar_daily`**（严格限定 `BTCUSDT / ETHUSDT / SOLUSDT`，走 `Binance Vision` 免 Key 官方网关）、**`fut_global_bar_daily`**（`ES / NQ / YM / GC / SI / HG / CL / BZ`，走 `Yahoo Finance v8` 16 年连续主力）与 **`fut_cn_bar_daily`**（`IF / IH / IC / IM` + `AU / AG / CU / SC / RB / I`，走 `Tushare fut_daily + fut_mapping`）；
   - 补齐并升级 **`fx_bar_daily`**（补 `DXY` 美元指数与在岸 `USDCNY`，以 `Twelve Data Free REST` 为 16 年标准 OHLC 主源、`Tushare fx_daily` 中间价 OHLC + `Yahoo v8` 为无 Key 自动降级与交叉核验源）、**`commodity_spot_bar_daily`**（`Twelve Data Free` + `Tushare fx_daily` 16 年 `XAUUSD / XAGUSD` 标准 OHLC，并纳管上金所 `sge_daily` `Au99.99 / Au(T+D) / Ag(T+D)`）及 **`idx_global_bar_daily`**（以 `Yahoo v8` 补齐 `NDX / SOX / VIX / STOXX50E` 并作全量全球指数热备）；
   - 解除旧 `#451` “展示-only” 限制：所有跨日历日线表统一持久化非空 `available_date = first_trading_day_strictly_after(trade_date)` 与 `max_staleness`，经 `AlignedLakeReader.query_aligned` 安全供能宏观择时与跨资产因子研究。
3. **Tier 2 纯内存态实时全球宏观/加密六组看板网关与 Web `/markets` V15 实时视图（物理隔离 Tier 1 Parquet）**：
   - 构建按需激活（前台打开时 `8s` TTL 单飞合并轮询，无活跃客户端 `60s` 后零后台请求）的纯内存 `LiveMarketOverviewService`：仅用 **`Binance Vision`（1 次请求拉 3 加密 0 延迟）+ `CNBC Batch JSON`（1 次 `|` 批量请求 `~450ms` 拉齐其余 25+ 标的）** 作为双主源，叠加 `.venv` 内置 **`eltdx`（提供期金 `GC00W`、期银 `SI00W`、道指期货 `YM00W`、富时 A50 `CNY0`、上金所 `Au99.99`、离岸/在岸人民币 0 延迟 TCP 直连，消除金银与道指期货的 10 分钟延迟）+ `Yahoo v8`** 单品种级陈旧度熔断自动接管；
   - 经 `ditto-contract-pipeline` 暴露 `/api/v1/markets/live-overview`，在 Web `/markets` 顶部与分栏呈现 V15 极细线六组实时行情矩阵（显式标注 `LIVE` / `10m DELAY` / `STALE` / `CLOSED` 与金银/股指期现价差）。

---

## User Stories

1. 作为追求领域模型纯净度的系统架构师，我希望彻底拒绝任何名为 `cross` 的大杂烩表，让加密（`crypto_bar_daily`）、美债（`rate_us_yield_daily`）、中债（`rate_cn_yield_daily`）、现货商品（`commodity_spot_bar_daily`）、全球期货（`fut_global_bar_daily`）、境内期货（`fut_cn_bar_daily`）、外汇与美元指数（`fx_bar_daily`）、全球指数（`idx_global_bar_daily`）与境内指数（`idx_bar_daily`）各自拥有职责单一的分品类表，且每一个品种在 `reference.instrument` 中拥有真实一等公民 `instrument_id: Int64`，在 `/instruments/$id`、自选观察池与研究面板中零特例通用。
2. 作为关注外资汇率与流动性环境的 A 股/ETF 投资者，我希望 `fx_bar_daily` 完整包含 16 年 **`DXY`（美元指数）**、**`USDCNH`（离岸人民币）**、**`USDCNY`（在岸人民币）** 及主流 G10 货币对的完整日频 `open, high, low, close` 标准 K 线，并在配置了 `Twelve Data` 免费 Key 时优先拉取机构聚合 OHLC（日耗仅 `~10/800 credits`），未配置 Key 时也能无缝回退至 `Tushare fx_daily`（`0.5 * (bid + ask)` 中间价 OHLC）+ `Yahoo v8` 正常运行。
3. 作为跟踪贵金属与大宗周期的研究者，我希望同时拥有 **现货金银（`commodity_spot_bar_daily`：`XAUUSD`、`XAGUSD`、上金所 `Au99.99`）** 与 **期货金银及核心大宗/期指（`fut_global_bar_daily`：`GC / SI / HG / CL / BZ / ES / NQ / YM`；`fut_cn_bar_daily`：`AU / AG / CU / SC / RB / I / IF / IH / IC / IM`）** 的 16 年日线，并通过 `reference.futures_product.spot_instrument_id` 直接关联计算期现基差与内外盘金银溢价。
4. 作为观察全球风险偏好共振的量化研究者，我希望 `idx_global_bar_daily` 补齐 Tushare 缺失的 **`NDX`（纳指 100）、`SOX`（费城半导体）、`VIX`（恐慌指数）、`STOXX50E`**，同时 `crypto_bar_daily` 仅精准收录 **`BTC`、`ETH`、`SOL`** 三大加密基准（不引入任何山寨币噪音），且全部严格按收盘时刻折算 A 股 `available_date`，零前视偷价。
5. 作为每天盘前与盘中查看 `/markets` 市场全局的工作站用户，我希望一眼看清 **6 大核心实时分组**——① **3 加密**（`BTC / ETH / SOL`）、② **3 美债收益率**（`US2Y / US10Y / US30Y` 及 `10Y-2Y` 利差）、③ **黄金白银期货与现货**（`XAUUSD / XAGUSD / GC / SI / Au99.99` 及期现价差）、④ **美元指数与核心外汇**（`DXY / USDCNH / USDCNY / EURUSD / USDJPY`）、⑤ **全球各大核心指数**（`SPX / NDX / DJI / SOX / VIX / HSI / HSTECH / N225 / KS11 / GDAXI / FTSE / STOXX50E`）、⑥ **美股 3 核心指数期货**（`ES / NQ / YM` 及富时 A50）。
6. 作为重视系统长期稳定与低维护成本的个人开发者，我希望实时看板主源收敛至极简批量请求（`Binance Vision` 1 请求 + `CNBC` 1 批量请求），**绝对不把实时快照写入 Tier 1 Parquet 数据湖**，对每个品种严格校验交易所报价时间戳 `quote_time`（识别静默停更并在超时/陈旧时按单品种自动切换至内置 `eltdx` 与 `Yahoo v8`），且在未打开看板页面时保持 **0 后台轮询请求**。

---

## Implementation Decisions（详细技术规格）

### 1. 极致精简的数据源架构矩阵与职责硬边界

全系统跨市场历史（Tier 1）与实时看板（Tier 2）严禁引入未经授权的新第三方包（100% 基于既有 `httpx`、`local-223` `pyrate-limiter`、`cachebox` 与 `.venv` 内置 `eltdx`），各数据源职责正交、互不越界：

```mermaid
flowchart TB
    subgraph S["极简外部与内置数据源（零新增付费源 · 零新增第三方 Python 包）"]
        TS["Tushare Pro (已接入)\nfut_daily / sge_daily / yc_cb / index_global / fx_daily"]
        FR["FRED (已接入)\nDGS2 / DGS10 / DGS30 美债 H.15"]
        TD["Twelve Data Free REST (可选 Key, 8/min · 800/day)\n外汇 + 现货金银 16y 标准 OHLC (禁用其 Trial WS)"]
        YH["Yahoo Finance v8 (免 Key HTTP JSON)\nDXY + 全球核心期货 ES/NQ/YM/GC/SI + NDX/SOX/VIX"]
        BN["Binance Vision (data-api.binance.vision 免 Key)\nBTCUSDT / ETHUSDT / SOLUSDT 1d + 实时 24hr"]
        CN["CNBC Batch Quote (quote.cnbc.com 免 Key)\n单请求 | 批量 25+ 跨资产实时快照 (~450ms)"]
        EX["eltdx.ExTdxClient (.venv 已内置 TCP)\nGC00W / SI00W / YM00W / CNY0 / Au99.99 / 外汇 0延迟"]
    end

    subgraph T1["Tier 1 黄金 Parquet 数据湖（分品类纯 instrument_id: Int64 · 严禁实时快照写入）"]
        L_CRYPTO["crypto_bar_daily (3 品种)"]
        L_RATE["rate_us_yield_daily & rate_cn_yield_daily"]
        L_SPOT["commodity_spot_bar_daily (XAUUSD / XAGUSD / Au99.99)"]
        L_FUT["fut_global_bar_daily & fut_cn_bar_daily"]
        L_FX["fx_bar_daily (DXY / USDCNH / USDCNY / G10)"]
        L_IDX["idx_global_bar_daily & idx_bar_daily (纯境内)"]
    end

    subgraph T2["Tier 2 纯内存实时看板网关（cachebox 8s 单飞缓存 · 按需激活 · 0 落盘）"]
        LIVE["LiveMarketOverviewService\n逐品种 quote_time 陈旧度熔断 + 单品种热备降级\n/api/v1/markets/live-overview -> Web /markets 六组看板"]
    end

    BN --> L_CRYPTO
    FR --> L_RATE
    TS --> L_RATE
    TD --> L_SPOT
    TS --> L_SPOT
    YH --> L_FUT
    TS --> L_FUT
    TD --> L_FX
    YH --> L_FX
    TS -.无Key兜底/核验.-> L_FX
    TS --> L_IDX
    YH --> L_IDX

    BN --> LIVE
    CN --> LIVE
    EX --> LIVE
    YH -.第二热备.-> LIVE
```

| 数据源 | 层级定位 | 限流与配额守卫（基于 `pyrate-limiter`） | 主责品类 | 严禁越界红线 |
|---|---|---|---|---|
| **`Tushare Pro`** | Tier 1 历史 & 日更 | 复用 `G6A` AIMD + `official_15000` 限流器 | `fut_cn_bar_daily`、`rate_cn_yield_daily`、上金所 `Au99.99`、20 个全球指数，以及 `fx_daily` 中间价 OHLC 备源 | 不再单独用单列 `bid_close` 冒充外汇/贵金属完整 K 线 |
| **`FRED`** | Tier 1 历史 & 日更 | `2 req/s`（已内置 `100,000` 行自动分页） | `rate_us_yield_daily`（`DGS2/10/30` 等美联储官方 H.15 序列）与美国宏观重述指标 | 不用于盘中实时看板 |
| **`Twelve Data Free REST`** | **仅 Tier 1 历史 & Wave 4 日更** | 严格限制 `6 req/min`（低于官方 `8/min` 留余量）+ 本地日计数器硬上限 `700 credits/day`（低于 `800/day`）；支持 `DITTO_DATA_TWELVEDATA_API_KEY` 可选配置 | `fx_bar_daily`（`USD/CNH, USD/CNY, EUR/USD, USD/JPY, GBP/USD, AUD/USD, USD/CAD`）与 `commodity_spot_bar_daily`（`XAU/USD, XAG/USD`）16 年标准 OHLC 主源（日更仅耗 `~10 credits/天`） | **严禁使用其 8 标的 Trial WebSocket**；**严禁请求其付费锁死的全球指数**；未配 Key 时优雅回退 `Tushare fx_daily + Yahoo v8` |
| **`Yahoo Finance v8`** | Tier 1 历史 & 日更 + Tier 2 第二热备 | `2 req/s` + 标准 User-Agent + `G6A` 三态熔断 | `fx_bar_daily` 中的 **`DXY`（`DX-Y.NYB`）**、`fut_global_bar_daily`（`ES=F, NQ=F, YM=F, GC=F, SI=F, HG=F, CL=F, BZ=F`）、`idx_global_bar_daily` 缺口补齐（`^NDX, ^SOX, ^VIX, ^STOXX50E`） | 严禁用 Yahoo `CNH=X` 拉历史（实测仅 1 根残缺 bar） |
| **`Binance Vision`** | Tier 1 历史 & 日更 + Tier 2 实时主源 | `data-api.binance.vision` 免 Key 公开网关，`5 req/s` | `crypto_bar_daily`（1d UTC K 线）与实时看板第 1 组（`/api/v3/ticker/24hr`），**严格锁死 `BTCUSDT, ETHUSDT, SOLUSDT` 三品种白名单** | 严禁扩展山寨币或合约资金费率杂表 |
| **`CNBC Batch Quote`** | **仅 Tier 2 实时看板主源** | 单飞合并 `>= 5s` 间隔，25+ 标的通过 `|` 合并为 **1 次 HTTP GET**（超时 `3.0s`） | 实时看板第 2～6 组（美债 `US2Y/10Y/30Y`、现货金银 `XAU=/XAG=`、`DXY`+外汇、全球指数、美股期指 `@SP.1/@ND.1/@DJ.1` 与期金期银 `@GC.1/@SI.1`） | **绝对禁止写入任何 Tier 1 Parquet 分区** |
| **`eltdx.ExTdxClient`** | **仅 Tier 2 实时 0 延迟增强 & 第一热备** | 复用连接池与 `3.0s` TCP 超时保护 | 为实时看板提供 **0 延迟** 期金 `GC00W`、期银 `SI00W`、道指期货 `YM00W`、富时 A50 `CNY0`、上金所 `Au99.99` 及 `USDCNH/USDCNY` 报价（升级替换 CNBC 的 10m 延迟期货报价，并在 CNBC 超时/陈旧时接管） | 不作 16 年外汇/海外期指历史回补源 |

---

### 2. Layer 1 主数据注册与 `source_codes.py` 硬编码退役规格（`G8A`）

直接写入 `local-221` `G5A` 已一次性建好的 `reference.sqlite v3`（`instrument` 支持 10 类 `asset_class`，`futures_product.spot_instrument_id` 允许可空外键，`instrument_alias` 支持多源别名），**零 SQLite `user_version` 变更**：

1. **清退 `source_codes.py` 硬编码整数 ID 映射**：
   - 删除 `COMMODITY_CODE_TO_INSTRUMENT_ID`（`5_000_001..`）、`VIX_CODE_TO_INSTRUMENT_ID`（`5_100_001`）、`FX_CODE_TO_INSTRUMENT_ID`（`4_000_001..`）等脱离 `reference.sqlite` 的魔法常量，以及旧 `#451` “全球参考展示-only” 阻断谓词；
   - 统一由 `ReferenceStore` 幂等种子注册器（`seed_cross_market_instruments`）按 `(asset_class, vendor_code)` 确定性分配并持久化 `instrument_id: Int64`，将所有外部源符号写入 `reference.instrument_alias`（`source IN ('tushare', 'fred', 'twelvedata', 'yahoo', 'binance', 'cnbc', 'eltdx')`）。
2. **六大跨市场品类标准主档清单（`reference.instrument` + `futures_product` + `instrument_alias`）**：

| 品类 (`asset_class`) | 规范 `ticker`（主档唯一展示代码） | `market_region` / `exchange` / `currency` | 多源别名映射（`instrument_alias`） | 归属 Tier 1 历史表 |
|---|---|---|---|---|
| **`crypto`** (3) | `BTCUSDT`, `ETHUSDT`, `SOLUSDT` | `GLOBAL` / `BINANCE` / `USDT` | `binance`: `BTCUSDT, ETHUSDT, SOLUSDT` | `crypto_bar_daily` |
| **`rate`** (美债 + 中债) | 美债：`US3M, US2Y, US5Y, US10Y, US30Y`<br>中债：`CN1Y, CN2Y, CN5Y, CN10Y, CN30Y` | `US` (`UST`, `USD`)<br>`CN` (`CCDC`, `CNY`) | `fred`: `DGS3MO, DGS2, DGS5, DGS10, DGS30`<br>`cnbc`: `US3M, US2Y, US5Y, US10Y, US30Y`<br>`tushare`: `1011000.IB` 期限映射 | `rate_us_yield_daily`<br>`rate_cn_yield_daily` |
| **`commodity`** (现货) | `XAUUSD`（伦敦现货金）、`XAGUSD`（伦敦现货银）、`AU9999`（上金所黄金现货）、`AUTD`、`AGTD` | `GLOBAL` (`OTC`, `USD`)<br>`CN` (`SGE`, `CNY`) | `twelvedata`: `XAU/USD, XAG/USD`<br>`tushare`: `XAUUSD.FXCM, XAGUSD.FXCM, Au99.99, Au(T+D), Ag(T+D)`<br>`cnbc`: `XAU=, XAG=` · `eltdx`: `46:Au99.99` | `commodity_spot_bar_daily` |
| **`futures`** (全球 + 境内连续主力) | 全球：`ES, NQ, YM`（美股 3 期指）、`GC, SI`（COMEX 金银）、`HG, CL, BZ`<br>境内：`IF, IH, IC, IM`、`AU, AG, CU, SC, RB, I` | `US/GLOBAL` (`CME/CBOT/COMEX/NYMEX/ICE`, `USD`)<br>`CN` (`CFFEX/SHFE/INE/DCE`, `CNY`) | `yahoo`: `ES=F, NQ=F, YM=F, GC=F, SI=F, HG=F, CL=F, BZ=F`<br>`cnbc`: `@SP.1, @ND.1, @DJ.1, @GC.1, @SI.1, @HG.1, @CL.1, @LCO.1`<br>`eltdx`: `16:GC00W, 16:SI00W, 16:HG00W, 17:CL00W, 17:BZ00W, 18:YM00W`<br>`tushare`: `fut_mapping` 主力合约；`futures_product.spot_instrument_id` 分别指向 `SPX/NDX/DJI/XAUUSD/XAGUSD/000300.SH/AU9999` | `fut_global_bar_daily`<br>`fut_cn_bar_daily` |
| **`fx`** (美元指数 + 外汇) | `DXY`（美元指数）、`USDCNH`、`USDCNY`、`EURUSD`、`USDJPY`、`GBPUSD`、`AUDUSD`、`USDCAD` | `GLOBAL` (`ICE/OTC`) / `CN` (`CFETS`) | `yahoo`: `DX-Y.NYB, CNY=X, EURUSD=X, JPY=X, GBPUSD=X, AUDUSD=X, CAD=X`<br>`twelvedata`: `USD/CNH, USD/CNY, EUR/USD, USD/JPY, GBP/USD, AUD/USD, USD/CAD`<br>`tushare`: `*.FXCM` · `cnbc`: `.DXY, CNH=, CNY=, EUR=, JPY=, GBP=, AUD=` · `eltdx`: `10:USDCNH, 10:USDCNY` | `fx_bar_daily` |
| **`index`** (全球核心指数) | `SPX, NDX, DJI, RUT, SOX, VIX`、`HSI, HSTECH`、`N225, KS11, TWII`、`GDAXI, FTSE, FCHI, STOXX50E`（及富时 A50 实时 `XIN9`） | `US / HK / GLOBAL` | `tushare`: `index_global` 20 代码<br>`yahoo`: `^GSPC, ^NDX, ^DJI, ^RUT, ^SOX, ^VIX, ^HSI, ^N225, ^KS11, ^TWII, ^GDAXI, ^FTSE, ^FCHI, ^STOXX50E`<br>`cnbc`: `.SPX, .NDX, .DJI, .VIX, .HSI, .HSTECH, .N225, .KS11, .GDAXI, .FTSE, .FCHI, .STOXX50E` · `eltdx`: `12:CNY0, 12:A_NDX, 12:A_SOX, 27:HZ5017` | `idx_global_bar_daily`<br>（境内指数留 `idx_bar_daily`） |

---

### 3. Tier 1 黄金数据湖跨市场表精确 Schema 与 PIT 时间语义契约（`G8B`，`34 → 37` 表）

#### 3.1 新增 3 张分品类表 + 补齐 3 张存量分品类表精确规格

| 表序号 | 域 | 规范单数表名 | 状态 | 物理路径模板 | 波次 | 拓扑与 PIT 可见语义 | `criticality` / `authority` / `max_staleness` | 精确主键（PK） | 精确业务列契约（全表纯 `instrument_id: Int64`，0 `ticker`/`source` 列） |
|---|---|---|---|---|---|---|---|---|---|
| **35** | **Crypto** | **`crypto_bar_daily`** | **本票新增** | `crypto/bar_daily/{year}.parquet` | `wave4` | `_daily`（UTC `00:00`=`08:00 CST` 收盘，`available_date = strict_after(trade_date)`） | `C2` / `vendor_modeled` / `7d` | `(instrument_id, trade_date)` | `instrument_id, trade_date, available_date, open, high, low, close, pre_close, volume, quote_amount, trade_count, change_rate` |
| **36** | **Futures** | **`fut_global_bar_daily`** | **本票新增** | `fut/global_bar_daily/{year}.parquet` | `wave4` | `_daily`（欧美隔夜收盘，`available_date = strict_after(trade_date)`） | `C2` / `statutory_exchange` / `15d` | `(instrument_id, trade_date)` | `instrument_id, trade_date, available_date, open, high, low, close, pre_close, volume, change_rate` |
| **37** | **Futures** | **`fut_cn_bar_daily`** | **本票新增** | `fut/cn_bar_daily/{year}.parquet` | `wave1` | `_daily`（境内 `15:00/15:15` 日盘收盘，`POST_CLOSE`） | `C2` / `statutory_exchange` / — | `(instrument_id, trade_date)` | `instrument_id, trade_date, dominant_contract, open, high, low, close, settle, pre_close, pre_settle, volume, amount, open_interest, change_rate, is_roll_day` |
| *(19)* | **FX** | **`fx_bar_daily`** | `G5` 建表 → **本票补齐 `DXY/USDCNY` 与 16y OHLC** | `fx/bar_daily/{year}.parquet` | `wave4` | `_daily`（纽约 `17:00 EST` 收盘，`available_date = strict_after(trade_date)`） | `C2` / `vendor_modeled` / `15d` | `(instrument_id, trade_date)` | `instrument_id, trade_date, available_date, open, high, low, close, pre_close, change_rate` |
| *(20)* | **Commodity** | **`commodity_spot_bar_daily`** | `G5` 建表 → **本票补齐 16y 金银 OHLC + 上金所现货** | `commodity/spot_bar_daily/{year}.parquet` | `wave4` | `_daily`（伦敦/纽约隔夜及上金所 `15:30` 晚于 A 股收盘，统一 `available_date = strict_after(trade_date)`） | `C2` / `statutory_exchange` / `15d` | `(instrument_id, trade_date)` | `instrument_id, trade_date, available_date, open, high, low, close, pre_close, volume, amount, change_rate`（OTC 现货无成交量列置 `Null`） |
| *(12)* | **Index** | **`idx_global_bar_daily`** | `G5` 建表 → **本票补齐 `NDX/SOX/VIX/STOXX50E` 与 Yahoo 双源** | `idx/global_bar_daily/{year}.parquet` | `wave4` | `_daily`（跨时区收盘，统一 `available_date = strict_after(trade_date)`） | `C2` / `statutory_exchange` / `15d` | `(instrument_id, trade_date)` | `instrument_id, trade_date, available_date, open, high, low, close, pre_close, volume, amount, change_rate` |

#### 3.2 四条跨市场 PIT 与数据清洗硬约束

1. **严格的跨时区 `available_date` 零偷价折算**：
   - `Binance` 加密日线 `[00:00 UTC, 24:00 UTC)` 的 `openTime` 日期记为 `trade_date = t`，其真实收盘时刻为次日 `t + 1` 早晨 `08:00 CST`（早于 A 股 `09:00 PRE_OPEN` 集合竞价 1 小时，但晚于 `t` 日 A 股 `15:00 POST_CLOSE`）；纽约外汇/COMEX/美股在 `t + 1` 凌晨 `04:00–06:00 CST` 收盘；上金所 `sge_daily` 在 `t` 日 `15:30 CST` 收盘（晚于 A 股 `15:00` 股票收盘 30 分钟）；
   - 因此上述五张表（`crypto_bar_daily`、`fut_global_bar_daily`、`fx_bar_daily`、`commodity_spot_bar_daily`、`idx_global_bar_daily`）**100% 统一采用 `available_date = trading_calendar.first_trading_day_strictly_after(trade_date)`**：
     - 在 `POST_CLOSE(t)` 评估 A 股特征时，仅可见 `trade_date <= t - 1` 的外盘/加密/上金所日线；
     - 在 `PRE_OPEN(t + 1)`（早盘 `09:00`）评估时，`trade_date = t` 的隔夜外盘与今晨 `08:00 CST` 刚收完的加密日线自动合法可见；
     - 遇到国庆/春节长假（如 A 股休市 7 天、外盘/加密正常交易 5–7 天），长假期间所有行的 `available_date` 均折算至节后首个 A 股交易日 `D_open`——`AlignedLakeReader.query_aligned` 在同一 `(instrument_id, available_date)` 上先按 `trade_date` 升序取最新一日 `keep="last"` 再做有界 `backward join_asof`，确保节后首日精准拿到长假最后一天的最新外盘收盘价，零跳空丢失！
2. **外汇与贵金属周末杂波清洗与双源一致性核验**：
   - `Twelve Data` 与 `Tushare fx_daily` 在周六/周日零流动性时段偶发产生极窄幅开盘残行：入湖清洗层统一剔除周六（`weekday == 6`）及无实质波动的周日残影行，或将周日晚间亚太开盘归并非重叠标准外汇交易日，并强制校验 `low <= open <= high` 且 `low <= close <= high`；
   - 当未配置 `DITTO_DATA_TWELVEDATA_API_KEY` 或配额触顶时，采集器自动无感降级至 `Tushare fx_daily`（取 `open = 0.5 * (bid_open + ask_open)` 等中间价四元组）+ `Yahoo v8`（`DXY` / `CNY=X`），并在 `lake_generation.source` 忠实记录实际来源。
3. **连续主力期货换月标记与不篡改历史实价原则**：
   - `fut_cn_bar_daily` 基于 Tushare `fut_mapping` 精确拼接当日主力合约真实未复权 `open/high/low/close/settle` 并标记 `is_roll_day = (dominant_contract != prev_dominant_contract)`，**不在 Tier 1 黄金表对期货价格做反向后复权平移**（否则每次换月都会全量篡改过去 16 年历史价格并触发 `G6B` 历史防篡改熔断；价差展期收益由 `fut_index_basis_daily` 或策略层在 `is_roll_day` 因果核算）；
   - `fut_index_basis_daily` 的上游硬依赖在 `G8B` 升级为 `hard_dependencies = ("idx_bar_daily", "fut_cn_bar_daily")`，消除重复拉取中金所 `fut_daily`。
4. **全部纳入 `G6` 韧性与监控底座**：
   - 新增与升级表 100% 接入 `LakePartitionWriter`（`statistics="full"`, `data_page_size=65_536`）、`DataLakeBootstrap`、`DataLakeDoctor`（`37/37` 水位、主键、外键存在性与非加密跨日历表的陈旧度监控）及 `schema_dictionary.py` 因子命名空间（`fx.*`、`cmdty.*`、`fut.*`、`crypto.*`、`rate.*`、`gidx.*`）。

---

### 4. Tier 2 实时全球宏观与加密六组看板架构规格（`G8C`）

#### 4.1 后端内存态聚合器（`LiveMarketOverviewService`）

- **物理隔离硬护栏**：代码置于 `packages/data/src/ditto_data/live/` 与 `packages/application/src/ditto_application/queries/live_market_overview.py`，仅持有内存 `cachebox.TTLCache(maxsize=4, ttl=8.0)` 与 `last_good_snapshot` 内存字典，**零 `LakePartitionWriter` 依赖（由 `tach.toml` / 架构单测保证实时模块不导入 `ditto_data.lake.writer`）**。
- **按需激活与单飞防惊群（Zero-Idle-Polling）**：
  - 不注册任何 7×24 后台定时轮询任务！仅在 HTTP `GET /api/v1/markets/live-overview` 请求到达且 `TTLCache` 已过期（`> 8s`）时，在单飞 `asyncio.Lock` 保护下并发执行两路轻量请求（总墙钟耗时 `< 600ms`）：
    1. `BinanceVisionClient.fetch_24hr_tickers(["BTCUSDT", "ETHUSDT", "SOLUSDT"])`（1 次异步 HTTP GET）；
    2. `CnbcBatchQuoteClient.fetch_batch_quotes(CNBC_DASHBOARD_SYMBOLS)`（1 次 `|` 拼接异步 HTTP GET，拉回 25+ 标的）+ 线程池受控 `eltdx` 快速快照（`GC00W, SI00W, YM00W, CNY0, Au99.99, USDCNH, USDCNY`，`1.5s` 超时预算，超时不阻塞主响应）。
- **逐标的陈旧度状态机与单品种级热备自动接管**：
  - 每个品种根据其交易时段表（7×24 加密、23×5 CME 期货/外汇/现货金银、亚欧美股市开盘时段）判定当前是否处于 `expect_active_trading`：
    - 若主源报价成功且 `is_realtime == True` 且（非开市时段或 `age_seconds <= 180`）→ `freshness_state = "live"`（或休市态 `"market_closed"`）；
    - 若主源为 CME 免费合规延迟流（如 CNBC `@SP.1 / @ND.1`，`is_realtime == False`）且 `age_seconds <= 1200` → `freshness_state = "delayed_10m"`（注：`GC / SI / YM` 若 `eltdx` 返回新鲜 `<= 180s` 报价，自动优先采用 `eltdx` 升格为 `"live"`！）；
    - 若主源超时、字段缺失或开市时段 `age_seconds` 超限（识别静默停更！）→ 立即对该缺失/陈旧品种触发 `eltdx` / `YahooChartClient` 单品种兜底；若兜底成功则标注对应备用 `source_badge`，若全源均超龄则回退内存 `last_good_snapshot` 并强制置 `freshness_state = "stale"`（前端琥珀色警示，绝不伪装成新鲜实时价）。

#### 4.2 `/api/v1/markets/live-overview` AIP-140 契约与 Web `/markets` 六组看板视图

- **HTTP 契约（严守 [全栈命名、Schema、API 与深模块规范](../../architecture/naming-schema-and-api-standards.md) Google AIP-140 量纲）**：
  - 路由：`GET /api/v1/markets/live-overview`（只读幂等查询，不接收 `QueryClock` 历史回放参数，响应顶层显式携带 `fetched_at: datetime` UTC `Z` 与 `degraded_sources: list[str]`）；
  - 单标的条目 `LiveMarketQuoteItem`：
    - `instrument_id: int`、`ticker: str`、`name: str`、`asset_class: str`、`group_key: Literal["crypto", "us_treasury_yield", "precious_metal", "fx_and_dxy", "global_index", "us_index_futures"]`；
    - `last_price: float`（收益率类品种存 `0..1` 小数如 `0.0425`，前端格式化为 `4.25%`）、`change_amount: float | None`、`change_rate: float | None`（`0..1` 比率，零 `_pct`）、`day_high: float | None`、`day_low: float | None`；
    - `quote_time: datetime | None`（UTC `Z`）、`freshness_state: Literal["live", "delayed_10m", "stale", "market_closed"]`、`source_badge: str`；
    - `paired_spread_bps_or_points: float | None`（用于期金 vs 现货金、期银 vs 现货银、美债 `10Y-2Y` 利差、离岸-在岸 `CNH-CNY` 汇差直读）。
- **Web `/markets` V15 空间建筑与排印呈现（零嵌套圆角卡，极细线 `HairlineBand` + 分组矩阵）**：
  - 在 `/markets` 页面接入 `liveMarketOverviewQueryOptions`（仅页面挂载且浏览器标签页 `document.visibilityState === 'visible'` 时启用 `refetchInterval: 10_000`，切后台自动暂停轮询！）；
  - 严格按 **6 大核心分组** 清晰排布（全部数字采用 `.ditto-figure` / `tabular-nums` 等宽对齐，点击任意具备 Tier 1 历史表的品种可直接跳入 `/instruments/$id` 查看 16 年日 K 线）：
    1. **加密核心（3）**：`BTC`、`ETH`、`SOL`；
    2. **美债收益率（3 + 利差）**：`US2Y`、`US10Y`、`US30Y`（附 `10Y-2Y` 期限利差 `bp`）；
    3. **黄金白银（现货 + 期货）**：伦敦现货金 `XAUUSD`、COMEX 期金 `GC`（附期现价差）、伦敦现货银 `XAGUSD`、COMEX 期银 `SI`、上金所 `Au99.99`；
    4. **美元指数与外汇**：`DXY`、`USDCNH`、`USDCNY`（附离岸在岸点差）、`EURUSD`、`USDJPY`、`GBPUSD`、`AUDUSD`；
    5. **全球各大核心指数**：美股 `SPX / NDX / DJI / SOX / VIX`、亚太 `HSI / HSTECH / N225 / KS11`、欧洲 `GDAXI / FTSE / STOXX50E`；
    6. **美股 3 核心指数期货（+ A50）**：`ES`（标普期指）、`NQ`（纳指 100 期指）、`YM`（道指期指）、`XIN9/CNY0`（富时中国 A50 期指）；
  - 每组/每行右上角克制呈现状态微胶囊：`LIVE`（翠绿细点）、`10M`（中性灰标，提示 CME 免费延迟口径）、`STALE`（琥珀警示）、`休市`（弱化次级色）。

---

## 逐批次原子执行计划与量化退场门（Step-by-Step Execution Plan）

| 批次 | 主要触达模块 / 文件范围 | 有序执行步骤 | 验证命令与量化退场门（Exit Criteria） |
|---|---|---|---|
| **`G8A`**<br>跨市场精简客户端底座 + 6 大品类主档种子注册 + `source_codes.py` 硬编码退役 | - `packages/data/src/ditto_data/sources/{binance,yahoo,twelvedata,cnbc}/`<br>- `packages/data/src/ditto_data/config/settings.py`（新增可选 `twelvedata_api_key`）<br>- `packages/data/src/ditto_data/reference/cross_market_seed.py`<br>- `packages/data/src/ditto_data/models/source_codes.py` | 1. 基于 `httpx` + `pyrate-limiter` + `failure_detail()` 脱敏实现 4 个零第三方新增依赖的窄客户端：`BinanceVisionClient`（锁死 3 币白名单）、`YahooChartClient`（`v8/finance/chart`）、`TwelveDataClient`（`6/min` + `700/day` 硬配额保护 + Key 脱敏 + 无 Key 优雅跳过）、`CnbcBatchQuoteClient`（`|` 批量解析与 `last_time` / `realTime` 提取）<br>2. 实现幂等 `seed_cross_market_instruments(reference_store)`：向 `reference v3` 的 `instrument`、`instrument_alias`、`futures_product` 注册全部 6 大品类标准主档与多源别名（含期现 `spot_instrument_id` 绑定）<br>3. 清退 `source_codes.py` 中的 `4_000_001` / `5_000_001` 硬编码字典与 `#451` 展示-only 阻塞分支，将全仓消费者统一切向 `ReferenceStore` 别名解析 | - `uv run --no-sync pytest packages/data/tests -q`<br>- `task arch-check`<br>- `task check`<br>- **退场门**：<br>  1. `TwelveDataClient` 密钥在任何异常/HTTP 日志中 100% `<redacted>`，无 Key 或超日配额时确定性触发降级信号不崩溃；`BinanceVisionClient` 传入非白名单币种直接抛契约异常<br>  2. `seed_cross_market_instruments` 二次运行 100% 幂等 `instrument_id` 不漂移，多源别名反查 `O(1)` 命中<br>  3. `source_codes.py` 零硬编码 `4_000_00*` / `5_000_00*` 整数常量 |
| **`G8B`**<br>3 张新品类表（`34→37` 表）+ 3 张存量表 16y OHLC 补齐 + PIT 对齐与实机回补 | - `packages/data/src/ditto_data/lake/{layout.py,contracts.py,schemas.py}`<br>- `packages/data/src/ditto_data/ingestion/fetchers/{crypto.py,futures.py,fx_commodity.py,indices.py}`<br>- `packages/data/src/ditto_data/dq/{doctor.py,rules/*.yml}`<br>- `packages/features/src/ditto_features/panel/schema_dictionary.py` | 1. 在 `LAKE_DATASET_SPECS` / `LAKE_FIELD_CONTRACTS` 注册第 35–37 表 `crypto_bar_daily`、`fut_global_bar_daily`、`fut_cn_bar_daily`，并将 `fut_index_basis_daily` 硬依赖收口至 `("idx_bar_daily", "fut_cn_bar_daily")`<br>2. 升级 `fx_bar_daily`（`Twelve Data` 主源 + `Tushare fx_daily` 中间价兜底 + `Yahoo` `DXY`/`USDCNY` + 周末杂波过滤）、`commodity_spot_bar_daily`（16y `XAUUSD/XAGUSD` OHLC + 上金所 `sge_daily` `Au99.99`）、`idx_global_bar_daily`（`Yahoo` 补齐 `NDX/SOX/VIX/STOXX50E` 及热备）采集器<br>3. 统一固化 `available_date = first_trading_day_strictly_after(trade_date)` 与长假同 `available_date` 取最新 `trade_date` 折叠规则，扩展 `schema_dictionary.py`、`DataLakeBootstrap` 与 `DataLakeDoctor`（`37/37`）<br>4. 在本机执行新增/升级跨市场表的 `2010–2026` 16 年历史回补并过 `ditto data doctor` 37/37 终验 | - `task pit`<br>- `task check`<br>- `ditto data doctor`<br>- **退场门**：<br>  1. `len(LAKE_DATASET_SPECS) == 37`，全湖 0 张 `cross` 表，所有 37 表主键 `instrument_id` 100% 存在于 `reference.instrument`<br>  2. `@pytest.mark.pit` 验证：① `t` 日收盘评估不可见当晚美股/外汇及次晨 `08:00` 才收完的加密日线；② 国庆 7 天长假复牌首日 `PRE_OPEN` 精准对齐长假最后一日外盘/加密收盘价；③ `low <= open, close <= high` 100% 成立<br>  3. 本机 `2010–2026` 跨市场 16 年数据回补落盘，独立 `ditto data doctor` 37/37 全绿 |
| **`G8C`**<br>Tier 2 实时六组看板网关 + `/api/v1/markets/live-overview` 契约 + Web `/markets` V15 看板 | - `packages/data/src/ditto_data/live/aggregator.py`<br>- `packages/application/src/ditto_application/queries/live_market_overview.py`<br>- `apps/backend/src/ditto_apps/{models/markets.py,api/routes/markets.py}`<br>- `contracts/openapi/`<br>- `apps/web/src/features/markets/` | 1. 实现纯内存按需激活 `LiveMarketOverviewService`（`8s` `cachebox` TTL + 单飞 `asyncio.Lock`）：并发拉取 `Binance Vision`（3 加密）+ `CNBC Batch`（25+ 标的）+ `eltdx`（金银/道指期货/A50/`Au99.99` 0 延迟增强），内置逐品种 `quote_time` 陈旧度校验与 `eltdx -> Yahoo v8 -> last_good_snapshot(stale)` 自动降级<br>2. 添加架构门禁断言 `ditto_data.live` 零导入 `LakePartitionWriter`（物理隔离 Tier 1 / Tier 2）<br>3. 按 `ditto-contract-pipeline` 暴露 `GET /api/v1/markets/live-overview`（AIP-140 `0..1` 比率），生成前端 schema/transport/adapter<br>4. 在 Web `/markets` 落地 V15 极细线 6 大分组实时看板（标签页后台隐藏自动停轮询，`LIVE / 10M / STALE / 休市` 状态胶囊、期现价差/`10Y-2Y` 利差直读、点击直达 `/instruments/$id`），并通过 Chromium 几何与双主题像素门禁 | - `task arch-check`<br>- `task check-contract`<br>- `task verify-push -- --full`<br>- **退场门**：<br>  1. 6 大分组（3 加密、3 美债、金银期现、`DXY`+外汇、全球核心指数、美股 3 期指）100% 齐备，单次刷新上游 HTTP 请求 `<= 2` 次（CNBC 1 批量 + Binance 1 批量）<br>  2. 故障注入测试：模拟 CNBC 超时或某品种 `last_time` 停滞 4 个月（腾讯式静默坏死），系统自动切 `eltdx / Yahoo` 或标 `stale`，绝不把死数据标为 `live`，且对 Tier 1 Parquet 产生 **0 字节写入**<br>  3. Web `/markets` 在 Mist/Carbon 双主题下 0 嵌套圆角卡、0 横向溢出、隐藏标签页 0 轮询请求，全栈 CI 全绿 |

---

## Testing Decisions

- **好测试的标准**：围绕跨时区 PIT 因果边界、多源故障/静默停更自动降级、Tier 1 与 Tier 2 物理零污染、以及 AIP-140 量纲同构编写外部可观测断言，不绑死上游 HTML/内部私有缓存键名。
- **收敛至 3 处既有最高层测试接缝（零新增测试接缝）**：
  1. **接缝 1：跨市场 PIT 时间对齐、多源降级与 `DataLakeDoctor` 契约接缝（`ditto_data` + `ditto_features`）**
     - `@pytest.mark.pit` 验证加密（UTC `00:00` 收盘）、欧美期货/外汇/指数（隔夜收盘）、上金所（`15:30` 收盘）与境内期货（`15:00/15:15` `POST_CLOSE`）在 `PRE_OPEN` / `POST_CLOSE` 双相位及 7 天长假跨日历下的可见性与零偷价；
     - `respx` 模拟 `Twelve Data` 未配 Key / 日配额触顶 `429` 时自动无缝切至 `Tushare fx_daily` 中间价 OHLC + `Yahoo v8`；验证周末零流动性杂波剔除与 OHLC 不等式守卫。
  2. **接缝 2：Tier 2 实时看板聚合网关与 `/api/v1/markets/live-overview` ASGI 契约接缝（`ditto_application` + `apps/backend`）**
     - 验证并发 10 个客户端同时请求 `/api/v1/markets/live-overview` 时单飞锁仅向下游发起 1 轮批量请求；
     - 模拟 CNBC 超时、JSON 结构变化或单标的 `quote_time` 过期时，`eltdx`（0 延迟替换期金/期银/YM）与 `Yahoo v8` 单品种级接管及 `stale` 标记行为；断言全程 `data/lake/` 修改时间为 0 变动。
  3. **接缝 3：前端 `/markets` 六组实时看板 ViewModel 与 V15 浏览器几何/像素门禁接缝（`contracts/openapi` + `apps/web`）**
     - 验证收益率/涨跌幅 `0..1` AIP-140 比率渲染、期现价差与 `10Y-2Y` `bp` 计算、`visibilitychange` 后台停轮询及 Mist/Carbon 双主题视觉工艺门禁。
- **先例参考**：复用 `test_lake_query_service_pit.py`、`test_client_unit.py`、`test_openapi_naming_and_aip140_standards.py` 与 `v15-visual-craft.spec.ts`。

---

## Out of Scope

- **不引入 Databento 等高价商业期货/Tick 订阅源**（当前个人量化日频研究与看板监控由精简免费/存量源 100% 满足；客户端协议保持窄接口，未来实盘若有秒级 CME 期指需求可平滑插拔替换）。
- **不使用 Twelve Data 的 8 标的 Trial WebSocket，也不请求其付费锁死的指数端点**。
- **不扩展除 `BTC`、`ETH`、`SOL` 以外的任何长尾加密货币**，亦不连接任何加密货币交易所下单接口。
- **绝不将 Tier 2 实时快照（CNBC / `eltdx` 盘中价）写入 Tier 1 黄金 Parquet 数据湖**。
- **零新增第三方生产依赖包**，零新增 SQLite `PRAGMA user_version` 迁移。

---

## Further Notes

- **与上下游主线票据的精确衔接**：
  1. **`local-221`（Phase G5）**：已在 `G5A` 的 `reference.sqlite v3` 一次性纳入 `'crypto'` 与 `'rate'` 等全部 10 类 `asset_class` 及可空 `futures_product.spot_instrument_id`，并在 `G5B-2 / G5D` 彻底取消 `mkt_cross_asset_bar_daily`，直接从现有本地 27 表零网络离线拆出 `fx_bar_daily`、`commodity_spot_bar_daily`、`idx_global_bar_daily`、`rate_cn_yield_daily`、`rate_us_yield_daily`（共 **34 表**），确保 `G8` 绝无二次拆表返工；
  2. **本票 `local-224`（Phase G8）**：在 `local-222`（G6 摄取自愈）与 `local-223`（G7 `pyrate-limiter` + 单栈日志）核销之后落地，将 Tier 1 黄金湖扩充并补齐至 **37 张分品类纯 `instrument_id` 表**，同时交付 Tier 2 六组实时看板；
  3. **[local-204](local-204.md)（Stage S4）& [local-216](local-216.md)（Stage S5）**：`S4A` 的 `MacroRegimeEvaluator` 直接通过 `AlignedLakeReader` 消费 `rate_cn_yield_daily`、`rate_us_yield_daily`、`fx_bar_daily`（`DXY/USDCNH`）与 `idx_global_bar_daily`（`VIX`），`S4C` 再新增 `cb_bar_daily` 与 `rate_exchange_repo_daily` 收官 **39 张正交黄金 Parquet 表** 直达 `v0.1.0`。

---

## 交接记录

### 2026-12-23 · `G8A` 批次交付

- **范围与实现**：
  - 新增 4 个零新增第三方依赖的窄 HTTP JSON 客户端与共享组件：`packages/data/src/ditto_data/sources/circuit_breaker.py`（从 Tushare 抽离为跨源唯一权威三态滑动窗口熔断器）、`ditto_data.sources.binance`（`BinanceVisionClient` 锁死 `BTCUSDT/ETHUSDT/SOLUSDT` 白名单、分页防停滞、`5 req/s` 同步+异步节流）、`ditto_data.sources.yahoo`（`YahooChartClient` 禁 `CNH=X` 历史、`-1d/+2d` UTC 窗口补边、OHLC 包络夹紧、三态熔断 `HALF_OPEN` 取消安全锁）、`ditto_data.sources.twelvedata`（`TwelveDataClient` 仅允许 FX/现货金银、禁付Global Index、`6/min` + `700/day` 硬配额与上游日 429 锁存、无 Key 零请求优雅降级、`Authorization: apikey` 头传递 + 全路径 `<redacted>` 脱敏）、`ditto_data.sources.cnbc`（`CnbcBatchQuoteClient` 单请求 `|` 批量、收益率 `change` 同步折算 `0..1` AIP-140 量纲、naive 时间 fail-closed、非有限数过滤）；
  - 升级 `ReferenceStore` 内存快照缓存 `vendor_code_to_id` 与 `aliases_by_source_code`，使 `resolve_instrument_id` 实现真 O(1) 内存命中，并新增单事务 `upsert_aliases`；落地幂等 6 大跨市场品类主档种子器 `packages/data/src/ditto_data/reference/cross_market_seed.py`（覆盖 3 加密、10 利率、5 现货商品、8 外汇含 `DXY/USDCNY`、20+ 全球指数含 `NDX/SOX/VIX/STOXX50E`、18 境内外期货与 `futures_product.spot_instrument_id` 绑定，且自动原地规范化存量 G5 `HKTECH`/`CSX5P` 零分裂）；
  - 清退 `source_codes.py` 全部 `4_000_00*` / `5_000_00*` / `5_100_00*` 硬编码整型字典与 `MetalTushareAdapter.METAL_CODE_TO_INSTRUMENT_ID`，全仓适配器与查询门面（`FxTushareAdapter`、`MetalTushareAdapter`、`CommodityFredAdapter`、`FXQueryFacade`、`CommodityQueryFacade`）统一切向 `ReferenceReaderPort` 别名解析并做资产域校验；解除 `PublishedMarketContextSource` 旧 `#451` 全球指数展示-only 阻断（以 PIT 可见的 `idx_global_bar_daily` 安全输出 `global_return_1d`）；
  - 接线 `DataSourceSettings.twelvedata_api_key`（`DITTO_DATA_TWELVEDATA_API_KEY` > `TWELVEDATA_API_KEY` > keyring > `data_source.env`），同步 `tach.toml` 与配置/可观测性文档。
- **三轴审查与修复**：完成 Standards / Spec / Correctness 并行首审，集中修复 9 项正确性与规格边界（`Yahoo` `HALF_OPEN` 取消锁泄漏与 4xx 双释放 TOCTOU、`G5` `HKTECH`/`CSX5P` 原地规范化、CNBC 收益率 `change` 100× 量纲修正、`Yahoo` `period1` `-1d` BST 边界、Binance/TwelveData 分页 fail-closed、`NaN`/`Inf` 防护与 OHLC 包络、`MinIntervalThrottle.await_wait()` 异步节流、空 `instrument_ids` 短路与资产域隔离、`TwelveData` 付费指数拦截/先脱敏后截断/日 429 配额锁存）并补齐全部回归测试。
- **下一步**：`G8A` 已随 PR #112（`07c0eee7a`）合入 `main`，解锁 **`G8B`**。

### 2026-12-23 · `G8B` 批次交付

- **范围与实现**：
  - 将 Data Lake v2 Tier 1 正交黄金表由 **34 表扩展至 37 表**（零 `cross` 表、零 `ticker`/`source` 列）：注册 `crypto_bar_daily`（`Binance Vision` `BTCUSDT/ETHUSDT/SOLUSDT`，`NEXT_PRE_OPEN`、`bounded_asof`、`max_staleness=7d`）、`fut_global_bar_daily`（`Yahoo Finance v8` `ES/NQ/YM/GC/SI/HG/CL/BZ`，`NEXT_PRE_OPEN`、`max_staleness=15d`）、`fut_cn_bar_daily`（Tushare `fut_daily` + `fut_mapping` `IF/IH/IC/IM + AU/AG/CU/SC/RB/I`，保留真实未复权价 + `is_roll_day`，`POST_CLOSE`、`same_calendar_equi`），并将 `fut_index_basis_daily.hard_dependencies` 升级为 `("idx_bar_daily", "fut_cn_bar_daily")`；同步更新 `LAKE_FIELD_CONTRACTS`、`LAKE_SCHEMAS`、`WAVE_DEFINITIONS`、`DATASET_AFFECTED_USES`、`TUSHARE_TIER_MATRIX`、`setup` CLI（37 表文案）、`config/default/dq_rules/{crypto_daily,futures_daily}.yml`、`Dataset` 枚举及 `schema_dictionary.py`（补齐 `fx.*`/`cmdty.*`/`fut.*`/`crypto.*`/`rate.*`/`gidx.*` 与正确 `手`/`枚` 单位）。
  - 实现并加固跨市场 Fetcher 与运行时：`ingestion/fetchers/{crypto.py,futures.py}`、升级 `macro_fx.py`（`DXY` + 7 货币对：`TwelveData` → `Tushare fx_daily` `0.5*(bid+ask)` 中间价 → `Yahoo v8` 禁止 `CNH=X`；`XAUUSD/XAGUSD` + 上金所 `sge_daily` `Au99.99/Au(T+D)/Ag(T+D)` 统一 `available_date = first_trading_day_strictly_after(trade_date)`；无条件剔除周六/周日零流动性杂波并统一 `_enforce_positive_ohlc_envelope` 拦截 `+Inf`/`NaN`）、升级 `indices_futures.py`（20 支 Tushare `index_global` + Yahoo 补缺 `NDX/SOX/VIX/STOXX50E` 及热备，`derive_index_futures_basis_from_cn_bars` 零重复查询 `fut_daily`/`fut_mapping` 派生基差）与独立模块 `services/_cross_market_runtime.py`（线程安全 `SharedCrossMarketClients` 共享连接池/配额锁存/熔断器，Wave 4 跨市场统一 `end_date = target_date - 1d` + 3 天未封账回看窗口 + 空帧 `optional_skip`，冷启动单次全史抓取按年切片兼顾断点续跑磁盘合并）；修正 `YahooChartClient` 默认 UA 为 `"Ditto/1.0"` 消除 Yahoo ATS 对伪装 Chrome UA 的 429 限流。
- **三轴审查与修复**：完成 Standards / Spec / Correctness 并行审查并全量落地修复（补齐 `Dataset` 枚举与 DQ 接线表消除 17 项质量测试失败、抽离 `_cross_market_runtime.py` 共享池、Wave 4 `target_date - 1d` + 3d 防历史封账篡改熔断、无条件去周末行、完整别名查找表、`fx_daily` 权限不足无感回落 Yahoo、缺失 `fut_mapping` 留空防假换月毛刺、断点续跑磁盘合并、15d 长假热身窗与全部回归/FX+SGE PIT 测试）。
- **本机 2010–2026 真实跨市场全史回补与 `ditto data doctor` 37/37 签收**：
  - 种子化 71 个跨市场主档与 170 条多源别名（`reference.sqlite` 总计 `9,043` 标的），6 张跨市场表总耗时 `539.5s` 回补 **222,799 行**（全量 `bad_ohlc=0`，`fx_bar_daily` / `commodity_spot_bar_daily` `weekend_rows=0`）：
    - `crypto_bar_daily`：`9,158` 行 · `3` 标的 · `10` 年（`2017-08-17..2026-12-23`）
    - `fut_global_bar_daily`：`34,122` 行 · `8` 标的 · `17` 年（`2010-01-04..2026-12-22`）
    - `fut_cn_bar_daily`：`32,056` 行 · `10` 标的 · `17` 年（`2010-01-04..2026-12-22`）
    - `fx_bar_daily`：`31,104` 行 · `8` 标的（含 `DXY`/`USDCNY`）· `17` 年（`2010-01-04..2026-12-22`）
    - `commodity_spot_bar_daily`：`19,926` 行 · `5` 标的（含上金所 `Au99.99`/`Au(T+D)`/`Ag(T+D)`）· `17` 年（`2010-01-04..2026-12-22`）
    - `idx_global_bar_daily`：`96,433` 行 · `23` 标的（含 Yahoo `NDX`/`SOX`/`VIX`/`STOXX50E`）· `17` 年（`2010-01-04..2026-12-22`）
  - 独立运行 `ditto data doctor --data-root .../data --state-root .../data`：**`ok: true`**，`watermarks=37/37`，`parquet_files_checked=328`（`errors=0`），`sqlite_integrity=ok`（`10.23 MB / 50 MB`），`non_null_sla=pass`，`intervals_invariants=pass`，`reference_instrument_fk=pass`（34 张含 `instrument_id` 数据集对 9,043 主档 0 外键冲突）。
- **下一步**：`G8B` 合入 `main` 后即解锁 **`G8C`**（Tier 2 纯内存按需六组实时全球宏观/加密看板 `LiveMarketOverviewService` + `/api/v1/markets/live-overview` + Web `/markets` V15 六组看板）。
