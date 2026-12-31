import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { HttpResponse, http } from "msw";
import type { ReactNode } from "react";
import { describe, expect, it, vi } from "vitest";
import { server } from "@/test/setup-msw";

vi.mock("@/components/chart", async (importOriginal) => {
	const actual = await importOriginal<typeof import("@/components/chart")>();
	return {
		...actual,
		ChartCockpit: ({ chartId, ariaLabel }: { chartId: string; ariaLabel: string }) => (
			<section data-testid={`mock-chart-${chartId}`} aria-label={ariaLabel} />
		),
	};
});

vi.mock("@tanstack/react-router", async () => {
	const actual = await vi.importActual<typeof import("@tanstack/react-router")>("@tanstack/react-router");
	return { ...actual, useParams: () => ({ id: "run-progress" }) };
});

import {
	isIndependentCompareTab,
	markIndependentCompareTab,
	parseBacktestRouteSearch,
	RECENT_RESEARCH_STORAGE_KEY,
	saveRecentResearchSnapshot,
} from "@/lib/recent-research";
import { buildPinnedDaySecurityComparison } from "../lib/multi-run-mapping";
import { useBacktestComparison } from "../stores/backtest-comparison-store";
import type { BacktestRun } from "../types";
import { BacktestComparePinnedTrades } from "./backtest-compare-pinned-trades";
import { BacktestListPage } from "./backtest-list-page";
import { BacktestMultiRunCompare } from "./backtest-multi-run-compare";
import { BacktestOverview } from "./backtest-overview";
import { BacktestPage } from "./backtest-page";
import { BacktestParameterSweep, parseNumberList } from "./backtest-parameter-sweep";

function createWrapper() {
	const qc = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
	return ({ children }: { readonly children: ReactNode }) => (
		<QueryClientProvider client={qc}>{children}</QueryClientProvider>
	);
}

const RUN_BASE: BacktestRun = {
	runId: "run-base",
	strategyId: "etf_rot",
	strategyVersion: "1",
	mode: "backtest",
	status: "completed",
	startedAt: "2024-11-16T00:00:00Z",
	completedAt: "2024-11-16T00:01:00Z",
	errorMessage: "",
	parentRunId: "",
	benchmarkReturn: null,
	progressPct: 100,
	currentStep: "completed",
	completedDays: 30,
	totalDays: 30,
};

const RUN_VAR: BacktestRun = { ...RUN_BASE, runId: "run-var", strategyVersion: "2" };

const SAVED_BILL = {
	currency: "CNY",
	policy: "研究假设",
	rules_observed_at: "2024-11-09",
	source_ref: "fee-schedule",
	final_cash: null,
	fills: [],
};

function baseReport(runId: string) {
	return {
		run_id: runId,
		period: { start: "2024-10-08", end: "2024-11-15" },
		initial_cash: 1_000_000,
		final_nav: runId === "run-base" ? 994_298 : 992_156,
		rebalance_freq: "weekly",
		alpha_stats: {
			annualized_return: runId === "run-base" ? -5.1 : -6.2,
			annualized_volatility: 10,
			sharpe_ratio: -0.5,
			sortino_ratio: -0.6,
			max_drawdown: -3.2,
			max_drawdown_duration_days: 12,
			calmar_ratio: -1.5,
			total_turnover: 1.2,
			avg_turnover_per_rebalance: 0.2,
			total_fees: 35.06,
			net_return_after_cost: -5.2,
			cost_drag: 0.1,
		},
	};
}

