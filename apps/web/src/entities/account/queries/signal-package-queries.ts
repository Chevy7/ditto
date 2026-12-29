import { queryOptions } from "@tanstack/react-query";
import type { QueryClockMode, QueryClockPhase } from "@/entities/query-clock";
import { fetchTodaySignals, signalsKeys } from "../api/signal-packages";

// Standalone vetoes are latest-only, and span all accounts when manual_account_id is omitted.
// Versioned plan status remains available separately through useSignalPlansProgress.
function withoutStandaloneVetoes(data: Awaited<ReturnType<typeof fetchTodaySignals>>) {
	return {
		...data,
		veto_count: null,
		signals: data.signals.map((row) => ({ ...row, is_vetoed: null, veto_reason_code: null })),
	};
}

export const signalPackageQuery = (params: {
	readonly signalDate: string;
	readonly isLatestVisible?: boolean;
	readonly isReopening?: boolean;
	readonly manualAccountId?: string | undefined;
	readonly paperAccountId?: string | undefined;
	readonly strategyId?: string | undefined;
	readonly clockMode: QueryClockMode;
	readonly clockAsOfDate: string;
	readonly phase: QueryClockPhase;
}) =>
	queryOptions({
		queryKey: [
			...signalsKeys.today({
				signalDate: params.signalDate,
				manualAccountId: params.manualAccountId,
				paperAccountId: params.paperAccountId,
				strategyId: params.strategyId,
			}),
			params.clockMode,
			params.clockAsOfDate,
			params.phase,
			params.isLatestVisible ?? false,
		] as const,
		queryFn: async ({ signal }) => {
			const data = await fetchTodaySignals(
				{
					...(params.isLatestVisible ? { isLatestVisible: true } : {}),
					asOfDate: params.clockAsOfDate,
					phase: params.phase,
					signalDate: params.signalDate,
					manualAccountId: params.manualAccountId,
					paperAccountId: params.paperAccountId,
					strategyId: params.strategyId,
				},
				signal,
			);
			return params.clockMode === "live" && params.manualAccountId ? data : withoutStandaloneVetoes(data);
		},
		...(params.isLatestVisible ? { staleTime: 0 } : {}),
		enabled: Boolean(params.signalDate),
		refetchOnMount: params.isReopening ? "always" : true,
	});
