import { HttpResponse, http } from "msw";
import { describe, expect, it } from "vitest";
import { server } from "@/test/setup-msw";
import { runBlockBootstrap, runCostSensitivity, runRebalanceTimingSensitivity } from "./backtest-robustness";

describe("backtest-robustness API adapter (through real apiClient + MSW)", () => {
	it("runs rebalance-timing sensitivity, cost sensitivity, and block bootstrap across full and minimal payloads", async () => {
		let capturedTimingBody: Record<string, unknown> | null = null;
		let capturedCostBody: Record<string, unknown> | null = null;
		let capturedBootstrapBody: Record<string, unknown> | null = null;

		server.use(
			http.post("*/api/v1/backtests/rebalance-timing-sensitivity", async ({ request }) => {
				capturedTimingBody = (await request.json()) as Record<string, unknown>;
				return HttpResponse.json({
					data: {
						strategy_id: (capturedTimingBody["strategy_id"] as string | null) ?? null,
						rebalance_freq: "weekly",
						slots: [
							{
								slot_index: 0,
								weekday_label: "周一",
								annual_return_rate: 0.192,
								total_return_rate: 0.421,
								sharpe: 1.54,
								max_drawdown_rate: -0.084,
								calmar: 2.28,
								total_turnover: 3.1,
								rebalance_count: 102,
								nav_preview: [1.0, 1.2, 1.42],
							},
							{
								slot_index: 2,
								weekday_label: "周三",
								annual_return_rate: 0.178,
								total_return_rate: 0.384,
								sharpe: 1.41,
								max_drawdown_rate: -0.091,
								calmar: 1.96,
								total_turnover: 3.2,
								rebalance_count: 102,
								nav_preview: [1.0, 1.18, 1.38],
							},
						],
						sharpe_mean: 1.48,
						sharpe_std: 0.06,
						sharpe_min: 1.41,
						sharpe_max: 1.54,
						sharpe_range: 0.13,
						annual_return_mean_rate: 0.185,
						annual_return_std_rate: 0.007,
						annual_return_range_rate: 0.014,
						max_drawdown_worst_rate: -0.091,
						best_slot_index: 0,
						worst_slot_index: 2,
						robustness_grade: "robust",
						assessment_note: "5 个周内调仓日夏普极差 0.13，未见显著调仓日运气偏差。",
						elapsed_ms: 480,
					},
				});
			}),
			http.post("*/api/v1/backtests/cost-sensitivity", async ({ request }) => {
				capturedCostBody = (await request.json()) as Record<string, unknown>;
				return HttpResponse.json({
					data: {
						strategy_id: (capturedCostBody["strategy_id"] as string | null) ?? null,
						points: [
							{
								multiplier: 1.0,
								base_slippage_bps: 2.0,
								impact_y: 0.25,
								total_return_rate: 0.42,
								annual_return_rate: 0.19,
								sharpe: 1.55,
								max_drawdown_rate: -0.085,
								calmar: 2.24,
								total_turnover: 3.1,
								total_fees: 1200,
								total_slippage: 500,
								cost_drag_rate: 0.0045,
								nav_preview: [1.0, 1.42],
							},
							{
								multiplier: 3.0,
								base_slippage_bps: 6.0,
								impact_y: 0.75,
								total_return_rate: 0.28,
								annual_return_rate: 0.13,
								sharpe: 1.05,
								max_drawdown_rate: -0.102,
								calmar: 1.27,
								total_turnover: 3.1,
								total_fees: 1200,
								total_slippage: 1500,
								cost_drag_rate: 0.0135,
								nav_preview: [1.0, 1.28],
							},
						],
						breakeven_cost_multiple: 5.4,
						breakeven_status: "extrapolated",
						baseline_sharpe: 1.55,
						worst_sharpe: 1.05,
						elapsed_ms: 390,
					},
				});
			}),
			http.post("*/api/v1/backtests/block-bootstrap", async ({ request }) => {
				capturedBootstrapBody = (await request.json()) as Record<string, unknown>;
				return HttpResponse.json({
					data: {
						source: capturedBootstrapBody["run_id"] ? "backtest_run" : "daily_returns",
						run_id: (capturedBootstrapBody["run_id"] as string | null) ?? null,
						seed: Number(capturedBootstrapBody["seed"] ?? 42),
						block_size: Number(capturedBootstrapBody["block_size"] ?? 10),
						effective_block_size: Number(capturedBootstrapBody["block_size"] ?? 10),
						n_samples: Number(capturedBootstrapBody["n_samples"] ?? 1000),
						n_observations: 244,
						initial_nav: Number(capturedBootstrapBody["initial_nav"] ?? 1),
						observed_max_drawdown_rate: 0.098,
						observed_terminal_return_rate: 0.184,
						observed_terminal_nav: 1.184,
						observed_sharpe: 1.52,
						observed_lag1_autocorr: 0.08,
						bootstrap_mean_lag1_autocorr: 0.072,
						prob_loss: 0.09,
						max_drawdown_rate: {
							p01: 0.048,
							p05: 0.064,
							p50: 0.112,
							p95: 0.178,
							p99: 0.224,
							mean: 0.116,
							std: 0.034,
						},
						terminal_return_rate: {
							p01: -0.085,
							p05: -0.021,
							p50: 0.176,
							p95: 0.392,
							p99: 0.481,
							mean: 0.18,
							std: 0.121,
						},
						terminal_nav: {
							p01: 0.915,
							p05: 0.979,
							p50: 1.176,
							p95: 1.392,
							p99: 1.481,
							mean: 1.18,
							std: 0.121,
						},
						sharpe: {
							p01: -0.45,
							p05: 0.12,
							p50: 1.48,
							p95: 2.65,
							p99: 3.12,
							mean: 1.46,
							std: 0.72,
						},
						elapsed_ms: 145,
					},
				});
			}),
		);

		const ac = new AbortController();

		// 1. Rebalance timing sensitivity: full & minimal
		const timingFull = await runRebalanceTimingSensitivity(
			{
				strategyId: "strat-demo",
				startDate: "2024-01-01",
				endDate: "2025-12-31",
				asOfDate: "2025-12-31",
				assetClass: "stock",
				rebalanceFreq: "weekly",
				rebalanceIntervalDays: 5,
				priceMode: "next_open",
				topK: 20,
				initialCash: 1_000_000,
				baseSlippageBps: 2,
				impactY: 0.25,
				commissionRate: 0.0003,
				stampDutyRate: 0.0005,
				transferFeeRate: 0.00001,
				maxAdvParticipation: 0.05,
				slots: [0, 1, 2, 3, 4],
			},
			ac.signal,
		);
		expect(timingFull.robustnessGrade).toBe("robust");
		expect(timingFull.sharpeRange).toBe(0.13);
		expect(timingFull.slots[0]?.weekdayLabel).toBe("周一");
		expect(capturedTimingBody?.["strategy_id"]).toBe("strat-demo");
		expect(capturedTimingBody?.["as_of_date"]).toBe("2025-12-31");
		expect(capturedTimingBody?.["slots"]).toEqual([0, 1, 2, 3, 4]);

		const timingMinimal = await runRebalanceTimingSensitivity({
			expression: "ts_slope(etf.close, 20)",
			startDate: "2024-01-01",
			endDate: "2025-12-31",
			assetClass: "etf",
		});
		expect(timingMinimal.strategyId).toBeNull();
		expect(capturedTimingBody?.["expression"]).toBe("ts_slope(etf.close, 20)");
		expect(capturedTimingBody?.["stamp_duty_rate"]).toBe(0);

		// 2. Cost sensitivity: full & minimal
		const costFull = await runCostSensitivity(
			{
				strategyId: "strat-demo",
				startDate: "2024-01-01",
				endDate: "2025-12-31",
				asOfDate: "2025-12-31",
				assetClass: "stock",
				rebalanceFreq: "weekly",
				rebalanceIntervalDays: 5,
				priceMode: "next_vwap",
				topK: 15,
				initialCash: 2_000_000,
				baseSlippageBps: 3,
				impactY: 0.3,
				commissionRate: 0.00025,
				stampDutyRate: 0.0005,
				transferFeeRate: 0.00001,
				maxAdvParticipation: 0.08,
				multipliers: [1.0, 1.5, 2.0, 3.0],
			},
			ac.signal,
		);
		expect(costFull.breakevenCostMultiple).toBe(5.4);
		expect(costFull.breakevenStatus).toBe("extrapolated");
		expect(costFull.points[1]?.multiplier).toBe(3.0);
		expect(capturedCostBody?.["multipliers"]).toEqual([1.0, 1.5, 2.0, 3.0]);

		const costMinimal = await runCostSensitivity({
			expression: "ts_slope(etf.close, 20)",
			startDate: "2024-01-01",
			endDate: "2025-12-31",
			assetClass: "etf",
		});
		expect(costMinimal.strategyId).toBeNull();
		expect(capturedCostBody?.["stamp_duty_rate"]).toBe(0);

		// 3. Block bootstrap: runId & dailyReturns
		const bootRun = await runBlockBootstrap({ runId: "bt-001", blockSize: 10, nSamples: 1000, seed: 42 }, ac.signal);
		expect(bootRun.source).toBe("backtest_run");
		expect(bootRun.maxDrawdownPct.p95).toBe(17.8);
		expect(bootRun.maxDrawdownPct.p99).toBe(22.4);
		expect(bootRun.terminalReturnPct.p50).toBe(17.6);
		expect(bootRun.probLoss).toBe(0.09);
		expect(capturedBootstrapBody?.["run_id"]).toBe("bt-001");

		const bootReturns = await runBlockBootstrap({ dailyReturns: [0.01, -0.005, 0.008, -0.012], initialNav: 100 });
		expect(bootReturns.source).toBe("daily_returns");
		expect(bootReturns.seed).toBe(42);
		expect(bootReturns.blockSize).toBe(10);
		expect(capturedBootstrapBody?.["initial_nav"]).toBe(100);
	});

	it("works end-to-end against default MSW backtest robustness handlers", async () => {
		const timing = await runRebalanceTimingSensitivity({
			expression: "ts_slope(etf.close, 20)",
			startDate: "2024-01-01",
			endDate: "2025-12-31",
			assetClass: "etf",
		});
		expect(timing.slots).toHaveLength(5);
		expect(timing.robustnessGrade).toBe("robust");

		const cost = await runCostSensitivity({
			expression: "ts_slope(etf.close, 20)",
			startDate: "2024-01-01",
			endDate: "2025-12-31",
			assetClass: "etf",
		});
		expect(cost.points).toHaveLength(4);
		expect(cost.breakevenCostMultiple).toBe(4.85);

		const bootByRun = await runBlockBootstrap({ runId: "bt-001", seed: 7 });
		expect(bootByRun.source).toBe("backtest_run");
		expect(bootByRun.seed).toBe(7);

		const bootByReturns = await runBlockBootstrap({ dailyReturns: [0.01, -0.01, 0.02] });
		expect(bootByReturns.source).toBe("daily_returns");
		expect(bootByReturns.maxDrawdownPct.p95).toBeGreaterThan(bootByReturns.maxDrawdownPct.p50);
	});
});
