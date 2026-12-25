import { HttpResponse, http } from "msw";
import { describe, expect, it } from "vitest";
import { server } from "@/test/setup-msw";
import {
	computeCapacityCurve,
	fetchClassicBacktestRecipes,
	runFastScreen,
	runParameterSweep,
	runWalkForward,
} from "./dual-speed";

const SAMPLE_DSR = {
	observed_sharpe: 1.52,
	expected_max_sharpe: 0.94,
	sharpe_std_error: 0.21,
	deflated_sharpe_prob: 0.96,
	n_trials: 12,
	n_observations: 244,
	skewness: -0.1,
	excess_kurtosis: 1.2,
	is_statistically_significant: true,
};

const SAMPLE_TEARSHEET = {
	top_drawdowns: [
		{
			rank: 1,
			peak_date: "2024-03-01",
			trough_date: "2024-04-15",
			recovery_date: "2024-05-20",
			depth_rate: -0.084,
			underwater_days: 54,
			top_drag_instrument: "510300.SH",
		},
	],
	monthly_returns: [{ year: 2024, months: { "1": 0.024, "2": -0.011 }, ytd_rate: 0.013 }],
	rolling_metrics: [
		{
			trade_date: "2024-06-01",
			rolling_sharpe_60d: 1.4,
			rolling_sharpe_120d: 1.2,
			rolling_beta_60d: 0.85,
			rolling_excess_60d_rate: 0.031,
		},
	],
	regime_performance: [
		{
			regime: "低波上行",
			days: 120,
			annual_return_rate: 0.182,
			annual_volatility_rate: 0.121,
			sharpe: 1.45,
			max_drawdown_rate: -0.042,
			win_rate: 0.58,
		},
	],
	capacity_curve: [
		{
			capital_cny: 500_000,
			annual_return_rate: 0.165,
			sharpe: 1.5,
			max_drawdown_rate: -0.061,
			cost_drag_rate: 0.006,
			adv_capped_orders: 0,
		},
	],
};

