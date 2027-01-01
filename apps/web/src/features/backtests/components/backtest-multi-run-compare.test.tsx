import { onlineManager, QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { HttpResponse, http } from "msw";
import { createElement, type ReactNode } from "react";
import { describe, expect, it, vi } from "vitest";
import { useQueryClockStore } from "@/features/shell";
import { RECENT_RESEARCH_STORAGE_KEY, readRecentResearchSnapshot } from "@/lib/recent-research";
import { server } from "@/test/setup-msw";
import { backtestKeys } from "../queries/backtest-queries";
import type { BacktestRun } from "../types";
import { BacktestMultiRunCompare } from "./backtest-multi-run-compare";

// jsdom 无法承载 fancy-canvas：barrel 级 stub 只替换 ChartCockpit（捕获喂养序列）；
// ChartLegend 重导出真实叶子模块（无 canvas 依赖，行为不重复实现）。
type CockpitStubProps = {
	series: { id: string; bars: unknown[]; color?: string }[];
	chartId: string;
	subPanes?: { id: string }[];
	identity?: { dataSourceName?: string };
};
const cockpitProps: CockpitStubProps[] = [];
vi.mock("@/components/chart", async () => {
	const { ChartLegend } = await import("@/components/chart/cockpit/chart-legend");
	return {
		ChartCockpit: (props: CockpitStubProps) => {
			cockpitProps.push(props);
			return createElement("div", {
				"data-testid": "chart-cockpit-stub",
				"data-chart-series-ids": props.series.map((spec) => spec.id).join(","),
			});
		},
		ChartLegend,
	};
});

function run(runId: string): BacktestRun {
	return {
		runId,
		strategyId: "seed_etf_industry_rotation",
		strategyVersion: "4",
		mode: "backtest",
		status: "completed",
		startedAt: "2026-08-28T09:00:00Z",
		completedAt: "2026-08-28T09:14:00Z",
		errorMessage: "",
		parentRunId: "",
		benchmarkReturn: null,
		progressPct: 100,
		currentStep: "completed",
		completedDays: 60,
		totalDays: 60,
	};
}

/** 同口径 report：两个 run 均已发布、期间一致（其余轴对称未记录）。 */
const reportDto = (runId: string) => ({
	run_id: runId,
	period: { start: "2026-01-05", end: "2026-03-31" },
	initial_cash: 1_000_000,
	final_nav: 1_120_000,
	rebalance_freq: "weekly",
	alpha_stats: {
		annualized_return: 18.2,
		annualized_volatility: 12.4,
		sharpe_ratio: 1.47,
		sortino_ratio: 2.1,
		max_drawdown: -12.5,
		max_drawdown_duration_days: 48,
		calmar_ratio: 1.46,
		total_turnover: 9.8,
		avg_turnover_per_rebalance: 0.4,
		total_fees: 5400,
		net_return_after_cost: 17.1,
		cost_drag: 1.1,
	},
	aggregated_trade_stats: null,
});

function createWrapper() {
	const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
	return function Wrapper({ children }: { children: ReactNode }) {
		return <QueryClientProvider client={client}>{children}</QueryClientProvider>;
	};
}

function navHandler(runId: string, rows: { trade_date: string; nav: number }[]) {
	return http.get(`/api/v1/backtests/runs/${runId}/nav`, () => HttpResponse.json({ data: rows }));
}

describe("BacktestMultiRunCompare", () => {
	it.each([true, false])(
		"gates both trade actions on the selected reports while NAV lags, fails and recovers (first day observed: %s)",
		async (observed) => {
			const days = [
				{ trade_date: "2026-06-11", nav: 100 },
				{ trade_date: "2026-06-12", nav: 101 },
			];
			const reads: string[] = [];
			let attempts = 0;
			let release = () => {};
			const pending = new Promise<void>((resolve) => {
				release = resolve;
			});
			server.use(
				navHandler("run-a", days),
				http.get("/api/v1/backtests/runs/run-c/nav", () => new HttpResponse(null, { status: 503 })),
				http.get("/api/v1/backtests/runs/run-b/nav", async () => {
					attempts++;
					if (attempts === 1 || attempts === 3) {
						await pending;
						return new HttpResponse(null, { status: 503 });
					}
					return HttpResponse.json({ data: observed ? days : days.slice(0, 1) });
				}),
				http.get("/api/v1/backtests/runs/:runId/report", ({ params }) =>
					HttpResponse.json({
						data: { ...reportDto(String(params["runId"])), period: { start: "2026-06-11", end: "2026-06-12" } },
					}),
				),
				http.get("/api/v1/backtests/runs/:runId/trades", ({ request, params }) => {
					reads.push(`${params["runId"]}/${new URL(request.url).searchParams.get("trade_date")}`);
					return HttpResponse.json({ data: [] });
				}),
			);
			const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
			render(
				<QueryClientProvider client={client}>
					<BacktestMultiRunCompare
						runs={[run("run-c"), run("run-a"), run("run-b")]}
						initialBaselineId="run-a"
						initialVariantId="run-b"
						initialPinnedDate="2026-06-11"
					/>
				</QueryClientProvider>,
			);
			const first = await screen.findByRole("button", { name: "核对首分歧日逐笔与费用" });
			const pinned = screen.getByTestId("toggle-pinned-day-trades");
			const date = screen.getByTestId("pinned-date-input");
			try {
				for (const action of [first, pinned]) {
					expect(action).toBeDisabled();
					expect(action).toHaveAccessibleDescription(/正在读取.*净值/);
					fireEvent.click(action);
				}
				expect(date).toHaveValue("2026-06-11");
			} finally {
				release();
			}
			await waitFor(() => expect(first).toHaveAccessibleDescription(/净值读取失败.*重试/));
			expect(pinned).toHaveAccessibleDescription(/净值读取失败.*重试/);
			expect(first).toBeDisabled();
			fireEvent.click(screen.getByRole("button", { name: "重试读取所选 run 证据" }));
			date.focus();
			await waitFor(() => expect(pinned).toBeEnabled());
			expect(attempts).toBe(2);
			expect(date).toHaveFocus();
			expect(date).toHaveValue("2026-06-11");
			expect(reads).toHaveLength(0);
			if (observed) {
				expect(first).toBeEnabled();
				fireEvent.click(first);
				expect(date).toHaveValue("2026-06-12");
			} else {
				expect(first).toBeDisabled();
				expect(first).toHaveAccessibleDescription(/2026-06-12.*缺少双方同日/);
				fireEvent.click(pinned);
			}
			expect(await screen.findByTestId("pinned-day-trades-panel")).toHaveFocus();
			const day = observed ? "2026-06-12" : "2026-06-11";
			await waitFor(() => expect(reads.sort()).toEqual([`run-a/${day}`, `run-b/${day}`]));
			await act(async () => client.invalidateQueries({ queryKey: backtestKeys.nav("run-b") }));
			await waitFor(() => expect(pinned).toHaveAccessibleDescription(/净值读取失败.*重试/));
			expect(screen.queryByTestId("pinned-day-trades-panel")).toBeNull();
			expect(screen.getByRole("button", { name: "重试读取所选 run 证据" })).toHaveFocus();
			fireEvent.click(screen.getByRole("button", { name: "重试读取所选 run 证据" }));
			date.focus();
			await waitFor(() => expect(pinned).toBeEnabled());
			expect(date).toHaveFocus();
			expect(date).toHaveValue(day);
			expect(screen.queryByTestId("pinned-day-trades-panel")).toBeNull();
			expect(reads).toHaveLength(2);
		},
	);
	it("opens the first divergent day's trades from the headline and restores the initiating focus", async () => {
		const days = [
			{ trade_date: "2026-06-11", nav: 100 },
			{ trade_date: "2026-06-12", nav: 101 },
		];
		const reads: string[] = [];
		server.use(
			navHandler("run-a", days),
			navHandler("run-b", days),
			http.get("/api/v1/backtests/runs/:runId/report", ({ params }) =>
				HttpResponse.json({
					data: { ...reportDto(String(params["runId"])), period: { start: "2026-06-11", end: "2026-06-12" } },
				}),
			),
			http.get("/api/v1/backtests/runs/:runId/trades", ({ request }) => {
				reads.push(new URL(request.url).searchParams.get("trade_date") ?? "");
				return HttpResponse.json({ data: [] });
			}),
		);
		render(<BacktestMultiRunCompare runs={[run("run-a"), run("run-b")]} />, { wrapper: createWrapper() });
		const trigger = await screen.findByRole("button", { name: "核对首分歧日逐笔与费用" });
		await waitFor(() => expect(trigger).toBeEnabled());
		expect(reads).toHaveLength(0);
		fireEvent.click(trigger);
		const result = await screen.findByTestId("pinned-day-trades-panel");
		expect(result).toHaveFocus();
		expect(result).toHaveTextContent("2026-06-12");
		await waitFor(() => expect(reads).toEqual(["2026-06-12", "2026-06-12"]));
		trigger.focus();
		fireEvent.click(trigger);
		expect(result).toHaveFocus();
		fireEvent.keyDown(result, { key: "Escape" });
		await waitFor(() => expect(trigger).toHaveFocus());
	});
	it("在各运行旁标出归档基准缺口或未配置状态", async () => {
		server.use(
			navHandler("run-a", [{ trade_date: "2026-01-05", nav: 100 }]),
			navHandler("run-b", [{ trade_date: "2026-01-05", nav: 100 }]),
			http.get("/api/v1/backtests/runs/:runId/report", ({ params }) =>
				HttpResponse.json({
					data: {
						...reportDto(String(params["runId"])),
						...(params["runId"] === "run-a"
							? {
									benchmark_status: "unavailable",
									benchmark_gap: {
										benchmark_instrument_id: 2000001,
										benchmark_code: "000300.SH",
										missing_dates: ["2026-01-05"],
										reason: "missing_benchmark_close",
									},
								}
							: { benchmark_status: "not_configured" }),
					},
				}),
			),
		);
		render(<BacktestMultiRunCompare runs={[run("run-a"), run("run-b")]} />, { wrapper: createWrapper() });
		await expect(
			screen.findByText(/基准 000300\.SH.*2026-01-05.*基准收益、年化 Alpha、Beta、跟踪误差和信息比率不可用/),
		).resolves.toBeInTheDocument();
		await expect(screen.findByText("未配置基准")).resolves.toBeInTheDocument();
	});

	it("withholds the interval and point spread when the server rejects look-alike NAVs", async () => {
		server.use(
			navHandler("run-a", [
				{ trade_date: "2026-01-05", nav: 100 },
				{ trade_date: "2026-01-07", nav: 100 },
			]),
			navHandler("run-b", [
				{ trade_date: "2026-01-05", nav: 100 },
				{ trade_date: "2026-01-07", nav: 101 },
			]),
			http.get("/api/v1/backtests/runs/:runId/report", ({ params }) =>
				HttpResponse.json({ data: reportDto(String(params["runId"])) }),
			),
			http.get("/api/v1/backtests/compare-divergence", () =>
				HttpResponse.json({
					data: {
						baseline_run_id: "run-a",
						variant_run_id: "run-b",
						analysis: {
							comparison_status: "incomparable_no_overlap",
							summary_sentence: "交易日缺失",
							common_date_count: 2,
							first_divergence_date: null,
							same_day_return_diff_pp: null,
							is_coincident: false,
							post_5d_window_dates: [],
							post_window_observed_days: 0,
							post_5d_cumulative_diff_pp: null,
							missing_trading_days: ["2026-01-06"],
							notes: ["缺 01-06"],
							remarks: [],
							post_5d_impact_contributors: [],
							cost_breakdown: null,
							explanation: "缺 01-06",
						},
					},
				}),
			),
		);
		cockpitProps.length = 0;
		render(<BacktestMultiRunCompare runs={[run("run-a"), run("run-b")]} />, { wrapper: createWrapper() });
		await screen.findByTestId("chart-cockpit-stub");
		await waitFor(() => expect(screen.getByTestId("compare-interval-diff-pp")).toHaveTextContent("不可比较"));
		expect(cockpitProps.at(-1)?.subPanes?.map((p) => p.id)).not.toContain("nav-point-spread");
		expect(cockpitProps.at(-1)?.identity?.dataSourceName).toContain("不可比较");
		expect(screen.getByTestId("full-period-decision")).toHaveTextContent("run-b − run-a · 全期不可比较");
		expect(cockpitProps.at(-1)?.identity?.dataSourceName).not.toContain("一致");
	});
	it.each([
		[404, true],
		[503, true],
		[404, false],
		[503, false],
	] as const)(
		"withdraws a cached comparison when the report re-read returns %i (catalog %s)",
		async (status, catalog) => {
			const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
			const days = [{ trade_date: "2026-01-05", nav: 100 }];
			let unavailable = false;
			server.use(
				...["run-a", "run-b", "run-c"].map((id) => navHandler(id, days)),
				http.get("/api/v1/backtests/runs/:runId/report", ({ params }) =>
					unavailable && params["runId"] === "run-b"
						? HttpResponse.json({ detail: "unavailable" }, { status })
						: HttpResponse.json({ data: reportDto(String(params["runId"])) }),
				),
			);
			render(
				<QueryClientProvider client={client}>
					<BacktestMultiRunCompare runs={[run("run-a"), run("run-b"), run("run-c")]} startWithFirstPair={catalog} />
				</QueryClientProvider>,
			);
			const variant = await screen.findByTestId("compare-variant-select");
			await waitFor(() => expect(variant).toHaveValue("run-b"));
			const report = { queryKey: backtestKeys.report("run-b") };
			unavailable = true;
			await client.invalidateQueries(report);
			const metrics = screen.getByTestId("multi-run-metrics").querySelector("[data-run-id='run-b']");
			await waitFor(() => expect(metrics).toHaveTextContent(status === 404 ? "未发布" : "读取失败"));
			expect(variant).toHaveValue("");
			expect(screen.queryByTestId("full-period-decision")).not.toBeInTheDocument();
			for (const name of ["导出对比 CSV", "导出 Markdown"]) expect(screen.getByRole("button", { name })).toBeDisabled();
			unavailable = false;
			await client.invalidateQueries(report);
			await waitFor(() => expect(variant).toHaveValue("run-b"));
		},
	);

	it.each(["offline", "unmount"])("keeps NAV missing until a report retry really completes (%s)", async (mode) => {
		const client = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: 60_000 } } });
		const key = backtestKeys.nav("run-b");
		const reportKey = backtestKeys.report("run-b");
		let release = () => {};
		const hold = new Promise<void>((resolve) => {
			release = resolve;
		});
		let attempts = 0;
		let navReads = 0;
		server.use(
			http.get("/api/v1/backtests/runs/:id/report", async ({ params }) => {
				const id = String(params["id"]);
				if (id === "run-b" && ++attempts > 1) {
					await hold;
					return HttpResponse.json({}, { status: 503 });
				}
				return HttpResponse.json({ data: reportDto(id) });
			}),
			http.get("/api/v1/backtests/runs/:id/nav", async ({ params }) => {
				if (params["id"] === "run-b") {
					if (++navReads > 1) await hold;
					return HttpResponse.json({}, { status: 404 });
				}
				return HttpResponse.json({ data: [{ trade_date: "2026-01-05", nav: 100 }] });
			}),
		);
		const compare = (
			<QueryClientProvider client={client}>
				<BacktestMultiRunCompare runs={[run("run-a"), run("run-b")]} startWithFirstPair />
			</QueryClientProvider>
		);
		const view = render(compare);
		try {
			const retry = await screen.findByRole("button", { name: "重试核对报告与净值" });
			await waitFor(() => expect(client.getQueryState(reportKey)?.status).toBe("success"));
			if (mode === "offline") onlineManager.setOnline(false);
			fireEvent.click(retry);
			if (mode === "unmount") {
				await waitFor(() => expect(attempts).toBe(2));
				await act(async () => view.unmount());
				render(compare);
			} else {
				await waitFor(() => expect(client.getQueryState(reportKey)?.fetchStatus).toBe("paused"));
				expect(client.getQueryState(key)?.status).toBe("error");
				onlineManager.setOnline(true);
				await waitFor(() => expect(attempts).toBe(2));
			}
			expect(client.getQueryState(key)?.status).toBe("error");
			expect(screen.queryByTestId("full-period-decision")).toBeNull();
			for (const name of ["导出对比 CSV", "导出 Markdown"]) expect(screen.getByRole("button", { name })).toBeDisabled();
			release();
			if (mode === "offline")
				await waitFor(() => expect(client.getQueryState(reportKey)?.error).toMatchObject({ status: 503 }));
			expect(navReads).toBe(1);
		} finally {
			release();
			onlineManager.setOnline(true);
		}
	});
	it("keeps a cold required-report NAV 404 blocked across remount until the report is retried", async () => {
		const client = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: 60_000 } } });
		const reads: string[] = [];
		let releaseNav = () => {};
		const pendingNav = new Promise<void>((resolve) => {
			releaseNav = resolve;
		});
		let missing = true;
		server.use(
			http.get("/api/v1/backtests/runs/:id/report", ({ params }) => {
				const id = String(params["id"]);
				reads.push(`${id}/report`);
				return HttpResponse.json({ data: reportDto(id) });
			}),
			http.get("/api/v1/backtests/runs/:id/nav", async ({ request, params }) => {
				const id = String(params["id"]);
				reads.push(`${id}/nav`);
				if (missing && id === "run-b" && new URL(request.url).searchParams.get("require_report") === "true") {
					await pendingNav;
					return HttpResponse.json({ detail: "Report not found" }, { status: 404 });
				}
				return HttpResponse.json({ data: [{ trade_date: "2026-01-05", nav: 100 }] });
			}),
		);
		const comparison = (
			<QueryClientProvider client={client}>
				<BacktestMultiRunCompare runs={[run("run-a"), run("run-b")]} startWithFirstPair />
			</QueryClientProvider>
		);
		const view = render(comparison);
		await screen.findByTestId("full-period-decision");
		releaseNav();
		await screen.findByRole("button", { name: "重试核对报告与净值" });
		client.getQueryCache().onOnline();
		expect(client.getQueryState(backtestKeys.nav("run-b"))?.status).toBe("error");
		view.unmount();
		reads.length = 0;
		missing = false;
		render(comparison);
		expect(screen.queryByTestId("full-period-decision")).toBeNull();
		for (const name of ["导出对比 CSV", "导出 Markdown"]) expect(screen.getByRole("button", { name })).toBeDisabled();
		fireEvent.click(screen.getByRole("button", { name: "重试核对报告与净值" }));
		expect(await screen.findByTestId("full-period-decision")).toHaveTextContent("run-b − run-a");
		expect(reads).toEqual(["run-b/report", "run-b/nav"]);
		expect(screen.getByRole("button", { name: "导出对比 CSV" })).toBeEnabled();
	});

	it.each([true, false])(
		"withdraws the chosen pair on a required-report NAV 404 and retries only that run (catalog %s)",
		async (startWithFirstPair) => {
			const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
			const reads: string[] = [];
			let missing = false;
			let failed = false;
			const requestId = "eee073b1-b96c-4ef1-9b92-714abe5668dd";
			server.use(
				http.get("/api/v1/backtests/runs/:id/report", ({ params }) => {
					const id = String(params["id"]);
					reads.push(`${id}/report`);
					if (failed && id === "run-b")
						return HttpResponse.json({}, { status: 503, headers: { "X-Request-ID": requestId } });
					return HttpResponse.json({ data: reportDto(id) });
				}),
				http.get("/api/v1/backtests/runs/:id/nav", ({ request, params }) => {
					const id = String(params["id"]);
					reads.push(`${id}/nav`);
					if (missing && id === "run-b" && new URL(request.url).searchParams.get("require_report") === "true") {
						return HttpResponse.json({ detail: "Report not found" }, { status: 404 });
					}
					return HttpResponse.json({ data: [{ trade_date: "2026-01-05", nav: 100 }] });
				}),
			);
			const context = vi.fn();
			render(
				<QueryClientProvider client={client}>
					<BacktestMultiRunCompare
						runs={[run("run-a"), run("run-b"), run("run-c")]}
						startWithFirstPair={startWithFirstPair}
						onContextChange={context}
					/>
				</QueryClientProvider>,
			);
			const variant = await screen.findByTestId("compare-variant-select");
			await waitFor(() => expect(variant).toHaveValue("run-b"));
			await screen.findByTestId("full-period-decision");
			await screen.findByTestId("evidence-save-btn");
			missing = true;
			await client.invalidateQueries({ queryKey: backtestKeys.nav("run-b") });
			await waitFor(() => expect(variant).toHaveValue(""));
			expect(screen.queryByTestId("full-period-decision")).toBeNull();
			expect(screen.queryByTestId("evidence-save-btn")).toBeNull();
			expect(context).toHaveBeenLastCalledWith(expect.objectContaining({ selectionBlocked: true }));
			const table = screen.getByTestId("multi-run-metrics");
			expect(table.querySelector("[data-run-id='run-b']")).toHaveTextContent("未发布");
			expect(table.querySelector("[data-run-id='run-a']")).toHaveTextContent("18.20%");
			for (const name of ["导出对比 CSV", "导出 Markdown"]) expect(screen.getByRole("button", { name })).toBeDisabled();
			missing = false;
			failed = true;
			reads.length = 0;
			fireEvent.click(screen.getByRole("button", { name: "重试核对报告与净值" }));
			await waitFor(() => expect(table.querySelector("[data-run-id='run-b']")).toHaveTextContent("读取失败"));
			const reason = screen.getByRole("button", { name: "重试核对报告与净值" }).parentElement;
			expect(reason).not.toHaveTextContent("报告缺失");
			expect(reason).toHaveTextContent("报告读取失败");
			expect(reason).toHaveTextContent(requestId);
			expect(screen.queryByTestId("full-period-decision")).toBeNull();
			expect(reads).toEqual(["run-b/report"]);
			failed = false;
			reads.length = 0;
			fireEvent.click(screen.getByRole("button", { name: "重试核对报告与净值" }));
			await waitFor(() => expect(variant).toHaveValue("run-b"));
			expect(reads.sort()).toEqual(["run-b/nav", "run-b/report"]);
			expect(document.body).not.toHaveTextContent(requestId);
			expect(await screen.findByTestId("full-period-decision")).toHaveTextContent("run-b − run-a");
		},
	);

	it.each([404, 500])("never substitutes v2.1 when the requested v3.3 fails with %i", async (status) => {
		const days = [
			{ trade_date: "2026-01-05", nav: 100 },
			{ trade_date: "2026-01-06", nav: 110 },
		];
		const pairs: string[] = [];
		server.use(
			...["v3.3", "v3.4", "v2.1"].map((id) => navHandler(id, days)),
			http.get("/api/v1/backtests/runs/:runId/report", ({ params }) =>
				params["runId"] === "v3.3"
					? HttpResponse.json({ detail: "unavailable" }, { status })
					: HttpResponse.json({ data: reportDto(String(params["runId"])) }),
			),
			http.get("/api/v1/backtests/compare-divergence", ({ request }) => {
				pairs.push(request.url);
				return HttpResponse.json({ detail: "unexpected pair" }, { status: 500 });
			}),
		);
		render(
			<BacktestMultiRunCompare
				runs={[run("v3.3"), run("v3.4"), run("v2.1")]}
				initialPinnedDate="2026-01-05"
				initialBaselineId="v3.3"
				initialVariantId="v3.4"
			/>,
			{ wrapper: createWrapper() },
		);
		await waitFor(() => expect(screen.getByTestId("compare-variant-select")).toHaveValue("v3.4"));
		expect(screen.getByTestId("compare-baseline-select")).toHaveValue("");
		expect(screen.getByRole("button", { name: "导出 Markdown" })).toBeDisabled();
		expect(screen.getByText(/指定对照.*v3.3.*v3.4/)).toBeInTheDocument();
		fireEvent.click(screen.getByRole("button", { name: "重选基线" }));
		expect(screen.getByTestId("compare-baseline-select")).toHaveFocus();
		expect(screen.getByTestId("compare-baseline-select")).toHaveValue("");
		expect(screen.getByTestId("toggle-pinned-day-trades")).toBeDisabled();
		expect(pairs).toEqual([]);
	});
	it("keeps the exact pair while the pinned report is pending, then reads only the requested runs", async () => {
		let release: () => void = () => {};
		const received = new Promise<void>((resolve) => {
			release = resolve;
		});
		const days = [
			{ trade_date: "2026-01-05", nav: 100 },
			{ trade_date: "2026-01-06", nav: 110 },
		];
		server.use(
			...["v3.3", "v3.4", "v2.1"].map((id) => navHandler(id, days)),
			http.get("/api/v1/backtests/runs/:runId/report", async ({ params }) => {
				const id = String(params["runId"]);
				if (id === "v3.3") await received;
				return HttpResponse.json({ data: reportDto(id) });
			}),
		);
		render(
			<BacktestMultiRunCompare
				runs={[run("v3.3"), run("v3.4"), run("v2.1")]}
				initialBaselineId="v3.3"
				initialVariantId="v3.4"
			/>,
			{ wrapper: createWrapper() },
		);
		try {
			await waitFor(() => expect(screen.getByTestId("compare-variant-select")).toHaveValue("v3.4"));
			expect(screen.getByTestId("compare-baseline-select")).toHaveValue("");
			expect(screen.queryByTestId("evidence-save-btn")).not.toBeInTheDocument();
		} finally {
			release();
		}
		await waitFor(() => expect(screen.getByTestId("compare-baseline-select")).toHaveValue("v3.3"));
		expect(screen.getByTestId("compare-variant-select")).toHaveValue("v3.4");
		expect(await screen.findByTestId("divergence-reading")).toBeInTheDocument();
	});

	it("同名策略换向后，今日续研保留基线、变体修订和固定日", async () => {
		const days = [
			{ trade_date: "2026-01-05", nav: 100 },
			{ trade_date: "2026-01-06", nav: 110 },
		];
		server.use(
			navHandler("run-a", days),
			navHandler("run-b", days),
			http.get("/api/v1/backtests/runs/:runId/report", ({ params }) =>
				HttpResponse.json({ data: reportDto(String(params["runId"])) }),
			),
		);
		const runs = [
			{ ...run("run-a"), strategyId: "alpha", strategyVersion: "33" },
			{ ...run("run-b"), strategyId: "alpha", strategyVersion: "34" },
		];
		const view = render(<BacktestMultiRunCompare runs={runs} initialPinnedDate="2026-01-05" />, {
			wrapper: createWrapper(),
		});
		try {
			await waitFor(() =>
				expect(readRecentResearchSnapshot()).toMatchObject({
					title: "基线 alpha@33 → 变体 alpha@34",
					baselineLabel: "run-a",
					variantLabel: "run-b",
				}),
			);
			expect(screen.getByRole("option", { name: "run-a · alpha@33" })).toBeInTheDocument();
			const baseline = screen.getByTestId("compare-baseline-select");
			expect(fireEvent.keyDown(baseline, { key: "ArrowDown", altKey: true })).toBe(true);
			expect(baseline).toHaveValue("run-a");
			expect(fireEvent.keyDown(baseline, { key: "ArrowDown" })).toBe(false);
			await waitFor(() => expect(cockpitProps.at(-1)?.identity?.dataSourceName).toContain("变体 run-a − 基线 run-b"));
			expect(cockpitProps.at(-1)?.identity?.dataSourceName).toContain("run-a#1 · run-b#2");
			await waitFor(() =>
				expect(readRecentResearchSnapshot()).toMatchObject({
					title: "基线 alpha@34 → 变体 alpha@33",
					baselineLabel: "run-b",
					variantLabel: "run-a",
					pinnedDate: "2026-01-05",
				}),
			);
		} finally {
			view.unmount();
			window.localStorage.removeItem(RECENT_RESEARCH_STORAGE_KEY);
		}
	});

	it("an independent historical drawer preserves the live Today comparison", async () => {
		const days = [
			{ trade_date: "2026-01-05", nav: 100 },
			{ trade_date: "2026-01-06", nav: 110 },
		];
		server.use(
			navHandler("run-a", days),
			navHandler("run-b", days),
			http.get("/api/v1/backtests/runs/:runId/report", ({ params }) =>
				HttpResponse.json({ data: reportDto(String(params["runId"])) }),
			),
		);
		const clock = useQueryClockStore.getState();
		clock.setLiveBoundary("2026-10-15", "POST_CLOSE");
		clock.enterHistorical("2026-09-18", "POST_CLOSE");
		window.localStorage.setItem(RECENT_RESEARCH_STORAGE_KEY, "primary");
		const view = render(<BacktestMultiRunCompare runs={[run("run-a"), run("run-b")]} />, { wrapper: createWrapper() });
		try {
			await waitFor(() =>
				expect(screen.getByTestId("chart-cockpit-stub")).toHaveAttribute("data-chart-series-ids", "run-a,run-b"),
			);
			expect(window.localStorage.getItem(RECENT_RESEARCH_STORAGE_KEY)).toBe("primary");
		} finally {
			view.unmount();
			clock.reset();
			window.localStorage.removeItem(RECENT_RESEARCH_STORAGE_KEY);
		}
	});
	it("overlays normalized navs of caliber-compatible runs with caliber verification", async () => {
		server.use(
			navHandler("run-a", [
				{ trade_date: "2026-01-05", nav: 1_000_000 },
				{ trade_date: "2026-01-06", nav: 1_100_000 },
			]),
			navHandler("run-b", [
				{ trade_date: "2026-01-05", nav: 500_000 },
				{ trade_date: "2026-01-06", nav: 440_000 },
			]),
			http.get("/api/v1/backtests/runs/:runId/report", ({ params }) =>
				HttpResponse.json({ data: reportDto(String(params["runId"])) }),
			),
		);
		cockpitProps.length = 0;
		render(<BacktestMultiRunCompare runs={[run("run-a"), run("run-b")]} />, { wrapper: createWrapper() });

		// 同口径（期间一致、其余轴对称未记录）的两个 run 并入同一叠加
		await waitFor(() => {
			const last = cockpitProps.at(-1);
			expect(last?.series.map((spec) => spec.id)).toEqual(["run-a", "run-b"]);
			expect(last?.series[0]?.bars.map((bar) => (bar as { close: number }).close)).toEqual([100, 110]);
			expect(last?.series[1]?.bars.map((bar) => (bar as { close: number }).close)).toEqual([100, 88]);
		});
		// 图例按选中序占用 run 色板
		const legend = screen.getByTestId("multi-run-legend");
		expect(legend.querySelector("[data-legend-id='run-a']")).toHaveAttribute("data-legend-visible", "true");
		// PNG/CSV 导出身份内嵌有序 run ids + 色槽位 + 口径结论：导出物可独立归因
		expect(cockpitProps.at(-1)).toMatchObject({
			identity: { dataSourceName: expect.stringContaining("run-a#1 · run-b#2") },
		});
		expect(cockpitProps.at(-1)?.identity?.dataSourceName).toContain("严格历史可得性未认证");
		expect(cockpitProps.at(-1)?.identity?.dataSourceName).toMatch(/口径核对：(配对待核|已记录轴相同)/);
		// 口径核对表：六轴 + 结论，两个 run 均并入
		const caliber = await screen.findByTestId("multi-run-caliber");
		expect(caliber.querySelector("tr[data-run-id='run-a']")).toHaveTextContent("并入叠加");
		expect(caliber.querySelector("tr[data-run-id='run-b']")).toHaveTextContent("并入叠加");
		expect(caliber.querySelectorAll("th").length).toBe(9);
		expect(caliber.querySelectorAll("th")[1]).toHaveTextContent("结论");
		expect(caliber).toHaveTextContent("窗口证据");
		// 对称未记录轴如实披露为未核对
		expect(screen.getByTestId("multi-run-caliber-disclosure")).toHaveTextContent(/未核对轴/);

		// 指标差异表：真实指标按 run 原值（表不归一化、不排名）
		const table = screen.getByTestId("multi-run-metrics");
		expect(table.querySelector("[data-run-id='run-a']")).toHaveTextContent("18.20%");
		expect(table.querySelector("[data-run-id='run-a']")).toHaveTextContent("-12.50%");
	});

	it("drops a series from the cockpit when its legend chip is toggled off", async () => {
		server.use(
			navHandler("run-a", [
				{ trade_date: "2026-01-05", nav: 1_000_000 },
				{ trade_date: "2026-01-06", nav: 1_050_000 },
			]),
			navHandler("run-b", [
				{ trade_date: "2026-01-05", nav: 1_000_000 },
				{ trade_date: "2026-01-06", nav: 980_000 },
			]),
			http.get("/api/v1/backtests/runs/:runId/report", ({ params }) =>
				HttpResponse.json({ data: reportDto(String(params["runId"])) }),
			),
		);
		cockpitProps.length = 0;
		render(<BacktestMultiRunCompare runs={[run("run-a"), run("run-b")]} />, { wrapper: createWrapper() });
		await waitFor(() => {
			expect(cockpitProps.at(-1)?.series.map((spec) => spec.id)).toEqual(["run-a", "run-b"]);
		});
		const legend = screen.getByTestId("multi-run-legend");
		expect(legend.querySelector("[data-legend-id='run-a']")).toHaveAttribute("data-legend-visible", "true");
		expect(legend.querySelector("[data-legend-id='run-a']")).toHaveTextContent(/○.*v4.*run-a/);
		fireEvent.click(within(legend).getByText(/run-a/));
		await waitFor(() => {
			expect(legend.querySelector("[data-legend-id='run-a']")).toHaveAttribute("data-legend-visible", "false");
		});
		await waitFor(() => {
			expect(cockpitProps.at(-1)?.series.map((spec) => spec.id)).toEqual(["run-b"]);
		});
		// 色板索引绑定勾选序：隐藏首个 run 后，第二个 run 仍保持 --chart-run-2，不重排
		expect(cockpitProps.at(-1)?.series[0]?.color).toBe("var(--chart-run-2)");
		// 导出身份跟随可见序列并保留原色槽位：隐藏 run-a 后 run-b 仍是 #2（不重编号）
		expect(cockpitProps.at(-1)?.identity?.dataSourceName).toContain("run-b#2");
		expect(cockpitProps.at(-1)?.identity?.dataSourceName).not.toContain("run-a#");
		// 差异表不受图例显隐影响，仍呈现全部选中 run
		expect(screen.getByTestId("multi-run-metrics").querySelectorAll("[data-run-id]")).toHaveLength(2);
	});

	it("separates a run whose recorded caliber differs instead of merging it", async () => {
		server.use(
			navHandler("run-a", [{ trade_date: "2026-01-05", nav: 1_000_000 }]),
			navHandler("run-b", [{ trade_date: "2026-01-05", nav: 1_000_000 }]),
			http.get("/api/v1/backtests/runs/run-a/report", () => HttpResponse.json({ data: reportDto("run-a") })),
			http.get("/api/v1/backtests/runs/run-b/report", () =>
				HttpResponse.json({
					data: { ...reportDto("run-b"), period: { start: "2025-01-05", end: "2025-03-31" } },
				}),
			),
		);
		cockpitProps.length = 0;
		render(<BacktestMultiRunCompare runs={[run("run-a"), run("run-b")]} />, { wrapper: createWrapper() });

		// 只剩一个可并入 run 时不构成对比：保留单侧留存曲线 + 补回按钮，结构化解释替代双序列叠加
		const single = await screen.findByTestId("multi-run-caliber-single");
		expect(single).toHaveTextContent("可并入同一叠加的 run 只有一个");
		expect(within(single).getByTestId("compare-recover-run-btn")).toHaveTextContent("补回");
		fireEvent.click(within(single).getByTestId("compare-recover-run-btn"));
		expect(within(single).getByTestId("chart-cockpit-stub")).toHaveAttribute("data-chart-series-ids", "run-a");
		const caliber = screen.getByTestId("multi-run-caliber");
		const rowB = caliber.querySelector("tr[data-run-id='run-b']");
		expect(rowB?.getAttribute("data-caliber-conclusion")).toContain("未并入");
		expect(rowB?.textContent).toContain("时间样本不同");
		expect(rowB?.textContent).toContain("2026-01-05 → 2026-03-31");
		expect(rowB?.textContent).toContain("2025-01-05 → 2025-03-31");
		// 指标表仍按原值呈现两个 run（分开解释不等于抹掉事实）
		expect(screen.getByTestId("multi-run-metrics").querySelectorAll("[data-run-id]")).toHaveLength(2);
	});

	it("renders a structured empty state when every selected run has no persisted NAV", async () => {
		server.use(
			http.get("/api/v1/backtests/runs/:runId/nav", () => HttpResponse.json({ data: [] })),
			http.get("/api/v1/backtests/runs/:runId/report", ({ params }) =>
				HttpResponse.json({ data: reportDto(String(params["runId"])) }),
			),
		);
		cockpitProps.length = 0;
		render(<BacktestMultiRunCompare runs={[run("run-a"), run("run-b")]} />, { wrapper: createWrapper() });

		const empty = await screen.findByText("所选回测均无净值序列。");
		expect(empty.closest("[data-state='nav-empty']")).toBeInTheDocument();
		// 空态替代空白画布：cockpit 不挂载，图例位保留
		expect(screen.queryByTestId("chart-cockpit-stub")).not.toBeInTheDocument();
		expect(screen.getByTestId("multi-run-legend").querySelectorAll("button")).toHaveLength(2);
		// 差异表仍呈现（指标按 report 真实发布）
		expect(screen.getByTestId("multi-run-metrics").querySelectorAll("[data-run-id]")).toHaveLength(2);
	});

	it("explains instead of overlaying when no run has a published report to verify caliber", async () => {
		server.use(
			navHandler("run-a", [{ trade_date: "2026-01-05", nav: 1_000_000 }]),
			navHandler("run-b", [{ trade_date: "2026-01-05", nav: 1_000_000 }]),
			http.get("/api/v1/backtests/runs/:runId/report", () =>
				HttpResponse.json({ detail: "report not found", error_code: "BACKTEST_REPORT_NOT_FOUND" }, { status: 404 }),
			),
		);
		cockpitProps.length = 0;
		render(<BacktestMultiRunCompare runs={[run("run-a"), run("run-b")]} />, { wrapper: createWrapper() });

		const empty = await screen.findByTestId("multi-run-caliber-empty");
		expect(empty).toHaveTextContent(/没有已发布 report 的 run/);
		expect(screen.queryByTestId("chart-cockpit-stub")).not.toBeInTheDocument();
		expect(screen.queryByTestId("multi-run-legend")).not.toBeInTheDocument();
		// 口径表逐行说明原因；指标表保持诚实标注（404 落定后是「未发布」）
		const caliber = screen.getByTestId("multi-run-caliber");
		await waitFor(() => expect(caliber.querySelectorAll("tr[data-caliber-conclusion]")).toHaveLength(2));
		await waitFor(() =>
			expect(screen.getByTestId("multi-run-metrics").querySelector("[data-run-id='run-a']")).toHaveTextContent(
				"未发布",
			),
		);
	});

	it("distinguishes visible-only emptiness from an all-selected-empty selection", async () => {
		server.use(
			navHandler("run-a", [{ trade_date: "2026-01-05", nav: 1_000_000 }]),
			navHandler("run-b", []),
			http.get("/api/v1/backtests/runs/:runId/report", ({ params }) =>
				HttpResponse.json({ data: reportDto(String(params["runId"])) }),
			),
		);
		render(<BacktestMultiRunCompare runs={[run("run-a"), run("run-b")]} />, { wrapper: createWrapper() });
		await waitFor(() => {
			expect(screen.getByTestId("chart-cockpit-stub")).toBeInTheDocument();
		});
		fireEvent.click(within(screen.getByTestId("multi-run-legend")).getByText(/run-a/));
		await screen.findByText("当前可见回测均无净值序列；隐藏的回测中仍有数据，点击图例恢复。");
		expect(screen.queryByTestId("chart-cockpit-stub")).not.toBeInTheDocument();
	});

	it("surfaces non-404 fetch failures with a retry instead of collapsing them to absent evidence", async () => {
		let navBFailing = true;
		const reads: string[] = [];
		server.use(
			navHandler("run-a", [{ trade_date: "2026-01-05", nav: 1_000_000 }]),
			http.get("/api/v1/backtests/runs/run-b/nav", () => {
				reads.push("run-b");
				return navBFailing
					? HttpResponse.json({ detail: "boom", error_code: "NAV_503" }, { status: 503 })
					: HttpResponse.json({ data: [{ trade_date: "2026-01-05", nav: 900_000 }] });
			}),
			http.get("/api/v1/backtests/runs/run-c/nav", () => {
				reads.push("run-c");
				return new HttpResponse(null, { status: 503 });
			}),
			http.get("/api/v1/backtests/runs/run-c/report", () => new HttpResponse(null, { status: 404 })),
			http.get("/api/v1/backtests/runs/:runId/report", ({ params }) =>
				HttpResponse.json({ data: reportDto(String(params["runId"])) }),
			),
		);
		cockpitProps.length = 0;
		render(<BacktestMultiRunCompare runs={[run("run-a"), run("run-b"), run("run-c")]} startWithFirstPair />, {
			wrapper: createWrapper(),
		});

		const alert = await screen.findByRole("alert");
		expect(await screen.findByTestId("full-period-decision")).toHaveTextContent("run-b − run-a");
		expect(alert).toHaveAttribute("data-state", "fetch-error");
		expect(alert).toHaveTextContent(/净值.*读取失败/u);
		expect(screen.getByTestId("compare-recover-run-btn")).toHaveTextContent("补回");
		expect(screen.getByTestId("chart-cockpit-stub")).toHaveAttribute("data-chart-series-ids", "run-a");

		fireEvent.click(screen.getByTestId("compare-recover-run-btn"));
		navBFailing = false;
		reads.length = 0;
		fireEvent.click(screen.getByRole("button", { name: "重试读取所选 run 证据" }));
		await waitFor(() => {
			expect(screen.queryByRole("alert")).not.toBeInTheDocument();
		});
		await waitFor(() => {
			expect(cockpitProps.at(-1)?.series.map((spec) => spec.id)).toEqual(["run-a", "run-b"]);
		});
		expect(reads).toEqual(["run-b"]);
	});

	it("keeps surfacing a report failure even when the same run's nav is a 404 business state", async () => {
		server.use(
			navHandler("run-a", [{ trade_date: "2026-01-05", nav: 1_000_000 }]),
			http.get("/api/v1/backtests/runs/run-b/nav", () =>
				HttpResponse.json({ detail: "nav not found", error_code: "BACKTEST_NAV_NOT_FOUND" }, { status: 404 }),
			),
			http.get("/api/v1/backtests/runs/run-a/report", () =>
				HttpResponse.json({ detail: "report not found", error_code: "BACKTEST_REPORT_NOT_FOUND" }, { status: 404 }),
			),
			http.get("/api/v1/backtests/runs/run-b/report", () =>
				HttpResponse.json({ detail: "boom", error_code: "REPORT_500" }, { status: 500 }),
			),
		);
		render(<BacktestMultiRunCompare runs={[run("run-a"), run("run-b")]} />, { wrapper: createWrapper() });

		// 两个 run 的 report 都不可用（404 业务态 + 5xx 失败）：不产生叠加图，
		// 但 5xx 仍按获取失败显式暴露并可重试
		const empty = await screen.findByTestId("multi-run-caliber-empty");
		expect(empty).toBeInTheDocument();
		const alert = await screen.findByRole("alert");
		expect(alert).toHaveAttribute("data-state", "report-fetch-error");
		expect(alert).toHaveTextContent(/report 证据读取失败/u);
		expect(alert.querySelector("button")).toHaveTextContent("重试读取 report 证据");
	});

	it("does not let an excluded run's nav failure block the comparable members' overlay", async () => {
		// run-b 被 口径排除（report 未发布）且其 nav 读取 5xx：
		// navLoading/navFetchError 只看可并入成员——排除项的证据失败不得连坐整图
		server.use(
			navHandler("run-a", [{ trade_date: "2026-01-05", nav: 1_000_000 }]),
			http.get("/api/v1/backtests/runs/run-b/nav", () =>
				HttpResponse.json({ detail: "boom", error_code: "NAV_500" }, { status: 500 }),
			),
			navHandler("run-c", [{ trade_date: "2026-01-05", nav: 900_000 }]),
			http.get("/api/v1/backtests/runs/run-a/report", () => HttpResponse.json({ data: reportDto("run-a") })),
			http.get("/api/v1/backtests/runs/run-b/report", () =>
				HttpResponse.json({ detail: "report not found", error_code: "BACKTEST_REPORT_NOT_FOUND" }, { status: 404 }),
			),
			http.get("/api/v1/backtests/runs/run-c/report", () => HttpResponse.json({ data: reportDto("run-c") })),
		);
		cockpitProps.length = 0;
		render(<BacktestMultiRunCompare runs={[run("run-a"), run("run-b"), run("run-c")]} />, {
			wrapper: createWrapper(),
		});

		await waitFor(() => {
			expect(cockpitProps.at(-1)?.series.map((spec) => spec.id)).toEqual(["run-a", "run-c"]);
		});
		// 排除项的 nav 失败不产生 fetch-error（其 report 未发布已在口径表分开解释）
		await waitFor(() => {
			expect(screen.queryByRole("alert")).not.toBeInTheDocument();
		});
		const caliber = screen.getByTestId("multi-run-caliber");
		expect(caliber.querySelector("tr[data-run-id='run-b']")?.getAttribute("data-caliber-conclusion")).toContain(
			"未并入",
		);
	});

	it("excludes vanished runs from the hidden-series guard", async () => {
		server.use(
			http.get("/api/v1/backtests/runs/:runId/nav", () =>
				HttpResponse.json({ data: [{ trade_date: "2026-01-05", nav: 1_000_000 }] }),
			),
			http.get("/api/v1/backtests/runs/:runId/report", ({ params }) =>
				HttpResponse.json({ data: reportDto(String(params["runId"])) }),
			),
		);
		const view = render(<BacktestMultiRunCompare runs={[run("run-a"), run("run-b"), run("run-c")]} />, {
			wrapper: createWrapper(),
		});
		await waitFor(() => {
			expect(screen.getByTestId("multi-run-legend")).toBeInTheDocument();
		});
		// 隐藏 run-a 后目录刷新令其消失：隐藏 id 不占守卫位，仍可隐藏 run-b（run-c 保留）
		fireEvent.click(within(screen.getByTestId("multi-run-legend")).getByText(/run-a/));
		view.rerender(<BacktestMultiRunCompare runs={[run("run-b"), run("run-c")]} />);
		fireEvent.click(within(screen.getByTestId("multi-run-legend")).getByText(/run-b/));
		await waitFor(() => {
			expect(screen.getByTestId("multi-run-legend").querySelector("[data-legend-id='run-b']")).toHaveAttribute(
				"data-legend-visible",
				"false",
			);
		});
	});

	it("exports the comparison as CSV with the exact displayed strings and caliber verdicts", async () => {
		let releaseReport = () => {};
		const reportReady = new Promise<void>((resolve) => {
			releaseReport = resolve;
		});
		const createObjectURL = vi.fn<(blob: Blob) => string>(() => "blob:compare");
		const revokeObjectURL = vi.fn();
		vi.stubGlobal("URL", Object.assign(class extends URL {}, { createObjectURL, revokeObjectURL }));
		const anchorClick = vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {});
		try {
			server.use(
				navHandler("run-a", [{ trade_date: "2026-01-05", nav: 1_000_000 }]),
				navHandler("run-b", [{ trade_date: "2026-01-05", nav: 900_000 }]),
				http.get("/api/v1/backtests/runs/run-a/report", () =>
					HttpResponse.json({
						data: { ...reportDto("run-a"), alpha_stats: { ...reportDto("run-a").alpha_stats, total_fees: 29.382 } },
					}),
				),
				http.get("/api/v1/backtests/runs/run-b/report", async () => {
					await reportReady;
					return HttpResponse.json({
						data: { ...reportDto("run-b"), alpha_stats: null, period: { start: "2025-01-05", end: "2025-03-31" } },
					});
				}),
			);
			render(<BacktestMultiRunCompare initialPinnedDate="2026-01-05" runs={[run("run-a"), run("run-b")]} />, {
				wrapper: createWrapper(),
			});
			const exportButton = screen.getByRole("button", { name: "导出对比 CSV" });
			const window = within(screen.getByRole("region", { name: "共同区间收益" }));
			fireEvent.change(window.getByLabelText("开始"), { target: { value: "2026-01-05" } });
			fireEvent.change(window.getByLabelText("结束"), { target: { value: "2026-01-06" } });
			expect(window.getByRole("status")).toHaveTextContent("正在核对共同区间");
			expect(exportButton).toBeDisabled();
			releaseReport();
			// 等 report 落定（结论不再是「读取中」）再导出：导出值与最终展示一致
			const caliber = await screen.findByTestId("multi-run-caliber");
			await waitFor(() =>
				expect(caliber.querySelector("tr[data-run-id='run-a']")?.getAttribute("data-caliber-conclusion")).toBe(
					"并入叠加",
				),
			);
			await waitFor(() => expect(exportButton).toBeEnabled());
			fireEvent.click(exportButton);
			expect(createObjectURL).toHaveBeenCalledOnce();
			const blob = createObjectURL.mock.calls[0]?.[0];
			if (!blob) throw new Error("comparison export did not produce a Blob");
			const csv = await blob.text();
			expect(csv).toContain("# comparison=run-a,run-b");
			expect(csv).toContain("# pinned_date=2026-01-05");
			expect(csv).toContain("report_total_fees");
			expect(csv.split("\r\n").find((line) => line.startsWith("run-a,"))).toMatch(/,29\.382$/);
			expect(csv.split("\r\n").find((line) => line.startsWith("run-b,"))).toMatch(/,$/);
			// 指标列与差异表展示串同值（含千分位引号转义）
			expect(csv).toContain('"1,000,000"');
			expect(csv).toContain("18.20%");
			// 口径结论与表格结论同文
			expect(csv).toContain("并入叠加");
			expect(csv).toContain("未并入叠加：时间样本不同");
			const windowStatus = window.getByRole("status").textContent;
			expect(windowStatus).toContain("2026-01-05 至 2026-01-06");
			expect(windowStatus).toContain("缺少所有运行共同的连续净值证据");
			expect(csv).toContain(`# shared_window_unavailable=${windowStatus}`);
			const anchor = anchorClick.mock.instances.at(-1) as HTMLAnchorElement | undefined;
			expect(anchor?.download).toBe("backtest-compare.csv");
			fireEvent.click(screen.getByRole("button", { name: "导出 Markdown" }));
			const note = createObjectURL.mock.calls[1]?.[0];
			if (!note) throw new Error("comparison export did not produce Markdown");
			expect(await note.text()).toContain(`共同区间未核实 · ${windowStatus}`);
		} finally {
			releaseReport();
			anchorClick.mockRestore();
			vi.unstubAllGlobals();
		}
	});

	it("leads comparison header with baseline/variant names, first divergence date, raw fee delta, and unexplained_return_diff_pp", async () => {
		const cost = { commission: 0, stamp_duty: 0, transfer_fee: 0, slippage: 0, total_cost: 0 };
		server.use(
			navHandler("run-a", [
				{ trade_date: "2026-01-05", nav: 100 },
				{ trade_date: "2026-01-06", nav: 101 },
			]),
			navHandler("run-b", [
				{ trade_date: "2026-01-05", nav: 100 },
				{ trade_date: "2026-01-06", nav: 102 },
			]),
			http.get("/api/v1/backtests/runs/:runId/report", ({ params }) =>
				HttpResponse.json({ data: reportDto(String(params["runId"])) }),
			),
			http.get("/api/v1/backtests/compare-divergence", () =>
				HttpResponse.json({
					data: {
						baseline_run_id: "run-a",
						variant_run_id: "run-b",
						analysis: {
							comparison_status: "divergent_short_window",
							summary_sentence: "存在未解释残差",
							is_coincident: false,
							common_date_count: 2,
							missing_trading_days: [],
							first_divergence_date: "2026-01-06",
							same_day_return_diff_pp: 0.99,
							unexplained_return_diff_pp: 0.42,
							post_window_observed_days: 0,
							post_5d_window_dates: [],
							post_5d_cumulative_diff_pp: null,
							post_5d_impact_contributors: [],
							aligned_series: [],
							cost_breakdown: {
								baseline: { ...cost, total_cost: 10.078 },
								variant: { ...cost, total_cost: 10.0 },
								delta: { ...cost, total_cost: -0.078 },
							},
						},
					},
				}),
			),
		);
		render(<BacktestMultiRunCompare runs={[run("run-a"), run("run-b")]} />, { wrapper: createWrapper() });
		const header = await screen.findByTestId("compare-headline-summary");
		await waitFor(() => {
			expect(header).toHaveTextContent("2026-01-06");
			expect(screen.getByTestId("compare-header-fee-delta")).toHaveTextContent("−0.078 元");
			expect(screen.getByTestId("compare-header-unexplained-pp")).toHaveTextContent("+0.42 pp");
		});
		expect(header).toHaveTextContent(/基线.*v4/);
		expect(header).toHaveTextContent(/变体.*v4/);
	});
});
