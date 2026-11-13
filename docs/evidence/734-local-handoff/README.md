# #734 产品化上线 epic —— 本地交付交接（2026-11-13）

GitHub 账号封禁期间的本地交付模式交接：所有合并走本地 main（`git merge --no-ff`，合并提交携带完整证据摘要）；远端推送/PR/关票/立票暂停，恢复后按本文待办清单执行。本目录持久化剩余票面全文与关键预研，防止 /tmp 丢失 spec 信息。

## 状态总览（43 票，40 完成）

| 票 | 标题 | 状态 |
|---|---|---|
| #735-#747 | 盘后观察→筛选→研究→回测工作面 13 票 | ✅ 均已合并（#748 前时期） |
| #748 | 保存研究判断并转为后续计划 | ✅ 远端合并 PR #836=8228d9ae（封禁前） |
| #749+#750（核销 #280） | 因子评价显式生成保存+比较导出 | ✅ 本地合并 |
| #766+#767+#768 | 2014 起三类历史研究 | ✅ 本地合并（真实运行诚实阻断留证 docs/evidence/research-2014-766-768/） |
| #769 | 建立并找回独立 Manual 账户 | ✅ 本地合并 |
| #770 | 买卖记账与费用持仓核对 | ✅ 本地合并 |
| #771 | 非交易资金与权益事件记账 | ✅ 本地合并 |
| #772 | 流水导入预览确认与防重复 | ✅ 本地合并 |
| #773 | 更正冲正并解释重建结果 | ✅ 本地合并 |
| **#774-#778** | Paper 四票+账户风险+复盘 | ⏳ **待做**（票面全文见 tickets/） |
| **#779** | 逐任务签收并裁定日用周期 | ⏳ 含**真人裁定**（需用户参与） |
| **#780** | 按既定放行门完成产品发布验收 | ⏳ blocked by #779+#711 |

`git log --merges --oneline -12` 可见全部本地合并提交及其证据摘要。

## 续作 playbook（每票管线，已验证 8 票）

1. `git worktree add ../ditto.worktrees/issue-NNN-<slug> -b issue-NNN-<slug> main` → `uv sync --frozen` → `bun install --frozen-lockfile`
2. 实现子代理（general-purpose，带票面+预研+必查清单；tdd+内嵌自审）
3. correctness-review skill（fresh 对抗子代理，发现一批修）
4. flash 视觉门（ui-visual-judge 项目 agent；3 状态×3 视口 1536/1366/1200；reducedMotion+700ms settle；多状态先拍无状态面再造数；嵌套滚动容器用 mouse.wheel）
5. 本地 `git merge --no-ff` 进 main（合并提交=证据摘要）
6. 全量 `task test-system` 每票跑一次

### 实现子代理必查清单（血泪，prompt 必带）
①改 v1.json→契约链（lease 先取）→R5 preflight 冻结证据刷新；②`task type -- --tests`（CI 含测试类型）；③arch-smells registry 组合豁免登记；④新 React 路由 .edition-manifest.json；⑤注释禁 #数字（hex 色值门）写「票 NNN」；⑥dishka 注入；⑦lint error 清零；⑧分支基于最新 main；⑨vitest scoped coverage≠CI 聚合；⑩typed transport 单测 mock 需正确状态码+JSON content-type；⑪backend 测试从 worktree 根跑 .venv/bin/pytest；⑫td 的 max-width 在 auto 表布局无效→块级 span。

### 视觉采集设施模式（/tmp 丢失后可重建）
- boot 脚本：复用 `tooling.dev.system_tests` 私有 helpers（`_isolated_system_environment`+`_cohort_environment`+`_write_runtime_config`+`_spawn_ready`+`node_executable`）；fixture state root 与 iso root 每次 `tempfile.mkdtemp` 全新（复用会 FreshRuntimeNotEmptyError/状态污染跨视口）；web 每次 `bun run build`（cohort 戳绑 HEAD，复用旧 dist 会 RELEASE_COHORT_INCOMPATIBLE）。
- capture.mjs：playwright 用绝对路径 import；选择器 `getByLabel(..., { exact: true })`；提交后走「查看本次回测」类收据链接再等详情。

## 剩余票要点（全文见 tickets/；预研见 hitl-exploration-notes.md）

- **#774 独立 Paper 与人工条件模拟**：paper-account-workspace.tsx 已有独立创建/模拟/重开（e2e=product-paper-trading.spec.ts 全 UI）；缺=「人工条件模拟」显式语义标记（operator-snapshot vs 行情/规则核验区分）+资格显示+「非行情认证」标注。
- **#775 合格配置与策略交接 Paper**：ETF 链全交付（授权→交接→成交防重放=etf-allocation-editor.tsx+etf-paper-journey.spec.ts）；缺=策略→Paper 交接（onboarding strategy_id 自由文本→版本/授权/资格语义+拒绝证据 UI）。
- **#776 Paper 拒绝恢复与日终对账**：pause/reconcile(EOD)/recover UI+API+幂等重放在；缺=页内分诊（未执行/已写账回执丢失/资格拒绝 各原因+下一步）+重启找回旅程（账户/会话仅 URL）。
- **#777 独立账户历史风险与按需差异**：每账户 TWR+缺口标签在；三账户对比 fail-closed 要求全腿（违反「缺第三类不阻止」）且不可从账户工作面按需进入；Manual/Paper 每账户风险缺（risk 仅 Model）。
- **#778 事后复盘保存并回到计划**：复盘对象全缺；素材=研究判断（#748，backtest 绑定）+次日计划（source_judgment_id）+Model 盘后复盘只读面板；需账户期间复盘对象+保存+回计划闭环，勿建第二套知识平台。
- **#779**：逐任务签收+**真人日用周期裁定**（HITL——须用户参与，不可代答）。
- **#780**：发布验收（blocked by #779+#711）。

## GitHub 恢复后待办

1. **补推**：本地 main 领先远端多个合并提交（自 8228d9ae 后），直接 push。
2. **关票决策**：#748/#749/#750/#280/#766-#773 代码已本地合并——恢复后逐票补交接评论+关闭（决策权在用户）。
3. **立票清单（留档必须立票）**：
   - 深市基金登记日==除息日语义（159902.SZ 2014-03-13；引擎 record<ex 不变量缺口；阻断 #767/#768 真实运行）
   - 全市场×十年冻结内存工程票（>16GB 包络，#766 四次静默终止）
   - 数据缺口四项：510210/512100 公告 vs 源差、159901 折算因子容差、510500 碎份会计、2016 前 stock_status
   - 已更正原事件的再冲正 UI 入口（服务端允许 kill chain，#773 留档）
4. 旁支开放票照旧：#808/#810 Trivy 深门、#819 instrument-chart 本机失败、#814 noConsole、#797 净值图、#806 金样漂移、#799/#800/#805 裁决。

## 已知环境事实

- gh token 失效（账号封禁）；本地全部验证设施不依赖远端。
- 主仓 worktree 列表含历史分支，续作可按需清理（issue-769/770/771/772/773 已合并可 `git worktree remove`）。
- 本机曾现磁盘满（ENOSPC）短暂故障，已恢复。
