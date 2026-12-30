import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, render, screen, waitFor } from "@testing-library/react";
import { HttpResponse, http } from "msw";
import type { ReactNode } from "react";
import { expect, it, vi } from "vitest";
import { useQueryClockStore } from "@/entities/query-clock";
import { systemDataHealthKeys, useSystemDataHealth } from "@/features/system";
import { server } from "@/test/setup-msw";
import { PortfolioReviewWorkflow } from "./portfolio-review-workflow";

vi.mock("@tanstack/react-router", async (importOriginal) => ({
	...(await importOriginal<typeof import("@tanstack/react-router")>()),
	Link: ({ children }: { children: ReactNode }) => <a href="/"> {children} </a>,
}));

it.each(["empty", "known", "tail", "missing", "dates"] as const)(
	"resolves only labels absent in the current review (%s)",
	async (mode) => {
		const calls: string[][] = [];
		const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
		const range = { account_id: "manual-a", start_date: "2026-10-01", end_date: "2026-10-15" };
		const plan = {
			plan_id: "tail",
			instrument_id: 1200003,
			account_id: range.account_id,
			observation_date: "2026-10-14",
			plan_text: "核对",
			matched_event_ids: [],
			status: "unlinked_record",
			status_note: "未执行",
		};
		let extra = 1200004;
		let unavailable = false;
		const label = { instrument_name: "沪深300ETF", ticker: "510300.SH" };
		server.use(
			http.get("/api/v1/instruments", ({ request }) => {
				const ids = new URL(request.url).searchParams.getAll("instrument_ids");
				calls.push(ids);
				if (unavailable) return HttpResponse.json({ detail: "本次无法取得名称" }, { status: 503 });
				const data =
					mode !== "missing" && ids.includes("1200003")
						? [
								{
									instrument_id: 1200003,
									name: label.instrument_name,
									ticker: label.ticker,
									asset_class: "etf",
									exchange: "SSE",
									is_active: true,
								},
							]
						: [];
				if (mode === "dates" && ids.includes(String(extra))) {
					data.push({
						instrument_id: extra,
						name: `新标的${extra}`,
						ticker: String(extra),
						asset_class: "etf",
						exchange: "SSE",
						is_active: true,
					});
				}
				return HttpResponse.json({ data });
			}),
			http.get("/api/v1/portfolio/reviews/trades", () =>
				HttpResponse.json({ data: { ...range, trades: [], overlays_by_instrument: [] } }),
			),
			http.get("/api/v1/portfolio/reviews/cockpit", () =>
				HttpResponse.json({
					data: {
						...range,
						account_kind: "manual",
						cash_identity: {
							opening_equity: 0,
							net_external_inflow: 0,
							net_pnl_after_fees: 0,
							ending_equity: 0,
							total_change: 0,
							is_zero_change: true,
							reconciles: true,
							discrepancy: 0,
						},
						comparability: {
							is_comparable: false,
							missing_comparators: ["strategy_id"],
							model_basis: "none",
							veto_counterfactual_rule: "fixed_horizon_t5_with_paper_costs",
							veto_evaluated_count: 0,
							veto_total_count: 0,
							veto_coverage_ratio: 0,
						},
						brinson: {
							benchmark_code: "000300.SH",
							benchmark_caliber: "equal_weight_fallback",
							portfolio_return: 0,
							benchmark_return: 0,
							excess_return: 0,
							total_allocation: 0,
							total_selection: 0,
							total_interaction: 0,
							residual_error: 0,
							buckets: [],
						},
						alpha_waterfall: null,
						top_contributors: [],
						segment_returns: [],
						plan_deviations:
							mode === "dates"
								? [plan, { ...plan, plan_id: "moved", instrument_id: extra }]
								: mode === "empty"
									? []
									: [mode === "known" ? { ...plan, ...label } : plan],
						trade_count: 0,
						r_sample_count: 0,
					},
				}),
			),
		);
		const openReview = () =>
			render(
				<QueryClientProvider client={client}>
					<PortfolioReviewWorkflow
						initialAccountId={range.account_id}
						initialStartDate={range.start_date}
						initialEndDate={range.end_date}
					/>
				</QueryClientProvider>,
			);
		const first = openReview();
		await screen.findByTestId("review-cash-identity");
		await waitFor(() => expect(client.isFetching()).toBe(0));
		if (mode === "dates") {
			await waitFor(() => expect(screen.getByTestId("review-plan-moved")).toHaveTextContent("新标的1200004"));
			const baseTime = Date.now();
			const now = vi.spyOn(Date, "now").mockReturnValue(baseTime + 240_000);
			try {
				first.unmount();
				range.end_date = "2026-10-16";
				extra = 1200005;
				const second = openReview();
				await waitFor(() => expect(screen.getByTestId("review-plan-moved")).toHaveTextContent("新标的1200005"));
				expect(screen.getByTestId("review-plan-tail")).toHaveTextContent("沪深300ETF");
				expect(calls).toEqual([["1200003", "1200004"], ["1200005"]]);
				second.unmount();
				unavailable = true;
				range.end_date = "2026-10-17";
				extra = 1200006;
				const interrupted = openReview();
				await screen.findByTestId("review-plan-moved");
				await waitFor(() => expect(client.isFetching()).toBe(0));
				expect(screen.getByTestId("review-plan-tail")).toHaveTextContent("沪深300ETF");
				expect(screen.getByTestId("review-plan-moved")).toHaveTextContent("标的 1200006");
				expect(calls.at(-1)).toEqual(["1200006"]);
				interrupted.unmount();
				unavailable = false;
				const resumed = openReview();
				await waitFor(() => expect(screen.getByTestId("review-plan-moved")).toHaveTextContent("新标的1200006"));
				expect(calls.at(-1)).toEqual(["1200006"]);
				resumed.unmount();
				now.mockReturnValue(baseTime + 301_000);
				range.end_date = "2026-10-18";
				extra = 1200005;
				openReview();
				await waitFor(() => expect(screen.getByTestId("review-plan-moved")).toHaveTextContent("新标的1200005"));
				await waitFor(() => expect(calls.at(-1)).toEqual(["1200003"]));
			} finally {
				now.mockRestore();
			}
			return;
		}
		if (mode === "tail" || mode === "known") {
			const planCard = await screen.findByTestId("review-plan-tail");
			await waitFor(() => expect(planCard).toHaveTextContent("沪深300ETF"));
			expect(planCard).toHaveTextContent("510300.SH");
		}
		if (mode === "missing") expect(await screen.findByTestId("review-plan-tail")).toHaveTextContent("标的 1200003");
		expect(calls).toEqual(mode === "empty" || mode === "known" ? [] : [["1200003"]]);
	},
);

