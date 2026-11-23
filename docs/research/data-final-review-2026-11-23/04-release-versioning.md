# 终审研究④ · 发布与版本：版本化、不可变、混版防护与回退

- 票：[local-086](../../evidence/734-local-handoff/local-tickets/local-086.md) · 父图：[local-082](../../evidence/734-local-handoff/local-tickets/local-082.md)
- 锚：机构级方法论 × 个人级资源（local-082 Notes，2026-11-23 用户裁决）
- 评估人：zcode-agent · 日期：2026-11-23
- 性质：全新独立重评。不沿用 2026-11-20 两份评估（platform-assessment / post-iteration-reassessment）的评分结论；其票面留证与 local-074/076~081 修复链记录仅作证据输入。允许的有界联网取证共 4 次查询（Zipline bundle、DVC、lakeFS），只读探针 6 次，均未写生产数据。

## 一、子面评分表

| 子面 | 三级判定 | 一句话论据 |
| --- | --- | --- |
| 1 · 版本化发布语义（不可变根 + manifest + 行级修订链） | **达到** | 内容寻址对象 + manifest 绑定源观察/映射/规则/代码/环境身份，staging 构建后短事务切换指针，失败只能留不可见孤儿；三次独立全市场构建指纹逐项一致（local-050 L658），语义对齐并超出 Zipline bundle 不变式。 |
| 2 · 混版防护（固定 data_version_ids、无混版门） | **达到** | `BoundPublication` 绑定后不再重解析 latest（canonical_data.py L132-137），EOD `published_inputs` 同批恢复绑定原版本、latest 切换不改输入，账户估值按资产类别各固定一个发布并以单 SQLite 快照联合复核撤销（local-050 L345-347、L430-431）。 |
| 3 · 撤销单元 | **达到（个人级）** | 撤销按整版本执行，同一道门覆盖 latest 与显式 ID，不可手填 ID 绕过；运行开始与产物完成前双重复核（local-050 L94、L265-266），撤销传播到结果/比较/Paper 的反例均有真实存储测试。 |
| 4 · 回退能力 | **基本达到（含一项已裁定已知缺口）** | 版本级回退（保留旧版本重定指针）有实现与两次真实演练；但 C6 正式工作站级回退验收被用户取消、全部物理备份已删（2026-11-23，回收约 18 GiB），当前无任何实存恢复点，且磁盘余量 9.0 GiB 已低于同卷全量备份所需约 9.68 GiB。 |
| **总评** | **基本达到（顶尖个人量化平台标准）** | 版本化纪律、混版防护与撤销语义达到机构级方法论在个人资源下的正确落地；唯一实质缺口是工作站级物理回退点缺失，属用户已裁定的已知缺口，量化见 §三-1 与 §四。 |

## 二、论证

### 2.1 版本化发布语义：不可变根、发布身份与行级修订链

权威实现是 `CanonicalDataService`（`packages/data/src/ditto_data/services/canonical_data.py`）。其发布协议逐条对应 local-050 决定 4/5（L87-88）：

- **发布身份**：`PublicationInputs`（L53-66）绑定源观察集合、带时区 source_cutoff、映射/规则/代码/环境四个 hash 与用途限制；`build_fingerprint` 排除 source_cutoff 实现同内容幂等（L385-398），`version_id` 为完整 manifest 字节的 SHA-256（L422-423），与 frozen_at 或当前时间解耦——正是票面「不能只用 frozen_at 作为内容身份」的落地。
- **不可变发布**：内容对象以摘要命名，`_install` 用 `os.link` 硬链接、已存在即校验字节一致否则拒绝，永不覆盖（L225-237）；分区按年写入、同 `normalized_sha256` 复用旧文件（L535-568）。manifest 损坏/篡改在读回时被 `_manifest` 的摘要校验拒绝（L888-897），有专项测试（`test_canonical_publication.py` L54）。
- **原子切换与半版本不可见**：先装文件再以 `BEGIN IMMEDIATE` 短事务登记版本并切换 per-scope current 指针（L292-319、L599-620）；中断只能留下 staging 孤儿，`prune_orphans` 在发布锁内只清未登记命名文件（L899-942），已登记版本与共享对象保留。发布中/重启/损坏反例见 `test_publication_restart_pinning_recovery_and_corruption`（L250）。
- **双范围成对发布**：夜链收盘发布在 `advance_history.run`（`packages/application/src/ditto_application/processes/ingestion/advance_history.py` L190-236）单个 `publication_batch` 内完成 A 股与 ETF 两 scope 的构建、资格核验、`register_release` 登记与指针切换，保证「两 scope 要么都在要么都不在」；local-081 台账 C4 的双范围提交后中断恢复即建于此。
- **行级修订链**：publication 语义数据集强制携带 `knowledge_date` 列（canonical_data.py L517-519），财务按 cutoff 用 `_resolve_financial_versions` 选修订版本（L201）；源观察档案独立保留每次取得时间与请求（local-050 L324-336）。修订链语义与 Qlib PIT 的「报告期/披露时间/数值三分」同构，且多绑了源快照身份。
- **实测强度**：全市场 14 表、162 分区、6,725 万行的三次独立构建指纹与清单逐项一致（443.97/449.61/417.73 秒），11 月 6 日单日扩窗与全量构建逐文件相等（local-050 L658）；3,122 日全窗回放与 32,242 笔成交落在固定发布上完成（local-050 L656）。

