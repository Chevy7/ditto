# Tushare 接口坑清单（实测+社区对证）

维护方式：每张票触碰 Tushare 行为后回填；**窗口/数据面/门语义变更后先跑
`query market preflight` 三轴复扫**（local-044）。社区对证记录于各项
「印证」栏；链接表在文末。票号指向 `docs/evidence/734-local-handoff/
local-tickets/` 或 GitHub issue。

## 1. 官方契约空白区（无词表/无包含承诺）

### 1.1 `suspend_timing` 无官方词表（local-040）

- 实测：空=全天停牌语义占 99.86%；变体族开放——`09:30-09:30`（开盘即
  停）、BSE 无前导零 `9:32-9:42`、自矛盾值 `13:00-9:30`。
- 印证：[官方 doc_id=214](https://tushare.pro/document/2?doc_id=214) 仅
  「日内停牌才有值，否则空」；
  [issue #1932](https://github.com/waditu/tushare/issues/1932) 确认
  suspend_d 空响应与覆盖边界模糊；社区对 `09:30-09:30`=全天停牌有共识。
- 处置：**事实归一化**——`suspended ∧ 当日无 bar` 一律按全天停牌估值
  （local-040），枚举白名单被否决。社区建议与 `suspend_type`(S/R) 交叉
  可作未来加固项（我们未启用）。

### 1.2 `daily(t) 的票 ⊆ bak_basic(t) 的票` 无任何承诺（local-043 第七层）

- 实测：bak_basic 是「快照生成时登记的票」非「当日有成交的票」——
  ①BSE 渐进收录（尾段连续覆盖起点散布 2023-05..2026-10）；②临退市票
  被清/漏录（2025-06-18 六只簇）；③2016-01 起才存在（适配器有
  `_BAK_BASIC_HISTORY_START` 回退，但只按**日整体**兜底不按票）。
- 印证：无官方承诺文档；第三方数据商普遍显式声明「不承诺完整覆盖北交
  所」。
- 处置：引擎侧 `有 bar⇒非停牌` 合成（声明清单限定作用域，票 local-043
  裁决 A）+ 跨数据集逐日宇宙对齐对账（local-044 三轴）。候选根治=源端
  按票兜底（当日有成交但不在 bak_basic 宇宙的票从 daily 成交宇宙补入）。

## 2. 键与身份类

### 2.1 迁码后各接口 relabel 不对称（local-043 C2）

- 实测：`daily` 历史被 relabel 成**现码**；`bak_basic`/`stk_limit` 按日
  回**当时码**，部分日子连旧码都不给。已归一四对：
  001914←000043（2019-12-16）、001872←000022（2018-12-25）、
  601360←601313（2018-02-28）、302132←300114（2025-02-17，中航电测
  更名**非成飞集成**——外部核验推翻过一次假设）。
- 印证：[issue #918](https://github.com/waditu/tushare/issues/918) 的
  标准案例**就是 001872←000022**（与实测同款）；官方入口=
  [`namechange`](https://tushare.pro/document/2?doc_id=100)（可系统性
  生成别名映射，候选工具化）；社区提醒 `adj_factor` 同样需新旧码分段
  获取再拼接。
- 处置：`instrument_mapping` 别名窗归一（effective_from/to 不重叠，
  PIT 消费者不受扰）+ 冻结 scope 别名 + 同日双码去重（偏好 primary
  现码，对抗轴 F2）。

### 2.2 NEEQ/精选层史被现码重标（local-043 第六层）

- 实测：BSE 票的 pre-BSE 行（新三板/精选层时代）出现在 `daily` 历史
  里（现码键），但 status/limits 在任何按日接口都无此史。
- 处置：joined 检查按 roster `list_date` 作 per-instrument 下界 + BJ
  标的钳到北交所开市日 2021-11-15（精选层史不要求交易所执行事实）。

## 3. 空响应与限流类

### 3.1 空 ≠ 无数据

- 实测：2026-10-10 vintage 对 2016-01..07 整段抓空并被登记 SUCCESS+
  零行快照（后续重拉源端有数据=当时为抓取异常非源空）。
- 印证：[官方 FAQ doc_id=122](https://tushare.pro/document/1?doc_id=122)
  ——**积分不足可能返回空数据而非报错**；限流超频偶发 timeout/空。
- 处置：体系侧立票——空窗快照不得登记为完成覆盖（`--force` 通道是绕
  法）；瞬时 FETCH_ERROR 重跑即愈（#623 分类闭环对「失败」有效，对
  「成功登记但空」无效——补偿设计视野不含后者）。

### 3.2 频次/配额

- 实测：15000 分档位已用满（痛点全在源端）；vip 9000 硬顶；边界确定
  性重复换几何重试（#196）；MinIntervalThrottle 唯一实现（#503）。
- 社区共识：积分≥5000 基本无限制；盘后工具**不是实时接口**（我们不做
  实时 ✓）。

## 4. 字段语义类（实测踩过）

| 坑 | 处置/常查点 |
| --- | --- |
| `index_valuation` 单位=万元非元（doc_id=128） | #658 批次 4c 已纠偏 |
| dividend 占位行/同公告 gross-net 拆分/重整族/多笔同登记日 | local-027/030/033 裁决清单机制 |
| `hk_hold` 多持有者行撞 unique DQ | #626（季度日重放 drift 批次 2 根修） |
| 主板无涨跌幅门控=2023-04-10 起 | 常查点（#517 线） |
| `forecast` 2024-01-31 代理翻页损坏 | #629 留档（源端关闭） |
| 三申万指数 `index_daily` 间歇断供 | #630（代理断供自愈） |

## 5. 社区已知、我们未踩（预防清单）

| 坑 | 我们的状态 |
| --- | --- |
| `pre_close` 是**复权口径昨收**（除权日≠昨 close，=前日 close_qfq） | **已核对不踩**：估值锚用前日 `close`（join_asof），不消费 payload `pre_close`（本地复核 2026-11-16） |
| 复权随 `end_date` 动态基准（与行情软件口径不同） | 不踩：引擎用 `adj_factor` 自行调整，不用 tushare 复权接口 |
| 市值类字段单位=万元（`total_mv`/`circ_mv` 等） | 使用前查单位；已踩过 index_valuation 同族（见上） |
| 通用行情 `ts_code` 多值输入产生重复记录（doc_id=109） | 我们按单码/按日调用，不传多值 ✓ |
| 权限不足返回空而非报错 | 见 §3.1；新增接口先验权限再批量 |

## 6. 对账与工具挂钩

- **跨数据集逐日宇宙对齐**：`query market preflight -s -e
  [--trading-from]`（unknown_status/invalid_limits/no_anchor 三轴+
  第七层 synthesized 单列；输入帧空=响亮失败）——窗口/数据面/门语义
  变更后先全轴复扫再上真跑（docs/engineering/testing.md 常查点）；
  候选升级为 EOD 常驻对账项（注意全窗 ~20 分钟的扫描成本需降采样）。
- 覆盖合同（docs/data/coverage-contract.md）是「窗×数据集」行数级
  统计——**看不见散格**（一天差 0.2% 行数），三轴工具补的就是这个
  粒度盲区。

## 来源

- [suspend_d 官方文档（doc_id=214）](https://tushare.pro/document/2?doc_id=214)
- [tusharepro 使用注意事项（issue #918，迁码标准案例）](https://github.com/waditu/tushare/issues/918)
- [suspend_d 空响应/覆盖边界（issue #1932）](https://github.com/waditu/tushare/issues/1932)
- [namechange 官方文档（doc_id=100）](https://tushare.pro/document/2?doc_id=100)
- [官方常见问题（doc_id=122）](https://tushare.pro/document/1?doc_id=122)
- [积分与频次权限（doc_id=290）](https://tushare.pro/document/1?doc_id=290)
- [A股复权行情（doc_id=146，动态复权基准）](https://tushare.pro/document/2?doc_id=146)
- [每日指标（doc_id=32，市值万元）](https://tushare.pro/document/2?doc_id=32)
