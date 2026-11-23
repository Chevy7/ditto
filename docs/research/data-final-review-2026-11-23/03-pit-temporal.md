# 终审研究③ · 时点正确性：PIT、截止传播与修订链

日期：2026-11-23。性质：数据侧终审九维之三的全新独立重评（local-085）。对标锚为 2026-11-23 用户裁决的「机构级方法论 × 个人级资源」：PIT 纪律、修订链从严，不追商业数据广度。本报告不沿用 2026-11-20 两份评估（`2026-11-20-ditto-data-platform-assessment.md`、`2026-11-20-ditto-data-maturity-assessment.md`）的评分结论，其票面留证仅作证据输入。

核查基线：本地工作树 `3835e0495`（2026-11-22，含 local-078/079/081 修复链）。验证探针：`uv run --no-sync pytest -m pit -q -n0 --no-cov` 于 2026-11-23 实跑，**1028 passed / 17845 deselected，220.13 秒**。涉时间语义，已按规约先读 `.agents/skills/ditto-pit-safety/SKILL.md` 与 `references/pit-contract.md`。

## 1. 子面评分表

判定三级：**达标**（机构级方法论已落地且全链 fail-closed）/ **基本达标**（机制在，覆盖或证据有界）/ **缺口**（存在实质漏洞或未闭环）。

| 子面 | 判定 | 一句话论据 |
| --- | --- | --- |
| S1 无未来信息倒灌（查询/窗口/join/回测全链） | **达标** | 四轴模型 + 三列闸门（knowledge≤cutoff ∧ effective_from≤as_of<effective_to）+ shift(1)/左闭窗口 + 18:00 同日知识规则 + T+1 执行因果，全链 fail-closed 无发现反例入口，1028 项 PIT 哨兵回归全绿。 |
| S2 knowledge date 与 publication cutoff 传播 | **达标** | `PITQueryContext` 强制时区感知且 `publication≤knowledge≤as_of`；Agent 合同同序校验；API 全数据面 `ReadSemantics` 三值显式标注；快照选择「observed 且 completed 均不晚于 cutoff」（T4 修复后与窗口无关）；两融/北向按交易所披露制度校准可知时间。 |
| S3 修订链（行级修订、观察档案 vs 修订原料语义） | **达标** | 财务按披露键（ticker, report_date, knowledge_date）收敛、receipt 证据定可见上界（max(披露锚, 观察次日沪时)）、同刻冲突值 fail-closed；601939 公告变体「经济事实键+时间戳选晚」有全池 2,618 组实证；观察档案与修订原料两轴在代码中显式分离。 |
| S4 冻结层每 run PIT 钉死 | **达标** | 运行启动绑定内容寻址 `version_id`，普通/重建回测删除可变 latest 回退，latest 中途切换不改已绑定输入，撤销在开始/执行/持久化/导出各点复核，重放仅接受原运行版本。 |
| S5 读时 SCD2 映射归一 | **达标** | 半开区间统一（`effective_from≤as_of<effective_to`，NULL 开放）；身份投影「观察时间即知识时间」诚实建模；成员判定 `get_members_at` 用 15:00 收盘 + 披露时刻取大且拒绝无时区 cutoff；未解析身份剔除而非猜测。 |

**维度总评：达标（A）**。五个子面全部达标；差距清单全部为低/中严重度的诚实阻断或源端证据边界，无未来信息倒灌类缺陷。PIT 放行底线（无未来信息倒灌不可接受缺陷化）在本基线上成立。

## 2. 论证

### 2.1 S1 无未来信息倒灌

**查询层**。通用读侧 `PITQueryService.query` 是三轴合一的权威实现：`event_time<=as_of ∧ published_at<=publication_cutoff ∧ available_at<=knowledge_cutoff`，同时校验行级 `source_snapshot_id ⊆` 上下文快照集合、`dataset_version` 精确匹配、五个 PIT 必需列任一为 NULL 即 ValueError（`packages/data/src/ditto_data/query/service.py:14-88`）。上下文构造点强制 `publication_cutoff ≤ knowledge_cutoff ≤ as_of` 且三者必须时区感知（`packages/data/src/ditto_data/query/contracts.py:47-59`）——与 pit-contract「缺任一维度 fail-closed、禁止回退 latest」逐条对应。SQLite 表读取器把披露锚固化成三列闸门（`knowledge_date<=? AND effective_from<=? AND (effective_to IS NULL OR effective_to>?)`，`packages/data/src/ditto_data/storage/base/sqlite_table_reader.py:29-57`）。

