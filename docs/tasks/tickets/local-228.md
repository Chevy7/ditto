# local-228 · Pre-`v0.1.0` 零兼容历史包袱全量清剿与全栈深模块接缝纯化：死代码/旧迁移机/影子兼容库拔除、三库单步基线压平、单轨 5 积木回测合流、`BacktestMarketPort` 依赖反转与 `application` 减重

- 本地 ID：`local-228`
- 状态：`done`（`Z1 → Z6` 全部六个原子批次已合入 `main@0c0ab13f9`：`Z1` PR #139 `da97b0040`、`Z2` PR #140 `72c6e7b26`、`Z3` PR #150 `68fb0f065`、`Z4` PR #153 `152804a80`、`Z5` PR #155 `8e73db4c3`、`Z6` PR #156 `0c0ab13f9`；本机 Mac mini `:8100` `releases/0c0ab13f9` 实盘切版、`G2` 47 条旧回测行归档清空与工作树/分支清理均已完成）
- 标签：`done`
- 负责人：已完成（2026-12-25）
- 父票：无（基于 2026-12-24 `main@ded12a526` 两轮全栈架构深度审核与零兼容历史包袱清点立项；按维护者“目前未对外使用、不考虑历史兼容、优先彻底清理历史包袱再做终局产品精修”指令，排入当前第一优先级 Frontier，先行于 [`local-227`](local-227.md) 执行）
- 权威规范：[领域词汇表](../../../CONTEXT.md) · [分层、模块化、命名与抽象层级规范](../../architecture/boundaries-and-abstraction-standards.md) · [全栈命名、Schema、API 与深模块规范](../../architecture/naming-schema-and-api-standards.md) · [架构快速参考](../../architecture/agent-context-pack.md) · [OpenAPI 契约指南](../../../contracts/AGENTS.md) · [ADR 0021](../../adr/0021-lean-two-tier-data-lake-and-quant-platform-simplification.md) · [ADR 0022](../../adr/0022-engineering-sealoff-single-package-pnpm-and-embedded-scheduler.md) · [ADR 0023](../../adr/0023-delivery-reliability-closure-and-merge-freeze-retirement.md) · [ADR 0024](../../adr/0024-five-domain-storage-layout-three-sqlite-and-metadata-retirement.md)
- 关联：`local-226`（A1–A5 已合入并完成本机 Mac mini `:8100` `899592918` 实盘切版核销） · [`local-227`](local-227.md)（下游终局产品可信度与 V15 视觉工艺收口票，待本票完成后在单轨纯净基线上启动 `C1 → C5`）
- Blocked by：无。维护者已于 2026-12-24 全部按推荐方案拍板确认 4 处公开测试接缝与 `G1–G3` 三项决策，**全票 `Z1 → Z2 → Z3 → Z4 → Z5 → Z6` 六个批次均已 100% 定稿（零未决灰区，`ready-for-agent`）**，可立即拉取独立 `codex/` 分支与隔离 worktree 按序推进。
- 创建于 2026-12-24，更新于 2026-12-25（`Z1 → Z6` 全量合入收官并完成常开 Mac mini `:8100` 实盘切版交接）。
- GitHub 同步：无

---

## Problem Statement

在 `ADR 0021–0024` 与 `local-211..226` 渐进式演进收口后，Ditto 已在常开 Mac mini `:8100` 实盘稳定运行五域存储（`workstation v8` / `reference v3` / `lake_catalog v2`）与 39 张正交 Parquet 黄金数据湖表。然而，为保障演进期间“不断服平滑过渡”而分段搭建的兼容脚手架、历史迁移机与影子兼容库尚未做零兼容终局拆除，同时核心编排层与回测数据接缝仍存在局部重心倒置，给后续 `local-227` 终局打磨与个人长期独立演进带来六项可量化的真实负担：

1. **逾 3 万行已失效过渡代码、死文件与三代离线迁移机仍驻留生产包**：
   - 全仓存在 **50 余个运行期完全不可达的生产源码文件**（含已退役 v1 字节级回放证明、违背“不连接券商下单”定位的旧券商网关录制层、无入口孤儿运维脚本、前端旧 DAG 策略节点描述与旧三套壳层布局、零消费 UI 原语及误置在生产源码树的测试夹具）和 **15 个残留空壳目录**（含 `strategy_v3`、`factor_engine`、`helpers/pit` 等）；
   - 生产源码内仍完整保留着面向历史已消亡数据布局（`metadata.sqlite`、26 表湖、27→34 表湖）的 **3 套一次性离线迁移状态机（约 7,630 行生产代码）** 及 3 个对应 CLI 迁移子命令，而当前实盘早已定型为 39 表黄金数据湖。

2. **三套 SQLite 每次建库仍顺序重放 `v1 → v8` 历史改名演化链，拖慢测试并留存 5 份旧版 Schema 副本**：
   - 每次在测试或空目录初始化 `workstation.sqlite` 时，系统仍从 `v1` 复数表与 `_v3` 表建起，顺序执行 `v5`（643 行 SQL）、注册 6 个临时 Python UDF 执行 `v6`（1,695 行 SQL 全库重建）、在 `v7` 对 41 张表执行复数转单数搬运并清理 5 张废弃 `trade_intents` / `execution_fills` 表，最后升至 `v8`；`reference.sqlite` 与 `lake_catalog.sqlite` 同样并存多份历史版本 `.sql` 文件。在零外部历史用户前提下，这套 3,590 行演进重放链已无任何业务价值。

3. **临时隔离池 `LegacyCompatDatabase`（`_legacy_pre219_compat.sqlite`）在后台维系着整套已退役的 v1 影子宇宙与双轨回测歧义**：
   - 组合根为隔离旧路由而挂载的 `runtime/_legacy_pre219_compat.sqlite` 仍在后台维持着 **4 套 ADR 0021 已明确退役的 v1 子系统**：① 零消费的 `broker_events` 存储；② 含 9 张 `derived_*` / `compiled_expression_cache` 表的 v1 因子预物化与编译缓存编排器（仅剩 `factor-materialize` CLI 调用）；③ **只写不读黑洞** `SQLiteDataLineage`（全仓零业务读取调用）与旧 `canonical/` 发布包校验命令；④ 挂在兼容库上的旧 v1 `StrategyCatalogService` + `StrategyPipeline` + `PublishedBacktestRuntime` + `BacktestRuntimeBuilder`；
   - 更严重的是，异步回测作业接口 `POST /api/v1/backtests/runs`（及 `GET /api/v1/backtests/historical-coverage`）仍走上述旧 v1 策略目录与构建器路径，而工作台 5 积木 `StrategySpec` 工作室走另一套 `track2_runner` 路径，形成近 5,000 行双轨回测装配重叠与概念分裂。

4. **跨栈残留多租户 SaaS 滚动升级协议、僵尸实验参数、过渡路由与可卸载的 `jinja2` 生产依赖**：
   - 单进程同源交付（`ditto serve`）下仍保留着面向多实例蓝绿滚动升级的 `cohort-compatibility-policy`（`previous` 队列自 2026-09 起永久为空）及 `.sha256` sidecar 机制；
   - 浏览器 `localStorage` 旧自选导入端点（`POST /api/v1/markets/watchlist/import-legacy`）、`DITTO_TRADING_SQLITE_PATH` 旧环境变量回退、贯穿 34 个后端文件与 7 个前端文件的 `allow_experimental_data` / `historical_reconstruction` 僵尸开关、HTTP 边界 `0..100 → 0..1` `pct_to_rate` 转换胶水、前端 `legacyFastApiIssues` 与 `@tanstack/react-table/legacy` 仍未清理；
   - 次级告警通道仅因保留一段零业务价值的旧 Jinja2 模板发送分支，迫使生产依赖树长期保留 `jinja2`（及其传递依赖 `MarkupSafe`）。

5. **核心架构分层存在局部重心倒置与依赖方向反转（第一轮首席架构评审核心发现）**：
   - `packages/application` 膨胀至 **9.38 万行**（占后端生产代码 26.8%，超过 6 个核心交易能力包总和）：宏观四象限（ERP 分位带、美联储净流动性、期指基差情绪）与 ETF 轮动计算直接写在 `application.queries` 查询门面内并绕过 `LakeQueryService` 直调底层分区读取器；交易纪律标签规则拆散在 `portfolio` 与 `application.queries` 两处手写；
   - 回测引擎包 `ditto_backtest` 内部直接承载了 **2,648 行物理数据湖读取器**、第三份重复的 ETF 类别别名字典与硬编码个股非 1 元面值（`601899` / `603993`），向上反向依赖 `ditto_data.provider`，并在包卫生门禁中保留了直连第三方 `loguru` 的破窗特批。

