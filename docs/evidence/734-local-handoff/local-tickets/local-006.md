# 本地票 local-006：策略信号建议面板（已实施合并）

状态：**已实施合并 main**（2026-11-14，merge 55f8d0bb0，分支已删）｜来源：#775 留档｜实施量级：大（独立实施票排期）

## 裁决（2026-11-13）

**选定**：信号建议面板（选项 b）。执行形态=策略版本+信号日 → 建议订单列表 → **人工逐笔确认提交**（复用既有 OrderComposer 提交通道与 #774 人工知情语义）。

**明确不做**：全自动受管执行（选项 c，与人工知情语义冲突）；「不做」（选项 a，使策略交接退化为纯标签）。

**复核点**：日用频率确认留 #779 签收时复核（若日用节奏与建议面板不符可回到本票重裁）；真渲染视觉复核并入 #779 签收（见下）。

## What to build

交接会话内的信号建议面板：对 bound 策略版本按信号日回放信号 → 生成建议订单列表（含信号证据身份）→ 用户逐笔确认后走既有模拟订单提交。

## Acceptance criteria

- [x] 建议订单绑定信号证据身份（可回溯策略版本+信号日）。
- [x] 逐笔人工确认提交；不确认不执行；不绕过 #774 人工条件模拟语义与幂等草稿键。
- [x] 无信号日/信号不可回放时诚实空态，不虚构建议。

## 实施记录（2026-11-14）

**交付链**：分支 local-006 四提交（9a6b2262 实现 / b90f41e12 R5 证据随动 / 977e7562 两轴修复 / ffa3d51e 对抗轴修复），merge 55f8d0bb0 落 main。

- 后端：`StrategySignalSuggestionQuery`（会话 → `bound_strategy_paper_version` 解码（与编码同驻 `strategy_paper_contracts`）→ active SIGNAL_PACKAGE 按 signal_date+strategy_version 过滤 → checksum 校验 → intents 投影，卖出先呈现）。路由 `GET /paper/sessions/{id}/signal-suggestions?signal_date=`；无包/no_rebalance/完整性失败/多包冲突四类诚实空态 reason；非 strategy: 会话 409、版本缺失 404、日期非法 422。
- Web：交接会话（strategy: 前缀）渲染信号建议面板；逐笔「确认并填入草稿」→ 既有 OrderComposer 人工条件提交（#774 语义不变）。
- **证据身份穿透**（AC1）：确认的建议以 `signal:${intent_id}` 为草稿键种子，提交后的 order_id/idempotency_key 携带完整信号证据身份（intent_id 内嵌 batch=策略版本+信号日+checksum revision），账本可回溯。

**三轴审查**：
- 两轴（Standards/Spec）：解码器移驻契约模块（编码/解码同一权威）；路由 model_validate；面板会话 key 重挂载+日期不完整诚实提示；证据身份穿透为 Spec 轴发现后的加固。
- 对抗轴三修（全部成立）：F1 parse 拒绝 `rounded_quantity=0`（现金封顶合法意图误报整面板失败）→ 非负整数解析+禁用行呈现；F2 确认草稿跨会话泄漏（S1 种子键提交进 S2 账本冒用血缘）→ prefill 会话切换清空+composer 按会话重挂载；F3 已提交种子键被再确认复用（同键不同载荷撞 409）→ 消费登记后换变体键。各配回归测试。

**验证**：后端 查询 14 + 路由 18 + preflight 16 + handoff 集成 7 + registry 253 全绿；Web workspace 21 全绿（含 0 数量行/会话切换换键/改型再确认换键回归）；check-contract 全绿（契约三处+R5 两份冻结证据随动刷新）。

**视觉门**（2026-11-14 补做，用户指示用 GLM-5.3-Flash）：真链采集——mock 原型模式与 live 工作台互斥（`liveMode = !shouldUsePrototypeMocks()`），改用隔离 state root（`.cache/local-006-visual`）起真后端（8106，`DITTO_GIT_SHA` 须注入全 40 位 sha 否则前端 RELEASE_COHORT_INCOMPATIBLE 阻断）+ fixture 写入已发布策略 v1 与 2026-11-13 信号包（信号日→交易日 D+1 语义：intended_trade_date 必须是信号日下一交易日）+ HTTP 走完整交接链建 bound 会话；前端 5173（CORS 默认放行）。三屏判定：空态桌面 pass / 建议列表桌面 pass（P3 负零）/ **390px 窄视口 fail（P1）**——无空格长 token（capped_by_cash/sizing 值）不可断行撑破视口，数值/指标/证据行横向裁切。修复（d49fcfdb0，ff 落 main）：行容器 min-w-0 + 数值串 break-words + 长 token break-all + 负零归一（-0.0+0）；复验移动端+桌面两屏全过、桌面零回归；余 P3 备注（移动端 intent_id 尾部省略号截断，语义成分均在屏，非阻断）。#779 签收时日用频率复核点保留。
