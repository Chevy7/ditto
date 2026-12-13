import { HttpResponse, http, type RequestHandler } from "msw";
import {
	mockActivePointerDto,
	mockSpecDiffDto,
	mockSpecValidationDto,
	mockStrategyDetailDto,
	mockStrategyList,
	mockStrategyVersionDetail,
	mockStrategyVersionList,
	mockVersionStateDto,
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
	// 注册在 /:id 之前：路径参数模式会捕获 "templates" 字面段。
	http.get("/api/v1/strategies/templates", () =>
		HttpResponse.json({
			data: [
				{
					template_id: "stock_selection",
					display_name: "股票多因子选股",
					asset_class: "stock",
					description: "按因子权重合成分数选股并定期调仓。",
					universe: "csi_a_share",
					benchmark: "000300.SH",
					default_frequency: "M",
					required_datasets: ["stock_daily", "adj_factor", "balance_sheet", "income_statement"],
					param_constraints: [
						{ name: "top_k", dtype: "int", min_value: 1, max_value: 50, step: 1, allowed_values: [] },
					],
				},
				{
					template_id: "etf_rotation",
					display_name: "ETF 轮动",
					asset_class: "etf",
					description: "按动量合成分数在 ETF 池内轮动持有前几名。",
					universe: "csi_etf_broad",
					benchmark: "000300.SH",
					default_frequency: "M",
					required_datasets: ["etf_daily"],
					param_constraints: [],
				},
				{
					template_id: "etf_trend_swing",
					display_name: "ETF 趋势",
					asset_class: "etf",
					description: "按趋势信号进出 ETF 并以移动止损保护利润。",
					universe: "csi_etf_broad",
					benchmark: "000300.SH",
					default_frequency: "W",
					required_datasets: ["etf_daily"],
					param_constraints: [],
				},
			],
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
	http.get("/api/v1/strategies/:id/events", ({ params, request }) => {
		const afterEventId = new URL(request.url).searchParams.get("after_event_id");
		if (afterEventId) return HttpResponse.json({ data: [] });
		return HttpResponse.json({
			data: [
				{
					event_id: "strategy-event-2",
					strategy_id: String(params["id"]),
					target_version: 3,
					event_type: "strategy.activated",
					decision_or_activation_kind: "publish",
					actor: "publisher",
					reason: "review packet accepted",
					occurred_at: "2026-07-30T02:00:00Z",
				},
				{
					event_id: "strategy-event-1",
					strategy_id: String(params["id"]),
					target_version: 3,
					event_type: "strategy.review_decided",
					decision_or_activation_kind: "approve",
					actor: "reviewer",
					reason: "hard gates clear",
					occurred_at: "2026-07-30T01:00:00Z",
				},
			],
		});
	}),
	http.get("/api/v1/strategies/:id/versions/:version/diff", () => HttpResponse.json({ data: mockSpecDiffDto })),
	http.post("/api/v1/strategies/:id/versions/:version/validate", () =>
		HttpResponse.json({ data: mockSpecValidationDto }),
	),
	http.post("/api/v1/strategies/:id/versions/:version/author-preview", async ({ params, request }) => {
		const body = (await request.json()) as {
			readonly expressions?: readonly { readonly derived_id: string; readonly version: number }[];
		};
		const operation = (kind: "draft" | "compile" | "validate" | "diff", subjectId: string, version: string) => ({
			kind,
			subject_id: subjectId,
			subject_version: version,
			valid: true,
			changed: kind === "diff",
			publishable: false as const,
			payload_hash: `mock-${kind}-${subjectId}`,
			payload: { operation: kind, publishable: false },
			lineage: [`author-preview:${kind}:${subjectId}`],
		});
		const strategyId = String(params["id"]);
		const version = String(params["version"]);
		return HttpResponse.json({
			data: {
				strategy_id: strategyId,
				base_version: Number(version),
				valid: true,
				publishable: false as const,
				canonical_hash: "h-author-candidate",
				draft: operation("draft", strategyId, "draft"),
				compile: (body.expressions ?? []).map((expression) =>
					operation("compile", expression.derived_id, String(expression.version)),
				),
				validation: operation("validate", strategyId, version),
				diff: operation("diff", strategyId, version),
				tests: [
					{ name: "canonical_hash_consistent", passed: true, detail: "one detached candidate" },
					{ name: "preview_non_publishable", passed: true, detail: "no mutation authority" },
				],
			},
		});
	}),

	// === T20 治理 mutations（mock 回固定状态；reactivate 回 active pointer）===
	http.post("/api/v1/strategies/:id/versions/:version/submit-review", () =>
		HttpResponse.json({ data: mockVersionStateDto }),
	),
	http.post("/api/v1/strategies/:id/versions/:version/approve", () => HttpResponse.json({ data: mockVersionStateDto })),
	http.post("/api/v1/strategies/:id/versions/:version/reject", () => HttpResponse.json({ data: mockVersionStateDto })),
	http.post("/api/v1/strategies/:id/versions/:version/deprecate", () =>
		HttpResponse.json({ data: mockVersionStateDto }),
	),
	http.post("/api/v1/strategies/:id/versions/:version/reactivate", () =>
		HttpResponse.json({ data: mockActivePointerDto }),
	),
	http.post("/api/v1/strategies/:id/versions/:version/publish", () =>
		HttpResponse.json({ data: mockActivePointerDto }),
	),

	// === 策略版本 Paper 交接（票 775；授权工件与会话身份按请求回执）===
	http.post("/api/v1/strategies/:id/versions/:version/paper-authorizations", async ({ params, request }) => {
		const body = (await request.json()) as { actor: string; account_id: string; session_id: string };
		return HttpResponse.json(
			{
				data: {
					strategy_id: String(params["id"]),
					version: Number(params["version"]),
					authorization_id: `strategy:${String(params["id"])}:v${String(params["version"])}:paper:${body.actor}-hash`,
				},
			},
			{ status: 201 },
		);
	}),
	http.post("/api/v1/strategies/:id/versions/:version/paper-handoffs", async ({ params, request }) => {
		const body = (await request.json()) as { account_id: string; session_id: string; intended_trade_date: string };
		return HttpResponse.json(
			{
				data: {
					status: "created",
					action: "start",
					session: {
						session_id: body.session_id,
						account_id: body.account_id,
						strategy_id: `strategy:${String(params["id"])}:v${String(params["version"])}`,
						trade_date: body.intended_trade_date,
						status: "running",
						revision: 1,
						created_at: "2026-09-02T09:00:00+08:00",
						updated_at: "2026-09-02T09:00:00+08:00",
						pause_reason: null,
					},
				},
			},
			{ status: 201 },
		);
	}),
];
