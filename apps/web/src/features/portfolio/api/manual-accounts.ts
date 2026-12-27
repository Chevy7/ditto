import type { components } from "@/api/generated/schema";
import { apiClient } from "@/api/transport";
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
	readonly csv_text?: string | null;
	readonly content_base64?: string | null;
	readonly parser_format?: StatementParserFormat;
	readonly merge_same_order?: boolean;
	readonly actor?: string;
	readonly batch_id?: string | null;
}

export async function createManualAccount(body: CreateManualAccountRequest): Promise<ManualAccountReceipt> {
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

export async function recordManualAccountEvent(
	accountId: string,
	body: ManualEventRequest,
): Promise<ManualAccountReceipt> {
	const { idempotency_key, ...payload } = body;
	return await apiClient.post("/api/v1/portfolio/accounts/{account_id}/events", {
		body: payload,
		params: {
			path: { account_id: accountId },
			header: { "Idempotency-Key": idempotency_key },
		},
	});
}

export async function correctManualAccountEvent(
	accountId: string,
	body: CorrectManualEventRequest,
): Promise<ManualAccountReceipt> {
	const { idempotency_key, ...replacementPayload } = body.replacement;
	return await apiClient.post("/api/v1/portfolio/accounts/{account_id}/corrections", {
		body: {
			corrects_event_id: body.corrects_event_id,
			replacement: replacementPayload,
		},
		params: {
			path: { account_id: accountId },
			header: { "Idempotency-Key": idempotency_key },
		},
	});
}

export async function reverseManualAccountEvent(
	accountId: string,
	body: ReverseManualEventRequest,
): Promise<ManualAccountReceipt> {
	const { idempotency_key, ...payload } = body;
	return await apiClient.post("/api/v1/portfolio/accounts/{account_id}/reversals", {
		body: payload,
		params: {
			path: { account_id: accountId },
			header: { "Idempotency-Key": idempotency_key },
		},
	});
}

export async function previewManualReversal(
	accountId: string,
	reversesEventId: string,
	asOf: string,
): Promise<ReversalPreviewResponse> {
	return apiClient.post("/api/v1/portfolio/accounts/{account_id}/reversals/preview", {
		params: { path: { account_id: accountId } },
		body: { reverses_event_id: reversesEventId, as_of_date: asOf, phase: "POST_CLOSE" },
	});
}

export async function previewManualStatementImport(
	accountId: string,
	body: ManualStatementImportBody,
): Promise<StatementImportPreviewResponse> {
	return apiClient.post("/api/v1/portfolio/accounts/{account_id}/statement-imports/preview", {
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
}

export async function importManualStatement(
	accountId: string,
	body: ManualStatementImportBody,
): Promise<CsvImportResponse> {
	return apiClient.post("/api/v1/portfolio/accounts/{account_id}/import-csv", {
		params: { path: { account_id: accountId } },
		body: {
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
	return apiClient.patch("/api/v1/portfolio/accounts/{account_id}", {
		params: { path: { account_id: accountId } },
		body: { name },
	});
}
