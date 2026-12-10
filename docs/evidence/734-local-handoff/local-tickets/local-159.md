# local-159 · 已发布数据集的列跟着批次内容变：`stock_execution` 与 `reconstructed_paid_rights`

- 标签：`needs-triage`
- 状态：待分拣。2026-12-08 查 [local-157](local-157.md) 时只读核对出来，没有定位到代码
- 负责人：未认领
- 父票：无
- 关联：[local-157](local-157.md)（同一条链上的事故）、[local-096](local-096.md)（收盘发布链）
- Blocked by：无
- 创建：2026-12-08 · 更新：2026-12-08
- GitHub 同步：未同步；URL：无

## Problem Statement

复核停牌估值的助手只给命中标记的那一批证券加列（`valuation_factor_source_snapshot_id`、`valuation_factor_carried`、`valuation_prior_factor_for_revision`、`valuation_prior_native_factor`）。local-157 修的是 `factor_precision_differences`：它现在只带发布清单里的列。另外两张已发布的数据集仍会把这些列带出去，列于是随批次内容变：

| 数据集 | 12-04 第一批 | 现行版本（截止 12-04） | 12-07 演练（修复后） |
| --- | --- | --- | --- |
| `stock_execution` | 34 列 | 37 列 | 37 列，末尾几列的顺序不同 |
| `reconstructed_paid_rights` | 没有查 | 35 列 | 38 列 |

发布没有因此失败，12-07 的演练是跑通的。风险在读的一方：按位置读列、或者拿列清单当指纹比对的地方，在批次内容变化之后会对不上。哪些读方会受影响，没有查。

## What to build

由维护者定：

1. 和 local-157 一样，给这两张表各定一份发布列清单，追加前投影；该带的批注列写进清单。
2. 保持现状，记下「这两张表的列随 2026 年 11 月 20 日那批复核标记进出的窗口而变」。

动手前先查清楚：这两张表各自在哪一步拼出来、列变了为什么没有报错、有哪些读方按位置或按列清单读。

## 验收

- 有明确的处置结论。
- 若投影：带标记的批次在前、在后两种顺序下，两张表的列清单相同；已发布版本读回不变。

## 关联记录

- 来由：local-157 的演练对账，比的是 `versions/` 里各版本清单的 `schema_fingerprint`。
