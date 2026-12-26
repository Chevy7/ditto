import type { components } from "@/api/generated/schema";
import { apiClient } from "@/api/transport";
import type { LotDiscretizationViewModel } from "@/components/data";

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
export type LotDiagnosticsRequest = components["schemas"]["LotDiagnosticsRequest"];
export type LotDiscretizationDiagnosticsResponse = components["schemas"]["LotDiscretizationDiagnosticsResponse"];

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
	readonly asOfDate?: string | undefined;
	readonly phase?: "PRE_OPEN" | "POST_CLOSE" | undefined;
	readonly signalDate: string;
	readonly manualAccountId?: string | undefined;
	readonly paperAccountId?: string | undefined;
	readonly strategyId?: string | undefined;
}): Promise<TodaySignalsResponse> {
	return apiClient.get("/api/v1/portfolio/signals/today", {
		params: {
			query: {
				signal_date: params.signalDate,
				...(params.asOfDate ? { as_of_date: params.asOfDate, phase: params.phase ?? "POST_CLOSE" } : {}),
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

export async function deleteSignalVeto(params: {
	readonly signalDate: string;
	readonly instrumentId: number;
	readonly accountId?: string | undefined;
	readonly signalId?: string | undefined;
	readonly strategyId?: string | undefined;
}): Promise<{ readonly deleted: boolean; readonly deleted_id: string }> {
	return apiClient.delete("/api/v1/portfolio/signals/veto", {
		params: {
			query: {
				signal_date: params.signalDate,
				instrument_id: params.instrumentId,
				...(params.accountId ? { account_id: params.accountId } : {}),
				signal_id: params.signalId ?? "",
				strategy_id: params.strategyId ?? "",
			},
		},
	});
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

export async function diagnoseSignalBasketLots(
	body: LotDiagnosticsRequest,
	signal?: AbortSignal,
): Promise<LotDiscretizationDiagnosticsResponse> {
	return apiClient.post("/api/v1/portfolio/signals/lot-diagnostics", {
		body,
		...(signal ? { signal } : {}),
	});
}

export function adaptLotDiagnosticsToViewModel(dto: LotDiscretizationDiagnosticsResponse): LotDiscretizationViewModel {
	return {
		accountNavCny: dto.account_nav_cny,
		maxSingleWeight: dto.max_single_weight,
		targetCount: dto.target_count,
		realizedCount: dto.realized_count,
		excludedOverCapCount: dto.excluded_over_cap_count,
		truncatedToZeroCount: dto.truncated_to_zero_count,
		l1TruncationErrorRate: dto.l1_truncation_error_rate,
		idleCashDragRate: dto.idle_cash_drag_rate,
		isAdjustmentRecommended: dto.is_adjustment_recommended,
		recommendedMaxPositions: dto.recommended_max_positions ?? null,
		recommendedEtfTickers: dto.recommended_etf_tickers ?? [],
		adviceSummary: dto.advice_summary ?? null,
	};
}

export async function fetchStrategyGenerationDiff(
	params: {
		readonly strategyId: string;
		readonly signalDate?: string | undefined;
	},
	signal?: AbortSignal,
): Promise<StrategyGenerationDiffResponse> {
	return apiClient.get("/api/v1/portfolio/signals/generation-diff", {
		params: {
			query: {
				strategy_id: params.strategyId,
				...(params.signalDate ? { signal_date: params.signalDate } : {}),
			},
		},
		...(signal ? { signal } : {}),
	});
}