describe("Dual-speed UI, 2D parameter sweep & 12-03 compare workbench", () => {
	it.each([
		[
			Array<number>(20).fill(5.35),
			[...Array<number>(10).fill(5.34), ...Array<number>(10).fill(5.36)],
			/基线 107.00 元.*变体 107.00 元.*费用差 0.00 元/,
		],
		[[5.04, 8.04], [5.03, 8.05], /费用差 0.00 元/],
		[[5.02, 32.02], [5.01, 32.04], /费用差 \+0.01 元/],
		[[5.01, 32.04], [5.02, 32.02], /费用差 −0.01 元/],
	] as const)("reconciles daily fees across securities %j → %j", (baseline, variant, expected) => {
		const pinnedDate = "2024-11-09";
		const trades = (amounts: readonly number[]) =>
			amounts.map((amount, index) => {
				return {
					tradeDate: pinnedDate,
					instrumentId: 100 + index,
					direction: "sell",
					entryDate: "2024-11-08",
					exitDate: pinnedDate,
					entryPrice: 10,
					exitPrice: 11,
					quantity: 100,
					pnl: 100,
					commission: amount,
					stampDuty: 0,
					transferFee: 0,
					totalFee: amount,
				};
			});
		const rows = buildPinnedDaySecurityComparison({
			pinnedDate,
			baselineTrades: trades(baseline),
			variantTrades: trades(variant),
		});
		render(
			<BacktestComparePinnedTrades
				result={{ current: null }}
				pinnedDate={pinnedDate}
				effectiveBaselineId="base"
				effectiveVariantId="variant"
				rows={rows}
				baselineLoading={false}
				variantLoading={false}
				baselineError={false}
				variantError={false}
				onRetry={vi.fn()}
				onClose={vi.fn()}
			/>,
		);
		expect(screen.getByTestId("pinned-day-fee-summary")).toHaveTextContent(expected);
	});

	it("runs 5x5 parameter sweep, renders isolated statistics heatmap, and updates cell preview on click", async () => {
		server.use(
			http.post("*/api/v1/backtests/parameter-sweep", () =>
				HttpResponse.json({
					data: {
						strategy_family: "etf-slope-r2",
						param_x_name: "win",
						param_x_values: [10, 20],
						param_y_name: "top_k",
						param_y_values: [2, 3],
						trial_count: 25,
						plateau_smoothness_score: 0.86,
						elapsed_ms: 420,
						best_x_index: 1,
						best_y_index: 1,
						sharpe_grid: [
							[0.9, 1.1],
							[1.3, 1.65],
						],
						cells: [
							{
								x_index: 0,
								y_index: 0,
								param_x: 10,
								param_y: 2,
								sharpe: 0.9,
								annual_return_rate: 0.112,
								max_drawdown_rate: -0.095,
								calmar: 1.18,
								total_turnover: 4.1,
								nav_preview: [1.0, 1.05, 1.11],
							},
							{
								x_index: 1,
								y_index: 1,
								param_x: 20,
								param_y: 3,
								sharpe: 1.65,
								annual_return_rate: 0.194,
								max_drawdown_rate: -0.068,
								calmar: 2.85,
								total_turnover: 2.6,
								nav_preview: [1.0, 1.1, 1.19],
							},
						],
						dsr: {
							observed_sharpe: 1.65,
							expected_max_sharpe: 0.92,
							sharpe_std_error: 0.2,
							deflated_sharpe_prob: 0.97,
							n_trials: 25,
							n_observations: 244,
							skewness: 0,
							excess_kurtosis: 0,
							is_statistically_significant: true,
						},
						pbo: {
							pbo: 0.14,
							logit_mean: -1.1,
							logit_median: -1.0,
							oos_rank_mean: 0.78,
							oos_sharpe_mean: 1.25,
							is_oos_rank_corr: 0.7,
							n_partitions: 8,
							n_combinations: 70,
							n_trials: 25,
							degradation_slope: 0.1,
						},
					},
				}),
			),
		);

		render(<BacktestParameterSweep />, { wrapper: createWrapper() });
		fireEvent.click(screen.getByTestId("sweep-run-btn"));

		const heatmap = await screen.findByTestId("parameter-sweep-heatmap");
		expect(heatmap).toHaveAttribute("data-palette", "statistics-diverging");
		expect(screen.getByTestId("sweep-pbo-badge")).toHaveTextContent("14.0%");
		expect(screen.getByTestId("sweep-cell-detail")).toHaveTextContent("win=20, top_k=3");

		// Clicking cell (0,0) immediately updates right-side metrics & preview curve
		fireEvent.click(screen.getByTestId("parameter-sweep-heatmap-cell-0-0"));
		expect(screen.getByTestId("sweep-cell-detail")).toHaveTextContent("win=10, top_k=2");
		expect(screen.getByTestId("sweep-cell-detail")).toHaveTextContent("+11.20%");
	});

	it("renders 12-03 −0.2142 pp interval diff, pinned 11-09 +5.00 CNY fee diff, and restores focus on collapse", async () => {
		server.use(
			http.get("*/api/v1/backtests/runs/:runId/nav", ({ params }) =>
				HttpResponse.json({
					data:
						params["runId"] === "run-base"
							? [
									{ trade_date: "2024-10-08", nav: 1_000_000 },
									{ trade_date: "2024-11-09", nav: 996_000 },
									{ trade_date: "2024-11-15", nav: 994_298 },
								]
							: [
									{ trade_date: "2024-10-08", nav: 1_000_000 },
									{ trade_date: "2024-11-09", nav: 995_000 },
									{ trade_date: "2024-11-15", nav: 992_156 },
								],
				}),
			),
			http.get("*/api/v1/backtests/runs/:runId/report", ({ params }) =>
				HttpResponse.json({ data: baseReport(String(params["runId"])) }),
			),
			http.get("*/api/v1/backtests/runs/:runId/trades", ({ params }) =>
				HttpResponse.json({
					data:
						params["runId"] === "run-base"
							? [
									{
										trade_date: "2024-11-09",
										instrument_id: 1,
										symbol: "000001.SZ",
										direction: "buy",
										entry_date: "2024-11-09",
										exit_date: "2024-11-09",
										entry_price: 10,
										exit_price: 10,
										quantity: 1000,
										pnl: 0,
										commission: 35.06,
										stamp_duty: 0,
										transfer_fee: 0,
										slippage: 1.2,
										total_fee: 35.06,
									},
								]
							: [
									{
										trade_date: "2024-11-09",
										instrument_id: 1,
										symbol: "000001.SZ",
										direction: "sell",
										entry_date: "2024-11-09",
										exit_date: "2024-11-09",
										entry_price: 10,
										exit_price: 10,
										quantity: 1000,
										pnl: 0,
										commission: 35.06,
										stamp_duty: 0,
										transfer_fee: 0,
										slippage: 1.2,
										total_fee: 35.06,
									},
									{
										trade_date: "2024-11-09",
										instrument_id: 2,
										symbol: "600519.SH",
										direction: "buy",
										entry_date: "2024-11-09",
										exit_date: "2024-11-09",
										entry_price: 1500,
										exit_price: 1500,
										quantity: 100,
										pnl: 0,
										commission: 5.0,
										stamp_duty: 0,
										transfer_fee: 0,
										slippage: 2.0,
										total_fee: 5.0,
									},
								],
				}),
			),
		);

		render(
			<BacktestMultiRunCompare
				runs={[RUN_BASE, RUN_VAR]}
				initialBaselineId="run-base"
				initialVariantId="run-var"
				initialFromDate="2024-10-08"
				initialToDate="2024-11-15"
				initialPinnedDate="2024-11-09"
			/>,
			{ wrapper: createWrapper() },
		);

		await waitFor(() => expect(screen.getByTestId("compare-interval-diff-pp")).toHaveTextContent("−0.2142 pp"));

		const toggleBtn = screen.getByTestId("toggle-pinned-day-trades");
		fireEvent.click(toggleBtn);
		const result = screen.getByTestId("pinned-day-trades-panel");
		expect(result).toHaveFocus();
		toggleBtn.focus();

		const summary = await screen.findByTestId("pinned-day-fee-summary");
		expect(toggleBtn).toHaveFocus();
		expect(summary).toHaveTextContent("35.06 元");
		expect(summary).toHaveTextContent("40.06 元");
		expect(summary).toHaveTextContent("+5.00 元");
		expect(summary).toHaveTextContent("+1 笔");

		// Diff security 600519.SH appears in row 0
		const diffTable = screen.getByTestId("pinned-day-security-diff-table");
		const rows = diffTable.querySelectorAll("tbody tr");
		expect(rows[0]).toHaveTextContent("600519.SH");
		expect(rows[0]).toHaveTextContent("方向 —→买入");
		expect(rows[1]).toHaveTextContent("方向 买入→卖出");
		expect(rows[1]).toHaveTextContent("1 笔 · 买入 · 35.06 元");
		expect(rows[1]).toHaveTextContent("1 笔 · 卖出 · 35.06 元");

		fireEvent.click(screen.getByTestId("collapse-pinned-day-trades"));
		expect(screen.queryByTestId("pinned-day-trades-panel")).not.toBeInTheDocument();
	});

	it("surfaces fill quantity and average price on pinned-day security diffs to explain return gaps beyond fee delta", () => {
		const pinnedDate = "2026-05-11";
		const fill = (price: number, fee: number, fillId: string) => ({
			fillId,
			orderId: `ord-${fillId}`,
			instrumentId: 100001,
			symbol: "600519.SH",
			tradeDate: pinnedDate,
			direction: "buy" as const,
			quantity: 500,
			price,
			commission: fee,
			stampDuty: 0,
			transferFee: 0,
			totalFee: fee,
			schedule: {
				instrumentId: 100001,
				asOfDate: pinnedDate,
				commissionRate: 0.0003,
				minCommission: 5,
				stampDutyRate: 0,
				transferFeeRate: 0.00001,
				transferFeePerShare: 0,
			},
		});
		const rows = buildPinnedDaySecurityComparison({
			pinnedDate,
			baselineTrades: [],
			variantTrades: [],
			baselineFeeStatement: {
				currency: "CNY",
				policy: "cn",
				rulesObservedAt: pinnedDate,
				sourceRef: "test",
				finalCash: null,
				fills: [fill(59.4, 7.722, "f-base")],
			},
			variantFeeStatement: {
				currency: "CNY",
				policy: "cn",
				rulesObservedAt: pinnedDate,
				sourceRef: "test",
				finalCash: null,
				fills: [fill(60.0, 7.8, "f-var")],
			},
		});
		expect(rows).toHaveLength(1);
		expect(rows[0]?.diffSummary).toContain("均价 ¥59.40→¥60.00（500 股）");
		render(
			<BacktestComparePinnedTrades
				result={{ current: null }}
				pinnedDate={pinnedDate}
				effectiveBaselineId="base"
				effectiveVariantId="variant"
				rows={rows}
				baselineLoading={false}
				variantLoading={false}
				baselineError={false}
				variantError={false}
				onRetry={vi.fn()}
				onClose={vi.fn()}
			/>,
		);
		const table = screen.getByTestId("pinned-day-security-diff-table");
		expect(table).toHaveTextContent("500 股 @ ¥59.40");
		expect(table).toHaveTextContent("500 股 @ ¥60.00");
	});

	it("triggers Track 1 classic recipe fast-screen from BacktestListPage", async () => {
		server.use(
			http.post("*/api/v1/backtests/fast-screen", () =>
				HttpResponse.json({
					data: {
						strategy_family: "etf-slope-r2",
						trial_count: 5,
						elapsed_ms: 42,
						total_return_rate: 0.25,
						annual_return_rate: 0.175,
						annual_volatility_rate: 0.11,
						sharpe: 1.55,
						calmar: 2.3,
						max_drawdown_rate: -0.075,
						total_turnover: 2.8,
						total_fees: 900,
						total_slippage: 210,
						cost_drag_rate: 0.0011,
						adv_capped_orders: 0,
						blocked_orders: 0,
						nav_series: [
							["2024-01-02", 1_000_000],
							["2024-11-15", 1_250_000],
						],
						dsr: {
							observed_sharpe: 1.55,
							expected_max_sharpe: 0.7,
							sharpe_std_error: 0.18,
							deflated_sharpe_prob: 0.98,
							n_trials: 5,
							n_observations: 244,
							skewness: 0,
							excess_kurtosis: 0,
							is_statistically_significant: true,
						},
						tearsheet: {
							top_drawdowns: [],
							monthly_returns: [{ year: 2024, months: { "1": 0.031 }, ytd_rate: 0.175 }],
							rolling_metrics: [],
							regime_performance: [],
							capacity_curve: [],
						},
					},
				}),
			),
		);

		render(<BacktestListPage />, { wrapper: createWrapper() });
		const recipeBtn = await screen.findByTestId("backtest-recipe-etf-slope-r2");
		fireEvent.click(recipeBtn);
		const resultBox = await screen.findByTestId("track1-fast-screen-result");
		expect(resultBox).toHaveTextContent("17.50%");
		expect(resultBox).toHaveTextContent("1.55");
	});

	it("renders full Tearsheet v2 analytics on BacktestOverview (overfitting lights, Top-N drawdowns, monthly matrix, capacity, regimes)", async () => {
		server.use(
			http.get("*/api/v1/backtests/runs/run-tearsheet/report", () =>
				HttpResponse.json({
					data: {
						...baseReport("run-tearsheet"),
						trial_count: 25,
						dsr: 0.97,
						pbo: 0.16,
						tearsheet_analytics: {
							top_drawdowns: [
								{
									rank: 1,
									peak_date: "2024-03-01",
									trough_date: "2024-04-10",
									recovery_date: "2024-05-15",
									depth_rate: -0.082,
									underwater_days: 50,
									top_drag_instrument: "510300.SH",
								},
							],
							monthly_returns: [{ year: 2024, months: { "1": 0.024, "2": -0.012 }, ytd_rate: 0.124 }],
							rolling_metrics: [
								{
									trade_date: "2024-10-08",
									rolling_sharpe_60d: 1.45,
									rolling_sharpe_120d: 1.22,
									rolling_beta_60d: 0.85,
									rolling_excess_60d_rate: 0.021,
								},
								{
									trade_date: "2024-11-15",
									rolling_sharpe_60d: 1.62,
									rolling_sharpe_120d: 1.35,
									rolling_beta_60d: 0.88,
									rolling_excess_60d_rate: 0.034,
								},
							],
							regime_performance: [
								{
									regime: "低波上行",
									days: 120,
									annual_return_rate: 0.185,
									annual_volatility_rate: 0.112,
									sharpe: 1.65,
									max_drawdown_rate: -0.041,
									win_rate: 0.61,
								},
							],
							capacity_curve: [
								{
									capital_cny: 1_000_000,
									annual_return_rate: 0.152,
									sharpe: 1.42,
									max_drawdown_rate: -0.078,
									cost_drag_rate: 0.0045,
									adv_capped_orders: 0,
								},
								{
									capital_cny: 20_000_000,
									annual_return_rate: 0.104,
									sharpe: 0.92,
									max_drawdown_rate: -0.095,
									cost_drag_rate: 0.023,
									adv_capped_orders: 12,
								},
							],
						},
					},
				}),
			),
			http.get("*/api/v1/backtests/runs/run-tearsheet/nav", () =>
				HttpResponse.json({
					data: [
						{ trade_date: "2024-10-08", nav: 1.0 },
						{ trade_date: "2024-11-15", nav: 1.12 },
					],
				}),
			),
			http.get("*/api/v1/backtests/runs/run-tearsheet/benchmark", () =>
				HttpResponse.json({
					data: {
						run_id: "run-tearsheet",
						dates: ["2024-10-08", "2024-11-15"],
						navs: [1.0, 1.05],
						benchmark_return: 0.05,
					},
				}),
			),
		);

		render(<BacktestOverview jobId="run-tearsheet" />, { wrapper: createWrapper() });

		expect(await screen.findByText(/25 次/)).toBeInTheDocument();
		expect(screen.getByText("DSR 显著概率")).toBeInTheDocument();
		expect(screen.getByText(/97\.0%/)).toBeInTheDocument();
		expect(screen.getByText("CSCV PBO 过拟合率")).toBeInTheDocument();
		expect(screen.getByText(/16\.0%/)).toBeInTheDocument();
		expect(screen.getByText("510300.SH")).toBeInTheDocument();
		expect(screen.getByText("低波上行")).toBeInTheDocument();
		expect(screen.getByTestId("backtest-monthly-returns")).toHaveTextContent("+2.40%");
		expect(screen.getByText(/100 万/)).toBeInTheDocument();
		expect(screen.getByText(/2,000 万/)).toBeInTheDocument();
	});

	it.each(["reopen", "member", "single", "failure"])(
		"keeps the catalog pair and invalidates stale judgments: %s",
		async (scenario) => {
			const user = userEvent.setup();
			const ids = ["run-base", "run-var", "run-c"];
			const raw = ids.map((run_id) => ({
				run_id,
				strategy_id: "etf_rot",
				strategy_version: "1",
				mode: "backtest",
				status: "completed",
				started_at: RUN_BASE.startedAt,
				completed_at: RUN_BASE.completedAt,
				progress_pct: 100,
				current_step: "completed",
				completed_days: 30,
				total_days: 30,
				benchmark_return: null,
				error_message: "",
				parent_run_id: "",
			}));
			let failed = false;
			const changes: string[][] = [];
			const saves = vi.fn();
			server.use(
				http.get("*/api/v1/backtests/runs", () => HttpResponse.json({ data: raw })),
				http.get("*/api/v1/backtests/runs/status-counts", () => HttpResponse.json({ data: { completed: 3 } })),
				http.get("*/api/v1/backtests/runs/:id", ({ params }) =>
					failed && params["id"] === "run-c"
						? HttpResponse.json({}, { status: 503 })
						: HttpResponse.json({ data: raw.find((r) => r.run_id === params["id"]) }),
				),
				http.get("*/api/v1/backtests/runs/:id/report", ({ params }) =>
					HttpResponse.json({ data: baseReport(String(params["id"])) }),
				),
				http.get("*/api/v1/backtests/runs/:id/nav", () =>
					HttpResponse.json({
						data: [
							{ trade_date: "2024-10-08", nav: 1 },
							{ trade_date: "2024-11-15", nav: 1.05 },
						],
					}),
				),
				http.get("*/api/v1/research/judgments", () => HttpResponse.json({ data: [] })),
				http.post("*/api/v1/research/judgments", () => {
					saves();
					return HttpResponse.json({}, { status: 400 });
				}),
			);
			const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
			const view = render(
				<QueryClientProvider client={client}>
					<BacktestListPage onCompareSearchChange={({ runs }) => changes.push([...runs])} />
				</QueryClientProvider>,
			);
			try {
				for (const id of ids) await user.click(await screen.findByRole("checkbox", { name: `加入对比 ${id}` }));
				const open = async () => {
					await user.click(screen.getByRole("button", { name: "回测对比" }));
					return screen.findByTestId("compare-baseline-select");
				};
				const remove = (id: string) => user.click(screen.getByRole("button", { name: `移出对比 ${id}` }));
				await user.selectOptions(await open(), "run-c");
				await waitFor(() => {
					const judgment = screen.getByTestId("research-judgment-section");
					expect(judgment).toHaveTextContent("基线 run-c → 变体 run-var");
					expect(judgment).toHaveTextContent("勾选顺序 run-var · run-c");
				});
				if (scenario === "reopen") {
					await user.click(screen.getByRole("button", { name: "下一交易日" }));
					fireEvent.change(screen.getByLabelText("开始"), { target: { value: "2024-10-08" } });
					fireEvent.change(screen.getByLabelText("结束"), { target: { value: "2024-11-15" } });
					await remove("run-base");
					await user.keyboard("{Escape}");
					expect(await open()).toHaveValue("run-c");
					expect(screen.getByTestId("compare-variant-select")).toHaveValue("run-var");
					expect(screen.getByTestId("toggle-pinned-day-trades")).toHaveTextContent("2024-10-08");
					expect(screen.getByLabelText("开始")).toHaveValue("2024-10-08");
					expect(screen.getByLabelText("结束")).toHaveValue("2024-11-15");
					const links = screen.getAllByRole("link", { name: "run-c" });
					expect(links).toHaveLength(2);
					for (const row of links) {
						const overview = new URL(row.getAttribute("href") ?? "", location.origin);
						expect(overview.searchParams.get("comparison")).toBe("session");
						expect(overview.searchParams.get("tab")).toBe("overview");
						expect(overview.searchParams.get("baseline")).toBe("run-c");
						expect(overview.searchParams.get("from")).toBe("2024-10-08");
						expect(overview.searchParams.get("to")).toBe("2024-11-15");
					}
					await user.keyboard("{Escape}");
					expect(changes.at(-1)?.toSorted()).toEqual(["run-c", "run-var"]);
					for (const link of [
						screen.getByTestId("enter-compare-tab-link"),
						screen.getByRole("link", { name: "深度对比" }),
					]) {
						const url = new URL(link.getAttribute("href") ?? "", location.origin);
						expect(url.searchParams.get("comparison")).toBe("session");
						expect(url.searchParams.get("baseline")).toBe("run-c");
						expect(url.searchParams.get("variant")).toBe("run-var");
						expect(url.searchParams.get("pinnedDate")).toBe("2024-10-08");
						expect(url.searchParams.get("runs")).not.toContain("run-base");
					}
					await user.click(screen.getByRole("button", { name: "清除锚点" }));
					await open();
					expect(screen.getByTestId("toggle-pinned-day-trades")).toBeDisabled();
					return;
				}
				await user.click(screen.getByRole("button", { name: "下一交易日" }));
				expect(screen.getByTestId("judgment-bound-pinned")).toHaveTextContent("2024-10-08");
				await user.type(screen.getByTestId("judgment-text"), "原配对的判断");
				expect(screen.getByRole("button", { name: "保存研究判断" })).toBeEnabled();
				if (scenario === "failure") {
					failed = true;
					await act(async () => {
						await client.invalidateQueries({ queryKey: ["backtests"] });
					});
					await screen.findByRole("button", { name: "重试 run-c" });
				} else {
					if (scenario === "single") {
						await remove("run-base");
						expect(screen.getByTestId("judgment-bound-pinned")).toHaveTextContent("2024-10-08");
					}
					await remove("run-c");
				}
				expect(screen.getByRole("button", { name: "保存研究判断" })).toBeDisabled();
				expect(saves).not.toHaveBeenCalled();
				const section = screen.getByTestId("research-judgment-section");
				expect(section).toHaveTextContent(scenario === "single" ? /已选 1 份.*run-var.*再选一份/ : /当前对照尚不可用/);
				expect(screen.queryByTestId("judgment-bound-pinned")).toBeNull();
				expect(screen.getByTestId("judgment-text")).toHaveValue("原配对的判断");
				if (scenario === "member") {
					await user.keyboard("{Escape}");
					expect(screen.queryByTestId("enter-compare-tab-link")).toBeNull();
					expect(screen.getByTestId("backtest-inline-caliber-warning")).toHaveTextContent("run-c");
					expect(screen.getByTestId("backtest-inline-divergence")).toHaveTextContent("run-c → run-var");
					expect(screen.getByTestId("backtest-inline-divergence")).not.toHaveTextContent("基线：");
					await open();
					expect(screen.getByRole("button", { name: "导出对比 CSV" })).toBeDisabled();
				}
			} finally {
				view.unmount();
				for (const id of ids) useBacktestComparison.getState().setIncluded(id, false);
			}
		},
	);

	it("keeps B minus C after removing the unselected A from an ordered comparison", async () => {
		const runs = [RUN_BASE, RUN_VAR, { ...RUN_BASE, runId: "run-c" }];
		server.use(
			http.get("*/api/v1/backtests/runs/:runId/report", ({ params }) =>
				HttpResponse.json({ data: baseReport(String(params["runId"])) }),
			),
			http.get("*/api/v1/backtests/runs/:runId/nav", () =>
				HttpResponse.json({
					data: [
						{ trade_date: "2024-10-08", nav: 1 },
						{ trade_date: "2024-11-15", nav: 1.05 },
					],
				}),
			),
		);
		const view = render(<BacktestMultiRunCompare runs={runs} startWithFirstPair />, { wrapper: createWrapper() });
		const baseline = await screen.findByTestId("compare-baseline-select");
		expect(baseline).toHaveValue("run-base");
		fireEvent.change(baseline, { target: { value: "run-c" } });
		view.rerender(<BacktestMultiRunCompare runs={runs.slice(1)} startWithFirstPair />);
		expect(screen.getByTestId("compare-baseline-select")).toHaveValue("run-c");
		expect(screen.getByTestId("compare-variant-select")).toHaveValue("run-var");
		view.rerender(<BacktestMultiRunCompare runs={runs.slice(0, 2)} startWithFirstPair />);
		expect(screen.getByText(/指定对照.*尚不可用/)).toHaveTextContent("run-c → run-var");
		expect(screen.getByRole("button", { name: "导出对比 CSV" })).toBeDisabled();
	});
	it.each(["baseline", "variant"] as const)(
		"keeps the excluded %s when reopening from a metrics link",
		async (side) => {
			const runs = [RUN_BASE, RUN_VAR, { ...RUN_BASE, runId: "run-c" }];
			const baseline = side === "baseline" ? "run-var" : "run-base";
			const variant = side === "variant" ? "run-var" : "run-base";
			server.use(
				http.get("*/api/v1/backtests/runs/:runId/nav", () =>
					HttpResponse.json({
						data: [
							{ trade_date: "2024-10-08", nav: 1 },
							{ trade_date: "2024-11-15", nav: 1.05 },
						],
					}),
				),
				http.get("*/api/v1/backtests/runs/:runId/report", ({ params }) =>
					HttpResponse.json({
						data: {
							...baseReport(String(params["runId"])),
							fee_statement: params["runId"] === "run-var" ? null : SAVED_BILL,
						},
					}),
				),
			);
			const metricsRoute = () => {
				const link = screen.getByRole("link", { name: "run-c" });
				const url = new URL(link.getAttribute("href") ?? "", window.location.href);
				return parseBacktestRouteSearch(Object.fromEntries(url.searchParams));
			};
			const view = render(
				<BacktestMultiRunCompare runs={runs} initialBaselineId={baseline} initialVariantId={variant} />,
				{ wrapper: createWrapper() },
			);
			const select = `compare-${side}-select`;
			expect(await screen.findByTestId(select)).toHaveValue("");
			const route = metricsRoute();
			expect(route).toMatchObject({ tab: "overview", runs: "run-base,run-var,run-c", baseline, variant });
			if (side === "baseline") {
				fireEvent.change(screen.getByTestId(select), { target: { value: variant } });
				expect(screen.getByTestId("compare-variant-select")).toHaveValue("");
				expect(metricsRoute()).toMatchObject({ baseline: variant, variant: baseline });
			}
			view.unmount();
			render(
				<BacktestMultiRunCompare
					runs={runs}
					initialBaselineId={route.baseline ?? null}
					initialVariantId={route.variant ?? null}
				/>,
				{ wrapper: createWrapper() },
			);
			expect(await screen.findByTestId(select)).toHaveValue("");
			expect(screen.getByText(/指定对照.*尚不可用/)).toBeInTheDocument();
			fireEvent.change(screen.getByTestId(select), { target: { value: "run-c" } });
			expect(metricsRoute()).toMatchObject({ baseline, variant, [side]: "run-c" });
		},
	);

	it("keeps a bystander-only date visible without claiming zero trades and steps to the nearest shared observation", async () => {
		const reads: string[] = [];
		server.use(
			http.get("*/api/v1/backtests/runs/:runId/nav", ({ params }) =>
				HttpResponse.json({
					data: [
						{ trade_date: "2026-05-08", nav: 1 },
						{ trade_date: "2026-05-11", nav: 1.01 },
						...(params["runId"] === "run-c" ? [{ trade_date: "2026-05-12", nav: 1.01 }] : []),

						{ trade_date: "2026-05-13", nav: 1.05 },
					],
				}),
			),
			http.get("*/api/v1/backtests/runs/:runId/report", ({ params }) =>
				HttpResponse.json({
					data: {
						...baseReport(String(params["runId"])),
						period: { start: "2026-05-08", end: "2026-05-13" },
						skipped_sessions: params["runId"] === "run-c" ? [] : ["2026-05-12"],
						fee_statement: SAVED_BILL,
					},
				}),
			),
			http.get("*/api/v1/backtests/runs/:runId/trades", ({ request }) => {
				reads.push(new URL(request.url).searchParams.get("trade_date") ?? "");
				return HttpResponse.json({ data: [] });
			}),
		);
		const pair = [RUN_BASE, RUN_VAR];
		const compare = (runs: readonly BacktestRun[]) => (
			<BacktestMultiRunCompare
				runs={runs}
				initialBaselineId="run-base"
				initialVariantId="run-var"
				initialPinnedDate="2026-05-12"
			/>
		);
		const view = render(compare([...pair, { ...RUN_VAR, runId: "run-c" }]), { wrapper: createWrapper() });
		await screen.findByTestId("compare-interval-diff-pp");
		expect(screen.getByTestId("toggle-pinned-day-trades")).toBeDisabled();
		view.unmount();
		render(compare(pair), { wrapper: createWrapper() });
		await screen.findByTestId("compare-interval-diff-pp");
		expect(screen.getByTestId("pinned-date-input")).toHaveValue("2026-05-12");
		expect(screen.getByTestId("pinned-date-inspector")).toHaveTextContent("缺少双方同日");
		fireEvent.change(screen.getByTestId("pinned-date-input"), { target: { value: "2026-05-10" } });
		fireEvent.click(screen.getByTestId("pinned-date-next"));
		expect(screen.getByTestId("pinned-date-input")).toHaveValue("2026-05-11");
		fireEvent.change(screen.getByTestId("pinned-date-input"), { target: { value: "2026-05-12" } });
		fireEvent.click(screen.getByTestId("pinned-date-prev"));
		expect(screen.getByTestId("pinned-date-input")).toHaveValue("2026-05-11");
		fireEvent.change(screen.getByTestId("pinned-date-input"), { target: { value: "2026-05-12" } });
		fireEvent.click(screen.getByTestId("pinned-date-next"));
		expect(screen.getByTestId("pinned-date-input")).toHaveValue("2026-05-13");
		fireEvent.click(screen.getByTestId("toggle-pinned-day-trades"));
		expect(await screen.findByTestId("pinned-day-trades-zero")).toHaveTextContent("真实零成交");
		fireEvent.change(screen.getByTestId("pinned-date-input"), { target: { value: "2026-05-14" } });
		expect(screen.queryByTestId("pinned-day-fee-summary")).toBeNull();
		expect(screen.getByTestId("toggle-pinned-day-trades")).toBeDisabled();
		expect(reads).toEqual(["2026-05-13", "2026-05-13"]);
	});

	it.each([true, false])("retries pinned fills without inventing zero costs (saved bill: %s)", async (saved) => {
		let failOnce = true;
		const requests: string[] = [];
		server.use(
			http.get("*/api/v1/backtests/runs/:runId/nav", ({ params }) =>
				HttpResponse.json({
					data:
						params["runId"] === "run-base"
							? [
									{ trade_date: "2024-10-08", nav: 1.0 },
									{ trade_date: "2024-11-09", nav: 1.02 },
									{ trade_date: "2024-11-15", nav: 1.05 },
								]
							: [
									{ trade_date: "2024-10-08", nav: 1.0 },
									{ trade_date: "2024-11-09", nav: 1.015 },
									{ trade_date: "2024-11-15", nav: 1.04 },
								],
				}),
			),
			http.get("*/api/v1/backtests/runs/:runId/report", ({ params }) =>
				HttpResponse.json({
					data: {
						...baseReport(String(params["runId"])),
						fee_statement: saved ? SAVED_BILL : null,
					},
				}),
			),
			http.get("*/api/v1/backtests/runs/:runId/trades", ({ params }) => {
				requests.push(String(params["runId"]));
				if (params["runId"] === "run-base" && failOnce) {
					failOnce = false;
					return HttpResponse.json({ detail: "db locked" }, { status: 503 });
				}
				return HttpResponse.json({ data: [] });
			}),
		);

		render(
			<BacktestMultiRunCompare
				runs={[RUN_BASE, RUN_VAR]}
				initialBaselineId="run-base"
				initialVariantId="run-var"
				initialFromDate="2024-10-08"
				initialToDate="2024-11-15"
				initialPinnedDate="2024-11-09"
			/>,
			{ wrapper: createWrapper() },
		);

		await screen.findByTestId("compare-interval-diff-pp");
		fireEvent.click(screen.getByTestId("toggle-pinned-day-trades"));
		const retryBtn = await screen.findByRole("button", { name: "原地重试" });
		fireEvent.click(retryBtn);
		if (saved) {
			expect(await screen.findByTestId("pinned-day-fee-summary")).toHaveTextContent("0 笔");
		} else {
			expect(await screen.findByTestId("pinned-day-bills-missing")).toHaveTextContent("无法核对");
			expect(screen.queryByTestId("pinned-day-fee-summary")).not.toBeInTheDocument();
			expect(screen.queryByTestId("pinned-day-trades-zero")).not.toBeInTheDocument();
		}

		expect(requests.filter((x) => x === "run-var")).toHaveLength(1);
		expect(requests.filter((x) => x === "run-base")).toHaveLength(2);
		const panel = screen.getByTestId("pinned-day-trades-panel");
		fireEvent.keyDown(panel, { key: "Escape" });
		expect(panel).not.toBeInTheDocument();
		const trigger = screen.getByTestId("toggle-pinned-day-trades");
		await waitFor(() => expect(trigger).toHaveFocus());
		fireEvent.click(trigger);
		// Keyboard stepping moves pinned date cleanly
		const inspector = screen.getByTestId("pinned-date-inspector");
		fireEvent.keyDown(inspector, { key: "ArrowRight" });
		expect((screen.getByTestId("pinned-date-input") as HTMLInputElement).value).toBe("2024-11-15");
		fireEvent.keyDown(inspector, { key: "ArrowLeft" });
		expect((screen.getByTestId("pinned-date-input") as HTMLInputElement).value).toBe("2024-11-09");
		fireEvent.keyDown(inspector, { key: "Escape" });
		expect(screen.queryByTestId("pinned-day-trades-panel")).not.toBeInTheDocument();
	});

	it("supports Markdown/CSV export, drawdown toggle, baseline/variant switch, and common window dates on BacktestMultiRunCompare", async () => {
		const createObjectURLSpy = vi.spyOn(URL, "createObjectURL").mockReturnValue("blob:compare");
		const revokeObjectURLSpy = vi.spyOn(URL, "revokeObjectURL").mockImplementation(() => {});
		const clickSpy = vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {});

		server.use(
			http.get("*/api/v1/backtests/runs/:runId/nav", ({ params }) =>
				HttpResponse.json({
					data:
						params["runId"] === "run-base"
							? [
									{ trade_date: "2024-10-08", nav: 1.0 },
									{ trade_date: "2024-11-09", nav: 1.03 },
									{ trade_date: "2024-11-15", nav: 1.06 },
								]
							: [
									{ trade_date: "2024-10-08", nav: 1.0 },
									{ trade_date: "2024-11-09", nav: 1.01 },
									{ trade_date: "2024-11-15", nav: 1.04 },
								],
				}),
			),
			http.get("*/api/v1/backtests/runs/:runId/report", ({ params }) =>
				HttpResponse.json({ data: baseReport(String(params["runId"])) }),
			),
			http.get("*/api/v1/backtests/runs/:runId/benchmark", () =>
				HttpResponse.json({
					data: {
						run_id: "run-base",
						dates: ["2024-10-08", "2024-11-09", "2024-11-15"],
						navs: [1.0, 1.01, 1.02],
						benchmark_return: 0.02,
					},
				}),
			),
		);

		render(
			<BacktestMultiRunCompare
				runs={[{ ...RUN_BASE, benchmarkReturn: 2.0 }, RUN_VAR]}
				initialPinnedDate="2024-11-09"
			/>,
			{
				wrapper: createWrapper(),
			},
		);

		await screen.findByTestId("compare-interval-diff-pp");
		fireEvent.click(screen.getByLabelText("叠加水下回撤副图"));
		fireEvent.change(screen.getByTestId("compare-baseline-select"), { target: { value: "run-var" } });
		fireEvent.change(screen.getByTestId("compare-variant-select"), { target: { value: "run-base" } });
		fireEvent.click(screen.getByTestId("pinned-date-prev"));
		fireEvent.click(screen.getByTestId("pinned-date-next"));
		fireEvent.change(screen.getByTestId("pinned-date-input"), { target: { value: "2024-11-09" } });
		fireEvent.click(screen.getByRole("button", { name: "清除" }));
		fireEvent.click(screen.getByTestId("pinned-date-next"));
		fireEvent.change(screen.getByLabelText("开始"), { target: { value: "2024-10-08" } });
		fireEvent.change(screen.getByLabelText("结束"), { target: { value: "2024-11-15" } });
		await waitFor(() => expect(screen.getByRole("button", { name: "导出 Markdown" })).toBeEnabled());
		fireEvent.click(screen.getByRole("button", { name: "导出 Markdown" }));
		fireEvent.click(screen.getByRole("button", { name: "导出对比 CSV" }));
		expect(createObjectURLSpy).toHaveBeenCalledTimes(2);
		expect(revokeObjectURLSpy).toHaveBeenCalledTimes(2);

		// Toggle legend visibility
		const legendBtns = screen.getByTestId("multi-run-legend").querySelectorAll("button");
		if (legendBtns[0]) fireEvent.click(legendBtns[0]);
		if (legendBtns[1]) fireEvent.click(legendBtns[1]); // blocked as last visible run
		if (legendBtns[0]) fireEvent.click(legendBtns[0]); // restore

		createObjectURLSpy.mockRestore();
		revokeObjectURLSpy.mockRestore();
		clickSpy.mockRestore();
	});

	it("handles BacktestParameterSweep recipe loading, field edits, and API failure", async () => {
		server.use(
			http.get("*/api/v1/backtests/classic-recipes", () =>
				HttpResponse.json({
					data: [
						{
							recipe_id: "etf-slope-r2",
							title: "ETF 动量",
							description: "斜率乘以拟合度",
							expression: "ts_slope(etf.close, 20)",
							expression_template: "ts_slope(etf.close, {win})",
							asset_class: "etf",
							rebalance_freq: "weekly",
							price_mode: "next_open",
							top_k: 3,
							impact_y: 0.25,
							max_adv_participation: 0.05,
							sweep_param_x_name: "win",
							sweep_param_x_values: [10, 20],
							sweep_param_y_name: "top_k",
							sweep_param_y_values: [2, 3],
						},
					],
				}),
			),
			http.post("*/api/v1/backtests/parameter-sweep", () =>
				HttpResponse.json({ detail: "grid invalid" }, { status: 422 }),
			),
		);

		render(<BacktestParameterSweep />, { wrapper: createWrapper() });
		fireEvent.click(await screen.findByTestId("sweep-recipe-etf-slope-r2"));
		fireEvent.change(screen.getByLabelText("资产类别"), { target: { value: "stock" } });
		fireEvent.change(screen.getByLabelText("调仓频率"), { target: { value: "monthly" } });
		fireEvent.change(screen.getByLabelText("执行价模式"), { target: { value: "next_vwap" } });
		fireEvent.change(screen.getByLabelText("开始日"), { target: { value: "2022-01-01" } });
		fireEvent.change(screen.getByLabelText("结束日"), { target: { value: "2024-11-15" } });
		fireEvent.click(screen.getByTestId("sweep-run-btn"));
		expect(await screen.findByRole("alert")).toHaveTextContent("参数扫描失败");
	});

	it("opens Dual-Speed Launcher Sheet on BacktestListPage, edits Track 1 inputs, and switches to Track 2", async () => {
		server.use(
			http.get("*/api/v1/backtests/runs", () =>
				HttpResponse.json({
					data: [
						{
							run_id: "run-a",
							strategy_id: "etf_rot",
							strategy_version: "1",
							status: "completed",
							progress_pct: 100,
							completed_days: 30,
							total_days: 30,
							started_at: "2024-11-16T00:00:00Z",
						},
						{
							run_id: "run-b",
							strategy_id: "etf_rot",
							strategy_version: "2",
							status: "running",
							progress_pct: 40,
							completed_days: 12,
							total_days: 30,
							started_at: "2024-11-17T00:00:00Z",
						},
					],
				}),
			),
			http.post("*/api/v1/backtests/fast-screen", () =>
				HttpResponse.json({ detail: "fast screen unavailable" }, { status: 500 }),
			),
		);

		render(<BacktestListPage createForm={<div data-testid="track2-stub">Track 2 Form</div>} />, {
			wrapper: createWrapper(),
		});
		await screen.findByTestId("backtest-runs-table");

		// Select two runs to surface direct compare CTA
		fireEvent.click(screen.getByLabelText("加入对比 run-a"));
		fireEvent.click(screen.getByLabelText("加入对比 run-b"));
		expect(screen.getByTestId("enter-compare-tab-link")).toBeInTheDocument();

		// Open Track 1 launcher, edit fields, submit, then switch to Track 2
		fireEvent.click(screen.getByTestId("open-dual-speed-launcher"));
		fireEvent.change(screen.getByLabelText("信号表达式"), { target: { value: "cs_rank(etf.close)" } });
		fireEvent.change(screen.getByLabelText("平方根冲击系数 Y"), { target: { value: "0.35" } });
		fireEvent.change(screen.getByLabelText("单日最大 ADV 参与率"), { target: { value: "0.08" } });
		fireEvent.click(screen.getByTestId("track1-submit-btn"));
		expect(await screen.findByRole("alert")).toHaveTextContent("Track 1 初筛失败");

		fireEvent.click(screen.getByTestId("launcher-tab-track2"));
		expect(screen.getByTestId("track2-stub")).toBeInTheDocument();
		fireEvent.click(screen.getByTestId("launcher-tab-track1"));
	});

	it("renders BacktestPage in-progress StageProgressBar with cancel, independent compareTab mark, and caliber sheet", async () => {
		markIndependentCompareTab(false);
		let cancelled = false;
		server.use(
			http.get("*/api/v1/backtests/runs/run-progress", () =>
				HttpResponse.json({
					data: {
						run_id: "run-progress",
						strategy_id: "etf_rot",
						strategy_version: "2",
						status: cancelled ? "cancelled" : "running",
						progress_pct: 55,
						current_step: "simulating_days",
						completed_days: 15,
						total_days: 30,
						started_at: "2024-11-16T00:00:00Z",
					},
				}),
			),
			http.post("*/api/v1/backtests/runs/run-progress/cancel", () => {
				cancelled = true;
				return HttpResponse.json({ data: { run_id: "run-progress", status: "cancelled" } });
			}),
			http.get("*/api/v1/backtests/runs/run-progress/request", () =>
				HttpResponse.json({ data: { run_id: "run-progress", request: {} } }),
			),
		);

		render(<BacktestPage routeSearch={{ tab: "sweep", compareTab: "1" }} />, { wrapper: createWrapper() });

		expect(await screen.findByTestId("backtest-live-progress")).toHaveTextContent("15 / 30 交易日");
		expect(isIndependentCompareTab()).toBe(true);
		expect(await screen.findByTestId("backtest-parameter-sweep")).toBeInTheDocument();

		// Open caliber popover sheet
		fireEvent.click(screen.getByTestId("backtest-caliber-popover-trigger"));
		expect(await screen.findByText("运行口径明细与原始身份")).toBeInTheDocument();
		fireEvent.keyDown(document, { key: "Escape" });

		// Cancel in-progress run
		fireEvent.click(screen.getByTestId("backtest-live-progress-cancel"));
		await waitFor(() => expect(cancelled).toBe(true));
		markIndependentCompareTab(false);
	});

	it("avoids stray zero in parseNumberList and runs Walk-Forward OOS + Capacity Curve on BacktestParameterSweep", async () => {
		expect(parseNumberList("", [10, 20])).toEqual([10, 20]);
		expect(parseNumberList("10, 20, ", [5])).toEqual([10, 20]);

		server.use(
			http.post("*/api/v1/backtests/walk-forward", () =>
				HttpResponse.json({
					data: {
						folds: [
							{
								fold_index: 0,
								train_start: "2021-01-04",
								train_end: "2022-01-04",
								test_start: "2022-01-12",
								test_end: "2022-07-12",
								best_params: { win: 20 },
								in_sample_sharpe: 1.5,
								out_of_sample_sharpe: 1.1,
								out_of_sample_annual_return_pct: 12.4,
								out_of_sample_max_drawdown_pct: -6.2,
							},
						],
						oos_sharpe_mean: 1.1,
						oos_sharpe_median: 1.1,
						oos_positive_fold_ratio: 1.0,
						is_oos_sharpe_ratio: 0.73,
						combined_oos_return_pct: 12.4,
						combined_oos_sharpe: 1.1,
						elapsed_ms: 210,
						dsr: {
							observed_sharpe: 1.1,
							expected_max_sharpe: 0.6,
							sharpe_std_error: 0.2,
							deflated_sharpe_prob: 0.96,
							n_trials: 5,
							n_observations: 122,
							skewness: 0,
							excess_kurtosis: 0,
							is_statistically_significant: true,
						},
					},
				}),
			),
			http.post("*/api/v1/backtests/capacity-curve", () =>
				HttpResponse.json({
					data: {
						points: [
							{
								capital_cny: 500_000,
								annual_return_pct: 16.2,
								sharpe: 1.52,
								max_drawdown_pct: -6.5,
								cost_drag_pct: 0.22,
								adv_capped_orders: 0,
							},
							{
								capital_cny: 20_000_000,
								annual_return_pct: 11.4,
								sharpe: 1.02,
								max_drawdown_pct: -8.9,
								cost_drag_pct: 1.85,
								adv_capped_orders: 9,
							},
						],
						elapsed_ms: 180,
					},
				}),
			),
		);

		render(<BacktestParameterSweep />, { wrapper: createWrapper() });
		fireEvent.click(screen.getByTestId("sweep-walk-forward-btn"));
		expect(await screen.findByTestId("sweep-walk-forward-result")).toHaveTextContent("1.10");

		fireEvent.click(screen.getByTestId("sweep-capacity-btn"));
		expect(await screen.findByTestId("sweep-capacity-result")).toHaveTextContent("2000 万");
	});

	it("surfaces Compare run-load error with retry and keeps ?compareTab=1 isolated from primary Today snapshot", async () => {
		window.localStorage.clear();
		markIndependentCompareTab(false);
		saveRecentResearchSnapshot({
			title: "主标签受保护快照",
			kind: "backtest",
			href: "/research/backtests",
			dateRange: "2024-01-01 → 2024-12-31",
			baselineLabel: "A",
			variantLabel: "B",
			dates: [],
			baselineValues: [],
			variantValues: [],
		});

		server.use(
			http.get("*/api/v1/backtests/runs/run-progress", () =>
				HttpResponse.json({
					data: {
						run_id: "run-progress",
						strategy_id: "etf_rot",
						strategy_version: "1",
						status: "completed",
						progress_pct: 100,
						completed_days: 30,
						total_days: 30,
						started_at: "2024-11-16T00:00:00Z",
					},
				}),
			),
			http.get("*/api/v1/backtests/runs/missing-run", () =>
				HttpResponse.json({ detail: "run missing" }, { status: 404 }),
			),
			http.get("*/api/v1/backtests/runs/run-progress/report", () =>
				HttpResponse.json({ data: baseReport("run-progress") }),
			),
			http.get("*/api/v1/backtests/runs/run-progress/request", () =>
				HttpResponse.json({ data: { run_id: "run-progress", request: {} } }),
			),
		);

		render(<BacktestPage routeSearch={{ tab: "compare", runs: "run-progress,missing-run", compareTab: "1" }} />, {
			wrapper: createWrapper(),
		});

		expect(await screen.findByTestId("compare-runs-load-error")).toHaveTextContent("missing-run");
		expect(JSON.parse(window.localStorage.getItem(RECENT_RESEARCH_STORAGE_KEY) ?? "{}").title).toBe("主标签受保护快照");
		markIndependentCompareTab(false);
	});
});

