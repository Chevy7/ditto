# 本地票 local-002：全市场×十年冻结内存工程

状态：已完成关闭｜来源：批 E 票 766 四次静默终止｜原优先级：中

2026-11-17 归整：依据下文真实 grid 冻结与内存验收、合并 `f66613db6` 收口。逐 run scratch 是历史实现，不再作为后续架构目标；有界内存和分块等价经验转入 [local-050](local-050.md) 迭代 0/1，历史计时不算新版性能达标或整个 run 完成。

## What to build

全市场（约 5,900 标的）×十年窗口的冻结（roster+快照冻结）峰值内存 >16GB 包络，四次静默终止（无 OOM 报错）。需要内存工程化：分块/流式冻结、中间产物物化、或窗口分段合并，使冻结在既有内存包络内可完成且进度可见。

## Acceptance criteria

- [x] 全市场×十年冻结在 16GB 包络内完成（ETF 13 成员车道为秒级对照基准）。
  实测（真实根）：grid 冻结峰值 RSS **2.28GiB**、1056.65s、96.9M 行、scratch 0.37GB
  run 后回收、`get_bars` 抽查可服务；13 成员 ETF 对照 20.39s/0.37GiB（基线代码同车道
  stash 实测 20.85s，非本票回归——真实根 431 快照下「秒级」已不成立，README 早期记录
  是快照较少时期的事实）。见
  [freeze-memory-benchmark-2026-11-14.md](../../research-2014-766-768/freeze-memory-benchmark-2026-11-14.md)。
- [x] 冻结进度可见，不再静默终止（终止必有结构化错误）。每数据集每块/每快照结构化
  INFO 日志（dataset/chunk i/n/行数/耗时/RSS）+ 数据集完成汇总；进程高水位 RSS 守卫
  （resource 标准库，默认 12GiB 构造参数可覆盖）超限先以带 dataset/chunk 进度/行数的
  AppBuilderError 落地（触发路径有单测）。
- [x] #766 真实运行解除阻断；结果与分段拼合语义有不变量守卫。第五次提交
  （run `3f7d56ab…`）worker 存活 19 分钟完整走完 grid 冻结，终态为 dividend 申报史
  缺证的结构化 fail-closed（不再静默终止；恢复=整池补证后新建运行，需维护者授权，
  未在本票执行）。不变量：分块等价（多块==单块排序后逐位相等，含落盘车道与停牌锚点）、
  验证门不弱化、fail-closed 语义保持，见
  `packages/application/tests/unit/process/strategy/test_frozen_history_chunking.py`
  （既有 `test_frozen_history_provider.py` 47 例全绿）。

## 实施摘要（2026-11-14）

- `FrozenHistoryProvider`：grid/lineage 按标的分块（块格点预算 2M；lineage 逐行独立故
  分块不改结果）；估计格点 >4M 的数据集结果物化到 cache root 下 `freeze-scratch/
  freeze-{run_id}/`（显式定位、run 后 `release()` 回收、facade finally→service→feed
  转发、build 失败即清），`_frames` 持 `pl.scan_parquet` 句柄按查询收集；消除逐快照
  全扫（块内 partition_by；落盘两遍式 pass1 lineage / pass2 每快照一次已验证 payload）。
- 语义对齐：payload 未留存快照窗对齐活车道 `_catalog_windows` consumable 语义（全部窗
  参与遮蔽、非 consumable 归属格子不回落旧版本、由引擎侧 fail-closed）——真实根
  stock_status 2016-01 空响应快照不再在冻结读取时炸掉 run。
- 依赖注入：`FreezeScratchLayout`（application 定义）由 apps 层 infra/config.py 从
  `DITTO_CACHE_ROOT` 派生提供；DI 容器测试补 stub。
- 无新依赖（RSS 用标准库 resource）、不动 kernel、不改 contracts/openapi。
