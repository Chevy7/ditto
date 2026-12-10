# local-160 · FRED 日刷新失败：宏观指标缺 4 个 H.10 汇率序列

- 标签：`needs-triage`
- 状态：待分拣。2026-12-08 上午为 local-157 切换正式环境时在 worker 日志里看到，没有调查
- 负责人：未认领
- 父票：无
- 关联：[local-101](local-101.md)（晚发布数据集的修补口径）、[local-157](local-157.md)（来由）
- Blocked by：无
- 创建：2026-12-08 · 更新：2026-12-08
- GitHub 同步：未同步；URL：无

## Problem Statement

12 月 8 日 07:30 的 `fred-published-refresh`（flow run `sandy-boobook`）在 07:31:33 失败：

> `AppProcessError: FRED refresh incomplete: {'macro_indicators': "AppProcessError: FRED macro_indicators missing configured series: ['FX_EURUSD_H10', 'FX_GBPUSD_H10', 'FX_JPYUSD_H10', 'FX_USDCNY_H10']"}`

当时正式环境运行在 `3690d85fc` 上，与收盘发布热修无关。

查过的：

- 元数据库 `ingestion_log` 里 `source='fred'` 的 `macro_indicators` 和 `commodity_daily`，从 11 月 28 日到 12 月 8 日每个交易日都有一行 SUCCESS。台账是成功的，流程仍因缺这 4 个序列判失败。
- worker 日志里只有今天这一次失败。日志不保留更早的内容，所以不知道是今天新出现的，还是每天都失败。

没查的：这 4 个序列在 FRED 上是否还有数据、配置在哪里、是不是 H.10 的发布口径变了；失败对工作台哪个页面有影响（印象里宏观指标只用于展示，没有核对）；以前是不是每天都有一封失败邮件。

## What to build

由维护者定：

1. 先确认这 4 个序列的状态和配置，再决定是补数据、改配置，还是把它们从必需清单里拿掉。
2. 台账记成功而流程判失败，两者要不要收紧成一致。

## 验收

- `fred-published-refresh` 连续三个交易日成功，或者有明确的处置结论。

## 关联记录

- 来由：local-157 切换正式环境后读 `.cache/prefect-worker/worker.log` 时看到。
