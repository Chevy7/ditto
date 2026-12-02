# 日用工作台的数据资格与恢复体验

2026-11-30，上海时间。正式工作台的固定版本研究结果已经可以重开，盘后首页仍会同时给出没有证据支持的绿色数据状态和严重对账告警。对研究结果的限制说明可保留。每日操作的首要改进是让首页和系统页对“已验证、尚不知道、确有差异、需要我处理”给出可核查的回答。[产品验收约定](../../../apps/web/PRODUCT.md) · [现行稳定性规格](../../evidence/734-local-handoff/local-tickets/local-112.md)

## 现场与复核方法

- 21:56–22:01 从新 Chromium 上下文打开正式 Web `:5173`，分辨率 1440×900，上海时区。运行配置指向正式 API `:18059`。读取 `/ditto-build-metadata.json` 与 `GET /api/v1/status`，Web/API 提交均为 `23df29a03ab7b0301b53fb33a1742e353031b394`，契约均为 `deb13dc6…69ce6b9`。七个页面初读均成功，未捕获页面异常、HTTP 4xx/5xx、业务写请求。属于机器浏览器在自然夜链期间的正式读回，真人首用、账户写入和自然通知到件各须独立取证。[正式切换原件](../../../.cache/local-112-production/formal-http.json)
- 为便于复核，以下给出相同页面、请求、关键响应与静态反例。实时响应会随摄取推进。最稳定的操作对照是系统页主动选择 **11 月 27 日**。能直接复核动量与短窗回测的证据均使用已保存运行。生产缺证状态的复核没有发起生产写入。[已保存三条研究与重开说明](../../evidence/734-local-handoff/local-tickets/local-107.md)

| 正式入口 | 当次能完成的判断 | 已见边界 |
| --- | --- | --- |
| 首页 `/` | 21:56 的收盘摘要显示核心数据 2/5。21:59 展开“查看详情”时为 4/5。能看到股票和 ETF 均可使用至 11-27 的旧版、各自最近核验时刻、21:55 夜链已领取、次日两融 09:50 首抓未到期。 | 日用决策、PIT、对账与批次原料并列，决策数据“正常”与对账告警存在下文两个独立反例。上次合格日与下一步在折叠区内。 |
| 系统 `/system/` | 实测交易日切换。11-27 共 48 份，47 新鲜、1 不适用。客户端临时阻断来源摘要 GET，出现“不可用”及请求失败，恢复请求后点“刷新证据”，可重新读回日期。 | 在没有 critical 或 warning 的 11-27 仍报 46 项需要关注；点首个任务显示健康日历。来源请求失败时的详情为英文 `Failed to fetch`。 |
| 因子 `/research/factors/momentum_1m` | 已保存 1 次正式动量评价，固定 11-02 至 11-27；19 个评估日、14 个标签到期日、13 个有标签日，111,572 个合格证券日，72,259 个有成熟标签。能看到缺整行、不可定价与有限值分母，均值 -0.0121、p=0.8865，曲线不填断口。 | 已有评价可直接查看。独立不可变诊断表单仍要求 Snapshot ID、Registry Hash 和日期窗；当用户需要诊断时，单靠目录无法在该表单直接选择一个已保存的制品。 |
| 回测目录及 ETF 结果 `/research/backtests/` | 能从目录重开 11-16 至 11-27 的 ETF 趋势研究，10 个 NAV 点、固定运行与版本，页面明确受限历史、执行完成和 Paper 授权边界。已有成交、审计、导出入口。 | 10 个交易日的实盘代表性有限。33.6% 年化出现在主 KPI，短窗只用于验证链路；建议与窗口/成交数同读。列表还有一个长期显示运行中的任务，见下文。 |
| Paper 和 Manual | Paper 渲染已有模拟账户和两个会话入口，手工账户渲染空状态、系统身份自动生成、追加更正/冲正与期初入账规则。 | 这次只验初始工作面。人工条件模拟新会话仍暴露账户/会话/策略 ID；策略交接已有自动生成会话身份。正式 Manual 当前没有可检查的真实账本。 |

### 最优先的两个反例

**P1 · 首页把缺证写成正常，把未知写成已发生差异。** 相同默认策略的 `GET /api/v1/manual/daily-decision/v3?strategy_id=seed_etf_industry_rotation` 同时返回下列值。

| 字段 | 正式读数 | 页面 |
| --- | --- | --- |
| `v2.run_package.outcome`，`v2.data` | `missing`；所需数据集、源快照和逐项状态均空；freshness 为 ready，DQ 为 passed | 决策数据“正常” |
| `reconciliation` | status 为 unavailable、differences 为空 | 全局严重告警“执行对账不一致” |
| 总决策 | blocked，风险报告与 V2 资格阻断，缺少账户基线 | 主决策正确拒绝。此样本未产生交易或执行越权 |

