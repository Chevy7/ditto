import type { components, operations } from "@/api/generated/schema";
import { apiClient } from "@/api/transport";
import type { HistoryComparison, ModelHistory } from "./account-models";

export type PortfolioComparisonIdentity = operations["portfolio_get_comparison"]["parameters"]["query"];
export type PortfolioScenarioRequest = components["schemas"]["PortfolioScenarioRequest"];
export type PortfolioComparison = components["schemas"]["PortfolioComparisonResponse"];
export type PortfolioScenarioPreview = components["schemas"]["PortfolioScenarioPreviewResponse"];
export type ModelHistoryIdentity = operations["portfolio_get_model_history"]["parameters"]["query"];
export type HistoryComparisonIdentity = operations["portfolio_get_history_comparison"]["parameters"]["query"];
export type { HistoryComparison, ModelHistory } from "./account-models";

export function fetchPortfolioComparison(identity: PortfolioComparisonIdentity): Promise<PortfolioComparison> {
	return apiClient.get("/api/v1/portfolio/comparison", {
		params: { query: identity },
	});
}

export async function fetchModelHistory(identity: ModelHistoryIdentity): Promise<ModelHistory> {
	return (await apiClient.get("/api/v1/portfolio/model-history", {
		params: { query: identity },
	})) as unknown as ModelHistory;
}

export async function fetchHistoryComparison(identity: HistoryComparisonIdentity): Promise<HistoryComparison> {
	const raw = (await apiClient.get("/api/v1/portfolio/history-comparison", {
		params: { query: identity },
	})) as unknown as HistoryComparison;
	return { ...raw, benchmark: raw.benchmark ?? null };
}

export interface StrategyOption {
	readonly strategy_id: string;
	readonly name: string;
}

export async function fetchStrategyOptions(): Promise<readonly StrategyOption[]> {
	const payload = await apiClient.get("/api/v1/strategies");
	return payload.strategies.map((entry) => ({
		strategy_id: entry.strategy_id,
		name: entry.name,
	}));
}

export function previewPortfolioScenario(request: PortfolioScenarioRequest): Promise<PortfolioScenarioPreview> {
	return apiClient.post("/api/v1/portfolio/scenarios/preview", { body: request });
}
