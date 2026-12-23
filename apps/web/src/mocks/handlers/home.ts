import { HttpResponse, http, type RequestHandler } from "msw";
import {
	mockAgentFindings,
	mockDataHealth,
	mockDecisionBanner,
	mockHomeAlerts,
	mockHomePulse,
	mockMarketIndices,
	mockMarketPulseMetrics,
	mockPendingActions,
	mockRecentSignals,
} from "../fixtures/home";

export const closeReadinessHandler = http.get("/api/v1/system/close-readiness", ({ request }) =>
	HttpResponse.json({
		data: {
			trade_date: new URL(request.url).searchParams.get("trade_date") ?? "2026-07-02",
			checked_at: "2026-07-02T14:00:00Z",
			calendar_status: "open",
			datasets: [],
			deadlines: [],
			mail: [],
			workstation_baseline: {
				baseline_id: "a".repeat(64),
				scope_through: { csi_a_share: "2026-09-30", csi_etf_broad: "2026-09-30" },
			},
		},
	}),
);

export const todaySummaryHandler = http.get("/api/v1/today/summary", ({ request }) => {
	const params = new URL(request.url).searchParams;
	const asOfDate = params.get("as_of_date") ?? "2026-12-11";
	const phase = params.get("phase") === "PRE_OPEN" ? "PRE_OPEN" : "POST_CLOSE";
	const requestedAccount = params.get("account_id") ?? "manual-main";
	return HttpResponse.json({
		data: {
			clock: { as_of_date: asOfDate, phase },
			data_available: true,
			market_breadth: {
				trade_date: asOfDate,
				up_count: 3000,
				down_count: 1850,
				flat_count: 150,
				valid_count: 5000,
				suspended_count: 42,
				up_ratio: 0.6,
				total_turnover_cny: 1_245_000_000_000,
				limit_up_count: 68,
				limit_down_count: 12,
				broken_limit_count: 19,
				core_indices: [
					{
						index_code: "000300.SH",
						name: "沪深300",
						trade_date: asOfDate,
						close: 3920.45,
						pre_close: 3890.12,
						change_rate: 0.0078,
						amount: 312_000_000_000,
					},
					{
						index_code: "000905.SH",
						name: "中证500",
						trade_date: asOfDate,
						close: 5810.2,
						pre_close: 5762.5,
						change_rate: 0.0083,
						amount: 215_000_000_000,
					},
					{
						index_code: "000852.SH",
						name: "中证1000",
						trade_date: asOfDate,
						close: 6120.8,
						pre_close: 6155.1,
						change_rate: -0.0056,
						amount: 268_000_000_000,
					},
					{
						index_code: "399006.SZ",
						name: "创业板指",
						trade_date: asOfDate,
						close: 2180.35,
						pre_close: 2154.0,
						change_rate: 0.0122,
						amount: 198_000_000_000,
					},
				],
			},
			account_pnl: {
				account_id: requestedAccount,
				account_name: requestedAccount === "paper-main" ? "模拟趋势账户" : "主手工实盘",
				account_kind: requestedAccount === "paper-main" ? "paper" : "manual",
				currency: "CNY",
				prev_as_of: "2026-12-10",
				as_of: asOfDate,
				prev_equity: "100000.00",
				curr_equity: "101390.00",
				equity_change: "1390.00",
				gross_holding_pnl: "400.00",
				fees_and_taxes: "-10.00",
				daily_holding_pnl_after_fees: "390.00",
				cash_income: "0.00",
				net_external_flow: "1000.00",
				net_security_transfers: "0.00",
				reconciles: true,
				valuation_complete: true,
				missing_price_instruments: [],
				contributions: [
					{
						instrument_id: 1000001,
						ticker: "600519.SH",
						name: "贵州茅台",
						prev_quantity: "100",
						curr_quantity: "0",
						prev_price: "1500.00",
						curr_price: "1503.00",
						sold_contribution: "300.00",
						held_contribution: "0.00",
						pre_fee_pnl: "300.00",
						fees_and_taxes_for_instrument: "10.00",
					},
					{
						instrument_id: 1000002,
						ticker: "300750.SZ",
						name: "宁德时代",
						prev_quantity: "200",
						curr_quantity: "200",
						prev_price: "210.00",
						curr_price: "210.50",
						sold_contribution: "0.00",
						held_contribution: "100.00",
						pre_fee_pnl: "100.00",
						fees_and_taxes_for_instrument: "0.00",
					},
					{
						instrument_id: 1000003,
						ticker: "002594.SZ",
						name: "比亚迪",
						prev_quantity: "100",
						curr_quantity: "100",
						prev_price: "260.00",
						curr_price: "259.20",
						sold_contribution: "0.00",
						held_contribution: "-80.00",
						pre_fee_pnl: "-80.00",
						fees_and_taxes_for_instrument: "0.00",
					},
				],
			},
			macro_pulse: {
				cn_10y_yield: 0.0205,
				cn_10y_date: asOfDate,
				us_10y_yield: 0.0428,
				us_10y_date: asOfDate,
				cn_us_10y_spread: -0.0223,
				fed_net_liquidity_bn_usd: 5840.2,
				fed_liquidity_date: asOfDate,
				csi300_pe_ttm: 12.15,
				csi300_erp: 0.0618,
				csi300_valuation_date: asOfDate,
				a_share_turnover_cny: 1_245_000_000_000,
				limit_up_count: 68,
				limit_down_count: 12,
			},
			watchlist_alerts: [
				{
					instrument_id: 1000001,
					ticker: "600519.SH",
					name: "贵州茅台",
					asset_class: "stock",
					trade_date: asOfDate,
					close: 1528.5,
					pre_close: 1450.0,
					change_rate: 0.0541,
					amount: 5_200_000_000,
					adj_status: "OK",
					is_suspended: false,
					is_limit_up: false,
					is_limit_down: false,
					alert_flags: ["LARGE_MOVE_UP"],
				},
			],
			active_strategy_signals: [
				{
					strategy_id: "strat-etf-rot",
					strategy_name: "ETF 斜率动量轮动",
					run_id: "run-20261211",
					signal_date: asOfDate,
					summary: "调入 513100.SH，保留 510300.SH",
					target_count: 3,
					status: "completed",
				},
			],
			data_lineage_summary: {
				aligned_business_date: asOfDate,
				max_lake_generation_id: 42,
				referenced_dataset_count: 3,
				authority_tiers: ["statutory_exchange"],
				emergency_provenance_datasets: [],
				emergency_provenance_sources: [],
				degraded_datasets: [],
				has_core_degradation: false,
				macro_carry_forward_days: null,
			},
		},
	});
});

export const homeHandlers: RequestHandler[] = [
	closeReadinessHandler,
	todaySummaryHandler,
	http.get("/api/home/pulse", () => {
		return HttpResponse.json(mockHomePulse);
	}),

	http.get("/api/home/decision-banner", () => {
		return HttpResponse.json(mockDecisionBanner);
	}),

	http.get("/api/home/pending-actions", () => {
		return HttpResponse.json({ actions: mockPendingActions });
	}),

	http.get("/api/home/alerts", () => {
		return HttpResponse.json({ alerts: mockHomeAlerts });
	}),

	http.get("/api/home/signals/recent", () => {
		return HttpResponse.json({ signals: mockRecentSignals });
	}),

	http.get("/api/home/agent-findings", () => {
		return HttpResponse.json({ findings: mockAgentFindings });
	}),

	http.get("/api/home/data-health", () => {
		return HttpResponse.json({ providers: mockDataHealth });
	}),

	http.get("/api/market/indices", () => {
		return HttpResponse.json({ indices: mockMarketIndices });
	}),

	http.get("/api/home/pulse-metrics", () => {
		return HttpResponse.json({ metrics: mockMarketPulseMetrics });
	}),
];
