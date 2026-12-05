# 工作站备份配方（#446；#630 扩展数据层不可重拉事实）

单用户本地工作站的唯一备份入口。替代已删除的三层备份包装与发布候选
验收链（成本审计 C7）；不提供自动调度、引用垃圾回收或云备份。

## 恢复边界（先读）

- 备份保证**当前可用状态**：paper/manual 账本与用户输入、agent 状态、
  当前策略/配置与 review/activation 事实、holdout 消费记录，以及**数据层
  不可重拉事实**——catalog 摄取证据账本（flows/完成证据/快照链）与
  provider payload 原始载荷留存。
- 旧实验的历史 raw payload 与 artifact 是**证据树**：缺失不阻断当前
  恢复，但对应历史**显式不可重放**——重拉得到的是新观察与新快照，不冒
  充旧版本；payload 留存缺失时当前数据仍可读，但历史对账/审计锚不可
  重放；缺依赖的旧 COMPLETE 只说明曾经完成，不是新数据可读证据。
- **域未初始化语义（#630）**：库文件连同父目录一起缺失＝该域从未初始
  化，manifest 记 `present:false`（恢复后该域无状态，verify 记 WARN）；
  父目录存在而库缺失＝必需对象缺失，备份与恢复均 fail closed。
- 规范发布 Parquet 属于当前可用数据，随目录一起备份；普通可重建市场缓存按覆盖合同重拉。备份持有规范发布锁，仍须停掉其他写入进程。
- 恢复点＝最近一次成功手动备份；两次备份间新增状态可能丢失。天级恢复
  时间是目标，**不承诺 24 小时 RPO 或"不丢数据"**。
- 停写窗口内逐库复制，单库一致性由 SQLite Backup API 保证，**跨库不原
  子**——恢复后以 `verify` 的业务事实检查为准，不以"库能打开/行数相
  同"为准。

## 精确恢复清单

7 个物理 SQLite 库（相对 `DITTO_DATA_ROOT`，不是三个逻辑域）：

| 相对路径 | 恢复对象 |
|---|---|
| `metadata/metadata.sqlite` | 数据 catalog、摄取证据账本（ingestion_log／分区完成证据／供应商快照链）、策略治理/激活事实（`strategy_active_pointer`/`strategy_activation_event`） |
| `canonical/catalog.sqlite` | 已登记规范数据版本、当前指针和撤销状态 |
| `research/research.sqlite` | 实验规格/run、**holdout 消费事实**（`holdout_claim`） |
| `trading/trading.sqlite` | paper/manual 账本（`paper_sessions`、`account_journal_events`） |
| `agent/agent.sqlite` | agent 运行状态（`agent_sessions` 等） |
| `agent/agent-presentation.sqlite3` | agent 展示层状态 |
| `agent/agent-shadow/decision-opinion.sqlite` | agent 影子意见 |

证据树（存在则必须带内容身份恢复；缺失→对应历史显式不可重放）：

| 相对路径 | 不可重放声明 |
|---|---|
| `canonical/versions/**`、`canonical/objects/**` | 已登记版本必须完整且实际 Parquet 可读，包括在途任务绑定的非当前版本；未初始化时仅记 WARN |
| `source_observations/**` | 标准化前的源业务响应、独立取得记录与来源依据；已登记观察的记录或内容丢失则拒绝备份/恢复 |
| `strategy-artifacts/**` | 当前运行的固定输入绑定及结果文件 |
| `provider_payloads/**` | 当前状态可恢复，历史对账/审计锚不可重放 |
| `research/artifacts/**` | 当前状态可恢复，旧实验不可重放 |
| `operations/close-session/**` | 收盘首次发布、核验与失效、原定截止、晚补、待办以及告警交接的原始业务记录 |
| `fuyao/dumps/adjustment-factors/retained/**` | 已留存的 Fuyao 复权对账原件，按回执引用的摘要校验 |

路径覆盖部署注意：`SQLITE_PATH`/`DITTO_TRADING_SQLITE_PATH` 等环境变量
会搬走单个库；使用覆盖时不要直接套本配方默认路径，先停写并把各库实际
路径显式列入备份目录。配置（`.env`/`config/`）在数据根之外，另行纳入
主机级备份。

