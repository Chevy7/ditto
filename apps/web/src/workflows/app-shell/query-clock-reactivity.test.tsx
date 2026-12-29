import { QueryClient, QueryClientProvider, useQuery } from "@tanstack/react-query";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { HttpResponse, http } from "msw";
import type { ReactNode } from "react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { instrumentQueries } from "@/features/instruments";
import { marketsQueries } from "@/features/markets/queries/markets-queries";
import { ReviewCockpitPage, RiskPage, SignalsPage } from "@/features/portfolio";
import { ScreenerPage } from "@/features/screener";
import { useQueryClockStore } from "@/features/shell";
import { systemDataHealthKeys, useSystemDataHealth } from "@/features/system";
import { useTodaySummary } from "@/features/today/hooks/use-today-summary";
import { server } from "@/test/setup-msw";
import { QueryClockPillWorkflow } from "./query-clock-pill-workflow";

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

vi.mock("@/components/chart", async () => {
	const actual = await vi.importActual<typeof import("@/components/chart")>("@/components/chart");
	return {
		...actual,
		ChartCockpit: ({ ariaLabel }: { readonly ariaLabel?: string }) => (
			<section data-testid="mock-chart-cockpit" aria-label={ariaLabel} />
		),
	};
});

function createWrapper() {
	const client = new QueryClient({
		defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
	});
	return ({ children }: { children: ReactNode }) => (
		<QueryClientProvider client={client}>{children}</QueryClientProvider>
	);
}

afterEach(() => {
	server.resetHandlers();
	useQueryClockStore.getState().reset();
	vi.restoreAllMocks();
});

