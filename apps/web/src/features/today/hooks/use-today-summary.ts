import { useQuery } from "@tanstack/react-query";
import { useMemo } from "react";
import { instrumentEntityQueries } from "@/entities/instrument";
import { selectQueryClockKey, useQueryClockStore } from "@/features/shell";
import { type HomeAccountOption, resolveHomeAccountId } from "../api/today-summary";
import { todayQueries, todaySummaryKeys } from "../queries/today-queries";

export { todaySummaryKeys };

export function useTodaySummary(
	defaultHomeAccount: string,
	availableAccounts: readonly HomeAccountOption[] = [],
	accountsReady = true,
) {
	const mode = useQueryClockStore((state) => state.mode);
	const asOfDate = useQueryClockStore((state) => state.asOfDate);
	const phase = useQueryClockStore((state) => state.phase);
	const liveDate = useQueryClockStore((state) => state.liveDate);
	const livePhase = useQueryClockStore((state) => state.livePhase);
	const clock = useMemo(
		() => selectQueryClockKey({ mode, asOfDate, phase, liveDate, livePhase }),
		[mode, asOfDate, phase, liveDate, livePhase],
	);
	const watchlistQuery = useQuery(instrumentEntityQueries.watchlistItems({ staleTime: 30_000 }));
	const watchlistIds = useMemo(
		() => (watchlistQuery.data ?? []).map((item) => item.instrument_id),
		[watchlistQuery.data],
	);
	const accountId = useMemo(
		() => resolveHomeAccountId(defaultHomeAccount, availableAccounts),
		[defaultHomeAccount, availableAccounts],
	);

	const summaryQuery = useQuery(
		todayQueries.summary({
			enabled: accountsReady && !watchlistQuery.isPending,
			accountId,
			watchlistIds,
			clock,
		}),
	);
	return { summaryQuery, watchlistQuery };
}
