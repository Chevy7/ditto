# 2026-12-19 Data Lake v2 全 26 表实盘核验、Tushare/FRED 规范审计与交叉复核证据归档

- 日期：2026-12-19
- 基线提交：`main@6f8b629a9a426ee4512a40d540e07fd81e3ef401`（PR-1 [ADR 0024](../../adr/0024-five-domain-storage-layout-three-sqlite-and-metadata-retirement.md) #72 + PR-2 #73 合入并完成五域存储迁移后）
- 关联规格与任务票：
  - 总纲：`local-212`（全部三批与 T3.5 终验已完成核销）
  - 执行批次：`local-213`（Batch A · 已完成 T1.1–T1.11 验收核销） · `local-214`（Batch B · 已完成 T2.1–T2.4 与本机 2026 复验核销） · `local-215`（Batch C · 已完成 T3.1–T3.5 `2014–2015` 试回补终验核销）
  - 后续收口：`local-217`（Phase G1 27 表规范化与实机切表，已于 PR #83 `3be5894c5` 核销） · `local-218` / `local-219`（Phase G2/G3 后端深模块、SQLite `v6` 与 `/api/v1` 契约净化，已于 PR #85/#86 `61014ba2c` 合并并完成本机实盘升库发布签收核销） · [local-216](../../tasks/tickets/local-216.md)（Stage S5 · 个人实盘决策信任闭环）

## 1. 本机 2026 正式数据湖与代理只读实测核心证据

