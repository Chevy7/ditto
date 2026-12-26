import type { components } from "@/api/generated/schema";
import { apiClient } from "@/api/transport";
import { CONSOLIDATED_MANUAL_ACCOUNT_ID, isConsolidatedManualAccountId } from "./account-models";

export type PortfolioRiskOverviewResponse = components["schemas"]["PortfolioRiskOverviewResponse"];
export type ExposureBarItemResponse = components["schemas"]["ExposureBarItemResponse"];
export type FactorHealthLightResponse = components["schemas"]["FactorHealthLightResponse"];
export type HoldingsCorrelationMatrixResponse = components["schemas"]["HoldingsCorrelationMatrixResponse"];
export type CorrelatedPairResponse = components["schemas"]["CorrelatedPairResponse"];
export type PortfolioLiquiditySummaryResponse = components["schemas"]["PortfolioLiquiditySummaryResponse"];
export type IndustryLiquidityItemResponse = components["schemas"]["IndustryLiquidityItemResponse"];
export type HoldingLiquidityItemResponse = components["schemas"]["HoldingLiquidityItemResponse"];
export type PortfolioRiskScenarioRecomputeRequest = components["schemas"]["PortfolioRiskScenarioRecomputeRequest"];
export type PortfolioRiskScenarioRecomputeResponse = components["schemas"]["PortfolioRiskScenarioRecomputeResponse"];
export type ScenarioCovarianceRiskResponse = components["schemas"]["ScenarioCovarianceRiskResponse"];
export type MacroStressShockTierResponse = components["schemas"]["MacroStressShockTierResponse"];
export type ScenarioTradeDraftRequest = components["schemas"]["ScenarioTradeDraftRequest"];

export const riskKeys = {
	all: ["portfolio-risk-v2"] as const,
	overview: (asOfDate: string, accountId?: string, consolidatedManual?: boolean) =>
		[
			...riskKeys.all,
			"overview",
			asOfDate,
			consolidatedManual || isConsolidatedManualAccountId(accountId)
				? CONSOLIDATED_MANUAL_ACCOUNT_ID
				: (accountId ?? "default"),
		] as const,
};

export async function fetchPortfolioRiskOverview(params: {
	readonly asOfDate: string;
	readonly phase?: "PRE_OPEN" | "POST_CLOSE" | undefined;
	readonly generation?: number | undefined;
	readonly accountId?: string | undefined;
	readonly consolidatedManual?: boolean | undefined;
}): Promise<PortfolioRiskOverviewResponse> {
	const consolidated = Boolean(params.consolidatedManual) || isConsolidatedManualAccountId(params.accountId);
	const receipt = await apiClient.get("/api/v1/portfolio/risk/overview", {
		params: {
			query: {
				as_of_date: params.asOfDate,
				...(params.phase ? { phase: params.phase } : {}),
				...(params.generation != null ? { lake_generation_id: params.generation } : {}),
				...(consolidated
					? { account_id: CONSOLIDATED_MANUAL_ACCOUNT_ID, consolidated_manual: true }
					: params.accountId
						? { account_id: params.accountId }
						: {}),
			},
		},
	});
	const expectedAccount = consolidated ? CONSOLIDATED_MANUAL_ACCOUNT_ID : params.accountId;
	if (
		(expectedAccount && receipt.account_id !== expectedAccount) ||
		receipt.as_of_date !== params.asOfDate ||
		receipt.phase !== (params.phase ?? "POST_CLOSE") ||
		!Number.isSafeInteger(receipt.lake_generation_id) ||
		receipt.lake_generation_id < 0 ||
		(params.generation != null && receipt.lake_generation_id !== params.generation)
	)
		throw new Error("风险总览的账户、时相或行情代际不符，请重新核对");
	return receipt;
}

export async function recomputeRiskScenario(
	body: PortfolioRiskScenarioRecomputeRequest,
): Promise<PortfolioRiskScenarioRecomputeResponse> {
	const receipt = await apiClient.post("/api/v1/portfolio/risk/scenario-recompute", { body });
	if (
		(body.account_id && receipt.account_id !== body.account_id) ||
		receipt.as_of_date !== body.as_of_date ||
		receipt.phase !== (body.phase ?? "POST_CLOSE") ||
		!Number.isSafeInteger(receipt.lake_generation_id) ||
		receipt.lake_generation_id < 0 ||
		(body.lake_generation_id != null && receipt.lake_generation_id !== body.lake_generation_id) ||
		(body.expected_ledger_hash && receipt.ledger_hash !== body.expected_ledger_hash) ||
		(body.window_days != null && receipt.window_days !== body.window_days) ||
		(body.covariance_method != null && receipt.covariance_method_requested !== body.covariance_method) ||
		!["computed", "insufficient_history"].includes(receipt.status)
	)
		throw new Error("情景重算与风险总览不一致，请重新核对");
	return receipt;
}
