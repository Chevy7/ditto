# 终审研究⑦ · 运维稳定性：夜链、补偿、恢复、告警与容量

- 研究票：local-089（父图 local-082，对标锚：机构级方法论 × 个人级资源，2026-11-23 用户裁决）
- 研究时点：2026-11-23 09:00–09:30（上海）。11-23 夜链四段（今晚 21:55/22:45、明晨 02:00/07:30，运行 ID `01a20420-…` 系列）**尚未发生**；本报告给临时评分，首样结果留待裁决票（local-092）签署前核对。C2 连续五日窗、E4 晨窗显式挂起。
- 方法：不沿用 2026-11-20 两份评估（`2026-11-20-ditto-data-maturity-assessment.md`、`2026-11-20-ditto-data-operations-maturity.md`）的评分结论，其留证仅作证据输入；本轮以票链留证 + 源码 + **当机只读探针**（Prefect API 4200、metadata.sqlite 只读、通知配置、磁盘、进程、端口）+ 有界联网业界锚全新重评。
- 三级判定口径：**达标**（达到顶尖个人量化平台标准）/ **基本达标**（方法论达标、存在已界定差距）/ **不达标**（该子面存在系统性缺口，拖累无人值守运行）。

## 子面评分表

| # | 子面 | 判定（临时/终评） | 一句话论据 |
| --- | --- | --- | --- |
| 1 | 夜链四段按时交付（21:55/22:45/02:00/07:30） | **基本达标**（临时；挂起 11-23/24 首样） | 排程四条均活跃且今晚四段已排队绑定 `3835e049`，但夜链史上唯一一个自然工作日夜（11-20）发布受阻靠 23:00 手动恢复，且 02:00 repair 在 11-20~11-23 **连续四夜 Prefect Failed**（required 未解项），按时交付尚无一个全绿自然样本。 |
| 2 | 失败分类与补偿（#623 词汇闭合、有界补采） | **基本达标** | 分类词汇闭合（FETCH_ERROR/WRITE_ERROR/UNKNOWN_ERROR/DQ_BLOCKED/ETF_COVERAGE_PENDING 等）、仅瞬态进自动重试、`RepairIncomplete` fail-closed 已落地且留证诚实；但补偿循环**不收敛**：margin_trading/2026-11-20 八次重试未解，11-23 凌晨一轮重试 6,948 条陈年失败账目、跑满 02:00–08:55 近 7 小时，无 DLQ 式隔离与升级路径。 |
| 3 | 恢复（换根恢复/收盘回执中断，local-079） | **基本达标**（临时；挂起 C6 完整恢复验收） | 代码级恢复语义完备（双范围提交后回执前中断可恢复、异根报告读回、#658/v3 历史演练 passed、备份配方文档化）；但**当前物理恢复点为零**（2026-11-23 用户指示删除全部备份并取消 C6 演练），且同盘故障域 + 容量已放不下一套备份集（估 9.68 GiB vs 现余 ~9.4 GiB）。 |
| 4 | 告警到端（SMTP/OTLP 实际配置） | **不达标** | C7 语义修复已合入（逾期事件锚定原截止、按日幂等、`not_configured` 回执保留首次时间、隔离 SMTP 真收件证明），多渠道模型在代码；但正式环境**零收件人、零 SMTP 凭据、OTLP 无采集端**（8428/4318 拒连，exporter 指向不存在的本机 VictoriaMetrics）——夜链出事时**告警不会响**。 |
| 5 | 容量（磁盘与备份余量） | **不达标**（临时，趋势恶化中） | 实测可用 9.0–9.4 GiB（228 GiB 卷的 **4%**，容量 95%），已低于业界 critical 线（<10%）；09:00 前后一小时窗口内观测到 ≥9 GiB 突发消耗（08:09 清理后 18.87 GiB → 09:05 约 9.0 GiB）；生产代码无任何磁盘空间守门（`disk_usage`/ENOSPC 零实现），空间告警依赖未到端的通知链。 |

**维度建议判定：基本达标（下沿，条件性）。** 方法论层（诚实回执、fail-closed、幂等恢复、有界重试）达到甚至超过个人平台标准；但「无人值守单人系统」视角下，告警到端与容量两个子面不达标，且都属配置/运维级而非架构级缺口——这是本维度分数被压住的原因，也是最便宜的翻盘点。

