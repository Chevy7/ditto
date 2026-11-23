# 终审研究·补充 · 02:00 repair 队列积压：机制断点定位与有界修复选项

- 研究票：local-094（父图 local-082，对标锚：机构级方法论 × 个人级资源）。产出为 local-092 残余改进计划 P0 项的规格输入。
- 研究时点：2026-11-23 10:00–12:30（上海）。11-23 夜 21:55 主链与 11-24 02:00 repair 尚未发生，第五节的开盘前预报按现行代码（`3835e0495`）与当前台账状态推算。
- 方法：全部只读。源码按 `3835e0495`（当前 main，也是 11-23 夜 repair 的实际运行版本）阅读，并用 git 历史对照三个夜间版本；`data/metadata/metadata.sqlite` 以 `mode=ro` 打开；Prefect API 只做过滤查询；`data/logs/close-run-*.jsonl` 运行留证；parquet 抽样只读。没有执行任何生产代码路径，没有写任何生产状态。仓库内只新增本报告并更新票面。
- 口径：下文「尝试」指一次 `ingest_date` 调用；「FAIL 键」指台账 `ingestion_log` 中 `status='FAIL'` 的一行，主键为（数据集、来源、交易日）；「空洞」指 `backfill_missing` 判定需要重取的日期。

## 结论

1. **约 6,300 个历史日不是被「重试」的，而是被「空洞扫描 / 晚发布近窗刷新」两个阶段枚举的。** 这两个阶段的待办来源不是失败台账键，而是「当日有没有合格的完成快照」这条证据谓词。该路径不读台账 `attempts`，#623 的三次上限对它完全不生效。运行留证显示，重试阶段三夜的工作量分别是 0 次、1 次、0 次。
2. **这些日期是一夜之间成批变成空洞的。** 11-21 与 11-22 两轮正确性修复收紧了「合格」标准，而历史分区是按旧标准（月块、按标的区间摄取）落的证据。只读复刻空洞谓词：etf_daily 的 3,351 个、fund_share 的 3,594 个 FAIL 日，在 11-21 版本的谓词下 100% 有合格覆盖，在新谓词下 100% 不合格。
3. **逐日重取对这些日期必然失败，所以既销不了账也收敛不了。** 历史是经范围摄取写入的（分类门宽松），重取走逐日路径（分类门严格，任一行无法解释即整日或整响应拒绝）。fund_share 失败后还会留下未闭合的分区意图，把该日钉成 pending，形成第二道自锁。
4. **11-20 的七个参考数据集是另一处断点。** 11-20 日更的 46 个摄取任务里有 42 个是 Prefect `Cached`（local-065 已记事故），而 repair 的重试阶段和终态判定只认 FAIL 行，空洞与近窗刷新又是固定白名单，「从未尝试」对这些数据集不可见。
5. **修复推荐分三步。** P0 用「枚举窗口对齐必需窗口 + 近端优先 + 窗口外尝试预算 + 运行时长预算」止血，改动小、无 schema 变更；P1 修键语义；P2 用一次性证据升级或裁决收敛存量。第四节给出四个选项的规格、对比与风险。今晚 02:00 若不改代码，预计再次运行约 7 小时。

## 一、现象复核

### 1.1 四夜时间线与代码版本

02:00 repair 的入口是 `daily_repair_flow`（`repair.py:255-439`），固定三段：重试 → 空洞扫描（etf_daily、stock_daily、adj_factor、fund_adj）→ 晚发布近窗刷新（margin_trading、fund_share，近 5 个交易日）。部署参数为空，即默认 `max_attempts=3`、`retry_limit=10`、`parallel=1`。

| 夜 | 代码版本 | 总时长 | 重试阶段 | 空洞阶段 | 近窗刷新阶段 | 终态 |
| --- | --- | --- | --- | --- | --- | --- |
| 11-20 | `affb4cc7` | 93.7 分 | 1 个子 flow | 旧版步骤划分不同：与其余步骤合计 12 个子 flow，其中 6 个各 13–16 分钟，合计 87.8 分 | 含在左列 | Failed：7 required，首项 cash_flow |
| 11-21 | `040415d35` | 85.4 分 | 0 次 | 53.9 分，2 次调用 | 31.5 分，10 次调用 | Failed：1 required，fund_share |
| 11-22 | `6e0681146` | 242.3 分 | 3.4 秒，1 次（pledge_ratio） | 69.5 分，16 次调用（etf_daily 6、fund_adj 10） | 172.6 分，3,613 次调用（fund_share 3,608） | Failed：6 required，首项 fund_share/11-16 |
| 11-23 | `3835e0495` | 415.6 分 | 0 次 | 275.6 分，约 3,620 次调用（etf_daily 约 3,610、fund_adj 10） | 139.9 分，3,610 次调用（fund_share 3,605） | Failed：2 required，首项 margin_trading/11-20 |

