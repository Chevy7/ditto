# local-205 · P0：Lake v2 主表播种不延续遗留 instrument_id，历史账本持仓被静默错配

- 本地 ID：`local-205`
- 状态：`done`
- 标签：`done`
- 负责人：zcode
- 父票：无（实施 [local-201](local-201.md) S1A-4 时只读核对发现）
- 关联：[local-201](local-201.md) · [ADR 0021](../../../adr/0021-lean-two-tier-data-lake-and-quant-platform-simplification.md)
- Blocked by：无（2026-12-18 已执行，见文末「执行结果」）
- 创建：2026-12-17 · 更新：2026-12-18
- GitHub 同步：无

## Problem Statement

Lake v2 冷启动播种 `instrument_master` 时按资产类别段从 1,000,001 / 2,000,001 / 3,000,001 顺序发号（`packages/data/src/ditto_data/services/lake_v2_runtime.py` 的 `_BootstrapIdAllocator`），只避开 v2 主表内部的冲突，从不参考遗留主表（`metadata.sqlite` 的 `instrument` / `instrument_mapping`）。遗留主表与 v2 主表因此落在同一个号段里却指向不同标的：ADR 0021 之前的所有持久化 `instrument_id`（`trading.sqlite` 事件账本与审计、策略产物、回测运行、自选、研究快照）在 v2 主表下不是查不到，而是**解析成另一只证券**——名称、估值用的行情、可成交性全部错位且没有任何报错。

## Evidence（2026-12-17 实测，全部只读）

- 遗留 `instrument`（`data/metadata/metadata.sqlite`）：29,303 行；`instrument_mapping` 的 `source='tushare'` 有 29,551 行 `ts_code ↔ instrument_id`（如 `1000588 ↔ 600241.SH`）。
- v2 `instrument_master`（`data/state/ditto.sqlite`）：8,268 行，由 2026-12-17 22:38 的 `ditto data bootstrap --start-year 2026 --end-year 2026`（已发布代码 `c2f957582`）播种；`1000001 = 002611.SZ 东方精工`，而遗留表 `1000001 = 000001 平安银行`。
- 两表共有的 8,268 个 id 中，只有 4 个指向同一标的。
- Paper 账本「#196 股票 Paper 首次真实走单」的 9 笔买入共 10 个 `instrument_id`，全部错配：

  | instrument_id | 遗留主表 | v2 主表 |
  |---|---|---|
  | 1000588 | 600241 时代万恒 | 300588.SZ 熙菱信息 |
  | 1001032 | 600825 新华传媒 | 920090.BJ *ST同辉 |
  | 1001563 | 002343 慈文传媒 | 688507.SH 索辰科技 |
  | 1002532 | 601811 新华文轩 | 301317.SZ 鑫磊股份 |
  | 1002589 | 002811 郑中设计 | 600307.SH 酒钢宏兴 |
  | 1003933 | 605058 澳弘电子 | 688051.SH 佳华科技 |
  | 1004130 | 301190 善水科技 | 002034.SZ 旺能环境 |
  | 1004594 | 688175 高凌信息 | 300480.SZ 光力科技 |
  | 1005005 | 688137 近岸蛋白 | 000050.SZ 深天马Ａ |
  | 1005248 | 301560 众捷股份 | 300658.SZ 延江股份 |

- `execution_audit` 的 1,431 个不同 `instrument_id` 在两表中 0 个一致。
- 账本事件体只带 `instrument_id`、不带代码，身份完全依赖主表。
- **尚未造成新写入**：`execution_audit` 最新 `created_at` 为 2026-12-07，事件账本仍是最初的 10 条；播种之后湖里只写了 `index/{daily,futures_basis,valuation,weights}` 与 `reference/industry_member`（22:39–22:45），没有任何按 v2 股票 id 落盘的行情数据。

## 为什么 local-201 票面的描述不成立

local-201 第 4 项把问题写成「未映射至 Lake v2 主表的历史持仓」并计划做「只读遗留主表名称回退」。实测故障不是查不到（404），而是 id 碰撞导致的静默错配；名称回退既不会触发，也修不了估值与成交错位。该半项在裁决前暂缓，不按原描述实施。

## 修法选项

- **A（推荐）播种延续遗留身份**：`_BootstrapIdAllocator` 先按 `ts_code` 查 `instrument_mapping(source='tushare')` 沿用遗留 `instrument_id`，只有遗留表没有的标的才在号段内发新号，且新号从「遗留最大 id」之后起以免日后撞号。已错配的正式库需要重播种主表（清空 `instrument_master` 后重跑 Phase 2）；因湖内尚无依赖 v2 股票 id 的数据，代价只有重写上述 5 个指数/参考文件。
- **B 重映射账本历史**：改写 `trading.sqlite` 里的 `instrument_id`。事件账本是哈希链，改写即破坏可审计性，不建议。
- **C 读侧加一层「账本 id → v2 id」映射**：所有读账本与回放路径都要改，且映射本身依赖错配后的主表，复杂度与风险最高。

业界通行做法是证券主数据的内部 id 一经发布不得复用或改指（FIGI / PermID 等永久标识同理）；A 与之一致。

## 合入前的风险与止血

下一次 Wave 2（2026-12-18 20:15）会触发 EOD 信号与 Paper 自动跟单，届时存量持仓会按错误标的估值并可能产生错误成交。可选止血都需要维护者授权：