### 2.2 混版防护

- **读侧**：`bind()` 一旦绑定即持有精确 version_id + manifest，latest 永不在使用中重解析（L132-137、L852-886）；显式 ID 与 latest 走同一 `assert_usable` 撤销门（L872）。
- **EOD/信号**：日常运行开始前保存不可变 `published_inputs`，同批重试读原绑定，latest 切换不得改输入、原版撤销则拒绝；Signal Package checksum 含 `data_version_id`，激活前后复核（local-050 L345-347）。
- **账户估值**：Manual/Paper/Model 历史与三方比较统一显式 `data_version_ids`（每资产类别一个固定发布），合并限制并在最终 I/O 后复核全部来源撤销（local-050 L430-445）；契约见 `portfolio_comparison_evidence_contracts.py` L62/L79、`etf_paper_contracts.py` L29-106。
- **反例证据**：`test_unchanged_preparation_verifies_current_bytes_and_revocation`（L167）、`test_availability_rechecks_objects_and_revocation_after_warm_verification`（L219）覆盖热校验后撤销/换版；latest 切换后显式旧版本重放成交、持仓、现金、净值一致的接缝测试见 local-050 L270、L304-308。
- **无混版门的确证**：`assert_usable(version_id, *other_versions)` 在单个 SQLite 读快照内联合校验多版本（L752-755），复合消费（比较、估值、Paper 交接）不能出现「A 表新版本 + B 表旧版本」各自独立判撤销的窗口。

### 2.3 撤销单元

- 撤销是整版本级：`revoke(version_id, reason)` 置 `versions.revoked`（L1300-1309），`current_for_preparation` 自动跳过已撤销指针（L798-808），显式 ID 同门（L872），受限历史估值版本必须显式回放且不能进入正常用途（L875-883，`test_restricted_valuation_requires_explicit_historical_binding` L567）。
- 运行开始与完成前双重复核、运行中撤销结果受限、旧结果重用时显示当前限制——均有真实 SQLite/Parquet 反例（local-050 L265-266、L320、L465-469）。
- 2026-11-20 复评发现的撤销后列表隔离缺口（`EVALUATION_INPUT_REFUSED` 整列表抛错）已在 local-078/080 链修复口径内（2026-11-20 post-iteration-reassessment 留证），当前台账无复发记录。

### 2.4 回退能力：已验证的部分与已裁定的缺口

**已验证的版本级回退**：
- 2026-11-20 生产切换（local-065 L43-44）：旧状态根指针 `2bc15023` 在切换后仍可读回；预置回退路径「重新选定旧根的已验证版本再恢复旧入口」，并有隔离回退演练（移除目标日基准对象后重启拒绝受影响数据，local-065 L39）。
- 2026-11-22 首次真实回退记录（local-078 L120-127）：旧 API 停机等待超时后恢复回退基线 `4480c027d`，07:26:08 读回旧版，待 07:30 例行任务以旧版结束后重试切换通过——一次完整的「失败→回退→重试→成功」实战。
- 2026-11-19 v3 备份恢复演练（备份已删，历史通过）：`7077fb7e` 全窗发布备份 114.72 秒、空目录恢复 172.61 秒、读回 84.93 秒，14 表计数、32,242 笔成交与期末净值一致（local-050 L660）。
- 2026-11-22 C6 同盘隔离演练：原根不可达时 verify 36 PASS、40 已知 WARN、0 FAIL；APFS `clonefile` 使 56 个不可变文件（128 MiB 逻辑）物理只占 0.61 MiB（local-081-validation L114-130）。
- 当前生产根仍保留 5 个已登记版本（探针：`versions/` 下 5 个 manifest，objects 161 个共 806 MiB），坏发布后重定指针到上一版本在数据层可行。