6. **演化版本后缀、供应商 `ts_code` 内部泄漏、前端查询工厂覆盖不均与五大质量门历史棘轮未归零**：
   - DI 方法名（`strategy_spec_v3_store`、`screener_v2_store`、`eod_signal_v3_store`）、冷启动断点与数据代际前缀（`bootstrap_v2_checkpoint.json`、`lake-v2:`）、冲刺文件名（`r3_*`、`r4_*`）、前端目录单复数（`features/backtest` vs 规范 `features/backtests`）及约 40 个非 Tushare 内部领域模块中的 `ts_code` 字段名尚未彻底净化；
   - `package_hygiene.py` 仍保留 5 组历史反回归白名单棘轮（含 21 个 `helpers/utils/common` 模糊命名模块），前端仍有约 42 处内联 `useQuery({...})` 未归拢至 `queryOptions()` 工厂，且部分业务适配层手写了与 `transport` 重复的响应格式防御代码及超 2,000 行的单文件大组件。

---

## Solution

立足**顶尖个人常开 Mac mini 本地优先量化工作站**定位与**零外部兼容包袱**窗口，严格遵循“**先做彻底减法清剿历史包袱（`Z1 → Z4`），再在瘦身后的纯净单轨代码上完成深模块接缝纯化（`Z5 → Z6`），全程严守个人量化反过度设计六不红线**”的总体策略，分 **6 个正交原子 PR 批次** 执行：

1. **批次 `Z1`（零引用死代码、孤儿脚本与空壳目录秒删）**：精确保护有意暴露的零 DI Python 研究门面（`ResearchClient`）与测试专用空运行时夹具，一次性删除全部运行期不可达的后端死模块（旧回放证明、旧券商网关录制层、无入口脚本与废弃叶模块）、前端不可达组件/旧布局/旧 DAG 描述文件、根级 v1 旧修复/物化基准脚本以及 15 个空目录，同步收敛 `tach.toml` 与测试夹具归属。
2. **批次 `Z2`（三代已完成离线迁移机退役与三套 SQLite 单步纯净基线压平）**：彻底移除 G5D 27→34 表架构迁移机、26→27 表湖 Schema 迁移机、`metadata.sqlite` 存储迁移机及 3 个迁移 CLI 命令；删除 `workstation`、`reference`、`lake_catalog` 的全部历史中间版本 `.sql` 与 `v1→v7` 改名重放 Python 胶水，各自压平为唯一无版本后缀的 `STRICT` 单数基线 Schema 文件，并对低于当前基线的未知旧库版本直接 fail-closed 报错。
3. **批次 `Z3`（单轨 5 积木异步回测合流与 `LegacyCompatDatabase` 影子 v1 宇宙整块拔除）**：将异步回测运行队列 `/api/v1/backtests/runs/*` 直接切至 `workstation.sqlite` 的 5 积木 `StrategySpec` 存储与统一 Track 2 执行内核，退役 `GET /api/v1/backtests/historical-coverage`；连根拔除 `LegacyCompatDatabase`（`_legacy_pre219_compat.sqlite`）及其维系的四大 v1 遗产——`broker_events` 存储、v1 `derived_*` 因子预物化与编译缓存栈（含 `factor-materialize` CLI）、只写不读的 `SQLiteDataLineage`（含 `verify-publications` CLI）以及旧 v1 `StrategyCatalogService` / `StrategyPipeline` / `BacktestRuntimeBuilder` 平行回测装配栈。
4. **批次 `Z4`（跨栈兼容垫片清退、单提交契约哈希直验、僵尸开关剥离、`jinja2` 卸载与零版本/`ticker` 正名）**：删除 `POST /api/v1/markets/watchlist/import-legacy`、`DITTO_TRADING_SQLITE_PATH` 回退、`allow_experimental_data` 与 `historical_reconstruction` 僵尸参数、HTTP 边界 `pct_to_rate` 单位折算胶水、前端 `legacyFastApiIssues` 与 `@tanstack/react-table/legacy`；用极简的单提交 `apiContractSha256` 精确匹配检查替代 `contracts/cohorts/compatibility-policy.*` 多队列滚动升级机制；移除旧 Jinja2 次级告警模板分支并从生产依赖卸载 `jinja2`（直接生产依赖 `25 → 24`）；全仓将非 Tushare 采集层的 `ts_code` 统一正名为 `ticker` 并加门禁封口，清除 DI/文件/代际中的 `_v2/_v3/r3_/r4_` 后缀，对齐前端 `features/backtests` 目录名。
5. **批次 `Z5`（后端深模块接缝纯化：`BacktestMarketPort` 依赖反转、主档面值/ETF 分类单源化与 `application` 领域计算下沉）**：将个股面值（`par_value`）迁入 `reference` 主档权威属性、将三处重复的 ETF 类别映射收敛为单一领域目录规则；在 `ditto_backtest` 定义消费者拥有的窄协议 `BacktestMarketPort` 并将物理湖适配实现迁出回测包，切断 `ditto_backtest -> ditto_data` 依赖；在 `ditto_kernel` 引入零依赖 `LoggerPort` 清零 `_DIRECT_LOGURU_ALLOWED`；将 `MarketsQueryFacade` 中的纯量化计算下沉至 `ditto_features.market_context`（消除查询层直调分区读取器），收敛单一 `TradeTagTaxonomy` 与 `ditto_kernel` 时间模块，补齐路由层禁直连数据服务门禁。
6. **批次 `Z6`（前端 `queryOptions` 全覆盖、冗余响应重验清理、重型组件深拆与五大质量门历史棘轮清零封板）**：将前端剩余内联 `useQuery` 100% 收敛至各业务域 `queryOptions()` 工厂，删除业务 API 适配层与 `transport` 重复的手写格式防御分支；在不改变任何 V15 界面行为与视觉像素的前提下，按职责拆解 `ChartCockpit`（生命周期/键盘导航/导出水印）等超千行重型模块；将剩余 21 个 `helpers/utils/common` 历史模块按领域职责正名归位，达成 **`package_hygiene.py` 五大历史白名单棘轮 100% 归零**，冻结 `tooling/` 功能边界并移交纯净基线至 `local-227`。

---

## User Stories

