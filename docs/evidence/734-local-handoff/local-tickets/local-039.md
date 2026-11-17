# 本地票 local-039：R3/R5 一次性验收脚手架退役（条件票）

状态：条件票（#779/#780 收官后触发）｜来源：证据链 ROI 裁决 Q9d（docs/research/2026-11-15-evidence-chain-roi-verdict.md §5/§6；机制盘点）｜优先级：低

2026-11-17 归整：保持条件票。[local-050](local-050.md) 不能替代产品签收或证明零消费者；退役时须同时核对新架构回归是否使用这些驱动，独有保障未被接替就保留。

## 事实

- `apps/backend/src/ditto_apps/registry/live/` r3_* 7 文件 4,722 行 +
  `packages/agent/src/ditto_agent/evals/` r5.1–r5.5 约 3.6k 行，混装两类：
  #734 产品化的一次性验收驱动（acceptance_driver 类）与常驻回归评估器。
- 混装的维护税：一次性脚手架本可退役，却随契约演进持续被改。
- 验收工件已归档 docs/evidence/{r2,r3,r5}/，与代码生命周期无关。

## What to build

#779/#780 收官后：

1. 逐文件分类：一次性验收脚手架 vs 常驻回归（r5.x 倾向保留）vs 仍被
   research API 消费的面（保留）。
2. 一次性脚手架退役：代码删除，证据文件留 docs/evidence 不动。
3. 删除前按 AGENTS.md 规则核对真实消费者与独有保障，零消费者才删；
   有疑虑的落档为「观察」而非删。

## 验收

- [ ] 分类清单落票内（保留/退役/观察三态+依据）。
- [ ] 退役项代码删除且 r5.x 常驻回归全绿不受影响。
- [ ] docs/evidence 归档完好。
