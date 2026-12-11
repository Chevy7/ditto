# 0021 - 极简两层数据湖、双时相业务时间 PIT 与个人量化平台四层瘦身架构

**状态**：Accepted

**日期**：2026-12-10

## 背景

截至 2026-12-10，Ditto 仓库已累积约 60 万行源码（+40 万行测试），在个人单机本地优先工作站上叠加了多套面向多角色机构与托管行清算场景的重型机制：

1. **数据层四层重复存储与人工补证泥潭**：原始响应 JSON 归档（`source_observations/`，~5.8GB）、标准化载荷中间层（`provider_payloads/`，~7.1GB）、塞入海量时序表与 PDF Blob 的 `metadata.sqlite`（~9.6GB）以及 28 个内容寻址 `canonical/` 发布包（~4.8GB，单次 A 股重编约 12 分钟）共占 ~26GB；同时仓库内嵌 221 份发行人 PDF（44MB）、83KB `.env` 裁决 JSON 与 88KB 手工 ETF 规则白名单。即便如此，系统仍存在未解决的核心研究缺口（无 A 股财务 PIT 单季/TTM 引擎、FRED ALFRED 零生产调用、中国 10 年期国债收益率因代理 `yc_cb` 403 而缺失、北交所复权跳变、31% L2 DQ 规则静默空转、以及 `local-161` 遗留的取得时间裂脑）。
2. **因子与回测层重治理、轻迭代**：122 个内置因子仅 1 个默认可物化，探索前强制落盘物化导致 Web 内无法快速试错，且存在多处静默数学缺陷；回测为纯 Python 逐日循环叠加默认每日 Checkpoint，10 年全市场 A 股回测耗时约 35 分钟，仅支持 `close` 成交且 `VolumeShareSlippage` 存在量级错误，外部却配套了约 6.3 万行含分布式 Worker 租约与 96 个月硬门禁的实验治理代码。
3. **策略与复盘层抽象碎片化**：存在 6 套并行策略/选股/轮动抽象、15+ 步多角色审批流与 2 套重叠手工账本，而事后复盘仍停留在不读证据的纯文本记事本，缺乏 Brinson 归因与衡量个人 PA/ICT/威科夫/聪明钱主观执行 Alpha 的能力。
4. **前端工作台（~17.4 万行源码 + ~13.8 万行原型/合同/脚本）与后端同步失衡**：39 个业务路由中多个核心页面（如 `/portfolio/manual`）沦为 0 入口孤儿页，4 个组合页存在视口滚动裁切，首页与回测首屏被已暂停 Agent 空壳与 5 层官僚横幅挤占，实验/因子/审批页面充斥原始 JSON、SHA-256 哈希与多角色确认短语，同时为维护 35 份页面合同 JSON 挂了 16 个“点开即告暂不可用”的假按钮；原 2026-12-03 前端改版计划（`local-058`）在视觉方向上选定了 Graphite G，但其“全站新旧双版共存 + 39 路由逐页保底”的前提已与本次后端零兼容大瘦身正面冲突。

维护者于 2026-12-10 经深度评审明确裁决：**Ditto 尚未上线、零历史兼容包袱；坚持纯 Web UI 一体化个人量化工作台（主战场为 ETF 轮动/宏观配置 + A 股中低频多因子含小市值 + PA/ICT/威科夫/聪明钱执行与复盘），采取“极简本质复杂度 + 彻底裁剪偶然/机构复杂度”路线，面向长期演进一次做扎实。**

## 决策

### 1. 数据层收敛为极简两层存储（取代 4 层存储与 28 个规范发布包）

