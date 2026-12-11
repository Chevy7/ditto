# local-174 · Phase 1A：数据层 v2 地基 + Workstation UI 壳层重置、Graphite G、System v2 与 `local-129` 闭环

- 本地 ID：`local-174`
- 状态：已完成（Batch 1A-1 已合入 `main`；Batch 1A-2 前端切片、CI 门禁升级与 `local-129` 闭环已在独立分支完成待评审合入）
- 标签：`in-review`
- 负责人：Antigravity（Batch 1A-1 & Batch 1A-2）
- 父票：[local-173](local-173.md)
- 关联：[ADR 0021](../../../adr/0021-lean-two-tier-data-lake-and-quant-platform-simplification.md) · [数据层 v2 架构规格](../../../design/2026-12-10-ditto-data-layer-v2-architecture.md) · [Workstation UI/UX v2 蓝图](../../../design/2026-12-10-ditto-workstation-ui-v2-blueprint.md) · [工程底座与 DevOps 蓝图](../../../design/2026-12-11-ditto-engineering-devops-blueprint.md) · [local-129](local-129.md) · [local-179](local-179.md) · [local-175](local-175.md)
- Blocked by：无（[local-179](local-179.md) Phase 0 已合入 `main`）
- 创建：2026-12-10 · 更新：2026-12-12
- GitHub 同步：未同步；URL：无

## 目标与范围

落地数据层 v2 的全新两层存储骨架、全链路双时相业务时间 PIT 查询服务、补齐全球宏观与高 ROI 轻量表源端接入并建立 4 波次解耦调度与分级降级防线；**同步完成前端切片 1A**：彻底拆除原型冻结与页面合同 JSON 剧院（~128K LOC）、上线 Graphite G 日夜双主题与单行五域新壳（含常驻二级 Tab、真 `⌘K`、顶栏 `QueryClock` 4 波次健康胶囊、滚裁与窄屏修复）、落地真运维 System v2，并彻底关闭市场/自选日期缺陷 `local-129`。

## 核心交付项

1. **前置只读代理探针**：以隔离只读探针核实当前 Tushare 代理对 `stk_holdernumber`、`stk_holdertrade`、`moneyflow_ind_ths`、`moneyflow_dc` 与中金所 `IF/IC/IM/IH` 期货日线的实际可用性，记录通/不通清单（不通项自动标记可选跳过）。
2. **Tier 1 Parquet 黄金湖与 Tier 2 轻量状态库**：
   - 落地 `data/lake/` 年分区 Zstd Parquet 写入与读取引擎（统一元/股/小数单位、按 `(trade_date, instrument_id)` 排序、POSIX `os.replace` 原子切换分区、单写者文件锁）；
   - 落地 `data/state/ditto.sqlite` 8 张控制表（`instrument_master`、`instrument_alias`、`trading_calendar`、`lake_generations`、`dataset_watermarks`、`ingestion_runs`、`dq_anomalies`、`historical_drift_log`），确保 SQLite 严禁写入行情与大 Blob。
3. **统一双时相 PIT 查询时钟与进程内热缓存**：
   - 实现 `QueryClock(as_of_date, phase: PRE_OPEN | POST_CLOSE)` 与 `LakeQueryService`，覆盖全部 18 类数据湖表的可见性规则（含跨境 QDII ETF 净值滞后、两融/份额 `PRE_OPEN(D+1)`、美股/FRED 跨时区映射与全收益/ETF 基准配置）；
   - 实现按 `lake_generation_id` 驱动的进程内只读 Arrow/Polars 热缓存（变更仅增量重读当年分区）。
