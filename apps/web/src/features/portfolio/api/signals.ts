import type { components } from "@/api/generated/schema";
import { apiClient } from "@/api/transport";
import { adaptDataLineageSummary, type DataLineageSummaryViewModel } from "@/components/data";

export type TodaySignalRowResponse = components["schemas"]["TodaySignalRowResponse"];
export type TodaySignalsResponse = components["schemas"]["TodaySignalsResponse"];
export type DataLineageSummaryResponse = components["schemas"]["DataLineageSummaryResponse"];
export type StrategyDataLineageSummaryResponse = components["schemas"]["StrategyDataLineageSummaryResponse"];
export type StrategyGenerationDiffResponse = components["schemas"]["StrategyGenerationDiffResponse"];
export type GenerationDiffItemResponse = components["schemas"]["GenerationDiffItemResponse"];
export type PreTrade1RRequest = components["schemas"]["PreTrade1RRequest"];
export type PreTrade1RResponse = components["schemas"]["PreTrade1RResponse"];
export type RecordSignalVetoRequest = components["schemas"]["RecordSignalVetoRequest"];
export type SignalVetoResponse = components["schemas"]["SignalVetoResponse"];
export type PreOpenCheckRequest = components["schemas"]["PreOpenCheckRequest"];
export type PreOpenCheckResponse = components["schemas"]["PreOpenCheckResponse"];
export type PreOpenCheckItemResponse = components["schemas"]["PreOpenCheckItemResponse"];
export type PrecheckVerdictLiteral = components["schemas"]["PrecheckVerdictLiteral"];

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

function adaptDiffItem(raw: GenerationDiffItemResponse): GenerationDiffItemViewModel {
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

export function adaptStrategyGenerationDiff(raw: StrategyGenerationDiffResponse): StrategyGenerationDiffViewModel {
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
		addedItems: (raw.added_items ?? []).map(adaptDiffItem),
		removedItems: (raw.removed_items ?? []).map(adaptDiffItem),
		reweightedItems: (raw.reweighted_items ?? []).map(adaptDiffItem),
		hasMaterialDiff: raw.has_material_diff,
		maxAbsWeightDelta: raw.max_abs_weight_delta,
		originalItemCount: raw.original_item_count,
		recomputedItemCount: raw.recomputed_item_count,
		dataLineageSummary: adaptDataLineageSummary(raw.data_lineage_summary),
	};
}

export const signalsKeys = {
	all: ["portfolio-signals-v2"] as const,
	today: (params: {
		readonly signalDate: string;
		readonly manualAccountId?: string | undefined;
		readonly paperAccountId?: string | undefined;
		readonly strategyId?: string | undefined;
	}) => [...signalsKeys.all, "today", params] as const,
	vetoes: (params?: { readonly startDate?: string | undefined; readonly endDate?: string | undefined }) =>
		[...signalsKeys.all, "vetoes", params ?? {}] as const,
	generationDiff: (params: { readonly strategyId: string; readonly signalDate?: string | undefined }) =>
		[...signalsKeys.all, "generation-diff", params] as const,
};

export async function fetchTodaySignals(params: {
	readonly signalDate: string;
	readonly manualAccountId?: string | undefined;
	readonly paperAccountId?: string | undefined;
	readonly strategyId?: string | undefined;
}): Promise<TodaySignalsResponse> {
	return apiClient.get("/api/v1/portfolio/signals/today", {
		params: {
			query: {
				signal_date: params.signalDate,
				...(params.manualAccountId ? { manual_account_id: params.manualAccountId } : {}),
				...(params.paperAccountId ? { paper_account_id: params.paperAccountId } : {}),
				...(params.strategyId ? { strategy_id: params.strategyId } : {}),
			},
		},
	});
}

export async function sizePreTrade1R(body: PreTrade1RRequest): Promise<PreTrade1RResponse> {
	return apiClient.post("/api/v1/portfolio/signals/size-1r", { body });
}

export async function recordSignalVeto(body: RecordSignalVetoRequest): Promise<SignalVetoResponse> {
	return apiClient.post("/api/v1/portfolio/signals/veto", { body });
}

export async function fetchSignalVetoes(params?: {
	readonly startDate?: string | undefined;
	readonly endDate?: string | undefined;
	readonly strategyId?: string | undefined;
	readonly accountId?: string | undefined;
	readonly limit?: number | undefined;
}): Promise<readonly SignalVetoResponse[]> {
	const data = await apiClient.get("/api/v1/portfolio/signals/vetoes", {
		params: {
			query: {
				...(params?.startDate ? { start_date: params.startDate } : {}),
				...(params?.endDate ? { end_date: params.endDate } : {}),
				...(params?.strategyId ? { strategy_id: params.strategyId } : {}),
				...(params?.accountId ? { account_id: params.accountId } : {}),
				...(params?.limit !== undefined ? { limit: params.limit } : {}),
			},
		},
	});
	return data.vetoes;
}

export async function runSignalsPreOpenCheck(
	body: PreOpenCheckRequest,
	signal?: AbortSignal,
): Promise<PreOpenCheckResponse> {
	return apiClient.post("/api/v1/portfolio/signals/pre-open-check", {
		body,
		...(signal ? { signal } : {}),
	});
}

export async function fetchStrategyGenerationDiff(
	params: {
		readonly strategyId: string;
		readonly signalDate?: string | undefined;
	},
	signal?: AbortSignal,
): Promise<StrategyGenerationDiffViewModel> {
	const raw = await apiClient.get("/api/v1/portfolio/signals/generation-diff", {
		params: {
			query: {
				strategy_id: params.strategyId,
				...(params.signalDate ? { signal_date: params.signalDate } : {}),
			},
		},
		...(signal ? { signal } : {}),
	});
	return adaptStrategyGenerationDiff(raw);
}
