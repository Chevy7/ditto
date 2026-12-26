import { HttpResponse, http } from "msw";
import { afterEach, describe, expect, it } from "vitest";
import { fetchTodaySignals, signalsKeys } from "@/entities/account";
import { server } from "@/test/setup-msw";
import {
	fetchReviewCalendar,
	fetchReviewCockpit,
	fetchReviewIntradayTca,
	fetchReviewTagStats,
	fetchReviewTrades,
	reviewCockpitKeys,
} from "../review-cockpit";
import { fetchPortfolioRiskOverview, riskKeys } from "../risk";
import {
	deleteSignalVeto,
	fetchSignalVetoes,
	recordSignalVeto,
	runSignalsPreOpenCheck,
	sizePreTrade1R,
} from "../signals";

afterEach(() => {
	server.resetHandlers();
});

describe("Phase 3 portfolio API adapters (signals-v2, review-cockpit, risk-v2)", () => {
	it("covers all query branches of signals-v2 endpoints and query keys", async () => {
		const seenUrls: string[] = [];
		server.use(
			http.get("/api/v1/portfolio/signals/today", ({ request }) => {
				seenUrls.push(request.url);
				return HttpResponse.json({
					data: { signal_date: "2026-10-15", active_strategy_count: 1, veto_count: 0, signals: [] },
				});
			}),
			http.get("/api/v1/portfolio/signals/vetoes", ({ request }) => {
				seenUrls.push(request.url);
				return HttpResponse.json({ data: { vetoes: [] } });
			}),
		);

		await fetchTodaySignals({ signalDate: "2026-10-15" });
		await fetchTodaySignals({
			signalDate: "2026-10-15",
			manualAccountId: "manual-a",
			paperAccountId: "paper-a",
			strategyId: "strat-1",
		});
		expect(seenUrls[0]).toContain("signal_date=2026-10-15");
		expect(seenUrls[1]).toContain("manual_account_id=manual-a");
		expect(seenUrls[1]).toContain("paper_account_id=paper-a");
		expect(seenUrls[1]).toContain("strategy_id=strat-1");

		const sized = await sizePreTrade1R({
			total_capital: 200_000,
			risk_rate: 0.01,
			entry_price: 20,
			stop_price: 18,
			max_position_weight: 0.25,
			ticker: "688001.SH",
			phase: "POST_CLOSE",
		});
		expect(sized.is_star_board).toBe(true);
		expect(sized.lot_step).toBe(200);

		const veto = await recordSignalVeto({
			signal_id: "sig-1",
			strategy_id: "strat-1",
			signal_date: "2026-10-15",
			instrument_id: 1000001,
			ticker: "600519.SH",
			direction: "buy",
			signal_weight: 0.2,
			reference_price: 1520,
			veto_reason_code: "pa_structure_resistance",
			veto_tags: ["PA_阻力"],
			note: "阻力区拒买",
		});
		expect(veto.veto_id).toBe("veto-20261015-1");

		expect(await fetchSignalVetoes()).toEqual([]);
		expect(
			await fetchSignalVetoes({
				startDate: "2026-10-01",
				endDate: "2026-10-15",
				strategyId: "strat-1",
				accountId: "manual-a",
				limit: 50,
			}),
		).toEqual([]);
		expect(seenUrls[3]).toContain("start_date=2026-10-01");
		expect(seenUrls[3]).toContain("end_date=2026-10-15");
		expect(seenUrls[3]).toContain("strategy_id=strat-1");
		expect(seenUrls[3]).toContain("account_id=manual-a");
		expect(seenUrls[3]).toContain("limit=50");

		expect(signalsKeys.today({ signalDate: "2026-10-15" })).toHaveLength(3);
		expect(signalsKeys.vetoes()).toHaveLength(3);
		expect(signalsKeys.vetoes({ startDate: "2026-10-01" })).toHaveLength(3);

		let deletedQuery = "";
		server.use(
			http.delete("/api/v1/portfolio/signals/veto", ({ request }) => {
				deletedQuery = request.url;
				return HttpResponse.json({ data: { deleted: true, deleted_id: "veto-1" } });
			}),
		);
		const delRes = await deleteSignalVeto({
			signalDate: "2026-10-15",
			instrumentId: 1000001,
			accountId: "manual-a",
			signalId: "sig-1",
			strategyId: "strat-1",
		});
		expect(delRes.deleted).toBe(true);
		expect(deletedQuery).toContain("account_id=manual-a");
		expect(deletedQuery).toContain("signal_id=sig-1");
		expect(deletedQuery).toContain("strategy_id=strat-1");
	});

	it("covers all query branches of review-cockpit endpoints and query keys", async () => {
		const seenUrls: string[] = [];
		server.use(
			http.get("/api/v1/portfolio/reviews/cockpit", ({ request }) => {
				seenUrls.push(request.url);
				return HttpResponse.json({
					data: {
						account_id: "manual-a",
						account_kind: "manual",
						start_date: "2026-10-01",
						end_date: "2026-10-15",
						cash_identity: {
							opening_equity: 240_000,
							net_external_inflow: 10_000,
							net_pnl_after_fees: -2_000,
							ending_equity: 248_000,
							total_change: 8_000,
							is_zero_change: false,
							reconciles: true,
							discrepancy: 0,
						},
						comparability: {
							is_comparable: true,
							missing_comparators: [],
							model_basis: "rebalanced_signals",
							veto_counterfactual_rule: "fixed_horizon_with_paper_costs",
							veto_evaluated_count: 0,
							veto_total_count: 0,
							veto_coverage_ratio: null,
						},
						alpha_waterfall: {
							model_return: 0.03,
							paper_return: 0.026,
							manual_return: 0.025,
							delta_friction: -0.004,
							delta_timing: -0.001,
							delta_veto: 0,
							delta_override_exit: 0,
							delta_unexplained_residual: 0,
							discretionary_return: 0,
							early_exit_return: 0,
							residual_override_return: 0,
							total_gap_return: -0.005,
							identity_error: 0,
							steps: [],
							legs: [],
						},
						brinson: {
							benchmark_index_code: "000300.SH",
							benchmark_caliber: "index_weights",
							benchmark_fallback_reason: null,
							portfolio_return: 0.025,
							benchmark_return: 0.02,
							excess_return: 0.005,
							total_allocation: 0.002,
							total_selection: 0.003,
							total_interaction: 0,
							residual_error: 0,
							periods_count: 5,
							buckets: [],
						},
						top_contributors: [],
						segment_returns: [],
						plan_deviations: [],
						trade_count: 0,
						r_sample_count: 0,
					},
				});
			}),
			http.get("/api/v1/portfolio/reviews/trades", ({ request }) => {
				seenUrls.push(request.url);
				return HttpResponse.json({
					data: {
						account_id: "manual-a",
						start_date: "2026-10-01",
						end_date: "2026-10-15",
						trades: [],
						overlays_by_instrument: [],
					},
				});
			}),
		);

		await fetchReviewCockpit({ accountId: "manual-a", startDate: "2026-10-01", endDate: "2026-10-15" });
		await fetchReviewCockpit({
			accountId: "manual-a",
			startDate: "2026-10-01",
			endDate: "2026-10-15",
			paperAccountId: "paper-a",
			strategyId: "strat-1",
		});
		expect(seenUrls[1]).toContain("paper_account_id=paper-a");
		expect(seenUrls[1]).toContain("strategy_id=strat-1");

		await fetchReviewTrades({ accountId: "manual-a", startDate: "2026-10-01", endDate: "2026-10-15" });
		await fetchReviewTrades({
			accountId: "manual-a",
			startDate: "2026-10-01",
			endDate: "2026-10-15",
			instrumentId: 42,
			tag: "ICT_FVG",
			includeOverlays: true,
		});
		expect(seenUrls[3]).toContain("instrument_id=42");
		expect(seenUrls[3]).toContain("tag=ICT_FVG");
		expect(seenUrls[3]).toContain("include_overlays=true");

		const tags = await fetchReviewTagStats({ accountId: "manual-a", startDate: "2026-10-01", endDate: "2026-10-15" });
		expect(tags.rows).toHaveLength(1);
		const cal = await fetchReviewCalendar({ accountId: "manual-a", year: 2026, month: 10 });
		expect(cal.days).toHaveLength(1);

		expect(
			reviewCockpitKeys.cockpit({ accountId: "manual-a", startDate: "2026-10-01", endDate: "2026-10-15" }),
		).toHaveLength(3);
		expect(
			reviewCockpitKeys.trades({ accountId: "manual-a", startDate: "2026-10-01", endDate: "2026-10-15" }),
		).toHaveLength(3);
		expect(
			reviewCockpitKeys.tagStats({ accountId: "manual-a", startDate: "2026-10-01", endDate: "2026-10-15" }),
		).toHaveLength(3);
		expect(reviewCockpitKeys.calendar({ accountId: "manual-a", year: 2026, month: 10 })).toHaveLength(3);
	});

	it("covers all query branches of risk-v2 overview and query keys", async () => {
		const seenUrls: string[] = [];
		server.use(
			http.get("/api/v1/portfolio/risk/overview", ({ request }) => {
				seenUrls.push(request.url);
				return HttpResponse.json({
					data: {
						as_of_date: new URL(request.url).searchParams.get("as_of_date"),
						phase: new URL(request.url).searchParams.get("phase") ?? "POST_CLOSE",
						lake_generation_id: 10,
						account_id: new URL(request.url).searchParams.get("account_id") ?? "manual-a",
						account_state: "ready",
						total_equity: 248_000,
						cash_weight: 0.2,
						position_count: 2,
						top1_weight: 0.4,
						top3_weight: 0.8,
						top5_weight: 0.8,
						hhi: 0.32,
						var_95_daily_rate: 0.019,
						annualized_volatility_rate: 0.18,
						max_drawdown_rate: -0.05,
						realized_account_max_drawdown_rate: -0.035,
						realized_account_observation_days: 45,
						current_holdings_simulated_120d_risk: {
							label: "120d_current_holdings_simulation",
							window_days: 120,
							sample_days: 120,
							max_drawdown_rate: -0.05,
							annualized_volatility_rate: 0.18,
							var_95_daily_rate: 0.019,
						},
						industry_exposures: [],
						market_cap_exposures: [],
						factor_health: [],
					},
				});
			}),
		);

		const res1 = await fetchPortfolioRiskOverview({ asOfDate: "2026-10-15" });
		expect(res1.account_id).toBe("manual-a");
		const res2 = await fetchPortfolioRiskOverview({ asOfDate: "2026-10-15", accountId: "manual-b" });
		expect(res2.position_count).toBe(2);
		expect(seenUrls[0]).not.toContain("account_id=");
		expect(seenUrls[1]).toContain("account_id=manual-b");

		expect(riskKeys.overview("2026-10-15")).toEqual(["portfolio-risk-v2", "overview", "2026-10-15", "default"]);
		expect(riskKeys.overview("2026-10-15", "manual-b")).toEqual([
			"portfolio-risk-v2",
			"overview",
			"2026-10-15",
			"manual-b",
		]);
	});

	it("covers intraday TCA and pre-open check adapters and query keys", async () => {
		const tca = await fetchReviewIntradayTca({
			accountId: "manual-a",
			startDate: "2026-10-01",
			endDate: "2026-10-16",
			asOfDate: "2026-10-16",
			bootstrapIters: 500,
			seed: 7,
		});
		expect(tca.account_id).toBe("manual-a");
		expect(tca.time_buckets).toHaveLength(5);
		expect(tca.orthogonality_note.length).toBeGreaterThan(0);

		const tcaMinimal = await fetchReviewIntradayTca({
			accountId: "manual-a",
			startDate: "2026-10-01",
			endDate: "2026-10-16",
		});
		expect(tcaMinimal.total_trades).toBeGreaterThan(0);
		expect(
			reviewCockpitKeys.intradayTca({
				accountId: "manual-a",
				startDate: "2026-10-01",
				endDate: "2026-10-16",
			}),
		).toHaveLength(3);

		const check = await runSignalsPreOpenCheck({
			as_of_date: "2026-10-16",
			clock_mode: "live",
			account_id: "manual-a",
			items: [{ instrument_id: 1, side: "buy", planned_order_cny: 40_000 }],
		});
		expect(check.items).toHaveLength(1);
		expect(check.items?.[0]?.verdict).toBeDefined();
	});
});