11-21 一夜最说明问题：全部 12 次调用都是近窗该做的事，仍然跑了 85 分钟，其中约 84 分钟是没有任何调用的纯扫描。按运行留证里的空档折算，每个数据集每晚的扫描地板约 13–24 分钟（约 0.25–0.4 秒/日 × 约 3,600 个历史日），六个数据集合计约 85–100 分钟。

### 1.2 台账 FAIL 的构成（11-23 12:00，来源 tushare）

总计 6,990 个 FAIL 键里 6,945 个集中在 etf_daily 与 fund_share。

| 数据集 | 错误码 | 键数 | 交易日范围 | attempts | 首次尝试 |
| --- | --- | --- | --- | --- | --- |
| etf_daily | FETCH_ERROR | 3,351 | 2012-01-04 至 2026-07-10 | 1–2 | 11-23 夜 2,727 个，更早 624 个 |
| fund_share | WRITE_ERROR | 3,589 | 2012-01-04 至 2026-10-30 | 2–8 | 11-22 夜 2,942 个，更早 647 个 |
| fund_share | UNKNOWN_ERROR / ETF_COVERAGE_PENDING | 5 | 2026-06-15 至 2026-10-23 | 2–3 | 10-31、11-22 |
| fund_portfolio、etf_nav | FETCH_ERROR | 39 | — | 3–6 | 10-06 至 11-06 |
| margin_trading | FETCH_ERROR | 1 | 2026-11-20 | 8 | 11-21 03:09 |
| pledge_ratio | EMPTY_DATA_UNEXPECTED | 1 | 2026-11-20 | 3 | 11-21 10:16 |
| 其他四个数据集 | 各 1 | 4 | — | 1 | — |

合计 6,990（另有 fred 来源 2 个）。错误信息只有三种形态：etf_daily 是「ETF coverage pending」（3,157 个）与「Failed to fetch」（194 个）；fund_share 全部是「fund_share response rejected: … unknown_type_rows=…, unmapped_etf_rows=…」。

### 1.3 这些日期确实已有存储行

抽 12 个 FAIL 日读 parquet：fund_share 2012-01-04 存 32 行（同一日的完成快照记 `written 32`），2026-10-30 存 1,717 行而台账是 FAIL、attempts=8；etf_daily 2012-01-04 存 37 行（与当日错误信息里的「37 ETF rows」一致），2026-07-10 存 1,596 行。与 01 报告「6,945 个 FAIL 键对账后 100% 有行」一致。被拒的响应从未写入存储，存量数据没有受损；坏的是收敛，不是数据安全。

## 二、机制断点定位

### 断点 1：待办枚举源是证据谓词，不是台账键

`BackfillManager.backfill_missing`（`backfill_manager.py:206-345`）从日历首日扫到上海昨日（`:238`、`:251`），对规划出的每个日期调用 `_completed_snapshot_dates`（`:411-443`），后者逐日调用 `completed_covering_snapshot`（`catalog_freshness.py:283-309`）。一条日期被当成空洞，当且仅当它拿不到「合格的完成快照」。整条路径既不读台账，也不读存储行。台账里的 FAIL 行是每次失败重取的副产物，不是枚举的输入。

证据：fund_share 的 3,589 个 WRITE_ERROR 行 attempts 为 2 到 8，etf_daily 为 1 到 2，11-23 夜全部被重新尝试了一遍，与 attempts 无关。

### 断点 2：「合格」标准收紧时，存量证据一夜归零

`completed_covering_snapshot` 要连过四道门：没有覆盖该日的未完成分区（`has_pending_date`，`:196-214`）；有覆盖该日的市场级快照（`_market_snapshots`，`:237-268`）；快照绑定的分区是 COMPLETE（`snapshot_completion.py:78-92`）；对 etf_daily 还要求该日出现在快照的 `etf_market_classified_dates` 里（`_market_scope_qualified`，`:271-280`）。fund_share 另加 `FundShareCoverage.qualifies`（`fund_share_coverage.py:323-336`），它又要求同日 etf_daily 的回执合格。

两轮修复的结构相同：各加了两道门，一道让历史日成洞，另一道让重取必败。提交归属已用 git 祖先关系核对。

| 轮次 | 让历史日成洞的门 | 让重取必败的门 | 首次生效的夜 | 当夜新增首次尝试 |
| --- | --- | --- | --- | --- |
| 11-21（均在 11-22 夜的版本 `6e0681146` 内） | `e8254cbf4`、`455b6d25f`：fund_share 快照的原始行数必须等于落库行数，否则不算覆盖（`catalog_freshness.py:256-259`） | `f1b95e169`：fund_share 响应含任一非 ETF 或未映射行，即整响应拒绝（`data_writer.py:1342-1370`） | 11-22 | fund_share 2,942 个 |
| 11-22（均在 11-23 夜的版本 `3835e0495` 内，均不在 `6e0681146` 内） | `13381ac1b`：etf_daily 覆盖快照必须带 `etf_market_classified_dates`（`:271-280`） | `bfca0f4c5`：逐日 etf_daily 取数遇未解析行，由「告警丢弃」改为整日拒绝（`etf.py:388-400`） | 11-23 | etf_daily 2,727 个 |

