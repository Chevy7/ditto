# Tushare Pro 版本变更与 Ditto 高价值数据缺口调研

- **调研日期**：2026-12-23
- **数据源基线**：Tushare Pro 官方变更日志（`https://tushare.pro/document/1?doc_id=9`，覆盖 2024-11 至 2026-12-21）、完整数据接口目录（`https://tushare.pro/document/2`）、权限与积分频次表（`doc_id=290`）及 AI + Tushare（`doc_id=473/553/554`）
- **Ditto 对标基线**：Data Lake v2 **39 张分品类正交黄金表**（[数据平台权威手册 v3.7](../../packages/data/docs/data-manual.md)）、Tushare **15,000 积分档**（经 `t.xiaodefa.top` 代理透传）+ FRED/ALFRED + 中债 + `eltdx` + 跨市场免费源、个人本地优先全栈量化工作站目标（[PRODUCT.md](../../apps/web/PRODUCT.md)）与 Pre-`v0.1.0` 封板路线（[开发任务台账](../tasks/README.md)）

---

## 1. 核心结论摘要

1. **SDK 稳定化、内容高频化与 AI 协议化**：Tushare Python SDK 已进入低频维护期（Ditto 自研 HTTP `TushareClient` 直连 JSON 接口，零 SDK 耦合）；2026 年 Q3–Q4 的实质增量集中在 **概念板块历史 PIT 快照化（`2026-12-21`）**、**期权全套风险/情绪数据（`2026-12`）**、**两融中证全市场维持担保比例与担保券统计（`2026-12-03`）**、**ETF 一级市场 PCF 申赎清单（`2026-06/11`）**、以及 **独立付费商业扩展（301 因子库、实时 RT、大模型语料、MCP/Skills）**。
2. **现网兼容性整体良好，仅 3 处微观细节需知悉**：
   - `daily` 取消多 `ts_code` 拼接、单账号禁多 IP 并发、`stk_limit -> etf_limit` 拆分等变更，Ditto 均已提前适配；
   - `2026-11-23` 股票 `adj_factor` 由 3 位小数升至 4 位小数（Ditto 本机 16 年湖已于 `2026-12-22` 完成重刷，已是 4 位精度；未来上游若再调整小数位，重刷封账分区需显式传 `--allow-historical-rewrite` 以通过 `L1_HISTORICAL_TAMPER_SUSPECT` 精确浮点比对）；
   - `daily_basic` 新增非默认列 `limit_status`（`0..6` 含一字涨跌停）与 `daily` 新增非默认列 `ah_vol/ah_amount`（双创盘后固定成交），可作为免费校验参考。