**窗口与滚动**。因子表达式算子层面执行 pit-contract 的两条防御：点计数滚动一律先 `shift(1)` 再 roll（`packages/features/src/ditto_features/expression/codegen/_ts_operators.py:56-103`，注释明确「Expr.rolling_rank 无 closed 参数，shift 是唯一防线」）；时间索引滚动默认左闭（`packages/data/src/ditto_data/helpers/pit/policy.py:12-34` `RollingWindowClosed.LEFT` 为默认且 `is_pit_safe_closed` 白名单只有 LEFT/NONE）。`filter_by_knowledge_date` 的 trade_date 回退必须显式传 `UnsafeResearchTimePolicy.ALLOW_TRADE_DATE_FALLBACK`，否则 ValueError（`packages/data/src/ditto_data/helpers/pit/dataframe.py:58-84`）——unsafe 路径 opt-in 而非默认。

**回测与执行因果**。回测引擎 `knowledge_lag_days=1`，T 日决策只信 ≤T-1 知识；行级 bar `trade_date < as_of_date` 严格小于（`docs/data/pit-time-semantics.md` §2.4 带行号证据）。活车道同日知识行（kd==trade_date）在 18:00（`_BAR_PUBLICATION_TIME`）前视为未发布。ETF Paper 链三 cutoff 因果序 `signal≤reference≤execution` 且 execution 必须晚于收盘（`_follows_close`，#304/#306 裁决）。EOD 次日建议显式传递「不晚于实际当前时刻/D 日结束」的截止，D+2 才发布的 D+1 状态不能用于 D 决策（local-050 记录提交 `21676a78`）。选股消费财务因子按公开时间参与（#804），四组 PIT 对照单测（公告门控/报告期≠可知日期/晚修订切换/未来哨兵）在生产库核实的多披露形态上建模。

**可知时间口径的披露制度校准**。两融/北向的 knowledge_date 不是机械 T+1：按交易所「开市前公布前一交易日数据」制度取下一 A 股交易日（周五数据下周一可知），北向 2024-08-19 起按 HKEX 季度披露日历（季末后第 5 个北向交易日），日历覆盖不足 fail-closed、表外季度 fail-safe 推迟并响亮提示（`packages/application/src/ditto_application/processes/ingestion/knowledge_date_policy.py:1-167`，#658 B1E/#693）。这是机构级方法论在个人平台上的典型落地——宁可推迟可知性，不伪造早于发布的知识时间。

### 2.2 S2 knowledge date 与 publication cutoff 传播

**消费面语义标注（#628 P4）**。API 层定义 `ReadSemantics = Literal["latest_available","pit_asof","frozen_snapshot"]`（`apps/backend/src/ditto_apps/models/common.py:13-17`），bars/ETF NAV/资金流/两融/期货/宏观等非 PIT 表面逐一 docstring 声明 `latest_available` 并在响应内联（如 `apps/backend/src/ditto_apps/api/routes/market.py:306-427`）；财务端点行级透出 `knowledge_date/effective_from/effective_to` 版本轴；标识符解析失败 404（原静默空列表）。非 PIT 表面是「受限研究」显式语义而非伪装成 PIT——这是「不泄漏」与「不撒谎」的双重满足。

**快照截止绑定（T4 修复）**。`observed_snapshot_ids` 要求快照 `created_at≤cutoff`、观察事件 `observed≤cutoff`、COMPLETE 证据 `completed_before=cutoff` 三者同时成立（`packages/application/src/ditto_application/catalog_freshness.py:522-556`）；`_overlaps_request_window` 窗口为 None 时仅放宽范围筛选、不放宽观察/完成截止（`:587-595`）——2026-11-20 评估发现的「共享无窗口解析可选入截止后才完成的快照」已在 local-074 T4 修复并经验证。聚合身份 `snapshot-set:sha256:*` 稳定（`:598-606`）。市场上下文强制时区感知 cutoff（`:567-568`）。

**Agent 合同**。`TemporalToolContext` 校验 `publication_cutoff ≤ knowledge_cutoff ≤ decision_time` 且 UTC 归一、乱序即 ValueError（`packages/agent/src/ditto_agent/contracts/temporal.py:59-86`）——时间参数不是可省略的提示而是结构化合同。

