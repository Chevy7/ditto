import { HttpResponse, http, type RequestHandler } from "msw";
import type { components } from "@/api/generated/schema";
import type { ManualAccountLedger } from "@/features/portfolio/api/manual-accounts";
import { n3abPortfolioHandlers } from "./n3ab";

type PaperAutoFollowResponse = components["schemas"]["PaperAutoFollowResponse"];
type PaperAutoFollowRunResponse = components["schemas"]["PaperAutoFollowRunResponse"];
type ReversalPreviewResponse = components["schemas"]["ReversalPreviewResponse"];
type ManualAttachmentResponse = components["schemas"]["ManualAttachmentResponse"];
type CsvImportResponse = components["schemas"]["CsvImportResponse"];
type TodaySignalsResponse = components["schemas"]["TodaySignalsResponse"];
type PreTrade1RResponse = components["schemas"]["PreTrade1RResponse"];
type SignalVetoResponse = components["schemas"]["SignalVetoResponse"];
type ReviewCockpitResponse = components["schemas"]["ReviewCockpitResponse"];
type ReviewTradesResponse = components["schemas"]["ReviewTradesResponse"];
type ReviewTagStatsResponse = components["schemas"]["ReviewTagStatsResponse"];
type ReviewCalendarResponse = components["schemas"]["ReviewCalendarResponse"];
type IntradayTcaResponse = components["schemas"]["IntradayTcaResponse"];
type PreOpenCheckRequest = components["schemas"]["PreOpenCheckRequest"];
type PreOpenCheckResponse = components["schemas"]["PreOpenCheckResponse"];
type PortfolioRiskOverviewResponse = components["schemas"]["PortfolioRiskOverviewResponse"];

const manualAccountLedger: ManualAccountLedger = {
	account: {
		account_id: "manual-a",
		currency: "CNY",
		kind: "manual",
		name: "我的实盘记录",
		opened_at: "2026-08-01T00:00:00+08:00",
	},
	cash_flow: {
		opening_cash: "100000.00",
		external_inflows: "0",
		external_outflows: "0",
		fees: "0",
		taxes: "0",
		interest: "0",
		dividends: "0",
		trade_net_cash: "-19115.00",
		security_transfer_count: 0,
		corporate_action_count: 0,
		derived_cash_total: "80885.00",
		snapshot_cash_total: "80885.00",
		reconciles: true,
	},
	events: [
		{
			account_id: "manual-a",
			account_kind: "manual",
			actor: "local-user",
			attachment_refs: ["broker-statement-202608"],
			corrects_event_id: null,
			currency: "CNY",
			event_hash: "account-event:sha256:7a4db91c8f2e",
			event_id: "manual-a-opening-cash",
			event_type: "opening_cash",
			flow_position: null,
			external_reference: "broker-20260801",
			fees: "0.00",
			gross_amount: "100000.00",
			idempotency_key: "manual-a:opening-cash:v1",
			instrument_id: null,
			net_cash: "100000.00",
			note: "券商月结单期初余额",
			price: "0.0000",
			quantity: "0",
			recorded_at: "2026-08-01T08:00:00+08:00",
			replacement_event_type: null,
			reverses_event_id: null,
			settlement_date: "2026-08-01",
			source: "manual_entry",
			tax: "0.00",
			trade_date: "2026-08-01",
		},
	],
	ledger_revision: {
		event_count: 1,
		ledger_hash: "account-ledger:sha256:189c7d3e5f284f55",
	},
	snapshot: {
		account_id: "manual-a",
		account_kind: "manual",
		as_of: "2026-08-31",
		cash: { available: "80885.00", frozen: "0.00", settled: "80885.00", total: "80885.00" },
		currency: "CNY",
		event_count: 1,
		ledger_hash: "account-ledger:sha256:189c7d3e5f284f55",
		positions: [
			{
				available_quantity: "100",
				average_cost: "191.1500",
				instrument_id: 42,
				last_price: "191.1500",
				market_value: "19115.00",
				quantity: "100",
				realized_pnl: "0.00",
				total_fees: "5.00",
				unrealized_pnl: "0.00",
			},
		],
		realized_pnl: "0.00",
		total_fees: "5.00",
		total_value: "100000.00",
		unrealized_pnl: "0.00",
		valuation_complete: true,
	},
};

