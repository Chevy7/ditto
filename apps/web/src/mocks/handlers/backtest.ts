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
	http.get("/api/v1/backtests/runs", ({ request }) => {
		const url = new URL(request.url);
		const search = (url.searchParams.get("search") ?? "").trim().toLowerCase();
		const status = url.searchParams.get("status");
		const limitParam = url.searchParams.get("limit");
		const offsetParam = url.searchParams.get("offset");
		let rows = mockBacktestRuns;
		if (status) {
			rows =
				status === "active"
					? rows.filter((r) => r.status === "pending" || r.status === "running")
					: rows.filter((r) => r.status === status);
		}
		if (search) {
			rows = rows.filter(
				(r) =>
					r.run_id.toLowerCase().includes(search) ||
					r.strategy_id.toLowerCase().includes(search) ||
					(r.strategy_name ?? "").toLowerCase().includes(search),
			);
		}
		const offset = offsetParam ? Math.max(0, Number.parseInt(offsetParam, 10) || 0) : 0;
		const limit = limitParam ? Math.max(1, Number.parseInt(limitParam, 10) || rows.length) : rows.length;
		return HttpResponse.json({ data: rows.slice(offset, offset + limit) });
	}),
	http.get("/api/v1/backtests/runs/status-counts", ({ request }) => {
		const url = new URL(request.url);
		const search = (url.searchParams.get("search") ?? "").trim().toLowerCase();
		const rows = search
			? mockBacktestRuns.filter(
					(r) =>
						r.run_id.toLowerCase().includes(search) ||
						r.strategy_id.toLowerCase().includes(search) ||
						(r.strategy_name ?? "").toLowerCase().includes(search),
				)
			: mockBacktestRuns;
		const counts: Record<string, number> = {};
		for (const r of rows) {
			counts[r.status] = (counts[r.status] ?? 0) + 1;
		}
		return HttpResponse.json({ data: counts });
	}),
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
					comparison_status: "divergent",
					common_date_count: 7,
					post_window_observed_days: 5,
					missing_trading_days: [],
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
	// Stage N4 Backtests Robustness 3-Pack handlers
	http.post("/api/v1/backtests/rebalance-timing-sensitivity", async ({ request }) => {
		const body = (await request.json()) as {
			readonly strategy_id?: string | null;
			readonly rebalance_freq?: string;
		};
		return HttpResponse.json({
			data: {
				strategy_id: body.strategy_id ?? null,
				rebalance_freq: body.rebalance_freq ?? "weekly",
				slots: [
					{
						slot_index: 0,
						weekday_label: "周一",
						annual_return_rate: 0.194,
						total_return_rate: 0.425,
						sharpe: 1.56,
						max_drawdown_rate: -0.083,
						calmar: 2.34,
						total_turnover: 3.1,
						rebalance_count: 102,
						nav_preview: [1.0, 1.18, 1.425],
					},
					{
						slot_index: 1,
						weekday_label: "周二",
						annual_return_rate: 0.188,
						total_return_rate: 0.409,
						sharpe: 1.51,
						max_drawdown_rate: -0.086,
						calmar: 2.19,
						total_turnover: 3.1,
						rebalance_count: 102,
						nav_preview: [1.0, 1.17, 1.409],
					},
					{
						slot_index: 2,
						weekday_label: "周三",
						annual_return_rate: 0.176,
						total_return_rate: 0.381,
						sharpe: 1.42,
						max_drawdown_rate: -0.092,
						calmar: 1.91,
						total_turnover: 3.2,
						rebalance_count: 102,
						nav_preview: [1.0, 1.15, 1.381],
					},
					{
						slot_index: 3,
						weekday_label: "周四",
						annual_return_rate: 0.182,
						total_return_rate: 0.396,
						sharpe: 1.47,
						max_drawdown_rate: -0.089,
						calmar: 2.04,
						total_turnover: 3.1,
						rebalance_count: 102,
						nav_preview: [1.0, 1.16, 1.396],
					},
					{
						slot_index: 4,
						weekday_label: "周五",
						annual_return_rate: 0.19,
						total_return_rate: 0.415,
						sharpe: 1.53,
						max_drawdown_rate: -0.085,
						calmar: 2.24,
						total_turnover: 3.0,
						rebalance_count: 102,
						nav_preview: [1.0, 1.18, 1.415],
					},
				],
				sharpe_mean: 1.5,
				sharpe_std: 0.05,
				sharpe_min: 1.42,
				sharpe_max: 1.56,
				sharpe_range: 0.14,
				annual_return_mean_rate: 0.186,
				annual_return_std_rate: 0.0065,
				annual_return_range_rate: 0.018,
				max_drawdown_worst_rate: -0.092,
				best_slot_index: 0,
				worst_slot_index: 2,
				robustness_grade: "robust",
				assessment_note: "周一至周五 5 组调仓夏普极差 0.14、标准差 0.05，策略无显著调仓日运气偏差。",
				elapsed_ms: 420,
			},
		});
	}),
	http.post("/api/v1/backtests/cost-sensitivity", async ({ request }) => {
		const body = (await request.json()) as {
			readonly strategy_id?: string | null;
			readonly base_slippage_bps?: number;
			readonly impact_y?: number;
			readonly multipliers?: readonly number[];
		};
		const baseBps = body.base_slippage_bps ?? 2.0;
		const baseY = body.impact_y ?? 0.25;
		const mults = body.multipliers ?? [1.0, 1.5, 2.0, 3.0];
		return HttpResponse.json({
			data: {
				strategy_id: body.strategy_id ?? null,
				points: mults.map((m) => ({
					multiplier: m,
					base_slippage_bps: Number((baseBps * m).toFixed(2)),
					impact_y: Number((baseY * m).toFixed(3)),
					total_return_rate: Number(((45.0 - m * 6.5) / 100).toFixed(4)),
					annual_return_rate: Number(((20.8 - m * 2.9) / 100).toFixed(4)),
					sharpe: Number((1.75 - m * 0.24).toFixed(2)),
					max_drawdown_rate: Number(((-8.0 - m * 0.7) / 100).toFixed(4)),
					calmar: Number((2.5 - m * 0.35).toFixed(2)),
					total_turnover: 3.1,
					total_fees: 1200,
					total_slippage: Number((500 * m).toFixed(0)),
					cost_drag_rate: Number(((0.45 * m) / 100).toFixed(4)),
					nav_preview: [1.0, Number((1.45 - m * 0.065).toFixed(3))],
				})),
				breakeven_cost_multiple: 4.85,
				breakeven_status: "extrapolated",
				baseline_sharpe: 1.51,
				worst_sharpe: 1.03,
				elapsed_ms: 360,
			},
		});
	}),
	http.post("/api/v1/backtests/block-bootstrap", async ({ request }) => {
		const body = (await request.json()) as {
			readonly run_id?: string | null;
			readonly block_size?: number;
			readonly n_samples?: number;
			readonly seed?: number;
			readonly initial_nav?: number;
		};
		const seed = body.seed ?? 42;
		const blockSize = body.block_size ?? 10;
		const nSamples = body.n_samples ?? 1000;
		return HttpResponse.json({
			data: {
				source: body.run_id ? "backtest_run" : "daily_returns",
				run_id: body.run_id ?? null,
				seed,
				block_size: blockSize,
				effective_block_size: blockSize,
				n_samples: nSamples,
				n_observations: 244,
				initial_nav: body.initial_nav ?? 1.0,
				observed_max_drawdown_rate: 0.104,
				observed_terminal_return_rate: 0.182,
				observed_terminal_nav: 1.182,
				observed_sharpe: 1.62,
				observed_lag1_autocorr: 0.084,
				bootstrap_mean_lag1_autocorr: 0.078,
				prob_loss: 0.082,
				max_drawdown_rate: {
					p01: 0.051,
					p05: 0.068,
					p50: 0.116,
					p95: 0.184,
					p99: 0.231,
					mean: 0.12,
					std: 0.035,
				},
				terminal_return_rate: {
					p01: -0.079,
					p05: -0.018,
					p50: 0.179,
					p95: 0.386,
					p99: 0.472,
					mean: 0.181,
					std: 0.118,
				},
				terminal_nav: {
					p01: 0.921,
					p05: 0.982,
					p50: 1.179,
					p95: 1.386,
					p99: 1.472,
					mean: 1.181,
					std: 0.118,
				},
				sharpe: {
					p01: -0.38,
					p05: 0.19,
					p50: 1.56,
					p95: 2.71,
					p99: 3.18,
					mean: 1.54,
					std: 0.71,
				},
				elapsed_ms: 132,
			},
		});
	}),
];
