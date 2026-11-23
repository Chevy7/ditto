# local-092 · 数据侧终审判决：总判定、可接受缺陷终版与残余改进计划

- 标签：`wayfinder:grilling`（HITL——用户逐项签署）
- 状态：开放，未认领
- 负责人：chevy（签署人）
- 父票：local-082（数据侧终审评估地图）
- Blocked by：local-083、local-084、local-085、local-086、local-087、local-088、local-089、local-090、local-091、local-093、local-094
- 额外签署条件：2026-11-24 晨夜链自然样本（21:55/22:45/07:30 三段照常）与 Fuyao 首个自然样本落地之后；**02:00 repair 段按 2026-11-23 用户裁决暂停**（见 local-094 处置记录），其首个自然样本改为 P0 修复版恢复后的首夜，签署时按「临时评分+挂起」处理该项
- 创建：2026-11-23 · 更新：2026-11-23
- GitHub 同步：无

## Question

汇齐九维研究结论后，与用户逐项签署数据侧终审三件套：

1. **总判定**：以「机构级方法论 × 个人级资源」为锚，Ditto 数据侧当前是否达到顶尖个人量化平台标准（达标/条件达标/未达标，附一页论证）。
2. **可接受缺陷终版清单**：九维候选缺陷逐项裁定——接受（附触发条件与复核时点）/拒绝（转改进计划）/待定；与 2026-11-20 旧清单的差异点明示。
3. **残余改进计划**：带优先级（P0/P1/P2）、每项的触发条件、投入理由与成本估算；含对既有后置裁决的重开裁定（分钟线、定时备份暂缓等）；实施票在本票签署后从地图毕业。

签署规则：依赖 C2 五日窗/E4 晨窗的子项按「临时评分 + 显式挂起」签署；后续窗口结果翻盘时在本票追加裁决记录，不重开整票。

### 2026-11-23 用户预裁（先于签署记录）

**磁盘/容量与备份恢复类不修**：local-089 容量子面、local-090 磁盘子面、local-086 C6 替代方案（同卷 clone 恢复点/外置 SSD）均记为受机器资源限制的**已接受约束**，只记录不排修复，磁盘水位断言亦不再单列。复核时点=换机或扩容时重开。

### 议程草案（签署时逐项过，附初步建议）

1. **告警链修复**（⑦不达标主项）：SMTP 实际收件人由用户提供；OTLP exporter 指向不存在的 VictoriaMetrics——建议移除死指向而非落地新组件；Prefect automations 补 21:45 预检；进程看护建议维持手动（个人机）。
2. **DQ 收口策略**：等 local-093 结果定 fail-closed 范围；初步倾向「规则缺失默认 fail-closed + 白名单过渡」。
3. **因子链 P0 包**（⑥唯一未达标维）：G1+G3 合并唯一权威标签实现（复用 ML 线 `research_labels`）+G2 统一复权口径+G5 旧全量报告路径退役+G6 cs_rank 语义+G4 重叠自相关标注，整包 P0。
4. **B 族（ETF 市场分类）处置**：第 5 轮适配器补丁已超「二次复发即重构」规则——授权根因重构（单一权威市场分类源）或显式豁免。
5. **财务表发布进价格执行版**：155 决策日 0/N 为完备性最大单点——建议 P1 与首批正式策略消费者绑定（同 F1 逻辑）。

### 预排改进计划项（无需讨论，签署时打包确认）

FRED/margin 五条 flow rebind 当前版；总览汇总计数错位；missing/stale 七类归因；etf_reference 三口径合一；09:15 守卫先留证再抛；not_applicable 恒 0；`docs/data/pit-time-semantics.md` §1.4 行业分类记载刷新；300s 构建目标拆两档。

### 签署前核对

- 九张研究票全部关闭且报告齐备（`docs/research/data-final-review-2026-11-23/`）。
- 11-23 夜链四段与 Fuyao 首样结果已留证（引用 local-078/081 对应段落）。
- 放行底线清单（无倒灌/无静默缩宇宙/无混版/无缺失填正常/无用迟到数据追认准时等）逐条对照。

## 2026-11-23 议程预决（当晚讨论已定，签署时逐项确认生效）

五项议程裁定：

