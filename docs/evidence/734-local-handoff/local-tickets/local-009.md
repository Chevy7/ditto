# 本地票 local-009：复盘↔计划持久化引用

> 2026-11-17 归整：依据票内已交付记录纠正滞后的验收勾选，未重新运行产品验证；历史测试结果不代表本轮 HEAD 的新验收。

状态：**已实施**（2026-11-14 本地合并；裁决 2026-11-13 用户按推荐裁定）｜来源：#778 留档｜优先级：低

## 交付记录（2026-11-14）

source_review_id 七层镜像 748 先例（域前缀校验+canonical 仅非 None 含键+存储缺键解码 None+应用 reader 端口注入+DTO pattern+组合根+面板携带与回溯链接）；契约链四步纯加性（v1.json +39）无 approved-breaks；幽灵 review id 422 结构化码 SOURCE_REVIEW_NOT_FOUND 集成测试断言；review 旅程第 6 步成为真链端到端验证。顺修 778 遗留 provider 枚举测试；格式不对称留档立 local-018（条件票）。

## 裁决（2026-11-13）

**选定**：做 source_review_id（沿 #748 source_judgment_id 先例：canonical 仅非 None 含键，旧行字节身份不变）。

## What to build

NextDayPlan 增可选 source_review_id；计划面板来源可见；幽灵 review id fail-closed 语义与 #748 幽灵判断同构（422 结构化码）。

## Acceptance criteria

- [x] NextDayPlan 增 source_review_id（canonical 兼容旧行；手工旧行兼容测试守护）。
- [x] 计划面板从计划回溯来源复盘可见可达。
- [x] 幽灵 review id 422 fail-closed + 应用层注入 reader 端口（沿 #748 模式）。