| 编号 | 实测对象 | 正式湖 / 代理探针实测证据 | 根因与裁决 |
| --- | --- | --- | --- |
| E1 | `smart_holder_trade`（`stk_holdertrade`） | 2026 全年原始拉取 `5,297` 行；整行完全重复 `0` 行；旧 4 列主键 `(ts_code, ann_date, holder_name, in_de)` 冲突 `91` 行；补入非默认列 `begin_date, close_date` 后 6 列主键冲突 `0` 行（其中 `begin_date` 为空 `19` 行）；代理 `t.xiaodefa.top` 静默丢弃请求中的 `cur_stage` 列 | 扩为 6 列主键（豁免 `begin_date` 可空），请求 `cur_stage` 并优先使用、代理吞列时回退 `close_date > ann_date` 分离 `plan`/`plan_summary`/`actual` |
| E2 | `instrument_master.board` & `equity_daily.board` | `equity/daily/2026.parquet`（`1,288,481` 行）`board` 全为中文（`主板` `748,895`、`创业板` `331,148`、`科创板` `142,276`、`北交所` `66,018`、`CDR` `243`），`tradable_mask` 默认英文集合过滤后存活 `0` 行 | 主档与日线统一规范化为 `main`/`chinext`/`star`/`bse`（含 `302` 创业板、`689` 科创 CDR） |
| E3 | `equity_financial_ttm` | `financial_ttm.parquet` 共 `17,508` 行，`revenue_ttm = 0` 非空、`net_profit_ttm = 0` 非空、`eps_ttm = 18` 非空、8Q 稳定性列 `0` 非空（`equity_financial_raw/2026.parquet` 仅含 `2026-03-31`/`06-30`/`09-30` 三期） | 单年冷启动缺 `start_year - 2` 基期季度致单季差分与 8Q 窗口全空；提级进 Batch A 预拉前 2 年基期并加核心列非空率门禁 |
| E4 | `equity_daily` & `etf_daily` 涨跌停接口与规则边界（`stk_limit` / `etf_limit` 实探） | ① 股票 `stk_limit`（`2007-01-04` 起）在 2026 湖 `1,288,481` 行 `0` 空值，`2026-07-06` 后主板 ST（`16,438` 行）已切 10%，但 `limit_rule` 仍标 `st_5pct`；新股无涨跌幅期返回 `99999.99`/`99999.999` 哨兵。<br>② **生产代理实测 `etf_limit` 可用**：单日（`2026-12-18`）返回 `2,256` 只 ETF `0.001` 元精确涨跌停价，**统一历史起点为 `2019-06-26`**（`510050.SH`/`510300.SH`/`159915.SZ` 均自 `20190626` 起，`stk_limit` 对 ETF 返回 `0` 行），而当前 `etf_daily` 未落盘涨跌停列 | **股票与 ETF 统一采用“上游接口精确价优先 + 本地规则历史回填 + 全量落库 + 规则旁路校验”**：`etf_daily` 补齐落盘 `up_limit`/`down_limit`/`limit_rule`/`limit_source`/`is_limit_up`/`is_limit_down`（`2019-06-26` 起取 `etf_limit` 标 `"exchange"`，之前由本地 `0.001` 元规则回填标 `"rule_fallback"`，重叠期全量双向核验）；股票 `equity_daily` 同样补充 `limit_source`、清洗 `>=9999` 无涨跌幅哨兵并更新 `2026-07-06` `main_st_10pct` |
| E5 | `equity_financial_raw` 资产负债表 | 入湖写 `statement_type = "balance"`，读侧 `_STATEMENT_KEYS` 过滤 `"balancesheet"`，历史资产负债表查询 100% 返回空 | 统一规范为 `"balance"`（读侧兼容旧值） |
| E6 | `equity_earnings_events` & `smart_pledge_margin` 量纲 | 湖内 `net_profit_chg_min` 已乘 `0.01` 存小数，但 `panel_builder` 阈值写 `-50.0`（漏判 99.4%）；`pledge_ratio` 未乘 `0.01` 存 `0..100`，触发 `pledge_ratio.yml <= 1` 永久降级（`9,664` 行 `> 1.0`） | 阈值改为 `-0.50`；`pledge_ratio` 统一存小数 `0..1`，仅在 HTTP 展示层转百分比 |
| E7 | `etf_daily` 货基溢价率与 QDII 净值 PIT | `26` 只货基 ETF 共 `2,719` 行 `\|nav_premium_rate\| > 500%`（百元市价 vs `1.0` 净值）；QDII `nav_available_date` 用日历天 `+2d` 致 `1,978` 行落周末；境内 `fund_nav` 官方 `20:30` 更新晚于 `20:15` Wave 2 | 货基溢价率按百份净值修正或置空；境内与跨境 ETF 净值及公告类统一按实盘首次可得槽位收紧至 `PRE_OPEN(next_trading_day)` |
| E8 | `smart_industry_flow` vs 申万行业 & `net_amount_rate` | `panel_builder` 用申万一级名称直连同花顺 90 行业名称（仅 7 个重名）；`equity_moneyflow.net_amount_rate` 写死 `None` | `net_amount_rate = net_mf_amount / amount`；`eq.industry_net_amount` 改按申万 PIT 成分股聚合 `equity_moneyflow` |
| E9 | `stock_daily.yml` 假性降级与 2026 部分表覆盖缺口 | `amount >= close * volume` 误伤 `602,745` 行正常交易日线；`_DEFAULT_BOOTSTRAP_DATASETS` 漏 5 表致 2026 湖内 `holder_trade` 0 行、`top_list_inst` 1 天、`industry_flow` 4 天、`cyq_perf` 2 天、`holder_number` 仅 12-12 起 | 修正 VWAP `[low, high]` 区间规则；补齐 26 表完整冷启动清单与覆盖/非空率验收矩阵 |
| E10 | `macro_us_fred` ALFRED 增量与多版本去重 | Wave 4 35 天 `observation_start` 漏月/季频新发与修订；`output_type=1` 传窄 `realtime_start` 会截断旧观测生成伪版本；`NFCI` 与 IMF 商品读回 18× 重复版本；日频美债 H.15 次日才发 | 采用 `vintagedates` 变更探针 + `output_type=1` `1776-07-04` 未截断替换；全序列拉真实 `realtime_start` 并在读侧统一按 `(indicator_code, obs_date)` 取最新可见版本去重 |
| E11 | 申万一/二/三级行业 `sw_daily` 与 `index_classify` 生产代理实探 | 单次 `sw_daily(trade_date="20261218")` **1 次请求直接返回 `439` 条全层级申万指数**（`SW2021` `L1` `31/31`、`L2` `124/134`、`L3` `259/346`），含 OHLCV + `pe`/`pb`/`total_mv`/`float_mv`，L1/L2/L3 历史起点均为 **`2012-08-01`**（15 年全量仅 ~153 万行 / ~25 MB） | 0 额外请求全量落库 L1/L2/L3 申万指数（标注 `SW_L1`/`SW_L2`/`SW_L3`）：L1 用于风险中性化与组合行业上限，L2 用于中观景气轮动与行业 ETF 映射，L3 用于同行估值对标 |

## 2. 接缝 3 验收标准：26 表覆盖与核心列预期非空率（Non-Null SLA）基线矩阵

Batch A/B/C 收官及任何年度回补签收时，除 `doctor_ok=true` 与主键唯一外，2026（及回补年份）物理分区必须同时满足以下**行数覆盖与核心列非空率下限**（消灭“表非空但核心因子列 100% NULL”的静默盲区）：