export const portfolioHandlers: RequestHandler[] = [
	http.get("/api/v1/paper/accounts", () => {
		return HttpResponse.json({ data: { accounts: [] } });
	}),

	http.get("/api/v1/paper/accounts/:accountId/auto-follow", ({ params }) => {
		return HttpResponse.json({
			data: {
				account_id: String(params["accountId"]),
				auto_follow: false,
				strategy_id: null,
				price_mode: "next_open",
				slippage_bps: 5,
				updated_at: null,
			} satisfies PaperAutoFollowResponse,
		});
	}),

	http.put("/api/v1/paper/accounts/:accountId/auto-follow", async ({ params, request }) => {
		const body = (await request.json()) as Partial<components["schemas"]["PaperAutoFollowBody"]>;
		return HttpResponse.json({
			data: {
				account_id: String(params["accountId"]),
				auto_follow: Boolean(body.auto_follow),
				strategy_id: body.strategy_id ?? null,
				price_mode: body.price_mode ?? "next_open",
				slippage_bps: body.slippage_bps ?? 5,
				updated_at: "2026-10-15T15:05:00Z",
			} satisfies PaperAutoFollowResponse,
		});
	}),

	http.post("/api/v1/paper/accounts/:accountId/auto-follow/run", ({ params }) => {
		return HttpResponse.json({
			data: {
				account_id: String(params["accountId"]),
				session_id: "paper-session-1",
				strategy_id: "strat-v3-1",
				trade_date: "2026-10-15",
				price_mode: "next_open",
				filled_count: 2,
				deferred_count: 0,
				rejected_count: 0,
				skipped_reason: null,
			} satisfies PaperAutoFollowRunResponse,
		});
	}),

	http.get("/api/v1/manual/accounts", () => {
		return HttpResponse.json({
			data: {
				accounts: [
					{
						account_id: manualAccountLedger.account.account_id,
						account_name: manualAccountLedger.account.name,
						kind: "manual",
						currency: manualAccountLedger.account.currency,
						opened_at: manualAccountLedger.account.opened_at,
						event_count: 1,
						latest_trade_date: "2026-08-31",
					},
				],
			},
		});
	}),

	http.get("/api/v1/manual/accounts/:accountId/ledger", () => {
		return HttpResponse.json({ data: manualAccountLedger });
	}),

	http.post("/api/v1/manual/accounts", () => {
		return HttpResponse.json(
			{ data: { account: manualAccountLedger.account, event: null, status: "created" } },
			{ status: 201 },
		);
	}),

	http.post("/api/v1/manual/accounts/:accountId/events", () => {
		return HttpResponse.json(
			{ data: { account: manualAccountLedger.account, event: manualAccountLedger.events[0], status: "created" } },
			{ status: 201 },
		);
	}),

	http.post("/api/v1/manual/accounts/:accountId/corrections", () => {
		return HttpResponse.json(
			{ data: { account: manualAccountLedger.account, event: manualAccountLedger.events[0], status: "created" } },
			{ status: 201 },
		);
	}),

	http.post("/api/v1/manual/accounts/:accountId/reversals", () => {
		return HttpResponse.json(
			{ data: { account: manualAccountLedger.account, event: manualAccountLedger.events[0], status: "created" } },
			{ status: 201 },
		);
	}),

	http.post("/api/v1/manual/accounts/:accountId/reversals:preview", async ({ params, request }) => {
		const body = (await request.json()) as { reverses_event_id?: string; as_of?: string };
		return HttpResponse.json({
			data: {
				account_id: String(params["accountId"]),
				as_of: body.as_of ?? "2026-08-31",
				reverses_event_id: body.reverses_event_id ?? "manual-a-opening-cash",
				can_reverse: true,
				reason: null,
				before_cash_available: "80885.00",
				after_cash_available: "100000.00",
				cash_delta: "19115.00",
				position_deltas: [
					{
						instrument_id: 42,
						before_quantity: "100",
						after_quantity: "0",
						delta_quantity: "-100",
					},
				],
			} satisfies ReversalPreviewResponse,
		});
	}),

	http.post("/api/v1/manual/accounts/:accountId/attachments", ({ params }) => {
		return HttpResponse.json(
			{
				data: {
					account_id: String(params["accountId"]),
					relative_path: "manual-att/20261015-abc123.png",
					extension: ".png",
					size_bytes: 2048,
					sha256: "a".repeat(64),
					created_at: "2026-10-15T15:00:00Z",
				} satisfies ManualAttachmentResponse,
			},
			{ status: 201 },
		);
	}),

	http.post("/api/v1/manual/accounts/:accountId/import-csv", ({ params }) => {
		return HttpResponse.json(
			{
				data: {
					account_id: String(params["accountId"]),
					imported_count: 1,
					replayed_count: 0,
					failed_count: 0,
					errors: [],
					event_ids: ["manual-csv-evt-1"],
					parser_format_used: "ditto_csv",
					detected_encoding: "utf-8",
					merged_order_groups: 0,
					warnings: [],
				} satisfies CsvImportResponse,
			},
			{ status: 201 },
		);
	}),

	http.get("/api/v1/portfolio/signals/today", () => {
		return HttpResponse.json({
			data: {
				signal_date: "2026-10-15",
				active_strategy_count: 1,
				veto_count: 0,
				signals: [
					{
						signal_id: "sig-20261015-600519",
						strategy_id: "strat-v3-1",
						strategy_name: "核心质量趋势 v3",
						signal_date: "2026-10-15",
						intended_trade_date: "2026-10-16",
						instrument_id: 1000001,
						ts_code: "600519.SH",
						name: "贵州茅台",
						industry: "食品饮料",
						direction: "buy",
						rank: 1,
						score: 0.92,
						target_weight: 0.2,
						paper_current_weight: 0.1,
						manual_current_weight: 0.0,
						weight_delta_vs_manual: 0.2,
						reference_price: 1520.0,
						is_suspended: false,
						is_one_word_limit: false,
						has_recent_unlock_30d: false,
						is_vetoed: false,
						veto_reason_code: null,
					},
				],
			} satisfies TodaySignalsResponse,
		});
	}),

	http.post("/api/v1/portfolio/signals/size-1r", async ({ request }) => {
		const body = (await request.json()) as components["schemas"]["PreTrade1RBody"];
		const isStar = body.instrument_code.startsWith("688");
		const lotStep = isStar ? 200 : 100;
		return HttpResponse.json({
			data: {
				is_star_board: isStar,
				lot_step: lotStep,
				raw_shares: 100,
				suggested_shares: 100,
				risk_budget: "2000.00",
				risk_per_share: "20.0000",
				risk_1r: "2000.00",
				actual_risk_pct: "1.00",
				notional_amount: "152000.00",
				position_weight_pct: "76.00",
				reward_risk_ratio: "2.00",
				capped_by_cash: false,
				capped_by_weight: false,
				instrument_industry: "食品饮料",
				pre_buy_industry_weight_pct: "10.00",
				post_buy_industry_weight_pct: "25.00",
				post_buy_industry_breakdown: [
					{
						industry: "食品饮料",
						pre_buy_value: "20000.00",
						pre_buy_weight_pct: "10.00",
						post_buy_value: "50000.00",
						post_buy_weight_pct: "25.00",
					},
				],
			} satisfies PreTrade1RResponse,
		});
	}),

	http.post("/api/v1/portfolio/signals/veto", async ({ request }) => {
		const body = (await request.json()) as components["schemas"]["RecordSignalVetoBody"];
		return HttpResponse.json(
			{
				data: {
					veto_id: "veto-20261015-1",
					signal_id: body.signal_id,
					strategy_id: body.strategy_id,
					account_id: "manual-a",
					signal_date: body.signal_date,
					instrument_id: body.instrument_id,
					ts_code: body.ts_code,
					direction: body.direction,
					signal_weight: body.signal_weight,
					reference_price: body.reference_price,
					veto_reason_code: body.veto_reason_code,
					veto_tags: body.veto_tags ?? [],
					note: body.note,
					created_at: "2026-10-15T15:10:00Z",
				} satisfies SignalVetoResponse,
			},
			{ status: 201 },
		);
	}),

	http.get("/api/v1/portfolio/signals/vetoes", () => {
		return HttpResponse.json({ data: { vetoes: [] } });
	}),

	http.get("/api/v1/portfolio/review/cockpit", () => {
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
					veto_evaluated_count: 1,
					veto_total_count: 1,
					veto_coverage_ratio: 1,
				},
				alpha_waterfall: {
					model_return: 0.032,
					paper_return: 0.028,
					manual_return: 0.027,
					delta_friction: -0.004,
					delta_timing: -0.003,
					delta_veto: 0.004,
					delta_override_exit: -0.002,
					delta_unexplained_residual: 0,
					discretionary_return: 0.001,
					early_exit_return: -0.002,
					residual_override_return: -0.001,
					total_gap_return: -0.005,
					identity_error: 0,
					steps: [
						{
							step_index: 0,
							step_id: "model",
							step_kind: "anchor",
							label: "Model",
							start_value: 0,
							end_value: 0.032,
							delta_return: 0.032,
							linked_trade_ids: [],
							linked_veto_ids: [],
							detail_note: "模型基准收益",
						},
						{
							step_index: 1,
							step_id: "friction",
							step_kind: "delta",
							label: "执行摩擦",
							start_value: 0.032,
							end_value: 0.028,
							delta_return: -0.004,
							linked_trade_ids: ["trd-1"],
							linked_veto_ids: [],
							detail_note: "实盘滑点与手续费损耗",
						},
						{
							step_index: 2,
							step_id: "paper",
							step_kind: "anchor",
							label: "Paper",
							start_value: 0,
							end_value: 0.028,
							delta_return: 0.028,
							linked_trade_ids: [],
							linked_veto_ids: [],
							detail_note: "Paper 对照收益",
						},
						{
							step_index: 3,
							step_id: "timing",
							step_kind: "delta",
							label: "择时价差",
							start_value: 0.028,
							end_value: 0.025,
							delta_return: -0.003,
							linked_trade_ids: ["trd-1"],
							linked_veto_ids: [],
							detail_note: "午盘追高偏离次日开盘价",
						},
						{
							step_index: 4,
							step_id: "veto",
							step_kind: "delta",
							label: "否决 Alpha",
							start_value: 0.025,
							end_value: 0.029,
							delta_return: 0.004,
							linked_trade_ids: [],
							linked_veto_ids: ["veto-1"],
							detail_note: "回避阻力位假突破",
						},
						{
							step_index: 5,
							step_id: "override_exit",
							step_kind: "delta",
							label: "覆盖与离场",
							start_value: 0.029,
							end_value: 0.027,
							delta_return: -0.002,
							linked_trade_ids: ["trd-1"],
							linked_veto_ids: [],
							detail_note: "提前半仓离场",
						},
						{
							step_index: 6,
							step_id: "unexplained_residual",
							step_kind: "delta",
							label: "未解释残差",
							start_value: 0.027,
							end_value: 0.027,
							delta_return: 0,
							linked_trade_ids: [],
							linked_veto_ids: [],
							detail_note: "残差为 0",
						},
						{
							step_index: 7,
							step_id: "manual",
							step_kind: "anchor",
							label: "Manual",
							start_value: 0,
							end_value: 0.027,
							delta_return: 0.027,
							linked_trade_ids: [],
							linked_veto_ids: [],
							detail_note: "实盘账户收益",
						},
					],
					legs: [
						{
							leg_id: "friction",
							label: "执行摩擦",
							delta_return: -0.004,
							linked_trade_ids: ["trd-1"],
							linked_veto_ids: [],
							detail_note: "实盘滑点与手续费损耗",
						},
						{
							leg_id: "timing",
							label: "择时价差",
							delta_return: -0.003,
							linked_trade_ids: ["trd-1"],
							linked_veto_ids: [],
							detail_note: "午盘追高偏离次日开盘价",
						},
						{
							leg_id: "veto",
							label: "否决 Alpha",
							delta_return: 0.004,
							linked_trade_ids: [],
							linked_veto_ids: ["veto-1"],
							detail_note: "回避阻力位假突破",
						},
						{
							leg_id: "override_exit",
							label: "覆盖与离场",
							delta_return: -0.002,
							linked_trade_ids: ["trd-1"],
							linked_veto_ids: [],
							detail_note: "提前半仓离场",
						},
					],
				},
				brinson: {
					benchmark_index_code: "000300.SH",
					benchmark_caliber: "index_weights",
					benchmark_fallback_reason: null,
					portfolio_return: 0.027,
					benchmark_return: 0.015,
					excess_return: 0.012,
					total_allocation: 0.004,
					total_selection: 0.007,
					total_interaction: 0.001,
					residual_error: 0,
					periods_count: 10,
					buckets: [
						{
							bucket: "食品饮料",
							avg_portfolio_weight: 0.25,
							avg_benchmark_weight: 0.12,
							portfolio_return: 0.04,
							benchmark_return: 0.02,
							allocation_effect: 0.004,
							selection_effect: 0.007,
							interaction_effect: 0.001,
							total_effect: 0.012,
						},
					],
				},
				top_contributors: [
					{
						instrument_id: 1000001,
						ts_code: "600519.SH",
						name: "贵州茅台",
						industry: "食品饮料",
						pnl_amount: 3200,
						contribution_return: 0.0133,
						contribution_bps: 133,
					},
				],
				segment_returns: [],
				plan_deviations: [
					{
						plan_id: "plan-1",
						observation_date: "2026-10-14",
						instrument_id: 1000001,
						account_id: "manual-a",
						plan_text: "放量突破 1520 回踩确认买入",
						matched_event_ids: ["evt-1"],
						status: "confirmed_deviation",
						status_note: "未等待回踩直接追高买入",
					},
				],
				trade_count: 1,
				r_sample_count: 1,
			} satisfies ReviewCockpitResponse,
		});
	}),

	http.get("/api/v1/portfolio/review/trades", () => {
		return HttpResponse.json({
			data: {
				account_id: "manual-a",
				start_date: "2026-10-01",
				end_date: "2026-10-15",
				trades: [
					{
						trade_id: "trd-1",
						instrument_id: 1000001,
						ts_code: "600519.SH",
						name: "贵州茅台",
						entry_date: "2026-10-08",
						exit_date: "2026-10-14",
						entry_price: 1500,
						exit_price: 1532,
						quantity: 100,
						is_closed: true,
						net_pnl: 3200,
						return_pct: 0.0213,
						mae_pct: -0.012,
						mae_price: 1482,
						mae_r: -0.9,
						mfe_pct: 0.031,
						mfe_price: 1546.5,
						mfe_r: 2.3,
						planned_stop: 1480,
						planned_target: 1560,
						risk_1r: 2000,
						realized_r: 1.6,
						signal_id: "sig-20261015-600519",
						tags: ["PA_BOS_Retest"],
						attachment_refs: [],
					},
				],
				overlays_by_instrument: [],
			} satisfies ReviewTradesResponse,
		});
	}),

	http.get("/api/v1/portfolio/review/tag-stats", () => {
		return HttpResponse.json({
			data: {
				account_id: "manual-a",
				start_date: "2026-10-01",
				end_date: "2026-10-15",
				rows: [
					{
						tag: "PA_BOS_Retest",
						is_preset: true,
						is_discipline_violation: false,
						trade_count: 1,
						r_sample_count: 1,
						win_count: 1,
						loss_count: 0,
						win_rate: 1.0,
						avg_win_pnl: 3200,
						avg_loss_pnl: 0,
						payoff_ratio: null,
						expectancy_r: 1.6,
						avg_mae_r: -0.9,
						avg_mfe_r: 2.3,
						total_net_pnl: 3200,
					},
				],
			} satisfies ReviewTagStatsResponse,
		});
	}),

	http.get("/api/v1/portfolio/review/calendar", () => {
		return HttpResponse.json({
			data: {
				account_id: "manual-a",
				year: 2026,
				month: 10,
				days: [
					{
						trade_date: "2026-10-14",
						total_pnl: 3200,
						realized_pnl: 3200,
						fill_count: 1,
						plan_count: 1,
						has_review_note: true,
						structure_tag_count: 1,
						discipline_violation_count: 0,
						tags: ["PA_BOS_Retest"],
					},
				],
			} satisfies ReviewCalendarResponse,
		});
	}),

	http.get("/api/v1/portfolio/risk/overview", () => {
		return HttpResponse.json({
			data: {
				as_of_date: "2026-10-15",
				account_id: "manual-a",
				account_state: "ready",
				total_equity: 248_000,
				cash_weight_pct: 18.5,
				position_count: 4,
				top1_weight_pct: 28.0,
				top3_weight_pct: 68.0,
				top5_weight_pct: 81.5,
				hhi: 0.22,
				var_95_daily_pct: 1.85,
				annualized_volatility_pct: 17.4,
				max_drawdown_pct: -6.4,
				realized_account_max_drawdown: -4.2,
				realized_account_observation_days: 60,
				current_holdings_simulated_120d_risk: {
					label: "120d_current_holdings_simulation",
					window_days: 120,
					sample_days: 120,
					max_drawdown_pct: -6.4,
					annualized_volatility_pct: 17.4,
					var_95_daily_pct: 1.85,
				},
				industry_exposures: [
					{ label: "食品饮料", market_value: 69_440, weight_pct: 28.0, position_count: 1 },
					{ label: "电子", market_value: 59_520, weight_pct: 24.0, position_count: 1 },
				],
				market_cap_exposures: [
					{ label: "大盘 (>500亿)", market_value: 153_760, weight_pct: 62.0, position_count: 2 },
					{ label: "中盘 (100-500亿)", market_value: 48_360, weight_pct: 19.5, position_count: 2 },
				],
				factor_health: [
					{
						strategy_id: "strat-v3-1",
						factor_name: "20日动量",
						as_of_date: "2026-10-15",
						rolling_ic_20d: 0.055,
						rolling_ic_60d: 0.048,
						rolling_ic_252d: 0.041,
						icir_60d: 1.32,
						decay_ratio_60d_vs_252d: 1.17,
						sample_count: 252,
						valid_days: 252,
						target_window_days: 252,
						status: "healthy",
						evaluation_status: "healthy",
					},
					{
						strategy_id: "strat-v3-1",
						factor_name: "5日反转",
						as_of_date: "2026-10-15",
						rolling_ic_20d: -0.012,
						rolling_ic_60d: 0.011,
						rolling_ic_252d: 0.025,
						icir_60d: 0.28,
						decay_ratio_60d_vs_252d: 0.44,
						sample_count: 252,
						valid_days: 252,
						target_window_days: 252,
						status: "degrading",
						evaluation_status: "warning",
					},
				],
				scenario_var_status: "uncomputed",
			} satisfies PortfolioRiskOverviewResponse,
		});
	}),

	http.get("/api/v1/portfolio/review/intraday-tca", ({ request }) => {
		const url = new URL(request.url);
		const accountId = url.searchParams.get("account_id") ?? "manual-a";
		const startDate = url.searchParams.get("start_date") ?? "2026-10-01";
		const endDate = url.searchParams.get("end_date") ?? "2026-10-16";
		const asOfDate = url.searchParams.get("as_of_date");
		return HttpResponse.json({
			data: {
				account_id: accountId,
				start_date: startDate,
				end_date: endDate,
				as_of_date: asOfDate,
				freshness_semantics: "intraday_cached_non_pit",
				generated_at: "2026-10-16T15:10:00+08:00",
				degraded_trade_count: 0,
				total_trades: 14,
				with_executed_at_count: 11,
				missing_executed_at_count: 3,
				executed_at_coverage_ratio: 11 / 14,
				vwap_sample_count: 14,
				insufficient_sample_warning: true,
				insufficient_sample_message: "样本不足（N=14 < 20），统计置信度受限，仅供个案复核",
				equal_weighted_vs_vwap_bps: 14.2,
				equal_weighted_net_excess_bps: 8.6,
				equal_weighted_vs_vwap_ci95: {
					point_estimate: 14.2,
					lower: -3.5,
					upper: 31.8,
					sample_size: 14,
					bootstrap_iters: 1000,
					seed: 42,
				},
				value_weighted_vs_vwap_bps: 18.5,
				value_weighted_net_excess_bps: 12.9,
				value_weighted_vs_vwap_ci95: {
					point_estimate: 18.5,
					lower: 1.2,
					upper: 36.4,
					sample_size: 14,
					bootstrap_iters: 1000,
					seed: 42,
				},
				median_timing_vs_vwap_bps: 12.0,
				avg_overnight_gap_bps: -22.4,
				avg_timing_vs_open_bps: 9.8,
				avg_t0_lockin_mae_pct: -0.0115,
				avg_t0_lockin_mae_r: -0.24,
				avg_t0_lockin_mfe_pct: 0.0192,
				avg_t0_lockin_mfe_r: 0.41,
				t0_lockin_sample_count: 11,
				total_price_diff_cny: 1_240.0,
				total_fees_cny: 310.0,
				total_net_excess_cny: 930.0,
				orthogonality_note:
					"日内 TCA（相对当日真实逐笔 VWAP）与四腿执行 Alpha 瀑布（相对信号基准开盘价）属于两个正交观测视角，不可直接相加。",
				time_buckets: [
					{
						bucket_key: "open_30m",
						label: "开盘 09:30–10:00",
						trade_count: 4,
						equal_weighted_vs_vwap_bps: -8.5,
						value_weighted_vs_vwap_bps: -5.2,
						vs_vwap_ci95: {
							point_estimate: -8.5,
							lower: -26.0,
							upper: 9.4,
							sample_size: 4,
							bootstrap_iters: 1000,
							seed: 42,
						},
						win_rate: 0.5,
						expectancy_r: 0.15,
						avg_t0_lockin_mae_r: -0.35,
						insufficient_sample_warning: true,
					},
					{
						bucket_key: "morning_mid",
						label: "早盘 10:00–11:30",
						trade_count: 3,
						equal_weighted_vs_vwap_bps: 22.4,
						value_weighted_vs_vwap_bps: 25.1,
						vs_vwap_ci95: {
							point_estimate: 22.4,
							lower: 4.1,
							upper: 40.5,
							sample_size: 3,
							bootstrap_iters: 1000,
							seed: 42,
						},
						win_rate: 0.67,
						expectancy_r: 0.48,
						avg_t0_lockin_mae_r: -0.18,
						insufficient_sample_warning: true,
					},
					{
						bucket_key: "afternoon_open",
						label: "午后 13:00–14:00",
						trade_count: 2,
						equal_weighted_vs_vwap_bps: 16.0,
						value_weighted_vs_vwap_bps: 18.2,
						vs_vwap_ci95: null,
						win_rate: 0.5,
						expectancy_r: 0.22,
						avg_t0_lockin_mae_r: -0.2,
						insufficient_sample_warning: true,
					},
					{
						bucket_key: "tail_30m",
						label: "尾盘 14:00–14:57",
						trade_count: 2,
						equal_weighted_vs_vwap_bps: 31.2,
						value_weighted_vs_vwap_bps: 34.0,
						vs_vwap_ci95: null,
						win_rate: 1.0,
						expectancy_r: 0.62,
						avg_t0_lockin_mae_r: -0.08,
						insufficient_sample_warning: true,
					},
					{
						bucket_key: "closing_auction",
						label: "收盘竞价 14:57–15:00",
						trade_count: 0,
						equal_weighted_vs_vwap_bps: null,
						value_weighted_vs_vwap_bps: null,
						vs_vwap_ci95: null,
						win_rate: null,
						expectancy_r: null,
						avg_t0_lockin_mae_r: null,
						insufficient_sample_warning: true,
					},
				],
				trades: [
					{
						trade_id: "trade-600519-1",
						instrument_id: 1,
						ts_code: "600519.SH",
						name: "贵州茅台",
						side: "buy",
						trade_date: "2026-10-14",
						executed_at: "10:15:20",
						has_exact_timestamp: true,
						session_bucket: "morning_mid",
						quantity: 100,
						fill_price: 1510.0,
						notional_cny: 151_000.0,
						prev_close: 1502.0,
						open_price: 1508.0,
						day_vwap: 1514.5,
						vwap_caliber: "tick_exact",
						overnight_gap_bps: -39.9,
						timing_vs_open_bps: -13.3,
						timing_vs_vwap_bps: 29.7,
						price_diff_cny: 450.0,
						price_diff_bps: 29.7,
						fees_cny: 45.3,
						fees_bps: 3.0,
						net_excess_cny: 404.7,
						net_excess_bps: 26.7,
						t0_lockin_mae_pct: -0.0082,
						t0_lockin_mae_r: -0.18,
						t0_lockin_mfe_pct: 0.0215,
						t0_lockin_mfe_r: 0.45,
						fill_day_range_pct: 0.34,
						fill_va_position: "inside_va",
					},
				],
			} satisfies IntradayTcaResponse,
		});
	}),

	http.post("/api/v1/portfolio/signals/pre-open-check", async ({ request }) => {
		const body = (await request.json()) as PreOpenCheckRequest;
		const items = body.items.map((item, idx) => {
			const verdict: components["schemas"]["PrecheckVerdictLiteral"] =
				idx === 0
					? "executable"
					: idx === 1
						? "chase_warning"
						: idx === 2
							? "tight_liquidity"
							: "halted_or_limit_blocked";
			return {
				instrument_id: item.instrument_id,
				ts_code: item.instrument_id === 1 ? "600519.SH" : `000${String(item.instrument_id).padStart(3, "0")}.SZ`,
				name: item.instrument_id === 1 ? "贵州茅台" : `信号标的 ${item.instrument_id}`,
				side: item.side,
				verdict,
				reasons:
					verdict === "executable"
						? ["竞价温和平稳，5 档流动性充足"]
						: verdict === "chase_warning"
							? ["Gap_ATR = 1.72 > 1.50，存在开盘追高风险"]
							: verdict === "tight_liquidity"
								? ["计划金额占同侧 5 档深度 31.5% > 25%，建议限价拆单"]
								: ["触发临时停牌 / 一字板拦截"],
				pre_close: 95.0,
				open_price: verdict === "chase_warning" ? 99.6 : 95.4,
				last_price: verdict === "chase_warning" ? 99.6 : 95.4,
				gap_pct: verdict === "chase_warning" ? 4.84 : 0.42,
				atr_20: 2.68,
				gap_atr: verdict === "chase_warning" ? 1.72 : 0.15,
				auction_vol_ratio: verdict === "chase_warning" ? 2.85 : 1.12,
				adv_20_shares: 1_200_000,
				auction_trend_0920_0925: verdict === "chase_warning" ? ("rising" as const) : ("flat" as const),
				auction_price_change_0920_0925_pct: verdict === "chase_warning" ? 1.45 : 0.08,
				auction_unmatched_bias: verdict === "chase_warning" ? ("buy_imbalance" as const) : ("balanced" as const),
				spread_bps: verdict === "tight_liquidity" ? 36.2 : 8.4,
				obi_5: 0.24,
				bid_depth_5_cny: 1_250_000,
				ask_depth_5_cny: verdict === "tight_liquidity" ? 120_000 : 1_180_000,
				same_side_depth_5_cny: verdict === "tight_liquidity" ? 120_000 : 1_180_000,
				planned_order_cny: item.planned_order_cny ?? null,
				order_to_depth_ratio:
					verdict === "tight_liquidity"
						? 0.315
						: item.planned_order_cny
							? Number((item.planned_order_cny / 1_180_000).toFixed(4))
							: 0.03,
				is_suspended: verdict === "halted_or_limit_blocked",
				is_st: false,
				is_one_word_limit: false,
				is_limit_up_blocked: false,
				is_limit_down_blocked: false,
			};
		});
		return HttpResponse.json({
			data: {
				as_of_date: body.as_of_date,
				account_id: body.account_id ?? null,
				freshness_semantics: "intraday_live_ephemeral",
				market_session: body.clock_mode === "historical" ? "HISTORICAL" : "PRE_OPEN",
				short_circuited: body.clock_mode === "historical",
				short_circuit_reason: body.clock_mode === "historical" ? "historical_clock_mode" : null,
				fetched_at: `${body.as_of_date}T09:24:15+08:00`,
				degraded_reason: null,
				executable_count: items.filter((i) => i.verdict === "executable").length,
				chase_warning_count: items.filter((i) => i.verdict === "chase_warning").length,
				tight_liquidity_count: items.filter((i) => i.verdict === "tight_liquidity").length,
				blocked_count: items.filter((i) => i.verdict === "halted_or_limit_blocked").length,
				items,
			} satisfies PreOpenCheckResponse,
		});
	}),
	...n3abPortfolioHandlers,

	// Stage N3C Anti-Peeking Blind Replay handlers
	...(() => {
		type Bar = components["schemas"]["BlindReplayBarResponse"];
		type SessionState = {
			session_id: string;
			account_id: string;
			trade_ref: string;
			instrument_id: number;
			entry_bar_index: number;
			bars: Bar[];
			current_step: number;
			replay_seen_watermark: number;
			attempt_number: number;
			step_drafts: Record<string, Record<string, unknown>>;
			is_locked: boolean;
			judgment_caliber: components["schemas"]["BlindReplayCaliberLiteral"] | null;
			locked_decision: components["schemas"]["BlindReplayLockedDecisionResponse"] | null;
			created_at: string;
			updated_at: string;
		};

		const defaultBars: Bar[] = [
			{ bar_index: 0, timestamp: "2026-09-18 09:35", open: 95.0, high: 95.6, low: 94.8, close: 95.4, volume: 1200 },
			{ bar_index: 1, timestamp: "2026-09-18 09:40", open: 95.4, high: 95.9, low: 95.1, close: 95.7, volume: 1450 },
			{ bar_index: 2, timestamp: "2026-09-18 09:45", open: 95.7, high: 96.2, low: 95.5, close: 96.0, volume: 1600 },
			{ bar_index: 3, timestamp: "2026-09-18 09:50", open: 96.0, high: 96.1, low: 95.2, close: 95.3, volume: 2100 },
			{ bar_index: 4, timestamp: "2026-09-18 09:55", open: 95.3, high: 95.5, low: 94.6, close: 94.8, volume: 1950 },
			{ bar_index: 5, timestamp: "2026-09-18 10:00", open: 94.8, high: 95.0, low: 94.2, close: 94.4, volume: 2300 },
		];

		const sessions = new Map<string, SessionState>();

		function serialize(s: SessionState): components["schemas"]["BlindReplaySessionDetailResponse"] {
			const previewCaliber: components["schemas"]["BlindReplayCaliberLiteral"] =
				s.attempt_number > 1
					? "retry_practice"
					: s.current_step < s.replay_seen_watermark
						? "rewind_review"
						: "first_observation";
			const visibleBars = s.bars.filter((b) => b.bar_index <= s.current_step);
			const decisionBar = s.locked_decision ? s.bars[s.locked_decision.decision_step] : null;
			const finalBar = s.bars.at(-1) ?? null;
			const futureBars = s.locked_decision ? s.bars.filter((b) => b.bar_index > s.locked_decision!.decision_step) : [];
			const subReturnPct =
				decisionBar && finalBar
					? Number((((finalBar.close - decisionBar.close) / decisionBar.close) * 100).toFixed(2))
					: 0;
			const mult = s.locked_decision?.action === "exit_all" ? 0 : s.locked_decision?.action === "trim_half" ? 0.5 : 1;
			return {
				session_id: s.session_id,
				account_id: s.account_id,
				trade_ref: s.trade_ref,
				instrument_id: s.instrument_id,
				entry_bar_index: s.entry_bar_index,
				step_drafts: s.step_drafts,
				judgment_caliber: s.judgment_caliber,
				step_view: {
					current_step: s.current_step,
					total_bars: s.bars.length,
					replay_seen_watermark: s.replay_seen_watermark,
					attempt_number: s.attempt_number,
					preview_caliber: previewCaliber,
					visible_bars: visibleBars,
					is_locked: s.is_locked,
					locked_decision: s.locked_decision,
					revealed_outcome:
						s.is_locked && s.locked_decision && decisionBar && finalBar
							? {
									decision_step: s.locked_decision.decision_step,
									decision_price: decisionBar.close,
									final_price: finalBar.close,
									max_favorable_price: Math.max(...[decisionBar, ...futureBars].map((b) => b.high)),
									max_adverse_price: Math.min(...[decisionBar, ...futureBars].map((b) => b.low)),
									subsequent_return_pct: subReturnPct,
									action_return_pct: Number((subReturnPct * mult).toFixed(2)),
									future_bars: futureBars,
								}
							: null,
				},
				created_at: s.created_at,
				updated_at: s.updated_at,
			};
		}

		return [
			http.get("/api/v1/portfolio/review/blind-replay/sessions", () =>
				HttpResponse.json({
					data: {
						sessions: [...sessions.values()].map((s) => ({
							session_id: s.session_id,
							account_id: s.account_id,
							trade_ref: s.trade_ref,
							instrument_id: s.instrument_id,
							entry_bar_index: s.entry_bar_index,
							replay_seen_watermark: s.replay_seen_watermark,
							attempt_number: s.attempt_number,
							is_locked: s.is_locked,
							judgment_caliber: s.judgment_caliber,
							created_at: s.created_at,
							updated_at: s.updated_at,
						})),
					},
				}),
			),
			http.post("/api/v1/portfolio/review/blind-replay/sessions", async ({ request }) => {
				const body = (await request.json()) as components["schemas"]["CreateBlindReplaySessionBody"];
				const now = new Date().toISOString();
				const bars: Bar[] = body.bars?.length ? body.bars.map((b) => ({ ...b, volume: b.volume ?? 0 })) : defaultBars;
				const entryIdx = Math.min(body.entry_bar_index ?? 2, bars.length - 1);
				const session: SessionState = {
					session_id: body.session_id ?? `br-${Date.now().toString(36)}`,
					account_id: body.account_id,
					trade_ref: body.trade_ref,
					instrument_id: body.instrument_id,
					entry_bar_index: entryIdx,
					bars,
					current_step: entryIdx,
					replay_seen_watermark: entryIdx,
					attempt_number: 1,
					step_drafts: {},
					is_locked: false,
					judgment_caliber: null,
					locked_decision: null,
					created_at: now,
					updated_at: now,
				};
				sessions.set(session.session_id, session);
				return HttpResponse.json({ data: serialize(session) }, { status: 201 });
			}),
			http.post("/api/v1/portfolio/review/blind-replay/sessions/:sessionId/step", async ({ params, request }) => {
				const s = sessions.get(String(params["sessionId"]));
				if (!s) return HttpResponse.json({ detail: "session not found", error_code: "NOT_FOUND" }, { status: 404 });
				const body = (await request.json()) as components["schemas"]["StepBlindReplayBody"];
				if (body.draft_action || body.draft_note !== undefined) {
					s.step_drafts[String(s.current_step)] = {
						...(body.draft_action ? { action: body.draft_action } : {}),
						...(body.draft_note !== undefined ? { note: body.draft_note } : {}),
					};
				}
				const nextStep = Math.max(0, Math.min(s.bars.length - 1, body.requested_step));
				s.current_step = nextStep;
				s.replay_seen_watermark = Math.max(s.replay_seen_watermark, nextStep);
				s.updated_at = new Date().toISOString();
				return HttpResponse.json({ data: serialize(s) });
			}),
			http.post("/api/v1/portfolio/review/blind-replay/sessions/:sessionId/lock", async ({ params, request }) => {
				const s = sessions.get(String(params["sessionId"]));
				if (!s) return HttpResponse.json({ detail: "session not found", error_code: "NOT_FOUND" }, { status: 404 });
				const body = (await request.json()) as components["schemas"]["LockBlindReplayBody"];
				s.is_locked = true;
				s.judgment_caliber =
					s.attempt_number > 1
						? "retry_practice"
						: body.decision_step < s.replay_seen_watermark
							? "rewind_review"
							: "first_observation";
				s.locked_decision = {
					decision_step: body.decision_step,
					action: body.action,
					rationale: body.rationale ?? "",
					locked_at: new Date().toISOString(),
				};
				s.updated_at = new Date().toISOString();
				return HttpResponse.json({ data: serialize(s) });
			}),
			http.post("/api/v1/portfolio/review/blind-replay/sessions/:sessionId/retry", ({ params }) => {
				const s = sessions.get(String(params["sessionId"]));
				if (!s) return HttpResponse.json({ detail: "session not found", error_code: "NOT_FOUND" }, { status: 404 });
				s.attempt_number += 1;
				s.is_locked = false;
				s.locked_decision = null;
				s.current_step = s.entry_bar_index;
				s.replay_seen_watermark = s.bars.length - 1;
				s.judgment_caliber = "retry_practice";
				s.updated_at = new Date().toISOString();
				return HttpResponse.json({ data: serialize(s) });
			}),
		];
	})(),
];
