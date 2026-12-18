# Ditto V12 工作站交互稿

[打开工作站](index.html)　[否决前](index.html#keep)　[回退一根](index.html#decision/carbon)　[同题双稿](index.html#twins)　[操作前后规范](index.html#frames/carbon)　[V11 原稿](../2026-12-16-ditto-workstation-v11/index.html)

2026 年 12 月 16 日的桌面设计候选。保留银雾、纯炭、17 个视图、导航、数字排版和双栏密度。按 T 换主题，按 Esc 逐层返回。左下角「评」可以打开示例。价格、持仓、研究、回放和调度均为本地模拟样本。

本轮要判断的是，临时改变决定后，使用者能否提前说出组合变化、点中原来的选项、认出上次的研究条件。100 分是设计目标。浏览器可以测落点和读数，能否一眼看懂仍待真人走查。

## 同样少回笼 ¥74,830，两种结局

从[四笔核对](index.html#four)按三次 J，再按 Enter、V，选择「流动性偏紧」。先别确认。左边保留已勾选的四笔，右边展示保留韦尔 700 股后的三笔。上下两条现金共用零线，黄铜括号连接两个余额，长度表示少回笼的钱。

![当前四笔与否决后三笔并列，显示现金缺口及超限变化](screens/mist-keep.png)

| 中芯数量 | 当前现金 | 否决后现金 | 电子占比 | 超限数 | 试用 |
|---|---:|---:|---:|---:|---|
| 1,600 股 | ¥72,520 | −¥2,310 | 38.3% → 44.0% | 2 → 3 | [确认前](index.html#keep) · [确认后](index.html#kept) · [组合风险](index.html#shortfall) |
| 1,400 股 | ¥91,810 | ¥16,980 | 36.9% → 42.6% | 1 → 1 | [确认前](index.html#keepcut/carbon) · [确认后](index.html#keptcut/carbon) · [缩量实屏](screens/carbon-cut.png) |

- 立即撤销会恢复原有勾选，保留否决之前的缩量。[确认后三笔实屏](screens/mist-keep-done.png)
- 否决后才缩量、改变其他勾选、生成新草稿或切换时点，撤销只恢复韦尔的待复核资格。按钮提前说明不勾选。未入选的单笔也只恢复资格。[试用后改数量](index.html#changed) · [结果实屏](screens/mist-changed.png)
- 单笔独立核对时对照执行该笔与当前实盘。点击「看图」后返回保留否决理由。双击确认时第二下不会触发生成草稿。所有操作只影响当前演示。

## 同一落点，前进、回退、锁定

[11:05 待判断](index.html#decision) → 把鼠标停在「减仓一半」中心 → 按左方括号键 → 原地单击。可再按右方括号键检查该时刻的独立草稿。三个选项和锁定按钮的位置保持不动。

| 视口 | V11 第二项中心 Y | V12 第二项中心 Y | V12 锁定按钮中心 Y |
|---|---:|---:|---:|
| 1366 × 768 | 386.375 → 418.250 | 418.375 → 418.375 | 623 → 623 |
| 1536 × 920 | 431.375 → 463.250 | 463.375 → 463.375 | 693 → 693 |

单位为 CSS 像素。两种主题下，V11 的同坐标点击选中第一项，V12 仍选中第二项。另对三项分别点击并前进、回退，四个控件的中心坐标变化均为零。双击锁定也不会直接开始第二遍。

[前进实屏](screens/mist-forward.png) · [回退实屏](screens/mist-back.png) · [原地点击](screens/mist-click.png)

[先看至 11:30，再退至 10:50](index.html#rewind/carbon)并锁定。图上的实心点标原始买入，菱形标本次判断，短刻度标此前已看至 11:30。后续十二根中，已见八根，只有最后四根首次揭示。点击「再练本段」保留已看至 13:20 的提示。[揭示实屏](screens/carbon-seen.png) · [再次练习](screens/carbon-retry.png)

## 同一个问题，两份样本

[从分组倒挂开始](index.html#inversion/carbon)，结束压力检验后转草稿。按 Esc 返回，剔除两个月再转一份。刷新后进策略库，分别打开两份，再回今日。即使遮住编号，两条接续入口也会保留不同条件。

[策略库](screens/mist-twins.png) · [今日全样本](screens/mist-full.png) · [今日已剔除](screens/mist-excluded.png) · [核对回答](screens/mist-answer.png)

还有一个容易走错的入口。在[命令面板](index.html#find)搜「延长持有期」，V11 的两份结果同名同题。V12 同时列出样本、环境和观察月。若有多份研究草稿，第一次按回车会把焦点移到候选项，用上下键选择，再回车打开。输入「未做剔除」只命中一份时可直接回车。[查看实屏](screens/carbon-find.png)

选择反证确定研究问题。研究环境保留在草稿中，观察月只移动读数。选「急跌」和「Q4 短暂超过 Q5」，再点四月的 IC 柱，得到[急跌环境、观察四月、持有期对照](index.html#observe)。观察月本身属于扩张，打开工作室仍能分辨它和研究环境。剔除检验不能回答改变持有期的效果。[原样本](screens/mist-observe.png) · [待补对照](index.html#answer)

## V11 的 14 项发现

| 编号 | V12 中可检查的变化 |
|---|---|
| F01 | [否决退出](index.html#keep)前可读到剩余数量、余额、行业和超限项。换成缩量再核一次。 |
| F02 | [立即撤销](index.html#kept)与[后改数量](index.html#changed)显示不同恢复范围，支持最后一笔及未勾选项。 |
| F03 | [风险结论](screens/mist-gap.png)先报现金缺口 ¥2,310，净变化 −¥255,348 在次行。电子超限和单笔超预算同屏。 |
| F04 | [本次单笔](index.html#single)与[同数量预设](index.html#preset)分组。重复点当前项不会换来源。本次试算未重算的压力测试和 VaR 明示缺失。 |
| F05 | [鼠标回退](index.html#decision)前后等高，状态栏、理由、锁定动作占位稳定。 |
| F06 | [已看范围](index.html#seen/carbon)与[再次练习](index.html#again/carbon)沿用同一段回放历史。 |
| F07 | [全样本](index.html#unchecked)和[剔除两月](index.html#excluded)在今日、策略库、工作室及[搜索结果](index.html#find)都有对应条件。 |
| F08 | [核对样本](index.html#answer)先答尚不能判断。原条件两个月的净值差为 +0.010，新条件两格待对照。 |
| F09 | [观察月](index.html#observe)和研究环境分开，转草稿前可见将带走的问题和样本。 |
| F10 | 专注图仍显示[持仓计划 112.00](index.html#chart-today)、[自选入场 112.00](index.html#chart-watchlist)或[信号退出 107.40](index.html#chart-sell)。 |
| F11 | 买入和退出各有三个常用理由。展开「其他原因」后主操作仍在原位。 |
| F12 | [黄金单笔](index.html#gold)同时表达整组商品黄金合规和电子超限。 |
| F13 | [纯炭 IC](screens/carbon-ic.png)强化零线与负柱，四个月的主图取景标在全期图上。 |
| F14 | [去色对照](screens/carbon-frames.png)并排展示回退手位、现金预览和试算来源，可[直接试用](index.html#gray-frames/carbon)。 |

其他工作面也保留了原入口。[市场](index.html#markets)标记关联持仓，[选股器](index.html#screener)区分主条件与佐证，[自选](index.html#watchlist)明示进入最新行情，[日历](index.html#calendar)把持仓移到日期旁。[回测](index.html#backtests)将第 27 名和宽度 42% 标回分歧日。[账本](index.html#transfer)用正数和独立方向，按用途保留手记。[调度](index.html#system)先看当前可做的工作，再点时间轴看影响。[偏好](index.html#settings)补长名称和代码两行样张。

更多实屏　[本次单笔](screens/mist-single.png) · [同数量预设](screens/carbon-preset.png) · [黄金与电子](screens/mist-gold.png) · [信号退出线](screens/mist-chart-sell.png) · [转出试算](screens/mist-transfer.png) · [数据与调度](screens/mist-system.png)

## 复验与边界

在仓库根目录使用既有 Node 24 和 Playwright。第一条检查页面与原有连续路径。第二条预期复现 V11 的误选和同题草稿问题。第三条验证 V12 的正反路径。环境变量 `DITTO_MOCKUP` 可指向单文件，`DITTO_FRAMES` 可为连续操作指定截图目录。

```sh
node docs/design/2026-12-16-ditto-workstation-v12/verify.mjs
DITTO_BASELINE=1 node docs/design/2026-12-16-ditto-workstation-v12/continuity.mjs
node docs/design/2026-12-16-ditto-workstation-v12/continuity.mjs
```

- 项目版和离线单文件版分别在 Chromium 下通过 17 个主视图、72 个附加状态、2 个视口、2 个主题的检查，每版 356 组。长内容可在各自面板滚动。检查范围内未发现页面裁切、脚本错误或外部请求。
- 连续操作另测撤销与改量顺序、同坐标点击、回退后隐藏行情、刷新重开草稿和搜索选择。V11 的全样本与剔除版今日页实屏在同主题下逐字节相同。V12 两个主题都可读出不同的样本条件。刷新重开模拟隔日接续，尚未做真实跨日观察。
- 盲测时点为模拟的 2026-12-11，按五分钟 K 线收盘时刻控制可见范围。测试把 10:55 收盘改为 199.99，确认 10:50 的图像、文字和读数不变，推进一根后出现，回退后价格再次隐藏。此处无数据湖读取、实盘交易或策略执行。
- 样式检查提示两处表格行首竖线。沿用 V11 的深色当前行与浅色上次浏览位置，用于去色后区分键盘焦点。
- 仅在浏览器允许时保存正式转出的演示草稿来源和最近打开标识，使用 V12 独立存储键。预览不自动写入。回放、否决、勾选、资金与手记刷新后重置。
- 未改正式 Web 或 API，未接入真实账户。未做跨浏览器、移动端、真人或长期使用验收。V11 仍是独立原稿。

真人复验可让五位熟悉研究或账本的人交错使用两版。不给按键提示，记录他们在确认前预测的现金、撤销后会恢复的勾选、原地点击的答案、对首次揭示范围的解释和隔天第一次选中的草稿。保留第一次误判的原话与画面，优先处理误操作。