describe("运行进度只采信当前任务", () => {
	const path = "*/api/v1/backtests/runs/run-progress";
	function run(status: string, step: string, done: number, total: number) {
		return HttpResponse.json({
			data: {
				run_id: "run-progress",
				strategy_id: "etf_rot",
				strategy_version: "2",
				status,
				progress_pct: 96,
				current_step: step,
				completed_days: done,
				total_days: total,
				started_at: "2024-11-16T00:00:00Z",
				report_state: "missing",
			},
		});
	}
	function open() {
		return render(<BacktestPage routeSearch={{ tab: "sweep" }} />, { wrapper: createWrapper() });
	}
	it.each([
		["pending", "", 0, 30, "等待调度", "0%", 0],
		["running", "", 0, 0, "阶段未记录", null, 0],
		["running", "simulating_days", 15, 30, "逐日撮合", "50%", 2],
		["running", "computing_tearsheet", 30, 30, "生成报告", null, 3],
		["running", "publishing_report", 30, 30, "保存报告", null, 4],
	] as const)("按回执呈现 %s %s", async (status, step, n, total, label, percent, done) => {
		server.use(http.get(path, () => run(status, step, n, total)));
		open();
		const panel = await screen.findByTestId("backtest-live-progress");
		expect(panel).toHaveTextContent(label);
		expect(panel.querySelectorAll('[data-step-state="done"]')).toHaveLength(done);
		if (percent) expect(panel).toHaveTextContent(percent);
		else expect(panel).not.toHaveTextContent("%");
	});

	it.each([409, 0])("取消响应 %s 后复核同一运行，不自行重发", async (code) => {
		let cancels = 0;
		let afterCancel = 0;
		server.use(
			http.get(path, () => {
				if (cancels) afterCancel++;
				return cancels ? run("completed", "completed", 30, 30) : run("running", "computing_tearsheet", 30, 30);
			}),
			http.post(path + "/cancel", () => {
				cancels++;
				return code
					? HttpResponse.json({ error_code: "RUN_COMPLETED", detail: "completed" }, { status: code })
					: HttpResponse.error();
			}),
		);
		open();
		fireEvent.click(await screen.findByTestId("backtest-live-progress-cancel"));
		await waitFor(() => expect(afterCancel).toBe(1));
		await waitFor(() => expect(screen.queryByTestId("backtest-live-progress")).not.toBeInTheDocument());
		expect(cancels).toBe(1);
	});

	it("刷新中断保留最近一次进度、时间和原地重查", async () => {
		let disconnected = false;
		server.use(
			http.get(path, () =>
				disconnected
					? HttpResponse.json({ detail: "down" }, { status: 503 })
					: run("running", "simulating_days", 15, 30),
			),
			http.post(path + "/cancel", () => {
				disconnected = true;
				return HttpResponse.error();
			}),
		);
		open();
		fireEvent.click(await screen.findByTestId("backtest-live-progress-cancel"));
		expect(await screen.findByText(/上次确认/u)).toHaveTextContent("上海");
		expect(screen.getByText(/取消结果待核实/u)).toBeInTheDocument();
		expect(screen.getByText(/15 \/ 30 交易日/u)).toBeInTheDocument();
		disconnected = false;
		fireEvent.click(screen.getByRole("button", { name: "重试回测运行" }));
		await waitFor(() => expect(screen.queryByText(/上次确认/u)).not.toBeInTheDocument());
	});

	it("成交页签订阅详情已有进度，不启动额外请求", async () => {
		let reads = 0;
		server.use(
			http.get(path, () => {
				reads++;
				return run("running", "simulating_days", 15, 30);
			}),
			http.get(path + "/audit", () => HttpResponse.json({ detail: "not ready" }, { status: 404 })),
		);
		render(<BacktestPage routeSearch={{ tab: "trades" }} />, { wrapper: createWrapper() });
		await screen.findByTestId("backtest-live-progress");
		await new Promise((resolve) => setTimeout(resolve, 200));
		expect(reads).toBe(1);
	});

	it("慢于轮询周期时仅有一个在途，离开停止读取，不发送取消", async () => {
		let reads = 0,
			active = 0,
			peak = 0,
			aborted = 0,
			cancels = 0;
		let firstFinished = 0;
		let secondStarted = 0;
		let release: () => void = () => undefined;
		const pending = new Promise<void>((resolve) => {
			release = resolve;
		});
		server.use(
			http.get(path, async ({ request }) => {
				const index = ++reads;
				peak = Math.max(peak, ++active);
				request.signal.addEventListener(
					"abort",
					() => {
						aborted++;
					},
					{ once: true },
				);
				if (index === 1) {
					await new Promise((resolve) => setTimeout(resolve, 750));
					firstFinished = performance.now();
				} else {
					if (index === 2) secondStarted = performance.now();
					await pending;
				}
				active--;
				return run("running", "simulating_days", 15, 30);
			}),
			http.post(path + "/cancel", () => {
				cancels++;
				return HttpResponse.error();
			}),
		);
		const view = open();
		try {
			await screen.findByTestId("backtest-live-progress", {}, { timeout: 5000 });
			await waitFor(() => expect(reads).toBeGreaterThanOrEqual(2), { timeout: 5000 });
			await new Promise((resolve) => setTimeout(resolve, 2150));
			expect([reads, peak]).toEqual([2, 1]);
			expect(secondStarted - firstFinished).toBeGreaterThanOrEqual(1900);
			view.unmount();
			await waitFor(() => expect(aborted).toBeGreaterThan(0));
			expect(cancels).toBe(0);
		} finally {
			release();
		}
	}, 15000);
});
