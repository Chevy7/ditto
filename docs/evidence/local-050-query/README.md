# local-035 / local-050 查询面测量

2026-11-17；Apple M1（8 logical CPU、16 GiB RAM）、macOS 26.6.2、Python 3.13.14、Polars 1.43.2。

输入为现存真实 `c31d590a…` 运行的 **18,268,750 行** participation，复制到隔离工作树后测量。文件 22,402,916 字节，精确来源和 SHA-256 见 [inputs.json](inputs.json)。只测读取；不将该旧运行认定为完成回测或认证研究。

五个独立进程各执行首次和同进程重复的摘要、100 条明细查询。**每次查询均完整读取并 SHA-256 校验同一份随后解析的实际字节**，没有对象缓存；操作系统页缓存未控制。下面是应用公共查询函数的墙钟时间，含校验；并非网络往返或整场回测。

| 进程内阶段 | 查询 | 中位秒 | 最大秒 |
| --- | --- | ---: | ---: |
| first | summary_s | 0.167703 | 0.208444 |
| first | page_s | 0.015949 | 0.016012 |
| repeat | summary_s | 0.198723 | 0.218043 |
| repeat | page_s | 0.015445 | 0.016174 |

- 摘要 JSON 271 字节；单页 JSON 14,919 字节（不含 HTTP envelope）。五个进程的最大 RSS 为 491,618,304 字节（0.458 GiB），包括 Python/Polars 启动和两轮查询，不作净增量解释。
- 前一轮探索性测量曾出现 1,284,538,368 字节（1.196 GiB）的峰值，完整记录保留为 `exploratory-measure-*.json`；该轮后脚本仅将样本行数阈值抽为命名常量。不得把正式五轮的较低峰值解释为硬内存上界。
- 查询日共有 5,846 行，分页仅转出 100 个 dict；完整行集没有转为 Python 字典或 JSON。新 Web 默认只读取摘要，用户展开后读取所选日期的 100 行页面。
- 真实 SQLite/Parquet → FastAPI/Dishka → HTTP 响应集成已覆盖稳定分页无漏重、过滤、超限拒绝、错误文件身份和篡改拒绝；测试产物在临时目录。[后续隔离生产构建 Chromium 验收](../734-local-handoff/local-tickets/local-050.md#2026-11-17-浏览器显式准备与分页验收)已通过；首批候选页面读回仍在 [local-035](../734-local-handoff/local-tickets/local-035.md) 跟踪。

## 复跑

从 `/Users/chevy/Desktop/code/ditto-local-050` 执行。先将 inputs.json 指定的源文件只读复制为 `.cache/local-050/participation/participation.parquet`；SHA 不同即不属于这组固定样本。测量前后核对 inputs.json 中脚本与查询实现摘要；本次五个进程均使用同一份固定代码，测量后已重新核验。

```sh
uv run --no-sync python scripts/evidence/participation_query_baseline.py \
  .cache/local-050/participation/participation.parquet \
  b8c6f6123c39d87dc92584146af917f14223cd318ff7f96f74327031f8437051
uv run --no-sync pytest packages/application/tests/unit/test_artifact_evidence_unit.py \
  apps/backend/tests/integration/api/test_backtest_participation_api.py
```

上面的测量命令运行五次，每次启动独立进程；[measure-0.json](measure-0.json) 至 [measure-4.json](measure-4.json) 保留全部数据。Web 定向验证在 `apps/web` 执行 `bun run test -- run src/features/backtest/components/backtest-request-panel.test.tsx`。

## 准备链中的完成记录查询

[completion-query-profile.json](completion-query-profile.json) 对真实 metadata 库的 99,172 条 checkpoint 做只读提取，放入隔离内存 SQLite 后比较旧查询与按证据 ID 的索引查询。旧分红检查每次返回 5,917 条，5 轮中位 0.028523 秒；新查询返回精确 1 条，中位 0.000007 秒。该数字只含 SQL/行解码，不含 payload 读取、Python checkpoint 构造、财务归并或全量发布，不能用来宣称完整准备已达预算。

## 当前验收边界

17 项 Web 定向测试通过；45 项查询/发布成交专项通过；真实 HTTP 集成 1 项通过。契约检查通过精确授权例外：移除旧 `data/participation` 数组，finding `response-optional-property-removed` / `44bc8736bf7e`。这批结果不代替最终全库门、生产浏览器、全市场性能、恢复和连续交易日观察。
