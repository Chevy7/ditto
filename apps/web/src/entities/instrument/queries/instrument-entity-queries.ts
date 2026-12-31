import { keepPreviousData, type QueryClient, queryOptions } from "@tanstack/react-query";
import type { PageAction } from "@/api/operation-result";
import {
	fetchInstrumentById,
	type InstrumentLabel,
	readInstrumentLabels,
	searchInstrumentCatalog,
} from "../api/instrument-search";
import {
	type ClockModeLiteral,
	fetchIntradayBars,
	fetchIntradayVolumeProfile,
	fetchLiveMicrostructure,
	fetchLiveQuotes,
	fetchTodayLivePulse,
	type IntradayAdjustmentLiteral,
	type IntradayOverlayLiteral,
	type IntradayPeriodLiteral,
	type IntradayPhase,
	intradayQueryKeys,
} from "../api/intraday";
import { listWatchlistItems, watchlistItemsKeys } from "../api/watchlist-items";

export const LIVE_QUOTES_POLL_INTERVAL_MS = 5_000;
export const LIVE_PULSE_POLL_INTERVAL_MS = 10_000;

// A historical phase belongs to the clock day only. An earlier observation
// includes its close. Live minutes can still include a forming bar.
export function chartMinuteClock(
	clock: { mode: ClockModeLiteral; asOfDate: string | null; phase: IntradayPhase },
	endDate: string,
) {
	const atClock = clock.mode === "historical" && clock.asOfDate !== null && endDate >= clock.asOfDate;
	return {
		clockMode: clock.mode,
		asOfDate: atClock ? clock.asOfDate : endDate,
		phase: atClock ? clock.phase : ("POST_CLOSE" as const),
	};
}

const labelTtl = 5 * 60_000;
const labelKey = (id: number) => ["instrument-labels", "id", id] as const;

// The master identity is independent of the account and date of a review.
// A new batch must not renew the freshness of reused labels.
export function freshInstrumentLabels(client: QueryClient, ids: readonly number[]) {
	const labels = new Map<number, InstrumentLabel>();
	const cutoff = Date.now() - labelTtl;
	for (const id of ids) {
		const state = client.getQueryState<InstrumentLabel>(labelKey(id));
		if (state?.data && !state.isInvalidated && state.dataUpdatedAt > cutoff) labels.set(id, state.data);
	}
	return labels;
}

