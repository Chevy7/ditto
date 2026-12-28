import type { components } from "@/api/generated/schema";
import type { PageAction } from "@/api/operation-result";
import { apiClient } from "@/api/transport";
import { isManualEventHash, matchesEvent, matchesPostingReceipt, requireLiveManualAccount } from "@/entities/account";
import {
	type AccountCatalogEntry,
	CONSOLIDATED_MANUAL_ACCOUNT_ID,
	type CorrectManualEventRequest,
	type CreateManualAccountRequest,
	isConsolidatedManualAccountId,
	type ManualAccountHistory,
	type ManualAccountLedger,
	type ManualAccountReceipt,
	type ManualEventRequest,
	type ManualHistoryQueryIdentity,
	type ReverseManualEventRequest,
} from "./account-models";

export {
	type AccountCatalogEntry,
	type AccountPositionSnapshot,
	type CashFlowDecomposition,
	CONSOLIDATED_MANUAL_ACCOUNT_ID,
	type CorrectManualEventRequest,
	type CreateManualAccountRequest,
	isConsolidatedManualAccountId,
	type ManualAccount,
	type ManualAccountEvent,
	type ManualAccountHistory,
	type ManualAccountLedger,
	type ManualAccountReceipt,
	type ManualBusinessEventType,
	type ManualEventRequest,
	type ManualFlowPosition,
	type ManualHistoryQueryIdentity,
	type ManualLedgerRevision,
	type ReverseManualEventRequest,
} from "./account-models";

export type ReversalPreviewResponse = components["schemas"]["ReversalPreviewResponse"];
export type CsvImportResponse = components["schemas"]["CsvImportResponse"];
export type ManualAttachmentResponse = components["schemas"]["ManualAttachmentResponse"];
export type StatementParserFormat = components["schemas"]["PreviewStatementImportRequest"]["parser_format"];
export type PreviewStatementImportRequest = components["schemas"]["PreviewStatementImportRequest"];
export type StatementImportPreviewResponse = components["schemas"]["StatementImportPreviewResponse"];
export type StatementPreviewRowResponse = components["schemas"]["StatementPreviewRowResponse"];
export type ReconcileAccountSnapshotRequest = components["schemas"]["ReconcileAccountSnapshotRequest"];
export type AccountSnapshotReconciliationResponse = components["schemas"]["AccountSnapshotReconciliationResponse"];
export type PositionReconciliationDiffResponse = components["schemas"]["PositionReconciliationDiffResponse"];
export type ReconciliationAdjustmentDraftResponse = components["schemas"]["ReconciliationAdjustmentDraftResponse"];

export interface ManualStatementImportBody {
	readonly expected_ledger_hash?: string;
	readonly csv_text?: string | null;
	readonly content_base64?: string | null;
	readonly parser_format?: StatementParserFormat;
	readonly merge_same_order?: boolean;
	readonly actor?: string;
	readonly batch_id?: string | null;
}

export async function createManualAccount(body: CreateManualAccountRequest): Promise<ManualAccountReceipt> {
	requireLiveManualAccount(body.account_id);
	return await apiClient.post("/api/v1/portfolio/accounts", { body });
}

export async function fetchManualAccounts(): Promise<readonly AccountCatalogEntry[]> {
	const payload = await apiClient.get("/api/v1/portfolio/accounts");
	return payload.accounts;
}

export async function fetchManualAccountsCatalog(
	options: { readonly includeConsolidated?: boolean | undefined } = {},
): Promise<readonly AccountCatalogEntry[]> {
	const payload = options.includeConsolidated
		? await apiClient.get("/api/v1/portfolio/accounts", {
				params: { query: { include_consolidated: true } },
			})
		: await apiClient.get("/api/v1/portfolio/accounts");
	return payload.accounts;
}

export async function fetchManualAccountLedger(
	accountId: string,
	asOf: string,
	recordedThrough?: string,
	options?: {
		readonly consolidatedManual?: boolean | undefined;
		readonly markToMarket?: boolean;
		readonly ledgerView?: "working" | "historical";
		readonly phase?: "PRE_OPEN" | "POST_CLOSE";
	},
): Promise<ManualAccountLedger> {
	const consolidated = Boolean(options?.consolidatedManual) || isConsolidatedManualAccountId(accountId);
	const resolvedAccountId = consolidated ? CONSOLIDATED_MANUAL_ACCOUNT_ID : accountId;
	return await apiClient.get("/api/v1/portfolio/accounts/{account_id}/ledger", {
		params: {
			path: { account_id: resolvedAccountId },
			query: {
				as_of_date: asOf,
				...(options?.ledgerView ? { ledger_view: options.ledgerView } : {}),
				...(options?.phase ? { phase: options.phase } : {}),
				...(options?.markToMarket ? { mark_to_market: true } : {}),
				...(recordedThrough ? { recorded_through: recordedThrough } : {}),
				...(consolidated ? { consolidated_manual: true } : {}),
			},
		},
	});
}

