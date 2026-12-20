import { HttpResponse, http } from "msw";
import { describe, expect, it } from "vitest";
import { server } from "@/mocks/server";
import {
	createStrategyPortfolio,
	deleteStrategyPortfolio,
	generateStrategyPortfolioNettedSignals,
	getStrategyPortfolio,
	getStrategyPortfolioAnalytics,
	listStrategyPortfolios,
	type StrategyPortfolioAnalyticsResponse,
	type StrategyPortfolioNettedSignalsResponse,
	type StrategyPortfolioResponse,
	strategyPortfolioKeys,
	updateStrategyPortfolio,
} from "./strategy-portfolios";

const MOCK_PORTFOLIO: StrategyPortfolioResponse = {
	portfolio_id: "sp-core-blend",
	name: "核心 ETF + 小市值双轮驱动",
	weighting_mode: "inverse_vol",
	rebalance_sync_mode: "unified",
	status: "active",
	members: [
		{
			strategy_id: "strat-etf-rot",
			strategy_name: "核心 ETF 宏观轮动",
			strategy_state: "active",
			fixed_weight: null,
			enabled: true,
		},
		{
			strategy_id: "strat-smallcap",
			strategy_name: "小市值多因子",
			strategy_state: "active",
			fixed_weight: null,
			enabled: true,
		},
	],
	created_at: "2026-12-16T08:00:00Z",
	updated_at: "2026-12-16T09:00:00Z",
};

const MOCK_ANALYTICS: StrategyPortfolioAnalyticsResponse = {
	portfolio_id: "sp-core-blend",
	weighting_mode: "inverse_vol",
	as_of_date: "2026-12-16",
	lookback_days: 60,
	rolling_window: 20,
	strategy_ids: ["strat-etf-rot", "strat-smallcap"],
	member_weights: { "strat-etf-rot": 0.58, "strat-smallcap": 0.42 },
	correlation_matrix: [
		[1, 0.22],
		[0.22, 1],
	],
	rolling_correlations: [
		{ trade_date: "2026-11-16", strategy_a: "strat-etf-rot", strategy_b: "strat-smallcap", correlation: 0.18 },
		{ trade_date: "2026-12-16", strategy_a: "strat-etf-rot", strategy_b: "strat-smallcap", correlation: 0.22 },
	],
	total_return: 0.184,
	annual_return: 0.215,
	annual_volatility: 0.112,
	sharpe: 1.92,
	max_drawdown: -0.064,
	calmar: 3.36,
	diversification_ratio: 1.28,
	nav_series: [
		["2026-11-16", 1.0],
		["2026-12-16", 1.184],
	],
};

const MOCK_NETTED: StrategyPortfolioNettedSignalsResponse = {
	portfolio_id: "sp-core-blend",
	portfolio_name: "核心 ETF + 小市值双轮驱动",
	package_id: "pkg-net-001",
	signal_date: "2026-12-16",
	intended_trade_date: "2026-12-17",
	weighting_mode: "inverse_vol",
	total_capital_cny: 1_000_000,
	member_weights: { "strat-etf-rot": 0.58, "strat-smallcap": 0.42 },
	gross_turnover: 0.42,
	net_turnover: 0.26,
	saved_turnover: 0.16,
	netting_saved_cny: 160_000,
	netting_saved_cost_cny: 160,
	netting_efficiency_ratio: 0.381,
	items: [
		{
			signal_id: "sig-1",
			instrument_id: 1,
			ticker: "600519.SH",
			name: "贵州茅台",
			direction: "buy",
			target_weight: 0.12,
			score: 1.85,
			rank: 1,
			reference_price: 1620.0,
			is_one_word_limit: false,
			is_suspended: false,
			has_recent_unlock_30d: false,
			industry: "食品饮料",
		},
	],
	symbol_details: [
		{
			instrument_id: 1,
			ticker: "600519.SH",
			name: "贵州茅台",
			current_net_weight: 0.08,
			target_net_weight: 0.12,
			net_delta_weight: 0.04,
			gross_buy_weight: 0.12,
			gross_sell_weight: 0.08,
			offset_weight: 0.08,
			gross_turnover_weight: 0.2,
			net_turnover_weight: 0.04,
			saved_turnover_weight: 0.16,
			saved_notional_cny: 160_000,
			contributions: [
				{
					strategy_id: "strat-etf-rot",
					strategy_weight: 0.58,
					strategy_current_weight: 0.1379,
					strategy_target_weight: 0.0,
					weighted_current_weight: 0.08,
					weighted_target_weight: 0.0,
					weighted_delta_weight: -0.08,
				},
				{
					strategy_id: "strat-smallcap",
					strategy_weight: 0.42,
					strategy_current_weight: 0.0,
					strategy_target_weight: 0.2857,
					weighted_current_weight: 0.0,
					weighted_target_weight: 0.12,
					weighted_delta_weight: 0.12,
				},
			],
		},
	],
};

