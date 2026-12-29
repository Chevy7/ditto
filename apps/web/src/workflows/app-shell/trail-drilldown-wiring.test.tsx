import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { HttpResponse, http } from "msw";
import type { ReactNode } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { MarketsCalendarPage, WatchlistPage } from "@/features/markets";
import { useNavigationTrailStore } from "@/features/navigation";
import { ReviewCockpitPage, SignalsPage } from "@/features/portfolio";
import { ScreenerPage } from "@/features/screener";
import { useQueryClockStore } from "@/features/shell";
import { HomePage } from "@/features/today";
import { server } from "@/test/setup-msw";

const mockNavigate = vi.fn();

vi.mock("@tanstack/react-router", async () => {
	const actual = await vi.importActual<typeof import("@tanstack/react-router")>("@tanstack/react-router");
	return {
		...actual,
		useNavigate: () => mockNavigate,
		useRouter: () => ({ routesById: {}, navigate: mockNavigate }),
		useLocation: () => ({ pathname: "/" }),
		useMatches: () => [],
		Link: ({
			children,
			to,
			onClick,
			...props
		}: {
			children?: ReactNode;
			to: string;
			onClick?: (e: React.MouseEvent<HTMLAnchorElement>) => void;
			[key: string]: unknown;
		}) => (
			<a
				href={to}
				onClick={(e) => {
					e.preventDefault();
					onClick?.(e);
				}}
				{...props}
			>
				{children}
			</a>
		),
	};
});

function renderWithQuery(ui: ReactNode) {
	const qc = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
	return render(<QueryClientProvider client={qc}>{ui}</QueryClientProvider>);
}