**发布侧**。`PublicationInputs.source_cutoff` 必须时区感知（`packages/data/src/ditto_data/services/canonical_data.py:68-73`「Never interpret an ambiguous local receipt time as a cutoff」）；EOD 运行前保存不可变 `published_inputs`，信号包 checksum 含 `data_version_id`，sizing 与行情/状态读同一发布。

### 2.3 S3 修订链

**财务修订（两层版本 + 行级链）**。PIT 读取器 `_finalize` 按 `fact_key_columns` 收敛到 knowledge 最新可见版本（并列取 `effective_from` 更晚，再并列取 `version_tiebreaker`），输出确定性排序；非 PIT 读取不收敛，保留版本史（corporate_actions 契约）——「消费收敛、档案保史」分离（`sqlite_table_reader.py:110-159`，#628 P4）。冻结链 `_resolve_financial_versions` 以披露键 `(source_ticker, report_date, knowledge_date)` 绑定 receipt，`knowledge_date = max(披露锚, 观察次日上海日)`——首份留存值也受观察证据约束，晚到的同披露修订不回溯覆盖；同一 receipt 时刻同披露键出现冲突值直接 `AppBuilderError`（`packages/application/src/ditto_application/processes/ingestion/frozen_history.py:201-253`）。跨拉取窗（含跨周末）公告按披露键归并不再静默剔除（#765 F1，提交 `045252c37`）。真实重述链已有生产样本：600753.SH 2025 半年报原始报告、4 月差错更正、6 月调整后报表三段独立证据，EPS 按公开时序 0.032→0.033 切换（`docs/data/pit-time-semantics.md` #765 节）。

**公告变体冲突键（local-028）**。601939 形态（经济事实全同、仅实施公告日双版本）按「经济事实键+时间戳选晚」坍缩，经济事实差异仍 fail-closed；全池横扫 2,618 组变体被该语义放行，同时暴露 ~1.1k 组 null≡0.0 孪生与 53 组真经济冲突进入阻断台账（诚实阻断而非静默合并）。对抗轴验证「选晚的 imp 不可能越过冻结端点」（`docs/evidence/734-local-handoff/local-tickets/local-028.md:14-52`）。

**观察档案 vs 修订原料**。摄取侧留存完整原始 data 字段（内容 SHA 去重 + 每次观察独立身份），snapshot 与 acquisition 分离（local-050 2026-11-17 原始观察批）；`historical_universe` 的两个投影函数把「供应商快照」诚实投影为「观察时间即知识时间」的区间（`project_daily_status_intervals`/`project_basic_master_intervals`，`packages/data/src/ditto_data/services/historical_universe.py:22-133`）——今天取得但只有当前值的 roster，不会伪装成当年可知。历史重建车道（#751/#752）明确「无法证实历史原始版本完整性时，报告仍为受限研究，不认证历史持有能力」。

### 2.4 S4 冻结层每 run PIT 钉死

`CanonicalDataService` 以内容摘要为 `version_id`，运行显式 `bind(version_id)`；普通回测与重建回测统一显式绑定已发布版本，删除可变行情/财务回退（local-050 2026-11-17 统一批）；latest 指针两次真实成交间切换后，显式原版本仍保持成交、持仓、现金与净值一致（真实 SQLite/Parquet 接缝验证，local-050「当前运行重放身份闭环」节）。撤销门覆盖 latest 与显式 ID（不能手填绕过），运行开始/执行中/产物完成/导出序列化后各点复核（local-050 测试决策 11 + 2026-11-18 研究快照批：导出先发布数据、复核资格、最后发布 sidecar）。因子物化绑定精确发布，缓存键含全部时间可见性输入，run/state/checkpoint 在最终撤销复核后同事务提交。Sizing/来源证据/最终激活与信号包同版（EOD 固定发布输入批）。

### 2.5 S5 读时 SCD2 映射归一