export async function fetchManualAccountHistory(
	accountId: string,
	identity: ManualHistoryQueryIdentity,
	options?: { readonly consolidatedManual?: boolean | undefined },
): Promise<ManualAccountHistory> {
	const consolidated = Boolean(options?.consolidatedManual) || isConsolidatedManualAccountId(accountId);
	const resolvedAccountId = consolidated ? CONSOLIDATED_MANUAL_ACCOUNT_ID : accountId;
	return await apiClient.get("/api/v1/portfolio/accounts/{account_id}/history", {
		params: {
			path: { account_id: resolvedAccountId },
			query: {
				start_date: identity.start_date,
				...(identity.as_of_date ? { as_of_date: identity.as_of_date } : {}),
				end_date: identity.end_date,
				data_version_ids: [...identity.data_version_ids],
				ledger_event_count: identity.ledger_event_count,
				ledger_hash: identity.ledger_hash,
				...(identity.phase ? { phase: identity.phase } : {}),
				...(consolidated ? { consolidated_manual: true } : {}),
			},
		},
	});
}

export { matchesEvent };

export function postedEvent(accountId: string, receipt: ManualAccountReceipt, key: string) {
	const event = receipt.event;
	if (
		!matchesPostingReceipt(accountId, receipt) ||
		!event ||
		event.account_id !== accountId ||
		!event.event_id?.trim() ||
		!isManualEventHash(event.event_hash) ||
		event.idempotency_key !== key
	)
		throw new Error("入账回执与原请求不符");
	return event;
}

export async function recordManualAccountEvent(
	accountId: string,
	body: ManualEventRequest,
	action?: PageAction,
): Promise<ManualAccountReceipt> {
	requireLiveManualAccount(accountId);
	const { idempotency_key, ...payload } = body;
	const receipt = await apiClient.post("/api/v1/portfolio/accounts/{account_id}/events", {
		...(action ? { action } : {}),
		body: payload,
		params: {
			path: { account_id: accountId },
			header: { "Idempotency-Key": idempotency_key },
		},
	});
	const event = postedEvent(accountId, receipt, idempotency_key);
	if (!matchesEvent(accountId, event, body)) throw new Error("入账回执与原请求不符");
	return receipt;
}

export async function correctManualAccountEvent(
	accountId: string,
	body: CorrectManualEventRequest,
	action?: PageAction,
): Promise<ManualAccountReceipt> {
	requireLiveManualAccount(accountId);
	const { idempotency_key, ...replacementPayload } = body.replacement;
	const receipt = await apiClient.post("/api/v1/portfolio/accounts/{account_id}/corrections", {
		...(action ? { action } : {}),
		body: {
			corrects_event_id: body.corrects_event_id,
			expected_ledger_hash: body.expected_ledger_hash,
			replacement: replacementPayload,
		},
		params: {
			path: { account_id: accountId },
			header: { "Idempotency-Key": idempotency_key },
		},
	});
	const event = postedEvent(accountId, receipt, idempotency_key);
	if (!matchesEvent(accountId, event, body.replacement, body.corrects_event_id))
		throw new Error("更正回执与原请求不符");
	return receipt;
}

export async function reverseManualAccountEvent(
	accountId: string,
	body: ReverseManualEventRequest,
	action?: PageAction,
): Promise<ManualAccountReceipt> {
	requireLiveManualAccount(accountId);
	const { idempotency_key, ...payload } = body;
	const receipt = await apiClient.post("/api/v1/portfolio/accounts/{account_id}/reversals", {
		...(action ? { action } : {}),
		body: payload,
		params: {
			path: { account_id: accountId },
			header: { "Idempotency-Key": idempotency_key },
		},
	});
	const event = postedEvent(accountId, receipt, idempotency_key);
	if (!matchesEvent(accountId, event, body)) throw new Error("冲正回执与原请求不符");
	return receipt;
}