只读复刻谓词（脚本按上述代码重写，只读库）的结果：

| 数据集 | FAIL 日 | 11-21 版本谓词下是空洞 | 当前版本下是空洞 | 当前断在 |
| --- | --- | --- | --- | --- |
| etf_daily | 3,351 | 0 | 3,351 | 全部是「有完成快照，但快照没有 `etf_market_classified_dates`」 |
| fund_share | 3,594 | 0 | 3,594 | 3,424 个另有未闭合意图；全部 3,594 个都没有通过行数等式的覆盖快照 |

fund_share 的「11-21 版本」一列不计后来才产生的未闭合意图。这与运行留证一致：11-21 夜 fund_share 步骤只有 5 次调用，全部是近窗刷新，历史日一个都不是空洞。

两轮修复本身是对的：它们堵的是真实缺口（01、02 报告的 B 族 ETF 市场分类问题）。断点在于收紧标准时没有评估存量，夜链成了事实上的迁移手段，而且是逐日重取这种必然失败的迁移。

### 断点 3：逐日重取对历史日必败

范围摄取与逐日摄取对同一份响应用的是两套门。

- etf_daily：范围模式（`trade_date is None`）对名单外的行只打告警然后丢弃（`etf.py:332-339`），逐日模式在 `bfca0f4c5` 之前也是这样。之后逐日模式要求每一行都能解释，任何一行既不在 ETF 名单、又不能证明是非 ETF、也不是场所别名，就整日抛 `SourceFetchError`（`etf.py:347`、`:388-400`）。
- fund_share：`_write_fund_share` 对整个响应做判定，只要有一行不是「有效上市且类型为 ETF、份额合法」，就抛 `FundShareWriteError`（`data_writer.py:1342-1370`，`f1b95e169` 引入）。
- 新式见证只能由通过严格门的逐日摄取产生（`ingestion_evidence.py:142-164`）。范围摄取的快照永远拿不到 `etf_market_classified_dates`。

挡住门的是一小类历史品种。etf_daily 的 3,157 个「coverage pending」日里，2012–2020 年的未解析行主要是深市分级基金子份额（150012、150018、150019 等，前 11 个代码各出现在 1,600 至 2,100 个交易日的未解析清单里）；2021 年至 2025 年 7 月的 1,089 个日子里，未解析清单首位的都是 184801.SZ，这些年份每日未解析行数约为 1；另有少量畸形代码（1500011.SZ 等）。全部日期的每日未解析行数中位数是 123。fund_share 的被拒样本是 150xxx、16xxxx（LOF）与 511010 等未注册的国债 ETF。也就是说，只要这一类品种解释不了，这批日期每晚都过不了门。

实际结果与这个解释吻合。11-23 夜 etf_daily 的全部历史（约 3,610 个交易日）都是空洞，逐日重取后 260 个成功、3,351 个失败，失败单次中位数 4.0 秒。成功的全部在 2025-07-08 之后（最晚 2026-11-18），那里不再有未解析行，重取后拿到带新字段的单日快照（如 2026-07-13 的快照建立于 11-23 06:18）；2026 年前七个月另有 72 日以「Failed to fetch」失败，原因未细分。失败日期的最晚一日是 2026-07-10，那里只剩 10-12 建立的月块快照，元数据只有 `canonical_checksum`、`canonical_row_count`、`snapshot_layer` 三个键。

### 断点 4：失败意图把日期钉成 pending（fund_share）

写入前 saga 先登记分区意图（`post_ingest.py:372-382` → `evidence_commit.py:133-159`，状态 PLANNED）。写入被拒后没有任何路径关闭它：#447 的约定是「失败不落独立态，checkpoint 停在当前阶段」（`evidence_commit.py:535`），而 `FundShareWriteError` 这条分支连 error_code 都不记。

当前 fund_share 有 6,418 个未完成分区（6,416 个 PLANNED、2 个 PAYLOAD_COMMITTED），其中 3,104 个单日意图加 3,312 个单日修订意图，约 6,409 个是 11-22、11-23 两夜产生的。`has_pending_date` 对其中 3,424 个 FAIL 日为真，于是即使把覆盖判定恢复到 11-21 的标准，这些日期仍是空洞；`get_skip_decision` 对 pending 日期也直接不跳过（`metadata_manager.py:128-134`）。失败本身制造了下一夜的重试理由。

### 断点 5：销账条件与存储事实脱钩

- 台账一键一行，后写者覆盖（`ingestion_log_writer.py:120-128`）。FAIL 只能被同键的一次成功提交翻转，而断点 3 保证了历史日不会有成功提交。
- 台账里的 SUCCESS 也不保证跳过：`_decision_from_success` 要求 `verify_exact_date` 通过，否则「Previous success lacks matching attested snapshot evidence; retrying」（`metadata_manager.py:181-260`）。这个校验用的也是断点 2 的覆盖判定。
- fund_share 另有一条专门分支：即使跳过决策成立，只要份额回执不合格就照常重取（`coordinator.py:434-438`，`455b6d25f` 引入）。
- 「已存行」对以上任何一道门都不是输入。

