import { useQuery } from "@tanstack/react-query";
import { useMemo } from "react";
import { type QueryClockKey, selectQueryClockKey, toQueryClockParams, useQueryClockStore } from "@/features/shell";
import { readLocalWatchlist } from "@/lib/local-watchlist";
import { fetchTodaySummary, type HomeAccountOption, resolveHomeAccountId } from "../api/today-summary";

export const todaySummaryKeys = {
	all: ["today", "summary"] as const,
	view: (accountId: string | undefined, watchlistIds: readonly number[], clock: QueryClockKey) =>
		[...todaySummaryKeys.all, accountId ?? "default", watchlistIds, clock] as const,
};

export function useTodaySummary(defaultHomeAccount: string, availableAccounts: readonly HomeAccountOption[] = []) {
	const mode = useQueryClockStore((state) => state.mode);
	const asOfDate = useQueryClockStore((state) => state.asOfDate);
	const phase = useQueryClockStore((state) => state.phase);
	const liveDate = useQueryClockStore((state) => state.liveDate);
	const livePhase = useQueryClockStore((state) => state.livePhase);
	const clock = useMemo(
		() => selectQueryClockKey({ mode, asOfDate, phase, liveDate, livePhase }),
		[mode, asOfDate, phase, liveDate, livePhase],
	);
	const clockParams = toQueryClockParams(clock);
	const watchlistIds = useMemo(() => readLocalWatchlist(), []);
	const accountId = useMemo(
		() => resolveHomeAccountId(defaultHomeAccount, availableAccounts),
		[defaultHomeAccount, availableAccounts],
	);

	return useQuery({
		queryKey: todaySummaryKeys.view(accountId, watchlistIds, clock),
		queryFn: () =>
			fetchTodaySummary({
				accountId,
				watchlistIds,
				...(clockParams ? { asOfDate: clockParams.as_of_date, phase: clockParams.phase } : {}),
			}),
		staleTime: 30_000,
	});
}
