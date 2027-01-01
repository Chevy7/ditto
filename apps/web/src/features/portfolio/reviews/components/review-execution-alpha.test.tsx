import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { HttpResponse, http } from "msw";
import type { ReactNode } from "react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { useQueryClockStore } from "@/entities/query-clock";
import { attachGlobalShortcuts } from "@/lib/keyboard-registry";
import { server } from "@/test/setup-msw";
import { manualAccountsQueryOptions } from "../../accounts/queries/accounts-queries";
import {
	fetchReviewIntradayTca,
	type IntradayTcaResponse,
	type LiveBacktestDriftResponse,
	type ReviewCockpitResponse,
	reviewCockpitKeys,
} from "../../api/review-cockpit";
import { ReviewCockpitPage } from "./review-cockpit-page";
import { ReviewTcaTab, type ReviewTcaTabProps } from "./review-secondary-tabs";

vi.mock("@/components/chart", async () => {
	const actual = await vi.importActual<typeof import("@/components/chart")>("@/components/chart");
	return {
		...actual,
		ChartCockpit: ({ ariaLabel }: { readonly ariaLabel?: string }) => (
			<section data-testid="mock-chart-cockpit" aria-label={ariaLabel} />
		),
	};
});

vi.mock("@tanstack/react-router", async () => {
	const actual = await vi.importActual<typeof import("@tanstack/react-router")>("@tanstack/react-router");
	return {
		...actual,
		Link: ({ children, to, ...props }: { children: ReactNode; to: string; [key: string]: unknown }) => (
			<a href={to} {...props}>
				{children}
			</a>
		),
	};
});

function createWrapper() {
	const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
	return ({ children }: { children: ReactNode }) => (
		<QueryClientProvider client={client}>{children}</QueryClientProvider>
	);
}

afterEach(() => {
	act(() => useQueryClockStore.getState().reset());
	server.resetHandlers();
	vi.restoreAllMocks();
});

