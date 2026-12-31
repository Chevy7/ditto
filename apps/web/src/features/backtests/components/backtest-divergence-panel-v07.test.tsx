import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { HttpResponse, http } from "msw";
import type { ReactNode } from "react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { server } from "@/test/setup-msw";
import { fetchBacktestCompareDivergence } from "../api/backtest-divergence";
import { backtestDivergenceHeadlineQueryOptions } from "../queries/backtest-queries";
import { BacktestDivergencePanel } from "./backtest-divergence-panel";

function renderWithQuery(ui: ReactNode) {
	const qc = new QueryClient({
		defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
	});
	return render(<QueryClientProvider client={qc}>{ui}</QueryClientProvider>);
}

afterEach(() => {
	server.resetHandlers();
});

describe("BacktestDivergencePanel error states & two-step delete confirmation (V-07)", () => {
	it("cannot freeze empty readings when the comparison is still loading or failed", async () => {
		server.use(
			http.get("/api/v1/backtests/compare-divergence", () => HttpResponse.json({ detail: "bad" }, { status: 500 })),
		);
		renderWithQuery(
			<BacktestDivergencePanel
				slots={{ baseline: 0, variant: 1 }}
				baselineRunId="bt-base"
				variantRunId="bt-var"
				activeSubTab="compare"
				cursorDate={null}
				zoomStart=""
				zoomEnd=""
				onJumpToDate={vi.fn()}
				onApplyEvidence={vi.fn()}
			/>,
		);
		expect(screen.getByTestId("evidence-save-btn")).toBeDisabled();
		await screen.findByTestId("divergence-query-error");
		expect(screen.getByTestId("evidence-save-btn")).toBeDisabled();
	});

	it("shows role=alert with retry on query errors, surfaces mutation errors, and requires two-step confirm before deleting saved evidence", async () => {
		const user = userEvent.setup();
		let failEvidences = true;
		let deleteCalls = 0;
		const evidences = [
			{
				evidence_id: "ev-v07-1",
				baseline_run_id: "bt-base",
				variant_run_id: "bt-var",
				active_tab: "compare",
				cursor_date: "2026-09-10",
				zoom_start: "2026-09-01",
				zoom_end: "2026-09-18",
				snapshot_readings: {},
				user_judgment: "滑点造成首分歧日回撤差",
				created_at: "2026-09-18T10:00:00Z",
			},
		];

		server.use(
			http.get("/api/v1/research/comparison-evidences", () => {
				if (failEvidences) {
					failEvidences = false;
					return HttpResponse.json({ detail: "evidence list failed" }, { status: 500 });
				}
				return HttpResponse.json({ data: { evidences: [...evidences] } });
			}),
			http.post("/api/v1/research/comparison-evidences", () =>
				HttpResponse.json({ detail: "evidence save failed" }, { status: 500 }),
			),
			http.delete("/api/v1/research/comparison-evidences/:id", ({ params }) => {
				deleteCalls += 1;
				const idx = evidences.findIndex((e) => e.evidence_id === params["id"]);
				if (idx >= 0) evidences.splice(idx, 1);
				return HttpResponse.json({ data: { resource_id: String(params["id"]), deleted: true } });
			}),
		);

		renderWithQuery(
			<BacktestDivergencePanel
				slots={{ baseline: 0, variant: 1 }}
				baselineRunId="bt-base"
				variantRunId="bt-var"
				activeSubTab="compare"
				cursorDate="2026-09-10"
				zoomStart="2026-09-01"
				zoomEnd="2026-09-18"
				onJumpToDate={vi.fn()}
				onApplyEvidence={vi.fn()}
			/>,
		);

		// Query error for evidences surfaces role="alert" with retry
		const alert = await screen.findByTestId("evidence-query-error");
		expect(alert).toHaveAttribute("role", "alert");
		await user.click(screen.getByTestId("evidence-query-retry"));
		expect(await screen.findByText("滑点造成首分歧日回撤差")).toBeInTheDocument();

		// Save error surfaces role="alert"
		await user.type(screen.getByTestId("evidence-judgment-input"), "测试保存失败");
		await user.click(screen.getByTestId("evidence-save-btn"));
		expect(await screen.findByTestId("evidence-mutation-error")).toHaveAttribute("role", "alert");

		// Single click on 删除 must NOT delete; reveals 确认删除 / 取消
		await user.click(screen.getByTestId("evidence-delete-ev-v07-1"));
		expect(deleteCalls).toBe(0);
		expect(screen.getByTestId("evidence-delete-confirm-ev-v07-1")).toHaveTextContent("确认删除");

		await user.click(screen.getByRole("button", { name: "取消" }));
		expect(screen.queryByTestId("evidence-delete-confirm-ev-v07-1")).not.toBeInTheDocument();

		await user.click(screen.getByTestId("evidence-delete-ev-v07-1"));
		await user.click(screen.getByTestId("evidence-delete-confirm-ev-v07-1"));
		await waitFor(() => {
			expect(deleteCalls).toBe(1);
			expect(screen.queryByText("滑点造成首分歧日回撤差")).not.toBeInTheDocument();
		});
	});
});

