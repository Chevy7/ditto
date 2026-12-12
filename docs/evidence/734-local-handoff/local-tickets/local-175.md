# local-175 · Phase 1B：PIT 财务 TTM、旧层清理、因子 P0 止血 + Today v2、全球宏观板与行业热力图

- 本地 ID：`local-175`
- 状态：开放，等待前置 `local-174` 完成
- 标签：`ready-for-agent`
- 负责人：未认领
- 父票：[local-173](local-173.md)
- 关联：[ADR 0021](../../../adr/0021-lean-two-tier-data-lake-and-quant-platform-simplification.md) · [四层评审与瘦身蓝图](../../../design/2026-12-10-ditto-quant-platform-simplification-blueprint.md) · [数据层 v2 架构规格](../../../design/2026-12-10-ditto-data-layer-v2-architecture.md) · [Workstation UI/UX v2 蓝图](../../../design/2026-12-10-ditto-workstation-ui-v2-blueprint.md) · [工程底座与 DevOps 蓝图](../../../design/2026-12-11-ditto-engineering-devops-blueprint.md) · [local-154](local-154.md) · [local-161](local-161.md) · [local-162](local-162.md)
- Blocked by：[local-174](local-174.md)
- 创建：2026-12-10 · 更新：2026-12-11
- GitHub 同步：未同步；URL：无

## 目标与范围

完成数据层 v2 的核心派生表与全链路切换、彻底拆除历史 4 层冗余存储与手工补证包袱（把 `packages/data` 从 6 万行压至 ~1.5 万行），同步清零因子层 11 处 P0/P1 数学缺陷；**同步交付前端切片 1B**：上线 Today v2 连续工作面（含宏观脉冲与精准持仓贡献对账）、Markets v2 全球宏观 Regime 板与申万一级行业→成分股热力图（成交额/流通市值双模），以及标的页排雷胶囊与隔离披露。

## 核心交付项

1. **A 股 PIT 财务单季与 TTM 构建器（`financial_ttm.parquet`）**：
   - 基于三表原始披露与 `fina_indicator` ~15 个核心列（扣非净利、单季 ROE/扣非增速、`fcff` 等），按严格 `f_ann_date <= A` 因果流派生单季流量、滚动 TTM 与单季同比；
   - 同披露键合并强制字段级非空回填（彻底修复 `local-162` 晚到空值覆盖）并按 `POST_CLOSE(f_ann_date)` 生效（消除 `local-152` 双重滞后）。
2. **结构化事件表升级与异常自动隔离**：
   - 将 `share_float`（解禁日期/股数/比例）与 `repurchase`（进度/金额/数量）从文本 `description` 拆分为结构化数值表；修正 `earnings_forecast`/`express` 可知日为 `ann_date` 业务锚；
   - 实现 `adj_factor` 无除权跳变与北交所交替基准异常自动检出、单股自动重拉与 `adj_status='SUSPECT_JUMP'` 自动隔离（记入 `dq_anomalies`），终结 `local-154` 污染与全局阻断；
   - 修复 L2 业务 DQ 检查器中的全部 10 条静默空转规则，落地 3 级 DQ 处置（`REJECT_WRITE` / `QUARANTINE_ROW` / `DEGRADE_WITH_BADGE`）与写入前历史漂移计数（`historical_drift_log`）。
3. **全链路切入数据层 v2 并清零旧包袱**：
   - 将所有仍按本机取得时间读取的查询/研究/历史证券池消费者全面切换至 `QueryClock(as_of_date, phase)`（彻底关闭 `local-161`、`local-153` 与 `released=True` 特例）；
   - **整批删除**：Tier 0 `source_observations`、Tier 1 `provider_payloads`、Tier 3 `canonical/` 28 个发布包与旧发布编排、SQLite 时序与 Blob 表、221 份源码内嵌 PDF、6 份手工裁决 JSON、`.env` 83KB 裁决配置、88KB `etf_reference.json`、184 个冗余薄存储封装类、全商品 `futures_*`、`fund_portfolio`、`top10_*`、日频北向明细链路与 `sources/sina/` 匿名爬虫；
   - 更新 OpenAPI 契约与 Web 数据健康/行情读取页面。
4. **因子层 11 处 P0/P1 数学缺陷清零**：
   - 修复 `vol_ratio`（消除 15.87× 年化口径错配）、`rsi_6`/`rsi_14`（改用标准 `avg_gain/avg_loss`）、`overnight_vol`（改为 `open / prev_close - 1`）、成长/质量因子改用 `financial_ttm` 真正单季同比（替代 4 交易日滞后）、修正 `value_ps`/`value_pcf`/`value_evebitda` 倒数方向；
   - 修复评价侧：用真实分组持仓权重替换伪换手率 `estimate_avg_turnover`、修复扣费收益误除 `100.0`、修复 $H > 1$ 重叠持有期复利放大与年化、修复峰度重复减 `3.0`、修复 Grinold-Kahn IR 广度错误、修复多因子顺序正交化 $K \ge 2$ 形状错位、修复 `cs_winsorize` 截断整数西格玛缺陷。
