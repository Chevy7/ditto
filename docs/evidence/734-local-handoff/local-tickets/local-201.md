# local-201 · Stage S1：实盘信任 P0 封洞、PIT/数学一致性与旧库 9.7 GiB 瘦身止血

- 本地 ID：`local-201`
- 状态：`ready-for-agent`
- 标签：`ready-for-agent`
- 负责人：未认领
- 父票：无（全量清零总纲 Stage S1，见 [总纲蓝图](../../../plans/2026-12-17-ditto-v15-craft-and-sota-final-closure-roadmap.md)）
- 关联：[local-197](local-197.md) · [local-202](local-202.md) · [local-204](local-204.md) · [ADR 0020](../../../adr/0020-point-in-time-by-business-time-only.md) · [ADR 0021](../../../adr/0021-lean-two-tier-data-lake-and-quant-platform-simplification.md)
- Blocked by：无（**当前 Frontier**）
- 创建：2026-12-17 · 更新：2026-12-17
- GitHub 同步：无

## Problem Statement

在 `main@c2f957582` 上完成全栈实测与本机运行态取证后，发现一批直接破坏实盘交易安全、PIT 正确性、磁盘稳定性与前端基本可信度的 P0/P1 缺陷：

1. **Wave 2 模拟跟跑涨跌停拦截静默失效（P0）**：晚间 Wave 2 Paper 自动跟跑在加载日线撮合柱时读取了旧列名（`limit_up`/`limit_down`），与 Data Lake v2 Parquet 实际列名（`up_limit`/`down_limit`，ETF 为 `pre_close` + `limit_pct`）不匹配，导致所有标的涨跌停价为 `None`，一字涨跌停拦截被完全绕过。
2. **历史分红冷启动只拉单日（P0）**：全量历史冷启动在拉取分红送转表（`ref_dividend`）时只传入了结束日期单天，导致冷启动后全历史分红几乎为空，既让 Track 2 回测漏掉真实分红送转，也让复权因子 DQ 门禁在除权日大面积误隔离。
3. **旧工作站 `metadata.sqlite` 滞留 9.7 GiB 废表拖垮每日热备（本机实测 P0 运维隐患）**：升级自 ADR 0021 前的工作站中，`metadata.sqlite` 仍保留 91 张旧版行情/估值/两融/质押表（仅 `valuation_metrics` 与 `margin_trading` 即逾 3,300 万行、总计 9.7 GiB）。三库默认核心热备（`trading` + `ditto` + `metadata`）每晚尝试备份该 9.7 GiB 文件，立即触发磁盘 `< 2 GiB` 熔断导致热备持续失败；同时系统运维页顶栏仅将 `ditto.sqlite` 的 `0.8 MiB` 标为 `SQLite 0.8 MiB / 50.0 MiB`，与下方 `metadata.sqlite 9891.5 MiB` 自相矛盾。
4. **PIT 与定量计算残余失真（P1）**：因子实验室在 `next_open` 模式下仍按 `t+1` 收盘涨停剔除样本（收盘前视），且持有期 `1d` 产出了 `open[t+1]→close[t+1]` 非法 A 股 T+0 收益；QDII 因果滞后折溢价与净申赎被过度纳入净值可见性遮罩导致当日恒为空；Wave 2 多策略组合配权代理收益使用未复权收盘价导致除权日出现假暴跌；腾讯日内兜底仅接入了单一实时报价端点，未覆盖盘前预检、盘中脉冲、微结构降级与盘中止损/突破告警；`@traced` 因默认开启追踪而未触发零开销路径。
5. **前端运行态实时信任故障与基础可访问性破损（P0/P1）**：顶栏最醒目的 `全部 | 模型 | Paper | 手工` 全局账户切换器全仓零页面消费，却给用户“已切换账户作用域”的假反馈；事件日历在实时模式漏传 `as_of_date`，导致后端以月初作为锚点，把 8 天前的历史事件标成未来 `T-8 天` 并泄漏 `cpi_ppi`/`fomc` 裸枚举；首页点击持仓跳转至缺失主表元数据的标的时连续报 6 个 404 且堆叠两块红色报错区；深度复盘页开屏即触发失效默认策略 404；访问 `/settings` 裸显 `"Not Found"`；全站多页泄漏 `#1000588 #1000588` 重复裸 ID、可见只读 UUID 输入框、英文路由标题与开发黑话（`Scale 2 OKLCH`、`no_pit_visible_index_weights`）；10 页存在双 `<h1>`（账户页三 `<h1>` 且 `h2 > h1`，自选页 `h1→h4` 跳级）；6 个路由输入框占位符对比度跌至 `3.3:1` 低于 WCAG AA；市场页第四象限右侧曲线标签直接叠字；DSL 编辑器语法高亮漏掉 `ext.`。

