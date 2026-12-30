import { queryOptions } from "@tanstack/react-query";
import {
	type ListOrderDraftBatchesParams,
	type ListSignalPlansParams,
	listOrderDraftBatches,
	listSignalPlans,
	resolveSizingCapitalBasis,
	signalPlanKeys,
} from "../api/signal-plans";

export const signalPlanQueries = {
	list: (
		params: ListSignalPlansParams = {},
		options?: { readonly enabled?: boolean | undefined; readonly isReopening?: boolean | undefined },
	) =>
		queryOptions({
			queryKey: signalPlanKeys.list(params),
			queryFn: ({ signal }) => listSignalPlans(params, signal),
			enabled: options?.enabled ?? true,
			staleTime: options?.isReopening ? 0 : 15_000,
			refetchOnMount: options?.isReopening ? "always" : true,
		}),
	batches: (params: ListOrderDraftBatchesParams = {}, options?: { readonly enabled?: boolean | undefined }) =>
		queryOptions({
			queryKey: signalPlanKeys.batches({ accountId: params.accountId, signalDate: params.signalDate }),
			queryFn: () => listOrderDraftBatches(params),
			enabled: options?.enabled ?? true,
		}),
	// Receipt lookup must not reuse the five-row display cache.
	batchReceipts: (params: ListOrderDraftBatchesParams) =>
		queryOptions({
			queryKey: signalPlanKeys.batches(params),
			networkMode: "always",
			queryFn: () => listOrderDraftBatches(params),
			staleTime: 0,
			retry: false,
		}),
	sizingCapitalBasis: (
		params: {
			readonly preferredAccountId?: string | undefined;
			readonly asOfDate?: string | null | undefined;
			readonly phase?: "PRE_OPEN" | "POST_CLOSE" | undefined;
			readonly selectedMode?: "auto" | "paper" | "hypothetical" | undefined;
			readonly selectedPaperAccountId?: string | undefined;
		},
		options?: { readonly enabled?: boolean | undefined },
	) =>
		queryOptions({
			queryKey: [
				...signalPlanKeys.all,
				"sizing-capital-basis",
				params.preferredAccountId ?? "",
				params.asOfDate ?? "",
				params.phase ?? "POST_CLOSE",
				params.selectedMode ?? "auto",
				params.selectedPaperAccountId ?? "",
			] as const,
			queryFn: () => resolveSizingCapitalBasis(params),
			enabled: options?.enabled ?? true,
			staleTime: 15_000,
			retry: false,
		}),
};
