# HITL 组 #769-#778 探索笔记（供逐票实现者使用，一票一 PR）

> 2026-11-17 适用性：下文是 11-13 实施前探索，PARTIAL/MISSING 不代表当前仍未实现。774–778 已有[本地交付记录](README.md)；新架构适用接线与回归由 [local-050](local-tickets/local-050.md) 承接。779 真人签收和 780 放行仍开放，不能据旧预研重开已完成实现。

## 总体
- Manual 账本 API 全量已交付（routes/account_ledger.py：create/list/record/correct/reverse/get_ledger/get_history，15 种事件类型含 opening_cash/position、split/merge、dividend、transfer_in/out、fee/tax/interest；服务端幂等键）；UI=manual-account-workspace.tsx（onboarding 一步建户+期初现金、持仓表、账本面板逐事件更正/冲正带理由、完整性徽章 event_count/ledger_hash、TWR 历史质量标签 QUALITY_LABELS）；事件录入=manual-account-event-composer.tsx（15 类+净现金/持仓预览+更正预填）。
- 最大横切缺口：①Manual 工作面零浏览器 e2e（cohort.spec.ts:260 纯 API 准备事实）；②账户发现/选择（fetchManualAccounts 存在但只用于 history-comparison/etf-allocation，工作面内无选择器，onboarding 需手打账户 ID=违反不手填内部 ID）；③流水导入 #772 全缺（manual_import_account_baseline 仅期初且无 UI）；④per-account 风险 #777（risk 仅 Model DailyDecisionV3，manual/paper 无）；⑤复盘对象 #778 缺（素材齐：#748 研究判断+next-day-plan source_judgment_id+盘后复盘只读面板+ETF 配置复盘）。
- Paper：paper.py 全套路由（account/session/order/pause/reconcile/recover/ledger/history）；paper-account-workspace.tsx（onboarding strategy_id 自由文本、订单 composer=operator 全量快照 source="operator-snapshot"=事实人工条件模拟、SessionHealth 含日终对账、恢复/暂停、FillInspector reality_status 血统）；e2e=product-paper-trading.spec.ts 全 UI 旅程。ETF 配置→Paper 链（授权→交接→按批准意图成交+防重放）全交付=etf-allocation-editor.tsx + etf-paper-journey.spec.ts + fixture etf_paper_app.py。
- 三账户对比两表面（/portfolio/ mode=comparison：portfolio-comparison-workspace.tsx 同日三腿+drift+归因；history-comparison-panel.tsx 三腿共同窗 TWR/#249 链）——都 fail-closed 要求三腿齐全=#777 需改成按需进入+缺腿不阻断。
- 事前信号复核=/portfolio/review signals-page.tsx（SignalsList/SignalDetailPanel/batch-review-dialog，intent status API manual_update_intent_status）；Model 盘后复盘=daily-decision-workspace.tsx:314 只读。
- /portfolio/transactions=原型 mock（OrdersPage）；risk-workspace.tsx/use-risk-*.ts=原型 mock。

## 逐票判定（EXISTS/PARTIAL/MISSING + 落点）
- **#769 PARTIAL**：API+工作面在；缺=工作面内账户发现/选择（复用 fetchManualAccounts）、免手打 ID、历史流水建账路径（baseline 导入 UI 化或明确票内裁定）、浏览器 e2e。
- **#770 PARTIAL(大)**：composer 支持买卖+费税预览+净额估算、账本/持仓重建 UI 在；缺=无效卖出守卫 UX、重复提交/重试/刷新防重证明（客户端幂等 UUID）、键盘/焦点/日期验收、e2e。
- **#771 PARTIAL**：事件类型+flow_position/TWR 资金流调整在；缺=分类型对拍视图（外部资金流 vs 投资损益分解表）+验收旅程。
- **#772 MISSING**：无对账单格式/上传/预览/确认/重复文件检测；baseline 仅期初。
- **#773 PARTIAL**：更正/冲正带理由+原事件保留+链（corrects_event_id/reverses_event_id）+重建徽章在；缺=提交前影响预览、更正后余额/成本/收益解释视图、e2e（现 API-only）。
- **#774 PARTIAL**：独立 Paper 创建/模拟/重开在（e2e 全）；缺=「人工条件模拟」显式语义标记（与行情/规则核验 Paper 区分）+资格显示+「非行情认证」标注。
- **#775 PARTIAL**：ETF 链全交付；缺=策略→Paper 交接（onboarding strategy_id 自由文本→需版本/授权/资格语义+拒绝证据 UI）。
- **#776 PARTIAL(大)**：pause/reconcile(EOD)/recover UI+API+幂等重放在；缺=页内分诊（未执行/已写账回执丢失/资格拒绝 各自原因+下一步文案）、重启找回旅程（账户/会话仅 URL）。
- **#777 PARTIAL**：每账户 TWR+缺口标签在各自工作面；三账户对比要求全腿 fail-closed（违反「缺第三类不阻止」）且不可从账户工作面按需进入；Manual/Paper 每账户风险缺。
- **#778 MISSING**：无账户期间复盘对象/UI；素材=研究判断(#748)+次日计划(#743 source_judgment_id)+盘后复盘只读+ETF 配置复盘。

## e2e fixtures 现状
- portfolio_history_app.py（三腿历史+注入 500 重试）/portfolio_agent_app.py（对比+假 agent 守卫）/etf_paper_app.py（ETF paper 全链）。缺 portfolio-manual*.spec.ts。
