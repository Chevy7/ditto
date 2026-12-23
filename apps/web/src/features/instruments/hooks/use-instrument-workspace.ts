import { keepPreviousData, useQuery } from "@tanstack/react-query";
import {
	type QueryClockKey,
	type QueryClockPhase,
	selectQueryClockKey,
	toQueryClockParams,
	useQueryClockStore,
} from "@/features/shell";
import { shanghaiTodayIso } from "@/lib/format-market";
import { dateYearsBefore, isValidIsoCalendarDate } from "@/lib/iso-calendar-date";
import { type CapitalProfileRange, fetchCapitalProfile } from "../api/capital-profile";
import {
	type EtfNavRange,
	fetchEtfNav,
	fetchIndicatorSeries,
	type IndicatorSeriesRange,
} from "../api/indicator-overlays";
import {
	adaptFinancialIndicators,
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

export interface FundamentalIndicatorsOptions {
	readonly observeDate?: string | undefined;
	readonly lookbackYears?: number | undefined;
	readonly allowExperimentalData?: boolean | undefined;
}

function resolveEffectiveRiskClock(
	clock: QueryClockKey,
	observeDate?: string,
): { readonly asOfDate: string; readonly phase: QueryClockPhase } | undefined {
	const clockParams = toQueryClockParams(clock);
	const validObserve = observeDate && isValidIsoCalendarDate(observeDate) ? observeDate : undefined;
	if (clockParams && validObserve) {
		if (validObserve < clockParams.as_of_date) {
			return { asOfDate: validObserve, phase: "POST_CLOSE" };
		}
		return { asOfDate: clockParams.as_of_date, phase: clockParams.phase };
	}
	if (clockParams) {
		return { asOfDate: clockParams.as_of_date, phase: clockParams.phase };
	}
	if (validObserve) {
		return { asOfDate: validObserve, phase: "POST_CLOSE" };
	}
	return undefined;
}

/** True when the route segment is a positive integer id; anything else can never resolve. */
export function hasValidId(id: string): boolean {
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
	const liveDate = useQueryClockStore((state) => state.liveDate);
	const livePhase = useQueryClockStore((state) => state.livePhase);
	return selectQueryClockKey({ mode, asOfDate, phase, liveDate, livePhase });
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
	riskProfile: (
		id: string,
		windowDays: number,
		clock: QueryClockKey,
		effectiveClock?: { readonly asOfDate?: string; readonly phase?: QueryClockPhase },
	) =>
		[
			...instrumentKeys.all,
			id,
			"risk-profile",
			windowDays,
			clock,
			effectiveClock?.asOfDate ?? null,
			effectiveClock?.phase ?? null,
		] as const,
	fundamentals: (
		id: string,
		range: FundamentalIndicatorsRequest,
		clock: QueryClockKey,
		effectivePhase?: QueryClockPhase,
	) => [...instrumentKeys.all, id, "fundamentals", range, clock, effectivePhase ?? null] as const,
};

export function useInstrumentDetail(id: string) {
	return useQuery({
		queryKey: instrumentKeys.detail(id),
		queryFn: ({ signal }) => fetchInstrumentIdentity(id, signal),
		enabled: hasValidId(id),
	});
}

export function useInstrumentChart(
	id: string,
	range: InstrumentBarRange,
	options?: { readonly keepPrevious?: boolean | undefined },
) {
	const clock = useActiveQueryClockKey();
	const clockParams = toQueryClockParams(clock);
	const effectiveRange: InstrumentBarRange =
		range.asOfDate === undefined && clockParams
			? { ...range, asOfDate: clockParams.as_of_date, phase: clockParams.phase }
			: range;
	return useQuery({
		queryKey: instrumentKeys.bars(id, effectiveRange, clock),
		queryFn: ({ signal }) => fetchInstrumentBars(id, effectiveRange, signal),
		enabled: hasValidId(id) && effectiveRange.startDate.length > 0 && effectiveRange.endDate.length > 0,
		...(options?.keepPrevious ? { placeholderData: keepPreviousData } : {}),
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

export function useInstrumentRiskProfile(id: string, windowDays = 30, observeDate?: string) {
	const clock = useActiveQueryClockKey();
	const effectiveClock = resolveEffectiveRiskClock(clock, observeDate);
	return useQuery({
		queryKey: instrumentKeys.riskProfile(id, windowDays, clock, effectiveClock),
		queryFn: () =>
			fetchInstrumentRiskProfile(id, {
				windowDays,
				...(effectiveClock ? { asOfDate: effectiveClock.asOfDate, phase: effectiveClock.phase } : {}),
			}),
		enabled: hasValidId(id),
		staleTime: 60_000,
	});
}

export function useInstrumentFundamentals(id: string, options: FundamentalIndicatorsOptions = {}) {
	const clock = useActiveQueryClockKey();
	const effectiveClock = resolveEffectiveRiskClock(clock, options.observeDate);
	const lookbackYears = options.lookbackYears ?? 3;
	const effectiveEnd = effectiveClock?.asOfDate ?? shanghaiTodayIso();
	const effectiveStart = dateYearsBefore(effectiveEnd, lookbackYears);
	const request: FundamentalIndicatorsRequest = {
		startDate: effectiveStart,
		endDate: effectiveEnd,
		...(effectiveClock ? { asOfDate: effectiveClock.asOfDate } : {}),
		allowExperimentalData: options.allowExperimentalData ?? true,
	};
	const filterClock = effectiveClock
		? { mode: "historical" as const, asOfDate: effectiveClock.asOfDate, phase: effectiveClock.phase }
		: { mode: "live" as const, asOfDate: null, phase: clock.phase };
	return useQuery({
		queryKey: instrumentKeys.fundamentals(id, request, clock, effectiveClock?.phase),
		queryFn: () => fetchInstrumentIndicators(id, request),
		select: (data) => adaptFinancialIndicators(data.rows, filterClock),
		enabled: hasValidId(id) && request.startDate.length > 0 && request.endDate.length > 0,
		staleTime: 60_000,
	});
}
