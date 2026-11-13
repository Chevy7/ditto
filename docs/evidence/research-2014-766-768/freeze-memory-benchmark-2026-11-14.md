# 全市场×十年冻结内存工程基准（票 local-002，2026-11-14）

[real-runs.json](real-runs.json) blockers.stock_freeze_memory 记录的四次静默终止
（~7.6GB/47.7% 后 worker 消失、无 traceback）在本批 FrozenHistoryProvider 内存工程后
解除。数字与命令实录见同目录 [freeze-memory-benchmark-2026-11-14.json](freeze-memory-benchmark-2026-11-14.json)；
基准脚本为 `scripts/evidence/research_2014_stock_freeze_memory.py`（隔离约定同
`research_2014_etf_dividend_backfill.py`：state root 指真实根，cache/scratch 隔离在
worktree `.cache/` 下）。

## 工程内容（语义不变量守卫见测试）

- grid/lineage 按标的分块（块格点预算 2M；lineage 逐行独立，多块==单块排序后逐位相等由
  `test_frozen_history_chunking.py` 锁定）。
- 估计格点超过 4M 的数据集把冻结结果物化到 cache root 下 run 专属 scratch 目录
  （`freeze-scratch/freeze-{run_id}/`，显式定位、run 后回收、崩溃残留按 run 目录名可回收），
  `_frames` 持有 `pl.scan_parquet` 句柄按查询收集；小池/日历/财务保持内存。
- 消除对整 selected 的逐快照全扫（块内 partition_by 分组；落盘两遍式：pass1 只做 lineage，
  pass2 每快照只读一次已验证 payload）。
- 进程高水位 RSS 守卫（标准库 resource；默认 12GiB，构造参数可覆盖）超限先以带
  dataset/chunk 进度/行数的 `AppBuilderError` 落地；每块/每快照/每数据集结构化 INFO 日志。
- payload 未留存快照窗对齐活车道 `_catalog_windows` 的 consumable 语义：全部窗参与遮蔽
  解析、归属非 consumable 快照的格子保持不可消费（不回落旧版本），由引擎消费侧
  fail-closed（真实根 stock_status 2016-01 空响应快照不再在冻结读取时炸掉整个 run）。

## 实测数字（真实根，16GB 本机）

| 车道 | 成员 | 峰值 RSS | grid 冻结耗时 | 行数 | scratch | 终态 |
| --- | --- | --- | --- | --- | --- | --- |
| csi_a_share × 2014-01-01..2026-11-11 | 5,846（窗内 PIT 区间） | **2.28GiB** | 1056.65s | 96.9M（stock_daily 25.48M / adj_factor 25.48M / stock_status 20.31M / stock_limit 25.44M，另财务内存帧） | 0.37GB，run 后回收 | grid 冻结完成；dividend 阶段结构化 fail-closed；get_bars 抽查可服务 |
| csi_etf_broad 对照 × 同窗 | 13 | 0.37GiB | 20.39s | — | 0（内存车道） | 完整通过 |

- 逐数据集耗时（全市场）：stock_daily 200.1s → adj_factor 187.7s → stock_status 477.8s →
  stock_limit 183.0s；calendar 0.5s（内存）。
- ETF 对照车道在改动前基线代码（stash 实测）上同为 ~20.85s——**非本票回归**；README 早期
  「秒级」是快照较少时期的事实，当前真实根 431 快照下基线即 ~20s。
- 冻结过程中 RSS 曲线平稳（stock_daily 14 块全程 1.80→1.96GiB、全流程峰值 2.28GiB），
  对照基线四次运行单线程 98% CPU 至 ~7.6GB 被 OS 杀。

## #766 真实运行重提（第五次尝试）

`POST /api/v1/backtests/runs`（Idempotency-Key `zcode-local-002-766-refreeze-01`），
run `3f7d56ab…`：worker 存活约 19 分钟完整走完 grid 冻结（58 条逐块进度日志、
scratch run 后回收），终态 **failed = `incomplete retained dividend coverage:
1990-12-01..2026-11-11`**——股票池 dividend 申报史从未做整池补证（等价于 #767 ETF
首请求 `ba7ef9ee` 的同族缺证门）。恢复路径 = 生产路径补证后沿原配置新建运行
（真实根写入需维护者授权，本票未执行）。

对比前四次（10-25 分钟静默终止、无 traceback）：**内存静默终止阻断解除**；剩余阻断
均为可命名、可补证的数据缺证，见 [real-runs.json](real-runs.json) blockers
（`stock_freeze_memory_resolution` / `stock_dividend_coverage` / 既有 `stock_status_pre_2016`）。
