# 本地票 local-034：#766 HISTORICAL_INPUTS 证据 artifact 超 SQLite 字符串上限

状态：**✅ 已收官**（2026-11-15 三批合并 main=8bed53b72，三轴 review 全过；
真跑 `c31d590a…` 验证证据持久化首次完整通过，阻断移交 local-040）｜来源：真跑
`8e85b434…`（2026-11-15，real-runs.json blockers.historical_inputs_artifact_scale）｜优先级：高

## 事实

- 运行时构建**成功**后，`build_published_runtime` 的 finally 块保存
  HISTORICAL_INPUTS 证据 artifact：metadata 携带 `roster`/
  `membership_intervals`/`participation`/`members`/`instrument_ids`（5,929
  成员×2014-2026 窗）。
- `strategy_artifact_store.save` 经
  `orjson.dumps(record.metadata).decode()` 内联进 INSERT →
  `OverflowError: string longer than INT_MAX bytes`（SQLite 单字符串
  ~1GiB 上限）→ finally 异常取代主流程结果，运行 failed。
- 13 成员 ETF 池（#767/#768）同一代码路径体积小，从未触发。

## 交付（2026-11-15）

- 新模块 `ditto_application/artifact_evidence.py`（application 顶层，
  R8 queries/builders 双向可导入）：`ArtifactFileLayout`
  （state root 下 `strategy-artifacts/{run_id}/{artifact}/` 持久布局）+
  `save_historical_inputs_files`/`save_participation_file`（roster/
  intervals JSON、participation parquet，#641 唯一 tmp 原子写，列序冻结
  字典序）+ `load_historical_inputs_scope`/`load_daily_participation`
  （sha256 校验还原，存量内联形态原样兼容，篡改 fail-closed）。
- `build_published_runtime` finally：三字段一律文件化，metadata 留紧凑
  摘要（`evidence_files`=文件名+sha256+行数），`file_path` 写证据目录；
  `members`/`instrument_ids` 保持内联（读取面消费字段）。historical
  reconstruction 现要求 evidence_layout（fail-closed）。
- 子 run 刷新证据经 `load_historical_inputs_scope(previous)` 还原 scope；
  `_same_artifact_payload` 幂等语义由文件身份（sha256）等价承载。
- **同族（Spec 轴发现）**：`persist_daily_participation`（DAILY_
  PARTICIPATION）同规模内联会在审计段复现同一溢出——同路径文件化；
  `get_request` 查询面经 `load_daily_participation` 还原；evidence_layout
  经 `BacktestServiceOptions`/`StrategyServiceFactory` 穿透注入（缺失+
  artifact_service 在场=响亮 warning，不 raise 因在 engine finally 内）。

## 三轴 review（2026-11-15）

- Standards/Spec 双轴：Spec 轴揪出 DAILY_PARTICIPATION 同族缺口（已修）；
  Standards 轴无硬违规（builders I/O 先例=frozen_history spill）。
- correctness 对抗轴 5 发现全处置：F1 get_request 阻断 run 兜底丢
  participation（修：HISTORICAL_INPUTS 记录经 loader 还原+回归测试）；
  F2 layout 缺失静默跳过（修：响亮 warning）；F3 loader hash/read 两次
  打开 TOCTOU（修：一次读取对读到的字节校验）；F4 parquet sha256 键序
  敏感（修：列序冻结字典序）；F5 查询面 17.8M 行读 22s/9.3GB+多 GB
  HTTP=**local-035 立票**（预期下一阻断，非本票回归）。

## 验收

- [x] 大字段文件化+紧凑摘要+checksum 留证；一律文件化无阈值分支。
- [x] 幂等重提（同 run 配置重建）不炸不双写；文件产物 checksum 留证
  （service 级重放测试）。
- [x] 单测：metadata 体积与行数解耦（100k 行摘要 <10KB+空行/篡改/
  roundtrip/legacy 兼容）；ETF 小池路径不回归（两既有测试改造后绿）。
- [x] #766 真跑越过证据持久化（2026-11-15 `c31d590a…`：metadata 2.87MB、
  participation 18,268,750 行 parquet 落盘，~51 分钟冻结）；阻断推进到构建
  期停牌估值门 `09:30-09:30` 编码=**local-040**（local-035 查询面仍为
  独立预期阻断，不挡回测本身）。

## 验证记录

- application 全量单测 4,766/4,766 绿（两轮）+ golden 回放集成绿；
  apps/backend registry 246 绿；importlinter 43 contracts kept；
  basedpyright 全部触碰文件 0 错误；pre-commit 全钩绿（三次提交）。
- 已知无关 flake：`test_memory_watermark_guard_fails_closed_with_progress`
  在满载 xdist 下偶发（RSS 时序型，单跑稳定绿，与本票无关）。
