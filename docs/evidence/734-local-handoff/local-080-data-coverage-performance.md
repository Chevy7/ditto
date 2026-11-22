# local-080 正式数据覆盖与交互基线

2026-11-22 上海时间，只读复核正式 API 和 Web
`b7dca1b16e37b71d868c46c5e449502bb9af24c6`，契约 v1 SHA-256
`4e9803555d3d67ba7062ef3b52ac02448abafac889458619097b5c447348a682`。
[规格](local-tickets/local-080.md)

## B1 · 冻结分母与业务日来源

选取最近已有收盘证据的 11 月 20 日，按 #711 原消费者执行记录恢复冻结 47 个 ID。
正式目录中 48 个 ID 和当前合同一致，后来登记的 `etf_dividend` 独立记录。
冻结 47 项全部有目录资产和业务日来源判定，选择源有 35 fresh、1 stale、
11 missing。正式页面 48 项有 35 fresh、1 stale、12 missing，新增项当日
缺源。冻结样本内，上一轮具体消费者 47 项可读，按此前各自声明用途为 19 ready、
28 partial；以下日期状态不重新授予消费资格。
[47 项冻结用途](../../data/readiness-711-2026-11.md#47-项逐项证据) ·
[当前合同](../../data/coverage-contract.yaml)

联合原合同、#711 消费者凭据和本次正式目录，逐项保留声明范围、频率、历史范围及
行数轴、提供者 API、字段、来源、当前结构签名、单位与时间版本相关限制、当前日
完成或覆盖缺口和原用途入口。合并快照在实施工作区
`.cache/local-080-evidence/b1/formal-47-use-snapshot.json`。当前日来源计数
来自源总览，以下用途仍依各自原始凭据。

- `fund_share` 的 1,723 行为当日已存数，选定源仍为 stale，完成行数与时间为空。
  当日完整且分类的 ETF 行情候选回执缺失，ETF 市场份额保持待验。正式 ETF 固定
  版本已登记限定研究池的价格、因子及执行对象，产品用途仍以固定池与相应证据
  单独判断。全市场份额、现金事件、严格 NAV 均另有门。
  [ETF 份额前次日账](local-077-evidence.md#t2--etf-份额日账)
- `dividend`、`earnings_express`、`earnings_forecast`、`fund_portfolio`、
  `top10_floatholders`、`top10_holders` 的本次来源快照报告零行且 fresh。
  零行证明该回执实际没有返回行。合法无事件仍由各自事件范围与完成证据裁定。
  `pledge_ratio` 的历史连续七个周请求为源空，永久停供和实际无质押仍待证。
  `hk_hold` 依实际制度分段和披露日历，旧行只按原声明用途读取。
  [补偿与源端范围](../../data/readiness-711-2026-11.md#五个失败请求的有限补采) ·
  [来源及时间合同](../../data/readiness-708-2026-11.md)
- `etf_reference` 的本次动态选源因 `selected_source_unsupported` 明确阻断。
  已有固定发布仍保留其原参考快照。`etf_daily` 和 `fund_adj` 当日源状态
  missing，固定研究池版能读的行情与因子见 D1。全市场覆盖仍待独立分母。
  月度、周度、参考定义和名称等低频项继续对各自窗口查证。单日缺源的
  迟发与停供原因待证。
- 严格财务历史、累计 NAV 及低频披露仍按本来已证的字段、公告范围与版本限制。
  11 月 2 日至 19 日指定策略的固定版财务预检通过，2018、2024 的指定窗
  仍拒绝。资金画像 09:15、生产次日信号、Paper 与 Manual 仍需各自正式用例，
  五交日稳定性和夜间补偿须随实际运行验收。
  [覆盖限制](../../data/readiness-711-2026-11.md#结论与剩余条件)

### 逐 ID 对拍

状态列依次为原 #711 声明用途和本次 11 月 20 日选定源。有效行数是本次
来源回执字段，缺字段保留为「—」。

| 数据集 | 冻结用途状态 | 选定源 | 当日选定源状态 | 回执行数 |
| --- | --- | --- | --- | ---: |
| `adj_factor` | ready | tushare | fresh | 5585 |
| `balance_sheet` | ready | tushare | fresh | 49391 |
| `calendar` | partial | tushare | fresh | 365 |
| `cash_flow` | partial | tushare | fresh | 49530 |
| `commodity_daily` | partial | fred | fresh | 8 |
| `corporate_actions` | partial | tushare | fresh | 9742 |
| `cyq_perf` | partial | tushare | fresh | 5572 |
| `dividend` | ready | tushare | fresh | 0 |
| `earnings_express` | ready | tushare | fresh | 0 |
| `earnings_forecast` | partial | tushare | fresh | 0 |
| `etf_basic` | partial | tushare | fresh | 1873 |
| `etf_daily` | partial | tushare | missing | — |
| `etf_nav` | partial | tushare | fresh | 10124 |
| `etf_reference` | ready | tushare | missing | — |
| `fina_indicator` | ready | tushare | fresh | 49484 |
| `fund_adj` | partial | tushare | missing | — |
| `fund_portfolio` | partial | tushare | fresh | 0 |
| `fund_share` | partial | tushare | stale | — |
| `futures_basic` | ready | tushare | missing | — |
| `futures_daily` | partial | tushare | fresh | 1081 |
| `fx_daily` | ready | tushare | fresh | 42 |
| `global_index_daily` | partial | tushare | fresh | 115 |
| `hk_hold` | partial | tushare | missing | — |
| `hsgt_top10` | partial | tushare | fresh | 20 |
| `income_statement` | ready | tushare | fresh | 50024 |
| `index_basic` | ready | tushare | fresh | 20913 |
| `index_daily` | partial | tushare | fresh | 178 |
| `index_valuation` | ready | tushare | fresh | 15 |
| `index_weight` | partial | tushare | missing | — |
| `industry_classification` | partial | tushare | missing | — |
| `industry_mapping` | partial | tushare | missing | — |
| `limit_list` | partial | tushare | fresh | 93 |
| `macro_indicators` | partial | fred | fresh | 404 |
| `margin_trading` | partial | tushare | fresh | 2019 |
| `moneyflow` | partial | tushare | fresh | 5580 |
| `namechange` | ready | tushare | missing | — |
| `pledge_ratio` | partial | tushare | missing | — |
| `st_history` | ready | tushare | missing | — |
| `stock_basic` | partial | tushare | fresh | 5924 |
| `stock_daily` | partial | tushare | fresh | 5573 |
| `stock_limit` | ready | tushare | fresh | 5940 |
| `stock_status` | partial | tushare | fresh | 5584 |
| `top10_floatholders` | ready | tushare | fresh | 0 |
| `top10_holders` | ready | tushare | fresh | 0 |
| `top_inst` | ready | tushare | fresh | 627 |
| `top_list` | ready | tushare | fresh | 73 |
| `valuation_metrics` | ready | tushare | fresh | 5572 |

逐项合并快照观测于 15:00:05，SHA-256
`187a2fdc3b0e976ccc0ebe4b82426abeebfaf1ecdc802fc87a3cc5c8072887e4`。
本次重新读取了 47 项的目录和日期来源。逐字段值、范围、单位和修订的应用消费
沿 #711 原运行留证，当前逐项的重新消费与补偿结果仍需各自正式入口验收。

## D1 · 可用固定输入与既有对照

11 月 2 日至 19 日的三条真实策略预检各通过。逐个读取正式不可变清单并确认引用对象
有本地文件。回测与同量直接 Parquet 使用下文记录的冻结副本。

| 用途 | 当前固定发布 | 策略 / 已读决策日 | 实存对象引用 |
| --- | --- | --- | ---: |
| 纯 A 股价量 | `57d2eb0f3393c52d6a480fc3bbff4f19f2d762ca168c2619c443e13712fe93fe` | `seed_stock_price_momentum@1` / 11-02、11-09、11-16 | 134/134 |
| A 股财务 | `fc5def7b9a9d36ee9322c547b45a46d48dad2a4a86b8d66a961a99ea3f188e74` | `seed_stock_selection_rotation@1` / 11-02 | 138/138 |
| ETF 价格执行 | `26d7a8930d3a307603a63be5100450b2e616d5f0146acb2e259576256bef3628` | `seed_etf_trend_swing@1` / 11-02、11-09、11-16 | 16/16 |

两份 A 股的执行窗都起于 2014-01-01，清单价格数据起于 2013-01-01。
ETF 当前版本只有 13 个成员，执行从 2026-11-02 起，现金分红和份额转换
均为 0，适用于价格执行对照。ETF 事件对照仍需有事件、可查原件并绑定完整
执行和持仓路径的发布。预检与清单身份在
`.cache/local-080-evidence/d1/formal-pinned-inputs.json`，SHA-256
`c3b1b80f89f1055c4267b06fcdbb61528eea80685731d3ba52f12def2069b394`。

local-050 留有三份真实短窗旧基线。财务、ETF 价格和 ETF 事件的普通入口 /
预选同一清单中位分别为 0.353 / 0.348、0.591 / 0.559、1.622 / 1.619 秒。
第三例含 5 次分红和 20 条权益流水。历史样本每种五组新进程，运行路径用同一
校验、PIT、成交、费用和报告持久化，实际对照只提前选定不可变清单。
对应确切版本在本次已检查的正式目录、Ditto 工作区、旧测量缓存与临时根
中未查到实存清单。旧样本继续按原执行提交使用。现行可取版本的整程对照见下文。
[原回测对照和复跑入口](../../evidence/local-050-baseline/README.md#普通回测与预选-parquet-清单的整程配对) ·
[既有对象读取配对](../../evidence/local-050-baseline/canonical-reader-pairs-2026-11-18.json)

### 11 月 22 日实际整程对照

在固定代码 `e3c1e257841e2d6324e4e9bc0f9da8b624b8189a` 上，从正式只读
SQLite 一致性读取和已固定清单构建异根工作副本，复制 152 个实际规范 Parquet
对象。各对使用相同的版本、证券池、请求、列、预热、PIT 数据、手续费及执行引擎。
普通入口保留首次摘要校验，直接扫描入口预选同一清单、先核全部对象摘要，再
在同一引擎路径用 Polars 按文件直接读取。计时到报告和逐笔制品实际读回。
各对读取计划、选中对象逻辑字节及包含订单、账本、费用、净值和每日账户状态
的摘要一致。用新进程首轮和同进程调整初始资金后的第二轮分别观察。

| 实际策略及固定窗口 | 会话 / 成交 | 普通首轮 / 第二轮（秒） | Parquet 首轮 / 第二轮（秒） | 进程峰值 RSS 普通 / Parquet |
| --- | --- | --- | --- | --- |
| A 股价量，11 月 2–19 日 | 14 / 56、54 | 10.555 / 5.540 | 5.646 / 9.078 | 1,296 / 1,397 MiB |
| A 股财务，11 月 2–19 日 | 14 / 20、20 | 7.312 / 22.927 | 18.917 / 15.502 | 1,371 / 874 MiB |
| ETF 价量，无事件，11 月 2–20 日 | 15 / 6、6 | 0.399 / 0.533 | 0.466 / 0.328 | 360 / 322 MiB |
| A 股价量长窗，9 月 1 日–11 月 19 日 | 52 / 239 | 45.218 / — | 182.766 / — | 918 / 634 MiB |

上述整程批次与本地回归共享机器，七对经济结果一致。价量首轮和财务第二轮
分别超出该对的整程建议预算，其他配对普通入口较快或在预算内。绑定分组件
各 20 次的 p95 为 A 股价量 2.493 秒、财务 1.490 秒、ETF 0.128 秒。并行回归
进入收尾后各重测 20 次，p95 分别为 0.654、0.743、0.006 秒，均在 1 秒预算内。
整程样本用来核对等量和记录实测，独立反复计时仍是整程预算门。
同四个短窗请求倒换测试次序后再次核对，四对经济摘要仍相同。
A 股价量普通 22.854 / 12.811 秒、Parquet 11.554 / 7.069 秒，均超出该对建议值。
差距主要出现在运行时准备和引擎阶段。财务普通 11.563 / 8.555 秒、Parquet
14.359 / 12.852 秒，两对均在建议值内。该轮与串行回归和 Web 单测共用主机，
继续保留独立预算复验。ETF 当前版本无股息或份额折算事件，历史 ETF 事件窗口
仍缺可取固定版。

最终代码 `6372dcc5c` 上，在并行回归及 Web 完成后，A 股价量以同固定
版和两档初始资金再对拍。普通为 7.031 / 6.040 秒，直接 Parquet 为
6.396 / 6.667 秒。两对经济摘要和实际读取计划一致，两对均在整程建议值内。
长窗独立计时、自然发布重叠和真实 ETF 事件范围仍待测。

原始脚本和输出位于实施工作区 `.cache/local-080-evidence/d1/`，包括
`prepare.py`、`paired.py`、四种实际请求、`paired-results.json`、
`recheck-results.json`、`final-stock-results.json`、`binding.py`、`binding.json`、
`binding-second.json` 和逐对日志。运行方式为从固定代码检出根
执行 `PYTHONPATH=. uv run --no-sync python <evidence>/paired.py
<evidence>/<workload>.json catalog|parquet --repeats 2`。冷样本为两模式各自
独立进程的首轮，文件系统缓存沿实际主机状态。直接路径预验耗时及完整的
绑定、逻辑读取字节、运行时准备、引擎、入库和总耗时分别保存在原始日志。

## D3 · 正式交互读侧

工作站主机 macOS arm64、Chromium 1234。正式服务持续运行，两组均按每次请求
最多 10 秒执行。浏览器日期固定在上海时间 11 月 20 日，仅用于设定默认业务日。
每个冷浏览器样本独立启动 Chromium，导航至 48 项来源总览和 ETF 份额待验
渲染。暖样本用同页刷新。缓存状态为新浏览器或同浏览器，服务进程与系统缓存未重启。
HTTP 至完整响应体记录耗时及解码后的字节数。p95 取最近秩。

| 路径 | 样本数 | p95 秒 | 响应体字节 | 结果 |
| --- | ---: | ---: | ---: | --- |
| 系统页新浏览器导航 | 8 | 2.403 | 117,618 | 48 项完整 |
| 系统页含新浏览器启动 | 8 | 2.559 | 117,618 | 同一组导航 |
| 系统页浏览器暖刷新 | 12 | 0.592 | 117,618 | 48 项完整 |
| 来源总览直接 HTTP | 12 | 2.827 | 117,618 | 48 项完整 |
| 首页收盘 11-20 | 12 | 2.242 | 7,530 | ready，核心 5/5 |
| 首页收盘 11-23 排程前 | 3 | 3.999 | 2,117 | incomplete，核心 0/5 |
| 固定版财务预检 11-02 至 11-19 | 12 | 2.012 | 1,756 | 合格，唯一决策日 11-02 |
| 指定 2018 / 2024 财务反例 | 每窗 3 | 3.802 | 2,049 | 明确拒绝缺证财务 |
| 旧报告列表两页，各 5 条 | 每页 12 | 0.061 / 0.030 | 3,725 / 4,123 | 总数 38，列表页无重复 ID |
| 旧报告 / 严格净值 | 各 3 | 3.423 / 1.245 | 211–212 / 212 | 404，原件缺失 |
| 旧报告逐笔兼容页 | 3 | 0.912 | 96 | 200 空页，原件缺失见报告入口 |

浏览器单独实见首页 11-20 核心 5/5、11-23 核心 0/5，回测列表和
`77ce20b4` 的「原报告缺失，净值不可用」。系统页单次浏览器内注入 504 后，
切日期间保留旧日期，失败后健康条和正文显示不可用。504 未送到正式 API。
当前 3 秒的系统页 p95 和 10 秒的交互预算在此批样本内达标。旧报告均缺正式原件，
正向大明细分页待有可读且有规模的正式固定输入。
正式响应未暴露 SQL 行数或内部读盘字节；自然发布重叠、临时盘峰值容量和
服务冷启动随真实窗口另测。测量结束时可用盘约 29 GiB，本次未清理。

原件在实施工作区 `.cache/local-080-evidence/d3/{browser-r2.jsonl,consumer-browser.jsonl,formal-http.json}`。
浏览器来源总览及 HTTP 样本 SHA-256 分别为
`ffc39af6fc0a3201834acf59255509cdde7eefbca87d59361ac8264b411b0a6c` 和
`c3e635db172ce2df1a55cf663753597de8f6a0bf8d660e800feb06b54f9c0bb7`。
