# local-170 · `manifests/Q6.json` 校验失败（3 条过期），没有消费者所以没人发现

- 标签：`ready-for-agent`
- 状态：2026-12-10 做 [local-149](local-149.md)（随 [local-167](local-167.md)）时顺带发现，没动。等 local-167 合并后再重建：它引用的 Q4 清单在 local-167 的分支上刚变过（`manifest_hash` 变为 `60f18174…`），现在重建的话合并后又过期
- 负责人：未认领
- 父票：无
- 关联：[local-149](local-149.md)、[local-167](local-167.md)、`apps/backend/src/ditto_apps/operations/evidence_manifest.py`
- Blocked by：local-167 合并
- 创建：2026-12-10 · 更新：2026-12-10
- GitHub 同步：未同步；URL：无

## 现象

`docs/evidence/personal-workstation/manifests/Q6.json` 用仓库自己的 `verify_gate_manifest`（`apps/backend/src/ditto_apps/operations/evidence_manifest.py:91`）校验失败，3 条记录过期：Q4 清单、`ops/release-candidate-20260902.json`、release-preflight 的证据。Q0 至 Q5 都能通过。

在 local-167 的分支改动之前就是这个状态（实现者核对过），与 local-149 重放五日预验收证据无关。

## 为什么一直没人发现

`verify_gate_manifest` 只有单元测试在临时目录里调用（`apps/backend/tests/unit/operations/test_evidence_manifest_unit.py:25`、`:45`），没有任何流程校验仓库里已提交的清单。CI、本地阶梯都不跑它。

## 要做的

1. local-167 合并后，用 `build_gate_manifest` 重建 `Q6.json`，`verify_gate_manifest` 通过。
2. 要不要让已提交的清单进某道门（例如一条读仓库根的用例），由维护者定；不加的话下次过期还是没人发现。

## 验收

- 对仓库里的 `manifests/Q6.json` 调 `verify_gate_manifest` 通过。
- 第 2 条有结论并记在本票。