1. 作为独立维护 Ditto 的个人全栈量化开发者，我希望所有运行期不可达的死模块、废弃脚本与空壳目录被彻底清空，以便检索代码或让 AI 代理定位逻辑时永远不会被已废弃的回放证明、旧券商网关或空目录干扰。
2. 作为使用 Python/Jupyter 开展本地探索性因子与组合分析的研究者，我希望清理无用代码时完整保留零 DI 默认只读的 `ResearchClient` 研究门面，以便在进程外安全读取数据湖与工作站状态的能力不受任何影响。
3. 作为已完成本机 16 年 39 表数据湖与五域存储切版的维护者，我希望退役已完成历史使命的 26→27 表、27→34 表与 `metadata.sqlite` 三套离线迁移机及对应 CLI 命令，以便不再为早已不存在的旧磁盘格式背负近 8,000 行维护与测试负担。
4. 作为高频运行本地快速单测与集成测试的开发者，我希望 `workstation`、`reference` 与 `lake_catalog` 三套 SQLite 直接通过单一纯净的 `STRICT` 单数基线 Schema 一步建库，而不是重放 `v1 → v8` 历史建表与 41 表改名过程，以便测试启动更快、Schema 事实源一目了然。
5. 作为守护实盘资产安全的维护者，我希望压平 SQLite 历史迁移链后，现行本机 `workstation v8`、`reference v3`、`lake_catalog v2` 实盘库及每日 `core` 热备无需破坏性重导即可无缝打开，而任何意外挂载的低版本古董库文件都会立即 fail-closed 明确报错。
6. 作为在工作台发起异步回测并在回测记录页复核结果的量化研究者，我希望 `POST /api/v1/backtests/runs` 异步任务队列与策略工作室使用同一套基于 `workstation.sqlite` 5 积木 `StrategySpec` 与 `StrategyDecisionCore` 的 Track 2 回测内核，以便彻底消除两套回测装配链并存导致的行为分叉与认知混乱。
7. 作为拒绝隐性状态污染的架构师，我希望彻底拔除 `runtime/_legacy_pre219_compat.sqlite` 影子兼容库及其挂载的 `broker_events`、v1 `derived_*` 因子预物化、只写不读的 `SQLiteDataLineage` 与旧 `StrategyCatalogService`，以便系统中只存在五域架构定义的 3 套真实纯净 SQLite。
8. 作为使用内存 Polars 因子面板秒级验证多因子表达式的研究者，我希望彻底移除 ADR 0021 已废弃的 v1 因子预物化编排器、SQLite 表达式编译缓存表及 `factor-materialize` / `verify-publications` 旧命令，以便因子平面只保留单一、清晰的实时 AST 编译与面板评估路径。
9. 作为采用单进程同源交付（`ditto serve` 或单镜像容器）部署工作站的个人用户，我希望前后端契约一致性直接通过编译期与响应头的单提交 `apiContractSha256` 精确比对保障，而无需每次改接口都维护多租户滚动升级用的 `cohort-compatibility-policy` 与 `.sha256` sidecar。
10. 作为在全新零外部用户基线上迭代产品的开发者，我希望移除浏览器 `localStorage` 旧自选股导入接口（`/api/v1/markets/watchlist/import-legacy`）与 `DITTO_TRADING_SQLITE_PATH` 旧环境变量兼容分支，以便配置入口与 API 表面零历史补丁。
11. 作为严格遵守业务时间 PIT 纪律的量化研究者，我希望所有行情、财务、宏观与回测接口彻底剥离 `allow_experimental_data` 与 `historical_reconstruction` 两个前 ADR 0021 时代的僵尸布尔参数，以便“一切查询皆受 `QueryClock(as_of_date, phase)` 唯一约束”的铁律在接口签名上零歧义。
12. 作为追求最小供应链攻击面与极简依赖树的维护者，我希望移除无实际消费的旧 Jinja2 次级告警模板通道并从 `pyproject.toml` 卸载 `jinja2` 生产依赖，使后端直接生产依赖进一步缩减至 24 项以内且保持零 OSV 漏洞豁免。
13. 作为阅读跨层领域模型与 API 代码的开发者，我希望所有无量纲金融比率从领域计算层到 HTTP DTO 全链路原生保持 `0..1` 小数（`*_rate / *_ratio / *_weight`），从而彻底删除路由边界上的 `pct_to_rate` 与 `map_domain_payload` 0..100 折算垫片。
14. 作为要求领域通用语言高度纯净的架构师，我希望供应商专属字段名 `ts_code` 被机器门禁严格圈禁在 Tushare 数据源适配器目录内部，所有数据湖校验、组合账本、复盘归因、自选与查询视图统一使用规范字段名 `ticker`，以便未来扩展或替换数据源时领域层零供应商术语残留。
15. 作为维护跨栈命名规范的开发者，我希望清除 DI 提供者、冷启动断点文件、数据代际标识与源码文件名中残留的 `_v2`、`_v3`、`r3_`、`r4_` 等过程版本代号，并将前端回测业务域目录统一为与路由同构的复数 `features/backtests`。
16. 作为设计回测引擎边界的量化系统架构师，我希望 `ditto_backtest` 只聚焦事件仿真、向量化矩阵撮合与绩效统计，通过自身定义的窄协议 `BacktestMarketPort` 获取行情与公司行为输入，不再包含 2,600 余行物理数据湖读取代码，也不再反向依赖 `ditto_data`。
17. 作为核算 A 股分红送转与阶梯红利税的量化开发者，我希望紫金矿业（`0.1` 元）、洛阳钼业（`0.2` 元）等非 1 元股票面值作为证券主档（`reference.sqlite` `instrument`）的权威属性单源维护，而不是作为硬编码字典藏在回测数据加载器内部。
18. 作为同时在数据湖采集、市场全景 ETF 轮动与回测规则中使用 ETF 品类分类的开发者，我希望全栈只有一个权威的 ETF 类别归一系列函数与枚举，以便新增或调整跨境/债券/商品/宽基 ETF 分类规则时只需修改一处。
19. 作为守护包级纯净度与可测试性的架构师，我希望在 `ditto_kernel` 提供极简零依赖 `LoggerPort` 协议（默认空实现），由应用组合根向 `ditto_backtest` 注入结构化日志器，从而彻底删除 `package_hygiene` 中允许回测包直接导入第三方 `loguru` 的特例豁免。
20. 作为希望在因子研究与策略滤网中复用宏观与市场宽度指标的研究者，我希望宏观四象限（ERP 分位带、美联储净流动性、中美利差、期指贴水情绪）与 ETF 轮动动量计算作为零 I/O 纯 Polars 函数沉淀在 `ditto_features.market_context`，而 `MarketsQueryFacade` 仅经 `LakeQueryService(QueryClock)` 取数并组装读模型（绝不越层直调分区文件读取器）。
21. 作为通过主观结构标签（PA/ICT/威科夫）与违纪标签开展四腿执行 Alpha 复盘的交易者，我希望预设交易标签、违纪前缀与提前止盈/扛单分类规则收敛为单一权威的 `TradeTagTaxonomy` 领域对象，以便账本录入校验与复盘驾驶舱归因永远保持同一套标签语义。
22. 作为阅读 `ditto_kernel` 与 `ditto_portfolio` 核心抽象的开发者，我希望合并 `kernel` 中过浅的零散时间辅助文件（明确区分 PIT 查询时钟 `QueryClock` 与仿真步进时钟），并在 `portfolio` 顶层清晰界定“回测高速可变账户”与“实盘不可变单事件账本”的职责边界。
23. 作为维护前端服务端状态缓存的前端架构师，我希望全站所有业务域的数据获取 100% 统一通过 `features/<domain>/queries/*.ts` 的 `queryOptions()` 工厂声明，彻底清零散落在组件与自定义 Hook 内的 42 处内联 `useQuery({...})` 调用，以便跨日 `QueryClock` 切换与乐观更新具备唯一可控的缓存键事实源。
24. 作为编写前端业务域 API 适配层的开发者，我希望移除适配层中与同源后端 Pydantic 校验及 `src/api/transport.ts` 运行时操作契约重复的手写日期正则、区间顺序和旧版 FastAPI `loc/msg` 错误解析代码，并切掉 `@tanstack/react-table/legacy` 兼容导入，保持前端传输层精悍无冗余。
25. 作为维护复杂 K 线交互画布与组合工作台的前端开发者，我希望在不改变任何现有交互行为与像素表现的前提下，将超过 2,000 行的 `ChartCockpit` 按图表实例生命周期、键盘导航联动与导出水印渲染拆分为高内聚子模块，降低后续 `local-227` `C4` 画布精修的修改耦合度。
26. 作为用机器门禁守护长期代码质量的架构负责人，我希望将剩余 21 个历史豁免的 `helpers / utils / common` 模糊命名模块全部按真实业务职责正名归位，并将 `package_hygiene.py` 中的 **5 项历史反回归棘轮白名单全部清零**，同时将“禁止冲刺代号文件名”与“非 Tushare 目录禁用 `ts_code`”固化为硬门禁。
27. 作为坚持个人量化系统高研发信噪比的负责人，我希望在架构文档与门禁中明确冻结自研 `tooling/` 框架规模与“反过度设计六不原则”（不拆微服务/外部库、不做前端自由拼窗/连线 DAG、不搞多版本兼容队列、不抽单实现空接口、不将回测强塞进逐笔税务事件重放、不再膨胀自定义 Harness），以便后续所有精力 100% 聚焦量化策略与实盘复盘主业。
28. 作为准备启动 `local-227`（Pre-`v0.1.0` 产品可信度与 V15 视觉工艺终局收口）的实施代理，我希望在进入 `C1 → C5` 前获得一份已清退 3 万余行历史死代码、SQLite 已压平为单步纯净基线、回测已单轨合流至 5 积木内核的干净代码库，以便 `local-227` 的所有修复与 `v8 → v9` 演进一次到位、零废功。

---

## Implementation Decisions

### 1. 零引用死代码清剿与有意公开入口的精确边界（`Z1`）

- **可达性裁决准则**：
  - 凡从 `ditto_apps` 四大运行入口（HTTP 服务、CLI 命令树、嵌入式定时波次与子进程回测执行器）以及**已立项批准的进程外零 DI 研究门面 `ditto_application.research`（`ResearchClient` / `open_research_client` / `open_research_workspace`）**出发均不可达的生产模块，一律连同其孤立单测删除，绝不保留“也许以后有用”的僵尸代码；
  - 凡仅服务于集成测试环境搭建或基准探针、在生产运行期零调用的组合根辅助模块（如空运行时测试种子构建器、OPS 性能基准探针），迁入对应的 `tests/fixtures/` 或测试专属模块，移出生产 wheel 包与 `tach.toml` 生产模块图；
  - 彻底删除违背系统“不连接真实券商柜台下单”核心定位的旧券商网关协议、录制器与运行时包装模块；彻底删除 ADR 0020/0021 已放弃的“按本机历史字节原样重放证明”残余编解码模块；彻底删除前端旧可视化 DAG 节点描述文件、旧三套壳层 Layout、未消费的指示器/UI 原语组件、误置在生产 `src/` 目录下的测试 fixture 文件以及全仓 15 个真真空目录（保留承载权威路由清单 `route-manifest.json` 的 `apps/web/src/config/`）。
- **实例化验收规范（`spec-by-example` · 规则 E1）**：
  - **主实例**：在清剿后的工作区启动单进程工作站服务、执行 `ditto --help` 全部子命令枚举，并在进程外独立 Python 会话调用 `open_research_client(state_root)`（默认 `read_only=True`）查询 39 表数据湖与策略记录；服务 `/readyz` 返回 `200`、全部活跃 CLI 命令可用、`ResearchClient` 正常返回只读数据且不在空目录建库。
  - **相邻边界**：对比 `ditto_application.research`（保留：有明确进程外研究消费者与只读安全契约）与旧 `broker` 录制网关 / `_replay_proof` / 前端 `node-descriptors`（删除：无任何活跃入口或已被 ADR 明确否决）；导入已删除模块必须立即触发 `ModuleNotFoundError` / 编译期路径不存在错误，不得留空壳转发 shim。
  - **不变量**：`tach.toml` 声明的每一个 `[[modules]]` 均在磁盘存在真实非空源码且无未使用的 `depends_on` 边；前端 `route-manifest.json` 声明的全部权威路由构建产物 chunk 100% 可达且首屏 JS gzip 体积不增反降。

