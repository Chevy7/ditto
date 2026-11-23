# local-093 · 终审补充研究：DQ 无规则数据集的等效校验核对

- 标签：`wayfinder:research`
- 状态：已完成研究，关闭待汇入
- 负责人：zcode-agent
- 父票：local-082（数据侧终审评估地图）
- Blocked by：无
- 创建：2026-11-23 · 更新：2026-11-23
- GitHub 同步：无

## Question

local-083/091 报告发现 48 个数据集中 19 个无 DQ 规则文件（引擎直接 passed=True）。逐一核对这 19 个数据集在其他层（摄取校验、schema 校验、canonical 写入门、冻结/发布门、消费入口校验）是否有等效校验；每个数据集给出：等效校验有无及所在层、当前真实消费者、建议处置（补规则/等效已够/低价值白名单）。产出为 local-092 议程第 2 项（DQ 收口策略）的裁决输入：fail-closed 范围界定与白名单候选清单。

### 取证指路

- 数据集清单与 DQ 机制入口：见 `docs/research/data-final-review-2026-11-23/01-completeness.md` 与 `09-extensibility.md` 的 DQ 段（含规则目录、加载逻辑位置）。
- 只读取证为主；不改任何规则文件。产出报告写 `docs/research/data-final-review-2026-11-23/10-dq-gap-audit.md`，票面记结论。

## 2026-11-23 研究结论

- 核对结果：19 个数据集的 L1 四项（必需列、键非空、键唯一、键类型）在其他层有等效校验的是 14 个；真缺口两类且均低危——`futures_daily`、`futures_basic`、`earnings_forecast`、`earnings_express` 的身份列为空时无任何一层检查（均 experimental，生产读取默认被成熟度门拒绝），`calendar` 的空主键可落库（SQLite 允许非整数主键为空）。存量数据未见缺口成真（9 个 parquet 库约 2,094 万行重复键为 0）。
- 建议处置：补规则 1 个（`calendar`，最小 L1）、等效已够 14 个、低价值白名单 4 个；fail-closed 分两层——机制层对 48 个无条件（无规则不得报通过、规则文件加载失败即失败、规则名校验、「有规则或在豁免登记表」的穷举守卫），数据集层必须有真规则的为现有 29 个加 `calendar`，其余 18 个进豁免登记表并写明覆盖层与复核触发。
- 票面之外：无规则的空过被记成 `write_time_l1_l2 / passed` 质量证据与 `quality_attested=True`，收盘证据校验无法与真实检查区分（18 个在 #711 验收分母内），性质是证明失真而非数据无保护；另记规则文件写坏被静默跳过、不应为空的参考数据集接受空响应成功等 7 项。报告：[10-dq-gap-audit.md](../../../research/data-final-review-2026-11-23/10-dq-gap-audit.md)。
