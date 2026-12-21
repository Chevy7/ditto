import { queryOptions } from "@tanstack/react-query";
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
		readonly clockAsOfDate?: string | null | undefined;
	}) =>
		queryOptions({
			queryKey: [
				...screenerKeys.changes(params.observationDate),
				params.clockMode,
				params.clockAsOfDate ?? "",
			] as const,
			queryFn: () => fetchScreenerDailyChanges(params.observationDate),
			enabled: Boolean(params.observationDate),
		}),
};
