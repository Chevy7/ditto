import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { HttpResponse, http } from "msw";
import { createElement, type ReactNode } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { useQueryClockStore } from "@/features/shell";
import { server } from "@/test/setup-msw";
import { MarketsPage } from "@/workflows/market-pages";

vi.mock("@/components/chart", () => ({
	ChartCockpit: () => createElement("div", { "data-testid": "cockpit-stub" }),
}));

vi.mock("@tanstack/react-router", () => ({
	useNavigate: () => vi.fn(),
	Link: ({
		to,
		params,
		search,
		children,
		...rest
	}: {
		to: string;
		params?: Record<string, string>;
		search?: Record<string, string>;
		children?: ReactNode;
		[key: string]: unknown;
	}) => {
		let href = to;
		if (params) {
			for (const [k, v] of Object.entries(params)) href = href.replace(`$${k}`, v);
		}
		if (search && Object.keys(search).length > 0) href = `${href}?${new URLSearchParams(search).toString()}`;
		return (
			<a href={href} {...rest}>
				{children}
			</a>
		);
	},
}));

function wrapper() {
	const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
	return ({ children }: { children: ReactNode }) => (
		<QueryClientProvider client={client}>{children}</QueryClientProvider>
	);
}

describe("MarketsPage v2 three views, public evidence boundary & server-side catalog summary", () => {
	beforeEach(() => {
		window.localStorage.clear();
		window.sessionStorage.clear();
		useQueryClockStore.getState().reset();
	});
	it("renders V15 overview by default and switches between Macro Quadrants, Industry Heatmap, and ETF Rotation on the same page", async () => {
		useQueryClockStore.getState().setLiveBoundary("2026-12-25", "POST_CLOSE");
		const user = userEvent.setup();
		render(<MarketsPage />, { wrapper: wrapper() });
		await expect(screen.findByTestId("markets-overview-view")).resolves.toBeInTheDocument();
		await expect(screen.findByTestId("markets-verdict-headline")).resolves.toBeInTheDocument();
		expect(screen.queryByRole("button", { name: "固定视角" })).not.toBeInTheDocument();

		await user.click(screen.getByTestId("markets-view-tab-macro"));
		await expect(screen.findByTestId("macro-quadrant-erp")).resolves.toBeInTheDocument();

		await user.click(screen.getByTestId("markets-view-tab-industry"));
		await expect(screen.findByTestId("industry-area-amount")).resolves.toBeInTheDocument();

		await user.click(screen.getByTestId("markets-view-tab-etf"));
		await expect(screen.findByTestId("etf-bucket-all")).resolves.toBeInTheDocument();
	});

	it("separates failed context loading from connection state and can retry", async () => {
		server.use(
			http.get("/api/v1/markets/context", () => HttpResponse.json({ detail: "unavailable" }, { status: 422 })),
		);
		const user = userEvent.setup();
		render(<MarketsPage />, { wrapper: wrapper() });
		await expect(screen.findByText("市场上下文加载失败")).resolves.toBeInTheDocument();
		expect(screen.queryByText("加载中")).not.toBeInTheDocument();
		server.resetHandlers();
		await user.click(screen.getByRole("button", { name: "重试市场上下文" }));
		await expect(screen.findByText("就绪")).resolves.toBeInTheDocument();
	});

	it("uses server-side exchange summary counts so exchange totals match total catalog denominator", async () => {
		server.use(
			http.get("/api/v1/instruments/summary", () =>
				HttpResponse.json({
					data: {
						total: 5300,
						exchange_counts: { BSE: 300, SSE: 2300, SZSE: 2700 },
					},
				}),
			),
		);
		render(<MarketsPage />, { wrapper: wrapper() });

		await expect(screen.findByText("5300 个标的")).resolves.toBeInTheDocument();
		expect(screen.getByText(/SSE 2300/)).toBeInTheDocument();
		expect(screen.getByText(/SZSE 2700/)).toBeInTheDocument();
		expect(screen.getByText(/BSE 300/)).toBeInTheDocument();
		expect(screen.queryByText(/北向资金/)).not.toBeInTheDocument();
	});

	it("shows independent A-share and ETF latest publishable dates when they diverge (local-129)", async () => {
		server.use(
			http.get("/api/v1/system/close-readiness", () =>
				HttpResponse.json({
					data: {
						datasets: [],
						deadlines: [],
						workstation_baseline: {
							scope_through: { csi_a_share: "2026-10-14", csi_etf_broad: "2026-10-13" },
						},
					},
				}),
			),
		);
		render(<MarketsPage />, { wrapper: wrapper() });
		const item = await screen.findByText("最新行情日");
		await waitFor(() =>
			expect(item.closest('[data-info-unit="market-observation-anchor"]')).toHaveTextContent(
				"A股 2026-10-14 · ETF 2026-10-13",
			),
		);
	});

	it("收盘基线不可得时最新行情日如实显示未解析，页面其余事实不受阻断", async () => {
		server.use(
			http.get("/api/v1/system/close-readiness", () => HttpResponse.json({ detail: "boom" }, { status: 500 })),
		);
		render(<MarketsPage />, { wrapper: wrapper() });
		const item = await screen.findByText("最新行情日");
		await waitFor(() =>
			expect(item.closest('[data-info-unit="market-observation-anchor"]')).toHaveTextContent("未解析"),
		);
		await expect(screen.findByText("5 个标的")).resolves.toBeInTheDocument();
	});

	it.each([5, 15])(
		"keeps %i advancing industries separate from the cross-asset regime and the unclassified group",
		async (advancing) => {
			const groups = Array.from({ length: 32 }, (_, idx) => ({
				industry_name: `行业${idx}`,
				industry_code: idx === 31 ? "UNCLASSIFIED" : `i${idx}`,
				weighted_change_rate: idx < advancing || idx === 31 ? 0.01 : -0.01,
				stock_count: 1,
			}));
			server.use(
				http.get("/api/v1/markets/context", () =>
					HttpResponse.json({
						data: {
							as_of: "2026-12-17",
							status: "ready",
							regime_label: "balanced",
							feature_version: "v2",
							source_snapshot_ids: [],
							missing_inputs: [],
						},
					}),
				),
				http.get("/api/v1/markets/industry-heatmap", () =>
					HttpResponse.json({
						data: {
							trade_date: "2026-12-25",
							advancing_formal_count: advancing,
							effective_formal_count: 31,
							expected_formal_count: 31,
							data_available: true,
							industries: groups,
							unclassified_summary: { stock_count: 1, sample_tickers: [] },
						},
					}),
				),
			);
			render(<MarketsPage />, { wrapper: wrapper() });
			const hero = await screen.findByTestId("markets-overview-hero");
			await waitFor(() => expect(hero).toHaveTextContent(`申万一级 · 12-25 · ${advancing}/31 行业上涨`));
			expect(hero).toHaveTextContent("跨资产环境 · 12-17 · 均衡");
			expect(hero).not.toHaveTextContent(`${advancing}/32`);
			expect(hero).toHaveTextContent("未分类单列");
		},
	);
	it("renders degraded and blocked MarketContext statuses honestly", async () => {
		server.use(
			http.get("/api/v1/markets/context", () =>
				HttpResponse.json({
					data: {
						status: "degraded",
						regime_label: "risk_off",
						feature_version: "v2",
						source_snapshot_ids: ["snap-1"],
						missing_inputs: [],
					},
				}),
			),
		);
		const { unmount } = render(<MarketsPage />, { wrapper: wrapper() });
		await expect(screen.findByText("降级")).resolves.toBeInTheDocument();
		expect(screen.getByText("风险规避")).toBeInTheDocument();
		unmount();

		server.use(
			http.get("/api/v1/markets/context", () =>
				HttpResponse.json({
					data: {
						status: "blocked",
						regime_label: "balanced",
						feature_version: "v2",
						source_snapshot_ids: [],
						missing_inputs: ["eq_bar_daily"],
					},
				}),
			),
		);
		render(<MarketsPage />, { wrapper: wrapper() });
		await expect(screen.findByText("已阻断")).resolves.toBeInTheDocument();
		expect(screen.queryByText("均衡")).not.toBeInTheDocument();
		expect(screen.getByText("暂不判断")).toBeInTheDocument();
		expect(screen.getByText(/缺少 1 项核心输入/)).toBeInTheDocument();
	});

	it("shows historical QueryClock label in ContextBar instead of leaking future live close-readiness dates", async () => {
		server.use(
			http.get("/api/v1/system/close-readiness", () =>
				HttpResponse.json({
					data: {
						datasets: [],
						deadlines: [],
						workstation_baseline: {
							scope_through: { csi_a_share: "2026-10-14", csi_etf_broad: "2026-10-13" },
						},
					},
				}),
			),
		);
		act(() => {
			useQueryClockStore.getState().enterHistorical("2026-05-20", "POST_CLOSE");
		});
		render(<MarketsPage />, { wrapper: wrapper() });

		const item = await screen.findByText("历史观测时点");
		const unit = item.closest('[data-info-unit="market-observation-anchor"]');
		expect(unit).toHaveTextContent("2026-05-20 POST_CLOSE");
		expect(unit?.textContent).not.toContain("2026-10-14");
	});

	it("refreshes open linked quick-chart split immediately when pressing J in ETF view", async () => {
		useQueryClockStore.getState().setLiveBoundary("2026-12-25", "POST_CLOSE");
		render(<MarketsPage view="etf" />, { wrapper: wrapper() });
		const rows = await screen.findAllByTestId("ditto-table-row");
		expect(rows.length).toBeGreaterThanOrEqual(2);

		// Press Space on first row to open linked quick-chart split
		fireEvent.keyDown(rows[0]!, { key: " " });
		const pane = await screen.findByTestId("linked-quick-chart-pane");
		const initialTitle = pane.textContent ?? "";

		// Press J to move to second row -> already-open split updates to second ETF
		fireEvent.keyDown(rows[0]!, { key: "j" });
		await waitFor(() => {
			expect(screen.getByTestId("linked-quick-chart-pane").textContent).not.toBe(initialTitle);
		});
	});
});