3. **排期与预算红线**：
   - **Pre-`v0.1.0` 严守 39 表冻结**：不打断 [local-216](https://github.com/Chevy7/ditto/blob/603d420a2524b6d9cb963d5eec2f8a3d6939b167/docs/tasks/tickets/local-216.md)（Stage S5）与 `local-225` 收官节奏；
   - **`v0.2` 研究期优先挖透 15,000 积分内零额外付费的高 ROI 数据**：首推 **Tier S 四项**（`margin_mkt_d` 全市场维持担保比例、`opt_mkt_d` 宽基 ETF 期权 PCR、`report_rc` 卖方盈利预测一致预期、`stk_shock/stk_high_shock/stk_alert` 交易所异动与重点监控排雷）；
   - **坚决不花冤枉钱**：不购买 Tushare 301 因子库（2000 元/年）、各类实时 RT/分钟线（200–1000 元/月）、美股日线（2000 元/年）、可转债调价（500 元/年，可由免费 `cb_daily.cb_value` + `cb_share.convert_price` 覆盖）及新闻研报语料库。

---

## 2. Tushare 2025–2026 关键变更与 Ditto 现网对标

### 2.1 访问机制、接口拆分与字段精度变更

| 日期 | 变更内容 | 涉及接口（`doc_id`） | 对 Ditto 现网影响与处置 |
| :--- | :--- | :--- | :--- |
| `2025-11-03` / `2026-11-05` / `2026-11-19` | `daily` 等接口取消多 `ts_code` 同时提取，强制按 `trade_date` 拉全市场本地过滤；`index_weight` 必填 `index_code`；`fund_portfolio` 与 `ci_index_weight_d` 收紧必填参数 | `daily` (`27`), `index_weight` (`96`), `ci_index_weight_d` (`518`) | **已兼容**：Ditto 全部日频主表已走按 `trade_date` 单页拉取 |
| `2025-11-10` | 单账号禁止多 IP 同时在线提取（机构需报备白名单） | 全局访问机制 | **运维注意**：确保同一 Token 仅在常驻 Mac mini 单机运行，不与云端/异地并行 |
| `2026-07-06` | A 股日线新增隐藏列 `ah_vol` / `ah_amount`（盘后固定价格成交量/额，主列 `vol`/`amount` 不含盘后） | `daily` (`27`) | **无破坏**：默认不返回；若需双创盘后大宗流动性分析可按需显式请求 |
| `2026-08-11` | `daily_basic` 新增隐藏列 `limit_status`（`0` 平盘、`1` 涨、`2` 涨停、`3` 一字涨停、`4` 跌、`5` 跌停、`6` 一字跌停） | `daily_basic` (`32`) | **免费校验源**：可旁路交叉核验本地 `up_limit`/`down_limit` 派生的一字板标记 |
| `2026-09-07` / `2026-09-10` | ETF 涨跌停从 `stk_limit` 拆至 `etf_limit`；ETF 竞价从 `stk_auction` 拆至 `etf_auction` | `etf_limit` (`491`), `etf_auction` (`493`) | **`etf_limit` 已完成实盘切换**（`2019-06-26` 起）；`etf_auction` 为独立付费不引入 |
| `2026-11-03` | 美股列表/日线拆出 `us_etf_basic` / `us_etf_daily` | `us_etf_basic` (`504`), `us_etf_daily` (`506`) | **无影响**：Ditto 跨市场日线走免费 Yahoo / TwelveData / Binance |
| `2026-11-23` | 股票复权因子从 3 位小数升级为 **4 位小数** | `adj_factor` (`28`) | **已对齐**：本机 16 年湖于 `2026-12-22` 重刷完毕；注意 `LakePartitionWriter` 历史防篡改检查为精确浮点比较，上游改精度重刷须加 `--allow-historical-rewrite` |
| `2026-12-14` | `指数日线RT` 上交所成交量单位由“手”调整为“股”（与深交所统一） | `rt_idx_k` (`403`) | **无影响**：Ditto 盘中实时指数走 `eltdx` / 腾讯，未订阅 Tushare RT |

### 2.2 2026 年六大新增数据板块速览

1. **概念板块 PIT 快照化（`2026-12-21`）**：新增 Tushare 自研三级概念 `ts_index` (`555`) / `ts_daily` (`556`) / `ts_member` (`557`)（6000 分，`2025-03-28` 起，支持按 `trade_date` 查当日成分），同时升级 `ths_member` (`261`) 支持按 `trade_date` 查历史成分。
2. **期权风控与情绪体系（`2026-12-04` ~ `12-15`）**：5000–6000 积分直通 `opt_undl` (`542`)、`opt_factor` (`543`，Greeks)、`opt_mkt_d` (`544`，标的日度成交/未平仓/PCR)、`opt_vol_org` (`546`)、`opt_oi_org` (`547`)、`opt_rank_org` (`548`)；另上线 `vix_index` (`498`)。
3. **两融全市场杠杆与担保监控（`2026-12-03`）**：6000 积分直通 `margin_mkt_d` (`539`，2012-10 起，含平均维持担保比例)、`margin_mkt_m` (`540`)、`margin_coll` (`541`，2015-04 起，个股担保证券占比)；另在目录新增 `fgn_hold` (`559`，外资持股预警，2000 分) 与 `stk_seasoned` (`494`，股票增发，2000 分)。
4. **ETF 一级市场申赎清单（`2026-06` / `2026-11`）**：8000 积分直通 `etf_sh_cons` (`471`)、`etf_sz_cons` (`472`)、`etf_bs_sh_detail` (`535`)、`etf_bs_sz_detail` (`536`)。
5. **期货基本面纵深（`2026-09` ~ `11`）**：期货复权因子 (`499`)、四大所交易参数 (`497/500/501/502`)、交易所库存周报 (`495`)、标准仓单到期 (`496`)、CFTC 持仓 `us_fut_cot_tff` (`558`，需美股历史日线独立权限)。
6. **商业化独立权限与 AI 生态**：自研 301 因子库 `factor_value` (`485/490`，2000 元/年)、美国/韩国宏观、大模型语料（研报/政策/央行报告/海外 AI 产业链，200–1000 元/年）及 Tushare MCP (`553`) + 官方 Skills (`554`)。

---

## 3. 面向 Ditto 个人量化目标的高价值数据缺口评估

### 3.1 Tier S：最高 ROI 必补项（15,000 积分直通，零额外成本）

| 优先级 | 接口名（`doc_id`） | 积分 / 历史起点 | 核心量化与风控价值 | 拟定入湖拓扑与 PIT 槽位 |
| :--- | :--- | :--- | :--- | :--- |
| **S1** | `margin_mkt_d` (`539`) | 6000 分 / `2012-10` | 填补**全市场平均维持担保比例（`maintenance_ratio`）**、负债人数、两融成交占比空白；精准捕捉 2015 / 2018 / 2024.02 类去杠杆流动性踩踏极值底，体量 `< 200 KB` | `macro_cn_indicator_vintages` 扩展或独立轻量日频表；`Wave 4`，`PRE_OPEN(next_cn_trading_day(D))` |
| **S2** | `opt_mkt_d` (`544`) | 6000 分 / `2015-02` | 补齐中国本土宽基期权（50/300/500/科创50/创业板 ETF）**成交 PCR、未平仓 PCR 与持仓量**，与 `fut_index_basis_daily` 形成本土衍生品双维情绪温度计，体量 `< 1 MB` | 独立轻量日频表（`opt_underlying_summary_daily`）；`Wave 1/2`，`POST_CLOSE(D)`（二期可选配 `opt_factor` 合成 iVIX） |
| **S3** | `report_rc` (`292`) | 10000 分无限量 / `2010-01` | 补齐**前瞻一致预期**（Forward PE、30/90d EPS 上修率、SUE 分析师基准、研报覆盖度拐点）；与历史 TTM 和纯量价因子低相关，且“零覆盖/首次覆盖”契合小市值研究 | 离散事件表（`fin_analyst_forecast_events`）；因 21:15 / 次晨 09:15 更新，归 `Wave 4`，严格 `PRE_OPEN(next_cn_trading_day(report_date))` 滚动窗口因果聚合 |
| **S4** | `stk_shock` (`451`) / `stk_high_shock` (`452`) / `stk_alert` (`453`) | 6000 分 | 覆盖交易所**异常波动、严重异常波动（10 日 100% / 30 日 200%）与重点提示监控期**（含高溢价跨境 ETF 如 `513310.SH`），直接服务小微盘/ETF 实盘防停牌核查与 `09:20` 盘前排雷 | 合并为监管监控事件/区间表（`corp_exchange_alert_events`）；`Wave 2/4`，`PRE_OPEN(next_cn_trading_day(ann_date))` |

### 3.2 Tier A：高价值专题扩展项（15,000 积分直通，`v0.2` 按课题选配）

1. **可转债纵深排雷与弹性增强：`cb_share` (`247`, 2000 分) + `cb_rating` (`458`, 2000 分)**
   - 补齐 `cb_profile` 静态发行规模的短板，提供**动态剩余规模 `remain_size`**（小盘高弹性转债核心因子）与 **PIT 信用评级迁移轨迹**（违约排雷）。
   - *避坑*：无需购买 500 元/年的独立权限 `cb_price_chg` (`246`)，免费的 `cb_daily.cb_value` 与 `cb_share.convert_price` 已覆盖转股价信息。
2. **公司资本运作与微盘杠杆拼图：`stk_seasoned` (`494`, 2000 分) + `block_trade` (`161`, 2000 分) + `stk_surv` (`275`, 5000 分) + `margin_coll` (`541`, 6000 分)**
   - 分别补齐定向增发（定增底价/摊薄）、大宗交易机构折溢价、中小盘机构调研注意力及含北交所在内的个股两融担保券集中度 `guar_ratio`。
   - *探针注意*：`margin_coll` 官方文档接口名与示例代码 `mrg_guar_stk` 拼写不一致，且参数标注 `ts_code` 必选但示例按 `trade_date` 拉全市场，接入前须先实测代理响应。
3. **PIT 概念题材板块：`ts_index` / `ts_member` / `ts_daily` (`555/556/557`, 6000 分) + `ths_member(trade_date=...)` (`261`, 6000 分)**
   - 首次使概念板块具备日度成分快照能力，适合 `/markets` 主线题材追踪与 PA/威科夫强势主线领涨股筛选。
   - *边界约束*：`ts_*` 仅从 `2025-03-28` 起，无法支撑 `2014+` 十年主回测窗；`ths_member(trade_date)` 需实测核验历史真实快照深度。定位为 `vendor_modeled` 观察与 2025+ 短周期题材层。
4. **龙虎榜游资画像：`hm_detail` (`312`, 10000 分, `2022-08` 起)**
   - 叠加至 `/portfolio/review` 与标的龙虎榜复盘解释层（区分机构、量化席位与顶级游资），不入长周期回测因子。
5. **其他低频/窄场景选配**：`fina_mainbz_vip` (`81`, 5000 分，按地区拆分海外收入占比，需对齐 `fin_statement_vintages` 公告日)；`fgn_hold` (`559`, 2000 分，仅覆盖逼近外资限购红线的极少数白马，不能替代已停更的全市场 `hk_hold`)。

### 3.3 Tier X：明确不引入 / 不额外付费清单（Anti-List）

| 类别 | 费用 / 门槛 | 明确拒绝原因 |
| :--- | :--- | :--- |
| **Tushare 301 量化因子库 `factor_value` (`485/490`)** | 单独 2000 元/年 | 与 Ditto 自研透明 Polars 内存因子引擎重叠；存在黑盒预处理、前复权锚点隐患及 `24:00` 晚更滞后（赶不上 `20:15` Wave 2），且长表落盘严重膨胀数据湖 |
| **各类 `RT` 实时日线 / 实时 IOPV / 分钟线 / 盘前股本** | 200–1000 元/月 或 500–2000 元/年 | Ditto 已用零 Token 成本的 `eltdx` + 腾讯 `ifzq` + CNBC/Binance 闭合 `5m` 按需缓存、`09:20` 竞价预检与实时看板（仅未来专攻全市场集合竞价回测时再评估 `stk_auction_o/c` 500 元/年） |
| **ETF 每日全量 PCF 篮子明细 `etf_sh/sz_cons` (`471/472`)** | 8000 分（免费但体量巨大） | Ditto 不连券商做一二级市场套利；16 年逐日逐股落盘达数亿行，击穿 `~2.5–3.5 GB` 精益数据湖预算（若未来需 ETF 穿透估值，按月/季抽样拉取即可） |
| **美宏（PCE/PPI/BLS 等）、美股日线与韩国市场** | 美股日线 2000 元/年 | Ditto 已原生打通 **FRED / ALFRED 官方多版本修订时间轴** 与跨市场免费源，Tushare 转手美宏无修订 vintage，属降级重复建设 |
| **中信行业日度成分权重 `ci_index_weight_d` (`518`)** | 10000 分 | Ditto 已完整落地申万 `SW2014/SW2021` PIT 区间与 `sw_daily` 439 条 L1/L2/L3 指数，双行业体系徒增维护复杂度 |
| **新闻/政策/研报/e 互动大模型语料与生产接入 MCP** | 各 200–1000 元/年 | Ditto 明确不做聊天壳（`packages/agent` 已退役），生产链路严守确定性 DQ 与 `QueryClock`；仅可将开源 `waditu-tushare/skills` 作为研发期字段文档参考 |

---

## 4. 后续执行与探针计划（`v0.1.0` 之后启动）

1. **当下（Pre-`v0.1.0`）**：严格冻结 39 表，集中收官 [local-216](https://github.com/Chevy7/ditto/blob/603d420a2524b6d9cb963d5eec2f8a3d6939b167/docs/tasks/tickets/local-216.md)（Stage S5）与 `local-225`（工程封板硬化）。
2. **`v0.2` 准入前只读探针清单**：在 `t.xiaodefa.top` 15,000 积分代理下逐项实测：
   - **Tier S**：`margin_mkt_d`、`opt_mkt_d`、`report_rc`、`stk_shock` / `stk_high_shock` / `stk_alert` 的可达性、实测页宽、最早日期与是否存在代理静默吞列；
   - **Tier A 关键核验**：`cb_share` / `cb_rating`、`ths_member(trade_date=...)` 的真实历史快照起点，以及 `margin_coll` vs `mrg_guar_stk` 真实接口名与全市场按日拉取能力；
   - 实测通过后按 [data-manual.md 第 7 章新增/变更数据集准入清单](../../packages/data/docs/data-manual.md#7-新增变更数据集准入清单) 逐项立项入湖。
