import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { HttpResponse, http } from "msw";
import type { ReactNode } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ApiError } from "@/api/errors";
import { bookSignalPlanLeg, confirmSignalPlanLeg, upsertSignalPlan } from "@/entities/account";
import { batchUpsertWatchlistItems, listWatchlistItems } from "@/entities/instrument";
import { useQueryClockStore } from "@/entities/query-clock";
import { server } from "@/test/setup-msw";
import { WatchlistPage } from "./watchlist-page";

vi.mock("@tanstack/react-router", async () => {
	const actual = await vi.importActual<typeof import("@tanstack/react-router")>("@tanstack/react-router");
	return {
		...actual,
		useNavigate: () => vi.fn(),
		Link: ({
			to,
			params,
			children,
			...rest
		}: {
			to: string;
			params?: Record<string, string>;
			children?: ReactNode;
			[key: string]: unknown;
		}) => {
			const href = params?.["id"] ? to.replace("$id", params["id"]) : to;
			return (
				<a href={href} {...rest}>
					{children}
				</a>
			);
		},
	};
});

function createWrapper() {
	const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
	return ({ children }: { children: ReactNode }) => (
		<QueryClientProvider client={client}>{children}</QueryClientProvider>
	);
}

const MOCK_ENTRIES: Readonly<
	Record<
		number,
		{
			readonly instrument_id: number;
			readonly ticker: string;
			readonly name: string;
			readonly exchange: string;
			readonly asset_class: "stock" | "etf";
			readonly is_active: boolean;
		}
	>
> = {
	1000001: {
		instrument_id: 1000001,
		ticker: "600519.SH",
		name: "贵州茅台",
		exchange: "SSE",
		asset_class: "stock",
		is_active: true,
	},
	1000040: {
		instrument_id: 1000040,
		ticker: "513100.SH",
		name: "纳指ETF",
		exchange: "SSE",
		asset_class: "etf",
		is_active: true,
	},
};

