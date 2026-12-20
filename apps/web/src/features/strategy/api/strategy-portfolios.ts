import type { components } from "@/api/generated/schema";
import { apiClient, LONG_API_TIMEOUT_MS } from "@/api/transport";

export type StrategyPortfolioResponse = components["schemas"]["StrategyPortfolioResponse"];
export type StrategyPortfolioListResponse = components["schemas"]["StrategyPortfolioListResponse"];
export type PortfolioMemberRequest = components["schemas"]["PortfolioMemberRequest"];
export type PortfolioMemberResponse = components["schemas"]["PortfolioMemberResponse"];
export type CreateStrategyPortfolioRequest = components["schemas"]["CreateStrategyPortfolioRequest"];
export type UpdateStrategyPortfolioRequest = components["schemas"]["UpdateStrategyPortfolioRequest"];
export type DeleteStrategyPortfolioResponse = components["schemas"]["DeleteStrategyPortfolioResponse"];
export type StrategyPortfolioAnalyticsResponse = components["schemas"]["StrategyPortfolioAnalyticsResponse"];
export type RollingCorrelationResponse = components["schemas"]["RollingCorrelationResponse"];
export type StrategyPortfolioNettedSignalsResponse = components["schemas"]["StrategyPortfolioNettedSignalsResponse"];
export type NettedSignalItemResponse = components["schemas"]["NettedSignalItemResponse"];
export type NettedSymbolDetailResponse = components["schemas"]["NettedSymbolDetailResponse"];
export type MemberSymbolContributionResponse = components["schemas"]["MemberSymbolContributionResponse"];
export type PortfolioWeightingMode = components["schemas"]["WeightingMode"];
export type PortfolioRebalanceSyncMode = components["schemas"]["RebalanceSyncMode"];
export type PortfolioStatus = components["schemas"]["PortfolioStatus"];

export interface StrategyPortfolioAnalyticsParams {
	readonly asOfDate?: string | null;
	readonly lookbackDays?: number;
	readonly rollingWindow?: number;
}

export interface GenerateNettedSignalsInput {
	readonly signalDate?: string | null;
	readonly totalCapitalCny?: number;
	readonly persist?: boolean;
}

export const strategyPortfolioKeys = {
	all: ["strategy-portfolios"] as const,
	list: (status?: PortfolioStatus) => [...strategyPortfolioKeys.all, "list", status ?? "all"] as const,
	detail: (portfolioId: string) => [...strategyPortfolioKeys.all, "detail", portfolioId] as const,
	analytics: (portfolioId: string, asOfDate?: string | null, lookbackDays = 60, rollingWindow = 20) =>
		[
			...strategyPortfolioKeys.all,
			"analytics",
			portfolioId,
			asOfDate ?? "latest",
			lookbackDays,
			rollingWindow,
		] as const,
};

export async function listStrategyPortfolios(
	status?: PortfolioStatus,
	signal?: AbortSignal,
): Promise<readonly StrategyPortfolioResponse[]> {
	const data = await apiClient.get("/api/v1/strategies/v3/portfolios", {
		params: status ? { query: { status } } : {},
		...(signal ? { signal } : {}),
	});
	return data.portfolios;
}

export async function createStrategyPortfolio(
	body: CreateStrategyPortfolioRequest,
	signal?: AbortSignal,
): Promise<StrategyPortfolioResponse> {
	return apiClient.post("/api/v1/strategies/v3/portfolios", {
		body,
		...(signal ? { signal } : {}),
	});
}

export async function getStrategyPortfolio(
	portfolioId: string,
	signal?: AbortSignal,
): Promise<StrategyPortfolioResponse> {
	return apiClient.get("/api/v1/strategies/v3/portfolios/{portfolio_id}", {
		params: { path: { portfolio_id: portfolioId } },
		...(signal ? { signal } : {}),
	});
}

export async function updateStrategyPortfolio(
	portfolioId: string,
	body: UpdateStrategyPortfolioRequest,
	signal?: AbortSignal,
): Promise<StrategyPortfolioResponse> {
	return apiClient.put("/api/v1/strategies/v3/portfolios/{portfolio_id}", {
		params: { path: { portfolio_id: portfolioId } },
		body,
		...(signal ? { signal } : {}),
	});
}

export async function deleteStrategyPortfolio(
	portfolioId: string,
	signal?: AbortSignal,
): Promise<DeleteStrategyPortfolioResponse> {
	return apiClient.delete("/api/v1/strategies/v3/portfolios/{portfolio_id}", {
		params: { path: { portfolio_id: portfolioId } },
		...(signal ? { signal } : {}),
	});
}

export async function getStrategyPortfolioAnalytics(
	portfolioId: string,
	params: StrategyPortfolioAnalyticsParams = {},
	signal?: AbortSignal,
): Promise<StrategyPortfolioAnalyticsResponse> {
	const query: {
		as_of_date?: string | null;
		lookback_days?: number;
		rolling_window?: number;
	} = {};
	if (params.asOfDate) query.as_of_date = params.asOfDate;
	if (params.lookbackDays !== undefined) query.lookback_days = params.lookbackDays;
	if (params.rollingWindow !== undefined) query.rolling_window = params.rollingWindow;

	return apiClient.get("/api/v1/strategies/v3/portfolios/{portfolio_id}/analytics", {
		params: {
			path: { portfolio_id: portfolioId },
			query,
		},
		timeoutMs: LONG_API_TIMEOUT_MS,
		...(signal ? { signal } : {}),
	});
}

export async function generateStrategyPortfolioNettedSignals(
	portfolioId: string,
	input: GenerateNettedSignalsInput = {},
	signal?: AbortSignal,
): Promise<StrategyPortfolioNettedSignalsResponse> {
	return apiClient.post("/api/v1/strategies/v3/portfolios/{portfolio_id}/netted-signals", {
		params: { path: { portfolio_id: portfolioId } },
		body: {
			...(input.signalDate ? { signal_date: input.signalDate } : {}),
			total_capital_cny: input.totalCapitalCny ?? 1_000_000,
			persist: input.persist ?? true,
		},
		timeoutMs: LONG_API_TIMEOUT_MS,
		...(signal ? { signal } : {}),
	});
}

export type JointCashSimulationBody = components["schemas"]["SimulateJointCashRequest"];
export type JointCashSimulationResponse = components["schemas"]["JointCashSimulationResponse"];

export async function simulateStrategyPortfolioJointCash(
	portfolioId: string,
	body: JointCashSimulationBody,
	signal?: AbortSignal,
): Promise<JointCashSimulationResponse> {
	return apiClient.post("/api/v1/strategies/v3/portfolios/{portfolio_id}/simulate-joint", {
		params: { path: { portfolio_id: portfolioId } },
		body,
		timeoutMs: LONG_API_TIMEOUT_MS,
		...(signal ? { signal } : {}),
	});
}