4. **数据源补漏与防坑加固**：
   - `daily_basic` 补齐 `pe_ttm`、`ps_ttm`、`dv_ttm`、`circ_mv`、`turnover_rate_f`、`volume_ratio`；
   - 实现 `CnBondYieldProvider`（主接中债登/中国货币网或东财免费日频收盘曲线，保留 `yc_cb` 可配置切换，FRED 月频作低频交叉校验）；
   - FRED 补齐 6 个全球流动性与实际利率序列（`WALCL`、`WTREGEN`、`RRPONTSYD`、`DFII10`、`NFCI`、`ICSA`），并真正接通 9 个修订经济序列的全史 ALFRED vintage 拉取；中国宏观接入显式经验发布滞后表；
   - 接入 `stk_holdernumber`、`stk_holdertrade`、`IF/IC/IM/IH` 4 品种贴水率，以及实测可用的行业/东财资金流；
   - 落地自动化 ETF 类别规则引擎（基于 `etf_basic` 自动覆盖全市场 ETF 涨跌幅与 T+0/T+1，消除 12-ETF 手工白名单）；
   - 固化防坑守卫：唯一 `MinIntervalThrottle`、满页截断二分防漏、开市日高基数表 0 行判 `EMPTY_SUSPECT` 防毒化检查点、显式根路径校验、以及 `fuyao` 按需应急切换口。
5. **4 波次解耦调度、备份与健康 API**：
   - 落地 Wave 1 (17:30) / Wave 2 (20:15) / Wave 3 (22:15) / Wave 4 (08:45) + 冷启动 `ditto data bootstrap` + 周度/月度维护入口，单表失败互不阻塞；
   - 落地 `ditto.sqlite` 每晚在线热备与 30 秒一键体检工具 `ditto data doctor`；
   - 暴露 Web 顶部 `QueryClock` / 4 波次健康胶囊、异常隔离列表与真实运维动作（定点重拉 / `doctor` / `fuyao` 切源 / SQLite 热备）HTTP 契约。
6. **前端切片 1A · 大清理 + Graphite G 新壳 + System v2 + Watchlist 日期闭环（`local-129`）**：
   - **大拆除**：归档/删除 `apps/web/prototype/`（~99.9K LOC）、43 份原型脚本与测试（~18K LOC）、`apps/web/contracts/pages/*.json` 与 `page-contracts.generated.ts`（~10.5K LOC）、16 个“暂不可用”假按钮 Overlay；卸载 0 消费的 `ag-grid-community`、`ag-grid-react`、`@radix-ui/react-dialog`；移除 `NoiseLayer`、`useAtmosphere`、45s `panel-breathe`、首页径向光晕与顶栏渐变；下线全局已暂停 Agent 侧栏/入口、43 个死文件、重复路由 `/system/{jobs,audit,agent,approvals}` 与生产路由 `/showcase`；
   - **Graphite G 与新壳层**：上线 Graphite G（矿蓝 × 中性灰）日夜令牌，修清主按钮 3.2:1 对比度、2.3:1 焦点轮廓、10px 泛滥、固定 px 覆盖与密度命名错配；在设置页补齐 A 股/国际涨跌色切换与 TradingView Apache 2.0 署名/`NOTICE` 链接；替换为单行 48px 五域顶栏 + 36px 常驻域内二级导航，修复 Portfolio 视口滚动裁切与 390px 挤压；
   - **顶栏常驻真能力与终端交互底座**：落地**可执行 `⌘K` 命令面板**（代码/中文名/五域路由/最近对象跳转 + 高频动作触发如录单/切时点/触发补数/切主题）与全站统一快捷键注册表（`G+X` / `J·K` / `Space` / `W` / `P` / `[`·`]` / `⌘Enter` / `?` 速查浮层）；落地 **`QueryClock` 历史时间机器（PIT Time-Travel）+ 4 波次数据健康胶囊**（支持拨回任意历史交易日与 `PRE_OPEN`/`POST_CLOSE`，顶栏亮琥珀历史提示带与“一键回今日”，并将历史时钟透传至全站查询键）；落地全站复用的**右侧可拖宽联动 K 线快查分屏（Linked Quick-Chart Split）**及图表左上角固定单行等宽 **Data Window**；
   - **System v2（`/system` + `/system/settings`）**：按受影响用途 → 4 波次时间轴 → 18 表水位矩阵 → `dq_anomalies` 隔离表 → `historical_drift_log` 呈现，全部动作按钮绑定真实后端回执（彻底消灭假“Pipeline 重跑”）；
   - **关闭 `local-129`**：`/markets/watchlist` 落地混合股/ETF 逐行实际行情日、等待发布标注及“最近共同交易日”切换（该日缺报价标的明确留缺不填零），并同步修复 A 股目录总数与分页分母错配。
