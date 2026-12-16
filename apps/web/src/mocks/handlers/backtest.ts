import { HttpResponse, http, type RequestHandler } from "msw";
import {
	mockBacktestAudit,
	mockBacktestBenchmark,
	mockBacktestNav,
	mockBacktestReport,
	mockBacktestRuns,
	mockBacktestTrades,
} from "../fixtures/backtest";

export const backtestHandlers: RequestHandler[] = [
	http.get("/api/v1/backtests/recipes", () =>
		HttpResponse.json({
			data: [
				{
					recipe_id: "etf-slope-r2",
					title: "ETF 斜率R²动量轮动",
					description: "宽基与行业 ETF 周度动量轮动",
					expression: "ts_slope(etf.close, 20) * ts_r2(etf.close, 20)",
					expression_template: "ts_slope(etf.close, {win}) * ts_r2(etf.close, {win})",
					asset_class: "etf",
					rebalance_freq: "weekly",
					price_mode: "next_open",
					top_k: 3,
					impact_y: 0.25,
					max_adv_participation: 0.05,
					sweep_param_x_name: "win",
					sweep_param_x_values: [10, 15, 20, 30, 60],
					sweep_param_y_name: "top_k",
					sweep_param_y_values: [2, 3, 4, 5, 6],
				},
				{
					recipe_id: "small-cap-clean",
					title: "小市值多因子+解禁排雷",
					description: "剔除解禁/减持/ST 后周频等权小市值质量反转",
					expression: "cs_rank(fin.roe_ttm) - cs_rank(eq.circ_mv)",
					expression_template: "cs_rank(fin.roe_ttm) - {w} * cs_rank(eq.circ_mv)",
					asset_class: "stock",
					rebalance_freq: "weekly",
					price_mode: "next_vwap",
					top_k: 20,
					impact_y: 0.25,
					max_adv_participation: 0.05,
					sweep_param_x_name: "w",
					sweep_param_x_values: [0.5, 0.75, 1.0, 1.25, 1.5],
					sweep_param_y_name: "top_k",
					sweep_param_y_values: [10, 15, 20, 30, 40],
				},
				{
					recipe_id: "macro-erp-timing",
					title: "全球宏观 ERP+净流动性择时",
					description: "基于 ERP 历史分位与流动性改善择时宽基 ETF",
					expression: "ts_zscore(macro.erp, 60) + ts_zscore(etf.close, 20)",
					expression_template: "ts_zscore(macro.erp, {win}) + ts_zscore(etf.close, 20)",
					asset_class: "etf",
					rebalance_freq: "monthly",
					price_mode: "next_open",
					top_k: 3,
					impact_y: 0.25,
					max_adv_participation: 0.05,
					sweep_param_x_name: "win",
					sweep_param_x_values: [20, 40, 60, 120, 244],
					sweep_param_y_name: "top_k",
					sweep_param_y_values: [1, 2, 3, 4, 5],
				},
			],
		}),
	),
	http.get("/api/v1/backtests/runs", () => HttpResponse.json({ data: mockBacktestRuns })),
	http.get("/api/v1/backtests/runs/:runId", ({ params }) => {
		const run = mockBacktestRuns.find((row) => row.run_id === params["runId"]);
		return run
			? HttpResponse.json({ data: run })
			: HttpResponse.json({ detail: "run not found", error_code: "BACKTEST_RUN_NOT_FOUND" }, { status: 404 });
	}),
	http.get("/api/v1/backtests/runs/:runId/report", ({ params }) =>
		params["runId"] === "bt-001"
			? HttpResponse.json({ data: mockBacktestReport })
			: HttpResponse.json({ detail: "report not found", error_code: "BACKTEST_REPORT_NOT_FOUND" }, { status: 404 }),
	),
	http.get("/api/v1/backtests/runs/:runId/nav", ({ params }) =>
		params["runId"] === "bt-001" || params["runId"] === "bt-no-bench" || params["runId"] === "bt-empty-bench"
			? HttpResponse.json({ data: mockBacktestNav })
			: HttpResponse.json({ detail: "nav not found", error_code: "BACKTEST_NAV_NOT_FOUND" }, { status: 404 }),
	),
	http.get("/api/v1/backtests/runs/:runId/benchmark", ({ params }) => {
		if (params["runId"] === "bt-001") {
			return HttpResponse.json({ data: mockBacktestBenchmark });
		}
		if (params["runId"] === "bt-empty-bench") {
			// 已配置基准但本地行情无覆盖：200 + 空序列（区别于 404 未配置）。
			return HttpResponse.json({
				data: { run_id: "bt-empty-bench", dates: [], navs: [], benchmark_return: null },
			});
		}
		return HttpResponse.json(
			{ detail: "benchmark not found", error_code: "BACKTEST_BENCHMARK_NOT_FOUND" },
			{ status: 404 },
		);
	}),
	http.get("/api/v1/backtests/runs/:runId/trades", ({ params, request }) => {
		if (params["runId"] !== "bt-001") {
			return HttpResponse.json(
				{ detail: "trades not found", error_code: "BACKTEST_TRADES_NOT_FOUND" },
				{ status: 404 },
			);
		}
		const { searchParams } = new URL(request.url);
		const offset = Number(searchParams.get("offset") ?? 0);
		const limit = Number(searchParams.get("limit") ?? 20);
		const total = mockBacktestTrades.length;
		return HttpResponse.json({
			data: mockBacktestTrades.slice(offset, offset + limit),
			pagination: { total, offset, limit, has_more: offset + limit < total },
		});
	}),
	http.get("/api/v1/backtests/compare-divergence", ({ request }) => {
		const url = new URL(request.url);
		const baselineRunId = url.searchParams.get("baseline_run_id") ?? "bt-001";
		const variantRunId = url.searchParams.get("variant_run_id") ?? "bt-002";
		return HttpResponse.json({
			data: {
				baseline_run_id: baselineRunId,
				variant_run_id: variantRunId,
				baseline_strategy_id: "strat-base",
				variant_strategy_id: "strat-variant",
				analysis: {
					is_coincident: false,
					summary_sentence: "首个分歧日为 2026-06-12，当日收益差 +0.42 pp；分歧后 5 日持仓影响 +1.35 pp。",
					first_divergence_date: "2026-06-12",
					same_day_return_diff_pp: 0.42,
					post_5d_window_dates: ["2026-06-15", "2026-06-16", "2026-06-17", "2026-06-18", "2026-06-19"],
					post_5d_cumulative_diff_pp: 1.35,
					post_5d_impact_contributors: [
						{
							instrument_id: 1,
							symbol: "600519.SH",
							name: "贵州茅台",
							impact_pp: 0.88,
							weight_diff_pct: 5.0,
							window_start_date: "2026-06-15",
							window_end_date: "2026-06-19",
							includes_divergence_day: false,
						},
						{
							instrument_id: 2,
							symbol: "000858.SZ",
							name: "五粮液",
							impact_pp: 0.47,
							weight_diff_pct: 3.2,
							window_start_date: "2026-06-15",
							window_end_date: "2026-06-19",
							includes_divergence_day: false,
						},
					],
					cost_breakdown: {
						baseline: { commission: 1200, stamp_duty: 900, transfer_fee: 40, slippage: 650, total_cost: 2790 },
						variant: { commission: 980, stamp_duty: 760, transfer_fee: 32, slippage: 510, total_cost: 2282 },
						delta: { commission: -220, stamp_duty: -140, transfer_fee: -8, slippage: -140, total_cost: -508 },
					},
					aligned_series: [
						{
							trade_date: "2026-06-11",
							baseline_nav: 1.0,
							variant_nav: 1.0,
							baseline_daily_return_pct: 0,
							variant_daily_return_pct: 0,
							daily_return_diff_pp: 0,
							cumulative_gap_pp: 0,
						},
						{
							trade_date: "2026-06-12",
							baseline_nav: 1.005,
							variant_nav: 1.0092,
							baseline_daily_return_pct: 0.5,
							variant_daily_return_pct: 0.92,
							daily_return_diff_pp: 0.42,
							cumulative_gap_pp: 0.42,
						},
						{
							trade_date: "2026-06-15",
							baseline_nav: 1.006,
							variant_nav: 1.016,
							baseline_daily_return_pct: 0.1,
							variant_daily_return_pct: 0.67,
							daily_return_diff_pp: 0.57,
							cumulative_gap_pp: 0.99,
						},
					],
				},
			},
		});
	}),
	http.get("/api/v1/backtests/runs/:runId/audit", ({ params }) =>
		params["runId"] === "bt-001"
			? HttpResponse.json({ data: mockBacktestAudit })
			: HttpResponse.json({ detail: "audit not found", error_code: "BACKTEST_AUDIT_NOT_FOUND" }, { status: 404 }),
	),
];
