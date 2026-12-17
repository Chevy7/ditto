# local-197 · Stage A1：P0 信任止血、PIT/数学封洞与运行时灾备硬化

- 本地 ID：`local-197`
- 状态：`in-progress`
- 标签：`in-progress`
- 负责人：antigravity
- 父票：无（Apex SOTA 总纲 Stage A1，见 [总纲蓝图](../../../plans/2026-12-17-ditto-apex-sota-closure-roadmap.md)）
- 关联：[local-196](local-196.md) · [local-198](local-198.md) · [ADR 0020](../../../adr/0020-point-in-time-by-business-time-only.md) · [ADR 0021](../../../adr/0021-lean-two-tier-data-lake-and-quant-platform-simplification.md)
- Blocked by：无
- 创建：2026-12-17 · 更新：2026-12-17
- GitHub 同步：无

## Problem Statement

在 `origin/main@c5890a6aa`（含 PR #66/#67）基础上，源码级审计仍确认四类 P0 级定量与稳定性硬伤：
1. **A1A（PIT 与数据湖完整度）**：财报重述（`update_flag=1` 且 `ann_date > f_ann_date`）按 `f_ann_date` 去重覆写历史 PIT；申万行业仅拉 `is_new="Y"` 抹平历史行业变更；`FactorPanelBuilder` 对缺失复权因子做 `.fill_null(1.0)` 违背 `#514` 红线；`macro.cn_10y` 漏匹配 `cn_bond_yield_10y` 永久为 NULL 且缺单位归一；QDII `lagged_premium_rate` 未按可见日遮罩；`_fetch_bootstrap_instruments` ID 分配冲突；单日 `etf_daily` 波次净申赎恒 NULL；`pledge_stat` 缺失；14 张湖表未入 bootstrap 且 UI 引导存在不存在的 `--years 3` 命令。
2. **A1B（回测、实盘与 Paper 同源）**：`macro_regime_filter` 仍为池均价/恒空仓伪滤网；Wave 2 波动率/协方差/风险平价/目标波动率全链路读未复权 `close`；`track2_runner` 覆写历史分段费率且 `fee_override` 双收 2014–2015 沪市过户费；配股未接线；Track 1 与 Paper 硬编码全部 ETF 为 T+0；Paper `auto_follow` 用盘后 `close >= limit_up` 前视拦截 `next_open`。
3. **A1C（因子、CNE6-Lite、优化与归因统计）**：Factor Lab 仍用收盘位移且 `icir_weighted` 样本内前视、多日持有伪平滑净值、弃用 Newey-West；CNE6-Lite 缺国家因子+行业零和约束导致 Ledoit-Wolf 破坏市场相关性；MVO 12× 尺度错配且未暴露 CVaR/RiskParity；Brinson/风格归因满仓调仓日腰斩 50%；Waterfall 弃用精确 TWR、`timing` 锚定主观计划、`early_exit` 误算整笔 PnL；WFA `embargo_days` 跳过 OOS 日期；CSCV 缺 purge 且 `is_oos_rank_corr` 实算 Pearson；TCA 未剔除成交当根 5m 柱成交前波动且未按交易日分簇 Bootstrap。
4. **A1D（运行时内存、SQLite 性能与三库热备）**：`LakeHotCache` 与 `EphemeralLiveStore` 无界 + 2 持久 `spawn` 进程撞 Docker `2G` OOM；`StateControlStore` 无日历缓存致 10 年查询开关 5,000+ SQLite 连接；`SQLitePool` 每语句先跑 `SELECT 1` 且 `busy_timeout=5000`；Wave 3 `core` 热备漏掉 `metadata.sqlite` 与 `ditto.sqlite` 且备份哈希存在 WAL TOCTOU 竞争；回测与波次共享进程池会互相饿死。

## Solution & Acceptance

分 4 批原子提交（`A1A` → `A1B` → `A1C` → `A1D`）逐项封洞，并补齐 `@pytest.mark.pit` 反例测试、Hypothesis 数学不变量属性测试与运行时隔离测试，确保 `task pit`、`task arch-check`、`task backend-static`、`task test-fast` 全绿且 patch 覆盖率达标。