半开区间是全库统一约定：SQLite 读取器、`visible_history` 三列闸门（`historical_universe.py:136-175`）、冻结成员区间（#752 按 `effective_from≤trade_date<effective_to` 逐日取成员，不以当前开放区间覆盖过去）。身份解析按交易日逐日 `resolve_instrument`，未解析身份整批剔除不猜测（`historical_universe.py:33-36` docstring + `drop_nulls("instrument_id")`）。指数成员判定 `get_members_at` 拒绝无时区 cutoff、未来生效行不进入当前决策、生效/退出时刻取 `max(15:00 收盘, 披露时刻)`（`packages/data/src/ditto_data/helpers/pit/membership.py:9-36`：`membership_close`=15:00 上海收盘，`membership_transition` 有观察值时取 max）——#452 的「官方无公告时刻则不伪造、以观察事实 as-of」语义在这里闭环为可判定规则。`IndexCompositionReader` 返回「截至 as_of 已入库的最近一次观察快照」（`storage/capital/index_composition/index_composition_reader.py:13-43`）——观察事实语义而非虚构公告轴。行业分类已进入发布清单（`processes/ingestion/advance_history.py:103` `include_classification="industry_mapping" in previous.manifest.datasets`），保留真实 `knowledge_date`、分类版本与生效区间（local-050 2026-11-17 行业分类批），pit-time-semantics §1.4 中「#801 行业分类未进历史冻结」的记载相对 canonical 车道已过时。

### 2.6 横向对抗面：截止传播漏网入口逐一排查结论

| 入口 | 排查结论 | 证据 |
| --- | --- | --- |
| 新消费面（technical_analysis / Agent 工具） | 无漏网。technical_analysis 路由要求 body 携带 `as_of/knowledge_cutoff/publication_cutoff`（`apps/backend/.../routes/technical_analysis.py:46-57`）；Agent 走 `TemporalToolContext` 合同（见 §2.2）。 | 代码直查 |
| API 直读 | 无未标注表面。所有非 PIT 数据端点 `ReadSemantics` 三值显式声明 + 响应内联 `read_semantics` + 覆盖限制 `data_coverage` 传播至降级文案与导出链（#628 P4；`docs/data/pit-time-semantics.md` §2.6）。 | 代码 + 文档 |
| CLI 查询 | 无漏网。`query/*` 命令 `--as-of/--date` 必填；fundamental CLI 显式输出 `read_semantics: disclosure_observations` 并警告「announcement_cutoff 不是冻结快照」（`apps/backend/.../cli/commands/query/fundamental.py:41-76`）。 | 代码直查 |
| 研究导出 | 无漏网。因子评价 CSV 每行携带样本身份、来源逐条列于同一 CSV（T8：3,122 行 + 7,620 条来源引用实测）；快照保存/导出在发布后、序列化后复核固定身份与撤销状态。 | local-074 T5/T8 + local-050 2026-11-18 批 |
| Paper/估值/次日建议 | 无漏网。三 cutoff 因果序 + `_follows_close`；估值按请求截止读 D+1 事实不倒签 D 日可知性；账本查询 `recorded_through` 前缀拒绝超时事件。 | pit-time-semantics §2.2 + local-050 账户估值批 |
| Agent 市场上下文 | 无漏网。tz-aware cutoff 强制；快照聚合在 observed+completed 双截止下（T4 后）。 | `catalog_freshness.py:559-584` |
| 因子物化 | 无漏网。`knowledge_cutoff=request_end` 入 manifest 并入哈希；生产读侧行级 `knowledge_time≤evidence.knowledge_cutoff`；评价标签对齐「完整截面最后披露后的首个收盘」，迟到且被取代的观察丢弃（local-050 2026-11-18 固定因子评价批）。 | pit-time-semantics §2.5 + 票证 |
| 快照重放（provider_snapshot） | **有界不对称（留档非漏网）**：单一 `knowledge_cutoff`、无独立 publication 轴。因该车道 `published_at` 即本地 receipt（ receipt 是真实发布的可证明上界），单轴不弱于三轴，但与通用合同不对称已留档。 | pit-time-semantics §2.3 |

## 3. 差距清单

