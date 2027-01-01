import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { HttpResponse, http } from "msw";
import { describe, expect, it, vi } from "vitest";
import "@/test/setup-msw";
import { server } from "@/test/setup-msw";
import type { PortfolioRiskOverviewResponse } from "../../api/risk";
import { RiskPage } from "./risk-page";
import { RiskTailSection } from "./risk-tail-section";

function buildOverview(dailyReturns: number[], sampleDays: number): PortfolioRiskOverviewResponse {
	return {
		phase: "POST_CLOSE",
		lake_generation_id: 0,
		as_of_date: "2026-06-05",
		account_id: "manual-main",
		account_state: "ready",
		is_valuation_complete: true,
		total_equity: 250_000,
		cash_weight: 0.25,
		position_count: 4,
		top1_weight: 0.25,
		top3_weight: 0.6,
		top5_weight: 0.75,
		hhi: 0.19,
		scenario_var_status: "uncomputed",
		funding_state: "funded_positive_cash",
		ledger_event_count: 5,
		ledger_hash: "mock-ledger-hash",
		missing_price_instruments: [],
		unclassified_industry_count: 0,
		unclassified_industry_weight: 0,
		realized_drawdown_min_days: 20,
		realized_account_max_drawdown_rate: -0.06,
		realized_account_observation_days: 90,
		max_drawdown_rate: -0.06,
		annualized_volatility_rate: 0.174,
		var_95_daily_rate: -0.019,
		industry_exposures: [],
		market_cap_exposures: [],
		factor_health: [],
		crowding_alerts: [
			{
				code: "CROWDING_CORR",
				severity: "warning",
				title: "高相关性集中",
				detail: "前两大持仓 120 日相关系数 0.84",
				metric_value: 0.84,
				threshold: 0.8,
			},
		],
		current_holdings_simulated_120d_risk: {
			label: "120日现仓回推",
			window_days: 120,
			min_days: 2,
			moments_min_days: 4,
			adjustment_min_days: 20,
			sample_days: sampleDays,
			max_drawdown_rate: -0.082,
			annualized_volatility_rate: 0.174,
			var_95_daily_rate: -0.019,
			cvar_95_daily_rate: -0.026,
			var_99_daily_rate: -0.031,
			cvar_99_daily_rate: -0.038,
			cornish_fisher_var_95_rate: -0.022,
			return_skewness: -0.35,
			return_excess_kurtosis: 1.42,
			daily_return_rates: dailyReturns,
		},
	};
}

