# 本地票 local-013：#766 dividend 申报史整池补证

状态：待实施（真实根生产写入，需维护者授权）｜来源：local-002 第五次运行 3f7d56ab 终态 + real-runs.json blockers.stock_dividend_coverage｜优先级：高（#766 当前第一阻断）

## What to build

csi_a_share 股票池（5,846 有效成员）的 dividend 申报史从未做过等价于票 767 ETF 分红补证的整池重采。冻结层以全池最早上市日 1990-12-01 为下界逐格校验留存申报史，当前覆盖不全，运行以 `incomplete retained dividend coverage: 1990-12-01..2026-11-11` 结构化失败。

补证执行：

1. 经生产摄取路径（`CLIExecutor.ingest_by_instrument`，参照 scripts/evidence/research_2014_etf_dividend_backfill.py 形态）对全池成员以**早于 1990-12-01 的统一起点**整只重采 dividend 申报史。
2. 规模预估：5,846 只 × 1 次全历史请求（dividend 接口按标的整段返回）；tushare 代理 t.xiaodefa.top 15000 分额度内，注意限流与断点续跑。
3. 补证后 #766 沿原配置新建运行，越过 dividend 冻结门。

## Acceptance criteria

- [ ] 全池 dividend 申报史留存覆盖 1990-12-01..运行终点，冻结逐格校验通过。
- [ ] #766 新建运行越过 dividend 冻结阶段（下一预期阻断=pre-2016 stock_status，见 local-014）。
- [ ] 补证经正式生产路径（有 COMPLETE 生命周期证据），不走 local-012 的缺证据手动留存路径。
