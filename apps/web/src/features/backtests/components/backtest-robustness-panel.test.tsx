import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { HttpResponse, http } from "msw";
import { createElement, type ReactNode } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { useQueryClockStore } from "@/features/shell";
import { server } from "@/test/setup-msw";
import * as robustnessApi from "../api/backtest-robustness";
import { BacktestPage } from "./backtest-page";

vi.mock("@/components/chart", () => ({
	ChartCockpit: () => createElement("div", { "data-testid": "chart-cockpit-stub" }),
}));

vi.mock("@tanstack/react-router", async () => {
	const actual = await vi.importActual<typeof import("@tanstack/react-router")>("@tanstack/react-router");
	return { ...actual, useParams: () => ({ id: "bt-001" }) };
});

function renderWithQuery(ui: ReactNode) {
	const qc = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
	return render(<QueryClientProvider client={qc}>{ui}</QueryClientProvider>);
}

describe("Stage N4 Backtest Robustness 3-Pack (Rebalance Luck, Cost Sensitivity SVG & 10-Day Block Bootstrap)", () => {
	beforeEach(() => {
		vi.restoreAllMocks();
		useQueryClockStore.getState().reset();
		server.use(
			http.get("/api/v1/backtests/runs/bt-001", () =>
				HttpResponse.json({
					data: {
						run_id: "bt-001",
						strategy_id: "seed_smallcap_alpha",
						strategy_version: "2",
						mode: "backtest",
						status: "completed",
						started_at: "2026-10-01T09:00:00Z",
						completed_at: "2026-10-01T09:05:00Z",
						error_message: "",
						parent_run_id: "",
						benchmark_return: 0.082,
						progress_pct: 100,
						current_step: "completed",
						completed_days: 244,
						total_days: 244,
					},
				}),
			),
			http.get("/api/v1/backtests/runs/bt-001/report", () =>
				HttpResponse.json({
					data: {
						run_id: "bt-001",
						period: { start: "2025-01-01", end: "2025-12-31" },
						initial_cash: 1_000_000,
						final_nav: 1.182,
						rebalance_freq: "weekly",
						nav_series: null,
						alpha_stats: {
							annualized_return: 18.2,
							annualized_volatility: 11.0,
							sharpe_ratio: 1.65,
							sortino_ratio: 2.1,
							max_drawdown: -10.4,
							max_drawdown_duration_days: 24,
							calmar_ratio: 1.75,
							information_ratio: 0.72,
							tracking_error: 6.1,
							beta: 0.85,
							alpha_annualized: 10.0,
							total_turnover: 3.1,
							avg_turnover_per_rebalance: 0.25,
							total_fees: 1200,
							net_return_after_cost: 17.5,
							cost_drag: 0.7,
						},
					},
				}),
			),
			http.get("/api/v1/backtests/runs/bt-001/nav", () =>
				HttpResponse.json({
					data: [
						{ trade_date: "2025-01-02", nav: 1 },
						{ trade_date: "2025-12-31", nav: 1.182 },
					],
				}),
			),
			http.get("/api/v1/backtests/runs/bt-001/benchmark", () =>
				HttpResponse.json({
					data: { run_id: "bt-001", dates: ["2025-01-02", "2025-12-31"], navs: [1, 1.082], benchmark_return: 8.2 },
				}),
			),
		);
	});

	it("lazy-loads BacktestRobustnessPanel tab and runs Rebalance-Timing Luck Matrix, Cost Sensitivity SVG curve & 10-Day Block Bootstrap", async () => {
		const user = userEvent.setup();
		const timingSpy = vi.spyOn(robustnessApi, "runRebalanceTimingSensitivity");
		const costSpy = vi.spyOn(robustnessApi, "runCostSensitivity");
		const bootstrapSpy = vi.spyOn(robustnessApi, "runBlockBootstrap");

		renderWithQuery(<BacktestPage />);

		// Open Robustness 3-Pack tab inside BacktestPage
		const tabBtn = await screen.findByTestId("backtest-tab-robustness");
		await user.click(tabBtn);
		const panel = await screen.findByTestId("backtest-robustness-panel");
		expect(panel).toBeInTheDocument();

		// 1. Run Rebalance-Timing Luck Matrix (Mon-Fri 5 slots)
		fireEvent.click(screen.getByTestId("robustness-run-timing"));
		await waitFor(() => expect(timingSpy).toHaveBeenCalledTimes(1));
		expect(timingSpy.mock.calls[0]?.[0]).toMatchObject({
			strategyId: "seed_smallcap_alpha",
			slots: [0, 1, 2, 3, 4],
		});
		const timingResult = await screen.findByTestId("robustness-timing-result");
		expect(timingResult).toHaveTextContent("周一");
		expect(timingResult).toHaveTextContent("周五");
		expect(timingResult).toHaveTextContent("0.14");
		expect(screen.getByTestId("robustness-timing-grade-badge")).toHaveTextContent("稳健");

		// 2. Run Cost Multiplier Sensitivity Curve (1x / 1.5x / 2x / 3x pure SVG + breakeven)
		fireEvent.click(screen.getByTestId("robustness-run-cost"));
		await waitFor(() => expect(costSpy).toHaveBeenCalledTimes(1));
		expect(costSpy.mock.calls[0]?.[0]).toMatchObject({
			multipliers: [1.0, 1.5, 2.0, 3.0],
		});
		const costResult = await screen.findByTestId("robustness-cost-result");
		expect(costResult.querySelector("svg")).not.toBeNull();
		expect(costResult).toHaveTextContent("4.85×");
		expect(costResult).toHaveTextContent("1.5×");
		expect(costResult).toHaveTextContent("3×");

		// 3. Run 10-Day Block Bootstrap Monte Carlo with deterministic seed
		fireEvent.change(screen.getByLabelText("随机种子 (Seed)"), { target: { value: "2026" } });
		fireEvent.click(screen.getByTestId("robustness-run-bootstrap"));
		await waitFor(() => expect(bootstrapSpy).toHaveBeenCalledTimes(1));
		expect(bootstrapSpy.mock.calls[0]?.[0]).toMatchObject({
			runId: "bt-001",
			blockSize: 10,
			nSamples: 1000,
			seed: 2026,
		});
		const bootResult = await screen.findByTestId("robustness-bootstrap-result");
		expect(bootResult).toHaveTextContent("11.6%");
		expect(bootResult).toHaveTextContent("18.4%");
		expect(bootResult).toHaveTextContent("23.1%");
		expect(bootResult).toHaveTextContent("17.9%");
		expect(bootResult).toHaveTextContent("38.6%");
		expect(bootResult).toHaveTextContent("47.2%");
	});

	it("surfaces role=alert errors and clamps endDate under historical QueryClock mode", async () => {
		const user = userEvent.setup();
		useQueryClockStore.getState().setLiveBoundary("2026-10-15", "POST_CLOSE");
		useQueryClockStore.getState().enterHistorical("2025-09-30", "POST_CLOSE");
		const timingSpy = vi
			.spyOn(robustnessApi, "runRebalanceTimingSensitivity")
			.mockRejectedValueOnce(new Error("timing backend failed"));

		renderWithQuery(<BacktestPage />);
		await user.click(await screen.findByTestId("backtest-tab-robustness"));
		await screen.findByTestId("backtest-robustness-panel");

		fireEvent.click(screen.getByTestId("robustness-run-timing"));
		expect(await screen.findByTestId("robustness-timing-error")).toHaveTextContent("timing backend failed");
		expect(timingSpy.mock.calls[0]?.[0].asOfDate).toBe("2025-09-30");
		expect(timingSpy.mock.calls[0]?.[0].endDate).toBe("2025-09-30");
	});

	it("supports Run-All button, DSL override & context inputs, interpolated breakeven SVG line, luck_sensitive grade & cost/bootstrap errors", async () => {
		const { BacktestRobustnessPanel } = await import("./backtest-robustness-panel");

		const timingSpy = vi.spyOn(robustnessApi, "runRebalanceTimingSensitivity").mockResolvedValueOnce({
			strategyId: null,
			rebalanceFreq: "monthly",
			slots: [
				{
					slotIndex: 0,
					weekdayLabel: "周一",
					annualReturnPct: 22.0,
					totalReturnPct: 45.0,
					sharpe: 1.8,
					maxDrawdownPct: -8.0,
					calmar: 2.75,
					totalTurnover: 2.5,
					rebalanceCount: 24,
					navPreview: [1, 1.45],
				},
				{
					slotIndex: 4,
					weekdayLabel: "周五",
					annualReturnPct: 9.0,
					totalReturnPct: 18.0,
					sharpe: 0.72,
					maxDrawdownPct: -14.2,
					calmar: 0.63,
					totalTurnover: 2.8,
					rebalanceCount: 24,
					navPreview: [1, 1.18],
				},
			],
			sharpeMean: 1.26,
			sharpeStd: 0.54,
			sharpeMin: 0.72,
			sharpeMax: 1.8,
			sharpeRange: 1.08,
			annualReturnMeanPct: 15.5,
			annualReturnStdPct: 6.5,
			annualReturnRangePct: 13.0,
			maxDrawdownWorstPct: -14.2,
			bestSlotIndex: 0,
			worstSlotIndex: 4,
			robustnessGrade: "luck_sensitive",
			assessmentNote: "调仓日运气偏差显著。",
			elapsedMs: 310,
		});
		const costSpy = vi
			.spyOn(robustnessApi, "runCostSensitivity")
			.mockResolvedValueOnce({
				strategyId: null,
				points: [
					{
						multiplier: 1.0,
						baseSlippageBps: 2,
						impactY: 0.25,
						totalReturnPct: 20,
						annualReturnPct: 10,
						sharpe: 0.9,
						maxDrawdownPct: -10,
						calmar: 1.0,
						totalTurnover: 3,
						totalFees: 1000,
						totalSlippage: 400,
						costDragPct: 0.4,
						navPreview: [1, 1.2],
					},
					{
						multiplier: 3.0,
						baseSlippageBps: 6,
						impactY: 0.75,
						totalReturnPct: -5,
						annualReturnPct: -2.5,
						sharpe: -0.25,
						maxDrawdownPct: -15,
						calmar: -0.17,
						totalTurnover: 3,
						totalFees: 1000,
						totalSlippage: 1200,
						costDragPct: 1.2,
						navPreview: [1, 0.95],
					},
				],
				breakevenCostMultiple: 2.1,
				breakevenStatus: "interpolated",
				baselineSharpe: 0.9,
				worstSharpe: -0.25,
				elapsedMs: 280,
			})
			.mockRejectedValueOnce(new Error("cost engine error"));
		const bootstrapSpy = vi
			.spyOn(robustnessApi, "runBlockBootstrap")
			.mockRejectedValueOnce(new Error("bootstrap engine error"));

		const originalRO = globalThis.ResizeObserver;
		const disconnect = vi.fn();
		globalThis.ResizeObserver = class MockRO {
			observe() {}
			unobserve() {}
			disconnect() {
				disconnect();
			}
		} as unknown as typeof ResizeObserver;
		const rectSpy = vi.spyOn(HTMLElement.prototype, "getBoundingClientRect").mockReturnValue({
			width: 420,
			height: 200,
			top: 0,
			left: 0,
			bottom: 200,
			right: 420,
			x: 0,
			y: 0,
			toJSON: () => ({}),
		} as DOMRect);
		try {
			const rendered = renderWithQuery(
				<BacktestRobustnessPanel
					runId="bt-001"
					strategyId="strat-x"
					defaultStartDate="2024-01-01"
					defaultEndDate="2025-12-31"
					defaultRebalanceFreq="daily"
				/>,
			);

			fireEvent.change(screen.getByLabelText("策略 ID"), { target: { value: "" } });
			fireEvent.change(screen.getByLabelText("开始日"), { target: { value: "2024-06-01" } });
			fireEvent.change(screen.getByLabelText("结束日"), { target: { value: "2025-11-30" } });
			fireEvent.change(screen.getByLabelText("资产类别"), { target: { value: "etf" } });
			fireEvent.change(screen.getByLabelText("调仓频率"), { target: { value: "monthly" } });
			fireEvent.change(screen.getByLabelText("成交价口径"), { target: { value: "next_vwap" } });
			fireEvent.change(screen.getByLabelText(/可选覆盖 DSL 表达式/), {
				target: { value: "ts_slope(etf.close, 20)" },
			});
			fireEvent.change(screen.getByLabelText("块长 (日)"), { target: { value: "15" } });
			fireEvent.change(screen.getByLabelText("重采样次数"), { target: { value: "500" } });

			fireEvent.click(screen.getByTestId("robustness-run-all"));
			await waitFor(() => {
				expect(timingSpy).toHaveBeenCalledTimes(1);
				expect(costSpy).toHaveBeenCalledTimes(1);
				expect(bootstrapSpy).toHaveBeenCalledTimes(1);
			});

			expect(timingSpy.mock.calls[0]?.[0]).toMatchObject({
				expression: "ts_slope(etf.close, 20)",
				assetClass: "etf",
				rebalanceFreq: "monthly",
				priceMode: "next_vwap",
			});
			expect(await screen.findByTestId("robustness-timing-grade-badge")).toHaveTextContent("运气敏感");
			expect(await screen.findByTestId("robustness-cost-result")).toHaveTextContent("2.10×");
			expect(screen.getByTestId("robustness-cost-result")).toHaveTextContent("区间内盈亏平衡");
			expect(await screen.findByTestId("robustness-bootstrap-error")).toHaveTextContent("bootstrap engine error");

			// Trigger cost error on second click
			fireEvent.click(screen.getByTestId("robustness-run-cost"));
			expect(await screen.findByTestId("robustness-cost-error")).toHaveTextContent("cost engine error");
			rendered.unmount();
			expect(disconnect).toHaveBeenCalled();
		} finally {
			rectSpy.mockRestore();
			globalThis.ResizeObserver = originalRO;
		}
	});
});