describe("QueryClock Popover Portal, Health Failure Recovery & 4-Page Reactivity (Stage N1C)", () => {
	it("renders QueryClock popover inside a Portal escaping header stacking context and shows retry on health failure", async () => {
		let shouldFail = true;
		server.use(
			http.get("/api/v1/system/data-health", () => {
				if (shouldFail) {
					return HttpResponse.json({ detail: "backend unavailable" }, { status: 503 });
				}
				return HttpResponse.json({
					data: {
						generated_at: "2026-06-05T15:30:00+08:00",
						overall_status: "healthy",
						lake_initialized: true,
						current_clock: { as_of_date: "2026-06-05", phase: "POST_CLOSE" },
						waves: [],
						datasets: [],
						use_readiness: [],
						backup_summary: null,
						fuyao_fallback_active: false,
						recent_runs: [],
					},
				});
			}),
		);

		useQueryClockStore.getState().setLiveBoundary("2026-06-04", "POST_CLOSE");

		const onOpenChange = vi.fn();
		const { rerender } = render(
			<header data-testid="trapping-header" className="relative z-10">
				<QueryClockPillWorkflow open onOpenChange={onOpenChange} />
			</header>,
			{ wrapper: createWrapper() },
		);

		// Health failure MUST NOT be stuck on "时钟同步中" or "loading", and must retain last-good date + offer retry
		await waitFor(() => {
			expect(screen.getByTestId("query-clock-health-error")).toBeInTheDocument();
		});
		const pill = screen.getByTestId("query-clock-pill");
		expect(pill).not.toHaveTextContent("时钟同步中");
		expect(pill).toHaveTextContent("2026-06-04");

		const popover = screen.getByTestId("query-clock-popover");
		expect(popover).not.toHaveTextContent("loading");
		// Portal check: popover is mounted outside <header data-testid="trapping-header">
		expect(screen.getByTestId("trapping-header").contains(popover)).toBe(false);

		// Retry recovers cleanly
		shouldFail = false;
		fireEvent.click(screen.getByTestId("query-clock-health-retry"));
		await waitFor(() => {
			expect(screen.queryByTestId("query-clock-health-error")).not.toBeInTheDocument();
		});
		rerender(
			<header data-testid="trapping-header" className="relative z-10">
				<QueryClockPillWorkflow open onOpenChange={onOpenChange} />
			</header>,
		);
	});

	it.each(["2026-06-30", "2026-12-27"])(
		"keeps live %s on unedited focus changes, snaps only an explicit date",
		async (live) => {
			server.use(
				http.get("/api/v1/system/data-health", () => new HttpResponse(null, { status: 503 })),
				http.get("/api/v1/system/trading-calendar", () => new HttpResponse(null, { status: 503 })),
			);
			const clock = useQueryClockStore.getState;
			clock().setLiveBoundary(live, "PRE_OPEN");
			clock().setTradingCalendar(["2026-05-11", "2026-06-30"]);
			render(<QueryClockPillWorkflow open onOpenChange={vi.fn()} />, { wrapper: createWrapper() });
			const field = await screen.findByTestId("query-clock-date-input");
			expect(field).toHaveValue(live);
			fireEvent.focus(field);
			fireEvent.blur(field);
			expect(clock()).toMatchObject({ mode: "live", liveDate: live, asOfDate: null });
			fireEvent.change(field, { target: { value: "" } });
			fireEvent.blur(field);
			expect(clock().mode).toBe("live");
			fireEvent.change(field, { target: { value: "2026-05-12" } });
			expect(clock()).toMatchObject({ mode: "historical", asOfDate: "2026-05-11", phase: "PRE_OPEN" });
		},
	);

	it("displays the calendar date actually selected even when a weekend rolls back to the current snapshot", async () => {
		server.use(
			http.get("/api/v1/system/data-health", () => new HttpResponse(null, { status: 503 })),
			http.get("/api/v1/system/trading-calendar", () => new HttpResponse(null, { status: 503 })),
		);
		const clock = useQueryClockStore.getState;
		clock().setLiveBoundary("2026-05-15", "PRE_OPEN");
		clock().setTradingCalendar(["2026-05-08", "2026-05-11", "2026-05-15"]);
		clock().enterHistorical("2026-05-08", "PRE_OPEN");
		render(<QueryClockPillWorkflow open onOpenChange={vi.fn()} />, { wrapper: createWrapper() });
		const field = await screen.findByTestId("query-clock-date-input");
		for (const closedDay of ["2026-05-09", "2026-05-10"]) {
			fireEvent.change(field, { target: { value: closedDay } });
			fireEvent.blur(field);
			expect(clock().asOfDate).toBe("2026-05-08");
			expect(field).toHaveValue("2026-05-08");
		}
		fireEvent.change(field, { target: { value: "2026-05-1" } });
		expect(field).toHaveValue("2026-05-1");
		expect(clock().asOfDate).toBe("2026-05-08");
		fireEvent.change(field, { target: { value: "2026-05-11" } });
		expect(field).toHaveValue("2026-05-11");
		expect(clock().asOfDate).toBe("2026-05-11");
	});

	it("opens the same day historically only when the live date is explicitly re-entered", async () => {
		server.use(
			http.get("/api/v1/system/data-health", () => new HttpResponse(null, { status: 503 })),
			http.get("/api/v1/system/trading-calendar", () => new HttpResponse(null, { status: 503 })),
		);
		const clock = useQueryClockStore.getState;
		clock().setLiveBoundary("2026-05-15", "PRE_OPEN");
		clock().setTradingCalendar(["2026-05-14", "2026-05-15"]);
		render(<QueryClockPillWorkflow open onOpenChange={vi.fn()} />, { wrapper: createWrapper() });
		const field = await screen.findByTestId("query-clock-date-input");
		expect(field).toHaveValue("2026-05-15");
		fireEvent.focus(field);
		fireEvent.input(field, { target: { value: "2026-05-15" }, inputType: "insertText" });
		fireEvent.blur(field);
		fireEvent.click(screen.getByTestId("query-clock-phase-PRE_OPEN"));
		expect(clock()).toMatchObject({ mode: "historical", asOfDate: "2026-05-15", phase: "PRE_OPEN" });
	});

	it("ScreenerPage reacts immediately to QueryClock rollback, clears future runs/modals, and disables writes", async () => {
		useQueryClockStore.getState().setLiveBoundary("2026-06-05", "POST_CLOSE");
		const requestedDates: string[] = [];
		const requestedPhases: string[] = [];

		server.use(
			http.get("/api/v1/markets/screener/changes", ({ request }) => {
				const d = new URL(request.url).searchParams.get("observation_date") ?? "";
				requestedPhases.push(`${d}|${new URL(request.url).searchParams.get("phase")}`);
				requestedDates.push(d);
				return HttpResponse.json({
					data: {
						observation_date: d,
						status: "changes_found",
						items:
							d === "2026-06-05"
								? [
										{
											instrument_id: 1001,
											ticker: "600519.SH",
											name: "未来标的605",
											close: 1500,
											sparkline_10d: [1490, 1500],
											sources: [
												{
													screener_id: "s1",
													screener_name: "动量精选",
													change_kind: "added",
													current_date: "2026-06-05",
													comparison_date: "2026-06-04",
													score: 0.9,
													hit_value: 0.9,
													threshold: 0.5,
													metric_label: "mom",
												},
											],
										},
									]
								: [
										{
											instrument_id: 2002,
											ticker: "000001.SZ",
											name: "历史标的520",
											close: 12,
											sparkline_10d: [11.8, 12],
											sources: [
												{
													screener_id: "s1",
													screener_name: "动量精选",
													change_kind: "added",
													current_date: "2026-05-20",
													comparison_date: "2026-05-19",
													score: 0.7,
													hit_value: 0.7,
													threshold: 0.5,
													metric_label: "mom",
												},
											],
										},
									],
					},
				});
			}),
		);

		render(<ScreenerPage onRecordNextDayPlan={vi.fn()} />, { wrapper: createWrapper() });

		expect((await screen.findAllByText("未来标的605")).length).toBeGreaterThanOrEqual(1);

		// Roll QueryClock back to 2026-05-20
		act(() => {
			useQueryClockStore.getState().enterHistorical("2026-05-20", "POST_CLOSE");
		});

		await waitFor(() => expect(screen.getByLabelText("选股观察日")).toHaveValue("2026-05-20"));
		await waitFor(() => expect(screen.getAllByText("历史标的520").length).toBeGreaterThanOrEqual(1));
		expect(screen.queryByText("未来标的605")).not.toBeInTheDocument();
		expect(requestedDates).toContain("2026-05-20");
		act(() => {
			useQueryClockStore.getState().setPhase("PRE_OPEN");
		});
		await waitFor(() =>
			expect(requestedPhases).toEqual(["2026-06-05|POST_CLOSE", "2026-05-20|POST_CLOSE", "2026-05-20|PRE_OPEN"]),
		);

		// Write actions are disabled in historical mode
		expect(screen.getByTestId("screener-historical-readonly-badge")).toBeInTheDocument();
		expect(screen.getByRole("button", { name: "加入每日跟踪" })).toBeDisabled();
		expect(screen.getByTestId("screener-to-strategy-draft")).toBeDisabled();
	});

	it("SignalsPage clears future rows and drafts on QueryClock rollback and disables write actions", async () => {
		useQueryClockStore.getState().setLiveBoundary("2026-06-05", "POST_CLOSE");

		server.use(
			http.get("/api/v1/portfolio/signals/today", ({ request }) => {
				const d = new URL(request.url).searchParams.get("signal_date") ?? "";
				return HttpResponse.json({
					data: {
						signal_date: d,
						active_strategy_count: 1,
						veto_count: 0,
						signals: [
							{
								signal_id: d === "2026-06-05" ? "sig-605" : "sig-520",
								strategy_id: "strat-1",
								strategy_name: "动量 v3",
								signal_date: d,
								intended_trade_date: d,
								instrument_id: d === "2026-06-05" ? 1001 : 2002,
								ticker: d === "2026-06-05" ? "600519.SH" : "000001.SZ",
								name: d === "2026-06-05" ? "未来信号605" : "历史信号520",
								industry: "食品饮料",
								direction: "buy",
								rank: 1,
								score: 0.9,
								target_weight: 0.2,
								paper_current_weight: 0,
								manual_current_weight: 0,
								weight_delta_vs_manual: 0.2,
								reference_price: 20,
								is_suspended: false,
								is_one_word_limit: false,
								has_recent_unlock_30d: false,
								is_vetoed: false,
								veto_reason_code: null,
							},
						],
					},
				});
			}),
		);

		render(<SignalsPage />, { wrapper: createWrapper() });

		expect((await screen.findAllByText(/未来信号605/)).length).toBeGreaterThanOrEqual(1);
		// Open fill draft on live date
		fireEvent.click(screen.getByTestId("signal-fill-btn-sig-605"));
		expect(await screen.findByTestId("signal-manual-fill-panel")).toBeInTheDocument();

		// Roll QueryClock back to 2026-05-20
		act(() => {
			useQueryClockStore.getState().enterHistorical("2026-05-20", "POST_CLOSE");
		});

		// Draft immediately cleared, date synced, 6/5 row replaced with 5/20 row, write buttons disabled
		await waitFor(() => expect(screen.queryByTestId("signal-manual-fill-panel")).not.toBeInTheDocument());
		expect(screen.getByLabelText("信号日期")).toHaveValue("2026-05-20");
		await waitFor(() => expect(screen.getAllByText(/历史信号520/).length).toBeGreaterThanOrEqual(1));
		expect(screen.queryByText(/未来信号605/)).not.toBeInTheDocument();
		expect(screen.getByTestId("signals-historical-readonly-badge")).toBeInTheDocument();
		expect(screen.getByTestId("signal-fill-btn-sig-520")).toBeDisabled();
		expect(screen.getByTestId("signal-veto-btn-sig-520")).toBeDisabled();
	});

	it("RiskPage & ReviewCockpitPage react immediately to QueryClock rollback and clamp dates", async () => {
		useQueryClockStore.getState().setLiveBoundary("2026-06-05", "POST_CLOSE");
		const riskDates: string[] = [];
		const reviewEndDates: string[] = [];

		server.use(
			http.get("/api/v1/portfolio/accounts/manual-a/ledger", ({ request }) => {
				const query = new URL(request.url).searchParams;
				if (
					query.get("ledger_view") !== "historical" ||
					query.get("as_of_date") !== "2026-05-20" ||
					query.get("phase") !== "POST_CLOSE"
				)
					return HttpResponse.error();
				return HttpResponse.json({
					data: {
						snapshot: {
							account_id: "manual-a",
							account_kind: "manual",
							as_of: "2026-05-20",
							ledger_hash: "account-ledger:sha256:189c7d3e5f284f55",
						},
					},
				});
			}),
			http.get("/api/v1/portfolio/risk/overview", ({ request }) => {
				const d = new URL(request.url).searchParams.get("as_of_date") ?? "";
				riskDates.push(d);
				return HttpResponse.json({
					data: {
						phase: new URL(request.url).searchParams.get("phase"),
						lake_generation_id: 42,
						ledger_hash: "account-ledger:sha256:189c7d3e5f284f55",
						as_of_date: d,
						account_id: "manual-a",
						account_state: "ready",
						total_equity: d === "2026-06-05" ? 300_000 : 200_000,
						cash_weight_pct: 20,
						position_count: 2,
						top1_weight_pct: 40,
						top3_weight_pct: 80,
						top5_weight_pct: 80,
						hhi: 0.35,
						var_95_daily_pct: 1.5,
						annualized_volatility_pct: 16,
						max_drawdown_pct: -4.2,
						realized_account_max_drawdown: -3.1,
						realized_account_observation_days: 60,
						current_holdings_simulated_120d_risk: {
							label: "120d_current_holdings_simulation",
							window_days: 120,
							sample_days: 120,
							max_drawdown_pct: -4.2,
							annualized_volatility_pct: 16,
							var_95_daily_pct: 1.5,
						},
						industry_exposures: [],
						market_cap_exposures: [],
						factor_health: [],
					},
				});
			}),
			http.get("/api/v1/portfolio/reviews/cockpit", ({ request }) => {
				const url = new URL(request.url);
				const ed = url.searchParams.get("end_date") ?? "";
				const sd = url.searchParams.get("start_date") ?? "";
				reviewEndDates.push(ed);
				return HttpResponse.json({
					data: {
						account_id: "manual-a",
						account_kind: "manual",
						start_date: sd,
						end_date: ed,
						cash_identity: {
							opening_equity: 200_000,
							net_external_inflow: 0,
							net_pnl_after_fees: 5_000,
							ending_equity: 205_000,
							total_change: 5_000,
							is_zero_change: false,
							reconciles: true,
							discrepancy: 0,
						},
						comparability: {
							is_comparable: false,
							missing_comparators: ["paper_account_id"],
							model_basis: "none",
							veto_counterfactual_rule: "fixed_horizon_with_paper_costs",
							veto_evaluated_count: 0,
							veto_total_count: 0,
							veto_coverage_ratio: null,
						},
						alpha_waterfall: null,
						brinson: {
							benchmark_index_code: "000300.SH",
							benchmark_caliber: "index_weights",
							benchmark_fallback_reason: null,
							portfolio_return: 0.02,
							benchmark_return: 0.01,
							excess_return: 0.01,
							total_allocation: 0.004,
							total_selection: 0.005,
							total_interaction: 0.001,
							residual_error: 0,
							buckets: [],
						},
						top_contributors: [],
						segment_returns: [],
						plan_deviations: [],
						trade_count: 0,
					},
				});
			}),
		);

		const Wrapper = createWrapper();
		const { unmount } = render(<RiskPage />, { wrapper: Wrapper });
		await waitFor(() => expect(screen.getByText(/¥300,000/)).toBeInTheDocument());

		act(() => {
			useQueryClockStore.getState().enterHistorical("2026-05-20", "POST_CLOSE");
		});
		await waitFor(() => expect(screen.getByLabelText("风险评估日")).toHaveValue("2026-05-20"));
		await waitFor(() => expect(screen.getByText(/¥200,000/)).toBeInTheDocument());
		expect(screen.queryByText(/¥300,000/)).not.toBeInTheDocument();
		expect(riskDates).toContain("2026-05-20");
		expect(screen.getByTestId("risk-historical-readonly-badge")).toBeInTheDocument();
		unmount();

		// Reset to live, render ReviewCockpitPage, then roll back
		useQueryClockStore.getState().returnToLive();
		render(<ReviewCockpitPage initialStartDate="2026-05-29" initialEndDate="2026-06-05" />, {
			wrapper: createWrapper(),
		});
		await waitFor(() => expect(reviewEndDates).toContain("2026-06-05"));

		act(() => {
			useQueryClockStore.getState().enterHistorical("2026-05-20", "POST_CLOSE");
		});
		await waitFor(() => expect(screen.getByLabelText("复盘结束日期")).toHaveValue("2026-05-20"));
		await waitFor(() => expect(reviewEndDates).toContain("2026-05-20"));
		expect(screen.getByTestId("review-historical-readonly-badge")).toBeInTheDocument();
	});

	it("handles live cross-day rollover, selective lake_generation_id invalidation, historical lock, and failure fallback", async () => {
		let serverDate = "2026-06-04";
		let eqGen = 10;
		let cryptoGen = 1;
		let failTodayOnDate: string | null = null;
		let todayFetchCount = 0;

		server.use(
			http.get("/api/v1/system/data-health", () =>
				HttpResponse.json({
					data: {
						overall_status: "healthy",
						service_alive: true,
						lake_initialized: true,
						latest_available_date: serverDate,
						recommended_action: null,
						use_readiness: [],
						affected_uses: [],
						current_clock: { as_of_date: serverDate, phase: "POST_CLOSE" },
						waves: [],
						datasets: [
							{
								dataset_key: "eq_bar_daily",
								family: "eq",
								wave: "wave1",
								latest_business_date: serverDate,
								row_count: 5000,
								lake_generation_id: eqGen,
								status: "ready",
								source: "tushare",
							},
							{
								dataset_key: "crypto_bar_daily",
								family: "crypto",
								wave: "wave4",
								latest_business_date: serverDate,
								row_count: 300,
								lake_generation_id: cryptoGen,
								status: "ready",
								source: "binance",
							},
						],
						anomalies: [],
						drift_logs: [],
						sqlite_size_bytes: 1024,
						sqlite_budget_bytes: 50_000_000,
						sqlite_within_budget: true,
						upstream_sources: [],
					},
				}),
			),
			http.get("/api/v1/today/summary", ({ request }) => {
				todayFetchCount += 1;
				const reqAsOf = new URL(request.url).searchParams.get("as_of_date");
				const activeDate = reqAsOf ?? serverDate;
				if (failTodayOnDate && activeDate === failTodayOnDate) {
					return HttpResponse.json({ detail: "upstream timeout" }, { status: 503 });
				}
				return HttpResponse.json({
					data: {
						clock: { as_of_date: activeDate, phase: "POST_CLOSE" },
						data_available: true,
						market_breadth: {
							trade_date: activeDate,
							up_count: 2500 + eqGen,
							down_count: 1800,
							flat_count: 100,
							valid_count: 4400,
							suspended_count: 20,
							up_ratio: 0.57,
							total_turnover_cny: 1_000_000_000_000,
							limit_up_count: 40,
							limit_down_count: 5,
							broken_limit_count: 10,
							core_indices: [],
						},
						watchlist_alerts: [],
						account_pnl: null,
						strategy_signals: [],
						macro_pulse: null,
						pending_corporate_actions: [],
						data_lineage_summary: null,
					},
				});
			}),
		);

		function LiveTodayProbe() {
			const { summaryQuery: todayQuery } = useTodaySummary("manual-a");
			const probe = todayQuery.data?.market_breadth
				? `snapshot-${todayQuery.data.market_breadth.trade_date}-g${todayQuery.data.market_breadth.up_count - 2500}`
				: "loading";
			return (
				<div>
					<QueryClockPillWorkflow open onOpenChange={vi.fn()} />
					<div data-testid="today-regime-probe">{probe}</div>
				</div>
			);
		}

		const client = new QueryClient({
			defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
		});
		render(
			<QueryClientProvider client={client}>
				<LiveTodayProbe />
			</QueryClientProvider>,
		);

		await waitFor(() => expect(screen.getByTestId("today-regime-probe")).toHaveTextContent("snapshot-2026-06-04-g10"));
		expect(screen.getByTestId("query-clock-pill")).toHaveTextContent("2026-06-04");
		const fetchesAfterBoot = todayFetchCount;

		// 1. Unrelated low-priority dataset (crypto_bar_daily) generation bump -> 0 Today refetches!
		cryptoGen = 2;
		await act(async () => {
			await client.refetchQueries({ queryKey: systemDataHealthKeys.all });
		});
		expect(todayFetchCount).toBe(fetchesAfterBoot);

		// 2. Dependent dataset (eq_bar_daily) generation bump -> Today selectively refetches!
		eqGen = 11;
		await act(async () => {
			await client.refetchQueries({ queryKey: systemDataHealthKeys.all });
		});
		await waitFor(() => expect(screen.getByTestId("today-regime-probe")).toHaveTextContent("snapshot-2026-06-04-g11"));

		// 3. Cross-day rollover D-1 -> D when Today returns 503 -> keeps old D-1 snapshot + original date badge + failure notice!
		serverDate = "2026-06-05";
		failTodayOnDate = "2026-06-05";
		await act(async () => {
			await client.refetchQueries({ queryKey: systemDataHealthKeys.all });
		});
		await waitFor(() => expect(screen.getByTestId("query-clock-refresh-error")).toBeInTheDocument());
		expect(screen.getByTestId("today-regime-probe")).toHaveTextContent("snapshot-2026-06-04-g11");
		expect(screen.getByTestId("query-clock-pill")).toHaveTextContent("2026-06-04 · 更新失败");

		// 4. Recovery on retry succeeds -> aligns to 2026-06-05 cleanly!
		failTodayOnDate = null;
		await act(async () => {
			await client.refetchQueries({ queryKey: systemDataHealthKeys.all });
		});
		await waitFor(() => expect(screen.getByTestId("today-regime-probe")).toHaveTextContent("snapshot-2026-06-05-g11"));
		expect(screen.getByTestId("query-clock-pill")).toHaveTextContent("2026-06-05");
		expect(screen.queryByTestId("query-clock-refresh-error")).not.toBeInTheDocument();

		// 5. Historical mode stays strictly locked across subsequent cross-day rollover!
		act(() => {
			useQueryClockStore.getState().enterHistorical("2026-05-20", "POST_CLOSE");
		});
		await waitFor(() => expect(screen.getByTestId("today-regime-probe")).toHaveTextContent("snapshot-2026-05-20-g11"));
		const fetchesBeforeHistoricalRollover = todayFetchCount;
		serverDate = "2026-06-08";
		await act(async () => {
			await client.refetchQueries({ queryKey: systemDataHealthKeys.all });
		});
		expect(useQueryClockStore.getState().mode).toBe("historical");
		expect(useQueryClockStore.getState().asOfDate).toBe("2026-05-20");
		expect(todayFetchCount).toBe(fetchesBeforeHistoricalRollover);
	});

	it("deduplicates multi-mount consumers, recovers same-day gen-bump 503, and invalidates inactive live cache", async () => {
		let serverDate = "2026-06-04";
		let eqGen = 10;
		let failToday = false;
		let todayFetchCount = 0;

		server.use(
			http.get("/api/v1/system/trading-calendar", () =>
				HttpResponse.json({
					data: {
						exchange: "SSE",
						open_dates: ["2026-06-03", "2026-06-04", "2026-06-05"],
						earliest_date: "2026-06-03",
						latest_date: "2026-06-05",
						session_count: 3,
					},
				}),
			),
			http.get("/api/v1/system/data-health", () =>
				HttpResponse.json({
					data: {
						overall_status: "healthy",
						current_clock: { as_of_date: serverDate, phase: "POST_CLOSE" },
						scheduler_running: true,
						scheduler_heartbeat_at: null,
						scheduler_next_runs: [],
						waves: [],
						datasets: [
							{
								dataset_key: "eq_bar_daily",
								wave: "wave1",
								latest_business_date: serverDate,
								row_count: 5000,
								lake_generation_id: eqGen,
								status: "ready",
								source: "tushare",
							},
						],
						anomalies: [],
						drift_logs: [],
						sqlite_size_bytes: 1024,
						sqlite_budget_bytes: 50_000_000,
						sqlite_within_budget: true,
						upstream_sources: [],
					},
				}),
			),
			http.get("/api/v1/today/summary", ({ request }) => {
				todayFetchCount += 1;
				if (failToday) {
					return HttpResponse.json({ detail: "upstream 503" }, { status: 503 });
				}
				const url = new URL(request.url);
				const effDate = url.searchParams.get("as_of_date") ?? serverDate;
				return HttpResponse.json({
					data: {
						clock: { as_of_date: effDate, phase: "POST_CLOSE" },
						data_available: true,
						market_breadth: {
							trade_date: effDate,
							up_count: 2500 + eqGen,
							down_count: 1800,
							flat_count: 100,
							valid_count: 4400,
							suspended_count: 20,
							up_ratio: 0.57,
							total_turnover_cny: 1_000_000_000_000,
							limit_up_count: 40,
							limit_down_count: 5,
							broken_limit_count: 10,
							core_indices: [],
						},
						watchlist_alerts: [],
						account_pnl: null,
						strategy_signals: [],
						macro_pulse: null,
						pending_corporate_actions: [],
						data_lineage_summary: null,
					},
				});
			}),
		);

		function ExtraHealthConsumer() {
			useSystemDataHealth();
			return <div data-testid="extra-health-consumer" />;
		}

		function MultiMountHarness({ showExtra }: { readonly showExtra: boolean }) {
			const { summaryQuery: todayQuery } = useTodaySummary("manual-a");
			const probe = todayQuery.data?.market_breadth
				? `snapshot-${todayQuery.data.market_breadth.trade_date}-g${todayQuery.data.market_breadth.up_count - 2500}`
				: "loading";
			return (
				<div>
					<QueryClockPillWorkflow open onOpenChange={vi.fn()} />
					<ExtraHealthConsumer />
					{showExtra ? <ExtraHealthConsumer /> : null}
					<div data-testid="today-regime-probe">{probe}</div>
				</div>
			);
		}

		const client = new QueryClient({
			defaultOptions: { queries: { retry: false, staleTime: 60_000 }, mutations: { retry: false } },
		});
		const { rerender } = render(
			<QueryClientProvider client={client}>
				<MultiMountHarness showExtra={false} />
			</QueryClientProvider>,
		);

		await waitFor(() => expect(screen.getByTestId("today-regime-probe")).toHaveTextContent("snapshot-2026-06-04-g10"));
		const fetchesBeforeGenBump = todayFetchCount;

		// 1. Same-day generation bump fails (503) across 2 mounted consumers -> exactly 1 refetch attempt, error shown
		eqGen = 11;
		failToday = true;
		await act(async () => {
			await client.refetchQueries({ queryKey: systemDataHealthKeys.all });
		});
		await waitFor(() => expect(screen.getByTestId("query-clock-refresh-error")).toBeInTheDocument());
		expect(todayFetchCount).toBe(fetchesBeforeGenBump + 1);

		// 2. Backend recovers -> clicking retry refetches g11 and clears error (never wedged!)
		failToday = false;
		await act(async () => {
			await client.refetchQueries({ queryKey: systemDataHealthKeys.all });
		});
		await waitFor(() => expect(screen.getByTestId("today-regime-probe")).toHaveTextContent("snapshot-2026-06-04-g11"));
		expect(screen.queryByTestId("query-clock-refresh-error")).not.toBeInTheDocument();

		// 3. Failed rollover D-1 -> D reverts liveDate to D-1; mounting a new consumer must NOT overwrite liveDate to D!
		serverDate = "2026-06-05";
		failToday = true;
		await act(async () => {
			await client.refetchQueries({ queryKey: systemDataHealthKeys.all });
		});
		await waitFor(() => expect(screen.getByTestId("query-clock-refresh-error")).toBeInTheDocument());
		expect(useQueryClockStore.getState().liveDate).toBe("2026-06-04");
		rerender(
			<QueryClientProvider client={client}>
				<MultiMountHarness showExtra />
			</QueryClientProvider>,
		);
		expect(useQueryClockStore.getState().liveDate).toBe("2026-06-04");

		// 4. Historical mode + gen bump invalidates inactive live cache; returnToLive() fetches fresh g12 and clears error
		failToday = false;
		act(() => {
			useQueryClockStore.getState().enterHistorical("2026-06-03", "POST_CLOSE");
		});
		await waitFor(() => expect(screen.getByTestId("today-regime-probe")).toHaveTextContent("snapshot-2026-06-03-g11"));
		eqGen = 12;
		await act(async () => {
			await client.refetchQueries({ queryKey: systemDataHealthKeys.all });
		});
		act(() => {
			useQueryClockStore.getState().returnToLive();
		});
		await waitFor(() => expect(screen.getByTestId("today-regime-probe")).toHaveTextContent("snapshot-2026-06-05-g12"));
		expect(screen.queryByTestId("query-clock-refresh-error")).not.toBeInTheDocument();
	});
});