describe("Spec A4: Global navigation trail stack push across all 6 drill-down surfaces", () => {
	beforeEach(() => {
		mockNavigate.mockReset().mockResolvedValue(undefined);
		useNavigationTrailStore.getState().clearTrail();
		useQueryClockStore.getState().reset();
	});

	afterEach(() => {
		server.resetHandlers();
	});

	it("pushes trail frame when drilling down from Screener to instrument chart", async () => {
		useQueryClockStore.getState().setLiveBoundary("2026-12-12", "POST_CLOSE");
		server.use(
			http.get("/api/v1/markets/screener/changes", () =>
				HttpResponse.json({
					data: {
						observation_date: "2026-06-05",
						status: "changes_found",
						comparable_screener_count: 1,
						watched_screener_count: 1,
						temporal_context: {
							observation_date: "2026-06-05",
							basis_close_date: "2026-06-04",
							earliest_executable_date: "2026-06-06",
						},
						items: [
							{
								instrument_id: 100001,
								ticker: "600519.SH",
								name: "贵州茅台",
								close: 1500,
								sparkline_10d: [1480, 1490, 1500],
								sources: [
									{
										screener_id: "mom-20",
										screener_name: "动量精选",
										change_kind: "added",
										current_date: "2026-06-05",
										comparison_date: "2026-06-04",
										rank: 2,
										prev_rank: 5,
										top_k1: 10,
										buffer_k2: 15,
										score: 0.9,
										prev_score: 0.8,
										hit_value: 0.9,
										threshold: 0.5,
									},
								],
							},
						],
					},
				}),
			),
		);

		renderWithQuery(<ScreenerPage />);
		const link = await screen.findByTestId("screener-open-chart-100001");
		fireEvent.click(link);

		const frames = useNavigationTrailStore.getState().frames;
		expect(frames).toHaveLength(1);
		expect(frames[0]?.route).toBe("/markets/screener");
		expect(frames[0]?.selectionKey).toBe("100001");
		await waitFor(() =>
			expect(mockNavigate).toHaveBeenNthCalledWith(
				2,
				expect.objectContaining({
					to: "/instruments/$id",
					params: { id: "100001" },
					search: expect.objectContaining({ source: "screener" }),
				}),
			),
		);
		expect(mockNavigate).toHaveBeenNthCalledWith(
			1,
			expect.objectContaining({
				to: "/markets/screener",
				replace: true,
				resetScroll: false,
				search: expect.objectContaining({ row: 100001 }),
			}),
		);
	});

	it("pushes trail frame when drilling down from Signals to instrument chart", async () => {
		server.use(
			http.get("/api/v1/portfolio/signals/today", () =>
				HttpResponse.json({
					data: {
						signal_date: "2026-06-05",
						active_strategy_count: 1,
						veto_count: 0,
						signals: [
							{
								signal_id: 'sig-"trail"-1',
								strategy_id: "s1",
								strategy_name: "动量 v3",
								signal_date: "2026-06-05",
								intended_trade_date: "2026-06-05",
								instrument_id: 100001,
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
								reference_price: 1500,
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

		renderWithQuery(<SignalsPage />);
		const link = await screen.findByTestId("signal-open-chart-100001");
		fireEvent.click(link);

		const frames = useNavigationTrailStore.getState().frames;
		expect(frames).toHaveLength(1);
		expect(frames[0]?.route).toBe("/portfolio/signals");
		expect(frames[0]?.selectionKey).toBe('sig-"trail"-1');
		expect(frames[0]?.focusSelector).toBeDefined();
		expect(document.querySelector(frames[0]?.focusSelector ?? "body")).toBe(link);
	});

	it("pushes trail frame when drilling down from Review Cockpit to accounts ledger", async () => {
		renderWithQuery(
			<ReviewCockpitPage initialAccountId="manual-a" initialStartDate="2026-09-01" initialEndDate="2026-09-18" />,
		);

		const netInflow = await screen.findByTestId("review-net-inflow");
		fireEvent.click(netInflow);

		const frames = useNavigationTrailStore.getState().frames;
		expect(frames).toHaveLength(1);
		expect(frames[0]?.route).toBe("/portfolio/review");
	});

	it("pushes trail frame when drilling down from Watchlist to instrument chart", async () => {
		server.use(
			http.get("/api/v1/markets/watchlist/items", () =>
				HttpResponse.json({
					data: {
						items: [
							{
								instrument_id: 100001,
								ticker: "600519.SH",
								name: "贵州茅台",
								asset_class: "stock",
								sort_order: 0,
								thesis: "",
								invalidation_condition: "",
								planned_entry: null,
								planned_stop: null,
								planned_target: null,
								created_at: "2026-06-01T00:00:00Z",
								updated_at: "2026-06-01T00:00:00Z",
							},
						],
					},
				}),
			),
		);

		renderWithQuery(
			<WatchlistPage
				resolveEntry={async () => ({
					instrument_id: 100001,
					exchange: "SSE",
					ticker: "600519.SH",
					name: "贵州茅台",
					asset_class: "stock",
					is_active: true,
				})}
				searchCatalog={async () => ({ items: [], total: 0 })}
				observationQuery={{
					data: { stock: "2026-06-05", etf: "2026-06-05", commonDate: "2026-06-05" },
					isLoading: false,
					isError: false,
					refetch: vi.fn(),
				}}
			/>,
		);
		const link = await screen.findByRole("link", { name: "贵州茅台" });
		fireEvent.click(link);

		const frames = useNavigationTrailStore.getState().frames;
		expect(frames).toHaveLength(1);
		expect(frames[0]?.route).toBe("/markets/watchlist");
		expect(frames[0]?.selectionKey).toBe("100001");
	});

	it("pushes trail frame when drilling down from Today to instrument or market view", async () => {
		renderWithQuery(<HomePage />);
		const marketLink = await screen.findByRole("link", { name: /申万行业热力图/ });
		fireEvent.click(marketLink);

		const frames = useNavigationTrailStore.getState().frames;
		expect(frames).toHaveLength(1);
		expect(frames[0]?.route).toBe("/");
	});

	it("pushes trail frame when drilling down from Calendar to instrument chart", async () => {
		renderWithQuery(<MarketsCalendarPage initialMonth="2026-10" accountId="manual-a" />);
		const links = await screen.findAllByRole("link", { name: /查看标的 K 线/ });
		fireEvent.click(links[0]!);

		const frames = useNavigationTrailStore.getState().frames;
		expect(frames).toHaveLength(1);
		expect(frames[0]?.route).toBe("/markets/calendar");
		expect(frames[0]?.selectionKey).toBeTruthy();
	});
});