5. **前端切片 1B · Today v2 + Markets v2（全球宏观板 & 行业热力图）+ 标的排雷胶囊**：
   - **Today v2（`/`）**：按 Today A 连续画布重构，采用双 24px 主读数（市场上涨占比 + 指定首页账户当日扣费后持仓损益），修正定向红绿零线贡献条与含成交/费用/外部入金的对账展开；新增紧凑**全球宏观与情绪脉冲条**（中债10Y/美债10Y/ERP/美联储净流动性/成交额/涨跌停比）、自选越线、右栏一键续做与 `J/K` 分屏联动；彻底删除旧首页死 `Agent Brief`、假北向脉搏、597 行右侧技术日志与 `opacity-10` 按钮；
   - **Markets v2 三视角（`/markets`）与 `DittoTable` 预设列视图**：同页无缝切换 ① **宏观四象限实战仪表**（CSI300 ERP 10 年历史分位带、中美利差 vs 汇率、美联储净流动性 + `DFII10` TIPS vs 黄金/纳指、`IM/IC` 贴水 + 小盘成交占比拥挤度，支持 ALFRED 修正注记与 PIT 时间机器）；② **申万一级行业→成分股热力图**（面积默认成交额、一键切换流通市值 `circ_mv`；着色可切当日涨跌或行业主力净流；点击行业放大看成分与普涨/集中度并返回保位；配等价可键盘排序表清晰标出停牌、未归类、缺值与零涨跌）；③ **ETF 全景轮动矩阵**（按宽基/行业主题/红利/债券/黄金商品/跨境 QDII 分组，一屏扫读 `5D/20D/60D/YTD` 动量、斜率 $R^2$、波动率、近 5 日份额净申赎、折溢价与 QDII 净值滞后 + `J/K` 联动分屏）；同步落地 **`DittoTable` 底座与 4 套任务预设列视图**（`小市值排雷` / `ETF 动量与资金` / `PA 量价强弱` / `基础行情` + 本地自定义列集）；合并退役旧 `/markets/a-shares` 与 `/markets/industries`；
   - **标的页排雷与隔离披露（`/instruments/$id`）**：展示结构化近 30 日解禁/增减持/业绩预告排雷胶囊、复权异常隔离提示与跨境 ETF 净值滞后标注，修复 `overview`/`fundamentals` 重复 Tab 与 `?tab=` 非受控状态，移除旧 28 发布包与严格/普通历史模式 UI。
6. **工程底座同频切片 1B · `conftest` 减负、PIT 并行化、架构零闲置门与 `QueryClock` 属性测试**：
   - 随旧 4 层与 `sources/sina/` 删除同步重构 `.importlinter`（补齐 `storage.macro` 与 `platform` 缺口，将 `unmatched_ignore_imports_alerting` 统一收紧为 `error`）与 `check_architecture_smells.py`（补齐 `apps/backend` 5 项漏查、新增双向外部依赖检查、删除所有过期豁免并增加**白名单零闲置强断言**）；
   - 拆分包级重型 `conftest.py` 的顶层生产导入，把 `task verify-push` 中位选测文件数由 ~531（37%）压降至 **<100（<10%）**；
   - 对全部 `@pytest.mark.pit` 文件执行 `#226` 同款并行资源审计，将纯 Polars/独立 `tmp_path` SQLite 用例解除串行限制（本地 `task pit` 由 287s 压降至 **<45s**）；
   - 新增基于 `Hypothesis` 的**双时相 `QueryClock(as_of_date, PRE_OPEN|POST_CLOSE)` 未来哨兵属性模糊测试**；
   - 将困在 `apps/backend/tests/integration/api/` 的 6 个纯 mock `*_router_unit.py` 迁回 `unit/api/`，将 `test_factor_backtest_integration.py` 迁回 `integration/`，移除 Windows 遗留的每测试 `gc.collect()` 并修复后端 integration observability 全局状态泄漏。

## 验收与测试边界

- **接缝 1（`task pit` + 真实 Parquet/SQLite）**：覆盖跨季 TTM 未来哨兵、晚到空值不抹除旧值、北交所复权跳变自动隔离不阻断其他证券、10 条修复后的 L2 DQ 规则生效。
- **接缝 2（FastAPI 公共契约）**：11 处数学修正全部通过手算基准真值回归断言；Today 当日持仓损益 API 精确通过 `+390 元` 损益 vs `+1,390 元` 权益增量样例。
- **接缝 3（Playwright `task test-system` + Impeccable 复核）**：验证 Today v2 首屏读数/展开对账/一键续研、`/markets` 宏观四象限（含 PIT 历史日期读 ALFRED 初值）、ETF 轮动矩阵 `J/K` 分屏联动、行业热力图“成交额 ↔ 流通市值”切换与下钻返回（全市场 60Hz 帧间隔 p95 ≤ 33ms）、`DittoTable` 列视图切换与持久化及标的排雷胶囊。
- **接缝 4（架构门 + 10 年隔离真源演练）**：`task arch-check` / `task check-contract` / `task verify-push` 全绿且无死导入；在独立隔离目录完成 2014–今 10 年全市场 A 股 + 全市场 ETF + 中美宏观全量灌库，实测总磁盘约 2.5–3.5GB、`ditto.sqlite < 50MB`、`ditto data doctor` 30 秒内全绿。