| 序号 | `dataset_key` | 2026 预期覆盖基线 | 核心非空列与最低非空率 SLA |
| --- | --- | --- | --- |
| 1 | `equity_daily` | 全年全部开市日，日均 $\ge 5,100$ 行，沪/深/北三市均 $\ge 85\%$ 在市主档 | `close`, `adj_factor`（交易行 $\ge 99.9\%$）, `up_limit`/`down_limit`（交易行 $\ge 99.9\%$）, `board`（规范英文枚举 100%） |
| 2 | `equity_daily_basic` | 全年全部开市日，与 `equity_daily` 交易行覆盖对齐 $\ge 99\%$ | `total_mv`, `circ_mv`, `turnover_rate_f` $\ge 99\%$；盈利股 `pe_ttm`/`pb` $\ge 95\%$ |
| 3 | `equity_moneyflow` | 全年全部开市日（权限具备时），覆盖在交易股票 $\ge 95\%$ | `net_amount`, `net_amount_rate`（非停牌行 $\ge 99\%$） |
| 4 | `equity_cyq_perf` | 全年全部开市日（权限具备时），覆盖在交易股票 $\ge 95\%$ | `winner_rate`, `cost_50pct`, `weight_avg` $\ge 99\%$ |
| 5 | `equity_financial_raw` | 含 `start_year - 2` 基期在内全部报告期，三表（`income`/`balance`/`cashflow`）齐全 | `income.total_revenue`/`n_income` $\ge 98\%$，`balance.total_assets`/`total_hldr_eqy_exc_min_int` $\ge 98\%$，`cashflow.n_cashflow_act` $\ge 95\%$ |
| 6 | `equity_financial_ttm` | 覆盖全部已披露满 4 季在市股票（$\ge 5,000$ 只） | **`revenue_ttm`, `net_profit_ttm`, `roe_ttm` $\ge 90\%$**；满 8 季标的 8Q 稳定性列 $\ge 80\%$ |
| 7 | `equity_earnings_events` | 覆盖年内全部业绩预告（`forecast`）与快报（`express`）披露期 | `event_type`, `end_date`, `ann_date` 100%；预告行 `net_profit_chg_min`/`max` $\ge 90\%$ |
| 8 | `smart_limit_list` | 全年全部开市日（不含 ST，仅触板明细辅助） | `limit_type` 100% 非空；涨停行（`U`）`fd_amount` $\ge 95\%$ |
| 9 | `smart_top_list_inst` | 全年全部开市日（全年累计 $\ge 15,000$ 行） | `side`, `exalter` 100%，`net_buy` $\ge 99\%$ |
| 10 | `smart_industry_flow` | 全年全部开市日（日均 $\approx 90$ 同花顺行业行） | `industry`, `net_amount`, `pct_change` $\ge 99\%$ |
| 11 | `smart_pledge_margin` | 两融覆盖全部开市日（日均 $\ge 3,000$ 行），质押覆盖全部周度快照 | 两融行 `rzye`/`rzmre` $\ge 99\%$；质押行 `pledge_ratio`（`0..1` 小数）$\ge 99\%$ |
| 12 | `smart_share_float` | 覆盖年内已公告及未来 1 年已公告解禁批次 | `ann_date`, `float_date`, `float_share` $\ge 99\%$ |
| 13 | `smart_repurchase` | 覆盖年内全部回购预案/实施/完成公告 | `ann_date`, `proc` 100%；金额或数量至少一项非空 $\ge 95\%$ |
| 14 | `smart_holder_number` | 覆盖年内全部定期报告与临时披露股东户数（$\ge 20,000$ 行） | `ann_date`, `end_date`, `holder_num` 100% |
| 15 | `smart_holder_trade` | 覆盖年内全部重要股东增减持计划与进展公告（2026 $\ge 4,500$ 行） | `ann_date`, `holder_name`, `in_de`, `close_date` 100%；`change_vol` $\ge 95\%$ |
| 16 | `etf_daily` | 全年全部开市日，日均 $\ge 900$ 只活跃场内 ETF | `close`, `fund_adj`, `up_limit`, `down_limit`, `limit_source` $\ge 99.5\%$；已过可见日行 `unit_nav`, `fund_share` $\ge 95\%$；货基无 `>100%` 伪溢价 |
| 17 | `etf_dividend` | 覆盖年内全部场内 ETF 分红公告 | `ann_date`, `ex_date`, `div_cash` $\ge 95\%$ |
| 18 | `index_daily` | 全年开市日覆盖 9 核心宽基 + 申万一/二/三级（`439` 条 `SW_L1`/`SW_L2`/`SW_L3`）+ 海外核心指数 | `close`, `pct_change` $\ge 99.9\%$ |
| 19 | `index_weights` | 每月覆盖核心宽基指数成分权重 | `weight` 100% 非空，单指数单期权重和 $\in [0.95, 1.05]$ |
| 20 | `index_valuation` | 全年开市日覆盖核心宽基（含 `000852.SH`/`000688.SH`）及申万一/二/三级估值 | `pe_ttm`（或申万 `pe`）, `pb` $\ge 98\%$ |
| 21 | `index_futures_basis` | 全年开市日覆盖 `IF`/`IC`/`IM`/`IH` 四品种 | `futures_settle`（或回落 `close`）, `spot_close`, `basis`, `days_to_expiry` 100% |
| 22 | `macro_us_fred` | 覆盖全部注册美宏序列（含新增 `T5YIFR`/`INDPRO`/`RSAFS` 共 60 项），月/季频含最新已发月份 | `obs_date`, `realtime_start`, `value`（非撤回行）100%，单 `QueryClock` 下 `(indicator_code, obs_date)` 0 重复 |
| 23 | `macro_cn_macro` | 覆盖中债收益率曲线（开市日）+ 月频 CPI/PPI/PMI/M1/M2/社融 + 日频 SHIBOR/两融汇总 | `obs_date`, `available_date`, `value` 100%，无周六/假日伪顺延行 |
| 24 | `macro_fx_commodity` | 全年海外交易日覆盖 6 汇率 + 金银现货 | `close` 100% |
| 25 | `ref_dividend` | 覆盖年内全部股票分红送转预案与实施公告 | 实施行 `ex_date`, `imp_ann_date` 100%，周度 `eltdx` 抽样对账 0 未解释差异 |
| 26 | `ref_industry_member` | 覆盖全市场 A 股申万行业半开区间，当前在市股票分类覆盖率 $\ge 98\%$ | `industry_code`, `industry_name`, `effective_from` 100% |

