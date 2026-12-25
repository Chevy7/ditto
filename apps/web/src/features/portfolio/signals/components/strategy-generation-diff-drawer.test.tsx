import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { HttpResponse, http } from "msw";
import { describe, expect, it, vi } from "vitest";
import { server } from "@/test/setup-msw";
import { StrategyGenerationDiffDrawer } from "./strategy-generation-diff-drawer";

function renderWithQuery(ui: React.ReactElement) {
	const qc = new QueryClient({
		defaultOptions: { queries: { retry: false } },
	});
	return render(<QueryClientProvider client={qc}>{ui}</QueryClientProvider>);
}

describe("StrategyGenerationDiffDrawer", () => {
	it("renders AST candidate datasets, added/removed/reweighted items, and honest semantics note", async () => {
		server.use(
			http.get("/api/v1/portfolio/signals/generation-diff", () =>
				HttpResponse.json({
					data: {
						strategy_id: "strat-fin",
						strategy_name: "ROE 精选",
						strategy_version: 2,
						original_package_id: "pkg-fin-1",
						signal_date: "2026-03-20",
						intended_trade_date: "2026-03-23",
						clock_as_of_date: "2026-03-20",
						clock_phase: "POST_CLOSE",
						recompute_semantics_note:
							"同决策时钟最新代际修正重算对照（原快照仅保留信号记录与代际编号，非旧分区原字节重放）",
						original_max_lake_generation_id: 10,
						current_max_lake_generation_id: 14,
						referenced_datasets: ["eq_bar_daily", "eq_valuation_daily", "fin_metric_vintages"],
						changed_candidate_datasets: ["fin_metric_vintages", "fin_statement_vintages"],
						added_items: [
							{
								instrument_id: 3,
								ticker: "600519.SH",
								name: "贵州茅台",
								industry: "食品饮料",
								original_weight: 0,
								recomputed_weight: 0.5,
								weight_delta: 0.5,
								original_direction: null,
								recomputed_direction: "buy",
								original_rank: null,
								recomputed_rank: 1,
							},
						],
						removed_items: [
							{
								instrument_id: 1,
								ticker: "000001.SZ",
								name: "平安银行",
								industry: "银行",
								original_weight: 0.5,
								recomputed_weight: 0,
								weight_delta: -0.5,
								original_direction: "buy",
								recomputed_direction: null,
								original_rank: 1,
								recomputed_rank: null,
							},
						],
						reweighted_items: [
							{
								instrument_id: 2,
								ticker: "000002.SZ",
								name: "万科A",
								industry: "房地产",
								original_weight: 0.3,
								recomputed_weight: 0.5,
								weight_delta: 0.2,
								original_direction: "hold",
								recomputed_direction: "hold",
								original_rank: 2,
								recomputed_rank: 2,
							},
						],
						has_material_diff: true,
						max_abs_weight_delta: 0.5,
						original_item_count: 2,
						recomputed_item_count: 2,
						data_lineage_summary: {
							aligned_business_date: "2026-03-20",
							max_lake_generation_id: 14,
							referenced_dataset_count: 3,
							authority_tiers: ["statutory_exchange"],
							emergency_provenance_datasets: [],
							degraded_datasets: [],
							macro_carry_forward_days: null,
						},
					},
				}),
			),
		);

		renderWithQuery(
			<StrategyGenerationDiffDrawer
				open={true}
				onOpenChange={vi.fn()}
				strategyId="strat-fin"
				onStrategyIdChange={vi.fn()}
				strategyOptions={[{ id: "strat-fin", name: "ROE 精选" }]}
				signalDate="2026-03-20"
			/>,
		);

		expect(await screen.findByTestId("generation-diff-semantics-note")).toHaveTextContent("非旧分区原字节重放");
		expect(screen.getByTestId("generation-diff-changed-datasets")).toHaveTextContent("fin_statement_vintages");
		expect(screen.getByTestId("generation-diff-added")).toHaveTextContent("600519.SH 贵州茅台");
		expect(screen.getByTestId("generation-diff-removed")).toHaveTextContent("000001.SZ 平安银行");
		expect(screen.getByTestId("generation-diff-reweighted")).toHaveTextContent("000002.SZ 万科A");
	});

	it("shows identical confirmation when recompute has no material diff", async () => {
		renderWithQuery(
			<StrategyGenerationDiffDrawer
				open={true}
				onOpenChange={vi.fn()}
				strategyId="strat-v3-1"
				onStrategyIdChange={vi.fn()}
				strategyOptions={[{ id: "strat-v3-1", name: "核心质量趋势 v3" }]}
				signalDate="2026-10-15"
			/>,
		);

		expect(await screen.findByTestId("generation-diff-identical")).toHaveTextContent("一致");
		expect(screen.getByTestId("generation-diff-no-dataset-change")).toBeInTheDocument();
	});

	it("handles zero delta, strategy switch, manual refetch, and API error alert", async () => {
		const onStrategyIdChange = vi.fn();
		let callCount = 0;
		server.use(
			http.get("/api/v1/portfolio/signals/generation-diff", () => {
				callCount += 1;
				if (callCount === 2) {
					return HttpResponse.json({ detail: "strategy not found" }, { status: 404 });
				}
				return HttpResponse.json({
					data: {
						strategy_id: "strat-fin",
						strategy_name: "ROE 精选",
						strategy_version: 2,
						original_package_id: "pkg-fin-1",
						signal_date: "2026-03-20",
						intended_trade_date: "2026-03-23",
						clock_as_of_date: "2026-03-20",
						clock_phase: "POST_CLOSE",
						recompute_semantics_note: "同决策时钟最新代际修正重算对照",
						original_max_lake_generation_id: 10,
						current_max_lake_generation_id: 11,
						referenced_datasets: ["eq_bar_daily"],
						changed_candidate_datasets: ["eq_bar_daily"],
						added_items: [],
						removed_items: [],
						reweighted_items: [
							{
								instrument_id: 2,
								ticker: "000002.SZ",
								name: "万科A",
								industry: "",
								original_weight: 0.25,
								recomputed_weight: 0.25,
								weight_delta: 0,
								original_direction: "buy",
								recomputed_direction: "hold",
								original_rank: 1,
								recomputed_rank: 2,
							},
						],
						has_material_diff: true,
						max_abs_weight_delta: 0,
						original_item_count: 1,
						recomputed_item_count: 1,
						data_lineage_summary: null,
					},
				});
			}),
		);

		renderWithQuery(
			<StrategyGenerationDiffDrawer
				open={true}
				onOpenChange={vi.fn()}
				strategyId="strat-fin"
				onStrategyIdChange={onStrategyIdChange}
				strategyOptions={[
					{ id: "strat-fin", name: "ROE 精选" },
					{ id: "strat-alt", name: "备选策略" },
				]}
				signalDate="2026-03-20"
			/>,
		);

		expect(await screen.findByTestId("generation-diff-reweighted")).toHaveTextContent("0.0%");
		expect(screen.getByTestId("generation-diff-reweighted")).toHaveTextContent("未分类");

		// Switch strategy dropdown triggers callback
		fireEvent.change(screen.getByTestId("generation-diff-strategy-select"), {
			target: { value: "strat-alt" },
		});
		expect(onStrategyIdChange).toHaveBeenCalledWith("strat-alt");

		// Manual refetch triggers 2nd call which returns 404 -> renders alert
		fireEvent.click(screen.getByRole("button", { name: /重新对比/ }));
		await waitFor(() => expect(screen.getByTestId("generation-diff-error")).toBeInTheDocument());
	});
});