1. **P0 排期=单线程串行**：明日 repair P0（枚举窗口截断+DLQ 护栏）→傍晚恢复调度→顺手 FRED/margin 五条 rebind+09:15 守卫先留证再抛；明晚验证 02:00 修复版首样。后天起一天一项带验收：因子链 P0 包 → DQ 机制层 → 告警链。
2. **告警链四件套**：SMTP 真收件人（用户已于 2026-11-23 提供验收收件邮箱 `364866706@qq.com`，启用条件见下）+摘除死 OTLP 指向（不落地 VictoriaMetrics，OTel 桥保留本地 handler）+重建 21:45 预检 Prefect automation+进程看护维持手动。
   - **收件地址暂未写入 `notification.env`**（2026-11-23 核对）：`email_to` 一旦非空即创建邮件发送器，`close_mail.py` 对「先前回执为 `not_configured`、现已配收件人」会补投；SMTP 不通时回执由 `not_configured` 变为 `failed`，且每次检查重试。必须与 SMTP 主机、端口、发件账号、授权码一并配置，并做一次真实到件后再启用。在此之前今晚夜链的邮件回执仍为 `not_configured`。
   - **修正 local-089 的「纯配置级」判断**：通知设置只从受控的 `config/{production,development}/notification.env` 读取，没有数据源令牌那套「环境变量 > keyring > 配置文件」通道；SMTP 授权码写进该文件即入 git。需要一处小代码改动让通知凭据走 keyring。另 `EmailSender` 只支持 STARTTLS（587），没有 465 隐式 SSL，QQ 邮箱能否走 587 须实测，不通则补 `SMTP_SSL`。
   - **授权码**由用户在 QQ 邮箱设置中生成并存入系统钥匙串（项目 `.venv` 的 keyring 后端已确认可用），不经票面或对话传递。键名定为 service=`notification`、key=`email_password`（沿用「来源名 + 密钥名」惯例，与设置字段同名），实现时按此读取。存入命令（无回显输入）：
     `/Users/chevy/Desktop/code/ditto/.venv/bin/python -c "import getpass,keyring; keyring.set_password('notification','email_password',getpass.getpass('QQ SMTP 授权码: '))"`
3. **复发家族**：B 族（ETF 市场分类）授权 P1 根因重构（单一权威市场分类源）；C/E 进复发家族登记表，族内变更合入前须附影响数，再复发自动升级必改。
4. **财务表发布进价格执行版=P1**，触发条件=local-074 首批签收启动，同批发布同版验收，不单独提前。
5. **总判定=「条件达标：核心正确性骨架达机构方法论标准，因子链与运维配置面待 P0 收口」**，附重升条款：P0 落地且因子链过一次真实全市场窗口评价后，总判定升级为「达标（附已接受缺陷清单）」，以补充裁决记录完成，不重开评估。

改进计划骨架（签署时确认）：

- **P0**：①repair 窗口截断+DLQ 护栏（时限：明晚）②因子链包（G1+G3 合并权威标签复用 research_labels/G2 统一复权/G6 cs_rank/G5 旧路径退役/G4 重叠标注）③DQ 机制层 fail-closed 四条+calendar 补规则+18 豁免登记④告警四件套⑤FRED/margin rebind+09:15 守卫小修。
- **P1**：repair 键语义修正（schema 迁移）；11-20 七参考数据集补路径；B 族重构；财务表发布（绑定 local-074）；证据可见性包（总览计数/missing 归因/etf_reference 三口径/not_applicable）；etf_basic 缺列守卫；8 参考数据集空响应收紧。
- **P2/记录**：repair 一次性证据升级；value_pe 数值语义守卫；300s 拆两档；pit-time-semantics 文档刷新；注册表收敛记录不动。
- **可接受缺陷（预裁/待打包确认）**：磁盘/容量/备份恢复（2026-11-23 预裁，复核=换机扩容）；配股缴款会计（触发式）；920892.BJ 源约束；严格历史源边界；DQ 豁免 18 个；单主源+旧清单延续项；02:00 段今晚起暂停至 P0 恢复（恢复程序见 local-094 处置记录）。

实施票在本票签署关闭后从地图毕业生成，repair P0 票先行。

### 2026-11-23 恢复机制简化纪律（用户裁决，补充预裁）

数据验证与切换的恢复机制全面简化（用户裁定：开发阶段、磁盘成本优先于拷贝式安全）：