| # | 差距 | 严重度×修复成本 | 建议处置 |
| --- | --- | --- | --- |
| G1 | 完全平局孪生行按输入序存活（local-028 预存项）；capital_flows 平局哈希 polars 版本敏感（`adapters/capital_flows.py:75-76` 自述） | 低 × 低 | version_tiebreaker 机制已存在；polars 升级时对存量做等值对拍即可。纳入残余计划最低优先级。 |
| G2 | 源端形态阻断台账未清零：~1.1k 组 null≡0.0 事实孪生、53 组真经济冲突（local-028 横扫）；公告窗口迟补/NULL-ann_date 缺口不能被认证掩盖 | 低 × 中 | 均为诚实 fail-closed，不产生错误结果。保留台账，按源方答复/补证逐族裁决，不批量合并。 |
| G3 | 公司行动只有供应商观察，缺稳定事件/修订身份；同日同型记录不能充当同一事件的修订链（pit-time-semantics §2.6） | 低 × 中 | 观察截止 + 公告截止双闸已保证不泄漏；缺陷在修订语义粒度。事件身份建模待真实消费需求触发。 |
| G4 | index_constituent 未接摄取；index_weight 无公告可知性轴（#452 设计取舍：官方无公告时刻，不伪造） | 低 × 中 | 现行「观察事实 as-of + 15:00 收盘生效」是可辩护口径。若未来有指数调仓公告数据源再升级。 |
| G5 | 快照重放车道无独立 publication_cutoff（与通用三轴合同不对称，已留档） | 低 × 低 | 当前 receipt=published_at 上界语义下不弱化安全性。可在文档对齐后按通用合同补第三轴，非必须。 |
| G6 | 回补时代无逐日版本史，轻度前视不可消除（pit-time-semantics §1.4；靠 force 重拉 `VERIFY_IDENTICAL` 稳定性缓解） | 中 × 高 | 系统已按「受限历史研究」降级处理（不认证严格 PIT），属数据证据边界而非机制缺陷。见候选可接受缺陷 A1。 |
| G7 | 部分财务历史只有 latest 值+原公告日、无逐次修订史（严格研究资格受源版本覆盖限制） | 中 × 高 | fail-closed 不认证，不产生错误结果；范围收窄披露。见候选可接受缺陷 A2。 |
| G8 | 名称/ST 历史 `recorded_at` 只在行字典不落列（`name_history_writer.py` 仅作回退）；可知时间 provider 公告日优先、缺省回退本地时钟 | 低 × 低 | 回退方向保守（receipt 上界，只会推迟可知性不前视）。落列改造可选。 |
| G9 | forecast/express knowledge=采集日（`date.today()`）、macro 缺省今天 | 低 × 低 | 同为 receipt 上界，保守方向。无需处置，仅记录口径。 |

无高严重度差距。G6/G7 是「源端证据决定资格」的边界（与 2026-11-20 评估的实证一致），机制侧无动作可消除，只能采购修订历史或维持受限披露。

## 4. 候选可接受缺陷

| # | 缺陷 | 触发条件 | 复核时点 |
| --- | --- | --- | --- |
| A1 | 回补时代（历史一次性补齐窗口）无逐日版本史，窗口内修订不可重建，该段研究只能受限历史、不能认证严格 PIT | 用户需要将该时段用于严格 PIT 研究/晋级，或采购到逐日 vintage 数据 | 数据源采购决策时；或 local-092 裁决签署时按「临时评分+显式挂起」登记 |
| A2 | 部分财务字段缺逐次修订史（仅 latest+原公告日），严格财务策略资格按可证明范围收窄 | 选定严格财务策略旅程（local-074 T11）需要该字段的完整修订链 | T11 开工时逐字段核验；或修订历史数据源到位时 |
| A3 | 非 PIT 表面（bars/ETF NAV/资金流等 `latest_available`）依赖标注与使用纪律，用户误用作决策输入时无技术阻断 | 出现将 latest_available 表面接入决策/Paper 链的代码改动（当前无此消费者） | 任何把 `read_semantics=latest_available` 端点接入决策车道的 PR 评审时 |

A1/A2 的共性：**缺陷形态是「可知范围收窄 + 显式受限」而非「错误结果」**，符合放行底线（无未来信息倒灌）。

## 5. 业界锚引用

