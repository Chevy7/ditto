import type { components } from "@/api/generated/schema";
import { apiClient } from "@/api/transport";

export type ScreenerSpecBody = components["schemas"]["ScreenerSpecBody"];
export type ScreenerSpecResponse = components["schemas"]["ScreenerSpecResponse"];
export type ScreenerCandidateResponse = components["schemas"]["ScreenerCandidateResponse"];
export type ScreenerRunSnapshotResponse = components["schemas"]["ScreenerRunSnapshotResponse"];
export type ScreenerChangeSourceResponse = components["schemas"]["ScreenerChangeSourceResponse"];
export type ScreenerChangeItemResponse = components["schemas"]["ScreenerChangeItemResponse"];
export type ScreenerChangeListResponse = components["schemas"]["ScreenerChangeListResponse"];
export type RunScreenerV2Body = components["schemas"]["RunScreenerV2Body"];
export type ScreenerToStrategyDraftBody = components["schemas"]["ScreenerToStrategyDraftBody"];
export type UpsertWatchedScreenerBody = components["schemas"]["UpsertWatchedScreenerBody"];
export type StrategyV3DraftReceipt = components["schemas"]["StrategyV3Response"];

export const screenerV2Keys = {
	all: ["screener-v2"] as const,
	watched: (enabledOnly: boolean) => [...screenerV2Keys.all, "watched", enabledOnly] as const,
	changes: (observationDate: string, screenerIds?: readonly string[]) =>
		[...screenerV2Keys.all, "changes", observationDate, ...(screenerIds ?? [])] as const,
};

export async function runScreenerV2(body: RunScreenerV2Body): Promise<ScreenerRunSnapshotResponse> {
	return apiClient.post("/api/v1/markets/screener/run", { body });
}

export async function fetchScreenerDailyChanges(
	observationDate: string,
	screenerIds?: readonly string[],
): Promise<ScreenerChangeListResponse> {
	return apiClient.get("/api/v1/markets/screener/changes", {
		params: {
			query: {
				observation_date: observationDate,
				...(screenerIds && screenerIds.length > 0 ? { screener_id: [...screenerIds] } : {}),
			},
		},
	});
}

export async function convertScreenerToStrategyDraft(
	body: ScreenerToStrategyDraftBody,
): Promise<StrategyV3DraftReceipt> {
	return apiClient.post("/api/v1/markets/screener/to-strategy-draft", { body });
}

export async function listWatchedScreeners(enabledOnly = true): Promise<readonly ScreenerSpecResponse[]> {
	const data = await apiClient.get("/api/v1/markets/screener/watched", {
		params: { query: { enabled_only: enabledOnly } },
	});
	return data.screeners;
}

export async function upsertWatchedScreener(body: UpsertWatchedScreenerBody): Promise<ScreenerSpecResponse> {
	return apiClient.post("/api/v1/markets/screener/watched", { body });
}

export async function deleteWatchedScreener(screenerId: string): Promise<boolean> {
	return apiClient.delete("/api/v1/markets/screener/watched/{screener_id}", {
		params: { path: { screener_id: screenerId } },
	});
}
