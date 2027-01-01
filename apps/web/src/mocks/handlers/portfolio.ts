import { HttpResponse, http, type RequestHandler } from "msw";
import type { components } from "@/api/generated/schema";
import type { ManualAccountLedger } from "@/features/portfolio/api/manual-accounts";
import { n3abPortfolioHandlers } from "./workbench-fixtures";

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
type PortfolioRiskScenarioRecomputeRequest = components["schemas"]["PortfolioRiskScenarioRecomputeRequest"];
type PortfolioRiskScenarioRecomputeResponse = components["schemas"]["PortfolioRiskScenarioRecomputeResponse"];
type LiveBacktestDriftResponse = components["schemas"]["LiveBacktestDriftResponse"];
type ReviewMarkdownExportResponse = components["schemas"]["ReviewMarkdownExportResponse"];
type PreviewStatementImportRequest = components["schemas"]["PreviewStatementImportRequest"];
type StatementImportPreviewResponse = components["schemas"]["StatementImportPreviewResponse"];
type ImportManualCsvRequest = components["schemas"]["ImportManualCsvRequest"];

const CONSOLIDATED_MANUAL_ID = "ALL_MANUAL";

function consolidatedReadOnlyError() {
	return HttpResponse.json(
		{
			detail: "ALL_MANUAL is a virtual consolidated read-only view and cannot be mutated",
			error_code: "CONSOLIDATED_ACCOUNT_READ_ONLY",
		},
		{ status: 422 },
	);
}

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

const consolidatedManualLedger: ManualAccountLedger = {
	account: {
		account_id: CONSOLIDATED_MANUAL_ID,
		currency: "CNY",
		kind: "manual",
		name: "全部实盘合并 (ALL_MANUAL)",
		opened_at: "2026-08-01T00:00:00+08:00",
	},
	cash_flow: {
		opening_cash: "280000.00",
		external_inflows: "20000.00",
		external_outflows: "0.00",
		fees: "0.00",
		taxes: "0.00",
		interest: "0.00",
		dividends: "0.00",
		trade_net_cash: "-128960.00",
		security_transfer_count: 0,
		corporate_action_count: 0,
		derived_cash_total: "171040.00",
		snapshot_cash_total: "171040.00",
		reconciles: true,
	},
	events: [
		manualAccountLedger.events[0]!,
		{
			...manualAccountLedger.events[0]!,
			account_id: "manual-b",
			event_id: "manual-b-opening-cash",
			event_hash: "account-event:sha256:9b2ec104a7d1",
			idempotency_key: "manual-b:opening-cash:v1",
			gross_amount: "180000.00",
			net_cash: "180000.00",
			note: "副实盘账户期初余额",
		},
	],
	ledger_revision: {
		event_count: 2,
		ledger_hash: "account-ledger:sha256:allmanual00000002",
	},
	snapshot: {
		account_id: CONSOLIDATED_MANUAL_ID,
		account_kind: "manual",
		as_of: "2026-08-31",
		cash: { available: "171040.00", frozen: "0.00", settled: "171040.00", total: "171040.00" },
		currency: "CNY",
		event_count: 2,
		ledger_hash: "account-ledger:sha256:allmanual00000002",
		positions: [
			{
				available_quantity: "250",
				average_cost: "194.2000",
				instrument_id: 42,
				last_price: "201.6000",
				market_value: "50400.00",
				quantity: "250",
				realized_pnl: "1200.00",
				total_fees: "15.00",
				unrealized_pnl: "1850.00",
			},
			{
				available_quantity: "1200",
				average_cost: "64.5000",
				instrument_id: 1000002,
				last_price: "67.8000",
				market_value: "81360.00",
				quantity: "1200",
				realized_pnl: "0.00",
				total_fees: "24.00",
				unrealized_pnl: "3960.00",
			},
		],
		realized_pnl: "1200.00",
		total_fees: "39.00",
		total_value: "302800.00",
		unrealized_pnl: "5810.00",
		valuation_complete: true,
	},
};

function reviewScope(request: Request) {
	const params = new URL(request.url).searchParams;
	return {
		account_id: params.get("account_id") ?? "",
		start_date: params.get("start_date") ?? "",
		end_date: params.get("end_date") ?? "",
	};
}

