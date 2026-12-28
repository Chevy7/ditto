import type { components } from "@/api/generated/schema";
import { apiClient } from "@/api/transport";
import { RuntimeValidationError } from "@/api/validation";
import type {
	AccountCatalogEntry,
	CreatePaperAccountRequest,
	CreatePaperSessionRequest,
	OperatePaperOrderRequest,
	PaperAccountHistory,
	PaperAccountLedger,
	PaperAccountReceipt,
	PaperExecutionReceipt,
	PaperHistoryQueryIdentity,
	PaperOrderStatus,
	PaperRealityStatus,
	PaperReconciliation,
	PaperRecoverReceipt,
	PaperSessionCatalogEntry,
	PaperSessionCommandReceipt,
	PaperSessionRead,
	PaperSignalSuggestions,
	PausePaperSessionRequest,
	ReconcilePaperSessionRequest,
	RecoverPaperSessionRequest,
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
	PaperOrderStatus,
	PaperRealityStatus,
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
	return await apiClient.post("/api/v1/portfolio/paper/accounts", {
		params: { header: { "Idempotency-Key": idempotency_key } },
		body: payload,
	});
}

export async function fetchPaperAccounts(): Promise<readonly AccountCatalogEntry[]> {
	const payload = await apiClient.get("/api/v1/portfolio/paper/accounts");
	return payload.accounts;
}

export async function fetchPaperSessions(accountId: string): Promise<readonly PaperSessionCatalogEntry[]> {
	const payload = await apiClient.get("/api/v1/portfolio/paper/accounts/{account_id}/sessions", {
		params: { path: { account_id: accountId } },
	});
	return payload.sessions;
}

export async function fetchPaperAccountLedger(
	accountId: string,
	asOf: string,
	recordedThrough?: string,
): Promise<PaperAccountLedger> {
	return await apiClient.get("/api/v1/portfolio/paper/accounts/{account_id}/ledger", {
		params: {
			path: { account_id: accountId },
			query: { as_of_date: asOf, ...(recordedThrough ? { recorded_through: recordedThrough } : {}) },
		},
	});
}

export async function fetchPaperAccountHistory(
	accountId: string,
	identity: PaperHistoryQueryIdentity,
): Promise<PaperAccountHistory> {
	const hasExplicitVersions = identity.data_version_ids.length > 0;
	return await apiClient.get("/api/v1/portfolio/paper/accounts/{account_id}/history", {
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
	});
}

export const paperSlippageLimit = 500;

export function portfolioTarget(id: string) {
	return `portfolio:${id}`;
}
export function paperBindingTarget(id: string) {
	const prefix = portfolioTarget("");
	return id.startsWith(prefix)
		? { strategy_id: null, strategy_portfolio_id: id.slice(prefix.length) }
		: { strategy_id: id, strategy_portfolio_id: null };
}
export function validPaperSlippage(value: number): boolean {
	return Number.isFinite(value) && value >= 0 && value <= paperSlippageLimit;
}

function checkedBinding(
	saved: PaperAutoFollowResponse,
	accountId: string,
	requested?: PaperAutoFollowRequest,
): PaperAutoFollowResponse {
	const target = saved?.strategy_id;
	const portfolio = saved?.strategy_portfolio_id ?? null;
	if (
		saved?.account_id !== accountId ||
		typeof saved.auto_follow !== "boolean" ||
		(target === null ? saved.auto_follow : typeof target !== "string" || !target.trim()) ||
		(portfolio !== null && (typeof portfolio !== "string" || !portfolio.trim())) ||
		(target ? paperBindingTarget(target).strategy_portfolio_id !== portfolio : portfolio !== null) ||
		(saved.price_mode !== "next_open" && saved.price_mode !== "next_vwap") ||
		!validPaperSlippage(saved.slippage_bps)
	) {
		throw new RuntimeValidationError("paperBinding", "binding", "invalid account or binding");
	}
	if (
		requested &&
		(target !==
			(requested.strategy_portfolio_id ? portfolioTarget(requested.strategy_portfolio_id) : requested.strategy_id) ||
			portfolio !== (requested.strategy_portfolio_id ?? null) ||
			saved.auto_follow !== requested.auto_follow ||
			saved.price_mode !== requested.price_mode ||
			saved.slippage_bps !== requested.slippage_bps)
	) {
		throw new RuntimeValidationError("paperBinding", "receipt", "binding differs from request");
	}
	return saved;
}

export async function fetchPaperAutoFollow(accountId: string): Promise<PaperAutoFollowResponse> {
	const saved = await apiClient.get("/api/v1/portfolio/paper/accounts/{account_id}/auto-follow", {
		params: { path: { account_id: accountId } },
	});
	return checkedBinding(saved, accountId);
}