function setupRateHealth(datasetKey = "rate_cn_yield_daily", ...otherSources: string[]) {
	const feed: { generation: number; status: string | null; clock: { as_of_date: string; phase: string } } = {
		generation: 41,
		status: "ready",
		clock: { as_of_date: "2026-12-26", phase: "PRE_OPEN" },
	};
	const client = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity } } });
	server.use(
		http.get("/api/v1/system/data-health", () =>
			HttpResponse.json({
				data: {
					current_clock: feed.clock,
					datasets: feed.status
						? [datasetKey, ...otherSources].map((key) => ({
								dataset_key: key,
								family: "rates",
								wave: "wave2",
								status: feed.status,
								latest_business_date: "2026-12-25",
								row_count: 51,
								lake_generation_id: feed.generation,
								source: "test",
							}))
						: [],
					service_alive: true,
					overall_status: "healthy",
					lake_initialized: true,
					anomalies: [],
					drift_logs: [],
					waves: [],
					affected_uses: [],
					use_readiness: [],
					upstream_sources: [],
				},
			}),
		),
	);

	return { client, feed, refresh: () => act(() => client.refetchQueries({ queryKey: systemDataHealthKeys.all })) };
}

function pendingSnapshot() {
	let release = () => {};
	const pending = new Promise<void>((resolve) => {
		release = resolve;
	});
	return {
		release,
		read: async () => {
			await pending;
			return "prior snapshot";
		},
	};
}