1. 暂停 Wave 2 的 Paper 自动跟单直到修复；
2. 清空正式库 `instrument_master`（回到播种前的空转状态，波次全红但不会误动账本），修复合入发布后随全史冷启动重播种；
3. 维持现状，接受一次错配风险。

## Open Decisions（逐项待裁决）

1. 修法：A / B / C。
2. 正式库处置：是否授权清空并重播种 `instrument_master`，以及是否等修复合入发布后再做。
3. 合入前止血：上面 1–3 选哪项。
4. local-201 S1A-4 后半（持仓回退）如何改写或撤回。

## 维护者裁决（2026-12-18）

「没在使用，遗留的可以清空。」不修 `_BootstrapIdAllocator`、不重播种主表、不做 id 连续：遗留 Paper 账本整体清空，v2 主表保持 2026-12-17 播种的原样。

### 裁决前的只读复核（2026-12-18 08:20）

- `trading.sqlite` 里只有一个账户：`stock-paper-live-20261021`（Paper，「#196 股票 Paper 首次真实走单」），账本事件 10 条（1 条期初现金 + 9 笔买入），引用 9 个 `instrument_id`，逐一核对全部错配（与上表一致）。
- 它唯一的 Paper 会话 `stock-paper-live-20261021:s1` 自 2026-10-21 起是 `paused`（变更序列 create → start → pause）；`paper_auto_follow_bindings` 为 0 行。Wave 2 的 `run_paper_auto_follow` 先读绑定，没有绑定直接返回 `auto_follow_disabled`——**上一节「下一次 Wave 2 会触发自动跟单」不成立**，今晚不会按错配 id 下单。实际风险是这条账本在界面上被解析成别的证券，以及日后手工恢复会话。
- 重跑 bootstrap 不会改动已有 id：`_BootstrapIdAllocator` 以现有 `instrument_master` 为种子，按 `ts_code` 沿用、新号从各类别现有最大 id 之后起。遗留清空后号段自洽且稳定。
- v2 生产代码没有读 `metadata.sqlite` 的 `instrument` / `instrument_mapping` 的路径（全仓 SQL 检索零命中）；账本 id 只经 `instrument_master` 解析。
- 用户自写的 v2 数据（`strategy_specs_v3`、自选、观察、日历事件、研究草稿、盲测）都在 `trading.sqlite`，目前均为 0 行；`metadata.sqlite` 里的 `strategy_spec` / `strategy_run` 等是 v1 遗留。

### 处置

1. 清空范围（精确目标）：`account_journal_accounts` / `account_journal_events` 中 `account_id = 'stock-paper-live-20261021'` 的行，以及 `paper_sessions` / `paper_session_mutations` / `paper_executions` / `paper_reconciliations` 中 `session_id = 'stock-paper-live-20261021:s1'` 的行。执行前留一个临时恢复点（`trading.sqlite` 约 70 MB），核对后删除。
2. 时机：PR #69 合并、发布检出切换的停服窗口内，与新版本启动一起完成。
3. 不在本次范围内、留给维护者知情：`execution_audit` 的 138,594 行旧回测盘前决策审计（`trade_date` 2014-02-07 至 2026-12-01，1,431 个遗留 `instrument_id`）与 `backtest_audit_batch` 的 9 行。审计页只显示裸 id、不经主表解析，不会被误标；它们是旧回测的遗留数据，要清的话另行授权。
4. local-201 的 S1A-4 后半（「未映射持仓的名称回退」）撤回：故障从来不是查不到，清空遗留后也没有对象。

### 执行结果（2026-12-18）

- 09:16 停服（`launchctl bootout`，确认 8100 无监听、无进程持有两库），09:17 只读预演，09:18 执行；10:15 随新发布 `2f6b55ece` 启动。
- 工具是一次性脚本（标准库 `sqlite3`，放在仓库忽略的 `.cache/ops/` 下，不入库）：服务在跑、账本被别的进程打开、或账本里不止这一个账户时都拒绝执行；先写恢复副本，再按上面的顺序在一个事务里删除，删掉的行数与预演不一致就回滚。
- 删除：`paper_reconciliations` 1 行、`paper_executions` 10 行、`paper_session_mutations` 3 行、`paper_sessions` 1 行、`account_journal_events` 10 行、`account_journal_accounts` 1 行。这六张表只装过这一个账户，清后整表为 0；`PRAGMA integrity_check` 为 `ok`。
- 恢复副本（`trading.sqlite` 72.5 MB）在新版本启动核对通过后于 10:17 删除。启动后 `GET /api/v1/paper/accounts` 返回空列表。
- 没有动：`execution_audit` 的 138,594 行与 `backtest_audit_batch` 的 9 行（未授权，见上）。

### 追加执行：旧回测审计行（2026-12-18 17:05）

- 维护者 2026-12-18 裁决「清掉，ZCode 实施」，不另留备份：这些行的 `instrument_id` 在现行主档里一个都对不上，已无法解读。
- 执行：避开波次，服务不停；一个事务里先核对（`execution_audit` 共 138,594 行、全部创建于 2026-12-17 之前、之后没有新行；`backtest_audit_batch` 9 行；两表没有外键），再按 `created_at < '2026-12-17'` 删除，删后两表为 0 才提交；随后 `VACUUM`。表保留，回测审计服务仍在用。
- 结果：`trading.sqlite` 从 72,523,776 字节降到 466,944 字节；`PRAGMA integrity_check` 为 `ok`，`user_version` 仍是 4，日志模式仍是 WAL；`/readyz` 200，数据健康里 `trading` 为 `ok (v4)`，core 热备预估降到约 0.6 MB。