it.each([
	["incomparable_no_overlap", null, null, 0, "不可比较"],
	["coincident", null, null, 0, "未达阈值"],
	["divergent_short_window", 0.15, null, 2, "后续仅 2 / 5 日"],
	["divergent", -0.15, 1.12, 5, "后续 5 日复合收益差"],
] as const)("shows only supported readings for %s", async (status, d0, post, n, text) => {
	const cost = { commission: 0, stamp_duty: 0, transfer_fee: 0, slippage: 0, total_cost: 0 };
	server.use(
		http.get("/api/v1/backtests/compare-divergence", () =>
			HttpResponse.json({
				data: {
					baseline_run_id: "v3.3",
					variant_run_id: "v3.4",
					analysis: {
						comparison_status: status,
						summary_sentence: "按共同交易日比较",
						is_coincident: status === "coincident",
						common_date_count: status === "incomparable_no_overlap" ? 1 : 8,
						missing_trading_days: [],
						first_divergence_date: d0 === null ? null : "2026-06-02",
						same_day_return_diff_pp: d0,
						post_window_observed_days: n,
						post_5d_window_dates: ["2026-06-03", "2026-06-04", "2026-06-05", "2026-06-08", "2026-06-09"].slice(0, n),
						post_5d_cumulative_diff_pp: post,
						post_5d_impact_contributors: [],
						aligned_series: [],
						cost_breakdown: {
							baseline: { ...cost, transfer_fee: 0.5849, slippage: 0.5851, total_cost: 1.17 },
							variant: { ...cost, transfer_fee: 0.5851, slippage: 0.5849, total_cost: 1.17 },
							delta: { ...cost, transfer_fee: 0.0002, slippage: -0.0002 },
						},
					},
				},
			}),
		),
	);
	renderWithQuery(
		<BacktestDivergencePanel
			slots={{ baseline: 0, variant: 1 }}
			baselineRunId="v3.3"
			variantRunId="v3.4"
			activeSubTab="compare"
			cursorDate={null}
			zoomStart=""
			zoomEnd=""
			onJumpToDate={vi.fn()}
			onApplyEvidence={vi.fn()}
		/>,
	);
	expect(await screen.findByTestId("divergence-reading")).toHaveTextContent(text);
	const { queryFn, select } = backtestDivergenceHeadlineQueryOptions("v3.3", "v3.4", true);
	expect(queryFn).toBeDefined();
	expect(select).toBeDefined();
	const response = await fetchBacktestCompareDivergence({ baselineRunId: "v3.3", variantRunId: "v3.4" });
	expect(select?.(response)).toMatchObject({
		reading: text === "未达阈值" ? "全窗未达阈值" : expect.stringContaining(text),
	});
	if (status === "incomparable_no_overlap") expect(screen.queryByTestId("divergence-cost-breakdown-table")).toBeNull();
	else {
		const table = screen.getByTestId("divergence-cost-breakdown-table");
		expect(table).toHaveTextContent("过户费¥0.5849¥0.5851增加不足 0.01 元");
		expect(table).toHaveTextContent("滑点¥0.5851¥0.5849减少不足 0.01 元");
		expect(table).toHaveTextContent("总成本合计¥1.17¥1.17¥0.00");
	}
	if (post == null) expect(screen.getByTestId("divergence-reading")).not.toHaveTextContent("0.00");
});
