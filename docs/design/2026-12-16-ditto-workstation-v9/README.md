# Ditto V9 工作站交互设计稿

[打开桌面原型](index.html) · [今日快览](index.html#split) · [批量核对](index.html#batch) · [纯炭看图](index.html#chart/carbon) · [压力检验](index.html#stress) · [周复盘](index.html#review) · [三态规范](index.html#tokens)

2026 年 12 月 16 日的设计候选。基于 V8 的 17 个视图，保留银雾和纯炭、工作域导航、数字字体与紧凑表格。沿用评审里的证券、时间和金额示例。直接用桌面浏览器打开，刷新会重置本次操作。全部数据与成交均为模拟，界面不连接账户、行情服务或券商。

## 先试一次完整的判断

1. 在[今日](index.html#today)按 Space，韦尔股份仍在原来那一行。现价 106.90 离止损只有 2.90 元。用 ← 或 → 移动观察时点，按 Enter 深入，按 F 展开前序走势。按 Esc 依次退回。
2. 在[批量](index.html#batch)看两笔合计。选「单笔调整」，将中芯国际缩至 1,400 股。单笔回到预算内，组合电子行业仍超限。按 Esc 回来，比较现金、行业和剩余冲突。
3. 在[因子实验室](index.html#factors)点 2026 年 3 月的负 IC 柱，再点「剔除表现最好的两个月」。保留三月的观察带，同时比较两条曲线。
4. 在[复盘](index.html#review)点「回看 12-10」。黄铜括号从原目标 172.00 量到减仓价 141.20。按 J 切到北方华创 12 月 11 日那一笔，再按 Esc 回到原归因项。盲测另用独立样本。

**真正要评的是主次。** 进入今日时，第一眼能说出要核对哪一笔吗？两笔合并时，能否不靠记忆分清单笔合规和组合超限？几天后复盘时，能否从结论找到当时的价格与理由？这三项仍需真人试用后判断。

## 改动与复审依据

| V8 复审项 | V9 取舍 | 复核入口 |
|---|---|---|
| F01、F02、F05、F15 | 浏览列异常，核对列计划差额，批量按勾选合计。否决需选原因再确认，试算与已成交登记分开 | [浏览](index.html#browse) · [核对](index.html#signals) · [缩量](index.html#resize) · [否决](index.html#veto) |
| F03、F07 | ○ 记录原计划，◇ 表示正在试算，● 表示已有事实。行情用刻度，价格按比例，资金用算式，阶段用列位置 | [自选](index.html#watchlist) · [账本](index.html#accounts) · [去色样例](index.html#tokens) |
| F04、F06 | 有优先事件时，盈亏从 34 降至 27 像素，唯一主按钮指向具体对象。常规态恢复待办与研究入口 | [有冲突](index.html#today) · [常规](index.html#calm) · [快览](index.html#split) |
| F08、F09 | 周标题先说收益和模型差距。证据与下周复查随瀑布柱切换，支持从提前止盈回看当日日线 | [周复盘](index.html#review) · [成交日](index.html#evidence) |
| F10 | 压力态保留全样本、剔除后、减少幅度。Q1 至 Q4 退为灰线，虚实区分两条主要曲线 | [反证月](index.html#neg) · [压力态](index.html#stress) |
| F11、F13 | F 展开前序行情。手记标注可定位，计划价紧靠括号。纯炭 VPOC 使用深字 | [常规](index.html#chart/carbon) · [专注](index.html#focus/carbon) |
| F12、F14 | 市场表尾保留独立行，热图向下续读。策略生命周期共用表头，权重变动同时标出待重算结果 | [市场](index.html#markets) · [策略库](index.html#strategies) · [权重](index.html#rule) |
| F16、F17、F18 | 底栏只列当前常用键，操作界面去掉布局比例。盲测选项用勾和描边，主按钮用于锁定 | [已选](index.html#choice/carbon) · [偏好](index.html#settings) |

其余入口包括[选股器](index.html#screener)、[事件日历](index.html#calendar)、[策略工作室](index.html#studio)、[回测记录](index.html#backtests)、[组合风险](index.html#risk/carbon)和[数据调度](index.html#system)。T 切换主题，⌘K 或 Ctrl+K 打开命令面板。左下角「评」提供常规今日、空账户、缺少独立对照和行情降级等样例。

## 画面摘选

[今日快览](screens/split.png) · [批量试算](screens/batch.png) · [纯炭专注](screens/focus-carbon.png) · [压力检验](screens/stress.png) · [周复盘](screens/review.png) · [减仓证据](screens/evidence.png)

## 复验记录与范围

在仓库中使用 Node 24 和已有的 Web Playwright 运行 `node docs/design/2026-12-16-ditto-workstation-v9/verify.mjs`。设置 `DITTO_SCREENSHOTS` 可指定新截图目录，`DITTO_MOCKUP` 可换成独立单文件路径。

- Chromium 覆盖 37 个视图或状态、2 个主题、2 种桌面尺寸，共 148 组渲染。检查了页面异常、外部请求、明显横向溢出和主要控件。另走了连续操作。
- 1536 × 920 与 1366 × 768 默认密度下，首条持仓行上沿均为 319.5 CSS 像素。8 只持仓逐一开合快览、深入、专注和返回，所选行纵向位移均为 0。另在 610 像素高度使用舒展密度滚至末行，返回后滚动值仍是 138 像素。
- 15 分钟盘中样例的常规图为 24 根，专注图为 36 根，右侧保留 8 个未用时槽，占绘图区 18.2%。锁定观察点后核对了时间和对应收盘读数。增加历史时，允许该点在画面中横向移动。
- 两笔样例合并后预计现金为 ¥173,548，电子占比为 34.9%。缩量后返回原选集，预计现金为 ¥192,838。两次都能看出组合行业超限。
- 这些检查只覆盖本地桌面设计稿。图表、归因和回测为演示序列，保存、导出、审批、调度等外围动作仅演示或给出反馈。未验证投资计算、正式应用、移动端、全站无障碍合规或真人操作效率。
