import { queryOptions } from "@tanstack/react-query";
import type { QueryClockPhase } from "@/entities/query-clock";
import { fetchTodaySignals, signalsKeys } from "../api/signal-packages";
export const signalPackageQuery = (params: {
	readonly signalDate: string;
	readonly resolveLatest?: boolean;
	readonly manualAccountId?: string | undefined;
	readonly paperAccountId?: string | undefined;
	readonly strategyId?: string | undefined;
	readonly clockMode: string;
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
			params.resolveLatest ?? false,
		] as const,
		queryFn: () =>
			fetchTodaySignals({
				...(params.resolveLatest ? { resolveLatest: true } : {}),
				asOfDate: params.clockAsOfDate,
				phase: params.phase,
				signalDate: params.signalDate,
				manualAccountId: params.manualAccountId,
				paperAccountId: params.paperAccountId,
				strategyId: params.strategyId,
			}),
		enabled: Boolean(params.signalDate),
	});
