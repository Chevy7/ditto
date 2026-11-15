# 本地票 local-035：#766 查询面 participation 全量还原超载（local-034 后续）

状态：待实施｜来源：local-034 correctness-review 正确性轴 F5（实测数据）｜优先级：中

## 事实

- local-034 把 participation 落为 parquet 文件产物后，**写路径**已过规模关：
  17.8M 行 `pl.from_dicts` 15s（在既有 rows 峰值内）、parquet 写 0.4s/25MB、
  sha256 ~0s。
- **读路径**超载（16GB 机器实测，2026-11-15）：`load_daily_participation`
  → `pl.read_parquet().to_dicts()` 需 22s、峰值 RSS ~9.3GB；随后
  `GET /runs/{run_id}/request` 会返回数 GB 的 HTTP 响应
  （`queries/backtest.py get_request` 的 `participation` 字段）。
- 这是 #766 解阻后的**预期下一阻断**，非 local-034 引入的回归（main 上
  #766 从未活到查询面）。

## What to build

`get_request` 的 participation 消费面按需供给：默认返回聚合摘要
（行数、按 status 计数、窗界）+分页/过滤参数；全量行仅在显式分页端点
逐页供给（复用 evidence_files 文件身份与 sha256 校验）。UI 消费面核对
（apps/web 对该字段的实际渲染）随票进行。

## 验收

- [ ] #766 真跑后 `GET /runs/{id}/request` 在 17.8M 行规模下亚秒返回。
- [ ] 全量行分页端点逐页稳定；checksum 校验语义不降级。