it.each([false, true])(
	"refreshes a dependent view at fixed generation even with an outstanding first request (%s)",
	async (slowStart) => {
		const { client, feed, refresh } = setupRateHealth();
		const { release, read } = pendingSnapshot();
		const loadMacro = vi.fn(async () => feed.status ?? "absent");
		if (slowStart) loadMacro.mockImplementationOnce(read);
		const loadHistory = vi.fn(async () => "pinned");
		const loadIndustry = vi.fn(async () => "independent");
		function Probe() {
			const health = useSystemDataHealth();
			const macro = useQuery({ queryKey: ["markets", "macro", { mode: "live" }], queryFn: loadMacro });
			useQuery({ queryKey: ["markets", "macro", { mode: "historical" }], queryFn: loadHistory });
			useQuery({ queryKey: ["markets", "industry", { mode: "live" }], queryFn: loadIndustry });
			return (
				<div>
					{health.data?.current_clock.as_of_date} {macro.data}
				</div>
			);
		}
		render(
			<QueryClientProvider client={client}>
				<Probe />
			</QueryClientProvider>,
		);
		await screen.findByText(slowStart ? "2026-12-26" : "2026-12-26 ready");
		for (const next of ["empty_suspect", "failed", "ready", null, "ready"]) {
			feed.status = next;
			await refresh();
			if (next === "empty_suspect") {
				try {
					await waitFor(() => expect(loadMacro).toHaveBeenCalledTimes(2));
				} finally {
					release();
				}
			}
			await screen.findByText(`2026-12-26 ${next ?? "absent"}`);
			expect(screen.queryByText(/prior snapshot/)).toBeNull();
		}
		await refresh();
		expect(loadMacro).toHaveBeenCalledTimes(6);
		expect(loadHistory).toHaveBeenCalledTimes(1);
		expect(loadIndustry).toHaveBeenCalledTimes(1);
	},
);