- **Tier 1 分析数据湖（`data/lake/`，年分区 Zstd Parquet，预期 ~2.5–3.5GB）**：取消 `source_observations/`、`provider_payloads/` 与 28 个 `canonical/` 发布包。行情、复权、涨跌停、停牌、ST 预合并为按年分区黄金宽表（`equity/daily/{year}.parquet`、`etf/daily/{year}.parquet`），财务派生统一产出 `financial_ttm.parquet`，所有金额统一为人民币元、股数为股、比率为小数。
- **Tier 2 轻量业务状态库（`data/state/ditto.sqlite`，<50MB）**：严禁存放行情、估值、筹码、资金流或 PDF/图片 Blob；仅存证券主数据与换码别名表（`instrument_master` / `instrument_alias`）、交易日历、`lake_generations`、数据集水位表、摄取运行日志、异常隔离表（`dq_anomalies`）、历史漂移计数表（`historical_drift_log`）以及策略/Paper/Manual（含事前 `1R` 计划止损参数与 `data/state/attachments/` 轻快照相对路径引用）/复盘业务表。
- **一致性与性能**：写入采用单写者文件锁 + 临时文件写入校验 + POSIX `os.replace()` 原子替换分区 + SQLite WAL 事务递增 `lake_generation_id`；Web 后端维护按 `lake_generation_id` 增量刷新的进程内只读 Arrow/Polars 热缓存。
- **数据源与预算**：坚守 Tushare 主源 + FRED 免费宏观；中国 10 年期国债收益率通过统一 `CnBondYieldProvider` 主接中债登/中国货币网（或东财同源）免费日频收盘曲线并保留 `yc_cb` 可配置切换；FRED 补齐全球净流动性与实际利率 6 序列并真正接通 ALFRED vintage；`fuyao` 降级为按需抽检与 Tushare 故障应急源；删除 Sina 爬虫、全商品期货合约、全公募持仓、`top10_*` 文本榜与已停更的日频北向链路；保留并结构化升级高 ROI 轻量表（`limit_list`、`top_list`/`top_inst`、`earnings_forecast`/`express`、`share_float`/`repurchase`、`cyq_perf`、`index_valuation`、`margin_trading`、`fina_indicator` 核心列），并补充 `stk_holdernumber`、`stk_holdertrade`、行业资金流与 `IF/IC/IM/IH` 4 品种贴水率。
- **Phase 2 盘中扩展隔离口**：预留独立的 `data/intraday_cache/` 目录，未来仅按需缓存自选/持仓/已成交标的的 `15m`/`60m` Parquet，严禁污染主日频数据湖。

### 2. 全链路统一双时相业务时间 PIT（全面扩展 ADR 0020）

- 彻底淘汰一切以本机取得时间门控历史研究的规则（清零 `local-161` 与中/美宏观适配器的抓取日错标）。
- 全系统唯一逻辑查询时钟为 `QueryClock(as_of_date, phase)`，`phase` 仅取 **`PRE_OPEN`**（交易日盘前 09:00）与 **`POST_CLOSE`**（交易日盘后 20:30）：
  - 日频行情/复权/估值/聪明钱/情绪/中债曲线：于 `POST_CLOSE(D)` 可见；
  - 两融与 ETF 份额：于 `PRE_OPEN(D+1)` 可见；
  - 财报、预告/快报、分红、解禁、回购、增减持、股东户数：以 `f_ann_date`/`ann_date` 映射至 `POST_CLOSE(A)`（非交易日映射至 `PRE_OPEN(next_trading_day(A))`），消除双重滞后；
  - 跨境 QDII ETF 净值显式区分估值日与可用日，不阻塞价格动量策略；
  - 美股指数与 FRED 日频市场序列按跨时区映射至 `PRE_OPEN(first_cn_trading_day > obs_date)`；FRED 9 个修订经济序列保留 ALFRED 全史 vintage；中国宏观采用显式经验发布滞后表。
- 实盘晚间工作台、盘后信号生成与 10 年历史回测统一消费 `POST_CLOSE(D)` 并在 `D+1` 执行，**废弃 `released=True` 特例逃生舱**。

### 3. 研究实用级容错与分级 DQ（终结全局 fail-closed 与人工 PDF 补证）

