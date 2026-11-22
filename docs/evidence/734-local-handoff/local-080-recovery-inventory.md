# local-080 恢复点与旧结果复核

2026-11-22 上海时间。正式只读取证覆盖运行中的 API 与 Prefect，恢复演练在实施工作区
独立根执行。正式 API 为 `b7dca1b16e37b71d868c46c5e449502bb9af24c6`，
契约 `v1` SHA-256 `4e9803555d3d67ba7062ef3b52ac02448abafac889458619097b5c447348a682`。
[规格](local-tickets/local-080.md)

## C6 · 可取恢复点

检查了 local-079 正式切换原件、已登记的原备份和恢复目录、当前仓库备份目录、
Ditto 工作区中的配方清单以及本机可见挂载和 Time Machine 本地快照。原 v4
备份及异根副本均已在 14:04:18 删除，先前清单 SHA-256 为
`391a6d8364f2f4c2bd23bcbf94205fcaf6495d726de30ffa8a6d32d0fac0b4b8`。
本次检查查到受管的单库或单表历史副本，未找到覆盖正式切换前七库与证据树约定的
可取替代恢复点。正式根保持运行。持久状态切换的门仍开放，需取得值守者可取、
按承诺故障域恢复并通过业务读回的正式恢复点。最近的正式测量是停写至 API
ready 2,781.56 秒，其中从开始执行配方至恢复验证完成 2,735.39 秒。当轮原件未
单列独立的 API 中断时长。记录在原工作区
`local-079-release-candidate/.cache/local-079-production/{backup-verification,postflight,cleanup}.json`。
[既有切换复评](../../research/2026-11-22-ditto-local-079-post-release-review.md)

### 异根 CLI 演练

用既有工作站备份集成样本合并一套隔离状态，复用已安装报告、明确缺失的历史报告，
发布两范围收盘版本与独立行情规范版本，并留存源观察和 Fuyao 原件。以
`python -m ditto_apps.scripts.workstation_backup_recipe` 实际执行 `backup`、
`restore`、`verify`，各自显式指定样本的 `--data-root` 与适用的
`--backup-dir`。在恢复前将原路径移至单独留存目录。三个子命令退出 0。

| 工序 | 本次实测 |
| --- | ---: |
| 停写样本备份 | 3.955 秒 |
| 旧路径不可见时，从物理备份恢复 | 4.290 秒 |
| 独立恢复校验 | 3.908 秒 |
| 规范、收盘、源观察、报告和状态读回 | 0.018 秒 |

校验为 36 PASS、40 WARN、0 FAIL。39 条 WARN 是样本在册旧报告缺失，
1 条是已留存的 11 月 18 日不可解析收盘旧原件。两范围当前核验均可读，收盘
`open_at_check`、`ready_by_deadline` 和恢复时刻保留原身份。分别比对
规范行情 Parquet、固定发布登记、源观察载荷及 Fuyao 现金股息 0.25；
从产品查询重开 `restored-report` 的原摘要、两点净值 1,000 / 1,100、
一笔损益 100 的逐笔交易及参与证据。账本原事件金额 10,000 和 Agent 会话
`sess-1` 与恢复点一致。备份完成后写入样本源根的金额 73 事件保留在独立
原根，在恢复点内不可见，展示恢复点之后的新增事实可另存待合规补录。

物理备份保留于实施工作区 `.cache/local-080-evidence/c6/cli-r2/backup-v4`，
清单 SHA-256 `200fcc1b677c0333ecaf5dbe611770df0edd90bc4564d008491f3ad8bec79a60`。
同目录留 `summary.json`、三个 CLI 原始回执、恢复根和带后续事件的原根。
此次未测独立介质、异机及正式 API 恢复时长。定向
`uv run --no-sync pytest -n0 --no-cov apps/backend/tests/integration/operations/test_workstation_backup_recipe_integration.py`
另通过 47 项，覆盖快照链、坏件拒绝、收盘队列及原根不可达后的产品读回。
[配方与留存约定](../../operations/workstation-backup-recipe.md)

## E2 · 旧普通回测台账

14:49:56 从正式列表、38 个逐运行请求及六个原报告和严格净值入口取证。
按只读 `metadata.sqlite` 的 `strategy_run`、`strategy_spec`、
`strategy_artifact` 和 `trading.sqlite` 的 `execution_audit` 对拍。
正式普通回测 38 条，API 与 SQLite 的运行 ID 和状态逐条相同。