## Solution

以 3 个原子批次（`S1A → S1B → S1C`）先行彻底清零全部 P0 信任雷、核心 PIT/数学失真、9.7 GiB 旧库热备阻塞与前端运行态破损，为 Stage S2–S3 的 V15 空间大重构与 Stage S4 的多资产闭环打下 100% 诚实可信的底座：

1. **后端与存储 P0 止血（`S1A`）**：修复 Wave 2 撮合柱涨跌停列名与 ETF 涨跌停推导；修复 `ref_dividend` 区间批量冷启动与日常波次跨周末公告补拉；新增可逆安全 CLI 命令用于归档并剥离 ADR 0021 前旧版行情表、压缩 `metadata.sqlite` 体积；统一 `/system` 三库存储体积与配额遥测口径；为未映射至 Lake v2 主表的历史持仓提供可读元数据回退或清晰初始化引导；修复 `@traced` 默认零开销与上海时区统一。
2. **PIT / 因子 / 组合数学与盘中降级闭环（`S1B`）**：将因果研究标签模块正式接入因子实验室消除 `next_open` 收盘涨停前视与 `1d` 非法 T+0；修正 QDII 因果折溢价与净申赎可见性；将 Wave 2 组合配权代理收益切换为复权收盘价；将腾讯实时兜底扩展覆盖至盘前预检、实时脉冲、微结构摘要降级与盘中告警评估器。
3. **前端实时故障、语言卫生与基础可访问性清零（`S1C`）**：移除顶栏零消费死控件与冗余按钮回归 V15 干净顶栏；修复日历实时 `as_of_date` 与中文事件分类；收口标的 404 双红错、复盘页开屏 404 与 `/settings` 重定向；全站清除裸 ID 重复、UUID 输入框、开发黑话与英文路由标题；统一每页唯一可见 `<h1>` 与正确层级；修复 6 路由占位符对比度至 WCAG AA（≥ 4.5:1）；为宏观迷你图右侧标签增加垂直防碰撞求解器并完成中文化；补全 DSL 编辑器 `ext.` 语法高亮。

## User Stories

### A. 后端实盘交易安全与冷启动正确性（`S1A`）
1. 作为个人量化交易者，我希望 Wave 2 晚间 Paper 自动跟跑从数据湖真实读取股票的 `up_limit`/`down_limit` 以及由 ETF `pre_close` 与 `limit_pct` 推导的涨跌停价，以便一字涨停买单与一字跌停卖单被真实拦截，而不再被静默放行成交。
2. 作为个人量化研究员，我希望执行历史冷启动时 `ref_dividend` 覆盖整个起止区间（而非仅结束日单天），并在日常波次自动覆盖周末及节假日发布的分红公告，以便 Track 2 历史回测拥有完整分红送转事件且复权因子 DQ 门禁不再在除权日误报异常。
3. 作为本地工作站运维者，我希望通过一条可逆的运维 CLI 命令先将旧版 `metadata.sqlite` 中的历史 v1 行情/估值/两融/质押等已退役表安全归档并校验哈希，再按严格白名单剥离退役表并执行 `VACUUM` 压缩体积，以便把膨胀至近 10 GiB 的旧库恢复到几十 MiB 量级、让每晚 3 库热备重新稳定通过。
4. 作为本地工作站运维者，我希望 `/system` 页面顶栏与存储探针清晰区分 `ditto.sqlite` 控制库配额（50 MiB）与 `trading.sqlite` / `metadata.sqlite` 三库各自真实体积及总热备预估体积，以便不再看到 `0.8 MiB` 与 `9891.5 MiB` 自相矛盾的遥测数字。
5. 作为本地工作站运维者，我希望当 `tracing_exporter` 为 `none` 时系统默认关闭追踪器初始化并走零开销 `@traced` 快路径，且所有运行时日期默认值统一使用 `Asia/Shanghai` 时区，以便消除无意义热路径开销和跨时区日期偏移。