### 2. 三代离线迁移机退役与三套 SQLite 单步纯净基线压平（`Z2`）

- **离线迁移引擎全面退场**：
  - 移除面向已消亡历史布局的三套一次性离线迁移状态机及其 CLI 入口（`migrate-data-architecture` 27→34 表迁移机、`migrate-lake-schema` 26→27 表迁移机、`migrate-storage-v2` 旧 `metadata.sqlite`/`trading.sqlite` 迁移机），同时保留负责常开 Mac mini 生产发布预检、切版与回滚的 `deploy-macos` 服务。
- **三套 SQLite 历史 `user_version` 重放链压平契约**：
  - 删除 `workstation`、`reference`、`lake_catalog` 的全部历史中间版本 `.sql` 快照、旧执行域 `v1..v3` 兼容 DDL 及 Python 端 `v5 → v6 → v7` 跨表拷贝/UDF 转型/复数转单数重命名逻辑；
  - 每套数据库只保留**唯一一份无版本号后缀的权威单数化 `STRICT` Schema 文件**（`workstation_schema.sql` 52 表、`reference_schema.sql` 7 表含 `par_value` 扩展准备、`catalog_schema.sql` 6 表）；
  - 迁移器对每套数据库仅接受两种合法初始状态，其余中间古董版本一律 **fail-closed 拒绝启动**（不再静默猜测或分段升级）：
    ```python
    # 决策语义示意（单步基线直达契约）
    def ensure_baseline_schema(current_user_version: int, target_baseline_version: int) -> BaselineAction:
        if current_user_version == 0:
            # 全新空库或 :memory: 测试库：单事务一步执行权威 STRICT 单数 Schema 并烙印 target_baseline_version
            return "APPLY_PURE_BASELINE_DDL"
        if current_user_version == target_baseline_version:
            # 已处于现行权威版本的本机实盘库或 core 热备恢复库：零 DDL 变更直接就绪
            return "NOOP_READY"
        raise UnsupportedHistoricalSchemaVersionError(
            current_version=current_user_version,
            required_version=target_baseline_version,
        )
    ```
- **实例化验收规范（`spec-by-example` · 规则 E2）**：
  - **主实例**：在全新空目录（`user_version = 0`）初始化三套 SQLite，单事务一步建出 `workstation` 52 张、`reference` 7 张、`lake_catalog` 6 张共 **65 张 100% `STRICT` 单数表**（含全部 `WITHOUT ROWID` 与外键前导索引），全程注册 `0` 个临时迁移 UDF、执行 `0` 次 `DROP TABLE` / 表改名搬运，且与各领域包 `:memory:` 测试 Schema 100% 同构。
  - **相邻边界**：
    1. 打开本机现有实盘库或从 `local-226` 切版热备恢复的数据库（当前 `user_version` 为 `8 / 3 / 2`）：按已确认的 `G1` 裁决，单步基线直接沿用现行实盘版本号 `8 / 3 / 2`，直接命中 `NOOP_READY`，账本事件链哈希、主档 `instrument_id` 与水位 100% 原样可读；
    2. 构造一个 `user_version = 5`（或 `1..7` 任一历史中间态）的旧 `workstation.sqlite` 尝试启动服务：必须立即抛出明确的 `UnsupportedHistoricalSchemaVersionError` 并终止启动，绝不在旧表上混建新表或静默吞错。
  - **不变量**：三套数据库 `PRAGMA foreign_keys = ON`、`PRAGMA integrity_check = ok`、`workstation` 与 `reference` 可写连接 `PRAGMA synchronous = FULL (2)` 不变。

### 3. 单轨 5 积木异步回测合流与 `LegacyCompatDatabase` 影子 v1 宇宙拔除（`Z3`）

- **彻底终结 `LegacyCompatDatabase`（`_legacy_pre219_compat.sqlite`）与四大 v1 遗产**：
  - 删除 `WorkstationStorageProvider.legacy_compat_database` 及其 10 张旧表的 `_LEGACY_PRE219_COMPAT_DDL`，确保运行期在 `runtime/` 下永不再生成任何隐藏的第四个 SQLite 文件；
  - 整块删除挂在兼容库上的四套死亡/影子子系统：
    1. **旧 `broker_events` 存储与协议端口**；
    2. **v1 因子预物化与编译缓存全栈**（`DerivedMaterializationOrchestrator`、`DerivedCatalogService`、`derived_*` SQLite 读写器、`features.materialization` 物化计划层、仅服务预物化缓存的旧代码生成器以及 `ditto ops factor-materialize` CLI 命令）；
    3. **只写不读的 `ditto_data.lineage` SQLite 血缘库与 `canonical/` 旧发布包验证器**（含 `backtest_lineage`、`publication_verification` 与 `ditto ops verify-publications` CLI 命令；列级上游血缘唯一保留在 Parquet Arrow Field Metadata 与 AST 策略依赖解析器）；
    4. **旧 v1 策略目录与平行回测构建器**（`SQLiteStrategySpecReader/Writer`、`StrategyCatalogService`、`StrategyPipeline`、`PublishedStrategyRuntime`、`PublishedBacktestRuntime`、`BacktestRuntimeBuilder`、`FactorBridge`、`published_history`、`catalog_maturity` 以及 `GET /api/v1/backtests/historical-coverage` 端点）。
- **异步回测作业 `/api/v1/backtests/runs` 单轨切入 5 积木 `StrategySpec` 内核**：
  - `POST /api/v1/backtests/runs`（以及取消、重试、运行详情、净值序列、成交明细、基准与参与率查询）直接绑定 `workstation.sqlite` 中的权威 5 积木 `StrategySpecStorePort` 与统一 Track 2 事件驱动执行内核（共享 `StrategyDecisionCore`）；
  - 提交请求契约净化为纯 5 积木 + `QueryClock` 语义（移除旧 v1 的 `historical_reconstruction`、`allow_experimental_data`、`confirmed_window` 与旧参数路径覆盖字段），有界子进程池执行完成后将标准化报告、净值序列与成交记录原子持久化至 `workstation.sqlite` 的 `backtest_run` / `backtest_artifact`，与策略工作室的完整回测共享完全一致的底层执行与落盘产物模型（为下游 `local-227` `C1` 的四态分歧对比提供干净同构的单一数据源）。
- **实例化验收规范（`spec-by-example` · 规则 E3）**：
  - **主实例**：在工作台创建一个 5 积木 `StrategySpec`（如沪深 300 + 中证 500 宽基 ETF 动量轮动，`Draft` 或 `Active` 态），携带 `Idempotency-Key` 调用 `POST /api/v1/backtests/runs` 提交 `2024-01-02..2024-12-31` 异步回测；子进程完成后查询 `/api/v1/backtests/runs/{run_id}/report`、`/nav` 与 `/trades` 均返回完整 `0..1` 量纲序列，且结果净值与在策略工作室对同一 `StrategySpec`、同一区间、同一 `QueryClock` 及成本配置触发的完整 Track 2 回测 **逐日精确一致（误差 `0`）**；检查 `<state_root>/runtime/` 目录，不存在 `_legacy_pre219_compat.sqlite`。
  - **相邻边界**：
    1. 用不存在于 `workstation.sqlite` `strategy_spec` 表中的 `strategy_id` 调用 `POST /api/v1/backtests/runs`：返回 `404 NotFoundError`（明确 `SCREAMING_SNAKE_CASE` `error_code`），不再去任何旧种子兼容目录回退查找；
    2. 请求已移除的 `GET /api/v1/backtests/historical-coverage` 或执行已移除的 `ditto ops factor-materialize` / `verify-publications`：HTTP 返回 `404`、CLI 返回未知子命令非零退出码。
  - **不变量**：幂等键重放同一 `POST /api/v1/backtests/runs` 请求仅创建一条 `backtest_run` 记录并仅递增一次有效 DSR 试验去重记录（`strategy_trial_dedup`）。

### 4. 跨栈兼容垫片剥离、单提交契约校验、`jinja2` 卸载与零版本/`ticker` 正名（`Z4`）

- **单提交精确契约身份校验替代多队列 `cohort-compatibility-policy`**：
  - 删除 `contracts/cohorts/` 目录（`compatibility-policy.json` 及 `.sha256` sidecar）与 `contracts/openapi/approved-breaks.yaml`（零外部用户下不再维护破坏性变更豁免账本，`oasdiff` 仅用于 PR 差异审阅提示，契约权威一致性由“FastAPI 无副作用快照 == `contracts/openapi/v1.json` == 前端生成 `schema.d.ts` + `operation-contracts.ts` 零 diff”硬门禁锁死）；
  - 前端构建注入与运行期握手简化为极简的 `{ gitSha, productVersion, apiContractVersion: "v1", apiContractSha256 }` 单身份精确比对：当浏览器长开旧标签页收到的后端契约摘要与自身构建摘要不一致时，在顶栏给出明确“工作台版本已更新，请刷新页面以同步最新接口契约”提示，移除全部多队列 `previous` 兼容协商代码。
