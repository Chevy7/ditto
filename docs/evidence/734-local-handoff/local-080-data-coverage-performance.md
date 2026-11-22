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
有本地文件，回测与同量直接 Parquet 对照尚待在冻结副本完成。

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
中未查到实存清单。历史证据继续按原执行提交使用。D1 的当前候选长窗、
同进程扫参和等量独立 Parquet 装载仍待实际对拍。
[原回测对照和复跑入口](../../evidence/local-050-baseline/README.md#普通回测与预选-parquet-清单的整程配对) ·
[既有对象读取配对](../../evidence/local-050-baseline/canonical-reader-pairs-2026-11-18.json)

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