### B. PIT 严谨性、定量算术与盘中容灾（`S1B`）
6. 作为量化研究员，我希望因子实验室在 `next_open` 入场模式下仅根据次日开盘价是否一字涨停判定可买性（而非使用次日 15:00 收盘涨停标志），且持有期 `1d` 的出场日严格遵循 A 股 T+1 制度（不得产出同日开盘买、同日收盘卖的非法 T+0 收益），以便因子诊断与实盘可执行性严格对齐。
7. 作为 ETF 策略研究员，我希望在交易日 `D` 查询 QDII ETF 时，基于已知历史净值计算好的因果滞后折溢价（`lagged_premium_rate`）与已滞后估算净申赎（`est_net_flow_cny`）正常可读，不再因被误归入当日未知净值列集合而被整体清空。
8. 作为多策略组合管理者，我希望 Wave 2 晚间计算 `inverse_vol` 与 `risk_parity` 成员权重时使用复权收盘价计算日收益率，以便高送转或大额除权日不再被误算成 −30%~−50% 暴跌而扭曲策略权重。
9. 作为盘中交易者，我希望当 `eltdx` 主行情源发生熔断或断流时，不仅实时行情列表能无缝降级到腾讯行情源，盘前竞价预检、盘中脉冲、微结构摘要与盘中 `1R` 止损/自选突破告警也能按明确降级标识保持可用，以便主源波动时关键盘中风控不失明。

### C. 前端运行态信任修复、中文语言卫生与可访问性（`S1C`）
10. 作为日常工作台使用者，我希望顶栏彻底移除无任何业务消费的全局账户切换器与重复的偏好按钮，恢复 V15 简洁的 44px 顶栏（搜索 `⌘K` · 警示数入口 · 市场时钟 · 银雾/纯炭切换），以便顶栏每一个可见控件都是真实生效且不误导的。
11. 作为事件驱动交易者，我希望事件日历在实时模式下自动以当前上海交易日为基准计算倒计时与过往标识，将所有宏观与公司事件分类完整翻译为清晰中文（如 `通胀 CPI/PPI`、`美联储议息`、`LPR 报价`、`PMI`、`限售解禁`），并在月历格上清晰标注“今天”，以便绝不再把已过去的日期误标成未来 `T-8 天`。
12. 作为日常工作台使用者，我希望点击首页持仓跳转至个股看图页时，若目标标的尚未初始化至 Lake v2 主表，系统先尝试从既有元数据回退解析名称与代码；若仍不可用，仅渲染单一清晰的中文引导与恢复入口并禁用失效控制条，绝不并发 6 次 404 并堆叠两块红色报错区。
13. 作为实盘复盘者，我希望打开深度复盘页时系统自动过滤已不存在或未绑定的历史默认策略引用，绝不再一打开页面就在控制台抛出 HTTP 404 错误。
14. 作为日常工作台使用者，我希望在浏览器地址栏或书签访问 `/settings` 时自动重定向至 `/system/settings`，而不是展示空白的 `"Not Found"` 错页。
15. 作为中文量化交易者，我希望全站界面彻底消除重复裸数字编号（如 `#1000588 #1000588`）、可见只读 UUID 输入框、英文路由标题（`System Ops`/`System Settings`）、裸后端错误码（`no_pit_visible_index_weights`）以及设计系统开发黑话（`Scale 2 OKLCH`），以便每个页面都使用面向交易者的准确中文表达。
16. 作为键盘与屏幕阅读器使用者，我希望全站全部 17 条路由均严格拥有唯一可见的 `<h1>` 且标题层级不跳级、不倒挂（不再出现 `h2 > h1` 或 `h1 → h4`），并且全站所有输入框占位符与弱提示文字均满足 WCAG 2.2 AA 4.5:1 对比度底线。
17. 作为宏观与因子研究者，我希望市场全景第四象限右侧曲线直标（如 `IC`/`IM`/`IF`/`IH`）具备垂直防碰撞避让且状态与环境标签全中文化，并希望因子实验室 DSL 编辑器正确高亮外部信号前缀 `ext.`。

## Implementation Decisions

