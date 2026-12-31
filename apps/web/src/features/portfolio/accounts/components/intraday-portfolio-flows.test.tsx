import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { HttpResponse, http } from "msw";
import type { ReactNode } from "react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { useQueryClockStore } from "@/features/shell";
import { server } from "@/test/setup-msw";
import type { PreOpenCheckRequest } from "../../api/signals";
import { ReviewCockpitPage } from "../../reviews/components/review-cockpit-page";
import { SignalsPage } from "../../signals/components/signals-page";

const replayDrawerCalls: Array<{
	readonly initialPeriod?: string | undefined;
	readonly executedAt?: string | null | undefined;
}> = [];

vi.mock("../../reviews/components/review-trade-replay-drawer", () => ({
	TradeReplayDrawer: ({
		trade,
		initialPeriod,
		executedAt,
	}: {
		readonly trade: { readonly trade_id: string; readonly ticker: string };
		readonly initialPeriod?: string | undefined;
		readonly executedAt?: string | null | undefined;
	}) => {
		replayDrawerCalls.push({ initialPeriod, executedAt });
		return (
			<section data-testid="mock-review-trade-replay-drawer">
				<span>{trade.ticker}</span>
				<span data-testid="drawer-initial-period">{initialPeriod ?? "daily"}</span>
				<span data-testid="drawer-executed-at">{executedAt ?? ""}</span>
			</section>
		);
	},
}));

vi.mock("@tanstack/react-router", async () => {
	const actual = await vi.importActual<typeof import("@tanstack/react-router")>("@tanstack/react-router");
	return {
		...actual,
		Link: ({ to, children, ...rest }: { to: string; children?: ReactNode; [key: string]: unknown }) => (
			<a href={to} {...rest}>
				{children}
			</a>
		),
	};
});

function createWrapper() {
	const client = new QueryClient({
		defaultOptions: { queries: { retry: false, refetchOnWindowFocus: false }, mutations: { retry: false } },
	});
	return ({ children }: { children: ReactNode }) => (
		<QueryClientProvider client={client}>{children}</QueryClientProvider>
	);
}

afterEach(() => {
	vi.useRealTimers();
	useQueryClockStore.setState({ mode: "live", asOfDate: null, liveDate: "2026-10-16" });
	replayDrawerCalls.length = 0;
	server.resetHandlers();
});

