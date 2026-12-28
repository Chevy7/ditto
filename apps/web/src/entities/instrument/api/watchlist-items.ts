import type { components } from "@/api/generated/schema";
import type { PageAction } from "@/api/operation-result";
import { apiClient } from "@/api/transport";

export type WatchlistItemResponse = components["schemas"]["WatchlistItemResponse"];
export type UpsertWatchlistItemRequest = components["schemas"]["UpsertWatchlistItemRequest"];
export type BatchUpsertWatchlistItemRequest = components["schemas"]["BatchUpsertWatchlistItemRequest"];
export type DeleteWatchlistItemResponse = components["schemas"]["DeleteReceipt"];

export const watchlistItemsKeys = {
	all: ["watchlist-items"] as const,
	list: (accountId?: string | undefined) => [...watchlistItemsKeys.all, "list", accountId ?? ""] as const,
};

export async function listWatchlistItems(
	accountId?: string | undefined,
	signal?: AbortSignal | undefined,
	action?: PageAction | undefined,
): Promise<readonly WatchlistItemResponse[]> {
	const data = await apiClient.get("/api/v1/markets/watchlist/items", {
		params: {
			query: {
				...(accountId ? { account_id: accountId } : {}),
			},
		},
		...(signal ? { signal } : {}),
		...(action ? { action } : {}),
	});
	return data.items;
}

export type UpsertWatchlistItemInput = Partial<UpsertWatchlistItemRequest>;
export type BatchUpsertWatchlistItemInput = Omit<
	BatchUpsertWatchlistItemRequest,
	"sort_order" | "thesis" | "invalidation_condition"
> & {
	readonly sort_order?: number;
	readonly thesis?: string;
	readonly invalidation_condition?: string;
};

export async function upsertWatchlistItem(
	instrumentId: number,
	body: UpsertWatchlistItemInput,
): Promise<WatchlistItemResponse> {
	return apiClient.put("/api/v1/markets/watchlist/items/{instrument_id}", {
		params: { path: { instrument_id: instrumentId } },
		body: { sort_order: 0, thesis: "", invalidation_condition: "", ...body },
	});
}

export async function batchUpsertWatchlistItems(
	items: readonly BatchUpsertWatchlistItemInput[],
): Promise<readonly WatchlistItemResponse[]> {
	const data = await apiClient.put("/api/v1/markets/watchlist/items", {
		body: {
			items: items.map((item, idx) => ({
				sort_order: idx,
				thesis: "",
				invalidation_condition: "",
				...item,
			})),
		},
	});
	return data.items;
}

export async function deleteWatchlistItem(instrumentId: number): Promise<DeleteWatchlistItemResponse> {
	return apiClient.delete("/api/v1/markets/watchlist/items/{instrument_id}", {
		params: { path: { instrument_id: instrumentId } },
	});
}
