import { HttpResponse, http } from "msw";
import { describe, expect, it } from "vitest";
import { server } from "@/test/setup-msw";
import { backtestDivergenceKeys, fetchBacktestCompareDivergence } from "./backtest-divergence";

describe("backtest-divergence API adapter", () => {
	it("builds stable query keys and maps first-divergence-day comparison payloads", async () => {
		let capturedUrl = "";
		server.use(
			http.get("/api/v1/backtests/compare-divergence", ({ request }) => {
				capturedUrl = request.url;
				return HttpResponse.json({
					data: {
						baseline_run_id: "bt-001",
						variant_run_id: "bt-002",
						baseline_strategy_id: "strat-a",
						variant_strategy_id: "strat-b",
						analysis: {
							is_coincident: false,
							comparison_status: "divergent",
							common_date_count: 7,
							post_window_observed_days: 5,
							missing_trading_days: [],
							summary_sentence: "首个分歧日为 2026-06-12，当日收益差 +0.42 pp。",
							first_divergence_date: "2026-06-12",
							same_day_return_diff_pp: 0.42,
							post_5d_window_dates: ["2026-06-15", "2026-06-16", "2026-06-17", "2026-06-18", "2026-06-19"],
							post_5d_cumulative_diff_pp: 1.35,
							post_5d_impact_contributors: [
								{
									instrument_id: 1,
									symbol: "600519.SH",
									name: "贵州茅台",
									impact_pp: 0.88,
									weight_diff_pct: 5.0,
									window_start_date: "2026-06-15",
									window_end_date: "2026-06-19",
									includes_divergence_day: false,
								},
							],
							cost_breakdown: {
								baseline: {
									commission: 1200,
									stamp_duty: 900,
									transfer_fee: 40,
									slippage: 650,
									total_cost: 2790,
								},
								variant: {
									commission: 980,
									stamp_duty: 760,
									transfer_fee: 32,
									slippage: 510,
									total_cost: 2282,
								},
								delta: {
									commission: -220,
									stamp_duty: -140,
									transfer_fee: -8,
									slippage: -140,
									total_cost: -508,
								},
							},
							aligned_series: [
								{
									trade_date: "2026-06-11",
									baseline_nav: 1.0,
									variant_nav: 1.0,
									baseline_daily_return_pct: 0,
									variant_daily_return_pct: 0,
									daily_return_diff_pp: 0,
									cumulative_gap_pp: 0,
								},
								{
									trade_date: "2026-06-12",
									baseline_nav: 1.005,
									variant_nav: 1.0092,
									baseline_daily_return_pct: 0.5,
									variant_daily_return_pct: 0.92,
									daily_return_diff_pp: 0.42,
									cumulative_gap_pp: 0.42,
								},
							],
						},
					},
				});
			}),
		);

		expect(backtestDivergenceKeys.compare("bt-001", "bt-002")).toEqual([
			"backtest-divergence",
			"bt-001",
			"bt-002",
			0.15,
			5,
		]);
		expect(backtestDivergenceKeys.compare("bt-001", "bt-002", 0.25, 10)).toEqual([
			"backtest-divergence",
			"bt-001",
			"bt-002",
			0.25,
			10,
		]);

		const controller = new AbortController();
		const result = await fetchBacktestCompareDivergence(
			{
				baselineRunId: "bt-001",
				variantRunId: "bt-002",
				significanceThresholdPp: 0.2,
				postWindowDays: 5,
			},
			controller.signal,
		);
		expect(capturedUrl).toContain("baseline_run_id=bt-001");
		expect(capturedUrl).toContain("variant_run_id=bt-002");
		expect(capturedUrl).toContain("significance_threshold_pp=0.2");
		expect(capturedUrl).toContain("post_window_days=5");
		expect(result.analysis.first_divergence_date).toBe("2026-06-12");
		expect(result.analysis.same_day_return_diff_pp).toBe(0.42);
		expect(result.analysis.post_5d_impact_contributors[0]?.includes_divergence_day).toBe(false);
		expect(result.analysis.cost_breakdown?.delta.total_cost).toBe(-508);

		const defaultCall = await fetchBacktestCompareDivergence({
			baselineRunId: "bt-001",
			variantRunId: "bt-002",
		});
		expect(defaultCall.baseline_run_id).toBe("bt-001");
	});
});
