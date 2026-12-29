import { queryOptions } from "@tanstack/react-query";
import { type BatchSimulateInput, batchSimulateSignals, signalsKeys } from "@/entities/account";
import type { QueryClockPhase } from "@/entities/query-clock";
import { manualAccountsQueryOptions, paperAccountsQueryOptions } from "../../accounts/queries/accounts-queries";
import { fetchManualAccountLedger } from "../../api/manual-accounts";
import { tradingKeys } from "../../api/query-keys";
import {
	adaptLotDiagnosticsToViewModel,
	diagnoseSignalBasketLots,
	fetchSignalVetoes,
	fetchStrategyGenerationDiff,
} from "../../api/signals";
import { mapStrategyGenerationDiffDtoToViewModel } from "../model/generation-diff-view-model";

export const comparisonKey = ["signals-batch-comparison"] as const;
export const signalsQueries = {
	batchComparison: (body: BatchSimulateInput, ledgerHash: string | undefined, enabled: boolean) =>
		queryOptions({
			queryKey: [...comparisonKey, body, ledgerHash] as const,
			queryFn: ({ signal }) => batchSimulateSignals({ ...body, expected_ledger_hash: ledgerHash ?? null }, signal),
			enabled,
			retry: false,
			gcTime: 0,
		}),
	manualAccounts: () => manualAccountsQueryOptions(),
	paperAccounts: () => paperAccountsQueryOptions(),
	manualLedger: (
		accountId: string,
		signalDate: string,
		phase: QueryClockPhase,
		{ isReopening, markToMarket, historical }: { isReopening: boolean; markToMarket: boolean; historical: boolean },
	) => {
		// PlanLedger and batch simulation exclude same-day events at PRE_OPEN.
		// An omitted view reads the current journal through that cutoff. "working" includes today's entries.
		const ledgerView = historical ? "historical" : phase === "PRE_OPEN" ? undefined : "working";
		return queryOptions({
			queryKey: [...tradingKeys.manualLedger(accountId, signalDate), ledgerView, phase, markToMarket],
			queryFn: () =>
				fetchManualAccountLedger(accountId, signalDate, undefined, {
					phase,
					markToMarket,
					...(ledgerView ? { ledgerView } : {}),
				}),
			enabled: Boolean(accountId && signalDate),
			refetchOnMount: isReopening ? "always" : true,
			retry: false,
		});
	},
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
	generationDiffViewModel: (params: {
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
			select: mapStrategyGenerationDiffDtoToViewModel,
			enabled: params.enabled && Boolean(params.strategyId),
			retry: false,
		}),
	lotDiagnostics: (params: {
		readonly signalDate: string;
		readonly clockPhase: QueryClockPhase;
		readonly effectiveManualId: string;
		readonly effectiveCapitalNum: number;
		readonly lotBasketItems: readonly {
			readonly instrument_id: number;
			readonly target_weight: number;
			readonly price: number;
		}[];
	}) =>
		queryOptions({
			queryKey: [
				...signalsKeys.all,
				"lot-diagnostics",
				params.signalDate,
				params.clockPhase,
				params.effectiveManualId || "nav",
				params.effectiveCapitalNum,
				params.lotBasketItems.map((it) => `${it.instrument_id}:${it.target_weight.toFixed(4)}`).join(","),
			] as const,
			queryFn: ({ signal }) =>
				diagnoseSignalBasketLots(
					{
						as_of_date: params.signalDate,
						phase: params.clockPhase,
						...(params.effectiveManualId
							? { account_id: params.effectiveManualId }
							: { account_nav_cny: params.effectiveCapitalNum }),
						max_single_weight: 0.25,
						items: [...params.lotBasketItems],
					},
					signal,
				),
			select: adaptLotDiagnosticsToViewModel,
			enabled: params.lotBasketItems.length > 0,
			staleTime: 60_000,
			retry: false,
		}),
};
