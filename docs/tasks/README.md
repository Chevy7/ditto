# Ditto 开发任务台账（`docs/tasks/`）

仓内轻量任务规格与执行队列唯一入口（规则见 [任务记录约定](../agents/issue-tracker.md)，状态标签见 [triage-labels.md](../agents/triage-labels.md)，横向设计标准见 [全栈命名、Schema、API 与深模块规范](../architecture/naming-schema-and-api-standards.md)）。

- **当前队列收敛状态**：全仓共 **5 张活跃 `ready-for-agent` 票据**（`local-212..215` 数据湖三批加固与 Phase G1–G3 `local-217` / `local-218` / `local-219` 全部前置底座均已完成实现、合入 `main`、完成本机实盘升级签收并核销退出工作树；当前并行无阻塞的最高优先级票为 16 年全史回补单页优先加固票 [local-220](tickets/local-220.md)、前端主线 Frontier [local-202](tickets/local-202.md) 与后端多资产主线 Frontier [local-204](tickets/local-204.md)；`0` 张 `backlog`、`0` 张 `needs-triage`）。
- **编号水位**：历史与现行编号已使用至 `local-220`；新建票面从 **`local-221`** 起递增，禁止复用已退役编号。
- **历史票据回溯基线**：2026-12-19 全仓大清洗与架构/契约治理定稿（完成并关闭 `local-210`）已将全部已合入主干、已被 ADR 0021–0024 取代、已并入主线规格或按 `wontfix` 关闭的 208 份历史票据（原 `docs/evidence/734-local-handoff/`）退出当前工作树，历史原文可通过 `git show 782f3a22c:docs/evidence/734-local-handoff/local-tickets/local-<NNN>.md` 精确查阅。

---

## 一、当前活跃主线（Phase G4 · Stage S2–S5 + 16 年全史回补加固）：V15 空间建筑重构、29 表多资产 SOTA 与个人实盘信任闭环（5 票）

总纲见 [V15 视觉工艺重构与量化 SOTA 终局收口蓝图](../plans/2026-12-17-ditto-v15-craft-and-sota-final-closure-roadmap.md)（Stage S1 `local-201` 已于 PR #69 收官；Phase G1–G3 前置底座 `local-217` / `local-218` / `local-219` 已全部合入并完成本机 `61014ba2c` 实盘升级签收核销）。现 **16 年全史回补单页优先加固（[local-220](tickets/local-220.md)）**、**`Stage S2 → S3`（前端主线）** 与 **`Stage S4`（后端多资产主线）** 均已解锁，可并行或依序推进，最终汇合于 `Stage S5` 收官并打 `v0.1.0` Tag：

| 票号 | 标题 | 标签 / 当前状态 | 依赖与排期说明 |
| --- | --- | --- | --- |
| [local-220](tickets/local-220.md) | **数据湖 16 年全史回补加固**：长区间「单页优先」切片（`forecast_vip`/`express_vip`/`fina_audit_vip`/`stk_holdernumber` 15 股批量/`stk_holdertrade`/`repurchase`/`share_float` 单页二分）、`offset`/超时自动二分、`namechange` 缓存与 CLI `rate_limit_profile` 透传 | `ready-for-agent` · **实机回补阻塞修复（无阻塞）** | 直接解锁 `2010–2026` 剩余 18 张表标准 CLI `paid` 档断点续跑 |
| [local-202](tickets/local-202.md) | **Stage S2**：V15 空间建筑与排印大重构 — 前端四大底座、FSD `src/entities/`、`queryOptions+select` ViewModel、去 `v2`/`v3` 化与 6 大高频核心工作台（`S2A → S2B → S2C`，含 `local-206` B8/B10/B11） | `ready-for-agent` · **前端 Frontier（已解锁）** | 前置 `local-219` 已合入签收核销；前端重构零契约返工 |
| [local-203](tickets/local-203.md) | **Stage S3**：V15 其余 11 页全覆盖收口、`ChartCockpit` 5.3+ 升级、冲刺测试正名与全 17 路由视觉像素门禁（`S3A → S3B → S3C`，含 `local-206` B7/B9） | `ready-for-agent` · 待排期启动 | Blocked by [local-202](tickets/local-202.md) |
| [local-204](tickets/local-204.md) | **Stage S4**：真多资产（`cb_bars_daily` + `rate_exchange_repo_daily` 29 表）、LEAN 五段式 `StrategyDecisionCore`、Beancount/PP 式 `PositionLot` 批次账与交割单行指纹去重及批量冷启动（`S4A → S4B → S4C`，含 `local-150`/`155`） | `ready-for-agent` · **后端 Frontier（已解锁）** | 前置 `local-218`、`local-219` 均已合入签收核销 |
| [local-216](tickets/local-216.md) | **Stage S5**：个人实盘决策信任闭环 — 分层数据可信度胶囊、`Manual`/`Paper` 派息与 `财税〔2015〕101号` FIFO 红利税、TWR+XIRR 双收益与 7 项资金守恒（含 `local-206` B2 原始价回撤重放）、`09:20` 竞价复核、整手诊断与代际重算 Diff | `ready-for-agent` · 终局收官票 | Blocked by [local-203](tickets/local-203.md)、[local-204](tickets/local-204.md) |

