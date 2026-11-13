# 本地票 local-009：复盘↔计划持久化引用

状态：**已裁决待实施**（2026-11-13 用户按推荐裁定）｜来源：#778 留档｜优先级：低（可攒批，如与 local-004 同批）

## 裁决（2026-11-13）

**选定**：做 source_review_id（沿 #748 source_judgment_id 先例：canonical 仅非 None 含键，旧行字节身份不变）。

## What to build

NextDayPlan 增可选 source_review_id；计划面板来源可见；幽灵 review id fail-closed 语义与 #748 幽灵判断同构（422 结构化码）。

## Acceptance criteria

- [ ] NextDayPlan 增 source_review_id（canonical 兼容旧行；手工旧行兼容测试守护）。
- [ ] 计划面板从计划回溯来源复盘可见可达。
- [ ] 幽灵 review id 422 fail-closed + 应用层注入 reader 端口（沿 #748 模式）。
