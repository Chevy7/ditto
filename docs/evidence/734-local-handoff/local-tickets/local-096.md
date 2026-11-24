# local-096 · Prefect worker 子进程的系统服务上下文、收盘发布身份与配置漂移

- 标签：`needs-triage`（D1–D5 待用户裁决；ETF 规则缺口须人工判断）
- 状态：开放。第 1 项已定位、已重启、已实证；第 2–5 项未解决
- 负责人：未认领
- 父票：[数据侧终审评估地图](local-082.md)
- 关联：[数据侧终审改进与收口规格](local-095.md)（其 T13 的根因在第 1 项，T6 的实例在第 5 项）· [local-050](local-050.md)「收盘发布衔接」· [local-043](local-043.md)（状态覆盖裁定 365 条）· #613 Prefect 摄取接管 · #615 launchd 不可用
- Blocked by：D1–D5 须用户裁决；ETF 规则缺口须人工判断
- 创建：2026-11-24 · 更新：2026-11-24
- GitHub 同步：未同步；URL：无

## Problem Statement

我是这个平台唯一的使用者和值守人。2026-11-23 早到 11-24 上午，Prefect worker 拉起的每个 flow 进程都取不到供应商数据。顺着查下去发现，夜间收盘版本其实一直不是夜间链自动发布的，正式环境两份配置文件之间也有漂移。补 2026-11-23 这一天时，这些缺口逐个露了出来。

## 事实（2026-11-24 查证）

### 1. worker 子进程拿不到系统服务——已定位、已重启、已实证

- **范围**：2026-11-23 06:18 到重启之前，worker（pid 256，2026-11-12 由 ZCode 3.17.2 启动）拉起的 flow 进程共 9 个，363 次供应商请求全部是 `request_error`，耗时 1–6 毫秒，0 次成功。同一时段其它进程全部成功，包括 08:35 正式 flow 失败的那几秒里，对同一代理、同一主机新建的 22 条隧道。升级前启动的 flow 进程不受影响。
- **机制**：这些进程启动时有 `libxpc.dylib` 断言失败，整个运行期间没有激活任何系统服务连接，DNS 服务日志里没有它们的记录。沙箱模拟同型：取不到 SystemConfiguration 时 `urllib.request.getproxies()` 返回空字典，httpx 改走直连；取不到 DNS 时请求以 `httpx.ConnectError: [Errno 8] nodename nor servname provided` 瞬间失败，不建任何连接。
- **时间线**：ZCode 在 2026-11-22 19:42 升级到 4.0.0，旧实例在 11-23 早间消失。worker 是旧实例启动的，此后它新拉起的子进程继承了失效的系统服务上下文。Clash Verge 在同一时段升级，与此无关。
- **重启**：用户指示后，10:21:39 按 `.cache/prefect-worker/start-worker.sh` 重启，新 worker 是 pid 67930。只给旧 worker 发停止信号时它在退出流程里挂了 45 秒以上；再给日志包装进程发信号后两者立即退出。
- **实证**：17:40–17:55 经新 worker 对 11-23 跑了两轮 `nightly-close-prod`，共 388 次供应商请求，全部 HTTP 200，其中 1 次也没有 `request_error`。新进程有正常的系统服务连接，没有 `libxpc` 断言。
- **未直接读到的一环**：出故障的真实进程里 `getproxies()` 的返回值和异常原文没有留证。close 事件不存底层异常，`map_http_error` 写进 `details["original_error"]` 的原文只存在于内存。

### 2. worker 拉起的夜间链发不了收盘版本——未解决

- 规范发布在代码版本是 `unversioned` 时拒绝执行（`prepare_history.py`）。worker 的启动脚本不设 `DITTO_GIT_SHA`、`DITTO_RESEARCH_CODE_VERSION`、`DITTO_RESEARCH_ENVIRONMENT_LOCK_HASH`，所以 worker 拉起的进程里收盘发布恒为 `blocked: canonical publication requires a fixed code/environment identity`。2026-11-24 17:44 对 11-23 观测到这条。
- 近期每天的收盘版本都不是 Prefect 运行发布的：11-19 的版本发布于 11-20 15:53，11-20 的发布于 11-20 23:00（耗时 22 分钟）并在 11-23 重发；这几晚的夜间链在发布之前就结束了。
- 这与 [local-050](local-050.md)「收盘发布衔接」写的「21:55 父 flow 在摄取完成后触发发布」不一致。

### 3. production 配置缺三组裁定——未解决

- `config/development/data_source.env` 有 `STOCK_STATUS_COVERAGE_RULINGS`（365 条，2026-11-17 随 local-043 加入）、`DIVIDEND_AMOUNT_RULINGS`、`DIVIDEND_DISTRIBUTION_RULINGS`；`config/production/data_source.env` 自 2026-10-03 起未改，这三项都没有。
- 正式 API 进程以 `ENVIRONMENT=production` 运行，Prefect flow 以 development 配置运行。
- 后果实测：2026-11-24 17:57 用 API 进程的环境发布 11-23，被 `unknown stock status: 1002675 (002731) 2026-10-23 起` 挡住。002731 退市整理期的状态缺口只在 development 的裁定清单里有覆盖。

### 4. 11-23 的收盘发布卡在 ETF 规则声明——未解决，须人工判断