---

## 二、已完结核销与候选池并入裁决留档

2026-12-19 大清洗及 Phase G1–G3 复核出的已完结批次与独立微修复均已按维护者裁决核销或吸收进主线规格，不再保留碎片跟进票：

- **`local-218`（Phase G2：五域存储代码接缝正交拆分、`InstrumentMicrostructure` 与 `workstation.sqlite` `v6` `STRICT` 净化去版本化，已合入并完成本机实盘升库签收核销）** & **`local-219`（Phase G3：Pre-`v0.1.0` `/api/v1` 契约一次性净化，已合入并完成本机实盘发布签收核销）**：
  - `local-218`（G2A/G2B/G2C）随 PR #85（`f720cbe7a`）合入 `main`；`local-219`（G3A/G3B/G3C、OpenAPI 路径 217→174 / 操作 255→208 / Schema 901→768、Google AIP-140 `0..1` 量纲、正交 9 资源域、统一 `QueryClock`/`Idempotency-Key`、RFC 9457 `422` 明细、永久守门测试 `test_openapi_naming_and_aip140_standards.py` 及三轴评审修复）随 PR #86（`61014ba2c`，远端 29/29 门禁全绿）合入 `main`。
  - 2026-12-21 本机实盘升级签收：先完成升级前全量热备 `ditto-full-20261221T010234195435Z.tar.gz`（SHA-256 `e9a5a8c2...`）并在隔离副本预演零误差通过；停服执行 `reference.sqlite` `v1→v2`（`STRICT`、3 表行数 100% 守恒：`instrument_master=8,287` / `instrument_alias=248` / `trading_calendar=6,574`）与 `workstation.sqlite` `v5→v6`（耗时 **0.230s**、77→56 表清退全部 21 张退役 v1 表、自动落盘 `workstation_v5_to_v6_20261221T010347293393Z.sqlite` 预迁备份、业务表 `backtest_runs=47` / `universes=4` / `universe_constituents=11,862` 100% 零损）；切换 `org.ditto.workstation` 至 `/Users/chevy/.local/share/ditto/releases/61014ba2c` 后验证 `/readyz`（`workstation_db v6` / `reference_db v2` / `lake_catalog_db v1` / scheduler running）、`/api/v1/system/status`（`git_sha=61014ba2c...` + `X-Request-ID`/`X-Trace-ID`）、旧 `/api/v1/status` 404、SPA `/` 200 HTML、`/api/v1/system/data-health` **27/27 `ready`**、7 条规范 G3 端点 200 OK 及 RFC 9457 `422`（`#/account_id`）；独立 `ditto data doctor` `ok: true`（`4.82 MB / 50 MB`、109/109 Parquet 0 错、`non_null_sla` pass）与升级后 `core` 热备 `ditto-core-20261221T010505595213Z.tar.gz` 验签通过。随本批清空 `contracts/openapi/approved-breaks.yaml`、核销两票退出工作树（原文永久留存于 `git show 61014ba2c:docs/tasks/tickets/local-21{8,9}.md`），正式解锁双轨 Frontier 票 [local-202](tickets/local-202.md) 与 [local-204](tickets/local-204.md)。

