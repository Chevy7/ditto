import type { components } from "@/api/generated/schema";
import { apiClient } from "@/api/transport";
import {
	type AccountCatalogEntry,
	type CreatePaperAccountRequest,
	type CreatePaperSessionRequest,
	type OperatePaperOrderRequest,
	type PaperAccountHistory,
	type PaperAccountLedger,
	type PaperAccountReceipt,
	type PaperExecutionReceipt,
	type PaperHistoryQueryIdentity,
	type PaperReconciliation,
	type PaperRecoverReceipt,
	type PaperSessionCatalogEntry,
	type PaperSessionCommandReceipt,
	type PaperSessionRead,
	type PaperSignalSuggestions,
	type PausePaperSessionRequest,
	type ReconcilePaperSessionRequest,
	type RecoverPaperSessionRequest,
	sameSnapshotSet,
} from "./account-models";

export type {
	AccountCatalogEntry,
	CreatePaperAccountRequest,
	CreatePaperSessionRequest,
	OperatePaperOrderRequest,
	PaperAccountHistory,
	PaperAccountLedger,
	PaperAccountReceipt,
	PaperExecutionReceipt,
	PaperHistoryQueryIdentity,
	PaperReconciliation,
	PaperRecoverReceipt,
	PaperSessionCatalogEntry,
	PaperSessionCommandReceipt,
	PaperSessionRead,
	PaperSignalSuggestion,
	PaperSignalSuggestions,
	PausePaperSessionRequest,
	ReconcilePaperSessionRequest,
	RecoverPaperSessionRequest,
} from "./account-models";

export type PaperAutoFollowResponse = components["schemas"]["PaperAutoFollowResponse"];
export type PaperAutoFollowRequest = components["schemas"]["PaperAutoFollowRequest"];
export type PaperAutoFollowRunResponse = components["schemas"]["PaperAutoFollowRunResponse"];

export async function createPaperAccount(body: CreatePaperAccountRequest): Promise<PaperAccountReceipt> {
	const { idempotency_key, ...payload } = body;
	return (await apiClient.post("/api/v1/portfolio/paper/accounts", {
		params: { header: { "Idempotency-Key": idempotency_key } },
		body: payload,
	})) as unknown as PaperAccountReceipt;
}

export async function fetchPaperAccounts(): Promise<readonly AccountCatalogEntry[]> {
	const payload = await apiClient.get("/api/v1/portfolio/paper/accounts");
	return payload.accounts as unknown as readonly AccountCatalogEntry[];
}

export async function fetchPaperSessions(accountId: string): Promise<readonly PaperSessionCatalogEntry[]> {
	const payload = await apiClient.get("/api/v1/portfolio/paper/accounts/{account_id}/sessions", {
		params: { path: { account_id: accountId } },
	});
	return payload.sessions as unknown as readonly PaperSessionCatalogEntry[];
}

export async function fetchPaperAccountLedger(
	accountId: string,
	asOf: string,
	recordedThrough?: string,
): Promise<PaperAccountLedger> {
	return (await apiClient.get("/api/v1/portfolio/paper/accounts/{account_id}/ledger", {
		params: {
			path: { account_id: accountId },
			query: { as_of_date: asOf, ...(recordedThrough ? { recorded_through: recordedThrough } : {}) },
		},
	})) as unknown as PaperAccountLedger;
}

export async function fetchPaperAccountHistory(
	accountId: string,
	identity: PaperHistoryQueryIdentity,
): Promise<PaperAccountHistory> {
	const hasExplicitVersions = identity.data_version_ids.length > 0;
	const result = (await apiClient.get("/api/v1/portfolio/paper/accounts/{account_id}/history", {
		params: {
			path: { account_id: accountId },
			query: {
				session_id: identity.session_id,
				start_date: identity.start_date,
				end_date: identity.end_date,
				ledger_event_count: identity.ledger_event_count,
				ledger_hash: identity.ledger_hash,
				...(identity.as_of_date || identity.phase
					? {
							as_of_date: identity.as_of_date ?? identity.end_date,
							...(identity.phase ? { phase: identity.phase } : {}),
						}
					: {}),
				...(hasExplicitVersions
					? {
							data_version_ids: [...identity.data_version_ids],
						}
					: {}),
			},
		},
	})) as unknown as PaperAccountHistory;
	if (!Array.isArray(result.points) || !Array.isArray(result.segments)) {
		throw new Error("paper history payload malformed");
	}
	if (!result.result_id.startsWith("paper-history:sha256:")) {
		throw new Error("paper-history:sha256: prefix required");
	}
	const explicitMismatch = hasExplicitVersions && !sameSnapshotSet(result.data_version_ids, identity.data_version_ids);
	if (
		result.account_id !== accountId ||
		result.start_date !== identity.start_date ||
		result.end_date !== identity.end_date ||
		result.ledger_revision.event_count !== identity.ledger_event_count ||
		result.ledger_revision.ledger_hash !== identity.ledger_hash ||
		explicitMismatch
	) {
		throw new Error("paper history identity mismatch");
	}
	return result;
}

