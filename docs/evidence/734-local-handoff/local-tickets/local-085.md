# local-085 · 终审研究③时点正确性：PIT、截止传播与修订链

- 标签：`wayfinder:research`
- 状态：已完成研究，关闭待汇入
- 负责人：zcode-agent
- 父票：local-082（数据侧终审评估地图）
- Blocked by：无
- 创建：2026-11-23 · 更新：2026-11-23
- GitHub 同步：无

## Question

以「机构级方法论 × 个人级资源」为锚全新重评：时点正确性（PIT）是否达到顶尖个人量化平台标准？子面：无未来信息倒灌（查询/窗口/join/回测全链）、knowledge date 与 publication cutoff 传播、修订链（行级财务修订、观察档案 vs 修订原料语义）、冻结层每 run PIT 钉死、读时 SCD2 映射归一。各自重打分，给出差距清单与候选可接受缺陷。

### 取证指路

- 语义合同：`.agents/skills/ditto-pit-safety`（涉时间语义必读）、local-050 设计（两层版本+行级修订链+观察档案语义）。
- 修复史：#628（消费者 PIT lane 三轴 11 修）、local-028（公告变体冲突键）、#452（指数权重观察事实 as-of）、local-074 T4（无窗口快照选择 bug 已修）。
- 常查点：#306 复盘链 cutoff 绑定、#308 平局 fail-closed、fixture 时区日界。
- 横向对抗点：全链「knowledge date、publication cutoff、source snapshot 必须传播」是否存在漏网入口（新消费面、API 直读、CLI 查询）。
- 允许有界联网：Qlib PIT 表设计、point-in-time 数据库实践（个位数查询）。

产出：研究报告 + 建议判定 + 差距清单 + 候选可接受缺陷。报告写入 `docs/research/data-final-review-2026-11-23/`。

## 2026-11-23 研究结论

建议判定：**达标（A）**——五个子面（无未来信息倒灌、截止传播、修订链、冻结钉死、SCD2 归一）全部达标，PIT 放行底线成立。

要点：三轴截止（event/published/available≤各自 cutoff）+ 三列闸门 + shift(1)/左闭窗口 + 披露制度校准可知时间全链 fail-closed，横向排查（新消费面/API 直读/CLI/研究导出/Paper/估值）无漏网入口，非 PIT 表面显式 `latest_available` 标注；PIT 套件 1028 项 2026-11-23 实跑全绿。差距全部低/中严重度且为诚实阻断或源端证据边界（回补时代无逐日版本史、部分财务缺修订史→受限历史不认证），无未来信息倒灌类缺陷；候选可接受缺陷 A1–A3 附触发条件与复核时点待 local-092 裁决。

报告：[03-pit-temporal.md](../../../research/data-final-review-2026-11-23/03-pit-temporal.md)