1. **验证即删**：验证流程产生的备份/恢复点在验证完成后立即删除，不留存。
2. **单恢复点**：任何时刻至多一个临时恢复点，不叠加多个。
3. **不用拷贝模式**：验证/切换不采用整树拷贝式备份（成本过高）；依赖既有版本化发布与重放链兜底。
4. 本条否决 local-086 报告的「同卷 clone 恢复点+外置 SSD」替代方案；适用于今后所有验证与切换流程（含 repair P0 验证）。

同晚执行的环境合并清理（分支/stash/worktree/磁盘/部署 rebind）回执见下节。

### 2026-11-23 环境合并清理与正式切换执行回执

上海时间 2026-11-23 下午执行（13:49 重部署，14:06 重启正式服务），依据用户当次指示：合并全部分支/stash/未提交内容、删除回滚备份与临时文件、发布全部切到最新版本。

**Git**：`main` 合入 `docs/local-082-final-review`（11-23 证据更新与终审地图 11 份研究），合并提交 `76aaa9828`。工作树 `local-079`（`b7dca1b16`）、`local-081`（`3835e0495`）均为 `main` 祖先且无未提交受控改动，已移除；本地分支只剩 `main`，stash 0，worktree 1。丢弃两条 stash（local-075、local-080 合并前的 README 原件），各一行，均为已被 `main` 后续版本取代的旧草稿；11-20 的 stash bundle 三条同为合并前文档快照，其中的研究文档 `2026-11-20-ditto-data-post-iteration-reassessment.md` 已在 `main` 受控。

**Prefect**：自 `main` 以 `DITTO_PUBLISH_A_SHARE_HISTORY=true python -m ditto_apps.jobs.flows.deploy deploy --only ingestion --work-pool ditto-data-pool` 重部署 13 条既有数据面部署，部署 ID、调度、工作池与既有排队运行保持不变，版本戳回写为 `76aaa9828`。`daily-repair-prod` 的调度被重部署重建并恢复为 Active，已再次暂停（现行 `b0deb2cf-ac89-4881-9c2d-cb6323bec74b`，Active=False），无 02:00 排程；今晚 21:55/22:45、明晨 07:30 与晨窗各拍排程完整。worker 日志在重部署后无新错误。

**正式 Web/API**：切换前两者由 `ditto.worktrees/local-081` 的环境启动（11-23 00:39，`3835e0495`）。本次先移除了该工作树，之后才查出正式进程依赖它：移除后 Web 首页 404，API 进程在已删除的文件上继续应答。这是执行顺序失误——移除前只核对了 Prefect 进程的代码来源，未核对 18059/5173 的监听进程。14:06 自主检出重启：API 进程 76378（`127.0.0.1:18059`，`DITTO_GIT_SHA=76aaa9828`，production，缓存根 `.cache/ditto-production` 为冷启动），Web 进程 76409（`127.0.0.1:5173`，vite preview 直接服务自 `main` 重新构建的 `apps/web/dist`，构建预算门通过）。读回：`/readyz`、`/api/v1/status`（git_sha `76aaa9828`，契约 SHA-256 `f0a6f1fd…`）、`/api/v1/universes` 均 200，Web 首页与构建元数据 200。环境与原进程一致（`DITTO_CONFIG_ROOT`=仓库根、`DITTO_STATE_ROOT`=`data`、`DITTO_CORS_ORIGINS`、环境锁哈希等），日志在 `.cache/api-production.log` 与 `.cache/web-production.log`。正式进程为无看护的裸进程，机器重启后需按同样环境重新拉起。

**清理**：约 12 GiB 移入 `~/.Trash/ditto-cleanup-20261123`（钩子禁止 `rm -rf`，采用可恢复删除，清空废纸篓后释放）。内容为今晨清理的退役工作树暂存 11 GiB（local-078、local-078-release、local-079-release-candidate、local-080 的回退副本）、旧部署/合并/切换暂存、`.cache/backups` 与 stash bundle。`.cache` 现约 180 MiB，保留 Prefect 运行库与日志、turbo、UI 调研输入和运行目录。按简化纪律未保留任何恢复点。

**已知限制**：正式 Web 直接服务 `apps/web/dist`，主检出内的后续开发构建会替换所服务的包，直到下次切换。本回执的提交晚于版本绑定，仅文档差异，运行代码与 `76aaa9828` 相同。

### 2026-11-23 改进计划落成实施规格

残余改进计划已落成 [数据侧终审改进与收口规格](local-095.md)（ready-for-agent，T1–T19，含顺序与验收）。依用户当次指示先于本票签署发布；总判定的签署不阻塞 P0 实施。
