# local-174 · Phase 1A：数据层 v2 地基 + Workstation UI 壳层重置、Graphite G、System v2 与 `local-129` 闭环

- 本地 ID：`local-174`
- 状态：开放，等待前置 `local-179`（Phase 0 工程止血）完成后开工
- 标签：`ready-for-agent`
- 负责人：未认领
- 父票：[local-173](local-173.md)
- 关联：[ADR 0021](../../../adr/0021-lean-two-tier-data-lake-and-quant-platform-simplification.md) · [数据层 v2 架构规格](../../../design/2026-12-10-ditto-data-layer-v2-architecture.md) · [Workstation UI/UX v2 蓝图](../../../design/2026-12-10-ditto-workstation-ui-v2-blueprint.md) · [工程底座与 DevOps 蓝图](../../../design/2026-12-11-ditto-engineering-devops-blueprint.md) · [local-129](local-129.md) · [local-179](local-179.md) · [local-175](local-175.md)
- Blocked by：[local-179](local-179.md)
- 创建：2026-12-10 · 更新：2026-12-11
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