it.each(["failure", "reversal"])("discards a pending clock read after a health %s", async (change) => {
	const { client, feed, refresh } = setupRateHealth();
	const { release, read } = pendingSnapshot();
	const loadMacro = vi.fn(async () => feed.status);
	const loadIndustry = vi.fn(async () => "independent");
	function Probe() {
		useSystemDataHealth();
		const phase = useQueryClockStore((s) => (s.liveDate ? s.livePhase : "PRE_OPEN"));
		const macro = useQuery({ queryKey: ["markets", "macro", { mode: "live", phase }], queryFn: loadMacro });
		useQuery({ queryKey: ["markets", "industry", { mode: "live", phase }], queryFn: loadIndustry });
		return (
			<div>
				{phase} {macro.data}
			</div>
		);
	}
	render(
		<QueryClientProvider client={client}>
			<Probe />
		</QueryClientProvider>,
	);
	await screen.findByText("PRE_OPEN ready");
	await waitFor(() => expect(useQueryClockStore.getState().liveDate).toBe("2026-12-26"));
	loadMacro.mockImplementationOnce(read);
	feed.clock.phase = "POST_CLOSE";
	try {
		await refresh();
		await waitFor(() => expect(loadMacro).toHaveBeenCalledTimes(2));
		await screen.findByText("POST_CLOSE");
		if (change === "failure") feed.status = "failed";
		else feed.clock.phase = "PRE_OPEN";
		await refresh();
		await screen.findByText(change === "failure" ? "POST_CLOSE failed" : "PRE_OPEN ready");
	} finally {
		release();
	}
	await waitFor(() => expect(client.isFetching()).toBe(0));
	expect(screen.queryByText(/prior snapshot/)).toBeNull();
	if (change === "failure") expect(loadIndustry).toHaveBeenCalledTimes(2);
});

