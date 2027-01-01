import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { HttpResponse, http } from "msw";
import type { ReactNode } from "react";
import { beforeEach, describe, expect, it } from "vitest";
import { useQueryClockStore } from "@/features/shell";
import { mockBacktestReport } from "@/mocks/fixtures/backtest";
import { server } from "@/test/setup-msw";
import { backtestKeys } from "../queries/backtest-queries";
import { useBacktestComparison } from "../stores/backtest-comparison-store";
import { backtestReportNotice } from "../types";
import { BacktestListPage } from "./backtest-list-page";
import { BacktestRunInspector } from "./backtest-run-inspector";

function wrapper({ children }: { readonly children: ReactNode }) {
	return (
		<QueryClientProvider
			client={new QueryClient({ defaultOptions: { queries: { retry: false, refetchOnWindowFocus: false } } })}
		>
			{children}
		</QueryClientProvider>
	);
}

const LIVE_RUNS = [
	{
		run_id: "bt-live-002",
		strategy_id: "seed_etf_trend_following",
		strategy_version: "3",
		mode: "backtest",
		status: "running",
		started_at: "2026-08-29T11:00:00Z",
		completed_at: "",
		error_message: "",
		parent_run_id: "",
		benchmark_return: null,
		progress_pct: 64,
		current_step: "walk-forward fold 3",
		completed_days: 128,
		total_days: 200,
	},
	{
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
	},
];

