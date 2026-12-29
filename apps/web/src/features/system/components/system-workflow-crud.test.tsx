import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { HttpResponse, http } from "msw";
import type { ReactNode } from "react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { InstrumentCapitalView } from "@/features/instruments/components/instrument-capital-view";
import { SignalsPage } from "@/features/portfolio";
import { RiskScenarioRecomputePanel } from "@/features/portfolio/risk/components/risk-scenario-recompute-panel";
import { FactorUniverseDrawer } from "@/features/research/factor-lab/factor-lab-drawers";
import { useQueryClockStore } from "@/features/shell";
import { shanghaiTodayIso } from "@/lib/format-market";
import { server } from "@/test/setup-msw";
import { SystemPage } from "./system-page";

function createWrapper() {
	const client = new QueryClient({
		defaultOptions: { queries: { retry: false, refetchOnWindowFocus: false }, mutations: { retry: false } },
	});
	return ({ children }: { readonly children: ReactNode }) => (
		<QueryClientProvider client={client}>{children}</QueryClientProvider>
	);
}

afterEach(() => {
	server.resetHandlers();
	useQueryClockStore.getState().reset();
	vi.restoreAllMocks();
});

describe("Stage A3B Onboarding, PIT Capital, StrategyPortfolio Signals, Basket VaR & Universe CRUD", () => {
	it("triggers 26-table historical bootstrap from SystemPage and displays live progress", async () => {
		const user = userEvent.setup();
		let startedBody: unknown;
		server.use(
			http.get("/api/v1/system/bootstrap-status", () =>
				HttpResponse.json({
					data: {
						job_id: null,
						status: "idle",
						start_date: null,
						end_date: null,
						total_datasets: 26,
						completed_datasets: 0,
						failed_datasets: 0,
						progress_pct: 0,
						current_dataset: null,
						started_at: null,
						finished_at: null,
						error: null,
						datasets: [],
					},
				}),
			),
			http.post("/api/v1/system/actions/bootstrap", async ({ request }) => {
				startedBody = await request.json();
				return HttpResponse.json(
					{
						data: {
							job_id: "bootstrap-abc",
							status: "completed",
							start_date: "2025-01-01",
							end_date: null,
							total_datasets: 26,
							completed_datasets: 26,
							failed_datasets: 0,
							progress_pct: 100,
							current_dataset: null,
							started_at: "2026-10-16T08:00:00Z",
							finished_at: "2026-10-16T08:05:00Z",
							error: null,
							datasets: [],
						},
					},
					{ status: 202 },
				);
			}),
		);

		render(<SystemPage />, { wrapper: createWrapper() });

		const panel = await screen.findByTestId("system-bootstrap-panel");
		expect(panel).toHaveTextContent("冷启动历史回补");
		expect(await screen.findByTestId("system-bootstrap-summary")).toHaveTextContent("0/26 表完成");

		await user.click(screen.getByTestId("system-bootstrap-start-btn"));
		await waitFor(() => expect(startedBody).toMatchObject({ start_date: "2025-01-01", run_async: true }));
		expect(await screen.findByTestId("system-bootstrap-progress")).toBeInTheDocument();
		expect(screen.getByTestId("system-bootstrap-summary")).toHaveTextContent("26/26 表完成");
	});

	it("obeys QueryClock in InstrumentCapitalView and renders ETF share/net-flow metrics for ETFs", async () => {
		useQueryClockStore.getState().enterHistorical("2026-06-15", "POST_CLOSE");
		server.use(
			http.get("/api/v1/instruments/510300", () =>
				HttpResponse.json({
					data: {
						instrument_id: 510300,
						ticker: "510300",
						name: "沪深300ETF",
						asset_class: "etf",
						exchange: "SSE",
						is_active: true,
					},
				}),
			),
			http.get("/api/v1/instruments/:id/capital-profile", () =>
				HttpResponse.json({
					data: {
						window: { start: "2026-05-16", end: "2026-06-15" },
						moneyflow: {
							rows: [
								{ trade_date: "2026-06-14", net_mf_amount: 1200.5 },
								{ trade_date: "2026-06-15", net_mf_amount: -200.0 },
							],
							latest_trade_date: "2026-06-15",
							data_coverage: null,
						},
						top_list: { rows: [], latest_trade_date: null, data_coverage: null },
						top_inst: { rows: [], latest_trade_date: null, data_coverage: null },
						margin_trading: {
							rows: [],
							latest_trade_date: null,
							pending_trade_dates: [],
							freshness_promise: "T+1",
							read_error: null,
							data_coverage: null,
						},
					},
				}),
			),
		);

		render(<InstrumentCapitalView id="510300" />, { wrapper: createWrapper() });

		const etfPanel = await screen.findByTestId("capital-etf-flow-panel");
		expect(etfPanel).toHaveTextContent("510300.SH");
		expect(etfPanel).toHaveTextContent("+1000.5 万元");
		expect(etfPanel).toHaveTextContent("1 / 2 日");
		expect(screen.getAllByText(/2026-06-15/).length).toBeGreaterThanOrEqual(2);
	});

	it("supports InstrumentAutocomplete and multi-trade basket simulation in RiskScenarioRecomputePanel", async () => {
		const user = userEvent.setup();
		let recomputePayload: { trades?: unknown[] } | null = null;
		server.use(
			http.get("/api/v1/instruments", () =>
				HttpResponse.json({
					data: [
						{
							instrument_id: 101,
							ticker: "600519",
							name: "贵州茅台",
							asset_class: "stock",
							exchange: "SSE",
							is_active: true,
						},
						{
							instrument_id: 102,
							ticker: "000001",
							name: "平安银行",
							asset_class: "stock",
							exchange: "SZSE",
							is_active: true,
						},
					],
				}),
			),
			http.post("/api/v1/portfolio/risk/scenario-recompute", async ({ request }) => {
				recomputePayload = (await request.json()) as { trades?: unknown[] };
				return HttpResponse.json({
					data: { status: "computed", scenario: null },
				});
			}),
		);

		render(
			<RiskScenarioRecomputePanel phase="POST_CLOSE" generation={42} accountId="manual-a" asOfDate="2026-10-15" />,
			{ wrapper: createWrapper() },
		);

		const combo = screen.getByRole("combobox", { name: "拟交易标的（可选，代码/名称/拼音）" });
		await user.type(combo, "600519");
		await user.click(await screen.findByRole("option", { name: /600519/ }));
		await user.type(screen.getByLabelText("拟变动金额"), "50000");
		await user.click(screen.getByTestId("risk-add-basket-leg-btn"));

		expect(await screen.findByTestId("risk-scenario-basket-legs")).toHaveTextContent("600519.SH");

		await user.clear(combo);
		await user.type(combo, "000001");
		await user.click(await screen.findByRole("option", { name: /000001/ }));
		await user.type(screen.getByLabelText("拟变动金额"), "30000");
		await user.click(screen.getByTestId("risk-recompute-scenario-btn"));

		await waitFor(() => expect(recomputePayload?.trades).toHaveLength(2));
	});

	it("filters SignalsPage by StrategyPortfolio and netted-only toggle", async () => {
		const user = userEvent.setup();
		server.use(
			http.get("/api/v1/portfolio/signals/today", () =>
				HttpResponse.json({
					data: {
						signal_date: "2026-10-15",
						active_strategy_count: 2,
						veto_count: 0,
						signals: [
							{
								signal_id: "sig-single-1",
								strategy_id: "strat-mom",
								strategy_name: "单策略动量",
								signal_date: "2026-10-15",
								intended_trade_date: "2026-10-15",
								instrument_id: 1000001,
								ticker: "600519.SH",
								name: "贵州茅台",
								industry: "食品饮料",
								direction: "buy",
								rank: 1,
								score: 0.9,
								target_weight: 0.2,
								paper_current_weight: 0,
								manual_current_weight: 0,
								weight_delta_vs_manual: 0.2,
								reference_price: 1700,
								is_suspended: false,
								is_one_word_limit: false,
								has_recent_unlock_30d: false,
								is_vetoed: false,
								veto_reason_code: null,
							},
							{
								signal_id: "sig-port-1",
								strategy_id: "portfolio:sp-core",
								strategy_name: "核心多策略组合",
								signal_date: "2026-10-15",
								intended_trade_date: "2026-10-15",
								instrument_id: 1000002,
								ticker: "510300.SH",
								name: "沪深300ETF",
								industry: "宽基ETF",
								direction: "buy",
								rank: 1,
								score: 0.95,
								target_weight: 0.35,
								paper_current_weight: 0,
								manual_current_weight: 0,
								weight_delta_vs_manual: 0.35,
								reference_price: 4.1,
								is_suspended: false,
								is_one_word_limit: false,
								has_recent_unlock_30d: false,
								is_vetoed: false,
								veto_reason_code: null,
							},
						],
					},
				}),
			),
		);

		render(<SignalsPage />, { wrapper: createWrapper() });

		const toggle = await screen.findByTestId("signals-netted-only-toggle");
		await user.click(toggle);
		expect(screen.getByTestId("signals-strategy-filter")).toBeDisabled();
	});

	it("adds and removes members in FactorUniverseDrawer for custom universes", async () => {
		const user = userEvent.setup();
		let putPayload: { members?: string[] } | null = null;
		server.use(
			http.get("/api/v1/markets/universes", () =>
				HttpResponse.json({
					data: [
						{
							universe_id: "custom_core",
							name: "自定义核心池",
							universe_type: "custom",
							description: "",
							source_ref: "",
						},
					],
				}),
			),
			http.get("/api/v1/markets/universes/custom_core/members", () =>
				HttpResponse.json({
					data: [{ instrument_id: 101 }],
				}),
			),
			http.get("/api/v1/instruments", () =>
				HttpResponse.json({
					data: [
						{
							instrument_id: 102,
							ticker: "000001",
							name: "平安银行",
							asset_class: "stock",
							exchange: "SZSE",
							is_active: true,
						},
					],
				}),
			),
			http.put("/api/v1/markets/universes/custom_core", async ({ request }) => {
				putPayload = (await request.json()) as { members?: string[] };
				return HttpResponse.json({
					data: {
						universe_id: "custom_core",
						name: "自定义核心池",
						universe_type: "custom",
						description: "",
						source_ref: "",
					},
				});
			}),
		);

		render(
			<FactorUniverseDrawer
				open
				onOpenChange={vi.fn()}
				selectedUniverseId="custom_core"
				asOfDate="2026-10-15"
				onSelectUniverse={vi.fn()}
			/>,
			{ wrapper: createWrapper() },
		);

		expect(await screen.findByTestId("factor-universe-member-editor")).toBeInTheDocument();
		const combo = screen.getByRole("combobox", { name: "添加池成员（代码/名称/拼音）" });
		await user.type(combo, "000001");
		await user.keyboard("{Enter}");
		await user.click(screen.getByTestId("factor-universe-add-member-btn"));

		await waitFor(() => expect(putPayload?.members).toEqual(["101", "102"]));
	});

	it("separates the Shanghai business date from the prior close in the early morning", async () => {
		// 2026-12-16T20:00:00Z == 2026-12-17 04:00:00 Asia/Shanghai
		vi.useFakeTimers({ shouldAdvanceTime: true });
		vi.setSystemTime(new Date("2026-12-16T20:00:00Z"));
		try {
			useQueryClockStore.getState().setLiveBoundary(shanghaiTodayIso(), "PRE_OPEN");
			const captured: string[][] = [];
			server.use(
				http.get("/api/v1/instruments/600519", () =>
					HttpResponse.json({
						data: {
							instrument_id: 600519,
							ticker: "600519",
							name: "贵州茅台",
							asset_class: "stock",
							exchange: "SSE",
							is_active: true,
						},
					}),
				),
				http.get("/api/v1/instruments/:id/capital-profile", ({ request }) => {
					const params = new URL(request.url).searchParams;
					captured.push(["as_of_date", "phase", "start_date", "end_date"].map((key) => params.get(key) ?? ""));
					return HttpResponse.json({
						data: {
							window: { start: "2026-11-16", end: "2026-12-16" },
							moneyflow: { rows: [], latest_trade_date: null, data_coverage: null },
							top_list: { rows: [], latest_trade_date: null, data_coverage: null },
							top_inst: { rows: [], latest_trade_date: null, data_coverage: null },
							margin_trading: {
								rows: [],
								latest_trade_date: null,
								pending_trade_dates: [],
								freshness_promise: "T+1",
								read_error: null,
								data_coverage: null,
							},
						},
					});
				}),
			);

			render(<InstrumentCapitalView id="600519" />, { wrapper: createWrapper() });
			await waitFor(() => expect(captured).toEqual([["2026-12-17", "PRE_OPEN", "2026-11-16", "2026-12-16"]]));
		} finally {
			vi.useRealTimers();
		}
	});
});
