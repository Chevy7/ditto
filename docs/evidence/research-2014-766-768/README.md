# 2014 起十年三类研究整合运行证据（#766 / #767 / #768）

> 2026-11-19 更新：#766 的原股票策略已在 [local-050 的普通纯 A 股发布](../734-local-handoff/local-tickets/local-050.md)上完成 2014-01-02 至 2026-11-06 的 3,122 个交易日；11 月 9–18 日另做八日验证。#767/#768 的真实 ETF 全窗及严格历史资格仍开放。以下保留旧路线的运行和阻断证据。

> 2026-11-17 归整：下文是各日期的运行与阻断史，不是最新排期。local-001/002/012–014/026–034/040–041 的对应阶段已按各票证据收口；股票链七层代码/补数完成，但第八提暂停、完整回放未验收。旧执行票 [local-043](../734-local-handoff/local-tickets/local-043.md) 的终验已转入 [local-050](../734-local-handoff/local-tickets/local-050.md) 阶段 4，不再默认重提旧冻结路线。ETF 的 512100 源/公告冲突、159917 退出日期缺证等真实限制仍保留，不能以换架构或缩池宣布三条研究通过；本轮未产生新的 real-runs 记录。

本批为 #734 总规格批次 E 的整合票：引擎能力（#751-#765）已在正式提交路径生效，
本批补齐整合缺口并产出三类 2014 起十年研究的运行证据。**GitHub 不可用（账号封禁），
本文件为纯本地交付证据；真人验收尚未执行。**

## 交付内容

- 年度表现（yearly_performance）：应用层读取时从已保存产物（nav.parquet + 报告内
  fee_statement + 报告 initial_cash）按日历年度派生（年度收益锚点、年末净值、年度收益、
  年内最大回撤、成交笔数、费用合计），随 `GET /api/v1/backtests/runs/{id}/report` 同值透出；
  不落盘、不由 Web 重算。年度收益按基金年报口径锚定：首年锚定报告 initial_cash、其后各年
  锚定上一年收盘，逐年收益连乘等于总收益，不丢年度首个会话盈亏。
  收益报告页新增「年度表现」表（等宽右对齐数字）与同值 CSV 导出（`{run_id}-yearly.csv`）。
- 策略创建表单 Universe 字段接入 `GET /api/v1/universes` 声明池目录（datalist 候选，
  手动输入仍有效；目录加载失败时显式提示可手输）。
- 多年窗固定样例 e2e（`tests/system/backtest-decade.spec.ts` + `decade_backtest_app.py`）：
  2012-2027 合成日历（每月 4 个锚点会话 + 全部事件会话开市）、12 只宽基类 ETF 的完整页面旅程。
- 真实池与真实运行：`csi_a_share` 注册表全量重物化；`csi_etf_broad` 以冻结选择文件替换为
  13 只目标宽基池；三条真实十年窗运行经正式 API 提交（见「真实运行记录」）。

## 池物化事实

| 池 | 内容 | 物化方式与事实 |
| --- | --- | --- |
| `csi_a_share` | 5,929 只（1990-12-01…2026-11-10 上市区间；3 只无效上市日跳过） | `materialize_stock_universe --force` 对真实 state root 重建（#766 分母） |
| `csi_etf_broad` | 13 只境内股票宽基 ETF（2005-02-23…2020-11-16 上市） | 冻结选择 [etf-pool-selection.json](etf-pool-selection.json)（SHA-256 见附录）；`materialize_research_universe --apply --force` 整池替换（本次为该脚本新增 `--force`，含整池替换集成测试） |

`csi_etf_broad` 选择规则（事前固定，不依据收益）：宽基指数品类各取注册表内最早上市一只
（上证50/深证100/上证180/中小企业100/深证成份/上证综指/上证380/创业板/沪深300/中证500），
另纳入后期上市三只宽基（创业板50 2016-07-22、中证1000 2016-11-04、科创50 2020-11-16）
以体现十年窗内按生命周期进入。已终止上市的 159917.SZ 因注册表仅存未注日期的
`list_status=D`、无可核验退出日期，不进入真实固定池（退市生命周期由固定样例车道覆盖）；
这是真实车道的一个未补数据缺口，不是静默缩池。

