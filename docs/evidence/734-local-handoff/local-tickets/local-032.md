# 本地票 local-032：lineage 批量等价 freshness 排序的 naive-datetime 潜伏缺口

状态：**已裁决关闭**（2026-11-15 用户裁定：已知不可达风险留档——ProviderSnapshot aware 校验在位+local-026 交付时 3,000 次随机差分 0 分歧；校验放宽或新生产方绕过校验时按票内归一化方案重开）｜来源：local-026 对抗轴 F2 留档（2026-11-15）｜优先级：低

## 发现

local-026 的 `_apply_ranged_batch` 批量等价依赖 `_freshness_key` 元组序 ≡
`_freshness` 字符串序。`isoformat` 前缀对（naive vs 微秒）下会翻转：

- naive `2026-01-01T00:00:00` 与 aware/微秒形态在同一比较域内字符串序与
  元组序（datetime 语义）可能不一致。

**当前不可达**：`source_snapshot.py` 的 ProviderSnapshot 拒 naive datetime
（防线存在）；local-026 交付时 3,000 次随机差分 0 分歧。属 main 既有潜伏
缺口，非 local-026 引入。

## 触发条件（何时实施）

防线放宽即触发：任何改动使 naive datetime 可进入 freshness 比较域（如
放宽 ProviderSnapshot aware 校验、新增不经该校验的 snapshot 生产方）。
届时必须同步归一化 UTC，并补批量 vs 逐行的差分测试。

## 验收

- [ ] 触发条件出现时：排序轴统一（单一归一化实现）+ naive/aware 混合差分测试。
- [ ] 无触发则本票保持 open 不排期（tripwire 性质）。
