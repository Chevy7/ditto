# Ditto 摄取、发布、运行与性能评估

评估时间为 2026-11-20 17:23（上海）。比对本地 `main` `7a308f7cf`、生产运行 `0ba1d91a5` 及登记的价格与执行版本 `3c2499e5`。复核既有测量、源代码、排程与浏览器见证，并只读检查正式状态回执与磁盘空间。

## 判断

单写者的 **来源观察 → 规范 Parquet → SQLite 发布清单 → 固定版本消费** 已达到高标准个人日频架构应有的设计强度。纯 A 股普通研究的全窗回放、真实文件校验、应用绑定和隔离恢复已有实证，重复装载接近裸读成本。日用成熟度仍取决于自然夜链和同版工作台签收。容量余量、在途写读尾延迟、合法迟发与失败恢复是眼下比存储改造更值得关注的运营问题。

| 审核项 | 已证事实与边界 |
| --- | --- |
| 摄取与补偿 | 11 月 19 日 50 个 Prefect 子任务 `Completed`，其中 10 个业务失败。431.58 秒墙钟与 1,555.03 秒累计任务时间各自有意义；当日旧日志缺 HTTP 起止。修复前样本日更 7/7 业务失败、repair 10/10 失败。11 月 20 日经授权定向补采 8/8，五项 EOD 覆盖至 11 月 19 日，旧失败继续可查。供应端 8 次线程限流报错与 21:55 两入口同时启动均有证据，真实请求并发与限额作用域待实测。滑动窗口限流器使用进程内内存，不提供跨 worker 配额证明。[补采与限流证据](../evidence/734-local-handoff/local-tickets/local-057.md) · [运行分母及 HTTP 观测](../evidence/734-local-handoff/local-tickets/local-063.md) · [限流实现](../../packages/data/src/ditto_data/sources/tushare/utils/rate_limiter.py) |
| 规范发布与恢复 | 单写者锁内固定输入，先安装并 fsync 内容寻址文件，再在同一个 SQLite 事务确认版本及复用来源资格、更新范围指针。显式 ID 与当前入口均检查撤销，读侧校验实际解析字节与物理 schema；孤儿预检保护已登记版本。11 月 19 日主根登记前补齐 50 个该用途需要的源快照及 920309.BJ 成员区间，并核验 7,445 个来源快照。手动登记及正式页面读回仅证价格与执行；含财务候选独立保留。`main` 下次部署基线应明确核对正式 cohort，当前生产候选比 `main` 多 14 个提交。[实现](../../packages/data/src/ditto_data/services/canonical_data.py) · [范围与跨根差异](../evidence/734-local-handoff/local-tickets/local-061.md) · [生产切换见证](../evidence/734-local-handoff/local-tickets/local-065.md) |
| 自然运行 | 21:55 单一显式父 flow 等摄取终态，按用途检查后发布，缺口进入一轮有界补偿。凌晨 02:00 独立修复，22:45 和次日 07:30 留证与告警。`0ba1d91a5` 休市手动 canary 验了父子顺序；此时自然运行尚未发生。主根 `2026-11-19` 回执 `published_at=2026-11-20 15:53:50.692`，目标日和发布时间均可核查，因子预期/实际为 `0/0`、`not_configured`。本机 SMTP 与正式收件证据分开。首批纯 A 股至少一次合格真实定时发布及本人任务签收，整体继续按原 47 项口径和适用连续运行门收口。[收盘时序](../evidence/734-local-handoff/local-tickets/local-062.md) · [生产切换见证](../evidence/734-local-handoff/local-tickets/local-065.md) · [数据使用前验收](../data/readiness-711-2026-11.md) |

## 同机性能与容量

