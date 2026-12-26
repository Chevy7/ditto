import { HttpResponse, http } from "msw";
import { describe, expect, it } from "vitest";
import { server } from "@/test/setup-msw";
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
								dataset: "eq_bar_daily",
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

	it.each([
		{ expression: "eq.close", holding_period: 5 },
		{ expression: "eq.open", holding_period: 20 },
	])(
		"rejects an evaluation that belongs to another formula or horizon ($expression, $holding_period)",
		async (wrong) => {
			server.use(http.post("*/api/v1/research/factors/evaluate", () => HttpResponse.json({ data: wrong })));
			await expect(
				evaluateFactorExpression({
					expression: "eq.close",
					startDate: "2025-11-03",
					endDate: "2026-06-05",
					assetClass: "stock",
					holdingPeriod: 20,
				}),
			).rejects.toThrow("评估回执的公式或持有期不符");
		},
	);
	it("evaluates factors, correlation matrix, and combiner with both full and minimal payloads", async () => {
		let evalCall = 0;
		server.use(
			http.post("*/api/v1/research/factors/evaluate", () => {
				evalCall += 1;
				if (evalCall === 1) {
					return HttpResponse.json({
						data: {
							expression: "cs_rank(eq.close / ts_delay(eq.close, 20) - 1)",
							holding_period: 5,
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
									ticker: "000001.SZ",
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
									ticker: "000002.SZ",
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
						holding_period: 2,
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
			holdingPeriod: 1,
		});
		expect(minEval.holdingPeriod).toBe(2);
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

	it("propagates Stage N4 neutralization_mode, regime_dimension, Fama-MacBeth, annual IC matrix, and rolling_ridge weights", async () => {
		const captured: {
			evalBody?: Record<string, unknown>;
			corrBody?: Record<string, unknown>;
			combineBody?: Record<string, unknown>;
		} = {};

		server.use(
			http.post("*/api/v1/research/factors/evaluate", async ({ request }) => {
				captured.evalBody = (await request.json()) as Record<string, unknown>;
				return HttpResponse.json({
					data: {
						expression: "cs_rank(fin.roe_ttm)",
						holding_period: 5,
						dependencies: ["fin.roe_ttm"],
						lookback: 20,
						elapsed_ms: 210,
						n_dates: 488,
						avg_cross_section: 2800,
						latest_date: "2025-12-31",
						mask_summary: {
							total_rows: 1000,
							eligible_rows: 920,
							excluded_st: 10,
							excluded_suspended: 10,
							excluded_new_listing: 10,
							excluded_one_word_limit: 5,
							excluded_board: 20,
							excluded_low_adv: 25,
							excluded_unlock: 0,
							excluded_holder_reduce: 0,
							excluded_earnings_loss: 0,
						},
						mean_rank_ic: 0.048,
						ic_std: 0.07,
						ic_ir: 0.68,
						ic_t_stat: 3.8,
						ic_win_rate: 0.64,
						mean_pearson_ic: 0.044,
						long_only_top_annual_return: 0.21,
						long_only_excess_annual: 0.13,
						long_only_net_excess_annual: 0.11,
						long_only_excess_sharpe: 1.5,
						avg_top_turnover: 0.18,
						monotonicity: 0.94,
						dates: ["2025-12-30", "2025-12-31"],
						ic_series: [{ trade_date: "2025-12-30", ic: 0.05, rolling_ir: 0.7 }],
						monthly_ic: [{ year: 2025, month: 12, days: 22, mean_ic: 0.052 }],
						annual_ic_matrix: [
							{ year: 2024, mean_ic: 0.041, ic_ir: 0.62, hit_rate: 0.61, days: 242 },
							{ year: 2025, mean_ic: 0.055, ic_ir: 0.74, hit_rate: 0.67, days: 246 },
						],
						fama_macbeth: {
							mean_slope: 0.0038,
							nw_t_stat: 2.94,
							p_value: 0.0033,
							periods: 488,
							nw_lags: 5,
							r_squared_avg: 0.024,
						},
						regime_dimension: "net_liquidity",
						regime_source: "macro_quadrant",
						regime_fallback_reason: null,
						quantiles: [{ quantile: 5, annual_return: 0.21, mean_period_return: 0.004, avg_count: 560 }],
						quantile_nav: { Q5: [1, 1.03] },
						long_only_excess_nav: [1, 1.02],
						long_only_net_excess_nav: [1, 1.015],
						horizon_decay: [{ horizon: 5, mean_ic: 0.048, ic_ir: 0.68, long_only_excess_annual: 0.13 }],
						rank_autocorrelation: [{ lag: 1, autocorr: 0.9 }],
						regime_ic: [
							{ regime: "流动性扩张", mean_ic: 0.062, ic_ir: 0.85, long_only_excess_annual: 0.16, days: 260 },
							{ regime: "流动性收缩", mean_ic: 0.021, ic_ir: 0.31, long_only_excess_annual: 0.05, days: 228 },
						],
						top_holdings: [],
						bottom_holdings: [],
						industry_deviations: [],
						mcap_deviations: [],
					},
				});
			}),
			http.post("*/api/v1/research/factors/correlation-matrix", async ({ request }) => {
				captured.corrBody = (await request.json()) as Record<string, unknown>;
				return HttpResponse.json({
					data: {
						factor_names: ["roe", "mom"],
						matrix: [
							[1, 0.12],
							[0.12, 1],
						],
						n_dates: 488,
					},
				});
			}),
			http.post("*/api/v1/research/factors/combine", async ({ request }) => {
				captured.combineBody = (await request.json()) as Record<string, unknown>;
				return HttpResponse.json({
					data: {
						method: "rolling_ridge",
						weights: { roe: 0.62, mom: 0.38 },
						composite_ic: 0.064,
						composite_ir: 0.92,
						composite_long_only_excess: 0.165,
						n_dates: 488,
						drop_one: [],
						rolling_weights: [
							{
								effective_date: "2024-06-03",
								train_start_date: "2024-03-01",
								train_end_date: "2024-05-31",
								alpha: 1.0,
								weights: { roe: 0.55, mom: 0.45 },
							},
							{
								effective_date: "2024-07-01",
								train_start_date: "2024-04-01",
								train_end_date: "2024-06-28",
								alpha: 10.0,
								weights: { roe: 0.62, mom: 0.38 },
							},
						],
						block2_draft: {
							combine_method: "rolling_ridge",
							asset_class: "stock",
							factors: [
								{ name: "roe", expression: "cs_rank(fin.roe_ttm)", weight: 0.62 },
								{ name: "mom", expression: "cs_rank(eq.close / ts_delay(eq.close, 20) - 1)", weight: 0.38 },
							],
							holding_period: 5,
							composite_expression: "0.62 * roe + 0.38 * mom",
						},
					},
				});
			}),
		);

		const evalRes = await evaluateFactorExpression({
			expression: "cs_rank(fin.roe_ttm)",
			startDate: "2024-01-01",
			endDate: "2025-12-31",
			assetClass: "stock",
			holdingPeriod: 5,
			regimeDimension: "net_liquidity",
			preprocess: {
				...DEFAULT_FACTOR_PREPROCESS,
				neutralizationMode: "cne6_lite",
			},
		});

		expect(captured.evalBody?.["regime_dimension"]).toBe("net_liquidity");
		expect(captured.evalBody?.["preprocess"]).toMatchObject({
			neutralization_mode: "cne6_lite",
			neutralize_industry_size: false,
		});
		expect(evalRes.famaMacbeth).toEqual({
			meanSlope: 0.0038,
			nwTStat: 2.94,
			pValue: 0.0033,
			periods: 488,
			nwLags: 5,
			rSquaredAvg: 0.024,
		});
		expect(evalRes.annualIcMatrix).toHaveLength(2);
		expect(evalRes.annualIcMatrix[1]).toEqual({ year: 2025, meanIc: 0.055, icIr: 0.74, hitRate: 0.67, days: 246 });
		expect(evalRes.regimeDimension).toBe("net_liquidity");
		expect(evalRes.regimeSource).toBe("macro_quadrant");
		expect(evalRes.regimeFallbackReason).toBeNull();

		await computeFactorCorrelationMatrix({
			factors: [
				{ name: "roe", expression: "cs_rank(fin.roe_ttm)" },
				{ name: "mom", expression: "cs_rank(eq.close / ts_delay(eq.close, 20) - 1)" },
			],
			startDate: "2024-01-01",
			endDate: "2025-12-31",
			assetClass: "stock",
			preprocess: {
				...DEFAULT_FACTOR_PREPROCESS,
				neutralizationMode: "industry_size",
				neutralizeIndustrySize: true,
			},
		});
		expect(captured.corrBody?.["preprocess"]).toMatchObject({
			neutralization_mode: "industry_size",
			neutralize_industry_size: true,
		});

		const combined = await combineFactors({
			factors: [
				{ name: "roe", expression: "cs_rank(fin.roe_ttm)" },
				{ name: "mom", expression: "cs_rank(eq.close / ts_delay(eq.close, 20) - 1)" },
			],
			startDate: "2024-01-01",
			endDate: "2025-12-31",
			method: "rolling_ridge",
			assetClass: "stock",
			holdingPeriod: 5,
			preprocess: {
				...DEFAULT_FACTOR_PREPROCESS,
				neutralizationMode: "cne6_lite",
			},
			ridgeAlphas: [0.5, 5.0],
			ridgeTrainWindow: 90,
			ridgeRebalanceStep: 15,
		});
		expect(captured.combineBody?.["preprocess"]).toMatchObject({
			neutralization_mode: "cne6_lite",
		});
		expect(captured.combineBody?.["ridge_alphas"]).toEqual([0.5, 5.0]);
		expect(captured.combineBody?.["ridge_train_window"]).toBe(90);
		expect(captured.combineBody?.["ridge_rebalance_step"]).toBe(15);
		expect(combined.rollingWeights).toEqual([
			{
				effectiveDate: "2024-06-03",
				trainStartDate: "2024-03-01",
				trainEndDate: "2024-05-31",
				alpha: 1.0,
				weights: { roe: 0.55, mom: 0.45 },
			},
			{
				effectiveDate: "2024-07-01",
				trainStartDate: "2024-04-01",
				trainEndDate: "2024-06-28",
				alpha: 10.0,
				weights: { roe: 0.62, mom: 0.38 },
			},
		]);
	});

	it("works end-to-end against default MSW factor-lab handlers across neutralization, regimes, correlation & rolling ridge", async () => {
		const evalDefault = await evaluateFactorExpression({
			expression: "cs_rank(fin.roe_ttm)",
			startDate: "2024-01-01",
			endDate: "2025-12-31",
			assetClass: "stock",
			holdingPeriod: 5,
			regimeDimension: "erp",
		});
		expect(evalDefault.famaMacbeth?.periods).toBe(244);
		expect(evalDefault.annualIcMatrix.length).toBe(3);
		expect(evalDefault.regimeSource).toBe("macro_quadrant");

		const evalCne6 = await evaluateFactorExpression({
			expression: "cs_rank(fin.roe_ttm)",
			startDate: "2024-01-01",
			endDate: "2025-12-31",
			assetClass: "stock",
			holdingPeriod: 5,
			regimeDimension: "net_liquidity",
			preprocess: { ...DEFAULT_FACTOR_PREPROCESS, neutralizationMode: "cne6_lite" },
		});
		expect(evalCne6.regimeDimension).toBe("net_liquidity");
		expect(evalCne6.meanRankIc).toBeLessThan(evalDefault.meanRankIc);

		const corr = await computeFactorCorrelationMatrix({
			factors: [
				{ name: "roe", expression: "cs_rank(fin.roe_ttm)" },
				{ name: "mom", expression: "cs_rank(eq.close / ts_delay(eq.close, 20) - 1)" },
			],
			startDate: "2024-01-01",
			endDate: "2025-12-31",
			assetClass: "stock",
		});
		expect(corr.matrix).toEqual([
			[1, 0.24],
			[0.24, 1],
		]);

		const ridge = await combineFactors({
			factors: [
				{ name: "roe", expression: "cs_rank(fin.roe_ttm)" },
				{ name: "mom", expression: "cs_rank(eq.close / ts_delay(eq.close, 20) - 1)" },
			],
			startDate: "2024-01-01",
			endDate: "2025-12-31",
			method: "rolling_ridge",
			assetClass: "stock",
			holdingPeriod: 5,
		});
		expect(ridge.rollingWeights.length).toBe(3);

		const equalCombined = await combineFactors({
			factors: [
				{ name: "roe", expression: "cs_rank(fin.roe_ttm)" },
				{ name: "mom", expression: "cs_rank(eq.close / ts_delay(eq.close, 20) - 1)" },
			],
			startDate: "2024-01-01",
			endDate: "2025-12-31",
			method: "icir_weighted",
			assetClass: "stock",
			holdingPeriod: 5,
		});
		expect(equalCombined.rollingWeights).toEqual([]);
	});
});
