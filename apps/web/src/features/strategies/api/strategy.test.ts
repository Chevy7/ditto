import { HttpResponse, http } from "msw";
import { describe, expect, it } from "vitest";
import { server } from "@/test/setup-msw";
import {
	activateStrategy,
	archiveStrategy,
	CLASSIC_STRATEGY_RECIPES,
	cloneStrategy,
	createStrategy,
	diffStrategy,
	getStrategy,
	listStrategies,
	type RunStrategyFastScreenRequest,
	type RunStrategyFullBacktestRequest,
	runStrategyFastScreen,
	runStrategyFullBacktest,
	type StrategySpecResponse,
	strategyKeys,
	updateStrategy,
} from "./strategy";

const MOCK_SPEC: StrategySpecResponse = {
	strategy_id: "etf-slope-r2",
	version: 1,
	name: "ETF 斜率R²动量轮动",
	description: "经典配方",
	universe: {
		asset_class: "etf",
		universe_id: null,
		instrument_ids: null,
		exclude_st: false,
		exclude_suspended: true,
		min_listing_days: 60,
		exclude_one_word_limit: true,
		allowed_boards: null,
		min_adv_20d: 20_000_000,
		exclude_recent_unlock_30d: false,
		exclude_recent_holder_reduce_30d: false,
		exclude_recent_earnings_loss_30d: false,
		min_market_cap: null,
		max_market_cap: null,
	},
	alpha: {
		factors: [{ name: "etf_mom_20", expression: "ts_pct_change(close, 20)", weight: 1, direction: "desc" }],
		composite_expression: "ts_pct_change(close, 20)",
		combine_method: "equal_weight",
		holding_period: 5,
		winsorize_mad: 3,
		standardize: "rank",
		neutralize_industry: false,
		neutralize_size: false,
		top_k: 3,
		filter_rules: [],
	},
	regime: {
		macro_regime_filter: "none",
		breadth_min_ratio: null,
		trailing_stop_mode: "none",
		trailing_stop_rate: 0.08,
		april_small_cap_empty: false,
		benchmark_ma_window: 20,
	},
	allocation: {
		allocation_method: "risk_parity",
		rebalance_freq: "weekly",
		rebalance_interval_days: null,
		cash_target: 0,
		max_single_weight: 0.4,
		min_weight: 0.05,
		enter_rank: 3,
		exit_rank: 5,
	},
	execution: {
		price_mode: "next_open",
		commission_rate: 0.0001,
		stamp_duty_rate: 0,
		transfer_fee_rate: 0.00001,
		base_slippage_bps: 1.5,
		impact_model: "square_root",
		impact_y: 0.2,
		max_adv_participation: 0.05,
	},
	state: "draft",
	parent_version: null,
	parent_spec_hash: null,
	auto_follow_paper: false,
	paper_price_mode: "next_open",
	source_screener_id: null,
	spec_hash: "abcdef123456",
	created_at: "2026-12-12T10:00:00Z",
	updated_at: "2026-12-12T10:00:00Z",
};

const MOCK_SCREEN = {
	strategy_family: "etf-slope-r2",
	trial_count: 1,
	elapsed_ms: 420,
	total_return_rate: 0.185,
	annual_return_rate: 0.185,
	annual_volatility_rate: 0.121,
	sharpe: 1.52,
	calmar: 2.1,
	max_drawdown_rate: -0.088,
	total_turnover: 3.4,
	total_fees: 1200,
	total_slippage: 800,
	cost_drag_rate: 0.002,
	adv_capped_orders: 0,
	blocked_orders: 0,
	nav_series: [
		["2026-01-05", 1.0],
		["2026-12-12", 1.185],
	] as [string, number][],
	dsr: {
		observed_sharpe: 1.52,
		expected_max_sharpe: 0.4,
		deflated_sharpe_z: 2.1,
		p_value: 0.018,
		trial_count: 1,
		sample_size: 240,
		status: "pass",
	},
	tearsheet: {
		top_drawdowns: [],
		monthly_returns: [],
		rolling_metrics: [],
		regime_performance: [],
		capacity_curve: [],
	},
};

