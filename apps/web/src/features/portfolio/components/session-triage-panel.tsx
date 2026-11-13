import type { PaperExecutionReceipt, PaperReconciliation, PaperSessionRead } from "../api/paper-accounts";

/**
 * 会话分诊：把「未执行 / 已写账但回执丢失 / 服务端拒绝」三类证据在页面内
 * 给出原因与下一步，不靠命令行救援（票 776）。
 *
 * 分类只读服务端字段（fill / ledger_event_id / reality_status / reason），
 * 不做任何前端金融语义推断；恢复与对账动作复用会话控制条的既有按钮。
 */

export type PaperTriageCategory = "ledgered" | "missing_ledger_receipt" | "deferred" | "rejected";

/** 服务端拒绝且未写入执行记录的提交证据（HTTP 4xx，含结构化码）。 */
export type PaperRefusalEvidence = {
	readonly sessionId: string;
	readonly orderId: string;
	readonly code: string;
	readonly detail: string;
};

export function triagePaperExecution(execution: PaperExecutionReceipt): PaperTriageCategory {
	if (execution.fill !== null) {
		return execution.ledger_event_id !== null ? "ledgered" : "missing_ledger_receipt";
	}
	return execution.reality_status === "rejected" ? "rejected" : "deferred";
}

const CATEGORY_LABEL: Record<PaperTriageCategory, string> = {
	ledgered: "已入账",
	missing_ledger_receipt: "回执丢失",
	deferred: "未执行（推迟）",
	rejected: "未执行（拒绝）",
};

const CATEGORY_CLASS: Record<PaperTriageCategory, string> = {
	ledgered: "border-(--color-status-healthy-fg) text-(--color-status-healthy-fg)",
	missing_ledger_receipt: "border-(--color-risk-warning-fg) text-(--color-risk-warning-fg)",
	deferred: "border-(--color-risk-warning-fg) text-(--color-risk-warning-fg)",
	rejected: "border-(--color-risk-critical-fg) text-(--color-risk-critical-fg)",
};

function ledgeredNextStep(): string {
	return "执行与账本事件一一对应，无需恢复动作。";
}

function missingReceiptNextStep(): string {
	return "执行已持久化但账本链接缺失（响应丢失或写入中断）；点上方「恢复账本缺口」补齐，补齐前新订单 fail closed。";
}

function executionNextStep(category: PaperTriageCategory, governedEtf: boolean): string {
	if (category === "ledgered") return ledgeredNextStep();
	if (category === "missing_ledger_receipt") return missingReceiptNextStep();
	if (category === "rejected") {
		return governedEtf
			? "订单被规则拒绝；执行由 ETF 交接链写入，修正回 ETF 配置复盘执行。"
			: "订单被规则拒绝，未生成成交与账本事件；按原因修正数量或持仓后，以新草稿重新提交。";
	}
	return governedEtf
		? "撮合条件未满足而推迟；执行由 ETF 交接链写入，重试与修正回 ETF 配置复盘执行。"
		: "撮合条件未满足而推迟，未生成成交与账本事件；以相同或修正后的条件再次提交是一笔新订单（可能真实成交），仅响应丢失后的重试按幂等键重放不重复写入。";
}

function refusalNextStep(governedEtf: boolean, sessionStatus: PaperSessionRead["session"]["status"]): string {
	if (governedEtf) {
		return "人工条件模拟订单对受管会话 fail-closed；请回 ETF 配置复盘执行。";
	}
	if (sessionStatus !== "running") {
		return "会话已暂停，新订单 fail closed；「恢复账本缺口」与「日终对账」仍可执行。";
	}
	return "本次提交被服务端拒绝，未写入执行记录；按原因修正后以新草稿重新提交，不会重复写入。";
}

type EodStatus = "pending" | "balanced" | "unbalanced";

function eodStatus(reconciliation: PaperReconciliation | null): EodStatus {
	if (reconciliation === null) return "pending";
	return reconciliation.balanced ? "balanced" : "unbalanced";
}

const EOD_SUMMARY_LABEL: Record<EodStatus, string> = {
	pending: "尚未执行",
	balanced: "平衡",
	unbalanced: "不平衡",
};

function eodNextStep(reconciliation: PaperReconciliation | null, status: EodStatus): string {
	if (status === "pending") {
		return "日终对账尚未执行；收盘后点上方「日终对账」核验成交与账本一一对应。";
	}
	if (status === "balanced") {
		return `日终对账平衡：${reconciliation?.ledger_fill_count}/${reconciliation?.fill_count} 笔成交已入账，账本与执行一一对应。`;
	}
	return `日终对账不平衡：${reconciliation?.ledger_fill_count}/${reconciliation?.fill_count} 笔成交已入账；先点「恢复账本缺口」补齐，再重新运行「日终对账」。`;
}

