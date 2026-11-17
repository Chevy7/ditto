# 本地票 local-027：dividend「实施」缺除息日两类处理——占位行剔除（已修）+ 缺 ex 行裁决清单（已实施）

状态：**已实施**（引擎批 2026-11-15 凌晨；数据批 2026-11-15，用户裁决「按你建议推进」）｜来源：#766 run bfbb6b62 全池首跑至 `implemented dividend lacks ex date` 门｜优先级：高（#766 现第一阻断移交 local-029）

## 发现（103,155 笔「实施」行中 93 笔缺 ex_dividend_date，两类）

1. **纯空占位 37 笔**：仅 ticker+div_proc='实施'+knowledge_date，其余事实字段全空、
   dividend_per_share=0.0——源端占位噪声，无任何会计主张。
2. **带事实缺 ex 56 笔**（引擎视角=最新全史 payload 行；DB 端 60=56+4 笔仅存旧季度
   快照的 002192 稀疏变体，lineage 择新后不进冻结帧）。

## 引擎批（已实施）

`implemented_cash_dividends` 在「实施」过滤后、ex 门之前剔除**事实字段全空**的占位行
（`_fact_free_stubs`：14 个事实列任一非空或 dividend_per_share>0 即构成主张）。
语义收紧而非放宽：带任何事实字段却缺 ex 的行**仍然 fail-closed**。单测钉住三分支
（占位剔除/混入正常行照常选出/送转缺 ex 仍炸）。

## 数据批（已实施 2026-11-15）——裁决推翻原「一律回填」假设

56 行去重 49 事件，三源交叉定性（adj_factor 跳变窗口扫描 × 新浪分红配股表逐票抓取
44 张 × 实施日/上市日不可能性检验；对照验证：002192 2023-2025 真实除息的因子跳变
精确落健康 ex 日，管线无误）：

- **仅 3 事件真除权，回填 ex**：000403（adj 2013-02-08 跳变 ×1.5998≈1+0.6 精确命中）、
  600602（新浪：1992-03-09）、600626（新浪：1998-08-13）。
- **46 事件=非持有人分配，不回填而剔除**：重整/定向转增（转增股清偿债权人/引进
  战投，老股东不获股、无除权日——川化 80/47、重庆钢铁、盐湖、众泰、坚瑞、沈阳机床、
  长航凤凰等，adj 全程平坦）；源端误标（000935/600537/600145 新浪同年「不分配」）；
  未实施（002192×3 事件 2017-2019 因子平坦+年报不分配）；不可能事件（600238 实施
  日早于上市日）；纯日期噪声（000557）。**源端 ex NULL 是正确的，引擎把它们当
  持有人分配才是模型错位**。
- 带事实缺 ex 行大量为「双变体并存」形态（000972 实测）：同键带 ex 孪生行是权威
  事件行，排除裁决只剔缺 ex 噪声变体。

### 载体（ADR 0017 条款模式延伸）

`DataSourceSettings.dividend_distribution_rulings`（`DividendDistributionRuling`：
source_ticker/announcement_date/record_date/ex_date/basis）→ 冻结侧
`apply_dividend_distribution_rulings` 在 `freeze_cash_dividends` 物化后、fail-closed
门前逐行应用（回填异值冲突/重复锚响亮失败；payload 原始证据不动）。**匹配锚
语义：record_date 非空的裁决按 (ticker, record_date) 优先命中，record 缺失的行
退 (ticker, effective_from) 公告锚（49 条=45 record 锚+4 公告锚）；裁决知识锚=
公告内容（record/ex 关系公告时点即确定）**。清单落 `config/development/
data_source.env`（#766 车道；production env 数据根不同源暂不携带）。单测钉：
回填/剔除/未裁决 fail-closed 三分支、公告锚兜底、回填异值冲突、双变体孪生行
保留、重复锚拒绝。

### 验收（真实数据预检）

按 lineage newest-wins 近似重建引擎视角帧（每 ticker 最新含其实施行的 dividend
payload，849 实施行）×49 裁决 → 56 缺 ex 行全数清偿，`implemented_cash_dividends`
ex 门通过；下一道门按预期前移：`share accounting requires listing and issuer tax
evidence`（→ local-029）。#766 冲线前置从本票移交。

## 对抗轴记录（2026-11-15，两发现已批修）

- **F1（drop 裁决锚粒度）**：同锚两条不同现金主张的事件会被一条排除裁决
  静默吞掉。修法=护栏：同锚 drop 命中行 `gross_dividend_per_share`
  （null≡0.0 归一）distinct>1 即响亮失败。护栏初版按全事实元组判定，
  被真实数据打回两次——同事件双公告行 gross null/0.0 并存（002354 族）
  与公告修订双行 ratio/impl 差异（300116 族）均为无损剔除形态，收窄到
  「现金主张不同」这一不可逆损害面；单测钉合成反例（同锚 0.1/0.05 两笔
  现金事件必须响）与孪生公告（事实一致仅公告日异不误伤）。
- **F2（错误契约）**：绑定器裸 ValueError 逃逸 freeze_cash_dividends 的
  AppBuilderError 契约——调用挪入门转换 try。
- 20 类探针其余全净（幂等/原子性/时序/身份/Kleene null/spill 接线/DI
  两侧容器解析），rdjson 两行随审查报告落档。

## 更正记录

调查早期据 DB 表得出「2014+ 送转覆盖断崖（实施行无比率）」系 **DB 列假象**：
transform 填充的 `stock_dividend_ratio` 在 payload 有值、DB 表列空。引擎（payload
视角）一直可见比率，无覆盖缺口。

## 关联

### 2026-11-17 local-050 个案更正

000972 的“有ex孪生即权威事件”判断被公司管理人2013-009/011公告推翻：新增股份用于偿债和重组方受让，不向原持有人分配，且明确不除权。追加既有金额裁决 `(000972.SZ, 2013-02-25, keep=[])`；本票NULL-ex裁决和通用孪生保护不变。逐行留存证据、公告链接和校验值见[复核记录](../../local-050-baseline/000972-2013-reorganization.md)。这项更正不代表local-050完整构建已通过。

- 门的位置：`cash_dividends.py implemented_cash_dividends`（#767 期设计，全池首跑暴露）
- 后继：local-029（送转税务证据门，#766 新首阻断）、local-028（601939 源方裁定）
