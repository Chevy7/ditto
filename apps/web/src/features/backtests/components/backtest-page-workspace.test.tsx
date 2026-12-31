import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import {
	createMemoryHistory,
	createRootRoute,
	createRoute,
	createRouter,
	RouterProvider,
} from "@tanstack/react-router";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { HttpResponse, http } from "msw";
import { createElement, type ReactNode } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { useQueryClockStore } from "@/features/shell";
import { server } from "@/test/setup-msw";
import { comparisonStoreFor, useBacktestComparison } from "../stores/backtest-comparison-store";
import { BacktestPage } from "./backtest-page";

// jsdom 无法承载 fancy-canvas：stub 掉图表 shell，页面测试聚焦资源身份与信息单元。
vi.mock("@/components/chart", async (importOriginal) => ({
	...(await importOriginal<typeof import("@/components/chart")>()),
	ChartCockpit: (props: Record<string, unknown>) =>
		createElement("div", {
			"data-testid": "chart-cockpit-stub",
			"data-chart-panes": String(1 + ((props["subPanes"] as unknown[] | undefined)?.length ?? 0)),
		}),
}));

vi.mock("@tanstack/react-router", async () => {
	const actual = await vi.importActual<typeof import("@tanstack/react-router")>("@tanstack/react-router");
	return { ...actual, useParams: () => ({ id: "bt-live-001" }) };
});

function wrapper({ children }: { readonly children: ReactNode }) {
	return (
		<QueryClientProvider
			client={new QueryClient({ defaultOptions: { queries: { retry: false, refetchOnWindowFocus: false } } })}
		>
			{children}
		</QueryClientProvider>
	);
}

const RUN = {
	run_id: "bt-live-001",
	strategy_id: "seed_etf_industry_rotation",
	strategy_version: "4",
	mode: "backtest",
	status: "completed",
	started_at: "2026-08-28T09:00:00Z",
	completed_at: "2026-08-28T09:14:00Z",
	error_message: "",
	parent_run_id: "",
	benchmark_return: 0.074,
	progress_pct: 100,
	current_step: "completed",
	completed_days: 244,
	total_days: 244,
};

const REPORT = {
	run_id: "bt-live-001",
	period: { start: "2025-01-01", end: "2025-12-31" },
	initial_cash: 1_000_000,
	final_nav: 1.182,
	rebalance_freq: "monthly",
	nav_series: null,
	aggregated_trade_stats: {
		total_trades: 24,
		long_trades: 24,
		short_trades: 0,
		win_trades: 14,
		loss_trades: 10,
		win_rate: 58.33,
		profit_factor: 1.65,
		avg_win: 14800,
		avg_loss: -8900,
		avg_win_loss_ratio: 1.66,
		max_consecutive_wins: 4,
		max_consecutive_losses: 3,
		avg_holding_days: 18.4,
		median_holding_days: 16,
		best_trade: 32000,
		worst_trade: -18000,
		avg_trade_return_pct: 0.012,
	},
	alpha_stats: {
		annualized_return: 18.2,
		annualized_volatility: 10.0,
		sharpe_ratio: 1.82,
		sortino_ratio: 2.35,
		max_drawdown: -12.5,
		max_drawdown_duration_days: 28,
		calmar_ratio: 1.45,
		information_ratio: 0.73,
		tracking_error: 6.0,
		beta: 0.82,
		alpha_annualized: 11.0,
		total_turnover: 3.2,
		avg_turnover_per_rebalance: 0.27,
		total_fees: 3120,
		net_return_after_cost: 17.4,
		cost_drag: 0.8,
	},
};

function registerHandlers() {
	server.use(
		http.get("/api/v1/backtests/runs/bt-live-001", () => HttpResponse.json({ data: RUN })),
		http.get("/api/v1/backtests/runs/bt-live-001/report", () => HttpResponse.json({ data: REPORT })),
		http.get("/api/v1/backtests/runs/bt-live-001/nav", () =>
			HttpResponse.json({
				data: [
					{ trade_date: "2025-01-02", nav: 1 },
					{ trade_date: "2025-12-31", nav: 1.182 },
				],
			}),
		),
		http.get("/api/v1/backtests/runs/bt-live-001/benchmark", () =>
			HttpResponse.json({
				data: {
					run_id: "bt-live-001",
					dates: ["2025-01-02", "2025-12-31"],
					navs: [1, 1.074],
					benchmark_return: 0.074,
				},
			}),
		),
		http.get("/api/v1/backtests/runs/bt-live-001/trades", () =>
			HttpResponse.json({
				pagination: { total: 1, offset: 0, limit: 20, has_more: false },
				data: [
					{
						trade_date: "2025-04-03",
						instrument_id: 600519,
						direction: "long",
						entry_date: "2025-03-03",
						exit_date: "2025-04-03",
						entry_price: 1500,
						exit_price: 1625,
						quantity: 100,
						pnl: 12500,
					},
				],
			}),
		),
		http.get("/api/v1/backtests/runs/bt-live-001/audit", () =>
			HttpResponse.json({
				data: [
					{
						id: 7,
						run_id: "bt-live-001",
						trade_date: "2025-04-03",
						record_type: "execution.fill",
						instrument_id: 600519,
						payload: { order_id: "order-7" },
						created_at: "2026-08-28T09:08:00Z",
					},
				],
			}),
		),
	);
}