## 3. Batch A (`local-213` T1.11) 2026 全 26 表实机止血与 SLA 矩阵签收结果

- **签收日期**：2026-12-19
- **基线提交**：`main@6d511539c`（PR #77）+ T1.11 实盘边界修复（FRED 2,000-vintage 分片与 `api_key` 脱敏、`smart_holder_number` 空占位行过滤与异常断流告警、`BusinessChecker` 精确零成交与 `unrestricted` 豁免、`stock_daily.yml` `[0.95, 1.05]` 容忍大宗交易折溢价）
- **核心实测结果（26/26 全绿）**：
  - `instrument_master.board`：`main=3,488 / chinext=1,454 / star=623 / bse=365`（0 中文板块、0 缺失）；
  - `equity_financial_raw`：`2024 (49,610) / 2025 (68,633) / 2026 (72,037)`；`equity_financial_ttm`：`67,317` 行，2026 `revenue_ttm=99.09%`、`net_profit_ttm=99.16%`、`roe_ttm=98.31%`；
  - `equity_daily`：`1,288,481` 行（233 交易日，`main ST >= 2026-07-06` 16,438 行 100% `main_st_10pct`）；`etf_daily`：`373,320` 行（`etf_limit` 100% `"exchange"`，货基 2,951/2,952 行 `< 0.02`，唯一 `0.02155` 为 `511660.SH` `2026-05-27` 真实收盘 `102.155`）；
  - `equity_moneyflow`：`1,243,837` 行（`net_amount_rate` 非空 `99.97%`）；`smart_pledge_margin`：`1,126,964` 行（`pledge_ratio` 最大 `0.8129`）；`ref_dividend`：`5,035` 行（`base_share` 中位数 `457,865,790` 股）；
  - `macro_us_fred`：`10,673` 行（全 60 项序列，`DGS10` 存 `decimal_rate`，`LakeQueryService` 读回 0 重复）；`macro_cn_macro`：`1,259` 行（0 条 `chinabond_carry_forward` 周六伪顺延行）；
  - 6 张补跑表：`smart_holder_trade` `22,161` 行（`actual=18,793 / plan=3,188 / plan_summary=180`）、`smart_holder_number` `73,277` 行、`smart_top_list_inst` `170,012` 行、`smart_industry_flow` `20,970` 行、`equity_cyq_perf` `1,285,757` 行、`index_valuation` `1,398` 行；
  - `ditto data doctor`：`ok: true`（6/6 `pass`，28 个 Parquet 文件 0 错，26/26 `ready`，0 open anomalies，0 Non-Null SLA 违规）；
  - 跨波次信号门（`2026-12-18`）：`can_trigger=True`，`blocked_tier1_datasets=()`，`degraded_tier2_datasets=()`；
  - `ditto ops backup-workstation --profile core`：`completed`（`ditto-core-20261219T142746535029Z.tar.gz`）；
  - `/api/v1/system/data-health`：`overall_status: "healthy"`，`affected_uses: []`，5/5 工作面全部 `ready`。

## 4. Batch B (`local-214`) 2026 事件表 / ETF / 期指基差实机复刷与 26 表 SLA 复验签收结果

