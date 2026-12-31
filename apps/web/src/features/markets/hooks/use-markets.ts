import { useQuery } from "@tanstack/react-query";
import { useEffect, useMemo, useState } from "react";
import { type QueryClockKey, selectQueryClockKey, useQueryClockStore } from "@/features/shell";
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

const OVERVIEW_DWELL_MS = 100;

function useOverviewBudget(clock: QueryClockKey, active: boolean) {
	const [elapsed, setElapsed] = useState<QueryClockKey>();
	useEffect(() => {
		if (!active) return;
		const timer = window.setTimeout(() => setElapsed(clock), OVERVIEW_DWELL_MS);
		return () => window.clearTimeout(timer);
	}, [clock, active]);
	return active && elapsed === clock;
}

export function useMarketOverviewQueries(lookbackYears: number) {
	const clock = useActiveClockKey();
	const visible = useDocumentVisible();
	const settled = useOverviewBudget(clock, visible && !!clock.asOfDate);
	// Breadth drives the verdict. Let it render before the two independent scans,
	// but never let a stalled breadth request hold them past one interaction budget.
	const industryQuery = useQuery(marketsQueries.industry(clock, settled, "overview"));
	const stalled = useOverviewBudget(clock, settled && industryQuery.isPending);
	const enabled = settled && (!industryQuery.isPending || stalled);
	const macroQuery = useQuery(marketsQueries.macroOverview(lookbackYears, clock, enabled));
	const etfQuery = useQuery(marketsQueries.etf(clock, enabled, "overview"));
	return { hasClock: !!clock.asOfDate, macroQuery, industryQuery, etfQuery };
}

export function useMacroQuadrants(lookbackYears = 10, enabled = true) {
	const clock = useActiveClockKey();
	return useQuery(marketsQueries.macro(lookbackYears, clock, enabled));
}

export function useIndustryHeatmap() {
	const clock = useActiveClockKey();
	return useQuery(marketsQueries.industry(clock));
}

export function useEtfRotation() {
	const clock = useActiveClockKey();
	return useQuery(marketsQueries.etf(clock));
}