describe("strategy-portfolios API adapter (through real apiClient + MSW)", () => {
	it("covers CRUD, analytics with optional query params, netted-signals, AbortSignal, and query keys", async () => {
		let capturedStatus: string | null = null;
		let capturedAnalyticsQuery: Record<string, string | null> | null = null;
		let capturedNettedBody: Record<string, unknown> | null = null;

		server.use(
			http.get("*/api/v1/strategies/v3/portfolios", ({ request }) => {
				capturedStatus = new URL(request.url).searchParams.get("status");
				return HttpResponse.json({ data: { portfolios: [MOCK_PORTFOLIO] } });
			}),
			http.post("*/api/v1/strategies/v3/portfolios", () =>
				HttpResponse.json({ data: MOCK_PORTFOLIO }, { status: 201 }),
			),
			http.get("*/api/v1/strategies/v3/portfolios/:portfolioId", () => HttpResponse.json({ data: MOCK_PORTFOLIO })),
			http.put("*/api/v1/strategies/v3/portfolios/:portfolioId", () =>
				HttpResponse.json({ data: { ...MOCK_PORTFOLIO, name: "更新后组合" } }),
			),
			http.delete("*/api/v1/strategies/v3/portfolios/:portfolioId", ({ params }) =>
				HttpResponse.json({ data: { portfolio_id: String(params["portfolioId"]), deleted: true } }),
			),
			http.get("*/api/v1/strategies/v3/portfolios/:portfolioId/analytics", ({ request }) => {
				const sp = new URL(request.url).searchParams;
				capturedAnalyticsQuery = {
					as_of_date: sp.get("as_of_date"),
					lookback_days: sp.get("lookback_days"),
					rolling_window: sp.get("rolling_window"),
				};
				return HttpResponse.json({ data: MOCK_ANALYTICS });
			}),
			http.post("*/api/v1/strategies/v3/portfolios/:portfolioId/netted-signals", async ({ request }) => {
				capturedNettedBody = (await request.json()) as Record<string, unknown>;
				return HttpResponse.json({ data: MOCK_NETTED });
			}),
		);

		const ac = new AbortController();

		expect(await listStrategyPortfolios()).toHaveLength(1);
		expect(capturedStatus).toBeNull();
		expect(await listStrategyPortfolios("active", ac.signal)).toHaveLength(1);
		expect(capturedStatus).toBe("active");

		const created = await createStrategyPortfolio(
			{
				name: MOCK_PORTFOLIO.name,
				weighting_mode: "inverse_vol",
				rebalance_sync_mode: "unified",
				members: [
					{ strategy_id: "strat-etf-rot", enabled: true },
					{ strategy_id: "strat-smallcap", enabled: true },
				],
			},
			ac.signal,
		);
		expect(created.portfolio_id).toBe("sp-core-blend");
		expect(
			(
				await createStrategyPortfolio({
					name: MOCK_PORTFOLIO.name,
					weighting_mode: "fixed",
					rebalance_sync_mode: "independent",
					members: [
						{ strategy_id: "strat-etf-rot", fixed_weight: 0.5, enabled: true },
						{ strategy_id: "strat-smallcap", fixed_weight: 0.5, enabled: true },
					],
				})
			).portfolio_id,
		).toBe("sp-core-blend");

		expect((await getStrategyPortfolio("sp-core-blend")).name).toBe(MOCK_PORTFOLIO.name);
		expect((await getStrategyPortfolio("sp-core-blend", ac.signal)).portfolio_id).toBe("sp-core-blend");

		const updated = await updateStrategyPortfolio(
			"sp-core-blend",
			{
				name: "更新后组合",
				weighting_mode: "risk_parity",
				rebalance_sync_mode: "unified",
				status: "active",
				members: [
					{ strategy_id: "strat-etf-rot", enabled: true },
					{ strategy_id: "strat-smallcap", enabled: true },
				],
			},
			ac.signal,
		);
		expect(updated.name).toBe("更新后组合");
		expect(
			(
				await updateStrategyPortfolio("sp-core-blend", {
					name: "更新后组合",
					weighting_mode: "risk_parity",
					rebalance_sync_mode: "unified",
					status: "paused",
					members: [
						{ strategy_id: "strat-etf-rot", enabled: true },
						{ strategy_id: "strat-smallcap", enabled: true },
					],
				})
			).name,
		).toBe("更新后组合");

		expect((await deleteStrategyPortfolio("sp-core-blend")).deleted).toBe(true);
		expect((await deleteStrategyPortfolio("sp-core-blend", ac.signal)).deleted).toBe(true);

		const analyticsDefault = await getStrategyPortfolioAnalytics("sp-core-blend");
		expect(analyticsDefault.diversification_ratio).toBe(1.28);
		expect(capturedAnalyticsQuery).toEqual({ as_of_date: null, lookback_days: null, rolling_window: null });

		const analyticsFull = await getStrategyPortfolioAnalytics(
			"sp-core-blend",
			{ asOfDate: "2026-12-16", lookbackDays: 120, rollingWindow: 30 },
			ac.signal,
		);
		expect(analyticsFull.sharpe).toBe(1.92);
		expect(capturedAnalyticsQuery).toEqual({
			as_of_date: "2026-12-16",
			lookback_days: "120",
			rolling_window: "30",
		});

		const nettedDefault = await generateStrategyPortfolioNettedSignals("sp-core-blend");
		expect(nettedDefault.netting_saved_cny).toBe(160_000);
		expect(capturedNettedBody).toEqual({ total_capital_cny: 1_000_000, persist: true });

		const nettedCustom = await generateStrategyPortfolioNettedSignals(
			"sp-core-blend",
			{ signalDate: "2026-12-16", totalCapitalCny: 2_500_000, persist: false },
			ac.signal,
		);
		expect(nettedCustom.net_turnover).toBe(0.26);
		expect(capturedNettedBody).toEqual({
			signal_date: "2026-12-16",
			total_capital_cny: 2_500_000,
			persist: false,
		});

		expect(strategyPortfolioKeys.list()).toEqual(["strategy-portfolios", "list", "all"]);
		expect(strategyPortfolioKeys.list("active")).toEqual(["strategy-portfolios", "list", "active"]);
		expect(strategyPortfolioKeys.detail("sp-1")).toEqual(["strategy-portfolios", "detail", "sp-1"]);
		expect(strategyPortfolioKeys.analytics("sp-1", "2026-12-16", 60, 20)).toEqual([
			"strategy-portfolios",
			"analytics",
			"sp-1",
			"2026-12-16",
			60,
			20,
		]);
		expect(strategyPortfolioKeys.analytics("sp-1")).toEqual([
			"strategy-portfolios",
			"analytics",
			"sp-1",
			"latest",
			60,
			20,
		]);
	});

	it("works end-to-end against default MSW strategy portfolio handlers (CRUD, 404, analytics & netted signals)", async () => {
		const initial = await listStrategyPortfolios();
		expect(initial.length).toBeGreaterThanOrEqual(1);
		const activeOnly = await listStrategyPortfolios("active");
		expect(activeOnly.every((p) => p.status === "active")).toBe(true);

		const existing = await getStrategyPortfolio("sp-default-blend");
		expect(existing.portfolio_id).toBe("sp-default-blend");
		await expect(getStrategyPortfolio("sp-does-not-exist")).rejects.toThrow();

		const created = await createStrategyPortfolio({
			portfolio_id: "sp-msw-temp",
			name: "MSW 临时组合",
			weighting_mode: "fixed",
			rebalance_sync_mode: "independent",
			members: [
				{ strategy_id: "seed_etf_macro_rotation", fixed_weight: 0.6, enabled: true },
				{ strategy_id: "seed_smallcap_alpha", fixed_weight: 0.4, enabled: true },
			],
		});
		expect(created.portfolio_id).toBe("sp-msw-temp");

		const updated = await updateStrategyPortfolio("sp-msw-temp", {
			name: "MSW 临时组合(已更新)",
			weighting_mode: "risk_parity",
			rebalance_sync_mode: "unified",
			status: "paused",
			members: [
				{ strategy_id: "seed_etf_macro_rotation", enabled: true },
				{ strategy_id: "seed_smallcap_alpha", enabled: true },
			],
		});
		expect(updated.name).toBe("MSW 临时组合(已更新)");
		await expect(
			updateStrategyPortfolio("sp-missing", {
				name: "Missing",
				weighting_mode: "fixed",
				rebalance_sync_mode: "unified",
				status: "active",
				members: [
					{ strategy_id: "a", enabled: true },
					{ strategy_id: "b", enabled: true },
				],
			}),
		).rejects.toThrow();

		const analyticsDefault = await getStrategyPortfolioAnalytics("sp-msw-temp");
		expect(analyticsDefault.strategy_ids).toHaveLength(2);
		expect(analyticsDefault.rolling_correlations.length).toBeGreaterThan(0);

		const analyticsCustom = await getStrategyPortfolioAnalytics("sp-default-blend", {
			asOfDate: "2026-12-10",
			lookbackDays: 90,
			rollingWindow: 30,
		});
		expect(analyticsCustom.as_of_date).toBe("2026-12-10");
		expect(analyticsCustom.lookback_days).toBe(90);

		const nettedDefault = await generateStrategyPortfolioNettedSignals("sp-msw-temp");
		expect(nettedDefault.netting_saved_cny).toBeGreaterThan(0);
		const nettedCustom = await generateStrategyPortfolioNettedSignals("sp-default-blend", {
			signalDate: "2026-12-15",
			totalCapitalCny: 2_000_000,
			persist: false,
		});
		expect(nettedCustom.signal_date).toBe("2026-12-15");
		expect(nettedCustom.total_capital_cny).toBe(2_000_000);

		const deleted = await deleteStrategyPortfolio("sp-msw-temp");
		expect(deleted.deleted).toBe(true);
		const deletedAgain = await deleteStrategyPortfolio("sp-msw-temp");
		expect(deletedAgain.deleted).toBe(false);
	});
});