同一个晚上三种失败有三种记账方式：etf_daily 在取数阶段失败，写台账 FAIL；fund_share 在写入阶段失败，写台账 FAIL 并留下意图；fund_adj 在证据提交阶段失败，返回失败结果但不写台账（`post_ingest.py:454-460`）。第三类正是 01 报告所说「fund_adj@11-20 的市场资格也未补」：11-22、11-23 两夜 fund_adj 的 10 个日期（10-13 至 10-23、11-20）与 11-22 夜 etf_daily 的 6 个日期（10-19 至 10-23、11-20）每夜都被调用，取数均返回 200，在 commit 阶段失败，台账里没有任何痕迹。具体错误码没有进入运行留证。

### 断点 6：有界性只覆盖三段中的一段，且近窗排在队尾

`attempts < max_attempts` 只出现在重试阶段的选择查询里（`ingestion_log_reader.py:275`、`:351`）。空洞与近窗刷新阶段没有尝试上限、没有隔离区、没有运行时长预算。终态判定 `require_resolved` 只看近 5 个交易日（`retry_manager.py:349-364`、`repair.py:464-475`），所以历史 FAIL 不阻断流程，却照样被枚举。

排序加剧了挤占：空洞候选按日期升序（`backfill_manager.py:313`），历史在前；近窗刷新阶段排在空洞阶段之后（`repair.py:352`、`:366`）。11-23 夜 margin_trading 的近窗刷新 06:39 才轮到，而它是唯一能在夜链里修 margin_trading/11-20 的路径。

### 断点 7：「从未尝试」不可见（11-20 的七个参考数据集）

namechange、st_history、industry_mapping、futures_basic、index_weight、industry_classification、hk_hold 都属于 T1_INCREMENTAL 层，本来每夜由日更 flow 全量调用。11-20 21:55 的日更子 flow（`064607e3…`，版本 `0ba1d91a5`）46 个摄取任务里只有 4 个真正完成（calendar、stock_basic、index_basic、etf_reference），其余 42 个的状态是 Prefect `Cached`，整个子 flow 58 秒结束。local-065:77 记了根因（任务工厂闭包缓存键碰撞），修复是 `84189289b`。

事后没有任何一条路径补上这类缺口：

- 21:55 链内的收盘定向补偿只查五项核心数据（local-065:77）。
- 02:00 repair 的重试阶段由 FAIL 行驱动（`retry_manager.py:122-154`），这些数据集在 11-20 没有台账行；空洞白名单只有 4 个价格链数据集（`repair.py:48-53`），近窗刷新白名单只有 2 个（`:64-67`）。
- `require_resolved` 只数 FAIL 行，「没有行」不算失败。

结果是夜链范围内的 9 个数据集在 11-20 没有台账行：上述七个，加 commodity_daily 与 macro_indicators 的 tushare 腿。收盘定向补偿当晚补回了五项核心，11-21 10 时那次运行更新了另外 23 个数据集的 11-20 键，都没有覆盖这 9 个。45 日回看窗口的几个数据集会在下一次成功时自愈，11-20 的观察缺口则永久留账。01 报告判断其中四个（futures_basic、index_weight、industry_classification、hk_hold）当日按周期本就不该有数据。无论哪种情况，11-20 都没有任何观察记录能证明「当日无数据」，这正是选项 D3 要补的缺口。

### 断点 8：并发写入者加一键一行（margin_trading/2026-11-20）

运行留证显示，repair 的近窗刷新在 11-23 06:39:33 对该键的尝试 `outcome=success`、2,019 行（与 01 报告的「沪市单边」一致）。之后 08:35、08:50、09:05 三条晨窗 flow（旧版 `affb4cc7`）各做三次请求，每次约 2 毫秒即 `request_error`，把同一键覆写回 FAIL。repair 在 08:55 做终态判定时读到的是被晨窗 flow 翻转后的行，于是以「2 required unresolved; first=margin_trading/11-20」结束。

attempts=8 由多条 flow 共同累加，不是 repair 自己的预算。晨窗请求为何在 2 毫秒内出错不在本票范围（属 E4 专项），但可以排除资源争用：争用造成的是等待和超时，不是即时出错。

### 因果链

历史分区按旧标准落证据 → 11-21 修复收紧 fund_share 覆盖判定 → 11-22 夜 fund_share 约 3,600 日成洞 → 逐日重取被整响应拒绝 → 写 FAIL 并留下 PLANNED 意图 → 意图使该日恒为 pending（自锁）→ 11-22 晚修复收紧 etf_daily 见证要求 → 11-23 夜 etf_daily 全部历史约 3,610 日成洞 → 逐日重取被未解析行拒绝 → 两类枚举都不读 attempts、无预算、历史排在前 → 每夜约 7 小时、约 2.1 万次请求 → 近窗待办排在队尾，并与晨窗 flow 并发写同一台账。