- **跨栈历史开关、过渡端点、旧依赖与边界折算胶水一次性拔除**：
  - 删除 `POST /api/v1/markets/watchlist/import-legacy` 前后端代码；按已确认的 `G3` 裁决删除 `/settings` 旧书签重定向路由文件，并将其在 `route-manifest.json` 中从 `allowedNonProductRoutes` 移入 `retiredRoutes`（17 条权威 `productRoutes` 保持 100% 不变）；删除 `DITTO_TRADING_SQLITE_PATH` 环境变量兼容读取；
  - 从全部后端查询/命令/流程签名、OpenAPI Schema 及前端请求适配中彻底移除 `allow_experimental_data` 与 `historical_reconstruction` 参数；
  - 移除告警服务中的旧 Jinja2 次级模板发送方法及平台层 Jinja2 模板渲染模块，从根 `pyproject.toml` 与 `uv.lock` **彻底卸载 `jinja2`（及不再被其他生产包依赖的 `MarkupSafe`）**；
  - 将内部领域对象残余的 `0..100` 百分比字段原生统一为 `0..1` `*_rate / *_ratio`，删除 HTTP 路由层的 `unit_normalization`（`pct_to_rate` / `map_domain_payload` 字段改名折算垫片）；
  - 前端传输层删除 `legacyFastApiIssues`（仅消费统一的 RFC 9457 `errors: [{ pointer, code, detail }]`），`DittoTable` 切回 `@tanstack/react-table` 标准现代入口（移除 `/legacy` 子路径导入）。
- **零版本后缀与供应商 `ts_code` 物理隔离铁律**：
  - 将非 `packages/data/src/ditto_data/sources/tushare/` 目录下的全部内部领域模型、账本事件（注意：对已落盘 `ledger_event.payload_json` 的读取解析做只读兼容键映射 `ticker = raw.get("ticker") or raw.get("ts_code")` 或确认实盘账本事件数为 `0` 后直接切净，不改变已有事件 `event_hash` 字节完整性）、复盘输入、自选视图、数据湖分红/涨跌停/DQ 报告中的 `ts_code` 属性统一正名为 `ticker`，并在 `package_hygiene.py` 新增 AST 规则：**禁止 `sources/tushare` 以外的任何模块定义名为 `ts_code` 的类属性、函数参数或字典字面量业务键**；
  - 清除 DI 提供者方法名（`strategy_spec_store`、`screener_store`、`eod_signal_store`）、冷启动断点文件名（`bootstrap_checkpoint.json`）、数据代际字符串前缀（`lake:{dataset}:gen-{N}`）与 Python 源码文件名（去除 `r3_`、`r4_` 前缀，并在 `package_hygiene.py` 启用与前端同标准的冲刺代号文件名封禁）中的历史版本印记；前端业务域目录 `src/features/backtest` 重命名为复数 `src/features/backtests`。
- **实例化验收规范（`spec-by-example` · 规则 E4）**：
  - **主实例**：调用 `GET /api/v1/instruments/{id}/chart`、`GET /api/v1/instruments/{id}/fundamentals`、`POST /api/v1/backtests/runs` 等接口，请求参数中仅含业务身份与 `QueryClock(as_of_date, phase)`，响应 `APIResponse.read_semantics` 清晰标注读取口径，全程零 `allow_experimental_data` / `historical_reconstruction` 字段；运行 `uv tree --no-dev`，输出中不含 `jinja2` 且直接生产依赖数 `<= 24`。
  - **相邻边界**：
    1. 在 `ditto_data/sources/tushare/` 适配器内映射上游 API 的 `"ts_code"` 字段：`package_hygiene` 通过；在 `ditto_portfolio`、`ditto_application` 或 `ditto_apps` 新增任意含 `ts_code` 参数/字段的类或函数：`package_hygiene` 立即以非零退出码拦截并报告精确文件行号；
    2. 前端构建的 `apiContractSha256` 与后端 `/api/v1/system/status` 返回摘要一致时静默正常挂载；不一致时确定性触发版本失配提示，不读取任何外部 `compatibility-policy.json`。
  - **不变量**：全栈金融比率 `0..1` 量纲、RFC 9457 `422` 字段指针明细、`X-Request-ID` / `X-Trace-ID` 响应头与 `task check-contract` 零 diff 硬门禁 100% 保持成立。

### 5. 后端深模块接缝纯化：`BacktestMarketPort` 依赖反转与 `application` 领域计算下沉（`Z5`）

- **翻转回测数据接缝并消除三处重复的证券/ETF 领域规则**：
  - **证券面值主档化**：在 `reference.sqlite` 的 `instrument` 主表（及 `InstrumentMasterRow` 只读契约）中承载权威 `par_value: float = 1.0` 属性（主档种子与采集器为紫金矿业 `601899.SH` 写入 `0.1`、洛阳钼业 `603993.SH` 写入 `0.2`，其余默认 `1.0`），彻底删除回测包内的硬编码个股面值表；
  - **ETF 品类分类单源化**：将散落在数据湖规则、回测加载器与市场全景查询门面三处的 ETF 类别别名/归并字典统一收敛为单一权威的 ETF 品类分类纯函数与强类型枚举（区分交易微观规则类别与市场看板展示分组均由同一权威源派生）；
  - **消费者拥有 `BacktestMarketPort`（DIP 落地）**：在 `ditto_backtest` 定义消费者所需的最小只读市场与公司行为输入协议 `BacktestMarketPort`（以及值对象入参/出参），将 2,600 余行物理数据湖加载适配器迁至数据适配侧（`ditto_data` 或 `ditto_application` 基础设施适配层），从 `tach.toml` 中彻底移除 `ditto_backtest` 对 `ditto_data.*` 的依赖边；
  - **零依赖 `LoggerPort` 清零裸 `loguru` 特批**：在 `ditto_kernel` 定义极简 `LoggerPort` `Protocol` 及默认 `NoOpLogger`，由外层向 `ditto_backtest` 注入结构化日志实现，彻底清空 `package_hygiene.py` 中的 `_DIRECT_LOGURU_ALLOWED` 白名单。
- **`packages/application` 减重与领域规则归位**：
  - 将 `MarketsQueryFacade` 中关于宏观四象限（沪深 300 ERP 历史分位带、美联储净流动性序列、中美利差、四大期指贴水情绪）与 ETF 轮动（多周期动量、斜率 $R^2$、波动率、份额资金流）的纯 Polars/数值计算全部下沉至 `ditto_features.market_context`（零 I/O 纯函数模块）；`MarketsQueryFacade` 严格只通过 `LakeQueryService(QueryClock)` 读取所需列并组装视图 DTO，**彻底移除 `MarketsQueryFacade` 对底层 `LakePartitionReader` 的越层直接导入**；
  - 将拆散在 `ditto_portfolio` 与 `ditto_application.queries.review_cockpit` 中的预设结构标签、违纪标签前缀与提前止盈/扛单集合合并为单一权威的 `TradeTagTaxonomy`（置于 `ditto_kernel` 或 `ditto_portfolio` 公开接口），供账本事件校验与 `ditto_analysis.review_cockpit` 同源消费；
  - 合并 `ditto_kernel` 中过浅的零散时间辅助文件（保留权威 `QueryClock` 与仿真步进 `Clock` / `Synchronizer`，消除 10–30 行的纯转发薄文件），并在 `tach.toml` 锁死 `ditto_apps.api.routes` 禁止越过 `ditto_application` 直接依赖 `ditto_data.services` 或物理存储层。
- **实例化验收规范（`spec-by-example` · 规则 E5）**：
  - **主实例**：构造无需任何磁盘 Parquet 文件、仅提供内存 Fake `BacktestMarketPort` 的纯单元测试，直接驱动 `ditto_backtest` 完成含分红送转（含 `par_value = 0.1` 的股票送红股）、停复牌与涨跌停的完整 Track 2 回测并产出精确净值与审计快照；同时通过真实数据湖适配器跑通同一策略区间，结果与重构前基线 100% 一致。
  - **相邻边界**：在 `ditto_backtest` 任一源码文件尝试写入 `import ditto_data` 或 `import loguru`，或在 `ditto_apps/api/routes/` 尝试写入 `import ditto_data`：`task arch-check`（`tach_check` + `package_hygiene`）必须立即报错阻断。
  - **不变量**：`QueryClock(D, PRE_OPEN)` 与 `QueryClock(D, POST_CLOSE)` 下的市场全景宏观四象限、ETF 轮动指标及复盘四腿执行 Alpha 瀑布数值与重构前逐项保持一致（未来哨兵测试 100% 通过）。

### 6. 前端 `queryOptions` 统一、重型模块深拆与五大质量门棘轮清零封板（`Z6`）

