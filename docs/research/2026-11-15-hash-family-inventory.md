# 哈希家族盘点报告（local-038，2026-11-15）

> 方法：四路只读子代理全仓追查（运行/参数身份族、产物/证据族、数据面/账本族、manifest_hash 专项），每个标识核到定义点、哈希输入口径、生产点、消费点（校验/展示/无）与语义轴。本报告为收敛裁决依据；行号代表 2026-11-15 的 main。
> 关联：local-036（manifest_hash 裁决，前提被本盘点推翻）；证据链 ROI 裁决 Q9c（docs/research/2026-11-15-evidence-chain-roi-verdict.md）。

## 1. 总判

**无大规模冗余**：房内哈希体系由约 6 条真实不同的身份轴支撑，各有独立职责与真校验消费；重叠集中在**别名级**（同值不同名，5 组）与**工具层平行实现**（同语义不同摘要，3 处）。按「影响×成本」裁定（2026-11-15），别名级不值得施工；唯一记为技术债的是 canonical 编解码三套并存。

## 2. 真实独立身份轴（六条）

| 轴 | 代表标识 | 哈希输入口径 | 关键消费 |
|---|---|---|---|
| selection 运行输入 | `input_hash` | as_of/knowledge/publication 三 cutoff + instrument 事实**整包** + spec payload 内嵌 | run_id preimage、血缘展示；去重靠 run_id |
| 研究执行语义 | `reproduction_fingerprint` | context 快照按 content_hash **引用** + plan_hash + 窗口/环境锁 | hard gate、holdout claim 固定比对、回放复现 |
| 策略参数 | `spec_hash` | 纯策略参数（无 cutoff/数据），缺省键不入 preimage（版本钉住） | 存储主键、decode 校验、模板交接反查 |
| launch 计划 | `plan_hash` | matrix/预算/seed/launch_spec 等执行计划参数 | 幂等围栏、两段式确认、重放拒绝 |
| 快照观察 | `snapshot_id` + 值校验和 + schema sidecar | XXH3 值校验和（内容）+ schema 结构（双轴互补） | 读回身份比对、防混叠 fail-closed、幂等追加 |
| 账本/审计链 | `event_hash`/`ledger_hash`/audit 链 | 行内容 canonical + prev_hash 链 | 乐观锁、请求版本比对、tamper-evident 全链重算 |

辅助结论：`bundle_hash` 三族（评审包整包 / attempt 封条 / r3 快照清单）输入口径互不相同，非同语义；`batch_key` 是业务派生键非哈希；账本域 event_id（引用身份）/event_hash（全字段完整性）/idempotency_key（去重）三职责分离，无兼任。

## 3. 硬重叠（同值别名，5 组）

1. `selection_input_hash` ≡ selection `input_hash`——research-case 域的重命名，赋值即复制（`create_research_case.py:93`，测试断言相等）。
2. agent 证据封条三级命名：`evidence_hash`（造 evidence_id 用，preimage 少 evidence_id）→ `integrity_hash`（存储+verify）→ 运行时 `result_hash`（`orchestrator.py:386` 直接复制 integrity_hash 值）。
3. `registry_hash` ≡ `node_registry_manifest_hash`——`_evidence_inputs.py:105-107` 直接取值，`_walk_forward_execution_semantics.py:211` 同值比对。
4. comparison `result_hash` ≡ `artifact_hash` ≡ `ArtifactRecord.content_hash`——`comparison.py:264-289` 三属性同值。
5. retention `content_hash` ≡ DB `payload_hash` 列——`retention.py:95` 纯映射。

## 4. 工具层平行实现（同语义、不同摘要、互不兼容，3 处）

1. **canonical JSON+sha256 编解码三套**：agent `canonical_sha256`（NFC/Decimal 归一，`_canonical.py:27-87`）/ selection `_canonical_hash`（仅排序键，`canonical.py:304-306`）/ analysis `canonical_payload`（json.dumps 紧凑，`persistence.py:140-161`）。同一逻辑内容跨实现摘要不同，不可互换。
2. **跨包同构双轴**：ditto_data（XXH3 值校验和 + schema sidecar）vs ditto_analysis（sha256 字节 content_hash + canonical schema_hash）——同构设计但算法/序列化/包边界均不同，无共享实现。
3. **schema 指纹两套**：ditto_data `schema_fingerprint` 与 ditto_analysis `measure schema_hash` 结构同构（[[name,dtype]] JSON），实现独立。

## 5. 重载名（跨口径同名，读码时的真实风险）

- `content_hash` 最重：canonical JSON（对象身份）/ 文件字节（产物寻址）两义并存，加上前端 `contentHash` 命名投影；
- `input_hash` 名字碰撞 5+ 实例（selection / agent approval input_text / episode objective 裸 sha256 / evals case / technical_analysis）；
- `manifest_hash` 至少 8 族（agent campaign / eval / 研究快照 / 注册表 / 物化 / 数据馈送 / r3 / recovery），多数有真校验者；
- `artifact_id` 三种构成模式（内容寻址式 `{prefix}-{content_hash}` / 谱系派生式含 attempt_created_at / 运行范围标签式 `{run_id}:...`）——「id 即内容地址」**不是全局不变量**（report-evidence/fold-trace 掺谱系字段）。

## 6. 弱点与记档项

- snapshot_id 内容寻址抗碰撞上限受内层 XXH3-128（非加密、空帧常量摘要）约束；agent 侧全 sha256，两族安全水位不一致（记档，不动——值校验和是寻址键非安全边界，schema sidecar 补 dtype 轴）。
- review packet 读侧 artifact 字节不复算，仅经 bundle_hash 间接钉住（发布路径有字节级重算强制 receipt）。
- `trace_hash`/`exposure_hash` 字面不存在——面板显示的是 selection-trace 工件 `content_hash` 复用。

## 7. 收敛裁决

- **别名级重叠（§3）：不施工**。改名跨包+动契约（v1.json 中 content_hash/result_hash/manifest_hash 多处暴露），收益仅命名整洁，按影响×成本裁定留档即可。
- **canonical 编解码三套（§4-1）：记技术债+触发条件**——出现第四套、或出现跨域互验需求时，收敛到 kernel/平台层单一权威实现（仓库哲学：同一规则一个权威实现）；当前三套分属三个包边界，收敛本身是架构级行为。
- **其余不立票**。本报告即 local-038 收官依据。
