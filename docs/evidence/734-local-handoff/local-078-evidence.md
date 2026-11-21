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

正式 API `/readyz` 就绪，`/api/v1/status` Git 为 `4480c027d26146efcdaa5829b25d0ca0b6b0c4d6`，v1 契约为 `19119fd5d6cf7e7ad55763d50a9d35623fb98da0f37b6a41cc724268c3e54dd3`。正式 Web 地址 `127.0.0.1:5173` 可读，原制品身份见下轮切换基线。Prefect 的四条记录均在 `ditto-data-pool`，process 池为 READY，工作目录为 `ditto.worktrees/local-077`，状态根为正式 `ditto/data`。该 checkout 的 HEAD 与四条排程中的部署版本均为 `6e068114600006e64fc715094b21ec8cf05e74a5`。 [既有切换与回退](local-tickets/local-075.md) · [回退制品与版本](local-077-evidence.md)

| 上海时间 | 部署 ID | 待领取运行 ID | 实际入口（模块末段） | 取证状态 |
| --- | --- | --- | --- | --- |
| 11-23 21:55 | `6fa08813-60b8-4947-8ec0-11a4d5201fc0` | `01a1fdea-1702-799c-aead-7ed4855cda39` | `history_publication.nightly_close_flow` | Scheduled |
| 11-23 22:45 | `90902af4-88e0-468c-a6fe-2f5c0e929d7e` | `01a1fdea-1720-7299-bbc9-d32c5d9120ed` | `history_publication.close_session_deadline_flow` | Scheduled |
| 11-24 02:00 | `7730b11e-8f86-40de-885d-38981cb317eb` | `01a1fdea-170d-7738-b26d-5f7e2f1098ce` | `repair.daily_repair_flow` | Scheduled |
| 11-24 07:30 | `16df05e0-eecc-4e28-9f08-18c28975ee67` | `01a1fdea-16f9-7cbf-8fcf-489795ff2d4f` | `history_publication.close_session_deadline_flow` | Scheduled |

切换候选与旧版回退应在正式授权后按本表核对。自然阶段业务日为 11-23，实际执行及页面读回待上述窗口取证。SMTP 和并发写入期间性能随原排程验收。自动因子首条规格仍未配置，NAV 严格历史用例按票内用途门排期。
