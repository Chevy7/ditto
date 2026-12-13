import { HttpResponse, http } from "msw";
import { describe, expect, it } from "vitest";
import { server } from "@/mocks/server";
import {
	combineFactors,
	computeFactorCorrelationMatrix,
	DEFAULT_FACTOR_MASK,
	DEFAULT_FACTOR_PREPROCESS,
	evaluateFactorExpression,
	fetchFactorPresets,
	fetchFactorSchemaDictionary,
} from "./factor-lab";

describe("factor-lab API adapter (through real apiClient + MSW)", () => {
	it("fetches schema dictionary and presets cleanly", async () => {
		server.use(
			http.get("*/api/v1/research/factors/schema-dictionary", () =>
				HttpResponse.json({
					data: {
						fields: [
							{
								name: "eq.close",
								namespace: "eq",
								label: "收盘价",
								unit: "CNY",
								dataset: "equity_daily",
								wave: "W1",
								pit_rule: "POST_CLOSE",
							},
						],
						operators: [
							{
								name: "ts_slope",
								category: "time_series",
								signature: "ts_slope(x, w)",
								description: "滚动 OLS 斜率",
								min_args: 2,
								max_args: 2,
							},
						],
					},
				}),
			),
			http.get("*/api/v1/research/factors/presets", () =>
				HttpResponse.json({
					data: [
						{
							preset_id: "etf-slope-r2",
							name: "ETF 斜率×R² 动量",
							expression: "ts_slope(etf.close, 20) * ts_r2(etf.close, 20)",
							description: "动量质量复合",
							asset_class: "etf",
							holding_period: 5,
							n_quantiles: 5,
						},
					],
				}),
			),
		);

		const dict = await fetchFactorSchemaDictionary();
		expect(dict.fields[0]?.pitRule).toBe("POST_CLOSE");
		expect(dict.operators[0]?.minArgs).toBe(2);

		const presets = await fetchFactorPresets();
		expect(presets[0]?.presetId).toBe("etf-slope-r2");
		expect(presets[0]?.assetClass).toBe("etf");
	});

	it("evaluates factors, correlation matrix, and combiner with both full and minimal payloads", async () => {
		let evalCall = 0;
		server.use(
			http.post("*/api/v1/research/factors/evaluate", () => {
				evalCall += 1;
				if (evalCall === 1) {
					return HttpResponse.json({
						data: {
							expression: "cs_rank(eq.close / ts_delay(eq.close, 20) - 1)",
							dependencies: ["eq.close"],
							lookback: 20,
							elapsed_ms: 412,
							n_dates: 244,
							avg_cross_section: 3200,
							latest_date: "2024-11-15",
							mask_summary: {
								total_rows: 1000,
								eligible_rows: 850,
								excluded_st: 30,
								excluded_suspended: 20,
								excluded_new_listing: 10,
								excluded_one_word_limit: 5,
								excluded_board: 40,
								excluded_low_adv: 45,
								excluded_unlock: 0,
								excluded_holder_reduce: 0,
								excluded_earnings_loss: 0,
							},
							mean_rank_ic: 0.042,
							ic_std: 0.08,
							ic_ir: 0.52,
							ic_t_stat: 3.1,
							ic_win_rate: 0.61,
							mean_pearson_ic: 0.039,
							long_only_top_annual_return: 0.18,
							long_only_excess_annual: 0.11,
							long_only_net_excess_annual: 0.092,
							long_only_excess_sharpe: 1.35,
							avg_top_turnover: 0.24,
							monotonicity: 0.9,
							dates: ["2024-11-14", "2024-11-15"],
							ic_series: [{ trade_date: "2024-11-14", ic: 0.05, rolling_ir: 0.6 }, { trade_date: "2024-11-15" }],
							monthly_ic: [{ year: 2024, month: 11, days: 11, mean_ic: 0.045 }],
							quantiles: [{ quantile: 5, annual_return: 0.18, mean_period_return: 0.004, avg_count: 640 }],
							quantile_nav: { Q5: [1, 1.02] },
							long_only_excess_nav: [1, 1.01],
							long_only_net_excess_nav: [1, 1.008],
							horizon_decay: [{ horizon: 5, mean_ic: 0.042, ic_ir: 0.52, long_only_excess_annual: 0.11 }],
							rank_autocorrelation: [{ lag: 1, autocorr: 0.88 }],
							regime_ic: [{ regime: "bull", mean_ic: 0.05, ic_ir: 0.6, long_only_excess_annual: 0.12, days: 120 }],
							top_holdings: [
								{
									instrument_id: 1,
									ts_code: "000001.SZ",
									name: "平安银行",
									industry: "银行",
									factor_value: 2.31,
									close: 11.2,
									circ_mv: 2.1e11,
									pct_change: 1.5,
								},
							],
							bottom_holdings: [
								{
									instrument_id: 2,
									ts_code: "000002.SZ",
									name: "万科A",
									industry: "房地产",
									factor_value: -1.9,
								},
							],
							industry_deviations: [{ label: "银行", top_weight: 0.2, universe_weight: 0.08, deviation: 0.12 }],
							mcap_deviations: [{ label: "小市值", top_weight: 0.45, universe_weight: 0.25, deviation: 0.2 }],
						},
					});
				}
				return HttpResponse.json({
					data: {
						expression: "eq.close",
						dependencies: [],
						lookback: 1,
						elapsed_ms: 10,
						n_dates: 1,
						avg_cross_section: 1,
						mask_summary: {
							total_rows: 1,
							eligible_rows: 1,
							excluded_st: 0,
							excluded_suspended: 0,
							excluded_new_listing: 0,
							excluded_one_word_limit: 0,
							excluded_board: 0,
							excluded_low_adv: 0,
							excluded_unlock: 0,
							excluded_holder_reduce: 0,
							excluded_earnings_loss: 0,
						},
						mean_rank_ic: 0,
						ic_std: 0,
						ic_ir: 0,
						ic_t_stat: 0,
						ic_win_rate: 0,
						mean_pearson_ic: 0,
						long_only_top_annual_return: 0,
						long_only_excess_annual: 0,
						long_only_net_excess_annual: 0,
						long_only_excess_sharpe: 0,
						avg_top_turnover: 0,
						monotonicity: 0,
						dates: [],
						ic_series: [],
						monthly_ic: [],
						quantiles: [],
						quantile_nav: {},
						long_only_excess_nav: [],
						long_only_net_excess_nav: [],
						horizon_decay: [],
						rank_autocorrelation: [],
						regime_ic: [],
						top_holdings: [],
						bottom_holdings: [],
						industry_deviations: [],
						mcap_deviations: [],
					},
				});
			}),
			http.post("*/api/v1/research/factors/correlation-matrix", () =>
				HttpResponse.json({
					data: {
						factor_names: ["f1", "f2"],
						matrix: [
							[1, 0.3],
							[0.3, 1],
						],
						n_dates: 244,
					},
				}),
			),
			http.post("*/api/v1/research/factors/combine", () =>
				HttpResponse.json({
					data: {
						method: "icir_weighted",
						weights: { f1: 0.6, f2: 0.4 },
						composite_ic: 0.055,
						composite_ir: 0.78,
						composite_long_only_excess: 0.14,
						n_dates: 244,
						drop_one: [
							{
								factor_name: "f1",
								weight: 0.6,
								full_ic: 0.055,
								without_ic: 0.031,
								delta_ic: 0.024,
								full_ir: 0.78,
								without_ir: 0.45,
								delta_ir: 0.33,
								full_long_only_excess: 0.14,
								without_long_only_excess: 0.08,
								delta_long_only_excess: 0.06,
							},
						],
						block2_draft: {
							combine_method: "icir_weighted",
							asset_class: "stock",
							factors: [{ name: "f1", expression: "eq.close", weight: 0.6 }],
							holding_period: 5,
							composite_expression: "0.6 * (eq.close)",
						},
					},
				}),
			),
		);

		const controller = new AbortController();
		const evalRes = await evaluateFactorExpression(
			{
				expression: "cs_rank(eq.close / ts_delay(eq.close, 20) - 1)",
				startDate: "2024-01-01",
				endDate: "2024-11-15",
				asOfDate: "2024-11-15",
				assetClass: "stock",
				holdingPeriod: 5,
				instrumentIds: [1, 2],
				benchmarkCode: "000300.SH",
				mask: DEFAULT_FACTOR_MASK,
				preprocess: DEFAULT_FACTOR_PREPROCESS,
			},
			controller.signal,
		);
		expect(evalRes.elapsedMs).toBe(412);
		expect(evalRes.icSeries[1]?.ic).toBeNull();
		expect(evalRes.bottomHoldings[0]?.close).toBeNull();

		const minEval = await evaluateFactorExpression({
			expression: "eq.close",
			startDate: "2024-01-01",
			endDate: "2024-02-01",
			assetClass: "etf",
			holdingPeriod: 5,
		});
		expect(minEval.latestDate).toBeNull();

		const corr = await computeFactorCorrelationMatrix(
			{
				factors: [
					{ name: "f1", expression: "eq.close" },
					{ name: "f2", expression: "eq.volume" },
				],
				startDate: "2024-01-01",
				endDate: "2024-11-15",
				asOfDate: "2024-11-15",
				assetClass: "stock",
				instrumentIds: [1, 2],
				mask: DEFAULT_FACTOR_MASK,
				preprocess: DEFAULT_FACTOR_PREPROCESS,
			},
			controller.signal,
		);
		expect(corr.factorNames).toEqual(["f1", "f2"]);

		await computeFactorCorrelationMatrix({
			factors: [
				{ name: "a", expression: "eq.close" },
				{ name: "b", expression: "eq.open" },
			],
			startDate: "2024-01-01",
			endDate: "2024-02-01",
			assetClass: "etf",
		});

		const combined = await combineFactors(
			{
				factors: [
					{ name: "f1", expression: "eq.close" },
					{ name: "f2", expression: "eq.volume" },
				],
				startDate: "2024-01-01",
				endDate: "2024-11-15",
				asOfDate: "2024-11-15",
				method: "icir_weighted",
				assetClass: "stock",
				holdingPeriod: 5,
				instrumentIds: [1, 2],
				mask: DEFAULT_FACTOR_MASK,
				preprocess: DEFAULT_FACTOR_PREPROCESS,
			},
			controller.signal,
		);
		expect(combined.dropOne[0]?.deltaIc).toBeCloseTo(0.024);
		expect(combined.block2Draft.combineMethod).toBe("icir_weighted");

		await combineFactors({
			factors: [
				{ name: "a", expression: "eq.close" },
				{ name: "b", expression: "eq.open" },
			],
			startDate: "2024-01-01",
			endDate: "2024-02-01",
			method: "equal_weight",
			assetClass: "etf",
			holdingPeriod: 5,
		});
	});
});