export async function configurePaperAutoFollow(
	accountId: string,
	body: PaperAutoFollowRequest,
): Promise<PaperAutoFollowResponse> {
	const saved = await apiClient.put("/api/v1/portfolio/paper/accounts/{account_id}/auto-follow", {
		params: { path: { account_id: accountId } },
		body,
	});
	return checkedBinding(saved, accountId, body);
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
	return data.portfolios
		.filter(
			(p) =>
				p.status === "active" &&
				typeof p.portfolio_id === "string" &&
				p.portfolio_id.trim() &&
				typeof p.name === "string" &&
				p.name.trim(),
		)
		.map((p) => ({
			portfolioId: p.portfolio_id,
			name: p.name,
			status: p.status,
		}));
}

const PAPER_SESSION_ACTIONS = new Set(["create", "start", "pause"] as const);
const PAPER_ORDER_STATUSES = new Set([
	"new",
	"submitted",
	"partially_filled",
	"filled",
	"canceled",
	"rejected",
	"invalid",
] as const);
const PAPER_REALITY_STATUSES = new Set(["filled", "deferred", "rejected"] as const);

function isPaperSessionAction(action: string): action is PaperSessionCommandReceipt["action"] {
	return (PAPER_SESSION_ACTIONS as ReadonlySet<string>).has(action);
}

function isPaperOrderStatus(status: string): status is PaperOrderStatus {
	return (PAPER_ORDER_STATUSES as ReadonlySet<string>).has(status);
}

function isPaperRealityStatus(status: string): status is PaperRealityStatus {
	return (PAPER_REALITY_STATUSES as ReadonlySet<string>).has(status);
}

function parsePaperSessionCommandReceipt(
	raw: components["schemas"]["PaperSessionCommandResponse"],
): PaperSessionCommandReceipt {
	if (!isPaperSessionAction(raw.action)) {
		throw new Error(`Unexpected paper session command action: ${raw.action}`);
	}
	return { ...raw, action: raw.action };
}

function parsePaperExecutionReceipt(
	raw: components["schemas"]["PaperExecutionReceiptResponse"],
): PaperExecutionReceipt {
	if (!isPaperOrderStatus(raw.order_status)) {
		throw new Error(`Unexpected paper order status: ${raw.order_status}`);
	}
	if (!isPaperRealityStatus(raw.reality_status)) {
		throw new Error(`Unexpected paper reality status: ${raw.reality_status}`);
	}
	return {
		...raw,
		order_status: raw.order_status,
		reality_status: raw.reality_status,
	};
}

export async function createPaperSession(body: CreatePaperSessionRequest): Promise<PaperSessionCommandReceipt> {
	const { idempotency_key, ...payload } = body;
	const raw = await apiClient.post("/api/v1/portfolio/paper/sessions", {
		...(idempotency_key ? { params: { header: { "Idempotency-Key": idempotency_key } } } : {}),
		body: payload,
	});
	return parsePaperSessionCommandReceipt(raw);
}

export async function fetchPaperSession(sessionId: string): Promise<PaperSessionRead> {
	const raw = await apiClient.get("/api/v1/portfolio/paper/sessions/{session_id}", {
		params: { path: { session_id: sessionId } },
	});
	return {
		...raw,
		executions: raw.executions.map(parsePaperExecutionReceipt),
	};
}

export async function fetchPaperSignalSuggestions(
	sessionId: string,
	signalDate: string,
): Promise<PaperSignalSuggestions> {
	return await apiClient.get("/api/v1/portfolio/paper/sessions/{session_id}/signal-suggestions", {
		params: { path: { session_id: sessionId }, query: { signal_date: signalDate } },
	});
}

export async function operatePaperOrder(
	sessionId: string,
	body: OperatePaperOrderRequest,
): Promise<PaperExecutionReceipt> {
	const { idempotency_key, market, ...payload } = body;
	const { publication_cutoff, as_of_date, phase, ...marketRest } = market;
	const resolvedAsOfDate = as_of_date ?? publication_cutoff?.slice(0, 10) ?? body.trade_date;
	const raw = await apiClient.post("/api/v1/portfolio/paper/sessions/{session_id}/orders", {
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
	});
	return parsePaperExecutionReceipt(raw);
}

export async function pausePaperSession(
	sessionId: string,
	body: PausePaperSessionRequest,
): Promise<PaperSessionCommandReceipt> {
	const { idempotency_key, ...payload } = body;
	const raw = await apiClient.post("/api/v1/portfolio/paper/sessions/{session_id}/pause", {
		body: payload,
		params: {
			path: { session_id: sessionId },
			header: { "Idempotency-Key": idempotency_key },
		},
	});
	return parsePaperSessionCommandReceipt(raw);
}

export async function reconcilePaperSession(
	sessionId: string,
	body: ReconcilePaperSessionRequest,
): Promise<PaperReconciliation> {
	return await apiClient.post("/api/v1/portfolio/paper/sessions/{session_id}/reconcile", {
		params: {
			path: { session_id: sessionId },
			header: { "Idempotency-Key": body.idempotency_key },
		},
	});
}

export async function recoverPaperSession(
	sessionId: string,
	body: RecoverPaperSessionRequest,
): Promise<PaperRecoverReceipt> {
	return await apiClient.post("/api/v1/portfolio/paper/sessions/{session_id}/recover", {
		params: {
			path: { session_id: sessionId },
			header: { "Idempotency-Key": body.idempotency_key },
		},
	});
}