export const instrumentEntityQueries = {
	autocompleteSearch: (query: string, options?: { readonly enabled?: boolean | undefined }) =>
		queryOptions({
			queryKey: ["instrument-autocomplete-search", query.trim()] as const,
			queryFn: () => searchInstrumentCatalog(query, 30),
			enabled: options?.enabled ?? true,
			staleTime: 60_000,
		}),
	displayNames: (ids: readonly number[]) =>
		queryOptions({
			queryKey: ["instrument-labels", ids] as const,
			queryFn: async ({ client, signal }) => {
				const labels = freshInstrumentLabels(client, ids);
				const missing = ids.filter((id) => !labels.has(id));
				const fresh = await readInstrumentLabels(missing, signal);
				signal.throwIfAborted();
				for (const [id, label] of fresh) {
					client.setQueryData(labelKey(id), label);
					labels.set(id, label);
				}
				return labels;
			},
			enabled: ids.length > 0,
			gcTime: 0,
			staleTime: 0,
			retry: 0,
		}),
	seedIdentity: (instrumentId: number, options?: { readonly enabled?: boolean | undefined }) =>
		queryOptions({
			queryKey: ["instrument-seed-identity", instrumentId] as const,
			queryFn: ({ signal }) => fetchInstrumentById(instrumentId, signal),
			enabled: (options?.enabled ?? true) && instrumentId > 0,
			staleTime: 5 * 60 * 1000,
			retry: 0,
		}),
	liveQuotes: (params: {
		readonly ids: readonly number[];
		readonly clockMode: ClockModeLiteral;
		readonly asOfDate: string | null;
		readonly isActive: boolean;
	}) =>
		queryOptions({
			queryKey: intradayQueryKeys.liveQuotesExact(params.ids, params.clockMode, params.asOfDate),
			queryFn: ({ signal }) =>
				fetchLiveQuotes(
					{
						clock_mode: params.clockMode,
						instrument_ids: [...params.ids],
						...(params.asOfDate ? { as_of_date: params.asOfDate } : {}),
					},
					signal,
				),
			enabled: params.isActive,
			placeholderData: keepPreviousData,
			refetchInterval: (currentQuery) => {
				if (!params.isActive) return false;
				if (currentQuery.state.data?.short_circuited) return false;
				return LIVE_QUOTES_POLL_INTERVAL_MS;
			},
			refetchIntervalInBackground: false,
			retry: false,
		}),
	livePulse: (params: {
		readonly clockMode: ClockModeLiteral;
		readonly asOfDate: string | null;
		readonly isActive: boolean;
	}) =>
		queryOptions({
			queryKey: intradayQueryKeys.livePulse(params.clockMode, params.asOfDate),
			queryFn: ({ signal }) =>
				fetchTodayLivePulse(
					{
						clock_mode: params.clockMode,
						...(params.asOfDate ? { as_of_date: params.asOfDate } : {}),
					},
					signal,
				),
			enabled: params.isActive,
			placeholderData: keepPreviousData,
			refetchInterval: (currentQuery) => {
				if (!params.isActive) return false;
				if (currentQuery.state.data?.short_circuited) return false;
				return LIVE_PULSE_POLL_INTERVAL_MS;
			},
			refetchIntervalInBackground: false,
			retry: false,
		}),
	microstructure: (params: {
		readonly ids: readonly number[];
		readonly clockMode: ClockModeLiteral;
		readonly asOfDate: string | null;
		readonly plannedOrderCnyById?: Readonly<Record<string, number>> | undefined;
		readonly sideById?: Readonly<Record<string, "buy" | "sell">> | undefined;
		readonly isActive: boolean;
	}) =>
		queryOptions({
			queryKey: [
				...intradayQueryKeys.microstructure(params.ids, params.clockMode, params.asOfDate),
				params.plannedOrderCnyById ?? null,
				params.sideById ?? null,
			] as const,
			queryFn: ({ signal }) =>
				fetchLiveMicrostructure(
					{
						instrument_ids: [...params.ids],
						clock_mode: params.clockMode,
						...(params.asOfDate ? { as_of_date: params.asOfDate } : {}),
						...(params.plannedOrderCnyById ? { planned_order_cny_by_id: { ...params.plannedOrderCnyById } } : {}),
						...(params.sideById ? { side_by_id: { ...params.sideById } } : {}),
					},
					signal,
				),
			// Recheck the book on explicit precheck and when switching back to an order.
			staleTime: 0,
			enabled: params.isActive,
			placeholderData: keepPreviousData,
			refetchInterval: (currentQuery) => {
				if (!params.isActive) return false;
				if (currentQuery.state.data?.short_circuited) return false;
				return LIVE_QUOTES_POLL_INTERVAL_MS;
			},
			refetchIntervalInBackground: false,
			retry: false,
		}),
	intradayBars: (params: {
		readonly keyInstrumentId: number;
		readonly fetchInstrumentId?: number | undefined;
		readonly period: IntradayPeriodLiteral;
		readonly adjustment: IntradayAdjustmentLiteral;
		readonly clockMode: ClockModeLiteral;
		readonly asOfDate: string | null;
		readonly phase: IntradayPhase;
		readonly lookbackDays: number;
		readonly overlays: readonly IntradayOverlayLiteral[];
		readonly refresh: boolean;
		readonly enabled: boolean;
		readonly keepPrevious?: boolean | undefined;
	}) =>
		queryOptions({
			queryKey: intradayQueryKeys.intradayBars({
				instrumentId: params.keyInstrumentId,
				period: params.period,
				adjustment: params.adjustment,
				clockMode: params.clockMode,
				asOfDate: params.asOfDate,
				phase: params.phase,
				lookbackDays: params.lookbackDays,
				overlays: params.overlays,
			}),
			queryFn: ({ signal }) =>
				fetchIntradayBars(
					{
						instrument_id: params.fetchInstrumentId ?? params.keyInstrumentId,
						period: params.period,
						adjustment: params.adjustment,
						clock_mode: params.clockMode,
						as_of_date: params.asOfDate,
						phase: params.phase,
						lookback_days: params.lookbackDays,
						overlays: [...params.overlays],
						refresh: params.refresh,
					},
					signal,
				),
			enabled: params.enabled,
			...(params.keepPrevious ? { placeholderData: keepPreviousData } : {}),
			retry: false,
		}),
	volumeProfile: (params: {
		readonly keyInstrumentId: number;
		readonly fetchInstrumentId?: number | undefined;
		readonly tradeDate: string;
		readonly asOfDate: string | null;
		readonly phase: IntradayPhase;
		readonly numBins?: number | undefined;
		readonly enabled: boolean;
	}) =>
		queryOptions({
			queryKey: intradayQueryKeys.volumeProfile(params),
			queryFn: ({ signal }) =>
				fetchIntradayVolumeProfile(
					{
						instrument_id: params.fetchInstrumentId ?? params.keyInstrumentId,
						trade_date: params.tradeDate,
						num_bins: params.numBins ?? 32,
						as_of_date: params.asOfDate,
						phase: params.phase,
					},
					signal,
				),
			enabled: params.enabled,
			retry: false,
		}),
	watchlistItems: (options?: {
		readonly beginRead?: (signal: AbortSignal) => PageAction;
		readonly accountId?: string | undefined;
		readonly enabled?: boolean | undefined;
		readonly staleTime?: number | undefined;
		readonly retry?: boolean | number | undefined;
	}) =>
		queryOptions({
			queryKey: watchlistItemsKeys.list(options?.accountId),
			queryFn: ({ signal }) => listWatchlistItems(options?.accountId, signal, options?.beginRead?.(signal)),
			...(options?.enabled !== undefined ? { enabled: options.enabled } : {}),
			...(options?.staleTime !== undefined ? { staleTime: options.staleTime } : {}),
			...(options?.retry !== undefined ? { retry: options.retry } : {}),
		}),
};
