import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { HttpResponse, http } from "msw";
import type { ReactNode } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { bookSignalPlanLeg, confirmSignalPlanLeg, upsertSignalPlan } from "@/entities/account";
import { useQueryClockStore } from "@/features/shell";
import { server } from "@/test/setup-msw";
import * as screenerApi from "../api/screener";
import { ScreenerPage } from "./screener-page";

function renderWithQuery(ui: ReactNode) {
	const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
	return render(<QueryClientProvider client={qc}>{ui}</QueryClientProvider>);
}

function mockDailyChanges() {
	vi.spyOn(screenerApi, "listWatchedScreeners").mockResolvedValue([]);
	vi.spyOn(screenerApi, "fetchScreenerDailyChanges").mockResolvedValue({
		observation_date: "2026-10-15",
		status: "changes_found",
		comparable_screener_count: 1,
		watched_screener_count: 1,
		items: [
			{ instrument_id: 1000001, ticker: "600519.SH", name: "贵州茅台", close: 60, sparkline_10d: [], sources: [] },
		],
	});
}

describe("ScreenerPage Stage N3B — Dual-Temporal Separation, RankCrossingPlot PF-4 & 7-View Plan Sync", () => {
	beforeEach(() => {
		useQueryClockStore.getState().setLiveBoundary("2026-10-15", "PRE_OPEN");
	});
	afterEach(() => {
		useQueryClockStore.getState().reset();
		vi.restoreAllMocks();
	});

	it.each(["manual-a", "manual-b"])("同股两笔逐笔核对账户、计划版本与时点，第二笔归属 %s", async (accountId) => {
		const user = userEvent.setup();
		useQueryClockStore.getState().setLiveBoundary("2026-10-15", "POST_CLOSE");
		for (const [id, account, shares] of [
			["first", "manual-a", 600],
			["first", "manual-a", 700],
			["second", accountId, 200],
			["other", "manual-c", 100],
		] as const) {
			await upsertSignalPlan({
				plan_id: id,
				account_id: account,
				signal_date: "2026-10-15",
				basis_close_date: "2026-10-14",
				earliest_executable_date: "2026-10-15",
				instrument_id: id === "other" ? 1000002 : 1000001,
				side: "buy",
				planned_shares: shares,
				plan_price: 60,
			});
		}
		await confirmSignalPlanLeg("first", { shares: 400, price: 60, executed_at: "10:15:00" });
		mockDailyChanges();
		renderWithQuery(<ScreenerPage />);

		const row = await screen.findByTestId("ditto-table-row");
		await waitFor(() => expect(screen.getByTestId("screener-dual-temporal-banner")).toHaveTextContent("活跃 3 笔"));
		expect(row).toHaveTextContent("2 笔计划");
		expect(row).not.toHaveTextContent(/待登记|700 股|200 股/);
		const inspector = within(screen.getByTestId("screener-inspector-pane"));
		await user.click(inspector.getByRole("button", { name: "核对 2 笔计划" }));
		const list = inspector.getByRole("list", { name: "已有计划" });
		const items = within(list).getAllByRole("listitem");
		expect(items).toHaveLength(2);
		expect(items[0]).toHaveTextContent("manual-a");
		expect(items[0]).toHaveTextContent("first · v2");
		expect(items[0]).toHaveTextContent("待登记 400 股");
		expect(items[1]).toHaveTextContent(accountId);
		expect(items[1]).toHaveTextContent("second · v1");
		expect(items[1]).toHaveTextContent("买入 200 股");
		expect(items[1]).toHaveTextContent("依据 2026-10-14 收盘");
		expect(items[1]).toHaveTextContent("最早执行 2026-10-15");
		expect(inspector.getByText("已有计划按原依据日独立核对，与本次选股候选观察互不覆盖。")).toBeInTheDocument();
		const jumpLinks = inspector.getAllByRole("link", { name: "去核对计划 →" });
		expect(jumpLinks).toHaveLength(2);
		expect(jumpLinks[0]).toHaveAttribute("href", expect.stringContaining("plan_id=first"));
		expect(jumpLinks[0]).toHaveAttribute("href", expect.stringContaining("plan_version=2"));
	});

	it("历史切到盘前撤下收盘后才可见的计划，读取失败不能当作零笔", async () => {
		const clock = useQueryClockStore.getState();
		clock.setLiveBoundary("2026-10-16", "POST_CLOSE");
		clock.enterHistorical("2026-10-15", "POST_CLOSE");
		const saved = await upsertSignalPlan({
			plan_id: "before-open",
			account_id: "manual-a",
			instrument_id: 1000001,
			signal_date: "2026-10-15",
			basis_close_date: "2026-10-14",
			earliest_executable_date: "2026-10-15",
			side: "sell",
			planned_shares: 700,
			plan_price: 60,
		});
		const plan = { ...saved, created_at: "2026-10-15T00:00:00Z", updated_at: "2026-10-15T00:00:00Z" };
		const afterClose = {
			...plan,
			updated_at: "2026-10-15T08:00:00Z",
			plan_id: "after-close",
			basis_close_date: "2026-10-15",
			earliest_executable_date: "2026-10-16",
		};
		server.use(
			http.get("/api/v1/portfolio/signal-plans", ({ request }) => {
				const q = new URL(request.url).searchParams;
				if (q.get("as_of_date") === "2026-10-14") return HttpResponse.json({ data: { plans: [afterClose] } });
				if (q.get("as_of_date") !== "2026-10-15") return HttpResponse.error();
				const plans = q.get("phase") === "POST_CLOSE" ? [plan, afterClose] : [plan];
				return HttpResponse.json({ data: { plans } });
			}),
		);
		mockDailyChanges();
		renderWithQuery(<ScreenerPage />);
		const user = userEvent.setup();
		await user.click(await screen.findByRole("button", { name: "核对 2 笔计划" }));
		expect(screen.getByTestId("screener-inspector-pane")).toHaveTextContent("after-close");
		act(() => clock.setPhase("PRE_OPEN"));
		expect(await screen.findByTestId("screener-today-plan-progress-1000001")).toHaveTextContent("700 股");
		expect(screen.getByTestId("screener-inspector-pane")).not.toHaveTextContent(/after-close|2026-10-16/);
		const banner = screen.getByTestId("screener-dual-temporal-banner");
		expect(banner).toHaveTextContent("登记进度请按账户核对");
		expect(screen.getByTestId("screener-inspector-pane")).not.toHaveTextContent("未登记");
		act(() => clock.enterHistorical("2026-10-14", "POST_CLOSE"));
		await waitFor(() => expect(banner).toHaveTextContent("计划读取失败"));
		expect(screen.getByTestId("screener-inspector-pane")).not.toHaveTextContent("after-close");
		act(() => clock.returnToLive());
		await waitFor(() => expect(banner).toHaveTextContent("计划读取失败"));
		expect(banner).not.toHaveTextContent("活跃 0 笔");
		expect(screen.queryByTestId("screener-today-plan-progress-1000001")).toBeNull();
	});

	it("renders dual-temporal separation, RankCrossingPlot with fixed K1/K2 across filters + PF-4 legend/arrows, and synced today plan progress", async () => {
		const user = userEvent.setup();
		await upsertSignalPlan({
			plan_id: "plan-scr-sync",
			account_id: "manual-a",
			signal_date: "2026-10-15",
			basis_close_date: "2026-10-14",
			earliest_executable_date: "2026-10-15",
			instrument_id: 1000001,
			side: "sell",
			planned_shares: 700,
			plan_price: 60.0,
		});
		await confirmSignalPlanLeg("plan-scr-sync", { shares: 400, price: 60.0, executed_at: "10:15:00" });
		await bookSignalPlanLeg("plan-scr-sync", {
			actor: "trader",
			trade_date: "2026-10-15",
			settlement_date: "2026-10-15",
		});

		vi.spyOn(screenerApi, "listWatchedScreeners").mockResolvedValue([]);
		vi.spyOn(screenerApi, "fetchScreenerDailyChanges").mockResolvedValue({
			observation_date: "2026-10-15",
			status: "changes_found",
			comparable_screener_count: 1,
			watched_screener_count: 1,
			temporal_context: {
				observation_date: "2026-10-15",
				basis_close_date: "2026-10-14",
				earliest_executable_date: "2026-10-16",
			},
			items: [
				{
					instrument_id: 1000001,
					ticker: "600519.SH",
					name: "贵州茅台",
					close: 60.0,
					sparkline_10d: [58, 59, 60],
					sources: [
						{
							screener_id: "mom-20",
							screener_name: "动量精选",
							change_kind: "added",
							current_date: "2026-10-15",
							comparison_date: "2026-10-14",
							rank: 4,
							prev_rank: 16,
							entry_rank_threshold: 10,
							exit_rank_threshold: 30,
							score: 1.9,
							hit_value: 1.9,
							threshold: 1.0,
							metric_label: "mom_20d",
						},
					],
				},
				{
					instrument_id: 1000002,
					ticker: "300750.SZ",
					name: "宁德时代",
					close: 210.0,
					sparkline_10d: [220, 215, 210],
					sources: [
						{
							screener_id: "mom-20",
							screener_name: "动量精选",
							change_kind: "exited",
							current_date: "2026-10-15",
							comparison_date: "2026-10-14",
							rank: null,
							prev_rank: 26,
							entry_rank_threshold: 10,
							exit_rank_threshold: 30,
							score: 0.4,
							hit_value: 0.4,
							threshold: 1.0,
							metric_label: "mom_20d",
						},
					],
				},
			],
		});

		renderWithQuery(<ScreenerPage />);

		// Explicit dual-temporal separation banner
		const banner = await screen.findByTestId("screener-dual-temporal-banner");
		expect(banner).toHaveTextContent("观察中 · 待今日收盘确认");
		await waitFor(() => expect(banner).toHaveTextContent("最早可执行 2026-10-16 开盘"));
		expect(banner).toHaveTextContent("今日计划 · 依据前一交易日收盘");

		// PF-4 legend loads with the current selection.
		const legend = await screen.findByTestId("rank-crossing-legend");
		expect(legend).toHaveTextContent("○ 前次 → ● 本次 · 右移升名");

		// Synced 7-view live plan progress on 600519.SH (View 2 of 7-view sync)
		await waitFor(() => {
			expect(screen.getByTestId("screener-today-plan-progress-1000001")).toHaveTextContent(
				"已登记 400 / 700 股 · 余 300 股",
			);
		});

		// Record K1/K2 pixel coords under "全部" filter
		const plotsAll = screen.getAllByTestId("rank-crossing-plot");
		expect(plotsAll).toHaveLength(2);
		expect(banner).toHaveTextContent("观察日 2026-10-15 · 最早可执行 2026-10-16");
		expect(plotsAll[0]?.parentElement).toHaveTextContent("16 → 4 · 进入前 10");

		const k1Before = plotsAll[0]!.getAttribute("data-k1-x");
		const k2Before = plotsAll[0]!.getAttribute("data-k2-x");
		expect(plotsAll[0]!.getAttribute("data-crossing")).toBe("entry");
		expect(plotsAll[1]!.getAttribute("data-crossing")).toBe("exit");
		expect(screen.getByText(/对照日 2026-10-14/).parentElement).toHaveTextContent("210.00");

		// Filter to "新增进入" -> K1/K2 pixel coordinates MUST remain 100% locked!
		await user.click(screen.getByTestId("screener-filter-added"));
		const plotsAdded = screen.getAllByTestId("rank-crossing-plot");
		expect(plotsAdded).toHaveLength(1);
		expect(plotsAdded[0]!.getAttribute("data-k1-x")).toBe(k1Before);
		expect(plotsAdded[0]!.getAttribute("data-k2-x")).toBe(k2Before);

		// Link to Chart defaults to Screener source ("明日候选")
		const chartLink = screen.getByTestId("screener-open-chart-1000001");
		expect(chartLink.getAttribute("href")).toContain("source=screener");
	});
});