- **签收日期**：2026-12-20
- **基线提交**：`main@090a167c3`（PR #79，同步更新 `~/.config/ditto/config/default/dq_rules/` 7 份重写规则并切换 `org.ditto.workstation` 发布）+ 本批 4 项实盘边界修复：
  1. **FRED `series/vintagedates` 空窗 HTTP 500 规避**（`fred/adapters/macro.py`）：季/月频 PIT 序列（如 `A191RL1Q225SBEA`）在无新发布的 `realtime_start` 窗口下 FRED 服务端直接返回 HTTP 500；改为无 `realtime_start` 拉取紧凑历史发布日列表并在本地过滤 `>= probe_start`，`wave4` 与 `weekly` 全部 60 序列稳定通过；
  2. **`smart_limit_list` 停牌日零收盘幽灵行过滤**（`_lake_v2_fetchers.py`）：Tushare `limit_list_d` 在 2026 年返回 9 条停牌日占位行（`close=0.0`/`amount=0.0`，对应 `equity_daily` 全为 `is_suspended=true`），摄取侧过滤 `close <= 0` 后全量 26,730 行 100% 通过 `limit_list.yml` `positive(close)`；
  3. **`etf_rules.py` 20% 涨跌幅指数前缀校准**（`lake/etf_rules.py`）：移除误归类的 10% 指数前缀 `931695`（成渝经济圈）、`931775`（中证全指房地产）与 `931782`，`512200.SH`/`515060.SH`/`159623.SZ` 归回 `limit_pct=0.10`，消除 `etf_daily` 交易所精确价旁路核验差异；
  4. **`LakeDQGateService` 增量合并小批次统计 Non-Null SLA 护栏**（`lake_dq_gate.py`、`wave_scheduler.py`）：`wave_scheduler` 透传 `LakeDQEvaluationOptions(incremental_merge=payload.merge_existing)`，增量小批次（`< 50` 行且 `non_null > 0`）统计型 `< 100%` SLA 交由全量分区 `doctor` 裁决（仍对 `100%` 严门禁与 `0%` 全空批次立即告警），消除 Wave 2 单日 2 行利润表 / 27 行次新股 TTM 误降级整个分区水位。
- **核心实测结果（26/26 全绿，全表 0 主键重复）**：
  - **主档三表校准**：`instrument_master` 刷新 `7,914` 条、`instrument_alias` `248` 条；非在市 ETF `546` 只中已退市 `439` 只全部补齐精确 `delist_date`；8 类 ETF 规则分类全部落盘（`sector_theme=1,329`、`broad_equity=485`、`hk_connect=231`、`dividend=112`、`bond=88`、`cross_border_qdii=52`、`money_market=30`、`gold_commodity=21`）；
  - **`etf_daily`**：`373,380` 行（233 交易日、`exchange=373,320 / rule_fallback=60`），`cross_border_qdii` `nav_available_date` 落周末 `0` 行（彻底消除 E7 周末前视；1,490 条周六可见日全部为 `lag=0` 境内/港股通 ETF 的真实周六官方 `ann_date`），货基最大绝对溢价率 `0.02155`；Wave 4 3 日重读列级 `coalesce` 实跑 `success`（5,335 行）；
  - **`index_futures_basis`**：`932` 行（16 列，`IC`/`IF`/`IH`/`IM` 全覆盖），`dominant_contract` 与 `days_to_expiry` 100% 非空（`dte ∈ [1, 64]`，换月日 `roll_days=16`，交割日除零保护 `deliv_nonnull_ann=0`）；
  - **7 张事件与参考表**：
    - `etf_dividend`：`482` 行（17 列官方字段，`div_proc="实施"` 482/482，`ann_date`/`ex_date`/`div_cash` 100% 非空）；
    - `ref_dividend`：`5,050` 行（18 列，`terms_hash` 100% 非空，`base_share` 中位数 `457,831,032.5` 股）；
    - `ref_industry_member`：`7,931` 行（13 列，L1/L2/L3 100% 非空，`is_new` 为原生 `Boolean`）；
    - `smart_holder_number`：`73,275` 行（`ann_date`/`end_date`/`holder_num` 均 0 空值）；
    - `smart_repurchase`：`8,366` 行（10 列，未来 `ann_date` `0` 行，`high_limit` 非空 `89.72%`、`low_limit` 非空 `81.33%`、金额或股数非空 `90.74%`）；
    - `smart_limit_list`：`26,730` 行（15 列，`U=16,598 / D=4,057 / Z=6,075`，涨停行 `fd_amount` 100% 非空，零收盘幽灵行 `0` 行，`DQ status=ready`）；
    - `smart_share_float`：`1,408,239` 行（解禁日覆盖 `[2026-01-05 .. 2031-12-18]`，未来解禁窗新增 `296,052` 行，`ann_date`/`float_share` 100% 非空）；
    - `smart_pledge_margin`：`1,133,480` 行（含 Wave 4 新增 `margin_secs` `margin_eligible=4,497`、`margin=1,021,809`、`pledge=107,174`）；
  - **实机波次与运维门禁**：
    - `wave4`（`2026-12-18` `macro_us_fred` `10,673` 行）、`wave1`（`2026-12-18`）、`wave2`（`2026-12-18` 13/13 全成功）、`wave3`（`2026-12-18` 含热备）、`weekly`（`2026-12-19` 6/6 全成功，含周六 `index_daily` 7 日补窗 `45` 行）全部 `failed_datasets=[]`；
    - `ditto data doctor --reconcile-catalog` 与 `ditto data doctor`：`ok: true`（28 个 Parquet 文件 0 错、`watermarks=26/26` 全部 `ready`、`failed_or_suspect=0`、`non_null_sla: pass`、0 项遗留业务/SLA 告警）；
    - 跨波次信号门（`2026-12-18`）：`can_trigger=True`，`blocked_tier1_datasets=()`，`degraded_tier2_datasets=()`；
    - `ditto ops backup-workstation --profile core`：`completed`（`ditto-core-20261220T005550165366Z.tar.gz`，1,492,496 bytes）；
    - `/api/v1/system/data-health`：`overall_status: "healthy"`，`affected_uses: []`，5/5 工作面全部 `ready`。

