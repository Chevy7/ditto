import type { components } from "@/api/generated/schema";
import { apiClient } from "@/api/transport";
import { screenerVisitKeys } from "@/entities/instrument";

export type ScreenerSpecRequest = components["schemas"]["ScreenerSpecRequest"];
export type ScreenerSpecResponse = components["schemas"]["ScreenerSpecResponse"];
export type ScreenerCandidateResponse = components["schemas"]["ScreenerCandidateResponse"];
export type ScreenerRunSnapshotResponse = components["schemas"]["ScreenerRunSnapshotResponse"];
export type ScreenerChangeSourceResponse = components["schemas"]["ScreenerChangeSourceResponse"];
export type ScreenerChangeItemResponse = components["schemas"]["ScreenerChangeItemResponse"];
export type ScreenerChangeListResponse = components["schemas"]["ScreenerChangeListResponse"];
export type RunScreenerRequest = components["schemas"]["RunScreenerRequest"];
export type ScreenerToStrategyDraftRequest = components["schemas"]["ScreenerToStrategyDraftRequest"];
export type UpsertWatchedScreenerRequest = components["schemas"]["UpsertWatchedScreenerRequest"];
export type StrategyDraftReceipt = components["schemas"]["StrategySpecResponse"];

export const screenerKeys = {
	...screenerVisitKeys,
	watched: (enabledOnly: boolean) => [...screenerKeys.all, "watched", enabledOnly] as const,
	changes: (observationDate: string, screenerIds?: readonly string[]) =>
		[...screenerKeys.all, "changes", observationDate, ...(screenerIds ?? [])] as const,
};

export async function runScreener(body: RunScreenerRequest): Promise<ScreenerRunSnapshotResponse> {
	return apiClient.post("/api/v1/markets/screener/run", { body });
}

export async function fetchScreenerDailyChanges(
	observationDate: string,
	screenerIds?: readonly string[],
	phase?: RunScreenerRequest["phase"],
): Promise<ScreenerChangeListResponse> {
	return apiClient.get("/api/v1/markets/screener/changes", {
		params: {
			query: {
				observation_date: observationDate,
				...(phase ? { phase } : {}),
				...(screenerIds && screenerIds.length > 0 ? { screener_id: [...screenerIds] } : {}),
			},
		},
	});
}

export async function convertScreenerToStrategyDraft(
	body: ScreenerToStrategyDraftRequest,
): Promise<StrategyDraftReceipt> {
	return apiClient.post("/api/v1/markets/screener/to-strategy-draft", { body });
}

export async function listWatchedScreeners(enabledOnly = true): Promise<readonly ScreenerSpecResponse[]> {
	const data = await apiClient.get("/api/v1/markets/screener/watched", {
		params: { query: { enabled_only: enabledOnly } },
	});
	return data.screeners;
}

export async function upsertWatchedScreener(body: UpsertWatchedScreenerRequest): Promise<ScreenerSpecResponse> {
	return apiClient.post("/api/v1/markets/screener/watched", { body });
}

export async function deleteWatchedScreener(screenerId: string): Promise<boolean> {
	const receipt = await apiClient.delete("/api/v1/markets/screener/watched/{screener_id}", {
		params: { path: { screener_id: screenerId } },
	});
	return receipt.deleted;
}
