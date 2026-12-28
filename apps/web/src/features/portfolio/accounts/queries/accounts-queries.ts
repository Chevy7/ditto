import { queryOptions } from "@tanstack/react-query";
import { paperBindingKeys } from "@/entities/account";
import { fetchAccountPerformanceSummary, fetchPendingCorporateActions } from "../../api/account-trust";
import {
	fetchManualAccountLedger,
	fetchManualAccounts,
	type ManualAccountHistory,
	type ManualHistoryQueryIdentity,
	previewManualReversal,
} from "../../api/manual-accounts";
import {
	fetchActiveStrategyPortfoliosForPaper,
	fetchPaperAccountLedger,
	fetchPaperAccounts,
	fetchPaperAutoFollow,
	fetchPaperSession,
	fetchPaperSessions,
	fetchPaperSignalSuggestions,
	type PaperAccountHistory,
} from "../../api/paper-accounts";
import {
	fetchHistoryComparison,
	fetchModelHistory,
	fetchPortfolioComparison,
	fetchStrategyOptions,
	type HistoryComparisonIdentity,
	type ModelHistoryIdentity,
	type PortfolioComparisonIdentity,
} from "../../api/portfolio-comparison";
import { tradingKeys } from "../../api/query-keys";
import { fetchPortfolioRiskOverview, riskKeys } from "../../api/risk";
import {
	mapAccountPerformanceDtoToViewModel,
	mapPendingCorporateActionListDtoToViewModels,
} from "../model/account-trust-view-model";

export interface CombinedAccountOption {
	readonly accountId: string;
	readonly name: string;
	readonly kind: "manual" | "paper";
}

export interface CombinedAccountsCatalogResult {
	readonly options: readonly CombinedAccountOption[];
	readonly degraded: boolean;
}

async function fetchCombinedAccountOptions(): Promise<CombinedAccountsCatalogResult> {
	const [manualResult, paperResult] = await Promise.allSettled([fetchManualAccounts(), fetchPaperAccounts()]);
	const options: CombinedAccountOption[] = [];
	let degraded = false;
	if (manualResult.status === "fulfilled") {
		for (const acc of manualResult.value) {
			options.push({ accountId: acc.account_id, name: acc.account_name, kind: "manual" });
		}
	} else {
		degraded = true;
	}
	if (paperResult.status === "fulfilled") {
		for (const acc of paperResult.value) {
			options.push({ accountId: acc.account_id, name: acc.account_name, kind: "paper" });
		}
	} else {
		degraded = true;
	}
	return { options, degraded };
}

export function combinedAccountOptionsQueryOptions() {
	return queryOptions({
		queryKey: [...tradingKeys.all, "combined-account-options"] as const,
		queryFn: fetchCombinedAccountOptions,
		staleTime: 60_000,
	});
}

export function manualAccountsQueryOptions(options?: {
	readonly enabled?: boolean | undefined;
	readonly staleTime?: number | undefined;
}) {
	return queryOptions({
		queryKey: tradingKeys.manualAccounts(),
		queryFn: fetchManualAccounts,
		...(options?.enabled !== undefined ? { enabled: options.enabled } : {}),
		...(options?.staleTime !== undefined ? { staleTime: options.staleTime } : {}),
	});
}

export function manualLedgerQueryOptions(
	accountId: string,
	asOf: string,
	consolidatedManual: boolean,
	options?: {
		readonly staleTime?: number | undefined;
		readonly historical?: boolean;
		readonly phase?: "PRE_OPEN" | "POST_CLOSE";
	},
) {
	const phase = options?.phase ?? "POST_CLOSE";
	const ledgerView = options?.historical ? "historical" : "working";
	const key = tradingKeys.manualLedger(accountId || "unselected", asOf);
	return queryOptions({
		queryKey: [...key, ledgerView, phase] as const,
		queryFn: () => fetchManualAccountLedger(accountId, asOf, undefined, { consolidatedManual, phase, ledgerView }),
		enabled: Boolean(accountId),
		...(options?.staleTime !== undefined ? { staleTime: options.staleTime } : {}),
	});
}

export function manualReversalPreviewQueryOptions(params: {
	readonly accountId: string | undefined;
	readonly reversesEventId: string | undefined;
	readonly phase: "PRE_OPEN" | "POST_CLOSE";
	readonly revision: string | undefined;
	readonly asOf: string;
	readonly isConsolidated: boolean;
}) {
	return queryOptions({
		queryKey: [
			"manual-reversal-preview",
			params.accountId,
			params.reversesEventId,
			params.asOf,
			params.phase,
			params.revision,
		] as const,
		queryFn: () =>
			previewManualReversal(params.accountId ?? "", params.reversesEventId ?? "", params.asOf, params.phase),
		enabled: !params.isConsolidated && Boolean(params.accountId && params.reversesEventId && params.revision),
		staleTime: 0,
		refetchOnMount: "always",
		retry: false,
	});
}

export function paperAccountsQueryOptions(options?: {
	readonly enabled?: boolean | undefined;
	readonly staleTime?: number | undefined;
}) {
	return queryOptions({
		queryKey: tradingKeys.paperAccounts(),
		queryFn: fetchPaperAccounts,
		...(options?.enabled !== undefined ? { enabled: options.enabled } : {}),
		...(options?.staleTime !== undefined ? { staleTime: options.staleTime } : {}),
	});
}

export function paperSessionsQueryOptions(accountId: string, options?: { readonly enabled?: boolean | undefined }) {
	return queryOptions({
		queryKey: tradingKeys.paperSessions(accountId || "unselected"),
		queryFn: () => fetchPaperSessions(accountId),
		enabled: options?.enabled ?? Boolean(accountId),
	});
}