## 5. Batch C (`local-215`) T3.5 `2014–2015` 历史试回补与 `2026` 全 26 表终验签收结果

- **签收日期**：2026-12-20
- **基线提交**：`main@fbd3bedca`（PR #81，同步 `index_valuation.yml` 至 `~/.config/ditto/config/default/dq_rules/`、完成 `index/valuation.parquet` → `index/valuation/2026.parquet` 分区迁移并切换 `org.ditto.workstation` 发布至 `fbd3bedca`）+ 本批 T3.5 试回补暴露的 8 项实盘历史边界修复：
  1. **单文件表冷启动 Checkpoint 按年份区间作用域隔离与共享 `TushareClient`**（`bootstrap_v2.py`、`v2_cli_facade.py`、`lake_v2_runtime.py`）：原单文件表 checkpoint token 固定为 `{dataset}:all`，在完成 `2026` 冷启动后再跑 `--start-year 2014 --end-year 2015` 会静默跳过全部 13 张单文件表；改为 `{dataset}:all:{start_year}-{end_year}`，并在 CLI bootstrap 外层包裹 `shared_tushare_wave_client` 使 `index_daily` 与 `index_valuation` 复用同一 `sw_daily` 缓存；
  2. **`index_daily` 跨市场 OHLC 包络规范化与退市空收盘幽灵行剔除**（`_lake_v2_fetchers.py`）：新增 `_normalize_index_ohlc_envelope` 同时服务 `fetch_sw_daily_and_valuation_range` 与 `fetch_index_global_range`，剔除 `2015` 停更申万指数 `801144.SI` 的 166 行 `close IS NULL` 幽灵行，将节假日 `open/high/low=0`（如 `IBOVESPA 2026-09-07`）回填为 `close` 并钳位 `high=max(H,O,C)`、`low=min(L,O,C)`（保持 `close`/`pct_change` 原值精确），`2014`/`2015`/`2026` 三分区 `bad_ohlc` 全部清零并转为 `dq=ready`；
  3. **`macro_cn_macro` `sf_month` 去除不存在的 `stk_yoy` 请求并因果衍生 `CN_TSF_YOY`**（`_lake_v2_extended_fetchers.py`）：实盘 `sf_month` 仅返回 `month,inc_month,inc_cumval,stk_endval`；移除无效 `stk_yoy` 请求消除 `UPSTREAM_FIELD_OMITTED` 告警，向前多拉 12 个月存量并按 `stk_endval(m)/stk_endval(m-12) - 1` 严格因果衍生 `CN_TSF_YOY`；
  4. **`assert_exchange_coverage` 排除 `list_date IS NULL` 未上市标的并接入 2015 停牌潮剔除**（`_lake_v2_fetchers.py`、`lake_v2_runtime.py`）：`instrument_master` 中 119 只 `list_date IS NULL` 的 2024–2026 新发/待上市 ETF/REIT 不再污染 `2014–2015` 历史分母；`fetch_equity_daily_basic_dates` 接入 `lake_reader` 读取 `equity_daily` `is_suspended=True` 标的从当日分母剔除，在保留半市场故障 fail-closed 能力的同时平稳通过 `2015-07-09` 单日 51.82%（`1,439/2,777`）千股停牌潮；
  5. **`fetch_etf_daily_dates` 历史分级基金/低流动性覆盖率阈值校准**（`_lake_v2_fetchers.py`）：`2014–2015` 深市 155 只 `150xxx.SZ` 分级基金存在频繁上/下折停牌且无 `suspend_d` 接口，将 `etf_daily` 单交易所覆盖率阈值设为 `0.50`（`_ETF_EXCHANGE_COVERAGE_MIN_RATIO`），继续拦截半市场中断而不误杀历史交易日；
  6. **`fetch_equity_daily_dates` 剔除北交所上市前新三板协议转让行 & `BusinessChecker` 放行合法 `ipo_44pct`**（`_lake_v2_fetchers.py`、`business.py`）：过滤 `board == "bse" & trade_date < list_date` 的新三板上市前 OTC 报价（`2014` 年 358 行无复权因子且单日跳涨 17×），并在 `_count_ratio_violations` 放行注册制前合法首日 `+44%` 涨停（`<= 1.46×`，极端错价仍拦截），`equity_daily` `2014`/`2015`/`2026` 全部 `dq=ready`；
  7. **`etf_daily.yml` 微小成交（`volume <= 100`）千元精度舍入豁免**（`config/default/dq_rules/etf_daily.yml`）：`2014` 年 151 条 `etf_daily` 金额量价偏离 100% 落在 `volume <= 100` 份（Tushare `千元` 精度 3 位小数舍入导致 1 份成交相对误差 >1%），豁免 `volume <= 100` 后 `etf_daily:2014`（51,233 行）与 `2015`（82,530 行）全部 `dq=ready`；
  8. **`_post_warmup_ttm_rows` 支持非连续历史试回补窗口的逐年预热边界识别**（`lake_dq_gate.py`）：按 `end_date.year` 前一年是否实质存在判定后预热年份，正确排除 `2012–2015` 与 `2024–2026` 非连续双窗口各自的 `2012`/`2024` 预热边界（后预热 307,185 行 `revenue_ttm=97.08%`、`net_profit_ttm=97.20%`），同时对缺少预热基期的单年输入保持 fail-closed。