describe("BacktestListPage", () => {
	it.each([
		["completed", "available", "ready", 0, 0, "报告与净值已归档"],
		["completed", "available", "missing_nav_series", 0, 0, "缺净值序列"],
		["completed", "missing", null, 0, 0, "原报告缺失"],
		["running", null, null, 8, 0, "已处理 8 个交易日"],
		["running", null, null, 6, 4, "进度待核"],
		["running", null, null, 3, 5, "60%"],
		["failed", null, null, 4, 5, "失败"],
		["cancelled", null, null, 0, 0, "取消"],
	] as const)(
		"inspects %s %s %s %d/%d with no invented progress",
		(status, reportState, reportAvailability, completedDays, totalDays, expected) => {
			const run = {
				runId: "selected",
				strategyId: "momentum",
				strategyVersion: "3.4",
				mode: "backtest",
				status,
				startedAt: "2026-06-05T09:00:00+08:00",
				completedAt: status === "completed" ? "2026-06-05T13:25:00+08:00" : "",
				parentRunId: "source-v33",
				errorMessage: "",
				benchmarkReturn: null,
				progressPct: totalDays === 5 ? 60 : 0,
				completedDays,
				totalDays,
				currentStep: status === "running" ? "simulating_days" : "",
				reportState,
				reportAvailability,
			};
			if (reportAvailability === "ready") {
				const missing = { ...run, reportAvailability: "missing_nav_series" as const };
				const onlyReport = backtestReportNotice({ ...missing, missingArtifacts: ["backtest_report.json"] });
				expect(onlyReport).toContain("缺报告");
				expect(onlyReport).not.toContain("缺净值");
				const onlyNav = backtestReportNotice({
					...missing,
					reportState: "no_trades",
					missingArtifacts: ["nav.parquet"],
				});
				expect(onlyNav).toContain("缺净值");
				expect(onlyNav).not.toContain("报告完整");
			}
			render(
				<BacktestRunInspector
					caliber={{ state: "pending", notice: "" }}
					selected={run}
					compareRuns={[]}
					directCompareHref={null}
					pinnedDate={null}
				/>,
				{
					wrapper,
				},
			);
			const panel = screen.getByRole("complementary", { name: "回测运行详情" });
			expect(panel).toHaveTextContent(expected);
			expect(panel).not.toHaveTextContent(/\/\s*—\s*日/);
			if (status !== "running") {
				expect(panel).not.toHaveTextContent(/执行进度|当前阶段/);
				if (status === "completed") expect(panel).toHaveTextContent(/完成时间.*13:25/);
				else expect(panel).not.toHaveTextContent("已完成");
			} else if (totalDays !== 5) {
				expect(panel).not.toHaveTextContent(/\d%/);
				expect(panel).toHaveTextContent("逐日撮合");
			}
			expect(panel).toHaveTextContent("source-v33");
		},
	);
	beforeEach(() => {
		sessionStorage.clear();
		useBacktestComparison.setState({ runIds: [], pair: null, pinnedDate: null, error: null });
		server.use(
			http.get("/api/v1/backtests/runs/status-counts", () => HttpResponse.json({ data: { completed: 1, running: 1 } })),
			http.get("/api/v1/backtests/runs/:runId", ({ params }) =>
				HttpResponse.json({ data: { ...LIVE_RUNS[0], run_id: params["runId"] } }),
			),
		);
	});

	it.each(["目录", "计数", "同时", "违约"])("故障来源%s只影响各自的内容，重试不新建回测", async (kind) => {
		const user = userEvent.setup();
		let listDown = kind === "目录" || kind === "同时";
		let countDown = kind !== "目录";
		let listReads = 0,
			countReads = 0,
			posts = 0;
		const down = () => HttpResponse.json({ detail: "private-formula" }, { status: 503 });
		server.use(
			http.get("/api/v1/backtests/runs/status-counts", () => {
				countReads++;
				if (countDown) return kind === "违约" ? HttpResponse.json({ data: { completed: -3, running: "4" } }) : down();
				return HttpResponse.json({ data: { completed: 77, pending: 2, running: 3 } });
			}),
			http.get("/api/v1/backtests/runs", () => {
				listReads++;
				return listDown ? down() : HttpResponse.json({ data: [LIVE_RUNS[1]] });
			}),
			http.post("/api/v1/backtests/runs", () => {
				posts++;
				return down();
			}),
		);
		render(<BacktestListPage initialCompareRuns={["bt-live-001"]} />, { wrapper });
		const count = screen.getByTestId("compare-selection-count");
		await waitFor(() => expect(count).toHaveTextContent("1/8 对比"));
		if (listDown) await screen.findByRole("button", { name: "重试回测目录" });
		else await screen.findByRole("checkbox", { name: "加入对比 bt-live-001" });
		if (countDown) {
			const retry = await screen.findByRole("button", { name: "重试回测计数" });
			expect(count).not.toHaveTextContent(/\d+ 已完成|\d+ 进行中/);
			const before = listReads;
			countDown = false;
			await user.click(retry);
			await waitFor(() => expect(count).toHaveTextContent("77 已完成 · 5 进行中"));
			expect(listReads).toBe(before);
		}
		await waitFor(() => expect(count).toHaveTextContent("77 已完成 · 5 进行中"));
		if (listDown) {
			const before = countReads;
			listDown = false;
			await user.click(screen.getByRole("button", { name: "重试回测目录" }));
			expect(await screen.findByRole("checkbox", { name: "加入对比 bt-live-001" })).toBeChecked();
			expect(countReads).toBe(before);
		}
		expect(posts).toBe(0);
		expect(screen.queryByText(/private-formula/)).toBeNull();
	});
	it("never publishes the snapshot selection to live URL or a different phase", async () => {
		const user = userEvent.setup();
		server.use(http.get("/api/v1/backtests/runs", () => HttpResponse.json({ data: LIVE_RUNS })));
		const clock = useQueryClockStore.getState();
		clock.setLiveBoundary("2026-10-15", "POST_CLOSE");
		clock.enterHistorical("2026-09-09", "POST_CLOSE");
		const updates: string[][] = [];
		const view = render(<BacktestListPage onCompareSearchChange={({ runs }) => updates.push([...runs])} />, {
			wrapper,
		});
		try {
			const row = () => screen.findByRole("checkbox", { name: "加入对比 bt-live-001" });
			await user.click(await row());
			expect(await row()).toBeChecked();
			await user.click(screen.getByRole("button", { name: "回测对比" }));
			expect(screen.getByRole("dialog", { name: "回测对比" })).toHaveTextContent("不计入 2026-09-09 当时可知信息");
			await user.keyboard("{Escape}");
			act(() => clock.enterHistorical("2026-09-09", "PRE_OPEN"));
			expect(await row()).not.toBeChecked();
			act(() => clock.reset());
			expect(await row()).not.toBeChecked();
			expect(updates).toEqual([]);
			await user.click(await row());
			expect(updates).toEqual([["bt-live-001"]]);
		} finally {
			view.unmount();
			clock.reset();
		}
	});
	it("seeds an explicit catalog cursor only with the original pair and clears the URL pin when a member leaves", async () => {
		const ids = ["pair-base", "pair-var"];
		const changes: { runs: readonly string[]; pinnedDate: string | null }[] = [];
		server.use(
			http.get("/api/v1/backtests/runs", () =>
				HttpResponse.json({ data: ids.map((run_id) => ({ ...LIVE_RUNS[1], run_id })) }),
			),
		);
		const view = render(
			<BacktestListPage
				initialCompareRuns={ids}
				initialPinnedDate="2026-05-11"
				onCompareSearchChange={(next) => changes.push(next)}
			/>,
			{ wrapper },
		);
		const link = await screen.findByTestId("enter-compare-tab-link");
		expect(new URL(link.getAttribute("href") ?? "", location.origin).searchParams.get("pinnedDate")).toBe("2026-05-11");
		await userEvent.click(screen.getByRole("checkbox", { name: "加入对比 pair-base" }));
		expect(changes.at(-1)).toEqual({ runs: ["pair-var"], pinnedDate: null });
		await userEvent.click(screen.getByRole("checkbox", { name: "加入对比 pair-base" }));
		view.unmount();
		render(<BacktestListPage initialPinnedDate="2026-05-11" />, { wrapper });
		expect(await screen.findByTestId("enter-compare-tab-link")).not.toHaveAttribute(
			"href",
			expect.stringContaining("pinnedDate"),
		);
	});
	it("withholds both inline readings and does not request divergence when reports are unavailable", async () => {
		const ids = ["pair-base", "pair-var"];
		let divergences = 0;
		useBacktestComparison.setState({ runIds: ids });
		server.use(
			http.get("/api/v1/backtests/runs", () =>
				HttpResponse.json({ data: ids.map((run_id) => ({ ...LIVE_RUNS[1], run_id })) }),
			),
			http.get("/api/v1/backtests/runs/:runId/report", () => HttpResponse.json({ detail: "missing" }, { status: 404 })),
			http.get("/api/v1/backtests/compare-divergence", () => {
				divergences++;
				return HttpResponse.json({}, { status: 503 });
			}),
		);
		render(<BacktestListPage />, { wrapper });
		expect(await screen.findByTestId("backtest-inline-caliber-warning")).toHaveTextContent("报告");
		expect(screen.getByTestId("backtest-inline-divergence")).toHaveTextContent("报告");
		expect(screen.queryByTestId("backtest-inline-anchor-delta")).not.toBeInTheDocument();
		expect(divergences).toBe(0);
	});
	it.each([
		[404, 200],
		[404, 503],
		[503, 200],
	] as const)("checks both catalog readings after NAV %i and report %i", async (status, retryStatus) => {
		const ids = ["pair-base", "pair-var"];
		const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
		const reads: string[] = [];
		let unavailable = false;
		let reportFailed = false;
		const requestId = "11b97416-9638-4565-b1b7-3fd5289a395a";
		useBacktestComparison.setState({ runIds: ids });
		server.use(
			http.get("/api/v1/backtests/runs", () =>
				HttpResponse.json({ data: ids.map((run_id) => ({ ...LIVE_RUNS[1], run_id })) }),
			),
			http.get("/api/v1/backtests/runs/:id/report", ({ params }) => {
				reads.push(`${params["id"]}/report`);
				if (reportFailed && params["id"] === "pair-var")
					return HttpResponse.json({ detail: "unavailable" }, { status: 503, headers: { "X-Request-ID": requestId } });
				return HttpResponse.json({ data: { ...mockBacktestReport, run_id: params["id"] } });
			}),
			http.get("/api/v1/backtests/runs/:id/nav", ({ params }) => {
				reads.push(`${params["id"]}/nav`);
				if (unavailable && params["id"] === "pair-var") return HttpResponse.json({ detail: "unavailable" }, { status });
				return HttpResponse.json({
					data: [
						{ trade_date: "2026-01-05", nav: 100 },
						{ trade_date: "2026-01-06", nav: 101 },
					],
				});
			}),
		);
		render(
			<QueryClientProvider client={client}>
				<BacktestListPage />
			</QueryClientProvider>,
		);
		const summary = await screen.findByTestId("backtest-inline-divergence");
		await waitFor(() => expect(summary).toHaveTextContent("分歧当日差"));
		await screen.findByTestId("backtest-inline-anchor-delta");
		unavailable = true;
		await client.invalidateQueries({ queryKey: backtestKeys.nav("pair-var") });
		const retry = await screen.findByRole("button", { name: "重试读取变体净值" });
		expect(screen.queryByTestId("backtest-inline-anchor-delta")).toBeNull();
		if (status === 404) {
			expect(summary).toHaveTextContent("报告缺失");
			expect(summary).not.toHaveTextContent("分歧当日差");
		} else {
			expect(summary).toHaveTextContent("分歧当日差");
		}
		unavailable = false;
		if (retryStatus === 503) {
			reportFailed = true;
			reads.length = 0;
			await userEvent.click(retry);
			await waitFor(() => expect(summary).toHaveTextContent("报告读取失败"));
			const chart = screen.getByTestId("backtest-inline-compare");
			expect(chart).toHaveTextContent("报告读取失败");
			expect(chart).toHaveTextContent(requestId);
			expect(summary).toHaveTextContent(requestId);
			for (const panel of [summary, chart]) expect(panel).not.toHaveTextContent("报告缺失");
			expect(summary).not.toHaveTextContent("分歧当日差");
			expect(screen.queryByTestId("backtest-inline-anchor-delta")).toBeNull();
			expect(reads).toEqual(["pair-var/report"]);
			reportFailed = false;
		}
		reads.length = 0;
		await userEvent.click(screen.getByRole("button", { name: "重试读取变体净值" }));
		await screen.findByTestId("backtest-inline-anchor-delta");
		expect(summary).toHaveTextContent("分歧当日差");
		expect(document.body).not.toHaveTextContent(requestId);
		expect(reads.sort()).toEqual(status === 404 ? ["pair-var/nav", "pair-var/report"] : ["pair-var/nav"]);
	});
	it("restores the original pair before showing a later page with a third version", async () => {
		const selected = ["v3.3", "v3.4", "v2.1"];
		const version = (id: string) => ({
			...LIVE_RUNS[0],
			run_id: id,
			strategy_id: "rotation",
			strategy_version: id.slice(1),
		});
		useBacktestComparison.setState({ runIds: selected });
		server.use(
			http.get("/api/v1/backtests/runs", () => HttpResponse.json({ data: selected.slice(1).map(version) })),
			http.get("/api/v1/backtests/runs/:runId", ({ params }) =>
				HttpResponse.json({ data: version(String(params["runId"])) }),
			),
		);
		render(<BacktestListPage />, { wrapper });
		const summary = await screen.findByTestId("backtest-inline-divergence");
		expect(summary).toHaveTextContent(/3\.3.*3\.4/);
		expect(summary).not.toHaveTextContent("2.1");
	});
	it("renders and filters only live governed run summaries", async () => {
		const user = userEvent.setup();
		server.use(
			http.get("/api/v1/backtests/runs", ({ request }) => {
				const url = new URL(request.url);
				const search = (url.searchParams.get("search") ?? "").trim().toLowerCase();
				const status = url.searchParams.get("status");
				let rows = LIVE_RUNS;
				if (status) {
					rows =
						status === "active"
							? rows.filter((r) => r.status === "pending" || r.status === "running")
							: rows.filter((r) => r.status === status);
				}
				if (search) {
					rows = rows.filter(
						(r) => r.run_id.toLowerCase().includes(search) || r.strategy_id.toLowerCase().includes(search),
					);
				}
				return HttpResponse.json({ data: rows });
			}),
		);

		render(<BacktestListPage />, { wrapper });

		expect(await screen.findByRole("button", { name: "选择回测 bt-live-002" })).toBeInTheDocument();
		expect(screen.getByRole("complementary", { name: "回测运行详情" })).toHaveTextContent("64%");
		expect(screen.getByRole("complementary", { name: "回测运行详情" })).toHaveTextContent("运行中");
		expect(screen.queryByText("LIVE")).not.toBeInTheDocument();
		expect(screen.getByRole("link", { name: "打开回测结果" })).toHaveAttribute(
			"href",
			"/research/backtests/bt-live-002",
		);

		await user.type(screen.getByRole("searchbox", { name: "搜索回测运行" }), "industry");
		await waitFor(() => {
			expect(screen.queryByRole("button", { name: "选择回测 bt-live-002" })).not.toBeInTheDocument();
		});
		expect(screen.getByRole("button", { name: "选择回测 bt-live-001" })).toBeInTheDocument();
		expect(screen.getByRole("complementary", { name: "回测运行详情" })).toHaveTextContent("7.4%");

		// 对比集合为显式勾选：不足两个 run 时 drawer 保持引导，不虚构基准 run
		await user.click(screen.getByRole("checkbox", { name: "加入对比 bt-live-001" }));
		expect(screen.getByTestId("compare-selection-count")).toHaveTextContent("1/8");
		await user.click(screen.getByRole("button", { name: "回测对比" }));
		expect(screen.getByRole("dialog", { name: "回测对比" })).toHaveTextContent("bt-live-001");
		expect(screen.getByRole("dialog", { name: "回测对比" })).not.toHaveTextContent("当时可知信息");
		expect(screen.getByRole("dialog", { name: "回测对比" })).toHaveTextContent("至少需要两个真实 run");
	});

	it("retains a failed selection and recovers it by rereading the exact run", async () => {
		const user = userEvent.setup();
		server.use(
			http.get("/api/v1/backtests/runs", () => HttpResponse.json({ data: LIVE_RUNS })),
			http.get("/api/v1/backtests/runs/bt-live-001", () =>
				HttpResponse.json({ detail: "run unavailable" }, { status: 503 }),
			),
		);
		render(<BacktestListPage />, { wrapper });
		await user.click(await screen.findByRole("checkbox", { name: "加入对比 bt-live-001" }));
		await user.click(screen.getByRole("button", { name: "回测对比" }));
		expect(await screen.findByRole("alert")).toHaveTextContent("保留在集合中");
		expect(useBacktestComparison.getState().runIds).toEqual(["bt-live-001"]);
		server.use(http.get("/api/v1/backtests/runs/bt-live-001", () => HttpResponse.json({ data: LIVE_RUNS[1] })));
		await user.click(screen.getByRole("button", { name: "重试 bt-live-001" }));
		await waitFor(() => expect(screen.queryByRole("alert")).not.toBeInTheDocument());
		expect(screen.getByRole("button", { name: "移出对比 bt-live-001" })).toBeInTheDocument();
	});

	it("shows a typed retry error and never falls back to the old static catalog", async () => {
		server.use(
			http.get("/api/v1/backtests/runs", () =>
				HttpResponse.json(
					{ detail: "run catalog unavailable", error_code: "BACKTEST_RUNS_UNAVAILABLE" },
					{ status: 503 },
				),
			),
		);

		render(<BacktestListPage />, { wrapper });

		expect(await screen.findByRole("alert")).toHaveTextContent(/503 · BACKTEST_RUNS_UNAVAILABLE/);
		expect(screen.getByRole("button", { name: "重试回测目录" })).toBeInTheDocument();
		expect(screen.queryByText("bt-240427-a")).not.toBeInTheDocument();
	});

	it("caps compare selection at 8 runs with a disabled reason, and frees a slot on uncheck", async () => {
		const user = userEvent.setup();
		let visibleRuns = Array.from({ length: 9 }, (_, index) => ({
			run_id: `bt-live-00${index + 1}`,
			strategy_id: "seed_etf_industry_rotation",
			strategy_version: "4",
			mode: "backtest",
			status: "completed",
			started_at: "2026-08-28T09:00:00Z",
			completed_at: "2026-08-28T09:14:00Z",
			error_message: "",
			parent_run_id: "",
			benchmark_return: null,
			progress_pct: 100,
			current_step: "completed",
			completed_days: 244,
			total_days: 244,
		}));
		server.use(
			http.get("/api/v1/backtests/runs", () => HttpResponse.json({ data: visibleRuns })),
			http.get("/api/v1/backtests/runs/:runId", () => HttpResponse.json({ detail: "unavailable" }, { status: 503 })),
		);
		const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
		const invalidateWrapper = ({ children }: { readonly children: ReactNode }) => (
			<QueryClientProvider client={client}>{children}</QueryClientProvider>
		);

		render(<BacktestListPage />, { wrapper: invalidateWrapper });
		await screen.findByRole("checkbox", { name: "加入对比 bt-live-001" });
		// 目录已迁至语义 DittoTable，表头与行由原生 HTML <table> 保证严格列对齐；前 4 列固定为 对比/名称/版本/状态
		const table = screen.getByTestId("backtest-runs-table");
		expect(table.tagName).toBe("TABLE");
		const headers = [...table.querySelectorAll("thead th")].map((th) => th.textContent?.trim());
		expect(headers.slice(0, 4)).toEqual(["对比", "名称", "版本", "状态"]);
		for (let index = 1; index <= 8; index += 1) {
			await user.click(screen.getByRole("checkbox", { name: `加入对比 bt-live-00${index}` }));
		}
		expect(screen.getByTestId("compare-selection-count")).toHaveTextContent("8/8");

		// 第 9 个在容量处禁用，title 给出原因（可见计数芯片之外的无障碍补充）
		const ninth = screen.getByRole("checkbox", { name: "加入对比 bt-live-009" });
		expect(ninth).toHaveAttribute("aria-disabled", "true");
		expect(ninth).toHaveAttribute("title", expect.stringContaining("8 个 run 上限"));

		// 目录刷新/截断不能删除来自详情或其他页的选择。
		visibleRuns = visibleRuns.filter((candidate) => candidate.run_id !== "bt-live-003");
		await act(async () => {
			await client.invalidateQueries({ queryKey: ["backtests"] });
		});
		await waitFor(() =>
			expect(screen.queryByRole("checkbox", { name: "加入对比 bt-live-003" })).not.toBeInTheDocument(),
		);
		expect(screen.getByTestId("compare-selection-count")).toHaveTextContent("8/8");
		expect(ninth).toHaveAttribute("aria-disabled", "true");
		await user.click(screen.getByRole("button", { name: "回测对比" }));
		await user.click(screen.getByRole("button", { name: "移出对比 bt-live-003" }));
		await user.keyboard("{Escape}");
		expect(screen.getByTestId("compare-selection-count")).toHaveTextContent("7/8");
		expect(ninth).not.toHaveAttribute("aria-disabled", "true");
		await user.click(ninth);
		expect(screen.getByTestId("compare-selection-count")).toHaveTextContent("8/8");
	});

	it("surfaces an explicit error alert when deleting a failed backtest run fails", async () => {
		const user = userEvent.setup();
		server.use(
			http.get("/api/v1/backtests/runs", () =>
				HttpResponse.json({
					data: [
						{
							run_id: "bt-failed-del",
							strategy_id: "seed_etf_industry_rotation",
							strategy_version: "4",
							mode: "backtest",
							status: "failed",
							started_at: "2026-08-28T09:00:00Z",
							completed_at: "2026-08-28T09:02:00Z",
							error_message: "boom",
							parent_run_id: "",
							benchmark_return: null,
							progress_pct: 50,
							current_step: "failed",
							completed_days: 10,
							total_days: 20,
						},
					],
				}),
			),
			http.delete("/api/v1/backtests/runs/bt-failed-del", () =>
				HttpResponse.json({ detail: "run locked by audit" }, { status: 409 }),
			),
		);

		render(<BacktestListPage />, { wrapper });
		const delBtn = await screen.findByTestId("backtest-delete-run-bt-failed-del");
		await user.click(delBtn);
		expect(await screen.findByTestId("backtest-delete-error")).toHaveTextContent(/删除回测失败/);
	});

	it("uses filtered status count for pagination bounds (R04: 15 completed out of 47)", async () => {
		const completedRows = Array.from({ length: 15 }, (_, idx) => ({
			run_id: `bt-done-${idx + 1}`,
			strategy_id: "seed_etf_industry_rotation",
			strategy_version: "1",
			mode: "backtest",
			status: "completed",
			started_at: "2026-08-28T09:00:00Z",
			completed_at: "2026-08-28T09:10:00Z",
			error_message: "",
			parent_run_id: "",
			benchmark_return: null,
			progress_pct: 100,
			current_step: "completed",
			completed_days: 20,
			total_days: 20,
		}));
		server.use(
			http.get("/api/v1/backtests/runs/status-counts", () =>
				HttpResponse.json({ data: { completed: 15, failed: 23, cancelled: 8, running: 1 } }),
			),
			http.get("/api/v1/backtests/runs", ({ request }) => {
				const status = new URL(request.url).searchParams.get("status");
				return HttpResponse.json({ data: status === "completed" ? completedRows : completedRows });
			}),
		);
		const user = userEvent.setup();
		render(<BacktestListPage />, { wrapper });
		expect(await screen.findByRole("button", { name: "选择回测 bt-done-1" })).toBeInTheDocument();
		expect(await screen.findByRole("button", { name: "下一页" })).toBeInTheDocument();
		await user.selectOptions(screen.getByLabelText("按状态筛选回测"), "completed");
		await waitFor(() => {
			expect(screen.queryByRole("button", { name: "下一页" })).not.toBeInTheDocument();
		});
	});

	it("supports default MSW backtest runs query filtering (status, active, search, limit/offset, status-counts)", async () => {
		server.resetHandlers();
		const rActive = await fetch("/api/v1/backtests/runs?status=active&limit=10&offset=0");
		expect(rActive.ok).toBe(true);
		const rComp = await fetch("/api/v1/backtests/runs?status=completed&search=bt&limit=1&offset=0");
		expect(rComp.ok).toBe(true);
		const rCounts = await fetch("/api/v1/backtests/runs/status-counts?search=bt");
		expect(rCounts.ok).toBe(true);
		const countsBody = (await rCounts.json()) as { data: Record<string, number> };
		expect(typeof countsBody.data).toBe("object");
	});
});

