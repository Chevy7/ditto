import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ReactNode } from "react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { bookSignalPlanLeg, confirmSignalPlanLeg, upsertSignalPlan } from "@/api/signal-plans";
import { listWatchlistItems } from "@/api/watchlist-items";
import { LOCAL_WATCHLIST_STORAGE_KEY } from "@/lib/local-watchlist";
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

afterEach(() => {
	localStorage.clear();
});

describe("WatchlistPage Stage N3B — SQLite Persistence, Legacy Migration, PriceRuler, Thesis Editing & QDII T+1 Lag", () => {
	it("migrates legacy localStorage watchlist idempotently to SQLite, renders PriceRuler + thesis editing, preserves QDII T+1 lag label, and syncs linked today plan progress", async () => {
		const user = userEvent.setup();
		localStorage.setItem(LOCAL_WATCHLIST_STORAGE_KEY, JSON.stringify([1000001, 1000040]));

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

		// 1. Automatic one-time import-legacy clears localStorage and persists items in SQLite
		await waitFor(() => {
			expect(localStorage.getItem(LOCAL_WATCHLIST_STORAGE_KEY)).toBeNull();
		});
		const persisted = await listWatchlistItems();
		expect(persisted.map((i) => i.instrument_id)).toEqual([1000001, 1000040]);

		// 2. Boundary panel reflects SQLite persistence (not browser-only)
		expect(screen.getByText(/持久化至本地 SQLite/)).toBeInTheDocument();

		// 3. Linked today plan progress synced live on 600519.SH
		await waitFor(() => {
			expect(screen.getByTestId("watchlist-plan-progress-1000001")).toHaveTextContent(
				"已登记 400 / 700 股 · 余 300 股",
			);
		});

		// 4. QDII T+1 lag label preserved on cross-border ETF (513100.SH 纳指ETF)
		expect(screen.getByTestId("watchlist-qdii-lag-1000040")).toHaveTextContent("QDII T+1");

		// 5. Open inline plan/thesis editor on 600519.SH -> save stop/entry/target/thesis/invalidation -> renders PriceRuler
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
		// PriceRuler SVG rendered with proportional stop/entry/target
		const ruler = screen.getByRole("img", { name: /止损 55\.00.*入场 60\.00.*目标 72\.00/ });
		expect(ruler).toBeInTheDocument();
	});
});
