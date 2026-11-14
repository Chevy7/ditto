# 本地票 local-024：namechange 窗口拉取静默丢 NULL-ann_date 行（#1858）

状态：待实施（低）｜来源：local-013 接口横向审计语义风险（2026-11-14，docs/data/tushare-interface-field-audit-2026-11-14.md）｜优先级：低（当前调用形态=全市场全历史无窗口，未触发；窗口化拉取即触发）

## What to build

社区 [waditu/tushare#1858](https://github.com/waditu/tushare/issues/1858)（开放无回复）：namechange 的 `start_date`/`end_date` 输入参数实际按 **ann_date** 过滤（非 start/end 生效区间），且带窗口参数时 **ann_date 为 NULL 的行被静默丢弃**——早期 ST 记录（无公告日锚）会在窗口化拉取中无声截断。我们的 fetch_st_history/fetch_name_history 透传窗口参数，继承该语义。

修复方向：核对现有调用路径是否全部无窗口（当前全市场全历史；若属实则本票降为「窗口化即触发」的 tripwire 注释+适配器文档）；若存在窗口调用，改为全量拉取+客户端按生效区间过滤。

## Acceptance criteria

- [ ] 盘点 namechange 全部调用路径的窗口使用；结论与依据留档。
- [ ] 适配器注释/文档标注 #1858 语义陷阱（窗口=ann_date 过滤+NULL 行静默丢弃）。
