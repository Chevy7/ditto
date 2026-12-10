# local-164 · 夜链两处失败：pledge_ratio 供应商周报缺期、ETF 图表发布当晚取不到当日行情

- 标签：`needs-triage`
- 状态：流程已改并上线。夜链当晚发布到当天（[local-165](local-165.md) 批次①，PR #12），2026-12-10 07:51 随正式环境切到 main `7f221adc9` 生效，不用再每天手工补发。切换后 ETF 图表按新代码补发到 12-09（08:47，见「补发记录」）。新代码上的第一次夜链是 2026-12-10 21:55，连续三个交易日的验收看 local-165。pledge_ratio 不用改，等供应商发布
- 负责人：ZCode（排查与补发）；流程修改待裁决后实施
- 父票：无
- 关联：[local-163](local-163.md)（12-08 夜首次看到这两处失败）、local-130~135（ETF 图表发布步骤并入夜链）、#583（空响应分类）、ADR 0020（可知时间只按业务时间）
- Blocked by：无
- 创建：2026-12-09 · 更新：2026-12-10
- GitHub 同步：未同步；URL：无

## Problem Statement

维护者 2026-12-08 深夜问「今天夜链还没结束？」，只读 worker 日志看到两处失败，12-09 早晨指示「夜链的需要处理」。

12-08 夜的时间线（`data/logs/close-run-13839.jsonl`、`.cache/prefect-worker/worker.log` 与 Prefect 运行记录）：

- 21:55 `daily-ingestion`（`bold-giraffe`）：44 个数据集成功、1 个失败（`pledge_ratio`），22:40:51 以失败结束。
- 22:40:51–22:55:37 收盘发布 `closed-a-share-history`（`spry-iguana`）：`csi_a_share` 与 `csi_etf_broad` 发布，结果 `published`。
- 22:55:37–22:56:47 `nightly-close`（`vociferous-groundhog`）里的 ETF 图表历史准备：`AppProcessError: ETF chart end requires one complete market quote receipt`，流程失败。
- 12-09 02:00 `daily-repair` 整体完成（81 秒）；其中 `retry-failed(pledge_ratio)` 子流程失败（2 秒，`RepairIncomplete: tushare: 3 required unresolved failures; first=pledge_ratio/2026-12-04/EMPTY_DATA_UNEXPECTED`）。

12-07 夜的问题都在 PR #6 热修上线（12-08 下午）之前：日度摄取有 8 个数据集失败，`repair-close-session` 因拼接列不一致失败，12-08 02:00 的修补又因 12-07 的收盘恢复被挡而失败。热修上线后，12-07 的收盘发布已在 12-08 上午手工补成，12-08 夜的收盘发布正常，12-09 02:00 的修补完成。现在台账里 12-04 起只剩上面这几个 `pledge_ratio` 键是失败；更早只有 12-03 的 `fund_share` Tushare 一路失败，同日交易所官方来源已取到 1,738 行。

## ① pledge_ratio：供应商还没发布 12-04 那一周的周报，不需要处理

**机制**：`pledge_ratio` 取自 Tushare `pledge_stat`，是按周的股权质押统计；每个请求日按 `pledge_report_date` 落到上一个周五，所以 12-04 到 12-10 的请求问的都是 12-04 这份周报。

