import { useQuery } from "@tanstack/react-query";
import { useEffect, useMemo, useState } from "react";
import { type QueryClockKey, selectQueryClockKey, useQueryClockStore } from "@/features/shell";
import type { MarketProjection } from "../api/markets";
import { liveMarketOverviewQueryOptions } from "../queries/live-overview";
import { marketsKeys, marketsQueries } from "../queries/markets-queries";

export { type LiveMarketOverviewQueryConfig, liveMarketOverviewQueryOptions } from "../queries/live-overview";
export { marketsKeys };

function useActiveClockKey(): QueryClockKey {
	const mode = useQueryClockStore((state) => state.mode);
	const asOfDate = useQueryClockStore((state) => state.asOfDate);
	const phase = useQueryClockStore((state) => state.phase);
	const liveDate = useQueryClockStore((state) => state.liveDate);
	const livePhase = useQueryClockStore((state) => state.livePhase);
	return useMemo(
		() => selectQueryClockKey({ mode, asOfDate, phase, liveDate, livePhase }),
		[mode, asOfDate, phase, liveDate, livePhase],
	);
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

export function useMacroOverview(lookbackYears = 10) {
	const clock = useActiveClockKey();
	return useQuery(marketsQueries.macroOverview(lookbackYears, clock));
}

export function useMacroQuadrants(lookbackYears = 10, enabled = true) {
	const clock = useActiveClockKey();
	return useQuery(marketsQueries.macro(lookbackYears, clock, enabled));
}

export function useIndustryHeatmap(projection: MarketProjection = "full") {
	const clock = useActiveClockKey();
	return useQuery(marketsQueries.industry(clock, true, projection));
}

export function useEtfRotation(projection: MarketProjection = "full") {
	const clock = useActiveClockKey();
	return useQuery(marketsQueries.etf(clock, true, projection));
}