it("discards a late inactive result before returning to a still-fresh cache key", async () => {
	const { client, feed, refresh } = setupRateHealth();
	function Probe() {
		useSystemDataHealth();
		return null;
	}
	render(
		<QueryClientProvider client={client}>
			<Probe />
		</QueryClientProvider>,
	);
	await waitFor(() => expect(useQueryClockStore.getState().liveDate).toBe("2026-12-26"));
	const { release, read } = pendingSnapshot();
	const queryKey = ["markets", "macro", { mode: "live" }];
	const late = client.fetchQuery({ queryKey, queryFn: read }).catch(() => undefined);
	feed.status = "failed";
	try {
		await refresh();
		await waitFor(() => expect(client.getQueryState(queryKey)?.isInvalidated).toBe(true));
	} finally {
		release();
	}
	await late;
	expect(await client.fetchQuery({ queryKey, queryFn: async () => feed.status })).toBe("failed");
});

it("leaves a historical calendar first read usable while retiring an inactive live read", async () => {
	const { client, feed, refresh } = setupRateHealth("fin_earnings_events");
	const current = useQueryClockStore.getState();
	current.setLiveBoundary("2026-12-26", "PRE_OPEN");
	current.enterHistorical("2026-12-25", "POST_CLOSE");
	const calendar = { startDate: "2026-12-01", endDate: "2026-12-31" };
	const key = marketsQueries.calendar({ ...calendar, asOfDate: "2026-12-25", phase: "POST_CLOSE" }, null).queryKey;
	const live = marketsQueries.calendar(calendar, "2026-12-26|PRE_OPEN").queryKey;
	const { release, read } = pendingSnapshot();
	const call = vi.fn(read);
	function HistoricalCalendar() {
		useSystemDataHealth();
		const query = useQuery({ queryKey: key, queryFn: call });
		return <p>{query.data ?? query.fetchStatus}</p>;
	}
	const late = client.fetchQuery({ queryKey: live, queryFn: read }).catch(() => undefined);
	render(
		<QueryClientProvider client={client}>
			<HistoricalCalendar />
		</QueryClientProvider>,
	);
	await screen.findByText("fetching");
	await waitFor(() => expect(client.getQueryState(systemDataHealthKeys.all)?.status).toBe("success"));
	try {
		feed.status = "failed";
		await refresh();
		await waitFor(() => expect(client.getQueryState(live)?.isInvalidated).toBe(true));
		expect(client.getQueryState(key)?.fetchStatus).toBe("fetching");
	} finally {
		release();
	}
	await late;
	await screen.findByText("prior snapshot");
	expect(call).toHaveBeenCalledTimes(1);
	expect(await client.fetchQuery({ queryKey: key, queryFn: async () => "updated calendar" })).toBe("updated calendar");
	expect(await client.fetchQuery({ queryKey: live, queryFn: async () => feed.status })).toBe("failed");
});