## 论证

### 1. 夜链四段：排程健康、交付史单薄、凌晨段在流血

现役状态（2026-11-23 09:2x 只读探针）：`nightly-close-prod`（cron 55 21 * * 1-5，Asia/Shanghai）、`close-session-deadline-2245`、`daily-repair-prod`、`close-session-deadline-0730` 四条部署全部未暂停、计划活跃，今晚四段已由 Prefect 自动排定且版本统一绑定 `3835e049`（local-081 00:40 切换的 main 快进），与 local-081-validation 台账的四条运行 ID 逐条一致（`01a20420-94d2/94e1/94da/94cb-…`）。工作池 `ditto-data-pool` 有常驻 worker（进程 11-12 启动至今）。这一层是健康的。

交付史按夜拆开看：

| 夜 | 21:55 主链 | 22:45 截止 | 02:00 repair | 07:30 复查 |
| --- | --- | --- | --- | --- |
| 11-20（周五） | Completed，22:02 结束，核心 5/5；规范发布因股息留存覆盖不足受阻 | 回执 `open_at_check`；23:00 手动补发 | **Failed**（`RepairIncomplete: tushare: 7 required unresolved`，02:00–03:33） | 回执 `ready_by_deadline` |
| 11-21（周六） | — | — | **Failed**（1 required：fund_share/11-20，02:00–03:25） | Completed |
| 11-22（周日） | — | — | **Failed**（6 required：fund_share/11-16 WRITE_ERROR 首项，02:00–06:02） | Completed |
| 11-23（周一） | — | — | **Failed**（2 required：margin_trading/11-20 FETCH_ERROR 首项，**02:00–08:55**） | Completed；FRED 07:30 **Failed**（macro_indicators + commodity_daily FETCH_ERROR） |

要点一：**唯一的自然工作日夜（11-20）没有走通**——发布在 22:45 截止时仍为 `open_at_check`，靠 23:00:09 手动重发恢复（local-065 记录了根因：Prefect 任务工厂闭包缓存键碰撞 + 股息自然日覆盖补偿缺失，修复 `84189289b` 已上线并排入今晚）。修复本身质量高（根因定位到闭包缓存键、零行股息观察留证、逐日重试上限），但「修复后首个自然样本」正是今晚，故本子面只能给临时评分。

要点二：**02:00 repair 连续四夜 Failed 且不收敛**。这不是新事故，而是持续状态：required 失败项每晚重试、每晚仍在（fund_share/11-16 卡了至少三夜，margin_trading/11-20 至今 8 次未解）。11-23 的 B4 补偿（00:40 手工执行）清掉了 fund_share 11-19/20 的市场分母缺口，但 margin_trading 11-20 随即成为新卡点。Prefect `Failed` 状态本身是诚实设计（`RepairIncomplete` 注释明言「必需范围仍有未解账本项；Prefect 必须记录 Failed」），但无人值守系统里一个连续四夜 Failed 的入口没有任何东西把它推到人眼前（见子面 4）。

要点三：**07:30 复查在把旧账照实记为 unknown**。11-20 业务日的 11-22/11-23 晨间复查回执均为 `unknown_at_deadline`（11-21 08:27 重发布后首次发布时间不可复原）；11-19 的 ETF 缺回执使该日至今仍在晨间检查。分母诚实是优点，但也说明「逾期→重发布→首次时间不可知」路径会留下永久 unknown 灰账，需要人工对账清账。

要点四：**版本 fleet 混布**。四条收盘链已统一 `3835e049`，但 FRED（`fred-published-daily`）与全部 margin 部署（0835/0850/0905/0915/2155）仍绑定旧版 `affb4cc7`。今晨 09:15 margin 运行即以旧版失败（`final margin evidence cannot precede the deadline`，09:14:59 起跑 1 秒即 fail-closed）。旧版未必是原因，但「夜链一半新一半旧」使 11-23 首样的归因变复杂，与 local-078/079 反复强调的「逐阶段按实际领取版本判定」相呼应。

### 2. 失败分类与补偿：词汇闭合已兑现，缺的是收敛治理

