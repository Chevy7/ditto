import { useQuery } from "@tanstack/react-query";
import { createContext, useContext } from "react";
import {
	type QueryClockKey,
	type QueryClockPhase,
	selectQueryClockKey,
	toQueryClockParams,
	useQueryClockStore,
} from "@/features/shell";
import { shanghaiTodayIso } from "@/lib/format-market";
import { dateYearsBefore, isValidIsoCalendarDate } from "@/lib/iso-calendar-date";
import type { CapitalProfileRange } from "../api/capital-profile";
import type { EtfNavRange, IndicatorSeriesRange } from "../api/indicator-overlays";
import type { FundamentalIndicatorsRequest } from "../api/instrument-risk";
import { type InstrumentBarRange, parseInstrumentId } from "../api/instrument-workspace";
import { instrumentKeys, instrumentQueries } from "../queries/instrument-queries";

export { instrumentKeys };

export interface FundamentalIndicatorsOptions {
	readonly observeDate?: string | undefined;
	readonly lookbackYears?: number | undefined;
}

function resolveEffectiveRiskClock(
	clock: QueryClockKey,
	observeDate?: string,
): { readonly asOfDate: string; readonly phase: QueryClockPhase } | undefined {
	const clockParams = toQueryClockParams(clock);
	const validObserve = observeDate && isValidIsoCalendarDate(observeDate) ? observeDate : undefined;
	if (clockParams && validObserve && validObserve < clockParams.as_of_date) {
		return { asOfDate: validObserve, phase: "POST_CLOSE" };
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

export const InstrumentSourceClock = createContext<QueryClockKey | null>(null);
export function useActiveQueryClockKey(): QueryClockKey {
	const source = useContext(InstrumentSourceClock);

	const mode = useQueryClockStore((state) => state.mode);
	const asOfDate = useQueryClockStore((state) => state.asOfDate);
	const phase = useQueryClockStore((state) => state.phase);
	const liveDate = useQueryClockStore((state) => state.liveDate);
	const livePhase = useQueryClockStore((state) => state.livePhase);
	const global = selectQueryClockKey({ mode, asOfDate, phase, liveDate, livePhase });
	if (!source?.asOfDate) return global;
	if (
		global.mode === "historical" &&
		global.asOfDate &&
		(global.asOfDate < source.asOfDate || (global.asOfDate === source.asOfDate && global.phase === "PRE_OPEN"))
	)
		return global;
	if (
		source.mode === "live" &&
		global.mode === "live" &&
		source.asOfDate === global.asOfDate &&
		source.phase === global.phase
	)
		return global;
	return { ...source, mode: "historical" };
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

export function useInstrumentDetail(id: string) {
	return useQuery(instrumentQueries.detail(id, { enabled: hasValidId(id) }));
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
	return useQuery(
		instrumentQueries.bars(id, effectiveRange, clock, {
			enabled: hasValidId(id) && effectiveRange.startDate.length > 0 && effectiveRange.endDate.length > 0,
			keepPrevious: options?.keepPrevious,
		}),
	);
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
	return useQuery(
		instrumentQueries.indicators(id, effectiveRange, clock, {
			enabled: hasValidId(id) && effectiveRange.indicators.length > 0 && withinBounds,
		}),
	);
}

export function useEtfNav(id: string, range: EtfNavRange) {
	const clock = useActiveQueryClockKey();
	const clockParams = toQueryClockParams(clock);
	const effectiveRange: EtfNavRange =
		range.asOfDate === undefined && clockParams
			? { ...range, asOfDate: clockParams.as_of_date, phase: clockParams.phase }
			: range;
	return useQuery(
		instrumentQueries.etfNav(id, effectiveRange, clock, {
			enabled: hasValidId(id) && effectiveRange.startDate.length > 0 && effectiveRange.endDate.length > 0,
		}),
	);
}

export function useCapitalProfile(id: string, range: CapitalProfileRange) {
	const clock = useActiveQueryClockKey();
	const clockParams = toQueryClockParams(clock);
	const effectiveRange: CapitalProfileRange =
		range.asOfDate === undefined && clockParams
			? { ...range, asOfDate: clockParams.as_of_date, phase: clockParams.phase }
			: range;
	return useQuery(
		instrumentQueries.capitalProfile(id, effectiveRange, clock, {
			enabled: hasValidId(id) && effectiveRange.startDate.length > 0 && effectiveRange.endDate.length > 0,
		}),
	);
}

export function useInstrumentRiskProfile(id: string, windowDays = 30, observeDate?: string) {
	const clock = useActiveQueryClockKey();
	const effectiveClock = resolveEffectiveRiskClock(clock, observeDate);
	return useQuery(
		instrumentQueries.riskProfile({
			id,
			windowDays,
			clock,
			effectiveClock,
			enabled: hasValidId(id),
		}),
	);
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
	};
	const filterClock = effectiveClock
		? { mode: "historical" as const, asOfDate: effectiveClock.asOfDate, phase: effectiveClock.phase }
		: { mode: "live" as const, asOfDate: null, phase: clock.phase };
	return useQuery(
		instrumentQueries.fundamentals({
			id,
			request,
			clock,
			effectivePhase: effectiveClock?.phase,
			filterClock,
			enabled: hasValidId(id) && request.startDate.length > 0 && request.endDate.length > 0,
		}),
	);
}
