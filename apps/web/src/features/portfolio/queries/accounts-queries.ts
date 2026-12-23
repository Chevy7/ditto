import { queryOptions } from "@tanstack/react-query";
import { fetchAccountPerformanceSummary, fetchPendingCorporateActions } from "../api/account-trust";
import { fetchManualAccountLedger, fetchManualAccounts } from "../api/manual-accounts";
import {
	fetchActiveStrategyPortfoliosForPaper,
	fetchPaperAccountLedger,
	fetchPaperAccounts,
	fetchPaperAutoFollow,
	fetchPaperSession,
	fetchPaperSessions,
} from "../api/paper-accounts";
import { tradingKeys } from "../api/query-keys";
import { fetchPortfolioRiskOverview, riskKeys } from "../api/risk";
import {
	mapAccountPerformanceDtoToViewModel,
	mapPendingCorporateActionListDtoToViewModels,
} from "../model/account-trust-view-model";

export function manualAccountsQueryOptions() {
	return queryOptions({
		queryKey: tradingKeys.manualAccounts(),
		queryFn: fetchManualAccounts,
	});
}

export function manualLedgerQueryOptions(accountId: string, asOf: string, consolidatedManual: boolean) {
	return queryOptions({
		queryKey: tradingKeys.manualLedger(accountId || "unselected", asOf),
		queryFn: () => fetchManualAccountLedger(accountId, asOf, undefined, { consolidatedManual }),
		enabled: Boolean(accountId),
	});
}

export function paperAccountsQueryOptions() {
	return queryOptions({
		queryKey: tradingKeys.paperAccounts(),
		queryFn: fetchPaperAccounts,
	});
}

export function paperSessionsQueryOptions(accountId: string) {
	return queryOptions({
		queryKey: tradingKeys.paperSessions(accountId || "unselected"),
		queryFn: () => fetchPaperSessions(accountId),
		enabled: Boolean(accountId),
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

export function paperAutoFollowQueryOptions(accountId: string) {
	return queryOptions({
		queryKey: ["paper-auto-follow", accountId] as const,
		queryFn: () => fetchPaperAutoFollow(accountId),
		enabled: Boolean(accountId),
	});
}

export function activeStrategyPortfoliosForPaperQueryOptions() {
	return queryOptions({
		queryKey: ["paper-strategy-portfolios-active"] as const,
		queryFn: fetchActiveStrategyPortfoliosForPaper,
		staleTime: 60_000,
	});
}

export function consolidatedManualRiskQueryOptions(asOf: string, accountId: string, enabled: boolean) {
	return queryOptions({
		queryKey: riskKeys.overview(asOf, accountId, true),
		queryFn: () =>
			fetchPortfolioRiskOverview({
				asOfDate: asOf,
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
	enabled = true,
) {
	return queryOptions({
		queryKey: ["account-performance-summary", accountId || "unselected", endDate, phase] as const,
		queryFn: () => fetchAccountPerformanceSummary({ accountId, endDate, phase }),
		select: mapAccountPerformanceDtoToViewModel,
		enabled: enabled && Boolean(accountId),
		retry: false,
	});
}

export function pendingCorporateActionsQueryOptions(
	accountId: string,
	asOfDate: string,
	phase: "PRE_OPEN" | "POST_CLOSE" = "POST_CLOSE",
	enabled = true,
) {
	return queryOptions({
		queryKey: ["pending-corporate-actions", accountId || "unselected", asOfDate, phase] as const,
		queryFn: () => fetchPendingCorporateActions({ accountId, asOfDate, phase }),
		select: mapPendingCorporateActionListDtoToViewModels,
		enabled: enabled && Boolean(accountId),
		retry: false,
	});
}
