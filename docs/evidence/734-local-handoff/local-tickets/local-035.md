# 本地票 local-035：#766 查询面 participation 全量还原超载（local-034 后续）

状态：待实施｜来源：local-034 correctness-review 正确性轴 F5（实测数据）｜优先级：中

2026-11-17 归整：独立保留；作为 [local-050](local-050.md) 阶段 2 的结果可读性验收依赖，可先行修复。输入装载与本票 HTTP 响应性能分别测量，不互相冒充通过。

## 事实

- local-034 把 participation 落为 parquet 文件产物后，**写路径**已过规模关：
  17.8M 行 `pl.from_dicts` 15s（在既有 rows 峰值内）、parquet 写 0.4s/25MB、
  sha256 ~0s。
- **读路径**超载（16GB 机器实测，2026-11-15）：`load_daily_participation`
  → `pl.read_parquet().to_dicts()` 需 22s、峰值 RSS ~9.3GB；随后
  `GET /runs/{run_id}/request` 会返回数 GB 的 HTTP 响应
  （`queries/backtest.py get_request` 的 `participation` 字段）。
- 这是独立查询面缺陷，非 local-034 引入的回归；即使回测直接读版本化
  Parquet，HTTP 全量展开仍须修复。

## What to build

`get_request` 的 participation 消费面按需供给：默认返回聚合摘要
（行数、按 status 计数、窗界）+分页/过滤参数；全量行仅在显式分页端点
逐页供给（复用 evidence_files 文件身份与 sha256 校验）。UI 消费面核对
（apps/web 对该字段的实际渲染）随票进行。

## 验收

- [ ] ≥17.8M 行固定产物上，请求详情仅返回有界摘要；亚秒为待测目标，首读/复用耗时、响应字节与峰值 RSS 分别留证，不隐藏首次完整性成本。
- [ ] 明细显式分页/过滤，稳定排序、无漏重，绑定原 run 精确文件身份；checksum 校验语义不降级。
- [ ] Web 默认不请求或渲染全量行，不经多 GB JSON 展开。