- 确立三档 DQ 处置策略：**L1 结构损坏拒写（含开市日高基数表 0 行空返判 `EMPTY_SUSPECT` 防毒化）**、**L2 单标的异常隔离打标（如北交所复权跳变标 `adj_status='SUSPECT_JUMP'` 入 `dq_anomalies`，消费端默认剔除并披露）**、**L3 辅助数据晚到/断供优雅降级并带 UI 徽标**。
- 调度拆为 **4 波次解耦（08:45 / 17:30 / 20:15 / 22:15）**，单表失败互不阻塞，彻底脱离 `bak_basic` 21:50 晚发对 17:30–20:15 盘后主线的卡死。
- **彻底停止人工查公告 PDF 补证与回测内清算所级会计**：删除 221 份源码内嵌 PDF、6 份手工裁决 JSON、`.env` 83KB 裁决配置与 88KB 12-ETF 白名单（改由 `etf_basic` + 类别规则引擎覆盖全市场 ETF）；回测收益统一采用复权因子总收益或简化除息口径，不再在回测内维护 FIFO 持股分红税档账本（**Manual 手工实盘账本仍精确记录用户真实录入的分红、税费与现金流**）。

### 4. 统一内存因子工作台、双速回测与瘦身防过拟合

- **因子层**：合并 4 套割裂因子路径与独立 `technical_analysis` 为单一 Polars 内存因子引擎，取消探索期物化前置，Web 输入任意表达式秒级返回 A 股多头超额、真实换手、扣费净收益、宏观 Regime IC 与相关性矩阵；内置可交易池掩码、MAD 去极值、行业中位数填充与行业+流通市值 OLS 中性化；表达式统一时间语义，移除算子隐式不对称 `shift(1)`；删除负收益 `SQLiteCompileCache` L2 与只锁哈希不执行的冗余声明合同。
- **双速回测**：新增 **Track 1 Polars/NumPy 向量化极速初筛**（10 年全市场 <3s，支撑 2D 参数高原热图）；保留并加速 **Track 2 日频事件验证引擎**（预计算信号、去每日 `dict` 转换与默认每日 Checkpoint，10 年 <20s，补齐 `next_open`/`next_vwap` 成交、一字板过滤与校准后的平方根市场冲击模型 + ADV 参与率上限）。
- **防过拟合瘦身**：删除分布式 Worker 租约调度器、1,890 行 DDL SHA-256 指纹锁、23 字段预检交叉哈希与写死 96 个月的硬门禁；保留并接通 Walk-Forward（带 Purge/Embargo）、自动试验计数 + DSR/CSCV PBO、2D 参数邻域稳健性热图与宏观/市场状态分段诊断。

### 5. 策略 5 积木统一收口与“量化 × PA/ICT/威科夫/聪明钱”复盘闭环

- 6 套并行策略/选股/轮动抽象收敛为**单一 5 积木 `StrategySpec`**（`Universe & Mask` → `Alpha/Ranking` → `Regime & Exit Overlay` → `Allocation & Rebalance（含 Buffer 换仓）` → `Execution Assumptions`），Web 选股器直接复用前两阶段并一键无损转策略；审批流从 15+ 步压为 `Draft / Active / Archived` 三态；Paper 支持按激活策略信号自动跟跑；Manual 统一收敛至事件溯源单账本（`account_journal_*`）并退役旧 `trade_intents`/`execution_fills` 平行栈。
- 复盘工作台升级为数据驱动闭环：自动化 **Brinson–Fachler 归因**、**Model → Paper → Manual 四腿执行 Alpha 瀑布**（执行摩擦 / 择时 Alpha / 否决 Alpha / 主观覆盖与退出 Alpha）、**日/周 K 线信号与成交回放 + MAE/MFE + 聪明钱/威科夫量价副图**，以及 **PA/ICT/威科夫结构标签胜率统计**。

### 6. 纯 Web Workstation v2 单轨架构、15 路由收口与去“合同剧院”

