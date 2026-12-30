import { infiniteQueryOptions, queryOptions } from "@tanstack/react-query";
import { type QueryClockKey, type QueryClockPhase, toQueryClockParams } from "@/features/shell";
import {
	type CalendarDetailParams,
	type FetchMarketsCalendarParams,
	fetchCalendarDetail,
	fetchMarketsCalendar,
	marketsCalendarKeys,
} from "../api/calendar";
import { fetchMarketContext, type MarketContext } from "../api/market-evidence";
import {
	fetchEtfRotation,
	fetchIndustryHeatmap,
	fetchMacroOverview,
	fetchMacroQuadrants,
	type MarketProjection,
} from "../api/markets";
import { fetchNextDayPlan, listNextDayPlans } from "../api/next-day-plans";
import { fetchWatchlistQuotes, type WatchlistQuotesMode } from "../api/watchlist-quotes";
import type { WatchlistEntryFn, WatchlistSearchFn } from "../components/market-view-contracts";
import { observesMacroDataset } from "../model/market-observations";
import { liveOverviewKeys } from "./live-overview";

export const marketsKeys = {
	all: ["markets"] as const,
	macro: (lookbackYears: number, clock: QueryClockKey, projection: MarketProjection = "full") =>
		[
			...marketsKeys.all,
			projection === "overview" ? "macro-overview" : "macro",
			lookbackYears,
			clock,
			projection,
		] as const,
	industry: (clock: QueryClockKey, projection: MarketProjection = "full") =>
		[...marketsKeys.all, "industry", clock, projection] as const,
	etf: (clock: QueryClockKey, projection: MarketProjection = "full") =>
		[...marketsKeys.all, "etf", clock, projection] as const,
	liveOverview: () => liveOverviewKeys.all,
};

export const currentMarketContextKeys = {
	all: ["market-evidence", "context"] as const,
	current: (asOf?: string, clock?: QueryClockKey) =>
		clock
			? ([...currentMarketContextKeys.all, asOf ?? "current", clock] as const)
			: ([...currentMarketContextKeys.all, asOf ?? "current"] as const),
};

export const NEXT_DAY_PLANS_KEY = ["next-day-plans"] as const;

export async function fetchCurrentMarketContext(
	asOf?: string,
	clock?: { readonly asOfDate: string; readonly phase: QueryClockPhase },
	signal?: AbortSignal,
): Promise<MarketContext> {
	return fetchMarketContext(
		{
			...(asOf ? { asOf } : {}),
			sourceSnapshotIds: [],
			...(clock ? { asOfDate: clock.asOfDate, phase: clock.phase } : {}),
		},
		signal,
	);
}

function selectedBoundary(clock: QueryClockKey) {
	if (!clock.asOfDate) throw new Error("等待当前业务钟");
	return { asOfDate: clock.asOfDate, phase: clock.phase };
}

function publicationPolicy(
	clock: QueryClockKey,
	observesDataset: (dataset: string, evidence: unknown) => boolean = () => true,
) {
	return { meta: { observesDataset }, retry: false, refetchOnReconnect: clock.mode !== "historical" };
}