it("refreshes overview ERP when only the China macro fallback is repaired", async () => {
	const { client, feed, refresh } = setupRateHealth("macro_cn_indicator_vintages");
	feed.status = "failed";
	const queryKey = marketsQueries.macroOverview(10, {
		mode: "live",
		asOfDate: "2026-12-26",
		phase: "PRE_OPEN",
	}).queryKey;
	const load = vi.fn(async () => (feed.status === "ready" ? "7.50%" : "unavailable"));
	function Overview() {
		const health = useSystemDataHealth();
		const result = useQuery({ queryKey, queryFn: load });
		return (
			<p>
				{health.data?.current_clock.as_of_date} {result.data}
			</p>
		);
	}
	render(
		<QueryClientProvider client={client}>
			<Overview />
		</QueryClientProvider>,
	);
	await screen.findByText("2026-12-26 unavailable");
	feed.status = "ready";
	await refresh();
	await screen.findByText("2026-12-26 7.50%");
	expect(load).toHaveBeenCalledTimes(2);
});

it.each(
	(["live", "history-open", "history-away"] as const).flatMap((visit) => [
		{ visit, observations: 0, dailyChanges: false, expected: 2 },
		{ visit, observations: 2, dailyChanges: false, expected: 1 },
		{ visit, observations: 2, dailyChanges: true, expected: 2 },
	]),
)(
	"uses the original clock for $visit after a source repair ($observations, $dailyChanges)",
	async ({ visit, observations, dailyChanges, expected }) => {
		const { client, feed, refresh } = setupRateHealth(
			"macro_cn_indicator_vintages",
			...(dailyChanges ? ["rate_cn_yield_daily"] : []),
		);
		const current = useQueryClockStore.getState();
		current.setLiveBoundary("2026-12-26", "PRE_OPEN");
		const clock =
			visit === "live"
				? ({ mode: "live", asOfDate: "2026-12-26", phase: "PRE_OPEN" } as const)
				: ({ mode: "historical", asOfDate: "2026-12-25", phase: "POST_CLOSE" } as const);
		if (visit !== "live") current.enterHistorical("2026-12-25", "POST_CLOSE");
		const calls: URLSearchParams[] = [];
		const getParams = (request: Request) => {
			const params = new URL(request.url).searchParams;
			calls.push(params);
			return params;
		};
		server.use(
			http.get("/api/v1/markets/macro-quadrants", ({ request }) => {
				const projection = getParams(request).get("projection");
				return HttpResponse.json({
					data: {
						projection,
						lake_generation_id: feed.generation,
						q1_erp_bands: { cn_yield: { source: "rate_cn_yield_daily", observation_count: observations } },
						...(projection === "overview" ? { price_points: [] } : { q2_cn_us_spread: null }),
					},
				});
			}),
			http.get("/api/v1/markets/context", ({ request }) => {
				getParams(request);
				return HttpResponse.json({ data: { source_snapshot_ids: [`context-${feed.generation}`] } });
			}),
		);
		function Views() {
			const overview = useQuery(marketsQueries.macroOverview(10, clock));
			const full = useQuery(marketsQueries.macro(10, clock));
			const context = useQuery(marketsQueries.currentContext(undefined, clock));
			return (
				<p>
					{overview.data?.lake_generation_id}/{full.data?.lake_generation_id}/{context.data?.source_snapshot_ids[0]}
				</p>
			);
		}
		function Page({ open }: { open: boolean }) {
			const health = useSystemDataHealth();
			return (
				<>
					<span>{health.data?.datasets[0]?.lake_generation_id}</span>
					{open && <Views />}
				</>
			);
		}
		const page = (open: boolean) => (
			<QueryClientProvider client={client}>
				<Page open={open} />
			</QueryClientProvider>
		);
		const view = render(page(true));
		await screen.findByText("41/41/context-41");
		await screen.findByText("41");
		if (visit === "history-away") {
			view.rerender(page(false));
			act(() => current.returnToLive());
		}
		feed.generation = 42;
		await refresh();
		await screen.findByText("42");
		if (visit !== "live") {
			if (visit === "history-open") {
				expect(screen.getByText("41/41/context-41")).toBeVisible();
				view.rerender(page(false));
			} else act(() => current.enterHistorical("2026-12-25", "POST_CLOSE"));
			expect(calls).toHaveLength(3);
			view.rerender(page(true));
		}
		await screen.findByText(expected === 2 ? "42/42/context-42" : "41/41/context-42");
		await waitFor(() => expect(client.isFetching()).toBe(0));
		expect(calls.filter((p) => p.get("projection") === "overview")).toHaveLength(expected);
		expect(calls.filter((p) => p.get("projection") === "full")).toHaveLength(expected);
		expect(calls.filter((p) => !p.has("projection"))).toHaveLength(2);
		for (const params of calls) {
			expect(params.get("as_of_date")).toBe(clock.asOfDate);
			expect(params.get("phase")).toBe(clock.phase);
		}
	},
);