**台账**（`data/metadata/metadata.sqlite` 的 `ingestion_log`）：12-03 及之前每个交易日成功、2,266–2,267 行；12-04、12-07、12-08 都是 `FAIL / EMPTY_DATA_UNEXPECTED`，消息「全市场交易日快照空响应: 供应商未发布或供给缺口 (#583)」，尝试次数分别是 3、3、2。

**探测**（12-09 07:10，只读；与夜链同一个网关、钥匙串里同一把令牌，只打印行数）：

| 请求日 | 行数 |
| --- | ---: |
| 2026-11-13 | 2,263 |
| 2026-11-19 | 2,263 |
| 2026-11-20 | 2,266 |
| 2026-11-27 | 2,267 |
| 2026-12-03 | 2,267 |
| 2026-12-04 | 0 |
| 2026-12-05 | 0 |
| 2026-12-08 | 0 |

请求链路是通的，是供应商那边 12-04 这份周报还没有。这份周报最近三份都不是周五当晚就有的：11-13 那份 11-19 凌晨才取到，11-20 那份 11-24 才取到，11-27 那份 11-30 凌晨才取到（按台账里各键首次拿到行数的时间）。

**夜链本来就有宽限**：02:00 修补的父流程对「周报待发布」的键不阻断——`pledge_report_pending` 把周五那份周报从周五起 10 天内记为待发布（`repair.py` 的 `_plan_nightly_repair`），所以父流程照常完成。只有 `retry-failed` 子流程自己不知道这条宽限，每晚会在日志里留一条失败。12-04 这份的宽限到 12-13 为止。

**已做**：台账里 11-13 记着 `SUCCESS / 0 行`。12-09 07:12 在发布检出上以正式环境执行 `ingest capital pledge 2026-11-13 --force`，结果 `success / 2263 行`。事后核对，这一步对规范数据没有影响：11-13 那份周报早已由 11-18、11-19 两个键取到，规范的 `pledge_ratio` 当前版本仍停在 12-05。更早的 0 行键（10-26 到 10-29、11-02 到 11-05、11-09 到 11-12、11-16、11-17）同理，不用补：它们问的周报由各自的周五键取到了（10-23、10-30、11-06 三个键都有 2,200 行上下）。

**后续会怎样**：

- 供应商发布后，下一个交易日的常规夜链（21:55）用当天的键就能取到同一份周报，并自动重发规范版本。不需要人介入。
- 12-04、12-07、12-08 这三个键拿不到自动重试了（12-07、12-08 今晚各试最后一次后到 3 次上限），台账里会一直是失败，随 5 个交易日的必需窗口滑出去变成历史债。
- 只有当 12-04 这份周报到 12-14（周一）还没发布时，02:00 修补才会转红，这是设计内的告警。数据到了以后用 `ingest capital pledge <日期> --force` 把 12-04 起到首次成功那天之前的键逐个补一遍即可。

## ② ETF 图表：夜链当晚取不到当日的 ETF 行情

**这一步发布的是什么**：规范范围 `etf_market_chart`，全市场已登记 ETF 自 2014-01-01 起的图表输入，工作台的 ETF 价格与复权图表读它（股票图表读 `csi_a_share`）。一个版本里有四张表：`etf_daily`（开高低收、前收、成交量、成交额、涨跌幅）、`fund_adj_versions`（复权因子）、`etf_limit`（有涨跌停价的 ETF 的原生涨跌停价）、`calendar`。

**机制**：`nightly_close_flow` 在收盘发布后调用 `PrepareEtfChartHistory.run(交易日 T)`，截止时间取 `datetime.now(UTC)`。Tushare 映射层给日行情统一盖 `knowledge_date = 交易日 + 1 天`（`processors/mappings/common.py` 的 `DAILY_OHLCV_MAPPING`，注释「日行情数据 T+1 可知」；股票、ETF、指数日线共用这一条），`visible_daily_facts` 只让「知识日零点已到、且已过当日 15:00」的行可见。所以 T 日晚上回执其实已经取到了，但 T 日的行要到次日零点才可见，`_require_closed_market` 看到 T 日可见行数是 0，报「恰好一份完整行情回执」不成立。

读的一方用的是同一条可见性规则（`CanonicalMarket.prices`），股票日线也是 T+1 才可见。所以不论股票还是 ETF，T 日的 K 线都要到次日零点才出现在图表上；把 ETF 图表放在当晚发布，本来就早了几小时。

**为什么以前没出事**：这一步是 12-05 并入夜链的（`c21dee198`）。12-07 夜里更早的 `repair-close-session` 就失败了（拼接列不一致，PR #6 热修），12-08 是第一次真正跑到它。

**证据**：

- 12-08 的 `etf_daily` 回执只有一份：1,742 行，`etf_market_classified_dates` 含 12-08，`knowledge_date` 是 12-09；按 `_require_closed_market` 的过滤复算，22:55 时可见 0 行。12-04 的回执（夜链当晚取的那份）形态完全一样，`knowledge_date` 同样是次日。
- 上一次成功的 ETF 图表发布是 12-06 08:41 的手工发布，清单里 `end = 2026-12-04`，即当时能发布的最近一个交易日。
- 当前 main（含 ADR 0020）仍然保留「次日」戳和按 `knowledge_date` 取可见性，换到 main 上部署结果不变。

**连带影响**：流程在图表这一步抛异常，其后的 `PrepareFinancialStatements.run()` 也每晚都没跑。规范的 `financial_statements` 上一次发布停在 12-06 02:01。

**已做**：见文末「补发记录」。

## 待裁决

**维护者 2026-12-09 上午给出的方向**：夜间复盘要看到、用到当天收盘，T+1 不应约束晚上的查看与决策。所以目标不是下面的 A 或 B，而是让日行情在当天收盘后即可知；A、B 只能当过渡。规格与排查结论见 [local-165](local-165.md)（待裁决）。

以下三个选项保留，作为过渡方案的参考。

**ETF 图表（和跟在后面的财报包）这一步放在什么时候、发布到哪一天**：

- A. 仍在 T 日晚上跑，发布到上一个交易日。当晚看到的就是这个结果（T 日的线本来就要零点后才出现），但第二天白天图表落后一天。
- B. 挪到零点以后再发布到 T：夜链在 T 日晚上跳过这两步，交给每天 07:30 的 `close-session-deadline`（`morning=true`）发布到上一交易日。不用新增调度或重部署。**推荐 B**：早上打开工作台时图表最新，正好对上数据变得可见的时刻，PIT 口径不动。
- C. 让已收盘交易日的 ETF 行情当晚就可见（改掉日行情的 T+1，或只给 ETF 另立规则）。改的是 PIT 语义：回测与决策会假设 T 日收盘当时就可知，影响面最大。

裁决之前，夜链每晚仍会在这一步失败（收盘发布本身不受影响），图表和财报包靠手工补发：`data-products publish-etf-chart-history --through <交易日>`（约 1.5 分钟）与 `data-products publish-financial-statements`。

## 补发记录

均于 2026-12-09 在发布检出 `f054562fe` 上以正式环境、命令行执行。

| 时间 | 命令 | 结果 |
| --- | --- | --- |
| 07:12 | `ingest capital pledge 2026-11-13 --force` | `success / 2263 行` |
| 07:12–07:13 | `data-products publish-etf-chart-history --through 2026-12-08` | 新版本 `0ca9c671…`，`end = 2026-12-08`；`current` 与生效中的工作台基线都已指向它 |
| 07:31–07:35 | `data-products publish-financial-statements` | 新版本 `b36780df…`；`current` 已指向它（等 07:30 的晨间截止检查跑完后才起跑） |

**2026-12-10 08:45–08:47：切换后的过渡期补发**（发布检出 `7f221adc9`，正式环境，命令行）。正式环境 07:51 切到 main 之后，ETF 前复权日线返回 422 `canonical dataset missing: fund_adj`、前复权周线返回空：现行图表范围是上面 07:12 那次用旧代码发布的，只有 `fund_adj_versions`，新代码读不带版本的 `fund_adj`。维护者说「按你推荐」后执行：等 08:45 的 `etf-share-published-morning` 跑完（08:45:02–08:45:20 完成），再跑 `data-products publish-etf-chart-history --through 2026-12-09`。08:45:55 冻结、08:47:06 提交，退出码 0，新版本 `0dbf1950…`，`end = 2026-12-09`，数据集 `etf_daily`、`fund_adj`、`etf_limit`、`calendar`（不再有版本表），最后一天都是 12-09；`current` 与生效中的工作台基线都指向它。正式 API 上 ETF 前复权日线（14 根）与周线（15 根）恢复 200，最后一根 12-09。日志在 `.cache/local-123-production/7f221adc9/republish-etf-chart-20261210.log`。