- **核心实测结果（`2014–2015` + `2026` 全 26 表 57 分区、`15,072,226` 行，26/26 `ready`，全湖 `0` 主键重复）**：
  - **2026 Batch C 宽表全量复刷**：
    - `index_daily`（`2026`：`109,222` 行，`CN=2,097 / GLOBAL=4,838 / SW_L1=13,048 / SW_L2=28,892 / SW_L3=60,347`，`bad_ohlc=0`）；`index_valuation`（`2026`：`104,151` 行，`pe=99.54%`、`pb=100.00%`）；
    - `macro_cn_macro`（`5,181` 行，17 序列全齐含 `CN_TSF_YOY` 13 行，`CN_CPI`/`CN_PPI`/`CN_PMI` `11/11` 命中 `tushare:cn_schedule`，显式 `unit` 100%）；
    - `equity_earnings_events`（`94,018` 行，2014–2015 `47,573` + 2026 `30,228`，含 `audit`/`disclosure`/`express`/`forecast` 四类）；`smart_pledge_margin`（`1,772,467` 行，全标准英文列）；
  - **`2014–2015` 历史高压试回补与四大专项门禁**：
    - **`<2016` `namechange` ST 识别**：`equity_daily:2014`（`619,129` 行，2,593 股）识别 `is_st=11,100` 行 / 89 只标的且 **100% 命中 `st_5pct`**；`equity_daily:2015`（`664,387` 行，2,814 股）识别 `is_st=11,828` 行 / 84 只标的且 **100% 命中 `st_5pct`**；
    - **2015 千股停牌潮与复权覆盖**：`2015-06-15..2015-08-31` 共 `152,482` 行，`is_suspended=30,989`（20.32%），峰值 `2015-07-09` 停牌 **`1,439/2,777`（51.82%）**；`equity_daily` `2014`/`2015`/`2026` 全部 **`adj_factor=100.00%`**；`equity_daily_basic` `2014`（`569,948` 行）与 `2015`（`569,698` 行）全绿 `ready`；
    - **`<2019-06-26` ETF `rule_fallback` 涨跌停**：`etf_daily:2014`（`51,233` 行 / 267 只）与 `etf_daily:2015`（`82,530` 行 / 409 只）均 **`limits=100.00%`**、**`fund_adj=100.00%`**、**`limit_source=100% rule_fallback`**；
    - **财报 2 年自动预热（`2012–2013`）与 `equity_financial_ttm >= 85%` Non-Null SLA**：`equity_financial_raw` 覆盖 `2012 (22,921) / 2013 (46,383) / 2014 (59,157) / 2015 (68,641) / 2024 (49,769) / 2025 (87,221) / 2026 (118,282)`（`report_type` 1/4/5 全覆盖，`total_shares >= 98.7%`、`capex >= 98.1%`）；`equity_financial_ttm` 总 `420,124` 行——`2014–2015`（`109,427` 行）`revenue_ttm=96.16%`、`net_profit_ttm=96.35%`、`eps_ttm=95.91%`、`roe_ttm=89.39%`、`roa_ttm=90.46%`、`profit_dedt_yoy_q=85.88%`；`2026`（`105,573` 行）`revenue_ttm=98.91%`、`net_profit_ttm=98.92%`、`eps_ttm=98.65%`、`roe_ttm=94.93%`、`roa_ttm=95.64%`、`profit_dedt_yoy_q=89.95%`；
    - **`index_weights` 权重和校验**：`2014`（`87/87`、`[0.9942, 1.0021]`）、`2015`（`96/96`、`[0.9943, 1.0012]`）、`2026`（`99/99`、`[0.9985, 1.0002]`）**100.00% 落入 `[0.95, 1.05]`**；
    - **3 张 `available_from > 2015-12-31` 表**：`equity_cyq_perf`（`>=2018-01-02`）、`smart_limit_list`（`>=2020-01-02`）、`smart_industry_flow`（`>=2024-09-11`）按预期跳过历史年份，2026 数据完好；
  - **实盘 `eltdx` 双源核验与运维门禁**：
    - `audit_adj_factor_residuals_with_eltdx`（`2026-12-18` 实连 TDX）：扫描 `equity_daily`/`etf_daily` 定位 2 条残差并 100% 归类（`000972.SZ` `2026-12-14` `CAPITAL_STRUCTURE_EVENT` `xdxr=9`、`601618.SH` `2026-11-26` `ELTDX_DIVIDEND_DETECTED` `xdxr=1`），`unexplained_events=()`；
    - `audit_market_sample_with_eltdx`（`2026-12-18` 实连 TDX）：覆盖主板/双创/北交所 52 只标的 `260` 根日线 OHLCV `0` 偏差（唯一 `600519.SH 2026-12-18 pre_close` 差异为茅台中期 25.60 元分红除权参考价 `1486.4` vs 未除权前收 `1512.0`），全市场活跃标的数 `5,578` vs TDX `5,583`（`active_count_mismatch=False`）；
    - `ditto data doctor --reconcile-catalog` 与 `ditto data doctor`：**`ok: true`**（57/57 Parquet 文件 `errors=0`、`sqlite_integrity: pass`、`sqlite_size_budget: 3.00 MB / 50 MB`、`watermarks=26/26` 全部 `ready`、`failed_or_suspect=0`、`non_null_sla: pass`）；
    - 跨波次信号门（`2026-12-18`）：`can_trigger=True`，`blocked_tier1_datasets=()`，`degraded_tier2_datasets=()`；
    - `ditto ops backup-workstation --profile core --force`：`completed`（`ditto-core-20261220T065909554083Z.tar.gz`，1,492,496 bytes，`doctor` 验签 `valid=True`）；
    - `/api/v1/system/data-health`：5/5 业务工作面（看盘/选股/因子研究/次日信号/复盘）全部 `ready`、26/26 数据集全部 `ready`。

