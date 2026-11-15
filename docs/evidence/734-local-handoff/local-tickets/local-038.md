# 本地票 local-038：哈希家族盘点调研（只调研不改码）

状态：✅ 已收官（2026-11-15）｜来源：证据链 ROI 裁决 Q9c（docs/research/2026-11-15-evidence-chain-roi-verdict.md §5/§6；机制盘点+契约扫描）｜优先级：低-中

## 事实

- 房内并存 13+ 哈希命名族；语义重叠状况未知，维护税真实存在。
- 四路只读追查完成（运行/参数身份族、产物/证据族、数据面/账本族、manifest_hash 专项），报告=**docs/research/2026-11-15-hash-family-inventory.md**。

## 结论（报告 §1/§7）

- **无大规模冗余**：六条真实独立身份轴（selection input / reproduction_fingerprint / spec_hash / plan_hash / 快照双轴 / 账本审计链），各有独立职责与真校验消费。
- 重叠集中在**别名级 5 组**（selection_input_hash≡input_hash、evidence→integrity→result 三级命名、registry_hash≡node_registry_manifest_hash、comparison 三属性同值、retention 映射）与**工具层平行实现 3 处**（canonical 编解码三套、跨包同构双轴、schema 指纹两套）。
- 重载名风险记档：`content_hash`（两义）、`input_hash`（5+ 实例）、`manifest_hash`（8 族）、`artifact_id`（三种构成模式，「id 即内容地址」非全局不变量）。
- 弱点记档：snapshot_id 抗碰撞受内层 XXH3-128 约束；review packet 读侧工件字节仅经 bundle_hash 间接钉住。

## 收敛裁决

- 别名级重叠**不施工**（改名跨包+动契约，收益仅命名整洁，影响×成本裁定留档即可）。
- canonical 编解码三套**记技术债+触发条件**（出现第四套或跨域互验需求时收敛到 kernel/平台层单一实现）。
- 不另立收敛实施票，本票收官。

## 验收

- [x] 盘点报告落 docs/research（2026-11-15-hash-family-inventory.md），含重叠判定。
- [x] 每族一句语义+判定，无「语义未知」残留项。
- [x] 收敛建议=不施工+技术债记档（触发条件明示），无需另立实施票。
