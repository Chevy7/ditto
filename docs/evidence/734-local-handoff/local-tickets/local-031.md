# 本地票 local-031：EOD 对账尾巴解耦——单任务失败不应剥夺 dq-reconcile

> 2026-11-17 归整：依据票内已交付记录纠正滞后的验收勾选，未重新运行产品验证；历史测试结果不代表本轮 HEAD 的新验收。

状态：**已实施合并**（2026-11-15，裁决 A 落地：同步路径 `_ingest_isolated`
+Prefect 路径 `_collect_results_isolated`，崩溃/超时转降级 failed 结果
（UNKNOWN_ERROR，#623 词汇表既有码），兄弟数据集与 dqc/reconcile 尾部恒跑；
失败可见性由 `_raise_on_business_failure` 保持响亮；回归测试覆盖同步
崩溃隔离+future 崩溃降级两态）。对抗轴 F6 批修：Prefect 路径 wait_for 会把上游 Failed 传播为下游 NotReady
（安装版 Prefect 3.9.1 源码证实），dq_batch_check/dq_reconcile 的 wait_for
移除（顺序由隔离收集处 result() 阻塞保证），dqc/reconcile/dump 崩溃各转
降级结果——夜间生产路径的链尾恒跑成立；同步路径探针确认 DQ 消费降级
payload 安全、EOD 退出契约不变（fail_on_business_failure=False 现在收到
完整汇总而非异常穿透）｜来源：local-019 交付留档（2026-11-14，
两次同模式断链实锤）｜优先级：中

## 发现（local-019 票面第 2 层根因）

`daily.py:306-327` 串行跑完全部 T0+T1 后才执行 `run_dq_reconcile_adj_factor`——
48 个数据集任意一个超时/异常 → flow raise → 对账不执行。单点慢剥夺全局质控。

8 天内两次实锤（同模式）：

- 11-06：`ingest_fund_portfolio` 300s 超时 → flow TimedOut → 链尾 dq-reconcile 未执行
- 11-13：`ingest_etf_nav` 300s 超时 → 同模式断链

（超时预算偏紧一层已由 local-019 修复：etf_nav/fund_portfolio 900s；本票只管
编排层：即使超时/失败发生，对账仍应执行并如实报告。）

## What to build（两个候选方向，需裁决）

- 方向 A：per-dataset try/except——单任务失败记录后继续，flow 尾部恒跑 reconcile；
- 方向 B：reconcile 独立任务/flow，成败门不依赖 ingestion 结果（对账读库内实际
  状态，天然反映缺失）。

需注意失败语义：解耦后 flow 的最终状态不能静默吞掉任务失败（失败仍要可见：
flagged/failed 状态传播沿 #623 分类词汇表），否则违反「响亮失败」不变量。

## 验收

- [x] 裁决落定（A/B）并实施。
- [x] 单任务超时/异常场景下 dq-reconcile 仍执行，且任务失败状态可见（非静默）。
- [x] 回归测试覆盖「一任务失败 + 对账执行 + 失败传播」三态。
