import type { components } from "@/api/generated/schema";
import { apiClient } from "@/api/transport";
import { isValidIsoCalendarDate } from "@/lib/iso-calendar-date";
import { QuantDecimal } from "@/lib/quant-decimal";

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
	readonly valuation?:
		| {
				readonly asOfDate: string;
				readonly phase: "PRE_OPEN" | "POST_CLOSE";
				readonly historical: boolean;
				/** Undefined requests verification from the journal. Null means the supplied snapshot was unverifiable. */
				readonly ledgerHash?: string | null | undefined;
		  }
		| undefined;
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
export type BatchSignalItemInput = Omit<BatchSignalItemRequest, "exclude_unconfirmed_remaining"> & {
	readonly exclude_unconfirmed_remaining?: boolean | undefined;
};
export type BatchSimulateInput = Omit<
	BatchSimulateRequest,
	"max_industry_weight" | "single_risk_1r_budget_rate" | "items" | "starting_cash" | "total_equity" | "phase"
> & {
	readonly max_industry_weight?: number | undefined;
	readonly single_risk_1r_budget_rate?: number | undefined;
	readonly starting_cash?: number | null | undefined;
	readonly total_equity?: number | null | undefined;
	readonly phase?: BatchSimulateRequest["phase"] | undefined;
	readonly items: readonly BatchSignalItemInput[];
};
export type VetoPreviewInput = Omit<
	VetoPreviewRequest,
	| "max_industry_weight"
	| "single_risk_1r_budget_rate"
	| "target"
	| "batch_items"
	| "starting_cash"
	| "total_equity"
	| "phase"
