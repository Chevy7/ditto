# local-207 · Lake v2 取数方式核对：分红并非只能逐股，另有四处与官方用法不符

- 本地 ID：`local-207`
- 状态：`ready-for-human`
- 标签：`ready-for-human`
- 负责人：zcode
- 父票：无（维护者 2026-12-18 提问「为什么分红只能逐股，看看我们所有接口的使用方式，官方有无更好的使用方式」）
- 关联：[local-201](local-201.md) · [local-206](local-206.md)（A1、B19）· ADR 0021
- Blocked by：无（P1 两项等维护者裁定是否抢在今晚回填之前修）
- 创建：2026-12-18 · 更新：2026-12-18
- GitHub 同步：无

## Problem Statement

Lake v2 的取数代码（`_lake_v2_fetchers.py`、`_lake_v2_extended_fetchers.py`、`smart_money_v2.py`、`lake_v2_runtime.py`）是 12 月新写的，没有继承 10 月 #503 那轮 Tushare 接口调研的结论，也没有逐个对过官方文档。本次对生产代码实际调用的接口做了两件事：读代码盘点调用方式；对有疑问的逐个抓官方文档页（tushare.pro/document/2），再用只读探针在代理上实测。

账号是 15000 积分同等权限（维护者说明），频次与每日总量都在最高档。

## 结论一览

| 接口 | 我们现在怎么调 | 官方文档 | 判断 |
|---|---|---|---|
| `dividend` 分红 | 冷启动逐股取全史（5929 次）；日常按 `ann_date` 逐自然日 | `ts_code` / `ann_date` / `ex_date` / `imp_ann_date` / `record_date` / `div_proc` 任选其一，单次 2000 行 | **两处都有问题**，见 P1-1、P1-2 |
| `share_float` 限售解禁 | 冷启动只带起止日期取整年 | 「`ts_code` 和 `ann_date` 必填一项」，单次 10000 行 | **P1-3**：超过 2000 行时代理翻页回显，今晚回填会在这里中断 |
| `margin_detail` 融资融券 | wave4 用当天日期取 | 每天 8:30 左右更新上一日数据 | **P1-4**：当天日期永远取不到，数据集一直是空的 |
| `pledge_stat` 质押比例 | 每个交易日都查一次 | 文档没写频率，样例每 7 天一期 | P2-1：约八成请求必然为空 |
| `fund_div` ETF 分红 | 按 `ann_date` 逐自然日 | `ann_date` / `ex_date` / `pay_date` / `ts_code` 四选一 | P2-2：可按交易日 `ex_date` 取，少三分之一 |
| `cyq_perf` 筹码 | 按 `trade_date` 取全市场 | 文档把 `ts_code` 标成必选，示例只有逐股 | P3-1：代理支持按日取，与文档不符，需知情 |
| `stk_limit` / `daily_basic` / `moneyflow` / `suspend_d` / `cyq_perf` | 请求页宽 10000 | 单次上限分别是 5800 / 6000 / 6000 / 5000 / 6000 | P3-2：页宽表高于官方上限，靠客户端续探兜底 |
| `forecast_vip` / `express_vip` 业绩预告快报 | 只带起止日期 | `forecast` 写「代码与公告日二选一」，VIP「参数一样」 | P3-3：代理接受，与文档不符 |
| `daily` / `adj_factor` / `stk_limit` / `suspend_d` / `moneyflow` / `limit_list_d` / `top_inst` / `index_daily` / `index_weight` / `index_dailybasic` / `fund_daily` / `fund_adj` / `fund_nav` / `moneyflow_ind_ths` / `stock_basic` / `trade_cal` / 三张财务 VIP 表 | 按日或按代码区间 | 与官方示例一致 | 符合 |
| 全部接口 | 单路串行 | 15000 积分无总量限制 | P2-3：没用上并发，见 [local-206](local-206.md) B19 |

## P1

### P1-1. 分红冷启动逐股取，是没查文档的结论

- 代码注释写「Tushare `dividend` ignores date ranges, so the whole window is only reachable with one call per stock」。前半句对（没有起止日期参数），后半句不成立：按 `ex_date` 逐交易日取，2026 年是 233 次请求而不是 5929 次；十年冷启动约 2430 次，也比逐股少。
- 实测（代理，只读）：`ex_date=20260618` 返回 148 行、`imp_ann_date=20260610` 返回 100 行、`ann_date=20260428` 返回 923 行（年报季最忙的一天），都远低于 2000 行上限。单次 1.3–3.3 秒。
- 逐股取到的行，`ex_date` 齐全，与按 `ex_date` 取一致；按 `ex_date` 取不到的只有还没实施的预案行，而落库时本来就丢弃 `ex_date` 为空的行。
- 这是 S1A-2 的实现选择，当时没有先查官方文档，违反了「外部接口先核官方文档」的约定。

### P1-2. 分红日常补拉按 `ann_date` 取，会漏掉实施行

- 一条分红事件在接口里是多行：预案、股东大会通过、实施，同一事件的 `ann_date` 相同（预案或决案日），只有「实施」行带 `ex_date`、`imp_ann_date`。
- 日常路径（`fetch_ref_dividend_range`）每天查 `ann_date=当天`，并把之前 3 个交易日重读一遍。实施行出现时（`imp_ann_date`），它的 `ann_date` 往往是几周甚至几个月前，不在这个窗口里。
- 实测：`imp_ann_date=20260610` 的 100 条实施行里，`ann_date` 落在 3 月 3 条、4 月 17 条、5 月 74 条、6 月 6 条；`ex_date=20260618` 的 148 条里是 3 月 1、4 月 24、5 月 119、6 月 4。也就是说九成以上的实施行日常路径看不到。
- 现状印证：波次从 12 月起一直在跑 `ref_dividend`，湖里这个数据集一直是 0 行。
- 另外，湖表只存 `ann_date` 不存 `imp_ann_date`，除息日实际是 `imp_ann_date` 才为人所知；下游若把 `ann_date` 当知识日期，会提前知道除息日。这一点没有核实下游用法，列为待查。

