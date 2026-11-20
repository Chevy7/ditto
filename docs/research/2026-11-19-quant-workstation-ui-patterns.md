# 个人量化工作台的六项交互参照

2026-11-19。Ditto 源码走查基于 `cc1047512`。本次沿用 11 月的两份调研，补核会影响全站设计的机制。核查范围为公开页面、官方文档及选定源码。KovaView 当前直接访问返回 403，公开机制依据历史截图记录和官网搜索索引，登录后细节仍未知。其余竞品依据官方文档，本次没有重新进行浏览器实测。[KovaView 对标](2026-11-12-kovaview-ui-benchmark-research.md) · [产品任务与 UI 验收基准](2026-11-08-product-usability-benchmark.md)

## 1. 从市场异常带着比较口径进入候选

**一手证据。** KovaView 的轮动页公开说明从行业强弱到成分股，再进入筛选或自选。公开政策周期页的月度切片注明样本月数、未完结月份的排除规则，行业与 SPY 只在各行业实际有样本的同月比较。市场、指标和阈值属于其美股工具语义。[轮动说明](https://kovaview.com/features/sector-rotation) · [公开政策周期页](https://kovaview.com/rotation/history)

**Ditto 建议。** Today 点出值得处理的风险或变化，Markets 承载行业、相对强弱与样本覆盖。打开行业成分或候选时，带上交易日、区间、比较基准和来源，页面可见受影响的用途。样本不足时保留原数值和限制，排名、总结与颜色的可用性由证据决定。首版可用已有行业与候选事实验证这条接续，无须另立评分体系。[Markets 工作面源码](../../apps/web/src/features/markets/components/markets-page.tsx)

**验收例。** 打开某历史交易日的一个行业，进入候选后能指出选用的日期和比较基准。遇到上市较晚、覆盖较短的行业时，能从表格读出参与期间，并辨认能否与其他行比较。

## 2. 筛选定义、固定结果与表格视图各自可重开

**一手证据。** TradingView 的自定义筛选模板保存过滤条件、列、排序和视图，并提供保存副本。Koyfin 的 Watchlist Views 复用列集、分组和排序，对同一名单给出不同观察角度。两个产品的文档都描述配置复用，Ditto 的受限历史研究还需要留存当次执行依据。[TradingView 筛选模板](https://www.tradingview.com/support/solutions/43000718804-how-to-create-save-and-update-a-custom-screen/) · [Koyfin Watchlist Views](https://www.koyfin.com/help/my-views/)

**Ditto 建议。** 日常入口用自然名称和可读条件选筛选定义。明确区分使用现有条件再跑、打开某次固定结果以及调整列和排序。复用现有筛选运行与历史入口，固定结果保持数据版本、证券池和交易日。视图偏好先服务实际反复切换的列集。[筛选工作面源码](../../apps/web/src/features/selection/components/selection-workspace-page.tsx)

**验收例。** 昨天保存的一套条件，今天只调整显示列，昨天结果的纳入集合与来源不变。再用新交易日运行相同条件时，可以在两个固定结果之间切换，解释候选变化。

## 3. 在候选表、图表与研究之间保留位置

**一手证据。** TradingView 多图工作区明确选择联动维度，可同步标的、十字线、周期、时间或日期范围。KovaView 的既有公开预览中，点榜单行就地查看图表。两者支持把“浏览列表”和“检查单个标的”接在一起。[TradingView 联动说明](https://www.tradingview.com/support/solutions/43000629992-how-to-sync-the-charts-of-my-layout/) · [KovaView 既有公开观察](2026-11-12-kovaview-ui-benchmark-research.md)

**Ditto 建议。** 原型先比较行内展开或详情旁栏，完整标的页负责深入分析。切换或返回时保留研究对象、固定筛选运行、观察日、排序与选中位置。页面显示研究截止和图表口径。要看最新价格时让用户明确切换；原筛选上下文继续可返回。[筛选工作面源码](../../apps/web/src/features/selection/components/selection-workspace-page.tsx) · [标的图表源码](../../apps/web/src/features/instruments/components/instrument-chart-view.tsx)

**验收例。** 按排名浏览昨日三只入选股票，使用键盘打开第三只的图表再返回，焦点和行位置恢复。图表仍在原观察日，复权与价格口径可辨。

## 4. 回测比较先核对可比性，再解释差异

**一手证据。** QuantConnect 结果页同屏组织净值、交易、费用、回撤与运行统计，报告扩展到分期收益和回撤时段。它支持在研究环境里读取运行结果并将成交定位到原始数据。后者属于文档化的研究 API 用法，GUI 的参考价值主要是结果与证据的组织。[结果页](https://www.quantconnect.com/docs/v2/cloud-platform/backtesting/results) · [报告](https://www.quantconnect.com/docs/v2/cloud-platform/backtesting/report) · [研究环境](https://www.quantconnect.com/docs/v2/research-environment/meta-analysis/backtest-analysis)

**Ditto 建议。** 保留当前多运行口径表、叠图和导出。在其上验证“基线／变体”是否可读，区分用户选择的策略基线和市场基准。在比较收益、回撤及可得的费用与换手前，亮明共同样本、数据版本、策略变化、收益和成本口径。对未知与口径冲突分别提示，成交和日期支持下钻。只有证据支持时才作差异归因。[回测比较源码](../../apps/web/src/features/backtest/components/backtest-multi-run-compare.tsx) · [口径核对源码](../../apps/web/src/features/backtest/lib/comparability.ts)

**验收例。** 对只改一个条件的基线与变体，用户能说明两者收益和回撤差多少、付出哪些成本，并定位一笔变化。把其中一次更换为异口径或缺基准的运行，再判断哪些结果仍可单独查阅、哪些差值不能解释。

## 5. 组合曲线同时交代期间、资金流和账户身份

**一手证据。** Portfolio Performance 的官方仪表盘区分累计与年化的时间加权收益、内部收益率、风险和贡献，并让部分指标选择报告区间。收益手册说明外部现金流的边界和日内估值假设。可迁移的是有明确期间、计算口径和现金流说明的表现组织。[仪表盘手册](https://help.portfolio-performance.info/en/reference/view/reports/performance/dashboard/) · [时间加权收益手册](https://help.portfolio-performance.info/en/concepts/performance/time-weighted/)

**Ditto 建议。** Model 显示策略目标，Paper 显示模拟执行，Manual 显示手工账本事实。先显示可辨识的账户、期间、外部资金流、资产变化及适用收益，沿用已有共同估值区间和分段。无共同区间时允许单独读各边事实，保留缺口原因。核对既有估值合同后再确定默认指标。[三组合比较源码](../../apps/web/src/features/portfolio/components/history-comparison-panel.tsx) · [领域词汇表](../../CONTEXT.md#账户历史估值)

**验收例。** 比较一个发生入金、一个估值日缺失的窗口，用户能区分入金与表现变化，说出共同段从何日起算，再从账户视图打开对应账本事件。

## 6. 运行身份与失败恢复跨页可见

**一手证据。** QuantConnect Cloud 的回测任务可在切页后继续，结果能从项目历史重开，运行中读回仍可能不完整。WCAG 2.2 要求适用状态消息可由辅助技术获取且无须接管焦点，焦点不能被作者设置的内容完全遮挡，自动识别的输入错误须有文字说明。云端任务寿命是该产品的执行语义，Ditto 的续跑与重试应取决于本机真实能力。[QuantConnect 结果页](https://www.quantconnect.com/docs/v2/cloud-platform/backtesting/results) · [状态消息](https://www.w3.org/TR/WCAG22/#status-messages) · [焦点遮挡](https://www.w3.org/TR/WCAG22/#focus-not-obscured-minimum) · [输入错误](https://www.w3.org/TR/WCAG22/#error-identification)

**Ditto 建议。** 业务页面显示当前交易日、正在执行或最后成功的运行，以及能实际执行的下一步。System 承载诊断，分别呈现 API 连接、摄取、规范发布和用途就绪。继续使用已有 API 连接检查，把证据刷新和真实重跑标为不同动作。提交失败保留可恢复的输入，回到原运行时以已确认的状态与身份为准。[连接检查源码](../../apps/web/src/features/shell/components/status-bar.tsx) · [System 工作面源码](../../apps/web/src/features/system/components/system-page.tsx) · [候选环境的回测与恢复记录](../evidence/734-local-handoff/local-tickets/local-035.md)

**验收例。** 模拟请求已被接受但浏览器丢失响应，重开后核对原运行。模拟目标交易日发布失败，能从 Today 找到受影响任务并识别最后可用数据，移入 System 后能说明当前动作是在刷新证据还是重新运行。

## 用于两条视觉方向的同题样本

两版用同一组中文内容和可访问状态，分别放入一张高密度筛选表、一张回测加回撤图、一段不可比的账户历史及一次发布失败。从摆放、排印、画线、标记与状态消息中测扫视和操作。保留日期、估值区间和证据身份，涨跌、缺口与风险用文字、符号或线型辅助颜色，记录用户漏读、误读、定位与恢复间的差异。[颜色使用](https://www.w3.org/TR/WCAG22/#use-of-color) · [键盘](https://www.w3.org/TR/WCAG22/#keyboard)
