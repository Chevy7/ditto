import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, within } from "@testing-library/react";
import { HttpResponse, http } from "msw";
import type { ReactNode } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { mockBacktestReport } from "@/mocks/fixtures/backtest";
import { server } from "@/test/setup-msw";
import type { BacktestReportResponse } from "../api/backtests";
import { useInlineComparison } from "../hooks/use-report-comparison";
import type { BacktestRun } from "../types";
import { type BacktestInlineCompareProps, BacktestInlineCompare as InlineChart } from "./backtest-inline-compare";

function BacktestInlineCompare(
	props: Omit<BacktestInlineCompareProps, "caliber" | "slotOrder"> & { slotOrder?: readonly string[] },
) {
	const caliber = useInlineComparison(props.runs);
	return <InlineChart {...props} slotOrder={props.slotOrder ?? props.runs.map((r) => r.runId)} caliber={caliber} />;
}

function makeWrapper() {
	const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
	return ({ children }: { children: ReactNode }) => <QueryClientProvider client={qc}>{children}</QueryClientProvider>;
}

const RUN_A: BacktestRun = {
	runId: "run-inline-a",
	strategyId: "strat_momentum",
	strategyName: "动量轮动",
	strategyVersion: "v1",
	mode: "backtest",
	status: "completed",
	startedAt: "2026-01-02T09:00:00+08:00",
	completedAt: "2026-01-02T09:05:00+08:00",
	errorMessage: "",
	parentRunId: "",
	progressPct: 100,
	currentStep: "done",
	completedDays: 4,
	totalDays: 4,
	reportState: "available",
	benchmarkReturn: null,
	annualizedReturn: 0.22,
	sharpeRatio: 1.8,
	maxDrawdown: -0.05,
};

const RUN_B: BacktestRun = {
	...RUN_A,
	runId: "run-inline-b",
	strategyName: "价值红利",
	annualizedReturn: 0.14,
};

function publishedReport(runId: string): BacktestReportResponse {
	return {
		...mockBacktestReport,
		run_id: runId,
		period: { start: "2026-01-02", end: "2026-01-07" },
		engine_version: "0.3.0",
		usage_context: {
			intended_use: "limited_historical_research",
			historical_availability: "not_certified",
			sample_pool: "recorded_input_union",
			input_instrument_ids: [510300],
			limitations: [],
		},
		// Currency remains known even if just one run lacks its fee bill.
		dividend_statement: { currency: "CNY", policy: "saved", entries: [], balances: [], events: [], conversions: [] },
		fee_statement: {
			currency: "CNY",
			policy: "已保存研究假设",
			rules_observed_at: "2026-01-02",
			source_ref: "fees",
			final_cash: null,
			fills: [],
		},
	};
}

function compare(runs: readonly BacktestRun[]) {
	return render(
		<BacktestInlineCompare runs={runs} pinnedDate={null} onPinnedDateChange={vi.fn()} directCompareHref={null} />,
		{
			wrapper: makeWrapper(),
		},
	);
}

