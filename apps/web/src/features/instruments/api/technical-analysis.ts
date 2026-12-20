import type { components } from "@/api/generated/schema";
import { apiClient } from "@/api/transport";

export type TechnicalAnalysisRequest = components["schemas"]["TechnicalAnalysisRequest"];
export type TechnicalAnalysisSnapshot = components["schemas"]["TechnicalAnalysisSnapshotResponse"];
export type TechnicalAnalysisSpecRequest = components["schemas"]["TechnicalAnalysisSpecRequest"];
export type TechnicalAnalysisDirection = components["schemas"]["Direction"];
export type TechnicalAnalysisIndicator = components["schemas"]["TechnicalAnalysisIndicatorResponse"];

export function queryTechnicalAnalysis(body: TechnicalAnalysisRequest): Promise<TechnicalAnalysisSnapshot> {
	return apiClient.post("/api/v1/technical-analysis/snapshots/query", { body });
}