- **前端查询层、传输适配层与重型组件内聚化**：
  - 将 `apps/web/src/features/**` 中剩余约 42 处内联 `useQuery({ ... })` 全部收敛至所属业务域 `features/<domain>/queries/*.ts` 的 `queryOptions()` 工厂，并增加 `frontend_gates.mjs` 静态规则：**禁止在 `features/*/queries/` 与测试文件之外直接调用裸 `useQuery({ queryKey: ... })` 内联字面量配置**（组件与业务 Hook 统一消费 `useQuery(xxxQueryOptions(...))`）；
  - 清理各业务域 `api/*.ts` 中与同源后端 Pydantic Schema 及 `src/api/transport.ts` 运行时契约校验重复的手写 ISO 日期/ID 正则重验分支，保留纯粹的请求参数映射与必要的领域 ViewModel 转换；
  - 在**零视觉与交互行为变更**前提下，将 `ChartCockpit`（2,128 行）按正交职责拆分为独立内部子模块（图表实例与多窗格生命周期管理、键盘缩放平移与跨图十字线联动、PNG/CSV 完整 PIT 水印导出渲染器），使主组件回到 `< 500` 行的高可读尺度；为体量最大的组合域建立清晰的内部子域目录边界（`accounts` / `signals` / `risk` / `reviews`），但保持外部路由 URL 与公共 Barrel 契约稳定，不干扰下游 `local-227` 的视觉与交互改造。
- **`package_hygiene.py` 五大历史豁免棘轮 100% 清零与个人量化反过度设计封板**：
  - 将 `_LEGACY_VAGUE_HELPER_MODULES` 仅存的 21 个 `helpers / utils / common` 文件全部按具体业务职责重命名归位（例如 `ticker_utils` → 规范代码格式化模块、`timezone_utils` → 上海市场时区模块、`aimd_limiter` / `rate_limiter` / `pagination` 迁入 `tushare/transport/`、`models/common.py` → `models/envelope.py` 等）；
  - 修正 2 个历史路由错误抛法文件（`_LEGACY_BUSINESS_ERROR_ROUTES`），连同已在 `Z2–Z5` 清空的 `_LEGACY_NON_DITTO_EXCEPTIONS`、`_LEGACY_VERSIONED_MODULES`、`_DIRECT_LOGURU_ALLOWED`，**删除 `package_hygiene.py` 中全部 5 个 `_LEGACY_*` 白名单常量，将所有豁免棘轮永久升级为零容忍硬门禁**；
  - 在工程治理规范中正式写入** `tooling/` 功能冻结准则**与**个人量化工作站反过度设计六不红线**。
- **实例化验收规范（`spec-by-example` · 规则 E6）**：
  - **主实例**：执行 `task arch-check` 与 `task web-architecture`（`pnpm --dir apps/web run arch:check`），Python 与 Web 全部静态边界、命名卫生、零裸色令牌、Barrel Wire-DTO 封口与 `queryOptions` 工厂门禁在**零历史白名单豁免**状态下 100% 绿灯通过；全站权威路由 Playwright 系统 E2E 与 `ChartCockpit` 交互/导出单测 100% 通过。
  - **相邻边界**：在任意 Python 包新建 `utils.py` / `helpers.py` / `common.py` 或 `*_v2.py`，或在前端组件内手写裸 `useQuery({ queryKey: ['...'], queryFn: ... })`：静态架构门禁立即报错拦截。
  - **不变量**：Web 生产构建首屏核心 JS gzip 保持 `< 300.00 KiB` 预算红线以内，四向主题 WCAG 2.2 AA 令牌对比度与 `dependency-cruiser` 零业务 feature 互调边保持 100% 不变。

---

### 已确认的关键决策记录（2026-12-24 维护者全按推荐裁决，零未决灰区）

| 编号 | 适用批次 | 已确认裁决内容 |
| --- | :---: | --- |
| **`G1`** | `Z2` | **压平后三库单步基线直接沿用现行实盘 `PRAGMA user_version`（`workstation = 8`、`reference = 3`、`lake_catalog = 2`）**：全新空库与 `:memory:` 测试库 `0 → 8/3/2` 单事务一步建表；本机 `:8100` 现行实盘库与已落盘 `ditto-core-*` 热备零改动无缝直连；`1..7` / `1..2` / `1` 等历史中间态直接 fail-closed 抛 `UnsupportedHistoricalSchemaVersionError` 阻断启动，亦不影响下游 `local-227` `C2` 继续按 `v8 → v9` 演进。 |
| **`G2`** | `Z3` | **实盘切版时一次性清空本机 `workstation.sqlite` 存量 47 条前 5 积木时代的无净值产物旧开发测试 `backtest_run` / `backtest_artifact` 僵尸行**（与 `local-225 H2` 归零开发期试验计数同口径，让实盘工作站零历史脏数据起步；下游 `local-227` `C1` 的 `report_availability` 缺失产物防御统一通过确定性集成测试夹具验证）。 |
| **`G3`** | `Z4` | **彻底删除 `/settings` 旧书签跳转路由**：移除前端 `routes/settings.tsx`，并在 `route-manifest.json` 中将 `"/settings"` 从 `allowedNonProductRoutes` 移入 `retiredRoutes`（由于 `/settings` 原本就不在 17 条 `productRoutes` 内，删除后既彻底清除历史痕迹，又使 17 条权威产品路由与 `local-227` 的 68 屏验收基数保持 100% 不变）。 |

---

## Testing Decisions

- **好测试的标准**：只通过模块的**最高公开接缝（Public Seam）**验证可观察的外部行为、边界拒绝语义与数据不变量（如 HTTP 响应、CLI 退出码与 JSON 回执、SQLite 落盘表结构与完整性、进程外 `ResearchClient` 只读查询、回测净值一致性、静态架构门禁对违规代码的精准拦截），绝不编写绑死内部私有辅助函数名或照抄实现字典的脆弱白盒测试；随死代码与旧 v1 子系统退役的孤立单测同步彻底删除，保持测试套件高信噪比。
- **统一收敛至 4 处既有最高层验证接缝（零新增测试框架）**：
  1. **全栈静态架构、依赖图与命名卫生机器门禁接缝（`task arch-check` + `task web-architecture` + `task harness-check`）**：
     - 验证 `tach.toml` 模块精确依赖、显式公开接口与文件级 Tarjan SCC 零循环（特别是切断 `ditto_backtest -> ditto_data` 及锁死 `ditto_apps.api.routes` 禁直连数据服务）；
     - 验证 `package_hygiene.py` 在 **5 大历史白名单棘轮全部清零** 状态下通过，并对新增的“非 Tushare 目录禁用 `ts_code`”、“Python 禁用冲刺代号文件名”编写正反例单测；
     - 验证前端 `dependency-cruiser` 零业务 feature 互调豁免、`frontend_gates.mjs` 零裸色/零 Barrel Wire-DTO 泄漏/零组件内联裸 `useQuery({...})` 规则生效。
  2. **三套 SQLite 基线建库、失败阻断与热备恢复集成接缝**：
     - 在隔离临时目录验证全新空库（`user_version = 0`）单步创建 65 张 `STRICT` 单数表、外键前导索引与 `:memory:` 测试 Schema 100% 同构；
     - 验证已处于当前基线版本的数据库零变更秒开、中间古董版本 `user_version` fail-closed 报错拒绝、以及 `WorkstationBackupService` `core` 热备归档恢复与 `ditto data doctor` 39/39 表健康检查全绿；验证 `<state_root>/runtime/` 下绝不生成 `_legacy_pre219_compat.sqlite`。
  3. **后端 ASGI `/api/v1` + OpenAPI 契约管道 + `QueryClock` PIT 哨兵接缝（`task check-contract` + `task pit`）**：
     - 验证 5 积木 `StrategySpec` 经 `POST /api/v1/backtests/runs` 异步子进程执行与策略工作室同步 Track 2 回测产出逐日一致的净值、成交与费用（含 `par_value = 0.1` 标的送红股与 ETF 免印花税场景）；
     - 验证下沉至 `ditto_features.market_context` 后的宏观四象限、ETF 轮动及统一 `TradeTagTaxonomy` 后的四腿执行 Alpha 瀑布在 `PRE_OPEN` / `POST_CLOSE` 双时相与未来数据哨兵下的严格 PIT 不变性；
     - 验证 OpenAPI 快照导出、Redocly lint、前端 `schema.d.ts` + `operation-contracts.ts` 生成零 diff，以及单提交 `apiContractSha256` 精确匹配与失配告警行为。
  4. **前端 Vitest + 根级 Playwright 单进程生产制品全路由系统 E2E 接缝（`task web-static-check` + `task web-test` + `task web-build` + `task test-system`）**：
     - 验证全部 `queryOptions()` 工厂切换后跨页面取数、跨日 `QueryClock` 缓存失效、`ChartCockpit` 模块拆分后的多图联动/键盘缩放/PNG+CSV 水印导出，以及单进程 `ditto serve` 托管静态生产制品的全权威路由真实端到端旅程与构建体积预算（`< 300 KiB` gzip）100% 通过。