7. **工程底座同频切片 1A · 退役幽灵 Turbo、原型测试车道与接入 WCAG 静态门**：
   - 正式退役幽灵控制面：删除 `turbo.json`、`pyproject.toml` 中的 `[tool.turbo]`、`package.json` 中的 `turbo` 依赖与 `tooling/agent_harness/impact_scope.py` 中的 `turbo-compare`，同步修订 `AGENTS.md` 与 `.github/workflows/README.md` 确立 `Taskfile.yml + uv + bun + module_graph` 唯一控制面；
   - 随原型剧院拆除同步从 `deep-ci.yml`、`ci.py`、`Taskfile.yml` 与 `lease.py` 移除 `web-prototype` 车道与旧 `page-contracts` 租约保护路径（保留并归档历史证据）；
   - 将 `audit:tokens:contrast`（686 行 WCAG AA 双主题矩阵门）与 `build:tokens:check` 正式接入 `Taskfile.yml` 的 `web-static` 与 CI `web-quality`。

## 验收与测试边界

- **接缝 1（真实 Parquet + SQLite WAL + `task pit`）**：双时相 `PRE_OPEN`/`POST_CLOSE` 未来哨兵成对通过（覆盖行情、两融/份额、跨境 QDII NAV、ALFRED vintage、美股时区跨日、中国宏观滞后）；验证开市日 0 行不推进水位、并发读时原子切换不报错、满页截断自动翻页、以及 `fuyao` 降级来源标注。
- **接缝 2 & 3（`task check-contract` + Playwright `task test-system` + Impeccable `audit`）**：验证 15 目标路由骨架零孤儿与零滚裁、390px 窄屏无压扁、Graphite G 日夜双主题 WCAG AA 对比度与实体焦点框、可执行 `⌘K` 与 `?` 快捷键、`QueryClock` 历史时间机器严密截断未来 K 线并可一键回今日、联动 K 线快查分屏 `J/K`/`Space`/`Esc` 保焦点、顶栏 4 波次健康胶囊与 System 真运维动作，以及“周三股票 / 周二 ETF / 周一缺报价”三标的混合自选共同日切换；LCP ≤ 2.5s、热查询 p95 ≤ 300ms。
- **接缝 4（隔离真源实跑）**：在独立隔离目录完成一次真实源冷启动回填（至少含最近完整一年与多年抽样，最终全史在 `local-175` 收官），验证磁盘体积、Wave 1/2 耗时（1–2 分钟）、`CN_10Y` 与 FRED ALFRED 实测可读，以及 `task arch-check` / `task verify-push` 全绿。

## 执行记录与交接（Batch 1A-1 · 2026-12-11）

- **分支 / 基线**：`codex/local-174-batch-1a1-data-lake-v2-foundation`（基于 `main@f1e27fb56`，隔离 worktree `/Users/chevy/Desktop/code/ditto-wt-local-174-1a1`）
- **覆盖范围**：`local-174` 交付项 #1–#5 及 #7 后端部分（退役幽灵 Turbo 控制面）；保留既有 SQLite 生产业务读取不破坏，未触碰前端组件/样式与 `web-prototype` 车道（归属 Batch 1A-2）。

### 1. M1 前置只读代理探针实测清单（`2026-12-11`，`https://t.xiaodefa.top/`）