- [Qlib PIT 官方文档](https://qlib.readthedocs.io/en/stable/advanced/PIT.html)：文件式 PIT，每行 20 字节 `(date, period, value, _next)`——披露日/报告期独立成列，`_next` 链表表达同报告期修订链。Ditto 的对应物是三列闸门 + 披露键修订链 + receipt 上界；Ditto 额外有 Qlib 没有的第三轴（本地观察轴）与快照宇宙绑定。
- [Qlib PIT 采集说明](https://github.com/microsoft/qlib/blob/main/scripts/data_collector/pit/README.md)：数据来自 baostock，官方自警「might not be perfect」，发布日缺失时按 45/90 天日历偏移估算——框架 PIT 能力与数据证据须分别验收。Ditto 对缺证段的处理（受限历史 + 不伪造估算发布日）严于该锚。
- Bitemporal 通用实践（[Aerospike: Bitemporal Data Explained](https://aerospike.com/blog/bitemporal-data)、[DZone: Bitemporality](https://dzone.com/articles/bitemporality-art-maintaining-accurate-databases)、[Time Travel: Two-Dimensional Time](https://www.dataversity.net/time-travel-two-dimensional-time-with-bitemporal-data/)）：双时间轴（valid time × transaction time）、修订 append 不覆盖、可重建任意过去时点视图。Ditto 的四轴模型（事实/知识/系统/版本）超出双时间轴最低要求，receipt-time-never-backfill 原则与 bitemporal「transaction time 是可证明上界」共识一致。
- 前次研究 `docs/research/2026-11-17-pit-release-semantics-evidence.md` 已核验的 Feast PIT join 反例（后补值可能被取回）、Delta/Iceberg time travel 与金融公开时间的区别：本轮结论与其一致并叠加了其后 11-17~11-22 的实施证据。

## 6. 证据引用

票证（`docs/evidence/734-local-handoff/local-tickets/`）：
- local-085（本票）、local-082（对标锚与裁决约束）：`local-085.md`、`local-082.md`
- local-050 设计与实施（两层版本+行级修订链+观察档案语义、PIT 与执行第 8 决定、行业分类知识日、EOD/Paper/估值固定版本、因子评价标签对齐）：`local-050.md:84-99,276-281,430-436,438-486` 等
- local-074（T4 无窗口快照选择修复、T5/T8 因子撤销隔离与导出）：`local-074.md:61,98-99`
- local-028（公告变体冲突键、全池横扫、平局预存项）：`local-028.md:14-52`
- local-079（池外迟到证券不改变池内决策会话）：`local-079.md` Problem Statement
- #628 P4（消费者 PIT lane：修订收敛、覆盖真源、API 语义标注、fail-closed 补口）：提交 `e4a1d9f69`，`docs/data/pit-time-semantics.md` §2.6
- #452（指数权重观察事实 as-of）：提交 `6cc0915e0`，`pit-time-semantics.md` §1.2
- #306（ETF Paper 链三 cutoff 因果序）、#308（图表时间绑定上海决策日）：`pit-time-semantics.md` §2.2、提交 `2b928893f`
- #658 B1E/#693（两融/北向披露制度校准）：`knowledge_date_policy.py:1-28`
- 2026-11-20 评估（证据输入）：`docs/research/2026-11-20-ditto-data-platform-assessment.md`（PIT 与历史修订行、严格时点资格节）

代码（行号为 2026-11-23 基线 `3835e0495`）：
- `packages/data/src/ditto_data/query/service.py:14-88`、`query/contracts.py:44-64`
- `packages/data/src/ditto_data/storage/base/sqlite_table_reader.py:14-159`
- `packages/data/src/ditto_data/helpers/pit/{policy.py:12-103,dataframe.py:37-109,membership.py:9-36}`
- `packages/application/src/ditto_application/processes/ingestion/{frozen_history.py:111-260,knowledge_date_policy.py:79-167}`
- `packages/application/src/ditto_application/catalog_freshness.py:435-606`
- `packages/data/src/ditto_data/services/{historical_universe.py:22-175,canonical_data.py:53-73,metadata/universe.py:60-128}`
- `packages/features/src/ditto_features/expression/codegen/_ts_operators.py:25-103`
- `apps/backend/src/ditto_apps/models/common.py:13-17`、`api/routes/{market.py:306-427,technical_analysis.py:46-57}`、`cli/commands/query/fundamental.py:41-76`
- `packages/agent/src/ditto_agent/contracts/temporal.py:59-86`
- 权威语义文档：`docs/data/pit-time-semantics.md`（核查基线 2026-10-20，§1.4/#801 记载相对 canonical 车道部分过时，已在 §2.5 标注）

验证：`pytest -m pit` 1028 passed（2026-11-23 实跑，输出存本会话日志）；PIT skill 合同 `.agents/skills/ditto-pit-safety/references/pit-contract.md`。
