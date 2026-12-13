# Felix Rieseberg 的雄心原则与 Ditto 用法

2026-11-29，上海时间。本文核对 Felix Rieseberg 的原文、Ditto 当前产品范围及已有运行证据，并提出一轮沿用现有入口的只读试点。

**建议先用于收盘后的日用验收。** 给开发 Agent 的目标是让维护者能从工作台判断某个交易日的数据是否按时满足一项用途、现在能用哪一版、遇到阻断时该做什么。用原始回执、实际运行身份和正式页面核对结论。现有 `local-107` 已承接这条日用路径。 [Ditto 产品范围与放行](../../apps/web/PRODUCT.md#产品验收与放行) · [local-107 正式运行与恢复](../evidence/734-local-handoff/local-tickets/local-107.md#正式运行与恢复)

## Rieseberg 提出的四个维度

Rieseberg 在 2026 年 10 月 13 日的个人文章中提出这个框架。他在 Anthropic 负责过 Claude.ai、Cowork 和 Claude Code Desktop 的工程工作。文章从模型能力在不同方向上发展不均匀谈起，主张用可验证的实际尝试更新我们对模型能力的判断。作者主要使用 Claude，也明确说建议适用于其他模型。 [作者简介](https://felixrieseberg.com/) · [原文 How to be more ambitious: A tutorial for humans with models](https://felixrieseberg.com/how-to-be-more-ambitious-a-tutorial-for-humans-with-models/)

| 维度 | 原文的意思 | 在 Ditto 里怎么问 |
| --- | --- | --- |
| 速度（Speed） | 用更少时间完成同一项工作。作者视为已普及的做法，正文主要讨论其余三项。 [原文](https://felixrieseberg.com/how-to-be-more-ambitious-a-tutorial-for-humans-with-models/) | 用现有回执和测试更快定位收盘失败，按同一证据口径计时。 |
| 高度（Altitude） | 问做完眼前任务后想发生什么，把那个结果交给模型。作者从让 Claude 修一例崩溃，提高到让它持续保持应用不崩溃，并为此接入崩溃报告、版本与提交的映射和真实平台。 [原文 Altitude](https://felixrieseberg.com/how-to-be-more-ambitious-a-tutorial-for-humans-with-models/#altitude) | 让维护者对指定交易日判断研究、回测或次日建议能否开始，Agent 自行沿必要路径找证据。 |
| 深度（Depth） | 用专业人士实际采用的原始材料、方法和工具，重测默认假设，必要时用样本外数据验证。可以用有挑战的目标推进探索，并交给模型之外的裁判，最好能直接运行。 [原文 Depth](https://felixrieseberg.com/how-to-be-more-ambitious-a-tutorial-for-humans-with-models/#depth) | 把发布、验证、实际领取版本、首次资格和消费端读回对在一起。让固定输入的测试或独立复算裁决，探索目标与现有放行线各有口径。 |
| 广度（Range） | 把交付物还原成具体动作，由此借其他学科的工具与方法。找到领域后，要求模型做该领域会做的事。 [原文 Range](https://felixrieseberg.com/how-to-be-more-ambitious-a-tutorial-for-humans-with-models/#range) | 用运维的事件归因解释延迟，用量化和会计的资格与对账确定实际影响，用任务观察判断工作台能否帮助维护者自己恢复。 |

原文以季度业务复盘贯穿这三个方向。高度追问复盘要促成什么决策，深度回到原始日志挑战流失归因并用未见数据验证，广度引入调查、编辑和反方核证的方法。Rieseberg 指出，高度适合有明确结果的任务，扩大委托通常需要让模型取得相关数据、使用专业工具并独立验证。Anthropic 的工程文章也以环境里实际发生的变化定义 Agent 的结果，代码任务可用确定性测试判定。 [Rieseberg 的原文](https://felixrieseberg.com/how-to-be-more-ambitious-a-tutorial-for-humans-with-models/) · [Anthropic 的 Agent 评估指南](https://www.anthropic.com/research/demystifying-evals-for-ai-agents)

## 首个试点用收盘就绪的既有证据

11 月 28 日的运行复核给出五个业务日的归档对照。双范围发布与核验口径下，22:45 达标 0/5，次晨 07:30 达标 1/5。11 月 27 日这一例尤其容易误判，每个时间点都需要保留自己的证据。 [运行原件复核](data-final-review-2026-11-28/operations.md#收盘准点恢复及版本身份)

| 时间（上海） | 可核对的运行事实 |
| --- | --- |
| 11 月 27 日 22:45:07 | 晚间回执 `open_at_check`，ETF 必需报价缺失，实际执行身份为 `035e0100d`。 |
| 11 月 27 日 23:18:35 至 23:18:38 | CLI `78ec3e7f6` 人工补发 A 股 `61b9f67e…` 和 ETF `a93ae50b…`，随后双范围验证。 |
| 11 月 28 日 07:30:08 | 次晨回执 `ready_by_deadline`，实际执行身份为 `104cc35f3`，读回前夜人工补发的制品。 |

这一天的判断应同时保留晚间原截止失败、后来人工恢复、次晨可读回三个事实。自然发布、各用途资格和整版验收另由各自证据决定。`local-080` 的 C2 对每个适用用途和硬截止分别要求连续五个真实交易日，`local-107` 已把原截止、首次资格、实际领取版本和下游读回纳入同一条交付路径。 [运行原件复核](data-final-review-2026-11-28/operations.md#收盘准点恢复及版本身份) · [C2 裁决](../evidence/734-local-handoff/local-tickets/local-080.md#六项裁决2026-11-22) · [local-107](../evidence/734-local-handoff/local-tickets/local-107.md#正式运行与恢复)

本次只读核对了 11 月 27 日业务日的两份原截止回执、收盘会话、CLI 日志 `data/logs/close-run-34208.jsonl` 和两份首次发布验证回执。收盘会话记载 23:18:35.721357 发布及 `factor_status=not_configured`。股票与 ETF 首次验证分别为 23:18:38.224788 和 23:18:38.313395，版本均与次晨回执一致。在本地检出 `5855290b1` 运行 `uv run --no-sync pytest apps/backend/tests/unit/scripts/test_close_five_day_readiness.py -q -n 0`，19 项通过，耗时 1.31 秒。这是核算器对迟到、错版、缺证等输入的回归证据。下述成对试点待执行。 [原件位置与口径](data-final-review-2026-11-28/operations.md#收盘准点恢复及版本身份) · [核算回归](../../apps/backend/tests/unit/scripts/test_close_five_day_readiness.py)

### 可直接交给开发 Agent 的任务

> 用一组固定业务日、观察时点和候选的已留存原件，回答维护者打开 Ditto 最需要的三个问题。A 股与 ETF 的研究、回测或次日建议，哪些用途可以开始？哪些在各自原截止受阻，指定观察时点可读到的是哪一版？用户可以采取什么行动？
>
> 逐用途输出「可用」「阻断」或「证据不足」，给出对应业务日、适用分母和资格、原截止状态、首个已证实的阻断、首次核验、后来恢复、实际执行提交、正式 Web/API 身份、数据版本和证据位置。原截止判断只用当时已有的证据。用带 `trade_date` 和 `view=receipt` 的收盘就绪接口交叉核对发布验证和实际运行记录。指出工作台上可以读回的结论，缺少入口或证据时记录缺项。操作范围为已批准原件和只读查询。

### 对照和停止条件

建议用半天以内比较两种任务写法。选一例证据完整的准点样本、一例迟到后恢复和一例证据缺失或错版。缺少适合的归档样本时，明确标注隔离样本。维护者先从原件定出预期结论，留到复核时使用。用同一模型、同一批输入、候选、权限和口径各开一次独立会话，一次沿用逐项复核的指令，一次用上面的结果委托。记录完成相同判断的总用时、人工查找和追问次数，以及结论和证据是否对得上。 [测试指南](../engineering/testing.md#按风险验证) · [收盘回执 API 实现](../../apps/backend/src/ditto_apps/api/routes/ingestion.py)

用原件核事件、时点和版本，用现有 `close_five_day_readiness.py` 对验收人已核过的台账复算连续日，维护者再在现有页面走一次正常判断或失败恢复。任一错误放行、把恢复记成原截止按时，或漏掉可定位的阻断，本轮均判失败。结论持续一致并能节省查找或追问，才在下一次 `local-107` 实际验收复用提示。到预算仍无增益就结束试点。试点产出是对任务委托方式的观察，正式自然运行和本人签收仍各自取证。 [只读核算脚本](../../apps/backend/tests/fixtures/close_five_day_readiness.py) · [核算回归](../../apps/backend/tests/unit/scripts/test_close_five_day_readiness.py) · [产品验收](../../apps/web/PRODUCT.md#产品验收与放行)

## 用同样方法推进研究与日用闭环

- **因子与策略研究。** `local-107` 的原候选曾把评估日总数标作到期日。11 月 29 日正式报告区分 19 个评估日、14 个标签已到期的交易日、13 个有可定价标签的交易日，并用同版隔离复算和导出对账。后续可把委托目标设为确认信号在当时可见且可执行，并解释何时失效。固定策略、成员和数据版本，记录每次决策的知识日期、发布截止及来源快照。手算一例，构造一条足以翻转选股的晚到财报，验证它在早一刻被排除，在符合可见性规则的相邻截止被采用。在事先留出的区间按既定成交与成本口径做样本外验证，记录未能成交和不可定价的样本。 [11 月 29 日正式报告回执](../evidence/734-local-handoff/local-tickets/local-107.md#2026-11-29-正式切换与-t2-报告回执) · [Ditto PIT 技能](../../.agents/skills/ditto-pit-safety/SKILL.md)
- **工作台与账本。** 用「定位缺失、判断能否执行、对账、恢复」来挑验证手段。运维证据回答哪一阶段出了问题，量化与会计核对资格及现金、费用和数量，观察维护者能否通过现有正式页面走完一条正常和一条拒绝或恢复路径。Model、Paper、Manual 按产品定义取各自证据。 [产品用途和账户边界](../../apps/web/PRODUCT.md#product-purpose) · [产品验收](../../apps/web/PRODUCT.md#产品验收与放行) · [账本比较的同版约束](../architecture/agent-context-pack.md#portfolio-comparison-boundary)

这些做法用在开发与验收的任务委托上。Ditto 本版的产品范围以传统量化日用为准，新增产品 Agent、ML 和 MCP 处于暂停状态。交付沿用 CODE、TEST、CONTRACT、LIVE、DOGFOOD 的独立证据，以及 PIT、账本、审批和发布身份约束。 [产品范围和验收](../../apps/web/PRODUCT.md#本版任务与范围) · [仓库约束](../../AGENTS.md) · [开发交付约定](../engineering/development-workflow.md)