describe("BacktestInlineCompare", () => {
	beforeEach(() => {
		server.use(
			http.get("/api/v1/backtests/runs/:runId/report", ({ params }) =>
				HttpResponse.json({ data: publishedReport(String(params["runId"])) }),
			),
			http.get("/api/v1/backtests/runs/:runId/nav", () =>
				HttpResponse.json({
					data: [
						{ trade_date: "2026-01-02", nav: 1 },
						{ trade_date: "2026-01-07", nav: 1.0261 },
					],
				}),
			),
		);
	});

	it.each([
		{ order: "forward", runs: [RUN_A, RUN_B] },
		{ order: "reversed", runs: [RUN_B, RUN_A] },
	])("withholds the chart and delta when one fee bill is missing ($order)", async ({ runs }) => {
		server.use(
			http.get("/api/v1/backtests/runs/run-inline-b/report", () =>
				HttpResponse.json({ data: { ...publishedReport(RUN_B.runId), fee_statement: null } }),
			),
		);
		compare(runs);
		const warning = await screen.findByTestId("backtest-inline-caliber-warning");
		expect(warning).toHaveTextContent("费用口径");
		expect(warning).not.toHaveTextContent("币种不同");
		expect(screen.queryByRole("img", { name: /原地归一净值/ })).toBeNull();
		expect(screen.queryByTestId("backtest-inline-anchor-delta")).toBeNull();
	});

	it.each([
		{ status: 404, runs: [RUN_A, RUN_B] },
		{ status: 503, runs: [RUN_B, RUN_A] },
	])("never overlays NAV when one report is unavailable ($status)", async ({ status, runs }) => {
		server.use(
			http.get("/api/v1/backtests/runs/run-inline-b/report", () =>
				HttpResponse.json({ detail: "report unavailable" }, { status }),
			),
		);
		compare(runs);
		expect(await screen.findByTestId("backtest-inline-caliber-warning")).toHaveTextContent(
			status === 404 ? "未发布" : "读取失败",
		);
		expect(screen.queryByRole("img", { name: /原地归一净值/ })).toBeNull();
		expect(screen.queryByTestId("backtest-inline-anchor-delta")).toBeNull();
	});

	it("discloses both unverified axes while allowing matching reports without usage context", async () => {
		server.use(
			http.get("/api/v1/backtests/runs/:runId/report", ({ params }) =>
				HttpResponse.json({ data: { ...publishedReport(String(params["runId"])), usage_context: null } }),
			),
		);
		compare([RUN_A, RUN_B]);
		const notice = await screen.findByTestId("backtest-inline-caliber-unknown");
		expect(notice).toHaveTextContent("资产池");
		expect(notice).toHaveTextContent("收益定义");
		expect(notice).not.toHaveTextContent(/费用口径|时间样本|引擎版本|币种/);
		expect(await screen.findByRole("img", { name: /原地归一净值/ })).toBeInTheDocument();
		expect(screen.queryByTestId("backtest-inline-caliber-warning")).toBeNull();
	});

	it("distinguishes a missing required report from a NAV read failure", async () => {
		server.use(
			http.get(
				"/api/v1/backtests/runs/run-inline-b/nav",
				({ request }) =>
					new HttpResponse(null, {
						status: new URL(request.url).searchParams.get("require_report") === "true" ? 404 : 503,
					}),
			),
		);
		compare([RUN_A, RUN_B]);
		expect(await screen.findByRole("button", { name: /重试.*变体净值/ })).toBeEnabled();
		expect(screen.getByText(/报告缺失/)).toBeVisible();
		expect(screen.queryByText("净值读取失败")).toBeNull();
		expect(screen.queryByRole("img", { name: /原地归一净值/ })).toBeNull();
	});

	it.each([{ failed: [RUN_B.runId] }, { failed: [RUN_A.runId, RUN_B.runId] }])(
		"reports failed NAVs and retries only the affected runs ($failed)",
		async ({ failed }) => {
			const reads: string[] = [];
			let recovered = false;
			server.use(
				http.get("/api/v1/backtests/runs/:runId/nav", ({ params }) => {
					const id = String(params["runId"]);
					reads.push(id);
					if (failed.includes(id) && !recovered) return new HttpResponse(null, { status: 503 });
					return HttpResponse.json({
						data: [
							{ trade_date: "2026-01-02", nav: 1 },
							{ trade_date: "2026-01-07", nav: 1.1 },
						],
					});
				}),
			);
			compare([RUN_A, RUN_B]);
			const retry = await screen.findByRole("button", { name: /重试.*变体净值/ });
			expect(screen.getAllByText("净值读取失败")).toHaveLength(failed.length);
			expect(screen.queryByText(/尚无净值/)).toBeNull();
			expect(screen.queryByRole("img", { name: /原地归一净值/ })).toBeNull();
			expect(screen.queryByTestId("backtest-inline-anchor-delta")).toBeNull();
			recovered = true;
			reads.length = 0;
			fireEvent.click(retry);
			if (failed.includes(RUN_A.runId)) fireEvent.click(screen.getByRole("button", { name: /重试.*基线净值/ }));
			expect(await screen.findByRole("img", { name: /原地归一净值/ })).toBeInTheDocument();
			expect(reads.sort()).toEqual(failed);
			expect(screen.queryByText("净值读取失败")).toBeNull();
		},
	);

	it("distinguishes pending, empty and malformed NAVs without substituting a third member", async () => {
		let respond: () => void = () => undefined;
		const pending = new Promise<void>((resolve) => {
			respond = resolve;
		});
		server.use(
			http.get("/api/v1/backtests/runs/run-inline-b/nav", async () => {
				await pending;
				return HttpResponse.json({ data: [] });
			}),
			http.get("/api/v1/backtests/runs/run-bad/nav", () =>
				HttpResponse.json({ data: [{ trade_date: "2026-01-02", nav: 0 }] }),
			),
		);
		compare([RUN_A, RUN_B, { ...RUN_A, runId: "run-third" }, { ...RUN_A, runId: "run-bad" }]);
		const list = await screen.findByRole("list", { name: "对比运行" });
		expect(within(list).getAllByText("正在读取净值…").length).toBeGreaterThan(0);
		expect(screen.queryByText(/尚无净值/)).toBeNull();
		respond();
		expect(await screen.findByText("净值序列无效")).toBeInTheDocument();
		expect(await screen.findByText("尚无净值序列")).toBeInTheDocument();
		expect(screen.queryByRole("button", { name: /重试.*变体净值/ })).toBeNull();
		expect(screen.getByRole("button", { name: /重试.*运行 4净值/ })).toBeEnabled();
		expect(screen.queryByRole("img", { name: /原地归一净值/ })).toBeNull();
		expect(screen.queryByTestId("backtest-inline-anchor-delta")).toBeNull();
	});

	it("omits a failed third line and removes its retry when its report leaves the comparison", async () => {
		server.use(http.get("/api/v1/backtests/runs/run-third/nav", () => new HttpResponse(null, { status: 503 })));
		const runs = [RUN_A, RUN_B, { ...RUN_A, runId: "run-third" }];
		const chart = (members: readonly string[]) => (
			<InlineChart
				slotOrder={runs.map((r) => r.runId)}
				runs={runs}
				caliber={{ state: "ready", members, notice: "" }}
				pinnedDate={null}
				onPinnedDateChange={vi.fn()}
				directCompareHref={null}
			/>
		);
		const { rerender } = render(chart(runs.map((run) => run.runId)), { wrapper: makeWrapper() });
		expect(await screen.findByRole("button", { name: /重试.*运行 3净值/ })).toBeVisible();
		expect(await screen.findByRole("img", { name: /原地归一净值/ })).toBeVisible();
		expect(screen.getByRole("heading")).toHaveTextContent("2 条运行");
		expect(screen.queryByTestId("macro-mini-chart-end-label-run-third")).toBeNull();
		rerender(chart([RUN_A.runId, RUN_B.runId]));
		expect(screen.queryByRole("button", { name: /重试/ })).toBeNull();
		expect(screen.queryByText("净值读取失败")).toBeNull();
	});

	it("renders normalized multi-run NAV comparison, supports chart-click pinning and quick-pick anchor buttons", async () => {
		server.use(
			http.get("/api/v1/backtests/runs/run-inline-a/nav", () =>
				HttpResponse.json({
					data: [
						{ trade_date: "2026-01-02", nav: 1.0 },
						{ trade_date: "2026-01-05", nav: 1.05 },
						{ trade_date: "2026-01-06", nav: 1.12 },
						{ trade_date: "2026-01-07", nav: 1.15 },
					],
				}),
			),
			http.get("/api/v1/backtests/runs/run-inline-b/nav", () =>
				HttpResponse.json({
					data: [
						{ trade_date: "2026-01-02", nav: 2.0 },
						{ trade_date: "2026-01-05", nav: 2.04 },
						{ trade_date: "2026-01-06", nav: 2.1 },
						{ trade_date: "2026-01-07", nav: 2.2 },
					],
				}),
			),
		);

		const onPinnedDateChange = vi.fn();
		const { rerender } = render(
			<BacktestInlineCompare
				slotOrder={[RUN_B.runId, RUN_A.runId]}
				runs={[RUN_A, RUN_B]}
				pinnedDate={null}
				onPinnedDateChange={onPinnedDateChange}
				directCompareHref="/research/backtests/run-inline-a?compare=run-inline-b"
			/>,
			{ wrapper: makeWrapper() },
		);

		const delta = await screen.findByTestId("backtest-inline-anchor-delta");
		expect(delta).toHaveTextContent("2026-01-07");
		const chart = screen.getByTestId("backtest-inline-compare");
		expect(chart.querySelector('path[data-series-id="run-inline-a"]')).toHaveAttribute("stroke", "var(--chart-run-2)");
		expect(chart.querySelector('path[data-series-id="run-inline-b"]')).toHaveAttribute("stroke", "var(--chart-run-1)");
		expect(screen.queryByTestId("backtest-inline-caliber-warning")).toBeNull();
		expect(screen.queryByTestId("backtest-inline-caliber-unknown")).toBeNull();

		const surface = screen.getByTestId("backtest-inline-chart-click-surface");
		// The SVG is scaled 2× and shifted 100 px. Its plot spans x=52..408 in a 520-unit viewBox.
		vi.spyOn(surface, "getBoundingClientRect").mockReturnValue(new DOMRect(100, 0, 1040, 352));
		const axis = surface.querySelector("line[stroke='var(--chart-axis-line)']");
		if (!axis) throw new Error("Missing date axis");
		expect(axis).toHaveAttribute("x1", "52");
		expect(axis).toHaveAttribute("x2", "408");
		const bounds = vi.spyOn(axis, "getBoundingClientRect").mockReturnValue(new DOMRect(204, 300, 712, 0));
		fireEvent.click(surface, { clientX: 916, clientY: 300 });
		expect(onPinnedDateChange).toHaveBeenLastCalledWith("2026-01-07");
		fireEvent.click(surface, { clientX: 584 });
		expect(onPinnedDateChange).toHaveBeenLastCalledWith("2026-01-06");
		fireEvent.click(surface, { clientX: 441 });
		expect(onPinnedDateChange).toHaveBeenLastCalledWith("2026-01-05");
		fireEvent.click(surface, { clientX: 204, clientY: 300 });
		expect(onPinnedDateChange).toHaveBeenLastCalledWith("2026-01-02");
		fireEvent.click(surface, { clientX: 140 });
		fireEvent.click(surface, { clientX: 980 });
		// Date captions extend over neighboring trading days. Only the plot can pin a date.
		fireEvent.click(within(surface).getByText("2026-01-02"), { clientX: 330, clientY: 334 });
		fireEvent.click(within(surface).getByText("2026-01-07"), { clientX: 790, clientY: 334 });
		fireEvent.click(surface, { clientX: 560, clientY: 335 });
		expect(onPinnedDateChange).toHaveBeenCalledTimes(4);

		// CSS pixels are fractional at non-integer zoom, click coordinates are rounded.
		bounds.mockReturnValue(new DOMRect(204.3, 300, 711.5, 0));
		fireEvent.click(surface, { clientX: 916 });
		expect(onPinnedDateChange).toHaveBeenLastCalledWith("2026-01-07");
		fireEvent.click(surface, { clientX: 204 });
		expect(onPinnedDateChange).toHaveBeenLastCalledWith("2026-01-02");
		bounds.mockReturnValue(new DOMRect(0, 0, 0, 0));
		fireEvent.click(surface, { clientX: 0 });
		expect(onPinnedDateChange).toHaveBeenCalledTimes(6);

		fireEvent.click(screen.getByRole("button", { name: "2026-01-06" }));
		expect(onPinnedDateChange).toHaveBeenLastCalledWith("2026-01-06");

		rerender(
			<BacktestInlineCompare
				runs={[RUN_A, RUN_B]}
				pinnedDate="2026-01-06"
				onPinnedDateChange={onPinnedDateChange}
				directCompareHref="/research/backtests/run-inline-a?compare=run-inline-b"
			/>,
		);
		fireEvent.click(screen.getByRole("button", { name: "清除锚点" }));
		expect(onPinnedDateChange).toHaveBeenCalledWith(null);

		rerender(
			<BacktestInlineCompare
				runs={[RUN_A, RUN_B]}
				pinnedDate="2026-01-04"
				onPinnedDateChange={onPinnedDateChange}
				directCompareHref={null}
			/>,
		);
		expect(screen.queryByTestId("backtest-inline-anchor-delta")).toBeNull();
		expect(screen.getByRole("button", { name: "清除锚点" })).toBeEnabled();
	});

	it("keeps short direct labels, a missing end and the full identities of same-name runs", async () => {
		const runs = ["aaaa", "bbbb", "cccc"].map((suffix) => ({
			...RUN_A,
			runId: `same-prefix-2026-${suffix}`,
			strategyName: "同名多次运行的策略".repeat(6),
		}));
		server.use(
			http.get("/api/v1/backtests/runs/:runId/nav", ({ params }) =>
				HttpResponse.json({
					data: [
						{ trade_date: "2026-01-02", nav: 1 },
						{ trade_date: "2026-01-05", nav: 1.01 },
						...(params["runId"] === runs[2]?.runId ? [] : [{ trade_date: "2026-01-06", nav: 1.0261 }]),
					],
				}),
			),
		);
		render(
			<BacktestInlineCompare runs={runs} pinnedDate={null} onPinnedDateChange={vi.fn()} directCompareHref={null} />,
			{
				wrapper: makeWrapper(),
			},
		);
		const chart = await screen.findByRole("img", { name: /原地归一净值/ });
		expect(within(chart).getByText("1.03")).toBeInTheDocument();
		const expected = ["基线 1.0261", "变体 1.0261", "运行 3 —"];
		for (const [index, run] of runs.entries()) {
			expect(screen.getByTestId(`macro-mini-chart-end-label-${run.runId}`).textContent).toBe(expected[index]);
			const identity = within(screen.getByRole("list", { name: "对比运行" })).getAllByRole("listitem")[index];
			expect(identity).toHaveTextContent(run.strategyName);
			expect(identity).toHaveTextContent(run.runId);
		}
	});

	it("distinguishes same-prefix digests and reveals the selected full run identity", async () => {
		const prefix = "a".repeat(56);
		const runs = ["12345678", "87654321"].map((tail) => ({ ...RUN_A, runId: `run:${prefix}${tail}` }));
		compare(runs);
		const list = within(await screen.findByRole("list", { name: "对比运行" }));
		expect(list.getByRole("button", { name: "run:aaaaaaaaaaaa…12345678" })).toBeInTheDocument();
		fireEvent.click(list.getByRole("button", { name: "run:aaaaaaaaaaaa…87654321" }));
		expect(list.getByText(`run:${prefix}87654321`)).toBeVisible();
		expect(list.queryByText(`run:${prefix}12345678`)).toBeNull();
	});

	it("returns null when fewer than 2 runs are selected", () => {
		const { container } = render(
			<BacktestInlineCompare runs={[RUN_A]} pinnedDate={null} onPinnedDateChange={() => {}} directCompareHref={null} />,
			{ wrapper: makeWrapper() },
		);
		expect(container).toBeEmptyDOMElement();
	});
});