#623 的落地在源码可证：`RetryManager` 仅将瞬态失败送入自动重试、永久失败冻结并保留 `excluded_failures`（`retry_manager.py:82-90`，SQL 内过滤瞬态避免 LIMIT 窗口饿死新失败）；失败账本（`metadata.sqlite` `ingestion_log`，54,244 SUCCESS / 6,990 FAIL）以闭合词汇记录错误码与尝试次数。11-20 股息事故的修复也体现了「沿原源、确切公告日、逐日重试上限」的有界补采（local-065:78）。

但账本当前形态暴露了三个补偿层缺口：

1. **陈年 backlog 全量夜跑**：11-23 02:00 一轮对 6,948 条 FAIL 账目（fund_share WRITE_ERROR 3,589 条跨 2012–2026、etf_daily FETCH_ERROR 3,351 条跨 2012–2026）逐条重试，02:00 跑到 08:55。这与业界「有界重试（5–10 次）+ 死信隔离 + 监控死信深度」的共识相差一个机制：重试有界（每次尝试计数、attempts 封顶冻结）但 **backlog 无界、无隔离区、无老化升级**，每晚烧 Tushare 配额与近 7 小时机器时间，并与 07:30 复查、两融晨窗在时间上重叠。
2. **required 失败不升级**：margin_trading/2026-11-20 已 8 次尝试，与 fund_share/2026-11-16（11-22 时已多夜）同款——跨夜累积的 required 失败没有「第 N 夜仍失败→转为待办/告警」的出口，只会在账本里沉默增殖。
3. **B4 式精确补偿是手工授权动作**：11-19/20 的 ETF 市场份额缺口最终靠 00:40 人工执行补偿核销（local-081-validation:164-176），自动 repair 无法替代「按原件折叠别名」这类裁决级动作——边界清楚，但意味着「积压→人工」之间没有提醒机制。

### 3. 恢复：语义与配方是个人级标杆，物理状态归零

恢复**能力**证据充分：local-079 项 05（双范围目录提交后、回执前进程终止→重启恢复原登记时间，重复恢复不改写原截止）有隔离回归；local-080 C4（worker/截止/CLI 共用登记恢复，33 项覆盖）通过；#658 批次 5a 与 v3 备份演练（备份 114.7s/恢复 172.6s/验证 84.9s，20 通过/0 失败）历史 passed；`workstation-backup-recipe.md` 把 7 个 SQLite + 证据树 + 不可重拉事实的边界写得极清楚，且诚实声明「不承诺 24 小时 RPO、跨库不原子」。

恢复**状态**是另一回事：2026-11-23 用户指示删除旧 local-076 备份、11-16 迁移备份、v4 备份与未完成恢复副本并取消 C6 完整恢复验收（local-081:9、local-081-validation:157-160）。此刻 `data/backups` 不存在、`.cache` 内亦无替代清单——**RPO=∞**（自 11-23 00:40 切换后所有新增状态无恢复点）。C6 同盘演练曾给出量化预估：两套独立 SQLite 约 9.68 GiB、当时预计余量仅 2.68 GiB（local-081-validation:127-129）；对照当前 9.4 GiB 可用，**同盘已不可能再建一套备份**，恢复点问题与容量问题互锁。3-2-1 锚下「至少一份离介质副本」当前为零，这在地摊价外置盘/云盘（<2000 元/年预算内）即可解决，属裁决与采购而非工程。

另两处结构性脆弱（无人值守视角）：Prefect server/worker 为 11-12 起的裸用户进程，`start-prefect-server.sh:5` 注释明言 launchd 对 uv-python 卡死（#615）、由「21:45 预检 automation 兜底复活」——但**现役 server 的 automations 为空**（`/api/automations/filter` 返回 `[]`），也无任何 21:45 部署；即 #613 时期的自愈预检在当前环境不存在，进程死了夜链就静默缺跑。worker 为单实例 `ditto-data-1`，同样无看护。

### 4. 告警到端：链路最后一公里是空的，而且所有环节都诚实地承认了这一点

正面：C7 修复（local-081 A 组）已合入并通过隔离真 SMTP 收件验证——22:46 补齐、22:47 检查仍按 22:45 逾期事件发通知，同日一次投递、跨日独立、未配置回执保留首次时间、之后启用可补投（local-081-validation:14）。`close_mail.py` 的幂等交接回执（`pending_confirmation`/`smtp_accepted`/`not_configured`）与 `NotificationSettings` 的多渠道模型（email/Telegram/WeChat/DingTalk/Slack/webhook）说明机制层是现成的。