原因分别在服务端缺运行包仍将 data_ready 置真、V2 把该布尔值同时解释为新鲜度和 DQ 通过，以及首页把所有非已对平都翻译成不一致。建议由数据投影区分未评估、显式无适用输入、有证据通过和失败；首页对“未对账”和“检测到差异”分别表达。**验收**沿现有 API、首页与冻结回归跑四态：无包、缺数据、有证据对平、确有差异。无包不报通过，无实测差异不报账错，真正差异保留警示；其他真实业务阻断维持。建议 0.5–1.5 人日，含跨栈字段若需调整时的契约生成与测试。[来源投影](../../../packages/application/src/ditto_application/queries/daily_decision_projection.py#L279) · [响应映射](../../../packages/application/src/ditto_application/queries/daily_decision.py#L336) · [首页解释](../../../apps/web/src/features/home/api/home-projection.ts#L118)

**P1 · 系统页的“需要关注”不能当作今天的待办数。** 21:56 动态样本有 17 个 critical 和 29 个 info，首屏写 46 项。另选 11-27，`GET /api/v1/ingestion/catalog/source-health/summary?trade_dates=2026-11-27` 返回 critical 0、warning 0、info 46，首屏仍写 46。在正式页面点“任务详情”，首条为 calendar，来源状态 ready，“阻塞原因”为 unsupported_sources_present。当前实现取关注数组长度作总数，并无条件选择第一行作默认待办。ETF 份额未到时还把 1,741 个缺口代码直接铺在摘要里，妨碍查找真正需要介入的项。建议摘要只汇总行动项、写明受阻用途；保留单主源与不适用源信息作为说明；提供 ETF 缺口数量、少量示例与完整名单下钻。**验收**复用上述两个交易日，11-27 显示零条告警、可下钻 46 项说明且“任务详情”不指向 ready 日历；混合样本将逾期、需要人工介入的用途置顶，未到发布点只显示等待。不需要开发新的生产重跑命令。建议 0.5–1 人日。[计数映射](../../../apps/web/src/features/system/api/system-overview.ts#L75) · [待办选择及名单](../../../apps/web/src/features/system/components/system-page.tsx#L153) · [Google SRE 的用户影响与行动性原则](https://sre.google/resources/practices-and-processes/incident-management-guide/)

### 其余投入按使用触发

1. **P1 · 首次日用签收前，把可用日期和用途移到摘要。** 价格与执行、因子和账户事实应各自给出结论。21:59 已有两范围 11-27 的旧版可用，首层仍只见“等待发布回执”。用已有回执显示“今日处理中，上次价格版至 11-27”，并给出资格入口；哈希、各类快照、部署信息留在下钻。首页保持打开 72.2 秒仅发起一次收盘请求，本次 4/5 与独立 GET 一致，未观测到跨状态错误。如果要用该屏值守，显示最后核验时间与显式刷新即可。验收覆盖等待、部分发布、两范围都可用、后补、休市和旧版可用。预算可与前项合并。[收盘组件](../../../apps/web/src/features/home/components/close-data-health.tsx#L237) · [查询默认刷新](../../../apps/web/src/providers/query-provider.tsx)
2. **P1 · 回测任务生命周期先查单条旧运行。** 正式目录一条股票选股轮动自 11-17 至 11-30 仍显示 running，GET 明细为进度 0、0/0 日、无当前步骤、report_state 空。11-22 的旧证据已列该 ID 为 running。不能从这两次读数推断工作进程已死。先用 run ID `cbf078e1…322f5e5` 核执行者/恢复记录与原时间。若已失主，按既有真实状态与恢复入口留原记录；若是受控保留样本，界面应说明。验收是用户能分辨仍推进、暂停和待恢复，不重复提交。先限 0.5 人日辨因。[历史运行原件](../../evidence/734-local-handoff/local-078-evidence.md) · [回测目录](../../../apps/web/src/features/backtest/components/backtest-list-page.tsx)
3. **P2 · 让诊断与人工模拟入口消费已存在的业务对象。** 当首个真实诊断或手工 Paper 任务使用这些路径时，允许按因子、数据范围、日期选制品或按名称选择账户/策略，系统绑定精确身份。现有已保存评价与已生成策略交接会话均可复用。验收为无需人工复制内部 ID，刷新后仍回到同一制品或会话。开发上限建议分别 1 人日；尚无制品时给出空态和生成条件。[因子诊断](../../../apps/web/src/features/research/components/factor-page.tsx#L184) · [Paper 两种会话](../../../apps/web/src/features/portfolio/components/paper-account-workspace.tsx)
4. **真人放行单列。** 让维护者在正式 UI 用同一日期说明“什么现在可用、什么仍缺、下一步做什么”，再重开既有回测查看固定输入、成交和费用，用合适的隔离样例演练账本更正与恢复。单人产品只需记录任务、错判、卡点和修复结果。保留已验短窗的研究入口，以真实长窗、事件持仓和有权账户决定相应的升级资格。[产品验收](../../../apps/web/PRODUCT.md) · [QuantConnect 结果、订单事件与日志](https://www.quantconnect.com/docs/v2/cloud-platform/backtesting/results)

## 性能与可接受边界

七个路由的初读从导航至网络空闲约 0.67–2.43 秒，含浏览器空闲等待，不作为页面 SLO。另测正式系统页从导航至正确交易日出现，首读 0.882 秒，五次重载为 0.847、0.837、0.335、0.337、0.344 秒，nearest-rank p95 为 **0.847 秒**；自然夜链同期正在运行，样本覆盖该工作面这一小段，优于原有 3 秒预算。来源隔天排序正常、限制说明较长、某些深层诊断保留技术字段、可读旧结果但不给 Paper 资格，都可以接受。保持现有构建和查询链路，把工程时间花在错误提示和真实业务决策上。[原性能预算](../../evidence/734-local-handoff/local-tickets/local-112.md) · [QuantConnect 保存结果与导出](https://www.quantconnect.com/docs/v2/cloud-platform/backtesting/results)
