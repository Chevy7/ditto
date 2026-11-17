# 本地票 local-028：601939 实施公告日双版本行语义（引擎裁决已完成）

> 2026-11-17 归整：保留完成；源方答复是重新核对的触发条件，不再是关闭前提。已有裁决成为 [local-050](local-050.md) 版本化规则输入，本轮未查询外部 issue 状态。

状态：已实施（2026-11-15，引擎侧裁决「同事件公告时间戳选晚」落地；截至原记录源方 issue 1957 未回复）｜来源：local-013 全池补证实测（2026-11-14）｜优先级：低-中

> 票号说明：本票在并行会话原编号 local-025（提交 32392b4e2），合并时因 main 上
> 025 已被类型门票占用而改号 028，内容未动。

## What to build

601939.SH 2008 年分红（ann_date=20081025，ex_date=20081117）源端返回两行：金额/进度/期别/登记除权派息日**全同**，仅 `imp_ann_date`（实施公告日）双版本（20081025 vs 20081111，base_date 随行联动但不在我们请求集）——同一事件的两次实施公告双行。`implementation_date` 是消费端 facts 列：补证按公告时间戳族入 DQ 键（local-013）放行留存后，两行进冻结帧在 `implemented_cash_dividends` 的「conflicting dividend revisions」检查处 fail-closed——**#766 的 dividend 阶段将从覆盖缺证推进到本冲突事实行**。

这是 waditu/tushare issue 1957 询证的 hard 情形（同键非主键字段不同、无标记列可判权威行），语义归源方裁定，不自行裁决合并/选版。恢复路径：源方明确双公告语义（如后者为更正版）后，或在引擎侧立「同事件公告时间戳选晚」的明确裁决票后，重采/重放该成员。

## 裁决与实施（2026-11-15）

用户裁定走引擎侧裁决：「同事件公告时间戳选晚」——经济事实全同、仅实施公告日
不同的行是同一事件的公告修订变体，晚者=更正后的实施公告（601939 形态与全池
ann<imp<ex 模式一致：2008-10-25 行 imp=ann 是源端誊抄伪值，2008-11-11 才是
真实实施公告）。经济事实（金额/比率/登记除权派息日）差异仍 fail-closed。

实现（`ditto_data/services/cash_dividends.py::implemented_cash_dividends`）：
冲突检查与坍缩键排除 `implementation_date`（经济事实键），坍缩按
implementation_date 降序取首行——选晚；同 imp 的孪生行按 source_snapshot_id
升序取最早快照（保持既有孪生行为）。

## 验证

- 单测：`test_imp_announcement_revision_variants_select_later_timestamp`
  （601939 形态选晚 + 金额差异仍 fail-closed）。
- 真实 payload 重放（`provider_payloads/tushare/dividend/4ddfb09f*.parquet`，
  601939 全历史 41 行实施）：旧行为恰在 ex=2008-11-17 触发冲突；新行为 22 事件
  全通过，2008-11-17 事件保留 implementation_date=2008-11-11。
- 全池横扫（按冻结 lineage 语义重建：ticker 域窗优先、最新观察者胜）：
  **2,618 组**公告时间戳变体被本语义放行（不止 601939）；证据
  `docs/evidence/research-2014-766-768/local-028-pool-sweep-*.csv`。
- 横扫同时发现 #766 后续两族阻断（非本票范围，已立 local-030）：
  null≡0.0 事实孪生（~1.1k 组，先在 unknown gross/ratio 门失败）与
  53 组真经济冲突。

## 三轴 review（2026-11-15）

- **Standards/Spec 轴**：无硬违规；两修——#766 阻断台账（research-2014-766-768
  README+real-runs.json）从「local-028 等源方」更新到「已收官、现行阻断=local-030」；
  同 imp 孪生行最早快照存活补断言。
- **对抗轴**（fresh subagent）：无新缺陷；关键结构性验证=选晚的 imp 不可能越过
  冻结端点（窗口过滤 record<=end + Distribution announcement<record 不变量，
  对抗形态 imp>record/ex/pay 全部等响亮失败）；钉门序一条——null 实施公告日
  变体行先落 null 门（descending 排序 null 在前，本门是其不进坍缩的前提），
  已补回归测试。留档预存项（非本 diff）：完全平局孪生行存活者依输入序
  （旧行为同）；`dividend_per_share`（净额）不在坍缩键。

## Acceptance criteria

- [x] 引擎裁决落定后实现选版（含 601939 重放验证），#766 越过本行。
- 后续触发项：若源方确认双行为缺陷并修复，核对该成员的新观察（截至原记录未回复，
      issue 1957 保持 open；引擎语义已覆盖，此项转为源端修复后的核对项）。
