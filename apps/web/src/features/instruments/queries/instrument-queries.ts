import { queryOptions } from "@tanstack/react-query";
import type { QueryClockKey, QueryClockPhase } from "@/features/shell";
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

export const instrumentQueries = {
	detail: (id: string) =>
		queryOptions({
			queryKey: instrumentKeys.detail(id),
			queryFn: ({ signal }) => fetchInstrumentIdentity(id, signal),
		}),
	bars: (id: string, range: InstrumentBarRange, clock?: QueryClockKey) =>
		queryOptions({
			queryKey: instrumentKeys.bars(id, range, clock),
			queryFn: ({ signal }) => fetchInstrumentBars(id, range, signal),
		}),
	indicators: (id: string, range: IndicatorSeriesRange, clock?: QueryClockKey) =>
		queryOptions({
			queryKey: instrumentKeys.indicators(id, range, clock),
			queryFn: () => fetchIndicatorSeries(id, range),
		}),
	etfNav: (id: string, range: EtfNavRange, clock?: QueryClockKey) =>
		queryOptions({
			queryKey: instrumentKeys.nav(id, range, clock),
			queryFn: () => fetchEtfNav(id, range),
		}),
	capitalProfile: (id: string, range: CapitalProfileRange) =>
		queryOptions({
			queryKey: instrumentKeys.profile(id, range),
			queryFn: () => fetchCapitalProfile(parseInstrumentId(id), range),
		}),
	riskProfile: (
		id: string,
		windowDays: number,
		clock: QueryClockKey,
		effectiveClock?: { readonly asOfDate: string; readonly phase: QueryClockPhase },
	) =>
		queryOptions({
			queryKey: instrumentKeys.riskProfile(id, windowDays, clock, effectiveClock),
			queryFn: () =>
				fetchInstrumentRiskProfile(id, {
					windowDays,
					...(effectiveClock ? { asOfDate: effectiveClock.asOfDate, phase: effectiveClock.phase } : {}),
				}),
			staleTime: 60_000,
		}),
	fundamentals: (
		id: string,
		request: FundamentalIndicatorsRequest,
		clock: QueryClockKey,
		effectivePhase?: QueryClockPhase,
	) =>
		queryOptions({
			queryKey: instrumentKeys.fundamentals(id, request, clock, effectivePhase),
			queryFn: () => fetchInstrumentIndicators(id, request),
			staleTime: 60_000,
		}),
};
