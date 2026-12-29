import type { TodaySignalRowResponse } from "../api/signal-packages";
import type { SignalPlanDetailResponse } from "../api/signal-plans";

/** Null means the standalone veto cannot be verified for this account and clock. */
export type QueueRow =
	| TodaySignalRowResponse
	| (Omit<TodaySignalRowResponse, "is_vetoed" | "veto_reason_code"> & {
			readonly is_vetoed: null;
			readonly veto_reason_code: null;
	  });

export function encodeSignalIds(ids: readonly string[]) {
	return ids.map((id) => encodeURIComponent(id)).join(",");
}

/** Old plans may lack a signal ID. Match both directions against the full package, before filtering. */
export function indexSignalPlans(rows: readonly QueueRow[], plans: readonly SignalPlanDetailResponse[]) {
	const unresolved = new Set<string>();
	const bySignal = new Map<string, SignalPlanDetailResponse>();
	const byPlan = new Map<string, QueueRow>();
	const byInstrument = new Map<number, QueueRow[]>();
	for (const row of rows) {
		const group = byInstrument.get(row.instrument_id);
		if (group) group.push(row);
		else byInstrument.set(row.instrument_id, [row]);
	}
	const matches = new Map<QueueRow, SignalPlanDetailResponse[]>();
	for (const plan of plans) {
		const candidates = (byInstrument.get(plan.instrument_id) ?? []).filter(
			(row) =>
				row.signal_date === plan.signal_date &&
				(plan.signal_id ? plan.signal_id === row.signal_id : !plan.strategy_id || plan.strategy_id === row.strategy_id),
		);
		for (const candidate of candidates) unresolved.add(candidate.signal_id);
		const row = candidates[0];
		if (
			!row ||
			candidates.length !== 1 ||
			((row.direction === "buy" || row.direction === "sell") && row.direction !== plan.side)
		)
			continue;
		const existing = matches.get(row);
		if (existing) existing.push(plan);
		else matches.set(row, [plan]);
	}
	for (const [row, possible] of matches) {
		const exact = possible.filter((plan) => plan.signal_id === row.signal_id);
		const [plan, other] = exact.length ? exact : possible;
		if (!plan || other) continue;
		bySignal.set(row.signal_id, plan);
		unresolved.delete(row.signal_id);
		byPlan.set(plan.plan_id, row);
	}
	return { bySignal, byPlan, unresolved };
}
export function needsSignalReview(row: QueueRow, plan: SignalPlanDetailResponse | null) {
	if (row.is_vetoed || plan?.status === "vetoed") return false;
	if (!plan) return true;
	const p = plan.progress;
	return p.confirmed_pending_shares > 0 || (p.actionable_remaining_shares ?? p.remaining_shares) > 0;
}
