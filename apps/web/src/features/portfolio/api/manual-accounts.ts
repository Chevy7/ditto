import type { components } from "@/api/generated/schema";
import { apiClient } from "@/api/transport";
import {
	type AccountCatalogEntry,
	type CorrectManualEventBody,
	type CreateManualAccountBody,
	type ManualAccountHistory,
	type ManualAccountLedger,
	type ManualAccountReceipt,
	type ManualEventBody,
	type ManualHistoryQueryIdentity,
	type ReverseManualEventBody,
	sameInstant,
	sameSnapshotSet,
} from "./account-models";

export type {
	AccountCatalogEntry,
	AccountPositionSnapshot,
	CashFlowDecomposition,
	CorrectManualEventBody,
	CreateManualAccountBody,
	ManualAccount,
	ManualAccountEvent,
	ManualAccountHistory,
	ManualAccountLedger,
	ManualAccountReceipt,
	ManualBusinessEventType,
	ManualEventBody,
	ManualFlowPosition,
	ManualHistoryQueryIdentity,
	ManualLedgerRevision,
	ReverseManualEventBody,
} from "./account-models";

export type ReversalPreviewResponse = components["schemas"]["ReversalPreviewResponse"];
export type CsvImportResponse = components["schemas"]["CsvImportResponse"];
export type ManualAttachmentResponse = components["schemas"]["ManualAttachmentResponse"];

export async function createManualAccount(body: CreateManualAccountBody): Promise<ManualAccountReceipt> {
	return (await apiClient.post("/api/v1/manual/accounts", { body })) as unknown as ManualAccountReceipt;
}

export async function fetchManualAccounts(): Promise<readonly AccountCatalogEntry[]> {
	const payload = await apiClient.get("/api/v1/manual/accounts");
	return payload.accounts as unknown as readonly AccountCatalogEntry[];
}

export async function fetchManualAccountLedger(
	accountId: string,
	asOf: string,
	recordedThrough?: string,
): Promise<ManualAccountLedger> {
	return (await apiClient.get("/api/v1/manual/accounts/{account_id}/ledger", {
		params: {
			path: { account_id: accountId },
			query: { as_of: asOf, ...(recordedThrough ? { recorded_through: recordedThrough } : {}) },
		},
	})) as unknown as ManualAccountLedger;
}

export async function fetchManualAccountHistory(
	accountId: string,
	identity: ManualHistoryQueryIdentity,
): Promise<ManualAccountHistory> {
	const result = (await apiClient.get("/api/v1/manual/accounts/{account_id}/history", {
		params: {
			path: { account_id: accountId },
			query: {
				start_date: identity.start_date,
				end_date: identity.end_date,
				knowledge_cutoff: identity.knowledge_cutoff,
				publication_cutoff: identity.publication_cutoff,
				data_version_ids: [...identity.data_version_ids],
				ledger_event_count: identity.ledger_event_count,
				ledger_hash: identity.ledger_hash,
			},
		},
	})) as unknown as ManualAccountHistory;
	if (!Array.isArray(result.points) || !Array.isArray(result.segments)) {
		throw new Error("manual history payload malformed");
	}
	if (!result.result_id.startsWith("manual-history:sha256:")) {
		throw new Error("manual-history:sha256: prefix required");
	}
	if (
		result.account_id !== accountId ||
		result.start_date !== identity.start_date ||
		result.end_date !== identity.end_date ||
		!sameSnapshotSet(result.data_version_ids, identity.data_version_ids) ||
		result.ledger_revision.event_count !== identity.ledger_event_count ||
		result.ledger_revision.ledger_hash !== identity.ledger_hash ||
		!sameInstant(result.knowledge_cutoff, identity.knowledge_cutoff) ||
		!sameInstant(result.publication_cutoff, identity.publication_cutoff)
	) {
		throw new Error("manual history identity mismatch");
	}
	return result;
}

export async function recordManualAccountEvent(
	accountId: string,
	body: ManualEventBody,
): Promise<ManualAccountReceipt> {
	return (await apiClient.post("/api/v1/manual/accounts/{account_id}/events", {
		body,
		params: { path: { account_id: accountId } },
	})) as unknown as ManualAccountReceipt;
}

export async function correctManualAccountEvent(
	accountId: string,
	body: CorrectManualEventBody,
): Promise<ManualAccountReceipt> {
	return (await apiClient.post("/api/v1/manual/accounts/{account_id}/corrections", {
		body,
		params: { path: { account_id: accountId } },
	})) as unknown as ManualAccountReceipt;
}

export async function reverseManualAccountEvent(
	accountId: string,
	body: ReverseManualEventBody,
): Promise<ManualAccountReceipt> {
	return (await apiClient.post("/api/v1/manual/accounts/{account_id}/reversals", {
		body,
		params: { path: { account_id: accountId } },
	})) as unknown as ManualAccountReceipt;
}

export async function previewManualReversal(
	accountId: string,
	reversesEventId: string,
	asOf: string,
): Promise<ReversalPreviewResponse> {
	return apiClient.post("/api/v1/manual/accounts/{account_id}/reversals:preview", {
		params: { path: { account_id: accountId } },
		body: { reverses_event_id: reversesEventId, as_of: asOf },
	});
}

export async function importManualCsv(
	accountId: string,
	body: { readonly csv_text: string; readonly actor?: string; readonly batch_id?: string | null },
): Promise<CsvImportResponse> {
	return apiClient.post("/api/v1/manual/accounts/{account_id}/import-csv", {
		params: { path: { account_id: accountId } },
		body: {
			csv_text: body.csv_text,
			actor: body.actor ?? "local-user",
			batch_id: body.batch_id ?? null,
			merge_same_order: true,
			parser_format: "auto",
		},
	});
}

export async function uploadManualAttachment(
	accountId: string,
	body: {
		readonly filename: string;
		readonly content_base64: string;
		readonly existing_refs?: readonly string[];
	},
): Promise<ManualAttachmentResponse> {
	return apiClient.post("/api/v1/manual/accounts/{account_id}/attachments", {
		params: { path: { account_id: accountId } },
		body: {
			filename: body.filename,
			content_base64: body.content_base64,
			existing_refs: [...(body.existing_refs ?? [])],
		},
	});
}