| 接口 | 查询契约说明 | 实测可用 | `optional_skip` |
| --- | --- | --- | --- |
| `stk_holdernumber` | 按日期区间只读探测 | 是（`available=true`） | `false` |
| `stk_holdertrade` | 按日期区间只读探测 | 是（`available=true`） | `false` |
| `moneyflow_ind_ths` | 按交易日只读探测（90 个同花顺行业） | 是（`available=true`） | `false` |
| `moneyflow_dc` | 按交易日只读探测（全市场个股东财资金流） | 是（`available=true`） | `false` |
| `fut_daily` (CFFEX) | 须按显式 `ts_code`（`IF.CFX`/`IC.CFX`/`IM.CFX`/`IH.CFX`）查询，传 `exchange="CFFEX"` 代理返回 0 行 | 是（`available=true`） | `false` |

### 2. 核心交付摘要（M2–M6）

- **M2 存储与控制面**：落地 `ditto_data.lake`（18 类家族 / 26 条物理路径、Zstd L3 `row_group_size=131_072`、统一元/股/小数物理单位、`fcntl` 单写者锁 + 读回校验 + `Path.replace` 原子切换、按 `lake_generation_id` 驱动的增量进程内热缓存）与 `ditto_data.state`（`ditto.sqlite` WAL 8 控制表 + SQLite Online Backup 热备与完整性核验）。
- **M3 双时相 PIT**：在 `ditto_kernel.query_clock`（零三方依赖、零 I/O）定义 `QueryClock(as_of_date, phase: PRE_OPEN | POST_CLOSE)`；在 `LakeQueryService` 固化全部 18 类数据湖表的严格可见性规则与 fail-closed 未来哨兵。
- **M4 数据源补漏与守卫**：`daily_basic` 补齐 6 列（`pe_ttm`/`ps_ttm`/`dv_ttm`/`circ_mv`/`turnover_rate_f`/`volume_ratio`）及规范单位换算；新增 `CnBondYieldProvider`（Eastmoney 主源 + ChinaBond 1Y 补齐与兜底 + `tushare_yc_cb` 可选切换 + 5 日 T-1 沿用 `L3_DEGRADE_WITH_BADGE` + FRED 月频交叉校验）；FRED 补齐 6 个流动性/实际利率序列（9 个 ALFRED `need_pit=True` 序列全史 `realtime_start="1776-07-04"` 留存）；中国宏观替换为 `period_end + 经验发布滞后`（PMI `+1d`、CPI/PPI `+12d`、M2/社融 `+15d`、GDP `+20d`、LPR/SHIBOR `+0d`）；新增 `SmartMoneyV2TushareAdapter`、`FuturesBasisTushareAdapter`、`classify_etf_rules` 自动 ETF 分类引擎与 `ditto_data.ingestion.guards`（满页二分、`EMPTY_SUSPECT` 拒绝推进水位、显式根校验、`fuyao` 应急切源守卫）。
- **M5 4 波次调度、CLI 与 HTTP/OpenAPI 契约**：新增 `DataLakeWaveScheduler`（Wave 4/1/2/3/weekly/monthly 隔离调度）、`DataLakeDoctorV2`、`DataLakeBootstrapV2` 与 `ditto data {probe-proxy,doctor,wave,backup,bootstrap}` CLI；暴露 5 个 System v2 运维路由（`GET /api/v1/system/data-health`、`POST /api/v1/system/actions/{refetch,doctor,backup-sqlite,fallback-source}`）、`POST /api/v1/market/watchlist-quotes`（支撑 `local-129` 逐行实际行情日、资产独立最新日与共同交易日 `NO_QUOTE_ON_DATE` 语义）、`GET /api/v1/metadata/instruments/summary`（服务端交易所计数），以及 `/api/v1/market/{bars,chart,etf-nav,context}` 成对 `as_of_date`/`phase` `QueryClock` 参数；同步更新 `contracts/openapi/v1.json` 与 `apps/web/src/api/generated/*`。
- **M6 退役幽灵 Turbo 控制面**：删除 `turbo.json`、`[tool.turbo]`、根 `"turbo"` 依赖及 `impact_scope.py` 中 `turbo-compare` 逻辑，刷新 `bun.lock`，更新 `AGENTS.md`、`.github/workflows/README.md` 与 `Taskfile.yml` 确立 `Taskfile + uv + bun + module_graph/dependency-cruiser` 唯一控制面。