反面（本次探针直接验证）：

- `config/production/notification.env` 与 `config/development/notification.env` 均只有一行注释头——**零收件人**；SMTP 默认 `localhost:587`、无认证（与 local-078:127 的记录一致）。
- 实存回执佐证：`data/operations/close-session/mail/2026-11-19/overdue.json` 与 `2026-11-20/overdue.json` 状态均为 `not_configured`——逾期事件确实生成了、也确实没有送达。
- OTLP：observability 预设的 metrics/tracing exporter 均指向 `http://localhost:8428/opentelemetry/v1/metrics`（`observability/config.py:81-109`），但本机 8428/4318 **均拒连**——无 collector、无 VictoriaMetrics。local-079:75 早已单列「现有观测的上报超时」，local-080 C7 亦只承诺「声明依赖时才验到端」。
- 叠加子面 3 的自愈预检缺失与 automations 为空：**Prefect 侧没有任何 automation/通知规则**（无迟到 run 告警、无 worker 掉线告警）。

对无人值守单人系统的对抗结论：系统的每个环节都在诚实地把失败写进回执和账本（这是 SLI/SLO 分母诚实的高分项），但**没有任何一条把这些失败推出机器的通道**。SRE 锚「每条 page 必须可行动、按症状告警」在本系统退化为「症状全部入账、零 page」——值守者（用户本人）只有在主动打开工作台或读票时才会发现 02:00 已连续四夜 Failed、磁盘剩 4%。以「顶尖个人量化平台」标准，这不是缺口选择，是告警子面的系统性缺失；好消息是它的修复是纯配置级的（收件人 + SMTP 凭据 + 一次真实到件验收，C7 代码已就绪）。

### 5. 容量：低于 critical 线、无守门、与恢复互锁

趋势（全部只读实测或留证）：11-20 17:23 可用 18.5 GiB（卷 91%，`2026-11-20-ditto-data-operations-maturity.md:22`）→ 11-23 00:40 清理备份后约 18 GiB（local-081-validation:160）→ 11-23 08:09 清理工作树后 18.87 GiB（`.cache/cleanup-20261123/report.md`）→ **11-23 09:05–09:2x 探针 9.0–9.4 GiB（95%）**。即一小时内净耗 ≥9 GiB（当机另有全量 pit 测试在跑，属共享主机真实负载）；即便剔除突发，趋势线也明确向下。结构性占用：`.cache` 12 GiB（其中 `cleanup-20261123/retired-worktrees` 表观 11 GiB，APFS 克隆共享块但仍是潜在回收项）、provider_payloads 6.0 GiB、metadata 5.0 GiB。

对抗性追问「磁盘满了会怎样」：生产代码中 `disk_usage`/ENOSPC 处理**零实现**；规范发布的「先安装内容寻址文件 + fsync 再 SQLite 事务确认」在中途 ENOSPC 会留下可校验的孤儿/中断（孤儿预检保护已登记版本，`canonical_data.py` 语义），但夜链会当场失败且——回到子面 4——失败通知不会送达任何人；local-080 D3 的「先量空间再处置可重建临时物」仍是待办未落地。业界锚（warning ≥20% free、critical <10%）下，4% 已在 critical 区间下方，且备份集（9.68 GiB 量级）已无处可放。容量是本维度唯一「今晚就可能咬人」的子面。

## 差距清单