## 三、与 local-043 的镜像关系

local-043 第五层（`local-043.md:73-87`）的教训是「空响应记 SUCCESS 毒化检查点」（`:119`）：2016 年 status 的七个月只有零行快照，覆盖机制把窗内日当成已覆盖，回补规划器被空窗快照骗成「已覆盖」，真实缺口不可见。本次是它的镜像。

| | local-043 | 本次 |
| --- | --- | --- |
| 被毒化的状态 | 假 SUCCESS：零行快照被当作覆盖证据 | 假 FAIL：已存日的重取被拒，旧式证据被判不合格 |
| 对 repair 的效果 | 空洞不可见，漏补 | 空洞恒可见，过度重试，挤占近窗 |
| 错误方向 | 假阴性 | 假阳性 |
| 诱因 | 抓取异常被记成成功 | 两轮正确的资格收紧，没有配套的存量迁移 |
| #583 之后的摆动 | 空响应改为记 FAIL（`post_ingest.py:285-291`） | 部分、未验证的响应改为记 FAIL，但重试循环没有配套的界 |

两边的共同根因相同：repair 的待办由证据或检查点状态驱动，状态只单向写入，没有与存储事实对账的闭合路径，也没有界。local-043 是一侧没有重试，本次是另一侧没有上限。

镜像教训：单向写入的状态都需要对账闭合。被拒的重取留下 FAIL 和未闭合意图，与空响应记 SUCCESS 一样会毒化检查点。

## 四、修复选项

### 4.1 四个选项的规格

**选项 A：成功即销账（以存储事实对账）**

- A1 空洞判定加一个「存量对账」分支。日期没有新式合格快照，但有旧式完成快照覆盖，且当日存储行数与该快照在该日落的行数一致，就归为「已存·旧证据」，不计入待重取，在结果里单列计数。
- A2 一次性证据升级。显式 CLI，需授权，不进夜链。对「已存·旧证据」日期从留存 payload 推导新式见证并追加修订快照；推导不出的逐日写入 `accepted_gaps`（现有机制，要求范围、错误码与裁决证据）。
- A3 重取失败不覆写已有的成功事实，依赖选项 D 的台账改动。

**选项 B：DLQ 隔离**

- B1 统一资格。空洞与近窗刷新阶段和重试阶段共用同一条规则：台账 `status='FAIL' AND attempts ≥ max_attempts` 的日期不进入任何夜链枚举，并单列为隔离计数。
- B2 作用域。隔离只作用于必需窗口之外；窗口内的 FAIL 键照旧每夜重试并阻断，另加「第 N 夜未解」的升级。
- B3 释放。显式 `ops repair release`，重置 attempts 或单次运行放宽上限。适配器或证据修复后必须显式释放，耗尽的键不会自动复活。
- B4 运行时长预算。`daily_repair_flow` 加时间预算，超限即停止枚举并报告剩余数，语义同现有的 `pending_beyond_limit`。

**选项 C：枚举窗口截断**

- C1 扫描下界。`backfill_missing` 增加 `scan_start`，夜链空洞扫描从日历首日改为近 N 个交易日。N 默认等于必需窗口宽度（5），上限建议 20。
- C2 近端优先。空洞候选按日期降序；近窗刷新阶段提到空洞阶段之前。
- C3 窗口外转为历史债。不再夜扫，由显式回补（已有 `backfill_flow`，标签 manual）与 `accepted_gaps` 承担；repair 汇总保留计数。`final_failure_state.unresolved_groups` 已有 oldest、newest、exhausted 字段可用。

**选项 D：键语义修正**

- D1 意图闭合。`has_pending_date` 只把在途意图算作 pending：PLANNED 且停滞超过时限（如 24 小时）、或对应台账行为 FAIL 的意图不再阻断覆盖判定与跳过决策；写入被拒时给意图记 error_code。
- D2 台账保留上次成功事实。失败不抹掉 `last_success_at`、`last_success_rows`、`last_success_checksum`；增加处置维度（无数据、已存待验、部分），总览与终态判定据此区分「台账 FAIL」与「数据缺」。
- D3 未尝试探测。必需窗口内，每个必需数据集乘以每个交易日都必须有观察记录（SUCCESS、FAIL、接受缺口、不适用四者之一），缺记录即阻断并优先进队。
- D4 失败必须落账。证据提交阶段的失败也写入台账。

### 4.2 对比

