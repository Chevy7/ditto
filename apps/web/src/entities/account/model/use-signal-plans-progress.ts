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
	const plans =
		enabled && (!valuation?.historical || (query.isSuccess && query.fetchStatus === "idle")) ? (query.data ?? []) : [];

	const byInstrumentId = useMemo(() => {
		const map = new Map<number, SignalPlanDetailResponse>();
		const ambiguous = new Set<number>();
		for (const plan of plans) {
			const id = plan.instrument_id;
			const existing = map.get(id);
			if (!existing) {
				map.set(id, plan);
				continue;
			}
			const due = valuation?.asOfDate;
			if (due && existing.earliest_executable_date !== plan.earliest_executable_date) {
				if (existing.earliest_executable_date === due) continue;
				if (plan.earliest_executable_date === due) {
					map.set(id, plan);
					ambiguous.delete(id);
					continue;
				}
			}
			ambiguous.add(id);
		}
		for (const id of ambiguous) map.delete(id);
		return map;
	}, [plans, valuation?.asOfDate]);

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
