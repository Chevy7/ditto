# local-194 · Stage N2：V15 壳层视觉底座、`local-178` 微观结构与 TCA 合流及 macOS/邮件告警

- 本地 ID：`local-194`
- 状态：已完成（已完整合流 [local-178](local-178.md) 并经 [PR #64](https://github.com/Chevy7/ditto/pull/64) 合入 `main` `75bdaeec8`）
- 标签：`done`
- 负责人：antigravity
- 父票：无（下一阶段总纲 Stage N2，见 [下一阶段总纲蓝图](../../../plans/2026-12-16-ditto-v15-and-sota-next-phase-roadmap.md)）
- 关联：[local-178](local-178.md) · [local-193](local-193.md) · [local-195](local-195.md) · [Phase 4 实施方案](../../../plans/2026-12-14-local-178-phase4-intraday-microstructure-and-review-plan.md) · [V15 最终修改计划](../../../design/2026-12-16-ditto-workstation-v15-design-plan.md) · [V15 交互工作站设计候选](../../../design/2026-12-16-ditto-workstation-v15/README.md)
- Blocked by：[local-193](local-193.md)（已解除）
- 创建：2026-12-16 · 更新：2026-12-17
- GitHub 同步：PR #64 已合入；URL：https://github.com/Chevy7/ditto/pull/64

## Problem Statement

完成 Stage N1 信任止血后，个人量化交易者在日常盘前、盘中与盘后工作流中仍面临三大核心断层：

1. **交易时段完全缺少微观结构与日内执行洞察（`local-178` 尚未实施）**：现有工作台只有日/周线，交易者在 09:20–09:29 不可撤单竞价期无法快速筛查待执行信号的跳空透支（`Gap_ATR`）、竞价爆量与临时停牌/一字板；下单前看不到 5 档买卖深度、点差（bps）与 `1R` 下单金额占盘口深度的冲击比例；盘中看自选与持仓无法在不切出工作台的情况下刷新最新现价与距止损位距离；事后复盘只能看到日级收盘价，无法按真实逐笔拆解“隔夜跳空成本 vs 相对开盘择时 vs 相对当日真实 VWAP 执行超额”，也看不到 A 股 `T+1` 买入当日锁仓期承受的 5 分钟最大不利偏移（`T0_LockIn_MAE`）。
2. **现有前端壳层与视觉工艺已落后于 V15 定稿且存在长期阅读疲劳**：当前 Graphite G 暗色基线中有 77.5% 可见节点以 `10px` 渲染，双层顶栏占去 `84px` 纵向高度使 `1366×768` 屏幕主图被压到首屏中下部，缺乏统一的返回栈与无损覆盖式命令面板，系统页仍以运维术语为主而非直接回答“现在能做什么”，偏好设置也无活体预览。由于 V15 已把盘中微结构与日内 TCA 完整融入其桌面视觉语法，若先按旧 Graphite G 施工 `local-178` 再整站迁 V15 将造成 60% 以上的前端返工。
3. **本机常驻工作站缺少主动异常与风控触达**：即使后台嵌入式调度器在 20:20 跑完信号、在 09:24 发现待执行信号一字涨停/临时停牌、或盘中持仓跌破预设 `1R` 止损线，系统也不会通过 macOS 原生通知或邮件主动告知，交易者仍需人工反复刷屏检查。

## Solution

将 [local-178](local-178.md) 全部四批次能力、V15 桌面壳层与银雾/纯炭 OKLCH 视觉底座、以及 macOS 原生通知 + 邮件分级告警引擎**合流为一次性零返工的垂直交付阶段**：

1. **后端构建三层隔离的日内微观数据面与 A 股 T+1 TCA 引擎**：引入免付费零传递依赖的 `eltdx`（配腾讯 `ifzq` 降级兜底），在独立 `cache_root/intraday` 落地单一已收盘未复权 `5m` 原子层（Polars 毫秒级无损聚出 `5m/15m/60m`）与成交日不可变逐笔缓存（默认 `512 MiB` 惰性 LRU），在纯内存提供 TTL 3–30s 的轻量多标批量快照、5 档盘口、集合竞价与全市场脉冲；以 `tach.toml` 静态白名单彻底锁死日频黄金湖、因子、策略与回测零导入；`Manual` 单账本零迁移新增可选 `executed_at`（含同日未来时刻拒收）；纯零 I/O 数学层产出非重绘 `PDH/PDL`、`ORB-15`、`VWAP ±1σ/2σ`、真实逐笔 32 档 `VPOC/VAH/VAL`、竞价与 5 档流动性四档红绿灯，以及等权/金额加权双口径 T+1 日内 TCA 与 5 时段归因矩阵。
2. **后端落地克制去重的 macOS 原生通知 + 邮件双轨告警引擎**：复用既有 SMTP 邮件与 Keychain 托管，新增 macOS 原生通知通道与持久化去重冷却表，对 P0 运维故障双推，对 P1 决策与盘中越线克制单推并支持在设置页逐项开关。
3. **前端一次性升级至 V15 银雾/纯炭 OKLCH 壳层底座并同步落地盘中微结构 UI**：将 V15 亮色默认“冰川银雾 (`mist`)”与暗色“纯炭 (`carbon`)”、非彩色高对比主 CTA、古铜警示色、`52px` 左侧五域栏 + `44px` 单行子栏 + `28px` 全局状态栏与 `12px` 硬字号底线完整转写为 OKLCH 令牌；建立全局 `trail` 返回栈、`Esc` 逐层退出、`T` 键瞬切主题与无损覆盖式 `⌘K`；继续坚守 `Lightweight Charts 5.x` 并通过自定义 `ISeriesPrimitive` 还原 V15 的防碰撞右侧价签、偏移连接括号、在途空心柱、参考线与右侧 14% `VPOC`，直接按 V15 工艺一次性交付全站盘中实时报价、竞价流动性预检、日内 TCA 复盘、用途优先系统页与偏好活体预览。

## User Stories

### A. 日内微观数据底座、缓存隔离与上游缺陷防护（`local-178` 4A）
1. 作为个人量化研究员，我希望所有分钟 K 线与逐笔缓存均物理隔离存储在独立缓存根目录的 `intraday` 子目录下，且无论如何读写都绝不改动日频黄金湖文件或递增 `lake_generation_id`，以便日频研究与回测的**正确性保证**零受污染。
2. 作为系统架构师，我希望回测、因子、策略、主数据湖与主状态库模块在静态架构检查阶段就被强制禁止导入日内缓存或 `eltdx` 数据源（含 `TYPE_CHECKING` 形式），以便从结构上根绝盘中数据泄漏进历史研究。
3. 作为盘中看图交易者，我希望后端以已收盘未复权 `5m` 为单一原子缓存层并按 A 股上下午 120 分钟固定时段无损聚合出 `5m/15m/60m`（及可选 `30m/120m`），同时支持按主湖复权因子切换“原始价（对齐实盘成交）”与“前复权”，以便既省磁盘又与原始行情零误差。
4. 作为盘中看图交易者，我希望交易时段拉取分钟 K 线时，尚未收盘的在途当前柱仅在内存叠加展示并标明未收盘，绝不写入本地 Parquet 缓存，以便次日或盘后复盘绝不残留半截脏 K 线。
5. 作为 ETF 交易者，我希望数据适配器内建 L1 价格缩放自校准守卫，自动识别并校正上游对沪深 3 位小数 ETF 返回 10 倍逐笔与竞价价格的缺陷，同时兼容未来上游修复后的 1 倍载荷，并在极端越界错价时 fail-closed 拒收，以便 ETF 竞价与 VPOC 读数始终精确。
6. 作为 A 股复盘交易者，我希望历史逐笔拉取自动剔除 `15:05+` 的盘后 `status_5` 脏记录并统一物理单位为股与人民币元，以便计算出的当日真实 VWAP 与日线均价偏差稳定在 1 bp 以内。
7. 作为多标自选与持仓观察者，我希望多标批量实时快照在请求上游前自动按主数据剔除已退市或无效代码并按上限分片，以便绝不触发上游二分重试预算耗尽，80 只标的在毫秒级完成单包刷新且零写盘。
8. 作为长期运行单机工作站的用户，我希望分钟与逐笔磁盘缓存受 `512 MiB` 软上限 LRU 自动淘汰管控，多标签页并发查询同一标的自动单飞去重且同标的文件原子替换零损坏，即使长期探索也不会撑爆本机磁盘。
9. 作为盘中交易者，我希望当主日内源连续失败熔断 60 秒时，系统自动降级至腾讯轻量应急源提供近段 `15m/60m` 行情并明确标示降级来源；当全部日内源均不可用时，图表保留当前选定周期状态的同时自动优雅回退至日线并给出“恢复分钟源”一键重试，绝不白屏或伪造报价。

### B. 盘前竞价预检、微观结构与 A 股 T+1 日内 TCA（`local-178` 4B）
10. 作为次日信号执行者，我希望在 `09:20–09:29` 不可撤单竞价期一键预检当前待执行信号清单，直接看到每只标的的标准化跳空 `Gap_ATR`、竞价量比、`09:20→09:25` 匹配趋势、当日停牌/ST 拦截与四档可执行信号灯（可执行 / 追高警示 / 流动性偏紧 / 停牌或一字拦截），以便避开开盘追高陷阱。
11. 作为小市值与冷门 ETF 交易者，我希望在查看单标的或使用 `1R` 仓位试算器时，实时读取 5 档买卖盘口深度、点差（bps）、多档盘口失衡（`OBI_5`）以及计划下单金额占同侧 5 档挂单金额的比例，并在占比超过 25% 或点差超过 30 bps 时显式警示拆单或挂限价。
12. 作为 PA/ICT/威科夫交易者，我希望分钟图提供透明、非重绘的可选结构图层（`PDH/PDL/PDC`、`ORB-15`、逐日重置 `VWAP ±1σ/2σ`、基于真实逐笔的 70% 价值区 `VPOC/VAH/VAL`、带确认时刻与回补状态的 FVG/Sweep 与威科夫异动量柱），并在分钟级 `[`/`]` 推演时严格隐藏未来结构不泄密。
13. 作为手工实盘账本用户，我希望在信号录单、账本表单与 CSV 导入中均支持填写可选的成交时刻 `executed_at`（`HH:MM:SS`），系统自动拒收当日大于当前交易时刻的未来时间但允许历史交易日补录，且未填该字段的历史事件账本哈希 100% 字节不变、零 SQLite 结构迁移。
14. 作为量化复盘者，我希望在复盘驾驶舱查看 A 股 T+1 专属日内执行 TCA，正交拆解隔夜跳空、相对开盘超额、**金额加权与等权双口径相对真实 VWAP 执行 Alpha**、买入 `T+0` 锁仓期 `5m` 最大不利/有利偏移（% 与 `1R` 倍数），并查看 5 个 A 股交易时段桶的归因统计与逐笔“成交价差 − 交易费用 = 费后超额”三段分解。
15. 作为严谨的统计复盘者，我希望日内 TCA 汇总与分时段统计强制附带样本量 `N`、非参数 Bootstrap 95% 置信区间、已含精确时刻样本占比（如 `18/25 笔含成交时刻`），并在 `N < 20` 时显式警示“样本不足，仅供个案复核”；缺失成交时刻的旧单绝不拿录入时间冒充成交时间。
16. 作为严谨的复盘者，我希望界面明确说明日内 TCA（相对当日真实 VWAP）与四腿执行 Alpha 瀑布（相对信号基准开盘价）属于两个正交观测视角、不可直接相加，防止重复归因。

### C. macOS 原生通知与邮件双轨分级告警
17. 作为常驻本机运维者，我希望当任一每日定时波次失败、发生 L1 数据拒写或严重 DQ 隔离、SQLite 热备失败或磁盘剩余空间逼近 2 GiB 熔断线时，系统立即通过 macOS 原生通知与邮件双通道告警，以便不在浏览器前也能第一时间介入止血。
18. 作为日常实盘投资者，我希望在 20:20 Wave 2 完结生成次日信号后收到一条简洁的 macOS 通知摘要（含待核对买/卖笔数与排雷数），以便准时进入晚间复核工作流。
19. 作为无法全程盯盘的交易者，我希望在 09:24 仅当今日待执行信号出现一字板、临时停牌或 `Gap_ATR > 1.5` 异常时收到 macOS 警示；在交易时段仅当实盘持仓跌破预设 `1R` 止损价或自选股突破计划入场线时每标的每日最多触发 1 次通知；在持仓未来 3 个交易日临近解禁、分红除权或业绩预告窗时收到前瞻提醒。
20. 作为个人用户，我希望在偏好设置页能够逐类开关每条通知规则、选择是否同步发邮件，并支持点击“发送测试通知”当场验证 macOS 与 SMTP 邮件通道畅通。

### D. V15 壳层视觉底座、OKLCH 双主题与前端合流落地
21. 作为长时间盯屏的桌面工作站用户，我希望全站升级为 V15 的 **`52px` 左侧五域导航栏 + `44px` 单行子标签顶栏 + `28px` 全局状态栏**，在 `1366×768` 视口下比旧双行顶栏多留出 40px 纵向空间给主图与核心表格，且主内容区只有单一滚动容器无双层滚动条。
22. 作为长时间盯屏的桌面工作站用户，我希望全站采用 V15 的**日间默认「冰川银雾 (`mist`)」与夜间「纯炭 (`carbon`)」双主题**（支持全局 `T` 键瞬切），以高对比非彩色主 CTA 区分行动重心、以钢蓝承载分析/计划/选中、以古铜黄承载注意与偏离、彻底与涨跌红绿分离，并落实 **`12px` 硬字号底线**消灭旧版 10px 过小文字。
23. 作为高频键盘操作者，我希望拥有全局 `trail` 返回栈（每次按 `Esc` 精确退回一层并恢复原页面、筛选、滚动位置与焦点行）以及无损覆盖式 `⌘K` 命令面板（取消搜索后焦点精准回到原图表或输入框，不重绘丢状态）。
24. 作为盘中看盘用户，我希望在交易时段且 `QueryClock` 处于实时模式时，今日页持仓、混合自选、三账户持仓与次日信号自动每 5 秒在活跃标签页静默刷新多标实时报价、盘中浮动盈亏与距 `1R` 止损距离（后台页签自动暂停轮询、零数字跳动动画、明确标注“盘中实时参考”），而在休市或历史时间机器模式下零发网、自动隐退实时层。
25. 作为标的看图与复盘用户，我希望 `ChartCockpit`（含全局 45% 右侧分屏与复盘回放抽屉）提供 `周 | 日 | 60m | 15m | 5m` 五档切换，并具备 V15 级别的**防碰撞右侧价签优先级排布**、**计划与现价/成交价偏移连接括号**、**实时在途空心柱**与**右侧 14% `VPOC` 分布层**，且所有图层均随导出 PNG 完整保留。
26. 作为系统运维与配置用户，我希望系统页首屏直接以业务语言回答“现在能做什么（可看盘 / 可核对信号 / 收盘数据已齐 / 日内暂停仍看日线）”并展示 `08:00–23:00` 比例化四波次时间轴、计划依据日联动及日内源延迟/缓存占用与清理按钮；偏好设置页右侧提供 V15 活体边角预览（实盘损益数字、行高密度行数预览、长 ETF 折行、近零缺口、固定量与停牌样例）。
27. 作为跨设备与深浅双主题用户，我希望在任意主题（银雾/纯炭）与市场涨跌配色（中国红涨/国际绿涨）的 4 种组合下，热力图与选行内所有文字均具备色相一致且达标的 WCAG 2.2 AA 对比度（彻底修正原型在纯炭+国际色下绿底粉字/红底绿字的错配），且浏览器放大至 200% 或在 1× 非视网膜屏查看时字号按 `rem` 清晰缩放、不发虚、不出现整页横向爆版。
28. 作为追求流畅终端体验的用户，我希望在慢网、切股或数据刷新时始终看到无布局抖动（零 CLS）的骨架占位或保旧值刷新提示，快速按 `J/K` 连切标的时自动取消过期在途请求绝不出现旧标的闪回覆盖新标的。

## Implementation Decisions

### 1. 日内微观数据底座与静态隔离架构（`ditto_data` · `ditto_apps` · `tach.toml`）
- **新增生产依赖与降级通道**：引入 `eltdx>=3.3.8,<4`（纯预编译跨平台 `abi3` wheel，零传递依赖，符合 `no-build = true` 与多架构要求）；腾讯 `ifzq` 应急降级复用既有异步 HTTP 客户端。
- **物理与模块双层隔离**：日内持久化缓存唯一宿主为 `RuntimePaths.cache_root / "intraday"`，严禁读写 `state_root/lake` 或主状态库。在 `tach.toml`（`exact = true`、`ignore_type_checking_imports = false`）将日内缓存、日内源适配器、日内微结构数学模块与日内应用查询声明为独立白名单模块；回测、因子、策略、数据湖与主状态库模块的白名单中严禁出现上述模块。
- **缓存存储与并发合同**：
  - `bars_5m` 按单标独立 Parquet（Zstd level 3）存储严格已收盘未复权 `5m` OHLCV（股/元口径），配套进程内按标 Singleflight 去重、按标独立文件锁与 POSIX 原子替换，不同标的 100% 并行；
  - `ticks` 按单标单日不可变 Parquet 存储已收盘历史日逐笔（过滤 `status_5` 与 `time_label > "15:00"`）；
  - 淘汰机制取消全局热写索引文件，改为读命中节流更新 `mtime` + 非阻塞清理锁惰性扫描目录 `stat()`，超 `512 MiB` 优先淘汰最久未访的非持仓/非成交标的；
  - 纯内存瞬态层（`EphemeralLiveStore`）零落盘，按 `batch_quotes(3s)`、`full_quotes(5s)`、`auction_data(3s/09:30+冻结)`、`market_stat(10s)`、`volume_comparison(15s)`、`suspended/st(300s)` 提供 Singleflight + TTL 缓存；批量快照强制预过滤在市标的并按 ≤50 只分片。
- **L1 价格自校准与在途分离**：对逐笔与竞价数据传入主湖参考价 `ref_price`：当 `asset_class == "etf"` 且中位价与参考价比值落入 `[8.0, 12.5]` 时自动乘 `0.1` 归一并记标；校准后若比值越出 `[0.5, 2.0]` 则 fail-closed 拒收。分钟流严格按北京时间切分已收盘与在途 Bar，在途 Bar 标 `is_complete=false` 永不落盘。
- **Manual `executed_at` 零迁移扩展**：在手工事件草稿与不可变事件载体新增可选 `executed_at: str | None`（`HH:MM:SS`），严格沿用未填省略哈希规则保证存量事件哈希 100% 不变；服务层增加时间边界校验：若成交日等于当日且 `executed_at > current_cst_time` 拒收报错，若成交日为历史交易日则允许 `09:15:00–15:00:00` 补录；CSV 导入支持自动识别常见成交时间列名。

### 2. 纯零 I/O 微观结构、A 股 T+1 TCA 与 OpenAPI 契约（`ditto_analysis` · `ditto_application` · `ditto_apps`）
- **纯数学模块（仅依赖 `ditto_kernel`）**：实现非重绘时段参考线（`PDH/PDL/PDC`、`ORB-15/30`）、日内重置 `VWAP ±1σ/2σ`、真实逐笔 32 档 70% 价值区 `VPOC/VAH/VAL`、带确认时刻的 `LiquiditySweep` / `FairValueGap` / `WyckoffVolumeEvent`、竞价与 5 档流动性四档预检器，以及 A 股 T+1 TCA 引擎（正交输出隔夜跳空、相对开盘、**金额加权与等权双口径相对真实 VWAP Alpha**、`T+0` 锁仓期 `5m` MAE/MFE、5 时段桶归因、逐笔三段成本拆解、Bootstrap 95% CI 与 `N<20` 警示）。
- **增量非 PIT OpenAPI 契约（全部显式声明 `freshness_semantics`，严禁冒充 `pit_asof`）**：
  - `POST /api/v1/market/live/quotes`（上限 120 标轻量批量实时快照，休市/历史态短路）
  - `POST /api/v1/market/intraday/bars`（`5m/15m/60m/30m/120m` + `none/qfq` + 历史态 `15:00+08:00` 硬截断 + 故障降级标记）
  - `POST /api/v1/market/intraday/volume-profile`（按需单日逐笔 32 档 VPOC 与精确 VWAP）
  - `POST /api/v1/market/live/microstructure`（≤30 标 5 档盘口、点差、`OBI_5`、实时量比与竞价摘要）
  - `GET /api/v1/portfolio/review/intraday-tca`（周期双口径 TCA 汇总、5 时段归因、逐笔成本与缺时刻统计）
  - `POST /api/v1/portfolio/signals/pre-open-check`（≤50 标竞价 + 5 档深度 + 1R 冲击四档红绿灯预检）
  - `GET /api/v1/today/live-pulse`（交易时段全市场实时脉冲，非交易/历史态零发网短路）
  - `POST /api/v1/system/intraday-cache/prune` + 扩展 `GET /api/v1/system/data-health` 暴露日内主/备源延迟、熔断状态与缓存配额。

### 3. macOS 原生通知与邮件双轨告警模块（`ditto_platform` · `ditto_application` · `ditto_apps`）
- **通道抽象**：在通知服务平面新增 `MacOSNotificationSender`（在 macOS 运行时调用原生通知发送，标题/副标题/正文无 shell 注入风险；在 Linux/Docker/测试环境下按策略安全降级或注入测试桩），与既有 `EmailSender` 统一接入通知调度器。
- **规则与防风暴持久化**：在 `ditto.sqlite` 通过 `PRAGMA user_version` 迁移新增 `alert_preferences`（用户逐类开关与通道偏好）与 `alert_dispatch_log`（按 `(rule_key, subject_key, trade_date)` 唯一去重与冷却时间窗口），确保盘中 `1R` 止损/自选越线每标每日最多触达 1 次，Wave 故障/热备失败按冷却去重不刷屏；新增 `/api/v1/system/alerts/preferences`（读写）与 `/api/v1/system/alerts/test`（测试发送）。

### 4. V15 像素级还原、W3C DTCG 三层 OKLCH 令牌体系与现代前端工程规范（`apps/web`）
- **W3C DTCG 三层 OKLCH Design Token 体系（单一 CSS 事实源 → 自动导出与四门审计）**：
  - **Tier 1 原始原语层**（严禁业务组件直接消费）：全量 OKLCH 感知均匀色板（银雾冷灰、零蓝雾纯炭、钢蓝、朱红、翠绿、古铜琥珀、灰紫）、`4/8/12/16/22/28px` 空间节奏、`2/3/4px` 圆角、标准化 Z-Index 阶梯、以及基于 `16px` 根字号的整数对齐 `rem` 瑞士字阶（`0.75rem / 0.8125rem / 0.875rem / 0.9375rem / 1.125rem / 1.25rem / 2.125rem`，即 `12/13/14/15/18/20/34px`，彻底修正原型 `14.5px`/`13.5px`/`12.5px` 半像素抖动并原生支持 200% 字体缩放）；字体栈锚定仓内托管 Webfont（`Geist` / `Inter` / `Geist Mono` / `JetBrains Mono`）+ 规范 CJK 回退（修正原型 macOS 独占 `SF Pro` 漂移）。
  - **Tier 2 语义角色层**：严格拆分为表面（`chrome/canvas/panel/well/hover/selected`）、墨色（含 `ink-muted-on-selected` 选行保对比令牌）、边框与 2px 实线高对比焦点环、非彩色主 CTA、状态（`warn` 古铜黄 / `danger` 硬阻断 / `ok`）、以及 **4 套物理隔离金融色阶**（市场方向与 7 阶热力色在 CN/Intl 切换时**前景与背景成对同步翻转，根治 V15 原型 `carbon+intl` 绿底粉字/红底绿字缺陷**；9 阶统计发散色不随区域翻色；三账户身份色 `Model`/`Paper`/`Manual` 保留独立语义别名不与警示色强耦合；8 色研究运行序列）。
  - **Tier 3 组件与密度契约层**：壳层精确度量（`rail-w: 52px`、`topbar-h: 44px`、`statusbar-h: 28px`）、密度预设（`compact 35px` / `standard 42px` / `relaxed 50px`）、棘轮缓动（`90/150/190ms` + `cubic-bezier(0.22, 1, 0.36, 1)` + `prefers-reduced-motion`）、无缝 `1px` 发丝带样式、以及图表画布专用令牌。
  - **零样式债铁律**：彻底清零原型残留的裸色值与 `!important` 补丁、清零 891 处 `10px` 文本、清零 4 个死布局与遗留 `--agent-*` 令牌、消除双层滚动条；坚持 `build:tokens:check`（DTCG JSON 同步）、`audit:tokens:contrast`（覆盖 Mist/Carbon × CN/Intl 全 4 组合 + `--*-soft`/`--bg-selected` 混合底色实算）、`audit:tokens:dead`（零死令牌）与 `features/` 零 `style={{` 门禁。
- **V15 像素级壳层还原与现代前端状态/组件工程标准**：
  - **像素级几何还原**：精准还原 `52px` 左侧五域栏 + `44px` 单行子栏 + `28px` 状态栏、无缝发丝带（取代嵌套卡片框）、币符/小数位微降权排印、低噪徽标纪律与各视图实证分栏比例；废除原型根级硬 `min-width: 1200px` 爆版限制，在 `1200–1920px` 与 `200%` 缩放下提供安全的表格局部滚动。
  - **四层状态归属与现代工作流**：服务端数据 100% 归 TanStack Query v5（统一 `queryOptions` 工厂 + 生成 OpenAPI 强类型客户端 + `J/K` 快切透传 `AbortSignal` 取消在途旧请求 + 5s 实时轮询强制 `refetchIntervalInBackground: false` + 零 CLS 骨架与 stale-while-revalidate）；可分享路由状态归 TanStack Router `validateSearch`；壳层时钟/`trail`/偏好/草稿归 Zustand；全部浮层/弹窗/菜单/标签页基于 `radix-ui` 无头原语确保真实焦点环与碰撞翻转；严格遵守 `dependency-cruiser` 零兄弟 feature 横向导入边界。
  - **V15 壳层与交互连续性契约（源自 V15 原型状态契约）**：
    ```ts
    // 源自 V15 原型导航与退回栈状态模型（决策摘要）
    type ThemeId = "mist" | "carbon"; // 默认 mist，全局 T 键瞬切
    type TrailFrame = {
      route: string;
      label: string;
      scrollTopByPane: Record<string, number>;
      selectionKey?: string;
      focusSelector?: string;
    };
    // Esc 严格单层退出顺序：
    // 1) 命令面板(无损恢复原焦点) -> 2) 顶栏浮层 -> 3) 局部抽屉/分屏 -> 4) trail.pop() 还原上层视图与行位
    ```
  - **开发态活体规范检视**：保持当前 16 条权威生产路由不变（`/markets/calendar` 留待 `local-195` 新增），将 V15 的 `tokens` 设计规范与去色/边角对照工作台作为开发态（或设置页折叠）活体检视入口，辅助像素级走查。
- **`ChartCockpit`（Lightweight Charts 5.x）升级**：不替换图表引擎，通过 4 个 LWC `ISeriesPrimitive` 实现 `ReferenceLinesOverlay`、`VolumeProfileOverlay`（右侧 14% 宽度，含 PNG 导出）、**防碰撞右侧标签优先级引擎**（`stop > plan/cost > drift > prevClose > note`，自动折线避让）与**偏移连接括号 + 在途空心柱**；分钟态 Data Window 按 `Asia/Shanghai` 输出 `MM-DD HH:mm`；分钟级 `[`/`]` 推演严格截断未来结构。
- **4 个纯 SVG/CSS Grid 语义原语与包体守卫**：沉淀 `OrderBookDepthLadder`、`AuctionPrecheckBadge`、`IntradayTcaCard`、`LiveMarketPulseBar` 至共享组件层；对 `portfolio` 重型面板与抽屉实施路由内 `React.lazy` 懒分包，确保初始 JS 包体维持 `≤ 300 KiB` gzip 且单 chunk `≤ 500 KiB`。

## Testing Decisions

### 测试哲学
严格验证外部可观测契约、PIT/存储隔离不变量、并发写安全、上游陷阱自愈、去重告警行为与生产模式双主题浏览器端到端路径，绝不耦合底层缓存实现或内部组件私有状态。

### 2 条已确认高层测试接缝与代码库先例
1. **接缝 A · 隔离单进程 FastAPI ASGI + 真实 SQLite / 缓存目录 / `tach` 静态门接缝**
   - **覆盖模块**：`ditto_data`（日内源与缓存）、`ditto_analysis`（微结构与 TCA）、`ditto_portfolio`（`executed_at` 账本哈希）、`ditto_platform`（通知与去重）、`ditto_application`（日内查询与告警编排）、`ditto_apps`（7+3 增量端点）、`tach.toml`。
   - **代码库先例**：复用后端集成与单进程运行时接缝、`@pytest.mark.pit` 套件、`ditto_portfolio` Hypothesis 账本属性测试、及 `tooling/quality` 架构边界测试先例；所有外部 `eltdx` / 腾讯 / SMTP / macOS 通知边缘使用确定性录制桩，另保留手工实网烟测脚本不入 CI。
   - **必验外部断言**：
     - 连续读写日内缓存与实时快照后，断言 `data/lake/` 全部文件 SHA-256 与 `lake_generation_id` 零变化；未收盘 Bar 绝不落盘；历史态 `QueryClock` 传入含未来时间戳分钟流被硬截断至 `as_of_date 15:00+08:00`；
     - 合成 `tach` 违规探针单测断言 `backtest`/`features`/`strategy`/`lake`/`state`/`factor_engine`/`dual_speed_backtest` 导入日内模块（含 `if TYPE_CHECKING:`）100% 被 `task arch-check` 拦截；
     - 上游陷阱回归覆盖：`5m→15m/60m` 聚合 0 误差、ETF 10× 载荷与 1× 修复载荷双模自校准、极端错价 fail-closed、`status_5` 剔除、多标的并发写入原子无损、超 `512 MiB` LRU 自动驱逐、断路器切腾讯及全断优雅降级日线；
     - Manual `executed_at` 为 `None` 时既有事件哈希 100% 字节恒定（Hypothesis），同日未来时刻被拒收、历史日补录通过；
     - 双口径 TCA 与 70% VPOC 数学精度单测；P0/P1 告警分级路由与每日单标去重冷却单测。
2. **接缝 B · 生产构建 Web + 隔离真实后端 Playwright E2E + 双主题 WCAG / 包体门接缝**
   - **覆盖模块**：`apps/web` 全站 16 路由 V15 壳层、图表与微结构组件、通知设置及 `tests/system/`。
   - **代码库先例**：复用既有 11 条系统 E2E 旅程与 `axe-helper`、`audit:tokens:contrast`、`check-build-budget`、`design-system-compliance`。
   - **必验外部断言**：
     - 全站 16 路由在 `1366×768` 与 `1536×920` 下，银雾/纯炭 × CN/Intl 全 4 组合通过 DTCG 导出、WCAG 2.2 AA 对比度审计与 `@axe-core/playwright` 0 serious/critical 违规（重点回归验证 `carbon+intl` 热力图前景色相正确、选行文字达标）；全站零 `10px` 文本、零裸色值、零 `!important` 样式债、`features/` 零 `style={{`、初始 JS 包体 `≤ 300 KiB` gzip；
     - 像素与几何回归断言：验证 `52px` 左栏 / `44px` 顶栏 / `28px` 状态栏精确像素尺寸、单层滚动无空白溢尾、关键图元无文本遮挡、`J/K` 连切 `AbortSignal` 取消无旧数据闪回、200% 缩放无整页爆版与主行动可触达；
     - 旅程 1：`/instruments/$id` 与 45% 右侧分屏 `日线 → 60m → 15m → 5m` 无缝切换、叠加 `VPOC/VWAP/ORB`、防碰撞标签无遮挡、分钟 `[`/`]` 推演不泄密、源故障优雅降级日线并可一键重试；
     - 旅程 2：`/portfolio/signals` 盘前竞价与 5 档深度预检联动 1R 冲击警示 + 带 `executed_at` 录单 → `/portfolio/review` 分钟下钻精确锚定成交柱与双口径 TCA 展示；
     - 旅程 3：交易时段 Today/Watchlist/Accounts 5s 实时报价刷新与脉冲条显示，切换至历史 `QueryClock` 后全部实时层自动隐退且零发网；
     - 旅程 4：全局 `T` 键切主题、`⌘K` 打开/取消焦点无损恢复、`Esc` 沿 `trail` 逐层退回、`/system` 四波次时钟与缓存清理、`/system/settings` 活体预览与测试通知；
     - 完成 `impeccable audit/polish` 终审（退出码 0，彻底清零原型遗留 2 类扫描告警）。

## Out of Scope
- 本票**不**实现一计划多笔分批成交状态机、批量固定/余量试算、同标的今日计划/明日候选无位移切换、因子 3/3 vs 2/3 验证范围切换、独立盲测与 `/markets/calendar`（均归入 `local-195`）；
- 本票**不**将自选池/观察/研究草稿从浏览器迁移至 SQLite（归入 `local-195`）；
- 本票**不**构建全市场 5,000 股分钟历史库或真实券商下单接入。

## Further Notes

### 推荐分批 PR 拓扑（4 批零断裂交付，完整承载并关闭 `local-178`）
| 批次 | 推荐分支 | 核心交付范围 | 需单写租约？ | 合并顺序 |
|---|---|---|---|---|
| **Batch N2A** (`4A`) | `codex/local-194-n2a-eltdx-intraday-cache-and-alerts` | `eltdx` 依赖与守卫、Tier-2.5 `intraday_cache`、Tier-3 内存瞬态层、`tach.toml` 白名单锁死、Manual `executed_at` + 未来时刻校验、macOS/邮件告警引擎与 SQLite 迁移 | **是**（`pyproject.toml` + `uv.lock` + `tach.toml` + SQLite 迁移） | `local-193` 合入后首开 |
| **Batch N2B** (`4B`) | `codex/local-194-n2b-microstructure-tca-and-openapi` | `ditto_analysis` 微观结构与双口径 TCA 数学引擎、7+3 增量 OpenAPI 端点、全栈生成物与契约测试 | **是**（`contracts/openapi/v1.json` + Web 生成物） | N2A 合入后 |
| **Batch N2C** (`V15 Shell + 4C`) | `codex/local-194-n2c-v15-shell-tokens-and-intraday-ui` | V15 银雾/纯炭 OKLCH 令牌、`52px` 左栏 + `44px` 顶栏 + `12px` 底线、全局 `trail`/`⌘K`/`T`、`ChartCockpit` 分钟与 4 个 LWC Primitive、4 个微观原语、6 路由实时/TCA/竞价 UI、系统时钟与设置活体预览 | 否（无锁文件/契约变更） | N2B 合入后（壳层与令牌重构可在分支早期同步推进） |
| **Batch N2D** (`4D`) | `codex/local-194-n2d-pit-adversarial-e2e-and-closure` | PIT 隔离与 `tach` 探针全量对抗测试、双主题全栈 Playwright E2E + Axe + Impeccable 终审、更新 `PRODUCT.md`/`DESIGN.md`/`capability-maturity.md` 并关闭 `local-178` | 否 | N2C 合入后收官 |

合入后正式关闭 [local-178](local-178.md) 与本票，并解锁 [local-195](local-195.md)。

## 2026-12-17 验收与关票记录

- **交付 PR 与合入提交**：[PR #64](https://github.com/Chevy7/ditto/pull/64)（分支 `codex/v15-sota-next-phase-roadmap`，终版 `ef86c2445`，2026-12-17T00:56:07Z squash 合入 `main` 为 `75bdaeec8`）。
- **核心落地核验（N2A–N2D，完整合流 `local-178`）**：
  - 后端落地 `eltdx>=3.3.8,<4` + 腾讯 `ifzq` 应急降级、Tier-2.5 `cache_root/intraday`（`5m` 原子层/逐笔/512 MiB LRU/并发单飞锁）、Tier-3 纯内存实时快照、`tach.toml` 白名单隔离、Manual `executed_at` 零迁移扩展与未来时刻拒收、纯零 I/O 微结构与双口径 A 股 T+1 TCA 及 7+3 增量 OpenAPI 端点；
  - 落地 macOS 原生通知 + SMTP 邮件分级告警引擎、`ditto.sqlite` `alert_preferences` / `alert_dispatch_log` 持久化迁移与每日单标去重冷却、设置页开关与测试发送接口；
  - 前端一次性完成 V15 银雾 (`mist`) / 纯炭 (`carbon`) OKLCH 三层 W3C DTCG 令牌（493 tokens）、`52px` 左栏 + `44px` 顶栏 + `28px` 状态栏、`12px` 字号硬底线、全局 `trail` / `Esc` / `T` / `⌘K`、`ChartCockpit` 5 档阶梯与 4 个 LWC Primitive、4 个微观结构原语、6 路由实时刷新与 TCA/竞价 UI、用途优先系统页与偏好活体预览；同步更新 `PRODUCT.md` / `DESIGN.md` / 架构文档。
- **三轴审查与远端门禁**：三轴独立审查（[审查汇总评论](https://github.com/Chevy7/ditto/pull/64#issuecomment-7790158075)）发现项全部闭环；远端 CI（`49944851514`）与 Deep CI（`49944851531`）**29/29 全绿**——含 1,020 组 Mist/Carbon × CN/Intl 4-way WCAG 对比度 0 失败、749 文件 Biome 0 告警、1,612 Vitest 通过、初始 JS 包体 `172.34 / 300 KiB` gzip、47/47 Playwright（含双主题全路由 Axe 0 违规）及 `tach` 架构与 PIT 隔离全过。本票与 [local-178](local-178.md) 同步关闭。