export const portfolioHandlers: RequestHandler[] = [
	http.get("/api/v1/portfolio/paper/accounts", () => {
		return HttpResponse.json({ data: { accounts: [] } });
	}),

	http.get("/api/v1/portfolio/paper/accounts/:accountId/auto-follow", ({ params }) => {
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

	http.put<{ accountId: string }, components["schemas"]["PaperAutoFollowRequest"]>(
		"/api/v1/portfolio/paper/accounts/:accountId/auto-follow",
		async ({ params, request }) => {
			const body = await request.json();
			const portfolio = body.strategy_portfolio_id ?? null;
			return HttpResponse.json({
				data: {
					account_id: String(params["accountId"]),
					auto_follow: body.auto_follow,
					strategy_id: portfolio ? `portfolio:${portfolio}` : (body.strategy_id ?? null),
					strategy_portfolio_id: portfolio,
					price_mode: body.price_mode ?? "next_open",
					slippage_bps: body.slippage_bps ?? 2,
					updated_at: "2026-10-15T15:05:00Z",
				} satisfies PaperAutoFollowResponse,
			});
		},
	),

	http.post("/api/v1/portfolio/paper/accounts/:accountId/auto-follow/run", ({ params }) => {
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

	http.get("/api/v1/portfolio/accounts", ({ request }) => {
		const includeConsolidated = new URL(request.url).searchParams.get("include_consolidated") === "true";
		const baseAccounts = [
			{
				account_id: manualAccountLedger.account.account_id,
				account_name: manualAccountLedger.account.name,
				kind: "manual",
				currency: manualAccountLedger.account.currency,
				opened_at: manualAccountLedger.account.opened_at,
				event_count: 1,
				latest_trade_date: "2026-08-31",
			},
		];
		return HttpResponse.json({
			data: {
				accounts: includeConsolidated
					? [
							{
								account_id: CONSOLIDATED_MANUAL_ID,
								account_name: "全部实盘合并 (ALL_MANUAL)",
								kind: "manual",
								currency: "CNY",
								opened_at: manualAccountLedger.account.opened_at,
								event_count: 2,
								latest_trade_date: "2026-08-31",
							},
							...baseAccounts,
						]
					: baseAccounts,
			},
		});
	}),

	http.get("/api/v1/portfolio/accounts/:accountId/ledger", ({ params, request }) => {
		const accountId = String(params["accountId"]);
		const consolidated =
			accountId === CONSOLIDATED_MANUAL_ID || new URL(request.url).searchParams.get("consolidated_manual") === "true";
		return HttpResponse.json({ data: consolidated ? consolidatedManualLedger : manualAccountLedger });
	}),

	http.post("/api/v1/portfolio/accounts", async ({ request }) => {
		const body = (await request.json().catch(() => ({}))) as { account_id?: string };
		if (body.account_id === CONSOLIDATED_MANUAL_ID) return consolidatedReadOnlyError();
		return HttpResponse.json(
			{ data: { account: manualAccountLedger.account, event: null, status: "created" } },
			{ status: 201 },
		);
	}),

	http.post("/api/v1/portfolio/accounts/:accountId/events", ({ params }) => {
		if (String(params["accountId"]) === CONSOLIDATED_MANUAL_ID) return consolidatedReadOnlyError();
		return HttpResponse.json(
			{ data: { account: manualAccountLedger.account, event: manualAccountLedger.events[0], status: "created" } },
			{ status: 201 },
		);
	}),

	http.post("/api/v1/portfolio/accounts/:accountId/corrections", ({ params }) => {
		if (String(params["accountId"]) === CONSOLIDATED_MANUAL_ID) return consolidatedReadOnlyError();
		return HttpResponse.json(
			{ data: { account: manualAccountLedger.account, event: manualAccountLedger.events[0], status: "created" } },
			{ status: 201 },
		);
	}),

	http.post("/api/v1/portfolio/accounts/:accountId/reversals", ({ params }) => {
		if (String(params["accountId"]) === CONSOLIDATED_MANUAL_ID) return consolidatedReadOnlyError();
		return HttpResponse.json(
			{ data: { account: manualAccountLedger.account, event: manualAccountLedger.events[0], status: "created" } },
			{ status: 201 },
		);
	}),

	http.post("/api/v1/portfolio/accounts/:accountId/reversals/preview", async ({ params, request }) => {
		if (String(params["accountId"]) === CONSOLIDATED_MANUAL_ID) return consolidatedReadOnlyError();
		const body = (await request.json()) as { reverses_event_id?: string; as_of_date?: string };
		return HttpResponse.json({
			data: {
				account_id: String(params["accountId"]),
				as_of: body.as_of_date ?? "2026-08-31",
				reverses_event_id: body.reverses_event_id ?? "manual-a-opening-cash",
				ledger_hash: manualAccountLedger.ledger_revision.ledger_hash,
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

	http.post("/api/v1/portfolio/accounts/:accountId/attachments", ({ params }) => {
		if (String(params["accountId"]) === CONSOLIDATED_MANUAL_ID) return consolidatedReadOnlyError();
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

	http.post("/api/v1/portfolio/accounts/:accountId/statement-imports/preview", async ({ params, request }) => {
		const accountId = String(params["accountId"]);
		if (accountId === CONSOLIDATED_MANUAL_ID) return consolidatedReadOnlyError();
		const body = (await request.json().catch(() => ({}))) as Partial<PreviewStatementImportRequest>;
		const isThs =
			body.parser_format === "tonghuashun" ||
			(body.parser_format !== "ditto_csv" &&
				(Boolean(body.content_base64) ||
					(body.csv_text ?? "").includes("成交日期") ||
					(body.csv_text ?? "").includes("业务名称")));
		const mergeOrders = body.merge_same_order ?? true;
		return HttpResponse.json({
			data: {
				account_id: accountId,
				parser_format_used: isThs ? "tonghuashun" : "ditto_csv",
				broker_template: isThs ? "tonghuashun" : "ditto_csv",
				detected_encoding: body.content_base64 ? "gb18030" : "utf-8",
				delimiter: isThs ? "\t" : ",",
				total_rows: isThs ? 3 : 1,
				merged_order_groups: isThs && mergeOrders ? 1 : 0,
				new_count: isThs ? (mergeOrders ? 1 : 2) : 1,
				duplicate_count: isThs ? 1 : 0,
				conflict_count: 0,
				failed_count: 0,
				ledger_hash: manualAccountLedger.ledger_revision.ledger_hash,
				can_commit: true,
				before_cash_available: "80885.00",
				after_cash_available: isThs ? "75575.00" : "79260.00",
				cash_delta: isThs ? "-5310.00" : "-1625.00",
				warnings: isThs ? ["已识别 1 笔重复业务指纹，确认入账时将幂等跳过"] : [],
				errors: [],
				items: isThs
					? [
							{
								row_numbers: mergeOrders ? [2, 3] : [2],
								event_type: "buy",
								trade_date: "2026-10-14",
								executed_at: "09:35:00",
								instrument_id: 1000001,
								raw_symbol: "600519",
								raw_security_name: "贵州茅台",
								raw_operation: "证券买入",
								quantity: mergeOrders ? "500" : "200",
								price: mergeOrders ? "10.6000" : "10.0000",
								gross_amount: mergeOrders ? "5300.00" : "2000.00",
								fees: mergeOrders ? "10.05" : "5.02",
								tax: "0.00",
								order_id: "HT8801",
								merged_fill_count: mergeOrders ? 2 : 1,
								business_fingerprint: "ths:buy:600519:HT8801:500",
								idempotency_key: "stmt:ths:buy:600519:HT8801:500",
								status: "new",
								warnings: [],
							},
							{
								row_numbers: [4],
								event_type: "dividend",
								trade_date: "2026-10-15",
								executed_at: null,
								instrument_id: 1000001,
								raw_symbol: "600519",
								raw_security_name: "贵州茅台",
								raw_operation: "股息入账",
								quantity: "0",
								price: "0.0000",
								gross_amount: "150.00",
								fees: "0.00",
								tax: "0.00",
								order_id: null,
								merged_fill_count: 1,
								business_fingerprint: "ths:dividend:600519:2026-10-15:150",
								idempotency_key: "stmt:ths:dividend:600519:2026-10-15:150",
								status: "duplicate",
								warnings: ["与账本已有事件指纹一致"],
							},
						]
					: [
							{
								row_numbers: [2],
								event_type: "buy",
								trade_date: "2026-10-14",
								executed_at: null,
								instrument_id: 1000002,
								raw_symbol: null,
								raw_security_name: null,
								raw_operation: "buy",
								quantity: "100",
								price: "16.2000",
								gross_amount: "1620.00",
								fees: "5.00",
								tax: "0.00",
								order_id: null,
								merged_fill_count: 1,
								business_fingerprint: "ditto:buy:1000002:2026-10-14:1620",
								idempotency_key: "stmt:ditto:buy:1000002:2026-10-14:1620",
								status: "new",
								warnings: [],
							},
						],
				ambiguous_count: 0,
			} satisfies StatementImportPreviewResponse,
		});
	}),

	http.post("/api/v1/portfolio/accounts/:accountId/import-csv", async ({ params, request }) => {
		const accountId = String(params["accountId"]);
		if (accountId === CONSOLIDATED_MANUAL_ID) return consolidatedReadOnlyError();
		const body = (await request.json().catch(() => ({}))) as Partial<ImportManualCsvRequest>;
		const isThs =
			body.parser_format === "tonghuashun" ||
			(body.parser_format !== "ditto_csv" &&
				(Boolean(body.content_base64) ||
					(body.csv_text ?? "").includes("成交日期") ||
					(body.csv_text ?? "").includes("业务名称")));
		return HttpResponse.json(
			{
				data: {
					account_id: accountId,
					imported_count: 1,
					replayed_count: isThs ? 1 : 0,
					failed_count: 0,
					errors: [],
					event_ids: ["manual-csv-evt-1"],
					parser_format_used: isThs ? "tonghuashun" : "ditto_csv",
					broker_template: isThs ? "tonghuashun" : "ditto_csv",
					detected_encoding: body.content_base64 ? "gb18030" : "utf-8",
					merged_order_groups: isThs && (body.merge_same_order ?? true) ? 1 : 0,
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
				has_package: true,
				active_strategy_count: 1,
				veto_count: 0,
				data_lineage_summary: {
					aligned_business_date: "2026-10-15",
					max_lake_generation_id: 42,
					referenced_dataset_count: 2,
					authority_tiers: ["statutory_exchange"],
					emergency_provenance_datasets: [],
					emergency_provenance_sources: [],
					degraded_datasets: [],
					has_core_degradation: false,
					macro_carry_forward_days: null,
				},
				strategy_lineage_summaries: [
					{
						strategy_id: "strat-v3-1",
						strategy_name: "核心质量趋势 v3",
						summary: {
							aligned_business_date: "2026-10-15",
							max_lake_generation_id: 42,
							referenced_dataset_count: 2,
							authority_tiers: ["statutory_exchange"],
							emergency_provenance_datasets: [],
							emergency_provenance_sources: [],
							degraded_datasets: [],
							has_core_degradation: false,
							macro_carry_forward_days: null,
						},
					},
				],
				signals: [
					{
						signal_id: "sig-20261015-600519",
						strategy_id: "strat-v3-1",
						strategy_name: "核心质量趋势 v3",
						signal_date: "2026-10-15",
						intended_trade_date: "2026-10-16",
						instrument_id: 1000001,
						ticker: "600519.SH",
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

	http.get("/api/v1/portfolio/accounts/:accountId/performance-summary", ({ params, request }) => {
		const url = new URL(request.url);
		const endDate = url.searchParams.get("end_date") ?? "2026-10-15";
		const startDate = url.searchParams.get("start_date") ?? "2026-09-01";
		const accountId = String(params["accountId"] ?? "manual-main");
		return HttpResponse.json({
			data: {
				account_id: accountId,
				account_kind: accountId.startsWith("paper") ? "paper" : "manual",
				start_date: startDate,
				end_date: endDate,
				twr_rate: 0.0842,
				mwr_xirr_rate: 0.1925,
				conservation: {
					opening_as_of: startDate,
					ending_as_of: endDate,
					opening_equity: "100000.00",
					net_external_inflow: "0.00",
					realized_price_pnl: "4200.00",
					unrealized_pnl_delta: "3620.00",
					pretax_cash_dividends: "1000.00",
					dividend_and_withholding_taxes: "200.00",
					trading_fees_and_charges: "200.00",
					ending_equity: "108420.00",
					expected_ending_equity: "108420.00",
					residual: "0.00",
					is_reconciled: true,
				},
			},
		});
	}),

	http.get("/api/v1/portfolio/accounts/:accountId/pending-corporate-actions", ({ request }) => {
		const url = new URL(request.url);
		const asOfDate = url.searchParams.get("as_of_date") ?? "2026-10-15";
		return HttpResponse.json({
			data: {
				as_of_date: asOfDate,
				items: [],
			},
		});
	}),

	http.get("/api/v1/portfolio/signals/generation-diff", ({ request }) => {
		const url = new URL(request.url);
		const strategyId = url.searchParams.get("strategy_id") ?? "strat-v3-1";
		const signalDate = url.searchParams.get("signal_date") ?? "2026-10-15";
		return HttpResponse.json({
			data: {
				strategy_id: strategyId,
				strategy_name: "核心质量趋势 v3",
				strategy_version: 1,
				original_package_id: "pkg-20261015-strat-v3-1",
				signal_date: signalDate,
				intended_trade_date: "2026-10-16",
				clock_as_of_date: signalDate,
				clock_phase: "POST_CLOSE",
				recompute_semantics_note:
					"同决策时钟最新代际修正重算对照（原快照仅保留信号记录与代际编号，非旧分区原字节重放）",
				original_max_lake_generation_id: 41,
				current_max_lake_generation_id: 42,
				referenced_datasets: ["eq_bar_daily", "eq_valuation_daily"],
				changed_candidate_datasets: [],
				added_items: [],
				removed_items: [],
				reweighted_items: [],
				has_material_diff: false,
				max_abs_weight_delta: 0,
				original_item_count: 1,
				recomputed_item_count: 1,
				data_lineage_summary: {
					aligned_business_date: signalDate,
					max_lake_generation_id: 42,
					referenced_dataset_count: 2,
					authority_tiers: ["statutory_exchange"],
					emergency_provenance_datasets: [],
					emergency_provenance_sources: [],
					degraded_datasets: [],
					has_core_degradation: false,
					macro_carry_forward_days: null,
				},
			},
		});
	}),

	http.post("/api/v1/portfolio/signals/size-1r", async ({ request }) => {
		const body = (await request.json()) as components["schemas"]["PreTrade1RRequest"];
		const isStar = body.ticker.startsWith("688");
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
				actual_risk_rate: "0.010000",
				notional_amount: "152000.00",
				position_weight: "0.760000",
				reward_risk_ratio: "2.00",
				capped_by_cash: false,
				capped_by_weight: false,
				instrument_industry: "食品饮料",
				pre_buy_industry_weight: "0.100000",
				post_buy_industry_weight: "0.250000",
				post_buy_industry_breakdown: [
					{
						industry: "食品饮料",
						pre_buy_value: "20000.00",
						pre_buy_weight: "0.100000",
						post_buy_value: "50000.00",
						post_buy_weight: "0.250000",
					},
				],
				asset_class: "stock",
				min_buy_qty: 100,
				buy_step_qty: 100,
				price_increment: "0.01",
			} satisfies PreTrade1RResponse,
		});
	}),

	http.post("/api/v1/portfolio/signals/veto", async ({ request }) => {
		const body = (await request.json()) as components["schemas"]["RecordSignalVetoRequest"];
		return HttpResponse.json(
			{
				data: {
					veto_id: "veto-20261015-1",
					signal_id: body.signal_id,
					strategy_id: body.strategy_id,
					account_id: "manual-a",
					signal_date: body.signal_date,
					instrument_id: body.instrument_id,
					ticker: body.ticker,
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

	http.get("/api/v1/portfolio/reviews/cockpit", ({ request }) => {
		const scope = reviewScope(request);
		return HttpResponse.json({
			data: {
				...scope,
				account_kind: scope.account_id.startsWith("paper") ? "paper" : "manual",
				cash_identity: {
					opening_equity: 240_000,
					net_external_inflow: 10_000,
					net_pnl_after_fees: -2_000,
					ending_equity: 248_000,
					total_change: 8_000,
					is_zero_change: false,
					reconciles: true,
					cash_reconciled: true,
					opening_valuation_complete: true,
					ending_valuation_complete: true,
					daily_valuation_complete: true,
					missing_quote_instruments: [],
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
					benchmark_code: "000300.SH",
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
						ticker: "600519.SH",
						name: "贵州茅台",
						industry: "食品饮料",
						pnl_amount: 3200,
						contribution_return: 0.0133,
						contribution_bps: 133,
					},
				],
				segment_returns: [],
				style_attribution: {
					portfolio_return: 0.027,
					benchmark_return: 0.015,
					excess_return: 0.012,
					industry_contribution: 0.0038,
					style_total_contribution: 0.0046,
					specific_contribution: 0.0036,
					residual_error: 0,
					periods_count: 10,
					styles: [
						{ style: "Size", avg_active_exposure: -0.45, contribution: 0.0022 },
						{ style: "Beta", avg_active_exposure: 0.12, contribution: 0.0005 },
						{ style: "Momentum", avg_active_exposure: 0.62, contribution: 0.0028 },
						{ style: "Volatility", avg_active_exposure: -0.31, contribution: -0.0006 },
						{ style: "Value", avg_active_exposure: 0.18, contribution: 0.0004 },
						{ style: "Liquidity", avg_active_exposure: -0.25, contribution: -0.0007 },
					],
				},
				plan_deviations: [
					{
						plan_id: "plan-1",
						observation_date: "2026-10-14",
						instrument_id: 1000001,
						account_id: scope.account_id,
						plan_text: "放量突破 1520 回踩确认买入",
						matched_event_ids: ["evt-1"],
						status: "confirmed_deviation",
						status_note: "未等待回踩直接追高买入",
					},
				],
				trade_count: 1,
				r_sample_count: 1,
				mae_mfe_sample_count: 1,
				veto_records: [
					{
						veto_id: "unrelated",
						signal_id: "other",
						ticker: "600000.SH",
						instrument_name: null,
						instrument_id: 6,
						signal_date: "2026-09-15",
						veto_reason_code: "",
						note: "无关记录",
					},
					{
						veto_id: "veto-1",
						signal_id: "sig-1",
						instrument_id: 1,
						ticker: "600519.SH",
						instrument_name: "贵州茅台",
						signal_date: "2026-09-16",
						veto_reason_code: "Minefield_Event",
						note: "等待公告落地",
					},
				],
				cash_reconciled: true,
				opening_valuation_complete: true,
				ending_valuation_complete: true,
				daily_valuation_complete: true,
				missing_quote_instruments: [],
				opening_quote_date: scope.start_date,
				ending_quote_date: scope.end_date,
				required_position_count: 1,
				valued_position_count: 1,
			} satisfies ReviewCockpitResponse,
		});
	}),

	http.get("/api/v1/portfolio/reviews/trades", ({ request }) => {
		const scope = reviewScope(request);
		return HttpResponse.json({
			data: {
				...scope,
				trades: [
					{
						trade_id: "trd-1",
						instrument_id: 1000001,
						ticker: "600519.SH",
						name: "贵州茅台",
						entry_date: "2026-10-08",
						exit_date: "2026-10-14",
						entry_price: 1500,
						exit_price: 1532,
						quantity: 100,
						is_closed: true,
						net_pnl: 3200,
						return_rate: 0.0213,
						mae_rate: -0.012,
						mae_price: 1482,
						mae_r: -0.9,
						mfe_rate: 0.031,
						mfe_price: 1546.5,
						mfe_r: 2.3,
						planned_stop: 1480,
						planned_target: 1560,
						risk_1r: 2000,
						realized_r: 1.6,
						signal_id: "sig-20261015-600519",
						mtm_valuation_complete: true,
						tags: ["PA_BOS_Retest"],
						attachment_refs: [],
						note: "",
					},
				],
				overlays_by_instrument: [],
			} satisfies ReviewTradesResponse,
		});
	}),

	http.get("/api/v1/portfolio/reviews/tag-stats", ({ request }) => {
		return HttpResponse.json({
			data: {
				...reviewScope(request),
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

	http.get("/api/v1/portfolio/reviews/calendar", ({ request }) => {
		const params = new URL(request.url).searchParams;
		const year = Number(params.get("year"));
		const month = Number(params.get("month"));
		return HttpResponse.json({
			data: {
				account_id: params.get("account_id") ?? "",
				year,
				month,
				days:
					year === 2026 && month === 10
						? [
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
							]
						: [],
			} satisfies ReviewCalendarResponse,
		});
	}),

	http.get("/api/v1/portfolio/reviews/live-backtest-drift", ({ request }) => {
		const sp = new URL(request.url).searchParams;
		const paperAccountId = sp.get("paper_account_id") ?? "paper-1";
		const strategyId = sp.get("strategy_id") ?? "strat-v3-1";
		const startDate = sp.get("start_date") ?? "2026-10-01";
		const endDate = sp.get("end_date") ?? "2026-10-15";
		return HttpResponse.json({
			data: {
				paper_account_id: paperAccountId,
				strategy_id: strategyId,
				strategy_version: 3,
				spec_hash: "spec:sha256:9f84b2c10e7a",
				backtest_run_id: sp.get("backtest_run_id") ?? "isolated-track2-run",
				backtest_source: sp.get("backtest_run_id") ? "persisted_run" : "isolated_track2",
				start_date: startDate,
				end_date: endDate,
				initial_nav: 1.0,
				report: {
					aligned_days: 5,
					paper_cumulative_return: 0.028,
					backtest_cumulative_return: 0.034,
					total_cumulative_drift: -0.006,
					data_revision_drift: -0.0015,
					fill_price_spread_drift: -0.0028,
					missed_fill_drift: -0.0014,
					unexplained_residual: -0.0003,
					identity_error: 0,
					dominant_cause: "fill_price_spread",
					daily_points: [
						{
							trade_date: "2026-10-08",
							paper_nav: 1.0,
							backtest_nav: 1.0,
							paper_daily_return: 0,
							backtest_daily_return: 0,
							paper_cumulative_return: 0,
							backtest_cumulative_return: 0,
							daily_drift: 0,
							cumulative_drift: 0,
							data_revision_drift: 0,
							fill_price_spread_drift: 0,
							missed_fill_drift: 0,
							unexplained_residual: 0,
							has_data_revision: false,
							has_fill_spread: false,
							has_missed_fill: false,
						},
						{
							trade_date: "2026-10-09",
							paper_nav: 1.011,
							backtest_nav: 1.014,
							paper_daily_return: 0.011,
							backtest_daily_return: 0.014,
							paper_cumulative_return: 0.011,
							backtest_cumulative_return: 0.014,
							daily_drift: -0.003,
							cumulative_drift: -0.003,
							data_revision_drift: -0.0015,
							fill_price_spread_drift: -0.0015,
							missed_fill_drift: 0,
							unexplained_residual: 0,
							has_data_revision: true,
							has_fill_spread: true,
							has_missed_fill: false,
						},
						{
							trade_date: "2026-10-14",
							paper_nav: 1.028,
							backtest_nav: 1.034,
							paper_daily_return: 0.0168,
							backtest_daily_return: 0.0197,
							paper_cumulative_return: 0.028,
							backtest_cumulative_return: 0.034,
							daily_drift: -0.003,
							cumulative_drift: -0.006,
							data_revision_drift: 0,
							fill_price_spread_drift: -0.0013,
							missed_fill_drift: -0.0014,
							unexplained_residual: -0.0003,
							has_data_revision: false,
							has_fill_spread: true,
							has_missed_fill: true,
						},
					],
					revision_events: [
						{
							drift_id: 101,
							dataset_key: "eq_bar_daily",
							partition_key: "2026",
							business_date_min: "2026-10-08",
							business_date_max: "2026-10-09",
							rows_added: 0,
							rows_modified: 4,
							rows_removed: 0,
							sample_keys: ["600519.SH|2026-10-09"],
							recorded_at: "2026-10-10T18:05:00+08:00",
						},
					],
					trade_mismatches: [
						{
							trade_date: "2026-10-09",
							instrument_id: 1000001,
							ticker: "600519.SH",
							side: "buy",
							cause: "fill_price_spread",
							paper_price: 1512.0,
							backtest_price: 1506.0,
							paper_quantity: 100,
							backtest_quantity: 100,
							spread_bps: 39.8,
							estimated_drift_impact: -0.0028,
							detail_note: "实盘次日开盘成交高于回测基准 39.8 bps",
						},
						{
							trade_date: "2026-10-14",
							instrument_id: 1000002,
							ticker: "000001.SZ",
							side: "buy",
							cause: "missed_fill_halt_limit",
							paper_price: null,
							backtest_price: 11.4,
							paper_quantity: 0,
							backtest_quantity: 1000,
							spread_bps: null,
							estimated_drift_impact: -0.0014,
							detail_note: "一字涨停未成交漏单",
						},
					],
				},
			} satisfies LiveBacktestDriftResponse,
		});
	}),

	http.get("/api/v1/portfolio/reviews/report-markdown", ({ request }) => {
		const sp = new URL(request.url).searchParams;
		const accountId = sp.get("account_id") ?? "manual-a";
		const startDate = sp.get("start_date") ?? "2026-10-01";
		const endDate = sp.get("end_date") ?? "2026-10-15";
		const markdown = [
			`# Ditto 周期复盘报告（${accountId} · ${startDate} ~ ${endDate}）`,
			"",
			"## 0. 周期元数据",
			`- 账户：\`${accountId}\` · 区间：\`${startDate}\` ~ \`${endDate}\``,
			"",
			"## 1. 资金恒等式",
			"- 期初 240,000.00 + 净入金 +10,000.00 + 扣费后损益 -2,000.00 = 期末 248,000.00（对平）",
			"",
			"## 2. 执行 Alpha 8 步归因瀑布",
			"- Model +3.20% → Paper +2.80% → Manual +2.70%（闭合误差 0.00 bps）",
			"",
			"## 3. Brinson 行业/选股归因与 CNE6-Lite 六大风格归因",
			"- 总超额 +1.20% = 行业 +0.38% + 六大风格 +0.46% + 特质选股 +0.36%",
			"",
			"## 4. 日内执行 TCA 时段统计",
			"- 等权相对 VWAP +14.2 bps，额权 +18.5 bps",
			"",
			"## 5. 纪律与结构标签期望",
			"- `PA_BOS_Retest`：1 笔，胜率 100.0%，期望 +1.60R",
			"",
			"## 6. 实盘/Paper vs 回测漂移摘要",
			"- 主导原因：成交价差（-28 bps）",
			"",
			"## 7. 未解复查清单与下周期行动项",
			"- [ ] 核对 600519.SH 未等回踩追高偏差并补充纪律规则",
		].join("\n");
		return HttpResponse.json({
			data: {
				account_id: accountId,
				start_date: startDate,
				end_date: endDate,
				filename: `ditto-periodic-review-${accountId}-${startDate}-${endDate}.md`,
				cash_reconciled: true,
				opening_valuation_complete: true,
				ending_valuation_complete: true,
				daily_valuation_complete: true,
				missing_quote_instruments: [],
				sections_included: [
					"metadata",
					"cash_identity",
					"alpha_waterfall",
					"brinson_and_style",
					"intraday_tca",
					"tag_expectancy",
					"live_backtest_drift",
					"action_checklist",
				],
				markdown,
			} satisfies ReviewMarkdownExportResponse,
		});
	}),

	http.get("/api/v1/portfolio/risk/overview", ({ request }) => {
		const sp = new URL(request.url).searchParams;
		const reqAccountId = sp.get("account_id") ?? "manual-a";
		const consolidated = reqAccountId === CONSOLIDATED_MANUAL_ID || sp.get("consolidated_manual") === "true";
		const asOfDate = sp.get("as_of_date") ?? "2026-10-15";
		return HttpResponse.json({
			data: {
				as_of_date: asOfDate,
				account_id: consolidated ? CONSOLIDATED_MANUAL_ID : reqAccountId,
				phase: sp.get("phase") === "PRE_OPEN" ? "PRE_OPEN" : "POST_CLOSE",
				lake_generation_id: Number(sp.get("lake_generation_id") ?? 10),
				ledger_hash: "account-ledger:sha256:189c7d3e5f284f55",
				account_state: "ready",
				is_valuation_complete: true,
				total_equity: consolidated ? 302_800 : 248_000,
				cash_weight: consolidated ? 0.242 : 0.185,
				position_count: consolidated ? 5 : 4,
				top1_weight: consolidated ? 0.255 : 0.28,
				top3_weight: consolidated ? 0.61 : 0.68,
				top5_weight: consolidated ? 0.758 : 0.815,
				hhi: consolidated ? 0.19 : 0.22,
				var_95_daily_rate: consolidated ? 0.0162 : 0.0185,
				annualized_volatility_rate: consolidated ? 0.158 : 0.174,
				max_drawdown_rate: consolidated ? -0.058 : -0.064,
				realized_account_max_drawdown_rate: consolidated ? -0.039 : -0.042,
				realized_account_observation_days: 60,
				current_holdings_simulated_120d_risk: {
					min_days: 2,
					moments_min_days: 4,
					adjustment_min_days: 20,
					label: "120d_current_holdings_simulation",
					window_days: 120,
					sample_days: 120,
					max_drawdown_rate: consolidated ? -0.058 : -0.064,
					annualized_volatility_rate: consolidated ? 0.158 : 0.174,
					var_95_daily_rate: consolidated ? -0.0162 : -0.0185,
					cvar_95_daily_rate: consolidated ? -0.0241 : -0.0276,
					var_99_daily_rate: consolidated ? -0.0315 : -0.0352,
					cvar_99_daily_rate: consolidated ? -0.0418 : -0.0474,
					cornish_fisher_var_95_rate: consolidated ? -0.0228 : -0.0258,
					return_skewness: -0.92,
					return_excess_kurtosis: 3.45,
					daily_return_rates: [
						-0.031, -0.024, -0.018, -0.014, -0.011, -0.008, -0.005, -0.003, -0.002, 0.0, 0.001, 0.002, 0.003, 0.004,
						0.006, 0.007, 0.009, 0.011, 0.014, 0.017, 0.021, -0.006, 0.005, 0.003,
					],
				},
				correlation_matrix_120d: {
					min_overlap_days: 5,
					overlap_days: [
						[118, 118, 118],
						[118, 118, 118],
						[118, 118, 118],
					],
					window_days: 120,
					sample_days: 118,
					instrument_ids: [1000001, 1000002, 1000003],
					symbols: ["600519.SH", "000858.SZ", "300750.SZ"],
					names: ["贵州茅台", "五粮液", "宁德时代"],
					matrix: [
						[1.0, 0.84, 0.28],
						[0.84, 1.0, 0.31],
						[0.28, 0.31, 1.0],
					],
					top_pairs: [
						{
							instrument_id_a: 1000001,
							symbol_a: "600519.SH",
							name_a: "贵州茅台",
							instrument_id_b: 1000002,
							symbol_b: "000858.SZ",
							name_b: "五粮液",
							correlation: 0.84,
							overlap_days: 118,
						},
						{
							instrument_id_a: 1000002,
							symbol_a: "000858.SZ",
							name_a: "五粮液",
							instrument_id_b: 1000003,
							symbol_b: "300750.SZ",
							name_b: "宁德时代",
							correlation: 0.31,
							overlap_days: 118,
						},
						{
							instrument_id_a: 1000001,
							symbol_a: "600519.SH",
							name_a: "贵州茅台",
							instrument_id_b: 1000003,
							symbol_b: "300750.SZ",
							name_b: "宁德时代",
							correlation: 0.28,
							overlap_days: 118,
						},
					],
				},
				liquidity_days_to_liquidate: {
					adv_window_days: 20,
					participation_rate: 0.1,
					portfolio_max_days: 6.4,
					portfolio_weighted_avg_days: 1.85,
					by_industry: [
						{
							industry: "食品饮料",
							position_count: 2,
							total_position_value: 112_000,
							weighted_avg_days: 0.45,
							max_days: 0.6,
						},
						{
							industry: "电子",
							position_count: 1,
							total_position_value: 59_520,
							weighted_avg_days: 6.4,
							max_days: 6.4,
						},
					],
					holdings: [
						{
							instrument_id: 1000001,
							symbol: "600519.SH",
							name: "贵州茅台",
							industry: "食品饮料",
							position_value: 69_440,
							adv_sample_days: 20,
							adv_20_cny: 3_200_000_000,
							days_to_liquidate: 0.02,
							status: "ok",
						},
						{
							instrument_id: 1000002,
							symbol: "000858.SZ",
							name: "五粮液",
							industry: "食品饮料",
							position_value: 42_560,
							adv_sample_days: 20,
							adv_20_cny: 180_000,
							days_to_liquidate: 2.36,
							status: "elevated",
						},
						{
							instrument_id: 1000003,
							symbol: "688999.SH",
							name: "微盘电子",
							industry: "电子",
							position_value: 59_520,
							adv_sample_days: 20,
							adv_20_cny: 93_000,
							days_to_liquidate: 6.4,
							status: "critical",
						},
					],
				},
				industry_exposures: consolidated
					? [
							{ label: "食品饮料", market_value: 92_000, weight: 0.304, position_count: 2 },
							{ label: "电子", market_value: 68_000, weight: 0.225, position_count: 2 },
							{ label: "医药生物", market_value: 44_000, weight: 0.145, position_count: 1 },
						]
					: [
							{ label: "食品饮料", market_value: 69_440, weight: 0.28, position_count: 1 },
							{ label: "电子", market_value: 59_520, weight: 0.24, position_count: 1 },
						],
				market_cap_exposures: [
					{ label: "大盘 (>500亿)", market_value: 153_760, weight: 0.62, position_count: 2 },
					{ label: "中盘 (100-500亿)", market_value: 48_360, weight: 0.195, position_count: 2 },
				],
				factor_health: [
					{
						strategy_id: "strat-v3-1",
						factor_name: "20日动量",
						as_of_date: asOfDate,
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
						as_of_date: asOfDate,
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
				crowding_alerts: [
					{
						code: "FAT_TAIL_KURTOSIS_WARNING",
						severity: "warning",
						title: "收益分布显著肥尾警示",
						detail: "组合超额峰度 3.45 (正态=0)，请结合 CVaR 与 Cornish-Fisher VaR 评估尾部风险。",
						metric_value: 3.45,
						threshold: 3.0,
					},
				],
				funding_state: "funded_positive_cash",
				available_cash_cny: 44640,
				ledger_event_count: 3,
				missing_price_instruments: [],
				unclassified_industry_count: 0,
				unclassified_industry_weight: 0,
				realized_drawdown_min_days: 20,
			} satisfies PortfolioRiskOverviewResponse,
		});
	}),

	http.post("/api/v1/portfolio/risk/scenario-recompute", async ({ request }) => {
		const body = (await request.json()) as PortfolioRiskScenarioRecomputeRequest;
		const method = body.covariance_method ?? "cne6_lite";
		return HttpResponse.json({
			data: {
				account_id: body.account_id ?? "manual-a",
				as_of_date: body.as_of_date,
				ledger_hash: body.expected_ledger_hash ?? "account-ledger:sha256:189c7d3e5f284f55",
				status: "computed",
				covariance_method_requested: method,
				covariance_method_used: method,
				beta_samples: [],
				covariance_min_days: 5,
				window_days: body.window_days ?? 120,
				sample_days: 118,
				total_equity: 248_000,
				shrinkage: 0.14,
				min_covariance_eigenvalue: 0.00018,
				delta_var_95_daily_rate: 0.0027,
				delta_annualized_volatility_rate: 0.0185,
				baseline_weights: { "1000001": 0.28, "1000002": 0.24 },
				scenario_weights: { "1000001": 0.36, "1000002": 0.24 },
				baseline: {
					var_95_daily_rate: 0.0185,
					daily_volatility_rate: 0.0112,
					annualized_volatility_rate: 0.174,
					portfolio_beta: 0.94,
					gross_exposure_ratio: 0.815,
					cash_weight: 0.185,
					stress_shocks: [
						{
							tier_id: "mild",
							label: "温和回调 (-5%)",
							market_shock_rate: -0.05,
							estimated_return_rate: -0.0383,
							estimated_pnl_cny: -9_498,
						},
						{
							tier_id: "moderate",
							label: "中度压力 (-10%)",
							market_shock_rate: -0.1,
							estimated_return_rate: -0.0766,
							estimated_pnl_cny: -18_997,
						},
						{
							tier_id: "extreme",
							label: "极端股灾 (-20%)",
							market_shock_rate: -0.2,
							estimated_return_rate: -0.1532,
							estimated_pnl_cny: -37_994,
						},
					],
				},
				scenario: {
					var_95_daily_rate: 0.0212,
					daily_volatility_rate: 0.0129,
					annualized_volatility_rate: 0.1925,
					portfolio_beta: 1.05,
					gross_exposure_ratio: 0.895,
					cash_weight: 0.105,
					stress_shocks: [
						{
							tier_id: "mild",
							label: "温和回调 (-5%)",
							market_shock_rate: -0.05,
							estimated_return_rate: -0.047,
							estimated_pnl_cny: -11_656,
						},
						{
							tier_id: "moderate",
							label: "中度压力 (-10%)",
							market_shock_rate: -0.1,
							estimated_return_rate: -0.094,
							estimated_pnl_cny: -23_312,
						},
						{
							tier_id: "extreme",
							label: "极端股灾 (-20%)",
							market_shock_rate: -0.2,
							estimated_return_rate: -0.188,
							estimated_pnl_cny: -46_624,
						},
					],
				},
				scenario_liquidity: null,
				note: null,
				phase: body.phase,
				lake_generation_id: body.lake_generation_id ?? 10,
			} satisfies PortfolioRiskScenarioRecomputeResponse,
		});
	}),

	http.get("/api/v1/portfolio/reviews/intraday-tca", ({ request }) => {
		const url = new URL(request.url);
		const scope = reviewScope(request);
		const day = url.searchParams.get("as_of_date");
		const asOfDate =
			day && url.searchParams.get("phase") === "PRE_OPEN"
				? new Date(Date.parse(day) - 86_400_000).toISOString().slice(0, 10)
				: day;
		const through = asOfDate && asOfDate < scope.end_date ? asOfDate : scope.end_date;
		return HttpResponse.json({
			data: {
				...scope,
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
				avg_t0_lockin_mae_rate: -0.0115,
				avg_t0_lockin_mae_r: -0.24,
				avg_t0_lockin_mfe_rate: 0.0192,
				avg_t0_lockin_mfe_r: 0.41,
				t0_lockin_sample_count: 11,
				total_price_diff_cny: 1_240.0,
				total_fees_cny: 310.0,
				total_net_excess_cny: 930.0,
				orthogonality_note:
					"日内 TCA 比较成交价与当日开盘价、VWAP。另看锁仓期 MAE/MFE。VWAP 按分笔价量或 5 分钟典型价估算。四腿执行瀑布采用信号基准和模拟开盘价。两组结果不可直接相加。",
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
						ticker: "600519.SH",
						name: "贵州茅台",
						side: "buy",
						trade_date: scope.start_date <= "2026-10-14" && "2026-10-14" <= through ? "2026-10-14" : through,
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
						t0_lockin_mae_rate: -0.0082,
						t0_lockin_mae_r: -0.18,
						t0_lockin_mfe_rate: 0.0215,
						t0_lockin_mfe_r: 0.45,
						fill_day_range_ratio: 0.34,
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
				ticker: item.instrument_id === 1 ? "600519.SH" : `000${String(item.instrument_id).padStart(3, "0")}.SZ`,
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
				gap_rate: verdict === "chase_warning" ? 0.0484 : 0.0042,
				atr_20: 2.68,
				gap_atr: verdict === "chase_warning" ? 1.72 : 0.15,
				auction_vol_ratio: verdict === "chase_warning" ? 2.85 : 1.12,
				adv_20_shares: 1_200_000,
				auction_trend_0920_0925: verdict === "chase_warning" ? ("rising" as const) : ("flat" as const),
				auction_price_change_0920_0925_rate: verdict === "chase_warning" ? 0.0145 : 0.0008,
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
				has_near_up_limit_warning: false,
				etf_nav_premium_rate: null,
				has_etf_nav_premium_warning: false,
				has_gap_below_stop_loss_warning: false,
				overnight_minefields: [],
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
				wave4_status: "ready",
				wave4_ready_datasets: [
					"fin_earnings_events",
					"corp_insider_trade_events",
					"corp_share_unlock_events",
					"etf_nav_daily",
				],
				wave4_pending_datasets: [],
				signal_package_date: body.as_of_date,
				signal_package_lake_generation_id: 100,
				current_lake_generation_id: 101,
				cross_market_overnight_alerts: [],
				executable_count: items.filter((i) => i.verdict === "executable").length,
				chase_warning_count: items.filter((i) => i.verdict === "chase_warning").length,
				tight_liquidity_count: items.filter((i) => i.verdict === "tight_liquidity").length,
				blocked_count: items.filter((i) => i.verdict === "halted_or_limit_blocked").length,
				items,
			} satisfies PreOpenCheckResponse,
		});
	}),
	http.post("/api/v1/portfolio/signals/lot-diagnostics", async ({ request }) => {
		const rawBody = (await request.json()) as Record<string, unknown>;
		const rawItems = Array.isArray(rawBody["items"]) ? (rawBody["items"] as Array<Record<string, unknown>>) : [];
		const allowedItemKeys = new Set(["instrument_id", "target_weight", "price"]);
		for (const item of rawItems) {
			for (const key of Object.keys(item)) {
				if (!allowedItemKeys.has(key)) {
					return HttpResponse.json(
						{ detail: `Extra inputs are not permitted: ${key}`, error_code: "VALIDATION_ERROR" },
						{ status: 422 },
					);
				}
			}
		}
		const body = rawBody as unknown as components["schemas"]["LotDiagnosticsRequest"];
		const nav = body.account_nav_cny ?? 500_000;
		const items = body.items.map((it) => {
			const px = it.price ?? 20;
			const minLot = 100 * px;
			const overCap = minLot > (body.max_single_weight ?? 0.25) * nav;
			const qty = overCap ? 0 : Math.floor((it.target_weight * nav) / px / 100) * 100;
			const rw = (qty * px) / nav;
			return {
				instrument_id: it.instrument_id,
				ticker: it.instrument_id === 1 ? "600519.SH" : `000${String(it.instrument_id).padStart(3, "0")}.SZ`,
				name: `标的 ${it.instrument_id}`,
				asset_class: "stock",
				board: "main",
				min_buy_qty: 100,
				buy_step_qty: 100,
				price: px,
				min_lot_notional_cny: minLot,
				target_weight: it.target_weight,
				realized_weight: rw,
				weight_abs_diff: Math.abs(it.target_weight - rw),
				realized_qty: qty,
				is_excluded_over_cap: overCap,
				is_truncated_to_zero: it.target_weight > 0 && qty === 0,
			};
		});
		const l1 = 0.5 * items.reduce((s, r) => s + r.weight_abs_diff, 0);
		const tgtSum = items.reduce((s, r) => s + r.target_weight, 0);
		const realSum = items.reduce((s, r) => s + r.realized_weight, 0);
		return HttpResponse.json({
			data: {
				account_nav_cny: nav,
				max_single_weight: body.max_single_weight ?? 0.25,
				target_count: items.length,
				realized_count: items.filter((i) => i.realized_qty > 0).length,
				excluded_over_cap_count: items.filter((i) => i.is_excluded_over_cap).length,
				truncated_to_zero_count: items.filter((i) => i.is_truncated_to_zero).length,
				target_weight_sum: tgtSum,
				realized_weight_sum: realSum,
				l1_truncation_error_rate: l1,
				idle_cash_drag_rate: Math.max(0, tgtSum - realSum),
				is_adjustment_recommended: l1 > 0.15,
				recommended_max_positions: l1 > 0.15 ? 5 : null,
				recommended_etf_tickers: l1 > 0.15 ? ["510300.SH", "510500.SH"] : [],
				advice_summary: l1 > 0.15 ? "建议缩减持仓只数或改配宽基 ETF。" : null,
				items,
			},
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
			{ bar_index: 0, timestamp: "2026-10-07 14:55", open: 95.0, high: 95.6, low: 94.8, close: 95.4, volume: 1200 },
			{ bar_index: 1, timestamp: "2026-10-07 15:00", open: 95.4, high: 95.9, low: 95.1, close: 95.7, volume: 1450 },
			{ bar_index: 2, timestamp: "2026-10-08 09:35", open: 95.7, high: 96.2, low: 95.5, close: 96.0, volume: 1600 },
			{ bar_index: 3, timestamp: "2026-10-08 09:40", open: 96.0, high: 96.1, low: 95.2, close: 95.3, volume: 2100 },
			{ bar_index: 4, timestamp: "2026-10-08 09:45", open: 95.3, high: 95.5, low: 94.6, close: 94.8, volume: 1950 },
			{ bar_index: 5, timestamp: "2026-10-08 09:50", open: 94.8, high: 95.0, low: 94.2, close: 94.4, volume: 2300 },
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
									subsequent_return_rate: Number((subReturnPct / 100).toFixed(4)),
									action_return_rate: Number(((subReturnPct * mult) / 100).toFixed(4)),
									future_bars: futureBars,
								}
							: null,
				},
				created_at: s.created_at,
				updated_at: s.updated_at,
			};
		}

		return [
			http.get("/api/v1/portfolio/reviews/blind-replay/sessions", () =>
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
			http.post("/api/v1/portfolio/reviews/blind-replay/sessions", async ({ request }) => {
				const body = (await request.json()) as components["schemas"]["CreateBlindReplaySessionRequest"];
				const now = new Date().toISOString();
				const bars: Bar[] = body.bars?.length ? body.bars.map((b) => ({ ...b, volume: b.volume ?? 0 })) : defaultBars;
				const start = body.start_date;
				const entryIdx =
					!body.bars && start
						? bars.findIndex((bar) => bar.timestamp.startsWith(start))
						: Math.min(body.entry_bar_index ?? 0, bars.length - 1);
				if (entryIdx < 0) return HttpResponse.json({ detail: "entry day missing" }, { status: 422 });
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
			http.post("/api/v1/portfolio/reviews/blind-replay/sessions/:sessionId/step", async ({ params, request }) => {
				const s = sessions.get(String(params["sessionId"]));
				if (!s) return HttpResponse.json({ detail: "session not found", error_code: "NOT_FOUND" }, { status: 404 });
				const body = (await request.json()) as components["schemas"]["StepBlindReplayRequest"];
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
			http.post("/api/v1/portfolio/reviews/blind-replay/sessions/:sessionId/lock", async ({ params, request }) => {
				const s = sessions.get(String(params["sessionId"]));
				if (!s) return HttpResponse.json({ detail: "session not found", error_code: "NOT_FOUND" }, { status: 404 });
				const body = (await request.json()) as components["schemas"]["LockBlindReplayRequest"];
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
			http.post("/api/v1/portfolio/reviews/blind-replay/sessions/:sessionId/retry", ({ params }) => {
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
