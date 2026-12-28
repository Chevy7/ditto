import { keepPreviousData, queryOptions } from "@tanstack/react-query";
import type { PageAction } from "@/api/operation-result";
import { searchInstrumentCatalog } from "@/entities/instrument";
import type { QueryClockKey, QueryClockPhase } from "@/features/shell";
import { type CapitalProfileRange, fetchCapitalProfile } from "../api/capital-profile";
import {
	dualContextKeys,
	type FetchInstrumentDualContextParams,
	fetchInstrumentDualContext,
	listInstrumentObservations,
} from "../api/dual-context";
import { fetchETFCandidates, fetchETFReferenceSnapshots } from "../api/etf-candidates";
import {
	type EtfNavRange,
	fetchEtfNav,
	fetchIndicatorSeries,
	type IndicatorSeriesRange,
} from "../api/indicator-overlays";
import {
	fetchInstrumentCatalog,
	fetchInstrumentCatalogSummary,
	type InstrumentCatalogFilter,
	type InstrumentCatalogSummaryFilter,
} from "../api/instrument-catalog";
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
	type InstrumentIdentity,
	parseInstrumentId,
} from "../api/instrument-workspace";
import { queryTechnicalAnalysis, type TechnicalAnalysisRequest } from "../api/technical-analysis";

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
	profile: (id: string, range: CapitalProfileRange, clock?: QueryClockKey) =>
		clock
			? ([...instrumentKeys.all, id, "capital-profile", range, clock] as const)
			: ([...instrumentKeys.all, id, "capital-profile", range] as const),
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
	detail: (
		id: string,
		options?: { readonly enabled?: boolean | undefined; readonly beginRead?: (signal: AbortSignal) => PageAction },
	) =>
		queryOptions({
			queryKey: instrumentKeys.detail(id),
			queryFn: ({ signal }) => fetchInstrumentIdentity(id, signal, options?.beginRead?.(signal)),
			...(options?.enabled !== undefined ? { enabled: options.enabled } : {}),
		}),
	bars: (
		id: string,
		range: InstrumentBarRange,
		clock?: QueryClockKey,
		options?: { readonly enabled?: boolean | undefined; readonly keepPrevious?: boolean | undefined },
	) =>
		queryOptions({
			queryKey: instrumentKeys.bars(id, range, clock),
			queryFn: ({ signal }) => fetchInstrumentBars(id, range, signal),
			...(options?.enabled !== undefined ? { enabled: options.enabled } : {}),
			...(options?.keepPrevious ? { placeholderData: keepPreviousData } : {}),
		}),
	indicators: (
		id: string,
		range: IndicatorSeriesRange,
		clock?: QueryClockKey,
		options?: { readonly enabled?: boolean | undefined },
	) =>
		queryOptions({
			queryKey: instrumentKeys.indicators(id, range, clock),
			queryFn: () => fetchIndicatorSeries(id, range),
			...(options?.enabled !== undefined ? { enabled: options.enabled } : {}),
		}),
	etfNav: (
		id: string,
		range: EtfNavRange,
		clock?: QueryClockKey,
		options?: { readonly enabled?: boolean | undefined },
	) =>
		queryOptions({
			queryKey: instrumentKeys.nav(id, range, clock),
			queryFn: ({ signal }) => fetchEtfNav(id, range, signal),
			...(options?.enabled !== undefined ? { enabled: options.enabled } : {}),
		}),
	capitalProfile: (
		id: string,
		range: CapitalProfileRange,
		clock?: QueryClockKey,
		options?: { readonly enabled?: boolean | undefined },
	) =>
		queryOptions({
			queryKey: instrumentKeys.profile(id, range, clock),
			queryFn: () => fetchCapitalProfile(parseInstrumentId(id), range),
			...(options?.enabled !== undefined ? { enabled: options.enabled } : {}),
		}),
	riskProfile: (params: {
		readonly id: string;
		readonly windowDays: number;
		readonly clock: QueryClockKey;
		readonly effectiveClock?: { readonly asOfDate: string; readonly phase: QueryClockPhase } | undefined;
		readonly enabled?: boolean | undefined;
	}) =>
		queryOptions({
			queryKey: instrumentKeys.riskProfile(params.id, params.windowDays, params.clock, params.effectiveClock),
			queryFn: ({ signal }) =>
				fetchInstrumentRiskProfile(
					params.id,
					{
						windowDays: params.windowDays,
						...(params.effectiveClock
							? { asOfDate: params.effectiveClock.asOfDate, phase: params.effectiveClock.phase }
							: {}),
					},
					signal,
				),
			staleTime: 60_000,
			...(params.enabled !== undefined ? { enabled: params.enabled } : {}),
		}),
	fundamentals: (params: {
		readonly id: string;
		readonly request: FundamentalIndicatorsRequest;
		readonly clock: QueryClockKey;
		readonly effectivePhase?: QueryClockPhase | undefined;
		readonly filterClock: {
			readonly mode: "historical" | "live";
			readonly asOfDate: string | null;
			readonly phase: QueryClockPhase;
		};
		readonly enabled?: boolean | undefined;
	}) =>
		queryOptions({
			queryKey: instrumentKeys.fundamentals(params.id, params.request, params.clock, params.effectivePhase),
			queryFn: () => fetchInstrumentIndicators(params.id, params.request),
			staleTime: 60_000,
			...(params.enabled !== undefined ? { enabled: params.enabled } : {}),
			select: (data) => adaptFinancialIndicators(data.rows, params.filterClock),
		}),
	technicalAnalysis: (params: {
		readonly mode: QueryClockKey["mode"];
		readonly assetClass: InstrumentIdentity["asset_class"] | undefined;
		readonly id: string;
		readonly instrumentId: number | null;
		readonly effectiveDate: string | null;
		readonly effectivePhase: QueryClockPhase;
		readonly body: TechnicalAnalysisRequest | null;
	}) =>
		queryOptions({
			queryKey: [
				...instrumentKeys.all,
				params.id,
				"technical-analysis",
				{ mode: params.mode },
				params.effectiveDate ?? "none",
				params.effectivePhase,
				params.body,
			] as const,
			// Unpinned evidence is resolved against the current bar publication at read time.
			meta: {
				observesDataset: (dataset) =>
					!params.body?.source_snapshot_ids?.length &&
					dataset === (params.assetClass === "etf" ? "etf_bar_daily" : "eq_bar_daily"),
			},
			refetchOnReconnect: params.mode !== "historical",
			queryFn: ({ signal }) => {
				if (!params.body || params.instrumentId === null) {
					throw new Error("technical analysis requires an explicit observation date context");
				}
				return queryTechnicalAnalysis(params.instrumentId, params.body, signal);
			},
			enabled: params.body !== null,
			staleTime: Number.POSITIVE_INFINITY,
		}),
	benchmarkSearch: (searchQuery: string | undefined) =>
		queryOptions({
			queryKey: ["instrument-benchmark-resolve", searchQuery ?? ""] as const,
			queryFn: () => searchInstrumentCatalog(searchQuery ?? "", 20),
			enabled: Boolean(searchQuery),
			staleTime: 5 * 60_000,
			retry: false,
		}),
	dualContext: (
		keyInstrumentId: number,
		fetchInstrumentId: number,
		params: FetchInstrumentDualContextParams,
		enabled: boolean,
	) =>
		queryOptions({
			queryKey: dualContextKeys.context(keyInstrumentId, params),
			queryFn: () => fetchInstrumentDualContext(fetchInstrumentId, params),
			enabled,
			retry: false,
		}),
	observations: (keyInstrumentId: number, fetchInstrumentId: number, enabled: boolean) =>
		queryOptions({
			queryKey: dualContextKeys.observations(keyInstrumentId),
			queryFn: () => listInstrumentObservations({ instrumentId: fetchInstrumentId }),
			enabled,
			retry: false,
		}),
	catalog: (filter: InstrumentCatalogFilter = {}, options?: { readonly enabled?: boolean; readonly retry?: boolean }) =>
		queryOptions({
			queryKey: ["market-page-catalog", filter] as const,
			queryFn: ({ signal }) => fetchInstrumentCatalog(filter, signal),
			staleTime: 60_000,
			...options,
		}),
	catalogSummary: (filter: InstrumentCatalogSummaryFilter = {}) =>
		queryOptions({
			queryKey: ["market-page-catalog", "summary", filter] as const,
			queryFn: () => fetchInstrumentCatalogSummary(filter),
			staleTime: 60_000,
		}),
	etfReferenceSnapshots: (cutoffUTC: string) =>
		queryOptions({
			queryKey: ["etf-reference-snapshots", cutoffUTC] as const,
			queryFn: () => fetchETFReferenceSnapshots(cutoffUTC),
			staleTime: 60_000,
			enabled: Boolean(cutoffUTC),
		}),
	etfCandidates: (params: {
		readonly asof: string;
		readonly cutoffUTC: string;
		readonly snapshot: string;
		readonly exposure: string;
		readonly assetExposure: string;
		readonly search: string;
		readonly sortField: string;
	}) =>
		queryOptions({
			queryKey: [
				"etf-candidates",
				params.asof,
				params.cutoffUTC,
				params.snapshot,
				params.exposure,
				params.assetExposure,
				params.search,
				params.sortField,
			] as const,
			queryFn: () =>
				fetchETFCandidates({
					asof: params.asof,
					cutoff: params.cutoffUTC,
					sourceSnapshotId: params.snapshot,
					exposure: params.exposure,
					assetExposure: params.assetExposure,
					search: params.search,
					sortField: params.sortField,
				}),
			staleTime: 60_000,
			enabled: Boolean(params.asof && params.cutoffUTC && params.snapshot),
		}),
	etfExposureCatalog: (params: { readonly asof: string; readonly cutoffUTC: string; readonly snapshot: string }) =>
		queryOptions({
			queryKey: ["etf-exposure-catalog", params.asof, params.cutoffUTC, params.snapshot] as const,
			queryFn: () =>
				fetchETFCandidates({
					asof: params.asof,
					cutoff: params.cutoffUTC,
					sourceSnapshotId: params.snapshot,
				}),
			staleTime: 60_000,
			enabled: Boolean(params.asof && params.cutoffUTC && params.snapshot),
		}),
};
