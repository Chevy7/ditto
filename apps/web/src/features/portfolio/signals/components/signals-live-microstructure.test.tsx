import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { HttpResponse, http } from "msw";
import type { ReactNode } from "react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { useQueryClockStore } from "@/features/shell";
import { server } from "@/test/setup-msw";
import { SignalsPage } from "./signals-page";

function createWrapper() {
	const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
	return ({ children }: { children: ReactNode }) => (
		<QueryClientProvider client={client}>{children}</QueryClientProvider>
	);
}

const LIVE_SIGNAL = {
	signal_id: "sig-live-1",
	strategy_id: "strat-v3-1",
	strategy_name: "核心动量 v3",
	signal_date: "2026-10-15",
	intended_trade_date: "2026-10-15",
	instrument_id: 1000001,
	ticker: "600519.SH",
	name: "贵州茅台",
	industry: "食品饮料",
	direction: "buy" as const,
	rank: 1,
	score: 0.95,
	target_weight: 0.2,
	paper_current_weight: 0,
	manual_current_weight: 0,
	weight_delta_vs_manual: 0.2,
	reference_price: 1500.0,
	is_suspended: false,
	is_one_word_limit: false,
	has_recent_unlock_30d: false,
	is_vetoed: false,
	veto_reason_code: null,
};

afterEach(() => {
	vi.restoreAllMocks();
	server.resetHandlers();
	useQueryClockStore.getState().reset();
});

