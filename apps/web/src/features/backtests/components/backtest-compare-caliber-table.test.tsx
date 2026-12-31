import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import {
	createMemoryHistory,
	createRootRoute,
	createRoute,
	createRouter,
	RouterProvider,
} from "@tanstack/react-router";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { useQueryClockStore } from "@/features/shell";
import { parseBacktestRouteSearch } from "@/lib/recent-research";
import { mockBacktestRuns } from "@/mocks/fixtures/backtest";
import { mapBacktestRun } from "../api/backtests";
import { metricsRows } from "../lib/multi-run-mapping";
import { BacktestCompareMetricsTable } from "./backtest-compare-caliber-table";
import { BacktestInlineCompare } from "./backtest-inline-compare";

afterEach(() => {
	vi.restoreAllMocks();
	useQueryClockStore.getState().reset();
});

it.each(["historical", "session", "standalone", "automatic"])(
	"opens the full comparison then its report in the same %s workspace",
	async (mode) => {
		vi.spyOn(window, "scrollTo").mockImplementation(() => undefined);
		const historical = mode === "historical";
		if (historical) useQueryClockStore.getState().enterHistorical("2026-06-05", "PRE_OPEN");
		const runs = mockBacktestRuns.map(mapBacktestRun);
		const session = mode === "session" ? { comparison: "session" as const } : {};
		const compareSearch = {
			tab: "compare" as const,
			...(historical
				? {}
				: {
						...session,
						runs: "bt-001,bt-002,bt-003",
						baseline: "bt-001",
						variant: "bt-002",
						pinnedDate: "2026-01-05",
					}),
		};
		const root = createRootRoute();
		const catalog = createRoute({
			getParentRoute: () => root,
			path: "/research/backtests",
			component: () => (
				<BacktestInlineCompare
					slotOrder={runs.map((r) => r.runId)}
					runs={runs}
					caliber={{ state: "pending", notice: "正在核对报告口径…" }}
					directCompareHref="/research/backtests/bt-001?tab=compare"
					compareSearch={compareSearch}
					pinnedDate={null}
					onPinnedDateChange={vi.fn()}
				/>
			),
		});
		const detail = createRoute({
			getParentRoute: () => root,
			path: "/research/backtests/$id",
			validateSearch: parseBacktestRouteSearch,
			component: () => (
				<BacktestCompareMetricsTable
					runs={runs}
					rows={metricsRows(runs, new Map())}
					reports={new Map()}
					origin={mode === "standalone" ? "snapshot" : mode === "automatic" ? "automatic" : "catalog"}
					selectedBaselineId="bt-002"
					selectedVariantId="bt-001"
					commonStart="2026-01-02"
					commonEnd="2026-01-07"
					pinnedDate="2026-01-05"
				/>
			),
		});
		const history = createMemoryHistory({ initialEntries: ["/research/backtests"] });
		const router = createRouter({ routeTree: root.addChildren([catalog, detail]), history });
		render(
			<QueryClientProvider client={new QueryClient()}>
				<RouterProvider router={router} />
			</QueryClientProvider>,
		);
		expect(fireEvent.click(await screen.findByRole("link", { name: "进入全屏对比台" }))).toBe(false);
		const reportLink = await screen.findByRole("link", { name: "bt-003" });
		expect(router.state.location.pathname).toBe("/research/backtests/bt-001");
		expect(router.state.location.search).toEqual(compareSearch);
		expect(fireEvent.click(reportLink)).toBe(false);
		await waitFor(() => expect(router.state.location.pathname).toBe("/research/backtests/bt-003"));
		expect(router.state.location.search).toEqual(
			historical
				? { tab: "overview" }
				: {
						...session,
						tab: "overview",
						...(mode === "automatic"
							? { comparison: "automatic" }
							: {
									runs: "bt-001,bt-002,bt-003",
									baseline: "bt-002",
									variant: "bt-001",
								}),
						from: "2026-01-02",
						to: "2026-01-07",
						pinnedDate: "2026-01-05",
					},
		);
		expect(useQueryClockStore.getState().mode).toBe(historical ? "historical" : "live");
	},
);
