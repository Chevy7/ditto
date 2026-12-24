import { useQuery } from "@tanstack/react-query";
import {
	type QueryClockKey,
	type QueryClockPhase,
	selectQueryClockKey,
	toQueryClockParams,
	useQueryClockStore,
} from "@/features/shell";
import { fetchMarketContext, type MarketContext } from "../api/market-evidence";

export const currentMarketContextKeys = {
	all: ["market-evidence", "context"] as const,
	current: (asOf?: string, clock?: QueryClockKey) =>
		clock
			? ([...currentMarketContextKeys.all, asOf ?? "current", clock] as const)
			: ([...currentMarketContextKeys.all, asOf ?? "current"] as const),
};

/**
 * Bind the market-context scope with PIT cutoffs, letting the server resolve the
 * observed source-snapshot set.
 */
export async function fetchCurrentMarketContext(
	asOf = new Date().toISOString(),
	clock?: { readonly asOfDate: string; readonly phase: QueryClockPhase },
): Promise<MarketContext> {
	return fetchMarketContext({
		asOf,
		sourceSnapshotIds: [],
		...(clock ? { asOfDate: clock.asOfDate, phase: clock.phase } : {}),
	});
}

export function useCurrentMarketContext(asOf?: string) {
	const mode = useQueryClockStore((state) => state.mode);
	const asOfDate = useQueryClockStore((state) => state.asOfDate);
	const phase = useQueryClockStore((state) => state.phase);
	const liveDate = useQueryClockStore((state) => state.liveDate);
	const livePhase = useQueryClockStore((state) => state.livePhase);
	const clock = selectQueryClockKey({ mode, asOfDate, phase, liveDate, livePhase });
	const clockParams = toQueryClockParams(clock);
	const historicalClock = clockParams ? { asOfDate: clockParams.as_of_date, phase: clockParams.phase } : undefined;
	const effectiveAsOf =
		asOf ??
		(historicalClock
			? `${historicalClock.asOfDate}T${historicalClock.phase === "PRE_OPEN" ? "01:00:00Z" : "12:30:00Z"}`
			: undefined);
	return useQuery({
		queryKey: currentMarketContextKeys.current(asOf, clock),
		queryFn: () => fetchCurrentMarketContext(effectiveAsOf, historicalClock),
		staleTime: 60_000,
	});
}
