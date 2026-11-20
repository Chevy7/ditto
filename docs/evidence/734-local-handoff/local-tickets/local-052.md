# 核对业界可迁移的工作台交互机制

- 本地 ID：local-052
- 状态：已完成（研究）
- 标签：wayfinder:research
- 负责人：chevy（research_ui 代办）
- 父票：[Ditto 全站体验与视觉改版决策地图](local-051.md)
- Blocked by：无
- 创建/更新：2026-11-19
- GitHub 同步：未同步；URL：无

## Question

在 KovaView 和已有业界研究基础上，哪些专业工作台机制有足够的一手证据，值得进入这轮全站设计比较？聚焦连续选股研究、保存对象语义、回测/账户证据、数据时效与异常恢复。对照 Ditto 五域的实际消费者，每项给一个可观察验收例，并标明公开实测、官方文档和仍未知的部分。

输入为 [KovaView 对标](../../../research/2026-11-12-kovaview-ui-benchmark-research.md)、[产品任务与 UI 验收基准](../../../research/2026-11-08-product-usability-benchmark.md)及当前 Web 源码。只补核对会改变信息架构、原型或验收的证据。

## 2026-11-19 Resolution

交付[个人量化工作台的六项交互参照](../../../research/2026-11-19-quant-workstation-ui-patterns.md)。每项给出公开来源、对应工作面及可观察任务，覆盖市场与筛选接续、保存语义、表图保位、回测可比性、组合期间与资金流、跨页任务状态和恢复。

KovaView 本次直接访问返回 403，采用既有公开采集和官网公开索引；登录态未知。其他证据来自官方文档与 Ditto 源码，无新浏览器操测。研究先在 `codex/research/ditto-ui-patterns-20261119` 的隔离 worktree 完成，报告已移入持久目录。