it("identifies same-version runs before selecting one, distinguishing missing and zero benchmark summaries", async () => {
	sessionStorage.clear();
	const ids = ["a", "b", "c", "d"].map((ch) => "1".repeat(63) + ch);
	const requests: string[] = [];
	server.use(
		http.get("/api/v1/backtests/runs", () =>
			HttpResponse.json({
				data: ids.map((id, i) => ({
					...LIVE_RUNS[1],
					run_id: id,
					strategy_version: "2.1",
					start_date: "2026-01-01",
					end_date: i === 2 ? "2026-04-30" : "2026-05-11",
					benchmark_return: i === 2 ? null : i === 1 ? 0 : 0.025,
				})),
			}),
		),
		http.get("/api/v1/backtests/runs/:id/report", ({ params }) => {
			requests.push(String(params["id"]));
			return HttpResponse.json({ data: mockBacktestReport });
		}),
	);
	const user = userEvent.setup();
	render(<BacktestListPage />, { wrapper });
	const date = await screen.findByText("26-01-01 ~ 26-04-30");
	const row = within(date.closest("tr")!);
	expect(row.getByText(/v2.1/)).toBeVisible();
	expect(row.getByText(/基准缺价或未配置/)).toBeVisible();
	expect(screen.getByText(/基准摘要.*0[.]00%$/)).toBeVisible();
	await user.click(row.getByRole("button", { name: /…1111111c/ }));
	expect(row.getByText(ids[2]!)).toBeVisible();
	expect(row.getByRole("button", { name: `选择回测 ${ids[2]}` })).toHaveAttribute("aria-pressed", "false");
	expect(requests.filter((x) => x !== ids[0])).toEqual([]);
});

