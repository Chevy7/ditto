import type { components } from "@/api/generated/schema";
import { apiClient } from "@/api/transport";

export type SignalPlanDetailResponse = components["schemas"]["SignalPlanDetailResponse"];
export type SignalPlanFillLegResponse = components["schemas"]["SignalPlanFillLegResponse"];
export type SignalPlanProgressResponse = components["schemas"]["SignalPlanProgressResponse"];
export type ConfirmedPendingLegResponse = components["schemas"]["ConfirmedPendingLegResponse"];
export type SignalPlanSideLiteral = components["schemas"]["SignalPlanSideLiteral"];
export type SignalPlanStatusLiteral = components["schemas"]["SignalPlanStatusLiteral"];
export type UpsertSignalPlanRequest = components["schemas"]["UpsertSignalPlanRequest"];
export type ConfirmSignalPlanLegRequest = components["schemas"]["ConfirmSignalPlanLegRequest"];
export type WithdrawSignalPlanConfirmResponse = components["schemas"]["WithdrawSignalPlanConfirmResponse"];
export type BookSignalPlanLegRequest = components["schemas"]["BookSignalPlanLegRequest"];
export type BookSignalPlanLegResponse = components["schemas"]["BookSignalPlanLegResponse"];
export type UndoLastSignalPlanLegRequest = components["schemas"]["UndoLastSignalPlanLegRequest"];
export type UndoLastSignalPlanLegResponse = components["schemas"]["UndoLastSignalPlanLegResponse"];
export type RestoredLegDraftResponse = components["schemas"]["RestoredLegDraftResponse"];
export type BatchSignalItemRequest = components["schemas"]["BatchSignalItemRequest"];
export type BatchHoldingRequest = components["schemas"]["BatchHoldingRequest"];
export type BatchSimulateRequest = components["schemas"]["BatchSimulateRequest"];
export type BatchSimulateResponse = components["schemas"]["BatchSimulateResponse"];
export type LeaveOneOutCashOptionResponse = components["schemas"]["LeaveOneOutCashOptionResponse"];
export type SinglePositionRiskCheckResponse = components["schemas"]["SinglePositionRiskCheckResponse"];
export type IndustryExposureDeltaResponse = components["schemas"]["IndustryExposureDeltaResponse"];
export type SameOriginComparisonResponse = components["schemas"]["SameOriginComparisonResponse"];
export type MutuallyExclusiveScenarioLegResponse = components["schemas"]["MutuallyExclusiveScenarioLegResponse"];
export type VetoPreviewModeLiteral = components["schemas"]["VetoPreviewModeLiteral"];
export type VetoPreviewRequest = components["schemas"]["VetoPreviewRequest"];
export type VetoPreviewResponse = components["schemas"]["VetoPreviewResponse"];
export type OrderDraftBatchResponse = components["schemas"]["OrderDraftBatchResponse"];
export type SaveOrderDraftBatchRequest = components["schemas"]["SaveOrderDraftBatchRequest"];

export interface ListSignalPlansParams {
	readonly accountId?: string | undefined;
	readonly signalDate?: string | undefined;
	readonly instrumentId?: number | undefined;
	readonly status?: SignalPlanStatusLiteral | undefined;
}

export interface ListOrderDraftBatchesParams {
	readonly accountId?: string | undefined;
	readonly signalDate?: string | undefined;
	readonly limit?: number | undefined;
}

export const signalPlanKeys = {
	all: ["signal-plans"] as const,
	list: (params: ListSignalPlansParams = {}) => [...signalPlanKeys.all, "list", params] as const,
	batches: (params: ListOrderDraftBatchesParams = {}) => [...signalPlanKeys.all, "batches", params] as const,
};

export type UpsertSignalPlanInput = Omit<UpsertSignalPlanRequest, "status"> & {
	readonly status?: UpsertSignalPlanRequest["status"] | undefined;
};
export type DeleteReceipt = components["schemas"]["DeleteReceipt"];

export type BookSignalPlanLegInput = Omit<BookSignalPlanLegRequest, "fees" | "tax" | "note"> & {
	readonly fees?: BookSignalPlanLegRequest["fees"] | undefined;
	readonly tax?: BookSignalPlanLegRequest["tax"] | undefined;
	readonly note?: BookSignalPlanLegRequest["note"] | undefined;
	readonly idempotency_key?: string | undefined;
};
export type UndoLastSignalPlanLegInput = Partial<UndoLastSignalPlanLegRequest> & {
	readonly idempotency_key?: string | undefined;
};
export type BatchSimulateInput = Omit<BatchSimulateRequest, "max_industry_weight" | "single_risk_1r_budget_rate"> & {
	readonly max_industry_weight?: number | undefined;
	readonly single_risk_1r_budget_rate?: number | undefined;
};
export type VetoPreviewInput = Omit<VetoPreviewRequest, "max_industry_weight" | "single_risk_1r_budget_rate"> & {
	readonly max_industry_weight?: number | undefined;
	readonly single_risk_1r_budget_rate?: number | undefined;
};

export interface FormatPlanProgressInput {
	readonly planned_shares: number;
	readonly booked_shares: number;
	readonly confirmed_pending_shares: number;
	readonly remaining_shares: number;
	readonly status: string;
	readonly progress_label: string;
}

/**
 * Canonical 7-view short progress label (`待登记 200 股` / `已登记 400 / 700 股 · 余 300 股`).
 * Always surfaces unbooked confirmed_pending first so traders never mistake it for booked ledger state.
 */
