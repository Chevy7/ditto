import type { components } from "@/api/generated/schema";
import { apiClient } from "@/api/transport";

export type BlindReplayActionLiteral = components["schemas"]["BlindReplayActionLiteral"];
export type BlindReplayCaliberLiteral = components["schemas"]["BlindReplayCaliberLiteral"];
export type BlindReplayBarResponse = components["schemas"]["BlindReplayBarResponse"];
export type BlindReplayLockedDecisionResponse = components["schemas"]["BlindReplayLockedDecisionResponse"];
export type BlindReplayOutcomeResponse = components["schemas"]["BlindReplayOutcomeResponse"];
export type BlindReplayStepViewResponse = components["schemas"]["BlindReplayStepViewResponse"];
export type BlindReplaySessionSummaryResponse = components["schemas"]["BlindReplaySessionSummaryResponse"];
export type BlindReplaySessionListResponse = components["schemas"]["BlindReplaySessionListResponse"];
export type BlindReplaySessionDetailResponse = components["schemas"]["BlindReplaySessionDetailResponse"];
export type CreateBlindReplaySessionRequest = components["schemas"]["CreateBlindReplaySessionRequest"];
export type StepBlindReplayRequest = components["schemas"]["StepBlindReplayRequest"];
export type LockBlindReplayRequest = components["schemas"]["LockBlindReplayRequest"];

export const BLIND_REPLAY_CALIBER_LABELS: Readonly<Record<BlindReplayCaliberLiteral, string>> = {
	first_observation: "首次盲测",
	rewind_review: "回看",
	retry_practice: "再次练习",
};

export const BLIND_REPLAY_ACTION_LABELS: Readonly<Record<BlindReplayActionLiteral, string>> = {
	hold: "继续持有",
	trim_half: "减仓一半",
	exit_all: "全部退出",
};

export const blindReplayKeys = {
	all: ["portfolio", "blind-replay"] as const,
	sessions: (params?: { readonly accountId?: string | undefined; readonly instrumentId?: number | undefined }) =>
		[
			...blindReplayKeys.all,
			"sessions",
			params?.accountId ?? "",
			params?.instrumentId !== undefined ? String(params.instrumentId) : "",
		] as const,
};

export function listBlindReplaySessions(
	params?: { readonly accountId?: string | undefined; readonly instrumentId?: number | undefined },
	signal?: AbortSignal,
): Promise<BlindReplaySessionListResponse> {
	const query: { account_id?: string; instrument_id?: number } = {};
	if (params?.accountId) query.account_id = params.accountId;
	if (params?.instrumentId !== undefined) query.instrument_id = params.instrumentId;
	return apiClient.get("/api/v1/portfolio/reviews/blind-replay/sessions", {
		...(Object.keys(query).length > 0 ? { params: { query } } : {}),
		...(signal ? { signal } : {}),
	});
}

export function createBlindReplaySession(
	body: CreateBlindReplaySessionRequest,
	signal?: AbortSignal,
): Promise<BlindReplaySessionDetailResponse> {
	return apiClient.post("/api/v1/portfolio/reviews/blind-replay/sessions", {
		body,
		...(signal ? { signal } : {}),
	});
}

export function stepBlindReplaySession(
	sessionId: string,
	body: StepBlindReplayRequest,
	signal?: AbortSignal,
): Promise<BlindReplaySessionDetailResponse> {
	return apiClient.post("/api/v1/portfolio/reviews/blind-replay/sessions/{session_id}/step", {
		params: { path: { session_id: sessionId } },
		body,
		...(signal ? { signal } : {}),
	});
}

export function lockBlindReplaySession(
	sessionId: string,
	body: LockBlindReplayRequest,
	signal?: AbortSignal,
): Promise<BlindReplaySessionDetailResponse> {
	return apiClient.post("/api/v1/portfolio/reviews/blind-replay/sessions/{session_id}/lock", {
		params: { path: { session_id: sessionId } },
		body,
		...(signal ? { signal } : {}),
	});
}

export function retryBlindReplaySession(
	sessionId: string,
	signal?: AbortSignal,
): Promise<BlindReplaySessionDetailResponse> {
	return apiClient.post("/api/v1/portfolio/reviews/blind-replay/sessions/{session_id}/retry", {
		params: { path: { session_id: sessionId } },
		...(signal ? { signal } : {}),
	});
}