**已裁定的缺口（C6 取消）**：2026-11-23 本地切换时用户取消恢复点要求并指示清除备份：local-076 补偿前工作站备份、11 月 16 日迁移备份、本次 v4 备份与未完成恢复副本全部删除，回收约 18 GiB（local-081-validation L157-160）。台账明确：原正式 v4 实物备份与恢复根已不存在，`data/backups` 无可替代完整清单，D1 固定样本不能提供七库及证据树的物理回退，正式停写/备份/约定故障域恢复/业务读回/RPO/RTO 记录仍为空（local-081-validation L83）。

## 三、差距清单

| # | 差距 | 严重度 × 修复成本 | 建议处置 |
| --- | --- | --- | --- |
| 1 | **无实存恢复点**：全部备份已删，C6 正式验收取消；当前磁盘可用 9.0 GiB（df 探针）低于同卷全量备份需求约 9.68 GiB（两套 SQLite，local-081-validation L126-127），同卷全量备份在不清理前已放不下。 | **高 × 低-中**（不可变树 clone 近零成本，成本集中在 SQLite 与外部介质） | 采纳 §四候选缺陷 1 的最小备份方案：重大持久变更前手动同卷 clone 恢复点 + 外置介质月度全量；写入裁决票由用户裁。 |
| 2 | **RPO/RTO 无量化归档**：C6 要求的停写→API 就绪→完整恢复时长、可能丢失区间记录为空（local-081-validation L83）。 | 中 × 低 | 以本研究 §五估算先行填入运维文档口径，首次真实演练时以实测校正。 |
| 3 | **全盘损失下重放链不复现同版本**：`version_id` 含 source_cutoff（canonical_data.py L422-423），灾难后重取数据产生新观察时间与新版本 ID，旧 run 的 data_version_ids 悬空；源观察 as-of 语义不可重建（local-050 决定 2，L85）。 | 低 × 低（全盘损失时旧 run 亦不存在，无实际消费者受影响） | 记录为设计边界；若采纳外置备份则自然消除。 |
| 4 | **撤销粒度为整版本**：无法只撤销单数据集/单分区而保留其余。 | 低 × 中 | 个人规模下整版本撤销+新版本重发布是正确最小实现；出现需局部撤销的真事故再评估。 |
| 5 | **release_registrations 台账自下一版发布起才生效**：生产 catalog 现仅有 `versions`/`current` 两表（探针），11-23 夜链将是首个带登记的自然发布；历史版本的登记时间依赖 operations 日志。 | 低 × 已修复待自然样本 | 随 C1 自然夜链验收自动闭合，无需额外工作。 |
| 6 | **版本保留无自动策略**：旧版清理靠离线维护窗口人工执行（local-050 L697-699），无引用图/GC。 | 低 × 低 | 个人规模可接受；保留版本数 > 20 或磁盘压力时再引入最小引用清点。 |

## 四、候选可接受缺陷

| 缺陷 | 触发条件（升级为必修） | 复核时点 |
| --- | --- | --- |
| 1 · 无定时备份/无实存恢复点（C6 已取消） | ① 磁盘可用 < 12 GiB 且无法清理；② Paper/Manual 账本开始承载不可重建的真实决策记录（当前仅模拟与手工基线）；③ 连续两次重大持久切换无恢复点；④ 外置介质到位前发生任何一次坏发布事故 | 2026-11-24 晨（11-23 夜链 + Fuyao 首个自然样本落地后）与裁决票 local-092 签署时 |
| 2 · 撤销粒度为整版本（见差距 4） | 出现单表缺陷需撤销而其余表昂贵的真事故 | 首次真实撤销事件复盘 |
| 3 · 版本保留人工清理（见差距 6） | 保留版本 > 20 或磁盘可用 < 10 GiB | 每次季度维护窗口 |
| 4 · 灾难重建的新版本 ID 语义（见差距 3） | 用户开始依赖跨灾难的结果身份连续性 | 仅在采纳外置备份被否决时 |

## 五、「无回退点」残余风险量化（C6 已知缺口）

