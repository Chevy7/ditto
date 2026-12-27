import type { BacktestDivergenceAnalysisResponse } from "../api/backtest-divergence";

type Readings = Pick<
	BacktestDivergenceAnalysisResponse,
	| "comparison_status"
	| "summary_sentence"
	| "first_divergence_date"
	| "same_day_return_diff_pp"
	| "post_5d_cumulative_diff_pp"
	| "post_window_observed_days"
	| "common_date_count"
	| "missing_trading_days"
>;

export interface ComparisonReadings {
	readonly baseline: string;
	readonly variant: string;
	readonly analysis: Readings;
}

export function divergenceLabel(a: Readings): string {
	switch (a.comparison_status) {
		case "incomparable_no_overlap":
			return "不可比较";
		case "coincident":
			return "全窗未达阈值";
		case "divergent_short_window":
			return `后续仅 ${a.post_window_observed_days} / 5 日，暂不计算复合收益差`;
		case "divergent":
			return "后续 5 日复合收益差 · 从分歧次日起算";
	}
}

export function divergenceRecord({ baseline, variant, analysis: a }: ComparisonReadings): string {
	const direction = `${variant} − ${baseline}`.replace(/[\r\n,]/g, " ");
	return [
		`first_divergence=${a.comparison_status}`,
		direction,
		divergenceLabel(a),
		...(a.comparison_status === "incomparable_no_overlap" && a.summary_sentence
			? [`reason=${a.summary_sentence.replace(/[\r\n,]/g, " ")}`]
			: []),
		"threshold_pp=0.15",
		`common_days=${a.common_date_count}`,
		`first=${a.first_divergence_date ?? "NA"}`,
		`d0_pp=${a.same_day_return_diff_pp ?? "NA"}`,
		`observed=${a.post_window_observed_days}/5`,
		`post5_pp=${a.post_5d_cumulative_diff_pp ?? "NA"}`,
		`missing=${a.missing_trading_days?.join("|") || "NA"}`,
	].join(" · ");
}
