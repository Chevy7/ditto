import type { components } from "@/api/generated/schema";
import { apiClient } from "@/api/transport";

export type PortfolioRiskOverviewResponse = components["schemas"]["PortfolioRiskOverviewResponse"];
export type ExposureBarItemResponse = components["schemas"]["ExposureBarItemResponse"];
export type FactorHealthLightResponse = components["schemas"]["FactorHealthLightResponse"];

export const riskV2Keys = {
	all: ["portfolio-risk-v2"] as const,
	overview: (asOfDate: string, accountId?: string) =>
		[...riskV2Keys.all, "overview", asOfDate, accountId ?? "default"] as const,
};

export async function fetchPortfolioRiskOverview(params: {
	readonly asOfDate: string;
	readonly accountId?: string | undefined;
}): Promise<PortfolioRiskOverviewResponse> {
	return apiClient.get("/api/v1/portfolio/risk/overview", {
		params: {
			query: {
				as_of_date: params.asOfDate,
				...(params.accountId ? { account_id: params.accountId } : {}),
			},
		},
	});
}