describe("dual-speed backtest API adapter", () => {
	it("fetches recipes and executes fast-screen, parameter-sweep, walk-forward, and capacity-curve", async () => {
		server.use(
			http.get("*/api/v1/backtests/recipes", () =>
				HttpResponse.json({
					data: [
						{
							recipe_id: "etf-slope-r2",
							title: "ETF 斜率R²动量轮动",
							description: "宽基与行业 ETF 轮动",
							expression: "ts_slope(etf.close, 20) * ts_r2(etf.close, 20)",
							expression_template: "ts_slope(etf.close, {win}) * ts_r2(etf.close, {win})",
							asset_class: "etf",
							rebalance_freq: "weekly",
							price_mode: "next_open",
							top_k: 3,
							impact_y: 0.25,
							max_adv_participation: 0.05,
							sweep_param_x_name: "win",
							sweep_param_x_values: [10, 20, 30],
							sweep_param_y_name: "top_k",
							sweep_param_y_values: [2, 3, 5],
						},
					],
				}),
			),
			http.post("*/api/v1/backtests/fast-screen", () =>
				HttpResponse.json({
					data: {
						strategy_family: "etf-slope-r2",
						trial_count: 12,
						elapsed_ms: 48,
						total_return_rate: 0.225,
						annual_return_rate: 0.184,
						annual_volatility_rate: 0.118,
						sharpe: 1.52,
						calmar: 2.1,
						max_drawdown_rate: -0.084,
						total_turnover: 3.2,
						total_fees: 1800,
						total_slippage: 420,
						cost_drag_rate: 0.0022,
						adv_capped_orders: 1,
						blocked_orders: 0,
						nav_series: [
							["2024-01-02", 1_000_000],
							["2024-11-15", 1_225_000],
						],
						dsr: SAMPLE_DSR,
						tearsheet: SAMPLE_TEARSHEET,
					},
				}),
			),
			http.post("*/api/v1/backtests/parameter-sweep", () =>
				HttpResponse.json({
					data: {
						strategy_family: "etf-slope-r2",
						param_x_name: "win",
						param_x_values: [10, 20],
						param_y_name: "top_k",
						param_y_values: [2, 3],
						trial_count: 16,
						plateau_smoothness_score: 0.82,
						elapsed_ms: 880,
						best_x_index: 1,
						best_y_index: 1,
						sharpe_grid: [
							[1.1, 1.3],
							[1.4, 1.55],
						],
						cells: [
							{
								x_index: 1,
								y_index: 1,
								param_x: 20,
								param_y: 3,
								sharpe: 1.55,
								annual_return_rate: 0.191,
								max_drawdown_rate: -0.079,
								calmar: 2.4,
								total_turnover: 3.1,
								nav_preview: [1.0, 1.08, 1.19],
							},
						],
						dsr: SAMPLE_DSR,
						pbo: {
							pbo: 0.18,
							logit_mean: -0.9,
							logit_median: -0.8,
							oos_rank_mean: 0.72,
							oos_sharpe_mean: 1.1,
							is_oos_rank_corr: 0.65,
							n_partitions: 8,
							n_combinations: 70,
							n_trials: 16,
							degradation_slope: 0.12,
						},
					},
				}),
			),
			http.post("*/api/v1/backtests/walk-forward", () =>
				HttpResponse.json({
					data: {
						folds: [
							{
								fold_index: 0,
								train_start: "2022-01-01",
								train_end: "2023-01-01",
								test_start: "2023-01-10",
								test_end: "2023-07-01",
								best_params: { win: 20 },
								in_sample_sharpe: 1.6,
								out_of_sample_sharpe: 1.2,
								out_of_sample_annual_return_rate: 0.145,
								out_of_sample_max_drawdown_rate: -0.062,
							},
						],
						oos_sharpe_mean: 1.2,
						oos_sharpe_median: 1.2,
						oos_positive_fold_ratio: 1.0,
						is_oos_sharpe_ratio: 0.75,
						combined_oos_return_rate: 0.145,
						combined_oos_sharpe: 1.2,
						elapsed_ms: 410,
						dsr: SAMPLE_DSR,
					},
				}),
			),
			http.post("*/api/v1/backtests/capacity-curve", () =>
				HttpResponse.json({
					data: {
						points: [
							{
								capital_cny: 500_000,
								annual_return_rate: 0.165,
								sharpe: 1.5,
								max_drawdown_rate: -0.061,
								cost_drag_rate: 0.006,
								adv_capped_orders: 0,
							},
							{
								capital_cny: 20_000_000,
								annual_return_rate: 0.112,
								sharpe: 0.98,
								max_drawdown_rate: -0.089,
								cost_drag_rate: 0.028,
								adv_capped_orders: 14,
							},
						],
						elapsed_ms: 210,
					},
				}),
			),
		);

		const recipes = await fetchClassicBacktestRecipes();
		expect(recipes[0]?.recipeId).toBe("etf-slope-r2");

		const controller = new AbortController();
		const fast = await runFastScreen(
			{
				expression: "ts_slope(etf.close, 20)",
				startDate: "2024-01-01",
				endDate: "2024-11-15",
				asOfDate: "2024-11-15",
				assetClass: "etf",
				strategyFamily: "etf-slope-r2",
				rebalanceFreq: "weekly",
				priceMode: "next_open",
				topK: 3,
			},
			controller.signal,
		);
		expect(fast.dsr.isStatisticallySignificant).toBe(true);
		expect(fast.costDragPct).toBeCloseTo(0.22, 6);
		expect(fast.tearsheet.monthlyReturns[0]?.ytdPct).toBeCloseTo(1.3, 6);
		expect(fast.tearsheet.topDrawdowns[0]?.topDragInstrument).toBe("510300.SH");

		// Stock defaults branch
		await runFastScreen({
			expression: "cs_rank(eq.close)",
			startDate: "2024-01-01",
			endDate: "2024-11-15",
			assetClass: "stock",
			strategyFamily: "stock-mom",
			rebalanceFreq: "weekly",
			priceMode: "next_vwap",
			topK: 10,
		});

		const sweep = await runParameterSweep(
			{
				expressionTemplate: "ts_slope(etf.close, {win})",
				startDate: "2024-01-01",
				endDate: "2024-11-15",
				asOfDate: "2024-11-15",
				paramXName: "win",
				paramXValues: [10, 20],
				paramYName: "top_k",
				paramYValues: [2, 3],
				assetClass: "etf",
				strategyFamily: "etf-slope-r2",
				rebalanceFreq: "weekly",
				priceMode: "next_open",
				topK: 3,
			},
			controller.signal,
		);
		expect(sweep.pbo?.pbo).toBeCloseTo(0.18);
		expect(sweep.cells[0]?.navPreview).toEqual([1.0, 1.08, 1.19]);

		const wf = await runWalkForward(
			{
				expressionTemplate: "ts_slope(etf.close, {win})",
				startDate: "2022-01-01",
				endDate: "2024-11-15",
				asOfDate: "2024-11-15",
				paramName: "win",
				paramValues: [10, 20],
				assetClass: "etf",
				strategyFamily: "etf-slope-r2",
				rebalanceFreq: "weekly",
				priceMode: "next_open",
				topK: 3,
			},
			controller.signal,
		);
		expect(wf.folds[0]?.outOfSampleSharpe).toBe(1.2);

		const cap = await computeCapacityCurve(
			{
				expression: "ts_slope(etf.close, 20)",
				startDate: "2024-01-01",
				endDate: "2024-11-15",
				asOfDate: "2024-11-15",
				assetClass: "etf",
				rebalanceFreq: "weekly",
				priceMode: "next_open",
				topK: 3,
				capitalLevels: [500_000, 5_000_000, 20_000_000],
			},
			controller.signal,
		);
		expect(cap.points).toHaveLength(2);
		expect(cap.points[1]?.advCappedOrders).toBe(14);
	});
});
