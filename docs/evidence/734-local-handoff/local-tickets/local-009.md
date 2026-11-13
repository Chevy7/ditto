# 本地票 local-009：复盘↔计划持久化引用

状态：待立票｜来源：#778 留档｜优先级：低

## What to build

复盘（AccountPeriodReview）→计划的回程当前是 ?fromReview= URL 导航性参数，计划对象不携带 review id（#743 NextDayPlan 域零改动的最小取舍）。若需「从计划回溯来源复盘」的持久链接，NextDayPlan 增可选 source_review_id（canonical 仅非 None 含键，沿 source_judgment_id 先例）。

## Acceptance criteria

- [ ] 裁决：导航性回程是否足够。
- [ ] 若做：NextDayPlan 增 source_review_id（canonical 兼容旧行）；计划面板来源可见；幽灵 review id fail-closed 语义与 #748 幽灵判断同构。