| | A 成功即销账 | B DLQ 隔离 | C 枚举窗口截断 | D 键语义修正 |
| --- | --- | --- | --- | --- |
| 直接针对的断点 | 2、3、5 | 6 | 1、2、6 | 4、5、7、8 |
| 改动规模 | 中到大 | 小 | 小 | 大 |
| 需迁移或授权 | 证据升级作业需授权与裁决 | 无 | 无 | 台账 schema 迁移需授权 |
| 能否在下一夜前生效 | 不能 | 能 | 能 | 不能 |
| 消除扫描地板 | 不能 | 不能 | 能 | 不能 |
| 阻止下一次收紧再次引爆 | 能（配合护栏） | 部分 | 能（只影响窗口内） | 不能 |
| 主要风险 | 把弱证据当强证据；单独用不能设界 | 隔离深度无告警即静默丢洞；attempts 不是 repair 自己的预算 | 历史债失去夜链注意力 | 影响面最大；当前恢复点为零；D3 依赖「当日应否有数」的日历语义 |

逐项说明几个风险：

- A：范围摄取的分类门是宽松的（`etf.py:332-339`），把旧证据重新认证为合格，等于追认当年可能漏掉的 ETF。A1 只能把这些日期标成「旧证据·已接受」，不能伪造新见证，这需要裁决。「有行即销账」的朴素写法会重现 local-043，部分日（如 fund_share 10-26 当晚只拿到 765/1807 行）会被当成已完成，所以必须带行数一致性条件。
- B：若把 DLQ 套到窗口内，会把真正需要修的近期键隔离掉（margin_trading/11-20 的 attempts 已是 8），所以 B2 是 B1 的前提。
- C：夜链对历史空洞的战绩是 11-22 夜 0、11-23 夜约 7%（260/3,611），且成功的全部在 2025-07 之后；#623 的设计本就是「补偿按消费者依赖选择，禁全注册表盲扫」。实现时需确认规划器对窗口起点落在月中的处理。
- D：D3 需要先回答 01 报告的「not_applicable 恒 0」，否则会误阻断周期型数据集；D1 要与 #447 的约定对齐。

### 4.3 推荐

推荐 C 作为 P0 主项，B1、B2、B4 作为同批护栏，D1 作为 P1 根因项，A2 作为 P2 收敛项。不推荐把 A、B 或 D 单独作为 P0。

- 选 C 做主项的理由：它同时去掉三样东西——全历史枚举、每晚约 85–100 分钟的扫描地板、历史排在近窗前面的顺序；改动集中在一个参数、一处传参和一处排序；不碰 schema、不碰数据、不改 `require_resolved` 的 5 日窗口语义，而 fail-closed 的范围正是这个窗口。
- B 做护栏的理由：C 之后窗口外的键仍可能每夜失败（如 fund_share/2026-10-30，attempts=8）。B1 让空洞阶段重新受 #623 的上限约束，一条规则一个权威实现；B4 是下一次资格收紧时的兜底，保证同类问题最坏也只是跑满预算后如实报告。
- D1 提前到 P1 的理由：断点 4 是 fund_share 特有的自锁，不修的话窗口内的同类日期会一直被 pending 挡住。
- A 放在 P2 的理由：它解决的是约 6,300 个历史日最终怎么收敛，需要裁决旧证据能否接受，不该阻塞止血。
- 不把 B 单独做 P0：它留着扫描地板，也不改变「历史在前」的顺序，每夜仍要先把 6 个数据集扫完。
- 不把 D 单独做 P0：它是 schema 迁移加契约再生成，赶不上下一夜，也不直接阻止枚举。

另建议加一条流程护栏，成本最低、收益最直接：任何修改 `covering_snapshots`、`_market_snapshots`、`_market_scope_qualified`、`completed_covering_snapshot` 或 `qualifies` 的变更，合入前必须附一份只读的存量影响数，按数据集列出从「已覆盖」翻为「空洞」的日期数；大于零时必须同时给出存量迁移或 `accepted_gaps` 方案。11-22 与 11-23 两次引爆都可以被这一步拦住。

A2 有一个可选的加速项，但不建议单独做：etf_daily 的 3,157 个「coverage pending」日里，2021 年至 2025 年 7 月的 1,089 日只被 184801.SZ 一个代码挡住，把这类品种纳入非 ETF 判定后，这些日期可以由逐日重取自行取得新式见证。这是 B 族（ETF 市场分类）的又一轮适配器改动，按「同族二次复发即根因重构」的约定，应与 B 族重构一并处理。

### 4.4 影响面

缺陷持续的影响：

| 方面 | 实测 |
| --- | --- |
| 夜链时长 | 11-23 夜 02:00–08:55，与 07:30 复查、07:30 FRED、08:35/08:50/09:05 两融、09:15 收口全部重叠 |
| 供应商请求 | 11-23 夜约 20,950 次（fund_daily 7,075、etf_basic 6,429、fund_share 7,398 等）；11-22 夜约 7,460 次 |
| 无效请求 | 每遇一个 coverage pending 就清空 ETF 名单缓存（`etf.py:390`），下一日重拉 etf_basic，11-23 夜多出约 6,400 次 |
| 存储 | fund_share 每夜新增约 3,100–3,300 个孤儿 payload 文件（11-22 为 3,123 个、24.8 MiB；11-23 为 3,300 个、21.7 MiB），没有任何 COMPLETE 分区引用 |
| 元数据 | 每夜新增约 3,100–3,300 条 PLANNED 分区事件；fund_share 未完成分区 6,418 个 |
| 信号 | 必需窗口内的真实未解键只有 2 个，混在 6,990 个 FAIL 键里；repair 汇总的「遗留未解决」每晚都是约 6,990 |
| 对晨窗的因果 | 时间相邻但因果未证；晨窗失败是 2 毫秒级即时出错，不像资源争用 |