- **取消新旧双版共存与原型/页面合同剧院**：废除 `local-058` 中的全站“旧版／新版”双布局切换与双标签页对照机制；归档/删除 `apps/web/prototype/`（~99.9K LOC）、43 份原型脚本/测试（~18K LOC）、`apps/web/contracts/pages/*.json` 与生成的 `page-contracts.generated.ts`（~10.5K LOC）及 16 个“暂不可用”占位按钮；卸载 0 消费的 `ag-grid` 与 `@radix-ui/react-dialog`，下线全局已暂停 Agent 入口与生产包内的 Mock 工作区。验收全面回归 TypeScript + OpenAPI 契约 + Playwright E2E + Impeccable 视觉/可访问性审计。
- **信息架构大收口（39 路由 → 15 核心路由）与终端级交互增效**：保留五域横向单行顶栏（`今日 · 市场 · 研究 · 组合 · 系统`），各业务域常驻 36px 二级 Tab 彻底消灭孤儿页并修复视口滚裁；顶栏集成**可执行 `⌘K` 命令面板**（跳页 + 高频动作，配 `G+X`/`J·K`/`Space`/`[`·`]`/`⌘Enter` 极简快捷键）与 **`QueryClock` 历史时间机器（PIT Time-Travel）+ 4 波次健康胶囊**；全站 7 个高频列表共享统一的**右侧可拖宽联动 K 线分屏抽屉**（拒绝引入 GoldenLayout 类自由拼窗与 No-Code DAG 连线画布）；在 `/markets` 内置宏观四象限实战仪表与 ETF 全景轮动矩阵，在 `/research/factors` 补齐字段字典/会话草稿/截面实票透视/多因子合成器，在 `/portfolio/signals` 与账本补齐事前 `1R` 仓位风控分母、月度盈亏纪律日历与本地快照附件。
- **视觉工艺与四套金融语义色隔离**：全面落地 **Graphite G（矿蓝 × 中性灰）** 日夜双主题并移除 `NoiseLayer`/45s `panel-breathe`/`useAtmosphere`/径向光晕；严格隔离**市场涨跌色（含 CN/Intl 开关）**、**统计发散色（月度 IC/2D 热图/相关性独立色阶，不随红绿翻色）**、**账户专色（Model 矿蓝 / Paper 灰紫 / Manual 暖琥珀）**与**研究对比线型（实/虚 + 端点直标）**；图表统一以 `Lightweight Charts 5.x`（补齐虚线、FVG/MAE-MFE 区间 Primitive 与 TradingView 署名/`NOTICE`）+ 轻量原生 SVG/CSS 量化矩阵为主，表格收口为单一语义 `DittoTable`。
- **前后端垂直切片同频交付**：原 `local-058` 保留精华（Graphite G、Today A、12 月 3 日回测对比、Weekly Review B、行业热力图与 K 线图层）与新增核心工作面（2 秒因子 IDE、2D 参数热图、5 积木 Studio、四腿执行 Alpha 复盘）直接并入 `local-174`–`178`，随后端阶段同步交付与验收。

## 后果

### 积极面
- 本地数据占用由 ~26GB 降至 ~2.5–3.5GB，日常收盘更新由 12+ 分钟压至 1–2 分钟，10 年全市场初筛 <3 秒、写实事件回测 <20 秒。
- 预计裁剪约 60–75% 的数据层与实验治理偶然复杂度代码，同时修复当前多处静默数学、滑点、宏观 PIT 与财务 TTM 缺陷。
- 实盘晚间复盘、盘后次日计划与 10 年历史回测彻底统一时钟，消除分裂与逃生补丁。
- 形成 Ditto 区别于通用看盘软件与纯量化平台的核心护城河：量化验证个人 PA/ICT/威科夫主观执行的真实 Alpha。

### 消极面与已接受的不完美
- 放弃“按当时本机所见字节重现数月前旧回测”的强可重放承诺（延续 ADR 0020 裁决，改以轻量 `historical_drift_log` 监测上游改数）。
- 回测层不再模拟个人逐笔持股期限分红差额扣税与逐公告 ETF 折算碎份会计，接受回测净值与真实券商对账单在分红税/极少数折算日上的微小口径差（手工实盘账户仍精确记账）。
- 短期改造需同步更新 OpenAPI 契约、前端页面消费者与 `.importlinter` 边界，并清空重建本地开发数据根。

## 考虑的替代方案

### 方案 A：保留现有 4 层存储与 28 个发布包，仅局部修 Bug 与放宽门禁
**拒绝理由**：维护 4 份物理副本、12 分钟重编耗时、6.3 万行实验治理与 6 套策略抽象的心智税会持续拖垮每一次新因子与复盘功能迭代，投入产出比远低于利用当前未上线窗口一次瘦身。

