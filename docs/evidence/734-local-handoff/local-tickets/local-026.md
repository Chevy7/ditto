# 本地票 local-026：lineage ranged 窗批量解析 + 冻结网格下界 cap（dividend 冻结 407x 提速）

状态：已实施（2026-11-14，用户指示「直接改了再跑…其他数据集一起处理」）｜来源：#766 run f0b25801 dividend 冻结 12.8 分/块（61 块线性外推 ~13h）的采样取证｜优先级：高（#766 端到端的第一剩余阻断）

## 根因（sample 实证 + A/B 复现）

1. **ranged 窗逐个全帧重写**（`_apply_ranged` 循环）：设计假设「multi-date windows 少数迭代」，
   dividend 补证后 5,900/5,916 快照窗全是逐成员长窗（ranged）→ O(窗×行) = 5,900 次 × ~2M 行
   逐窗重写。sample 热点栈：`run_exprs_seq → TernaryExpr → Series.zip_with` 走 Struct/String
   列慢路径（逐行 BinaryView memmove）——`_rewrite_lineage` 的 struct 三元是放大器。
   行情类快照全是按日 exact 窗（join 快路径）→ 35 秒/块，同预算下 22 倍差距来自窗形态+列类型。
2. **网格下界被补证 epoch 拉回 1970**：`start=None` 时网格取 `min(request_start)`，
   local-013 唯一窗 epoch（1970-01-02 起）把日期轴拉到 20,772 天（vs 覆盖门下界 1990-12-01
   起 13,128 天）→ 块数 61 vs 38，~34% 格子早于任何成员上市、不产生 payload 行，纯烧。

## 修复（输出逐位不变）

- `_apply_ranged_batch`：ranged 窗按原循环序（`_freshness_key` 升序）排名 → equi-join 到类
  行键 + 日期区间过滤 → 每行取最大 rank（=逐窗循环收敛点）→ 整帧一次重写。语义保持：
  同类内最新鲜者胜、ticker 类恒压 wildcard 类（调用序）、未覆盖行保持 null lineage。
- `_rewrite_lineage`：struct 三元 → 三列独立 when/then（向量化，消逐行 string zip）。
- 横向审计更正：财务两表（income/balance）**不走**格子 lineage（`_merge_financial_payloads`
  按披露键归并，早退）——本修受益面=dividend/etf_dividend 冻结 + 活车道 bars attach
  （`_catalog_windows` 同走 `_resolve_snapshot_windows`）。

### 对抗轴记录（2026-11-14，已批修）

- **F1（error，已回退）**：初版含「网格下界 cap 到 coverage_start」，对抗轴实证其非普适
  ——真实目录 79 只标的存在早于自身上市日的 dividend knowledge_date（300305.SZ：
  knowledge 2012-03-07 < 上市 2012-03-29，payload 已核实），晚上市池的 cap 会把留存行
  静默丢掉（旧网格=冻结后 fail-closed）。裁决：**回退 cap**——epoch 废格在 407x 面前
  已无关紧要（61 块×秒级 ≈ 2.5 分），删除优于修补。
- **F2（info，留档）**：批量等价依赖 `_freshness_key` 元组序 ≡ `_freshness` 字符串序，
  isoformat 前缀对（naive vs 微秒）下会翻转；当前不可达（ProviderSnapshot 拒 naive
  datetime；3000 次随机差分 0 分歧），属 main 既有潜伏缺口，非本 diff 引入。防线=
  `source_snapshot.py` 的 aware 校验；若未来放宽需同步归一化 UTC。
- 其余 5 类探测干净（polars group_by().last() 语义/空胜者处理/总量仅入日志与 RSS 守卫/
  重写列序名 dtype 等价/类间调用序保持），67 项相关单测绿。

## 验证

- **真实根 A/B**（5,916 快照 5,900 ranged × 1.26M 行网格）：old 671.6s → new 1.6s，
  **407x，输出 identical**。
- 单测：lineage 语义 4/4（新增批量专项：多交叠长窗类内最新者胜+未覆盖 null）、
  bit-for-bit chunking、frozen_history provider + builders 全目录 283/283 绿；
  cap 回退后 67 项相关单测复跑全绿。
- 生产投影：dividend lineage 61 块×12.8 分（~13h）→ 61 块×秒级（~2-3 分钟）。

## 验收

- [x] A/B 逐位一致 + 407x。
- [x] 全部受影响单测绿（含 bit-for-bit 不变量）。
- [ ] #766 沿原配置重跑通过 dividend 段（合并后执行）。
