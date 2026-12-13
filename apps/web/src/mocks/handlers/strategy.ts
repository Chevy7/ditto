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
							trailing_stop_pct: null,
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
					trailing_stop_pct: null,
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