### 1. 批次 `S1A` — 后端 P0 信任止血、旧库归档瘦身与运行时口径统一
- **Wave 2 撮合柱涨跌停契约修复**：在 Wave 2 执行柱加载服务中按 Lake v2 规范读取 `up_limit` 与 `down_limit`；对 `etf_daily` 若未直接落盘涨跌停价列，按 `pre_close * (1 ± limit_pct)` 并遵循 ETF 最小价格变动单位推导上下限，确保下游 Paper 现实撮合器收到真实涨跌停边界。
- **`ref_dividend` 区间批量摄取与公告补拉**：重构冷启动分红抓手按业务时间切片或全量区间批量拉取并覆盖 `[full_start, full_end]`，并调整冷启动执行顺序使 `ref_dividend` 先于 `equity_daily` 复权 DQ 校验落盘；日常 Wave 2 分红抓取向前覆盖自上一已成功交易日以来的自然日窗口，避免漏掉周末及节假日公告。
- **旧版 `metadata.sqlite` 安全归档瘦身工具**：在运维 CLI 域新增 `ditto ops compact-legacy-metadata` 命令，遵循严格“两阶段可逆安全模型”：
  - 先通过只读盘点识别 ADR 0021 已迁至 Parquet 黄金湖的退役 v1 行情/财务/两融/质押表白名单（绝不触碰仍在用的策略、回测运行、风险快照等有效表），支持 `--dry-run` 预估可释放空间；
  - 执行前强制先导出完整归档包并校验 SHA-256，确认无活跃锁后才在事务中删除白名单退役表并执行 `VACUUM` 与 `PRAGMA integrity_check`；
  - **授权约束**：实现阶段仅在临时测试夹具中验证，对用户真实本地工作站数据执行前必须单独确认。
- **三库体积遥测与未映射持仓降级**：扩展系统状态查询契约，明确返回控制库 `ditto.sqlite` 的大小/配额、三库各自真实体积、以及预计 `core` 热备压缩前总大小与磁盘可用空间对比；在持仓/标的元数据查询层为历史兼容账户提供只读遗留主表名称回退，减少无谓 404，并在确实无元数据时返回结构化缺失原因供前端渲染单一恢复卡片。
- **零开销追踪与统一时区**：将平台配置默认值调整为当 `tracing_exporter == "none"` 时自动禁用 `TracerProvider` 挂载，确保 `@traced` 默认命中零分配快路径；统一数据湖运行时与安装向导中的本地日期获取为 `Asia/Shanghai` 时钟。

### 2. 批次 `S1B` — PIT 封洞、定量校正与盘中降级全覆盖
- **Factor Lab 接入因果研究标签**：将已验证的因果前瞻标签生成器正式接入因子实用诊断模块，确保 `next_open` 模式以 `t+1` 开盘是否一字涨停（而非 `t+1` 收盘涨停）判定可买，且 `h=1` 在 `next_open` 下出场锚定 `t+2`（严格符合 A 股 T+1），彻底消除收盘前视与非法 T+0 收益。
- **QDII 因果可见性修正**：将基于已知历史净值预先滞后计算的 `lagged_premium_rate` 与 `est_net_flow_cny` 从“按当日净值公布日遮罩”的列集合中剥离，仅按其真实的因果滞后可见日门控，使交易日 `D` 可以正常读取滞后折溢价与净申赎估算。
- **Wave 2 策略组合复权代理收益**：修改 Wave 2 代理日收益矩阵加载逻辑，对股票乘以 `adj_factor`、对 ETF 乘以 `fund_adj`（缺失或非正值 fail-closed），对齐 Track 1 与复盘的复权口径。
- **腾讯实时源降级全链路补齐**：将腾讯实时报价备源通过统一日内实时查询适配层注入盘前竞价预检、盘中脉冲、微结构摘要降级与调度器盘中告警评估器；当 `eltdx` 熔断降级至腾讯源时，响应统一携带 `degraded_source` 与降级原因，并明确标记无五档深度时的降级行为（不伪造盘口）。

### 3. 批次 `S1C` — 前端实时故障、语言卫生、WCAG 对比度与图表避让
- **44px 顶栏瘦身与真相源收敛**：移除全局顶栏中零消费的 4 态账户切换器与与主题开关重叠的偏好按钮，恢复 V15 顶栏结构（搜索触发 `⌘K` · 实时未读/异常警示胶囊点击直达对应处理页 · 市场时钟 · 银雾/纯炭切换）。
- **日历锚点与中文化**：日历查询 hook 在实时模式下始终显式传递当前锚定交易日（或上海今日）作为 `as_of_date`，同时后端日历服务将缺省 `as_of_date` 修正为当前上海日期而非请求区间的 `start_date`；补全全部宏观与公司事件分类的中文映射字典。
- **消除开屏 404 与双红错**：标的页在元数据查询 404 时短路依赖该元数据的并发次级图表/风险请求，将页面收口为单一可恢复空态（附 `Esc` 返回与前往 `/system` 引导）；复盘页初始化时校验持久化默认策略是否存在于当前策略目录，失效时自动清空引用并提示显式绑定；路由表新增 `/settings` 到 `/system/settings` 的重定向。
- **去开发黑话、规范 `<h1>` 与提升对比度**：
  - 删除开户表单中的只读系统 UUID 输入框（UUID 改为内部生成状态）；持仓与归因表绝不把同一 fallback 编号重复渲染为名称和代码两列；将内部降级码（如 `no_pit_visible_index_weights`）映射为清晰中文说明；去除用户文案中的 `Scale 2 OKLCH`、`Blocked`、`REGIME` 等非交易术语；将全部路由标题中文化。
  - 移除壳层顶栏中隐形 `sr-only <h1>` 造成的双 `<h1>` 冲突，建立全站统一规则：**每个路由有且仅有一个可见 `<h1>`，子级标题严格按 `h2 → h3` 递进**。
  - 将弱提示与占位符语义令牌 `--color-foreground-muted` 从四级灰上调至三级灰（保证 Mist/Carbon 下均 ≥ 4.5:1 WCAG 2.2 AA）。
