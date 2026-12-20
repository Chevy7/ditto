import type { components } from "@/api/generated/schema";
import { apiClient } from "@/api/transport";

export type WatchlistItemResponse = components["schemas"]["WatchlistItemResponse"];
export type UpsertWatchlistItemRequest = components["schemas"]["UpsertWatchlistItemRequest"];
export type ImportLegacyWatchlistItemRequest = components["schemas"]["ImportLegacyWatchlistItemRequest"];
export type ImportLegacyWatchlistResponse = components["schemas"]["ImportLegacyWatchlistResponse"];
export type DeleteWatchlistItemResponse = components["schemas"]["DeleteWatchlistItemResponse"];

export const watchlistItemsKeys = {
	all: ["watchlist-items"] as const,
	list: (accountId?: string | undefined) => [...watchlistItemsKeys.all, "list", accountId ?? ""] as const,
};

export async function listWatchlistItems(
	accountId?: string | undefined,
	signal?: AbortSignal | undefined,
): Promise<readonly WatchlistItemResponse[]> {
	const data = await apiClient.get("/api/v1/market/watchlist/items", {
		params: {
			query: {
				...(accountId ? { account_id: accountId } : {}),
			},
		},
		...(signal ? { signal } : {}),
	});
	return data.items;
}

export type UpsertWatchlistItemInput = Partial<UpsertWatchlistItemRequest>;
export type ImportLegacyWatchlistItemInput = Omit<
	ImportLegacyWatchlistItemRequest,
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
	return apiClient.put("/api/v1/market/watchlist/items/{instrument_id}", {
		params: { path: { instrument_id: instrumentId } },
		body: { sort_order: 0, thesis: "", invalidation_condition: "", ...body },
	});
}

export async function batchUpsertWatchlistItems(
	items: readonly ImportLegacyWatchlistItemInput[],
): Promise<readonly WatchlistItemResponse[]> {
	const data = await apiClient.put("/api/v1/market/watchlist/items", {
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
	return apiClient.delete("/api/v1/market/watchlist/items/{instrument_id}", {
		params: { path: { instrument_id: instrumentId } },
	});
}

export async function importLegacyWatchlist(
	items: readonly ImportLegacyWatchlistItemInput[],
): Promise<ImportLegacyWatchlistResponse> {
	return apiClient.post("/api/v1/market/watchlist/import-legacy", {
		body: {
			items: items.map((item, idx) => ({
				sort_order: idx,
				thesis: "",
				invalidation_condition: "",
				...item,
			})),
		},
	});
}
