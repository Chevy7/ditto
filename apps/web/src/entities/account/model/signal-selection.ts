import type { TodaySignalRowResponse as QueueRow } from "../api/signal-packages";
import type { SignalPlanDetailResponse } from "../api/signal-plans";

export function encodeSignalIds(ids: readonly string[]) {
	return ids.map((id) => encodeURIComponent(id)).join(",");
}

/** Match only the original date, instrument and signal. Older plans may lack signal IDs. */
export function resolveSignalPlan(row: QueueRow, plans: readonly SignalPlanDetailResponse[]) {
	const same = plans.filter((p) => p.instrument_id === row.instrument_id && p.signal_date === row.signal_date);
	const byId = same.find((p) => p.signal_id === row.signal_id);
	if (byId) return byId;
	const legacy = same.filter((p) => !p.signal_id);
	const byStrategy = legacy.filter((p) => p.strategy_id === row.strategy_id);
	if (byStrategy.length === 1) return byStrategy[0] ?? null;
	if (same.length === 1 && legacy[0] && !legacy[0].strategy_id) return legacy[0];
	return null;
}
export function needsSignalReview(row: QueueRow, plan: SignalPlanDetailResponse | null) {
	if (row.is_vetoed || plan?.status === "vetoed") return false;
	if (!plan) return true;
	const p = plan.progress;
	return p.confirmed_pending_shares > 0 || (p.actionable_remaining_shares ?? p.remaining_shares) > 0;
}
