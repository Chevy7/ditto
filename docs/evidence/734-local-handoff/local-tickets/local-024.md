# 本地票 local-024：namechange 窗口拉取静默丢 NULL-ann_date 行（#1858）

> 2026-11-17 归整：完成的是调用盘点和 tripwire，并未修复迟补旧公告/NULL 公告缺口；[local-050](local-050.md) 阶段 1 必须继承覆盖限制，不能由 release 完成状态认证缺失证据。

状态：调查与防误用说明完成关闭、覆盖限制保留（2026-11-15，分支 local-023-024-field-gaps；盘点推翻票面「当前无窗口」前提，维持窗口+tripwire 注释，不改拉取形态）｜来源：local-013 接口横向审计语义风险（2026-11-14，docs/data/tushare-interface-field-audit-2026-11-14.md）｜优先级：低

## What to build

社区 [waditu/tushare#1858](https://github.com/waditu/tushare/issues/1858)（开放无回复）：namechange 的 `start_date`/`end_date` 输入参数实际按 **ann_date** 过滤（非 start/end 生效区间），且带窗口参数时 **ann_date 为 NULL 的行被静默丢弃**——早期 ST 记录（无公告日锚）会在窗口化拉取中无声截断。我们的 fetch_st_history/fetch_name_history 透传窗口参数，继承该语义。

修复方向：核对现有调用路径是否全部无窗口（当前全市场全历史；若属实则本票降为「窗口化即触发」的 tripwire 注释+适配器文档）；若存在窗口调用，改为全量拉取+客户端按生效区间过滤。

## 盘点结论（2026-11-15）

票面「当前调用形态=全市场全历史无窗口」**不成立**——活车道即带窗口：

1. **活车道（每日增量）**：`_history_fetch`（dataset_registry.py）对 name_history/st_history 以 45 交易日回看窗口单页拉取（全量多页翻页经代理确定性损坏，2026-10-27 实测后定型）。窗口服务端按 ann_date 过滤——与「新公告增量」的知识流写入意图（写入行=生效时间+可知时间+来源）**语义一致**，无需改为全量拉取。
2. **历史回补**：同 `_history_request_bounds` 窗口界；真实根覆盖 2013-01 起与声明覆盖界一致。
3. **残余缺口（留档）**：源迟补且 ann_date 早于 45 日窗的行永远不入库；NULL-ann_date 早期记录（2013 前无公告日锚）经任何窗口调用均不可得——均在 2013+ 声明覆盖界外或极低频，接受，不另立票；若未来窗口化消费生效区间语义，必须客户端过滤，不得依赖服务端窗口参数。

## Acceptance criteria

- [x] 盘点 namechange 全部调用路径的窗口使用；结论与依据留档（见上）。
- [x] 适配器注释/文档标注 #1858 语义陷阱（fetch_st_history/fetch_name_history tripwire 注释 + `_history_fetch` docstring 残余缺口）。