**场景 A · 逻辑损坏/坏发布（概率最高）**：canonical 层自愈——旧版本 manifest+objects 仍在盘（当前 5 版共存），重定指针或幂等重发布即可回退；分区内损坏在消费前被字节校验拒绝（`test_verified_scan_*`）。RTO ≈ 分钟级。**此场景不需要备份**，不可变设计本身就是回退点。
**场景 B · catalog/库文件损坏（中概率）**：`recovery_manifests` + `prune_orphans` 支持离线核对重建登记（canonical_data.py L944-958、L899-942），重启/恢复/损坏反例有测试覆盖（L250、L381-419）；metadata 主库 5.0 GiB 的 SQLite backup 实测约 71 秒/5 GiB（local-050 L392）。RTO ≈ 0.5-2 小时人工介入。
**场景 C · 整盘故障（低概率 × 高影响）**：全根 15 GiB 丢失后重建成本——
- 重取数据：Tushare 全市场日线/复权/停牌/涨跌停 + 财务三表 + 分红约 13 年 × 5,800+ 成员（当前 provider_payloads 6.0 GiB、source_observations 697 MiB）；受积分限速，估 0.5-2 天。
- 本地重建：全市场规范构建中位约 400-444 秒/次（local-050 L658、L672），预热与源归并占大头；全窗策略重放 4,619 秒/3,122 日（local-050 L656）。
- **不可重建项**：Paper/Manual 账本与 Agent 状态（真实用户动作，RPO=∞）；源观察档案的原始 as-of 时间（重取后 knowledge_date 全部变为重取日，严格 PIT 历史资格作废、只能按受限历史重建）；22 份停牌公告/58 份发行人原件需从交易所 URL 重取（可重取但观察时间失真）。
- 合计 RTO ≈ 1-3 人日（普通研究恢复），账本永久丢失。
**替代手段建议（不预设结论，供裁决票裁）**：
- 方案一（最小，防场景 A/B 已冗余、主要补 C）：重大持久变更前手动同卷恢复点——不可变树 `clonefile`（实测 128 MiB 逻辑→0.61 MiB 物理）+ SQLite `sqlite3 .backup`（约 70 秒/5 GiB）；需先清理出 ≥10 GiB。成本：每次约 15 分钟停写。
- 方案二（推荐）：方案一 + 外置 SSD 月度全量（Time Machine/rsync），一次性硬件约 400-800 元（远低于 <2,000 元/年预算锚），月度约 30-60 分钟。消除场景 C 的账本丢失。
- 方案三：维持现状，接受场景 C 的 1-3 人日重建与账本永久丢失风险（当前账本仅模拟/手工基线，实际损失有限——但该前提会随真实 Paper 使用失效，见候选缺陷 1 触发条件②）。

## 六、业界锚引用（有界联网，仅方法论锚，不引入新组件）

