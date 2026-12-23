import { queryOptions } from "@tanstack/react-query";
import { fetchLiveMarketOverview } from "../api/markets";
import { toLiveMarketOverviewViewModel } from "../model/live-overview";

export const liveOverviewKeys = {
	all: ["markets-v2", "live-overview"] as const,
};

export interface LiveMarketOverviewQueryConfig {
	readonly enabled?: boolean;
	readonly pollWhenVisible?: boolean;
	readonly refetchIntervalMs?: number;
}

export function liveMarketOverviewQueryOptions(config: LiveMarketOverviewQueryConfig = {}) {
	const enabled = config.enabled ?? true;
	const pollWhenVisible = config.pollWhenVisible ?? true;
	const intervalMs = config.refetchIntervalMs ?? 10_000;
	return queryOptions({
		queryKey: liveOverviewKeys.all,
		queryFn: fetchLiveMarketOverview,
		select: toLiveMarketOverviewViewModel,
		enabled,
		staleTime: 7_500,
		refetchOnWindowFocus: false,
		refetchIntervalInBackground: false,
		refetchInterval: enabled && pollWhenVisible ? intervalMs : false,
	});
}