### 方案 B：放弃纯 Web UI 路线，转向 Jupyter Notebook + 脚本为主
**拒绝理由**：维护者明确坚持 `PRODUCT.md` 的纯 Web UI 一体化工作台方向，需通过后端内存热缓存、免预物化即时表达式与 5 积木策略工作台在 Web 内达成高迭代效率。

### 方案 C：升级数千元/年商业 PIT 数据源（如 RQData）替代 Tushare + FRED
**拒绝理由**：现阶段继续坚守 Tushare + FRED 低预算纪律；两层数据湖与可插拔 Provider 边界天然保留未来按需替换单个源的能力。

### 方案 D：沿用 `local-058` 原案，全站维护新旧双版本与 39 路由，并与后端重构分开排期
**拒绝理由**：后端同步删掉 28 发布包、63K 实验控制面、旧策略抽象与重叠手工栈后，强保旧版 39 路由和双版切换机制会带来约 40% 的纯返工成本，且会拖延因子 IDE、双速热图与量化×主观复盘等核心工作面落地。利用未上线零兼容窗口直接单轨建设 15 路由 Workstation v2 收益最高。

## 取代与修订的既有 ADR

| 既有 ADR | 本 ADR 处置 | 说明 |
|---|---|---|
| [ADR 0003 - 数据存储策略](0003-data-storage-strategy.md) | **部分取代** | 取代 2026-11-17 修订的 `canonical/` 内容寻址发布包，保留“年分区 Parquet + 轻量 SQLite + Polars 主查询轨”原则并简化为两层黄金湖 |
| [ADR 0009 - 影响模型治理](0009-impact-model-governance.md) | **修订** | 保留治理框架，修正 `volume_share` 滑点量级缺陷为校准平方根冲击模型 + ADV 参与率上限，并开放给实验层 |
| [ADR 0016](0016-etf-conversion-source-conflict-adjudication.md) & [ADR 0017](0017-etf-share-conversion-drift-and-odd-lot-accounting.md) | **降级退役（研究/回测层）** | 停止研究/回测侧逐公告人工裁决与永久 fail-closed；ETF 回测统一采用复权因子总收益与异常标注 |
| [ADR 0018](0018-pre-2016-stock-status-coverage-adjudication.md) & [ADR 0019](0019-data-availability-by-use.md) | **取代** | 取代多 scope 工作台基线与逐件历史补证流程，收敛为单一基线 + 4 波次自动化摄取 + 3 级分级 DQ |
| [ADR 0020 - 时点只按业务时间](0020-point-in-time-by-business-time-only.md) | **全面扩展** | 从“仅每晚决策发布包”升级为全系统唯一的双时相（`PRE_OPEN`/`POST_CLOSE`）业务时间 PIT 铁律 |

## 相关文档与执行规格

- 四层评审与重塑蓝图：[2026-12-10-ditto-quant-platform-simplification-blueprint.md](../design/2026-12-10-ditto-quant-platform-simplification-blueprint.md)
- 数据层 v2 完整架构与运行规格：[2026-12-10-ditto-data-layer-v2-architecture.md](../design/2026-12-10-ditto-data-layer-v2-architecture.md)
- Workstation UI/UX v2 前后端融合蓝图：[2026-12-10-ditto-workstation-ui-v2-blueprint.md](../design/2026-12-10-ditto-workstation-ui-v2-blueprint.md)
- 工程底座、AI Coding Harness、CI/CD 与测试现代化蓝图：[2026-12-11-ditto-engineering-devops-blueprint.md](../design/2026-12-11-ditto-engineering-devops-blueprint.md)
- 本地执行总纲规格与分期子票：[local-173](../evidence/734-local-handoff/local-tickets/local-173.md)（前置工程止血 [local-179](../evidence/734-local-handoff/local-tickets/local-179.md)、业务与工程切片 [local-174](../evidence/734-local-handoff/local-tickets/local-174.md)–[local-178](../evidence/734-local-handoff/local-tickets/local-178.md)、原生工具链跃迁 [local-180](../evidence/734-local-handoff/local-tickets/local-180.md)，已吸收合流原 [local-058](../evidence/734-local-handoff/local-tickets/local-058.md)）