export const marketsQueries = {
	macroOverview: (lookbackYears: number, clock: QueryClockKey, enabled = true) =>
		queryOptions({
			queryKey: marketsKeys.macro(lookbackYears, clock, "overview"),
			queryFn: ({ signal }) => fetchMacroOverview({ lookbackYears, ...selectedBoundary(clock) }, signal),
			...publicationPolicy(clock, observesMacroDataset),
			enabled: enabled && !!clock.asOfDate,
			staleTime: 60_000,
		}),
	macro: (lookbackYears: number, clock: QueryClockKey, enabled = true) => {
		return queryOptions({
			queryKey: marketsKeys.macro(lookbackYears, clock),
			queryFn: ({ signal }) => fetchMacroQuadrants({ lookbackYears, ...selectedBoundary(clock) }, signal),
			...publicationPolicy(clock, observesMacroDataset),
			enabled: enabled && !!clock.asOfDate,
			staleTime: 60_000,
		});
	},
	industry: (clock: QueryClockKey, enabled = true, projection: MarketProjection = "full") =>
		queryOptions({
			queryKey: marketsKeys.industry(clock, projection),
			queryFn: ({ signal }) => fetchIndustryHeatmap({ ...selectedBoundary(clock), projection }, signal),
			...publicationPolicy(clock),
			enabled: enabled && !!clock.asOfDate,
			staleTime: 60_000,
		}),
	etf: (clock: QueryClockKey, enabled = true, projection: MarketProjection = "full") =>
		queryOptions({
			queryKey: marketsKeys.etf(clock, projection),
			queryFn: ({ signal }) => fetchEtfRotation({ ...selectedBoundary(clock), projection }, signal),
			...publicationPolicy(clock),
			enabled: enabled && !!clock.asOfDate,
			staleTime: 60_000,
		}),
	currentContext: (asOf: string | undefined, clock: QueryClockKey) =>
		queryOptions({
			queryKey: currentMarketContextKeys.current(asOf, clock),
			queryFn: ({ signal }) =>
				fetchCurrentMarketContext(asOf, clock.asOfDate ? selectedBoundary(clock) : undefined, signal),
			...publicationPolicy(clock),
			enabled: !!clock.asOfDate || !!asOf,
			staleTime: 60_000,
		}),
	calendar: (
		calendarParams: FetchMarketsCalendarParams,
		liveBoundaryKey: string | null,
		options?: { readonly staleTime?: number },
	) =>
		queryOptions({
			queryKey: [...marketsCalendarKeys.range(calendarParams), liveBoundaryKey] as const,
			queryFn: ({ signal }) => fetchMarketsCalendar(calendarParams, signal),
			// 日历响应已按账户、业务钟和卖出计划投影。跨页登记或否决后重新获取同一快照。
			refetchOnMount: "always",
			...options,
			retry: false,
		}),
	calendarDetail: (params: CalendarDetailParams, enabled = true) =>
		queryOptions({
			queryKey: [...marketsCalendarKeys.all, "detail", params] as const,
			queryFn: ({ signal }) => fetchCalendarDetail(params, signal),
			enabled,
			staleTime: Infinity,
			gcTime: 60_000,
			retry: false,
		}),
	nextDayPlans: () =>
		queryOptions({
			queryKey: NEXT_DAY_PLANS_KEY,
			queryFn: () => listNextDayPlans(),
		}),
	nextDayPlanDetail: (planId: string, open: boolean) =>
		queryOptions({
			queryKey: ["next-day-plan", planId] as const,
			queryFn: () => fetchNextDayPlan(planId),
			enabled: open,
			retry: false,
		}),
	resolvedPlanInstrument: (instrumentId: number, resolveEntry: WatchlistEntryFn) =>
		queryOptions({
			queryKey: ["plan-entry-instrument", instrumentId] as const,
			queryFn: () => resolveEntry(instrumentId),
			staleTime: 60_000,
			retry: false,
		}),
	resolvedWatchlistEntry: (instrumentId: number, resolveEntry: WatchlistEntryFn) =>
		queryOptions({
			queryKey: ["watchlist-entry", instrumentId] as const,
			queryFn: () => resolveEntry(instrumentId),
			retry: false,
		}),
	watchlistSearch: (term: string, searchCatalog: WatchlistSearchFn) =>
		infiniteQueryOptions({
			queryKey: ["watchlist-search", term] as const,
			queryFn: ({ pageParam, signal }) => searchCatalog(term, pageParam, signal),
			initialPageParam: 0,
			getNextPageParam: (lastPage, allPages) => {
				const loaded = allPages.reduce((count, page) => count + page.items.length, 0);
				return loaded < lastPage.total && lastPage.items.length > 0 ? loaded : undefined;
			},
			enabled: term.length > 0,
			retry: false,
		}),
	watchlistQuotes: (params: {
		readonly ids: readonly number[];
		readonly mode: WatchlistQuotesMode;
		readonly clockKey: QueryClockKey;
	}) => {
		const clockParams = toQueryClockParams(params.clockKey);
		return queryOptions({
			queryKey: ["watchlist-quotes", params.ids, params.mode, params.clockKey] as const,
			queryFn: () =>
				fetchWatchlistQuotes({
					instrumentIds: params.ids,
					mode: params.mode,
					...(clockParams ? { asOfDate: clockParams.as_of_date, phase: clockParams.phase } : {}),
				}),
			enabled: params.ids.length > 0,
			retry: false,
		});
	},
};
