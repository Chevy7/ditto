import { infiniteQueryOptions, queryOptions } from "@tanstack/react-query";
import { type QueryClockKey, type QueryClockPhase, toQueryClockParams } from "@/features/shell";
import { type FetchMarketsCalendarParams, fetchMarketsCalendar, marketsCalendarKeys } from "../api/calendar";
import { fetchMarketContext, type MarketContext } from "../api/market-evidence";
import { fetchEtfRotation, fetchIndustryHeatmap, fetchMacroQuadrants } from "../api/markets";
import { fetchNextDayPlan, listNextDayPlans } from "../api/next-day-plans";
import { fetchWatchlistQuotes, type WatchlistQuotesMode } from "../api/watchlist-quotes";
import type { WatchlistEntryFn, WatchlistSearchFn } from "../components/market-view-contracts";
import { liveOverviewKeys } from "./live-overview";

export const marketsKeys = {
	all: ["markets"] as const,
	macro: (lookbackYears: number, clock: QueryClockKey) => [...marketsKeys.all, "macro", lookbackYears, clock] as const,
	industry: (clock: QueryClockKey) => [...marketsKeys.all, "industry", clock] as const,
	etf: (clock: QueryClockKey) => [...marketsKeys.all, "etf", clock] as const,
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
	asOf = new Date().toISOString(),
	clock?: { readonly asOfDate: string; readonly phase: QueryClockPhase },
): Promise<MarketContext> {
	return fetchMarketContext({
		asOf,
		sourceSnapshotIds: [],
		...(clock ? { asOfDate: clock.asOfDate, phase: clock.phase } : {}),
	});
}

export const marketsQueries = {
	macro: (lookbackYears: number, clock: QueryClockKey, enabled = true) => {
		const clockParams = toQueryClockParams(clock);
		return queryOptions({
			queryKey: marketsKeys.macro(lookbackYears, clock),
			queryFn: () =>
				fetchMacroQuadrants({
					lookbackYears,
					...(clockParams ? { asOfDate: clockParams.as_of_date, phase: clockParams.phase } : {}),
				}),
			enabled,
			staleTime: 60_000,
		});
	},
	industry: (clock: QueryClockKey, enabled = true) => {
		const clockParams = toQueryClockParams(clock);
		return queryOptions({
			queryKey: marketsKeys.industry(clock),
			queryFn: () =>
				fetchIndustryHeatmap(clockParams ? { asOfDate: clockParams.as_of_date, phase: clockParams.phase } : {}),
			enabled,
			staleTime: 60_000,
		});
	},
	etf: (clock: QueryClockKey, enabled = true) => {
		return queryOptions({
			queryKey: marketsKeys.etf(clock),
			queryFn: () => fetchEtfRotation(clock.asOfDate ? { asOfDate: clock.asOfDate, phase: clock.phase } : {}),
			enabled: enabled && !!clock.asOfDate,
			staleTime: 60_000,
		});
	},
	currentContext: (asOf: string | undefined, clock: QueryClockKey) => {
		const clockParams = toQueryClockParams(clock);
		const historicalClock = clockParams ? { asOfDate: clockParams.as_of_date, phase: clockParams.phase } : undefined;
		const effectiveAsOf =
			asOf ??
			(historicalClock
				? `${historicalClock.asOfDate}T${historicalClock.phase === "PRE_OPEN" ? "01:00:00Z" : "12:30:00Z"}`
				: undefined);
		return queryOptions({
			queryKey: currentMarketContextKeys.current(asOf, clock),
			queryFn: () => fetchCurrentMarketContext(effectiveAsOf, historicalClock),
			staleTime: 60_000,
		});
	},
	calendar: (calendarParams: FetchMarketsCalendarParams, liveBoundaryKey: string | null) =>
		queryOptions({
			queryKey: [...marketsCalendarKeys.range(calendarParams), liveBoundaryKey] as const,
			queryFn: () => fetchMarketsCalendar(calendarParams),
			// 日历响应已按账户、业务钟和卖出计划投影。跨页登记或否决后重新获取同一快照。
			refetchOnMount: "always",
			placeholderData: (previousData, previousQuery) => {
				if (!previousQuery) return undefined;
				const prevKey = previousQuery.queryKey as readonly unknown[];
				const prevParams = prevKey[2] as FetchMarketsCalendarParams | undefined;
				const prevBoundary = prevKey[3] as string | null | undefined;
				// Never flash another account's or another QueryClock snapshot's calendar events!
				if (prevBoundary !== liveBoundaryKey) return undefined;
				if (prevParams?.accountId !== calendarParams.accountId) return undefined;
				if (prevParams?.asOfDate !== calendarParams.asOfDate) return undefined;
				if (prevParams?.phase !== calendarParams.phase) return undefined;
				return previousData;
			},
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
			queryFn: ({ pageParam }) => searchCatalog(term, pageParam),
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
