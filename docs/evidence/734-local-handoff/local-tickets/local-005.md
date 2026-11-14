# 本地票 local-005：Paper 执行回执补 market.source 逐单来源标注（已实施合并）

状态：**已实施合并 main**（2026-11-14，merge 见 local-005-010）｜来源：#774 留档（对抗轴 F1）｜优先级：低（当前守卫已封实害）

## What to build

Paper 执行回执契约不含 market.source；UI 的「人工条件模拟/ETF 受管交接」标注当前按会话 strategy_id 前缀+服务端写路径排他性推断（#774 对抗轴根修后实害已封，但这是推断而非逐单事实）。契约扩展 market.source 字段，UI 改逐单血统标注。

## Acceptance criteria

- [x] OperatePaperOrderBody/PaperExecutionReceipt 契约加 market.source（改契约走全链：lease→export→gen-api→R5）。
- [x] UI 血统标注以回执字段为准，会话前缀推断退役（保留为缺省兜底需说明）。
- [x] 受管/人工混流会话逐单正确标注的回归测试。

## 实施记录（2026-11-14）

**请求体侧交代**：`OperatePaperOrderBody.market.source`（PaperMarketSnapshotBody.source）在票前已存在，本次契约扩展落在回执——`PaperExecutionInfo`/`PaperExecutionReceiptResponse` 新增 `market_source`，自持久执行记录的 `lineage.source` 投影（存量执行记录同样带 lineage，读侧无回填问题）；契约链 lease→export→gen-api→check-contract→R5（release-preflight-etf-inputs 随动）全走。

**UI 语义**：逐单血统以回执 `market_source` 为准（执行行来源 chip「人工给定 operator-snapshot / 行情源 X」+ 检查器声明与 market source 证据行 + 列表汇总按逐单事实聚合成 人工/受管/混合 三态）；会话前缀推断退役于订单血统标注，**无缺省兜底**（响应字段必填、runtime parser 强制）。会话级声明（会话健康区/订单面板可用性）仍按会话身份表达——那是会话创建车道事实，非逐单血统推断。

**三轴**：两轴 5 条判断题修 3（族校验单源化/错误 reason 语义/常量复用），2 条留档拒绝（market_source 保持开放值集 str 与请求侧同构；text-xs 顺修已在提交说明）。对抗轴 2 修：F1 存量窗口 shortcut 留档（见 local-010 记录）；F2 零执行列表回退人工模拟语义的矛盾→中性占位+回归。

**验证**：路由 18+review API 8+域存储 33+流程 24+查询 5+架构 17 全绿；Web 全量 2242 全绿（含混流逐单标注/空会话中性汇总/治理会话不出现 operator-snapshot 断言回归）；check-contract 全绿；视觉门（GLM-5.3-Flash 真链三屏：桌面执行列表/桌面推迟检查器/390px 窄视口）**全过**——来源 chip 排版融入、检查器 market source 行同构、窄视口长 token 断行无裁切、零回归。

**视觉门采集方法**（复用 local-006 方法论）：隔离 state root（.cache/local-005-visual）+ 真后端 8107（DITTO_GIT_SHA 全 40 位注入）+ 前端 5173（默认 CORS 放行口）；public/ditto-runtime-config.json 为跟踪文件不动，Playwright route 拦截改指 8107；HTTP 种子=账户→会话→两笔订单（filled+deferred）。
