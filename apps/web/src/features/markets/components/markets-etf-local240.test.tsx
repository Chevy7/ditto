import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, within } from "@testing-library/react";
import { HttpResponse, http } from "msw";
import type { ReactNode } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { useNavigationTrailStore } from "@/features/navigation";
import { useQueryClockStore } from "@/features/shell";
import { server } from "@/test/setup-msw";
import { MarketsCalendarPage } from "./markets-calendar-page";
import { MarketsETFView } from "./markets-etf-view";
import { WatchlistPage } from "./watchlist-page";

vi.mock("@tanstack/react-router", () => ({
	useNavigate: () => vi.fn(),
	Link: ({
		to,
		params,
		search,
		children,
		onClick,
		...rest
	}: {
		to: string;
		params?: Record<string, string>;
		search?: Record<string, string>;
		children?: ReactNode;
		onClick?: () => void;
		[key: string]: unknown;
	}) => {
		let href = to;
		if (params) {
			for (const [k, v] of Object.entries(params)) href = href.replace(`$${k}`, v);
		}
		if (search && Object.keys(search).length > 0) href = `${href}?${new URLSearchParams(search).toString()}`;
		return (
			<a href={href} onClick={onClick} {...rest}>
				{children}
			</a>
		);
	},
}));

function wrapper() {
	const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
	return ({ children }: { children: ReactNode }) => <QueryClientProvider client={qc}>{children}</QueryClientProvider>;
}

