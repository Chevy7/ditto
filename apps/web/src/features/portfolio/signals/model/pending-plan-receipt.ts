import type { ManualAccountEvent, SignalPlanDetailResponse } from "@/entities/account";

export type LedgerReceipt = {
	readonly kind: "ledger";
	readonly key: string;
	readonly eventId?: string;
	readonly planId: string;
	readonly version: number;
} & (
	| { readonly targetLegId: string }
	| {
			readonly targetLegId: null;
			readonly legSequence: number;
			readonly shares: number;
			readonly price: string;
			readonly executedAt: string;
	  }
);

export interface FillReceipt {
	readonly kind: "create" | "confirm";
	readonly planId: string;
	readonly version: number;
	readonly draftVersion: number;
	readonly shares: number;
	readonly price: number;
	readonly executedAt: string;
}

export type PendingPlanReceipt =
	| LedgerReceipt
	| FillReceipt
	| { readonly kind: "submitting"; readonly intent: LedgerReceipt | FillReceipt };

export interface PlanReceiptBinding {
	readonly pending: PendingPlanReceipt | null;
	readonly update: (receipt: PendingPlanReceipt | null) => void;
}

export function matchesFillReceipt(receipt: FillReceipt, plan: SignalPlanDetailResponse, signalId: string) {
	if (plan.plan_id !== receipt.planId || plan.plan_version !== receipt.version) return false;
	// Only an existing, uniquely resolved legacy plan can lack a signal ID.
	if (plan.signal_id !== signalId && (receipt.draftVersion === 0 || plan.signal_id)) return false;
	const pending = plan.confirmed_pending;
	if (receipt.kind === "create") return !pending && !plan.legs.length;
	return (
		pending?.shares === receipt.shares &&
		Number(pending.price) === receipt.price &&
		pending.executed_at === receipt.executedAt
	);
}

export function matchLedgerReceipt(
	receipt: LedgerReceipt,
	plan: SignalPlanDetailResponse,
	signalId: string,
	events: readonly ManualAccountEvent[],
) {
	const matches = events.filter(
		(event) =>
			event.account_id === plan.account_id && event.account_kind === "manual" && event.idempotency_key === receipt.key,
	);
	const event = matches.length === 1 ? matches[0] : null;
	if (
		!event ||
		event.trade_date !== plan.earliest_executable_date ||
		(receipt.eventId !== undefined && receipt.eventId !== event.event_id)
	)
		return null;
	if (receipt.targetLegId !== null) {
		const leg = plan.legs.find((row) => row.leg_id === receipt.targetLegId);
		if (
			leg?.status !== "reversed" ||
			event.event_type !== "reversal" ||
			leg.manual_entry_id !== event.reverses_event_id ||
			leg.reversal_entry_id !== event.event_id
		)
			return null;
		return { event, leg };
	}
	if (event.event_type !== plan.side || event.instrument_id !== plan.instrument_id || event.signal_id !== signalId)
		return null;
	const leg = plan.legs.find((row) => row.manual_entry_id === event.event_id);
	if (
		!leg ||
		leg.leg_seq !== receipt.legSequence ||
		leg.shares !== receipt.shares ||
		Number(leg.price) !== Number(receipt.price) ||
		leg.executed_at !== receipt.executedAt ||
		leg.shares !== Number(event.quantity) ||
		Number(leg.price) !== Number(event.price) ||
		leg.executed_at !== event.executed_at
	)
		return null;
	return { event, leg };
}
