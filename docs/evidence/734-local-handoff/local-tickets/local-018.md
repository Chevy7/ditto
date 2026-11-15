# 本地票 local-018：来源身份域校验与 DTO pattern 的格式不对称

状态：**已裁决关闭**（2026-11-15 用户裁定：已知不可达风险留档——HTTP 入口被 DTO 422 拦+应用层被幽灵 reader fail-closed，直写 store 调用方不存在、双侧不可达；该负载出现时按票内二选一方案重开）｜来源：local-004/009 交付 correctness 轴留档（2026-11-14）｜优先级：低

## 发现（fingerprint 0f945598c5374dd2）

`NextDayPlan._source_judgment_id`（票 748 先例）与本批镜像的 `_source_review_id`（票 local-009）域校验只查前缀+非空无填充，不查 64 位小写 hex；而 response/request DTO 侧 pattern 全匹配（`^research-judgment:sha256:[0-9a-f]{64}$` / `^account-review:sha256:[0-9a-f]{64}$`）。

HTTP 入口被 DTO 422 拦、应用层被幽灵 reader fail-closed，两侧均不可达；**仅直写 analysis store 的调用方**（无 HTTP/应用层入口，当前不存在）能落一个 `account-review:sha256:zz` 型 id。一旦落库，GET /next-day-plans 列表会在 `NextDayPlanSummaryResponse` pattern 校验炸成 ResponseValidationError→500（非结构化失败）。

## What to build（条件触发）

仅当「直写 store 是真实负载」成立时实施，二选一：

- 域层收紧：两个来源字段的 `_source_*_id` 校验器改为完整格式（前缀+64 hex），与 DTO 同一格式合同；
- 或读取侧结构化失败：store 直写畸形 id 后 GET 列表返回结构化错误而非 500。

## 验收

- [ ] `NextDayPlan(source_judgment_id="research-judgment:sha256:zz")` 在所选方案下行为确定（域层拒绝或读取结构化失败），有回归测试。
- [ ] `source_review_id` 同语义；canonical 旧行兼容不受影响。