- **宏观迷你图标签避让与 DSL `ext.` 高亮**：为宏观迷你图右侧端点标签实现最小垂直间距 `13px` 的贪心/迭代分离求解器（复用图内安全边界夹紧），解决 `IC`/`IM`/`IF` 叠字；在 CodeMirror 6 DSL 词法规则中补入 `ext.` 前缀高亮。

## Testing Decisions

- **好测试的标准**：所有新增测试仅断言外部可观测行为、PIT 因果不变量、HTTP 契约响应与浏览器可见渲染结果，不绑定内部私有 helper 名称或脆弱 DOM 结构。
- **复用高层接缝与测试覆盖范围**：
  - **接缝 1（后端进程内应用层行为测试）**：
    - Wave 2 针对真实 Lake v2 列名（`up_limit`/`down_limit` 及 ETF `limit_pct`）的一字涨跌停拦截测试；
    - `ref_dividend` 跨多年冷启动与跨周末公告波次测试；
    - `compact-legacy-metadata` 在临时模拟 91 表旧库上的 `--dry-run`、归档校验、剥离退役表、保留活跃业务表、`VACUUM` 体积缩减与恢复测试；
    - Factor Lab `next_open` 未来哨兵测试（`@pytest.mark.pit`：修改 `t+1` 收盘涨停不改变开盘入场集合、`h=1` 严格 T+1）；
    - QDII `lagged_premium_rate` 因果可见性测试与 Wave 2 复权除权日配权稳定性测试；
    - 腾讯降级在 `eltdx` 熔断时覆盖盘前预检与盘中止损告警的集成测试；
    - `@traced` 在 `tracing_exporter="none"` 默认配置下跳过追踪器分配测试。
  - **接缝 2（OpenAPI 与 HTTP 契约测试）**：验证系统存储三库口径、日历缺省 `as_of_date` 倒计时正确性、`/settings` 跳转及 `task check-contract` 零破坏性变更。
  - **接缝 3 & 4（Web 单元测试与 Playwright 监督测试）**：验证日历过去日期不标未来 `T-N`、标的 404 仅渲染单一恢复态、复盘开屏零 404、`MacroMiniChart` 密集端点标签垂直间距 `>= 13px`、6 路由占位对比度 ≥ 4.5:1、全站每页唯一 `<h1>` 与 `ext.` 语法高亮。
- **先例参考**：沿用仓内既有的 PIT 未来哨兵套件、单进程 runtime 接缝测试（`seam2`）、`task check-contract` 及 Playwright 监督 E2E 通道。

## Out of Scope

- 不在本阶段做全站页面从“卡片瀑布”到“V15 100vh 极细线双栏分屏”的布局大重构（归属 [local-202](local-202.md) 与 [local-203](local-203.md)）。
- 不在本阶段构建共享 `StrategyDecisionCore`、重构联合资金池回测或扩展 28 表数据湖（归属 [local-204](local-204.md)）。
- 不在本票实施过程中未经二次确认直接修改本机真实 `data/metadata/metadata.sqlite`。

## Further Notes

### 逐批次原子执行清单与量化退场门

