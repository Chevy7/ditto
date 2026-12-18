# local-201 · Stage S1：实盘信任 P0 封洞、PIT/数学一致性与旧库 9.7 GiB 瘦身止血

- 本地 ID：`local-201`
- 状态：`done`
- 标签：`done`
- 负责人：zcode
- 父票：无（全量清零总纲 Stage S1，见 [总纲蓝图](../../../plans/2026-12-17-ditto-v15-craft-and-sota-final-closure-roadmap.md)）
- 关联：[local-197](local-197.md) · [local-202](local-202.md) · [local-204](local-204.md) · [local-205](local-205.md) · [local-206](local-206.md) · [ADR 0020](../../../adr/0020-point-in-time-by-business-time-only.md) · [ADR 0021](../../../adr/0021-lean-two-tier-data-lake-and-quant-platform-simplification.md)
- Blocked by：无（PR #69 已于 2026-12-18 合并，正式环境已切到 `2f6b55ece`；A1 裁决与留档在 [local-206](local-206.md)）
- 创建：2026-12-17 · 更新：2026-12-18
- GitHub 同步：[PR #69](https://github.com/Chevy7/ditto/pull/69) 已 squash 合并（`main` = `2f6b55ece`，32 项检查 29 成功 3 按条件跳过）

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
- **日历锚点与中文化**：后端日历服务将缺省 `as_of_date` 修正为当前上海日期而非请求区间的 `start_date`；前端沿用仓库约定 `toQueryClockParams`——实时模式不传时钟（由服务端解析当前边界），历史快照传成对参数，实时查询的缓存键带数据健康轮询给出的实时边界（跨午夜、收盘后「今天」随之刷新）；补全全部宏观与公司事件分类的中文映射字典。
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
| **`S1C`** | 1. 删顶栏零消费全局账户切换器与冗余 `偏好` 钮，恢复 V15 四元素 44px 顶栏（含可点击实时警示胶囊）<br>2. 日历后端默认锚定上海今日，实时模式前端不传时钟、历史快照传成对参数，补齐中文事件分类与月格“今天”高亮<br>3. 标的元数据 404 短路并发请求收口为单块中文恢复引导；清理复盘页失效默认策略 404；加 `/settings → /system/settings` 重定向<br>4. 清零重复裸 ID、可见 UUID 输入框、英文路由标题与开发黑话；取消壳层 `sr-only <h1>` 确保 17 路由每页唯一可见 `<h1>`；`--color-foreground-muted` 提至 WCAG AA ≥ 4.5:1<br>5. 宏观迷你图右侧标签实现 `minGap=13px` 垂直防碰撞与全中文化；CodeMirror DSL 补 `ext.` 高亮 | - 17 路由实屏 **0 控制台错、0 HTTP ≥ 400**<br>- 日历过去日标 `N 天前`、当日标 `今天`、0 裸英文枚举<br>- 全站唯一 `<h1>`、0 跳级/倒挂、6 路由占位对比度 ≥ 4.5:1<br>- 市场 Q4 右侧标签间距 `>= 13px` 无叠字<br>- `task web-ci` 与全 4 项 90% 覆盖率全绿 |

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

### 2026-12-18 对抗性正确性审查修复（S1A，第三轴）

同模型 fresh subagent 对 `c2f957582...88eaf90ac` 做对抗性审查，报 6 条（1 error、3 warning、2 info），都不是相对基线的回归。修掉 3 条，另 3 条并入 [local-206](local-206.md)：

| 发现 | 修复 | 提交 |
|---|---|---|
| ETF 涨跌停价用二进制浮点 `round()`：前收 0.205 的跌停价算成 0.184，交易所是 0.185（10% 档 3.7% 的前收值偏低一档），一字跌停卖单经真实撮合器会放行成交 | 改为十进制四舍五入到 0.001；回测提供方原先用 Polars 半偶取整，与 Paper 口径不一致，改为同一规则的表达式版本，并用 0.001–20.000 × 10/20/30% 全网格测试把两个实现钉死 | `6fb2be3c6` |
| `ref_dividend` 的水位是「已入库的最大公告日」：当晚 20:15 入库一条当日公告后，当晚更晚发布的当日公告永远不会再取 | 每晚固定重读最近 3 个自然日；水位陈旧时仍从水位次日起无界补齐 | `a216e5d61` |
| 瘦身只查外键：保留表上的触发器或视图若指向被删表，命令报成功后首次使用时报 `no such table` | 盘点阶段把这类触发器/视图列为悬空引用并拒绝执行；挂在被删表上的触发器随表删除，不拦 | `b86320b77` |

- **正式库只读核对**（2026-12-18，只读打开 `data/metadata/metadata.sqlite`）：触发器 0 个、视图 0 个、保留表外键指向 16 张退役表 0 条，新守卫不会拦住正式库瘦身。是否执行仍待确认（[local-206](local-206.md) A2）。
- **并入 local-206**：分红取数瞬时失败会挡住当晚 EOD 信号与 Paper 跟跑（A1，待裁决）；校验失败后重跑不做完整性检查、中断后残留归档（B1）。

### 2026-12-18 S1B 实施记录

| 项 | 内容 | 提交 |
|---|---|---|
| S1B-4 | 盘中 1R 止损与自选突破评估器、盘前预检、微结构摘要在 eltdx 失败时改读腾讯报价并带降级标记；通知标题与正文标注「降级行情」；盘前预检没有实时价时不再判「可执行」；信号页给出降级提示 | `145f8e74f` |
| S1B-3 | 策略配权代理收益矩阵用后复权价，回撤扫描用锚定扫描末日的复权价，都经数据层复权权威；缺因子列时拒绝回退原始价 | `a18384187` |
| S1B-2 | `lagged_premium_rate` 移出净值可见性遮罩；`est_net_flow_cny` 只随份额可见性门控 | `f25560a4c` |
| S1B-1 | Factor Lab `next_open` 入场只看开盘时点信息（未停牌、非一字、开盘未封涨停），不再读入场日的收盘涨停标志；端点收益复用 `research_labels.priced_forward_return`；新增面板列 `is_open_at_limit_up` | `c21d24aec` |

实施与票面的出入：

- **盘中脉冲未接腾讯兜底**。`LivePulseQueryService` 在主源失败时已返回全 `None` 并给原因，腾讯源没有全市场统计口径，补不了（[local-206](local-206.md) B4）。
- **没有新增 HTTP 字段**。票面写「响应统一携带 `degraded_source` 与降级原因」；盘前预检与微结构沿用既有的 `freshness_semantics="degraded_tencent_fallback"` 与 `degraded_reason`，契约不变；`degraded_source`/`degraded_reason` 只出现在进程内的 finding 与告警候选上，通知里体现为标题后缀与正文说明。
- **盘前预检「无价不判可执行」**。票面只要求「缺五档显式标注」；实现另外规定竞价与报价都没有给出价格时判 `tight_liquidity` 并写明「无实时价，未评估流动性」。四档判定里没有「未知」，这是保守的那一档。
- **标签生成器没有被直接调用**。`build_forward_return_labels` 的持有期写死为 5（版本化标签身份的一部分），而诊断要同时算多个 horizon；做法是对齐它的因果规则并复用定价函数，再以它为 5 日 horizon 的对账 oracle 写进 PIT 哨兵。
- **`next_open` 下没有 1 日持有期**。A 股 T+1 下最短合法持有是 2 个交易日，诊断入口把 1 日统一按 2 日处理（出场、年化、重叠修正的 t 统计一起变），衰减曲线从 2 日起。默认衰减曲线原来的 1 日点是 `open[t+1]→close[t+1]` 的非法 T+0 收益，现已不存在。
- **涨停规则的归属**。「开盘即涨停」标志由面板构建层给出（股票用湖里的 `up_limit`，ETF 用统一的涨跌停规则推导），诊断层只消费标志，不自己推导交易所规则。
- **回撤扫描的估值口径**。Paper 账本不入账拆股与分红，原始收盘在除权日读出假暴跌；锚定末日的复权价在没有公司行为的区间等于原始价，只在公司行为处保持连续。代价见 [local-206](local-206.md) B2。
- **`_load_peak_and_latest_closes`（移动止损）未动**：复权列缺失时仍回退原始收盘。

### 2026-12-18 S1B 两轴评审修复（标准轴 + 规格轴）

标准轴 2 硬 + 2 软 + 6 条基线味道，规格轴 5 缺失 + 2 越界 + 2 疑似错误。按轴分开列出，一次批量修复：

| 发现 | 修复 | 提交 |
|---|---|---|
| 标准·硬：盘前「无价不判可执行」写成了应用查询层对判定的改写 | 规则下沉到 `ditto_analysis.intraday.precheck`（`resolved_open is None` 即 `tight_liquidity`） | `df9d59dbc` |
| 标准·硬：DI 一个 provider 拆成三个外加两个打包 dataclass，其中一个只做转包 | 收敛为两个 provider，`LiveQuoteAlertEvaluators` 由调度器 provider 直接消费；删掉转包层与多余打包类 | `df9d59dbc` |
| 标准·软：ETF 面板的涨停价表达式是第三份拷贝 | 面板改用 `etf_limit_expr` | `65f2eeafe` |
| 标准·软：`lagged_premium_rate` 移出遮罩后假设检验少了性质 | 补「随 K 线出现、任何时钟下不变」 | `fae6c7401` |
| 规格·缺失：09:24 盘前告警没有降级标记，降级时仍逐标的询问已宕的主源 | finding 带降级来源与原因；降级后不再向主源要竞价、停牌与 ST 名单；通知标注降级 | `df9d59dbc` |
| 规格·缺失：双源全挂只打日志，用户不可见 | 评估器抛 `IntradayQuotesUnavailableError`，调度器发新的 P0 告警 `ops_intraday_quotes_unavailable`，按检查项各自 60 分钟冷却 | `df9d59dbc` |
| 规格·缺失：兜底只取到部分标的时只有日志 | 取不到报价的标的写进降级原因 | `df9d59dbc` |
| 规格·错误：`h=1` 只挪了出场日，基准、年化与 Newey-West 仍按 1 期 | 入口统一按 2 日持有期处理 | `65f2eeafe` |
| 规格·错误：一个缺失因子让整个数据集被跳过，回撤回落到成本、熔断开关失明 | 没有可用因子的 K 线按根跳过并记名；整列缺失仍拒绝 | `73a40a6e4` |
| 味道：兄弟路径 `load_adjusted_close_series` 静默把原始价混进复权序列 | 同样按根跳过 | `73a40a6e4` |
| 味道：降级文案拼装重复；页面把任何部分失败都叫「降级行情」 | 抽 `_degraded_marks`；页面按 `freshness_semantics` 区分措辞 | `df9d59dbc` |
| 味道（未改，记入 [local-206](local-206.md) B5）：`degraded_source`/`degraded_reason` 成对散落、`fallback_quote_source=None` 默认关闭兜底、6 元组返回 | — | — |

### 2026-12-18 对抗性正确性审查修复（S1B，第三轴）

第三轴（对抗性正确性审查）对 `88eaf90ac...fae6c7401` 的结果：1 错误、2 警告、4 提示。一次批量修复，每项带回归测试并做了变异检验（撤掉修复，新测试即失败）：

| 发现 | 修复 | 提交 |
|---|---|---|
| 错误：基准按收盘到收盘度量，因子自身的 `next_open` 收益却是开盘到收盘；缺某期基准时静默回落到全市场基准 | 持有期与衰减期先经 `effective_holding_horizons` 归一（开盘价入口下 1d 即 2d），基准按同一组期数、从入场日开盘度量；给了基准就只以它为超额基准，缺期即报错 | `a9aa14c1a` |
| 提示：页面按请求的持有期标注，1d 请求实际按 2d 计算却仍标 1d | 响应新增 `holding_period` 与 `decay_horizons`，页面按响应标注；契约经 lease 重新生成，`task check-contract` 通过 | `a9aa14c1a` |
| 提示：`next_open` 入口缺 `is_open_at_limit_up` 列时每一行都视为可买 | 缺列即拒绝 | `a9aa14c1a` |
| 警告：分红重读窗口按自然日回看，周一从周六起读，读不到周五晚间才到上游的公告 | 窗口按交易日历回看两个交易日（周末、假期一并读），日历无解时回落自然日 | `19361975c` |
| 警告：主源返回空字典被当作「实时且无行情」，评估器读成「无触发」 | 共享取价函数把空主源视为不可用：走兜底，兜底也没有即判盲 | `c5d9ca466` |
| 提示：兜底只取到部分标的且无触发时不留痕迹 | 记警告日志点名未评估的标的 | `c5d9ca466` |
| 提示（未改，记入 [local-206](local-206.md) B6）：瘦身工具的引用扫描会把同名列误判为对被删表的引用 | — | — |

### 2026-12-18 S1C 实施记录

| 项 | 内容 | 提交 |
|---|---|---|
| S1C-1 | V15 四元素顶栏回归（搜索框、警示胶囊、时钟/波次胶囊、银雾/纯炭一对）；删除零消费的全局账户切换器与「偏好」菜单及其测试，账户范围偏好从 `use-ui-preferences` 移除 | `6f31c43fb` |
| S1C-2 | 日历请求不带时钟时锚定上海当前业务时钟（显式时钟永远优先）；倒计时标「今天 / T-N 天 / N 天前」；事件分类中文化与筛选别名；月格今天高亮 | `6de7bab09` |
| S1C-3 | 标的不在主表（404 或非法 id）时短路为单块中文恢复引导，不再并发后续请求；复盘页漂移请求只认策略目录里的对照策略；`/settings` → `/system/settings` 重定向 | `f00c0d511` |
| S1C-4 | 删除壳层 `sr-only h1` 与 27 处无消费者的路由 `staticData.title`（英文标题随之清零）；没有可见标题的页面补 h1，账户页嵌套 h1 降为 h2，首页「继续上次研究」移到画布之后；`instrumentFallbackLabels` / `instrumentDisplayLabel` 让缺失标的的 id 只出现一次，建账表单不再展示 UUID；API 报错统一 `describeApiError`；`::placeholder` 改用 `--color-foreground-muted`，token 审计把 `text-quaternary` 从元数据档（≥3）收紧到操作文本档（≥4.5）；实屏门加唯一可见 h1、无跳级、0 HTTP ≥ 400 与双主题占位符对比度 | `7061e13ff` `2d6f8a660` `9d3711727` |
| S1C-5 | 宏观迷你图右侧标签垂直防碰撞（最小间距 13px，放不下时均匀分布）；DSL 词法表抽到 `lib/dsl-lexicon`，轻量高亮与 CodeMirror 共用，补 `ext.` 命名空间 | `d8f5ba683` `9d3711727` |

实施与票面的出入：

- **「6 路由占位符对比度」的根因不是 `--color-foreground-muted` 的取值**。该 token（即 `--text-quaternary`）在 Mist 上是 4.75–5.20:1、Carbon 上 6.4:1 以上，本来就达标；真正的原因是绝大多数输入框没有 `placeholder:` 类，走 Tailwind preflight 的「前景色 50% 透明」，在 Mist 上实测约 1.07:1，而 axe 不检查占位符。修法是全局 `::placeholder` 用该 token；实屏门现在逐个量测可见占位符在两个主题下的对比度（去掉修复即失败）。
- **「全 4 项 90% 覆盖率」与仓库阈值不符**。`apps/web/vitest.config.ts` 的阈值是 82/80/82/85，`task web-ci` 为绿：语句 90.31%、分支 80.54%、函数 88.74%、行 92.18%。是否提高阈值待裁决（[local-206](local-206.md) A4）。
- **警示胶囊只覆盖数据健康**，始终指向 `/system`；没有轻量的风险 / DQ 汇总端点，等有了再按异常类型分流。
- **数据健康轮询挂在共享钩子上**（60 秒，窗口隐藏时暂停）：系统页、设置页、时钟胶囊与账户页都会跟着每分钟取一次 `/api/v1/system/data-health`（本机实测约 33 ms、41 KB）；只为胶囊单开一条查询不值得多一层参数。
- **日历默认时钟是经批准的例外**。`ditto-pit-safety` 规定不得以墙钟替代查询时钟；票面裁决「后端默认锚定上海今日」，实现取的是组合根注入的业务时钟（与所有活体读取同一来源），`_resolve_clock` 的 docstring 写明显式时钟永远优先。**实时模式下前端不传时钟**（仓库约定 `toQueryClockParams`：由服务端解析当前边界）；实施中途曾让页面显式传客户端缓存的边界，第三轴指出它跨午夜会过期、边界未知时会凭空宣称「今日收盘」，已改回。
- **「失效时自动清空引用」**：对照策略离开策略目录时清空选择；Paper 账户绑定的策略失效时不改账户绑定，只在页面上提示并停止请求。已归档的策略仍在目录里（后端照常解析），绑定它的账户照常对账，只是不再出现在对照下拉里。
- **路由标题全部删除而不是中文化**。壳层那个 `sr-only h1` 是 `staticData.title` 的唯一消费者，页面各自有可见 h1 之后这 27 条标题成了死数据。
- **n3 系统夹具改用离线日内数据**。此前该夹具的日内请求打真实上游，复盘页的日内 TCA 因价格量级与湖内合成价格不符被 L1 校准挡成 422，旧断言用 `status of 422` 放行；现在按 lake 的目标价提供日内数据，TCA 恢复 200，断言不再放行。

### 2026-12-18 S1C 两轴评审修复（标准轴 + 规格轴）

标准轴 3 硬 + 10 判断 + 4 小项，规格轴 7 项。一次批量修复：

| 发现 | 修复 | 提交 |
|---|---|---|
| 硬：标的缺失页按钮写「返回上一页（Esc）」但没有 Esc 处理器 | 接上 Esc（阻止冒泡，不触发壳层的轨迹回退） | `9d3711727` |
| 硬：复盘页在策略目录还在加载或失败时就提示「已不在策略目录中」 | 目录未就绪不下结论；对照策略只在目录里才生效，离开目录即清空 | `9d3711727` |
| 硬：日历默认时钟与 PIT 技能「不得以墙钟替代」冲突 | 票面已裁决的例外，docstring 与票面写明 | `9d3711727` |
| 规格·缺失：占位符对比度没有修 | 见上「根因」一条 | `9d3711727` |
| 规格·错误：实屏门按路径放行复盘页的 422 | 夹具改为离线日内数据，断言收紧到 0 个 HTTP ≥ 400、0 条控制台错误 | `9d3711727` |
| 规格·部分：加载与失败态没有 h1 | 首页、标的页的加载与失败分支保留页面标题；jsdom 审计加两条失败态用例 | `9d3711727` |
| 判断：DSL 命名空间正则四份拷贝 | 词法表抽到 `lib/dsl-lexicon` | `9d3711727` |
| 判断：警示胶囊直接读 DTO，「健康」判定与系统页不一致 | `readDataHealthOutlook` 一处读数，系统页头条与胶囊共用；胶囊也报盘中主源熔断 | `9d3711727` |
| 判断：`clockPill` 装的是胶囊 | 改名 `statusSlot` | `9d3711727` |
| 判断：`describeApiError` 把 UI 文案放进类型化消费层、`fallback` 参数无人用、读 `message` 而非 `detail` | 移到 `lib/api-error-text`，去掉无用参数，优先 `detail` | `9d3711727` |
| 判断：Brinson 降级码值在组件层解析 | 移到组合 adapter，补齐后端会发出的四个码值 | `9d3711727` |
| 判断：`标的 #id` 仍有手写、`SIDE_VARIANT` 与 `SIDE_LABEL` 同键两表 | 共用 `instrumentDisplayLabel`；合并为一张表 | `9d3711727` |
| 判断 + 小项：英文表头、小标题与「入库 SQLite 热备」等黑话残留；自选页 h1 名称是一整句提示；「市场上下文」与「市场状态」含义重叠 | 逐处改为中文；h1 只留「自选监控」；第一项改标「数据状态」 | `9d3711727` |
| 判断（未改，记入 [local-206](local-206.md) B7–B9）：约 30 处页面直接渲染 `error.message`；三份末端标签防碰撞求解器；17 路由清单三份 | — | — |

### 2026-12-18 对抗性正确性审查修复（S1C，第三轴）

第三轴对 `d8f5ba683...9d3711727` 的结果：2 错误、4 警告、2 提示。一次批量修复；Esc 与轮询两项做了变异检验（撤掉修复，新测试即失败）：

| 发现 | 修复 | 提交 |
|---|---|---|
| 错误：标的缺失页的 Esc 与壳层轨迹回退各派发一次（同一目标上 `stopPropagation` 拦不住先注册的监听器）；⌘K 打开时 Esc 还会顺便后退 | Esc 挂进键盘注册表（default 优先级、返回 true）：modal 先退，轨迹回退不再同时触发 | `fd284f2cf` |
| 错误：实时模式的日历把客户端缓存的时钟边界显式传给后端——跨午夜后过期（把昨天标成今天），边界未知时凭空宣称 `POST_CLOSE(今天)` | 回到仓库约定 `toQueryClockParams`：实时模式不传时钟，服务端业务时钟定「今天」；历史快照仍传成对参数 | `fd284f2cf` |
| 警告：标的身份的后台刷新失败会把可用的页面整页换成错误态 | 只有拿不到身份时才进错误态，缓存身份继续显示 | `fd284f2cf` |
| 警告：复盘页把「已归档策略」当成「不在目录」，绑定它的 Paper 账户丢失漂移面板；账户列表未加载就断言「没有绑定策略」 | 目录保留归档策略（只是不再作为对照选项）；提示等账户列表加载成功 | `fd284f2cf` |
| 警告：`未登记标的` 在调用方没有代码列的场合被当成事实（策略防御资产与风险情景的种子、回测审计行） | 只有查过主表为空（`null`）才叫「未登记标的」；没有代码列时是中性的「标的 #id」 | `fd284f2cf` |
| 警告：警示胶囊所在的数据健康查询没有刷新路径 | 60 秒轮询（窗口隐藏时暂停） | `fd284f2cf` |
| 提示：占位符对比度扫描在拿不到 2D 上下文或没有可见占位符时空转通过 | 拿不到上下文即失败；17 条路由合计至少量到 6 个占位符 | `fd284f2cf` |
| 提示：n3 夹具的日内报价对所有标的都是 102.50 | 报价跟随 `default_price_by_symbol` 的量级；没给价格的默认路径不变 | `fd284f2cf` |
| 提示（未改，记入 [local-206](local-206.md) B10–B12）：选择器种子标签不经主表解析；两处缓存数据没有陈旧标记；夹具日内时钟与数据健康时钟不同源 | — | — |

### 2026-12-18 全套系统 lane 复跑：追踪空操作丢了响应头

此前本分支只跑过 n3 一条 lane；全套复跑时 primary lane 在 `cohort.spec.ts:27` 失败：JSON 响应缺 `X-Trace-ID`。原因是 S1A-5 把 `tracing_exporter=none` 改成真正的零开销（`34578ed80`）之后不再创建 span，而这个响应头一直是从请求 span 的 trace id 来的。trace id 是 API 的关联标识、属于接口面，不该依赖追踪是否开启：HTTP 中间件在没有录制 span 时为每个请求生成一个，日志上下文带同一个 id；录制的路径不变。

| 发现 | 修复 | 提交 |
|---|---|---|
| primary lane：生产/开发进程的所有响应丢了 `X-Trace-ID` | 中间件 `get_trace_id() or uuid4()`；单测覆盖空操作路径（响应头为 UUID、两次请求不同、路由日志带同一 id、不产生 span） | `f78392798` |

### 2026-12-18 新增 delta 的三轴复评

对 `fd284f2cf`（S1C 第三轴修复）与 `f78392798`（trace id）做了聚焦的三轴复评：标准轴 1 硬 + 2 判断，规格轴 4 项，第三轴无错误、2 警告 1 提示。一次批量修复，四处新行为都做了变异检验（撤掉修复，新测试即失败）：

| 发现 | 修复 | 提交 |
|---|---|---|
| 第三轴·警告：实时日历不传时钟之后，查询键里没有任何时钟输入——挂着的页面跨午夜 / 收盘不再重取，「今天」停在旧日期 | 查询键带数据健康轮询给出的实时边界（日期与时段），边界一动即重取 | `8757bde9a` |
| 第三轴·警告：被选为对照的策略随后归档时，下拉显示「未指定」但请求仍带着它 | 对照策略只在可选（未归档）时驱动请求，目录就绪后不可选即清空；归档策略只对账户绑定的回退有效 | `8757bde9a` |
| 第三轴·提示：Esc 长按的自动重复会连发多次 `history.back()` | 键盘注册表对 Escape 忽略重复事件，所有订阅者受益 | `8757bde9a` |
| 标准轴·硬：同族的 Esc 裸监听没有横扫（复盘页成交回放抽屉、Markdown 报告弹窗） | 两处都挂进键盘注册表（抽屉 default、弹窗 modal），补分层退让测试 | `8757bde9a` |
| 规格轴：W2「等账户列表」没有测试钉住；账户列表失败时页面什么都不显示 | 补「未加载不下结论」的用例；账户列表失败时给可重试的报错 | `8757bde9a` |
| 规格轴：历史快照仍传成对时钟只在助手里有保证；票面正文仍写「前端恒传 `asOfDate`」 | 历史用例断言请求带 `as_of_date` 与 `phase`；票面正文与退场门改为最终做法 | `8757bde9a` 与本记录 |
| 规格轴 + 味道：空字符串代码渲染成空单元格；两个标签助手对 `null` 的含义不同 | 空串按缺失处理；docstring 写明各自语义（查过主表为空 vs 只是一行没有代码） | `8757bde9a` |
| 规格轴：占位符扫描只返回 Mist 的计数，两个主题量到的字段可能不同 | 两个主题量到的字段数必须相等；扫描函数改名、去掉不可达分支 | `8757bde9a` |
| 味道：夹具里 `100.0` 默认值重复、中间件里恒真的分支 | 各收敛为一处 | `8757bde9a` |
| 未改（记入 [local-206](local-206.md)）：种子标签不经主表解析（B10）、两处缓存无陈旧标记（B11）、夹具时钟不同源（B12）、两个关联头不在契约快照（B13）、三处日期默认值核实后不改（B14） | — | — |

验证（`8757bde9a`）：`task web-ci` 绿（249 个文件 / 1701 条，覆盖率 90.32 / 80.58 / 88.74 / 92.18）；全套系统 lane 9 条全绿（含 primary 与严格的 17 路由门）；`task type`、`task arch-check` 绿。

### 2026-12-18 维护者裁决落地（随 PR #69 追加）

| 项 | 裁决 | 落点 |
|---|---|---|
| CI `backend-shards (1)` 红 | 测试缺陷：热备预估用例两次读真实磁盘空闲做精确相等，CI 机器在此期间被写了 4 KB | 改为注入磁盘用量；默认与 opted-in 两条路径都断言 | 本次`2311e2257` `0cc5f902f`|
| local-206 A3 | `core` 只热备份 `trading`（ADR 0022 与 runbook 原口径） | `DEFAULT_CORE_DBS = ("trading",)`；5 处按三库写的测试改为只备账本；`full` 档不变 | 本次`2311e2257` `0cc5f902f`|
| local-206 A4 | 覆盖率阈值按棘轮提高 | 语句 90 / 分支 80 / 函数 88 / 行 92（略低于实测） | 本次`2311e2257`|
| [local-205](local-205.md) | 遗留 Paper 账本不再使用，可以清空；不做 id 连续、不重播种 | 裁决与清空范围记在 local-205；S1A-4 后半撤回 | 票面；2026-12-18 停服窗口内已清空 |
| local-206 A2 | 不需要兼容、未上线，按最省事的方式处理 | 发布切换的停服窗口内用已发布命令按 16 张白名单执行一次，归档只作临时恢复点 | 2026-12-18 已执行，`metadata.sqlite` 10.37 GB → 0.82 GB（记录在 local-206） |
| local-206 A1 | 先要说明、推荐与业界做法 | 结论写在 local-206「A1 说明与推荐」，等裁决 | 票面 |

**S1A-4 后半撤回**：票面第 4 项的「历史未映射持仓只读回退解析名称」与用户故事 5 的对应半句不实施。实测故障是 id 碰撞导致的静默错配而不是查不到，名称回退既不会触发也修不了错位；遗留账本清空后没有对象。S1C-3 的「标的不在主表时给单块恢复引导」保留，那是另一件事。

### 2026-12-18 A3 / A4 批次的三轴复评

对 `2311e2257`（热备预估测试修复、`core` 只备账本、覆盖率棘轮）做聚焦的三轴复评：标准轴 2 硬 + 判断，规格轴 3 项，第三轴 2 警告 5 提示。一次批量修复：

| 发现 | 修复 |
|---|---|
| 第三轴·警告：留存只按档位 / 日 / 周判重，每晚默认热备变成「只备账本」之后，同一天较宽的临时热备会被当冗余删掉 | 库集合没有被任何保留归档覆盖的归档不删；回归测试用注入时钟复现「两晚默认 → 当天上午加库 → 当晚默认」 |
| 第三轴·警告：环境变量会替换整组库，`DITTO_BACKUP_ENABLED_DBS=ditto` 把账本挤出去而回执仍是成功 | 每晚走的 CLI 入口强制把账本留在集合里；服务层的显式 `--dbs` 语义不变，记入 local-206 B16 |
| 规格轴 + testing.md：热备预估用例没有清环境变量（设了 runbook 推荐值就失败），「熔断路径」其实空转 | 清环境变量；把空闲下限设为 0，让 `2 × 预估` 真正被断言 |
| 标准轴·硬：`ditto-data-lake-v2` 技能两处、本 PR 加的一句 runbook 文案、因子实验室面板的「随工作站热备持久化」仍按三库说话 | 改为「只备账本，其余按需加入」；面板文案改成不承诺每日热备 |
| 第三轴·提示 F3–F6：预估与执行不一致、环境变量拼错不走失败回执、只备账本的归档恢复只报 completed、`full` 档继承环境变量严格性 | 既有行为，记入 [local-206](local-206.md) B16 |

需要维护者知情：`ditto.sqlite` 并非「可重建」——除控制面外还有 `instrument_master`（账本 id 靠它解析）和用户自写的自定义因子、外部信号。只备 `trading` 时这些不在每日热备里；要覆盖就在环境里设 `DITTO_BACKUP_ENABLED_DBS=trading,ditto`（runbook 已写，A3 之后 CLI 入口会保证账本不被挤掉）。

### 2026-12-18 合并、发布切换与遗留处置

- **合并**：三个未推送的提交（A3 / A4 批次、复评修复、票面）推送后 CI 32 项检查 29 成功、3 按条件跳过，`mergeStateStatus` 为 `CLEAN`；按维护者当次授权 squash 合并为 `main@2f6b55ece`。合并前本地全量后端 10623 通过、9 跳过、1 error，那 1 个是与本票无关的不可抛异常抖动，定性记在 [local-206](local-206.md) B17。
- **主检出**：清掉并入前的旧票面副本（逐一比对：要么逐字相同，要么是更早的版本）后把本地 `main` 快进到 `2f6b55ece`；设计稿、研究稿与 12-11~14 的 plan 仍是未跟踪文件，照旧留在主检出。
- **发布检出**：`~/.local/share/ditto/releases/2f6b55ece`（detached worktree，`.venv` 493 MB + `apps/web/dist` 3.3 MB，构建用的 node_modules 已删）。plist 不从模板重渲染（正式环境带着模板没有的键），用脚本就地改 6 个值：两个代码版本键、契约 SHA-256（`004ee16c…833a`）、`ditto` 可执行路径、两处 `web-dist` 路径；锁哈希不变（`5834801a…cfce`）。
- **停服窗口（09:16–10:15，避开波次）**：清空遗留 Paper 账户（[local-205](local-205.md)）→ A2 瘦身（[local-206](local-206.md) 执行记录，10.37 GB → 0.82 GB）→ 装新 plist、`launchctl bootstrap`。
- **启动核对**：`/readyz` ready；`/api/v1/status` 的 `git_sha` 与契约哈希都是新值，调度器存活、无在跑波次；标的主表 8268 行；Paper 账户空列表；Web 首页 200。10:16 用已发布代码实跑核心热备成功（只备 `trading`，72.5 MB → 7.8 MB）。系统页的整体状态仍是 `degraded`：湖没有冷启动完成（26 个数据集 `idle 0/26`），要等 2026 回填补齐。
- **清理**：瘦身归档与边车（10.37 GB）、账本恢复副本、旧发布检出 `c2f957582` 都已删除，磁盘空闲 31 GiB。
- **2026 回填**：10:18 用已发布代码从断点续跑 `ditto data bootstrap --start-year 2026 --end-year 2026`（同一启动器，改为跟随已安装 plist 指向的发布检出），服务在线、不与波次并行；断点此前只有 5 张指数表，续跑先补参考类数据集。实测每分钟 20 次请求、无失败；分红数据集逐股取数要约 5 小时（[local-206](local-206.md) B19），预计 15:15 前后取完，之后才轮到 ETF 分红、财务与行情。结果在下一条记录。
