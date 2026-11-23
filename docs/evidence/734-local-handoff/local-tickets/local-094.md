# local-094 · 终审补充研究：repair 队列积压机制断点定位

- 标签：`wayfinder:research`
- 状态：已完成研究，关闭待汇入
- 负责人：zcode-agent
- 父票：local-082（数据侧终审评估地图）
- Blocked by：无
- 创建：2026-11-23 · 更新：2026-11-23
- GitHub 同步：无

## Question

local-083/089 报告发现 02:00 repair 连续四夜 Prefect Failed：对约 6,300 个**已有 parquet 存储行**的历史日（etf_daily/fund_share 跨 2012–2026）反复枚举重试（6,948 条陈年 FAIL 账目，一夜近 7 小时无 DLQ），而 11-20 真缺的七个参考数据集零尝试。定位机制断点：repair 的待办枚举来源（失败台账键？检查点？）为何对账后已存储的行不销账、成功判定为何不覆盖这些键；11-20 七个参考数据集为何未进队列。给出有界修复规格选项（成功即销账/DLQ 隔离/枚举窗口截断/键语义修正）及各自影响面与风险。产出为 local-092 改进计划 P0 项的规格输入。

### 取证指路

- 现象留证：`docs/research/data-final-review-2026-11-23/01-completeness.md`（repair 段）与 `07-operational-stability.md`。
- 机制入口：retry_manager（源码内 issue 注释 `retry_manager.py:36` 一带）、#623 失败分类词汇闭合、local-043 检查点毒化史（空记 SUCCESS 毒化教训——本次疑似其镜像：FAIL 记录无法被成功解除）。
- 只读取证；不动生产状态根。产出报告写 `docs/research/data-final-review-2026-11-23/11-repair-backlog-rootcause.md`，票面记结论。

## 2026-11-23 研究结论

- **机制断点**：约 6,300 个历史日不是被重试阶段（#623 有界，三夜工作量 0/1/0）重试，而是被空洞扫描与近窗刷新按「有无合格完成快照」枚举，该路径不读 attempts；11-21、11-22 两轮资格收紧使存量证据一夜归零，逐日重取因范围/逐日两套门必败，fund_share 失败后留下未闭合意图自锁为 pending，销账条件与存储事实脱钩。
- **另两处**：11-20 七个参考数据集源于当日日更 42/46 任务 Prefect `Cached`，而 repair 与终态判定只认 FAIL 行，「从未尝试」不可见；margin_trading/11-20 是 repair 06:39 成功后被晨窗 flow 覆写回 FAIL（与 local-043「空记 SUCCESS」互为镜像：假 FAIL 毒化检查点）。
- **推荐**：P0 枚举窗口对齐必需窗口 + 近端优先 + 窗口外尝试预算 + 运行时长预算（小改、无 schema 变更）；P1 修键语义（陈旧意图闭合、失败落账并保留上次成功事实、未尝试探测）；P2 一次性证据升级或裁决收敛存量。今晚 02:00 不改代码预计再跑约 7 小时，是否暂停 `daily-repair-prod` 待用户裁决。

报告：[11-repair-backlog-rootcause.md](../../../research/data-final-review-2026-11-23/11-repair-backlog-rootcause.md)

## 2026-11-23 运行处置记录（用户裁决后执行）

用户裁决（2026-11-23 晚）：暂停今晚 02:00 repair，明日合入 P0 后恢复，以修复版首夜作为 02:00 段首个自然样本。已执行并复核：

- `prefect deployment schedule pause daily-repair/daily-repair-prod <调度ID>`（cron 0 2 * * * Asia/Shanghai）。
- 暂停时 Prefect 自动移除该调度创建的全部待跑（11-24/11-25/11-26 02:00 三条），复核无 SCHEDULED/CANCELLED 残留。
- 其余部署未动：今晚 21:55/22:45 与明晨 07:30 段照常留证。
- 13:49 的全量重部署重建了该调度（首次暂停的 `0d840906-…` 已不存在）并恢复为 Active，已再次暂停：现行调度 `b0deb2cf-ac89-4881-9c2d-cb6323bec74b`，Active=False，无 02:00 排程。**每次重部署都会重建该调度并恢复为 Active、清空版本戳**，重部署后必须重新暂停并回写版本（见 local-092 执行回执）。

**恢复程序（P0 合入与正式切换时必须执行）**：重部署会把该调度重建为 Active，无需 resume；核对 `prefect deployment schedule ls daily-repair/daily-repair-prod` 为 Active=True 且当晚生成新的 02:00 排程。若重部署时该调度仍为暂停态，则用同一命令取**当前**调度 ID 后 `prefect deployment schedule resume daily-repair/daily-repair-prod <当前ID>`（调度 ID 每次重部署都会变，不要沿用旧 ID）。恢复后首夜 = 02:00 段修复版首个自然样本。