describe("WatchlistPage — SQLite Persistence, PriceRuler, Thesis Editing & QDII T+1 Lag", () => {
	beforeEach(() => {
		useQueryClockStore.getState().setLiveBoundary("2026-12-15", "POST_CLOSE");
	});
	afterEach(() => {
		useQueryClockStore.getState().reset();
	});
	it("keeps an outstanding list distinct from an unstarted watchlist and never infers a zero plan count on error", async () => {
		let release = () => {};
		const waiting = new Promise<void>((r) => {
			release = r;
		});
		server.use(
			http.get("/api/v1/markets/watchlist/items", async () => {
				await waiting;
				return HttpResponse.json({ data: { items: [] } });
			}),
			http.get("/api/v1/portfolio/signal-plans", () => HttpResponse.json({ detail: "计划服务故障" }, { status: 503 })),
		);
		render(
			<WatchlistPage
				resolveEntry={async (id) => MOCK_ENTRIES[id]!}
				searchCatalog={async () => ({ items: Object.values(MOCK_ENTRIES), total: 2 })}
				observationQuery={{
					data: { stock: "2026-10-15", etf: "2026-10-14", commonDate: "2026-10-14" },
					isLoading: false,
					isError: false,
					refetch: vi.fn(),
				}}
			/>,
			{ wrapper: createWrapper() },
		);
		expect(await screen.findByText("正在读取自选清单")).toBeInTheDocument();
		expect(screen.queryByText("尚未添加标的")).toBeNull();
		release();
		expect(await screen.findByText("尚未添加标的")).toBeInTheDocument();
		expect(await screen.findByRole("button", { name: "重试读取计划" })).toBeEnabled();
		expect(screen.queryByText(/已同步 0/)).toBeNull();
	});
	it("shows a saved plan outside the list and adds its symbol only after an explicit action", async () => {
		const user = userEvent.setup();
		const plan = await upsertSignalPlan({
			plan_id: "external",
			account_id: "manual-a",
			signal_date: "2026-10-15",
			basis_close_date: "2026-10-14",
			earliest_executable_date: "2026-10-16",
			instrument_id: 1000001,
			side: "sell",
			planned_shares: 700,
			plan_price: 60,
		});
		let added = false;
		server.use(
			http.get("/api/v1/markets/watchlist/items", () => {
				if (!added) return HttpResponse.json({ data: { items: [] } });
			}),
			http.get("/api/v1/portfolio/signal-plans", () =>
				HttpResponse.json({ data: { plans: [plan], ledger_hash: "one" } }),
			),
			http.put("/api/v1/markets/watchlist/items/1000001", () => {
				added = true;
			}),
		);
		render(
			<WatchlistPage
				resolveEntry={async (id) => MOCK_ENTRIES[id]!}
				searchCatalog={async () => ({ items: Object.values(MOCK_ENTRIES), total: 2 })}
				observationQuery={{
					data: { stock: "2026-10-15", etf: "2026-10-14", commonDate: "2026-10-14" },
					isLoading: false,
					isError: false,
					refetch: vi.fn(),
				}}
			/>,
			{ wrapper: createWrapper() },
		);
		await user.click(await screen.findByRole("button", { name: /快看已有计划.*1/ }));
		const saved = await screen.findByTestId("watchlist-saved-external");
		await waitFor(() => expect(saved).toHaveTextContent("贵州茅台 600519"));
		expect(saved).toHaveTextContent("最早 2026-10-16");
		expect(saved).toHaveTextContent("卖出 700 股");
		expect(saved).toHaveTextContent("未添加");
		expect(added).toBe(false);
		await user.click(screen.getByRole("button", { name: "添加贵州茅台到自选" }));
		await waitFor(() => expect(saved).toHaveTextContent("已在自选"));
		expect(added).toBe(true);
		expect(await screen.findByTestId("watchlist-plan-progress-1000001")).toBeInTheDocument();
	});

	it("withholds late edits and both sources of cross-account progress until returning to live", async () => {
		const user = userEvent.setup();
		const input = {
			plan_id: "late-watchlist",
			account_id: "manual-a",
			signal_date: "2026-12-14",
			basis_close_date: "2026-12-11",
			earliest_executable_date: "2026-12-14",
			instrument_id: 1000001,
			side: "sell" as const,
			planned_shares: 700,
			plan_price: 60,
		};
		await upsertSignalPlan(input);
		const plan = await confirmSignalPlanLeg(input.plan_id, { shares: 300, price: 60, executed_at: "10:15:00" });
		const items = await batchUpsertWatchlistItems([{ instrument_id: 1000001, sort_order: 0 }]);
		expect(items[0]?.today_plan_progress?.confirmed_pending_shares).toBe(300);
		server.use(
			http.get("/api/v1/portfolio/signal-plans", () =>
				HttpResponse.json({
					data: {
						plans: [{ ...plan, created_at: "2026-12-14T08:45:00+08:00", updated_at: "2026-12-15T09:00:00+08:00" }],
						ledger_hash: null,
					},
				}),
			),
		);
		render(
			<WatchlistPage
				resolveEntry={async (id) => MOCK_ENTRIES[id]!}
				searchCatalog={async () => ({ items: Object.values(MOCK_ENTRIES), total: 2 })}
				observationQuery={{
					data: { stock: "2026-12-15", etf: "2026-12-15", commonDate: "2026-12-15" },
					isLoading: false,
					isError: false,
					refetch: vi.fn(),
				}}
			/>,
			{ wrapper: createWrapper() },
		);
		expect(await screen.findByTestId("watchlist-plan-progress-1000001")).toHaveTextContent("待登记 300 股");
		expect(await screen.findByText("今日关联计划进度")).toBeVisible();
		act(() => useQueryClockStore.getState().enterHistorical("2026-12-14", "POST_CLOSE"));
		await screen.findByRole("button", { name: "重试读取计划" });
		expect(screen.queryByTestId("watchlist-plan-progress-1000001")).toBeNull();
		expect(screen.queryByText("今日关联计划进度")).toBeNull();
		expect(screen.queryByRole("button", { name: /快看已有计划/ })).toBeNull();
		act(() => useQueryClockStore.getState().enterHistorical("2026-12-15", "PRE_OPEN"));
		await user.click(await screen.findByRole("button", { name: /快看已有计划.*1/ }));
		const saved = await screen.findByTestId("watchlist-saved-late-watchlist");
		expect(saved).toHaveTextContent("卖出 700 股");
		expect(saved).toHaveTextContent("账户 manual-a");
		expect(saved).not.toHaveTextContent("待登记 300 股");
		expect(screen.queryByTestId("watchlist-plan-progress-1000001")).toBeNull();
		expect(screen.queryByText("今日关联计划进度")).toBeNull();
		await user.keyboard("{Escape}");
		act(() => useQueryClockStore.getState().returnToLive());
		expect(await screen.findByTestId("watchlist-plan-progress-1000001")).toHaveTextContent("待登记 300 股");
		expect(await screen.findByText("今日关联计划进度")).toBeVisible();
	});

	it("loads SQLite watchlist items, renders PriceRuler + thesis editing, preserves QDII T+1 lag label, and syncs linked today plan progress", async () => {
		const user = userEvent.setup();
		await batchUpsertWatchlistItems([
			{ instrument_id: 1000001, sort_order: 0 },
			{ instrument_id: 1000040, sort_order: 1 },
		]);

		await upsertSignalPlan({
			plan_id: "plan-wl-700",
			account_id: "manual-a",
			signal_date: "2026-10-15",
			basis_close_date: "2026-10-14",
			earliest_executable_date: "2026-10-15",
			instrument_id: 1000001,
			side: "sell",
			planned_shares: 700,
			plan_price: 60.0,
		});
		await confirmSignalPlanLeg("plan-wl-700", { shares: 400, price: 60.0, executed_at: "10:15:00" });
		await bookSignalPlanLeg("plan-wl-700", {
			actor: "trader",
			trade_date: "2026-10-15",
			settlement_date: "2026-10-15",
		});

		render(
			<WatchlistPage
				resolveEntry={async (id) => MOCK_ENTRIES[id]!}
				searchCatalog={async () => ({ items: Object.values(MOCK_ENTRIES), total: 2 })}
				observationQuery={{
					data: { stock: "2026-10-15", etf: "2026-10-14", commonDate: "2026-10-14" },
					isLoading: false,
					isError: false,
					refetch: vi.fn(),
				}}
			/>,
			{ wrapper: createWrapper() },
		);

		const persisted = await listWatchlistItems();
		expect(persisted.map((i) => i.instrument_id)).toEqual([1000001, 1000040]);

		// Boundary panel reflects SQLite persistence
		expect(screen.getByText(/保存在本机/)).toBeInTheDocument();

		// Linked today plan progress synced live on 600519.SH
		await waitFor(() => {
			expect(screen.getByTestId("watchlist-plan-progress-1000001")).toHaveTextContent(
				"已登记 400 / 700 股 · 余 300 股",
			);
		});

		// QDII T+1 lag label preserved on cross-border ETF (513100.SH 纳指ETF)
		expect(screen.getByTestId("watchlist-qdii-lag-1000040")).toHaveTextContent("QDII T+1");

		// Open inline plan/thesis editor on 600519.SH -> save stop/entry/target/thesis/invalidation -> renders PriceRuler
		await user.click(screen.getByTestId("watchlist-edit-plan-1000001"));
		fireEvent.change(screen.getByLabelText("计划入场价"), { target: { value: "60" } });
		fireEvent.change(screen.getByLabelText("计划止损价"), { target: { value: "55" } });
		fireEvent.change(screen.getByLabelText("计划目标价"), { target: { value: "72" } });
		fireEvent.change(screen.getByLabelText("关注逻辑"), { target: { value: "核心动量回踩确认" } });
		fireEvent.change(screen.getByLabelText("失效条件"), { target: { value: "跌破 55 元放量" } });
		await user.click(screen.getByTestId("watchlist-save-plan-1000001"));

		await waitFor(() => {
			expect(screen.getByText("核心动量回踩确认")).toBeInTheDocument();
			expect(screen.getByText(/跌破 55 元放量/)).toBeInTheDocument();
		});
		const ruler = screen.getByRole("img", { name: /止损 55\.00.*入场 60\.00.*目标 72\.00/ });
		expect(ruler).toBeInTheDocument();
	});

	it("renders unknown and delisted rows persisted in SQLite watchlist", async () => {
		await batchUpsertWatchlistItems([
			{ instrument_id: 1000001, sort_order: 0 },
			{ instrument_id: 9999999, sort_order: 1 },
			{ instrument_id: 3000121, sort_order: 2 },
		]);

		const { container } = render(
			<WatchlistPage
				resolveEntry={async (id) => {
					if (id === 9999999) {
						throw new ApiError({ status: 404, message: "not found", payload: null });
					}
					if (id === 3000121) {
						return {
							instrument_id: 3000121,
							ticker: "600121",
							name: "已退市样本",
							exchange: "SSE",
							asset_class: "stock",
							is_active: false,
						};
					}
					return MOCK_ENTRIES[id]!;
				}}
				searchCatalog={async () => ({ items: Object.values(MOCK_ENTRIES), total: 2 })}
				observationQuery={{
					data: { stock: "2026-10-15", etf: "2026-10-14", commonDate: "2026-10-14" },
					isLoading: false,
					isError: false,
					refetch: vi.fn(),
				}}
			/>,
			{ wrapper: createWrapper() },
		);

		await waitFor(() => {
			const unknownRow = container.querySelector('[data-info-unit="watchlist-row"][data-row-state="unknown"]');
			expect(unknownRow).not.toBeNull();
			expect(unknownRow?.textContent).toContain("目录中未找到");
			const delistedRow = container.querySelector('[data-info-unit="watchlist-row"][data-row-state="delisted"]');
			expect(delistedRow).not.toBeNull();
			expect(delistedRow?.textContent).toContain("已退市样本");
		});
	});
});