## 命令

```bash
# 1) 停写：停掉 CLI/调度/agent 等全部写入进程，确认无 -wal 增长
# 2) 备份（备份目录必须不存在；逐库 SQLite Backup API + sha256 校验）
python -m ditto_apps.scripts.workstation_backup_recipe backup \
    --data-root <DITTO_DATA_ROOT> --backup-dir <新备份目录>

# 3) 恢复演练（目标根必须为空；恢复到临时根，验证后再切换）
python -m ditto_apps.scripts.workstation_backup_recipe restore \
    --backup-dir <备份目录> --data-root <空目标根>

# 4) 校验：完整性 + 每域业务事实（账本/策略激活/数据层证据/holdout/agent）
python -m ditto_apps.scripts.workstation_backup_recipe verify \
    --data-root <目标根>
```

同一 APFS 卷空间有限时，备份和恢复均可加 `--clone`。备份仍用 SQLite Backup API
建立停写库副本，证据树用写时复制。恢复预检通过后独立克隆备份库和证据树，继续核对
完整摘要及业务事实。克隆保留独立文件和目录身份，底层范围可共享物理块。卷或设备
损坏的恢复依赖独立介质。克隆失败直接报告，由操作者按目标卷容量重新选择备份介质。

`verify` 退出码非零＝恢复失败；每条检查输出 PASS/WARN/FAIL：
- FAIL：必需库缺失（父目录存在而库被删，或备份在册而恢复后缺失）、
  完整性校验失败、恢复内容与备份业务身份不符、业务事实查询出错
  （非缺表）、manifest 在册 `present:true` 证据树恢复后缺失或内容
  哈希与备份不符（#658 批次1C——此前只核对数据库，payload 树丢失
  不可见）。
- WARN：业务表存在但 0 行（该域当前无记录）、表不存在（该域未初始化）、
  库与父目录一起缺失（该域未初始化）、证据树 `present:false`（按恢复
  承诺输出对应「不可重放」声明）。

恢复在创建目标文件前校验 manifest 的版本、必需条目、路径及备份
SHA-256。v4 增加收盘证据和 Fuyao 对账原件；v3 按旧清单恢复，并对这两项输出 WARN。SQLite 恢复后按 schema 和完整有序字段值核对逻辑摘要；字节布局
变化不影响业务等价。目标根的 `restore-manifest.json` 保留备份基线，
`verify` 据此检查恢复后的内容漂移。此校验用于停写的恢复演练；恢复正常
写入后，内容与旧恢复点不同是预期行为。

新登记的普通回测报告及参与证据用 `strategy-artifacts` 下的相对身份定位。
旧绝对路径只有在备份记录可证明它属于原受管根时才从新根读回。
再次备份保留已验证的原根记录。恢复校验按同一定位检查报告原件，
并核对新报告文件摘要。旧索引指向未知外部目录时报告缺口。
演练须让旧根不可达，再打开同一运行的摘要、净值、逐笔和相关参与证据。

## 工作台基线首次激活

用 `ditto data-products stage-workstation-baseline` 在当前两处收盘资格和规范版本
同时可核对时登记候选。候选组合包含各范围的实际日期以及固定来源证据。记录完整
基线身份，从停写备份恢复到异根后，通过
`ditto data-products workstation-baseline --baseline-id <候选>` 读回同一组合，
并核对所承诺输入的实际消费者。首次正式切换使用
`ditto data-products activate-workstation-baseline <候选> --restored-root <异根>`。
已存在生效基线时，明确传入其身份 `--previous`，防止覆盖并发发布。日常分范围
发布核验完成后即更新组合，旧身份可原样读回。

## 持久状态切换的恢复点

切换前核对旧 Web/API/worker 制品与配置，并用停写窗口里的规范版本、SQLite
和证据树建立同一恢复点。记下备份目录及清单 SHA-256，用该目录恢复到异根，
在旧路径不可用时完成下列恢复演练。登记值守者实际可取的位置；涉及异机或
独立介质时，从承诺的介质及目标环境验证取回。校验输出和软件制品用于定位，
数据回退需要可访问的物理备份。观察窗结束前，保留能配合旧构建恢复的备份；
若提前更换，先从后继位置恢复并确认覆盖同一回退承诺。

