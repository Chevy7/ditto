# 本地票 local-004：已更正原事件的再冲正 UI 入口

状态：待立票｜来源：#773 留档｜优先级：低

## What to build

服务端允许对「已更正」的原事件继续冲正（kill chain：correct → reverse corrected original），但 Manual 工作面无该 UI 入口。补入口并配守卫（理由必填、链路可视），或裁定服务端收紧禁止 kill chain 并补测试。

## Acceptance criteria

- [ ] 裁决二选一落档：UI 入口（含理由/链可视/影响预览，沿 #773 词汇）或服务端收紧+测试。
- [ ] 冲正幂等语义与 #770/#773 草稿绑定模式一致，不双记。