describe("RiskTailSection", () => {
	it.each([
		["insufficient_history", 23, -0.0075, "-0.75%", "实绩可算", "现仓收益不足"],
		["ready", 6, null, "—", "实绩样本不足", "现仓模拟可算"],
		["ready", 19, null, "—", "实绩样本不足", "现仓模拟可算"],
		["ready", 20, 0, "0.00%", "实绩可算", "现仓模拟可算"],
	] as const)("separates %s from %i observed equity days", async (state, days, dd, value, real, tail) => {
		const base = buildOverview([], state === "ready" ? 120 : 0);
		server.use(
			http.get("/api/v1/portfolio/accounts", () =>
				HttpResponse.json({ data: { accounts: [{ account_id: "manual-main", account_name: "主账户" }] } }),
			),
			http.get("/api/v1/portfolio/risk/overview", () =>
				HttpResponse.json({
					data: {
						...base,
						account_state: state,
						realized_account_observation_days: days,
						realized_account_max_drawdown_rate: dd,
						current_holdings_simulated_120d_risk: {
							...base.current_holdings_simulated_120d_risk,
							max_drawdown_rate: state === "ready" ? 0 : null,
						},
					},
				}),
			),
		);
		render(
			<QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
				<RiskPage initialAccountId="manual-main" initialAsOfDate="2026-06-05" initialPhase="POST_CLOSE" />
			</QueryClientProvider>,
		);
		const msg = await screen.findByTestId("risk-account-state-banner");
		expect(msg).toHaveTextContent(real);
		expect(msg).toHaveTextContent(tail);
		expect(screen.getByTestId("risk-realized-drawdown")).toHaveTextContent(value);
		expect(screen.getByTestId("risk-realized-drawdown")).toHaveTextContent(`观测 ${days} / 20 日`);
	});

	it("names the independent window, moment and adjustment limits", () => {
		const base = buildOverview([0, 0], 2);
		render(
			<RiskTailSection
				overview={{
					...base,
					current_holdings_simulated_120d_risk: {
						...base.current_holdings_simulated_120d_risk,
						return_skewness: null,
						return_excess_kurtosis: null,
						cornish_fisher_var_95_rate: null,
					},
				}}
			/>,
		);
		const group = screen.getByTestId("risk-simulated-120d");
		expect(group).toHaveTextContent("窗口未满");
		expect(group).toHaveTextContent("偏度与峰度至少 4 日");
		expect(group).toHaveTextContent("修正 VaR 至少 20 日");
	});
	it("renders real FatTailHistogram when backend provides >= 5 daily_return_rates", () => {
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
			const returns = [-0.035, -0.022, -0.014, -0.008, -0.002, 0.003, 0.007, 0.012, 0.018, 0.025];
			const { unmount } = render(
				<RiskTailSection overview={buildOverview(Array.from({ length: 12 }, () => returns).flat(), 120)} />,
			);
			expect(screen.getByTestId("risk-simulated-120d")).toHaveTextContent("120 / 120 段");
			expect(screen.getByTestId("fat-tail-histogram")).toBeInTheDocument();
			const bin0 = screen.getByTestId("fat-tail-bin-0");
			fireEvent.click(bin0);
			fireEvent.keyDown(bin0, { key: "ArrowRight" });
			expect(screen.getByTestId("fat-tail-bin-1")).toHaveAttribute("aria-selected", "true");
			expect(screen.getByTestId("risk-crowding-alerts")).toHaveTextContent("高相关性集中");
			unmount();
			expect(disconnect).toHaveBeenCalledTimes(1);
		} finally {
			rectSpy.mockRestore();
			globalThis.ResizeObserver = originalRO;
		}
	});

	it("omits FatTailHistogram when sample_days is 0 and never synthesizes fake returns", () => {
		render(<RiskTailSection overview={buildOverview([], 0)} />);
		expect(screen.getByTestId("risk-simulated-120d")).toHaveTextContent("样本不足");
		expect(screen.queryByTestId("fat-tail-histogram")).toBeNull();
	});

	it("renders stale plan_version warning banner on RiskPage and clears it when user accepts latest version", async () => {
		server.use(
			http.get("/api/v1/portfolio/accounts", () =>
				HttpResponse.json({ data: { accounts: [{ account_id: "manual-main", account_name: "主账户" }] } }),
			),
			http.get("/api/v1/portfolio/risk/overview", () =>
				HttpResponse.json({ data: buildOverview([-0.01, 0.01, 0.02, -0.005, 0.003], 120) }),
			),
			http.get("/api/v1/portfolio/signal-plans", () =>
				HttpResponse.json({
					data: {
						ledger_hash: "mock-ledger-hash",
						plans: [
							{
								plan_id: "plan-stale-1",
								account_id: "manual-main",
								signal_date: "2026-06-05",
								basis_close_date: "2026-06-04",
								earliest_executable_date: "2026-06-05",
								instrument_id: 603501,
								side: "sell",
								planned_shares: 700,
								plan_price: "60.00",
								stop_price: "55.00",
								target_price: "70.00",
								risk_1r: "3500.00",
								plan_version: 3,
								status: "partially_booked",
								confirmed_pending: null,
								legs: [],
								stopped_remaining_shares: 0,
								progress: {
									planned_shares: 700,
									booked_shares: 300,
									confirmed_pending_shares: 0,
									remaining_shares: 400,
									stopped_remaining_shares: 0,
									actionable_remaining_shares: 400,
									active_leg_count: 1,
									total_leg_count: 1,
									progress_label: "已登记 300 / 700 股 · 余 400 股",
									status: "partially_booked",
								},
								created_at: "2026-06-05T01:00:00Z",
								updated_at: "2026-06-05T02:00:00Z",
							},
						],
					},
				}),
			),
		);
		const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
		render(
			<QueryClientProvider client={qc}>
				<RiskPage
					initialAccountId="manual-main"
					initialSignalDate="2026-06-05"
					initialPlanId="plan-stale-1"
					initialPlanVersion={2}
				/>
			</QueryClientProvider>,
		);
		const banner = await screen.findByTestId("risk-stale-plan-version");
		expect(banner).toHaveTextContent("v2 已过期");
		fireEvent.click(screen.getByRole("button", { name: "采用最新版本 v3" }));
		await waitFor(() => expect(screen.queryByTestId("risk-stale-plan-version")).not.toBeInTheDocument());
		server.resetHandlers();
	});
});
