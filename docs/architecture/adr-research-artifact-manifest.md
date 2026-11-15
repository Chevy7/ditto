# ADR: Research Artifact Manifest & Index 策略

> 日期：2026-05-18
> 状态：Accepted（2026-05-18 Proposed；2026-11-15 修订——Phase 2 校验事实上已落地，本文与代码现实对齐，见文末修订史）
> 范围：`ditto_analysis.research.artifact_service` + `ditto_analysis.research.catalog_service`

## 背景

当前 `ResearchArtifactService` 提供：
- 产物文件 I/O（parquet/csv/feather/JSON）
- 基于文件 glob 的 artifact 路径解析（`resolve_artifact_relative_path`）
- 基于文件系统 mtime 的元数据读取（`read_source_snapshot_ids`）

缺失的能力：
- **Manifest 验证**：`manifest_hash` 字段存在于 snapshot record 中，但无计算或校验逻辑（2026-11-15 勘误：此陈述已过时——计算与写时/读时校验均已实现，见文末修订史）
- **Index 查询**：无法按 derived_id/version/时间范围 高效查询产物列表
- **Lineage 追溯**：无法从 snapshot 反向追溯其输入产物的完整性

## 决策

### 短期（当前不实现）

不强制引入 manifest 计算或 index 结构。理由：
1. 当前 research snapshot 数量级小（<100），文件 glob 足够
2. manifest_hash 作为 opaque string 已经正确持久化，校验逻辑可在需要时添加
3. 过早产品化研究 artifact 会增加变更阻力

### 中期演进方向

当以下任一条件触发时，应重新评估并实现：

1. **产物数量超过 1000** → 引入 SQLite-backed index
2. **需要跨 snapshot 数据一致性校验** → 实现 manifest hash 计算（SHA-256 of parquet metadata）
3. **需要产物血缘查询** → 在 `ResearchCatalogService` 增加 lineage 表

建议的演进路径：

```
Phase 0 (当前):
  artifact_service = 文件 I/O + glob 解析
  manifest_hash = opaque string

Phase 1 (按需):
  manifest computation = SHA-256(parquet metadata bytes)
  index = SQLite table (artifact_id, derived_id, version, path, hash, created_at)
  catalog_service.query_artifacts(derived_id, version_range)

Phase 2 (可选):
  lineage = input_snapshot_ids → output_snapshot_id DAG
  verification = on-read manifest check
```

### 约束

- `ResearchArtifactService` 不应依赖 `ResearchCatalogService`（保持单向依赖）
- manifest 计算逻辑应独立为 `ManifestComputer` 纯函数模块
- index 查询应通过 Protocol 解耦，支持内存/SQLite/未来外部 catalog

## 不做的事

- 不在 Batch 5 实现 manifest 计算或 index
- 不引入新的数据库表或文件格式
- 不改变现有 `ResearchArtifactService` 公共 API

## 参考

- `packages/analysis/src/ditto_analysis/research/artifact_service.py` — 当前实现
- `packages/analysis/src/ditto_analysis/research/records.py`、`specs.py` — manifest_hash 字段定义
- `packages/analysis/src/ditto_analysis/research/catalog_service.py` — catalog 元数据管理

## 修订史

- 2026-11-15（local-036 裁决，票 `docs/evidence/734-local-handoff/local-tickets/local-036.md`）：原文「无计算或校验逻辑」「opaque string」与代码不符，专项追查证实**零读者前提不成立**。现行代码现实：
  - **计算**：`artifact_service.py` 发布时 sha256(metadata ∪ data_sha256 的 canonical JSON) 写入 `{dir}/metadata.json` 并随 record 落库；
  - **写时自校验**：发布后读回重算，不符抛 `ExperimentIntegrityError("research_snapshot_integrity")`；
  - **读时校验**：`read_verified_snapshot` 三重比对（record/重算/文件）；CLI `research export-dataset` 整记录相等判断；篡改 metadata.json 有语义测试拦截；
  - **r3-live 族同列值逐读校验**：planning preflight / regime API / 执行重建链 `snapshot_manifest_hash_mismatch` fail-closed。
  - 即 Phase 0 的「manifest_hash = opaque string」已被超越，Phase 2 的 on-read 校验事实上落地；「不实现」决策作废，状态改 Accepted。停写字段方案被否决（拆除的是有真实校验消费与 bug 捕获面的链路，且牵动契约必填字段/NOT NULL 列/approved-breaks）。
  - 衍生更正：`domain.py` 已不含该字段定义（改在 records.py/specs.py），参考段同步。