- **`local-217`（Phase G1：Data Lake v2 全 27 表 `<domain>_<entity>_<grain>` 表名与全湖 50+ 字段金融英文规范化、`smart_pledge_margin` 拆表、`LakeFieldContract` Parquet 血缘元数据与离线 `< 5s` 原子迁移器 `ditto ops migrate-lake-schema`，已实现合入并完成 T4 实机切表核销）**：T1–T3 代码、27 表声明式 `LakeFieldContract` 注册表、Parquet footer 血缘元数据烙印与校验、`eq_margin_daily` / `corp_equity_pledge_weekly` 正交拆表、只读旧 DSL 别名归一化、离线原子可回滚迁移器与三轴审查修复已随 PR #83（`3be5894c5`）合入 `main`（远端 29/29 门禁全绿）；T4 本机停服执行 `ditto ops migrate-lake-schema --state-root .../data --yes` 在 **4.22 秒**内完成 57 → 62 分区（15,090,746 行）无损切换与 SQLite catalog 单事务迁移，独立 `ditto data doctor` 62/62 Parquet 0 错、`watermarks=27/27`、`non_null_sla` 全过、二次运行返回 `NOOP_ALREADY_MIGRATED`，并已发布切换 `org.ditto.workstation` 至 `3be5894c5` 验证 `/readyz` 与 `/api/v1/system/data-health` 27/27 `ready`（详见 [实机签收证据 Section 6](../evidence/2026-12-19-lake-v2-26-table-audit/README.md#6-phase-g1-local-217-2627-表规范化与-t4-实机切表签收结果)），正式核销退出工作树并解锁 `--start-year 2010` 全史回补与 `local-218`。

- **`local-212`（Data Lake v2 全 26 表数据保证加固、Tushare 规范对齐与 `smart_holder_trade` 治理总纲父票，已完成全部三批实施与终验核销）** & **`local-215`（Batch C P1/P2：财报修订 PIT / TTM 数学深化、15000 积分跨资产补齐、LEAN 双价模态 `raw_close`、ArcticDB/Polars `scan_parquet` 双层读取、`eltdx` 双源核验与 T3.5 `2014–2015` 试回补，已实现合入并核销）**：T3.1–T3.4 代码、DQ 规则与回归测试已随 PR #81（`fbd3bedca`）合入 `main`；本机切换 `org.ditto.workstation` 至 `fbd3bedca`、完成 `index_valuation` 分区迁移与 2026 Batch C 宽表全量复刷后，顺利完成 T3.5 `2014–2015` 两年历史高压试回补（含 `2012–2013` 财报自动预热，总计 26 表 57 分区 `15,072,226` 行，[26 表签收证据 Section 5](../evidence/2026-12-19-lake-v2-26-table-audit/README.md#5-batch-c-local-215-t35-20142015-历史试回补与-2026-全-26-表终验签收结果) 26/26 水位全部 `ready`、全湖 0 主键重复、`<2016` `namechange` ST 100% 命中 `st_5pct`、2015-07-09 51.82% 千股停牌潮 `adj_factor` 100% 覆盖、`<2019-06-26` ETF 100% `rule_fallback`、`equity_financial_ttm` 2014–2015/2026 全指标 `>= 85%`、`index_weights` 100% 落入 `[0.95, 1.05]`、实盘 `eltdx` 复权残差 0 未解释与 52 标 260 根日线 OHLCV 0 偏差、`ditto data doctor` `ok: true` 57/57 Parquet 0 错、`can_trigger=True`、`core` 热备验签通过），并随收尾 PR #82（`97cd79ba1`）补齐 T3.5 暴露的 8 项实盘历史边界修复，正式核销退出工作树并解锁 `local-217`。

- **`local-214`（Batch B P1：ETF / 事件表 / 期指基差官方字段对齐、7 份 DQ YAML 全量重写、公共底座四道防线、`weekly`/`monthly` 唤醒补跑、跨进程分区写锁与 `local-206` B3 回撤 fail-closed，已实现合入并核销）**：T2.1–T2.4 代码、DQ 规则与回归测试已随 PR #79（`090a167c3`）合入 `main`；本机同步生产 DQ 规则并切换 `org.ditto.workstation` 发布后，已完成主档三表校准（439 只退市 ETF 补齐 `delist_date`）、2026 年 9 张 Batch B 核心表全量复刷与 `wave4`/`wave1`/`wave2`/`wave3`/`weekly` 实机验证（[26 表签收证据 Section 4](../evidence/2026-12-19-lake-v2-26-table-audit/README.md#4-batch-b-local-214-2026-事件表--etf--期指基差实机复刷与-26-表-sla-复验签收结果) 26/26 水位全部 `ready`、`ditto data doctor` `ok: true`、跨波次信号门 `can_trigger=True`、`/api/v1/system/data-health` `healthy`、`core` 热备完成），并随收尾 PR #80（`5f46becbd`）补齐实盘复验暴露的 4 项边界修复（FRED `vintagedates` 空窗 HTTP 500 规避、`smart_limit_list` 停牌零收盘幽灵行过滤、`etf_rules` 误归类 10% 指数前缀移除与 `LakeDQGateService` 增量小批次统计 Non-Null SLA 护栏），正式退出工作树并解锁 `local-215`。

