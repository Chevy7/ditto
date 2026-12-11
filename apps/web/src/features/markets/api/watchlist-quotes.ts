import type { components } from "@/api/generated/schema";
import { apiClient } from "@/api/transport";
import type { QueryClockPhase } from "@/features/shell";

export type WatchlistQuotesMode = "latest" | "common_date";
export type WatchlistQuoteItem = components["schemas"]["WatchlistQuoteItemResponse"];
export type WatchlistQuotesResult = components["schemas"]["WatchlistQuotesResponse"];

export interface WatchlistQuotesRequest {
	readonly instrumentIds: readonly number[];
	readonly mode: WatchlistQuotesMode;
	readonly targetDate?: string;
	readonly asOfDate?: string;
	readonly phase?: QueryClockPhase;
}

export async function fetchWatchlistQuotes(request: WatchlistQuotesRequest): Promise<WatchlistQuotesResult> {
	if ((request.asOfDate !== undefined) !== (request.phase !== undefined)) {
		throw new Error("Watchlist quotes require paired asOfDate and phase");
	}
	if (request.instrumentIds.length === 0) {
		return {
			mode: request.mode,
			common_trade_date: null,
			asset_class_latest_dates: {},
			items: [],
		};
	}

	return apiClient.post("/api/v1/market/watchlist-quotes", {
		body: {
			instrument_ids: [...request.instrumentIds],
			mode: request.mode,
			...(request.targetDate ? { target_date: request.targetDate } : {}),
			...(request.asOfDate && request.phase ? { as_of_date: request.asOfDate, phase: request.phase } : {}),
		},
	});
}