const catalogRoute = {
	tab: "compare",
	comparison: "session",
	runs: "bt-a,bt-b,bt-live-001",
	baseline: "bt-live-001",
	variant: "bt-b",
} as const;

function loadCatalogMembers() {
	const selection = useBacktestComparison.getState();
	for (const runId of ["bt-a", "bt-b"]) {
		server.use(
			http.get(`/api/v1/backtests/runs/${runId}`, () =>
				HttpResponse.json({ data: { ...RUN, run_id: runId, benchmark_return: null } }),
			),
			http.get(`/api/v1/backtests/runs/${runId}/report`, () =>
				HttpResponse.json({ data: { ...REPORT, run_id: runId } }),
			),
			http.get(`/api/v1/backtests/runs/${runId}/nav`, () =>
				HttpResponse.json({
					data: [
						{ trade_date: "2025-01-02", nav: 1 },
						{ trade_date: "2025-12-31", nav: 1.05 },
					],
				}),
			),
		);
		selection.setIncluded(runId, true);
	}
	selection.setIncluded("bt-live-001", true);
	return selection;
}

describe("BacktestPage governed workspace", () => {
	beforeEach(() => {
		registerHandlers();
		sessionStorage.clear();
		useBacktestComparison.setState({ runIds: [], pair: null, pinnedDate: null, interval: null, error: null });
	});

	it.each([
		["weekly", "周频"],
		["monthly", "月频"],
		["daily", "日频"],
		["custom", "custom"],
	])("shows the catalog name before the raw ID and keeps the %s schedule identifiable", async (freq, expected) => {
		server.use(
			http.get("/api/v1/backtests/runs/bt-live-001", () =>
				HttpResponse.json({
					data: { ...RUN, strategy_name: "动量质量 v3.3", strategy_id: "strat-n3-alpha", strategy_version: "33" },
				}),
			),
			http.get("/api/v1/backtests/runs/bt-live-001/report", () =>
				HttpResponse.json({ data: { ...REPORT, rebalance_freq: freq } }),
			),
		);
		render(<BacktestPage />, { wrapper });
		const identity = await screen.findByTestId("backtest-detail-identity");
		const heading = screen.getByRole("heading", { level: 1 });
		expect(heading).toHaveTextContent(/^动量质量 v3\.3 修订 33.*strat-n3-alpha/);
		expect(heading).toBeVisible();
		await waitFor(() => expect(identity).toHaveTextContent(`调仓 ${expected}`));
		expect(identity).toHaveTextContent(RUN.run_id);
	});

	it("does not substitute the current selection for an invalid snapshot", async () => {
		loadCatalogMembers().selectPair("bt-live-001", "bt-b");
		render(<BacktestPage routeSearch={{ tab: "compare", invalidRuns: true }} />, { wrapper });
		expect(await screen.findByText(/报告标识无效/)).toBeVisible();
		expect(screen.queryByTestId("full-period-decision")).toBeNull();
		expect(screen.queryByRole("button", { name: "移出对比" })).toBeNull();
	});
	it("blocks export and judgment after removing the catalog baseline even when reopening its stale URL", async () => {
		const user = userEvent.setup();
		loadCatalogMembers().selectPair("bt-live-001", "bt-b");
		const view = render(<BacktestPage routeSearch={catalogRoute} />, { wrapper });
		expect(await screen.findByTestId("full-period-decision")).toHaveTextContent("bt-b − bt-live-001");
		await user.type(screen.getByTestId("judgment-text"), "C/B");
		const save = screen.getByRole("button", { name: "保存研究判断" });
		expect(save).toBeEnabled();
		expect(screen.getByRole("button", { name: "导出对比 CSV" })).toBeEnabled();
		await user.click(screen.getByRole("button", { name: "移出对比" }));
		expect(save).toBeDisabled();
		expect(screen.getByRole("button", { name: "导出对比 CSV" })).toBeDisabled();
		expect(screen.getByRole("button", { name: "导出 Markdown" })).toBeDisabled();
		expect(screen.queryByTestId("full-period-decision")).toBeNull();
		view.unmount();

		render(<BacktestPage routeSearch={catalogRoute} />, { wrapper });
		expect(await screen.findByText(/指定对照.*尚不可用/)).toHaveTextContent("bt-live-001 → bt-b");
		expect(screen.getByRole("button", { name: "导出对比 CSV" })).toBeDisabled();
		expect(screen.getByTestId("research-judgment-section")).toHaveTextContent("当前对照尚不可用");
	});

	it("uses a new full-screen direction in the ordinary session and when revisiting the catalog link", async () => {
		const user = userEvent.setup();
		loadCatalogMembers().selectPair("bt-live-001", "bt-b");
		const view = render(<BacktestPage routeSearch={catalogRoute} />, { wrapper });
		await user.selectOptions(await screen.findByTestId("compare-baseline-select"), "bt-a");
		await waitFor(() => expect(screen.getByTestId("full-period-decision")).toHaveTextContent("bt-b − bt-a"));
		view.unmount();

		for (const routeSearch of [{ tab: "compare" } as const, catalogRoute]) {
			const reopened = render(<BacktestPage routeSearch={routeSearch} />, { wrapper });
			expect(await screen.findByTestId("full-period-decision")).toHaveTextContent("bt-b − bt-a");
			expect(screen.getByTestId("research-judgment-section")).toHaveTextContent("bt-a · bt-b");
			reopened.unmount();
		}
	});

	it("restores the pin for the same reports after swapping and ignores a stale catalog cursor after clearing", async () => {
		const user = userEvent.setup();
		loadCatalogMembers();
		const view = render(<BacktestPage routeSearch={catalogRoute} />, { wrapper });
		await screen.findByTestId("full-period-decision");
		await user.click(screen.getByRole("button", { name: "下一交易日" }));
		await user.selectOptions(screen.getByTestId("compare-baseline-select"), "bt-b");
		expect(screen.getByTestId("full-period-decision")).toHaveTextContent("bt-a − bt-b");
		await user.click(screen.getByRole("button", { name: "移出对比" }));
		view.unmount();

		const removed = render(
			<BacktestPage routeSearch={{ ...catalogRoute, tab: "overview", pinnedDate: "2025-01-02" }} />,
			{ wrapper },
		);
		expect(await screen.findByTestId("backtest-temporal-layers-strip")).toHaveTextContent("未固定");
		removed.unmount();

		const reopened = render(<BacktestPage routeSearch={catalogRoute} />, { wrapper });
		expect(await screen.findByTestId("full-period-decision")).toHaveTextContent("bt-a − bt-b");
		expect(screen.getByTestId("toggle-pinned-day-trades")).toHaveTextContent("2025-01-02");
		expect(screen.getByTestId("research-judgment-section")).toHaveTextContent("固定日：2025-01-02");
		await user.click(screen.getByRole("button", { name: "清除" }));
		reopened.unmount();

		render(<BacktestPage routeSearch={{ ...catalogRoute, pinnedDate: "2025-01-02" }} />, { wrapper });
		await screen.findByTestId("full-period-decision");
		expect(screen.getByTestId("toggle-pinned-day-trades")).toBeDisabled();
		expect(screen.getByTestId("backtest-temporal-layers-strip")).toHaveTextContent("未固定");
	});

	it("restores the selected six-day window, direction and pin after a historical visit", async () => {
		const clock = useQueryClockStore.getState();
		clock.setLiveBoundary("2026-06-05", "POST_CLOSE");
		const history = comparisonStoreFor("2026-05-11:PRE_OPEN");
		history.setState({ runIds: ["bt-a", "bt-b"], pair: null, pinnedDate: null, interval: null });
		loadCatalogMembers();
		// N3 的两条原序列各留一日边界，05-11 至 05-18 的收益差不能由全窗替代。
		const days = ["08", "11", "12", "13", "14", "15", "18", "19"].map((d) => `2026-05-${d}`);
		const coverage = {
			actual_start_date: days[0],
			actual_end_date: days.at(-1),
			planned_sessions: days,
			terminal_status: "completed",
		};
		server.use(
			http.get("/api/v1/backtests/runs/:id/report", ({ params }) =>
				HttpResponse.json({ data: { ...REPORT, run_id: params["id"], coverage } }),
			),
			http.get("/api/v1/backtests/runs/:id/nav", ({ params }) => {
				const nav =
					params["id"] === "bt-b"
						? [1014070, 1022892, 1024631, 1029447, 1031197, 1036044, 1037805, 1040088]
						: [1014070, 1016301, 1015488, 1017722, 1016908, 1019145, 1018330, 1020570];
				return HttpResponse.json({ data: days.map((trade_date, i) => ({ trade_date, nav: nav[i] })) });
			}),
		);
		const view = render(<BacktestPage routeSearch={catalogRoute} />, { wrapper });
		const windowFields = () => within(screen.getByRole("region", { name: "共同区间收益" }));
		try {
			await screen.findByTestId("full-period-decision");
			fireEvent.change(windowFields().getByLabelText("开始"), { target: { value: "2026-05-11" } });
			fireEvent.change(windowFields().getByLabelText("结束"), { target: { value: "2026-05-18" } });
			fireEvent.change(screen.getByTestId("pinned-date-input"), { target: { value: "2026-05-11" } });
			fireEvent.change(screen.getByTestId("compare-baseline-select"), { target: { value: "bt-b" } });
			fireEvent.click(screen.getByRole("button", { name: "移出对比" }));
			await waitFor(() => expect(screen.getByTestId("compare-interval-diff-pp")).toHaveTextContent("−1.2583"));
			expect(windowFields().getByText(/· 6 个交易日/)).toBeVisible();
			act(() => clock.enterHistorical("2026-05-11", "PRE_OPEN"));
			expect(await screen.findByTestId("full-period-decision")).toHaveTextContent("bt-b − bt-a");
			expect(windowFields().getByLabelText("开始")).toHaveValue("");
			fireEvent.change(windowFields().getByLabelText("结束"), { target: { value: "2026-05-12" } });
			act(() => clock.returnToLive());
			expect(await screen.findByTestId("full-period-decision")).toHaveTextContent("bt-a − bt-b");
			expect(screen.getByTestId("pinned-date-input")).toHaveValue("2026-05-11");
			expect(windowFields().getByLabelText("开始")).toHaveValue("2026-05-11");
			expect(windowFields().getByLabelText("结束")).toHaveValue("2026-05-18");
			expect(windowFields().getByText(/· 6 个交易日/)).toBeVisible();
			expect(screen.getByTestId("compare-interval-diff-pp")).toHaveTextContent("−1.2583");
			expect(screen.getByTestId("research-judgment-section")).toHaveTextContent("2026-05-11 → 2026-05-18");
		} finally {
			view.unmount();
			history.setState({ runIds: [], pair: null, pinnedDate: null, interval: null });
			clock.reset();
		}
	});

	it("does not borrow dates from another pair, a stale catalog link or an independently reopened judgment", async () => {
		const user = userEvent.setup();
		loadCatalogMembers().selectPair("bt-live-001", "bt-b");
		const view = render(<BacktestPage routeSearch={catalogRoute} />, { wrapper });
		await screen.findByTestId("full-period-decision");
		await user.click(screen.getByRole("button", { name: "下一交易日" }));
		fireEvent.change(screen.getByLabelText("开始"), { target: { value: "2025-01-02" } });
		const saved = { ...catalogRoute, from: "2025-01-03", to: "2025-12-31", pinnedDate: "2025-12-31" };
		view.rerender(<BacktestPage routeSearch={{ ...saved, judgmentId: "j" }} />);
		expect(await screen.findByTestId("toggle-pinned-day-trades")).toHaveTextContent("2025-12-31");
		expect(screen.getByLabelText("开始")).toHaveValue("2025-01-03");
		fireEvent.change(screen.getByLabelText("开始"), { target: { value: "2025-01-06" } });
		await user.click(screen.getByRole("button", { name: "清除" }));
		view.rerender(<BacktestPage routeSearch={saved} />);
		expect(await screen.findByTestId("toggle-pinned-day-trades")).toHaveTextContent("2025-01-02");
		expect(screen.getByLabelText("开始")).toHaveValue("2025-01-02");
		expect(screen.getByLabelText("结束")).toHaveValue("");
		await user.selectOptions(screen.getByTestId("compare-baseline-select"), "bt-a");
		expect(screen.getByTestId("toggle-pinned-day-trades")).toBeDisabled();
		expect(screen.getByLabelText("开始")).toHaveValue("");
	});

	it("blocks an automatic judgment until both reports are available and keeps the draft through retry", async () => {
		const user = userEvent.setup();
		loadCatalogMembers().setIncluded("bt-live-001", false);
		server.use(
			http.get(
				"/api/v1/backtests/runs/bt-b/report",
				() => HttpResponse.json({ detail: "unavailable" }, { status: 503 }),
				{ once: true },
			),
		);
		render(<BacktestPage routeSearch={{ tab: "compare", pinnedDate: "2025-01-02" }} />, { wrapper });
		const retry = await screen.findByRole("button", { name: "重试读取 report 证据" });
		const draft = screen.getByLabelText("判断结论");
		await user.type(draft, "等另一份报告");
		const save = screen.getByRole("button", { name: "保存研究判断" });
		expect(save).toBeDisabled();
		expect(screen.queryByTestId("judgment-bound-pinned")).toBeNull();
		expect(screen.getByTestId("research-judgment-section")).toHaveTextContent("当前对照尚不可用");
		await user.click(retry);
		await waitFor(() => expect(save).toBeEnabled());
		expect(screen.getByTestId("research-judgment-section")).toHaveTextContent("bt-a · bt-b");
		expect(draft).toHaveValue("等另一份报告");
	});

	it("keeps an incompatible catalog second member but allows an unspecified ordinary comparison to default", async () => {
		loadCatalogMembers();
		server.use(
			http.get("/api/v1/backtests/runs/bt-b/report", () =>
				HttpResponse.json({ data: { ...REPORT, run_id: "bt-b", period: { start: "2024-01-01", end: "2025-12-31" } } }),
			),
		);
		const catalog = render(<BacktestPage routeSearch={{ ...catalogRoute, baseline: "bt-a" }} />, { wrapper });
		expect(await screen.findByTestId("compare-variant-select")).toHaveValue("");
		expect(screen.getByText(/指定对照.*尚不可用/)).toHaveTextContent("bt-a → bt-b");
		expect(screen.getByRole("button", { name: "导出对比 CSV" })).toBeDisabled();
		catalog.unmount();

		render(<BacktestPage routeSearch={{ tab: "compare" }} />, { wrapper });
		expect(await screen.findByTestId("full-period-decision")).toHaveTextContent("bt-live-001 − bt-a");
		const href = screen.getByRole("link", { name: "bt-live-001" }).getAttribute("href") ?? "";
		const target = new URL(href, "http://localhost");
		expect(target.searchParams.get("comparison")).toBe("automatic");
		expect(target.searchParams.has("runs")).toBe(false);
		expect(target.searchParams.get("tab")).toBe("overview");
	});

	it.each([
		{ judgmentId: "judgment-1", comparison: "session" },
		{ compareTab: "1", comparison: "session" },
		{ evidenceId: "evidence-1", comparison: "session" },
		{},
	] as const)("keeps the explicit snapshot separate from the catalog for %o", async (origin) => {
		const user = userEvent.setup();
		loadCatalogMembers().selectPair("bt-live-001", "bt-b");
		const snapshot = render(
			<BacktestPage
				routeSearch={{ tab: "compare", runs: catalogRoute.runs, baseline: "bt-a", variant: "bt-b", ...origin }}
			/>,
			{ wrapper },
		);
		expect(await screen.findByTestId("full-period-decision")).toHaveTextContent("bt-b − bt-a");
		expect(screen.queryByRole("button", { name: /加入对比|移出对比/ })).toBeNull();
		await user.selectOptions(screen.getByTestId("compare-variant-select"), "bt-live-001");
		await waitFor(() => expect(screen.getByTestId("full-period-decision")).toHaveTextContent("bt-live-001 − bt-a"));
		snapshot.unmount();

		render(<BacktestPage routeSearch={catalogRoute} />, { wrapper });
		expect(await screen.findByTestId("full-period-decision")).toHaveTextContent("bt-b − bt-live-001");
		expect(screen.getByRole("button", { name: "移出对比" })).toBeInTheDocument();
	});

	it("discards local snapshot edits when the same page returns to an identically ordered catalog", async () => {
		const user = userEvent.setup();
		loadCatalogMembers().selectPair("bt-live-001", "bt-b");
		const snapshot = render(<BacktestPage routeSearch={{ ...catalogRoute, judgmentId: "saved-1" }} />, { wrapper });
		await user.selectOptions(await screen.findByTestId("compare-baseline-select"), "bt-a");
		await waitFor(() => expect(screen.getByTestId("full-period-decision")).toHaveTextContent("bt-b − bt-a"));
		snapshot.rerender(<BacktestPage routeSearch={catalogRoute} />);
		expect(await screen.findByTestId("compare-baseline-select")).toHaveValue("bt-live-001");
		expect(await screen.findByTestId("full-period-decision")).toHaveTextContent("bt-b − bt-live-001");
	});

	it.each(["live", "historical"])("shows the report's %s note without leaving the comparison", async (mode) => {
		const clock = useQueryClockStore.getState();
		clock.setLiveBoundary("2026-12-27", "PRE_OPEN");
		if (mode === "historical") clock.enterHistorical("2026-05-11", "PRE_OPEN");
		const view = render(<BacktestPage routeSearch={{ tab: "compare" }} />, { wrapper });
		const user = userEvent.setup();
		try {
			await user.click(await screen.findByRole("button", { name: "私人研究手记" }));
			const note = await screen.findByTestId("private-notes-panel");
			expect(note).toHaveTextContent("bt-live-001");
			if (mode === "historical") expect(note).toHaveTextContent("快照日 2026-05-11");
			await user.keyboard("{Escape}");
			await waitFor(() => expect(screen.queryByTestId("private-notes-panel")).toBeNull());
			expect(screen.getByTestId("backtest-compare-tab-panel")).toBeVisible();
		} finally {
			view.unmount();
			clock.reset();
		}
	});
	it("returns to the catalog within the historical session and keeps its selection on browser Back", async () => {
		const scroll = vi.spyOn(window, "scrollTo").mockImplementation(() => undefined);
		const clock = useQueryClockStore.getState();
		clock.setLiveBoundary("2026-12-27", "PRE_OPEN");
		clock.enterHistorical("2026-05-11", "PRE_OPEN");
		const store = comparisonStoreFor("2026-05-11:PRE_OPEN");
		store.setState({ runIds: ["only-choice"], error: null });
		const root = createRootRoute();
		const catalog = createRoute({
			getParentRoute: () => root,
			path: "/research/backtests",
			component: () => <p>当前目录</p>,
		});
		const detail = createRoute({
			getParentRoute: () => root,
			path: "/research/backtests/$id",
			component: () => <BacktestPage routeSearch={{ tab: "compare" }} />,
		});
		const history = createMemoryHistory({ initialEntries: ["/research/backtests/bt-live-001"] });
		const router = createRouter({ routeTree: root.addChildren([catalog, detail]), history });
		const view = render(<RouterProvider router={router} />, { wrapper });
		try {
			expect(fireEvent.click(await screen.findByRole("link", { name: "回测目录" }))).toBe(false);
			expect(await screen.findByText("当前目录")).toBeVisible();
			expect(router.state.location.search).toEqual({});
			history.back();
			expect(await screen.findByTestId("backtest-compare-tab-panel")).toHaveTextContent("仅含 1 笔运行（only-choice）");
			expect(useQueryClockStore.getState()).toMatchObject({
				mode: "historical",
				asOfDate: "2026-05-11",
				phase: "PRE_OPEN",
			});
		} finally {
			view.unmount();
			store.setState({ runIds: [] });
			clock.reset();
			scroll.mockRestore();
		}
	});
	it.each(["live", "historical"])("keeps a single %s selection separate from the report being viewed", async (mode) => {
		const clock = useQueryClockStore.getState();
		clock.setLiveBoundary("2026-10-15", "POST_CLOSE");
		if (mode === "historical") clock.enterHistorical("2026-09-18", "POST_CLOSE");
		const store = comparisonStoreFor(mode === "live" ? null : "2026-09-18:POST_CLOSE");
		store.setState({ runIds: ["only-choice"], error: null });
		const view = render(
			<BacktestPage
				routeSearch={mode === "live" ? { tab: "compare" } : { tab: "compare", runs: "bt-live-001,other" }}
			/>,
			{ wrapper },
		);
		try {
			const panel = await screen.findByTestId("backtest-compare-tab-panel");
			expect(panel).toHaveTextContent("仅含 1 笔运行（only-choice）");
			expect(panel).not.toHaveTextContent("bt-live-001");
		} finally {
			view.unmount();
			store.setState({ runIds: [] });
			clock.reset();
		}
	});
	it.each([{ runs: "live-primary,live-other" }, { comparison: "automatic" }] as const)(
		"ignores a live URL comparison %o and cursor in a historical report",
		async (origin) => {
			const clock = useQueryClockStore.getState();
			clock.setLiveBoundary("2026-10-15", "POST_CLOSE");
			clock.enterHistorical("2026-09-18", "POST_CLOSE");
			const view = render(<BacktestPage routeSearch={{ tab: "compare", ...origin, pinnedDate: "2026-10-14" }} />, {
				wrapper,
			});
			try {
				expect(await screen.findByTestId("backtest-compare-tab-panel")).toHaveTextContent("bt-live-001");
				expect(view.container).not.toHaveTextContent("2026-10-14");
			} finally {
				view.unmount();
				clock.reset();
			}
		},
	);
	it("adds the actual run to the shared comparison and removes it from the detail", async () => {
		const user = userEvent.setup();
		render(<BacktestPage />, { wrapper });
		await user.click(await screen.findByRole("button", { name: "加入对比" }));
		expect(screen.getByRole("status")).toHaveTextContent("已加入对比");
		await user.click(screen.getByRole("button", { name: "对比视图" }));
		expect(await screen.findByTestId("backtest-compare-tab-panel")).toBeInTheDocument();
		expect(screen.getByTestId("backtest-compare-tab-panel")).toHaveTextContent("bt-live-001");
		await user.click(screen.getByRole("button", { name: "移出对比" }));
		expect(screen.getByRole("status")).toHaveTextContent("已移出对比");
	});

	it("keeps the collection unchanged and offers a retry when session storage fails", async () => {
		const user = userEvent.setup();
		render(<BacktestPage />, { wrapper });
		const save = vi.spyOn(Storage.prototype, "setItem").mockImplementation(() => {
			throw new Error("storage denied");
		});
		try {
			await user.click(await screen.findByRole("button", { name: "加入对比" }));
			expect(screen.getByRole("alert")).toHaveTextContent("本次变更未生效");
			expect(useBacktestComparison.getState().runIds).toEqual([]);
			expect(screen.queryByText(/已加入对比/)).not.toBeInTheDocument();
		} finally {
			save.mockRestore();
		}
		await user.click(screen.getByRole("button", { name: "加入对比" }));
		expect(screen.getByRole("status")).toHaveTextContent("已加入对比");
	});

	it("keeps the full run ID selectable if copying is unavailable or denied, then retries by keyboard", async () => {
		const user = userEvent.setup();
		render(<BacktestPage />, { wrapper });
		await user.click(await screen.findByRole("button", { name: "口径明细与 ID" }));
		const button = screen.getByRole("button", { name: "复制 ID" });
		const fallback = "复制失败，请选中完整 ID 后手动复制";
		const clipboard = Object.getOwnPropertyDescriptor(navigator, "clipboard");
		try {
			Object.defineProperty(navigator, "clipboard", { configurable: true, value: undefined });
			await user.click(button);
			expect(await screen.findByText(fallback)).toBeVisible();
			const manual = screen.getByRole("textbox", { name: "完整运行 ID" });
			expect(manual).toHaveValue(RUN.run_id);
			expect(manual).toHaveAttribute("readonly");
			button.focus();
			await user.tab({ shift: true });
			expect(manual).toHaveFocus();
			expect(manual).toHaveProperty("selectionStart", 0);
			expect(manual).toHaveProperty("selectionEnd", RUN.run_id.length);
		} finally {
			if (clipboard) Object.defineProperty(navigator, "clipboard", clipboard);
			else Reflect.deleteProperty(navigator, "clipboard");
		}
		button.focus();
		await user.keyboard("{Enter}");
		expect(await screen.findByText("已复制")).toBeVisible();
		expect(await navigator.clipboard.readText()).toBe(RUN.run_id);
		expect(screen.queryByText(fallback)).toBeNull();
		vi.spyOn(navigator.clipboard, "writeText").mockRejectedValueOnce(new DOMException("denied", "NotAllowedError"));
		await user.click(button);
		expect(await screen.findByText(fallback)).toBeVisible();
		expect(screen.queryByText("已复制")).toBeNull();
	});

	it("keeps exact run identity while switching among live report, trade, and audit resources", async () => {
		const user = userEvent.setup();
		render(<BacktestPage />, { wrapper });

		expect(await screen.findByRole("region", { name: "回测结果工作台" })).toBeInTheDocument();
		expect(await screen.findByRole("heading", { name: /seed_etf_industry_rotation/ })).toBeInTheDocument();
		expect(await screen.findByText("1.82")).toBeInTheDocument();
		expect(screen.getByText("18.2%")).toBeInTheDocument();
		expect(await screen.findByText("净值 vs 基准")).toBeInTheDocument();
		await user.click(screen.getByTestId("backtest-caliber-popover-trigger"));
		expect(screen.getByRole("complementary", { name: "回测使用边界" })).toHaveTextContent(
			"受限历史研究 · 严格历史可得性未认证",
		);
		expect(screen.getByText(/旧报告未记录用途与样本池资格/)).toBeInTheDocument();
		await user.keyboard("{Escape}");
		expect(screen.queryByText("当前持仓")).not.toBeInTheDocument();

		await user.click(screen.getByRole("tab", { name: "收益报告" }));
		expect(screen.getByText("绩效报告")).toBeInTheDocument();
		expect(screen.getByText(/1,000,000/)).toBeInTheDocument();

		await user.click(screen.getByRole("tab", { name: "成交" }));
		expect(screen.getByText("标的 #600519")).toBeInTheDocument();
		expect(screen.getByText(/12,500/)).toBeInTheDocument();

		await user.click(screen.getByRole("tab", { name: "审计证据" }));
		expect(screen.getByText("execution.fill")).toBeInTheDocument();
		expect(screen.getByTestId("backtest-detail-bottom")).toHaveTextContent(/2025-01-01.*2025-12-31/);

		await user.click(screen.getByRole("button", { name: "导出报告" }));
		expect(screen.getByRole("dialog", { name: "导出回测报告" })).toHaveTextContent("bt-live-001");
		const createObjectURL = vi.fn<(blob: Blob) => string>(() => "blob:report");
		vi.stubGlobal("URL", Object.assign(class extends URL {}, { createObjectURL, revokeObjectURL: vi.fn() }));
		const click = vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {});
		let available = false;
		server.use(
			http.get("/api/v1/backtests/runs/bt-live-001/request", () =>
				available
					? HttpResponse.json({
							data: {
								run_id: RUN.run_id,
								purpose: "ordinary_backtest",
								input_status: "ready",
								universe: "saved-pool",
								frozen_at: "2026-11-09T00:00:00+00:00",
								reason: "",
								members: ["688001.SH"],
								limitations: ["历史可得性未认证"],
								sources: [
									{
										dataset: "stock_daily",
										source: "tushare",
										snapshot_id: "saved-snapshot",
										checksum: "saved-checksum",
										request_start: "2019-07-19",
										request_end: "2019-07-31",
										received_at: "2026-11-09T00:00:00+00:00",
										observed_at: "2026-11-09T00:00:00+00:00",
										rows: 8,
										verified: true,
									},
								],
							},
						})
					: HttpResponse.json({ detail: "request unavailable" }, { status: 503 }),
			),
		);
		try {
			await user.click(screen.getByRole("button", { name: "下载 JSON" }));
			expect(await screen.findByRole("alert")).toHaveTextContent("request unavailable");
			expect(createObjectURL).not.toHaveBeenCalled();
			available = true;
			server.use(
				http.get("/api/v1/backtests/runs/bt-live-001/report", () =>
					HttpResponse.json({ data: { ...REPORT, run_id: "another-run" } }),
				),
			);
			await user.click(screen.getByRole("button", { name: "下载 JSON" }));
			expect(await screen.findByRole("alert")).toHaveTextContent("报告运行身份不一致");
			expect(createObjectURL).not.toHaveBeenCalled();
			server.use(
				http.get("/api/v1/backtests/runs/bt-live-001/report", () =>
					HttpResponse.json({ data: { ...REPORT, trial_count: 2, dsr: 0.72345 } }),
				),
			);
			await user.click(screen.getByRole("button", { name: "下载 JSON" }));
			await waitFor(() => expect(createObjectURL).toHaveBeenCalledOnce());
			const blob = createObjectURL.mock.calls[0]?.[0];
			if (!blob) throw new Error("report download did not produce a Blob");
			const contents = await new Promise<string>((resolve) => {
				const reader = new FileReader();
				reader.onload = () => resolve(String(reader.result));
				reader.readAsText(blob);
			});
			const exported = JSON.parse(contents);
			expect(exported.run.strategyVersion).toBe("4");
			expect(exported.report).toMatchObject({
				runId: RUN.run_id,
				periodStart: "2025-01-01",
				trialCount: 2,
				dsr: 0.72345,
			});
			expect(exported.request.runId).toBe(RUN.run_id);
			expect(exported.request.sources[0]).toMatchObject({ snapshotId: "saved-snapshot", checksum: "saved-checksum" });
			expect(exported.usageContext.historicalAvailability).toBe("not_certified");
			expect(exported.usageContext.limitations.join(" ")).toContain("不自动授予");
		} finally {
			click.mockRestore();
			vi.unstubAllGlobals();
		}
	});

	it("fails closed with a typed run retry and no synthetic performance", async () => {
		server.use(
			http.get("/api/v1/backtests/runs/bt-live-001", () =>
				HttpResponse.json({ detail: "run unavailable", error_code: "BACKTEST_RUN_UNAVAILABLE" }, { status: 503 }),
			),
		);

		render(<BacktestPage />, { wrapper });

		expect(await screen.findByRole("alert")).toHaveTextContent(/503 · BACKTEST_RUN_UNAVAILABLE/);
		expect(screen.getByRole("button", { name: "重试回测运行" })).toBeInTheDocument();
		expect(screen.queryByText("Sharpe")).not.toBeInTheDocument();
	});
});

it("rejects an invalid bill and recovers by rereading the saved report", async () => {
	registerHandlers();
	let repaired = false;
	server.use(
		http.get("/api/v1/backtests/runs/bt-live-001/report", () =>
			HttpResponse.json({
				data: {
					...REPORT,
					fee_statement: {
						currency: repaired ? "CNY" : "USD",
						policy: "saved research assumption",
						rules_observed_at: "2026-11-09",
						source_ref: "fees",
						final_cash: 1000000,
						fills: [],
					},
				},
			}),
		),
	);
	const user = userEvent.setup();
	render(<BacktestPage />, { wrapper });
	await user.click(await screen.findByRole("tab", { name: "成交" }));
	const retry = await screen.findByRole("button", { name: "重试费用账单" });
	expect(screen.queryByText(/逐笔费用账单（/)).not.toBeInTheDocument();
	repaired = true;
	await user.click(retry);
	expect(await screen.findByText("本次运行没有实际成交。")).toBeInTheDocument();
	expect(screen.queryByRole("button", { name: "重试费用账单" })).not.toBeInTheDocument();
});