## 真实车道补证（本会话实际执行）

冻结层要求留存证据逐格覆盖，真实池先后暴露并按下述方式补证（全部走既有生产摄取路径）：

1. **etf_dividend 覆盖网格**：冻结以全池最早上市日（510050 2005-02-23）为下界对
   13 成员逐格校验；首请求 `ba7ef9ee` 如实失败（`incomplete retained etf_dividend
   coverage: 2005-02-23..2026-11-11`，晚上市成员上市前无留存窗）。补证：
   9 名有分红成员整只重采自 2004-01-01（`research_2014_etf_dividend_backfill.py --start`，
   510050 18 条/510180 18 条/510300 14 条/510500 4 条/510210 3 条/159901/159902/512100
   各 2 条，159903 空）；4 名无分红成员（510290/159915/159949/588000）以真实 provider
   调用留存 `[2004-01-01, 上市前夜]` 空窗（同窗空载荷在快照身份层去重，故按成员分别请求）。
2. **etf_reference 声明**：原 #758 声明集只覆盖 11 只，冻结报 `missing retained
   etf_reference` 7 名。`config/default/etf_reference.json` 补 7 名成员六项引擎事实
   （510180/159902/159903/510210/510290/512100/159949；159949 与 159915 同日 2020-08-24
   10%→20% 分段；上市区间为注册表冻结事实），池内既有成员引擎事实确认地平延至
   2026-11-12（账户级费率声明不动，保留原确认语义）；经正式 config 摄取链
   （`ingest_daily etf_reference`）留存 source=config 快照（123 行）。
3. **etf_share_conversions 声明**：真实池成员在窗内共有 5 只真实折算事件。3 只可完整
   核验（公告 URL + 生产库 bars/fund_adj/fund_share 交叉核验，basis 全文见声明文件）：
   159901 ×0.2（2014-09-01，[5:1 合并公告](https://www.95579.com/upload/20140828/20140828200928114.pdf)）、
   159901 ×2.0（2021-04-12，[1:2 拆分公告](https://pdf.dfcfw.com/pdf/H2_AN202104061481466567_1.pdf)）、
   510500 ×0.2803（2015-04-15，[实施公告](http://fund.eastmoney.com/gonggao/510500,AN201504090009147459.html)
   与[结果公告](http://www.sse.com.cn/disclosure/fund/announcement/c/2015-04-15/510500_20150415_2.pdf)）。
   声明经 #762 既定维护者手动留存路径
   （`research_2014_retain_config_declarations.py`，ProviderPayloadWriter+ProviderSnapshotWriter）
   留存 source=config 快照。另 2 只（510210/512100）为源-公告矛盾，见「真实运行阻断」。
   票 local-003（2026-11-14）修订其中两条：159901 ×2.0 增 factor_drift_quanta=2、510500 改
   公告精确比例 0.28032483 并带公告碎份规则（odd_lot floor/计入基金财产）——真实根声明
   快照的重提运行依赖票 local-012；对拍/探源数字与公告原文见
   [local-003-data-gaps-2026-11-14.md](local-003-data-gaps-2026-11-14.md)。

## #766 股票多因子十年窗（票 766）

- 固定样例：见「多年窗固定样例」一节（页面旅程与缺证恢复在共享车道覆盖）。
- 真实运行：`seed_stock_selection_rotation@1`（universe=`csi_a_share`），
  2014-01-01 → 2026-11-11，`historical_reconstruction=true`，经 `POST /api/v1/backtests/runs`
  共五次提交。前四次在冻结扫描阶段被进程内存包络静默终止（详见「真实运行阻断」第 6 条）；
  票 local-002 冻结内存工程（2026-11-14，见[基准证据](freeze-memory-benchmark-2026-11-14.md)）
  后第五次（run `3f7d56ab…`）完整走完 grid 冻结（峰值 RSS 2.28GiB、19 分钟、96.9M 行、
  逐块进度日志），终态为分红申报史缺证的结构化 fail-closed（见阻断第 7 条）。
- 已知缺口（诚实缺证）：`stock_status` 留存起点 2016-08-09（另一留存批次自 2016-01-04 起），
  官方源 2016 年前不覆盖（readiness 台账：此前 24 个 2016 前日期尝试已保留拒绝；8931 个
  缺状态会话已探测、源未返回）。2014-2016 段冻结 fail-closed 于 `unknown stock status`，
  补证重试路径 = 源补齐后沿原配置新建运行；不以缩区间或缩池结案。
  票 local-003（2026-11-14）改写：旧「源无覆盖」结论系 #791 前客户端守卫产物，实测
  （provider 直连采样 2014-2015 五个交易日，2,4xx-2,8xx 行/日）源已可服务；缺口=留存快照，
  补数属真实根写入（local-012 解锁后进行），见
  [ADR 0018](../../adr/0018-pre-2016-stock-status-coverage-adjudication.md)。

## #767 ETF 轮动十年窗（票 767）

- 固定样例：共享车道（缺 fund_adj 冻结失败 → 补证 → 新运行完成 → 年度表/参与/导出）。
- 真实运行：`seed_etf_industry_rotation@1`（universe=`csi_etf_broad` 13 只目标池），
  2014-01-01 → 2026-11-11。首请求在补证前如实冻结失败（分红覆盖网格）；补证后二请求
  13 名成员与 431 个已验证来源快照全部冻结成功，随后被下述登记日==除息日分红事实阻断。

## #768 ETF 趋势十年窗（票 768）

- 固定样例：共享车道的趋势旅程断言跨事件连续性——折算（159941 1:4，2022-07-05）前后
  逐会话净值连续；停牌会话（2022-07-06 零成交）不虚构任何成交；折算事实恰记录一次。
- 真实运行：`seed_etf_trend_swing@1`（同池），2014-01-01 → 2026-11-11，443 个已验证来源
  快照冻结后被同一分红事实行阻断（与轮动互不依赖）。

## 真实运行记录

后端：本 worktree 代码 `python -m ditto_apps.server`，`DITTO_STATE_ROOT` 指向验收真实根
（来源数据与运行记录同根；cache/log 隔离在 worktree `.cache/`）。逐条顺序提交、轮询至终态；
身份、终态与逐条补证/阻断记录在 [real-runs.json](real-runs.json)。摘要：

| 票 | 策略 | run_id | 终态 |
| --- | --- | --- | --- |
| 766 | seed_stock_selection_rotation | `7c48126f…` | cancelled（上一会话进程中断遗留孤儿，本会话经正式 cancel 留态后重提） |
| 766 | seed_stock_selection_rotation | `a1dc0e4f…` / `d3ccefa9…` | cancelled（第二、三次尝试：worker 与并行负载共存时被静默终止） |
| 766 | seed_stock_selection_rotation | `92ce5bf8…` | cancelled（第四次独占尝试同样死于冻结扫描内存包络，见阻断第 6 条） |
| 766 | seed_stock_selection_rotation | `3f7d56ab…` | failed：`incomplete retained dividend coverage: 1990-12-01..2026-11-11`（票 local-002 冻结内存工程后首提：grid 冻结完整完成、worker 全程存活，见阻断第 7 条） |
| 767 | seed_etf_industry_rotation | `ba7ef9ee…` | failed：`incomplete retained etf_dividend coverage: 2005-02-23..2026-11-11`（补证前首请求，随后完成分红补证） |
| 767 | seed_etf_industry_rotation | `f294f12e…` | failed：`unknown/invalid distribution facts or tax regime`（补证后；13 成员+431 来源已冻结，阻断于下述单行事实） |
| 768 | seed_etf_trend_swing | `70fa6b07…` | failed：同上（443 来源已冻结） |
| 767 | seed_etf_industry_rotation | `806e1854…` | failed：`provider snapshot has no COMPLETE checkpoint`（local-001 后重提；分红全段通过，阻断于声明快照 lifecycle 缺口，即票 local-012） |
| 768 | seed_etf_trend_swing | `9f304c6c…` | failed：同上（同池同因） |
| 767 | seed_etf_industry_rotation | `d82b8009…` | failed：`corporate action requires cash/share accounting: 2001453 2022-09-05`（票 local-012 修复并真实根补齐后重提：freeze_share_conversions 首次完整通过，阻断推进到回放期 512100 合并折算，见阻断第 2 条） |
| 768 | seed_etf_trend_swing | `e697fc6b…` | failed：同上（freeze_share_conversions 完整通过后阻断于同一 512100 事实） |
| 766 | seed_stock_selection_rotation | `d8215a1b…` / `48866dde…` / `f0b25801…` / `79ca191a…` | cancelled（local-013 补证后重提链：首提误判财务冻结安静期被 operator 取消/二次用户资源让位暂停/并线会话为 local-026 性能根修让路；详见 real-runs.json） |
| 766 | seed_stock_selection_rotation | `9fb9b9f6…` | failed：dividend spill 排序轴误用 trade_date（local-026b 后实测复现，8bbc095ad=local-026c 修复） |
| 766 | seed_stock_selection_rotation | `bfbb6b626e63` | failed：`implemented dividend lacks ex date`（local-026c+local-027 后约 50 分钟完整冻结：**dividend 覆盖网格 1990-12-01..2026-11-11 全池 5,846 成员首次完整通过=票 local-013 验收核心**；阻断推进到 56 笔送转『实施』行缺除息日=local-027 溯源回填域，其后 601939.SH 双版本冲突=local-028） |

### 真实运行阻断（逐条精确，非整段拒绝）

1. **深市基金「权益登记日==除息日」语义缺口（阻断 #767/#768）**：159902.SZ 2014-03-13
   每份 0.02 元分红，发行人[公告](https://basic.10jqka.com.cn/api/pdf/9201b6b7fe39d4a4.pdf)明确
   权益登记日 2014-03-13=除息日（同日）、发放日 03-17，且「登记日买入不享有、卖出享有」；
   引擎不变量要求 `登记日 < 除息日`（`Distribution` 校验）。这是引擎语义票（登记持有人
   集合=登记日开盘前持仓），本整合批不擅自放宽；修复后沿原配置新建运行即可越过。
2. **源-公告折算比例矛盾（若越过上项将阻断在 2021-01-25 / 2022-09-05）**：
   510210 2021 拆分公告 1:5.0000（fund_share 精确 ×5）而源 fund_adj/除权参考价编码 5.024；
   512100 2022 合并公告 0.36555（fund_share 与公告逐份一致）而源编码 0.3622。无任何单一
   声明比例能同时满足公告与源数据；引擎 fail-closed 是正确行为，恢复=源数据更正或
   公告权威裁决策略。**票 local-003 已裁决**（2026-11-14）：源因子编码的是价格连续性比例
   （前收/除权参考价），楔子=事件日溢价/折价（510210 +0.46%、512100 −0.92%）；探源确认
   上游未更正；见 [ADR 0016](../../adr/0016-etf-conversion-source-conflict-adjudication.md)。
   **local-012 后实测精确化**（2026-11-14，run `d82b8009…`/`e697fc6b…`）：两策略重提均越过
   冻结、阻断于 512100（instrument 2001453）2022-09-05 源编码 0.3622 未声明跳变；510210
   2021-01-26 跳变（源 5.024）未触发——该守卫按参与日集评估（ordinary_backtest
   participation），两策略当日均不参与 510210，故首个实测阻断日为 2022-09-05。
3. **因子精度容差（若到达将阻断在 2021-04-12）**：159901 ×2.0 拆分已按公告如实声明，
   但源 fund_adj 1.0307→2.0612 与 ×2 差 2 个四位量子（引擎容差 0.00015）。
   **票 local-003 已实现**（2026-11-14）：ShareConversion 增 factor_drift_quanta（按声明
   逐条、默认 0 行为不变），声明文件 159901 条目带 drift=2；见
   [ADR 0017](../../adr/0017-etf-share-conversion-drift-and-odd-lot-accounting.md)。
   真实根声明快照重提依赖票 local-012。**local-012 已收口**（2026-11-14）：留存脚本
   checksum/schema 指纹改取自载荷本身并补写 lifecycle COMPLETE 三段，真实根新快照
   `snapshot:config:etf_share_conversions:sha256:a2c118a8…` 经 `SnapshotReadService.read`
   全门读出，#767/#768 重提已越过 freeze_share_conversions。
4. **碎份会计（条件性，2015-04-15）**：510500 ×0.28032483 折算已声明；百份整数倍持仓
   换算非整数。**票 local-003 已实现**（2026-11-14）：上交所结果公告原文「折算后的基金
   份额计算至整数位（小数部分舍去，舍去部分计入基金财产）」——无持有人现金腿；引擎实现
   floor 语义+声明 odd_lot 规则字段，比例改按公告精确值 0.28032483；无规则非整倍仍
   fail-closed；见 [ADR 0017](../../adr/0017-etf-share-conversion-drift-and-odd-lot-accounting.md)。
5. **2016 前股票状态（#766，来源缺证）**：见上节已知缺口。**票 local-003 已裁决改写**
   （2026-11-14）：#791 守卫扩展后实测源可服务 pre-2016（采样 2,4xx-2,8xx 行/日），
   缺口=留存快照（非源不可服务）；补数=生产摄取路径整窗重采（真实根写入，依赖 local-012）；
   见 [ADR 0018](../../adr/0018-pre-2016-stock-status-coverage-adjudication.md)。
6. **全市场池冻结扫描内存包络（#766 真实运行基础设施阻断；已由票 local-002 解除）**：
   四次提交均在冻结扫描 10-25 分钟内被静默终止（独占运行时 worker 单线程 98% CPU、
   ~7.6GB/47.7% 内存后消失，无 traceback）；对照组同代码 13 成员 ETF 池冻结秒级完成、
   22 会话股票窗冻结完整通过。2026-11-14 票 local-002（grid 分块 lineage + 结果物化 +
   水位守卫 + 逐块进度日志）落地后：全市场 grid 冻结峰值 RSS 2.28GiB、约 17.6 分钟完整
   完成、`get_bars` 可服务，第五次提交不再静默终止（实测与数字见
   [freeze-memory-benchmark-2026-11-14.md](freeze-memory-benchmark-2026-11-14.md)）。
7. **股票池 dividend 申报史完整覆盖（已解除）**：dividend 冻结以全池最早上市日
   1990-12-01 为下界逐格校验，留存申报史不覆盖——票 local-013（2026-11-14/15 用户授权）
   经生产按标的摄取链整池重采 5,846 成员（唯一窗起点+journal 断点续跑+空载荷双确认，
   83 只 DQ 拒收族=同公告行仅分红年度/实施公告日一列分歧，DQ unique 键补
   report_date+implementation_date 放行），覆盖缺口归零；run `bfbb6b626e63` 完整通过
   覆盖网格。其后阻断链：56 笔送转『实施』行缺除息日（票 local-027 已收官）→
   送转税务证据（local-029 已合并）→ 601939.SH 实施公告日双版本冲突（票
   local-028 已收官 2026-11-15：引擎裁决「同事件公告时间戳选晚」——经济事实
   全同仅实施公告日不同=公告修订变体选晚，全池横扫 2,618 组放行）。现行阻断=
   票 local-030（null≡0.0 事实孪生 ~1.1k 组+53 组真经济冲突，证据
   local-028-pool-sweep-*.csv）。

以上阻断均为「目标所需来源与会计缺证」，按总规格属于未完成项，不以缩区间/缩池关闭
三类 2014 起目标；每条的恢复路径在 [real-runs.json](real-runs.json) blockers 节。

## 多年窗固定样例（三票共享页面旅程）

`tests/system/fixtures/decade_backtest_app.py`（真实生产 app + 真实引擎，仅隔离 state）：

- 12 只 ETF、错峰上市：2014 前上市 7 只；159941 2014-12-15（窗口中段上市）；
  512880 2016-07-08、512100 2016-11-03、159985 2019-12-05、588000 2020-11-16（生命周期进入）；
  159917 2015-08-27 退出（真实退市锚定收盘 1.746/1.615/1.770）。
- 事件：159901 现金分红（2015-06-09 除息）；159941 1:4 折算 + 零成交停牌会话
  （2022-07-05/06，#762 真实事实）；510880 声明 10% 限幅一字到带日（2016-07-05）；
  159915 限幅 10%→20%（2020-08-24，#758 事实）；588000 声明 20%。
- 旅程（`backtest-decade.spec.ts`，两条用例）：策略页提交回测（2014-01-01→2026-11-06，
  历史重建用途）→ 首请求缺 `fund_adj` 冻结失败并持久化 → 补证端点 → 「补证后沿原配置
  新建运行」→ 新运行完成（父运行可追溯）→ 收益报告页年度表现表（13 个年度行，2014-2026）
  + 同值年度 CSV + 成交 CSV → 请求与冻结来源面板逐日参与（晚上市 not_listed→warmup→eligible、
  退市成员退出说明、零成交会话）；趋势旅程另断言跨折算/停牌的净值连续与无虚构成交。

## 验证记录（本地实际执行）

- 单元/集成：`backtest_yearly` 手算样例 7 项（含年度收益连乘==总收益回归与缺 initial_cash
  回落）、facade 年度派生 3 项、报告路由年度透出 1 项（含 mock 契约感知）；
  materialize `--force` 整池替换 4 项（2 场景 × 2 池，含成分插入步注入失败的原子性）；
  web 年度表/CSV/映射/表单 datalist 单测（含映射对净值端点非正行的逐行降级与跳过行说明）。
- 正确性修复（#766 #767 #768）：年度收益锚定上年收盘/首年 initial_cash；web 年度映射
  逐行降级不再因单行异常放大为整份报告失败；`--force` 整池替换单事务原子化。
- `task type -- --tests`：0 errors。`task arch-check`：通过（arch-smells 通过）。
  biome（触及的 web 文件）：无诊断。
- `task check-contract`：通过（v1.json `yearly_performance` 描述对齐锚定与空列表语义，
  integrator lease 下再生成契约链并刷新 R5 preflight 冻结证据，相关 16 项测试复跑通过）。
- `task test-system`（含本批新增 decade 车道，年度行费用合计改为逐年 total_fee 求和对账）：
  见交付报告实际执行结果。
- 真实运行：状态与产物见 [real-runs.json](real-runs.json)；本文件不冒充真人验收。

## 附录

- ETF 池冻结选择文件：`etf-pool-selection.json`（canonical SHA-256 由
  `materialize_research_universe` 输出：`instrument_registry:sha256:c781aa549a0b1e3c222fffe163079d489c833e4267c6c68f38a7a445824ae8ea`）。
- 不代表中证官方成分；固定样本存在选择与存活者偏差；严格历史可得性未认证；
  不授予策略晋级、信号启用或 Paper 授权。