- **Zipline Reloaded bundles**：按摄取时间戳的不可变数据包，`--bundle-timestamp` 选择旧包复现回测，摄取失败不落半成品，`clean --keep-last` 管理旧版空间。Ditto 的 staging+短事务+内容寻址+撤销门在不变式上对齐并在身份绑定上更严格（绑源观察/规则/代码/环境，而 bundle 仅按时间戳）。[zipline bundles](https://zipline.ml4trading.io/bundles.html)
- **DVC**：以 Git 提交记录数据版本、`checkout` 恢复旧版，但旧版可取回性完全依赖本地/远端缓存对象仍存在——与 Ditto「不可变对象在盘即可回退、删盘即无」同构，印证已知缺口 1 属于版本化工具的通用边界而非 Ditto 特有缺陷。[DVC versioning](https://doc.dvc.org/use-cases/versioning-data-and-models)
- **lakeFS**：对象存储上的 Git 式 branch/commit/revert，零拷贝分支与原子快照，rollback 能力超出常规备份窗口。Ditto 不做多写者/分支实验（个人单写者已足够，local-050 决定 20 升级条件仍有效），但其「恢复依赖远端副本」的前提同样指向外置介质。[lakeFS glossary](https://docs.lakefs.io/resources/glossary) · [lakeFS 版本控制实践](https://bauplanlabs.com/agentic-resources/bauplan-vs-lakefs)
- **Qlib PIT**（沿用既有锚刷新语境）：报告期/披露时间/数值三分存放以支持历史时点读取，与 Ditto 行级 knowledge_date + 修订链同构。[Qlib PIT](https://qlib.readthedocs.io/en/stable/advanced/PIT.html)

## 七、证据引用

**票面**（`docs/evidence/734-local-handoff/local-tickets/`）：
- local-086.md L13（Question 与 C6 已知缺口定性）、L17-20（取证指路）。
- local-082.md L18（对标锚）、L19（全新评估）、L20（有界联网与只读探针授权）、L23（可重开后置裁决含定时备份）、L25（研究正文位置）。
- local-050.md L87-88（发布身份/协议决定）、L94（撤销决定）、L99（保留与恢复决定）、L270/L304-308（latest 切换后旧版一致）、L324-336（原始观察留存）、L345-347（EOD published_inputs）、L392（5 GiB SQLite backup 70.9 秒）、L430-445（账户估值 data_version_ids 与撤销复核）、L656（3,122 日全窗回放 4,619 秒）、L658（三次构建 443.97/449.61/417.73 秒、增量 432.86 秒）、L660（v3 备份 114.72/172.61/84.93 秒）、L666（清理 74 目录 54 旧版 12.1 GiB）、L672-674（9bbd2627 构建 399.71 秒、2.72 GiB 备份移除）、L697-699（不创建定时备份、旧版离线清理）。
- local-065.md L35（回退重选旧根已验证版本）、L39（隔离回退演练）、L43-44（2026-11-20 生产切换与旧指针可读）。
- local-078.md L120-127（2026-11-22 首次真实回退与重试切换、切换耗时 37.21 秒）。
- local-080.md L128（C6 验收条件原文）、L207（C6 台账：物理备份已删除）、L256（工作站恢复配方 47 集成回归）。
- local-081.md L9（Blocked by：用户允许跳过 C6、要求删除备份）、L106（C6 定义）。
- local-081-validation.md L83（C6 现状：v4 备份不存在、无 RPO/RTO）、L114-130（同盘恢复点演练：36 PASS/0 FAIL、clonefile 128 MiB→0.61 MiB、两套 SQLite 9.68 GiB、余量 2.68 GiB）、L147-160（2026-11-23 切换 `3835e0495`、取消恢复点、删除四类备份、可用空间约 18 GiB）。

**代码**（均为当前 main 实测读取）：
- `packages/data/src/ditto_data/services/canonical_data.py` L53-66（PublicationInputs 身份）、L132-137（BoundPublication 不重解析）、L201（财务修订 as-of）、L225-237（`_install` 永不覆盖）、L292-319（publication_batch 短事务）、L330-440（publish_from staging→登记→切指针）、L517-519（knowledge_date 强制）、L570-597（catalog 初始化）、L599-686（登记与 release_registrations）、L752-755（单快照联合撤销校验）、L798-808（跳过已撤销指针）、L852-897（bind 与 manifest 完整性）、L899-958（孤儿清理与恢复 manifests）、L1300-1309（revoke）。
- `packages/application/src/ditto_application/processes/ingestion/advance_history.py` L190-236（双范围成对发布与登记）。
- `packages/application/src/ditto_application/processes/execution/prepare_strategy_inputs.py` L104-138、L239、L429-450（单日策略/EOD 版本绑定与恢复一致性）。
- `packages/application/src/ditto_application/queries/portfolio_comparison_evidence_contracts.py` L62/L79（data_version_ids 契约）；`packages/application/src/ditto_application/etf_paper_contracts.py` L29-106（Paper 交接版本契约）。
- `packages/data/tests/integration/test_canonical_publication.py` L54/L167/L219/L250/L335/L381/L419/L567/L709（篡改拒绝、撤销复核、重启恢复、未来修订、孤儿清理、受限回放、批次资格）。

**只读探针**（2026-11-23，本机）：
- `data/canonical/`：versions 5 个 manifest（90 MiB）、objects 161 个（806 MiB）、staging 0B；catalog 现行指针 `csi_a_share→fc5def7b…`、`csi_etf_broad→26d7a893…`，5 版本均未撤销；表仅 `versions`/`current`。
- `data/backups/` 为空目录（mtime 2026-11-23 00:31，与备份删除时刻一致）。
- 数据根 15 GiB：provider_payloads 6.0G、metadata 5.0G、capital 922M、source_observations 697M、market 476M、operations 195M、fundamental 276M、trading 84M。
- 卷可用空间 9.0 GiB（95% 已用），低于 local-081-validation L126 实测的同卷全量备份需求约 9.68 GiB。

**联网来源**：见 §六内联链接（Zipline / DVC / lakeFS / Qlib）。