function historicalAnalysis(pinned: boolean) {
	return instrumentQueries.technicalAnalysis({
		mode: "historical",
		assetClass: "stock",
		id: "600519",
		instrumentId: 600519,
		effectiveDate: "2026-12-25",
		effectivePhase: "POST_CLOSE",
		body: {
			ticker: "600519.SH",
			instrument_name: "贵州茅台",
			as_of_date: "2026-12-25",
			phase: "POST_CLOSE",
			source_snapshot_ids: pinned ? ["lake:eq_bar_daily:gen-41"] : [],
			spec: {
				algorithm_version: "technical-analysis.v1",
				atr_window: 14,
				donchian_window: 20,
				macd_fast: 12,
				macd_signal: 9,
				macd_slow: 26,
				return_window: 20,
				rsi_window: 14,
				slope_window: 5,
				spec_id: "technical-analysis-core",
				spec_version: "1",
				support_resistance_window: 60,
				timeframes: ["daily", "weekly"],
				trend_window: 20,
				volatility_window: 20,
				volume_window: 20,
			},
		},
	});
}

it.each(["pending", "cached", "pinned"])(
	"keeps history open and resolves corrected bars on explicit re-entry (%s)",
	async (scenario) => {
		const { client, feed, refresh } = setupRateHealth("eq_bar_daily");
		const current = useQueryClockStore.getState();
		current.setLiveBoundary("2026-12-26", "PRE_OPEN");
		current.enterHistorical("2026-12-25", "POST_CLOSE");
		const options = historicalAnalysis(scenario === "pinned");
		const { read, release } = pendingSnapshot();
		const requests: unknown[] = [];
		server.use(
			http.post("/api/v1/instruments/:instrument_id/technical-analysis", async ({ request }) => {
				const gen = feed.generation;
				requests.push(await request.json());
				if (scenario === "pending" && requests.length === 1) await read();
				return HttpResponse.json({ data: { snapshot_id: `bars ${gen}` } });
			}),
		);
		function Analysis() {
			const result = useQuery(options);
			return <p>{result.data?.snapshot_id ?? result.fetchStatus}</p>;
		}
		function Page({ open }: { open: boolean }) {
			const health = useSystemDataHealth();
			return (
				<>
					<span>{health.data?.datasets[0]?.lake_generation_id}</span>
					{open && <Analysis />}
				</>
			);
		}
		const renderPage = (open: boolean) => (
			<QueryClientProvider client={client}>
				<Page open={open} />
			</QueryClientProvider>
		);
		const view = render(renderPage(true));
		await screen.findByText("41");
		await waitFor(() => expect(requests).toHaveLength(1));
		if (scenario !== "pending") {
			await screen.findByText("bars 41");
			view.rerender(renderPage(false));
			act(() => current.returnToLive());
		}
		try {
			feed.generation = 42;
			await refresh();
			await screen.findByText("42");
			if (scenario === "pending")
				await waitFor(() => expect(client.getQueryState(options.queryKey)?.isInvalidated).toBe(true));
		} finally {
			release();
		}
		if (scenario === "pending") {
			await screen.findByText("bars 41");
			view.rerender(renderPage(false));
		}
		expect(requests).toHaveLength(1);
		act(() => current.enterHistorical("2026-12-25", "POST_CLOSE"));
		view.rerender(renderPage(true));
		await screen.findByText(scenario === "pinned" ? "bars 41" : "bars 42");
		await waitFor(() => expect(client.isFetching({ queryKey: options.queryKey })).toBe(0));
		expect(requests).toHaveLength(scenario === "pinned" ? 1 : 2);
		for (const request of requests)
			expect(request).toMatchObject({
				as_of_date: "2026-12-25",
				phase: "POST_CLOSE",
				source_snapshot_ids: scenario === "pinned" ? ["lake:eq_bar_daily:gen-41"] : [],
			});
	},
);

it("does not join obsolete market reads when reopening the same historical clock mid-flight", async () => {
	const { client, feed, refresh } = setupRateHealth("eq_bar_daily", "etf_bar_daily");
	const clock = { mode: "historical", asOfDate: "2026-12-25", phase: "POST_CLOSE" } as const;
	useQueryClockStore.getState().enterHistorical(clock.asOfDate, clock.phase);
	const { read, release } = pendingSnapshot();
	const calls: URL[] = [];
	const paths = ["industry-heatmap", "etf-rotation", "context"];
	server.use(
		...paths.map((name) =>
			http.get(`/api/v1/markets/${name}`, async ({ request }) => {
				const generation = feed.generation;
				const url = new URL(request.url);
				calls.push(url);
				if (generation === 41) await read();
				return HttpResponse.json({
					data: {
						projection: url.searchParams.get("projection") ?? "full",
						lake_generation_id: generation,
						source_snapshot_ids: [`context-${generation}`],
					},
				});
			}),
		),
	);
	function Views() {
		const industry = useQuery(marketsQueries.industry(clock));
		const etf = useQuery(marketsQueries.etf(clock));
		const context = useQuery(marketsQueries.currentContext(undefined, clock));
		return (
			<p>
				{industry.data?.lake_generation_id}/{etf.data?.lake_generation_id}/{context.data?.source_snapshot_ids[0]}
			</p>
		);
	}
	function Page({ open }: { open: boolean }) {
		const health = useSystemDataHealth();
		return (
			<>
				<span>{health.data?.datasets[0]?.lake_generation_id}</span>
				{open && <Views />}
			</>
		);
	}
	const page = (open: boolean) => (
		<QueryClientProvider client={client}>
			<Page open={open} />
		</QueryClientProvider>
	);
	const view = render(page(true));
	try {
		await screen.findByText("41");
		await waitFor(() => expect(calls).toHaveLength(3));
		feed.generation = 42;
		await refresh();
		await screen.findByText("42");
		expect(calls).toHaveLength(3);
		view.rerender(page(false));
		view.rerender(page(true));
		await screen.findByText("42/42/context-42");
	} finally {
		release();
	}
	await waitFor(() => expect(client.isFetching()).toBe(0));
	expect(screen.getByText("42/42/context-42")).toBeVisible();
	for (const name of paths) expect(calls.filter((url) => url.pathname.endsWith(`/${name}`))).toHaveLength(2);
	for (const { searchParams } of calls) {
		expect(searchParams.get("as_of_date")).toBe(clock.asOfDate);
		expect(searchParams.get("phase")).toBe(clock.phase);
	}
});