it("健康接口刷新失败时保留独立账本，撤下旧时钟的盲测权限，恢复后可再次启动", async () => {
	const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
	function ClockObserver() {
		useSystemDataHealth();
		return null;
	}
	useQueryClockStore.getState().reset();
	const { unmount } = render(
		<QueryClientProvider client={client}>
			<ClockObserver />
			<PortfolioReviewWorkflow initialAccountId="manual-a" initialStartDate="2026-10-01" initialEndDate="2026-10-15" />
		</QueryClientProvider>,
	);
	try {
		const open = await screen.findByTestId("review-open-blind-replay");
		await waitFor(() => expect(open).toBeEnabled());
		const prior = useQueryClockStore.getState().liveDate;
		expect(prior).toBe("2026-10-16");
		server.use(
			http.get("/api/v1/system/data-health", () => HttpResponse.json({ detail: "同步中断" }, { status: 503 }), {
				once: true,
			}),
		);
		const refresh = () => client.refetchQueries({ queryKey: systemDataHealthKeys.all });
		await act(refresh);
		expect(useQueryClockStore.getState().liveDate).toBe(prior);
		await waitFor(() => expect(open).toBeDisabled());
		expect(screen.getByTestId("review-cash-identity")).toBeVisible();
		await act(refresh);
		await waitFor(() => expect(open).toBeEnabled());
	} finally {
		unmount();
		client.clear();
		useQueryClockStore.getState().reset();
	}
});
