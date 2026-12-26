import { useQuery } from "@tanstack/react-query";
import { useMemo } from "react";
import {
	formatPlanProgressShort,
	type ListSignalPlansParams,
	type SignalPlanDetailResponse,
} from "../api/signal-plans";
import { signalPlanQueries } from "../queries/signal-plan-queries";

export interface UseSignalPlansProgressOptions extends ListSignalPlansParams {
	readonly enabled?: boolean | undefined;
	readonly isReopening?: boolean;
}

/**
 * Shared 7-view multi-fill execution plan progress hook.
 * Every view (Today, Screener, Calendar, Chart, Signals, Risk, Accounts) reads
 * from the exact same TanStack Query cache (`signalPlanKeys.list`) so booking,
 * confirming, withdrawing, or undoing a leg synchronizes immediately across the workspace.
 */
export function useSignalPlansProgress(options: UseSignalPlansProgressOptions = {}) {
	const { enabled = true, accountId, signalDate, instrumentId, status, valuation } = options;
	const params: ListSignalPlansParams = {
		...(valuation ? { valuation } : {}),
		...(accountId ? { accountId } : {}),
		...(signalDate ? { signalDate } : {}),
		...(instrumentId !== undefined ? { instrumentId } : {}),
		...(status ? { status } : {}),
	};

	const query = useQuery(signalPlanQueries.list(params, { enabled, isReopening: options.isReopening }));
	const plans = query.data ?? [];

	const byInstrumentId = useMemo(() => {
		const map = new Map<number, SignalPlanDetailResponse>();
		for (const plan of plans) {
			const existing = map.get(plan.instrument_id);
			// Prefer active/pending/partially_booked/confirmed plan over vetoed when multiple exist
			if (!existing || (existing.status === "vetoed" && plan.status !== "vetoed")) {
				map.set(plan.instrument_id, plan);
			}
		}
		return map;
	}, [plans]);

	const byPlanId = useMemo(() => {
		const map = new Map<string, SignalPlanDetailResponse>();
		for (const plan of plans) {
			map.set(plan.plan_id, plan);
		}
		return map;
	}, [plans]);

	const labelForInstrument = (id: number): string | null => {
		const plan = byInstrumentId.get(id);
		return plan ? formatPlanProgressShort(plan.progress) : null;
	};

	return {
		query,
		plans,
		byInstrumentId,
		byPlanId,
		labelForInstrument,
	};
}
