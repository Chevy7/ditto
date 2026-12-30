# 4628348f32 故障恢复复验

**[local-240 第 39 项](../../tasks/tickets/local-240.md)的隔离工程行为通过。** [上一版](restore-final.md)的健康读取 503 反例在本版已消除。首次失败、刷新失败、打开切源确认后刷新失败都能读到影响和只读恢复方式。旧表数和待确认动作均已撤下。第 49 项的双入口可达有新脚本证据，两席原有自主操作结果保持不变。

仅核 `4628348f32b60d549349ae61b663d6e10297eca3`。2026-12-30 上海时间 01:38–01:40，核 `.cache/recheck/build7.log` 末行后使用既有 160 项制品，摘要 `b6e1a320dd33d425c6ba4e4ae6e8e1e6f6a6dac2aaf2fc02d197507344a0e173`。以下路径均相对 `.cache/recheck/f39-verify/proof-pv_o1nx1/`。`initial.json` 记录干净工作树和输入摘要。`identity.json` 与 `end.json` 内容一致，Web/API 同提交同契约，三库 9/3/2、代际 18。使用隔离 N3 和 1366×768 Headless Shell，真实调度关闭，`/readyz` 仅该检查项不就绪。浏览器请求只去本轮两个本地端口。运行退出码 0，十组均完成，32 张截图，见 `result.json`。合成的波次与回补写请求均未到后端。

## 健康读取失败与重试

| 入口和证据 | 失败时的实屏 | 恢复后 |
|---|---|---|
| `cold.json` 首次打开即 503 | 时钟连接异常，页签无数字，正文说明暂时无法确认数据截止日和调度进度 | 重试后可选择夜间波次，统计出现 |
| `outage.json` 选中 wave3 再刷新 | 原表水位 39、DQ 隔离 0、漂移 18、降级与库量同时撤下。时钟提示同步异常 | 统计重新显示 39、0、18，仍选中原 wave3 |
| `pending.json` 已打开应急切源确认，尚未提交 | 切源按钮禁用，待确认条撤下，未抢焦 | 统计和波次恢复。确认条数量从 1 到 0，恢复后仍为 0 |

对照前版 `.cache/recheck/f39-final/proof-kt0qwwrd/outage-unavailable.png` 和本版 `outage-unavailable.png`。三种失败的正文都提示仍可核对已下载的报告，待本地服务可用后重试，再去表水位矩阵核业务日。默认收起原始诊断，按 Enter 展开显示 HTTP 503、UNAVAILABLE 和原始说明，再按 Enter 收起，焦点留在摘要。见 `cold-diagnostic.png`。切源确认前后见 `pending-verified.png`、`pending-unavailable.png`、`pending-recovered.png`。

三次重试各只有两条 GET，分别读取 `data-health` 和 `bootstrap-status`。均能只读打开矩阵、找到 `macro_cn_indicator_vintages` 的 wave3、tushare、0 行和 g0，返回后波次仍选中。没有自动补跑、切源或写请求。失败时焦点在页面主体，体检与立即热备仍显示，未操作。底栏“API 最近检查通过”只描述独立服务检查，不能推断数据健康已恢复。

## 其余七组

- `cutoff.json` 的旧目标 12-25 已逾期与下次 12-28 22:15 同屏。换成 12-28 未到时提示届时再核。调度停止时下次目标待核，撤掉旧时间。两次合成波次请求只传 wave3，未带入表格日期。403 明示无权，503 提醒结果待核且不要重交。展开诊断均为 1314×135px，焦点在回执内。
- `bootstrap.json` 合成启动仅一次，丢回执与进度读取失败时撤下旧进度，关闭回执后仍禁启动。重读 2/34，再刷新 3/34。`pool.json` 的原池 csi800 仍未匹配，能打开成员依据、返回重查并保留原研究，未新建池或替换样本。
- `native-today.json` 与 `native-settings.json` 分别从今日警示和设置上方“数据与调度”进入，设置切纯炭。看盘与复盘缺同一宏观表，夜间 wave3 06-30 到期、0/2，22:15 只是计划，未取得下次运行时间。设置原告警定位 FRED，矩阵来源为 tushare，不能据此认定同因。`source-today.json` 与 `source-settings.json` 保留 FRED 告警，合成主源降级及对应表和波次失败，定位落在 tushare。两组分别逐项比对用途、波次行、详情与矩阵行，均一致。

未验证真正断网暂停、正式权限、真实调度、陌生用户自行恢复或所有主题尺寸的故障画面。双入口有脚本选择波次，未证明设置可自动关联根因。上述结果不替代盲席首读或正式验收。

## 同批八文件规范复核

固定 `52509adf8db9c414f08ec68e1de701ffc830d33e..4628348f32b60d549349ae61b663d6e10297eca3`，按根目录与 Web 约定核职责、状态、边界输入和测试。`git diff --check` 无输出，未发现新增规范阻断。

- [图表生命周期](../../../apps/web/src/components/chart/cockpit/use-cockpit-lifecycle.ts)区分待适配、已存区间和已完成首帧。刷新沿用数据集身份，清理取消动画帧。没有时间的主图点击只允许由有效价格画水平线，不构造时间或钉点。未实测适配前立即关闭、联动图首帧竞态及第三方事件未带窗格序号的情形。
- [报告详情](../../../apps/web/src/features/backtests/components/backtest-page.tsx)与[运行目录](../../../apps/web/src/features/backtests/components/backtest-runs-table.tsx)共用名称规则，日、周、月频翻译限于显示，未知频率保留原值。目录展开仍使用原 ID。详情标题中的原策略 ID 走 title 与读屏文本，标题单测不能证明纯键盘用户能看到它。浏览器测试覆盖 782px 容器内长 ID 与引擎列，未据此签所有宽度或复制渠道。
- [运行页](../../../apps/web/src/features/system/components/system-page.tsx)在读取失败或暂停时统一撤下未核实的健康数据，诊断仍区分暂停与读取失败。零计数在成功时保留，失败时不报零。上述十组是本席实际运行范围，图表和报告测试在此仅复核代码。
