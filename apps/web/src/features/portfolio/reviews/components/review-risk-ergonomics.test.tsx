import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, fireEvent, render, screen, within } from "@testing-library/react";
import { HttpResponse, http } from "msw";
import type { ReactNode } from "react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { ExecutionAlphaWaterfall } from "@/components/data";
import { server } from "@/test/setup-msw";
import { fetchReviewCockpit } from "../../api/review-cockpit";
import { RiskPage } from "../../risk/components/risk-page";
import { buildReviewMarkdown } from "../model/review-view-model";
import { ReviewCockpitPage } from "./review-cockpit-page";

vi.mock("@/components/chart", async () => {
	const actual = await vi.importActual<typeof import("@/components/chart")>("@/components/chart");
	return {
		...actual,
		ChartCockpit: ({ ariaLabel }: { readonly ariaLabel?: string }) => (
			<section data-testid="mock-chart-cockpit" aria-label={ariaLabel} />
		),
	};
});

vi.mock("@tanstack/react-router", async () => {
	const actual = await vi.importActual<typeof import("@tanstack/react-router")>("@tanstack/react-router");
	return {
		...actual,
		Link: ({ children, to, ...props }: { children: ReactNode; to: string; [key: string]: unknown }) => (
			<a href={to} {...props}>
				{children}
			</a>
		),
	};
});

function createWrapper() {
	const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
	return ({ children }: { children: ReactNode }) => (
		<QueryClientProvider client={client}>{children}</QueryClientProvider>
	);
}

afterEach(() => {
	server.resetHandlers();
	vi.restoreAllMocks();
});

