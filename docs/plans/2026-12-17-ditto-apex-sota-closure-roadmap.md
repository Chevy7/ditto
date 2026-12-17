# Ditto 冲刺个人量化业界顶尖（Apex SOTA Closure）总纲蓝图

- **日期**：2026-12-17
- **基线提交**：`origin/main@c5890a6aa`（含 PR #63–#67 工程封板、Data Lake v2、V15、`local-178` 与 Stage N4 增量）
- **状态**：Accepted（维护者 2026-12-17 明确授权四阶段全量实施及受控依赖/边界/迁移清单）
- **执行票据**：
  - Stage A1（P0 信任止血、PIT/数学封洞与运行时灾备）：[local-197](../evidence/734-local-handoff/local-tickets/local-197.md)
  - Stage A2（V15 像素级实装、图表/编辑器/表格重构与真实 React 视觉门）：[local-198](../evidence/734-local-handoff/local-tickets/local-198.md)
  - Stage A3（实盘最后一公里、冷启动闭环与 4K 高频多窗格）：[local-199](../evidence/734-local-handoff/local-tickets/local-199.md)
  - Stage A4（开放研究生态、可转债/GC001/期指对冲与肥尾风控/架构瘦身）：[local-200](../evidence/734-local-handoff/local-tickets/local-200.md)

## 1. 战略判断与四项已确认决策

基于四角色源码级全景评审（首席量化产品经理 · 首席量化系统架构师 · 专业个人量化研究员/投资者 · UI/UX 设计团队总监），维护者确认以下四项战略裁决：

1. **P0 信任止血绝对优先（`local-197`）**：清零 `origin/main@c5890a6aa` 残余的全部 PIT 漏洞、回测/实盘策略语义分裂、因子/CNE6/MVO/归因/统计算术失真、内存无界 OOM、SQLite N+1 连接风暴与每晚核心热备漏库。
2. **填平 V15 原型→React 实装鸿沟（`local-198`）**：拆开 4 级表面 Token 救活 35 个隐形二级按钮、统一精密圆角与 Geist Mono 600 排印、升级 `ChartCockpit` / CodeMirror 6 DSL IDE / `DittoTable` 5,000 股虚拟滚动、以 `.hairline-band` 像素级重构核心页面，并补齐真实 React 生产截图与 Token 工艺门禁。
3. **打通实盘最后一公里与大屏生产力（`local-199`）**：坚守不直连券商下单红线，补齐 QMT/PTrade/同花顺/东方财富指令篮子导出、券商持仓与资金快照差异对账、真二进制 `.xlsx`/`.xls` 交割单解析、`ditto setup` 冷启动与 26 表全量回补、`eltdx` 断流备源、全站 CRUD 闭环与 `ultra-compact` 26–28px / 2×2 多窗格联动图表网格。
4. **开放研究生态与多资产 SOTA 纵深（`local-200`）**：零重型 ML 后端依赖下，开放薄 `ditto.research` Python/Jupyter SDK + 外部 Alpha 信号表（Parquet/CSV）协议直连 Block 2 + SQLite 持久化自定义因子库；补齐多策略联合资金池 Track 2 轧差回测、可转债、GC001 逆回购生息、股指期货 Beta 中性对冲、CVaR/肥尾 VaR 与架构热路径瘦身。

## 2. 13 批次交付拓扑

| 阶段 | 票号 | 批次 | 核心交付 |
|---|---|---|---|
| **A1** | `local-197` | `A1A` | PIT 财报重述/申万历史行业/复权 fail-closed/`cn_bond_yield_10y`/QDII 遮罩/ID 分配/单日 ETF 流/26 表 bootstrap/`--years` 修复 |
| **A1** | `local-197` | `A1B` | 共享 `StrategyDecisionCore`、真沪深 300/宏观滤网、Wave 2 全链路 `adj_close`、Track 2 历史费率与过户费双收修复+配股接线、真 ETF T+1、Paper 去盘后前视 |
| **A1** | `local-197` | `A1C` | Factor Lab 接 `research_labels.py`+滚动 ICIR+真多期 tranche+NW t值、CNE6-Lite 国家因子+行业零和+正交+半衰期+收缩、MVO 尺度校准+暴露 CVaR/RP、Brinson 调仓日修复、Waterfall 精确 TWR+Paper `timing`+反事实 `early_exit`、WFA/CSCV/TCA 纠偏 |
| **A1** | `local-197` | `A1D` | `LakeHotCache` 字节 LRU、`EphemeralLiveStore` 日清、拆分波次/研究进程池+`max_tasks_per_child`、Docker `4G`、`StateControlStore` 日历内存缓存、`SQLitePool` 去 `SELECT 1`+`busy_timeout=15000`、Wave 3 三库核心热备+修哈希 TOCTOU |
| **A2** | `local-198` | `A2A` | 4 级表面梯度救活 35 二级按钮、统一 `2/3/4px` 圆角、Geist Mono 600 & 卸载 JetBrains Mono、`--font-mono` 映射、符号 `unicode-range`、统计热图单调性、分离 Manual/Warn 色、`?` 遮罩、顶栏全局账户切换器、修 1366 今日分屏挤压 |
| **A2** | `local-198` | `A2B` | `ChartCockpit` 增量保缩放+副图拖拽+在途 K 线过滤+VPOC 右通道+Retina PNG+对数/叠加/三件套画线；CodeMirror 6 懒加载重构 Factor IDE & Strategy Block 2；`DittoTable` 真行高虚拟滚动+展开保虚拟化+冻结列修色+流体高+列宽拖拽/多列排序 |
| **A2** | `local-198` | `A2C` | `.hairline-band`/`.num-currency` 对齐 V15 原型重构 `/`、`/instruments/$id`、`/portfolio/signals`、`/portfolio/review`、`/portfolio/accounts`；收敛 Settings 开发者工具；React 视觉回归测试 + Token 工艺门 |
| **A3** | `local-199` | `A3A` | 信号页 QMT/PTrade/同花顺/东方财富篮子导出；账户页券商持仓/资金快照对账与调账草稿；真二进制 `.xlsx`/`.xls` 多券商交割单解析 + GC001/可转债/新股分类 |
| **A3** | `local-199` | `A3B` | `ditto setup` 冷启动向导 + Tushare 积分探测 + `/system` 26 表回补进度；`eltdx` 断流实时报价降级；`StrategyPortfolio` 信号过滤与 Paper 绑定；消灭 3 处裸数字 ID；`InstrumentCapitalView` `QueryClock` + ETF 流；补齐全站 CRUD |
| **A3** | `local-199` | `A3C` | `ultra-compact`（26–28px）机构密度档；2×2 多周期/多标的联动图表网格（Group A/B 十字线同步）；宽屏阅读容器与全幅表格 |
| **A4** | `local-200` | `A4A` | 薄 `ditto.research` Python/Jupyter SDK + Web 面板导出；外部 Alpha 信号表（Parquet/CSV）协议接入 Block 2；SQLite 持久化自定义因子库 |
| **A4** | `local-200` | `A4B` | 多策略联合资金池 Track 2 真实净额轧差回测；可转债日线/双低/强赎分析；GC001 国债逆回购生息事件；股指期货 Beta 中性对冲回测 |
| **A4** | `local-200` | `A4C` | CVaR/ES + Cornish-Fisher/Student-t 肥尾 VaR + 因子拥挤度衰减预警；清理零消费生产 OTel 热路径；刷新 `PRODUCT.md`/`DESIGN.md` |
