import { describe, expect, it } from "vitest";
import {
	mapStrategyGenerationDiffDtoToViewModel,
	mapTodaySignalsLineageDtoToViewModel,
	resolveEffectiveDiffStrategyId,
} from "./generation-diff-view-model";

describe("generation-diff-view-model", () => {
	it("maps raw generation diff DTO into camelCase ViewModel", () => {
		const vm = mapStrategyGenerationDiffDtoToViewModel({
			strategy_id: "strat-fin",
			strategy_name: "ROE 精选",
			strategy_version: 2,
			original_package_id: "pkg-1",
			signal_date: "2026-03-20",
			intended_trade_date: "2026-03-23",
			clock_as_of_date: "2026-03-20",
			clock_phase: "POST_CLOSE",
			recompute_semantics_note: "note",
			original_max_lake_generation_id: 10,
			current_max_lake_generation_id: 14,
			referenced_datasets: ["eq_bar_daily", "fin_statement_vintages"],
			changed_candidate_datasets: ["fin_statement_vintages"],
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
			removed_items: [],
			reweighted_items: [],
			has_material_diff: true,
			max_abs_weight_delta: 0.5,
			original_item_count: 1,
			recomputed_item_count: 2,
			data_lineage_summary: {
				aligned_business_date: "2026-03-20",
				max_lake_generation_id: 14,
				referenced_dataset_count: 2,
				authority_tiers: ["statutory_exchange"],
				emergency_provenance_datasets: [],
				emergency_provenance_sources: [],
				degraded_datasets: [],
				has_core_degradation: false,
				macro_carry_forward_days: null,
			},
		});
		expect(vm.strategyId).toBe("strat-fin");
		expect(vm.addedItems[0]?.ticker).toBe("600519.SH");
		expect(vm.dataLineageSummary?.maxLakeGenerationId).toBe(14);
	});

	it("resolves effective diff strategy ID without sticking to absent strategies", () => {
		expect(
			resolveEffectiveDiffStrategyId({
				selectedStrategyId: "strat-a",
				strategyFilter: "strat-b",
				availableOptions: [{ id: "strat-a" }, { id: "strat-b" }],
			}),
		).toBe("strat-a");

		expect(
			resolveEffectiveDiffStrategyId({
				selectedStrategyId: "strat-a",
				strategyFilter: "strat-b",
				availableOptions: [{ id: "strat-b" }],
			}),
		).toBe("strat-b");

		expect(
			resolveEffectiveDiffStrategyId({
				selectedStrategyId: "",
				strategyFilter: "strat-b",
				availableOptions: [{ id: "strat-a" }, { id: "strat-b" }],
			}),
		).toBe("strat-b");

		expect(
			resolveEffectiveDiffStrategyId({
				selectedStrategyId: "",
				strategyFilter: "portfolio:p1",
				availableOptions: [{ id: "strat-a" }],
			}),
		).toBe("strat-a");
	});

	it("maps today signals lineage safely when payload is undefined", () => {
		expect(mapTodaySignalsLineageDtoToViewModel(undefined)).toEqual({
			aggregateSummary: null,
			strategies: [],
		});
	});
});
