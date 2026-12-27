import { queryOptions } from "@tanstack/react-query";
import type { QueryClockPhase } from "@/features/shell";
import { fetchScreenerDailyChanges, listWatchedScreeners, screenerKeys } from "../api/screener";

export const screenerQueries = {
	watched: (enabledOnly = true) =>
		queryOptions({
			queryKey: screenerKeys.watched(enabledOnly),
			queryFn: () => listWatchedScreeners(enabledOnly),
		}),
	dailyChanges: (params: {
		readonly observationDate: string;
		readonly clockMode: string;
		readonly phase: QueryClockPhase | null;
		readonly clockAsOfDate?: string | null | undefined;
	}) =>
		queryOptions({
			queryKey: [
				...screenerKeys.changes(params.observationDate),
				params.clockMode,
				params.phase,
				params.clockAsOfDate ?? "",
			] as const,
			queryFn: () => fetchScreenerDailyChanges(params.observationDate, undefined, params.phase ?? undefined),
			enabled: Boolean(params.observationDate && params.phase),
		}),
};
