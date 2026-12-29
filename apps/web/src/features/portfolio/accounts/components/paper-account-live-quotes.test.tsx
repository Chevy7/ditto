import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import { HttpResponse, http } from "msw";
import type { ReactNode } from "react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { useQueryClockStore } from "@/features/shell";
import { server } from "@/test/setup-msw";
import type { PaperAccountLedger as PaperLedger, PaperSessionRead } from "../../api/paper-accounts";
import { PaperAccountWorkspace } from "./paper-account-workspace";

const SESSION_READ: PaperSessionRead = {
	session: {
		account_id: "paper-a",
		created_at: "2026-10-15T09:00:00+08:00",
		pause_reason: null,
		revision: 1,
		session_id: "paper-s-1",
		status: "running",
		strategy_id: "strategy-1",
		trade_date: "2026-10-15",
		updated_at: "2026-10-15T09:01:00+08:00",
	},
	executions: [],
	latest_reconciliation: null,
};

const LEDGER_WITH_HOLDING: PaperLedger = {
	account: {
		account_id: "paper-a",
		account_kind: "paper",
		currency: "CNY",
		name: "主 Paper 账户",
		opened_at: "2026-10-15T09:00:00+08:00",
	},
	events: [],
	snapshot: {
		account_id: "paper-a",
		account_kind: "paper",
		as_of: "2026-10-15",
		cash: { available: "50000.00", frozen: "0.00", settled: "50000.00", total: "50000.00" },
		currency: "CNY",
		event_count: 1,
		ledger_hash: "account-ledger:sha256:paper-live-1",
		positions: [
			{
				instrument_id: 600519,
				quantity: "1E+2",
				available_quantity: "100",
				average_cost: "1500.00",
				last_price: "1510.00",
				market_value: "151000.00",
				realized_pnl: "0.00",
				total_fees: "10.00",
				unrealized_pnl: "1000.00",
			},
		],
		realized_pnl: "0.00",
		total_fees: "10.00",
		total_value: "201000.00",
		unrealized_pnl: "1000.00",
		valuation_complete: true,
	},
};

function createWrapper() {
	const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
	return ({ children }: { readonly children: ReactNode }) => (
		<QueryClientProvider client={qc}>{children}</QueryClientProvider>
	);
}

afterEach(() => {
	vi.restoreAllMocks();
	server.resetHandlers();
	useQueryClockStore.getState().reset();
});

describe("Spec A9: PaperAccountWorkspace 5s live quotes polling & zero-network closed/historical guard", () => {
	it("polls live quotes during active live trading session and displays 盘中实时参考 badge and live price", async () => {
		// 2026-10-15 10:00:00 CST (Thursday live session)
		vi.spyOn(Date, "now").mockReturnValue(Date.parse("2026-10-15T02:00:00Z"));
		useQueryClockStore.getState().setLiveBoundary("2026-10-15", "POST_CLOSE");

		let liveQuotesHitCount = 0;
		server.use(
			http.get("/api/v1/portfolio/paper/sessions/paper-s-1", () => HttpResponse.json({ data: SESSION_READ })),
			http.get("/api/v1/portfolio/paper/accounts/paper-a/ledger", () =>
				HttpResponse.json({ data: LEDGER_WITH_HOLDING }),
			),
			http.post("/api/v1/markets/live/quotes", () => {
				liveQuotesHitCount += 1;
				return HttpResponse.json({
					data: {
						clock_mode: "live",
						as_of_date: null,
						market_session: "LIVE",
						short_circuited: false,
						degraded_reason: null,
						fetched_at: "2026-10-15T10:00:00+08:00",
						items: [
							{
								instrument_id: 600519,
								ticker: "600519.SH",
								last_price: 1520.5,
								prev_close: 1500.0,
								change_pct: 1.37,
								volume: 100000,
								amount: 152050000,
							},
						],
					},
				});
			}),
		);

		render(<PaperAccountWorkspace accountId="paper-a" sessionId="paper-s-1" asOf="2026-10-15" />, {
			wrapper: createWrapper(),
		});

		expect(await screen.findByTestId("paper-live-reference-badge")).toHaveTextContent("盘中实时参考");
		expect(await screen.findByTestId("paper-position-live-600519")).toHaveTextContent("1520.50");
		expect(screen.getByRole("region", { name: "模拟账户持仓" })).toHaveTextContent("100 / 100 股");
		expect(liveQuotesHitCount).toBeGreaterThanOrEqual(1);
	});

	it("makes zero live-quotes requests in historical QueryClock mode", async () => {
		vi.spyOn(Date, "now").mockReturnValue(Date.parse("2026-10-15T02:00:00Z"));
		useQueryClockStore.getState().setLiveBoundary("2026-10-15", "POST_CLOSE");
		useQueryClockStore.getState().enterHistorical("2026-10-14", "POST_CLOSE");

		let liveQuotesHitCount = 0;
		server.use(
			http.get("/api/v1/portfolio/paper/sessions/paper-s-1", () => HttpResponse.json({ data: SESSION_READ })),
			http.get("/api/v1/portfolio/paper/accounts/paper-a/ledger", () =>
				HttpResponse.json({ data: LEDGER_WITH_HOLDING }),
			),
			http.post("/api/v1/markets/live/quotes", () => {
				liveQuotesHitCount += 1;
				return HttpResponse.json({ data: { items: [], short_circuited: true, market_session: "HISTORICAL" } });
			}),
		);

		render(<PaperAccountWorkspace accountId="paper-a" sessionId="paper-s-1" asOf="2026-10-14" />, {
			wrapper: createWrapper(),
		});

		await screen.findByTestId("paper-holdings-section");
		await waitFor(() => {
			expect(screen.queryByTestId("paper-live-reference-badge")).not.toBeInTheDocument();
		});
		expect(liveQuotesHitCount).toBe(0);
	});

	it("makes zero live-quotes requests during closed A-share session", async () => {
		// 2026-10-15 20:00:00 CST (after close)
		vi.spyOn(Date, "now").mockReturnValue(Date.parse("2026-10-15T12:00:00Z"));
		useQueryClockStore.getState().setLiveBoundary("2026-10-15", "POST_CLOSE");

		let liveQuotesHitCount = 0;
		server.use(
			http.get("/api/v1/portfolio/paper/sessions/paper-s-1", () => HttpResponse.json({ data: SESSION_READ })),
			http.get("/api/v1/portfolio/paper/accounts/paper-a/ledger", () =>
				HttpResponse.json({ data: LEDGER_WITH_HOLDING }),
			),
			http.post("/api/v1/markets/live/quotes", () => {
				liveQuotesHitCount += 1;
				return HttpResponse.json({ data: { items: [], short_circuited: true, market_session: "CLOSED" } });
			}),
		);

		render(<PaperAccountWorkspace accountId="paper-a" sessionId="paper-s-1" asOf="2026-10-15" />, {
			wrapper: createWrapper(),
		});

		await screen.findByTestId("paper-holdings-section");
		expect(screen.queryByTestId("paper-live-reference-badge")).not.toBeInTheDocument();
		expect(liveQuotesHitCount).toBe(0);
	});
});
