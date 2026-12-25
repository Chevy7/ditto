import { useQuery } from "@tanstack/react-query";
import { selectQueryClockKey, useQueryClockStore } from "@/features/shell";
import { currentMarketContextKeys, fetchCurrentMarketContext, marketsQueries } from "../queries/markets-queries";

export { currentMarketContextKeys, fetchCurrentMarketContext };

export function useCurrentMarketContext(asOf?: string) {
	const mode = useQueryClockStore((state) => state.mode);
	const asOfDate = useQueryClockStore((state) => state.asOfDate);
	const phase = useQueryClockStore((state) => state.phase);
	const liveDate = useQueryClockStore((state) => state.liveDate);
	const livePhase = useQueryClockStore((state) => state.livePhase);
	const clock = selectQueryClockKey({ mode, asOfDate, phase, liveDate, livePhase });
	return useQuery(marketsQueries.currentContext(asOf, clock));
}
