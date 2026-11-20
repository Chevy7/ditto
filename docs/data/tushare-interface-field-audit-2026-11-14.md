# Tushare 接口字段与重复行语义横向审计（2026-11-14，local-013）

11 月 20 日补充核验覆盖字段投影、存储唯一键与 PIT 生成。下表对财务选版和公司行动字段的结论仅描述当时检查到的适配器行为，后续发现同披露锚异值和存储丢行。规范化以新核验中的原始响应、公告和复放为依据。[披露键横查与规范化生成规则](tushare-disclosure-key-audit-2026-11-20.md)

触发：dividend 全历史重采发现「同键行仅分红年度一列分歧」被 DQ unique 误拒；
根因是我们的固定字段集未拉隐藏字段（base_date/base_share 默认不显示），
导致更早判断「字段全同冗余」实为字段缺失的误读（#561 记载疑同源）。
用户指令：**所有接口与库类问题查证官方文档和社区反馈优先，同类问题横向排查**。
方法：枚举源层全部 `client.query` 调用点的 api_name+fields（40+ 接口，
`fields` 恒显式传递、无省略模式；唯一部分列表=daily@stock.py:944 的两列身份
探针，属刻意），逐接口对照 tushare.pro 官方文档全字段表（重点默认显示 N
的隐藏字段与标记位列）+ waditu/tushare GitHub issues 社区反馈。

## 结论总表

| 接口 | 我们未请求的隐藏/标记字段 | 风险 | 判定 |
|---|---|---|---|
| **dividend** | base_date/base_share（隐藏）+ end_date 误判案 | 已修：DQ unique 键补 report_date（本批）；canonical/消费端收敛不双记 | **已修** |
| **fund_div** | net_ex_date/base_unit（官方全 Y 但未请求） | 社区 #1942（开放无回复）：每事件两行仅这两列不同→在我们字段集上塌缩为完全重复行；今日值相同折叠无害，源若让 div_cash 分歧则静默保先见者 | **GAP-risky→立票 local-022** |
| income/balancesheet/cashflow/fina_indicator/forecast/express | —（update_flag、report_type 均已显式请求且 #591 选版语义在位） | 已正确处理同键多版本（#1662 社区案在案） | OK |
| daily | ah_vol/ah_amount（隐藏，盘后固定价格成交） | 值字段非身份列；贸然加入会双计盘后成交 | OK（留置不加） |
| daily_basic | limit_status（隐藏） | 值字段非身份列，无消费者 | OK |
| fund_nav | total_netasset（隐藏） | 值字段；ann_date 修订语义已保留 | OK |
| fund_share | —（fund_type/market 为**官方文档未载**的输出契约） | 契约脆弱性：源可无通知变更；非身份列 | 记录 |
| margin_detail | 文档无默认显示列；name/rqyl/rzche/rqchl/rzrqye 未请求 | 均值字段；SH 2020-09-09 后覆盖缺口（#1431）已有 B1 晨窗补采 | OK |
| pledge_stat | pledge_count/unrest/rest 未请求 | 值字段；#1241 pledge_ratio 口径质量风险在案 | OK |
| index_dailybasic | total_share/float_share/free_share/turnover_rate_f | 值字段 | OK |
| **share_float**（share_buyback 路径 capital_corporate.py:326） | holder_name/share_type（官方已转 Y，两身份列） | 社区 #1130：同日多持有人行 + 仅 ann_date 分歧的修订对；5 列投影下多持有人同数额行塌缩为完全相同、修订对成两事件 | **GAP-risky→立票 local-023**（corporate_actions 组合路径 7 列全请求，无此问题） |
| **namechange** | —（字段全 Y 无隐藏；st_history 站点少 name 属值列） | 社区 #1858（开放）：start/end 输入参数实际按 ann_date 过滤且**静默丢 NULL-ann_date 行**——窗口化全市场拉取会无声截断早期 ST 记录 | **语义风险→立票 local-024**（我们透传窗口参数） |
| rights（配股） | 无官方文档页（sidebar 无此接口；#517 记录代理 50101 端点未知） | 字段集与隐藏列**不可证**；代码已有 50101 降级路径 | 记录（不可证不立票） |
| index_member（capital_index.py） | 官方文档已下线（404）；镜像载代码列为 con_code 而我们请求 ts_code | 疑似字段名错配；该路径**未接线进摄取**（#517 裁决） | 记录（休眠） |
| fund_portfolio | —（8/8 全请求） | 修订由 ann_date 承载（文档样例自证），我们的多公告保留语义正确 | OK |
| fund_daily / daily / adj_factor / fund_adj / stk_limit 等 | 无隐藏身份列 | adj_factor 族「企业行为后原位刷新」无标记列——窗口重同步是既定缓解（#433/#452 先例）；stk_limit 隐藏列（pre_close/asset_type/exchange）与 fut_daily 隐藏列（delv_settle）均属性列非身份列；limit_list_d 18/18 全请求（非交易日查询回上一交易日数据已由 assert_single_trade_date 守卫）；moneyflow/top_list/top_inst/cyq_perf/suspend_d 全列请求；stock_basic 已显式请求所需隐藏列；index_weight 4/4（社区 #1825：历史含日频快照与月度文档语义相悖——as-of 读取语义已覆盖）；hk_hold 7/7 含 code（#626 季末多持有人行靠它区分）；index_member_all 11/11（is_new Y+N 迭代防幸存者偏差） | OK |

## 经验教训（方法论，已入 agent 记忆）

1. **判断「字段全同/重复行」前先显式请求接口全部字段**（含默认不显示列）——
   官方文档 Output Fields 表的 Default Display=N 列是必查项。
2. **官方 FAQ 的解法核对接口适用性**（update_flag 属财务接口；dividend/fund_div 无）。
3. **源方未裁定的重复语义不自行合并**（waditu/tushare#1957 开放中；我们的
   report_date 加键裁决依据=金额/日期/进度全同+canonical/消费端双收敛+社区
   #1957 键定义含 end_date）。
4. 同族社区案索引：#1942（fund_div base_unit/net_ex_date）、#1900（dividend
   茅台同 end_date 双实施行——加键后仍可能出现，DQ fail-closed 兜底）、
   #1662（fina 同期双行，已由 update_flag 选版处理）。

## 证据

- 官方文档：tushare.pro/document/2?doc_id=27/28/32/59/103/110/119/120/121/127/128/199/207
- 社区：github.com/waditu/tushare issues #1130/#1241/#1431/#1662/#1825/#1858/#1891/#1900/#1942/#1954/#1957
- 本地实证：000033/000035/000155 全字段探针（.cache/probe_all_dups.py 形态，
  见合并提交）；dividend 修复=DQ 键补 report_date（ce25387e）。
