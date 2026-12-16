import type { components } from "@/api/generated/schema";
import { apiClient } from "@/api/transport";

export type StrategyResponse = components["schemas"]["StrategyResponse"];
export type StrategyVersionResponse = components["schemas"]["StrategyVersionResponse"];

export type FetchStrategiesParams = {
	readonly limit?: number;
	readonly offset?: number;
};

/** 列出策略（`GET /api/v1/strategies`；供回测目录策略下拉选择复用）。 */
export function fetchStrategies(params: FetchStrategiesParams = {}): Promise<StrategyResponse[]> {
	return apiClient.get("/api/v1/strategies", {
		params: {
			query: {
				...(params.limit === undefined ? {} : { limit: params.limit }),
				...(params.offset === undefined ? {} : { offset: params.offset }),
			},
		},
	});
}

/** 列出策略的治理版本（`GET /api/v1/strategies/{id}/versions`；供回测目录版本下拉选择复用）。 */
export function fetchStrategyVersions(strategyId: string): Promise<StrategyVersionResponse[]> {
	return apiClient.get("/api/v1/strategies/{strategy_id}/versions", {
		params: { path: { strategy_id: strategyId } },
	});
}
