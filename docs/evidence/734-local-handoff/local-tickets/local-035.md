# 本地票 local-035：#766 查询面 participation 全量还原超载（local-034 后续）

状态：已实现并合入本地 main（`713613e38`）；实物测量、HTTP 集成及隔离生产构建浏览器验收通过。首批候选页面读回复核待办｜来源：local-034 correctness-review 正确性轴 F5（实测数据）｜优先级：中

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

- [x] 18,268,750 行固定产物的有界摘要、首读/复用耗时、响应字节和峰值 RSS 已测，应用公共查询包含实际字节完整性校验。
- [x] 明细显式分页/过滤，稳定排序、无漏重，绑定原 run 精确文件身份；真实存储到 HTTP 验证拒绝篡改。
- [x] Web 默认只请求摘要，展开后逐页请求；隔离生产构建浏览器有对应覆盖。
- [ ] 首批候选页面用同一已发布数据完成结果读回、展开分页与恢复检查。

### local-050 实施进展

请求详情已移除全量数组，改为摘要；明细每页最多 500 行，Web 每页 100 行且用户展开后才请求。分页请求携带摘要中的文件身份，身份变化要求重开请求；实际读取字节完整校验后才用于扫描。写入端也已去掉 DataFrame → dict 列表 → DataFrame 的中间转换。

[真实 18,268,750 行查询测量与命令](../../local-050-query/README.md)。真实 SQLite/Parquet → HTTP 集成覆盖分页无漏重、过滤、超限、错误身份和篡改拒绝；Web 用例覆盖默认仅摘要、显式展开、翻页与切换日期重置。[后续三条隔离 Chromium 旅程](local-050.md#2026-11-17-浏览器显式准备与分页验收)使用生产构建与正式应用入口。
