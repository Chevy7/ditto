import { HttpResponse, http, type RequestHandler } from "msw";
import {
	mockActivePointerDto,
	mockSpecDiffDto,
	mockSpecValidationDto,
	mockStrategyDetailDto,
	mockStrategyList,
	mockStrategyVersionDetail,
	mockStrategyVersionList,
} from "../fixtures/strategy-live";

/**
 * Strategy feature MSW handlers（R3 live-shape，generated DTO + `{data}` 信封）。
 *
 * 覆盖策略列表/详情/版本/active/diff/validate + T20 治理 mutations。旧 prototype handler
 * （`/api/strategies/*` 无 v1、`/api/factor-library`）与旧 fixture 已随 factor-browser 一并清理。
 */
interface MockStrategyPortfolio {
	readonly portfolio_id: string;
	readonly name: string;
	readonly weighting_mode: "fixed" | "inverse_vol" | "risk_parity";
	readonly rebalance_sync_mode: "unified" | "independent";
	readonly status: "active" | "paused" | "archived";
	readonly members: readonly {
		readonly strategy_id: string;
		readonly strategy_name: string;
		readonly strategy_state: string;
		readonly fixed_weight: number | null;
		readonly enabled: boolean;
	}[];
	readonly created_at: string;
	readonly updated_at: string;
}

const mockStrategyPortfolios: MockStrategyPortfolio[] = [
	{
		portfolio_id: "sp-default-blend",
		name: "ETF 轮动 + 小市值多因子组合",
		weighting_mode: "inverse_vol",
		rebalance_sync_mode: "unified",
		status: "active",
		members: [
			{
				strategy_id: "seed_etf_macro_rotation",
				strategy_name: "核心 ETF 宏观轮动",
				strategy_state: "active",
				fixed_weight: null,
				enabled: true,
			},
			{
				strategy_id: "seed_smallcap_alpha",
				strategy_name: "小市值多因子排雷",
				strategy_state: "active",
				fixed_weight: null,
				enabled: true,
			},
		],
		created_at: "2026-12-16T08:00:00Z",
		updated_at: "2026-12-16T08:00:00Z",
	},
];

