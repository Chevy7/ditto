import type { components } from "@/api/generated/schema";
import { apiClient } from "@/api/transport";

export type TechnicalAnalysisRequest = components["schemas"]["TechnicalAnalysisRequest"];
export type TechnicalAnalysisSnapshot = components["schemas"]["TechnicalAnalysisSnapshotResponse"];
export type TechnicalAnalysisSpecRequest = components["schemas"]["TechnicalAnalysisSpecRequest"];
export type TechnicalAnalysisDirection = components["schemas"]["Direction"];
export type TechnicalAnalysisIndicator = components["schemas"]["TechnicalAnalysisIndicatorResponse"];

export function queryTechnicalAnalysis(
	instrumentId: number,
	body: TechnicalAnalysisRequest,
	signal: AbortSignal,
): Promise<TechnicalAnalysisSnapshot> {
	return apiClient.post("/api/v1/instruments/{instrument_id}/technical-analysis", {
		params: { path: { instrument_id: instrumentId } },
		body,
		signal,
	});
}