### 3. 接缝 4 隔离真源实跑实测（临时隔离目录，结束后已完整清除，零触碰生产数据）

- **实跑范围**：`2024-01-01 .. 2026-12-11`（含完整 2025 年 + 2024/2026 抽样回填与 `2026-12-11` 全市场日度波次）；同步交易日历 1,096 天、全市场标的 7,855 条（5,583 只 A 股 + 从 3,062 只场内基金中自动过滤 LOF 后归类的 2,272 只 8 类 ETF）。
- **真源数据核验**：
  - `CN_BOND_YIELD_10Y`（Eastmoney 主源 + ChinaBond 1Y 补齐）：733 个交易日，小数区间 `[0.01517, 0.02560]`，严格落在 `(0.005, 0.08)` 内；
  - FRED ALFRED 全史修订：2,100 行，其中 `US_CPI_INDEX` 保留 69 行 / 34 个独立 `realtime_start` vintage，`LakeQueryService` 向后 `as-of` 查询通过；
  - CFFEX 股指期货贴水（`IF/IC/IM/IH`）：2,852 行；`daily_basic` v2（6 新列 + SI/小数单位）：2,846 行；`smart_industry_flow`（THS 90 行业，元/小数单位）：90 行 / 3.55s。
- **波次耗时与体积 / 体检**：
  - **Wave 1 全市场单日实测**：`24.22s`（`equity_daily` 6,487 行、`equity_daily_basic` 6,487 行、`etf_daily` 1,726 行、`index_futures_basis` 2,852 行）；
  - **Wave 2 全市场单日实测**：`41.32s`（`equity_moneyflow` DC 5,583 行、`smart_holder_number` 1,767 行、`smart_holder_trade` 706 行；叠加 `smart_industry_flow` 3.55s 总计 ~44.9s，均远低于 1–2 分钟目标）；
  - **存储体积与热缓存**：Parquet 数据湖 `1.43 MB`、`ditto.sqlite` `1.64 MB`（`< 50 MB` 硬约束）、热备压缩包 `394 KB`（`integrity_ok=true`）；`equity_daily`（8,421 行）冷查 `5.4 ms`、热缓存 `1.2 ms`；
  - **`ditto data doctor`**：核心核验 `32.7 ms`（CLI 端到端 `4.11s`，`< 30s` 约束），`ok=true`。
- **实跑捕获并即场修复的缺陷**：`classify_etf_rules` 对超 100 行前导 `NULL` 的 `delist_date` 触发 Polars `infer_schema_length=100` 类型推断报错，已改为原表 mask 过滤保 schema 并补单元测试回归锁死。

### 4. 三轴独立评审与修复闭环（Standards / Spec / Adversarial Correctness）

在 `ee0fa7b66`（M1–M6 初版）与 `9fd3eb2f3`（首批治理/DI/契约修复）基础上，由 3 个独立同模型子代理分别执行 Standards、Spec 与 Adversarial Correctness 评审，发现并全量闭环修复：

- **PIT 与时间语义修复**：
  - `POST /api/v1/market/etf-nav` 在提供 `QueryClock` 时向 `read_etf_nav_display` 透传 `cutoff`（`POST_CLOSE=20:30 CST`、`PRE_OPEN=09:00 CST`），杜绝 QDII/晚披露净值泄漏；
  - `POST /api/v1/market/chart` 统一 `_clock_to_shanghai_cutoff`（`POST_CLOSE=20:30 CST`），修复当日晚间 `POST_CLOSE(today)` 误报 422、历史 `POST_CLOSE(D)` 漏当日 K 线及 `as_of` 覆盖更严格 `QueryClock` 的问题；
  - `GET /api/v1/market/context` 将时区感知校验前移至 `try` 块且早于 `min(..., clock_dt)`，避免 naive datetime 触发 HTTP 500；
  - `LakeQueryService` 移除交易日历缺失时 `weekday() < 5` fail-open 回退；`macro_fx_commodity` 切至 `next_pre_open_trade_date`；`index_daily` 改为 CN/SSE/SZSE/BSE/CSI/SW 显式白名单；FRED ALFRED 保留 `value=None` 撤回记录且对非日频序列按真实 `realtime_start` 锚定；财务表 `start_date`/`end_date` 合并 `coalesce(f_ann_date, ann_date)`。