export const strategyHandlers: RequestHandler[] = [
	http.get("/api/v1/strategies/v3/specs", () =>
		HttpResponse.json({
			data: {
				strategies: [
					{
						strategy_id: "seed_stock_selection_rotation",
						version: 1,
						name: "多因子动量轮动 v3",
						description: "5 积木默认策略",
						universe: {
							asset_class: "stock",
							universe_id: null,
							instrument_ids: null,
							exclude_st: true,
							exclude_suspended: true,
							min_listing_days: 60,
							exclude_one_word_limit: true,
							allowed_boards: ["MAIN"],
							min_adv_20d: 10_000_000,
							exclude_recent_unlock_30d: true,
							exclude_recent_holder_reduce_30d: false,
							exclude_recent_earnings_loss_30d: false,
							min_market_cap: null,
							max_market_cap: null,
						},
						alpha: {
							factors: [{ name: "mom20", expression: "ts_pct_change(close, 20)", weight: 1, direction: "desc" }],
							composite_expression: "ts_pct_change(close, 20)",
							combine_method: "equal_weight",
							holding_period: 5,
							winsorize_mad: 3,
							standardize: "zscore",
							neutralize_industry: false,
							neutralize_size: false,
							top_k: 20,
							filter_rules: [],
						},
						regime: {
							macro_regime_filter: "none",
							breadth_min_pct: null,
							trailing_stop_mode: "none",
							trailing_stop_value: null,
							trailing_stop_pct: null,
							target_vol_annual: null,
							defensive_asset_instrument_id: null,
							april_small_cap_empty: false,
							benchmark_ma_window: null,
						},
						allocation: {
							allocation_method: "equal_weight",
							rebalance_freq: "weekly",
							rebalance_interval_days: null,
							cash_target: 0,
							max_single_weight: 0.25,
							min_weight: 0,
							enter_rank: 20,
							exit_rank: 30,
							turnover_penalty_lambda: null,
							max_industry_weight: null,
						},
						execution: {
							price_mode: "next_open",
							commission_rate: 0.0003,
							stamp_duty_rate: 0.0005,
							transfer_fee_rate: 0.00001,
							base_slippage_bps: 2,
							impact_model: "square_root",
							impact_y: 0.25,
							max_adv_participation: 0.05,
						},
						state: "draft",
						parent_version: null,
						parent_spec_hash: null,
						auto_follow_paper: false,
						paper_price_mode: "next_open",
						source_screener_id: null,
						spec_hash: "seedv3hash0001",
						created_at: "2026-12-12T10:00:00Z",
						updated_at: "2026-12-12T10:00:00Z",
					},
				],
			},
		}),
	),
	http.get("/api/v1/strategies/v3/specs/:id", ({ params }) =>
		HttpResponse.json({
			data: {
				strategy_id: String(params["id"] ?? "seed_stock_selection_rotation"),
				version: 1,
				name: "多因子动量轮动 v3",
				description: "5 积木默认策略",
				universe: {
					asset_class: "stock",
					universe_id: null,
					instrument_ids: null,
					exclude_st: true,
					exclude_suspended: true,
					min_listing_days: 60,
					exclude_one_word_limit: true,
					allowed_boards: ["MAIN"],
					min_adv_20d: 10_000_000,
					exclude_recent_unlock_30d: true,
					exclude_recent_holder_reduce_30d: false,
					exclude_recent_earnings_loss_30d: false,
					min_market_cap: null,
					max_market_cap: null,
				},
				alpha: {
					factors: [{ name: "mom20", expression: "ts_pct_change(close, 20)", weight: 1, direction: "desc" }],
					composite_expression: "ts_pct_change(close, 20)",
					combine_method: "equal_weight",
					holding_period: 5,
					winsorize_mad: 3,
					standardize: "zscore",
					neutralize_industry: false,
					neutralize_size: false,
					top_k: 20,
					filter_rules: [],
				},
				regime: {
					macro_regime_filter: "none",
					breadth_min_pct: null,
					trailing_stop_mode: "none",
					trailing_stop_value: null,
					trailing_stop_pct: null,
					target_vol_annual: null,
					defensive_asset_instrument_id: null,
					april_small_cap_empty: false,
					benchmark_ma_window: null,
				},
				allocation: {
					allocation_method: "equal_weight",
					rebalance_freq: "weekly",
					rebalance_interval_days: null,
					cash_target: 0,
					max_single_weight: 0.25,
					min_weight: 0,
					enter_rank: 20,
					exit_rank: 30,
					turnover_penalty_lambda: null,
					max_industry_weight: null,
				},
				execution: {
					price_mode: "next_open",
					commission_rate: 0.0003,
					stamp_duty_rate: 0.0005,
					transfer_fee_rate: 0.00001,
					base_slippage_bps: 2,
					impact_model: "square_root",
					impact_y: 0.25,
					max_adv_participation: 0.05,
				},
				state: "draft",
				parent_version: null,
				parent_spec_hash: null,
				auto_follow_paper: false,
				paper_price_mode: "next_open",
				source_screener_id: null,
				spec_hash: "seedv3hash0001",
				created_at: "2026-12-12T10:00:00Z",
				updated_at: "2026-12-12T10:00:00Z",
			},
		}),
	),
	http.get("/api/v1/strategies/v3/specs/:id/diff", ({ params }) =>
		HttpResponse.json({
			data: {
				strategy_id: String(params["id"] ?? "seed_stock_selection_rotation"),
				version: 1,
				spec_hash: "seedv3hash0001",
				parent_version: null,
				parent_spec_hash: null,
				diffs: [],
			},
		}),
	),
	// Stage N4: StrategyPortfolio multi-strategy CRUD, analytics & Wave 2 cross-strategy netting
	http.get("/api/v1/strategies/v3/portfolios", ({ request }) => {
		const status = new URL(request.url).searchParams.get("status");
		const list = status ? mockStrategyPortfolios.filter((p) => p.status === status) : mockStrategyPortfolios;
		return HttpResponse.json({ data: { portfolios: list } });
	}),
	http.post("/api/v1/strategies/v3/portfolios", async ({ request }) => {
		const body = (await request.json()) as {
			readonly portfolio_id?: string | null;
			readonly name: string;
			readonly weighting_mode?: "fixed" | "inverse_vol" | "risk_parity";
			readonly rebalance_sync_mode?: "unified" | "independent";
			readonly members: readonly {
				readonly strategy_id: string;
				readonly fixed_weight?: number | null;
				readonly enabled?: boolean;
			}[];
		};
		const now = new Date().toISOString();
		const created: MockStrategyPortfolio = {
			portfolio_id: body.portfolio_id ?? `sp-${Date.now().toString(36)}`,
			name: body.name,
			weighting_mode: body.weighting_mode ?? "fixed",
			rebalance_sync_mode: body.rebalance_sync_mode ?? "unified",
			status: "active",
			members: body.members.map((m) => ({
				strategy_id: m.strategy_id,
				strategy_name: m.strategy_id,
				strategy_state: "active",
				fixed_weight: m.fixed_weight ?? null,
				enabled: m.enabled ?? true,
			})),
			created_at: now,
			updated_at: now,
		};
		mockStrategyPortfolios.unshift(created);
		return HttpResponse.json({ data: created }, { status: 201 });
	}),
	http.get("/api/v1/strategies/v3/portfolios/:portfolioId", ({ params }) => {
		const found = mockStrategyPortfolios.find((p) => p.portfolio_id === params["portfolioId"]);
		if (!found) {
			return HttpResponse.json({ detail: "portfolio not found", error_code: "NOT_FOUND" }, { status: 404 });
		}
		return HttpResponse.json({ data: found });
	}),
	http.put("/api/v1/strategies/v3/portfolios/:portfolioId", async ({ params, request }) => {
		const idx = mockStrategyPortfolios.findIndex((p) => p.portfolio_id === params["portfolioId"]);
		if (idx < 0) {
			return HttpResponse.json({ detail: "portfolio not found", error_code: "NOT_FOUND" }, { status: 404 });
		}
		const body = (await request.json()) as {
			readonly name: string;
			readonly weighting_mode?: "fixed" | "inverse_vol" | "risk_parity";
			readonly rebalance_sync_mode?: "unified" | "independent";
			readonly status?: "active" | "paused" | "archived";
			readonly members: readonly {
				readonly strategy_id: string;
				readonly fixed_weight?: number | null;
				readonly enabled?: boolean;
			}[];
		};
		const prev = mockStrategyPortfolios[idx]!;
		const updated: MockStrategyPortfolio = {
			...prev,
			name: body.name,
			weighting_mode: body.weighting_mode ?? prev.weighting_mode,
			rebalance_sync_mode: body.rebalance_sync_mode ?? prev.rebalance_sync_mode,
			status: body.status ?? prev.status,
			members: body.members.map((m) => ({
				strategy_id: m.strategy_id,
				strategy_name: m.strategy_id,
				strategy_state: "active",
				fixed_weight: m.fixed_weight ?? null,
				enabled: m.enabled ?? true,
			})),
			updated_at: new Date().toISOString(),
		};
		mockStrategyPortfolios[idx] = updated;
		return HttpResponse.json({ data: updated });
	}),
	http.delete("/api/v1/strategies/v3/portfolios/:portfolioId", ({ params }) => {
		const id = String(params["portfolioId"]);
		const idx = mockStrategyPortfolios.findIndex((p) => p.portfolio_id === id);
		if (idx >= 0) mockStrategyPortfolios.splice(idx, 1);
		return HttpResponse.json({ data: { portfolio_id: id, deleted: idx >= 0 } });
	}),
	http.get("/api/v1/strategies/v3/portfolios/:portfolioId/analytics", ({ params, request }) => {
		const id = String(params["portfolioId"]);
		const found = mockStrategyPortfolios.find((p) => p.portfolio_id === id) ?? mockStrategyPortfolios[0]!;
		const sp = new URL(request.url).searchParams;
		const lookbackDays = Number(sp.get("lookback_days") ?? 60);
		const rollingWindow = Number(sp.get("rolling_window") ?? 20);
		const strategyIds = found.members.map((m) => m.strategy_id);
		const w = Number((1 / Math.max(1, strategyIds.length)).toFixed(4));
		const memberWeights = Object.fromEntries(strategyIds.map((sid) => [sid, w]));
		const corrMatrix = strategyIds.map((_, r) => strategyIds.map((__, c) => (r === c ? 1 : 0.24)));
		return HttpResponse.json({
			data: {
				portfolio_id: id,
				weighting_mode: found.weighting_mode,
				as_of_date: sp.get("as_of_date") ?? "2026-12-16",
				lookback_days: lookbackDays,
				rolling_window: rollingWindow,
				strategy_ids: strategyIds,
				member_weights: memberWeights,
				correlation_matrix: corrMatrix,
				rolling_correlations:
					strategyIds.length >= 2
						? [
								{
									trade_date: "2026-10-15",
									strategy_a: strategyIds[0]!,
									strategy_b: strategyIds[1]!,
									correlation: 0.18,
								},
								{
									trade_date: "2026-11-15",
									strategy_a: strategyIds[0]!,
									strategy_b: strategyIds[1]!,
									correlation: 0.27,
								},
								{
									trade_date: "2026-12-16",
									strategy_a: strategyIds[0]!,
									strategy_b: strategyIds[1]!,
									correlation: 0.22,
								},
							]
						: [],
				total_return: 0.184,
				annual_return: 0.215,
				annual_volatility: 0.112,
				sharpe: 1.92,
				max_drawdown: -0.064,
				calmar: 3.36,
				diversification_ratio: 1.28,
				nav_series: [
					["2026-10-15", 1.0],
					["2026-11-15", 1.09],
					["2026-12-16", 1.184],
				],
			},
		});
	}),
	http.post("/api/v1/strategies/v3/portfolios/:portfolioId/netted-signals", async ({ params, request }) => {
		const id = String(params["portfolioId"]);
		const found = mockStrategyPortfolios.find((p) => p.portfolio_id === id) ?? mockStrategyPortfolios[0]!;
		const body = (await request.json()) as {
			readonly signal_date?: string | null;
			readonly total_capital_cny?: number;
		};
		const capital = body.total_capital_cny ?? 1_000_000;
		const strategyIds = found.members.map((m) => m.strategy_id);
		const w = Number((1 / Math.max(1, strategyIds.length)).toFixed(4));
		return HttpResponse.json({
			data: {
				portfolio_id: id,
				portfolio_name: found.name,
				package_id: `pkg-${id}-001`,
				signal_date: body.signal_date ?? "2026-12-16",
				intended_trade_date: "2026-12-17",
				weighting_mode: found.weighting_mode,
				total_capital_cny: capital,
				member_weights: Object.fromEntries(strategyIds.map((sid) => [sid, w])),
				gross_turnover: 0.42,
				net_turnover: 0.26,
				saved_turnover: 0.16,
				netting_saved_cny: Number((capital * 0.16).toFixed(2)),
				netting_efficiency_pct: 38.1,
				items: [
					{
						signal_id: "net-sig-1",
						instrument_id: 1,
						ts_code: "600519.SH",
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
						ts_code: "600519.SH",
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
						saved_notional_cny: Number((capital * 0.16).toFixed(2)),
						contributions: strategyIds.map((sid, idx) => ({
							strategy_id: sid,
							strategy_weight: w,
							strategy_current_weight: idx === 0 ? 0.16 : 0,
							strategy_target_weight: idx === 0 ? 0 : 0.24,
							weighted_current_weight: idx === 0 ? 0.08 : 0,
							weighted_target_weight: idx === 0 ? 0 : 0.12,
							weighted_delta_weight: idx === 0 ? -0.08 : 0.12,
						})),
					},
				],
			},
		});
	}),
	http.get("/api/v1/strategies", () =>
		HttpResponse.json({
			data: mockStrategyList,
			pagination: { total: mockStrategyList.length, limit: 50, offset: 0, has_more: false },
		}),
	),
	http.post("/api/v1/strategies", async ({ request }) => {
		const body = (await request.json()) as {
			readonly strategy_id: string;
			readonly name: string;
			readonly spec_json: Record<string, unknown>;
			readonly tags?: string[];
		};
		return HttpResponse.json({
			data: {
				strategy_id: body.strategy_id,
				name: body.name,
				spec_json: body.spec_json,
				version: 1,
				status: "draft",
				created_at: "2026-08-29T00:00:00Z",
				tags: body.tags ?? [],
			},
		});
	}),
	http.get("/api/v1/strategies/:id", ({ params }) => {
		const id = String(params["id"]);
		const found = mockStrategyList.find((s) => s.strategy_id === id) ?? mockStrategyDetailDto;
		return HttpResponse.json({ data: found });
	}),
	http.get("/api/v1/strategies/:id/versions", () => HttpResponse.json({ data: mockStrategyVersionList })),
	http.get("/api/v1/strategies/:id/versions/:version", ({ params }) =>
		HttpResponse.json({ data: { ...mockStrategyVersionDetail, version: Number(params["version"]) } }),
	),
	http.get("/api/v1/strategies/:id/active", () => HttpResponse.json({ data: mockActivePointerDto })),
	http.get("/api/v1/strategies/:id/versions/:version/diff", () => HttpResponse.json({ data: mockSpecDiffDto })),
	http.post("/api/v1/strategies/:id/versions/:version/validate", () =>
		HttpResponse.json({ data: mockSpecValidationDto }),
	),
];
