import { queryOptions } from "@tanstack/react-query";
import { fetchManualAccounts } from "../api/manual-accounts";
import { tradingKeys } from "../api/query-keys";
import { fetchPortfolioRiskOverview, riskKeys } from "../api/risk";

export const riskQueries = {
	manualAccounts: () =>
		queryOptions({
			queryKey: tradingKeys.manualAccounts(),
			queryFn: () => fetchManualAccounts(),
		}),
	overview: (params: {
		readonly asOfDate: string;
		readonly accountId?: string | undefined;
		readonly consolidatedManual?: boolean | undefined;
		readonly clockMode: string;
		readonly clockAsOfDate?: string | null | undefined;
	}) =>
		queryOptions({
			queryKey: [
				...riskKeys.overview(params.asOfDate, params.accountId, params.consolidatedManual),
				params.clockMode,
				params.clockAsOfDate ?? "",
			] as const,
			queryFn: () =>
				fetchPortfolioRiskOverview({
					asOfDate: params.asOfDate,
					accountId: params.accountId,
					consolidatedManual: params.consolidatedManual,
				}),
			enabled: Boolean(params.asOfDate),
		}),
};
