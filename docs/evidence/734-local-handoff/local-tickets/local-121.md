# 核定并验证普通回测的付费配股会计

- 本地 ID：local-121
- 状态：已实现付费配股，两组同口径隔离长窗完成
- 标签：ready-for-agent
- 负责人：Codex
- 父票：[数据全链路修复与日用验收](local-107.md)
- 关联：[动量窗口和组合约束](local-118.md) · [历史估值资格](local-120.md)
- Blocked by：无
- 创建／更新：2026-12-01／2026-12-02
- GitHub 同步：未同步，URL 无

修正后周频动量 Top 20 和 Top 10 各完成 196 个交易日，最后可信净值为 2014-10-23。两组在航天科技 `000901.SZ` 的 2014-10-15 登记收市已分别持有 56 股和 67 股，旧两组均持股为零。三份已存冻结版在 2014-10-24 均标记 `unverified_corporate_action`，两笔新运行在此停止。实际原行情收盘 27.79 元，参考前收 28.37 元，源因子从 `2.951` 变为 `3.611`。 [共同前缀及原冻结缺口](/Users/chevy/Desktop/code/ditto-local-107/.cache/local-107-followups/fixed-momentum-prefix-comparison.json)

发行人确认登记日后每 10 股可按 6.65 元认购 3 股，10 月 22 日结束缴款，11 月 4 日获配股份上市。原市场末价 34.72 元按实际配售 73,265,099 股与原总股数 250,359,122 股计算，对得上约 28.37 元参考前收。普通回测尚需可复现的账户认购决策和有效股数。 [配股发行结果](https://static.cninfo.com.cn/finalpage/2014-10-24/1200323590.PDF) · [发行人年报](https://static.cninfo.com.cn/finalpage/2015-03-17/1200705029.PDF#page=53)

1. 裁决模拟策略如何表示认购、放弃或资金不足。核登记持仓、碎股分配、实际扣款、获配到账及首个可卖日的权威规则，按当时可知日期处理公告和结果。
2. 用本案的 56 股、67 股和零持股分别验证有效份额、现金及过渡期估值。留验资、账本、断点重开和迟到原件反例。缺可核账户动作时沿具名估值阻断。
3. 走正常准备链登记新冻结候选，保留三份旧版与原终态。先核跨 10 月 24 日及 11 月 4 日的最小回放，再用新固定版本和相同配置重跑同窗长窗。 [原继续条件](local-107.md#按用途触发的工作)

2026-12-01 实施口径。策略显式配置 `rights_issue_policy` 为 `subscribe` 或 `decline`。登记基于登记日收盘持股。认购在缴款末日开盘占用可用资金，按发行比例向下取整，未知登记结算排序产生的额外一股不做推定。56 股可认 16 股、实付 106.40 元，67 股可认 20 股、实付 133.00 元，零持仓无缴款。已付款按成本暂列冻结资金，确认获配转为股份，上市前持仓可估值且不可卖。配股数量、成本及事件进入恢复状态和报告。缺策略决策、资金不足或必要证据缺失时停在具名条件。

正常准备链读回航天科技 10 月 24 日原始收盘 27.79 元、除权参考 28.37 元，11 月 4 日新增股份可卖。同时验证冻结窗口仅到缴款日仍保留可用要约，晚到原件影响准备缓存身份。龙洲股份诊断同样查得 2015-06-24 登记，按每 10 股认 3 股、每股 5.60 元，实际配售 60,593,228 股，7 月 3 日复牌参考 24.26 元，7 月 16 日新增股份可卖。 [航天科技准备回执](/Users/chevy/Desktop/code/ditto-local-107/.cache/local-119-121/hangtian-normal-freeze.json) · [龙洲发行结果](https://disc.static.szse.cn/disc/disk01/finalpage/2015-07-03/00e26d6c-3e40-463e-948d-a98d4276330a.PDF) · [龙洲上市公告](https://disc.static.szse.cn/disc/disk01/finalpage/2015-07-15/b2fb002b-8012-400a-814e-b0c1cfdf25cc.PDF) · [龙洲准备回执](/Users/chevy/Desktop/code/ditto-local-107/.cache/local-119-121/longzhou-normal-freeze.json)

Top 20 和 Top 10 同用 20 段收益、30% 目标换手上限、同一份原始基础冻结与显式放弃认购。隔离派生版本只替换已核证的配股除权执行行与对应缺口，旧版本和当前指针保留。 [精确派生回执](/Users/chevy/Desktop/code/ditto-local-107/.cache/local-119-121/publication-receipt.json)

两只证券八次最小账户回放使用同一固定版的实际执行行情，验证两种策略动作、缴款后序列化重开、除权确认及上市解锁。全部用例中的市场成交为零。配股声明和六份原件从 Python wheel 解包后逐份校验。 [最小回放](/Users/chevy/Desktop/code/ditto-local-107/.cache/local-119-121/rights-ledger-replay-receipt.json) · [打包核验](/Users/chevy/Desktop/code/ditto-local-107/.cache/local-119-121/wheel/resource-verification.json)

在两处已核配股的固定版上，Top 20 到 2018-03-27 完成 1,033 日，次日被广汇能源的停牌除权估值阻断。Top 10 到 2017-05-02 完成 811 日，因可用磁盘触及回放保护线取消。读回两条归档的共同 811 个基准点，逐日一致。 [部分报告对账](/Users/chevy/Desktop/code/ditto-local-107/.cache/local-119-121/final-sequential/partial-pair-readback.json) · [检查点](/Users/chevy/Desktop/code/ditto-local-107/.cache/local-119-121/final-sequential/checkpoint-readback.json)

广汇能源 3 月 28 日的境内结果已确认获配及除权，同时继续停牌。3 月 28 日至 4 月 9 日的七个交易日以既有发行人除权参考机制计算仅估值价格 3.81 元，原生因子及停牌状态均相符。4 月 10 日按正式复牌及原始收盘 4.03 元恢复交易，4 月 20 日新增股份解除卖出限制。停牌参考不得延伸到已确认复牌日，报告按最后有净值的交易日展示配股阶段，持有人成本批次在到账时登记。 [境内发行结果](https://static.cninfo.com.cn/finalpage/2018-03-28/1204527139.PDF) · [最终发行结果](https://static.cninfo.com.cn/finalpage/2018-04-10/1204597968.PDF) · [上市公告](https://static.cninfo.com.cn/finalpage/2018-04-17/1204641643.PDF) · [第三处补证回执](/Users/chevy/Desktop/code/ditto-local-107/.cache/local-119-121/guanghui/publication-receipt.json)

### 复用已有配股数据

长窗的第四个断点是 2019-02-28 的东信和平。Tushare 已有当日原生报价、涨跌停和复权因子，Fuyao 的留存事件已有配股比例和价格。Fuyao 此前只被收盘对账消费，历史准备层缺少纯配股事件类型，导致持仓日的行情被隔离。2026-11-30 留存原件的 SHA-256 为 `bd03ea8beaa038fa0912d3fa891c29465058aa0d8e982315a9f4f7dedf0fef77`。当时的键级普查中，原窗 99 条配股事件有 98 条与原冻结版的公司行为缺口重合。

准备层自动按回执时点固定辅源版本。纯配股经证券有效代码、原生参考前收、复权因子及正常行情规则核对后，发布已验证的行情补充。报价保留原始可知日，认购所需的登记、缴款、获配和上市仍须完整证据。补充只供显式放弃认购的普通历史重建使用。晚到、缺失、损坏及字段无效的辅源原件保留原缺口。变更此辅源只更新整体准备身份，未变的原生分区仍可复用。东信和平通过同一流程重开，前收 11.64 元、收盘 12.80 元，原生涨跌停 12.80／10.48 元，行情可知日仍为 2019-03-01。 [留存源及窄窗回执](/Users/chevy/Desktop/code/ditto/.cache/cleanup-20261209/worktrees/ditto-local-107/.cache/local-119-121/prepare-retained-narrow.json)

### 同版长窗与历史行情补充

共同底稿 `c42c44c3…` 按原市场数据核准 95 个配股证券日，三笔使用完整发行条款，另一个证券日已有可用报价。底稿保留昆明机床 2017-05-23 的原生停牌因子。Top 20 完成 1,319 日，到 2019-05-31 保存最后可信净值。随后遇到顺灏股份 2019-06-03 的转增估值缺口。原始行情记录参考前收 9.72 元、收盘 8.75 元，已有分红账本和留存事件均记录转增比例 0.5。按股东权益推导的 9.69 元参考前收无法解释实际交易所参考价，因而触发公司行为校验。 [运行诊断](/Users/chevy/Desktop/code/ditto/.cache/cleanup-20261209/worktrees/ditto-local-107/.cache/local-119-121/matched-original-base/top20-detail.json) · [两版原始行情和因子](/Users/chevy/Desktop/code/ditto/.cache/cleanup-20261209/worktrees/ditto-local-107/.cache/local-119-121/matched-original-base/top20-1319-suspected-valuation.json)

扣除普通回放已消费的复权精度补充和配股补充，底稿尚有 1,889 个公司行为缺口。隔离研究版本 `17743e40…` 使用已有数据新增核准 1,261 个证券日。其中 1,191 个通过现有执行规则核验原生参考价并保留分红账本，70 个复用原始报价、状态、涨跌停与权益一致的已核证行情。已有补充按证券日去重，151 个对象通过校验。Top 20 通过顺灏，保存了截至 2024-12-19 的 2,668 日可信结果，2024-12-20 因持有 3 股有棵树而遇到下一处估值冲突。 [共用版本回执](/Users/chevy/Desktop/code/ditto/.cache/cleanup-20261209/worktrees/ditto-local-107/.cache/local-119-121/prepare-retained-distinct-stock-quotes.json) · [Top 20 终态](/Users/chevy/Desktop/code/ditto/.cache/cleanup-20261209/worktrees/ditto-local-107/.cache/local-119-121/matched-distinct-stock-quotes/top20-detail.json)

有棵树重整公告确认 506,528,796 股用于重整投资、偿债及预留偿债资源。普通原股东获得零股、零现金。复牌当日原生参考前收 4.79 元、实际收盘 5.75 元，前一日停牌估值为 6.29 元。固定版 `f90f75cb…` 发布经核证的复牌行情，剔除确认为误标的原股东送转行。正常准备入口已在窄窗读回行情、持股权益和两份原件。原长窗从这一共同固定版提交，报告生成使用 `be53da271`。 [重整实施公告](https://static.cninfo.com.cn/finalpage/2024-12-13/1222018079.PDF) · [复牌公告](https://static.cninfo.com.cn/finalpage/2024-12-20/1222076532.PDF) · [窄窗回执](/Users/chevy/Desktop/code/ditto/.cache/cleanup-20261209/worktrees/ditto-local-107/.cache/local-119-121/300209-notices/narrow-verification.json) · [长窗固定版回执](/Users/chevy/Desktop/code/ditto/.cache/cleanup-20261209/worktrees/ditto-local-107/.cache/local-119-121/prepare-retained-nonholder-300209.json)

2026-12-02 完成 Top 20 和 Top 10 的 3,125 日账户回放。两组各有三条登记后的显式放弃认购，认购款与新增股份均为零。Top 10 因磁盘保护在第 1,572 日暂停，随后用原版本从第 1,400 日的检查点恢复。恢复后前 1,572 个净值和 38,945 笔成交的经济字段一致，重算期间少数同一时刻的成交列示顺序不同。两组 API 读回的逐日净值和基准均对回已校验的归档。 [长窗比较](../../../research/2026-12-01-ditto-momentum-long-window.md#2026-12-02-同口径账户长窗) · [对账回执](/Users/chevy/Desktop/code/ditto/.cache/cleanup-20261209/worktrees/ditto-local-107/.cache/local-119-121/matched-current-account/verified-comparison.json)
