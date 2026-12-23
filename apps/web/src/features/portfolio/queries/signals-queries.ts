import { queryOptions } from "@tanstack/react-query";
import { fetchManualAccountLedger, fetchManualAccounts } from "../api/manual-accounts";
import { fetchPaperAccounts } from "../api/paper-accounts";
import { tradingKeys } from "../api/query-keys";
import { fetchSignalVetoes, fetchStrategyGenerationDiff, fetchTodaySignals, signalsKeys } from "../api/signals";

export const signalsQueries = {
	manualAccounts: () =>
		queryOptions({
			queryKey: tradingKeys.manualAccounts(),
			queryFn: fetchManualAccounts,
		}),
	paperAccounts: () =>
		queryOptions({
			queryKey: tradingKeys.paperAccounts(),
			queryFn: fetchPaperAccounts,
		}),
	manualLedger: (accountId: string, signalDate: string) =>
		queryOptions({
			queryKey: ["signals-manual-equity", accountId, signalDate] as const,
			queryFn: () => fetchManualAccountLedger(accountId, signalDate),
			enabled: Boolean(accountId && signalDate),
			retry: false,
		}),
	today: (params: {
		readonly signalDate: string;
		readonly manualAccountId?: string | undefined;
		readonly paperAccountId?: string | undefined;
		readonly strategyId?: string | undefined;
		readonly clockMode: string;
		readonly clockAsOfDate?: string | null | undefined;
	}) =>
		queryOptions({
			queryKey: [
				...signalsKeys.today({
					signalDate: params.signalDate,
					manualAccountId: params.manualAccountId,
					paperAccountId: params.paperAccountId,
					strategyId: params.strategyId,
				}),
				params.clockMode,
				params.clockAsOfDate ?? "",
			] as const,
			queryFn: () =>
				fetchTodaySignals({
					signalDate: params.signalDate,
					manualAccountId: params.manualAccountId,
					paperAccountId: params.paperAccountId,
					strategyId: params.strategyId,
				}),
			enabled: Boolean(params.signalDate),
		}),
	vetoes: (params: {
		readonly signalDate: string;
		readonly clockMode: string;
		readonly clockAsOfDate?: string | null | undefined;
	}) =>
		queryOptions({
			queryKey: [
				...signalsKeys.vetoes({ startDate: params.signalDate, endDate: params.signalDate }),
				params.clockMode,
				params.clockAsOfDate ?? "",
			] as const,
			queryFn: () => fetchSignalVetoes({ startDate: params.signalDate, endDate: params.signalDate }),
			enabled: Boolean(params.signalDate),
		}),
	generationDiff: (params: {
		readonly strategyId: string;
		readonly signalDate?: string | undefined;
		readonly enabled: boolean;
	}) =>
		queryOptions({
			queryKey: signalsKeys.generationDiff({
				strategyId: params.strategyId,
				signalDate: params.signalDate,
			}),
			queryFn: ({ signal }) =>
				fetchStrategyGenerationDiff({ strategyId: params.strategyId, signalDate: params.signalDate }, signal),
			enabled: params.enabled && Boolean(params.strategyId),
			retry: false,
		}),
};