| 样本 | 观测 | 适用边界 |
| --- | --- | --- |
| 规范 reader，固定同文件、同投影 | 绑定 p95 0.592 ms；股票全窗直读、首次校验、再请求中位 0.2194、0.4513、0.4387 秒；短窗复用 0.205 ms；最大 RSS 2.319 GB | 120 个配对样本达到既有本地装载对照预算。股票及 ETF 全窗超 256 MiB 缓存会重读，OS 缓存未控制。物理 I/O 和网络未测。[配对样本](../evidence/local-050-baseline/canonical-reader-pairs-2026-11-18.json) |
| 全市场价量/执行构建 | `7077fb7e` 有 14 表、162 分区、67,254,877 行，三次独立全量中位 443.97 秒。对应单日扩窗 432.86 秒、峰值 3.99 GiB，150/162 分区复用、逐分区同独立全建。11 月 19 日隔离纯价格与执行构建 352.46 秒、3.92 GB RSS；含利润表及负债表构建 499.05 秒、4.67 GB RSS | 全建低于 15 分钟目标，单日样本超过 300 秒对照值，且 16 GiB 稳定、串行完成优先是用户已确认的取舍。上游等待、下载、规范构建分别计量。[全窗实测](../evidence/734-local-handoff/local-tickets/local-050.md#2019-年-12-月登记权利与全市场恢复) · [11 月 19 日候选](../evidence/734-local-handoff/local-tickets/local-061.md) |
| 策略整程与大明细 | 三组小样本普通/预绑定中位 0.353/0.348、0.591/0.559、1.622/1.619 秒；一次真实 2014–2026 全市场普通回测覆盖 3,122 个会话、32,242 笔模拟成交，耗时 4,619.07 秒，RSS 高水位 2.90 GiB、采样物理峰值 3.44 GiB。18,268,750 行的实际明细首读摘要 0.168 秒、100 行分页 0.016 秒，进程峰值 0.458 GiB | 76 分 59 秒是整场引擎运行，避免与发布、输入装载混算。小样本整程等量对照已证，长窗迭代和生产 HTTP 并发尚需针对实际工作负载测量。[整程实证](../evidence/734-local-handoff/local-tickets/local-050.md#普通回测整程配对与门禁) · [明细测量](../evidence/local-050-query/README.md) |
| 并发读与容量 | 11 月 7 日补采期间真实 HTTP 44/44 为 200，最长 18.61 秒。11 月 20 日 17:23 只读 `df -k data` 显示 19,415,892 KiB 可用，约 18.5 GiB，卷使用率 91%。`du` 见 metadata 8.9G（含历史快照副本）、provider payloads 5.9G、backups 4.7G、canonical 735M | 已低于过去的 20 GiB 容量规划对照，分目录大小不可直接相加推断 APFS 可释放空间。尾延迟发生时无锁耗时分解。优先复核可用空间和实际写入临时峰值，按引用与保留责任盘点。[原并发证据](../data/readiness-711-2026-11.md#有限真实负载与容量) · [容量口径](../data/readiness-freeze-2026-11.md#恢复与容量冻结口径详证见-656-与基线文档) |
| 备份与恢复 | `7077fb7e` 与历史账户在独立根完成 v3 备份 114.72 秒、恢复 172.61 秒、验证 84.93 秒，20 通过/7 提示/0 失败，核对 14 表、7 制品及 32,242 笔成交。备份范围收敛到纯 A 股及该账户 | 演练证明限定范围内有恢复路径。现行方案暂停定期备份，当前最近可恢复点、不可重拉观察与 Paper/Manual 账本需在盘点时核实；当前快照及同卷副本仅覆盖部分故障。[恢复日志](../evidence/734-local-handoff/local-tickets/local-050.md#2019-年-12-月登记权利与全市场恢复) · [管理裁决](../evidence/734-local-handoff/README.md#发布裁决与执行顺序2026-11-19) |

## 一手实践与相应投入

- Zipline Reloaded 将摄取的价格、复权和证券库作为版本化 bundle，回测按指定 bundle 与时间复用已摄取制品，中断摄取不交付半 bundle。这与当前统一发布的形态相符。各决策时点的真实可知性仍由 Ditto 的业务时点证据、源版本与执行约束证明。[Zipline 数据包](https://zipline.ml4trading.io/bundles.html) · [Ditto PIT 合同](../../.agents/skills/ditto-pit-safety/references/pit-contract.md)
- Polars 可下推过滤和列投影。Ditto 在扫描前验证相关分区完整字节，短窗首先依赖分区选择；用同版裸读基线区分物理 I/O、哈希、查询和引擎，再决定热点优化。SQLite 单库事务适合窄目录切换，文件的安装、目录同步、哈希和恢复仍由应用负责。Delta 的单表事务无法直接替代含多种输入的发布组合；继续使用现有栈。真实多写者、远端对象存储或分区演进成本持续超出本地预算时，再做同样本试验。[Polars 优化](https://docs.pola.rs/user-guide/lazy/optimizations/) · [SQLite 原子提交](https://www.sqlite.org/atomiccommit.html) · [Delta-rs 事务](https://delta-io.github.io/delta-rs/latest/how-delta-lake-works/delta-lake-acid-transactions/#delta-lake-transactions-are-only-for-a-single-table)
- Prefect 状态描述运行，业务完成、目标日期、缺口和用户拿到的数据身份应由业务回执与浏览器读回。Google SRE 的用户侧测量和内部诊断区分适合借用到现有「数据健康」与按需告警。Tushare 公开频次表区分权限和接口；21:55 去重、错峰或限制并发应根据同 transport HTTP 的开始、结束、返回码与范围关联，优先调整现有设置。[Prefect 状态](https://docs.prefect.io/v3/concepts/states) · [Prefect 条件重试](https://docs.prefect.io/v3/how-to-guides/workflows/retries) · [Google SRE 监测](https://sre.google/sre-book/monitoring-distributed-systems/) · [Tushare 积分、频次与权限](https://tushare.pro/document/1?doc_id=290)
- SQLite Backup API 提供单库一致副本，发布目录、数据文件与不可重拉观察要作为可查证的整体读回。独立副本重启验证比自动备份次数更有判断力。优先查清现有最近恢复点与容量，按用户现行裁决维持手动范围，需加副本时先估计隔离恢复临时空间。[SQLite Backup API](https://www.sqlite.org/backup.html) · [Google SRE 数据完整性](https://sre.google/sre-book/data-integrity/) · [恢复与容量冻结口径](../data/readiness-freeze-2026-11.md#恢复与容量冻结口径详证见-656-与基线文档)

## 落地顺序与停止条件

1. 沿原生产验收票记录首个自然业务日的四个阶段与首页同版本读回。登记应跑分母和准点首次就绪，保留迟到恢复及前版，不将 `0/0` 当作已产出因子。同次核对正式 worktree、Web、API、定时 worker 与输入状态根。本人完成提交、结果回读和一次缺口恢复后，首批结论方可升级。[真实夜链](../evidence/734-local-handoff/local-tickets/local-065.md) · [正式研究验收](../evidence/734-local-handoff/local-tickets/local-050.md)
2. 容量优先于新增长窗重复实验。确认采集、发布、缓存和恢复实际空间峰值，先盘点可再生的临时文件及已退出实验的副本，再由已有维护窗口处理；源观察、当前和在途输入、账户及保留凭据按依赖保护。补采取证按 HTTP、DQ、写入与提交归因。只有同源竞争重现才错峰或收紧已有限额；只有延迟仍影响截止或交互才 profile 对应阶段。[运行取证](../evidence/734-local-handoff/local-tickets/local-063.md) · [数据保证与重拉恢复](../../CONTEXT.md)
3. 接一个当前真实策略需要的因子规格并验下游，按建议、ETF、严格历史和 Paper 各自的证据要求扩开。单日准备约 6–8 分钟、串行重任务、近期受限样本与上游个别晚发可接受，前提是既定使用时点可用或明确显示阻断及恢复、同版数据完整、受影响范围可定位。扩端点沿现有注册、覆盖合同、完成回执和实际消费者验收。跨多流程仍需为端点独有的空态、单位和时间语义提供证据，扩展成本主要在这里；等真实重复成本落地再抽取公共件。[注册权威](../../packages/application/src/ditto_application/processes/ingestion/dataset_registry.py) · [覆盖合同](../data/coverage-contract.md) · [长期执行顺序](../evidence/734-local-handoff/README.md#发布裁决与执行顺序2026-11-19)
