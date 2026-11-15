# 本地票 local-034：#766 HISTORICAL_INPUTS 证据 artifact 超 SQLite 字符串上限

状态：待实施·**阻断票**（#766 现行第一阻断——dividend 链已完整通过）｜来源：真跑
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

## What to build

大字段文件化：HISTORICAL_INPUTS（及同族大体量 metadata 的 artifact 类型）
的 roster/membership_intervals/participation 落状态根下文件产物
（parquet/json，写 `file_path` 字段——字段已在但恒空串），metadata 留
紧凑摘要（成员数、窗界、文件身份=路径+checksum）。

需随票核对：
- `strategy_artifact_service.save_artifact` 幂等重放 `_same_artifact_payload`
  语义在文件化后的等价判定（文件身份 vs 内容比较）；
- HISTORICAL_INPUTS metadata 的读取面（UI/回放/审计消费的字段清单），
  摘要不得丢消费字段；
- 文件生命周期（与 run 同寿 or 归档语义）与 atomic_write 唯一 tmp 先例
  （#641）对齐；
- 大小阈值或全量文件化（避免双形态分支——倾向一律文件化+摘要）。

## 验收

- [ ] #766 真跑越过证据持久化，推进到回放或下一真实阻断。
- [ ] 幂等重提（同 run 配置重建）不炸不双写；文件产物 checksum 留证。
- [ ] 单测：>1GB metadata 形态的保存/读取/重放；ETF 小池路径不回归。