describe("SignalsPage historical live microstructure guard (#18)", () => {
	it("不以补录后的权重推断历史持有信号的交易方向，返回实时后恢复", async () => {
		const date = "2026-10-15";
		useQueryClockStore.getState().setLiveBoundary(date, "POST_CLOSE");
		useQueryClockStore.getState().enterHistorical(date, "POST_CLOSE");
		server.use(
			http.get("/api/v1/portfolio/signals/today", () =>
				HttpResponse.json({
					data: {
						signal_date: date,
						active_strategy_count: 1,
						veto_count: 0,
						signals: [
							{
								...LIVE_SIGNAL,
								direction: "hold",
								manual_current_weight: 0.287,
								paper_current_weight: 0.161,
								weight_delta_vs_manual: -0.087,
							},
						],
					},
				}),
			),
		);
		render(<SignalsPage />, { wrapper: createWrapper() });
		const queue = await screen.findByRole("region", { name: "今日策略目标信号列表" });
		await screen.findByText("持有");
		expect(queue).not.toHaveTextContent(/28\.7%|16\.1%|8\.7/);
		expect(queue).toHaveTextContent("20.0%");
		expect(await screen.findByText(/无法核对历史账户权重/)).toBeVisible();
		expect(screen.queryByTestId("signal-plan-execution-panel")).toBeNull();
		act(() => useQueryClockStore.getState().returnToLive());
		expect(await screen.findByText("28.7%")).toBeVisible();
		expect(screen.getByText("16.1%")).toBeVisible();
	});

	it("ties live pre-open fills to the plan journal cutoff, excluding same-day cash entries", async () => {
		const date = "2026-10-15";
		useQueryClockStore.getState().setLiveBoundary(date, "PRE_OPEN");
		const reads: string[] = [];
		server.use(
			http.get("/api/v1/portfolio/signals/today", () =>
				HttpResponse.json({
					data: { signal_date: date, active_strategy_count: 1, veto_count: 0, signals: [LIVE_SIGNAL] },
				}),
			),
			http.get("/api/v1/portfolio/accounts/:accountId/ledger", ({ request, params }) => {
				const q = new URL(request.url).searchParams;
				const working = q.get("ledger_view") === "working";
				const revision = working ? "with-deposit" : "previous";
				reads.push([q.get("as_of_date"), q.get("phase"), q.get("ledger_view"), revision].join("/"));
				return HttpResponse.json({
					data: {
						events: working ? [{ event_type: "deposit", trade_date: date, amount: "10000" }] : [],
						snapshot: {
							account_id: params["accountId"],
							account_kind: "manual",
							as_of: working ? date : "2026-10-14",
							ledger_hash: revision,
							total_value: working ? "210000" : "200000",
							cash: { available: working ? "19000" : "9000" },
							valuation_complete: true,
							positions: [],
						},
					},
				});
			}),
			http.get("/api/v1/portfolio/signal-plans", () =>
				HttpResponse.json({ data: { ledger_hash: "previous", plans: [] } }),
			),
		);
		render(<SignalsPage />, { wrapper: createWrapper() });
		const fill = await screen.findByTestId("signal-fill-btn-sig-live-1");
		await waitFor(() => expect(reads).toContain("2026-10-15/PRE_OPEN//previous"));
		await waitFor(() => expect(fill).toBeEnabled());
		fireEvent.click(screen.getByText("展开 1R 头寸试算器"));
		expect(screen.getByLabelText("总资金")).toHaveValue(200000);
		expect(screen.getByText(/盘前账户权益 · 未含当日流水/)).toBeVisible();
		expect(screen.queryByText(/计划与账户流水不一致/)).toBeNull();
	});

	it("keeps historical prices and journal revisions separate from a warm live ledger on the same date", async () => {
		const date = "2026-10-15";
		useQueryClockStore.getState().setLiveBoundary(date, "POST_CLOSE");
		const reads: string[] = [];
		server.use(
			http.get("/api/v1/portfolio/accounts/:accountId/ledger", ({ request, params }) => {
				const q = new URL(request.url).searchParams;
				reads.push([q.get("as_of_date"), q.get("phase"), q.get("ledger_view"), q.get("mark_to_market")].join("/"));
				return HttpResponse.json({
					data: {
						account_id: params["accountId"],
						events: [],
						snapshot: {
							total_value: q.get("ledger_view") === "historical" ? "210000" : "290000",
							cash: { available: "9000" },
							valuation_complete: true,
							positions: [],
						},
					},
				});
			}),
		);
		render(<SignalsPage />, { wrapper: createWrapper() });
		await waitFor(() => expect(reads.length).toBeGreaterThan(0));
		expect(reads).toContain("2026-10-15/POST_CLOSE/working/true");
		act(() => useQueryClockStore.getState().enterHistorical(date, "POST_CLOSE"));
		await waitFor(() => expect(reads).toContain("2026-10-15/POST_CLOSE/historical/true"));
		act(() => useQueryClockStore.getState().enterHistorical(date, "PRE_OPEN"));
		await waitFor(() => expect(reads).toContain("2026-10-15/PRE_OPEN/historical/true"));
		expect(reads.at(-1)).toBe("2026-10-15/PRE_OPEN/historical/true");
	});
	it("immediately hides live L5 OrderBookDepthLadder when QueryClock switches from live to historical", async () => {
		// 2026-10-15 10:00:00 CST (Thursday live session)
		vi.spyOn(Date, "now").mockReturnValue(Date.parse("2026-10-15T02:00:00Z"));
		useQueryClockStore.getState().setLiveBoundary("2026-10-15", "POST_CLOSE");

		server.use(
			http.get("/api/v1/portfolio/signals/today", ({ request }) => {
				const url = new URL(request.url);
				const reqDate = url.searchParams.get("signal_date") ?? "2026-10-15";
				return HttpResponse.json({
					data: {
						signal_date: reqDate,
						active_strategy_count: 1,
						veto_count: 0,
						signals: [{ ...LIVE_SIGNAL, signal_date: reqDate, intended_trade_date: reqDate }],
					},
				});
			}),
			http.post("/api/v1/markets/live/microstructure", () =>
				HttpResponse.json({
					data: {
						clock_mode: "live",
						as_of_date: null,
						market_session: "LIVE",
						short_circuited: false,
						degraded_reason: null,
						fetched_at: "2026-10-15T10:00:00+08:00",
						items: [
							{
								instrument_id: 1000001,
								ticker: "600519.SH",
								buy_levels: [{ price: 1499.9, volume: 1000 }],
								sell_levels: [{ price: 1500.1, volume: 1200 }],
								spread_bps: 1.33,
								obi_5: -0.09,
								same_side_depth_5_cny: 1800000,
								order_to_depth_ratio: 0.05,
								warning_reasons: [],
							},
						],
					},
				}),
			),
		);

		render(<SignalsPage />, { wrapper: createWrapper() });

		// In live mode during trading session, L5 depth ladder starts collapsed per C4.2 and opens on click
		fireEvent.click(await screen.findByRole("button", { name: /竞价与盘口五档/ }));
		expect(await screen.findByTestId("order-book-depth-ladder")).toBeInTheDocument();

		// Switch QueryClock to historical snapshot -> wait for historical view to settle with selected signal
		act(() => {
			useQueryClockStore.getState().enterHistorical("2026-10-14", "POST_CLOSE");
		});

		await screen.findByText(/历史快照只读/);
		const matchedRows = await screen.findAllByText(/贵州茅台/);
		expect(matchedRows.length).toBeGreaterThan(0);

		// Stale keepPreviousData live L5 depth must NOT leak into the settled historical snapshot
		expect(screen.queryByTestId("order-book-depth-ladder")).not.toBeInTheDocument();
	});
});