> & {
	readonly max_industry_weight?: number | undefined;
	readonly single_risk_1r_budget_rate?: number | undefined;
	readonly starting_cash?: number | null | undefined;
	readonly total_equity?: number | null | undefined;
	readonly phase?: VetoPreviewRequest["phase"] | undefined;
	readonly target: BatchSignalItemInput;
	readonly batch_items: readonly BatchSignalItemInput[];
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

// The plan store preserves microseconds. Date.parse alone truncates a revision just after the cutoff.
function planInstantMicros(value: string): bigint | null {
	const match = /^(\d{4}-\d{2}-\d{2}T(?:[01]\d|2[0-3]):[0-5]\d:[0-5]\d)(?:\.(\d{1,6}))?(Z|[+-]\d{2}:\d{2})$/.exec(
		value,
	);
	if (!match || !isValidIsoCalendarDate(value.slice(0, 10))) return null;
	const millis = Date.parse(`${match[1]}${match[3]}`);
	return Number.isFinite(millis) ? BigInt(millis) * 1000n + BigInt((match[2] ?? "").padEnd(6, "0")) : null;
}

export async function listSignalPlans(
	params: ListSignalPlansParams = {},
	signal?: AbortSignal,
): Promise<readonly SignalPlanDetailResponse[]> {
	const { accountId, valuation } = params;
	let ledgerHash = valuation?.ledgerHash;
	// Today has no ledger snapshot. Compare the plan projection against the visible
	// historical events, never against the revision of the complete journal.
	if (ledgerHash === null) throw new Error("无法核对历史账本");
	// Cross-account screening can verify plan versions only. It must hide ledger progress.
	if (valuation?.historical && accountId && !ledgerHash) {
		const { snapshot } = await apiClient.get("/api/v1/portfolio/accounts/{account_id}/ledger", {
			...(signal ? { signal } : {}),
			params: {
				path: { account_id: accountId },
				query: { as_of_date: valuation.asOfDate, phase: valuation.phase, ledger_view: "historical" },
			},
		});
		if (
			snapshot.account_id !== accountId ||
			snapshot.account_kind !== "manual" ||
			snapshot.as_of !== ledgerDay(valuation.asOfDate, valuation.phase === "PRE_OPEN") ||
			!snapshot.ledger_hash?.trim()
		)
			throw new Error("无法核对历史账本");
		ledgerHash = snapshot.ledger_hash;
	}
	const data = await apiClient.get("/api/v1/portfolio/signal-plans", {
		...(signal ? { signal } : {}),
		params: {
			query: {
				...(params.valuation ? { as_of_date: params.valuation.asOfDate, phase: params.valuation.phase } : {}),
				...(params.accountId ? { account_id: params.accountId } : {}),
				...(params.signalDate ? { signal_date: params.signalDate } : {}),
				...(params.instrumentId !== undefined ? { instrument_id: params.instrumentId } : {}),
				...(params.status ? { status: params.status } : {}),
			},
		},
	});
	if (
		!Array.isArray(data.plans) ||
		data.plans.some((plan) => params.accountId && plan.account_id !== params.accountId) ||
		(ledgerHash && ledgerHash !== data.ledger_hash)
	)
		throw new Error("计划与账户流水不一致，请重新核对");
	if (valuation?.historical) {
		// Mirror clock_to_shanghai_cutoff. A plan-only edit leaves the ledger hash unchanged.
		const time = valuation.phase === "PRE_OPEN" ? "09:00:00" : "20:30:00";
		const cutoff = planInstantMicros(`${valuation.asOfDate}T${time}+08:00`);
		if (cutoff === null) throw new Error("历史计划的查询时点无效，请重新选择日期");
		for (const plan of data.plans) {
			const created = planInstantMicros(plan.created_at);
			const updated = planInstantMicros(plan.updated_at);
			if (created === null || updated === null || created > updated || updated > cutoff)
				throw new Error("无法核对该时点的历史计划版本，请切换时点或返回实时核对");
		}
	}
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

export async function withdrawSignalPlanConfirm(
	planId: string,
	body: components["schemas"]["WithdrawSignalPlanConfirmRequest"],
): Promise<WithdrawSignalPlanConfirmResponse> {
	const result = await apiClient.post("/api/v1/portfolio/signal-plans/{plan_id}/withdraw-confirm", {
		body,
		params: { path: { plan_id: planId } },
	});
	if (
		result.plan?.account_id !== body.account_id ||
		result.plan.plan_id !== planId ||
		result.plan.plan_version !== body.expected_plan_version + 1 ||
		result.plan.confirmed_pending !== null ||
		!Number.isSafeInteger(result.cleared_shares) ||
		result.cleared_shares < 1
	)
		throw new Error("撤回回执与原计划不符，请重读");
	return result;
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

export async function vetoSignalPlan(
	planId: string,
	body?: {
		readonly account_id?: string | null;
		readonly expected_plan_version?: number | null;
		readonly signal_id?: string | null;
		readonly strategy_id?: string | null;
		readonly signal_weight?: number | null;
		readonly veto_reason_code?: string | null;
		readonly veto_tags?: readonly string[];
		readonly note?: string;
		readonly ticker?: string;
	},
): Promise<SignalPlanDetailResponse> {
	return apiClient.post("/api/v1/portfolio/signal-plans/{plan_id}/veto", {
		params: { path: { plan_id: planId } },
		...(body
			? {
					body: {
						note: body.note ?? "",
						ticker: body.ticker ?? "",
						...(body.account_id !== undefined ? { account_id: body.account_id } : {}),
						...(body.expected_plan_version !== undefined ? { expected_plan_version: body.expected_plan_version } : {}),
						...(body.signal_id !== undefined ? { signal_id: body.signal_id } : {}),
						...(body.strategy_id !== undefined ? { strategy_id: body.strategy_id } : {}),
						...(body.signal_weight !== undefined ? { signal_weight: body.signal_weight } : {}),
						...(body.veto_reason_code !== undefined ? { veto_reason_code: body.veto_reason_code } : {}),
						...(body.veto_tags ? { veto_tags: [...body.veto_tags] } : {}),
					},
				}
			: {}),
	});
}

export async function unvetoSignalPlan(
	planId: string,
	body?: {
		readonly account_id?: string | null;
		readonly expected_plan_version?: number | null;
	},
): Promise<SignalPlanDetailResponse> {
	return apiClient.post("/api/v1/portfolio/signal-plans/{plan_id}/unveto", {
		params: { path: { plan_id: planId } },
		...(body ? { body } : {}),
	});
}

export async function stopSignalPlanRemaining(
	planId: string,
	body: {
		readonly reason: string;
		readonly account_id?: string | null;
		readonly expected_plan_version?: number | null;
	},
): Promise<SignalPlanDetailResponse> {
	return apiClient.post("/api/v1/portfolio/signal-plans/{plan_id}/stop-remaining", {
		params: { path: { plan_id: planId } },
		body,
	});
}

export async function deleteSignalPlan(
	planId: string,
	guard: { readonly account_id: string; readonly expected_plan_version: number },
): Promise<DeleteReceipt> {
	return apiClient.delete("/api/v1/portfolio/signal-plans/{plan_id}", {
		params: { path: { plan_id: planId }, query: guard },
	});
}

function isNonNegativeDecimal(x: unknown): x is string {
	return typeof x === "string" && /^(?:0|[1-9]\d*)(?:\.\d+)?$/.test(x) && Number.isFinite(Number(x));
}

export async function batchSimulateSignals(
	body: BatchSimulateInput,
	signal?: AbortSignal,
): Promise<BatchSimulateResponse> {
	const receipt = await apiClient.post("/api/v1/portfolio/signals/batch-simulate", {
		...(signal ? { signal } : {}),
		body: {
			max_industry_weight: 0.3,
			single_risk_1r_budget_rate: 0.01,
			phase: "POST_CLOSE",
			...body,
			items: body.items.map((it) => ({ exclude_unconfirmed_remaining: false, ...it })),
		} as BatchSimulateRequest,
	});
	if (
		receipt.account_id !== (body.account_id ?? null) ||
		receipt.as_of_date !== (body.as_of_date ?? null) ||
		receipt.phase !== (body.phase ?? "POST_CLOSE") ||
		!Number.isSafeInteger(receipt.lake_generation_id) ||
		receipt.lake_generation_id < 0 ||
		(body.lake_generation_id != null && receipt.lake_generation_id !== body.lake_generation_id) ||
		(body.expected_ledger_hash != null && receipt.ledger_hash !== body.expected_ledger_hash) ||
		!Number.isFinite(receipt.starting_cash) ||
		!Number.isFinite(receipt.full_batch_cash) ||
		!Number.isFinite(receipt.baseline_confirmed_cash) ||
		!Number.isFinite(receipt.buys_first_cash) ||
		!Array.isArray(receipt.leave_one_out_cash_options) ||
		receipt.leave_one_out_cash_options.length !== body.items.length ||
		receipt.leave_one_out_cash_options.some((row, i) => {
			const src = body.items[i];
			return (
				!src ||
				row.instrument_id !== src.instrument_id ||
				row.side !== src.side ||
				(row.plan_id ?? null) !== (src.plan_id ?? null) ||
				!Number.isFinite(row.fixed_cash_delta) ||
				!Number.isFinite(row.cash_after_removing) ||
				!Number.isSafeInteger(row.removable_shares) ||
				row.removable_shares < 0
			);
		})
	)
		throw new Error("试算回执的账户、时点或余额与请求不符，请重新核对");
	if (body.order_check) {
		const check = receipt.order_check;
		if (
			!check ||
			check.signal_date !== body.order_check.signal_date ||
			!isNonNegativeDecimal(check.fee_rate) ||
			!QuantDecimal.from(check.fee_rate).eq(body.order_check.fee_rate) ||
			!Array.isArray(check.reasons) ||
			!Array.isArray(check.rows) ||
			![check.required_cash, check.pending_buy_reserve, check.shortfall].every(isNonNegativeDecimal)
		) {
			throw new Error("缺少完整的指令资格回执");
		}
		if (!check.reasons.length) {
			if (
				!check.rows.length ||
				check.rows.length !== body.items.length ||
				Number(check.shortfall) > 0 ||
				QuantDecimal.from(check.required_cash).gt(receipt.starting_cash)
			) {
				throw new Error("资金或指令数量不符");
			}
			let cost = QuantDecimal.from(check.pending_buy_reserve);
			for (const [index, row] of check.rows.entries()) {
				const item = body.items[index];
				if (
					!item ||
					row.instrument_id !== item.instrument_id ||
					row.plan_id !== (item.plan_id ?? null) ||
					row.side !== item.side ||
					!row.ticker ||
					(item.ticker && row.ticker !== item.ticker && row.ticker.split(".")[0] !== item.ticker) ||
					!Number.isSafeInteger(row.quantity) ||
					row.quantity <= 0 ||
					row.quantity !==
						(item.proposed_shares ?? (item.remaining_unconfirmed_shares ?? 0) - (item.expected_stopped_shares ?? 0)) ||
					row.quantity !== receipt.leave_one_out_cash_options[index]?.removable_shares ||
					!isNonNegativeDecimal(row.price) ||
					!isNonNegativeDecimal(row.estimated_fee) ||
					!isNonNegativeDecimal(row.price_increment) ||
					!QuantDecimal.from(row.price).eq(item.plan_price ?? 0) ||
					!(Number(row.price) > 0) ||
					!QuantDecimal.from(row.price)
						.round(row.price_increment === "0.001" ? 3 : 2)
						.eq(row.price) ||
					!["0.001", "0.01"].includes(row.price_increment) ||
					!QuantDecimal.from(row.price).mul(row.quantity).round(2).mul(check.fee_rate).round(2).eq(row.estimated_fee)
				) {
					throw new Error(`第 ${index + 1} 行与勾选指令不符`);
				}
				if (row.side === "buy")
					cost = cost.add(QuantDecimal.from(row.price).mul(row.quantity).round(2)).add(row.estimated_fee);
			}
			if (!cost.eq(check.required_cash)) throw new Error("申报金额与预留现金合计不符");
		}
	}
	return receipt;
}

export async function previewSignalVeto(body: VetoPreviewInput): Promise<VetoPreviewResponse> {
	return apiClient.post("/api/v1/portfolio/signals/veto/preview", {
		body: {
			max_industry_weight: 0.3,
			single_risk_1r_budget_rate: 0.01,
			phase: "POST_CLOSE",
			...body,
			target: { exclude_unconfirmed_remaining: false, ...body.target },
			batch_items: body.batch_items.map((it) => ({ exclude_unconfirmed_remaining: false, ...it })),
		} as VetoPreviewRequest,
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

export interface SizingPaperOption {
	readonly accountId: string;
	readonly accountName: string;
}

export interface SizingCapitalBasisResult {
	readonly status: "manual" | "paper" | "choose_paper" | "hypothetical" | "stale_account";
	readonly accountId: string | null;
	readonly accountName: string | null;
	readonly equityCny: number | null;
	readonly paperOptions: readonly SizingPaperOption[];
}

export function ledgerDay(day: string, preOpen: boolean) {
	const bound = new Date(`${day}T00:00:00Z`);
	if (preOpen) bound.setUTCDate(bound.getUTCDate() - 1);
	return bound.toISOString().slice(0, 10);
}

function checkedEquity(
	snapshot: {
		account_id: string;
		account_kind: string;
		as_of: string;
		valuation_complete: boolean;
		total_value: string;
	},
	kind: "manual" | "paper",
	accountId: string,
	clock: { day: string; preOpen: boolean },
) {
	const equity = Number(snapshot.total_value);
	if (
		snapshot.account_id !== accountId ||
		snapshot.account_kind !== kind ||
		snapshot.as_of !== ledgerDay(clock.day, clock.preOpen) ||
		!snapshot.valuation_complete ||
		!isNonNegativeDecimal(snapshot.total_value) ||
		!(equity > 0)
	) {
		throw new Error("账户、估值日或完整权益无法核对");
	}
	return equity;
}

export async function resolveSizingCapitalBasis(params: {
	readonly preferredAccountId?: string | undefined;
	readonly asOfDate?: string | null | undefined;
	readonly phase?: "PRE_OPEN" | "POST_CLOSE" | undefined;
	readonly selectedMode?: "auto" | "paper" | "hypothetical" | undefined;
	readonly selectedPaperAccountId?: string | undefined;
}): Promise<SizingCapitalBasisResult> {
	const { preferredAccountId, asOfDate, selectedMode = "auto", selectedPaperAccountId } = params;
	if (selectedMode === "hypothetical") {
		return { status: "hypothetical", accountId: null, accountName: null, equityCny: null, paperOptions: [] };
	}

	if (!asOfDate) throw new Error("缺少账户估值日");
	const asOf = asOfDate;
	const manualAccounts =
		selectedMode === "paper" ? [] : ((await apiClient.get("/api/v1/portfolio/accounts")).accounts ?? []);

	const matched = preferredAccountId
		? manualAccounts.find((a) => a.account_id === preferredAccountId)
		: manualAccounts[0];
	if (selectedMode !== "paper" && preferredAccountId && !matched) {
		return {
			status: "stale_account",
			accountId: preferredAccountId,
			accountName: null,
			equityCny: null,
			paperOptions: [],
		};
	}
	if (matched) {
		const ledger = await apiClient.get("/api/v1/portfolio/accounts/{account_id}/ledger", {
			params: {
				path: { account_id: matched.account_id },
				query: { as_of_date: asOf, phase: params.phase ?? "POST_CLOSE", mark_to_market: true },
			},
		});
		return {
			status: "manual",
			accountId: matched.account_id,
			accountName: matched.account_name,
			equityCny: checkedEquity(ledger.snapshot, "manual", matched.account_id, {
				day: asOf,
				preOpen: params.phase === "PRE_OPEN",
			}),
			paperOptions: [],
		};
	}

	const paperListPayload = await apiClient.get("/api/v1/portfolio/paper/accounts");
	const paperAccounts = paperListPayload.accounts ?? [];
	const paperOptions: SizingPaperOption[] = paperAccounts.map((a) => ({
		accountId: a.account_id,
		accountName: a.account_name,
	}));
	if (selectedMode === "paper" && selectedPaperAccountId) {
		const matchedPaper = paperAccounts.find((a) => a.account_id === selectedPaperAccountId);
		if (!matchedPaper) {
			return {
				status: "stale_account",
				accountId: selectedPaperAccountId,
				accountName: null,
				equityCny: null,
				paperOptions,
			};
		}
		const paperLedger = await apiClient.get("/api/v1/portfolio/paper/accounts/{account_id}/ledger", {
			params: {
				path: { account_id: matchedPaper.account_id },
				query: { as_of_date: asOf, phase: params.phase ?? "POST_CLOSE", mark_to_market: true },
			},
		});
		return {
			status: "paper",
			accountId: matchedPaper.account_id,
			accountName: matchedPaper.account_name,
			equityCny: checkedEquity(paperLedger.snapshot, "paper", matchedPaper.account_id, {
				day: asOf,
				preOpen: params.phase === "PRE_OPEN",
			}),
			paperOptions,
		};
	}

	return {
		status: selectedMode === "paper" ? "choose_paper" : "hypothetical",
		accountId: null,
		accountName: null,
		equityCny: null,
		paperOptions,
	};
}

export async function saveOrderDraftBatch(body: SaveOrderDraftBatchRequest): Promise<OrderDraftBatchResponse> {
	return apiClient.post("/api/v1/portfolio/order-draft-batches", { body });
}