| # | 差距 | 严重度 × 修复成本 | 建议处置 |
| --- | --- | --- | --- |
| G1 | 告警到端为空：零收件人/零 SMTP/OTLP 无采集端/automation 为空 | 高 × 低（配置级，C7 代码已备） | 裁决票签署前完成：配置收件人与 SMTP 凭据、一次真实到件验收；OTLP 要么起本机 collector 要么显式 `none` 关闭出口消除超时噪音。作为 11-23 首样验收的前置。 |
| G2 | 磁盘 4% 余量、无空间守门、与备份互锁 | 高 × 低-中 | 立即：盘点 `.cache/cleanup-20261123`（11 GiB 表观）等可再生项；短期：在夜链入口加最低空间预检（如 <20 GiB 拒跑并告警），落实 local-080 D3 的空间守门；中期：外置介质/云做一份离机备份解开互锁。 |
| G3 | 02:00 补偿不收敛：backlog 无界夜跑近 7 小时、required 跨夜不升级 | 高 × 中 | 给陈年失败加隔离/暂停窗（DLQ 语义：超过 N 次或 M 天移出自动重试队列、进待办清单）；required 失败第 2 夜未解即触发（到端后的）告警；限制 repair 运行时长预算。 |
| G4 | 物理恢复点为零、C6 完整恢复未验收（用户裁决取消） | 高 × 中 | 作为可重开后置裁决提交 local-092：在容量恢复后重建一个实存恢复点（异介质优先），完成一次 C6 全量恢复对拍；在此之前明确记录 RPO=∞ 的接受范围。 |
| G5 | Prefect server/worker 无看护：#615 后 launchd 弃用、注释引用的 21:45 预检 automation 现役不存在 | 中 × 中 | 最小实现「运行前探活」：21:45 前后探 server/worker 心跳，异常即（经 G1 通道）告警；或用 cron+健康检查脚本替代 launchd。恢复 #613 时期的双自愈预检承诺。 |
| G6 | 磁盘满行为未定义：发布/SQLite/备份在 ENOSPC 下的失败面未演练 | 中 × 中 | 隔离环境注入低空间反例一次，验证「发布中断留孤儿、账本不脏、恢复路径可走」，把结论写进备份配方。 |
| G7 | 版本 fleet 混布：FRED 与 margin 五条仍 `affb4cc7`，收盘四条 `3835e049` | 中 × 低 | 首样取证时按实际领取版本分别记账（既有规则）；择机统一 FRED/margin 部署版本，减少归因面。 |
| G8 | 晨窗链（margin 0915 今晨 fail-closed、FRED 0730 FETCH_ERROR）未收敛 | 中 × 中（挂起） | 随 E4 晨窗专项处理；本票只登记事实：11-23 09:15 `final margin evidence cannot precede the deadline`、FRED 双数据集 FETCH_ERROR。 |

## 候选可接受缺陷

| # | 候选项 | 接受条件 | 复核时点 |
| --- | --- | --- | --- |
| A1 | 定时备份暂缓 + 手动配方（既有用户裁决） | 保持至少一份实存恢复点（异介质或同盘但容量允许）且 C6 曾全量演练通过；当前条件**不满足**（恢复点为零），暂列为缺陷而非可接受 | G2/G4 落地后复核；裁决票记录 |
| A2 | OTLP 不做端到端监控 | 维持 local-080 C7 的「仅声明依赖时验到端」口径，且把 exporter 显式置 `none` 或补 collector，消除无谓超时 | 若未来启用 SLI 看板即重开 |
| A3 | 补偿只 fail-closed、不自动升级 | G1 告警到端后，「连续 N 夜 Failed」能转为一条可行动通知；否则不可接受 | C2 五日窗收口时 |
| A4 | 单机单 worker、共享主机（goalx 4201、测试同机） | 个人级资源锚下属预期取舍；写入重叠（D2/D3）实测不威胁截止即可 | 11-23 首样 + D2/D3 实测后 |
| A5 | 修复链留永久 `unknown_at_deadline` 灰账（11-20 型） | 有一次性人工对账把灰账清到「已解释」，且重发布路径保留原登记事实（local-079 项 05 已保证） | 首次对账后抽查 |
| A6 | 陈年 ETF 份额/行情历史洞（fund_share 3,589、etf_daily 3,351 条 FAIL 账目） | 明确声明为「历史补洞、非 required、有界推进」并移出每夜全量重试（G3 的隔离窗），不冒充覆盖 | G3 落地时 |

## 业界锚引用