export async function fetchPaperAutoFollow(accountId: string): Promise<PaperAutoFollowResponse> {
	return apiClient.get("/api/v1/portfolio/paper/accounts/{account_id}/auto-follow", {
		params: { path: { account_id: accountId } },
	});
}

export async function configurePaperAutoFollow(
	accountId: string,
	body: PaperAutoFollowRequest,
): Promise<PaperAutoFollowResponse> {
	return apiClient.put("/api/v1/portfolio/paper/accounts/{account_id}/auto-follow", {
		params: { path: { account_id: accountId } },
		body,
	});
}

export async function runPaperAutoFollow(accountId: string, tradeDate: string): Promise<PaperAutoFollowRunResponse> {
	return apiClient.post("/api/v1/portfolio/paper/accounts/{account_id}/auto-follow/run", {
		params: { path: { account_id: accountId } },
		body: { trade_date: tradeDate },
	});
}

export interface PaperStrategyPortfolioOption {
	readonly portfolioId: string;
	readonly name: string;
	readonly status: string;
}

export async function fetchActiveStrategyPortfoliosForPaper(): Promise<readonly PaperStrategyPortfolioOption[]> {
	const data = await apiClient.get("/api/v1/strategy-portfolios", {
		params: { query: { status: "active" } },
	});
	return (data.portfolios ?? []).map((p) => ({
		portfolioId: p.portfolio_id,
		name: p.name,
		status: p.status,
	}));
}

export async function createPaperSession(body: CreatePaperSessionRequest): Promise<PaperSessionCommandReceipt> {
	const { idempotency_key, ...payload } = body;
	return (await apiClient.post("/api/v1/portfolio/paper/sessions", {
		...(idempotency_key ? { params: { header: { "Idempotency-Key": idempotency_key } } } : {}),
		body: payload,
	})) as unknown as PaperSessionCommandReceipt;
}

export async function fetchPaperSession(sessionId: string): Promise<PaperSessionRead> {
	return (await apiClient.get("/api/v1/portfolio/paper/sessions/{session_id}", {
		params: { path: { session_id: sessionId } },
	})) as unknown as PaperSessionRead;
}

export async function fetchPaperSignalSuggestions(
	sessionId: string,
	signalDate: string,
): Promise<PaperSignalSuggestions> {
	return (await apiClient.get("/api/v1/portfolio/paper/sessions/{session_id}/signal-suggestions", {
		params: { path: { session_id: sessionId }, query: { signal_date: signalDate } },
	})) as unknown as PaperSignalSuggestions;
}

export async function operatePaperOrder(
	sessionId: string,
	body: OperatePaperOrderRequest,
): Promise<PaperExecutionReceipt> {
	const { idempotency_key, market, ...payload } = body;
	const { publication_cutoff, as_of_date, phase, ...marketRest } = market;
	const resolvedAsOfDate = as_of_date ?? publication_cutoff?.slice(0, 10) ?? body.trade_date;
	return (await apiClient.post("/api/v1/portfolio/paper/sessions/{session_id}/orders", {
		body: {
			...payload,
			market: {
				...marketRest,
				as_of_date: resolvedAsOfDate,
				phase: phase ?? "POST_CLOSE",
			},
		},
		params: {
			path: { session_id: sessionId },
			header: { "Idempotency-Key": idempotency_key },
		},
	})) as unknown as PaperExecutionReceipt;
}

export async function pausePaperSession(
	sessionId: string,
	body: PausePaperSessionRequest,
): Promise<PaperSessionCommandReceipt> {
	const { idempotency_key, ...payload } = body;
	return (await apiClient.post("/api/v1/portfolio/paper/sessions/{session_id}/pause", {
		body: payload,
		params: {
			path: { session_id: sessionId },
			header: { "Idempotency-Key": idempotency_key },
		},
	})) as unknown as PaperSessionCommandReceipt;
}

export async function reconcilePaperSession(
	sessionId: string,
	body: ReconcilePaperSessionRequest,
): Promise<PaperReconciliation> {
	return (await apiClient.post("/api/v1/portfolio/paper/sessions/{session_id}/reconcile", {
		params: {
			path: { session_id: sessionId },
			header: { "Idempotency-Key": body.idempotency_key },
		},
	})) as unknown as PaperReconciliation;
}

export async function recoverPaperSession(
	sessionId: string,
	body: RecoverPaperSessionRequest,
): Promise<PaperRecoverReceipt> {
	return (await apiClient.post("/api/v1/portfolio/paper/sessions/{session_id}/recover", {
		params: {
			path: { session_id: sessionId },
			header: { "Idempotency-Key": body.idempotency_key },
		},
	})) as unknown as PaperRecoverReceipt;
}
