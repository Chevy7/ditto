import { useQuery } from "@tanstack/react-query";
import { type QueryClockKey, selectQueryClockKey, toQueryClockParams, useQueryClockStore } from "@/features/shell";
import { type CapitalProfileRange, fetchCapitalProfile } from "../api/capital-profile";
import {
	type EtfNavRange,
	fetchEtfNav,
	fetchIndicatorSeries,
	type IndicatorSeriesRange,
} from "../api/indicator-overlays";
import {
	type FundamentalIndicatorsRequest,
	fetchInstrumentIndicators,
	fetchInstrumentRiskProfile,
} from "../api/instrument-risk";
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

function previousCalendarDay(isoDate: string): string {
	const parsed = new Date(`${isoDate}T00:00:00Z`);
	parsed.setUTCDate(parsed.getUTCDate() - 1);
	return parsed.toISOString().slice(0, 10);
}

/** Clamp indicator-series end date to the active QueryClock daily cutoff. */
export function clampIndicatorEndDate(requestedEnd: string, clock: QueryClockKey): string {
	if (clock.mode !== "historical" || !clock.asOfDate) return requestedEnd;
	const dailyBound = clock.phase === "PRE_OPEN" ? previousCalendarDay(clock.asOfDate) : clock.asOfDate;
	if (!requestedEnd) return dailyBound;
	return requestedEnd <= dailyBound ? requestedEnd : dailyBound;
}

export const instrumentKeys = {
	all: ["instruments"] as const,
	bars: (id: string, range: InstrumentBarRange, clock?: QueryClockKey) =>
		clock
			? ([...instrumentKeys.all, id, "bars", range, clock] as const)
			: ([...instrumentKeys.all, id, "bars", range] as const),
	detail: (id: string) => [...instrumentKeys.all, id, "identity"] as const,
	indicators: (id: string, range: IndicatorSeriesRange, clock?: QueryClockKey) =>
		clock
			? ([...instrumentKeys.all, id, "indicator-series", range, clock] as const)
			: ([...instrumentKeys.all, id, "indicator-series", range] as const),
	nav: (id: string, range: EtfNavRange, clock?: QueryClockKey) =>
		clock
			? ([...instrumentKeys.all, id, "etf-nav", range, clock] as const)
			: ([...instrumentKeys.all, id, "etf-nav", range] as const),
	profile: (id: string, range: CapitalProfileRange) => [...instrumentKeys.all, id, "capital-profile", range] as const,
	riskProfile: (id: string, windowDays: number, clock: QueryClockKey) =>
		[...instrumentKeys.all, id, "risk-profile", windowDays, clock] as const,
	fundamentals: (id: string, range: FundamentalIndicatorsRequest, clock: QueryClockKey) =>
		[...instrumentKeys.all, id, "fundamentals", range, clock] as const,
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
	const clockParams = toQueryClockParams(clock);
	const effectiveRange: InstrumentBarRange =
		range.asOfDate === undefined && clockParams
			? { ...range, asOfDate: clockParams.as_of_date, phase: clockParams.phase }
			: range;
	return useQuery({
		queryKey: instrumentKeys.bars(id, effectiveRange, clock),
		queryFn: () => fetchInstrumentBars(id, effectiveRange),
		enabled: hasValidId(id) && effectiveRange.startDate.length > 0 && effectiveRange.endDate.length > 0,
	});
}

export function useIndicatorSeries(id: string, range: IndicatorSeriesRange) {
	const clock = useActiveQueryClockKey();
	const effectiveEndDate = clampIndicatorEndDate(range.endDate, clock);
	const effectiveRange: IndicatorSeriesRange =
		effectiveEndDate !== range.endDate ? { ...range, endDate: effectiveEndDate } : range;
	const withinBounds =
		effectiveRange.startDate.length > 0 &&
		effectiveRange.endDate.length > 0 &&
		effectiveRange.endDate >= effectiveRange.startDate;
	return useQuery({
		queryKey: instrumentKeys.indicators(id, effectiveRange, clock),
		queryFn: () => fetchIndicatorSeries(id, effectiveRange),
		enabled: hasValidId(id) && effectiveRange.indicators.length > 0 && withinBounds,
	});
}

export function useEtfNav(id: string, range: EtfNavRange) {
	const clock = useActiveQueryClockKey();
	const clockParams = toQueryClockParams(clock);
	const effectiveRange: EtfNavRange =
		range.asOfDate === undefined && clockParams
			? { ...range, asOfDate: clockParams.as_of_date, phase: clockParams.phase }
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

export function useInstrumentRiskProfile(id: string, windowDays = 30) {
	const clock = useActiveQueryClockKey();
	const clockParams = toQueryClockParams(clock);
	return useQuery({
		queryKey: instrumentKeys.riskProfile(id, windowDays, clock),
		queryFn: () =>
			fetchInstrumentRiskProfile(id, {
				windowDays,
				...(clockParams ? { asOfDate: clockParams.as_of_date, phase: clockParams.phase } : {}),
			}),
		enabled: hasValidId(id),
		staleTime: 60_000,
	});
}

export function useInstrumentFundamentals(id: string, range: FundamentalIndicatorsRequest) {
	const clock = useActiveQueryClockKey();
	const effectiveAsOf = range.asOfDate ?? (clock.mode === "historical" && clock.asOfDate ? clock.asOfDate : undefined);
	const effectiveEnd = clampIndicatorEndDate(range.endDate, clock);
	const effectiveRange: FundamentalIndicatorsRequest = {
		...range,
		endDate: effectiveEnd,
		...(effectiveAsOf ? { asOfDate: effectiveAsOf } : {}),
	};
	return useQuery({
		queryKey: instrumentKeys.fundamentals(id, effectiveRange, clock),
		queryFn: () => fetchInstrumentIndicators(id, effectiveRange),
		enabled: hasValidId(id) && effectiveRange.startDate.length > 0 && effectiveRange.endDate.length > 0,
		staleTime: 60_000,
	});
}
