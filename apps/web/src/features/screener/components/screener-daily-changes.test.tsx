import "@/test/setup-msw";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ReactNode } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { bookSignalPlanLeg, confirmSignalPlanLeg, upsertSignalPlan } from "@/entities/account";
import { useQueryClockStore } from "@/features/shell";
import * as screenerApi from "../api/screener";
import { ScreenerPage } from "./screener-page";

function renderWithQuery(ui: ReactNode) {
	const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
	return render(<QueryClientProvider client={qc}>{ui}</QueryClientProvider>);
}

describe("ScreenerPage Stage N3B — Dual-Temporal Separation, RankCrossingPlot PF-4 & 7-View Plan Sync", () => {
	beforeEach(() => {
		useQueryClockStore.getState().setLiveBoundary("2026-10-15", "PRE_OPEN");
	});
	afterEach(() => {
		useQueryClockStore.getState().reset();
		vi.restoreAllMocks();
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