各选项的影响面：

- A：`backfill_manager._completed_snapshot_dates`、`metadata_manager._decision_from_success`、一个新的迁移作业、一份裁决清单。不改变近窗修复。
- B：`backfill_manager`（过滤与计数）、reader 一条查询、`repair.py`（预算参数与汇总字段）、一个 CLI 子命令。无 schema 变更。
- C：`backfill_manager.py` 一个参数与下界、`repair.py` 传参与阶段顺序、对应测试。无 schema 变更，无数据变更。
- D：台账 schema、writer、全部 reader、总览 API 字段与契约再生成、分区生命周期语义、收盘必需数据集的定义。

## 五、下一夜预报与处置选项

按现行代码与当前台账，11-24 02:00 的 repair 会这样做：重试阶段选中 etf_daily（3,351 个 FETCH_ERROR、attempts 小于 3），按上限只重试 10 个；空洞阶段再次枚举约 3,350 个 etf_daily 历史日（约 4 小时）；近窗刷新再次枚举约 3,590 个 fund_share 历史日（约 2.3 小时）。合计约 6.5–7 小时，再次与晨窗重叠，并再新增约 3,300 个 payload 文件和约 2.1 万次请求。margin_trading/11-20 仍在 11-24 的必需窗口内，所以终态大概率仍是 Failed。

现役部署没有能限制空洞阶段的参数（`max_attempts` 只管重试选择，`required_dates` 只管终态窗口，`accepted_gaps` 只影响终态判定）。所以不改代码只有两个选项，均属生产状态变更，需要用户裁决，本次研究没有改动部署：

- 接受再跑一夜。
- 暂停 `daily-repair-prod` 直到 P0 合入。代价是近 5 个交易日的瞬态失败重试、4 个价格链数据集的空洞修补、margin_trading 与 fund_share 的近窗刷新停摆；21:55 链内的收盘定向补偿不受影响，但它只查五项核心数据。

## 六、对既有报告口径的修正

供 local-092 引用时校准，不改变两份报告的判定：

1. 07 报告 §2 把积压表述为「重试有界但 backlog 无界」。更准确的说法是：重试阶段（#623 有界）三夜的工作量是 0、1、0，枚举来自空洞与近窗刷新阶段，该路径不读 attempts。
2. 07 报告记「margin_trading/11-20 八次重试未解」。attempts 由多条 flow 累加；repair 自己在 06:39 的尝试是成功的，随后被晨窗 flow 覆写回 FAIL。
3. 01 报告记「fund_adj@11-20 的市场资格也未补」。它每夜都被尝试，在证据提交阶段失败且不落台账，问题是从未成功，不是没有尝试。
4. 01 报告记「11-20 的七个参考数据集没有任何尝试记录」。根因是 11-20 日更的 Prefect `Cached` 碰撞，加上没有任何补偿路径探测「从未尝试」；同类数据集共 9 个。

## 七、取证方法与局限

- 空洞谓词的复刻是按代码重写的只读脚本，不是生产代码路径。近似之处：`known_report_period_gaps` 按空处理，场所范围按元数据与分区键前缀解析。复刻结果与三夜的实际调用数一致（etf_daily 在 11-22 夜版下 6 个近窗日、在 11-23 夜版下约 3,610 日；fund_share 3,594 日）。
- 624 个较早的 etf_daily FAIL 行在 11-22、11-23 两夜都没有被重试阶段选中，推断其当时的错误码属非瞬态类，11-23 重取后已改写为 FETCH_ERROR。旧码没有被保留，无法直接核实。
- 运行留证有断档。11-23 日的 `close-run-36813…jsonl` 在 03:13:06 至 03:13:42、03:38:06 至 03:39:12 等处缺行，台账里至少 107 次 FAIL 写入没有对应的尝试记录。所以调用数以台账为准，日志数（etf_daily 3,504 次有始有终）偏低。原因未查，建议另立小票。
- fund_adj 与 etf_daily 在 commit 阶段失败的具体错误码没有留证（close 事件不记错误码，worker 通用日志不在 `ditto.jsonl`）。
- 晨窗请求 2 毫秒出错的直接原因未查，属 E4 专项。
- 11-19、11-20 两夜没有运行留证，只有 Prefect 的子 flow 时长。

## 证据引用

**票面留证**（`docs/evidence/734-local-handoff/local-tickets/`）

