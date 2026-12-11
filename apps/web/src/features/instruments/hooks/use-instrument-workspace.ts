import { useQuery } from "@tanstack/react-query";
import { type QueryClockKey, selectQueryClockKey, useQueryClockStore } from "@/features/shell";
import { type CapitalProfileRange, fetchCapitalProfile } from "../api/capital-profile";
import {
	type EtfNavRange,
	fetchEtfNav,
	fetchIndicatorSeries,
	type IndicatorSeriesRange,
} from "../api/indicator-overlays";
import {
	fetchInstrumentBars,
	fetchInstrumentIdentity,
	type InstrumentBarRange,
	parseInstrumentId,
} from "../api/instrument-workspace";

function hasValidId(id: string): boolean {
	try {
		parseInstrumentId(id);
		return true;
	} catch {
		return false;
	}
}

function useActiveQueryClockKey(): QueryClockKey {
	const mode = useQueryClockStore((state) => state.mode);
	const asOfDate = useQueryClockStore((state) => state.asOfDate);
	const phase = useQueryClockStore((state) => state.phase);
	const livePhase = useQueryClockStore((state) => state.livePhase);
	return selectQueryClockKey({ mode, asOfDate, phase, livePhase });
}

export const instrumentKeys = {
	all: ["instruments"] as const,
	bars: (id: string, range: InstrumentBarRange, clock?: QueryClockKey) =>
		clock
			? ([...instrumentKeys.all, id, "bars", range, clock] as const)
			: ([...instrumentKeys.all, id, "bars", range] as const),
	detail: (id: string) => [...instrumentKeys.all, id, "identity"] as const,
	indicators: (id: string, range: IndicatorSeriesRange) =>
		[...instrumentKeys.all, id, "indicator-series", range] as const,
	nav: (id: string, range: EtfNavRange, clock?: QueryClockKey) =>
		clock
			? ([...instrumentKeys.all, id, "etf-nav", range, clock] as const)
			: ([...instrumentKeys.all, id, "etf-nav", range] as const),
	profile: (id: string, range: CapitalProfileRange) => [...instrumentKeys.all, id, "capital-profile", range] as const,
};

export function useInstrumentDetail(id: string) {
	return useQuery({
		queryKey: instrumentKeys.detail(id),
		queryFn: () => fetchInstrumentIdentity(id),
		enabled: hasValidId(id),
	});
}

export function useInstrumentChart(id: string, range: InstrumentBarRange) {
	const clock = useActiveQueryClockKey();
	const effectiveRange: InstrumentBarRange =
		range.asOfDate === undefined && clock.mode === "historical" && clock.asOfDate
			? { ...range, asOfDate: clock.asOfDate, phase: clock.phase }
			: range;
	return useQuery({
		queryKey: instrumentKeys.bars(id, effectiveRange, clock),
		queryFn: () => fetchInstrumentBars(id, effectiveRange),
		enabled: hasValidId(id) && effectiveRange.startDate.length > 0 && effectiveRange.endDate.length > 0,
	});
}

export function useIndicatorSeries(id: string, range: IndicatorSeriesRange) {
	return useQuery({
		queryKey: instrumentKeys.indicators(id, range),
		queryFn: () => fetchIndicatorSeries(id, range),
		enabled: hasValidId(id) && range.indicators.length > 0 && range.startDate.length > 0,
	});
}

export function useEtfNav(id: string, range: EtfNavRange) {
	const clock = useActiveQueryClockKey();
	const effectiveRange: EtfNavRange =
		range.asOfDate === undefined && clock.mode === "historical" && clock.asOfDate
			? { ...range, asOfDate: clock.asOfDate, phase: clock.phase }
			: range;
	return useQuery({
		queryKey: instrumentKeys.nav(id, effectiveRange, clock),
		queryFn: () => fetchEtfNav(id, effectiveRange),
		enabled: hasValidId(id) && effectiveRange.startDate.length > 0 && effectiveRange.endDate.length > 0,
	});
}

export function useCapitalProfile(id: string, range: CapitalProfileRange) {
	return useQuery({
		queryKey: instrumentKeys.profile(id, range),
		queryFn: () => fetchCapitalProfile(parseInstrumentId(id), range),
		enabled: hasValidId(id) && range.allowExperimental && range.startDate.length > 0 && range.endDate.length > 0,
	});
}