- **存储、并发、数据源与状态控制面修复**：
  - `LakePartitionWriter` 全部 PK join 启用 `nulls_equal=True` 并对 `f_ann_date` coalesce，消除 nullable PK 重复与假漂移；`LakeHotCache` 锁内保护分区列举与代际读取；`SQLiteBackupService.restore_backup` 与所有状态/检查点 JSON 改用 `tempfile.mkstemp` 原子写并在恢复前后清理 `-wal/-shm/-journal` 残余；
  - `VALUATION_METRICS_MAPPING` 保持既有 SQLite 单位（万元/万股/%）避免历史断崖，新增 `normalize_valuation_metrics_for_lake` 供 Tier 1 Lake 转换 SI/小数单位；`CnBondYieldProvider` 修复 10Y 基准部分坏数漏降级、`prior_frame` 未来/非债过滤与东财分页去重；`compute_china_macro_period_end` 修复季度末公式；`classify_etf_rules` 避免自由现金流/黄金股票 ETF 误判 T+0；
  - `StateControlStore` 修复多分区 `row_count` 汇总与 PIT `resolve_instrument_id` 优先查 `instrument_alias`；`DataLakeWaveScheduler` 每次成功写库落 `run_id` 恢复波次健康、`EMPTY_SUSPECT` 统一 `L1_REJECT_WRITE` 并避免重复记录、`run_date_range` 支持区间重拉且 `ok` 不再把 `skipped` 标为成功；`DataLakeDoctorV2` 经 `LakePartitionReader.inspect_lake_files` 执行 Parquet Schema + SHA-256 校验；`DataLakeBootstrapV2` 不再对空分区写入检查点，CLI `ditto data bootstrap` 严格校验 `end_year >= start_year` 且缺凭证 fail-closed。
- **架构边界与标准对齐**：
  - `LakeV2DataProvider` 统一落盘于 `data_root / "state"` 与 CLI 路径对齐；`v2_cli_facade.py` 从 `providers_lake_v2.py` 拆分，CLI 经 `registry/infra/config.py:resolve_runtime_secret` 注入凭证，`lake_v2_runtime.py` 零 keyring 延迟导入；`DQ*`/`ETF*` 大写缩写规范化；`DATASET_AFFECTED_USES` 全量对齐 26 个物理湖表键；`WatchlistQuotesQueryService` 隔离未知标的（不传 `find_bars`）并按跨资产最新日标示 `waiting_update`；`metadata/instruments/summary` 聚合下沉至 `MetadataQueryFacade.summarize_instruments`；`DATA_LAKE_V2_WAVE_SCHEDULE` 单源派生自 `WAVE_DEFINITIONS`；混放的集成测试移入 `tests/integration/` 并补齐全部回归测试，重新导出并核验 `contracts/openapi/v1.json` 与 Web 生成契约。

### 5. 执行记录与交接（Batch 1A-2 · 2026-12-12）