describe("local-240 Markets M01/M02/V01/D04", () => {
	beforeEach(() => {
		window.history.replaceState(null, "", "/");
		useNavigationTrailStore.getState().clearTrail();
		useQueryClockStore.getState().reset();
		useQueryClockStore.getState().setLiveBoundary("2026-12-31", "POST_CLOSE");
	});

	it("renders ETF funnel counts, excludes stale trade_date rows defensively, and displays excluded inspector with Chinese reasons", async () => {
		server.use(
			http.get("*/api/v1/markets/etf-rotation", () =>
				HttpResponse.json({
					success: true,
					data: {
						projection: "full",
						clock: { as_of_date: "2026-12-31", phase: "POST_CLOSE" },
						target_date: "2026-12-31",
						trade_date: "2026-12-31",
						data_available: true,
						current_quote_count: 1,
						raw_candidate_count: 1926,
						category_eligible_count: 1850,
						target_date_eligible_count: 1798,
						ranked_count: 1,
						metric_eligible_counts: { return_20d: 1740 },
						exclusion_counts: { non_etf_reit: 33, stale_quote_date: 12, off_exchange_otc: 5 },
						groups: [
							{
								asset_class_group: "broad_index",
								count: 2,
								items: [
									{
										instrument_id: 2001,
										ticker: "562920.SH",
										name: "适格ETF",
										asset_class_group: "broad_index",
										trade_date: "2026-12-31",
										close: 1.25,
										change_rate: 0.012,
										return_20d: 0.114,
										slope_r2_20d: 5e-8,
										nav_lag_days: 0,
									},
									{
										instrument_id: 2002,
										ticker: "158008.OF",
										name: "旧行情场外",
										asset_class_group: "broad_index",
										trade_date: "2026-11-27",
										close: 0.719,
										change_rate: 0.0828,
										return_20d: 0.25,
										slope_r2_20d: 0.02,
										nav_lag_days: 0,
									},
								],
							},
						],
						excluded_items: [
							{
								instrument_id: 3001,
								ticker: "181001.SZ",
								name: "某产业园REIT",
								trade_date: "2026-12-31",
								close: 4.5,
								return_20d: 0.2202,
								first_exclusion_reason: "non_etf_reit",
								exclusion_reasons: ["non_etf_reit"],
							},
							{
								instrument_id: 3002,
								ticker: "158008.OF",
								name: "某联接基金",
								trade_date: "2026-11-27",
								close: 0.719,
								return_20d: 0.0828,
								first_exclusion_reason: "stale_quote_date",
								exclusion_reasons: ["stale_quote_date", "off_exchange_otc"],
							},
						],
					},
				}),
			),
		);
		render(<MarketsETFView />, { wrapper: wrapper() });
		const funnel = await screen.findByTestId("etf-denominator-funnel");
		expect(funnel).toHaveTextContent("原集合 1926");
		expect(funnel).toHaveTextContent("品种有效 1850");
		expect(funnel).toHaveTextContent("目标日有效 1798");
		expect(funnel).toHaveTextContent("20D指标有效 1740");
		expect(funnel).toHaveTextContent("入榜 1");

		// Main ranking table contains only eligible target_date row and never mixes 11-27 stale row
		const table = screen.getByRole("table", { name: "ETF 全景轮动矩阵" });
		expect(within(table).getByText("适格ETF")).toBeInTheDocument();
		expect(within(table).queryByText("旧行情场外")).toBeNull();
		expect(within(table).getByText("<+0.000001")).toBeInTheDocument();

		// Excluded inspector displays real trade_date badge and Chinese reason labels
		const inspector = screen.getByTestId("etf-excluded-inspector");
		fireEvent.click(within(inspector).getByText(/未入榜与旧行情检查/));
		expect(within(inspector).getByTestId("etf-excluded-181001.SZ")).toHaveTextContent("非 ETF（REIT）");
		const staleRow = within(inspector).getByTestId("etf-excluded-158008.OF");
		expect(staleRow).toHaveTextContent("11-27 旧行情");
		expect(staleRow).toHaveTextContent("旧行情");
		expect(staleRow).toHaveTextContent("场外代码 (.OF)");
	});

	it("surfaces short event keywords first on calendar month grid cells", async () => {
		server.use(
			http.get("*/api/v1/markets/calendar", () =>
				HttpResponse.json({
					data: {
						clock: { as_of_date: "2026-06-01", phase: "POST_CLOSE" },
						start_date: "2026-06-01",
						end_date: "2026-06-30",
						events: [
							{
								event_id: "cpi-1",
								event_date: "2026-06-09",
								days_remaining: 8,
								category: "cpi_ppi",
								source: "macro_calendar",
								title: "2026年5月中国CPI同比数据发布",
								summary: "CPI",
								importance: "high",
								holding_alert_active: false,
								holding_alert_status: "none",
								editable: false,
							},
							{
								event_id: "div-1",
								event_date: "2026-06-17",
								days_remaining: 16,
								category: "dividend",
								source: "lake_corporate",
								title: "贵州茅台特别分红除权除息",
								instrument_name: "贵州茅台",
								instrument_id: 1000001,
								summary: "分红",
								importance: "medium",
								holding_alert_active: true,
								holding_alert_status: "holding",
								editable: false,
							},
						],
						active_holding_alert_count: 1,
						exited_holding_event_count: 0,
					},
				}),
			),
		);
		render(<MarketsCalendarPage initialMonth="2026-06" />, { wrapper: wrapper() });
		const cpiCell = screen.getByTestId("calendar-grid-day-2026-06-09");
		await within(cpiCell).findByText("CPI");
		expect(cpiCell).toHaveTextContent("CPI");
		const divCell = screen.getByTestId("calendar-grid-day-2026-06-17");
		expect(divCell).toHaveTextContent("持仓 分红 · 贵州茅台");
	});

	it("embeds inline search in empty watchlist and shows recent visits only when real history exists", async () => {
		server.use(
			http.get("*/api/v1/instruments/watchlist", () => HttpResponse.json({ data: { items: [] } })),
			http.get("*/api/v1/portfolio/signal-plans", () => HttpResponse.json({ data: { plans: [], ledger_hash: "x" } })),
		);
		const props = {
			resolveEntry: vi.fn(),
			searchCatalog: vi.fn().mockResolvedValue({ items: [], total: 0 }),
			observationQuery: { data: undefined, isError: false, isLoading: false, refetch: vi.fn() },
		};
		const { rerender } = render(<WatchlistPage {...props} />, { wrapper: wrapper() });
		expect(await screen.findByTestId("watchlist-empty-inline-search")).toBeInTheDocument();
		expect(screen.getByLabelText("搜索代码或名称")).toBeInTheDocument();
		expect(screen.queryByTestId("watchlist-recent-visited")).toBeNull();

		useNavigationTrailStore.getState().pushFrame({
			route: "/markets",
			destination: "/instruments/1000001",
			label: "贵州茅台",
		});
		rerender(<WatchlistPage {...props} />);
		expect(await screen.findByTestId("watchlist-recent-visited")).toHaveTextContent("贵州茅台");
	});

	it("reads and writes bucket filter query param, dismisses restore notice, and pushes trail on ETF click", async () => {
		window.history.replaceState(null, "", "/markets/etf?bucket=broad_index");
		useNavigationTrailStore.getState().setRestoreNotice("已恢复选股路径");
		server.use(
			http.get("*/api/v1/markets/etf-rotation", () =>
				HttpResponse.json({
					success: true,
					data: {
						projection: "full",
						clock: { as_of_date: "2026-12-31", phase: "POST_CLOSE" },
						target_date: "2026-12-31",
						trade_date: "2026-12-31",
						data_available: true,
						current_quote_count: 1,
						raw_candidate_count: 1,
						category_eligible_count: 1,
						target_date_eligible_count: 1,
						ranked_count: 1,
						metric_eligible_counts: { return_20d: 1 },
						exclusion_counts: {},
						groups: [
							{
								asset_class_group: "broad_index",
								count: 1,
								items: [
									{
										instrument_id: 2001,
										ticker: "562920.SH",
										name: "适格ETF",
										asset_class_group: "broad_index",
										trade_date: "2026-12-31",
										close: 1.25,
										change_rate: 0.012,
										return_20d: 0.114,
										slope_r2_20d: 0.8,
										nav_lag_days: 0,
									},
								],
							},
						],
						excluded_items: [],
					},
				}),
			),
		);
		render(<MarketsETFView />, { wrapper: wrapper() });
		const notice = await screen.findByTestId("trail-restore-notice");
		fireEvent.click(within(notice).getByRole("button", { name: "知道了" }));
		expect(screen.queryByTestId("trail-restore-notice")).toBeNull();

		expect(window.location.search).toBe("?bucket=broad_index");
		fireEvent.click(screen.getByTestId("etf-bucket-sector_theme"));
		expect(window.location.search).toBe("?bucket=sector_theme");
		fireEvent.click(screen.getByTestId("etf-bucket-all"));
		expect(window.location.search).toBe("");

		const table = await screen.findByRole("table", { name: "ETF 全景轮动矩阵" });
		fireEvent.click(within(table).getByRole("link", { name: "适格ETF" }));
		expect(useNavigationTrailStore.getState().frames.length).toBeGreaterThanOrEqual(1);
	});
});