| 批次 | 核心执行步骤 | 量化退场门（Exit Criteria） |
|---|---|---|
| **`S1A`** | 1. 修正 Wave 2 撮合柱涨跌停列名读取与 ETF `pre_close*(1±limit_pct)` 推导<br>2. 改造 `ref_dividend` 历史全区间批量冷启动（前置排在复权 DQ 前）+ 日常 Wave 2 跨周末自然日窗口补拉<br>3. 实现 `ditto ops compact-legacy-metadata`（`--dry-run` 盘点 + 严格退役表白名单 + 先归档校验 SHA-256 + 事务删表 + `VACUUM` + `integrity_check`）<br>4. 扩展系统状态 DTO 区分控制库配额、三库各自真实体积与预估热备体积；历史未映射持仓只读回退解析名称/代码<br>5. `tracing_exporter=="none"` 默认关闭追踪器；统一上海时区 | - Wave 2 真实 Lake v2 Parquet 列名下一字涨跌停 100% 拦截<br>- 多年冷启动 `ref_dividend` 覆盖全区间且除权日 0 误隔离<br>- 91 表模拟旧库执行瘦身后体积压降 ≥ 90%、活跃业务表 0 丢失、热备恢复通过<br>- `@traced` 默认路径零 `TracerProvider` 分配<br>- `task check-contract` 全绿 |
| **`S1B`** | 1. Factor Lab 实用诊断接入因果研究标签：按 `open[t+1] < up_limit[t+1]` 判一字涨停、`h=1` 强制 `T+1` 出场<br>2. 从 ETF 净值可见性遮罩集合中分离 `lagged_premium_rate` 与 `est_net_flow_cny`，按因果滞后日放行<br>3. Wave 2 策略组合代理收益切换为复权收盘价（缺失/非正 fail-closed）<br>4. 腾讯实时源降级接入盘前预检、盘中脉冲、微结构摘要降级（缺五档显式标注不造假）与盘中告警评估器 | - `@pytest.mark.pit` 未来哨兵：改 `t+1` 收盘涨停不影响 `next_open` 入场、`h=1` 无 T+0 收益<br>- 交易日 `D` QDII 可读滞后折溢价但当日未知净值仍严格为 `None`<br>- 10 送 10 除权日 Wave 2 代理收益误差 `< 1e-6`<br>- `eltdx` 熔断时盘前预检与 1R 止损告警仍正常产出降级结果 |
| **`S1C`** | 1. 删顶栏零消费全局账户切换器与冗余 `偏好` 钮，恢复 V15 四元素 44px 顶栏（含可点击实时警示胶囊）<br>2. 日历后端默认锚定上海今日 + 前端恒传 `asOfDate`，补齐中文事件分类与月格“今天”高亮<br>3. 标的元数据 404 短路并发请求收口为单块中文恢复引导；清理复盘页失效默认策略 404；加 `/settings → /system/settings` 重定向<br>4. 清零重复裸 ID、可见 UUID 输入框、英文路由标题与开发黑话；取消壳层 `sr-only <h1>` 确保 17 路由每页唯一可见 `<h1>`；`--color-foreground-muted` 提至 WCAG AA ≥ 4.5:1<br>5. 宏观迷你图右侧标签实现 `minGap=13px` 垂直防碰撞与全中文化；CodeMirror DSL 补 `ext.` 高亮 | - 17 路由实屏 **0 控制台错、0 HTTP ≥ 400**<br>- 日历过去日标 `N 天前`、当日标 `今天`、0 裸英文枚举<br>- 全站唯一 `<h1>`、0 跳级/倒挂、6 路由占位对比度 ≥ 4.5:1<br>- 市场 Q4 右侧标签间距 `>= 13px` 无叠字<br>- `task web-ci` 与全 4 项 90% 覆盖率全绿 |

- **跨栈顺序**：`S1A` 调整系统存储或日历 DTO 后，严格按 `FastAPI → OpenAPI snapshot → Web generated types → adapter → UI` 顺序更新。
- **真实数据保护**：本票不未经二次确认直接对本机真实 `data/metadata/metadata.sqlite` 运行瘦身命令。

### 2026-12-17 开工前读码核对与维护者裁决

实施前对 `main@c2f957582` 逐条读码核对，下列出入由维护者当晚逐项裁决；实施与评审以本节为准。

