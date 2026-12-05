# Today 的持仓损益和市场上涨占比是否同级

- 本地 ID　local-133
- 状态　已裁定桌面主读数字阶
- 标签　`wayfinder:prototype`
- 负责人　维护者裁定，Codex 记录
- 父票　[个人量化工作站全站设计复评与试用决策地图](local-125.md)
- Blocked by　[Today 的主区采用连续画布还是独立面板](local-132.md)（已裁定）
- 创建／更新　2026-12-03
- GitHub 同步　未同步，URL 无

## Question

同一份 11 月 27 日收盘样例、同一连续工作面与正式字体下，桌面的持仓主金额与市场上涨占比都用 24px，还是单独把持仓主金额放大到 36px？

## 2026-12-03 裁定

维护者原话：「选 A，Today 的持仓主金额用 24px，和市场上涨占比保持同一级。」

Today 桌面将当日持仓损益与市场上涨占比作为两个同级主读数，共用现有 `--font-size-24`、数字字体和字重。「元」作为次级单位。这项裁定适用于 Today 桌面。周复盘主金额按自己的任务单独评估。[已选的 24px 稿](../../../design/workstation-ux-2026-12-03/today.prototype.html?layout=A) · [36px 历史对照稿](../../../design/workstation-ux-2026-12-03/today.prototype.html?layout=A&amount=36)

同日 Chromium 复核。1366×768 下，两项均为 24px、字重 500，实绘 JetBrains Mono Medium。390×844 下两项按现有响应式规则同为 20px、字重 500。窄屏一项记录的是原型现状。
