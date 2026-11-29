import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { useMemo } from "react";
import { fetchSystemCatalogAssets, fetchSystemSourceHealth, systemOverviewKeys } from "../api/system-overview";

const PLATFORM_OVERVIEW_STALE_TIME_MS = 30_000;

export function useSystemOverview(tradeDate?: string) {
	const assets = useQuery({
		queryKey: systemOverviewKeys.assets(),
		queryFn: fetchSystemCatalogAssets,
		staleTime: PLATFORM_OVERVIEW_STALE_TIME_MS,
	});
	const datasetIds = useMemo(
		() => [...new Set((assets.data ?? []).map((asset) => asset.datasetId))].sort(),
		[assets.data],
	);
	const scope = useMemo(() => ({ datasetIds: [], ...(tradeDate ? { tradeDate } : {}) }), [tradeDate]);

	return {
		assets,
		datasetIds,
		sourceHealth: useQuery({
			queryKey: systemOverviewKeys.sourceHealth(scope),
			queryFn: () => fetchSystemSourceHealth(scope),
			placeholderData: keepPreviousData,
			staleTime: PLATFORM_OVERVIEW_STALE_TIME_MS,
		}),
	};
}