it("reopens page two and the chosen run from the same 47-row catalogue", async () => {
	const rows = Array.from({ length: 47 }, (_, i) => ({
		run_id: `r-${i + 1}`,
		strategy_id: "sample",
		strategy_version: "3.4",
		mode: "backtest",
		status: i < 9 || (i >= 20 && i < 26) ? "completed" : i === 46 ? "running" : i >= 38 ? "cancelled" : "failed",
		started_at: "2026-06-05T09:00:00Z",
		completed_at: "2026-06-05T09:03:00Z",
		report_state: "available",
		report_availability: "ready",
		error_message: "",
		parent_run_id: "",
		benchmark_return: null,
		progress_pct: 0,
		current_step: "",
		completed_days: 0,
		total_days: 0,
	}));
	const serve = () => {
		server.use(
			http.get("/api/v1/backtests/runs/status-counts", () =>
				HttpResponse.json({ data: { completed: 15, failed: 23, cancelled: 8, running: 1 } }),
			),
			http.get("/api/v1/backtests/runs", ({ request }) => {
				const q = new URL(request.url).searchParams;
				const start = Number(q.get("offset"));
				return HttpResponse.json({
					data: rows.filter((r) => !q.get("status") || r.status === q.get("status")).slice(start, start + 20),
				});
			}),
		);
	};
	sessionStorage.clear();
	serve();
	const user = userEvent.setup();
	const first = render(<BacktestListPage />, { wrapper });
	expect(await screen.findByRole("button", { name: "选择回测 r-1" })).toBeInTheDocument();
	expect(screen.getByText(/15 已完成/)).toHaveTextContent("47 条 · 15 已完成 · 1 进行中 · 23 失败 · 8 取消");
	expect(screen.getByTestId("compare-selection-count")).toHaveTextContent("本页 20 条");
	await user.click(screen.getByRole("button", { name: "下一页" }));
	await user.click(await screen.findByRole("button", { name: "选择回测 r-25" }));
	first.unmount();
	render(<BacktestListPage />, { wrapper });
	expect(await screen.findByRole("button", { name: "选择回测 r-25" })).toBeInTheDocument();
	expect(screen.getByRole("complementary", { name: "回测运行详情" })).toHaveTextContent("r-25");
	await user.selectOptions(screen.getByLabelText("按状态筛选回测"), "completed");
	expect(await screen.findByRole("button", { name: "选择回测 r-1" })).toBeInTheDocument();
	expect(screen.getByRole("complementary", { name: "回测运行详情" })).toHaveTextContent("r-25");
	sessionStorage.clear();
});

it("recovers from a missing comparison pair by switching to the currently included runs", async () => {
	sessionStorage.clear();
	const runA = { ...LIVE_RUNS[1]!, run_id: "bt-a" };
	const runB = { ...LIVE_RUNS[1]!, run_id: "bt-b" };
	server.use(
		http.get("/api/v1/backtests/runs", () => HttpResponse.json({ data: [runA, runB] })),
		http.get("/api/v1/backtests/runs/:id/report", () => HttpResponse.json({ data: mockBacktestReport })),
	);
	act(() => {
		useBacktestComparison.getState().setIncluded("bt-a", true);
		useBacktestComparison.getState().setIncluded("bt-b", true);
		useBacktestComparison.getState().selectPair("missing-a", "missing-b");
	});
	const user = userEvent.setup();
	render(<BacktestListPage />, { wrapper });
	const [recoverBtn] = await screen.findAllByRole("button", { name: "改用当前已选对比" });
	await user.click(recoverBtn!);
	expect(useBacktestComparison.getState().pair).toEqual(["bt-a", "bt-b"]);
	sessionStorage.clear();
});