describe("ReviewCockpitPage Stage N4 SOTA — CNE6-Lite 6-Style Attribution, Live-vs-Backtest Drift & Markdown Report Modal", () => {
	it("月历拒绝错月回执，历史截止后的损益不计入月合计也不能点开", async () => {
		useQueryClockStore.getState().setLiveBoundary("2026-10-19", "POST_CLOSE");
		useQueryClockStore.getState().enterHistorical("2026-10-13", "POST_CLOSE");
		server.use(
			http.get(
				"/api/v1/portfolio/reviews/calendar",
				() => HttpResponse.json({ data: { account_id: "manual-a", year: 2026, month: 9, days: [] } }),
				{ once: true },
			),
		);
		render(
			<ReviewCockpitPage initialAccountId="manual-a" initialStartDate="2026-10-01" initialEndDate="2026-10-13" />,
			{ wrapper: createWrapper() },
		);
		fireEvent.click(await screen.findByText(/展开基准 Brinson/));
		const retry = await screen.findByRole("button", { name: "重试盈亏日历" });
		expect(screen.queryByTestId("monthly-pnl-calendar")).toBeNull();
		fireEvent.click(retry);
		const calendar = await screen.findByTestId("monthly-pnl-calendar");
		expect(calendar).not.toHaveTextContent("3,200");
		expect(within(calendar).getByRole("button", { name: /2026-10-14.*超出/ })).toBeDisabled();
		expect(within(calendar).getByRole("button", { name: "下个月" })).toBeDisabled();
		fireEvent.click(within(calendar).getByRole("button", { name: "上个月" }));
		await screen.findByText("2026 年 09 月");
	});

	it("滑点个案保留同股成交日期与方向，VWAP 缺失不占位，零偏离仍可回放", async () => {
		const report = await fetchReviewIntradayTca({
			accountId: "manual-a",
			startDate: "2026-10-01",
			endDate: "2026-10-15",
		});
		const fill = report.trades?.[0];
		if (!fill) throw new Error("日内成交样本缺失");
		const props = {
			status: "success",
			tca: {
				...report,
				trades: [
					{ ...fill, trade_id: "unknown", day_vwap: null, vwap_caliber: "unavailable", timing_vs_vwap_bps: null },
					{ ...fill, trade_id: "missing-bps", timing_vs_vwap_bps: null },
					{ ...fill, trade_id: "flat", executed_at: null, has_exact_timestamp: false, timing_vs_vwap_bps: 0 },
					{
						...fill,
						trade_id: "sale",
						trade_date: "2026-10-15",
						executed_at: "14:03:46",
						side: "sell",
						timing_vs_vwap_bps: -42,
					},
					fill,
				],
			},
			activeDisciplineTag: null,
			lastReadTcaTradeId: null,
			tradeTagsById: { unknown: ["PA_BOS_Retest"] },
			onSelectTrade5m: vi.fn(),
			onRetry: vi.fn(),
			onReturnToTag: vi.fn(),
			onClearTagFilter: vi.fn(),
		} satisfies ReviewTcaTabProps;
		const { rerender } = render(<ReviewTcaTab {...props} />);
		const cases = within(screen.getByRole("region", { name: "极端滑点与追高个案" }));
		const buttons = cases.getAllByRole("button");
		expect(buttons).toHaveLength(3);
		expect(buttons[0]).toHaveAccessibleName(/600519\.SH.*贵州茅台.*卖出.*2026-10-15.*14:03:46.*-42\.0 bps/);
		expect(buttons[1]).toHaveAccessibleName(/买入.*2026-10-14.*10:15:20.*29\.7 bps/);
		const flat = cases.getByRole("button", { name: /买入.*2026-10-14.*缺时刻.*0\.0 bps/ });
		fireEvent.click(flat);
		expect(props.onSelectTrade5m).toHaveBeenCalledWith("flat", flat);

		rerender(<ReviewTcaTab {...props} activeDisciplineTag="PA_BOS_Retest" />);
		expect(cases.queryByRole("button")).toBeNull();
		expect(cases.getByText(/缺少.*VWAP.*无法排序/)).toBeVisible();
		expect(screen.getByTestId("mae-mfe-point-unknown")).toBeInTheDocument();
		expect(await screen.findByTestId("tca-trade-row-unknown")).toBeVisible();
	});

	it.each([{ account_id: "manual-b" }, { end_date: "2026-10-14" }, { as_of_date: "2026-10-15" }])(
		"日内成交分析回执不符时撤下散点与逐笔回放并可重读 %j",
		async (mismatch) => {
			const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
			render(
				<QueryClientProvider client={client}>
					<ReviewCockpitPage
						initialTab="tca"
						initialAccountId="manual-a"
						initialStartDate="2026-10-01"
						initialEndDate="2026-10-15"
					/>
				</QueryClientProvider>,
			);
			const row = await screen.findByTestId("tca-trade-row-trade-600519-1");
			fireEvent.click(within(row).getByRole("button"));
			await screen.findByTestId("review-trade-replay-drawer");
			act(() => {
				client.setQueriesData<IntradayTcaResponse>(
					{ queryKey: [...reviewCockpitKeys.all, "intraday-tca"] },
					(old) => old && { ...old, ...mismatch },
				);
			});
			const retry = await screen.findByRole("button", { name: "重试日内成交分析" });
			expect(screen.queryByTestId("mae-mfe-scatter")).toBeNull();
			expect(screen.queryByTestId("review-trade-replay-drawer")).toBeNull();
			fireEvent.click(retry);
			await screen.findByTestId("tca-trade-row-trade-600519-1");
		},
	);

	it("成交明细待核时标签页和日内标签筛选均不报零笔，重试后才显示真实空结果", async () => {
		const range = { account_id: "manual-a", start_date: "2026-10-01", end_date: "2026-10-15" };
		server.use(
			http.get("/api/v1/portfolio/reviews/trades", () => HttpResponse.json({}, { status: 503 }), { once: true }),
			http.get("/api/v1/portfolio/reviews/trades", () =>
				HttpResponse.json({ data: { ...range, trades: [], overlays_by_instrument: [] } }),
			),
		);
		render(
			<ReviewCockpitPage
				initialTab="tags"
				initialAccountId={range.account_id}
				initialStartDate={range.start_date}
				initialEndDate={range.end_date}
			/>,
			{ wrapper: createWrapper() },
		);
		const retry = await screen.findByRole("button", { name: "重试成交明细" });
		const tag = await screen.findByTestId("review-tag-jump-tca-PA_BOS_Retest");
		expect(screen.queryByText("周期全部成交（0 笔）")).toBeNull();
		fireEvent.click(tag);
		await screen.findByText(/成交明细尚未核实.*标签筛选/);
		expect(screen.queryByText("暂无可排序的极端滑点记录。")).toBeNull();
		fireEvent.click(retry);
		await screen.findByTestId("intraday-tca-active-tag-pill");
		expect(screen.getByText("暂无可排序的极端滑点记录。")).toBeVisible();
		fireEvent.click(screen.getByTestId("tca-return-to-discipline-tag"));
		await screen.findByText("标签「PA_BOS_Retest」关联成交（0 笔）");
	});

	it.each(["错户", "错期", "刷新失败"])("标签统计%s时撤下旧矩阵与本地 Markdown，重试保留真空结果", async (scenario) => {
		const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
		const range = { account_id: "manual-a", start_date: "2026-10-01", end_date: "2026-10-15" };
		render(
			<QueryClientProvider client={client}>
				<ReviewCockpitPage
					initialTab="tags"
					initialAccountId={range.account_id}
					initialStartDate={range.start_date}
					initialEndDate={range.end_date}
				/>
			</QueryClientProvider>,
		);
		await screen.findByTestId("review-tag-jump-tca-PA_BOS_Retest");
		const empty = { ...range, rows: [] };
		server.use(
			http.get(
				"/api/v1/portfolio/reviews/tag-stats",
				() =>
					scenario === "刷新失败"
						? HttpResponse.json({}, { status: 503 })
						: HttpResponse.json({
								data: {
									...empty,
									...(scenario === "错户" ? { account_id: "manual-b" } : { start_date: "2026-09-30" }),
								},
							}),
				{ once: true },
			),
			http.get("/api/v1/portfolio/reviews/tag-stats", () => HttpResponse.json({ data: empty })),
		);
		await act(() => client.invalidateQueries({ queryKey: [...reviewCockpitKeys.all, "tag-stats"] }));
		const retry = await screen.findByRole("button", { name: "重试标签统计" });
		expect(screen.queryByText("PA_BOS_Retest")).toBeNull();
		expect(screen.queryByText(/当前周期尚无已打标签成交/)).toBeNull();
		fireEvent.click(screen.getByTestId("review-export-menu-trigger"));
		await screen.findByTestId("review-export-csv");
		expect(screen.queryByTestId("review-export-md")).toBeNull();
		fireEvent.keyDown(screen.getByTestId("review-export-csv"), { key: "Escape" });
		fireEvent.click(retry);
		await screen.findByText(/当前周期尚无已打标签成交/);
		fireEvent.click(screen.getByTestId("review-export-menu-trigger"));
		await screen.findByTestId("review-export-md");
	});

	it.each([{ account_id: "manual-b" }, { account_kind: "paper" }, { end_date: "2026-10-14" }])(
		"拒绝将其他账户或区间的回执挂到当前复盘 %j",
		async (mismatch) => {
			const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
			render(
				<QueryClientProvider client={client}>
					<ReviewCockpitPage initialAccountId="manual-a" initialStartDate="2026-10-01" initialEndDate="2026-10-15" />
				</QueryClientProvider>,
			);
			await screen.findByTestId("review-cash-identity");
			act(() => {
				client.setQueriesData<ReviewCockpitResponse>(
					{ queryKey: [...reviewCockpitKeys.all, "cockpit"] },
					(old) => old && { ...old, ...mismatch },
				);
			});
			await screen.findByText(/复盘回执与所选账户或区间不符/);
			expect(screen.queryByTestId("review-cash-identity")).toBeNull();
			expect(screen.queryByTestId("review-export-menu-trigger")).toBeNull();
			expect(screen.getByTestId("review-open-blind-replay")).toBeDisabled();
			fireEvent.click(screen.getByRole("button", { name: "重试复盘" }));
			await screen.findByTestId("review-cash-identity");
		},
	);

	it("withdraws seven terms and export on a failed refresh and retries the same review", async () => {
		const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
		const queryKey = [...reviewCockpitKeys.all, "cockpit"];
		render(
			<QueryClientProvider client={client}>
				<ReviewCockpitPage initialAccountId="manual-a" initialStartDate="2026-10-01" initialEndDate="2026-10-15" />
			</QueryClientProvider>,
		);
		await screen.findByTestId("review-cash-identity");
		act(() => {
			client.setQueriesData<ReviewCockpitResponse>(
				{ queryKey },
				(old) =>
					old && {
						...old,
						equity_conservation: {
							opening_as_of: "2026-09-30",
							ending_as_of: "2026-10-15",
							opening_equity: "240000.00",
							net_external_inflow: "10000.00",
							realized_price_pnl: "-2000.00",
							unrealized_pnl_delta: "0.00",
							pretax_cash_dividends: "0.00",
							dividend_and_withholding_taxes: "0.00",
							trading_fees_and_charges: "0.00",
							ending_equity: "248000.00",
							expected_ending_equity: "248000.00",
							residual: "0.00",
							is_reconciled: true,
							cash_reconciled: true,
							opening_valuation_complete: true,
							ending_valuation_complete: true,
							discrepancy_sources: [],
						},
					},
			);
		});
		fireEvent.click(await screen.findByTestId("review-seven-term-conservation"));
		expect(await screen.findByRole("dialog", { name: "七项净值核账" })).toHaveTextContent("248,000.00");
		server.use(
			http.get("/api/v1/portfolio/reviews/cockpit", () => HttpResponse.json({}, { status: 503 }), { once: true }),
		);
		await act(() => client.invalidateQueries({ queryKey }));
		await screen.findByText(/复盘数据加载失败/);
		expect(screen.queryByTestId("review-cash-identity")).toBeNull();
		expect(screen.queryByRole("dialog", { name: "七项净值核账" })).toBeNull();
		expect(screen.queryByTestId("review-export-menu-trigger")).toBeNull();
		fireEvent.click(screen.getByRole("button", { name: "重试复盘" }));
		expect(await screen.findByTestId("review-cash-identity")).toHaveTextContent("248,000");
		expect(screen.queryByTestId("review-seven-term-conservation")).toBeNull();
	});

	it("renders lazy-loaded CNE6-Lite 6-Style Attribution panel with Industry, 6 styles, and Specific Stock-Selection Carino breakdown", async () => {
		render(
			<ReviewCockpitPage initialAccountId="manual-a" initialStartDate="2026-10-01" initialEndDate="2026-10-15" />,
			{ wrapper: createWrapper() },
		);

		const stylePanel = await screen.findByTestId("review-style-attribution-panel");
		expect(stylePanel).toBeInTheDocument();
		expect(stylePanel).toHaveTextContent("+0.38%"); // industry_contribution
		expect(stylePanel).toHaveTextContent("+0.46%"); // style_total_contribution
		expect(stylePanel).toHaveTextContent("+0.36%"); // specific_contribution
		expect(stylePanel).toHaveTextContent("+1.20%"); // excess_return

		for (const styleName of ["Size", "Beta", "Momentum", "Volatility", "Value", "Liquidity"]) {
			expect(stylePanel).toHaveTextContent(styleName);
		}
		expect(stylePanel).toHaveTextContent("+0.28%"); // Momentum contribution
		expect(stylePanel).toHaveTextContent("+0.62"); // Momentum avg_active_exposure
	});

	it("renders lazy-loaded Live/Paper vs Backtest Daily Drift Reconciliation panel with dual NAV SVG chart and 3-way drift decomposition", async () => {
		server.use(
			http.get("/api/v1/portfolio/paper/accounts", () =>
				HttpResponse.json({
					data: {
						accounts: [
							{
								account_id: "paper-1",
								account_kind: "paper",
								account_name: "自动跟跑模拟盘",
								currency: "CNY",
								opened_at: "2026-08-01T00:00:00Z",
							},
						],
					},
				}),
			),
		);

		render(
			<ReviewCockpitPage
				initialAccountId="manual-a"
				initialStartDate="2026-10-01"
				initialEndDate="2026-10-15"
				strategyOptions={[{ strategyId: "strat-v3-1", name: "趋势动量 v3" }]}
			/>,
			{ wrapper: createWrapper() },
		);

		// Bind Paper account comparator: a Paper session's historical strategy is never assumed,
		// so the comparison waits for an explicit choice before any drift request is made.
		await screen.findByTestId("review-cash-identity");
		const driftRequests: string[] = [];
		const onRequest = ({ request }: { request: Request }) => {
			if (new URL(request.url).pathname === "/api/v1/portfolio/reviews/live-backtest-drift") {
				driftRequests.push(new URL(request.url).searchParams.get("strategy_id") ?? "");
			}
		};
		server.events.on("request:start", onRequest);
		try {
			const account = screen.getByLabelText("对照 Paper 账户");
			expect(account).toHaveAccessibleDescription(/↑↓/);
			fireEvent.keyDown(account, { key: "ArrowDown", altKey: true });
			expect(account).toHaveValue("");
			fireEvent.keyDown(account, { key: "ArrowDown" });
			expect(account).toHaveValue("paper-1");
			// The cockpit reloads for the new comparator; the drift request would start on that same render.
			expect(await screen.findByTestId("review-drift-needs-strategy")).toHaveTextContent("没有绑定可用的对照策略");
			expect(driftRequests).toEqual([]);

			const model = screen.getByLabelText("对照 Model 策略");
			expect(model).toHaveAccessibleDescription(/↑↓/);
			fireEvent.keyDown(model, { key: "ArrowDown" });
			expect(model).toHaveValue("strat-v3-1");
			const driftPanel = await screen.findByTestId("review-live-backtest-drift-panel");
			expect(driftRequests).toEqual(["strat-v3-1"]);
			expect(driftPanel).toBeInTheDocument();
			expect(driftPanel).toHaveTextContent("隔离重跑 Track 2");
			expect(driftPanel).toHaveTextContent("成交价差");

			// Dual NAV comparison SVG chart
			const svgChart = within(driftPanel).getByTestId("review-drift-nav-chart");
			expect(svgChart.querySelectorAll("polyline").length).toBeGreaterThanOrEqual(2);

			// 3-way drift decomposition: data revision, fill price spread, missed fill halt/limit
			const decomp = within(driftPanel).getByTestId("review-drift-decomposition");
			expect(decomp).toHaveTextContent("上游数据修订");
			expect(decomp).toHaveTextContent("−0.15%");
			expect(decomp).toHaveTextContent("成交价差");
			expect(decomp).toHaveTextContent("−0.28%");
			expect(decomp).toHaveTextContent("停牌 / 涨跌停漏单");
			expect(decomp).toHaveTextContent("−0.14%");

			// Trade mismatch & data revision evidence details
			expect(driftPanel).toHaveTextContent("600519.SH");
			expect(driftPanel).toHaveTextContent("000001.SZ");
			expect(driftPanel).toHaveTextContent("eq_bar_daily");
		} finally {
			server.events.removeListener("request:start", onRequest);
		}
	});

	it("skips a Paper account whose bound strategy is gone from the catalog and follows one still listed", async () => {
		server.use(
			http.get("/api/v1/portfolio/paper/accounts", () =>
				HttpResponse.json({
					data: {
						accounts: [
							{
								account_id: "paper-stale",
								account_kind: "paper",
								account_name: "旧策略模拟盘",
								currency: "CNY",
								opened_at: "2026-08-01T00:00:00Z",
								bound_strategy_id: "stock-core",
								bound_strategy_name: "核心策略",
							},
							{
								account_id: "paper-bound",
								account_kind: "paper",
								account_name: "已绑定模拟盘",
								currency: "CNY",
								opened_at: "2026-08-01T00:00:00Z",
								bound_strategy_id: "strat-v3-1",
								bound_strategy_name: "趋势动量 v3",
							},
						],
					},
				}),
			),
		);

		// While the strategy catalog is still loading, "not in the catalog" is not a conclusion yet.
		const pendingCatalog = render(
			<ReviewCockpitPage
				initialAccountId="manual-a"
				initialStartDate="2026-10-01"
				initialEndDate="2026-10-15"
				strategyOptions={undefined}
			/>,
			{ wrapper: createWrapper() },
		);
		await pendingCatalog.findByTestId("review-cash-identity");
		fireEvent.change(pendingCatalog.getByLabelText("对照 Paper 账户"), { target: { value: "paper-stale" } });
		// The drift area only renders once the cockpit has loaded, so absence needs a bounded wait.
		await expect(pendingCatalog.findByTestId("review-drift-needs-strategy", {}, { timeout: 800 })).rejects.toThrow(
			"Unable to find",
		);
		pendingCatalog.unmount();

		render(
			<ReviewCockpitPage
				initialAccountId="manual-a"
				initialStartDate="2026-10-01"
				initialEndDate="2026-10-15"
				strategyOptions={[{ strategyId: "strat-v3-1", name: "趋势动量 v3" }]}
			/>,
			{ wrapper: createWrapper() },
		);

		const driftRequests: string[] = [];
		const onRequest = ({ request }: { request: Request }) => {
			const url = new URL(request.url);
			if (url.pathname === "/api/v1/portfolio/reviews/live-backtest-drift") {
				driftRequests.push(`${url.searchParams.get("paper_account_id")}:${url.searchParams.get("strategy_id")}`);
			}
		};
		server.events.on("request:start", onRequest);
		try {
			await screen.findByTestId("review-cash-identity");
			const comparator = screen.getByLabelText("对照 Paper 账户");

			fireEvent.change(comparator, { target: { value: "paper-stale" } });
			expect(await screen.findByTestId("review-drift-needs-strategy")).toHaveTextContent(
				"绑定的策略「核心策略」已不在策略目录中",
			);
			expect(driftRequests).toEqual([]);

			fireEvent.change(comparator, { target: { value: "paper-bound" } });
			expect(await screen.findByTestId("review-live-backtest-drift-panel")).toBeInTheDocument();
			expect(driftRequests).toEqual(["paper-bound:strat-v3-1"]);
		} finally {
			server.events.removeListener("request:start", onRequest);
		}
	});

	it("keeps reconciling a Paper account bound to an archived strategy without offering it as a comparator", async () => {
		server.use(
			http.get("/api/v1/portfolio/paper/accounts", () =>
				HttpResponse.json({
					data: {
						accounts: [
							{
								account_id: "paper-archived",
								account_kind: "paper",
								account_name: "归档策略模拟盘",
								currency: "CNY",
								opened_at: "2026-08-01T00:00:00Z",
								bound_strategy_id: "strat-old",
								bound_strategy_name: "旧版动量",
							},
						],
					},
				}),
			),
		);
		render(
			<ReviewCockpitPage
				initialAccountId="manual-a"
				initialStartDate="2026-10-01"
				initialEndDate="2026-10-15"
				strategyOptions={[
					{ strategyId: "strat-v3-1", name: "趋势动量 v3" },
					{ strategyId: "strat-old", name: "旧版动量", archived: true },
				]}
			/>,
			{ wrapper: createWrapper() },
		);

		const driftRequests: string[] = [];
		const onRequest = ({ request }: { request: Request }) => {
			const url = new URL(request.url);
			if (url.pathname === "/api/v1/portfolio/reviews/live-backtest-drift") {
				driftRequests.push(`${url.searchParams.get("paper_account_id")}:${url.searchParams.get("strategy_id")}`);
			}
		};
		server.events.on("request:start", onRequest);
		try {
			await screen.findByTestId("review-cash-identity");
			// Archived is still in the catalog: the bound strategy reconciles and is not a dead selection.
			fireEvent.change(screen.getByLabelText("对照 Paper 账户"), { target: { value: "paper-archived" } });
			expect(await screen.findByTestId("review-live-backtest-drift-panel")).toBeInTheDocument();
			expect(driftRequests).toEqual(["paper-archived:strat-old"]);
			expect(screen.queryByTestId("review-drift-needs-strategy")).toBeNull();
			const modelSelect = screen.getByLabelText("对照 Model 策略");
			expect(within(modelSelect).queryByRole("option", { name: /旧版动量/ })).toBeNull();
			expect(within(modelSelect).getByRole("option", { name: /趋势动量 v3/ })).toBeInTheDocument();
		} finally {
			server.events.removeListener("request:start", onRequest);
		}
	});

	it("fetches GET /api/v1/portfolio/reviews/report-markdown on click, opens preview modal with copy-to-clipboard and .md download", async () => {
		const createUrlSpy = vi.spyOn(URL, "createObjectURL").mockReturnValue("blob:report-md");
		const revokeUrlSpy = vi.spyOn(URL, "revokeObjectURL").mockImplementation(() => {});
		vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {});
		const writeTextSpy = vi.fn().mockResolvedValue(undefined);
		Object.defineProperty(navigator, "clipboard", {
			configurable: true,
			value: { writeText: writeTextSpy },
		});

		const requestedUrls: string[] = [];
		server.use(
			http.get("/api/v1/portfolio/reviews/report-markdown", ({ request }) => {
				requestedUrls.push(request.url);
				return HttpResponse.json({
					data: {
						account_id: "manual-a",
						start_date: "2026-10-01",
						end_date: "2026-10-15",
						filename: "ditto-periodic-review-manual-a-2026-10-01-2026-10-15.md",
						sections_included: ["metadata", "cash_identity", "brinson_and_style", "action_checklist"],
						markdown:
							"# Ditto 周期复盘报告\n\n## 1. 资金恒等式\n- 期末 248,000\n\n## 7. 未解复查清单\n- [ ] 复核追高偏差",
					},
				});
			}),
		);

		render(
			<ReviewCockpitPage initialAccountId="manual-a" initialStartDate="2026-10-01" initialEndDate="2026-10-15" />,
			{ wrapper: createWrapper() },
		);

		const exportTrigger = await screen.findByTestId("review-export-menu-trigger");
		fireEvent.click(exportTrigger);
		const reportBtn = await screen.findByTestId("review-export-report-markdown");
		fireEvent.click(reportBtn);

		const modal = await screen.findByTestId("review-markdown-report-modal");
		const content = await within(modal).findByTestId("review-markdown-report-content");
		expect(requestedUrls).toHaveLength(1);
		expect(requestedUrls[0]).toContain("account_id=manual-a");
		expect(content).toHaveTextContent("## 1. 资金恒等式");
		expect(modal).toHaveTextContent("ditto-periodic-review-manual-a-2026-10-01-2026-10-15.md");

		// Copy to clipboard
		fireEvent.click(within(modal).getByTestId("review-markdown-copy-btn"));
		await waitFor(() => expect(writeTextSpy).toHaveBeenCalledTimes(1));
		expect(writeTextSpy.mock.calls[0]?.[0]).toContain("## 7. 未解复查清单");
		expect(await within(modal).findByText(/已复制/)).toBeInTheDocument();

		// Download .md file
		fireEvent.click(within(modal).getByTestId("review-markdown-download-btn"));
		expect(createUrlSpy).toHaveBeenCalledTimes(1);
		expect(revokeUrlSpy).toHaveBeenCalledTimes(1);

		// Close modal via Escape key after reopening & verify API error branch
		fireEvent.click(within(modal).getByRole("button", { name: "关闭报告预览" }));
		expect(screen.queryByTestId("review-markdown-report-modal")).not.toBeInTheDocument();

		server.use(
			http.get("/api/v1/portfolio/reviews/report-markdown", () =>
				HttpResponse.json({ detail: "markdown export unavailable" }, { status: 500 }),
			),
		);
		// Escape unwinds the modal alone: a default-priority handler behind it does not run with it.
		const behindModal = vi.fn(() => true);
		const detachBehind = attachGlobalShortcuts({ onEscape: behindModal });
		try {
			fireEvent.click(screen.getByTestId("review-export-menu-trigger"));
			fireEvent.click(await screen.findByTestId("review-export-report-markdown"));
			const errModal = await screen.findByTestId("review-markdown-report-modal");
			expect(await within(errModal).findByRole("alert")).toHaveTextContent("Markdown 复盘报告生成失败");
			fireEvent.keyDown(window, { key: "Escape" });
			await waitFor(() => expect(screen.queryByTestId("review-markdown-report-modal")).not.toBeInTheDocument());
			expect(behindModal).not.toHaveBeenCalled();
		} finally {
			detachBehind();
		}
	});

	it("unwinds the trade replay drawer on Escape without popping the trail", async () => {
		const fallbackTrailPop = vi.fn(() => true);
		const detachFallback = attachGlobalShortcuts({ priority: "fallback", onEscape: fallbackTrailPop });
		try {
			render(
				<ReviewCockpitPage initialAccountId="manual-a" initialStartDate="2026-10-01" initialEndDate="2026-10-15" />,
				{ wrapper: createWrapper() },
			);
			const play = await screen.findByTestId("review-replay-btn-trd-1");
			expect(play.closest("tr")).toHaveTextContent("MAE −1.20%");
			expect(play.closest("tr")).toHaveTextContent(/MFE \+[0-9.]+%/);
			expect(play.closest("tr")).toHaveTextContent("股");
			expect(play).toHaveAccessibleName(/K 线回放/);
			expect(screen.getByRole("columnheader", { name: /净损益.*R/ })).toBeInTheDocument();
			fireEvent.click(play);
			const drawer = await screen.findByTestId("review-trade-replay-drawer");
			await waitFor(() => expect(drawer).toHaveFocus());
			fireEvent.keyDown(drawer, { key: "Escape" });
			await waitFor(() => expect(screen.queryByTestId("review-trade-replay-drawer")).not.toBeInTheDocument());
			expect(play).toHaveFocus();
			expect(fallbackTrailPop).not.toHaveBeenCalled();
		} finally {
			detachFallback();
		}
	});

	const unboundPaperAccounts = () =>
		http.get("/api/v1/portfolio/paper/accounts", () =>
			HttpResponse.json({
				data: {
					accounts: [
						{
							account_id: "paper-1",
							account_kind: "paper",
							account_name: "自动跟跑模拟盘",
							currency: "CNY",
							opened_at: "2026-08-01T00:00:00Z",
						},
					],
				},
			}),
		);

	it("复盘入口从空白账户按方向键选择三轨，再用一次 Tab 直达归因图", async () => {
		const user = userEvent.setup();
		server.use(unboundPaperAccounts());
		render(
			<ReviewCockpitPage
				initialAccountId=""
				initialStartDate="2026-10-01"
				initialEndDate="2026-10-15"
				strategyOptions={[{ strategyId: "strat-v3-1", name: "趋势动量 v3" }]}
			/>,
			{ wrapper: createWrapper() },
		);
		const account = screen.getByLabelText("复盘账户");
		await within(account).findByRole("option", { name: /我的实盘记录/ });
		expect(account).toHaveFocus();
		expect(account).toHaveAccessibleDescription(/↑↓/);
		fireEvent.keyDown(account, { key: "ArrowDown", altKey: true });
		fireEvent.keyDown(account, { key: "ArrowDown", isComposing: true });
		expect(account).toHaveValue("");
		await user.keyboard("{ArrowDown}");
		expect(account).toHaveValue("manual-a");
		await user.tab();
		const paper = screen.getByLabelText("对照 Paper 账户");
		expect(paper).toHaveFocus();
		await user.keyboard("{ArrowDown}");
		expect(paper).toHaveValue("paper-1");
		await user.tab();
		const model = screen.getByLabelText("对照 Model 策略");
		expect(model).toHaveFocus();
		await user.keyboard("{ArrowDown}");
		const chart = await screen.findByRole("slider", { name: /归因瀑布/ });
		expect(model).toHaveValue("strat-v3-1");
		expect(model).toHaveFocus();
		await user.tab();
		expect(screen.getByRole("button", { name: "直达归因图" })).toHaveFocus();
		await user.keyboard("{Enter}{ArrowRight}");
		expect(chart).toHaveFocus();
		expect(chart).toHaveAttribute("aria-valuenow", "1");
		expect(account).toHaveValue("manual-a");
	});

	it("keeps review unselected when the manual directory fails and retries it without opening Paper", async () => {
		const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
		server.use(unboundPaperAccounts());
		render(
			<QueryClientProvider client={client}>
				<ReviewCockpitPage initialAccountId="manual-a" initialAccountKind="manual" />
			</QueryClientProvider>,
		);
		await screen.findByTestId("review-cash-identity");
		const account = screen.getByLabelText("复盘账户");
		await within(account).findByRole("option", { name: /自动跟跑模拟盘/ });
		server.use(http.get("/api/v1/portfolio/accounts", () => HttpResponse.json({}, { status: 503 }), { once: true }));
		await act(() => client.invalidateQueries({ queryKey: manualAccountsQueryOptions().queryKey }));
		const retry = await screen.findByRole("button", { name: "重试读取实盘目录" });
		expect(account).toHaveValue("");
		expect(screen.queryByTestId("review-cash-identity")).toBeNull();
		fireEvent.click(retry);
		await screen.findByTestId("review-cash-identity");
		expect(account).toHaveValue("manual-a");
		fireEvent.change(account, { target: { value: "paper-1" } });
		expect(account).toHaveValue("paper-1");
		fireEvent.change(account, { target: { value: "" } });
		expect(account).toHaveValue("");
		expect(screen.queryByTestId("review-cash-identity")).toBeNull();
	});

	it.each([{ paper_account_id: "paper-2" }, { strategy_id: "other" }, { start_date: "2026-10-02" }])(
		"撤下错配漂移并重读所选账户的同窗报告 %j",
		async (mismatch) => {
			server.use(unboundPaperAccounts());
			const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
			render(
				<QueryClientProvider client={client}>
					<ReviewCockpitPage
						initialAccountId="paper-1"
						initialAccountKind="paper"
						initialStartDate="2026-10-01"
						initialEndDate="2026-10-15"
						strategyOptions={[{ strategyId: "strat-v3-1", name: "动量" }]}
					/>
				</QueryClientProvider>,
			);
			await screen.findByTestId("review-drift-needs-strategy");
			fireEvent.change(screen.getByLabelText("对照 Model 策略"), { target: { value: "strat-v3-1" } });
			await screen.findByTestId("review-live-backtest-drift-panel");
			act(() => {
				client.setQueriesData<LiveBacktestDriftResponse>(
					{ queryKey: [...reviewCockpitKeys.all, "live-backtest-drift"] },
					(old) => old && { ...old, ...mismatch },
				);
			});
			const retry = await screen.findByText("重试漂移对账");
			expect(screen.queryByTestId("review-live-backtest-drift-panel")).toBeNull();
			fireEvent.click(retry);
			await screen.findByTestId("review-live-backtest-drift-panel");
		},
	);

	it("drops a comparator that was archived while the page stayed open", async () => {
		server.use(unboundPaperAccounts());
		const strategyRequests: string[] = [];
		const onRequest = ({ request }: { request: Request }) => {
			const url = new URL(request.url);
			if (url.pathname.startsWith("/api/v1/portfolio/reviews/")) {
				strategyRequests.push(`${url.pathname.split("/").at(-1)}:${url.searchParams.get("strategy_id") ?? "-"}`);
			}
		};
		server.events.on("request:start", onRequest);
		const listed = { strategyId: "strat-x", name: "旧版动量" };
		try {
			const { rerender } = render(
				<ReviewCockpitPage
					initialAccountId="manual-a"
					initialStartDate="2026-10-01"
					initialEndDate="2026-10-15"
					strategyOptions={[{ strategyId: "strat-v3-1", name: "趋势动量 v3" }, listed]}
				/>,
				{ wrapper: createWrapper() },
			);
			const paperSelect = screen.getByLabelText("对照 Paper 账户");
			await within(paperSelect).findByRole("option", { name: /自动跟跑模拟盘/ });
			fireEvent.change(paperSelect, { target: { value: "paper-1" } });
			fireEvent.change(screen.getByLabelText("对照 Model 策略"), { target: { value: "strat-x" } });
			expect(await screen.findByTestId("review-live-backtest-drift-panel")).toBeInTheDocument();
			expect(strategyRequests.filter((entry) => entry.endsWith(":strat-x"))).toHaveLength(2);

			// The catalog reloads with the comparator archived: it is cleared, not kept as a hidden selection.
			rerender(
				<ReviewCockpitPage
					initialAccountId="manual-a"
					initialStartDate="2026-10-01"
					initialEndDate="2026-10-15"
					strategyOptions={[
						{ strategyId: "strat-v3-1", name: "趋势动量 v3" },
						{ ...listed, archived: true },
					]}
				/>,
			);
			expect(await screen.findByTestId("review-drift-needs-strategy")).toHaveTextContent("没有绑定可用的对照策略");
			expect(screen.getByLabelText("对照 Model 策略")).toHaveValue("");
			expect(screen.queryByTestId("review-live-backtest-drift-panel")).toBeNull();
			expect(strategyRequests.filter((entry) => entry.endsWith(":strat-x"))).toHaveLength(2);
		} finally {
			server.events.removeListener("request:start", onRequest);
		}
	});

	it("says nothing about a bound strategy until the Paper account list has loaded, and offers a retry when it fails", async () => {
		const page = (strategyOptions?: readonly { strategyId: string; name: string }[]) => (
			<ReviewCockpitPage
				initialAccountId="paper-1"
				initialAccountKind="paper"
				initialStartDate="2026-10-01"
				initialEndDate="2026-10-15"
				strategyOptions={strategyOptions}
			/>
		);
		// Pending: "no bound strategy" is not a conclusion yet.
		server.use(http.get("/api/v1/portfolio/paper/accounts", () => new Promise(() => {})));
		const pending = render(page([{ strategyId: "strat-v3-1", name: "趋势动量 v3" }]), { wrapper: createWrapper() });
		await pending.findByTestId("review-cash-identity");
		expect(screen.getByLabelText("复盘账户")).toHaveDisplayValue("Paper · paper-1");
		await expect(pending.findByTestId("review-drift-needs-strategy", {}, { timeout: 800 })).rejects.toThrow(
			"Unable to find",
		);
		expect(pending.queryByRole("alert")).toBeNull();
		pending.unmount();

		// Failed: the page says so and can retry, instead of silently showing no drift panel.
		let failAccounts = true;
		server.resetHandlers();
		server.use(
			http.get("/api/v1/portfolio/paper/accounts", () =>
				failAccounts ? HttpResponse.json({ detail: "accounts unavailable" }, { status: 500 }) : undefined,
			),
			unboundPaperAccounts(),
		);
		render(page([{ strategyId: "strat-v3-1", name: "趋势动量 v3" }]), { wrapper: createWrapper() });
		const alert = await screen.findByRole("alert");
		expect(alert).toHaveTextContent("Paper 账户列表读取失败");
		expect(screen.getByLabelText("复盘账户")).toHaveDisplayValue("Paper · paper-1");
		expect(screen.queryByTestId("review-drift-needs-strategy")).toBeNull();

		failAccounts = false;
		fireEvent.click(within(alert).getByRole("button", { name: "重试" }));
		expect(await screen.findByTestId("review-drift-needs-strategy")).toHaveTextContent("没有绑定可用的对照策略");
		expect(screen.getByLabelText("复盘账户")).toHaveDisplayValue("Paper · 自动跟跑模拟盘");
		expect(screen.queryByRole("alert")).toBeNull();
	});
});