export function SessionTriagePanel({
	executions,
	reconciliation,
	refusal,
	sessionStatus,
	governedEtf,
}: {
	readonly executions: readonly PaperExecutionReceipt[];
	readonly reconciliation: PaperReconciliation | null;
	readonly refusal: PaperRefusalEvidence | null;
	readonly sessionStatus: PaperSessionRead["session"]["status"];
	readonly governedEtf: boolean;
}) {
	const counts = { deferred: 0, rejected: 0, missing: 0, ledgered: 0 };
	for (const execution of executions) {
		const category = triagePaperExecution(execution);
		if (category === "ledgered") counts.ledgered += 1;
		else if (category === "missing_ledger_receipt") counts.missing += 1;
		else if (category === "rejected") counts.rejected += 1;
		else counts.deferred += 1;
	}
	const notExecuted = counts.deferred + counts.rejected;
	const status = eodStatus(reconciliation);
	return (
		<section
			aria-label="会话分诊"
			className="rounded-(--radius-md) border border-(--color-border-subtle) bg-(--color-surface-panel-base)"
		>
			<header className="border-b border-(--color-border-subtle) px-4 py-3">
				<h2 className="text-sm font-semibold text-(--color-foreground)">会话分诊</h2>
				<p className="mt-1 text-xs leading-5 text-(--color-foreground-tertiary)">
					区分未执行、已写账但回执丢失与服务端拒绝并给出下一步；读数全部来自会话读取，动作复用上方会话控制按钮。
				</p>
				{/* 摘要行不占用 status/alert 角色：操作反馈的消息条是唯一权威状态面。 */}
				<p className="mt-2 font-data text-xs text-(--color-foreground-secondary)">
					未执行 {notExecuted} · 回执丢失 {counts.missing} · 已入账 {counts.ledgered} · 服务端拒绝{" "}
					{refusal === null ? 0 : 1} · 日终对账：{EOD_SUMMARY_LABEL[status]}
				</p>
			</header>
			<div className="divide-y divide-(--color-border-subtle)">
				{executions.length === 0 && refusal === null && (
					<p className="p-4 text-xs text-(--color-foreground-tertiary)">尚无执行记录；分诊从第一笔提交开始。</p>
				)}
				{executions.map((execution) => {
					const category = triagePaperExecution(execution);
					const fill = execution.fill;
					return (
						<div key={execution.execution_id} className="px-4 py-3">
							<div className="flex items-start justify-between gap-3">
								<div className="min-w-0">
									{/* 「订单 」前缀避免与执行列表逐字重复订单号（保持既有 e2e 严格单匹配）。 */}
									<p className="truncate font-data text-xs font-semibold text-(--color-foreground)">
										订单 {execution.order_id}
									</p>
									<p className="mt-1 text-[11px] text-(--color-foreground-tertiary)">
										{fill
											? `${fill.direction.toUpperCase()} ${fill.quantity} @ ${fill.fill_price}`
											: `原因：${execution.reason ?? "未提供"}`}
									</p>
								</div>
								<span
									className={`shrink-0 rounded-full border px-2 py-0.5 font-data text-xs ${CATEGORY_CLASS[category]}`}
								>
									{CATEGORY_LABEL[category]}
								</span>
							</div>
							<p className="mt-1.5 text-[11px] leading-5 text-(--color-foreground-secondary)">
								下一步：{executionNextStep(category, governedEtf)}
							</p>
						</div>
					);
				})}
				{refusal !== null && (
					<div className="px-4 py-3">
						<div className="flex items-start justify-between gap-3">
							<div className="min-w-0">
								<p className="truncate font-data text-xs font-semibold text-(--color-foreground)">
									订单 {refusal.orderId}
								</p>
								<p className="mt-1 break-all text-[11px] text-(--color-foreground-tertiary)">
									证据：［{refusal.code}］{refusal.detail}
								</p>
							</div>
							<span className="shrink-0 rounded-full border border-(--color-risk-critical-fg) px-2 py-0.5 font-data text-xs text-(--color-risk-critical-fg)">
								服务端拒绝
							</span>
						</div>
						<p className="mt-1.5 text-[11px] leading-5 text-(--color-foreground-secondary)">
							下一步：{refusalNextStep(governedEtf, sessionStatus)}
						</p>
					</div>
				)}
				<div className="px-4 py-3">
					<div className="flex items-center justify-between gap-3">
						<h3 className="text-xs font-semibold text-(--color-foreground)">日终对账</h3>
						<span
							className={`shrink-0 rounded-full border px-2 py-0.5 font-data text-xs ${
								status === "balanced"
									? "border-(--color-status-healthy-fg) text-(--color-status-healthy-fg)"
									: "border-(--color-risk-warning-fg) text-(--color-risk-warning-fg)"
							}`}
						>
							{EOD_SUMMARY_LABEL[status]}
						</span>
					</div>
					<p className="mt-1.5 text-[11px] leading-5 text-(--color-foreground-secondary)">
						{eodNextStep(reconciliation, status)}
					</p>
				</div>
			</div>
		</section>
	);
}