export async function previewManualReversal(
	accountId: string,
	reversesEventId: string,
	asOf: string,
	phase: "PRE_OPEN" | "POST_CLOSE" = "POST_CLOSE",
): Promise<ReversalPreviewResponse> {
	const preview = await apiClient.post("/api/v1/portfolio/accounts/{account_id}/reversals/preview", {
		params: { path: { account_id: accountId } },
		body: { reverses_event_id: reversesEventId, as_of_date: asOf, phase, ledger_view: "working" },
	});
	if (typeof preview?.can_reverse !== "boolean") throw new Error("预览结果不完整，请重新预览");
	return preview;
}

export async function previewManualStatementImport(
	accountId: string,
	body: ManualStatementImportBody,
): Promise<StatementImportPreviewResponse> {
	const preview = await apiClient.post("/api/v1/portfolio/accounts/{account_id}/statement-imports/preview", {
		params: { path: { account_id: accountId } },
		body: {
			actor: body.actor ?? "local-user",
			batch_id: body.batch_id ?? null,
			content_base64: body.content_base64 ?? null,
			csv_text: body.csv_text ?? null,
			merge_same_order: body.merge_same_order ?? true,
			parser_format: body.parser_format ?? "auto",
		},
	});
	if (typeof preview?.can_commit !== "boolean") throw new Error("预览结果不完整，请重新预览");
	return preview;
}

export async function importManualStatement(
	accountId: string,
	body: ManualStatementImportBody,
): Promise<CsvImportResponse> {
	requireLiveManualAccount(accountId);
	return apiClient.post("/api/v1/portfolio/accounts/{account_id}/import-csv", {
		params: { path: { account_id: accountId } },
		body: {
			...(body.expected_ledger_hash ? { expected_ledger_hash: body.expected_ledger_hash } : {}),
			csv_text: body.csv_text ?? null,
			content_base64: body.content_base64 ?? null,
			actor: body.actor ?? "local-user",
			batch_id: body.batch_id ?? null,
			merge_same_order: body.merge_same_order ?? true,
			parser_format: body.parser_format ?? "auto",
		},
	});
}

export async function importManualCsv(accountId: string, body: ManualStatementImportBody): Promise<CsvImportResponse> {
	return importManualStatement(accountId, body);
}

export async function uploadManualAttachment(
	accountId: string,
	body: {
		readonly filename: string;
		readonly content_base64: string;
		readonly existing_refs?: readonly string[];
	},
): Promise<ManualAttachmentResponse> {
	requireLiveManualAccount(accountId);
	return apiClient.post("/api/v1/portfolio/accounts/{account_id}/attachments", {
		params: { path: { account_id: accountId } },
		body: {
			filename: body.filename,
			content_base64: body.content_base64,
			existing_refs: [...(body.existing_refs ?? [])],
		},
	});
}

export async function reconcileManualAccountSnapshot(
	accountId: string,
	body: ReconcileAccountSnapshotRequest,
): Promise<AccountSnapshotReconciliationResponse> {
	return apiClient.post("/api/v1/portfolio/accounts/{account_id}/snapshot-reconciliations", {
		params: { path: { account_id: accountId } },
		body,
	});
}

export type OnboardingPreviewRequest = components["schemas"]["OnboardingPreviewRequest"];
export type OnboardingPreviewResponse = components["schemas"]["OnboardingPreviewResponse"];
export type OnboardingLotRequest = components["schemas"]["OnboardingLotRequest"];
export type OnboardingCommitRequest = components["schemas"]["OnboardingCommitRequest"];
export type OnboardingCommitResponse = components["schemas"]["OnboardingCommitResponse"];

export async function previewAccountOnboarding(body: OnboardingPreviewRequest): Promise<OnboardingPreviewResponse> {
	return apiClient.post("/api/v1/portfolio/accounts/onboarding/preview", {
		body,
	});
}

export async function commitAccountOnboarding(
	body: OnboardingCommitRequest,
	idempotencyKey: string,
): Promise<OnboardingCommitResponse> {
	requireLiveManualAccount();
	return apiClient.post("/api/v1/portfolio/accounts/onboarding/commit", {
		params: {
			header: { "Idempotency-Key": idempotencyKey },
		},
		body,
	});
}

export async function renameManualAccount(
	accountId: string,
	name: string,
): Promise<components["schemas"]["AccountResponse"]> {
	requireLiveManualAccount(accountId);
	return apiClient.patch("/api/v1/portfolio/accounts/{account_id}", {
		params: { path: { account_id: accountId } },
		body: { name },
	});
}