describe("Review Cockpit, 8-Step Unified SVG Waterfall & Risk Honest Boundaries (Stage N1C)", () => {
	it("renders 8-step closed ExecutionAlphaWaterfall with unified SVG hitboxes (no separate CSS overlay) and short non-overlapping axis labels", () => {
		const onSelectLeg = vi.fn();
		render(
			<ExecutionAlphaWaterfall
				modelReturn={0.05}
				paperReturn={0.045}
				manualReturn={0.042}
				identityError={0}
				vetoCounterfactualRule="fixed_horizon_t5_with_paper_costs"
				vetoCoverageText="2 / 2 已核算"
				steps={[
					{
						stepIndex: 0,
						stepId: "model",
						stepKind: "anchor",
						label: "Model 理论收益",
						startValue: 0,
						endValue: 0.05,
						deltaReturn: 0.05,
						linkedTradeIds: [],
						linkedVetoIds: [],
						detailNote: "信号包连乘",
					},
					{
						stepIndex: 1,
						stepId: "friction",
						stepKind: "delta",
						label: "执行摩擦",
						startValue: 0.05,
						endValue: 0.045,
						deltaReturn: -0.005,
						linkedTradeIds: ["t1"],
						linkedVetoIds: [],
						detailNote: "滑点费率",
					},
					{
						stepIndex: 2,
						stepId: "paper",
						stepKind: "anchor",
						label: "Paper 模拟收益",
						startValue: 0,
						endValue: 0.045,
						deltaReturn: 0.045,
						linkedTradeIds: [],
						linkedVetoIds: [],
						detailNote: "模拟对平",
					},
					{
						stepIndex: 3,
						stepId: "timing",
						stepKind: "delta",
						label: "择时价差",
						startValue: 0.045,
						endValue: 0.043,
						deltaReturn: -0.002,
						linkedTradeIds: ["t1"],
						linkedVetoIds: [],
						detailNote: "追高",
					},
					{
						stepIndex: 4,
						stepId: "veto",
						stepKind: "delta",
						label: "主动否决",
						startValue: 0.043,
						endValue: 0.047,
						deltaReturn: 0.004,
						linkedTradeIds: [],
						linkedVetoIds: ["v1"],
						detailNote: "避开假突破",
					},
					{
						stepIndex: 5,
						stepId: "override_exit",
						stepKind: "delta",
						label: "提前止盈/主观覆盖",
						startValue: 0.047,
						endValue: 0.044,
						deltaReturn: -0.003,
						linkedTradeIds: ["t2"],
						linkedVetoIds: [],
						detailNote: "提前离场",
					},
					{
						stepIndex: 6,
						stepId: "unexplained_residual",
						stepKind: "delta",
						label: "未解释残差",
						startValue: 0.044,
						endValue: 0.042,
						deltaReturn: -0.002,
						linkedTradeIds: [],
						linkedVetoIds: [],
						detailNote: "独立残差柱",
					},
					{
						stepIndex: 7,
						stepId: "manual",
						stepKind: "anchor",
						label: "Manual 实盘收益",
						startValue: 0,
						endValue: 0.042,
						deltaReturn: 0.042,
						linkedTradeIds: [],
						linkedVetoIds: [],
						detailNote: "实盘净值",
					},
				]}
				legs={[
					{
						legId: "friction",
						label: "执行摩擦",
						deltaReturn: -0.005,
						linkedTradeIds: ["t1"],
						linkedVetoIds: [],
						detailNote: "滑点费率",
					},
					{
						legId: "timing",
						label: "择时价差",
						deltaReturn: -0.002,
						linkedTradeIds: ["t1"],
						linkedVetoIds: [],
						detailNote: "追高",
					},
					{
						legId: "veto",
						label: "主动否决",
						deltaReturn: 0.004,
						linkedTradeIds: [],
						linkedVetoIds: ["v1"],
						detailNote: "避开假突破",
					},
					{
						legId: "override_exit",
						label: "提前止盈/主观覆盖",
						deltaReturn: -0.003,
						linkedTradeIds: ["t2"],
						linkedVetoIds: [],
						detailNote: "提前离场",
					},
					{
						legId: "unexplained_residual",
						label: "未解释残差",
						deltaReturn: -0.002,
						linkedTradeIds: [],
						linkedVetoIds: [],
						detailNote: "独立残差柱",
					},
				]}
				selectedLegId={null}
				onSelectLeg={onSelectLeg}
			/>,
		);

		const svg = screen.getByTestId("execution-alpha-waterfall-svg");
		// Interactive hitbox MUST live INSIDE the <svg> itself (unified SVG coordinates, zero CSS grid overlay!)
		const residualHit = within(svg).getByTestId("execution-alpha-waterfall-svg-hit-unexplained_residual");
		expect(svg.contains(residualHit)).toBe(true);
		fireEvent.click(residualHit);
		expect(onSelectLeg).toHaveBeenCalledWith("unexplained_residual");

		// Short axis labels inside SVG (no long overlapping Chinese names on X-axis)
		expect(within(svg).getByText("残差")).toBeInTheDocument();
		expect(within(svg).getByText("主动否决")).toBeInTheDocument();
		expect(within(svg).getByText("Paper")).toBeInTheDocument();
		expect(within(svg).getByText("+5.00%")).toBeInTheDocument();
		expect(within(svg).getByText("+0.40 pp")).toBeInTheDocument();
		expect(screen.getByRole("button", { name: /主动否决.*0.40 pp/ })).toBeInTheDocument();
		expect(screen.getByTestId("execution-alpha-waterfall-veto-rule")).toHaveTextContent(
			"fixed_horizon_t5_with_paper_costs",
		);
	});

	it.each(["equal", "cash", "mixed", "twoReasons", "empty", "emptyNoCode", "flat"] as const)(
		"ReviewCockpitPage benchmark %s hides waterfall when incomparable, offers comparator selectors, discloses Brinson fallback caliber, shows security name/code on plan rows, and removes internal code names",
		async (source) => {
			const cashProxy = source === "cash";
			const empty = source === "empty" || source === "emptyNoCode";
			const zero = empty || source === "flat";
			const reasons = {
				equal: "missing_index_weights_for_window",
				cash: "cash_proxy_missing_prices(1/3 periods)+equal_weight_fallback(2/3 periods)",
				mixed:
					"equal_weight_fallback(1/3 periods)+index_weights(2/3 periods)+no_pit_visible_index_weights(1/3 periods)",
				twoReasons:
					"equal_weight_fallback(2/3 periods)+index_weights(1/3 periods)+index_constituent_prices_missing(1/3 periods)+no_pit_visible_index_weights(1/3 periods)",
				empty: "no_active_portfolio_periods",
				emptyNoCode: null,
				flat: "no_pit_visible_index_weights(3/3 periods)",
			};
			const mixed =
				source === "twoReasons"
					? /行业等权.*2\/3.*指数权重.*1\/3.*指数成分股价格缺失.*1\/3.*没有当时可见的指数成分权重.*1\/3/
					: source === "mixed"
						? /行业等权.*1\/3.*指数权重.*2\/3.*没有当时可见的指数成分权重/
						: null;
			const requestedParams: URLSearchParams[] = [];
			server.use(
				http.get("/api/v1/portfolio/paper/accounts", () =>
					HttpResponse.json({
						data: {
							accounts: [
								{
									account_id: "paper-1",
									account_kind: "paper",
									account_name: "核心模拟盘",
									currency: "CNY",
									opened_at: "2026-08-01T00:00:00Z",
								},
							],
						},
					}),
				),
				http.get("/api/v1/portfolio/reviews/cockpit", ({ request }) => {
					const sp = new URL(request.url).searchParams;
					requestedParams.push(sp);
					const hasBoth = Boolean(sp.get("paper_account_id") && sp.get("strategy_id"));
					const missingReturn = hasBoth && sp.get("strategy_id") === "no-returns";
					const comparable = hasBoth && !missingReturn;
					return HttpResponse.json({
						data: {
							account_id: "manual-a",
							account_kind: "manual",
							start_date: "2026-10-01",
							end_date: "2026-10-15",
							cash_identity: {
								opening_equity: 200_000,
								net_external_inflow: 0,
								net_pnl_after_fees: 4_000,
								ending_equity: 204_000,
								total_change: 4_000,
								is_zero_change: false,
								reconciles: true,
								discrepancy: 0,
							},
							comparability: {
								is_comparable: comparable,
								missing_comparators: missingReturn
									? ["model_period_return_unavailable"]
									: hasBoth
										? []
										: ["paper_account_missing", "model_strategy_missing"],
								model_basis: hasBoth ? "rebalanced_signals" : "none",
								veto_counterfactual_rule: "fixed_horizon_t5_with_paper_costs",
								veto_evaluated_count: 1,
								veto_total_count: 1,
								veto_coverage_ratio: 1,
							},
							alpha_waterfall: comparable
								? {
										model_return: 0.03,
										paper_return: 0.025,
										manual_return: 0.02,
										delta_friction: -0.005,
										delta_timing: -0.002,
										delta_veto: 0.001,
										delta_override_exit: -0.003,
										delta_unexplained_residual: -0.001,
										discretionary_return: -0.005,
										early_exit_return: -0.003,
										residual_override_return: -0.001,
										total_gap_return: -0.01,
										identity_error: 0,
										steps: [],
										legs: [
											{
												leg_id: "unexplained_residual",
												label: "未解释残差",
												delta_return: -0.001,
												linked_trade_ids: [],
												linked_veto_ids: [],
												detail_note: "残差独立拆柱",
											},
										],
									}
								: null,
							brinson: {
								benchmark_code: "000300.SH",
								benchmark_caliber: "equal_weight_fallback",
								periods_count: empty ? 0 : 3,
								benchmark_fallback_reason: reasons[source],
								portfolio_return: empty ? 0 : zero ? 0.01 : 0.02,
								benchmark_return: empty ? 0 : 0.01,
								excess_return: zero ? 0 : 0.01,
								total_allocation: zero ? 0 : 0.004,
								total_selection: zero ? 0 : 0.005,
								total_interaction: zero ? 0 : 0.001,
								residual_error: 0,
								buckets: [],
							},
							top_contributors: [
								{
									instrument_id: 100002,
									ticker: "600519.SH",
									name: "贵州茅台",
									pnl_amount: 4000,
									return_contribution_pct: 2.0,
								},
							],
							segment_returns: [],
							plan_deviations: missingReturn
								? []
								: [
										{
											plan_id: "plan-1",
											observation_date: "2026-10-14",
											instrument_id: 100002,
											account_id: "manual-a",
											plan_text: "等待回踩均线低吸",
											status: "confirmed_deviation",
											status_note: "追高提前买入",
											matched_event_ids: [],
										},
									],
							trade_count: 1,
							r_sample_count: 1,
						},
					});
				}),
			);

			render(
				<ReviewCockpitPage
					initialStartDate="2026-10-01"
					initialEndDate="2026-10-15"
					strategyOptions={[
						{ strategyId: "no-returns", name: "无收益数据" },
						{ strategyId: "strat-v3-1", name: "趋势轮动 v3" },
					]}
				/>,
				{ wrapper: createWrapper() },
			);

			// When incomparable: waterfall hidden, missing-comparator banner shown, cash identity & contributors kept
			const banner = await screen.findByTestId("execution-alpha-waterfall-incomparable");
			expect(banner).toHaveTextContent("选择独立的 Paper 账户");
			if (source === "equal") {
				const play = await screen.findByTestId("review-replay-btn-trd-1");
				act(() => play.focus());
				fireEvent.keyDown(play, { key: "Escape" });
				expect(screen.getByLabelText("复盘账户")).toHaveFocus();
				expect(screen.getByRole("button", { name: "直达归因图" })).toBeDisabled();
			}
			expect(screen.queryByTestId("execution-alpha-waterfall")).not.toBeInTheDocument();
			expect(screen.getByTestId("review-cash-identity")).toBeInTheDocument();
			expect(screen.getByTestId("review-cash-identity")).not.toHaveTextContent("周复盘 B");
			expect(screen.getByTestId("review-cash-identity")).not.toHaveTextContent("资金栏 A");

			const window = { accountId: "manual-a", startDate: "2026-10-01", endDate: "2026-10-15" };
			const cockpit = await fetchReviewCockpit(window);
			const md = buildReviewMarkdown({ ...window, cockpit, tagRows: [] });
			if (source === "flat") expect(md).toContain("超额 0.00%");
			if (empty) {
				expect(screen.getByText(/没有可供比较的归因时段/)).toBeVisible();
				expect(screen.queryByTestId("brinson-benchmark-caliber")).toBeNull();
				expect(md).toContain("没有可供比较的归因时段");
				expect(md).not.toMatch(/没有持仓|超额 0\.00%/);
			} else
				expect(screen.getByTestId("brinson-benchmark-caliber")).toHaveTextContent(
					cashProxy ? "含现金代理" : "等权降级",
				);
			if (cashProxy) expect(screen.getByText(/缺少可用市场行情.*1\/3.*行业等权.*2\/3/)).toBeVisible();
			if (mixed) {
				expect(screen.getByTestId("brinson-benchmark-caliber")).not.toHaveTextContent("非真实宽基权重");
				expect(screen.getByText(mixed)).toBeVisible();
				expect(md).toMatch(mixed);
			}

			// Plan row displays security name + ticker + observation_date (NO bare #100002!)
			const planCard = screen.getByTestId("review-plan-plan-1");
			expect(screen.getByTestId("review-plan-deviations")).toHaveTextContent(/同账户同标的.*线索/);
			expect(planCard).toHaveTextContent("区间有违纪标签");
			expect(planCard).not.toHaveTextContent("已确认偏差");
			expect(planCard).toHaveTextContent("贵州茅台");
			expect(planCard).toHaveTextContent("600519.SH");
			expect(planCard).not.toHaveTextContent("#100002");

			// Bind Paper account + Model strategy via comparator selectors -> refetches & renders waterfall
			fireEvent.change(screen.getByLabelText("对照 Paper 账户"), { target: { value: "paper-1" } });
			if (source === "equal") {
				fireEvent.change(screen.getByLabelText("对照 Model 策略"), { target: { value: "no-returns" } });
				expect(await screen.findByText(/所选 Model 策略在当前区间缺少收益/)).toBeInTheDocument();
				const notice = screen.getByTestId("execution-alpha-waterfall-incomparable");
				expect(notice).not.toHaveTextContent(/选择独立的 Paper|model_period_return_unavailable/);
				expect(screen.getByText(/选股.*次日计划.*次日信号/)).toBeInTheDocument();
			}
			fireEvent.change(screen.getByLabelText("对照 Model 策略"), { target: { value: "strat-v3-1" } });
			expect(await screen.findByTestId("execution-alpha-waterfall")).toBeInTheDocument();
			const summary = screen.getByTestId("review-secondary-diagnostics").querySelector("summary");
			if (empty) {
				expect(summary).toHaveTextContent("没有可供比较的归因时段");
				expect(summary).not.toHaveTextContent(/没有持仓|超额/);
			}
			if (source === "flat") expect(summary).toHaveTextContent("超额 0.00%");
			if (mixed) expect(summary).toHaveTextContent(mixed);
			expect(requestedParams.at(-1)?.get("paper_account_id")).toBe("paper-1");
			expect(requestedParams.at(-1)?.get("strategy_id")).toBe("strat-v3-1");
		},
	);

	it("RiskPage handles missing_account & empty_positions honestly, distinguishes realized vs 120d simulated risk, and renders factor sample denominator", async () => {
		server.use(
			http.get("/api/v1/portfolio/risk/overview", ({ request }) =>
				HttpResponse.json({
					data: {
						as_of_date: new URL(request.url).searchParams.get("as_of_date"),
						phase: new URL(request.url).searchParams.get("phase") ?? "POST_CLOSE",
						lake_generation_id: 10,
						account_id: "manual-a",
						account_state: "insufficient_history",
						total_equity: 250_000,
						cash_weight: 0.2,
						position_count: 2,
						top1_weight: 0.45,
						top3_weight: 0.8,
						top5_weight: 0.8,
						hhi: 0.36,
						var_95_daily_rate: 0.0185,
						annualized_volatility_rate: 0.192,
						max_drawdown_rate: -0.064,
						realized_account_max_drawdown_rate: null,
						realized_account_observation_days: 5,
						current_holdings_simulated_120d_risk: {
							label: "120d_current_holdings_simulation",
							window_days: 120,
							sample_days: 120,
							max_drawdown_rate: -0.064,
							annualized_volatility_rate: 0.192,
							var_95_daily_rate: 0.0185,
						},
						industry_exposures: [],
						market_cap_exposures: [],
						factor_health: [
							{
								strategy_id: "strat-1",
								factor_name: "mom_20d",
								as_of_date: "2026-10-15",
								rolling_ic_20d: 0.04,
								rolling_ic_60d: 0.03,
								rolling_ic_252d: null,
								icir_60d: 0.45,
								decay_ratio_60d_vs_252d: null,
								status: "healthy",
								evaluation_status: "insufficient_sample",
								sample_count: 105,
								valid_days: 105,
								target_window_days: 252,
							},
						],
					},
				}),
			),
		);

		render(<RiskPage />, { wrapper: createWrapper() });

		const stateBanner = await screen.findByTestId("risk-account-state-banner");
		expect(stateBanner).toHaveAttribute("data-account-state", "insufficient_history");

		// Realized drawdown is "—" (insufficient observations), distinct from 120d simulated holdings risk
		expect(screen.getByTestId("risk-realized-drawdown")).toHaveTextContent("—");
		expect(screen.getByTestId("risk-realized-drawdown")).toHaveTextContent("5 / 20 日");
		expect(screen.getByTestId("risk-simulated-120d")).toHaveTextContent("-6.40%");
		expect(screen.getByTestId("risk-simulated-120d")).toHaveTextContent("现仓回推 120 日模拟");

		// Factor health shows valid_days / target_window_days denominator & insufficient_sample badge (NOT Healthy!)
		const badge = screen.getByTestId("factor-health-strat-1-mom_20d");
		expect(badge).toHaveTextContent("暂不评价");
		expect(badge).not.toHaveTextContent("健康 Healthy");
		expect(screen.getByText(/105 \/ 252 日/)).toBeInTheDocument();
	});

	it("RiskPage never fakes 100% cash or 0.00% vol/VaR on missing_account", async () => {
		server.use(
			http.get("/api/v1/portfolio/risk/overview", ({ request }) =>
				HttpResponse.json({
					data: {
						as_of_date: new URL(request.url).searchParams.get("as_of_date"),
						phase: new URL(request.url).searchParams.get("phase") ?? "POST_CLOSE",
						lake_generation_id: 10,
						account_id: new URL(request.url).searchParams.get("account_id") ?? "",
						account_state: "missing_account",
						total_equity: 0,
						cash_weight: null,
						position_count: 0,
						top1_weight: 0,
						top3_weight: 0,
						top5_weight: 0,
						hhi: 0,
						var_95_daily_rate: null,
						annualized_volatility_rate: null,
						max_drawdown_rate: null,
						realized_account_max_drawdown_rate: null,
						realized_account_observation_days: 0,
						current_holdings_simulated_120d_risk: {
							label: "120d_current_holdings_simulation",
							window_days: 120,
							sample_days: 0,
							max_drawdown_rate: null,
							annualized_volatility_rate: null,
							var_95_daily_rate: null,
						},
						industry_exposures: [],
						market_cap_exposures: [],
						factor_health: [],
					},
				}),
			),
		);

		render(<RiskPage />, { wrapper: createWrapper() });

		const stateBanner = await screen.findByTestId("risk-account-state-banner");
		expect(stateBanner).toHaveAttribute("data-account-state", "missing_account");
		expect(screen.getByTestId("portfolio-risk-v2-page")).not.toHaveTextContent("100.0%");
		expect(screen.getByTestId("portfolio-risk-v2-page")).not.toHaveTextContent("0.00%");
	});
});