it("keeps the screener result and retries only the failed cross-account plan list", async () => {
	useQueryClockStore.getState().setLiveBoundary("2026-10-15", "PRE_OPEN");
	mockDailyChanges();
	const reads: string[] = [];
	server.use(
		http.get("/api/v1/portfolio/signal-plans", ({ request }) => {
			reads.push(request.url);
			return reads.length === 1
				? HttpResponse.json({ detail: "private" }, { status: 503 })
				: HttpResponse.json({ data: { plans: [] } });
		}),
	);
	try {
		renderWithQuery(<ScreenerPage />);
		await screen.findByTestId("ditto-table-row");
		const banner = screen.getByTestId("screener-dual-temporal-banner");
		await waitFor(() => expect(banner).toHaveTextContent("全账户计划读取失败"));
		expect(banner).toHaveTextContent("2026-10-15 盘前");
		expect(banner).not.toHaveTextContent(/private|活跃 0 笔/);
		await userEvent.click(within(banner).getByRole("button", { name: "重查计划列表" }));
		await waitFor(() => expect(banner).toHaveTextContent("活跃 0 笔"));
		expect(reads).toHaveLength(2);
		expect(reads[1]).toBe(reads[0]);
		expect(screenerApi.fetchScreenerDailyChanges).toHaveBeenCalledTimes(1);
	} finally {
		useQueryClockStore.getState().reset();
		vi.restoreAllMocks();
	}
});