- **先例参考**：复用仓库现有的 `tooling/quality/tests/` 架构卫生单测、`apps/backend/tests/integration/storage/` 三库 `STRICT` 与备份恢复集成测试、`packages/backtest/tests/` 与 `packages/application/tests/` PIT 哨兵套件、`apps/web/src/api/transport.test.ts` 契约传输单测及根级 `tests/system/` Playwright 全栈套件。

---

## Out of Scope

- **严守个人量化工作站“反过度设计六不红线”**：
  1. 不拆分微服务，不引入 Postgres、ClickHouse、Redis、Kafka、Celery 等任何外部数据库或消息中间件；
  2. 不在前端引入微前端、Node BFF、GoldenLayout 自由拼窗或可视化连线 DAG 策略画布；
  3. 不保留或新建任何面向多租户滚动升级的多版本队列兼容协商机制；
  4. 不为无双实现的稳定内部模块预先抽取空泛的假想接口层（One-Adapter Hypothetical Seam）；
  5. **不将 Track 2 回测引擎的高速可变内存模拟账户强行合并进 `Manual` 实盘逐笔事件溯源 + FIFO 持股期限红利税重放模型**（保留回测 `<20s` 矩阵/快速事件仿真与实盘账本精确到分税务守恒的刻意职责分离，仅澄清模块命名边界）；
  6. **不扩张 `tooling/` 自研 Agent Harness 框架规模**（除在既有 `package_hygiene.py` / `frontend_gates.mjs` 内增补几十行命名与 `queryOptions` 静态断言并删去旧白名单外，严格冻结 `tooling/` 功能范围）。
- **不抢跑 `local-227` 的业务口径修正与 V15 界面视觉重排**：本票严格保持现行有效产品的业务行为与 V15 视觉布局不变（纯减法清剿与等行为架构纯化）；零现金试算口径、独立基准月度市场状态、`workstation v8 → v9` 动态验证分母、`DecisionContext` 跨页焦点续接、Day-0 建账向导及“3+1”工作台首屏字阶/几何改造全部留归本票完成后的 [`local-227`](local-227.md)（`C1 → C5`）在干净基线上执行。
- **零新增第三方生产依赖**：全程严禁新增任何 Python 或 Web 生产依赖（仅做减法卸载 `jinja2`）。

---

## Further Notes

### 1. 六批次原子 PR 详细执行计划（`Z1 → Z2 → Z3 → Z4 → Z5 → Z6`）

所有批次均在独立 `codex/` 分支与隔离 worktree 中串行推进；涉及 `contracts/` 或生成物的批次（`Z3`、`Z4`）按仓库规范获取 integrator 单写 lease，在同一 PR 内原子提交后端、OpenAPI 快照、前端生成类型与消费者修改，并通过三轴审查（Spec / Standards / Correctness）与远端 `CI gate` + `Deep CI gate` 后由维护者合并。

| 批次 | 阶段定位 | 核心交付物与有序实施步骤 | 必跑验证阶梯与量化退场门（Exit Criteria） |
| --- | :---: | --- | --- |
| **`Z1`** | **Phase 1 · 零兼容清剿**（立即可启动） | **零引用死文件、孤儿脚本与空目录秒删（预计净减 `~7,000+` 生产 LOC）**：<br>① 保留并验证 `ditto_application.research`（`ResearchClient`），将仅测试消费的空运行时/性能探针迁入 `tests/`；<br>② 删除后端不可达死模块（旧回放证明编解码、旧 `broker` 网关录制/运行时、无入口 `ditto_apps/scripts/*`、`close_events` 及各包死叶文件）及对应孤立单测，同步修剪 `tach.toml`；<br>③ 删除前端 26 个不可达生产文件（`node-descriptors.ts`、3 套旧 Layout、`components/indicator/*`、未消费 UI 原语、生产目录内的 fixture/`market-contract.ts` 与死内部 Barrel）；<br>④ 删除 `scripts/ops/` 与 `scripts/benchmarks/` 中面向 v1 旧分区/物化层的 3 个过时脚本，清除全仓 15 个真空壳目录。 | `task arch-check`、`task web-static-check`、`task web-test`、`task verify-push`。<br>**退场门**：静态可达性复扫 0 死文件、0 真空目录；`ResearchClient` 只读单测通过；全量受影响快车道 + PIT 全绿。 |
| **`Z2`** | **Phase 1 · 零兼容清剿**（`Z1` 合入后） | **三代离线迁移机退役与三套 SQLite 单步基线压平（预计净减 `~11,200+` 生产/SQL LOC）**：<br>① 删除 `processes/maintenance/` 下 G5D 27→34 表迁移机 7 个模块（保留 `macos_deploy.py`）、`data/ingestion/schema_migration.py` 26→27 表迁移机、`apps/registry/storage_migration_v2.py` 及 `ops.py` 对应 3 个迁移 CLI 命令与旧迁移测试；<br>② 删除 `workstation_v5/v6_schema.sql`、`_legacy_v1_v3_ddl.py`、`reference` 与 `catalog` 旧版 `.sql` 及 `workstation_storage.py` 中 `v1→v7` 跨表搬运代码；<br>③ 收敛为 `workstation_schema.sql`（52 表，`user_version = 8`）、`reference_schema.sql`（7 表，`user_version = 3`）、`catalog_schema.sql`（6 表，`user_version = 2`）三份唯一无版本后缀 `STRICT` 基线，落地空库 `0 → 8/3/2` 单步直达与古董版本 fail-closed 守卫。 | `task arch-check`、`task verify-push -- --full`。<br>**退场门**：空库一步建齐 65 张 `STRICT` 单数表且与 `:memory:` Schema 100% 同构；低版本旧库启动明确报错阻断；`core` 热备恢复与 `ditto data doctor` 全绿。 |
| **`Z3`** | **Phase 1 · 零兼容清剿**（`Z2` 合入后） | **单轨 5 积木异步回测合流与 `LegacyCompatDatabase` 影子 v1 宇宙拔除（预计净减 `~11,000–13,500` 生产 LOC）**：<br>① 将 `/api/v1/backtests/runs/*` 异步作业命令、查询与子进程执行器切换至 `workstation.sqlite` 的 5 积木 `StrategySpecStorePort` + 统一 Track 2 执行内核，移除 `GET /api/v1/backtests/historical-coverage`（切版时按 `G2` 清空本机 47 条前 5 积木旧开发测试 `backtest_run` 僵尸行）；<br>② 删除 `LegacyCompatDatabase` 与 `_LEGACY_PRE219_COMPAT_DDL`；<br>③ 整块拆除 `broker_events`、v1 `derived_*` 因子预物化与编译缓存全栈（含 `factor-materialize` CLI）、只写不读 `ditto_data.lineage`（含 `verify-publications` CLI）、旧 `StrategyCatalogService` / `StrategyPipeline` / `BacktestRuntimeBuilder` / `FactorBridge`；<br>④ 同步重导出 OpenAPI 快照并精简前端 `backtest-create-form` 与 `backtests` API 适配层。 | `task check-contract`、`task pit`、`task verify-push -- --full`。<br>**退场门**：`<state_root>/runtime/` 零 `_legacy_pre219_compat.sqlite`；异步 `/backtests/runs` 与策略工作室 Track 2 同参净值逐日 `0` 偏差；Playwright 回测旅程全绿。 |
| **`Z4`** | **Phase 1 · 零兼容清剿收官**（`Z3` 合入后） | **跨栈兼容垫片清退、单提交契约直验、卸载 `jinja2` 与零版本/`ticker` 正名（预计净减 `~1,800` LOC + 减 1 生产依赖）**：<br>① 删除 `/api/v1/markets/watchlist/import-legacy`、前端 `/settings` 旧书签重定向路由（移入 `route-manifest.json` `retiredRoutes`，17 条权威产品路由不变）、`DITTO_TRADING_SQLITE_PATH`、全链路 `allow_experimental_data` 与 `historical_reconstruction` 参数、路由层 `unit_normalization` `0..100` 折算胶水、前端 `legacyFastApiIssues` 与 `@tanstack/react-table/legacy`；<br>② 移除 `contracts/cohorts/*` 与 `approved-breaks.yaml`，落地前后端单提交 `apiContractSha256` 精确匹配检查；<br>③ 移除旧 Jinja2 次级告警模板分支并从 `pyproject.toml` / `uv.lock` 卸载 `jinja2`；<br>④ 非 Tushare 目录 `ts_code` 全量正名为 `ticker` 并加 AST 封禁门禁；清除 DI `_v2/_v3`、`bootstrap_v2_checkpoint`、`lake-v2:`、`r3_/r4_` 文件名前缀；`ops.py` 切回 39 表 `C0` 权威集并淘汰旧 `Dataset` 枚举；前端 `features/backtest` 重命名为 `features/backtests`。 | `task check-contract`、`task pit`、`task verify-push -- --full`。<br>**退场门**：`uv.lock` 零 `jinja2` 且直接生产依赖 `<= 24`；非 Tushare 生产源码 `ts_code` 零命中；OpenAPI 与前端生成类型零 diff、零僵尸端点。 |
| **`Z5`** | **Phase 2 · 架构深模块纯化** | **后端 `BacktestMarketPort` 依赖反转、主档面值/ETF 分类单源化与 `application` 领域计算下沉**：<br>① `reference` 主档承载权威 `par_value`（紫金 `0.1` / 洛钼 `0.2`），三处 ETF 品类映射合一；<br>② `ditto_backtest` 定义消费者窄协议 `BacktestMarketPort`，迁出 2,648 行湖加载实现，在 `tach.toml` 切断 `ditto_backtest -> ditto_data`；<br>③ `ditto_kernel` 新增零依赖 `LoggerPort`，清空 `_DIRECT_LOGURU_ALLOWED`；<br>④ `MarketsQueryFacade` 宏观四象限与 ETF 轮动纯计算下沉至 `ditto_features.market_context`（切断对 `LakePartitionReader` 直调），统一 `TradeTagTaxonomy`，合并 `kernel` 薄时间文件，锁死路由层禁直连数据服务门禁。 | `task arch-check`、`task pit`、`task verify-push -- --full`。<br>**退场门**：`ditto_backtest` 零 `ditto_data` / `loguru` 导入且纯内存 Fake Port 回测单测通过；宏观/ETF/四腿复盘结果与重构前逐项零漂移。 |
| **`Z6`** | **Phase 2 · 前端纯化与棘轮归零封板** | **前端 `queryOptions` 100% 统一、`ChartCockpit` 深拆、五大质量门棘轮清零与 Mac mini 切版移交**：<br>① 剩余 ~42 处内联 `useQuery` 全部收敛至 `features/*/queries/*.ts` `queryOptions()` 工厂并加 `frontend_gates.mjs` 防回潮规则；清理业务适配层重复格式重验；<br>② 零行为变更拆分 `ChartCockpit`（生命周期/键盘联动/水印导出）与组合域内部子目录；<br>③ 正名归位剩余 21 个 `helpers/utils/common` 模块与 2 个旧错误路由，**将 `package_hygiene.py` 全部 5 项 `_LEGACY_*` 棘轮白名单清零删除**；<br>④ 更新架构规范冻结 `tooling/` 边界，执行本机 Mac mini `:8100` `deploy-macos` 预检与切版验真，正式解锁下游 [`local-227`](local-227.md) `C1`。 | `task arch-check`、`task web-architecture`、`task verify-push -- --full` + 本机 `deploy-macos` 验真。<br>**退场门**：`package_hygiene.py` 历史豁免白名单数为 **`0`**；首屏 JS gzip `< 300 KiB`；本机 `:8100` `ditto data doctor` 39/39 `ok: true` 且全路由 200 OK。 |