- **分支 / 基线**：`codex/local-174-batch-1a2-ui-v2-shell-graphite-system`（基于 `main@d2e6503f1`，隔离 worktree `/Users/chevy/Desktop/code/ditto-wt-local-174-1a2`）
- **覆盖范围**：`local-174` 交付项 #6 与 #7 前端/CI 部分，并彻底关闭 `local-129`。
- **核心交付摘要（W1–W6）**：
  - **W1 大拆除与死代码清理**：移除 `apps/web/prototype/`、`apps/web/contracts/`（保留根 `contracts/openapi/`）、43+ 份原型/合同脚本与测试、全部「暂不可用」假按钮 Overlay、`NoiseLayer`/`useAtmosphere`/`tokens-atmosphere.css`、`AgentLauncherSidecar` 与 `ContextActionsProvider`、退役路由 `/system/{jobs,audit,agent,approvals}` 与 `/showcase`、0 消费依赖 `ag-grid-community`/`ag-grid-react`（保留 `radix-ui@1.4.3`）、System v1 死代码及 43 个不可达文件，刷新 `bun.lock` 与 `routeTree.gen.ts`。
  - **W2 Graphite G 日夜双主题与四套物理隔离金融语义色标**：落地矿蓝 × 中性灰 OKLCH 双主题、`--brand-accent-fg`（深色主按钮对比度 ≥ 5.8:1）、2px solid `--border-focus`、2% 选中行 + 2px 矿蓝左轨、4 套物理隔离色标（行情 / 统计发散 `--stat-neg/zero/pos-*` + 45° 细斜线 / 账户组合 `--chart-combo-{model,paper,manual}` / 研究实验 `--chart-run-1..8`）、统一密度 `dense`/`compact`/`comfortable`（兼容迁移 `"default" -> "compact"`）、A 股/国际涨跌色切换，重建 429 条 DTCG 令牌并同步 `oklch.ts`。
  - **W3 单行 48px 五域顶栏与布局修复**：删除 56px 左侧 `Rail`，上线 48px 五域水平主导航（`今日 · 市场 · 研究 · 组合 · 系统`）+ 36px 常驻域内二级导航（`/` 省略、`/research` 恢复），重构纵向 flex 壳层 `<main className="relative min-h-0 flex-1 overflow-y-auto">` 修复 Portfolio 滚动裁切，修复 `<1024px` 与 `390px` 窄屏挤压。
  - **W4 终端交互底座与 `ChartCockpit` 升级**：落地 `useQueryClockStore`（`live`/`historical`、`PRE_OPEN`/`POST_CLOSE`、`[`/`]` 交易日步进、未来日期 fail-closed 钳制）并透传至图表/指标/市场上下文/自选查询键；落地统一快捷键注册表（`⌘K`、`?`、`G+T/M/F/S/B/P/R`、`J`/`K`、`Space`、`Enter`、`Esc`、`W`、`P`、`[`/`]`、`⌘Enter`，输入焦点内自动抑制单键）；落地按需懒加载的可执行 `⌘K` 命令面板（含 `>` 动作触发）与 `?` 速查浮层、`LinkedQuickChartSplit`（45% 可拖宽 + `localStorage` 持久化 + `Esc` 还焦）；升级 `ChartCockpit`（固定单行等宽 OHLC Data Window、悬停预览与点击/`Enter` 钉住交易日分离、实线/虚线/点线样式联动 `ChartLegend`、`PriceZones` 区域图元、TradingView Apache 2.0 署名与根 `NOTICE`）。
  - **W5 System v2 + Watchlist `local-129` 闭环 + `/markets` 服务端统计**：落地 5 层 System v2 运维控制台（受影响用途 → 4 波次时间轴 → 水位矩阵 + 真定点重拉 → `dq_anomalies` → `historical_drift_log` → `doctor`/`backup-sqlite`/`fallback-source` 真实回执）与干净 `/system/settings`；关闭 `local-129`（移除 `stock === etf ? stock : null` 阻断；`WatchlistQuotesQueryService` 优先读取发布版 `CanonicalMarket` 保障表图同口径并严格 fail-closed；前端支持「各看最新」与「最近共同交易日」切换、显式「周X待更新」与「缺周X报价」绝不填 0 回填，并修复 `change_pct` 小数比率转百分比）；`/markets` 接入 `GET /api/v1/metadata/instruments/summary` 服务端分母。
  - **W6 CI 与 Harness 门禁升级**：移除 `web-prototype` 车道与旧 `page-contract` 租约保护路径；将 `audit:tokens:dead-links --ci`、`audit:tokens:contrast`（双主题 WCAG AA 矩阵）、`build:tokens:check` 与 `chart-fallback-sync` 接入 `Taskfile.yml` 的 `web-token-check` / `web-static` / `web-quality`。
