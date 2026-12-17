import type { components } from "@/api/generated/schema";
import { apiClient } from "@/api/transport";

export type BacktestCostBreakdownResponse = components["schemas"]["BacktestCostBreakdownResponse"];
export type BacktestCostComparisonResponse = components["schemas"]["BacktestCostComparisonResponse"];
export type Post5dImpactContributorResponse = components["schemas"]["Post5dImpactContributorResponse"];
export type DivergencePointSeriesItemResponse = components["schemas"]["DivergencePointSeriesItemResponse"];
export type BacktestDivergenceAnalysisResponse = components["schemas"]["BacktestDivergenceAnalysisResponse"];
export type BacktestDivergenceComparisonResponse = components["schemas"]["BacktestDivergenceComparisonResponse"];

export interface BacktestCompareDivergenceParams {
	readonly baselineRunId: string;
	readonly variantRunId: string;
	readonly significanceThresholdPp?: number | undefined;
	readonly postWindowDays?: number | undefined;
}

export const backtestDivergenceKeys = {
	all: ["backtest-divergence"] as const,
	compare: (baselineRunId: string, variantRunId: string, significanceThresholdPp = 0.15, postWindowDays = 5) =>
		[...backtestDivergenceKeys.all, baselineRunId, variantRunId, significanceThresholdPp, postWindowDays] as const,
};

export function fetchBacktestCompareDivergence(
	params: BacktestCompareDivergenceParams,
	signal?: AbortSignal,
): Promise<BacktestDivergenceComparisonResponse> {
	return apiClient.get("/api/v1/backtests/compare-divergence", {
		params: {
			query: {
				baseline_run_id: params.baselineRunId,
				variant_run_id: params.variantRunId,
				...(params.significanceThresholdPp !== undefined
					? { significance_threshold_pp: params.significanceThresholdPp }
					: {}),
				...(params.postWindowDays !== undefined ? { post_window_days: params.postWindowDays } : {}),
			},
		},
		...(signal ? { signal } : {}),
	});
}
