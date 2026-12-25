import { queryOptions } from "@tanstack/react-query";
import { listStudyDrafts, researchWorkspaceKeys } from "@/entities/query-clock";
import { type QueryClockKey, toQueryClockParams } from "@/features/shell";
import { closeReadinessKey, fetchCloseReadiness } from "../api/close-readiness";
import { fetchTodaySummary } from "../api/today-summary";

export const todaySummaryKeys = {
	all: ["today", "summary"] as const,
	view: (accountId: string | undefined, watchlistIds: readonly number[], clock: QueryClockKey) =>
		[...todaySummaryKeys.all, accountId ?? "default", watchlistIds, clock] as const,
};

export const todayQueries = {
	summary: (params: {
		readonly accountId: string | undefined;
		readonly watchlistIds: readonly number[];
		readonly clock: QueryClockKey;
	}) =>
		queryOptions({
			queryKey: todaySummaryKeys.view(params.accountId, params.watchlistIds, params.clock),
			queryFn: () => {
				const clockParams = toQueryClockParams(params.clock);
				return fetchTodaySummary({
					accountId: params.accountId,
					watchlistIds: params.watchlistIds,
					...(clockParams ? { asOfDate: clockParams.as_of_date, phase: clockParams.phase } : {}),
				});
			},
			staleTime: 30_000,
		}),
	closeReadiness: (targetDate: string) =>
		queryOptions({
			queryKey: closeReadinessKey(targetDate),
			queryFn: () => fetchCloseReadiness(targetDate),
		}),
	marketAssetLatestDates: () =>
		queryOptions({
			queryKey: closeReadinessKey(""),
			queryFn: () => fetchCloseReadiness(""),
			staleTime: 60_000,
			select: ({ workstationBaseline }) => {
				const stock = workstationBaseline?.scope_through["csi_a_share"] ?? null;
				const etf = workstationBaseline?.scope_through["csi_etf_broad"] ?? null;
				const commonDate = stock && etf ? (stock <= etf ? stock : etf) : (stock ?? etf ?? null);
				return { stock, etf, commonDate };
			},
		}),
	studyDrafts: () =>
		queryOptions({
			queryKey: researchWorkspaceKeys.studyDrafts(),
			queryFn: ({ signal }) => listStudyDrafts(undefined, signal),
			retry: false,
		}),
};
