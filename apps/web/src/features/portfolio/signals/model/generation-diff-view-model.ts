import type { DataLineageSummaryViewModel } from "@/components/data";
import { mapDataLineageDtoToViewModel } from "@/entities/query-clock";
import type {
	GenerationDiffItemResponse,
	StrategyGenerationDiffResponse,
	TodaySignalsResponse,
} from "../../api/signals";

export interface GenerationDiffItemViewModel {
	readonly instrumentId: number;
	readonly ticker: string;
	readonly name: string;
	readonly industry: string;
	readonly originalWeight: number;
	readonly recomputedWeight: number;
	readonly weightDelta: number;
	readonly originalDirection: "buy" | "sell" | "hold" | null;
	readonly recomputedDirection: "buy" | "sell" | "hold" | null;
	readonly originalRank: number | null;
	readonly recomputedRank: number | null;
}

export interface StrategyGenerationDiffViewModel {
	readonly strategyId: string;
	readonly strategyName: string;
	readonly strategyVersion: number;
	readonly originalPackageId: string;
	readonly signalDate: string;
	readonly intendedTradeDate: string;
	readonly clockAsOfDate: string;
	readonly clockPhase: "PRE_OPEN" | "POST_CLOSE";
	readonly recomputeSemanticsNote: string;
	readonly originalMaxLakeGenerationId: number;
	readonly currentMaxLakeGenerationId: number;
	readonly referencedDatasets: readonly string[];
	readonly changedCandidateDatasets: readonly string[];
	readonly addedItems: readonly GenerationDiffItemViewModel[];
	readonly removedItems: readonly GenerationDiffItemViewModel[];
	readonly reweightedItems: readonly GenerationDiffItemViewModel[];
	readonly hasMaterialDiff: boolean;
	readonly maxAbsWeightDelta: number;
	readonly originalItemCount: number;
	readonly recomputedItemCount: number;
	readonly dataLineageSummary: DataLineageSummaryViewModel | null;
}

export interface StrategyLineageOptionViewModel {
	readonly id: string;
	readonly name: string;
	readonly summary: DataLineageSummaryViewModel | null;
}

export interface TodaySignalsLineageViewModel {
	readonly aggregateSummary: DataLineageSummaryViewModel | null;
	readonly strategies: readonly StrategyLineageOptionViewModel[];
}

function mapDiffItemDtoToViewModel(raw: GenerationDiffItemResponse): GenerationDiffItemViewModel {
	return {
		instrumentId: raw.instrument_id,
		ticker: raw.ticker,
		name: raw.name,
		industry: raw.industry,
		originalWeight: raw.original_weight,
		recomputedWeight: raw.recomputed_weight,
		weightDelta: raw.weight_delta,
		originalDirection: raw.original_direction ?? null,
		recomputedDirection: raw.recomputed_direction ?? null,
		originalRank: raw.original_rank ?? null,
		recomputedRank: raw.recomputed_rank ?? null,
	};
}

export function mapStrategyGenerationDiffDtoToViewModel(
	raw: StrategyGenerationDiffResponse,
): StrategyGenerationDiffViewModel {
	return {
		strategyId: raw.strategy_id,
		strategyName: raw.strategy_name,
		strategyVersion: raw.strategy_version,
		originalPackageId: raw.original_package_id,
		signalDate: raw.signal_date,
		intendedTradeDate: raw.intended_trade_date,
		clockAsOfDate: raw.clock_as_of_date,
		clockPhase: raw.clock_phase,
		recomputeSemanticsNote: raw.recompute_semantics_note,
		originalMaxLakeGenerationId: raw.original_max_lake_generation_id,
		currentMaxLakeGenerationId: raw.current_max_lake_generation_id,
		referencedDatasets: raw.referenced_datasets ?? [],
		changedCandidateDatasets: raw.changed_candidate_datasets ?? [],
		addedItems: (raw.added_items ?? []).map(mapDiffItemDtoToViewModel),
		removedItems: (raw.removed_items ?? []).map(mapDiffItemDtoToViewModel),
		reweightedItems: (raw.reweighted_items ?? []).map(mapDiffItemDtoToViewModel),
		hasMaterialDiff: raw.has_material_diff,
		maxAbsWeightDelta: raw.max_abs_weight_delta,
		originalItemCount: raw.original_item_count,
		recomputedItemCount: raw.recomputed_item_count,
		dataLineageSummary: mapDataLineageDtoToViewModel(raw.data_lineage_summary),
	};
}

export function mapTodaySignalsLineageDtoToViewModel(
	raw: Pick<TodaySignalsResponse, "data_lineage_summary" | "strategy_lineage_summaries"> | undefined,
): TodaySignalsLineageViewModel {
	if (!raw) {
		return { aggregateSummary: null, strategies: [] };
	}
	return {
		aggregateSummary: mapDataLineageDtoToViewModel(raw.data_lineage_summary),
		strategies: (raw.strategy_lineage_summaries ?? []).map((entry) => ({
			id: entry.strategy_id,
			name: entry.strategy_name,
			summary: mapDataLineageDtoToViewModel(entry.summary),
		})),
	};
}

export function resolveEffectiveDiffStrategyId(params: {
	readonly selectedStrategyId: string;
	readonly strategyFilter: string;
	readonly availableOptions: readonly { readonly id: string }[];
}): string {
	const availableIds = new Set(params.availableOptions.map((o) => o.id));
	if (params.selectedStrategyId && availableIds.has(params.selectedStrategyId)) {
		return params.selectedStrategyId;
	}
	if (
		params.strategyFilter &&
		!params.strategyFilter.startsWith("portfolio:") &&
		availableIds.has(params.strategyFilter)
	) {
		return params.strategyFilter;
	}
	return params.availableOptions[0]?.id ?? "";
}