### P1-3. `share_float` 整年区间在代理上必败

- 实测：`start_date=20261201&end_date=20261218` 与 `ann_date=20261212`（单日超过 2000 行）都报 `PaginationCorruptionError: duplicate rows at offset=2000 … 服务端忽略 offset, 整页回显无法收敛`；单日 136 行或 7 天 410 行的窗口正常。
- 回填对它取的是 2026 整年，远超 2000 行，所以今晚的 2026 回填会走到 `smart_share_float` 时整条中断（冷启动不按数据集隔离失败）。排在前面的数据集都已记断点，不会白跑；排在后面的 `smart_repurchase` 和两张宏观表这轮到不了。
- 官方写的是 `ts_code` 和 `ann_date` 必填一项，我们的区间调用本身就不在文档约束内；起止日期过滤的是解禁日期，实测会带回 2022 年的公告。
- 日常波次只取 7 天窗口（实测 529 行），不受影响。

### P1-4. wave4 的融资融券用当天日期取，永远是空的

- `margin_detail` 每天 8:30 左右更新上一日数据。`smart_pledge_margin` 的归属波次是 wave4，调度器对归属 wave4 的数据集不前移日期，于是 08:45 用 `trade_date=当天` 去取。
- 实测：`trade_date=20261218` 0 行，`trade_date=20261217` 4493 行。台账里 12-18 08:45 这次记的是 `success`、取回 0 行。

## P2

- **P2-1 `pledge_stat` 按交易日逐日查**：数据是周度的。实测 `end_date=20261211`（周五）2258 行，`20261214`（周一）0 行，`20261218`（周五，当天）0 行。回填里 233 次请求只有周五那几十次有数据。
- **P2-2 `fund_div` 按自然日逐日查**：官方四选一，按交易日 `ex_date` 取是 233 次而不是 353 次；日常的 14 天回看也可以只看交易日。
- **P2-3 全部串行**：`TushareClient` 有进程级并发闸 8，但回填与波次里的取数都是一路串行。15000 积分没有总量限制，代理的上限是 10 并发。分红那一步按 8 路并发算约 40 分钟。
- **P2-4 空结果记成功**：标的主表为空时，12-17 20:15 的 wave2 里六个数据集各用 15 毫秒记了 `success`、0 行（没有发请求）；P1-4 也是 `success`、0 行。v1 的「空记 SUCCESS」盲区在 v2 还在。

## P3（知情即可，暂不改）

- **P3-1 `cyq_perf`**：官方把 `ts_code` 标成必选、只给逐股示例；代理支持按 `trade_date` 取全市场（每天 5577 行）。保持现状。
- **P3-2 页宽表高于官方上限**：`sources/tushare/utils/pagination.py` 里 `stk_limit`、`adj_factor`、`daily_basic`、`moneyflow`、`suspend_d`、`cyq_perf` 的请求页宽是 10000（10 月在代理上实测定的），高于官方各页写的上限。代理放行；若换成官方直连，客户端的短页续探会降页宽续拉，不多丢数据。`ingestion/guards.py` 的 `DEFAULT_PROVIDER_PAGE_CAPS` 也有几处与官方不同（`index_dailybasic` 6000 对官方 3000，`fund_daily` 2000 对官方 5000），方向是安全的。
- **P3-3 `forecast_vip` / `express_vip`**：只带起止日期，代理接受（2026 年一季度 3085 行、翻页正常）；官方对 `forecast` 写的是二选一。
- `repurchase` 半年区间 2814 行实测能取回，但翻页时出现跨页重叠告警，靠客户端换页宽自愈；整年区间行数更多，今晚回填到这里时值得看一眼。

## 建议修法

1. **分红**：冷启动改成按 `ex_date` 逐交易日取；日常改成按 `imp_ann_date` 逐自然日取（实施公告日就是除息日为人所知的日期），加一个短的 `ex_date` 重读窗口应付改期。两者都并发 8 路。
2. **`share_float`**：按解禁日期切成小窗口（每窗不超过 2000 行）或按 `ann_date` 逐日取，单次响应必须小于 2000 行。
3. **`margin_detail`**：wave4 取前一交易日。
4. **`pledge_stat`**：只查周度快照日。
5. **空结果**：主表为空或「请求的日期数据尚未发布」时不记 `success`。

## Open Decisions（逐项待裁决）

1. P1-3 是否抢在今晚回填走到 `smart_share_float`（约 18:00–19:30）之前修并发布。不修的话，回填会在那里停下，前面的数据集都已记断点，修好发布后重跑只补剩下的；修的话要走完评审、合并授权和发布切换，再从断点重启回填。
2. P1-2 的修法与排期，以及是否先查下游把 `ann_date` 当知识日期的用法（涉及 PIT）。
3. 其余各项合并成一张实施票还是逐张拆。

## 退场门

- P1 四项各有裁决；实施后补回归测试：分红按 `ex_date` / `imp_ann_date` 取数的行数与逐股结果对账、`share_float` 单次不超过 2000 行、`margin_detail` 在 wave4 取前一交易日。
- P3 各项记入 `pagination.py` 的注释或保持现状并说明。