- 2026-11-24 18:07 以 development 配置加正式身份重试：股票范围暂存完成（122,443,708 字节，18:17:55），随后整体返回 `blocked: missing/ambiguous ETF rule: 2001193 2026-11-23 trading_category`，没有发布任何版本。当前生效版本仍截止 2026-11-20。
- 规则声明取自冻结输入里的 `etf_reference`，`_declared_values` 要求每只 ETF 在该日对每个字段恰好有一条生效声明。报错点名的 2001193 是 588000（华夏上证科创板 50 成份 ETF），是库里编号最小的 ETF，很可能是第一个被检查到的标的与日期，不一定是它本身有问题。是「缺失」还是「重叠」没有查清。
- `etf_reference` 的台账只在 11-03、11-12、11-21 有成功行；夜间链里这一步在正常的夜晚也是 0 秒 `error`。
- 11-23 当天有 17 只主动管理 ETF 上市，11-24 又有 2 只。
- 这次失败留下一份没有被引用的版本清单 `e60bee8a…`（18:17:55 写入），对象仍在。按既定的离线维护流程处理，本次未清理。

### 5. 21:55 的两条轨道互相限流——未解决

- 11-24 21:55 的常规夜链经新 worker 拉起，474 次供应商请求全部 HTTP 200，没有 `libxpc` 断言。首轮有 8 个数据集被限流，收盘发布被第 2 项的身份门槛挡住，当前生效版本仍截止 2026-11-20。
- 同一分钟，工作日 21:55 的命令行摄取自动化在拉同样的五个数据集。留证里两者相隔 0.2 秒：21:55:46.043 夜链的 `stock_daily` 成功（5,576 行），21:55:46.251 自动化的 `stock_daily` 被限流。台账只留最后一次写入，于是 `stock_daily` 的 11-24 行是 FAIL，而数据已入库、就绪检查为 ready。这是 T6「台账保留上次成功事实」的又一个实例。
- 那个自动化自己的说明写着双轨观察期已于 2026-10-27 结束，但它仍在 21:55 摄取。两轨同时跑既制造限流，也制造假失败。

### 附：2026-11-23 补数结果

- 台账从 40 个 FAIL、7 个 SUCCESS 变为 45 个 SUCCESS、2 个 FAIL。
- 第一轮有 8 个数据集被 Tushare 代理端点限流（`请不要超过10个线程`）：日更一次并发拉几十个数据集，超过端点的并发上限。第二轮全部成功。11-20 那天这些数据集也是尝试 2–3 次才成功的。
- 两个 FRED 数据集的 11-23 行由手工调用 FRED 刷新补上（`macro_indicators` 406 行、`commodity_daily` 9 行）；FRED 的定时 flow 只处理当天，02:00 的修补只管 tushare 来源。
- 仍失败的两项：`fund_share` 在等 ETF 参考分类的回执，预期今晚 02:00 的近窗强制刷新接手；`hk_hold` 在隔天补数时取回 1026 条却全部映射不到标的——正常每晚它是 0 行成功，这次因为运行日晚于交易日，披露知识的日期回退成了运行日，日志同时提示披露日历已超出有效期。

## 待裁决

- **D1 夜间收盘发布由谁完成。** (a) worker 启动脚本带上正式身份，让 21:55 的父 flow 按规格自己发布，正式切换流程同步维护这三个变量；(b) 保留显式的发布步骤并把它排进日程。两者都要让 21:45 的预检能发现「今天没有发布」。
- **D2 正式环境的配置基准。** 把 production 的 `data_source.env` 补齐三组裁定，还是明确正式环境就走 development 配置。现状下两份配置给出不同的发布结果。
- **D3 worker 的宿主与预检。** worker 现在挂在当前 ZCode 实例下，下次 ZCode 升级而 worker 存活时第 1 项会重演。可选：launchd（#615 当时的结论是不可用，需复核）、从 Terminal 启动、或在 21:45 预检里加「worker 环境的 `ZCODE_BUILD_COMMIT_ID` 与当前不一致就重启」和一次经 worker 发出的真实取数探测。另建议 close 事件补记 `original_error`，约 5 行改动。
- **D4 11-23 的 ETF 参考声明。** 需要先判断 `trading_category` 在 11-23 是缺失还是重叠，再决定补声明还是改规则来源。在此之前 11-23 及之后的收盘版本都发不出去。
- **D5 21:55 命令行自动化的去留。** 停掉它的五数据集摄取（只留 `verify-eod` 与对账行），或把它挪到夜链之后。

## 验收

- 连续三个交易日，收盘版本由 D1 选定的路径自动发布，回执为 `published`，无需人工提供身份。
- 以 `ENVIRONMENT=production` 执行一次发布能通过状态检查。
- 模拟一次应用升级（或重启 worker 的宿主应用）后，worker 拉起的 flow 仍能取数；21:45 预检能在 21:55 之前发现失效的 worker。
- 21:55 之后台账里没有两条轨道互相挤占产生的 `RATE_LIMIT`。
- 一次失败的供应商请求，其异常原文能在 `close-run-*.jsonl` 里读到。

## 2026-11-24

- 立票。第 1 项的排查与重启记录在 [local-095](local-095.md)「根因更正」一节；用户当日指示「重启」「合并」「补一下，都合并了吧」。
- 21:55 常规夜链（11-24）：474 次请求全部 HTTP 200；首轮 8 个限流，`fund_share` 等近窗刷新，收盘发布被身份门槛挡住。11-24 台账 39 个 SUCCESS、9 个 FAIL。
- 11-24 的两个 FRED 失败行是今早 07:30 的 flow 留下的，已按 11-23 的同一方式手工补上（`macro_indicators` 374 行、`commodity_daily` 9 行）。
