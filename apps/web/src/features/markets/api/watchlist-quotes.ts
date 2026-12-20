import type { components } from "@/api/generated/schema";
import { apiClient } from "@/api/transport";
import type { QueryClockPhase } from "@/features/shell";

export type WatchlistQuotesMode = "latest" | "common_date";
export type WatchlistQuoteItem = components["schemas"]["WatchlistQuoteItemResponse"];
export type WatchlistQuotesResult = components["schemas"]["WatchlistQuotesResponse"];

export const WATCHLIST_QUOTES_MAX_BATCH = 200;

export interface WatchlistQuotesRequest {
	readonly instrumentIds: readonly number[];
	readonly mode: WatchlistQuotesMode;
	readonly targetDate?: string;
	readonly asOfDate?: string;
	readonly phase?: QueryClockPhase;
}

function chunkIds(ids: readonly number[], size: number): number[][] {
	const chunks: number[][] = [];
	for (let i = 0; i < ids.length; i += size) {
		chunks.push(ids.slice(i, i + size));
	}
	return chunks;
}

function mergeAssetClassLatestDates(responses: readonly WatchlistQuotesResult[]): Record<string, string | null> {
	const merged: Record<string, string | null> = {};
	for (const res of responses) {
		for (const [ac, day] of Object.entries(res.asset_class_latest_dates ?? {})) {
			const existing = merged[ac] ?? null;
			if (day && (!existing || day > existing)) {
				merged[ac] = day;
			} else if (!(ac in merged)) {
				merged[ac] = day ?? null;
			}
		}
	}
	return merged;
}

function computeCommonDate(latestByAssetClass: Readonly<Record<string, string | null>>): string | null {
	const nonNull = Object.values(latestByAssetClass).filter((day): day is string => Boolean(day));
	if (nonNull.length === 0) return null;
	return nonNull.sort()[0] ?? null;
}

function postWatchlistBatch(
	instrumentIds: readonly number[],
	mode: WatchlistQuotesMode,
	options: {
		readonly targetDate?: string | undefined;
		readonly asOfDate?: string | undefined;
		readonly phase?: QueryClockPhase | undefined;
	},
): Promise<WatchlistQuotesResult> {
	return apiClient.post("/api/v1/markets/watchlist/quotes", {
		body: {
			instrument_ids: [...instrumentIds],
			mode,
			...(options.targetDate ? { target_date: options.targetDate } : {}),
			...(options.asOfDate && options.phase ? { as_of_date: options.asOfDate, phase: options.phase } : {}),
		},
	});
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

	const uniqueIds = Array.from(new Set(request.instrumentIds));
	if (uniqueIds.length <= WATCHLIST_QUOTES_MAX_BATCH) {
		return postWatchlistBatch(uniqueIds, request.mode, {
			targetDate: request.targetDate,
			asOfDate: request.asOfDate,
			phase: request.phase,
		});
	}

	const batches = chunkIds(uniqueIds, WATCHLIST_QUOTES_MAX_BATCH);

	if (request.mode === "common_date" && !request.targetDate) {
		// Resolve a single consistent common trade date across all chunks before aligning.
		const probeResponses = await Promise.all(
			batches.map((batch) => postWatchlistBatch(batch, "latest", { asOfDate: request.asOfDate, phase: request.phase })),
		);
		const mergedLatest = mergeAssetClassLatestDates(probeResponses);
		const resolvedCommonDate = computeCommonDate(mergedLatest);
		if (!resolvedCommonDate) {
			return {
				mode: "common_date",
				common_trade_date: null,
				asset_class_latest_dates: mergedLatest,
				items: probeResponses.flatMap((res) =>
					res.items.map((item) => ({
						...item,
						quote_date: null,
						close: null,
						prev_close: null,
						change: null,
						change_rate: null,
						waiting_update: false,
						missing_reason: "NO_HISTORY" as const,
					})),
				),
			};
		}
		const alignedResponses = await Promise.all(
			batches.map((batch) =>
				postWatchlistBatch(batch, "common_date", {
					targetDate: resolvedCommonDate,
					asOfDate: request.asOfDate,
					phase: request.phase,
				}),
			),
		);
		return {
			mode: "common_date",
			common_trade_date: resolvedCommonDate,
			asset_class_latest_dates: mergeAssetClassLatestDates(alignedResponses),
			items: alignedResponses.flatMap((res) => res.items),
		};
	}

	const responses = await Promise.all(
		batches.map((batch) =>
			postWatchlistBatch(batch, request.mode, {
				targetDate: request.targetDate,
				asOfDate: request.asOfDate,
				phase: request.phase,
			}),
		),
	);
	const mergedLatest = mergeAssetClassLatestDates(responses);
	return {
		mode: request.mode,
		common_trade_date:
			request.mode === "common_date" && request.targetDate ? request.targetDate : computeCommonDate(mergedLatest),
		asset_class_latest_dates: mergedLatest,
		items: responses.flatMap((res) => res.items),
	};
}