### 2. 与下游 `local-227`（`C1 → C5`）的无缝衔接收益

优先完成本票 `Z1 → Z6` 后，下游 [`local-227`](local-227.md) 将直接获得三大减负红利：
1. `local-227` `C1` 在处理回测检索与四态分歧比较时，面对的是已彻底拆除 `_legacy_pre219_compat.sqlite` 与旧 v1 `StrategyCatalog` 的**单一 5 积木回测栈**，无需再为两套回测引擎做双倍兼容；
2. `local-227` `C2` 在落地 `research_study_draft` 动态验证分母（`v8 → v9`）与市场全景 10 年 ERP / 申万 31 行业隔离时，直接建立在**单文件纯净 `workstation_schema.sql`** 与已下沉至 `ditto_features.market_context` 的**纯函数计算层**之上，测试与修改局部性极佳；
3. `local-227` `C4` 在精修 `/instruments/$id` 自适应 K 线画布、价签精度与 `/portfolio/*` 招牌工作台时，直接在已拆解瘦身的 `ChartCockpit` 子模块与 100% 统一的 `queryOptions()` 缓存层上施工，大幅降低回归风险。

### 3. 2026-12-25 收官与常开 Mac mini `:8100` 实盘切版回执

- **六批次合入基线（`main@0c0ab13f9cf87df84f9ad06a71323e17200f3be6`）**：
  - `Z1`：PR #139（`da97b0040`）— 保护 `ResearchClient` 只读门面，清空不可达生产死文件、孤儿脚本与 15 个真空壳目录；
  - `Z2`：PR #140（`72c6e7b26`）— 退役三代离线迁移机与 3 个迁移 CLI，压平 `workstation_schema.sql`（`v8` 52 表）/`reference_schema.sql`（`v3` 7 表）/`catalog_schema.sql`（`v2` 6 表）单步 `STRICT` 基线；
  - `Z3`：PR #150（`68fb0f065`）— `/api/v1/backtests/runs` 异步队列单轨合流至 5 积木 `StrategySpec` + Track 2 内核，整块拔除 `LegacyCompatDatabase`（`_legacy_pre219_compat.sqlite`）及四大 v1 影子子系统；
  - `Z4`：PR #153（`152804a80`）— 清退 `/api/v1/markets/watchlist/import-legacy`、前端 `/settings` 旧路由、`contracts/cohorts/*` 多队列兼容策略、僵尸实验参数与 `unit_normalization`，卸载 `jinja2`，落地单提交 `apiContractSha256` 精确匹配与非 Tushare `ts_code` 硬门禁；
  - `Z5`：PR #155（`8e73db4c3`）— `reference.instrument.par_value` 主档化、三处 ETF 品类映射单源化、消费者 `BacktestMarketPort` 与 `ditto_kernel.LoggerPort` 切断 `ditto_backtest -> ditto_data`/裸 `loguru`、宏观四象限与 ETF 轮动纯计算下沉至 `ditto_features.market_context`、统一 `TradeTagTaxonomy`；
  - `Z6`：PR #156（`0c0ab13f9`）— 全站 Web 取数 100% 收敛至 `queries/*.ts` `queryOptions()`/`infiniteQueryOptions()` 工厂并加加固版 `frontend_gates.mjs` SWC AST 硬门禁，清理业务 `api/*.ts` 重复格式重验，零行为变更拆解 `ChartCockpit`（`2,128 → 287` LOC）与 `features/portfolio/{accounts,signals,risk,reviews}` 四子域，正名剩余 21 个 `helpers/utils/common` 模块并移除 `ditto_apps/api/errors.py` 转发垫片，将 `package_hygiene.py` 全部 5 项历史白名单棘轮永久清零，在工程规范锁定 `tooling/` 功能冻结与反过度设计六不红线。
- **本机 Mac mini `:8100` 实盘切版与 `G1–G3` 验真回执（2026-12-25）**：
  - **`G2` 历史回测行归档清空**：执行 `ditto ops purge-legacy-backtest-runs --state-root /Users/chevy/Desktop/code/ditto/data --yes`，导出审计快照 `/Users/chevy/Desktop/code/ditto/data/backups/legacy_backtest_purges/legacy_backtest_runs_20261225T150555Z.json` 并原子清理 `purged_run_count = 47` 条前 5 积木旧开发测试记录（`/api/v1/backtests/runs` 返回 `total: 0`）；
  - **候选版本构建与 `deploy-macos` 预检/切版**：在 `/Users/chevy/.local/share/ditto/releases/0c0ab13f9` 完成锁定依赖构建（首屏 JS gzip **`275.92 KiB / 300.00 KiB`**）；`deploy-macos --mode precheck` 返回 `ok: true`（39/39 表、`doctor_ok: true`、`sqlite_versions: v8/v3/v2`）；`deploy-macos --mode cutover --yes` 自动留存切版前热备 `/Users/chevy/Desktop/code/ditto/data/backups/workstation/ditto-core-20261225T150624773460Z.tar.gz` 并切换 `org.ditto.workstation`；
  - **影子库退役与实盘探活**：将旧版遗留的 `runtime/_legacy_pre219_compat.sqlite` 归档移出至 `backups/legacy_backtest_purges/_legacy_pre219_compat_retired_20261225.sqlite` 并重启服务确认 `runtime/` 零再生成；`ditto data doctor` 返回 `ok: true`（349/349 Parquet 0 错、`watermarks=39/39`、`sqlite_integrity=ok` `10.23 MB / 50 MB`、最新热备验签通过）；`/healthz`、`/readyz`、`/api/v1/system/status` 与 `/ditto-build-metadata.json` 单提交身份精确匹配（`git_sha` 为 `0c0ab13f9cf87df84f9ad06a71323e17200f3be6`，契约摘要 `7186d60dc9d1fb3069e2c80df3a9afa4603d04439aef29b167d59c70c9196fad`，`scheduler_alive = true`）；已退役端点 `/api/v1/backtests/historical-coverage`、`/api/v1/markets/watchlist/import-legacy` 均返回 `404`，`route-manifest.json` 全部 **17/17** 条权威产品路由均返回 `HTTP 200`。
  - **工作树与分支清理**：已移除 `/Users/chevy/Desktop/code/ditto-wt-local-228` 工作树与本地已合并 `codex/local-228-*` 分支（保留既有历史 `releases/*` 回滚目录与主工作区并行未提交文档），正式解锁 [`local-227`](local-227.md) `C1`。
