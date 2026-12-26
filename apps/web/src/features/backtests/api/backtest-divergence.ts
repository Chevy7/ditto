import type { components } from "@/api/generated/schema";
import { apiClient } from "@/api/transport";
import { isValidIsoCalendarDate } from "@/lib/iso-calendar-date";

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

export async function fetchBacktestCompareDivergence(
	params: BacktestCompareDivergenceParams,
	signal?: AbortSignal,
): Promise<BacktestDivergenceComparisonResponse> {
	const result = await apiClient.get("/api/v1/backtests/compare-divergence", {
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
	if (
		result.baseline_run_id !== params.baselineRunId ||
		result.variant_run_id !== params.variantRunId ||
		!consistentDivergence(result.analysis)
	) {
		throw new Error("比较对象、分歧状态或观察天数与读数不符");
	}
	return result;
}

function consistentDivergence(data: BacktestDivergenceAnalysisResponse): boolean {
	const {
		comparison_status: status,
		first_divergence_date: day,
		same_day_return_diff_pp: delta,
		post_window_observed_days: n,
		post_5d_window_dates: dates,
		post_5d_cumulative_diff_pp: post,
	} = data;
	if (
		!Array.isArray(dates) ||
		dates.length !== n ||
		n > 5 ||
		!Number.isSafeInteger(data.common_date_count) ||
		data.common_date_count < 0
	)
		return false;
	if (
		!Array.isArray(data.missing_trading_days) ||
		(status !== "incomparable_no_overlap" && data.missing_trading_days.length > 0)
	)
		return false;
	if (status === "incomparable_no_overlap" || status === "coincident") {
		return (
			data.is_coincident === (status === "coincident") &&
			day === null &&
			delta === null &&
			n === 0 &&
			post === null &&
			(status !== "coincident" || data.common_date_count >= 2)
		);
	}
	if (
		data.is_coincident ||
		!day ||
		!isValidIsoCalendarDate(day) ||
		!Number.isFinite(delta) ||
		delta === 0 ||
		data.common_date_count < n + 2 ||
		dates.some((d, i) => !isValidIsoCalendarDate(d) || d <= (dates[i - 1] ?? day))
	)
		return false;
	if (status === "divergent_short_window") return n < 5 && post === null;
	return status === "divergent" && n === 5 && Number.isFinite(post);
}