- **第 2 条与代码的出入（已裁决）**：复权 DQ 门（`quarantine_adj_factor_jumps` 与 `LakeDQGateService.evaluate`）的 `dividend_ex_dates` 形参全仓没有调用方传入，除权日靠 `prev_close / pre_close` 价格比识别，不读 `ref_dividend`。「分红单日冷启动」属实（冷启动对非年分区表只按 `ann_date = full_end` 查一天；Tushare `dividend` 不支持区间，全史须按 `ts_code` 取），但它不是除权日误隔离的原因。**S1A 只做分红区间冷启动与日常 Wave 2 周末公告补拉；「向 DQ 门传入分红日」不作为修复项。** 退场门「除权日 0 误隔离」相应改为「多年冷启动后 `ref_dividend` 覆盖全部开市年份」。
- **新增 P0（已裁决）**：`packages/application/src/ditto_application/queries/intraday/alert_evaluators.py` 的盘中 1R 止损与自选突破评估器在 `SourceFetchError` 时直接 `return ()`，主源熔断即静默失明且无任何标记。并入 S1B 第 4 项并排在最前：降级到腾讯报价并携带降级标记。
- **S1B 第 3 项扩大一项（已裁决）**：`wave2_signal_automation.py` 的 `_load_daily_closes_by_date`（回撤扫描）同样只取未复权 `close`，随策略组合权重矩阵一并改为复权价，实施前先读清其消费方语义。
- **未决**：`core` 热备档是否回到 ADR 0022（只备 `trading` 与 `ditto`）。现状是 local-197 把 `core` 扩成默认三库，而备份目录上限仍是 500 MiB；待瘦身工具落地后按 `metadata.sqlite` 实际体积再定，届时同步 `docs/runbooks/backup-restore.md`。
- **本机前置处置（2026-12-17，维护者授权）**：日常波次全红的根因是 `instrument_master` 为空——行情类抓手以主表为闸门，空则在发上游请求前返回空帧，而日常波次与 Web 冷启动都不播种主表。当晚删除了零生产读取的 v1 遗留目录（`data/` 下 `provider_payloads`、`source_observations`、`canonical`、`capital`、`market`、`fundamental`，约 20 GB），并对正式库执行 `ditto data bootstrap --start-year 2026 --end-year 2026` 播种主表；全史冷启动等 S1A 的分红区间修复合入后续跑。

### 2026-12-17 晚 S1A 实施记录

分支 `local-201-s1-live-trust`（基线 `c2f957582`）逐项提交：

| 项 | 内容 | 提交 |
|---|---|---|
| S1A-1 | Wave 2 撮合柱读 `up_limit`/`down_limit`，ETF 按 `pre_close × (1 ± limit_pct)` 推导 | `00e363e6c` |
| S1A-2 | `ref_dividend` 按 `ts_code` 取全史冷启动；Wave 2 向前补拉自然日窗口内的周末公告 | `4c33feb3c` |
| S1A-5 | `tracing_exporter="none"` 时不再建 TracerProvider、不装内核追踪桥；12 处宿主 `date.today()` 改上海墙钟 | `34578ed80` |
| S1A-3 | `ditto ops compact-legacy-metadata`（只读盘点 → 归档校验 SHA-256 → 独占锁内删表 → VACUUM → integrity_check） | `54cd11265` |
| S1A-4 前半 | `/system/data-health` 带热备预估体积、熔断所需空闲与磁盘可用；顶栏标明控制库 `ditto.sqlite` | `8983da114` |
| S1A-4 后半 | 未映射持仓的遗留名称回退**暂缓**，票面前提与实测不符 | 见 [local-205](local-205.md) |

实施与票面的出入：

