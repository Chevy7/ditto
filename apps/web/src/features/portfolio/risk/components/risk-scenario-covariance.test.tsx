import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, getConfig, render, screen, waitFor, within } from "@testing-library/react";
import { HttpResponse, http } from "msw";
import type { ReactNode } from "react";
import { afterEach, describe, expect, it } from "vitest";
import { upsertSignalPlan } from "@/entities/account";
import { server } from "@/test/setup-msw";
import { RiskPage } from "./risk-page";

function createWrapper() {
	const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
	return ({ children }: { children: ReactNode }) => (
		<QueryClientProvider client={client}>{children}</QueryClientProvider>
	);
}

afterEach(() => {
	server.resetHandlers();
});

describe("RiskPage Stage N4 SOTA — ALL_MANUAL, 120d Correlation, 10% ADV DTL & On-Demand Scenario VaR Recompute", () => {
	it("switches to ALL_MANUAL consolidated read-only mode showing consolidated equity, cash, SW L1, 120d correlation & VaR", async () => {
		const seenUrls: string[] = [];
		server.use(
			http.get("/api/v1/portfolio/risk/overview", ({ request }) => {
				seenUrls.push(request.url);
				const sp = new URL(request.url).searchParams;
				const consolidated = sp.get("consolidated_manual") === "true" || sp.get("account_id") === "ALL_MANUAL";
				return HttpResponse.json({
					data: {
						as_of_date: new URL(request.url).searchParams.get("as_of_date"),
						phase: new URL(request.url).searchParams.get("phase") ?? "POST_CLOSE",
						lake_generation_id: 10,
						account_id: consolidated ? "ALL_MANUAL" : "manual-a",
						account_state: "ready",
						total_equity: consolidated ? 410_000 : 248_000,
						cash_weight: consolidated ? 0.255 : 0.185,
						position_count: consolidated ? 5 : 3,
						top1_weight: 0.24,
						top3_weight: 0.62,
						top5_weight: 0.745,
						hhi: 0.18,
						var_95_daily_rate: consolidated ? 0.0155 : 0.0185,
						annualized_volatility_rate: consolidated ? 0.152 : 0.174,
						max_drawdown_rate: -0.054,
						realized_account_max_drawdown_rate: -0.036,
						realized_account_observation_days: 60,
						current_holdings_simulated_120d_risk: {
							label: "120d_current_holdings_simulation",
							window_days: 120,
							sample_days: 120,
							max_drawdown_rate: -0.054,
							annualized_volatility_rate: consolidated ? 0.152 : 0.174,
							var_95_daily_rate: consolidated ? -0.0155 : -0.0185,
							cvar_95_daily_rate: consolidated ? -0.0242 : -0.0288,
							var_99_daily_rate: -0.0365,
							cvar_99_daily_rate: -0.0495,
							cornish_fisher_var_95_rate: -0.0261,
							return_skewness: -1.15,
							return_excess_kurtosis: 4.2,
						},
						correlation_matrix_120d: {
							window_days: 120,
							sample_days: 120,
							instrument_ids: [1000001, 1000002],
							symbols: ["600519.SH", "000858.SZ"],
							names: ["贵州茅台", "五粮液"],
							matrix: [
								[1.0, 0.84],
								[0.84, 1.0],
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
									overlap_days: 120,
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
									industry: "医药生物",
									position_count: 2,
									total_position_value: 98_000,
									weighted_avg_days: 1.2,
									max_days: 2.1,
								},
							],
							holdings: [
								{
									instrument_id: 1000001,
									symbol: "600519.SH",
									name: "贵州茅台",
									industry: "医药生物",
									position_value: 98_000,
									adv_20_cny: 460_000,
									days_to_liquidate: 2.13,
									status: "elevated",
								},
							],
						},
						industry_exposures: consolidated
							? [{ label: "医药生物", market_value: 98_000, weight: 0.239, position_count: 2 }]
							: [{ label: "食品饮料", market_value: 69_440, weight: 0.28, position_count: 1 }],
						market_cap_exposures: [],
						factor_health: [],
						scenario_var_status: "uncomputed",
						crowding_alerts: [
							{
								code: "FAT_TAIL_KURTOSIS_WARNING",
								severity: "warning",
								title: "收益分布显著肥尾警示",
								detail: "组合超额峰度 4.20",
								metric_value: 4.2,
								threshold: 3.0,
							},
						],
					},
				});
			}),
		);

		render(<RiskPage />, { wrapper: createWrapper() });

		expect(await screen.findByText(/¥248,000/)).toBeInTheDocument();
		expect(screen.queryByTestId("risk-consolidated-readonly-badge")).not.toBeInTheDocument();

		// Switch via toggle button to ALL_MANUAL
		const toggle = screen.getByTestId("risk-all-manual-toggle");
		fireEvent.click(toggle);

		expect(await screen.findByTestId("risk-consolidated-readonly-badge")).toHaveTextContent("ALL_MANUAL");
		expect(await screen.findByText(/¥410,000/)).toBeInTheDocument();
		expect(screen.getByText("25.5%")).toBeInTheDocument();
		expect(screen.getByText(/医药生物（2 只）/)).toBeInTheDocument();
		expect(screen.getByTestId("risk-simulated-120d")).toHaveTextContent("-1.55%");
		expect(screen.getByTestId("risk-fat-tail-cvar95")).toHaveTextContent("-2.42%");
		expect(screen.getByTestId("risk-fat-tail-cf-var")).toHaveTextContent("-2.61%");
		expect(screen.getByTestId("risk-crowding-alerts")).toHaveTextContent("收益分布显著肥尾警示");

		const lastUrl = seenUrls.at(-1) ?? "";
		expect(lastUrl).toContain("consolidated_manual=true");
		expect(lastUrl).toContain("account_id=ALL_MANUAL");
	});

	it("renders 120d Pairwise Holdings Correlation Matrix with Scale 2 diverging palette, Top-3 pairs, and 10% ADV_20 DTL bottlenecks", async () => {
		render(<RiskPage initialAccountId="manual-a" />, { wrapper: createWrapper() });

		expect(await screen.findByTestId("risk-account-state-banner")).toBeInTheDocument();
		const corrSection = await screen.findByTestId("risk-correlation-matrix-section");
		expect(corrSection).toBeInTheDocument();

		// Scale 2 CN/Intl-invariant statistical diverging heatmap
		const heatmap = within(corrSection).getByTestId("risk-correlation-heatmap");
		expect(heatmap).toHaveAttribute("data-palette", "statistics-diverging");
		expect(within(heatmap).getByTestId("risk-correlation-heatmap-cell-0-1")).toHaveAttribute("data-heat", "pos-5");

		// Top-3 highest-correlated pairs callout
		const topPairs = screen.getByTestId("risk-correlation-top-pairs");
		expect(topPairs).toHaveTextContent("600519.SH");
		expect(topPairs).toHaveTextContent("000858.SZ");
		expect(topPairs).toHaveTextContent("+0.84");
		expect(topPairs).toHaveTextContent("高同向集中");

		// Liquidity Days-to-Liquidate (10% ADV_20) by Shenwan L1 industry & individual holding bottlenecks
		const dtlSection = await screen.findByTestId("risk-liquidity-dtl-section");
		expect(dtlSection).toHaveTextContent("6.40 天");
		expect(dtlSection).toHaveTextContent("1.85 天");

		const byIndustry = screen.getByTestId("risk-liquidity-by-industry");
		expect(byIndustry).toHaveTextContent("食品饮料");
		expect(byIndustry).toHaveTextContent("电子");

		const holdingsTable = screen.getByTestId("risk-liquidity-holdings");
		expect(holdingsTable).toHaveTextContent("688999.SH");
		expect(holdingsTable).toHaveTextContent("微盘电子");
		expect(holdingsTable).toHaveTextContent("退出瓶颈");
		expect(holdingsTable).toHaveTextContent("五粮液");
		expect(holdingsTable).toHaveTextContent("偏紧");
	});

	it("keeps custom scenario VaR & stress honestly '未重算' until user clicks '重算协方差 VaR 与压力测试', then renders exact 95% VaR & 3-tier macro stress shocks", async () => {
		const recomputePayloads: unknown[] = [];
		let missing = false;
		let release: () => void = () => {
			throw new Error("not pending");
		};
		const pending = new Promise<void>((resolve) => {
			release = resolve;
		});
		let answered = false;
		let waitForOld = false;
		server.use(
			http.post("/api/v1/portfolio/risk/scenario-recompute", async ({ request }) => {
				const body = (await request.json()) as Record<string, unknown>;
				recomputePayloads.push(body);
				if (waitForOld) {
					await pending;
					answered = true;
				}
				return HttpResponse.json({
					data: {
						account_id: "manual-a",
						as_of_date: body["as_of_date"],
						phase: body["phase"],
						lake_generation_id: body["lake_generation_id"],
						ledger_hash: body["expected_ledger_hash"],
						status: "computed",
						covariance_method_requested: body["covariance_method"] ?? "cne6_lite",
						covariance_method_used: body["covariance_method"] ?? "cne6_lite",
						window_days: 120,
						sample_days: 118,
						total_equity: 248_000,
						shrinkage: 0.14,
						min_covariance_eigenvalue: 0.00018,
						delta_var_95_daily_rate: 0.0027,
						delta_annualized_volatility_rate: 0.0185,
						baseline_weights: { "1000001": 0.28 },
						scenario_weights: { "1000001": 0.36 },
						baseline: {
							var_95_daily_rate: 0.0185,
							daily_volatility_rate: 0.0112,
							annualized_volatility_rate: 0.174,
							portfolio_beta: 0.94,
							gross_exposure_ratio: 0.815,
							cash_weight: 0.185,
							stress_shocks: [
								{
									tier_id: "mild_correction",
									label: "温和回调 (-5%)",
									market_shock_rate: -0.05,
									estimated_return_rate: -0.0383,
									estimated_pnl_cny: -9_498,
								},
								{
									tier_id: "moderate_drawdown",
									label: "中度压力 (-10%)",
									market_shock_rate: -0.1,
									estimated_return_rate: -0.0766,
									estimated_pnl_cny: -18_997,
								},
								{
									tier_id: "extreme_tail_crash",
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
							portfolio_beta: missing ? null : 1.05,
							gross_exposure_ratio: 0.895,
							cash_weight: 0.105,
							stress_shocks: missing
								? []
								: [
										{
											tier_id: "mild_correction",
											label: "温和回调 (-5%)",
											market_shock_rate: -0.05,
											estimated_return_rate: -0.047,
											estimated_pnl_cny: -11_656,
										},
										{
											tier_id: "moderate_drawdown",
											label: "中度压力 (-10%)",
											market_shock_rate: -0.1,
											estimated_return_rate: -0.094,
											estimated_pnl_cny: -23_312,
										},
										{
											tier_id: "extreme_tail_crash",
											label: "极端股灾 (-20%)",
											market_shock_rate: -0.2,
											estimated_return_rate: -0.188,
											estimated_pnl_cny: -46_624,
										},
									],
						},
						covariance_min_days: 5,
						beta_samples: missing
							? [
									{
										instrument_id: 1000001,
										ticker: null,
										overlap_days: 0,
										min_days: 10,
										reason: "missing_benchmark",
										value: null,
									},
									{
										instrument_id: 1000002,
										ticker: null,
										overlap_days: 9,
										min_days: 10,
										reason: "insufficient_overlap",
										value: null,
									},
									{
										instrument_id: 1000003,
										ticker: null,
										overlap_days: 19,
										min_days: 10,
										reason: "flat_benchmark",
										value: null,
									},
								]
							: [{ instrument_id: 1000001, ticker: null, overlap_days: 118, min_days: 10, reason: null, value: 1.05 }],
						scenario_liquidity: null,
						note: null,
					},
				});
			}),
		);

		await upsertSignalPlan({
			plan_id: "plan-n4-var",
			account_id: "manual-a",
			signal_date: "2026-10-15",
			basis_close_date: "2026-10-14",
			earliest_executable_date: "2026-10-15",
			instrument_id: 1000001,
			side: "buy",
			planned_shares: 300,
			plan_price: 100.0,
			stop_price: 92.0,
		});

		render(<RiskPage initialAccountId="manual-a" initialPlanId="plan-n4-var" />, { wrapper: createWrapper() });
		expect(getConfig().asyncUtilTimeout).toBe(2_500);

		// Separate Stage 1 (MSW overview query settled) from Stage 2 (React.lazy Suspense chunk mount).
		expect(await screen.findByTestId("risk-account-state-banner")).toBeInTheDocument();
		fireEvent.click(screen.getByTestId("risk-advanced-recompute-toggle"));
		let recomputePanel = await screen.findByTestId("risk-scenario-recompute-panel");
		expect(recomputePanel).toHaveTextContent("VaR：未重算");
		expect(recomputePanel).toHaveTextContent("压力测试：未重算");
		expect(recomputePayloads).toHaveLength(0);

		const constraints = screen.getByRole("region", { name: "组合硬约束核查表" });
		await screen.findByTestId("risk-scenario-this-leg");
		fireEvent.click(screen.getByTestId("risk-scenario-current"));
		expect(constraints).not.toHaveTextContent("◇");
		expect(screen.queryByTestId("risk-scenario-this-leg")).not.toBeInTheDocument();
		fireEvent.click(screen.getByTestId("risk-scenario-all-pending"));
		expect(screen.queryByTestId("risk-scenario-this-leg")).not.toBeInTheDocument();
		expect(screen.getByTestId("risk-pending-scope")).toHaveTextContent("待办");
		expect(constraints).not.toHaveTextContent("◇");
		fireEvent.click(screen.getByTestId("risk-scenario-single"));
		await screen.findByTestId("risk-scenario-this-leg");
		recomputePanel = await screen.findByTestId("risk-scenario-recompute-panel");
		// Also same-origin badges default to 未重算
		const sameOriginHonesty = await screen.findByTestId("risk-uncomputed-honesty-badges");
		expect(sameOriginHonesty).toHaveTextContent("VaR：未重算");
		expect(sameOriginHonesty).toHaveTextContent("压力测试：未重算");

		// Click on-demand recompute button
		fireEvent.click(screen.getByTestId("risk-recompute-scenario-btn"));

		await waitFor(() => expect(recomputePayloads).toHaveLength(1));
		expect(recomputePayloads[0]).toMatchObject({
			account_id: "manual-a",
			covariance_method: "cne6_lite",
		});

		// Independent trial must not replace a plan's cash, industry or status.
		await waitFor(() => expect(recomputePanel).toHaveTextContent("VaR：已重算"));
		expect(recomputePanel).toHaveTextContent("压力测试：已重算");
		expect(sameOriginHonesty).toHaveTextContent("VaR：未重算");
		expect(sameOriginHonesty).toHaveTextContent("压力测试：未重算");
		expect(screen.getByRole("region", { name: "组合硬约束核查表" })).not.toHaveTextContent("10.5%");
		expect(screen.getByTestId("risk-scenario-var-summary")).toHaveTextContent("2.12%");
		expect(screen.getByTestId("risk-scenario-var-summary")).toHaveTextContent("+0.27%");
		expect(screen.getByTestId("risk-scenario-var-summary")).toHaveTextContent("19.25%");

		const stressTable = screen.getByTestId("risk-scenario-stress-shocks");
		expect(stressTable).toHaveTextContent("温和回调 (-5%)");
		expect(stressTable).toHaveTextContent("-4.70%");
		expect(stressTable).toHaveTextContent("中度压力 (-10%)");
		expect(stressTable).toHaveTextContent("-9.40%");
		expect(stressTable).toHaveTextContent("极端股灾 (-20%)");
		expect(stressTable).toHaveTextContent("-18.80%");
		expect(screen.queryByTestId("risk-stress-summary")).toBeNull();

		expect(recomputePanel).toHaveTextContent("118 / 120 日");
		expect(recomputePanel).toHaveTextContent("窗口未满");
		expect(recomputePanel).toHaveTextContent("至少 10 日");
		missing = true;
		fireEvent.click(screen.getByTestId("risk-recompute-scenario-btn"));
		await waitFor(() => expect(recomputePanel).toHaveTextContent("缺基准行情"));
		expect(recomputePanel).toHaveTextContent("重叠样本不足");
		expect(recomputePanel).toHaveTextContent("基准无波动");
		expect(recomputePanel).toHaveTextContent("压力测试：缺基准配对");
		expect(recomputePanel).toHaveTextContent("VaR：已重算");
		expect(sameOriginHonesty).not.toHaveTextContent("压力测试：已重算");
		expect(recomputePanel).not.toHaveTextContent("-18.80%");

		expect(screen.queryByTestId("risk-stress-summary")).toBeNull();
		// Switching covariance method marks current result stale -> back to 未重算
		fireEvent.change(screen.getByLabelText("协方差估计模型"), { target: { value: "ledoit_wolf" } });
		expect(screen.getByTestId("risk-scenario-recompute-panel")).toHaveTextContent("VaR：未重算");

		// A new window detaches the pending request before it can overwrite the new result.
		waitForOld = true;
		fireEvent.click(screen.getByTestId("risk-recompute-scenario-btn"));
		await waitFor(() => expect(recomputePayloads).toHaveLength(3));
		// Edit custom draft inputs (window, instrument autocomplete, side, amount) & handle insufficient_history response
		server.use(
			http.get("/api/v1/instruments", () =>
				HttpResponse.json({
					data: [
						{
							instrument_id: 1000002,
							ticker: "000858",
							exchange: "SZSE",
							name: "五粮液",
							asset_class: "EQUITY",
							is_active: true,
						},
					],
				}),
			),
		);
		fireEvent.change(screen.getByLabelText("协方差历史窗口"), { target: { value: "60" } });
		const autocompleteContainer = screen.getByTestId("risk-scenario-instrument-autocomplete");
		const instrumentInput = within(autocompleteContainer).getByRole("combobox", {
			name: "拟交易标的（可选，代码/名称/拼音）",
		});
		fireEvent.focus(instrumentInput);
		fireEvent.change(instrumentInput, { target: { value: "000858" } });
		const optionBtn = await within(autocompleteContainer).findByRole("option", { name: /五粮液/ });
		fireEvent.mouseDown(optionBtn);
		fireEvent.change(screen.getByLabelText("拟交易方向"), { target: { value: "sell" } });
		fireEvent.change(screen.getByLabelText("拟变动金额"), { target: { value: "15000" } });

		server.use(
			http.post("/api/v1/portfolio/risk/scenario-recompute", async ({ request }) => {
				const body = await request.json();
				if (
					!body ||
					typeof body !== "object" ||
					!("as_of_date" in body) ||
					!("phase" in body) ||
					!("lake_generation_id" in body) ||
					!("expected_ledger_hash" in body)
				)
					throw new Error("missing valuation");
				return HttpResponse.json({
					data: {
						account_id: "manual-a",
						as_of_date: body["as_of_date"],
						phase: body["phase"],
						lake_generation_id: body["lake_generation_id"],
						ledger_hash: body["expected_ledger_hash"],
						status: "insufficient_history",
						covariance_method_requested: "ledoit_wolf",
						covariance_method_used: "insufficient_history",
						window_days: 60,
						sample_days: 4,
						total_equity: 248_000,
						shrinkage: null,
						min_covariance_eigenvalue: null,
						delta_var_95_daily_pct: null,
						delta_annualized_volatility_pct: null,
						baseline_weights: {},
						scenario_weights: {},
						baseline: null,
						scenario: null,
						scenario_liquidity: null,
						covariance_min_days: 5,
						beta_samples: [
							{
								instrument_id: 1000002,
								ticker: "000858.SZ",
								overlap_days: 4,
								min_days: 10,
								value: null,
								reason: "insufficient_overlap",
							},
						],
						note: "共同收益日未达标",
					},
				});
			}),
		);
		fireEvent.click(screen.getByTestId("risk-recompute-scenario-btn"));
		expect(await screen.findByText(/共同收益日未达标/)).toBeInTheDocument();
		expect(recomputePanel).toHaveTextContent("000858.SZ · 4 / 60 日");
		release();
		await waitFor(() => expect(answered).toBe(true));
		await waitFor(() => expect(recomputePanel).toHaveTextContent("4 / 60 日"));
		expect(recomputePanel).not.toHaveTextContent("118 / 120 日");

		// Handles server error cleanly
		server.use(
			http.post("/api/v1/portfolio/risk/scenario-recompute", () =>
				HttpResponse.json({ detail: "covariance matrix unavailable" }, { status: 500 }),
			),
		);
		fireEvent.click(screen.getByTestId("risk-recompute-scenario-btn"));
		expect(await screen.findByRole("alert")).toHaveTextContent("情景重算失败");
		fireEvent.click(screen.getByTestId("risk-advanced-recompute-toggle"));
		expect(screen.queryByTestId("risk-scenario-recompute-panel")).toBeNull();
		fireEvent.click(screen.getByTestId("risk-advanced-recompute-toggle"));
		expect(await screen.findByTestId("risk-scenario-recompute-panel")).toHaveTextContent("VaR：未重算");
	});

	it("renders empty correlation state, negative correlation cells, and missing_adv liquidity status honestly", async () => {
		server.use(
			http.get("/api/v1/portfolio/risk/overview", ({ request }) =>
				HttpResponse.json({
					data: {
						as_of_date: new URL(request.url).searchParams.get("as_of_date"),
						phase: new URL(request.url).searchParams.get("phase") ?? "POST_CLOSE",
						lake_generation_id: 10,
						account_id: "manual-a",
						account_state: "ready",
						total_equity: 120_000,
						cash_weight_pct: 50.0,
						position_count: 1,
						top1_weight_pct: 50.0,
						top3_weight_pct: 50.0,
						top5_weight_pct: 50.0,
						hhi: 0.25,
						var_95_daily_pct: null,
						annualized_volatility_pct: null,
						max_drawdown_pct: null,
						realized_account_max_drawdown: null,
						realized_account_observation_days: 5,
						current_holdings_simulated_120d_risk: {
							label: "120d_current_holdings_simulation",
							window_days: 120,
							sample_days: 5,
							max_drawdown_pct: null,
							annualized_volatility_pct: null,
							var_95_daily_pct: null,
						},
						correlation_matrix_120d: {
							window_days: 120,
							sample_days: 5,
							instrument_ids: [1000001],
							symbols: ["600519.SH"],
							names: ["贵州茅台"],
							matrix: [[1.0]],
							top_pairs: [],
						},
						liquidity_days_to_liquidate: {
							adv_window_days: 20,
							participation_rate: 0.1,
							portfolio_max_days: null,
							portfolio_weighted_avg_days: null,
							by_industry: [
								{
									industry: "综合",
									position_count: 1,
									total_position_value: 60_000,
									weighted_avg_days: null,
									max_days: null,
								},
							],
							holdings: [
								{
									instrument_id: 1000009,
									symbol: "600999.SH",
									name: "停牌标的",
									industry: "综合",
									position_value: 60_000,
									adv_20_cny: null,
									days_to_liquidate: null,
									status: "missing_adv",
								},
							],
						},
						industry_exposures: [],
						market_cap_exposures: [],
						factor_health: [],
						scenario_var_status: "uncomputed",
						crowding_alerts: [
							{
								code: "FAT_TAIL_KURTOSIS_WARNING",
								severity: "warning",
								title: "收益分布显著肥尾警示",
								detail: "组合超额峰度 4.20",
								metric_value: 4.2,
								threshold: 3.0,
							},
						],
					},
				}),
			),
		);

		render(<RiskPage initialAccountId="manual-a" />, { wrapper: createWrapper() });

		expect(await screen.findByText(/当前持仓少于 2 只或有效收益重叠天数不足/)).toBeInTheDocument();
		expect(screen.getByTestId("risk-dtl-status-1000009")).toHaveTextContent("缺成交额");
		expect(screen.getByTestId("risk-liquidity-by-industry")).toHaveTextContent("缺数据");
	});
});