记录最后成功写入、停写起止、API 停止与重新 ready、异根恢复及业务读回完成
时刻。停写时长、API 中断时长和完整恢复时长单列。可能丢失区间从实际恢复点
的最后成功写入算起，按恢复范围确认。

需要回退时先确认回退目标和状态根，再停掉新根的写入。若切换后已产生新事实，
先按同一配方把新根另存并确认收盘、来源、报告及适用账本和 Agent 状态可读取。
沿旧构建的显式配置指向经验证的恢复根，另保留新根和切换后备份供追查及逐项
补录。跨 schema 的新事实由各原业务入口按其身份、幂等规则及既有授权处理；
原件、晚补及修正后的事实各留可追溯记录。

## 恢复演练核对单

演练必须在实际备份目录的临时恢复根上完成并通过 `verify`：

1. 账本：会话、事件和金额与备份逻辑身份一致（FAIL 级）。
2. 当前策略/配置与 review/activation 全部字段与备份一致（FAIL 级）。
3. 数据层证据账本：目录条目、摄取日志、分区完成证据、供应商快照、
   证券身份、交易日历可读且与备份逻辑身份一致（FAIL 级）。
4. agent 各库状态与备份一致（FAIL 级；域未初始化时 WARN）。
5. holdout 消费身份和状态与备份一致（FAIL 级）。
6. 当前运行必需文件缺失 → `verify` 明确失败。
7. 可选证据树缺失 → 恢复继续，输出对应「不可重放」声明，不得清零
   既有事实（holdout 消费、账本、catalog 证据）。

最近一次真实根演练记录：[operational-acceptance-verification.md](
../data/operational-acceptance-verification.md)（#630，2026-11-03）。

## 与其他恢复线的关系

- R3 研究域验收的 `r3_research_backup`（`docs/runbooks/backup-restore.md`）
  是 R3 live acceptance 的组成，不属本配方。
- R2 运维门的可恢复性演练内嵌在 `r2_data_acceptance`，不属本配方。
- 本配方只做工作站级灾后恢复；上述验收线的证据边界见各自 runbook。

## 规范发布恢复与残留清理（local-050）

配方支持 v3 和 v4。备份、恢复预检及恢复后验证均核对各已发布范围的当前指针，读取所有已登记清单及文件，核对内容摘要、物理 schema、实际行数并物化 Parquet；共享对象只验证一次。源观察按留存记录与 SQLite 取得关联校验内容，不用残缺目录的树摘要证明完整。无原始观察关联的旧输入不获得原始字段留存声明。撤销状态原样恢复；可恢复不代表撤销版本重新获准使用。未提交 staging 不纳入备份。

失败发布留下的未登记文件可先预览再删除：

```bash
uv run ditto data-products canonical-orphans
uv run ditto data-products canonical-orphans --apply
```

两次调用都在同一发布锁下重新核对全部已登记版本。只清理目录内已知命名的未登记对象、清单和 staging；保留已登记版本（包括已撤销版本）、正在消费的文件、所有源观察和未知文件。不做历史保留策略或历史版本 GC。当前版本清单损坏时先恢复备份，不用删除规避验证。


收盘截止按两范围首次完整核验的时间判定。重验将最新时刻保存在核验回执，首次时刻仍可从原始见证读回。

恢复校验将已声称可用的收盘版本、业务日和范围与已登记清单对拍，并核对核验回执列出的对象。缺少所引用的规范版本或 Fuyao 原件时，校验失败。仍声明可用的范围须有对应版本、范围和业务日的当前核验回执。当前核验回执缺失或不匹配时，备份、恢复和校验会指出该范围的核验缺口。历史核验与不可解析的回执按原字节保留。

02:00 补偿和 07:30 复查遇到无法读取的业务日回执时会继续检查其他日期。定位信息和处理时间保存在 `operations/close-session/recovery-errors/<业务日>.json`。从已验证的备份恢复原件后，下次扫描会重新处理该业务日并记录恢复时间。
