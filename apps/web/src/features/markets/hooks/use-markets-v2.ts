import { useQuery } from "@tanstack/react-query";
import { useMemo } from "react";
import { type QueryClockKey, selectQueryClockKey, toQueryClockParams, useQueryClockStore } from "@/features/shell";
import { fetchEtfRotation, fetchIndustryHeatmap, fetchMacroQuadrants } from "../api/markets-v2";

function useActiveClockKey(): QueryClockKey {
	const mode = useQueryClockStore((state) => state.mode);
	const asOfDate = useQueryClockStore((state) => state.asOfDate);
	const phase = useQueryClockStore((state) => state.phase);
	const livePhase = useQueryClockStore((state) => state.livePhase);
	return useMemo(() => selectQueryClockKey({ mode, asOfDate, phase, livePhase }), [mode, asOfDate, phase, livePhase]);
}

export const marketsV2Keys = {
	all: ["markets-v2"] as const,
	macro: (lookbackYears: number, clock: QueryClockKey) =>
		[...marketsV2Keys.all, "macro", lookbackYears, clock] as const,
	industry: (clock: QueryClockKey) => [...marketsV2Keys.all, "industry", clock] as const,
	etf: (clock: QueryClockKey) => [...marketsV2Keys.all, "etf", clock] as const,
};

export function useMacroQuadrants(lookbackYears = 10, enabled = true) {
	const clock = useActiveClockKey();
	const clockParams = toQueryClockParams(clock);
	return useQuery({
		queryKey: marketsV2Keys.macro(lookbackYears, clock),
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
		queryKey: marketsV2Keys.industry(clock),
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
		queryKey: marketsV2Keys.etf(clock),
		queryFn: () => fetchEtfRotation(clockParams ? { asOfDate: clockParams.as_of_date, phase: clockParams.phase } : {}),
		enabled,
		staleTime: 60_000,
	});
}