- **瘦身白名单是 16 张，不是「91 张废表」**。按「生产源码有无 SQL 引用」逐表核对，零引用的 v1 行情/财务/参考表为 `valuation_metrics`、`margin_trading`、`pledge_ratio`、`index_weight`、`balance_sheet`、`income_statement`、`cash_flow`、`income_statement_receipts`、`corporate_actions`、`dividend`、`fund_holder`、`fund_report_evidence`、`etf_reference_observation`、`macro_indicators`、`macro_indicator_data`、`st_change_history`。`industry_basic` 因保留表 `industry_mapping` 的外键指向它而不入单。正式库实测这 16 张约 8.8 GiB（`valuation_metrics` 含索引 3.8 GiB、`etf_reference_observation` 1.8 GiB、`fund_report_evidence` 1.6 GiB、`margin_trading` 1.0 GiB），瘦身后整库约 1 GiB（压降约 90%），达不到票面期望的「几十 MiB」。
- **未入单的孤儿表**（生产源码零 SQL 引用，是否扩入白名单待裁决）：`ingestion_cursor`、`ingestion_partition_events`、`provider_snapshot_observations`、`provider_snapshot_observation_events`、`provider_snapshot_raw_observations`、`quarantine_failed_data`、`price_limit_config`、`industry_rotation_snapshot`、`research_case`、`selection_policy_snapshot`、`selection_run`、`strategy_activation_event`、`strategy_decision_event`、`strategy_version`、`instrument_etf`/`instrument_index`/`instrument_stock`/`instrument_mapping`/`instrument_name_history`；`derived_invalidation`/`derived_shadow_slot`/`derived_spec_operator` 仍由 `schema.sql` 建表。`ingestion_log`、`ingestion_partition_checkpoints`、`provider_snapshots` 仅被 `apps/backend/src/ditto_apps/scripts/data_live_gate.py` 引用。仍占体积的活跃表：`strategy_artifact`（166 MiB）、`strategy_run_checkpoint`（150 MiB）、`provider_snapshots` 族（约 200 MiB）、`ingestion_partition_*`（约 180 MiB）。
- **瘦身命令只在临时夹具上验证**，未对正式库执行。正式库执行前需单独确认：归档需要约 10.4 GB 空闲磁盘，`backup_database` 的逐行逻辑哈希会让整库归档耗时数分钟以上，服务必须已停止。
- **tracing**：`tracing_exporter` 的类型就是 `Literal["none"]`，原来其后的 OTLP 分支是不可达代码，已直接删除。
- **时区**：另修了 `fundamental.py` 的未来日期校验（与 `capital.py` 同族），共 12 处。
- **契约**：`contracts/openapi/approved-breaks.yaml` 里 16 条 #68 已消费的条目会让 `task check-contract` 失败，已清空；技能文档的 `gen:api -- --write` 在 pnpm 10 下会报 `unrecognized arguments`，改为 `gen:api --write`。
- **热备预估的口径**按夜间 Wave 3 的 `backup(profile="core")`（三库）计算；`ditto data` CLI 路径的 `run_v2_cli_core_backup` 只备 `trading`（或 `ditto`），两者不一致。
- **退场门「一字涨跌停 100% 拦截」指涨跌停已知的撮合柱**。`equity_daily` 的 `up_limit`/`down_limit` 为空时撮合柱不带涨跌停价，撮合器沿用旧行为不拦截，Wave 2 按交易日打一条 WARNING 列出这些标的；ETF 缺 `limit_pct` 时按 10% 主板默认值推导，不会落入不拦截。

留档（未在本票处理，均已在上文或 [local-205](local-205.md) 立项）：

- `ditto_kernel.clock.RealtimeClock`（Paper 运行时内核与 `PaperOrderSynchronizer`）仍用宿主本地时间的 naive `now()`/`today()`。
- `capital_market.py` 与 `industry.py` 中 `knowledge_date` 的默认值仍是宿主 `date.today()`，属 PIT 知识日语义，需单独评估。
- `docs/runbooks/backup-restore.md` 仍写「core 仅备 `trading.sqlite`」，与代码的三库口径不符，随未决的 `core` 档位裁决一并同步。
- 归档包沿用源的 WAL 日志模式，只读打开会在同目录留下空的 `-wal`/`-shm`。
- `task type` 不检查测试文件，pre-commit 的 `ty (tests, changed files)` 才检查。

未决的 `core` 档位（第 4 项）现在有了输入：瘦身后 `metadata.sqlite` 约 1 GiB，热备熔断要求空闲不低于其 2 倍。

### 2026-12-18 两轴评审修复（标准轴 + 规格轴）

- **瘦身模块分层**：平台层不再持有 v1 表名。通用机制（只读盘点、归档校验、独占锁内删表、`VACUUM`、`integrity_check`）在 `ditto_platform.foundation.storage.sqlite_table_compaction`；退役表白名单 `RETIRED_V1_TABLES` 在 `ditto_application.processes.ingestion.legacy_metadata_tables`；`compact-legacy-metadata` 只做接线。
- **瘦身工具补齐失败路径**：`VACUUM` 失败后表已删、归档保留，重跑会续做 `VACUUM` 而不是报无事可做；归档前预检「归档 + `VACUUM`」所需空闲；删表失败回滚并删除归档；工作站没有 `metadata.sqlite` 时输出 JSON 失败而不是 traceback。
- **Wave 2 涨跌停**：ETF 上下限推导规则统一到根模块 `ditto_application/etf_price_limits.py`（`processes` 不得依赖 `queries`，`PublishedPaperInputs` 与 Wave 2 都从根模块取）；一字涨停撮合柱经真实 `_execute_planned_orders` → Paper 会话 → 撮合器验证为 `deferred / limit_up_no_buy`。
- **`ref_dividend`**：日常补拉窗口不再被 31 天上限截断（自上次成功的水位起无界）；冷启动单只股票取数失败时整次失败，不再以部分覆盖落检查点。
- **`/system` 热备遥测**：路由不再直接读文件系统，所需空闲与可用空闲都由 `WorkstationBackupService.core_backup_outlook()` 给出。
