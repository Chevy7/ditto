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
	it.each([false, true])("实时风险入口按账户和时点判断，独立资金仅限本页（有账户 %s）", async (hasAccount) => {
		const date = LIVE_SIGNAL.signal_date;
		useQueryClockStore.getState().setLiveBoundary(date, "POST_CLOSE");
		if (!hasAccount) {
			server.use(http.get("/api/v1/portfolio/accounts", () => HttpResponse.json({ data: { accounts: [] } })));
		}
		server.use(
			http.get("/api/v1/portfolio/signals/today", () =>
				HttpResponse.json({
					data: {
						signal_date: date,
						active_strategy_count: 1,
						veto_count: 0,
						signals: [{ ...LIVE_SIGNAL, reference_price: 12 }],
					},
				}),
			),
		);
		render(<SignalsPage initialViewMode="verify" />, { wrapper: createWrapper() });
		fireEvent.click(await screen.findByText("展开 1R 头寸试算器"));
		const amount = await screen.findByLabelText("总资金");
		const riskLink = () => screen.queryByRole("link", { name: /独立风险试算/ });
		if (hasAccount) await waitFor(() => expect(riskLink()).toBeVisible());
		fireEvent.change(amount, { target: { value: "1000000" } });
		expect(amount).toHaveValue(1000000);
		expect(screen.getByLabelText("本笔成交股数")).toBeDisabled();
		if (!hasAccount) {
			expect(riskLink()).toBeNull();
			expect(screen.getByText(/选择手工账户后可查看组合风险/)).toBeVisible();
			return;
		}
		const source = () => {
			const href = screen.getByRole("link", { name: /独立风险试算/ }).getAttribute("href");
			const back = new URL(href ?? "", location.origin).searchParams.get("returnTo");
			return new URL(back ?? "", location.origin).searchParams;
		};
		expect(source().get("account_id")).toBeTruthy();
		expect(source().has("historical")).toBe(false);
		fireEvent.click(screen.getByRole("button", { name: "恢复账户权益" }));
		expect(source().has("historical")).toBe(false);
		act(() => useQueryClockStore.getState().enterHistorical(date, "POST_CLOSE"));
		await waitFor(() => expect(source().get("historical")).toBe("1"));
	});

	it("未选择手工账户时不把跨账户列表中的否决套给独立试算", async () => {
		useQueryClockStore.getState().setLiveBoundary(LIVE_SIGNAL.signal_date, "POST_CLOSE");
		server.use(
			http.get("/api/v1/portfolio/accounts", () => HttpResponse.json({ data: { accounts: [] } })),
			http.get("/api/v1/portfolio/signals/today", () =>
				HttpResponse.json({
					data: {
						signal_date: LIVE_SIGNAL.signal_date,
						active_strategy_count: 1,
						veto_count: 1,
						signals: [{ ...LIVE_SIGNAL, is_vetoed: true, veto_reason_code: "Minefield_Event" }],
					},
				}),
			),
		);
		render(<SignalsPage initialViewMode="browse" />, { wrapper: createWrapper() });
		const check = await screen.findByTestId("signal-batch-check-sig-live-1");
		expect(screen.getByTestId("signals-kpi-veto")).toHaveTextContent("—");
		expect(check).not.toHaveAttribute("aria-disabled", "true");
		expect(screen.queryByText(/已否决.*排雷规避/)).toBeNull();
	});

	it("回看独立否决未核，不能借用次日的否决理由、计数或禁用勾选", async () => {
		const date = LIVE_SIGNAL.signal_date;
		useQueryClockStore.getState().setLiveBoundary("2026-10-16", "POST_CLOSE");
		useQueryClockStore.getState().enterHistorical(date, "POST_CLOSE");
		let unscopedReads = 0;
		server.use(
			http.get("/api/v1/portfolio/signals/today", () =>
				HttpResponse.json({
					data: {
						signal_date: date,
						active_strategy_count: 1,
						veto_count: 1,
						signals: [{ ...LIVE_SIGNAL, is_vetoed: true, veto_reason_code: "Minefield_Event" }],
					},
				}),
			),
			http.get("/api/v1/portfolio/signals/vetoes", () => {
				unscopedReads++;
				return HttpResponse.json({ data: { vetoes: [] } });
			}),
		);
		render(<SignalsPage />, { wrapper: createWrapper() });
		await screen.findByText("展开 1R 头寸试算器");
		const check = screen.getByTestId("signal-batch-check-sig-live-1");
		fireEvent.click(check);
		expect(check).toBeChecked();
		expect(screen.getByTestId("signals-kpi-veto")).toHaveTextContent("—");
		expect(screen.getByText(/历史独立否决未核/)).toBeVisible();
		expect(screen.queryByText(/排雷规避/)).toBeNull();
		expect(screen.queryByTestId("signal-unveto-btn-sig-live-1")).toBeNull();
		expect(unscopedReads).toBe(0);
		act(() => useQueryClockStore.getState().returnToLive());
		fireEvent.change(screen.getByLabelText("信号日期"), { target: { value: date } });
		expect(await screen.findByText(/已否决.*排雷规避/)).toBeVisible();
		expect(screen.getByTestId("signal-batch-check-sig-live-1")).toHaveAttribute("aria-disabled", "true");
		expect(screen.getByTestId("signals-kpi-veto")).toHaveTextContent("1");
	});

	it("同日历史只用可核对的本地 1R 权益，浏览和批量均停用按当日账本重算的诊断", async () => {
		const date = LIVE_SIGNAL.signal_date;
		useQueryClockStore.getState().setLiveBoundary(date, "POST_CLOSE");
		const diagnostics: string[] = [];
		server.use(
			http.get("/api/v1/portfolio/signals/today", () =>
				HttpResponse.json({
					data: { signal_date: date, active_strategy_count: 1, veto_count: 0, signals: [LIVE_SIGNAL] },
				}),
			),
			http.get("/api/v1/portfolio/accounts/:accountId/ledger", ({ request, params }) => {
				const historical = new URL(request.url).searchParams.get("ledger_view") === "historical";
				return HttpResponse.json({
					data: {
						events: [],
						snapshot: {
							account_id: params["accountId"],
							account_kind: "manual",
							as_of: date,
							ledger_hash: historical ? "before" : "after",
							total_value: historical ? "210000" : "290000",
							cash: { available: "9000" },
							valuation_complete: true,
							positions: [],
						},
					},
				});
			}),
			http.get("/api/v1/portfolio/signal-plans", () =>
				HttpResponse.json({ data: { plans: [], ledger_hash: "before" } }),
			),
			http.post("/api/v1/portfolio/signals/lot-diagnostics", async ({ request }) => {
				diagnostics.push(await request.text());
				return HttpResponse.json({ detail: "账户只支持当前版本" }, { status: 409 });
			}),
		);
		useQueryClockStore.getState().enterHistorical(date, "POST_CLOSE");
		render(<SignalsPage initialViewMode="batch" />, { wrapper: createWrapper() });
		fireEvent.click(await screen.findByText("展开 1R 头寸试算器"));
		expect(screen.getByLabelText("总资金")).toHaveValue(210000);
		expect(screen.queryByText("核算行业集中度")).toBeNull();
		expect(screen.getByText(/整手与行业诊断暂停/)).toBeVisible();
		fireEvent.click(screen.getByTestId("signals-mode-browse"));
		expect(screen.queryByTestId("signals-lot-diagnostics-strip")).toBeNull();
		expect(diagnostics).toEqual([]);
		server.use(
			http.get("/api/v1/portfolio/signal-plans", () =>
				HttpResponse.json({ data: { plans: [], ledger_hash: "after" } }),
			),
		);
		act(() => useQueryClockStore.getState().returnToLive());
		await waitFor(() => expect(diagnostics.length).toBeGreaterThan(0));
		fireEvent.click(await screen.findByText("展开 1R 头寸试算器"));
		expect(screen.getByText("核算行业集中度")).toBeVisible();
	});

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
