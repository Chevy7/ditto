# local-087 · 终审研究⑤消费正确性：回测、评价、导出与 Paper 输入的读侧语义

- 标签：`wayfinder:research`
- 状态：已完成研究，关闭待汇入
- 负责人：zcode-agent
- 父票：local-082（数据侧终审评估地图）
- Blocked by：无
- 创建：2026-11-23 · 更新：2026-11-23
- GitHub 同步：无

## Question

以「机构级方法论 × 个人级资源」为锚全新重评：消费层读侧正确性是否达到顶尖个人量化平台标准？子面：回测读数（三 cutoff/CAS/sizing 双基准，#304 链）、研究数据集构建与导出（analysis 边界、来源绑定、union 精确匹配）、Paper/Manual 输入（paper 成交价 reference_price_field、同版跨除息估值）、策略资格入口闭合（消费入口拒绝缺输入而非静默降级）、DuckDB/Polars 双读核对有效性。各自重打分，给出差距清单与候选可接受缺陷。

### 取证指路

- 修复史：local-035（摘要/分页/重开）、local-074 T1/T2（策略与版本资格入口）、local-079（池外数据/动态池退出/覆盖分母/分页）、local-081（C5 回测接管、E1 报告读回）。
- 严格研究：#709 严格未认证边界；研究导出 manifest/checksum 语义见 agent-context-pack「Research Dataset Boundary」。
- ETF 消费：#767/768 已知阻断与 local-081 B4 补偿后的现状。
- 横向对抗点：是否存在「界面显示可用日期却缺必需输入」「错误成交/公司行为会计」「丢失旧输入身份」类放行底线破口（2026-11-20 复评底线清单可作对抗清单）。
- 允许有界联网：LEAN/Zipline 回测数据接入语义（个位数查询）。

产出：研究报告 + 建议判定 + 差距清单 + 候选可接受缺陷。报告写入 `docs/research/data-final-review-2026-11-23/`。

## 2026-11-23 研究结论

建议判定：**达到（顶尖个人量化平台标准）**——五个子面中回测读数/研究导出/资格入口/DuckDB 双读四项达到，Paper/Manual 基本达到（同版跨除息三方对账按用途挂起）。

- 2026-11-20 复评的消费侧放行底线（末日查询假可用、撤销拖垮列表、界面缺输入静默、CSV 来源重复、快照完成截止、目标日假成功、市场上下文整页不可用）八条在 main `3835e0495` 全部闭合，本轮只读探针 12+17 项测试全过。
- 残余为按用途挂起的旅程签收（E1 待 11-24 晨四段夜链、E3/E6/E7/F1 待真实触发）与覆盖查询冷读性能（转维度⑧），均非读侧语义破口。

报告：[docs/research/data-final-review-2026-11-23/05-consumption-correctness.md](../../../research/data-final-review-2026-11-23/05-consumption-correctness.md)
