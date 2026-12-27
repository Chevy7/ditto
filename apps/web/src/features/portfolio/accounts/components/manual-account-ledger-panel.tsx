import { useMemo } from "react";
import { Button } from "@/components/ui/button";
import { IdentityText } from "@/components/ui/identity-text";
import { type InstrumentLabels, instrumentCaption } from "@/entities/instrument";
import type { ManualAccountEvent, ManualAccountLedger, ReversalPreviewResponse } from "../../api/manual-accounts";
import { formatMoney, formatQuantity } from "./manual-account-positions-table";

const INPUT_CLASS =
	"rounded-(--radius-xs) border border-(--border-subtle) bg-(--surface-panel-base) px-2 py-1.5 text-xs text-(--text-primary) disabled:opacity-60";

const EVENT_LABELS: Readonly<Record<string, string>> = {
	opening_cash: "期初现金",
	opening_position: "期初持仓",
	buy: "买入",
	sell: "卖出",
	deposit: "资金存入",
	withdrawal: "资金取出",
	fee: "费用",
	tax: "税费",
	interest: "利息",
	dividend: "分红",
	transfer_in: "证券转入",
	transfer_out: "证券转出",
	split: "拆分",
	merge: "合并",
	other_corporate_action: "其他公司行动",
	reversal: "冲正",
	correction: "更正",
};

type MoneyBucketKey =
	| "opening_cash"
	| "external_inflows"
	| "external_outflows"
	| "fees"
	| "taxes"
	| "interest"
	| "dividends"
	| "trade_net_cash";

type CountBucketKey = "security_transfer_count" | "corporate_action_count";

const MONEY_BUCKETS: readonly { readonly key: MoneyBucketKey; readonly label: string }[] = [
	{ key: "opening_cash", label: "期初现金" },
	{ key: "external_inflows", label: "外部资金流入（存入）" },
	{ key: "external_outflows", label: "外部资金流出（取出）" },
	{ key: "fees", label: "独立费用事件" },
	{ key: "taxes", label: "独立税费事件" },
	{ key: "interest", label: "利息" },
	{ key: "dividends", label: "分红" },
	{ key: "trade_net_cash", label: "交易净现金流（买入-卖出）" },
];

const COUNT_BUCKETS: readonly { readonly key: CountBucketKey; readonly label: string }[] = [
	{ key: "security_transfer_count", label: "证券过户" },
	{ key: "corporate_action_count", label: "公司行动" },
];

export interface LedgerChangeExplanation {
	readonly action: "correction" | "reversal";
	readonly targetEventId: string;
	readonly eventCountBefore: number;
	readonly eventCountAfter: number;
	readonly ledgerHashChanged: boolean;
	readonly bucketChanges: readonly {
		readonly label: string;
		readonly before: string;
		readonly after: string;
		readonly delta: number;
	}[];
	readonly countChanges: readonly { readonly label: string; readonly before: number; readonly after: number }[];
	readonly cashBefore: string;
	readonly cashAfter: string;
}

function formatSignedDelta(value: number): string {
	const formatted = new Intl.NumberFormat("zh-CN", {
		minimumFractionDigits: 2,
		maximumFractionDigits: 2,
	}).format(Math.abs(value));
	return `${value < 0 ? "-" : "+"}${formatted}`;
}

export function buildLedgerChangeExplanation(
	action: "correction" | "reversal",
	targetEventId: string,
	before: ManualAccountLedger,
	after: ManualAccountLedger,
): LedgerChangeExplanation {
	const bucketChanges = MONEY_BUCKETS.flatMap(({ key, label }) => {
		const beforeValue = Number(before.cash_flow[key]);
		const afterValue = Number(after.cash_flow[key]);
		if (!Number.isFinite(beforeValue) || !Number.isFinite(afterValue) || beforeValue === afterValue) return [];
		return [{ label, before: before.cash_flow[key], after: after.cash_flow[key], delta: afterValue - beforeValue }];
	});
	const countChanges = COUNT_BUCKETS.flatMap(({ key, label }) => {
		if (before.cash_flow[key] === after.cash_flow[key]) return [];
		return [{ label, before: before.cash_flow[key], after: after.cash_flow[key] }];
	});
	return {
		action,
		targetEventId,
		eventCountBefore: before.ledger_revision.event_count,
		eventCountAfter: after.ledger_revision.event_count,
		ledgerHashChanged: before.ledger_revision.ledger_hash !== after.ledger_revision.ledger_hash,
		bucketChanges,
		countChanges,
		cashBefore: before.snapshot.cash.available,
		cashAfter: after.snapshot.cash.available,
	};
}

