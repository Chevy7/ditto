# 本地票 local-030：dividend 冲突门残留两族阻断（null-fact 孪生 + 53 真冲突）

> 2026-11-17 归整：依据票内已交付记录纠正滞后的验收勾选，未重新运行产品验证；历史测试结果不代表本轮 HEAD 的新验收。

状态：**已实施合并**（2026-11-15，分支 local-030-dividend-twin-gates：引擎四层+金额裁决通道+24 组裁定清单；#766 离线全池重放 11,034/11,169 组通过，当时残留 8 组冲突+4 组 listing 缺证，后续已由 local-033 收口）｜来源：local-028 全池横扫（2026-11-15）｜优先级：中

## 实施记录（2026-11-15）

探源推翻票面原始两族分类：横扫的「~1.1k null≡0.0 孪生」经 payload 复核
实为**同公告的 gross/net 拆分行**（601966 形态：每次公告成对返回完整行+
净额视图行）；「53 真冲突」中 40 组是「进度=实施但细节全空」的残缺申报、
10 组在 2014 窗口外。按真实形态实施四层门+裁决通道：

1. net 视图行剔除（`_drop_claim_free_rows`）：gross/ratio/日期链全空的
   净额伴随行与孤立声明行（359 组）无可入账主张，统一剔除+log 计数。
2. 纯转增 bonus/cap null≡0.0 归一（1,543 组实测：cap=ratio、listing 齐、
   bonus null=无送股）；分解和校验（bonus+cap≈ratio）守住全缺与矛盾。
3. 纯送转 gross null≡0.0（848 组：ratio>0、gross null=无现金腿）；纯现金
   行 gross 缺失仍 fail-closed。
4. 冲突门重定义（`_reject_retired_variants`）：同公告多笔放行（601966/
   601088 年报+特别同除权日）；多公告重复宣告以最新公告齐现放行（301308/
   002043）；变体缺席最新公告=待裁定冲突 fail-closed（002709/000738）。000738 后经公司公告确认是两笔合并分派，见[2026-11-17 更正](../../local-050-baseline/000738-2013-combined-dividend.md)。公告
   轴=行级 coalesce(knowledge_date, implementation_date)。
5. `DividendAmountRuling` 金额裁决通道：每 keep 变体按公告轴选晚坍缩一行
   （精度对不重复入账）+裁决行豁免撤回判定；builder 全链接线
   （settings→providers_builder→service_factory→freeze_cash_dividends）。

24 组逐事件裁定清单落 `config/development/data_source.env`
（DIVIDEND_AMOUNT_RULINGS）：13 组 adj 除权跳变反推（rel<3%，其中
600025×2/689009/002352 跳变证明**最新公告是错的**——选晚不可通用，
逐事件裁定为唯一安全路径）、7 组精度对（保留实施精确值）、2 组跳变合计
（601318 0.2+1.0/601828 0.034+0.046 分批宣告多笔）、1 组公告合并（601088
0.46+2.51→2.97）、1 组精度+行情异常（003001）。

## 三轴 review（2026-11-15，对抗轴批修后全绿）

对抗轴（correctness-review fresh subagent）8 项发现全处置：F1 裁决锚定
裁剪稳健（end 窗口+帧内 ticker 过滤，历史窗口/子池回测合法）；F2 纯送转
gross 归一变体级精确化（现金腿判定 gross>0——0.0≡null 同为无现金主张，
797 组跨公告 0.0/null 孪生实测修正；同 ratio 现金孪生变体与 pay_date
主张行保持响亮，防现金腿零化/送转比双计）；F3 net-view 剔除逐组留证；
F4 公告轴统一行级 coalesce；F8 删死码；F5 票面 typo 修正+300325 人工
覆盖留档（0.03937=实施精确值，跳变 rel 0.2% 优于证据脚本 pick=0.04 的
1.3%）+002541 epsilon 临界留档。探针确认：门序无 null 掩蔽、_amount_ruled
标记全链存活、config 三 profile 解析安全。24 组裁决值经对抗轴逐组复算
与 env 一致。test-system 全绿（含 main 预存三处欠账顺手清偿：deploy
预期补 margin-published-2155、web fixture 补 market_source、e2e 正则
对齐 local-029 新文案）。

预存项结论（local-028 对抗轴并入项）：
- 完全平局孪生存活序：排序键 (implementation_date desc, source_snapshot_id
  asc) 全序（snapshot_id 唯一），确定性成立，local-028 测试已钉断言；
- 净额不进坍缩键：维持（net 为派生展示值，权威口径=gross；多笔同公告按
  gross 区分保留）。

## 历史残留（后续由 local-033 收口，2014 窗口内）

- 8 组不可定性冲突（跳变异常/现金+送转复合/送转比修订，跳变公式无法唯一定值）：
  600317 2014-06-16、600634 2014-05-19、600188 2023-07-17、000981 2022-02-25、
  603883 2024-06-27、000615 2025-12-29、002323 2022-01-06、603007 2024-12-26
  ——需源方询证（tushare #1957 无回复）或复合跳变公式扩展；
- 4 组 listing 残缺（share_listing_date 缺）；
- 88 组缺实施日期（全在 2014 窗口外，不阻断）。

## What to build

local-028 落地「同事件公告时间戳选晚」后，全池横扫（按冻结 lineage 语义重建：
ticker 域窗优先、最新观察者胜，见 `docs/evidence/research-2014-766-768/
local-028-pool-sweep-*.csv`）发现 #766 dividend 阶段的后续阻断分两族：

1. **null≡0.0 事实孪生（~1.1k 组，983 标的）**：同一事件两次公告行（不同
   knowledge_date），其中一航 `gross_dividend_per_share`（或比率）为 null、
   另一行为 0.0（例：000008.SZ ex 2015-03-13，imp/record 全同）。当前在
   `implemented_cash_dividends` 的「unknown gross dividend / unknown stock
   distribution ratio」null 门先失败。local-027 裁决代码已有「gross 归一
   null≡0.0」先例；null 与 0.0 同为无主张（占位行判定同语义）。裁定方向：
   null≡0.0 归一是否上移到门的冲突/null 检查（同一事件组内归一），或按
   公告时间戳选晚同族处理。
2. **53 组真经济冲突**：同 (ticker, ex) 两条存活行在经济事实（金额/比率/
   登记除权派息日）上真不同（null≡0.0 归一后仍 distinct，见
   `local-028-pool-sweep-econ-conflicts-null-normalized.csv`）。这是
   tushare issue 1957 的原始 hard 情形（cash_div/cash_div_tax 冲突），
   需逐事件裁定（沿 local-027 裁决清单模式）或源方答复。

并入本票实施范围（local-028 对抗轴留档预存项，与族 1 强相关）：

- 完全平局孪生行存活者依输入序（旧行为同）——族 1 归一实施时须给出
  确定性行为或显式维持留档；
- `dividend_per_share`（净额）不在坍缩键——族 1 归一键设计时一并核对
  是否纳入。

## Acceptance criteria

- [x] 族 1 裁决落定并实施（含横扫全量重放验证）。
- [x] 族 2 逐事件裁定清单落 config（或源方答复路径），#766 dividend 阶段
      全池通过或推进到下一真实阻断。
