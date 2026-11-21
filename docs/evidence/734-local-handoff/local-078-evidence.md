# local-078 实施与取证

上海时间 2026-11-22。实施分支 `codex/local-078`，起点 `b5203b453e7551ff23884635dfa353a2f9c0bd0d`。正式状态只读，反例、重试与恢复在独立根验证。 [票据](local-tickets/local-078.md) · [原审查](../../research/2026-11-22-ditto-data-release-review.md)

## 旧结果影响台账

正式 API 和 SQLite 再读均为普通回测 38 条。以下 6 条已用同月或同 ISO 周内的两个新计划日证实调仓错配。逐条检查报告索引指向的文件，6 份 JSON 均缺失。固定规范版本与工作台原样重跑资格均为空或不可用。索引中的 `code_version` 为策略摘要，实际执行 Git 提交待核验。原运行、审计和索引保留，引用中的收益、换手及费用应标注频率错配。原始固定输入查回后才能原样重跑。 [前次审计 SQL](local-077-evidence.md#t1--旧回测影响清单)

| 运行 | 策略版本（均 v1） | 原声明 / 计划日数 | 窗口 | 同周期反例、审计 ID |
| --- | --- | --- | --- | --- |
| `77ce20b4` | `seed_stock_selection_rotation` | 月频 / 3,086 | 2014-01-02 至 2026-10-16 | 2014-02-07、02-10 / 1、21 |
| `8ee0de7e` | `seed_stock_selection_rotation` | 月频 / 3,086 | 2014-01-02 至 2026-10-16 | 2014-02-07、02-10 / 68182、68202 |
| `issue711-limited-20261108` | `seed_stock_selection_rotation` | 月频 / 22 | 2026-10-01 至 11-06 | 2026-10-08、10-09 / 136363、136383 |
| `3390c20d` | `ordinary_stock_acceptance` | 月频 / 20 | 2026-10-08 至 11-06 | 2026-10-08、10-09 / 136905、136909 |
| `59531074` | `seed_etf_industry_rotation` | 月频 / 21 | 2026-10-08 至 11-06 | 2026-10-08、10-12 / 136959、136964 |
| `3802d0ca` | `seed_etf_trend_swing` | 周频 / 21 | 2026-10-08 至 11-06 | 2026-10-12、10-13 / 137094、137099 |

已存 5 个策略版本中，`seed_stock_selection_rotation@1` 与 `ordinary_stock_acceptance@1` 引用旧 `value_pe`，共关联 29 条运行，其中完成 4、失败 16、取消 8、运行中 1。引用证明适用风险，最终组合差异待拥有原输入的对照重算。五条策略都没有 `value_pb`，源码中只有其注册声明。正式评价运行、严格实验和实验 attempt 各为 0 条。已完成三条老回测明确记录 lag 0，对本票窗尾延迟缺陷不适用，其余三条完成记录缺执行延迟字段。此结论只覆盖已读工作站索引。

另 32 条频率证据不足，失败 23、取消 8、运行中 1。以下用原 SQLite `strategy_run` 的完整 ID 留索引，缺完成结果与固定数据版本。统一保留原身份，后续仅按新增证据更新分类。窗口均为 2014-01-01 至 2026-11-11，策略版本见下表。

| 原运行 ID | 状态 | 策略与版本 |
| --- | --- | --- |
| `7c48126f7581ae7f407bb5f79e8fb39de6c3a83c6e9b9d8ece8ab21663210126` | cancelled | `seed_stock_selection_rotation@1` |
| `a1dc0e4fb05b9b5d9e8f69bad56c091d61335bb2f2949ff2976764bf97af5e58` | cancelled | `seed_stock_selection_rotation@1` |
| `d3ccefa9f62143df4b577743dd41ae179896b5d34a33f5ae55136877b6d0d534` | cancelled | `seed_stock_selection_rotation@1` |
| `92ce5bf8ccb98fea9c01eed32db531bfba1c8c679fa4a3cebe07885d87d4ec85` | cancelled | `seed_stock_selection_rotation@1` |
| `d8215a1b62eb8e434f78f885f1d66e3972e85e3e10580eff2103536a0dcc39a8` | cancelled | `seed_stock_selection_rotation@1` |
| `f0b258012d69839b55ccb6261bfcc3ab90496f86c121b44839822becf1104926` | cancelled | `seed_stock_selection_rotation@1` |
| `48866ddecf5fbf039ee3892856502c9b23089bc2647a5bf68591e77b958b7446` | cancelled | `seed_stock_selection_rotation@1` |
| `79ca191ad2e4a45ab374bcbd84cfa0e03f82cca496cc08e0d2ef012e12d2275c` | cancelled | `seed_stock_selection_rotation@1` |
| `ba7ef9eead782c7c6f01846c3509be4eb3468f26937446358eff6a0378d818ed` | failed | `seed_etf_industry_rotation@1` |
| `f294f12e534c58f244c6c0129cda29a4f60d76de3e6f44fae75a11bb9c8a9733` | failed | `seed_etf_industry_rotation@1` |
| `70fa6b07309610de60fbda59d23c92cd08348bd9c66074f50de34a148a4b52ca` | failed | `seed_etf_trend_swing@1` |
| `806e18545c519b528dc309c569aca093026a4a81835372ecf513378b7e3b37c9` | failed | `seed_etf_industry_rotation@1` |
| `9f304c6cf700b04a73e8b4418716e2b4770a41c79b31067d96e48b1a7597d2eb` | failed | `seed_etf_trend_swing@1` |
| `3f7d56ab370a31d0dff94cd9a357b72cd603c54690febb5afd7492e327560671` | failed | `seed_stock_selection_rotation@1` |
| `d82b80091ad4dd8e5d28c61a0f466e81036ef80fde5de3d36e9062cd1bebc0af` | failed | `seed_etf_industry_rotation@1` |
| `e697fc6bc87f15877fd9d1e2fdbf4da9fafc4ff6334c87113064f7a3f25d30f1` | failed | `seed_etf_trend_swing@1` |
| `042b7cd4cccbf606431d0c35d51b8320f5cc943674118b0eed7deceef16c38e9` | failed | `seed_stock_selection_rotation@1` |
| `9fb9b9f66f0fc3464886fdae0aea346e2b81f64241f821f0149a2f83d3622c70` | failed | `seed_stock_selection_rotation@1` |
| `bfbb6b626e6301f44d39195315b6efa638e04b3edb5acc136d87dfd477496493` | failed | `seed_stock_selection_rotation@1` |
| `682155580dc98dac4b699b22bde777a1dd0cd606d85e02d0c28e1ccfacb8323b` | failed | `seed_stock_selection_rotation@1` |
| `8e85b43433ca95e16ccc90a3c19ebdea0e6ec8d6004f2ace73f312dc2c0a8cb8` | failed | `seed_stock_selection_rotation@1` |
| `c31d590a375609021755b438b4c1339f893c9d9a235c46cd67424e7f0814327b` | failed | `seed_stock_selection_rotation@1` |
| `c8a7fb4c4ceeef3277c3b27ad8244cb26328cf2cdf11b4405f997dd24d8250ba` | failed | `seed_stock_selection_rotation@1` |
| `751a24fa02ff17afccb4a930c6dd4c3b9c439bdf4c19048b7cc0dbe02eb6cab6` | failed | `seed_stock_selection_rotation@1` |
| `c5d60c63b6b616906e6f7bbde89cb847d22247d15978bfc9363adcfa63666fee` | failed | `seed_stock_selection_rotation@1` |
| `4b901108931a8e7133a64fac79071efaeda299613c5eaac10fa735f3e1396460` | failed | `seed_stock_selection_rotation@1` |
| `1160e49bd3f8882f6bd6209b3d24a861a3f6c36594245c41755b6d391cb0fe83` | failed | `seed_stock_selection_rotation@1` |
| `e96d14083a29a2c1243b85e9a680485e9524b2a6fb8e45168dbdaa29eb70f382` | failed | `seed_stock_selection_rotation@1` |
| `d189b2735b8f43eb316e9a58dd5c9b8a4954d7a7d6915d8b0aa742e0cc67a547` | failed | `seed_stock_selection_rotation@1` |
| `62d460bb8df189d838bf5bdae8335e5c3a79585805ee2fac80fa51ed336f85d9` | failed | `seed_stock_selection_rotation@1` |
| `634264bfb3327ec061ae80aaff4857987fe6b11a9c9610e91407a5ececad4aae` | failed | `seed_stock_selection_rotation@1` |
| `cbf078e1b35f9339fe2d1553ffe445d3a3848e9b30b591ea275ea1cfb322f5e5` | running | `seed_stock_selection_rotation@1` |

## 正式切换与自然夜链

正式 API `/readyz` 就绪，`/api/v1/status` Git 为 `4480c027d26146efcdaa5829b25d0ca0b6b0c4d6`，v1 契约为 `19119fd5d6cf7e7ad55763d50a9d35623fb98da0f37b6a41cc724268c3e54dd3`。正式 Web `127.0.0.1:5173` 的实际资源 `button-BTzF5DfQ.js` 嵌入同一 Git SHA 和契约 SHA-256。Prefect 的四条记录均在 `ditto-data-pool`，process 池为 READY，工作目录为 `ditto.worktrees/local-077`，状态根为正式 `ditto/data`。该 checkout 的 HEAD 与四条排程中的部署版本均为 `6e068114600006e64fc715094b21ec8cf05e74a5`。 [既有切换与回退](local-tickets/local-075.md) · [回退制品与版本](local-077-evidence.md)

| 上海时间 | 部署 ID | 待领取运行 ID | 实际入口（模块末段） | 取证状态 |
| --- | --- | --- | --- | --- |
| 11-23 21:55 | `6fa08813-60b8-4947-8ec0-11a4d5201fc0` | `01a1fdea-1702-799c-aead-7ed4855cda39` | `history_publication.nightly_close_flow` | Scheduled |
| 11-23 22:45 | `90902af4-88e0-468c-a6fe-2f5c0e929d7e` | `01a1fdea-1720-7299-bbc9-d32c5d9120ed` | `history_publication.close_session_deadline_flow` | Scheduled |
| 11-24 02:00 | `7730b11e-8f86-40de-885d-38981cb317eb` | `01a1fdea-170d-7738-b26d-5f7e2f1098ce` | `repair.daily_repair_flow` | Scheduled |
| 11-24 07:30 | `16df05e0-eecc-4e28-9f08-18c28975ee67` | `01a1fdea-16f9-7cbf-8fcf-489795ff2d4f` | `history_publication.close_session_deadline_flow` | Scheduled |

切换候选与旧版回退应在正式授权后按本表核对。自然阶段业务日为 11-23，实际执行及页面读回待上述窗口取证。SMTP 和并发写入期间性能随原排程验收。自动因子首条规格仍未配置，NAV 严格历史用例按票内用途门排期。


## 隔离实施证据

首个实施提交为 `bfca0f4c54bb24830dd9fb1efc21cf7da4eec6e8`。后续复审按同一起点对照。以下记录实际入口和样本，正式运行证据见上节。

| 项 | 入口与结果 |
| --- | --- |
| 01 | `test_canonical_backtest_flow.py::test_publication_real_trades_and_restart` 10 项通过，覆盖实际规范发布、成交、摘要、净值和逐笔成交重开，固定版重放和撤销。写中断测试在真实文件落盘后注入失败，未登记半成品，重试后单一目录与索引可读。`77ce20b4` 的测试副本经列表和详情显示月频错配、原报告缺失，新工作台用显式报告检查读净值。 |
| 02 | 实际注册、普通策略和严格研究固定输入分别验证 `value_pe` v2。历史决策 2024-01-02、信息截止 2024-01-01，以此前 2023-12-29 决策价 10 对拍 EPS 1、−0.01、2，得到 0.1、−0.001、0.2。普通入口沿已冻结的 PIT 复权决策报价语义。原 v1 研究重放仍按所绑定的旧代码与注册身份核验。 |
| 03 | `ForwardReturnService` 读取真实发布清单。1 月 5 日对齐截面晚入、出池和晚到证据分别作哨兵，合格两只的候选和标签各为 2，Rank IC 为 +1.0。明确保留晚到出池前可知的旧成员。横截面物化在排序前按成员证据缩池，个体过去行情可预热。旧物化缺可知时间证明时要求复核或重建。 |
| 04 | 实际模拟撮合周五 03-06、周一 03-09、周二 03-10 固定交易日历。lag 2 保留原到期 03-10，经检查点三部分序列化、读回、哈希核对再续跑，订单、成交、费用、账户均和一次运行一致。严格实验固定折内 lag 1 和 2 及合法续跑对拍通过。生产工作台只恢复失败或取消且保留原截止，严格折的入口仍拒绝已完成窗口延长。 |
| 05、06 | `test_close_worker_and_cli_keep_scope_verification_evidence` 从无预填核验文件调用实际收盘 worker 函数体，注入固定 A 股和 ETF 规范版本，走真实 HTTP 收盘回执与 Typer CLI。保持长度改 ETF 对象一字节后强制核验，原 A 股可读、ETF 当场失效、CLI 对双范围退出 1、只核健康范围可成功。原件恢复后精确复核才恢复 ETF。该 fixture 注入已发布规范输入，正式上游来源和 Prefect 自然领取仍待调度。 |
| 07、08 | ETF 适配器、真实摄取、回执、旧日补洞与目录入口用例覆盖错证券、名单漏项、场外证据、无市场分母与 4→74 单标修订。原市场份额 4 的版本未改，目录诊断追到新修订来源。11-19 留存行情/份额原始 2,180/1,823 行，识别 1,721/1,722 ETF；11-20 原始 2,186/1,822，识别 1,721/1,723。两天报价与份额集合均与物理存储一致，报价 ETF 缺份额为 0。回放采用 11-21 留存名单 `dd331263f124a9b7bcc88da2b0f4ca41fcb928daba03805152de60358b9b71d5`，历史市场回执资格仍由各自时点证据决定。 |
| 09、12 | 工作站备份配方 v4 和同一恢复根运行，端到端对拍 10 份原格式回执及原件引用。验证首次发布、22:45 逾期、失效、晚补与待办。同根 02:00、07:30 定位坏日和文件，继续正常待办及当前截止。旧 v3 明示收盘运营证据范围。 |
| 10 | 实物化常数 ETF 截面通过 HTTP 创建、保存、重开。候选和成熟标签均 12，逐日 Rank IC 为空、有效日 0，新展示统计为空，五组中四组每日样本数为 0。CSV 导出携带每组实际样本数。独立 next-open-hold5 拒绝 NaN、无穷和有限输入运算溢出，接邻正常标签成熟。 |
| 11 | stock_daily、fund_share、dividend 的技术质量检查与真实摄取路径覆盖必需键缺列、空值和重复键。合法缺少可选列通过，拒绝件没有完成凭据。 |
| 13 | 无效配股价 −2、缺失和非有限值按不可比较处理，合法配股、负送转各按原字段规则验收。11-20 留存 Fuyao 原件 299,594 字节，SHA-256 `3cbd371c283bbd26433e0fb5657035848d27793567ece106a038a1f51674a4a8`，原文件时间推到 21:55:28，比较 cutoff 22:45。Tushare 快照 `5ab9d3af98c82e9dee564cede0dbadd37affb084877e350a820d0b413331105f`，前收日为 11-19。变化、事件、配对、可比各 12，12 对均在 0.5% 容差内，冲突 0，隔离保存并读回。 |

## 审查

- **规范轴首审**指出成员入出池可知时间、横截面物化、v1 兼容、回测同 ID 领取、截止首见证时间、备份历史引用需要收敛。
- **规格轴首审**独立跑通报告写失败重试、同长度坏件、常数截面保存、引擎跨窗交接。发现旧 ETF 回执复用、成员证据、历史规范引用、首次核验留存和严格已完成窗口的入口差距。后续变更与实际复验按实现提交归档。

同一工作站上的首次全量后端运行在开发并行期间得到 18,700 通过、71 跳过、3 失败，失败包括旧因子 v1 断言、已存在快照读取导入的精确允许集、应用层异常类型。Web 两次运行各触发一个未改模块的超时，串行定向重跑加本批两个 Web 文件合计 44 通过。首次系统测试启动时运行中的契约源码和静态快照身份不一致，后续使用固定提交重复。


复审修复的定向证据：

- 报告读取沿 v1 原行为提供兼容入口。新版工作台明确请求报告资格，缺失返回 404，列表和详情分别提供报告状态与已证频率。SQLite 实际读回及 Prefect 重试失去领取时的状态保护通过。已保存的评价提供独立的可空 `ic_statistics`，旧统计字段保留供 v1 兼容。常数截面新展示和导出使用空统计。
- 成员入池与出池证据分别定时。出池有效日后才观察到的移除不会改写之前的截面。缺出池证据的可变池判待验。排序物化使用同一成员判定并在清单标记语义，候选决策日跨越池变化时拒绝移动原横截面。11-20 两个正式固定版的注册成员入出日期与各自 roster 一致，A 股 5,848 项，ETF 13 项。
- 截止用首次完整核验，实测首次提前或晚于截止一秒，原证据保留，健康重验更新最近一次。联合收盘、备份和规范发布检查 101 项通过，含真实 A 股和 ETF 清单引用、历史版本缺失拒绝，以及坏归档保留并单日隔离。
- 旧 ETF A-only 行情回执的回归同时保留原固定制品和原始 A+B+场外响应。原有完整标记无法继续跳过日摄取或作为份额分母，目录判待验。超出强刷窗口的旧日可枚举，原始分类补齐后正常跳过。定向 266 项通过。

四个正式队列入口已通过各自部署目录内的解释器导入，来源是 `local-077` 的工作目录。两条截止入口共享同一 flow，02:00 入口来自 `jobs/flows/repair.py`。取证期间未切换任何正式组件。

复审末轮补证保留原始窗口边缘。构造 02-01 名义出池、03-01 才观察、02-02 开窗，冻结入口保留该区间。恰在开窗收盘已知的旧退出会排除，无法核实的退池保留供待验。ETF 日线公共读取仍返回原列，摄取只有本次实存原始市场页才添加覆盖凭证。备份、恢复和校验按业务日、范围和固定版本明示当前见证缺口，首次或归档见证无法替代当前见证。截止回执单独引用的 Fuyao 原件也进入必需引用校验。


## 最终本地门禁

执行代码为 `9aae0c27cadf05f8d98cb95309fc90c3445eb1c6`，OpenAPI SHA-256 为 `c70eb0eef8d43c44a6eb9ec4f086e33b98d2dcae318a606d6264f1c0123ae377`。系统验收的 Web 构建嵌入同一代码和契约身份。

| 检查 | 实际结果 |
| --- | --- |
| `POLARS_MAX_THREADS=2 task test -- -n 6 --no-cov -q` | 18,717 通过，71 跳过，0 失败。 |
| `POLARS_MAX_THREADS=2 task pit -- -n 2` | 970 通过。 |
| `task web-test -- --maxWorkers=2` | 266 文件、2,285 通过。Web 与契约文件从复审提交到最终代码无差异。 |
| `task arch-check` 和 `task web-static` | 43 条导入契约及架构检查通过，Web lint、类型、产品、token 与架构门通过。 |
| `task check-contract` 及 `oasdiff` 对 `b5203b453` | 快照和生成物一致，4 项契约符合性通过。相对任务基线无破坏性发现。 |
| `POLARS_MAX_THREADS=2 task test-system` | 单独运行 39 组、121 项通过，0 失败、0 跳过。上一次 30 秒夹具健康检查超时在该次复跑中消失。 |

两轴复审封闭了最终范围内的实现阻断。项目原始日志保存在本工作树 `.cache/local-078-evidence/`，包括 `backend-9aae0c27c.log`、`pit-9aae0c27c.log`、`system-9aae0c27c.log`、`web-final.log`、`contract-final.log`。系统测试产物在 `build/system-e2e/`。正式 API 四条排程的版本见前面取证。实际迁移和自然运行期间的证据保留在相应排程票中。
