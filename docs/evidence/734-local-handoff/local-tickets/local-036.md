# 本地票 local-036：manifest_hash 留而未用裁决（惰性声明 vs 最小校验）

状态：✅ 已裁决关闭（2026-11-15）｜来源：证据链 ROI 裁决 Q9a（docs/research/2026-11-15-evidence-chain-roi-verdict.md §5/§6；机制盘点发现）｜优先级：低-中

## 事实

- 原前提（仅凭 ADR 文本）：ADR 明记 Proposed 不实现、`manifest_hash` 仅持久化无校验消费者。
- **专项全链追查推翻该前提**（2026-11-15，四路之一）。ADR 圈定的 research artifact manifest 族（`research_dataset_snapshot`/`research_spine_snapshot` 的 `manifest_hash`）实际有完整校验链：
  - 计算：`artifact_service.py` 发布时 sha256(metadata ∪ data_sha256 canonical JSON)；
  - 写时自校验：发布后读回重算，不符抛 `ExperimentIntegrityError("research_snapshot_integrity")`；
  - 读时校验：`read_verified_snapshot` 三重比对；CLI `research export-dataset` 整记录相等判断；篡改 metadata.json 有语义测试拦截；
  - r3-live 族同列值逐读校验：planning preflight / regime API / 执行重建链 `snapshot_manifest_hash_mismatch` fail-closed。
- 另证 `manifest_hash` 全仓至少 8 族，其余族（agent campaign/eval/注册表/物化/数据馈送等）均有校验者。
- 停写影响面=契约必填字段（planning 请求体/regime query+响应）+ NOT NULL 列 + web 生成类型 + 运行时校验链，须走 approved-breaks——与 ROI 裁决「给真实消费者让路」方向相反。

## 裁决（2026-11-15）

票内预授权分支「若有读者改走 B」触发，但 B（实现最小校验）已是既成事实，故裁决为第三态：

- **停写否决**（A 撤回）；**零新代码**；
- ADR `adr-research-artifact-manifest.md` 修订：Proposed→Accepted + 背景勘误 + 修订史（同批提交）；
- ROI 裁决记录 §2.2/§5 Q9a/§6 同步更正（「无留而未用机制」）。

## 验收

- [x] ADR 状态更新，与代码行为一致（Accepted，校验在位的事实落修订史）。
- [x] 「持久化但零读者」结论被推翻并更正（本票+ROI 记录+ADR 三处一致）。