describe("strategy-v3 API adapter", () => {
	it("covers all CRUD, diff, lifecycle, and dual-speed backtest endpoints plus 3 starter recipes", async () => {
		expect(CLASSIC_STRATEGY_RECIPES).toHaveLength(3);
		for (const recipe of CLASSIC_STRATEGY_RECIPES) {
			const payload = recipe.buildPayload("test");
			expect(payload.strategy_id).toContain("test");
		}

		server.use(
			http.get("/api/v1/strategies", () => HttpResponse.json({ data: { strategies: [MOCK_SPEC] } })),
			http.post("/api/v1/strategies", () => HttpResponse.json({ data: MOCK_SPEC }, { status: 201 })),
			http.get("/api/v1/strategies/:id", () => HttpResponse.json({ data: MOCK_SPEC })),
			http.put("/api/v1/strategies/:id", () => HttpResponse.json({ data: MOCK_SPEC })),
			http.get("/api/v1/strategies/:id/diff", () =>
				HttpResponse.json({
					data: {
						strategy_id: MOCK_SPEC.strategy_id,
						version: 2,
						spec_hash: "h2",
						parent_version: 1,
						parent_spec_hash: "h1",
						diffs: [],
					},
				}),
			),
			http.post("/api/v1/strategies/:id/activate", () =>
				HttpResponse.json({ data: { ...MOCK_SPEC, state: "active", auto_follow_paper: true } }),
			),
			http.post("/api/v1/strategies/:id/archive", () =>
				HttpResponse.json({ data: { ...MOCK_SPEC, state: "archived" } }),
			),
			http.post("/api/v1/strategies/:id/clone", () =>
				HttpResponse.json({ data: { ...MOCK_SPEC, strategy_id: "etf-slope-r2-copy", version: 1 } }, { status: 201 }),
			),
			http.post("/api/v1/strategies/:id/fast-screen", async ({ request }) => {
				expect(await request.json()).toMatchObject({ phase: "PRE_OPEN", as_of_date: "2026-12-12" });
				return HttpResponse.json({ data: MOCK_SCREEN });
			}),
			http.post("/api/v1/strategies/:id/full-backtest", async ({ request }) => {
				expect(await request.json()).toMatchObject({ phase: "POST_CLOSE", as_of_date: "2026-12-12" });
				return HttpResponse.json({
					data: {
						strategy_id: MOCK_SPEC.strategy_id,
						strategy_version: 1,
						spec_hash: MOCK_SPEC.spec_hash,
						screen: MOCK_SCREEN,
						walk_forward: null,
						capacity: null,
					},
				});
			}),
		);

		expect(await listStrategies()).toHaveLength(1);
		expect(await listStrategies("draft")).toHaveLength(1);
		expect((await createStrategy(CLASSIC_STRATEGY_RECIPES[0]!.buildPayload("x"))).strategy_id).toBe("etf-slope-r2");
		expect((await getStrategy("etf-slope-r2")).version).toBe(1);
		expect((await getStrategy("etf-slope-r2", 1)).version).toBe(1);
		expect((await updateStrategy("etf-slope-r2", { name: "Updated" })).strategy_id).toBe("etf-slope-r2");
		expect((await diffStrategy("etf-slope-r2")).parent_version).toBe(1);
		expect((await diffStrategy("etf-slope-r2", 2)).version).toBe(2);
		expect((await activateStrategy("etf-slope-r2")).state).toBe("active");
		expect((await archiveStrategy("etf-slope-r2")).state).toBe("archived");
		expect((await cloneStrategy("etf-slope-r2")).strategy_id).toBe("etf-slope-r2-copy");

		const ac = new AbortController();
		const fastBody: RunStrategyFastScreenRequest = {
			phase: "PRE_OPEN",
			as_of_date: "2026-12-12",
			start_date: "2026-01-01",
			end_date: "2026-12-12",
			initial_cash: 1_000_000,
			record_trial: false,
		};
		const fullBody: RunStrategyFullBacktestRequest = {
			phase: "POST_CLOSE",
			as_of_date: "2026-12-12",
			start_date: "2026-01-01",
			end_date: "2026-12-12",
			initial_cash: 1_000_000,
			include_walk_forward: true,
			include_capacity_curve: true,
		};
		expect((await runStrategyFastScreen("etf-slope-r2", fastBody, ac.signal)).sharpe).toBe(1.52);
		expect((await runStrategyFastScreen("etf-slope-r2", fastBody)).sharpe).toBe(1.52);
		expect((await runStrategyFullBacktest("etf-slope-r2", fullBody, ac.signal)).screen.sharpe).toBe(1.52);
		expect((await runStrategyFullBacktest("etf-slope-r2", fullBody)).screen.sharpe).toBe(1.52);

		expect(strategyKeys.list("active")).toEqual(["strategies-v3", "list", "active"]);
		expect(strategyKeys.list()).toEqual(["strategies-v3", "list", "all"]);
		expect(strategyKeys.detail("s1", 2)).toEqual(["strategies-v3", "detail", "s1", 2]);
		expect(strategyKeys.detail("s1")).toEqual(["strategies-v3", "detail", "s1", "latest"]);
		expect(strategyKeys.diff("s1", 2)).toEqual(["strategies-v3", "diff", "s1", 2]);
		expect(strategyKeys.diff("s1")).toEqual(["strategies-v3", "diff", "s1", "latest"]);
	});
});
