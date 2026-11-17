# 本地票 local-019：多请求慢数据集 Prefect 任务超时 300s→900s + 对账尾巴解耦留档

状态：**已实施合并 main**（2026-11-14，merge 94b2380c9 / 实施 44485171e：etf_nav+fund_portfolio timeout 900s，规格表+单测断言；对账尾巴解耦已由 local-031 完成）｜来源：2026-11-14 EOD 监控排查（用户授权排查+落票）｜优先级：中

## 发现（两次同模式断链实锤）

8 天内两次 fuyao 对账行缺失，同一结构模式：

- **11-06**：`ingest_fund_portfolio` 任务 300s 超时 → flow TimedOut → 链尾 dq-reconcile 未执行
- **11-13**：`ingest_etf_nav` 任务 300s 超时（21:55 起跑、22:15 判死）→ 同模式断链

两层根因：

1. **超时预算系统性偏紧**：任务超时来自数据集规格表（`specs.py:161` `create_t1_config` 默认 300s），48 个数据集里只有 stock_daily=600s、财务三表等=900s 有显式上调；etf_nav（滚动 8 日窗口逐日全市场查询，≥8 请求）与 fund_portfolio 停在 300s。当前代理处于分页重试高发期（cross-page duplicates / ambiguous tail probe 连绵），单请求耗时翻倍，300s 必爆。雪上加霜：Prefect worker 线程超时**不能中断阻塞 I/O**（日志有明示警告），实际占满 ~20 分钟墙钟才判死。
2. **对账尾巴被劫持**：`daily.py:306-327` 串行跑完全部 T0+T1 后才执行 `run_dq_reconcile_adj_factor`——48 个数据集任意一个超时/异常 → flow raise → 对账不执行。单点慢剥夺全局质控。

## What to build

1. **超时上调（最小修，本票必做）**：etf_nav、fund_portfolio 两个数据集 `timeout_seconds` 300→900（规格表已有 900 先例，纯配置对齐；改动在 `packages/application/src/ditto_application/config/queries.py` 对应 `create_t1_config` 条目加 `timeout_seconds=900`）。
2. **对账尾巴解耦（留档为后续票，不在本票）**：单个 T1 任务失败不应剥夺 dq-reconcile 执行（per-dataset try/except 或 reconcile 独立于 ingestion 结果的成败门）。当时属流程编排后续项；现已由 [local-031](local-031.md) 裁决 A 并交付（`ca51e25ef`）。

## 验收

- [x] 规格表 dump：etf_nav/fund_portfolio timeout=900s，其余不变。（queries.py +6）
- [x] 既有 `test_create_backfill_result` 系配置单测断言新值（或补一条断言）。（test_datasets_unit.py +7）
- [x] 三轴 review（机械配置 diff，correctness 轴可跳过；Standards/Spec 走查规格表先例一致性）。

## 关联

- 现象记录：EOD 11-06（fund_portfolio 断链）/ 11-13（etf_nav 断链）监控汇报
- 超时语义：`ditto_apps/jobs/tasks/t0_meta.py:104`（task(timeout_seconds=config.timeout_seconds)）
- B1 慢代理背景：#658 批次1 分页重试修复（分页几何重试已修，但代理慢本身未变）
