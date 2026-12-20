import type { components } from "@/api/generated/schema";
import { apiClient } from "@/api/transport";

export type InstrumentDualContextResponse = components["schemas"]["InstrumentDualContextResponse"];
export type DualContextCandidateResponse = components["schemas"]["DualContextCandidateResponse"];
export type DualContextTodayPlanResponse = components["schemas"]["DualContextTodayPlanResponse"];
export type DualContextPlanProgressResponse = components["schemas"]["DualContextPlanProgressResponse"];
export type InstrumentObservationResponse = components["schemas"]["InstrumentObservationResponse"];
export type CreateObservationRequest = components["schemas"]["CreateObservationRequest"];
export type DeleteObservationResponse = components["schemas"]["DeleteObservationResponse"];

export interface FetchInstrumentDualContextParams {
	readonly asOfDate?: string | undefined;
	readonly phase?: "PRE_OPEN" | "POST_CLOSE" | undefined;
	readonly accountId?: string | undefined;
}

export interface ListObservationsParams {
	readonly instrumentId?: number | undefined;
	readonly limit?: number | undefined;
}

export const dualContextKeys = {
	all: ["instrument-dual-context"] as const,
	context: (instrumentId: number, params: FetchInstrumentDualContextParams = {}) =>
		[...dualContextKeys.all, instrumentId, params] as const,
	observations: (instrumentId?: number | undefined) => ["instrument-observations", instrumentId ?? "all"] as const,
};

export async function fetchInstrumentDualContext(
	instrumentId: number,
	params: FetchInstrumentDualContextParams = {},
): Promise<InstrumentDualContextResponse> {
	return apiClient.get("/api/v1/market/instruments/{instrument_id}/dual-context", {
		params: {
			path: { instrument_id: instrumentId },
			query: {
				...(params.asOfDate ? { as_of_date: params.asOfDate } : {}),
				...(params.phase ? { phase: params.phase } : {}),
				...(params.accountId ? { account_id: params.accountId } : {}),
			},
		},
	});
}

export async function listInstrumentObservations(
	params: ListObservationsParams = {},
): Promise<readonly InstrumentObservationResponse[]> {
	const data = await apiClient.get("/api/v1/market/observations", {
		params: {
			query: {
				...(params.instrumentId !== undefined ? { instrument_id: params.instrumentId } : {}),
				...(params.limit !== undefined ? { limit: params.limit } : {}),
			},
		},
	});
	return data.observations;
}

export async function createInstrumentObservation(
	body: CreateObservationRequest,
): Promise<InstrumentObservationResponse> {
	return apiClient.post("/api/v1/market/observations", { body });
}

export async function deleteInstrumentObservation(observationId: string): Promise<DeleteObservationResponse> {
	return apiClient.delete("/api/v1/market/observations/{observation_id}", {
		params: { path: { observation_id: observationId } },
	});
}