- 症状告警与可行动性：Google SRE《Monitoring Distributed Systems》——「按症状 page、cause 留在 dashboard；健康监控管道应简单可推理」；《Being On-Call》——「每条 page 必须可行动」。对照：本系统症状全量入账但零 page。 [Ch.6](https://sre.google/sre-book/monitoring-distributed-systems/) · [Ch.11](https://sre.google/sre-book/being-on-call)
- SLO 告警与单人性：SRE Workbook《Alerting on SLOs》《On-Call》——多窗口燃尽率、告警疲劳治理、单人值守需严控 page 数（≈2/shift 量级）。对照：C2 五日逐截止台账即「SLO 分母」实践，缺的是失败时的通知通道。 [Workbook Ch.5](https://sre.google/workbook/alerting-on-slos/) · [On-Call](https://sre.google/workbook/on-call/)
- 磁盘阈值：业界通行 warning ≈ 20% free / critical < 10% free，且需按数据卷与根卷分别告警、按绝对余量而非仅百分比。对照：当前 4% 已在 critical 之下且无任何告警。 [Monitoring alerts roundup](https://www.google.com/goto?url=CAESmQEBxCJF1--bjra1Kv8fk7LYke7uLKq70tfuxtnwSX9-FC0ALlU1vBSoaVk7leAL9dPgSM4ERpclgIdJJ2yOjd8MFlqZah9OqUq2W2c9PSl8AMRe8UyAvxErM_DPytU_Eq) · [AWS RDS free space %](https://www.google.com/goto?url=CAESkgEBxCJF13wwNImO6bwJ4fPAU5qMV5bTPksCMPaLwDmjeeB4j3NeCQAwxFFARKaWIeffCBBcOpjDATkYFdfKVNoXQEhG)
- 有界重试与死信隔离：Azure Event Grid（5 次或 30 分钟先到者死信）、Google Pub/Sub 死信主题、RabbitMQ 退避+投递上限共识：5–10 次封顶 + 隔离区 + 监控死信深度。对照：G3 的 backlog 隔离与升级缺位。 [Azure Event Grid retry](https://learn.microsoft.com/azure/event-grid/delivery-retry) · [Pub/Sub DLQ](https://docs.cloud.google.com/pubsub/docs/dead-letter-topics) · [RabbitMQ Quorum Queues](https://www.rabbitmq.com/docs/quorum-queues)
- 备份 3-2-1 与 RPO：3 副本/2 介质/1 离机；SMB 与个人工作站常以 24h RPO 为可接受线。对照：当前离机副本数 0、RPO=∞。 [Backblaze 3-2-1](https://www.backblaze.com/blog/the-3-2-1-backup-strategy) · [SMB 24h RPO](https://www.google.com/goto?url=CAESZgHEIkXX_EaxTR2NWmAVRpwwzKFZjTFG-G5mtPT0NjxSz_LZo-I6tonRdxekZuGtsbBLBobW774fha_KLWW16vwg0K2L2_foHX8s7h6ptGLLy_cDMh6h7_C-8_e4QhfZ)

## 证据引用

**票面留证**（`docs/evidence/734-local-handoff/local-tickets/`）

- local-089.md:13-23（Question 与取证指路）；local-082.md:18-22（对标锚与 HITL 时点）。
- local-065.md:75-81（11-20 股息缺证事故：Prefect `Cached` 碰撞根因、零行股息留证、23:00:09 手动恢复）；:84-88（11-21 只读核对，`open_at_check`/`not_configured`）；:99-104（11-23 四段排程表）。
- local-078.md:127（「两个配置均为 0 个收件人，SMTP 主机均为默认的 localhost…历史两条告警回执均为 not_configured」）；:129-136（11-22 切换与四段待领取表）；:88（夜链验收口径含 SMTP 单列）。
- local-079.md:67（项 05 提交后回执前中断恢复）；:75（「若运行验收依赖 OTLP 指标出口，验证正式采集到端；现有观测的上报超时单列」）；:150-153（收盘探测计时与「正式 OTLP 到端仍待实际取证」）。
- local-080.md:62-71（六项裁决：C2 五日、核算脚本）；:128（C6「当前正式上一版物理备份已删除」）；:129（C7「现有证据为通知未配置」）；:137（D3 空间守门）；:196-211（B/C/D 台账）。
- local-081.md:9（「用户允许本次本地切换跳过 C6，要求删除备份，C6 完整恢复未验收」）；:107（C7 验收条件）；:123-130（C6 同盘恢复点与 9.68 GiB 预估）。
- local-081-validation.md:14（C7 隔离 SMTP 实收证据）；:147-160（11-23 00:40 切换、备份删除、余量约 18 GiB）；:164-176（B4 ETF 补偿）；:182-187（`01a20420-…` 四段运行 ID 表）。
- `docs/evidence/734-local-handoff/local-081-validation.md` 同上；`docs/operations/workstation-backup-recipe.md:1-60`（手动唯一入口、不承诺 24h RPO、7 库清单）。
- `docs/research/2026-11-20-ditto-data-operations-maturity.md:11`（修复前 7/7、10/10 业务失败样本）；:22（11-20 17:23 可用 18.5 GiB、卷 91%、du 分解）；:23（v3 备份演练 passed）。仅作历史证据输入。

**源码**（`packages/`、`apps/`、`scripts/`）

- `packages/application/src/ditto_application/processes/ingestion/retry_manager.py:31-32`（`RepairIncomplete` 注释）；:36（#623 口径）；:82-90（仅瞬态进自动重试）。
- `apps/backend/src/ditto_apps/jobs/flows/deploy.py:37-52`（四段与 FRED/margin cron，Asia/Shanghai）。
- `apps/backend/src/ditto_apps/jobs/close_mail.py:36-70`（幂等邮件交接回执）。
- `packages/platform/src/ditto_platform/services/notification/config.py:12-27`（SMTP 默认 localhost:587、`email_to=""`；多渠道模型）。
- `packages/platform/src/ditto_platform/foundation/observability/config.py:77-109`（dev/prod 预设 exporter=otlp、vm_endpoint=localhost:8428）。
- `scripts/start-prefect-server.sh:1-7`（launchd 对 uv-python 卡死 #615；「由 21:45 预检 automation 兜底复活」——该 automation 现役不存在）；`scripts/start-prefect-worker.sh:1-14`（终端血统启动）。

**当机只读探针**（2026-11-23 09:00–09:30 上海，均非破坏性）

- Prefect API（127.0.0.1:4200）：13 条部署（四条收盘链 + FRED + margin×5 + 3 条未排程）版本与 cron 全量读回；`automations/filter` 返回 `[]`；11-20~11-23 夜链逐夜运行状态与 `RepairIncomplete`/`FETCH_ERROR` 消息原文（见 §1 表）；今晚四段 `Scheduled` 且绑定 `3835e049`，与 local-081-validation 台账一致。
- `data/metadata/metadata.sqlite`（mode=ro）：`ingestion_log` 54,244 SUCCESS / 6,990 FAIL；FAIL 构成 fund_share WRITE_ERROR 3,589（2012-01-04~2026-10-30）、etf_daily FETCH_ERROR 3,351（~2026-07-10）、margin_trading/2026-11-20 FETCH_ERROR attempts=8（last 11-23T09:05:05）；11-23 02:00 后被重试的 FAIL 条目 6,948。
- `data/operations/close-session/`：`deadlines/2026-11-20/{11-20-2245,11-21-0730,11-22-0730,11-23-0730}.json`（`open_at_check`/`ready_by_deadline`/`unknown_at_deadline`×2）；`mail/2026-11-19|20/overdue.json` 均 `not_configured`。
- 配置与端口：`config/{production,development}/notification.env` 仅注释头；127.0.0.1:8428 与 :4318 拒连。
- 磁盘与进程：`df`（Data 卷 239,362,496 KiB、可用 9,438,368→9,860,740 KiB，95%）；`du`（`.cache` 12 GiB，其中 `cleanup-2026-11-23/retired-worktrees` 11 GiB；provider_payloads 6.0 GiB、metadata 5.0 GiB）；`ps`（Prefect server 11-12 起、worker `ditto-data-1`、goalx server 4201 同机、生产 API 运行于 `ditto.worktrees/local-081`）；`.cache/cleanup-20261123/report.md`（08:09:35 可用 18.87 GiB）。
- 联网取证 4 次（SRE 告警、磁盘阈值、有界重试/DLQ、3-2-1），来源见上节。

## 挂起项与翻盘条件汇总

- **11-23 夜链四段首样**（今晚 21:55/22:45、明晨 02:00/07:30）：裁决签署前按 local-078:88 口径逐段核对实际领取版本、终态、回执与告警状态。若四段全绿且 repair 收敛（margin_trading/11-20 解除或进入待办），子面 1/2 维持基本达标并可上修；若主链发布受阻或 02:00 第五夜 Failed，子面 1 降至不达标。
- **C2 五日窗**：从各用途最终相关部署起算（六项裁决口径），本票显式挂起。
- **E4 晨窗**：今晨 09:15 fail-closed 与 FRED 双数据集 FETCH_ERROR 已登记为输入，判定留 E4 专项。
- **C6 完整恢复**：用户裁决取消后未复验，恢复子面的终评以「G2/G4 落地 + 一次全量对拍」为翻盘条件。