---

## 6. Phase G1 (`local-217`) 26→27 表规范化与 T4 实机切表签收结果

- **交付基线**：PR #83（`3be5894c5`），远端 `CI gate` + `Deep CI gate` 29/29 全绿合入 `main`。
- **离线切表实测**（2026-12-20，停止 `org.ditto.workstation` 后对 `/Users/chevy/Desktop/code/ditto/data` 执行）：
  - `--dry-run`：盘点 26 张旧表共 57 个 Parquet 分区、**15,090,746 行**，可用空间 37.5 GiB，耗时 45.94 ms。
  - `--yes`：**`MIGRATED`**，耗时 **4.22 秒**（4,223.75 ms，`< 5s` 目标，0 网络请求）；57 分区 → **62 规范分区**（27/27 表完整就位，`smart_pledge_margin` 拆分为 `eq_margin_daily` 1,429,690 行 + `corp_equity_pledge_weekly` 340,758 行，`macro_fx_commodity` 按年拆分为 `mkt_fx_commodity_bars_daily/{2014,2015,2026}.parquet`）；`lake_catalog.sqlite` 单事务迁移（`dataset_watermarks=27`、`lake_generations=388`、`ingestion_runs=220`、`dq_anomalies=1998`、`historical_drift_log=323`）；内联 Doctor `doctor_ok=true`。
  - 二次执行 `--yes`：返回 **`NOOP_ALREADY_MIGRATED`**（11.32 ms），9 域纯净目录（`corp/`、`eq/`、`etf/`、`fin/`、`fut/`、`idx/`、`macro/`、`mkt/`、`ref/`）零残留。
- **独立 Doctor & 实机发布核验**：
  - `ditto data doctor`：**`ok: true`**（804.37 ms），`sqlite_integrity=ok`（3.08 MB / 50 MB）、`parquet_golden_lake` 62/62 文件字段/dtype/Parquet footer `LakeFieldContract` 血缘元数据/SHA-256 0 错、`watermarks=27/27`、`non_null_sla=pass`。
  - 发布 `/Users/chevy/.local/share/ditto/releases/3be5894c5` 并同步 `~/.config/ditto/config/default/dq_rules/*.yml` 后重启 `org.ditto.workstation`：`/readyz` `ready`、`/api/v1/status` `git_sha=3be5894c5...`、`/api/v1/system/data-health` **27/27 `ready`**、`/api/v1/today/summary` 与静态前端 `/` 均返回 200 OK。