export function LedgerChangeExplanationStrip({ explanation }: { readonly explanation: LedgerChangeExplanation }) {
	const actionLabel = explanation.action === "correction" ? "更正" : "冲正";
	return (
		<section
			aria-label={`本次${actionLabel}影响`}
			className="border-l-2 border-(--brand-accent) bg-(--surface-canvas) px-3 py-2 text-xs text-(--text-secondary)"
		>
			<p className="font-medium text-sm text-(--text-primary)">
				本次{actionLabel} · 账面现金 {formatMoney(explanation.cashBefore)} → {formatMoney(explanation.cashAfter)}
			</p>
			<details className="mt-1 break-all text-sm">
				<summary className="cursor-pointer">
					查看 {explanation.bucketChanges.length + explanation.countChanges.length} 项差异与审计编号
				</summary>
				<p className="mt-1">
					已{actionLabel}事件 <span className="font-data">{explanation.targetEventId}</span> · 原事件保留
				</p>
				<p className="mt-1 font-data tabular-nums">
					账本事件 {explanation.eventCountBefore} → {explanation.eventCountAfter}
					{explanation.ledgerHashChanged ? " · 账本哈希已更新" : ""}
				</p>
				{explanation.bucketChanges.map((change) => (
					<p key={change.label} className="mt-1 font-data tabular-nums">
						{change.label} {formatMoney(change.before)} → {formatMoney(change.after)}（{formatSignedDelta(change.delta)}
						）
					</p>
				))}
				{explanation.countChanges.map((change) => (
					<p key={change.label} className="mt-1 font-data tabular-nums">
						{change.label} {change.before} → {change.after} 笔
					</p>
				))}
			</details>
		</section>
	);
}