- **`local-213`（Batch A P0：`smart_holder_trade` 端到端闭环、实盘 12 项 P0 止血、`PRE_OPEN` 可见性对齐与 2026 全 26 表实机止血签收，已实现合入并核销）**：T1.1–T1.10 代码/契约/测试已随 PR #77（`6d511539c`）合入 `main`；T1.11 已完成本机 `org.ditto.workstation` 发布切换、2024–2025 财报基期补拉与 2026 全 26 表止血重刷（[26 表签收证据](../evidence/2026-12-19-lake-v2-26-table-audit/README.md#3-batch-a-local-213-t111-2026-全-26-表实机止血与-sla-矩阵签收结果) 26/26 全绿、`ditto data doctor` 6/6 `pass`、跨波次信号门 Tier 1 全绿且 Tier 2 零降级、`/api/v1/system/data-health` `healthy`、`core` 热备完成），并随收尾 PR #78（`98a035e5c`）补齐 T1.11 暴露的 4 项实盘边界修复（FRED 2,000-vintage 上限分片与 `api_key` 脱敏、`smart_holder_number` 空值过滤与异常断流告警、`BusinessChecker` 精确零成交与 `unrestricted` 豁免、`stock_daily.yml` `[0.95, 1.05]` 大宗交易折溢价容忍），正式退出工作树并解锁 `local-214`。

- **`local-169`（`verify-push -- --full` 游离检出空范围静默跳过修复，已实现合入并关闭）**：已在 `tooling/agent_harness/runner.py` 修复 `verify_paths()` 与 `_resolve_verify_push_paths()`，确保游离发布检出或零 diff 传入 `-- --full` 时无条件执行完整三段阶梯（`task check`、`task test-system`、`task pit`），空范围不带 `-- --full` 时显式提示 `no checks were run` 及可照抄命令，并在 `deploy/macos/README.md` 与 `docs/runbooks/ops-manual.md` 补齐发布校验说明；同批随 `local-213` Batch A PR 合入 `main` 并退出工作树。

- **`local-206`（`local-201` 评审残余 10 个 B 项，已拆分并入 + 关闭）**：
  - `B3`（`wave2_signal_automation.py` 回撤行情查询异常静默吞错）→ 并入 `local-214` `D2` / `T2.2`（已实现并核销）；
  - `B8`（三份末端标签防碰撞求解器合一）、`B10`（`useInstrumentSearchOptions` 种子 ID 主表名称解析）、`B11`（顶栏健康胶囊 `dataUpdatedAt` 与标的页身份陈旧提示）→ 并入 [local-202](tickets/local-202.md) `S2A`；
  - `B7`（全站剩余 ~30 处 `error.message` 统一接入 `describeApiError` 中文兜底）、`B9`（三份 17 路由清单单源化）→ 并入 [local-203](tickets/local-203.md) `S3C`；
  - `B2`（`Paper` 自动入账公司行为并将策略回撤扫描切回未复权收盘价 + 完整账本重放）→ 并入 [local-216](tickets/local-216.md) `D2` / `T2`；
  - `B5`（内部降级字段 dataclass 轻微重复）、`B12`（`n3` 测试夹具双时钟无跨断言）、`B13`（中间件关联响应头已在 `local-219` `G3C` 统一声明）→ 旧票关闭删除。
- **`local-155`（T+0 隔夜未成交买单余量致清仓卖单被 `NoShortSellCheck` 误拒）** & **`local-150`（`target_diff.py` 最小调仓门槛、同日整手+零股合并单笔计佣与低现金碎单负现金守卫）** → 一并吸收进 [local-204](tickets/local-204.md) `S4A` 执行计划器边界收敛。
- **`local-158`（通用日志脱敏正则 `\?[^\s'\"<>]+` 保守擦除紧贴半角问号后的报错后缀）** → 按安全优先原则 `wontfix` 关闭。