export function formatPlanProgressShort(progress: FormatPlanProgressInput): string {
	if (progress.status === "vetoed") return "已否决";
	if (progress.confirmed_pending_shares > 0) {
		if (progress.booked_shares > 0) {
			return `待登记 ${progress.confirmed_pending_shares} 股 · 已登记 ${progress.booked_shares} / ${progress.planned_shares} 股`;
		}
		return `待登记 ${progress.confirmed_pending_shares} 股`;
	}
	if (progress.booked_shares > 0 && progress.remaining_shares > 0) {
		return `已登记 ${progress.booked_shares} / ${progress.planned_shares} 股 · 余 ${progress.remaining_shares} 股`;
	}
	if (progress.booked_shares >= progress.planned_shares && progress.planned_shares > 0) {
		return `已全额登记 ${progress.booked_shares} / ${progress.planned_shares} 股`;
	}
	return progress.progress_label || `计划 ${progress.planned_shares} 股`;
}

export async function listSignalPlans(
	params: ListSignalPlansParams = {},
): Promise<readonly SignalPlanDetailResponse[]> {
	const data = await apiClient.get("/api/v1/portfolio/signal-plans", {
		params: {
			query: {
				...(params.accountId ? { account_id: params.accountId } : {}),
				...(params.signalDate ? { signal_date: params.signalDate } : {}),
				...(params.instrumentId !== undefined ? { instrument_id: params.instrumentId } : {}),
				...(params.status ? { status: params.status } : {}),
			},
		},
	});
	return data.plans;
}

export async function upsertSignalPlan(body: UpsertSignalPlanInput): Promise<SignalPlanDetailResponse> {
	return apiClient.post("/api/v1/portfolio/signal-plans", {
		body: { status: "pending", ...body } as UpsertSignalPlanRequest,
	});
}

export async function confirmSignalPlanLeg(
	planId: string,
	body: ConfirmSignalPlanLegRequest,
): Promise<SignalPlanDetailResponse> {
	return apiClient.post("/api/v1/portfolio/signal-plans/{plan_id}/confirm", {
		params: { path: { plan_id: planId } },
		body,
	});
}

export async function withdrawSignalPlanConfirm(planId: string): Promise<WithdrawSignalPlanConfirmResponse> {
	return apiClient.post("/api/v1/portfolio/signal-plans/{plan_id}/withdraw-confirm", {
		params: { path: { plan_id: planId } },
	});
}

export async function bookSignalPlanLeg(
	planId: string,
	body?: BookSignalPlanLegInput,
): Promise<BookSignalPlanLegResponse> {
	const { idempotency_key: idempotencyKey, ...rest } = body ?? {};
	return apiClient.post("/api/v1/portfolio/signal-plans/{plan_id}/book", {
		params: {
			path: { plan_id: planId },
			...(idempotencyKey ? { header: { "Idempotency-Key": idempotencyKey } } : {}),
		},
		body: body ? ({ fees: 0, tax: 0, note: "", ...rest } as BookSignalPlanLegRequest) : null,
	});
}

export async function undoLastSignalPlanLeg(
	planId: string,
	body?: UndoLastSignalPlanLegInput,
): Promise<UndoLastSignalPlanLegResponse> {
	const { idempotency_key: idempotencyKey, ...rest } = body ?? {};
	return apiClient.post("/api/v1/portfolio/signal-plans/{plan_id}/undo-last-leg", {
		params: {
			path: { plan_id: planId },
			...(idempotencyKey ? { header: { "Idempotency-Key": idempotencyKey } } : {}),
		},
		body: body ? ({ actor: "trader", note: "", ...rest } as UndoLastSignalPlanLegRequest) : null,
	});
}

export async function vetoSignalPlan(planId: string): Promise<SignalPlanDetailResponse> {
	return apiClient.post("/api/v1/portfolio/signal-plans/{plan_id}/veto", {
		params: { path: { plan_id: planId } },
	});
}

export async function unvetoSignalPlan(planId: string): Promise<SignalPlanDetailResponse> {
	return apiClient.post("/api/v1/portfolio/signal-plans/{plan_id}/unveto", {
		params: { path: { plan_id: planId } },
	});
}

export async function deleteSignalPlan(planId: string): Promise<DeleteReceipt> {
	return apiClient.delete("/api/v1/portfolio/signal-plans/{plan_id}", {
		params: { path: { plan_id: planId } },
	});
}

export async function batchSimulateSignals(body: BatchSimulateInput): Promise<BatchSimulateResponse> {
	return apiClient.post("/api/v1/portfolio/signals/batch-simulate", {
		body: { max_industry_weight: 0.3, single_risk_1r_budget_rate: 0.01, ...body } as BatchSimulateRequest,
	});
}

export async function previewSignalVeto(body: VetoPreviewInput): Promise<VetoPreviewResponse> {
	return apiClient.post("/api/v1/portfolio/signals/veto/preview", {
		body: { max_industry_weight: 0.3, single_risk_1r_budget_rate: 0.01, ...body } as VetoPreviewRequest,
	});
}

export async function listOrderDraftBatches(
	params: ListOrderDraftBatchesParams = {},
): Promise<readonly OrderDraftBatchResponse[]> {
	const data = await apiClient.get("/api/v1/portfolio/order-draft-batches", {
		params: {
			query: {
				...(params.accountId ? { account_id: params.accountId } : {}),
				...(params.signalDate ? { signal_date: params.signalDate } : {}),
				...(params.limit !== undefined ? { limit: params.limit } : {}),
			},
		},
	});
	return data.batches;
}

export async function saveOrderDraftBatch(body: SaveOrderDraftBatchRequest): Promise<OrderDraftBatchResponse> {
	return apiClient.post("/api/v1/portfolio/order-draft-batches", { body });
}