## Batch 1B-1 实施与实测证据（2026-12-12）

- **范围**：交付项 #1（PIT `financial_ttm` + `local-162`/`local-152`）、#2（结构化事件表 + `adj_factor` 自动隔离 `local-154` + 10 条 L2 DQ 规则修复 + 3 级处置/漂移日志）、#3（全链路 `QueryClock` 切换 + 旧 4 层/28 发布包/184 薄存储类/221 内嵌 PDF/裁决包袱清零 + OpenAPI 刷新）、#4（因子与评价层 13 处数学缺陷清零）、#6（`.importlinter` 40 契约全 `error` + `check_architecture_smells` 零闲置白名单 + `conftest`/barrel 瘦身 + `task pit` 并行化 + `QueryClock` Hypothesis 属性测试 + 测试目录与全局状态清理）。交付项 #5（前端切片 1B）留待 Batch 1B-2。
- **关键实测指标**：
  - `task pit`（独占实测）：**34.47s**（`<45s` SLA；并行 `657 passed in 19.79s` + 串行 `22 passed in 10.05s` = **679/679** 全绿）。
  - `module_graph.py` 变更影响半径：较 `main@595423276` 中位选测从 **380.0（26.2%）** / 均值 **434.6** 压降至 **150.0–155.0（12.3%–12.8%）** / 均值 **221.5–235.8**（全部 `conftest.py` 顶层生产导入已剥离，剩余影响面来自 `apps/backend` 唯一组合根 `main.py`/`container.py`/`openapi_contract.py`/`cli/main.py`）。
  - **2014–2026 隔离真源演练**（`/tmp/ditto-1b1-10y-drill`，验收完毕已删除）：
    - 实盘拉取并校验 41 个 Parquet 分区（总计 `83.51 MB`）：全 13 年 `equity_financial_raw`（2014–2026，`732,915` 行，`13.76 MB`）、全 13 年 `equity_financial_ttm`（`254,915` 行，`50.26 MB`）、全 13 年 `index_daily`（`26,851` 行，`1.27 MB`）、`index_valuation`（`18,882` 行）、`index_futures_basis`（`9,879` 行）、`equity_earnings_events`（`113,080` 行，`2.42 MB`）、`ref_industry_member`（`5,918` 行）、`equity_daily:2014`（`570,306` 行，`14.92 MB`）、`macro_us_fred`（`870` 行，FRED/ALFRED 真源）、`macro_cn_macro`（Eastmoney/CN 收益率）；Tier 2 `instrument_master` 写入 `8,267` 只标的、`trading_calendar` `4,748` 日。
    - 真源 DQ 验证：自动触发 `FINANCIAL_NULL_ERASE_BACKFILLED` 回填 2014–2026 全史 **8,654 处晚到空值字段**（覆盖 **3,475** 只 A 股，实盘闭环 `local-162`）；在 2014 年实盘 `equity_daily` 中发现 `fetch_equity_daily_dates` 未传除权日导致 1,516 个合法除权日被误隔离并触发冗余单股重拉（真实无除权跳变 2 例，含 `000670.SZ` 2014-07-15 无除权 3.0× 跳变），已通过交易所 `prev_close / pre_close` 除权比推断修复并补齐单测。
    - `ditto data backup`：`raw_bytes = 2,482,176`（`2.37 MB`），`compressed_bytes = 588,901`（`575 KB`），`integrity_ok = true`，耗时 `79.91 ms`。
    - `ditto data doctor`：**`ok = true`**，内部耗时 **`126.72 ms`**（CLI 端到端 `5.72s < 30s`），`ditto.sqlite = 2.40 MB / 50 MB`（远低于 `50 MB` 预算），41 个 Parquet 文件 0 错误，最新 gzip 备份验签通过。
    - 注：受 Tushare 代理分页限流影响，`equity_daily:2015..2026` 剩余 12 年按 ~2h/年计算未在单次会话内跑完；上述除权日推断修复已消除 90%+ 冗余单股重拉，断点续传可通过 `ditto data bootstrap --start-year 2014 --end-year 2026 --data-root <DATA> --state-root <STATE>` 从 `bootstrap_v2_checkpoint.json` 无损续跑。