export function paperSessionQueryOptions(sessionId: string) {
	return queryOptions({
		queryKey: tradingKeys.paperSession(sessionId || "unselected"),
		queryFn: () => fetchPaperSession(sessionId),
		enabled: Boolean(sessionId),
	});
}

export function paperLedgerQueryOptions(accountId: string, asOf: string) {
	return queryOptions({
		queryKey: tradingKeys.paperLedger(accountId || "unselected", asOf),
		queryFn: () => fetchPaperAccountLedger(accountId, asOf),
		enabled: Boolean(accountId),
	});
}

export function paperSignalSuggestionsQueryOptions(sessionId: string, signalDate: string, dateValid: boolean) {
	return queryOptions({
		queryKey: tradingKeys.paperSignalSuggestions(sessionId, signalDate),
		queryFn: () => fetchPaperSignalSuggestions(sessionId, signalDate),
		enabled: Boolean(sessionId) && dateValid,
	});
}

export function paperAutoFollowQueryOptions(accountId: string) {
	return queryOptions({
		queryKey: paperBindingKeys.settings(accountId),
		queryFn: () => fetchPaperAutoFollow(accountId),
		enabled: Boolean(accountId),
	});
}

export function activeStrategyPortfoliosForPaperQueryOptions() {
	return queryOptions({
		queryKey: [...paperBindingKeys.portfolios, "paper-active"] as const,
		queryFn: fetchActiveStrategyPortfoliosForPaper,
		staleTime: 60_000,
	});
}

export function strategyOptionsQueryOptions(options?: { readonly enabled?: boolean | undefined }) {
	return queryOptions({
		queryKey: tradingKeys.strategyOptions(),
		queryFn: fetchStrategyOptions,
		...(options?.enabled !== undefined ? { enabled: options.enabled } : {}),
	});
}

export function accountHistoryQueryOptions<THistory = ManualAccountHistory | PaperAccountHistory>(params: {
	readonly identity: ManualHistoryQueryIdentity | null;
	readonly fallbackIdentity: ManualHistoryQueryIdentity;
	readonly queryKeyFor: (identity: ManualHistoryQueryIdentity) => readonly unknown[];
	readonly fetchHistory: (identity: ManualHistoryQueryIdentity) => Promise<THistory>;
}) {
	const resolved = params.identity ?? params.fallbackIdentity;
	return queryOptions({
		queryKey: params.queryKeyFor(resolved),
		queryFn: () => params.fetchHistory(resolved),
		enabled: params.identity !== null,
	});
}

export function modelHistoryQueryOptions(
	identity: ModelHistoryIdentity | null,
	fallbackIdentity: ModelHistoryIdentity,
) {
	const resolved = identity ?? fallbackIdentity;
	return queryOptions({
		queryKey: tradingKeys.modelHistory(resolved),
		queryFn: () => fetchModelHistory(resolved),
		enabled: identity !== null,
	});
}

const EMPTY_HISTORY_COMPARISON_IDENTITY: HistoryComparisonIdentity = {
	strategy_id: "",
	paper_account_id: "",
	paper_session_id: "",
	manual_account_id: "",
	start_date: "",
	end_date: "",
	model_initial_capital: 0,
	as_of_date: null,
	phase: "POST_CLOSE",
	data_version_ids: [],
};

export function historyComparisonQueryOptions(identity: HistoryComparisonIdentity | null) {
	return queryOptions({
		queryKey: tradingKeys.historyComparison(identity ?? EMPTY_HISTORY_COMPARISON_IDENTITY),
		queryFn: () => fetchHistoryComparison(identity as HistoryComparisonIdentity),
		enabled: identity !== null,
		retry: false,
	});
}

export function portfolioComparisonQueryOptions(identity: PortfolioComparisonIdentity | undefined) {
	return queryOptions({
		queryKey: identity
			? tradingKeys.portfolioComparison(identity)
			: ([...tradingKeys.all, "portfolio-comparison", "identity-missing"] as const),
		queryFn: () => fetchPortfolioComparison(identity as PortfolioComparisonIdentity),
		enabled: Boolean(identity),
	});
}

export function consolidatedManualRiskQueryOptions(
	asOf: string,
	accountId: string,
	enabled: boolean,
	phase: "PRE_OPEN" | "POST_CLOSE" = "POST_CLOSE",
) {
	return queryOptions({
		queryKey: [...riskKeys.overview(asOf, accountId, true), phase],
		queryFn: () =>
			fetchPortfolioRiskOverview({
				asOfDate: asOf,
				phase,
				accountId,
				consolidatedManual: true,
			}),
		enabled,
		retry: false,
	});
}

export function accountPerformanceSummaryQueryOptions(
	accountId: string,
	endDate: string,
	phase: "PRE_OPEN" | "POST_CLOSE" = "POST_CLOSE",
	ledgerView?: "working" | "historical",
) {
	return queryOptions({
		queryKey: ["account-performance-summary", accountId || "unselected", endDate, phase, ledgerView] as const,
		queryFn: () => fetchAccountPerformanceSummary({ accountId, endDate, phase, ledgerView }),
		select: mapAccountPerformanceDtoToViewModel,
		enabled: Boolean(accountId),
		retry: false,
	});
}

export function pendingCorporateActionsQueryOptions(
	{ accountId, asOfDate, phase, ledgerView }: Parameters<typeof fetchPendingCorporateActions>[0],
	revision: string | undefined,
) {
	return queryOptions({
		queryKey: ["pending-corporate-actions", accountId || "unselected", asOfDate, phase, ledgerView, revision] as const,
		queryFn: () => fetchPendingCorporateActions({ accountId, asOfDate, phase, ledgerView }),
		select: mapPendingCorporateActionListDtoToViewModels,
		enabled: Boolean(accountId && revision),
		retry: false,
	});
}
