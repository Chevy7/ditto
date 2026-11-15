# 本地票 local-016：折算冻结桶 cycle≥2 最大余数分配（条件触发）

状态：**已裁决关闭**（2026-11-15 用户裁定：已知不可达风险留档——现有声明 settlement_cycle 均 0/1 不可达，错位即 fail-closed tripwire 在位、锁死前响亮失败；出现 cycle≥2 声明时按票内最大余数方案重开）｜来源：local-003 对抗轴 F3 shortcut（brokerage._scale_frozen_shares）｜优先级：低（条件触发）

## What to build

碎份折算日若 T+1 冻结桶跨过折算晨（settlement_cycle ≥ 2 的规则形态），逐桶 floor 与账户 quantity/available 各自 floor 的差额会错位（floor 超可加性只会单向少解锁），份额被永久锁死。当前实现为错位即 fail-closed tripwire（`frozen settlement quantities inconsistent after conversion`），带 shortcut 注释：真实 cycle≥2 声明出现时升级为按账户差额 `(quantity' − available')` 用最大余数法分配各桶（与 account._converted_lots 的 lot 分配同构，并列取更早到期日）。

**触发条件=出现 settlement_cycle ≥ 2 的 etf_reference/规则声明**。届时：

1. `_scale_frozen_shares` 改最大余数分配，保留分配后 Σ桶==差额断言。
2. 回归测试：cycle=2 + 跨折算晨多桶，断言全额 thaw 后 available==quantity（现有 tripwire 测试改判）。

## Acceptance criteria

- [ ] cycle≥2 声明下折算日缩放无锁死份额；分配后 Σ桶==quantity−available 断言成立。
- [ ] 触发前维持 tripwire fail-closed（现有测试不动）。