| 调仓影响分类 | 数量 | 原结果及输入 |
| --- | ---: | --- |
| 已证调仓错配 | 6 | 均为完成态。同月或 ISO 周内看到两个不同日期的新策略计划；原报告 JSON 均缺失，六个报告及严格净值 GET 均为 404 |
| 证据不足 | 32 | 失败 23、取消 8、运行中 1。这组未读取到策略新计划或已安装报告，不能判断原策略的实际决策频率 |
| 已证符合原频率 | 0 | 此次盘点的正式历史分母 |

六个错配的窗口和审计行再次与旧台账对上。旧台账也保存了其余 32 个完整 ID。
三条记录的执行延迟为 0，其余 35 条执行延迟字段缺失。38 条均未固定可重跑的
规范版本，工作台未提供原样重跑资格。六个已完成组的旧报告索引记录了输入来源
摘要及策略摘要，未找到原规范版本绑定。索引 `code_version` 与策略规格 SHA
一致，实际执行 Git 提交和内置因子独立版本仍缺证。正式因子评价运行数为 0，
六条旧报告索引的因子报告引用为空。
[原台账和逐条审计行](local-078-evidence.md#旧结果影响台账)

| 策略版本 | 因子引用 | 普通旧运行 / 其中完成 | 固定日志内有效参数 |
| --- | --- | ---: | --- |
| `seed_stock_selection_rotation@1` | `quality_roe`、`value_pe`、`momentum_1m` | 28 / 3 | 等权、现金目标 0、最大权重 0.1、月频、20 只、趋势阈值 0 |
| `ordinary_stock_acceptance@1` | `quality_roe`、`value_pe`、`momentum_1m` | 1 / 1 | 同上 |
| `seed_etf_industry_rotation@1` | `momentum_1m`、`reversal_1w`、`volatility_factor` | 5 / 1 | 等权、现金目标 0、5 只，策略月频 |
| `seed_etf_trend_swing@1` | `macd_hist`、`rsi_14`、`atr_14` | 4 / 1 | 等权、现金目标 0、20 日回看、最多 3 个持仓、移动止损 0.08、趋势阈值 0，策略周频 |

各行的请求覆盖参数数组为空。29 条引用旧 `value_pe` 保留适用范围，实际
组合收益差异待有固定原输入的对照重算。六条的登记用途为受限历史研究，32 条为
历史重建，原提交者的入口身份缺证。22 条失败记录留有阻断输入索引，其中 12 条
逐运行请求返回 HTTP 400，详情为 `daily participation evidence files are missing`。
原请求及窗口仍能从 SQLite 取证。这 12 条为旧台账中从 `ba7ef9ee` 起至
`68215558` 止的全部失败行。其余失败记录十条输入为 `blocked`，一条为
`unrecorded`，请求 GET 均为 200。取消组八条输入为 `unrecorded`，运行中
一条为 `pending`。逐运行原对象、原请求摘要、参数身份、窗口、来源及 HTTP
状态保存于 `.cache/local-080-evidence/e2/formal-backtest-inventory.json`，
SHA-256 `e32a5062fc59203608bb8687307a579c287c15173296ef195f23199cd645a435`。

保留原身份、错配标记、原件缺口和频率证据不足。复核范围内暂无线索支持原样重跑。
仍被引用的原结果需先查回固定输入并通过适用修复的资格门，修正重算按新 run
关联原运行；替代输入只用于明确标注的对照研究。

## C1 · 自然窗口排队基线

14:52:26 在正式 Prefect 分别读四条部署及同一排队 run。以下条目均为
`SCHEDULED`，开始、结束及实际 flow 版本为空，排队与部署版本均为
`b7dca1b16e37b71d868c46c5e449502bb9af24c6`。

| 上海预定时间 | 部署 ID | 排队 run ID |
| --- | --- | --- |
| 11-23 21:55 | `6fa08813-60b8-4947-8ec0-11a4d5201fc0` | `01a201da-3a3f-73d6-8c02-8f6e4486f72a` |
| 11-23 22:45 | `90902af4-88e0-468c-a6fe-2f5c0e929d7e` | `01a201da-3a4a-7873-ad34-559d9dfe20ce` |
| 11-24 02:00 | `7730b11e-8f86-40de-885d-38981cb317eb` | `01a201da-3a45-793b-af67-d2b891952e70` |
| 11-24 07:30 | `16df05e0-eecc-4e28-9f08-18c28975ee67` | `01a201da-3a38-7d1c-829c-7f4d13dfb86e` |

四条都归 2026-11-23 业务日。排队快照在
`.cache/local-080-evidence/c1/read-only-queue-before-window.json`，SHA-256
`d9fddf211f633d96c512fd65e733166a42babf2034d0c384e6502081c7a1f183`。
实际领取及终态、范围核验、C3 源原件和 C7 通知随真实窗口取证。