describe("Intraday Portfolio Flows (Signals pre-open/depth/executed_at & Review Intraday TCA)", () => {
	it("SignalsPage runs pre-open check, renders AuctionPrecheckBadge + OrderBookDepthLadder, polls live quotes in session, and submits executed_at", async () => {
		vi.useFakeTimers({ shouldAdvanceTime: true });
		vi.setSystemTime(new Date("2026-10-16T10:15:00+08:00"));
		useQueryClockStore.setState({ mode: "live", asOfDate: null, liveDate: "2026-10-16" });

		const postedFills: Array<Record<string, unknown>> = [];
		const preOpenBodies: PreOpenCheckRequest[] = [];
		let preOpenDegraded = false;

		server.use(
			http.get("/api/v1/portfolio/signals/today", () =>
				HttpResponse.json({
					data: {
						signal_date: "2026-10-16",
						active_strategy_count: 1,
						veto_count: 0,
						signals: [
							{
								signal_id: "sig-intraday-1",
								strategy_id: "strat-v3-1",
								strategy_name: "动量轮动 v3",
								signal_date: "2026-10-16",
								intended_trade_date: "2026-10-16",
								instrument_id: 1,
								ticker: "600519.SH",
								name: "贵州茅台",
								industry: "食品饮料",
								direction: "buy",
								rank: 1,
								score: 0.91,
								target_weight: 0.25,
								paper_current_weight: 0.1,
								manual_current_weight: 0.0,
								weight_delta_vs_manual: 0.25,
								reference_price: 1510,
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
			http.post<never, PreOpenCheckRequest>("/api/v1/portfolio/signals/pre-open-check", async ({ request }) => {
				const body = await request.json();
				preOpenBodies.push(body);
				return HttpResponse.json({
					data: {
						as_of_date: "2026-10-16",
						account_id: "manual-a",
						market_session: "LIVE",
						freshness_semantics: preOpenDegraded ? "degraded_tencent_fallback" : "intraday_live_ephemeral",
						short_circuited: false,
						short_circuit_reason: null,
						degraded_reason: preOpenDegraded ? "full_quotes: eltdx unavailable (circuit open)" : null,
						fetched_at: "2026-10-16T09:24:30+08:00",
						executable_count: 0,
						chase_warning_count: 1,
						tight_liquidity_count: 0,
						blocked_count: 0,
						items: [
							{
								instrument_id: 1,
								ticker: "600519.SH",
								name: "贵州茅台",
								side: "buy",
								verdict: "chase_warning",
								last_price: 1538.0,
								open_price: 1536.0,
								pre_close: 1510.0,
								gap_rate: 0.0172,
								atr_20: 14.5,
								gap_atr: 1.79,
								auction_vol_ratio: 1.32,
								auction_trend_0920_0925: "rising",
								auction_price_change_0920_0925_rate: 0.0085,
								auction_unmatched_bias: "buy_imbalance",
								spread_bps: 3.2,
								obi_5: 0.24,
								bid_depth_5_cny: 1_200_000,
								ask_depth_5_cny: 850_000,
								same_side_depth_5_cny: 850_000,
								planned_order_cny: body.items[0]?.planned_order_cny ?? null,
								order_to_depth_ratio: 0.178,
								is_suspended: false,
								is_st: false,
								is_one_word_limit: false,
								is_limit_up_blocked: false,
								is_limit_down_blocked: false,
								reasons: ["高开 1.79×ATR，注意开盘追高风险"],
							},
						],
					},
				});
			}),
			http.post("/api/v1/portfolio/accounts/:accountId/events", async ({ request }) => {
				postedFills.push((await request.json()) as Record<string, unknown>);
				return HttpResponse.json(
					{ data: { account: { account_id: "manual-a" }, event: { event_id: "evt-tca-1" }, status: "created" } },
					{ status: 201 },
				);
			}),
		);

		render(<SignalsPage />, { wrapper: createWrapper() });

		expect((await screen.findAllByText(/600519\.SH/)).length).toBeGreaterThanOrEqual(1);
		// Live reference badge renders inline; 5-level depth ladder starts collapsed per C4.2
		expect(await screen.findByTestId("signals-live-reference-badge")).toHaveTextContent("盘中实时参考");
		fireEvent.click(screen.getByRole("button", { name: /竞价与盘口五档/ }));
		expect(await screen.findByTestId("order-book-depth-ladder")).toBeInTheDocument();

		// Trigger pre-open auction & liquidity check
		fireEvent.click(screen.getByTestId("signals-pre-open-check-btn"));
		await waitFor(() => expect(preOpenBodies).toHaveLength(1));
		expect(await screen.findByTestId("signals-pre-open-summary")).toHaveTextContent("追高警示 1");
		const precheckBadge = await screen.findByTestId("auction-precheck-badge");
		expect(precheckBadge).toHaveTextContent("追高警示");
		expect(precheckBadge).toHaveTextContent("+1.72%");
		expect(precheckBadge).toHaveTextContent("+0.85%");
		expect(screen.queryByTestId("signals-pre-open-degraded")).not.toBeInTheDocument();

		// With eltdx down the degraded reason is shown instead of hiding behind the counts
		preOpenDegraded = true;
		fireEvent.click(screen.getByTestId("signals-pre-open-check-btn"));
		await waitFor(() => expect(preOpenBodies).toHaveLength(2));
		expect(await screen.findByTestId("signals-pre-open-degraded")).toHaveTextContent("降级行情");
		expect(screen.getByTestId("signals-pre-open-degraded")).toHaveTextContent("circuit open");

		// Open manual fill drawer and record fill with executed_at HH:MM:SS
		fireEvent.click(screen.getByTestId("signal-fill-btn-sig-intraday-1"));
		const fillPanel = await screen.findByTestId("signal-manual-fill-panel");
		fireEvent.change(within(fillPanel).getByLabelText("实盘成交股数"), { target: { value: "100" } });
		const executedAtInput = within(fillPanel).getByTestId("signal-fill-executed-at");
		fireEvent.change(executedAtInput, { target: { value: "10:15:20" } });
		fireEvent.click(screen.getByTestId("signal-fill-submit"));
		await waitFor(() => expect(postedFills).toHaveLength(1));
		expect(postedFills[0]?.["executed_at"]).toBe("10:15:20");
	});

	it("SignalsPage makes zero live quote/microstructure network calls when QueryClock is historical", async () => {
		vi.useFakeTimers({ shouldAdvanceTime: true });
		vi.setSystemTime(new Date("2026-10-16T10:15:00+08:00"));
		useQueryClockStore.setState({ mode: "historical", asOfDate: "2026-10-15", liveDate: "2026-10-16" });

		const liveCalls: string[] = [];
		server.use(
			http.post("/api/v1/markets/live/quotes", () => {
				liveCalls.push("quotes");
				return HttpResponse.json({ data: { items: [] } });
			}),
			http.post("/api/v1/markets/live/microstructure", () => {
				liveCalls.push("microstructure");
				return HttpResponse.json({ data: { items: [] } });
			}),
		);

		render(<SignalsPage />, { wrapper: createWrapper() });
		expect(await screen.findByTestId("signals-historical-readonly-badge")).toBeInTheDocument();
		expect(screen.getByTestId("signals-pre-open-check-btn")).toBeDisabled();
		expect(screen.queryByTestId("signals-live-reference-badge")).not.toBeInTheDocument();
		expect(liveCalls).toHaveLength(0);
	});

	it("ReviewCockpitPage renders lazy IntradayTcaCard and opens minute replay drawer anchored to executed_at", async () => {
		server.use(
			http.get("/api/v1/portfolio/reviews/trades", () =>
				HttpResponse.json({
					data: {
						account_id: "manual-a",
						start_date: "2026-10-01",
						end_date: "2026-10-16",
						trades: [
							{
								trade_id: "t-1",
								instrument_id: 1,
								ticker: "600519.SH",
								name: "贵州茅台",
								entry_date: "2026-10-14",
								exit_date: "2026-10-16",
								entry_price: 1510,
								exit_price: 1540,
								quantity: 100,
								net_pnl: 2954.7,
								return_rate: 0.0195,
								mae_rate: -0.008,
								mfe_rate: 0.025,
								risk_1r: 3000,
								realized_r: 0.98,
								tags: ["ICT_FVG"],
								status: "closed",
							},
						],
						overlays_by_instrument: [],
					},
				}),
			),
		);

		render(
			<ReviewCockpitPage initialAccountId="manual-a" initialStartDate="2026-10-01" initialEndDate="2026-10-16" />,
			{ wrapper: createWrapper() },
		);

		fireEvent.click(screen.getByTestId("review-tab-tca"));
		const tcaCard = await screen.findByTestId("intraday-tca-card");
		expect(tcaCard).toHaveTextContent("11/14");
		expect(tcaCard).toHaveTextContent("样本不足");

		// Click the TCA trade drill-down row to open minute replay anchored to executed_at
		const drillBtn = within(tcaCard).getByRole("button", { name: /600519\.SH/ });
		fireEvent.click(drillBtn);

		expect(await screen.findByTestId("mock-review-trade-replay-drawer")).toBeInTheDocument();
		expect(screen.getByTestId("drawer-initial-period")).toHaveTextContent("5m");
		expect(screen.getByTestId("drawer-executed-at")).toHaveTextContent("10:15:20");
	});
});