- local-094.md:11-19；local-082.md:18-25。
- local-043.md:73-87（第五层零行快照骗过规划器）；:119-121（八事故纪律）。
- local-065.md:75-78（11-20 日更 `Cached` 碰撞与 `84189289b`）；:54-60（显式依赖正式切换后的 nightly-close 部署）。
- local-083.md 研究结论第 2 条（6,945 个 FAIL 键实有存储行；repair 被全历史待办占满）。

**源码**（行号按 `3835e0495`）

- `apps/backend/src/ditto_apps/jobs/flows/repair.py:48-53`、`:64-71`（两个白名单与 5 日窗口）；`:255-439`（三段编排，`:338`、`:352`、`:366` 三处循环）；`:464-475`（必需窗口）。
- `packages/application/src/ditto_application/processes/ingestion/backfill_manager.py:206-345`（`backfill_missing`，`:238`、`:251` 上下界，`:313` 升序）；`:411-443`（`_completed_snapshot_dates`）。
- `packages/application/src/ditto_application/catalog_freshness.py:196-214`（`has_pending_date`）；`:237-268`（`_market_snapshots` 的行数等式）；`:271-280`（`_market_scope_qualified`）；`:283-309`（`completed_covering_snapshot`）。
- `packages/application/src/ditto_application/fund_share_coverage.py:41-49`、`:323-336`（`qualifies` 依赖同日 etf_daily 回执）。
- `packages/data/src/ditto_data/sources/tushare/adapters/etf.py:292-300`（只有带原始行情页的逐日摄取才发见证）；`:332-339`（范围模式只告警）；`:347`、`:388-400`（逐日模式的整日拒绝与清缓存）。
- `packages/application/src/ditto_application/processes/ingestion/ingestion_evidence.py:142-164`（`etf_market_classified_dates` 的生成条件）。
- `packages/application/src/ditto_application/processes/ingestion/data_writer.py:1307-1377`（`_write_fund_share` 整响应拒绝）。
- `packages/application/src/ditto_application/processes/ingestion/post_ingest.py:285-291`（#583 空响应记 FAIL）；`:372-382`（写前登记意图）；`:454-460`（证据提交失败不落台账）。
- `packages/application/src/ditto_application/processes/ingestion/evidence_commit.py:133-159`（`prepare_payload_write`）；`:535`（#447 失败不落独立态）。
- `packages/application/src/ditto_application/processes/ingestion/coordinator.py:424-485`（跳过决策，`:434-438` 为 fund_share 分支）。
- `packages/application/src/ditto_application/processes/ingestion/metadata_manager.py:109-179`（`get_skip_decision`）；`:181-260`（`_decision_from_success`）。
- `packages/application/src/ditto_application/processes/ingestion/retry_manager.py:122-154`（`compensation_selection`）；`:349-364`（`require_resolved` 的窗口过滤）。
- `packages/data/src/ditto_data/storage/runtime/ingestion/ingestion_log_reader.py:242-294`、`:326-365`（attempts 上限只在这两处）；`:367-398`、`:400-464`（终态查询无 attempts 过滤）。
- `packages/data/src/ditto_data/storage/runtime/ingestion/ingestion_log_writer.py:115-132`（一键一行 upsert）。
- `apps/backend/src/ditto_apps/jobs/flows/history_publication.py:41-67` 与 `flows/daily.py:206-217`（nightly-close 调用全量 T0/T1 日更）。
- git：`f1b95e169`、`e8254cbf4`、`455b6d25f`（11-21，均在 `6e0681146` 内）；`bfca0f4c5`、`13381ac1b`（11-22，在 `3835e0495` 内、不在 `6e0681146` 内）。

**当机只读探针**（2026-11-23 10:00–12:30 上海）

- Prefect API：11-18 以来 133 条 flow run 的状态、起止与部署版本；日更子 flow `064607e3-c1d2-462f-ada0-89bf3e3b6b0f` 的 50 条 task run（8 条 Completed、42 条 Cached）；`daily-repair-prod` 参数为空；`ditto-data-pool` 无并发上限。
- `data/metadata/metadata.sqlite`（`mode=ro`）：`ingestion_log` 61,234 行（SUCCESS 54,244、FAIL 6,990）；`ingestion_partition_checkpoints` 106,153 行；按数据集、错误码、attempts、首次尝试日的分组；三个版本谓词下的空洞复刻；provider_snapshots 的元数据键与建立日期。
- `data/logs/close-run-85407.jsonl`、`close-run-73211.jsonl`、`close-run-36813*.jsonl`（11-21、11-22、11-23 三夜 repair 的阶段结果与逐次尝试）；`close-run-87417.jsonl`、`close-run-90002.jsonl`（08:50、09:05 两融 flow 的请求记录）。
- `data/provider_payloads/tushare/fund_share`：按文件创建日统计（11-22 为 3,123 个、11-23 为 3,300 个）。
- `data/market/etf/bars`、`data/market/etf/fund_share`：12 个 FAIL 日的存储行数抽样。