export function LedgerPanel({
	labels,
	events,
	snapshotEventCount,
	ledgerHash,
	valuationComplete,
	busy,
	readOnly = false,
	historical = false,
	reversalTarget,
	reversalReason,
	reversalPreview,
	reversalPreviewLoading,
	onRetryPreview,
	onConfirmReversal,
	onReversalReasonChange,
	onStartReversal,
	onCancelReversal,
	onStartCorrection,
}: {
	readonly labels: InstrumentLabels;
	readonly events: readonly ManualAccountEvent[];
	readonly snapshotEventCount: number;
	readonly ledgerHash: string;
	readonly valuationComplete: boolean;
	readonly busy: boolean;
	readonly readOnly?: boolean | undefined;
	readonly historical?: boolean;
	readonly reversalTarget?: ManualAccountEvent | undefined;
	readonly reversalReason: string;
	readonly reversalPreview?: ReversalPreviewResponse | null | undefined;
	readonly reversalPreviewLoading?: boolean | undefined;
	readonly onRetryPreview?: () => void;
	readonly onConfirmReversal: () => Promise<void> | void;
	readonly onReversalReasonChange: (value: string) => void;
	readonly onStartReversal: (event: ManualAccountEvent) => void;
	readonly onCancelReversal: () => void;
	readonly onStartCorrection: (event: ManualAccountEvent) => void;
}) {
	const { reversedIds, correctedIds, correctingByTarget } = useMemo(() => {
		const reversed = new Set<string>();
		const corrected = new Set<string>();
		const corrections = new Map<string, ManualAccountEvent[]>();
		// Control events are appended after their targets, including controls
		// which reverse a prior reversal. Resolve them in reverse journal order.
		for (const event of events.toReversed()) {
			if (reversed.has(event.event_id)) continue;
			if (event.reverses_event_id) {
				reversed.add(event.reverses_event_id);
				corrected.delete(event.reverses_event_id);
				corrections.delete(event.reverses_event_id);
			}
			if (
				event.corrects_event_id &&
				!reversed.has(event.corrects_event_id) &&
				!corrected.has(event.corrects_event_id)
			) {
				corrected.add(event.corrects_event_id);
				corrections.set(event.corrects_event_id, [event]);
			}
		}
		return { reversedIds: reversed, correctedIds: corrected, correctingByTarget: corrections };
	}, [events]);

	const reversalCorrections = reversalTarget ? (correctingByTarget.get(reversalTarget.event_id) ?? []) : [];

	return (
		<section className="space-y-2 border-t border-(--border-subtle) pt-3">
			<header className="flex flex-wrap items-baseline justify-between gap-2">
				<div>
					<h2 className="text-sm font-semibold text-(--text-primary)">流水与数据完整性</h2>
					<p className="mt-0.5 text-xs text-(--text-tertiary)">
						{historical
							? "历史流水只读 · 返回实时后可更正或冲正"
							: readOnly
								? "全部实盘合并只读审计流水；更正或冲正须切换至具体单账户"
								: "不可直接编辑；冲正和更正会追加新事件"}
					</p>
				</div>
				<div className="flex items-center gap-2 text-xs">
					<details className="font-data text-sm text-(--text-tertiary)">
						<summary className="cursor-pointer">账本哈希</summary>
						<IdentityText value={ledgerHash} />
					</details>
					<span
						className={`rounded-full px-2 py-0.5 text-xs ${
							events.length === snapshotEventCount && valuationComplete
								? "bg-(--status-ok-bg) text-(--status-ok-fg)"
								: "bg-(--status-warn-bg) text-(--status-warn-fg)"
						}`}
					>
						{events.length === snapshotEventCount && valuationComplete ? "重建完整" : "需要核对"}
					</span>
				</div>
			</header>

			{!readOnly && reversalTarget && (
				<div className="border-l-2 border-(--status-warn-fg) bg-(--status-warn-bg) p-3 text-xs">
					<p className="font-medium text-(--status-warn-fg)">冲正 {reversalTarget.event_id}</p>
					{reversalPreviewLoading && <p className="mt-1 text-(--text-secondary)">正在演算冲正前后现金与持仓影响…</p>}
					{!reversalPreviewLoading && !reversalPreview && (
						<p role="alert" className="mt-1 text-(--status-danger-fg)">
							冲正预览未核实，暂无法提交。
							<Button type="button" size="xs" variant="outline" onClick={onRetryPreview}>
								重新预览冲正
							</Button>
						</p>
					)}
					{reversalPreview && (
						<div data-testid="manual-reversal-preview" className="mt-2 border-y border-(--border-subtle) py-2">
							<p className="font-medium text-(--text-primary)">
								冲正前后现金对比：¥{formatMoney(String(reversalPreview.before_cash_available))} → ¥
								{formatMoney(String(reversalPreview.after_cash_available))}（
								{formatSignedDelta(Number(reversalPreview.cash_delta))} CNY）
							</p>
							{reversalPreview.position_deltas.length > 0 && (
								<ul className="mt-1 space-y-0.5 font-data text-(--text-secondary)">
									{reversalPreview.position_deltas.map((delta) => (
										<li key={delta.instrument_id}>
											{instrumentCaption(labels, delta.instrument_id)} {formatQuantity(String(delta.before_quantity))} →{" "}
											{formatQuantity(String(delta.after_quantity))}（Δ{formatQuantity(String(delta.delta_quantity))}）
										</li>
									))}
								</ul>
							)}
							{!reversalPreview.can_reverse && (
								<p role="alert" className="mt-1 font-medium text-(--status-danger-fg)">
									不可冲正：{reversalPreview.reason ?? "冲正会导致负现金或持仓越界"}
								</p>
							)}
						</div>
					)}
					{reversalCorrections.length > 0 && (
						<div className="mt-2 text-(--status-warn-fg)">
							<p>本次影响：冲正将使原事件与其更正一并退出重建，原文保留可审计。</p>
							<p className="mt-1 font-data">
								将一并废止的更正：{reversalCorrections.map((c) => `更正 ${c.event_id}`).join("、")}
							</p>
						</div>
					)}
					<textarea
						aria-label="冲正原因"
						className={`${INPUT_CLASS} mt-2 min-h-14 w-full resize-y`}
						value={reversalReason}
						disabled={busy}
						onChange={(event) => onReversalReasonChange(event.currentTarget.value)}
					/>
					<div className="mt-2 flex justify-end gap-2">
						<Button type="button" variant="outline" size="xs" disabled={busy} onClick={onCancelReversal}>
							取消
						</Button>
						<Button
							type="button"
							size="xs"
							disabled={
								busy || !reversalReason.trim() || reversalPreviewLoading || reversalPreview?.can_reverse !== true
							}
							onClick={() => void onConfirmReversal()}
						>
							确认追加冲正
						</Button>
					</div>
				</div>
			)}

			<div className="divide-y divide-(--border-subtle) border-t border-(--border-subtle)">
				{events.map((event) => {
					const isBusinessEvent = !["reversal", "correction"].includes(event.event_type);
					const reversed = reversedIds.has(event.event_id);
					const corrected = correctedIds.has(event.event_id);
					const canCorrect = !readOnly && isBusinessEvent && !reversed && !corrected;
					const canReverse = !readOnly && isBusinessEvent && !reversed;
					return (
						<article key={event.event_id} className="py-2.5 text-sm">
							<div className="flex items-start justify-between gap-3">
								<div className="min-w-0">
									<div className="flex flex-wrap items-center gap-2">
										<span className="font-semibold text-(--text-primary)">
											{EVENT_LABELS[event.event_type] ?? event.event_type}
										</span>
										{event.instrument_id != null && (
											<span className="font-medium select-text">{instrumentCaption(labels, event.instrument_id)}</span>
										)}
										<details className="text-(--text-tertiary)">
											<summary className="cursor-pointer">审计编号</summary>
											<span className="select-text break-all font-data">{event.event_id}</span>
										</details>
									</div>
									<p className="mt-0.5 text-(--text-secondary)">{event.note || "无备注"}</p>
									<p className="mt-0.5 font-data tabular-nums text-(--text-tertiary)">
										{event.trade_date}
										{event.executed_at ? ` ${event.executed_at}` : ""} · 净现金 {formatMoney(event.net_cash)} · 数量{" "}
										{formatQuantity(event.quantity)} · 费用 {formatMoney(event.fees)}
									</p>
									{event.corrects_event_id && (
										<p className="mt-0.5 font-data text-(--text-tertiary)">更正自 {event.corrects_event_id}</p>
									)}
									{event.reverses_event_id && (
										<p className="mt-0.5 font-data text-(--text-tertiary)">冲正 {event.reverses_event_id}</p>
									)}
									{reversed && <p className="mt-0.5 text-(--text-tertiary)">已冲正：不再参与重建，原文保留可审计</p>}
									{!reversed && corrected && (
										<>
											<p className="mt-0.5 text-(--text-tertiary)">已更正：按更正事件重建，原文保留可审计</p>
											<p className="mt-0.5 text-(--text-tertiary)">
												可再冲正：冲正原事件将一并废止其更正，用于撤销错误更正
											</p>
										</>
									)}
									{event.attachment_refs.length > 0 && (
										<p className="mt-0.5 text-(--text-tertiary)">附件：{event.attachment_refs.join("、")}</p>
									)}
								</div>
								{(canCorrect || canReverse) && (
									<div className="flex shrink-0 gap-1">
										{canCorrect && (
											<Button
												type="button"
												variant="ghost"
												size="xs"
												aria-label={`更正 ${event.event_id}`}
												onClick={() => onStartCorrection(event)}
											>
												更正
											</Button>
										)}
										{canReverse && (
											<Button
												type="button"
												variant="ghost"
												size="xs"
												aria-label={`冲正 ${event.event_id}`}
												onClick={() => onStartReversal(event)}
											>
												冲正
											</Button>
										)}
									</div>
								)}
							</div>
							<p className="mt-1 break-all font-data text-xs text-(--text-tertiary)">
								<IdentityText value={event.event_hash} />
							</p>
						</article>
					);
				})}
				{events.length === 0 && <p className="py-6 text-center text-xs text-(--text-tertiary)">尚无账户事件</p>}
			</div>
		</section>
	);
}
