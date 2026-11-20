# 比较 Graphite Studio 演进与全新视觉方向

- 本地 ID：local-055
- 状态：已完成（视觉方向裁定）
- 标签：wayfinder:prototype
- 负责人：chevy（当前会话代办）
- 父票：[Ditto 全站体验与视觉改版决策地图](local-051.md)
- Blocked by：[裁定全站信息架构与工作入口](local-053.md)
- 创建/更新：2026-11-19
- GitHub 同步：未同步；URL：无

## Question

在相同信息架构、真实长度的中文内容、表格和图表数据、密度与状态下，Graphite Studio 演进版与一条新的视觉语言，哪种更适合高频日用？用同一组代表性工作面做并排原型，优先覆盖 Today、筛选与标的、回测比较，以及至少一个组合或运维异常。全新方向包括表面层次、排印、状态与图表语法的变化。

请维护者在常用笔记本视口和外接屏上对照扫视、密读、键盘可达性、图表误读、中文排印和长时阅读负担。记录偏好、解释依据和可迁移范围，再决定是否形成全站视觉规范。

沿用[关键旅程的交互取舍与样例](local-054.md#2026-11-19-resolution)。两版使用同样的候选走势缩略图、基线／变体与差值、账户资金流以及数据失败摘要，方便比较信息层级和阅读密度。

## 2026-11-19 · 同题原型 v1

[Superdesign 视觉对照画布](https://superdesign.dev/teams/49c00083-4614-47ce-9bcb-8411e0889c8c/projects/667bb8e3-467f-4496-9a6b-f2923c8e5052)和[可操作预览](https://p.superdesign.dev/draft/2221e744-d864-43ff-b07d-69ce4d4a8536)已交付。Graphite 以纵向导航、分层摘要与全幅图表组织工作；浅色分析版使用横向导航、线性任务清单，并在宽视口把回测图与差值表并列。

两版共享五域页面、样例数据、账户选择、回测口径和异常状态。可并排或单独看一版，切换时保留当前任务；从 Portfolio 一步进入复盘并在页内更换对象。Chromium 已对照五域导航、表图和账户状态同步、不可比情况、发布失败与窄屏；Superdesign 预览已验证可打开同步的回测比较。

维护者试评后裁定默认方向，或明确哪一套结构与哪些视觉元素组合。续接资料在本地设计目录 `ditto-visual-work/.superdesign/resume.json`，可由[对话原型](/Users/chevy/.codex/visualizations/2026/11/19/01a1f3f6-2171-73e0-8b63-bf1df5c0bb6d/ditto-visual-directions.html)定位同级目录。

## 2026-11-19 · 同一套顶部导航 v2

维护者同意先试单行横向一级导航。两版五域入口合入同一行顶栏，以原来的数据、图表与操作比较 Graphite 分区和浅色分析布局。Chromium 验证两版在 1540、1280、1024 和 320 px 的原型顶栏均为单行，活动入口和工作面状态同步；Superdesign v2 已复核。

正式 Web 的搜索、偏好和页面操作仍需在适用视口核对单行空间。视觉主题与默认回测布局待维护者选定。

## 2026-11-19 Resolution

维护者确认深色和图表同屏。默认视觉采用 Graphite Studio 深色，五域入口沿用单行横向导航。回测比较在宽工作区将同尺度净值图与指标差值表并列；可用宽度不足时上下排布，保留证据不足与不可比状态。

[最终 Graphite 原型（Superdesign v3）](https://p.superdesign.dev/draft/2221e744-d864-43ff-b07d-69ce4d4a8536)可从 Research 打开所选版式。Chromium 验证原型在 1280 与 1024 px 并列、640 与 320 px 上下排布，保留样例的选股、账户和发布故障路径。画布预览已复核深色与图表同屏。

独立分支 `codex/prototype/ditto-visual-review` 的 `b3d237ba5` 保存双方向对照，`e6fbb2598` 保存裁定版。两版归档文件均为 `apps/web/prototype/ditto-visual-review.prototype.html`。正式 Web 的顶栏空间与多运行比较实际数据密度进入[分期与体验验收](local-056.md)。