- **三轴独立评审与修复闭环（Standards / Spec / Adversarial Correctness）**：
  - 在初版提交 `240e4151e` 基础上，由 3 个独立同模型子代理分别完成 Standards、Spec 与 Adversarial Correctness 评审，并全量闭环修复全部阻断与告警项：
  - **PIT 与后端正确性**：`useIndicatorSeries` 接入 `QueryClock` 历史日界钳制（`POST_CLOSE=D` / `PRE_OPEN=D-1`）与越界禁用；`WatchlistPage` 历史时钟模式禁止回退实时 `close-readiness` 日期；`WatchlistQuotesQueryService` 改为通过 `CanonicalDataService.workstation_baseline()/current_version_id()` 结构化判定发布存在（消除异常文本匹配），ETF 缺发布时按资产 fail-closed 不拖垮同批股票；修复 `AppLakeV2Provider.watchlist_quotes_query` 集成测试调用签名；抽离 E2E 共享 `system_v2_health.py` 辅助模块。
  - **键盘、浮层、导航与偏好持久化**：`keyboard-registry` 升级为单目标共享分发器（消除多监听注册顺序劫持 `⌘K`/`?`/`[`/`]`/`G+P`、不劫持按钮 `Space` 与链接 `Enter`、模态 `Escape` 优先于 `LinkedQuickChartSplit` 与图表解钉）；`DOMAINS` / `subNav` 快捷键与 `CHORD_ROUTES` 建立单源 1-to-1 契约并锁死单测（`/system` 修正为 `G R`）；`useUIPreferences` 接入 `onRehydrateStorage` 与启动同步确保刷新后 `data-theme`/`data-density`/`data-market-region` 即时落 DOM（避免 A 股/国际涨跌色倒置），默认账户切至 `"model"`；Watchlist 改用 TanStack Router `<Link>` 保留历史 `QueryClock` 与对齐模式并补齐 200 标的自动分片；`ChartCockpit` 切换 `chartId` 或序列截断时自动清钉。
  - **UI 规格与运维安全**：修复 `/system` 与 `/system/settings` 在 `OpsConsoleLayout` 内的纵向滚裁；`/system` SHA-256 改用 `IdentityText`、`fuyao 应急切源` 补齐两步确认与加载/错误期禁用、重拉期间锁定同批按钮防并发覆写；`/markets/a-shares` 接入 `fetchInstrumentCatalogSummary` 服务端分母；`⌘K` 补齐重开清零与最近访问刷新、通用汉字拼音首字母检索、`> 录一笔手工成交` 指向 `/portfolio/manual` 及 `ok: false` 失败回执提示；`Settings` 密度文案修正为 `紧凑 (34px) / 标准 (36px) / 宽松 (42px)`；清理首页残余 `opacity-10`、`ContextBar` 残余 `backdrop-blur` 及死文档链接。
- **实测验证结果**：
  - `task web-static`、`task web-quality`（256 份单测 / 2,141 用例全绿，PR `web-patch` 覆盖率 ≥ 90%）、`task web-build`（首屏 JS gzip `193.58 KiB / 300.00 KiB`、CSS gzip `26.32 KiB / 120.00 KiB`、最大单块 `381.67 KiB / 500.00 KiB`、48 个懒加载入口）；
  - `task verify-push -- --full`（覆盖全量 Python/Web 检查、全部 Playwright System E2E 车道与 `task pit` 全套 PIT 测试）全绿；
  - Impeccable 静态审计：0 errors，仅 1 条 spec 明确要求的选中行 2px 矿蓝左轨提示。
- **下阶段交接**：本批合入 `main` 后，Phase 1A（`local-174`）完整收官，可启动 `local-175`（Phase 1B）。
