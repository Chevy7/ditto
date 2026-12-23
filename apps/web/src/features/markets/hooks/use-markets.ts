import { queryOptions, useQuery } from "@tanstack/react-query";
import { useEffect, useMemo, useState } from "react";
import { type QueryClockKey, selectQueryClockKey, toQueryClockParams, useQueryClockStore } from "@/features/shell";
import { fetchEtfRotation, fetchIndustryHeatmap, fetchLiveMarketOverview, fetchMacroQuadrants } from "../api/markets";

function useActiveClockKey(): QueryClockKey {
	const mode = useQueryClockStore((state) => state.mode);
	const asOfDate = useQueryClockStore((state) => state.asOfDate);
	const phase = useQueryClockStore((state) => state.phase);
	const livePhase = useQueryClockStore((state) => state.livePhase);
	return useMemo(() => selectQueryClockKey({ mode, asOfDate, phase, livePhase }), [mode, asOfDate, phase, livePhase]);
}

function useDocumentVisible(): boolean {
	const [visible, setVisible] = useState<boolean>(() =>
		typeof document === "undefined" ? true : document.visibilityState === "visible",
	);
	useEffect(() => {
		if (typeof document === "undefined") return;
		const onChange = () => {
			setVisible(document.visibilityState === "visible");
		};
		document.addEventListener("visibilitychange", onChange);
		return () => {
			document.removeEventListener("visibilitychange", onChange);
		};
	}, []);
	return visible;
}

export const marketsKeys = {
	all: ["markets-v2"] as const,
	macro: (lookbackYears: number, clock: QueryClockKey) => [...marketsKeys.all, "macro", lookbackYears, clock] as const,
	industry: (clock: QueryClockKey) => [...marketsKeys.all, "industry", clock] as const,
	etf: (clock: QueryClockKey) => [...marketsKeys.all, "etf", clock] as const,
	liveOverview: () => [...marketsKeys.all, "live-overview"] as const,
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
		queryKey: marketsKeys.liveOverview(),
		queryFn: fetchLiveMarketOverview,
		enabled,
		staleTime: 7_500,
		refetchOnWindowFocus: false,
		refetchIntervalInBackground: false,
		refetchInterval: enabled && pollWhenVisible ? intervalMs : false,
	});
}

export function useLiveMarketOverview(enabled = true) {
	const clockMode = useQueryClockStore((state) => state.mode);
	const isVisible = useDocumentVisible();
	const isLiveActive = enabled && clockMode === "live";
	return useQuery(
		liveMarketOverviewQueryOptions({
			enabled: isLiveActive,
			pollWhenVisible: isVisible,
			refetchIntervalMs: 10_000,
		}),
	);
}

export function useMacroQuadrants(lookbackYears = 10, enabled = true) {
	const clock = useActiveClockKey();
	const clockParams = toQueryClockParams(clock);
	return useQuery({
		queryKey: marketsKeys.macro(lookbackYears, clock),
		queryFn: () =>
			fetchMacroQuadrants({
				lookbackYears,
				...(clockParams ? { asOfDate: clockParams.as_of_date, phase: clockParams.phase } : {}),
			}),
		enabled,
		staleTime: 60_000,
	});
}

export function useIndustryHeatmap(enabled = true) {
	const clock = useActiveClockKey();
	const clockParams = toQueryClockParams(clock);
	return useQuery({
		queryKey: marketsKeys.industry(clock),
		queryFn: () =>
			fetchIndustryHeatmap(clockParams ? { asOfDate: clockParams.as_of_date, phase: clockParams.phase } : {}),
		enabled,
		staleTime: 60_000,
	});
}

export function useEtfRotation(enabled = true) {
	const clock = useActiveClockKey();
	const clockParams = toQueryClockParams(clock);
	return useQuery({
		queryKey: marketsKeys.etf(clock),
		queryFn: () => fetchEtfRotation(clockParams ? { asOfDate: clockParams.as_of_date, phase: clockParams.phase } : {}),
		enabled,
		staleTime: 60_000,
	});
}
